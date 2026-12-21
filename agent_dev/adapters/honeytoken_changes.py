"""Decoy values in what a role changed and in what a publish sends (T-143 ⑥(f), 13④⑤⑦).

Both checks count each decoy in the new content and in the content before it: a value the base
already held (one a user committed on purpose) is not a new leak, one more of it is. Names are
content as well: a path, a tree entry and a commit's author or message are checked the same way.
Off (no scanner) they cost nothing; a new value with no match never reads its base."""

import functools
import logging
import re
import subprocess
from collections.abc import Callable
from pathlib import Path

from agent_dev.adapters import git_guard, git_store, honeytokens, role_execution, safe_write
from agent_dev.domain import honeytoken as ht
from agent_dev.domain.content import content_digest
from agent_dev.domain.errors import DomainError, ErrorCode
from agent_dev.scm.git_publish import git_dirty_paths

LOG = logging.getLogger(__name__)
SCAN_LIMIT = 512 * 1024 * 1024  # new bytes one check reads; more is refused, never half checked
BATCH = 16 * 1024 * 1024  # object bytes read from Git at a time; a larger object is read alone
LINK = "name only"  # not an object id: the key of folder and submodule entries
_OBJECT_ID = re.compile(r"[0-9a-f]{40}|[0-9a-f]{64}")


class _Budget:
    def __init__(self, message: str):
        self.left, self.message = SCAN_LIMIT, message

    def take(self, size: int) -> None:
        self.left -= size
        if self.left < 0:  # not a detection: no record, no rotation, no voided conversation (13⑦)
            raise DomainError(ErrorCode.POLICY_VIOLATION, self.message)


def _hits(scanner: ht.Scanner, data: bytes) -> list[ht.Hit]:
    """The first match of each decoy in ``data``."""
    return list(scanner.tally(data)[1].values())


def _added(scanner: ht.Scanner, new: bytes, base: Callable[[], bytes]) -> list[ht.Hit]:
    """A match of each decoy ``new`` holds more of than its base (read only when needed)."""
    now, first = scanner.tally(new)
    if not now:
        return []
    before = scanner.tally(base())[0]
    return [first[token] for token in now if now[token] > before[token]]


def _trip(hits: list[ht.Hit], stream: str, tool: str = "AI 도구", resume_ids: tuple[str, ...] = ()) -> None:
    hit = ht.chosen(hits)
    if hit is not None:
        honeytokens.record_trip(stream, hit.place, hit.generation, tuple(item for item in resume_ids if item))
        raise ht.HoneytokenTripped(hit, stream=stream, tool=tool)


def _read(reader: safe_write.Reader, relative: str, budget: _Budget) -> bytes | None:
    """A regular file's bytes, never through a link; None when gone or not a file. Its size is
    counted before it is read."""
    try:
        found = reader.open_regular(relative)
    except OSError:  # LinkInPath included: the role check refuses links already
        return None
    if found is None:
        return None
    stream, info = found
    with stream:
        budget.take(info.st_size)
        return stream.read()


def _git(root: Path, pin, arguments: list[str], data: bytes = b"") -> subprocess.CompletedProcess[bytes]:
    """A git on ``root``; one that could not run or ran out of time answers as a failed one (a
    publish is refused as unchecked, a role check reads the files without the commits)."""
    command = ["git", *git_guard.INTERNAL, "-C", str(root), *arguments]
    try:
        return subprocess.run(command, input=data, capture_output=True, timeout=300, check=False, env=git_guard.env(pin=pin))
    except (subprocess.TimeoutExpired, OSError) as exc:
        LOG.info("Honeytoken git check did not run: %s", type(exc).__name__)
        return subprocess.CompletedProcess(command, -1, b"", b"")


def _object(root: Path, pin, spec: str) -> bytes | None:
    done = _git(root, pin, ["cat-file", "blob", spec])
    return done.stdout if done.returncode == 0 else None


