"""What an isolation policy lets the code inside it change, read from the policy itself (T-194 D11).

The preview capture runs Node, Playwright and a browser outside the isolation. Those files may not
sit where the isolated code could change them. Which places those are is decided by the policy
DevRoster renders (``gate_sandbox.darwin_profile``, ``gate_sandbox.bwrap_args``), not by a list
kept apart from it: this module reads the rendered rules and answers, for one path, whether they
stop the code inside from changing the entry (create, remove, rename) or the contents.

Every form it does not know makes the answer unknown (the caller refuses): a later policy change
cannot quietly open a place. Rules it cannot value lean to "not stopped" (the caller refuses).
"""

from __future__ import annotations

import os
import re
import unicodedata
from dataclasses import dataclass
from pathlib import PurePosixPath

from agent_dev.adapters import gate_sandbox, sandbox_env, sandbox_ipc, sandbox_overlap
from agent_dev.adapters.path_overlap import kernel_path

ENTRY, CONTENT = "entry", "content"
FILE, FOLDER = "file", "folder"
# The operations asked about: making, removing or renaming an entry, and writing a file's bytes.
ASKED = {ENTRY: ("file-write-create", "file-write-unlink"), CONTENT: ("file-write-data",)}
WRITE_OPS = frozenset({"file-write*", "file-write-data", "file-link", *sandbox_ipc.PIN_OPS.split()})
# Operations of the rendered profiles that never write a file: their rules are skipped. A rule added to
# ``sandbox_ipc`` with a new operation must name it here or in WRITE_OPS: an unknown one refuses the capture
# (``preview_capture.places``) and the tests read every kind's real profile (T-196).
OTHER_OPS = frozenset({
    "file-read*", "file-read-data", "file-read-metadata", "file-read-xattr", "file-ioctl", "file-map-executable",
    "file-mount", "file-unmount", "process-exec", "process-info-pidinfo", "sysctl-read", "signal", "mach-lookup",
    "mach-priv-task-port", "appleevent-send", "lsopen", "job-creation", "hid-control", "network-outbound",
    "network-inbound", "network-bind", "user-preference-write",
})  # fmt: skip
VNODE = {"DIRECTORY": FOLDER, "REGULAR-FILE": FILE}  # other kinds never match a question
UNVALUED = ("require-any", "require-not")  # known, not valued: an allow matches, a deny does not
# bwrap options by how many values follow them (T-194 P3-1); any other option is unknown.
ARITY = {
    "--die-with-parent": 0, "--new-session": 0, "--unshare-pid": 0, "--unshare-net": 0, "--unshare-ipc": 0,
    "--tmpfs": 1, "--dev": 1, "--proc": 1, "--remount-ro": 1,
    "--bind": 2, "--bind-try": 2, "--dev-bind": 2, "--dev-bind-try": 2, "--ro-bind": 2, "--ro-bind-try": 2,
    "--setenv": 2,
}  # fmt: skip
WRITABLE_BINDS = ("--bind", "--bind-try", "--dev-bind", "--dev-bind-try")
WORKTREES = (".agent-dev", "worktrees")  # a worktree under a source repository (any project, local layout)
KEY = re.compile(rf"[0-9a-f]{{{sandbox_env.KEY_LENGTH}}}")
PROBE_NAME = ".devroster-view-probe"  # a new entry asked about inside a folder


class Unknown(Exception):
    """The policy holds a form this module does not know, or does not run: the place is refused."""


# ---- macOS: the profile text -------------------------------------------------------------------

TOKEN = re.compile(r'\s*(?:(\()|(\))|#"((?:[^"\\]|\\.)*)"|"((?:[^"\\]|\\.)*)"|([^\s()"]+))')


def _parse(text: str) -> list:
    """The profile's top forms as nested lists; strings as ("str", value), regex literals as ("re", value)."""
    stack: list = [[]]
    position = 0
    while position < len(text):
        match = TOKEN.match(text, position)
        if not match or match.end() == position:
            if text[position:].strip():
                raise Unknown(f"읽지 못한 프로필 글자: {text[position:position + 20]!r}")
            break
        position = match.end()
        opened, closed, regex, string, symbol = match.groups()
        if opened:
            stack.append([])
        elif closed:
            if len(stack) < 2:
                raise Unknown("괄호가 맞지 않음")
            done = stack.pop()
            stack[-1].append(done)
        elif regex is not None:
            stack[-1].append(("re", regex.replace('\\"', '"')))
        elif string is not None:
            stack[-1].append(("str", string.replace('\\"', '"')))
        else:
            stack[-1].append(symbol)
    if len(stack) != 1:
        raise Unknown("괄호가 맞지 않음")
    return stack[0]


@dataclass(frozen=True)
class Rule:
    allow: bool
    ops: frozenset
    filters: tuple  # each ("subpath"|"literal"|"regex"|"vnode"|"all"|"unvalued", value)


def _value(item, params) -> str:
    if isinstance(item, tuple) and item[0] == "str":
        return item[1]
    if isinstance(item, list) and len(item) == 2 and item[0] == "param" and isinstance(item[1], tuple):
        if item[1][1] not in params:
            raise Unknown(f"값이 없는 매개변수: {item[1][1]}")
        return str(params[item[1][1]])
    raise Unknown(f"모르는 경로 값: {item!r}")


def _filter(form, params) -> tuple:
    if not isinstance(form, list) or not form or not isinstance(form[0], str):
        raise Unknown(f"모르는 조건: {form!r}")
    name, rest = form[0], form[1:]
    if name in ("subpath", "literal") and len(rest) == 1:
        return (name, _value(rest[0], params))
    if name == "regex" and rest:
        return ("regex", tuple(item[1] if isinstance(item, tuple) and item[0] == "re" else _value(item, params) for item in rest))
    if name == "vnode-type" and len(rest) == 1 and isinstance(rest[0], str):
        return ("vnode", VNODE.get(rest[0], ""))
    if name == "require-all" and rest:
        return ("all", tuple(_filter(part, params) for part in rest))
    if name in UNVALUED:
        return ("unvalued", None)
    raise Unknown(f"모르는 조건: {name}")


def _rules(text: str, params: dict) -> tuple:
    rules = []
    for form in _parse(text):
        if not isinstance(form, list) or not form or form[0] not in ("allow", "deny", "version"):
            raise Unknown(f"모르는 규칙: {form!r}")
        if form[0] == "version":
            continue
        ops = [part for part in form[1:] if isinstance(part, str)]
        filters = [part for part in form[1:] if not isinstance(part, str)]
        unknown = [op for op in ops if op not in WRITE_OPS and op not in OTHER_OPS and op != "default"]
        if unknown:
            raise Unknown(f"모르는 연산: {unknown[0]}")
        if not WRITE_OPS.intersection(ops) and "default" not in ops:
            continue  # reading, running, the network: never a file written
        if "default" in ops:
            if form[0] != "allow" or filters:
                raise Unknown("모르는 기본 규칙")
            continue  # (allow default): what no rule names is allowed
        rules.append(Rule(form[0] == "allow", frozenset(ops), tuple(_filter(f, params) for f in filters)))
    return tuple(rules)


def folded(name: str) -> str:
    """``name`` as a macOS volume compares it: one Unicode form (NFC), case ignored (T-194 N-4)."""
    return unicodedata.normalize("NFC", name).casefold()


def _under(path: str, root: str, fold: bool = False) -> bool:
    if fold:
        path, root = folded(path), folded(root)
    return path == root or path.startswith(root.rstrip("/") + "/")