def _in_base(root: Path, pin, base: str, path: str) -> bytes | None:
    """``path``'s bytes in a publish's ``base``: None when the base has no such path, empty for a
    folder or a submodule there. A base Git cannot read refuses the publish unchecked, never read
    as an absent one (that would count a kept decoy as a new one)."""
    listed = _git(root, pin, ["--literal-pathspecs", "ls-tree", "-z", "--full-tree", base, "--", path])
    if listed.returncode != 0:
        raise DomainError(ErrorCode.POLICY_VIOLATION, ht.PUBLISH_UNCHECKED)
    for entry in listed.stdout.split(b"\0"):
        info, _tab, name = entry.partition(b"\t")
        if name != _name(path):
            continue
        kind, sha = info.split()[1:3]
        if kind != b"blob":
            return b""
        done = _git(root, pin, ["cat-file", "blob", sha.decode("ascii", "replace")])
        if done.returncode != 0:
            raise DomainError(ErrorCode.POLICY_VIOLATION, ht.PUBLISH_UNCHECKED)
        return done.stdout
    return None


def _name(relative: str) -> bytes:
    return relative.encode("utf-8", "surrogateescape")


# What a role changed -------------------------------------------------------------------


def changed_files(bindings, before, after, attempt_id: str, tool: str, resume_ids: tuple[str, ...] = ()) -> None:
    """Stop when the files this attempt changed (untracked ones and their names included) hold
    more of a decoy than before it: ``before`` and ``after`` are the role check's captures."""
    scanner = honeytokens.scanner()
    if scanner is None or not bindings:
        return
    budget, hits = _Budget(ht.CHANGED_TOO_LARGE), []
    for name, binding in bindings.items():
        old, new = before.get(name, {}), after.get(name, {})
        paths = sorted((p for p, value in new.items() if value is not None and old.get(p) != value), key=_by_folder)
        root = Path(binding["worktree"]).resolve()
        if binding.get("base_commit"):  # a commit the role made, then emptied in the worktree
            pin = git_store.pin(binding, name)
            start = functools.partial(_started, bindings, name, attempt_id, old)
            hits += _commits(scanner, root, pin, binding["base_commit"], ("HEAD",), (), budget, None, start)
        with safe_write.Reader(root) as reader:
            for relative in paths:
                if not old.get(relative):  # a new name: its own text counts too (13⑤)
                    hits += _hits(scanner, _name(relative))
                data = _read(reader, relative, budget)
                if data is None:
                    continue
                digest = old[relative][0] if old.get(relative) else None
                hits += _added(scanner, data, lambda r=relative, d=digest, n=name: _before(bindings, n, attempt_id, r, d))
    _trip(hits, "changed_file", tool, resume_ids)


def after_failure(bindings, before, attempt_id: str, tool: str, resume_ids: tuple[str, ...] = (),
                  again: bool = False) -> None:  # fmt: skip
    """A call that failed still wrote what it wrote: checked before a retry or another tool
    takes it as its start (a detection wins over the failure, ⑤-3). ``again``: a second call
    follows at once, so files that cannot be read stop it instead."""
    if not bindings or honeytokens.scanner() is None:
        return
    try:
        after = role_execution.capture(bindings)
    except DomainError:  # a link in the worktree: the next start's role check refuses it
        if again:
            raise
        return
    changed_files(bindings, before, after, attempt_id, tool, resume_ids)


def _started(bindings, name: str, attempt_id: str, old, relative: str) -> bytes | None:
    """What a committed path held before the attempt, as the worktree check measures it: None
    when it was not there (its name counts too)."""
    if not old.get(relative):  # a folder holding a file before it was there
        return b"" if any(path.startswith(f"{relative}/") for path in old) else None
    return _before(bindings, name, attempt_id, relative, old[relative][0])


def _by_folder(relative: str) -> tuple[str, str]:
    return relative.rpartition("/")[0], relative