def _matches(test, path: str, kind: str, allow: bool) -> bool:
    """An allow is compared without case (macOS volumes mostly ignore it), a deny exactly: a name
    written in another case leans to "not stopped" either way (T-194 N-4)."""
    name, value = test
    if name == "subpath":
        return _under(path, value, fold=allow)
    if name == "literal":
        return folded(path) == folded(value) if allow else path == value
    if name == "regex":
        return any(re.search(pattern, path, re.IGNORECASE if allow else 0) for pattern in value)
    if name == "vnode":
        return value == kind
    if name == "all":
        return all(_matches(part, path, kind, allow) for part in value)
    return allow  # unvalued: an allow is taken to match, a deny not (both lean to "not stopped")


def _darwin_stops(rules, path: str, kind: str, op: str) -> bool:
    """A rule naming the operation wins over ``file-write*`` whatever the order (measured, T-110/T-131);
    among ``file-write*`` rules the last that matches decides. Named denials are left out: they only
    make the answer lean to "not stopped"."""

    def hit(rule):
        return not rule.filters or any(_matches(t, path, kind, rule.allow) for t in rule.filters)

    if any(rule.allow and op in rule.ops and hit(rule) for rule in rules):
        return False
    allowed = True  # (allow default)
    for rule in rules:
        if "file-write*" in rule.ops and hit(rule):
            allowed = rule.allow
    return not allowed


# ---- Linux: the bwrap options ------------------------------------------------------------------


def _mounts(args) -> tuple:
    """[dest, state, source] in the order bwrap applies them; state: write, read or cover (a tmpfs, a
    device or /dev/null over it: the host's files are not reached there)."""
    mounts: list = []
    index = 0
    while index < len(args):
        option = args[index]
        if option not in ARITY:
            raise Unknown(f"모르는 bwrap 옵션: {option}")
        values = args[index + 1:index + 1 + ARITY[option]]
        if len(values) != ARITY[option]:
            raise Unknown(f"값이 모자란 bwrap 옵션: {option}")
        index += 1 + ARITY[option]
        if option in ("--tmpfs", "--dev", "--proc"):
            mounts.append([values[0], "cover", ""])
        elif option == "--remount-ro":
            found = [m for m in mounts if m[0] == values[0]]
            if not found:
                raise Unknown(f"묶이지 않은 곳을 읽기 전용으로: {values[0]}")
            found[-1][1] = "read" if found[-1][1] == "write" else found[-1][1]
        elif option in WRITABLE_BINDS or option.startswith("--ro-bind"):
            source, dest = values
            state = "cover" if source == "/dev/null" else ("write" if option in WRITABLE_BINDS else "read")
            mounts.append([dest, state, source])
    return tuple(tuple(m) for m in mounts)


def _linux_stops(mounts, path: str, kind: str, op: str) -> bool:
    if op == ENTRY:
        if path != "/" and any(m[0] == path for m in mounts):
            return True  # a mount point is not renamed or removed (EBUSY)
        path = os.path.dirname(path) or "/"
    covering = [m for m in mounts if _under(path, m[0])]
    if covering and covering[-1][1] == "write":
        return False
    # a host folder bound writable elsewhere is changed through that name too
    return not any(m[1] == "write" and m[2] != m[0] and _under(path, m[2]) for m in mounts)


# ---- the view ---------------------------------------------------------------------------------


@dataclass(frozen=True)
class View:
    """``view(path, kind, op)``: True when the policy stops the code inside from that change."""

    platform: str
    rules: tuple = ()
    mounts: tuple = ()
    opened: tuple = ()  # places the policy writes again (macOS allow rules, Linux writable binds)

    def __call__(self, path, kind: str, op: str) -> bool:
        path = str(path)
        if self.platform == "darwin":
            path = kernel_path(path)  # asked by the name the rules are written with (T-198 D12)
            return all(_darwin_stops(self.rules, path, kind, asked) for asked in ASKED[op])
        if self.platform.startswith("linux"):
            return _linux_stops(self.mounts, path, kind, op)
        return True  # Windows: no policy; only the folders DevRoster opens to it are left (G9)


def write_view(spec, *, platform, environ=None, uid=None) -> View:
    """The view of one rendered policy. Raises Unknown when it does not run or holds an unknown form."""
    if spec.refused or spec.guard_refused:
        raise Unknown("격리 정책이 실행을 거부하는 상태")
    if platform != "darwin" and not platform.startswith("linux"):
        return View(platform)
    try:
        spec = sandbox_overlap.guards_read(spec)  # as a start renders it (T-198 PR③a)
        rendered = gate_sandbox.render(spec, "sandbox-exec" if platform == "darwin" else "bwrap", environ=environ or {}, uid=uid)
    except gate_sandbox.SandboxRefused:
        raise Unknown("격리 정책이 실행을 거부하는 상태") from None
    if platform == "darwin":
        text, params = rendered
        rules = _rules(text, params)
        opened = tuple(dict.fromkeys(
            value for rule in rules if rule.allow for test in rule.filters for value in _paths(test)
        ))  # fmt: skip
        return View(platform, rules=rules, opened=opened)
    mounts = _mounts(rendered)
    opened = tuple(dict.fromkeys(m[0] for m in mounts if m[1] == "write" and m[0] != "/"))
    return View(platform, mounts=mounts, opened=opened)


def _paths(test) -> tuple:
    name, value = test
    if name in ("subpath", "literal"):
        return (value,)
    if name == "all":
        return tuple(p for part in value for p in _paths(part))
    return ()


# ---- the folders DevRoster opens to the isolated code, by their shape --------------------------


@dataclass(frozen=True)
class Frame:
    """Places some task's isolation writes again, whichever task or kind: what the policy of this one
    task cannot show (another task's worktree, cache key or temporary folder)."""

    roots: tuple = ()
    keyed: tuple = ()  # folders whose 16-hex children are some project's cache or temporary folder
    places: tuple = ()  # what the rendered policy writes again (a folder target holding one is refused)
    fold: bool = True  # compared without case: a root written in another case still holds (closed side)

    def holds(self, path) -> bool:
        """``path`` by its name as given and as the kernel names it (macOS: a folder named
        /System/Volumes/Data/... is the same place, T-198 D12)."""
        return any(self._holds(name) for name in _names(path))

    def _holds(self, path: str) -> bool:
        if any(_under(path, root, self.fold) for root in self.roots):
            return True
        same = folded if self.fold else str
        for parent in self.keyed:
            inside, above = same(path), same(parent).rstrip("/")  # cut in one form (NFC and NFD differ in length)
            if _under(inside, above) and len(inside) > len(above) + 1 \
                    and KEY.fullmatch(inside[len(above) + 1:].split("/")[0]):  # fmt: skip
                return True
        parts = tuple(folded(part) for part in PurePosixPath(path).parts)
        return any(parts[i:i + len(WORKTREES)] == WORKTREES for i in range(len(parts)))

    def holds_below(self, folder) -> bool:
        """A place written again inside ``folder`` (D11 (3)), by either name of the folder."""
        return any(_under(place, name, self.fold) for place in self.places for name in _names(folder))


def _names(path) -> tuple:
    return tuple(dict.fromkeys((str(path), kernel_path(path))))


def reopened(spec, view: View, *, worktree_roots=(), cli_root="") -> Frame:
    """This task's opened folders widened to their shape (D11 table); empty values dropped. Each by
    its name as given and as the kernel names it (the rules are written with the kernel's, T-198)."""
    named = gate_sandbox.kernel_spec(spec)
    roots = tuple(p for s in (spec, named) for p in (*s.writable, *s.reopen, s.cache, s.tmp, s.app_home, *s.writable_again))
    roots += (*worktree_roots, *(kernel_path(p) for p in worktree_roots), cli_root, kernel_path(cli_root) if cli_root else "")
    keyed = (spec.cache_root, spec.tmp_root, named.cache_root, named.tmp_root)
    clean = tuple(dict.fromkeys(str(p) for p in roots if p))
    return Frame(roots=clean, keyed=tuple(dict.fromkeys(str(p) for p in keyed if p)),
                 places=tuple(dict.fromkeys((*clean, *view.opened))))  # fmt: skip