def _before(bindings, name: str, attempt_id: str, relative: str, digest: str | None) -> bytes:
    """The bytes ``relative`` had before the attempt: from the attempt's baseline tree or the base
    commit, only when they are the bytes measured before it (a role may rewrite the baseline
    file); otherwise empty, so every match counts (13④)."""
    if digest is None:
        return b""
    binding = bindings[name]
    root, pin = Path(binding["worktree"]).resolve(), git_store.pin(binding, name)
    revisions = [_tree(bindings, name, attempt_id + suffix) for suffix in ("", "-session", "-repair")]
    for revision in [*revisions, binding.get("base_commit")]:
        data = _object(root, pin, f"{revision}:{relative}") if revision else None
        if data is not None and content_digest(data) == digest:
            return data
    return b""


def _tree(bindings, name: str, key: str) -> str | None:
    if not key:
        return None
    try:
        tree = (role_execution.load_baseline(bindings, key) or {})["trees"][name]
    except Exception as exc:  # noqa: BLE001 - a baseline file a role rewrote is no base (strict)
        LOG.info("Honeytoken baseline unread: %s", type(exc).__name__)
        return None
    return tree if isinstance(tree, str) and _OBJECT_ID.fullmatch(tree) else None


# What a publish sends ------------------------------------------------------------------


def before_publish(repository, pin, base: str, *, heads: tuple[str, ...] = ("HEAD",), also_not: tuple[str, ...] = (),
                   worktree: bool = True) -> None:  # fmt: skip
    """Stop a publish whose commits past ``base`` (``_commits``) or whose worktree changes (what
    the commit step adds) hold more of a decoy than ``base`` did."""
    scanner = honeytokens.scanner()
    if scanner is None:
        return
    root, budget = Path(repository), _Budget(ht.PUBLISH_TOO_LARGE)
    start = functools.partial(_in_base, root, pin, base)
    hits = _commits(scanner, root, pin, base, heads, also_not, budget, ht.PUBLISH_UNCHECKED, start)
    if worktree:
        with safe_write.Reader(root.resolve()) as reader:
            for relative in git_dirty_paths(root, pin):
                named = _hits(scanner, _name(relative))  # a name the base lacked counts (13⑤)
                if named and start(relative) is None:
                    hits += named
                data = _read(reader, relative, budget)
                if data is not None:
                    hits += _added(scanner, data, lambda r=relative: start(r) or b"")
    _trip(hits, "publish")


def _commits(scanner, root: Path, pin, base: str, heads, also_not, budget: _Budget, unchecked: str | None,
             start: Callable[[str], bytes | None]) -> list[ht.Hit]:  # fmt: skip
    """Matches in the commits ``heads`` hold past ``base`` and ``also_not``: each commit's own
    text (author, committer, message; no base) and every blob a commit put at a path, a later
    commit's removal included, against what ``start`` says the path held (a copy of a base blob
    at another path counts); a path ``start`` lacks (None) counts its name. Paths come NUL-separated from
    ``diff-tree``, so a name holding a newline is read whole. ``unchecked``: the refusal when Git
    cannot list them (None: nothing to add, a later check reads them)."""
    listed = _git(root, pin, ["rev-list", *heads, "--not", base, *also_not])
    commits = listed.stdout.decode("ascii", "replace").split() if listed.returncode == 0 else None
    diff = None
    if commits:
        stdin = "".join(f"{commit}\n" for commit in commits).encode()
        diff = _git(root, pin, ["diff-tree", "--stdin", "-r", "-t", "-z", "-m", "--root", "--no-renames", "--no-commit-id"], stdin)
    if commits is None or (diff is not None and diff.returncode != 0):
        if unchecked:
            raise DomainError(ErrorCode.POLICY_VIOLATION, unchecked)
        return []
    if not commits or diff is None:
        return []
    paths = _added_paths(diff.stdout)
    hits: list[ht.Hit] = []
    for path in paths.pop(LINK, []):  # a folder (an empty one too) or a submodule adds its name only
        named = _hits(scanner, _name(path))
        if named and start(path) is None:
            hits += named
    kinds = _kinds(root, pin, [*commits, *paths], unchecked)
    budget.take(sum(size for _kind, size in kinds.values()))
    for sha, data in _contents(root, pin, kinds, unchecked):
        if sha not in paths:  # a commit
            hits += _hits(scanner, data)
            continue
        for path in paths[sha]:
            named = _hits(scanner, _name(path))
            if named and start(path) is None:
                hits += named
            hits += _added(scanner, data, lambda p=path: start(p) or b"")
    return hits


def _added_paths(raw: bytes) -> dict[str, list[str]]:
    """{blob: [paths]} a ``diff-tree -r -t -z --raw`` listing adds or changes (no removal); the
    paths of folder and submodule entries under ``LINK``."""
    fields, found, index = raw.split(b"\0"), {}, 0
    while index < len(fields) - 1:
        header, path = fields[index], fields[index + 1]
        if not header.startswith(b":"):
            index += 1
            continue
        index += 2
        parts = header[1:].split()
        if len(parts) >= 5 and not parts[4].startswith(b"D"):  # a folder or a submodule: its name only
            key = LINK if parts[1] in (b"040000", b"160000") else parts[3].decode("ascii", "replace")
            found.setdefault(key, []).append(path.decode("utf-8", "surrogateescape"))
    return {sha: list(dict.fromkeys(names)) for sha, names in found.items()}


def _kinds(root: Path, pin, shas: list[str], unchecked: str | None) -> dict[str, tuple[str, int]]:
    """{sha: (type, size)} of the objects present; one Git lacks refuses a publish (``unchecked``)."""
    done = _git(root, pin, ["cat-file", "--batch-check"], "".join(f"{sha}\n" for sha in shas).encode())
    if done.returncode != 0:
        _unchecked(unchecked)
        return {}
    kinds = {}
    for line in done.stdout.decode("ascii", "replace").splitlines():
        parts = line.split()
        if len(parts) == 3 and parts[2].isdigit():
            kinds[parts[0]] = (parts[1], int(parts[2]))
    if set(shas) - set(kinds):  # "missing" (a partial clone): what a push could still send, unread
        _unchecked(unchecked)
    return kinds


def _unchecked(message: str | None) -> None:
    if message:
        raise DomainError(ErrorCode.POLICY_VIOLATION, message)


def _contents(root: Path, pin, kinds: dict[str, tuple[str, int]], unchecked: str | None):
    """(sha, raw bytes) of each object: small ones in batches of about ``BATCH`` bytes, a large
    one alone (never held twice)."""
    batch: list[str] = []
    size = 0
    for sha, (kind, length) in kinds.items():
        if length >= BATCH:
            done = _git(root, pin, ["cat-file", kind, sha])
            if done.returncode == 0:
                yield sha, done.stdout
            else:
                _unchecked(unchecked)
            continue
        batch.append(sha)
        size += length
        if size >= BATCH:
            yield from _batch(root, pin, batch, kinds, unchecked)
            batch, size = [], 0
    if batch:
        yield from _batch(root, pin, batch, kinds, unchecked)


def _batch(root: Path, pin, shas: list[str], kinds: dict[str, tuple[str, int]], unchecked: str | None):
    done = _git(root, pin, ["cat-file", "--batch"], "".join(f"{sha}\n" for sha in shas).encode())
    output, at = done.stdout, 0
    for sha in shas:
        header_end = output.find(b"\n", at)
        header = output[at:header_end].split() if header_end >= 0 else []
        length = kinds[sha][1]
        if done.returncode != 0 or len(header) != 3 or header[0].decode("ascii", "replace") != sha:
            _unchecked(unchecked)
            return
        start = header_end + 1
        yield sha, output[start : start + length]
        at = start + length + 1
