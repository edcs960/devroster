"""Git that DevRoster runs outside every isolation never runs a command a repository's settings name (T-160).

A role may have written the shared Git folder: its settings (fsmonitor, hooksPath, remotes) and its
hooks. Settings cannot be left unread as a whole, so each one that runs a program is overridden on
the command line, which wins over every settings file.

``INTERNAL`` goes on every git DevRoster runs for itself; ``ON_BEHALF`` on the add, commit, push
and fast-forward it runs for the user. Hooks are off there too: a hook runs the tests, linters and
hook-framework settings a role wrote, outside every isolation and with DevRoster's whole
environment (T-160 D1, decided again). ``WITH_HOOKS`` takes its place only when the project setting
"run the repository's hooks on publish" is on (repository_hooks.py). Each spreads right after
``"git"`` (tests/test_git_outside_audit.py checks every call).

``filters_off`` is the environment for a read DevRoster makes of a work tree a role wrote (status,
diff against it): every filter driver the settings name is emptied there, so no clean, smudge or
process command runs. Git still applies its own eol, ident and encoding conversions.

``NO_SUBMODULES`` goes right after ``status`` and every ``diff`` against a work tree: a submodule
folder holding its own repository (a role can make one at a path the base records as a submodule)
would otherwise get a git of its own there, which follows that repository's settings, filters
included (measured, Git 2.50.1). On the command line it wins over ``.gitmodules`` ``ignore=``;
``dirty`` still shows a submodule moved to another commit, which every guarded git names only
(``diff.submodule=short``): a patch of it would come from a git there too.
"""

import os
import re
import subprocess
import sys

from agent_dev.domain.errors import DomainError, ErrorCode


def _hooks_off():
    """A path under a device (or, on Windows, under the running program's file): no hook file can
    ever be found there, whatever the role writes. Never relative: git would read it from the top
    of the work tree, where a role writes. /dev/null measured on macOS (Git 2.50.1); Windows not yet."""
    if os.name != "nt":
        return os.devnull
    if not sys.executable or not os.path.isabs(sys.executable):
        raise RuntimeError("Python 실행 파일 경로를 알 수 없어 Git 훅을 끌 자리를 정하지 못했습니다.")
    return os.path.join(sys.executable, "no-hooks")


HOOKS_OFF = _hooks_off()

_EVERY = (
    "-c", "core.fsmonitor=false",  # never the program a role may have named
    "-c", "protocol.ext.allow=never",  # no transport runs a command
    "-c", "gc.auto=0", "-c", "maintenance.auto=false",  # no housekeeping started on the side
    # A submodule moved to another commit is named, never diffed by a git started in its folder
    # (diff.submodule=diff would, following that repository's diff.external; measured, T-160 PR-3a).
    "-c", "diff.submodule=short",
)  # fmt: skip
ON_BEHALF = (*_EVERY, "-c", f"core.hooksPath={HOOKS_OFF}")
INTERNAL = (*ON_BEHALF, "-c", "log.showSignature=false")
WITH_HOOKS = _EVERY

# Which repository, work tree, index or objects a git uses, or settings read in place of every
# file: never taken from the environment DevRoster started in (a hook or another tool's shell would
# send every internal git to its repository). A worktree's are set from its ``pin`` (git_store.Pin).
_LOCAL = (
    "GIT_DIR", "GIT_WORK_TREE", "GIT_COMMON_DIR", "GIT_INDEX_FILE", "GIT_OBJECT_DIRECTORY",
    "GIT_ALTERNATE_OBJECT_DIRECTORIES", "GIT_NAMESPACE", "GIT_PREFIX", "GIT_SHALLOW_FILE", "GIT_GRAFT_FILE",
    "GIT_IMPLICIT_WORK_TREE", "GIT_REPLACE_REF_BASE", "GIT_CONFIG", "GIT_ATTR_SOURCE",
)  # fmt: skip
_DROPPED = ("GIT_EXTERNAL_DIFF", "GIT_PAGER", *_LOCAL)


def env(base=None, internal=True, fetch_missing=False, pin=None):
    """The environment a guarded git runs with: ``base`` (default this process's), less the
    shell's diff and pager programs and with ext taken out of a protocol list the shell narrowed.
    Internal calls also take no optional lock (status never rewrites the index, so it runs no
    post-index-change) and read objects as stored: never swapped by a replace ref, never fetched
    from a promisor remote (whose uploadpack, sshCommand or gitProxy a role may have set; measured
    for status and diff --cached). ``fetch_missing`` keeps that fetch for a worktree add, which a
    partial clone needs (Git 2.44 or later honours the variable). ``pin`` (git_store.Pin) names the
    task worktree's own Git folders, so the git never reads the ``.git`` file a role may have
    replaced (T-160 PR-3c)."""
    environment = dict(os.environ if base is None else base)
    for key in _DROPPED:
        environment.pop(key, None)
    if pin is not None:
        environment.update(pin.variables())
    if "GIT_ALLOW_PROTOCOL" in environment:
        allowed = environment["GIT_ALLOW_PROTOCOL"].split(":")
        environment["GIT_ALLOW_PROTOCOL"] = ":".join(part for part in allowed if part and part != "ext")
    if internal:
        environment.update(GIT_OPTIONAL_LOCKS="0", GIT_NO_REPLACE_OBJECTS="1")
        if not fetch_missing:
            environment["GIT_NO_LAZY_FETCH"] = "1"
    return environment


def gh_env(base=None, pin=None):
    """The environment for ``gh``, which runs git itself (remote and branch lookups) where no
    command line reaches it: the guard environment plus INTERNAL's settings as entries a child git
    reads. They go after the shell's ``GIT_CONFIG_COUNT`` entries (a count git could not read is
    replaced) and, when the shell set ``GIT_CONFIG_PARAMETERS`` (read after those entries), at its
    end too, so they win over every settings file and every value the shell set."""
    return _appended(env(base, pin=pin), [setting.split("=", 1) for setting in INTERNAL[1::2]])


def _appended(environment, settings):
    """``environment`` with ``settings`` (key, value pairs) as entries every git it starts reads
    last: after the shell's ``GIT_CONFIG_COUNT`` entries (a count git could not read is replaced)
    and, when the shell set ``GIT_CONFIG_PARAMETERS`` (read after those entries), at its end too.
    A key may hold ``=`` (``-c`` would split it there)."""
    count = environment.get("GIT_CONFIG_COUNT", "0")
    start = int(count) if re.fullmatch(r"[0-9]+", count) else 0
    for offset, (key, value) in enumerate(settings):
        environment[f"GIT_CONFIG_KEY_{start + offset}"] = key
        environment[f"GIT_CONFIG_VALUE_{start + offset}"] = value
    environment["GIT_CONFIG_COUNT"] = str(start + len(settings))
    if environment.get("GIT_CONFIG_PARAMETERS"):
        quoted = " ".join(f"{_quoted(key)}={_quoted(value)}" for key, value in settings)
        environment["GIT_CONFIG_PARAMETERS"] += " " + quoted
    return environment


NO_SUBMODULES = "--ignore-submodules=dirty"
_DRIVER_KEYS = (b"clean", b"smudge", b"process", b"required")
FILTERS_UNREADABLE = "저장소 Git 설정을 읽지 못해 Git 필터를 끌 수 없습니다. 저장소 설정 파일을 확인해주세요."
_EMPTIED = (("clean", ""), ("smudge", ""), ("process", ""), ("required", "false"))


def filters_off(root, base=None, fetch_missing=False, pin=None):
    """The guard environment for a read of ``root``'s work tree, with every filter driver its
    settings name (all scopes, the shell's included) emptied: an empty command runs nothing, and
    ``required=false`` keeps git from failing for want of one (measured, Git 2.50.1; an empty
    ``process`` alone already keeps git from clean and smudge there, the other two are emptied in
    case a Git reads them otherwise). Every setting name is listed and sorted here, never matched
    by git: a pattern misses a driver with an empty name or one that is not UTF-8 (measured). Settings
    that cannot be listed stop the read: an unknown driver could still run. A submodule keeps its
    own settings: the read takes ``NO_SUBMODULES`` too, so git never runs there. With ``pin`` the
    settings listed here and those the read follows are the same folder's (T-160 PR-3c)."""
    environment = env(base, fetch_missing=fetch_missing, pin=pin)
    try:
        listed = subprocess.run(
            ["git", *INTERNAL, "-C", str(root), "config", "--name-only", "-z", "--list"],
            capture_output=True, env=environment, timeout=30, check=False,
        )  # fmt: skip
    except (OSError, subprocess.SubprocessError):
        listed = None
    if listed is None or listed.returncode != 0:
        raise DomainError(ErrorCode.POLICY_VIOLATION, FILTERS_UNREADABLE)
    drivers = set()
    for name in listed.stdout.split(b"\0"):
        section, _, rest = name.partition(b".")  # filter.<driver>.<key>: the driver may hold dots
        driver, dot, key = rest.rpartition(b".")
        if section.lower() == b"filter" and dot and key.lower() in _DRIVER_KEYS:
            drivers.add(driver.decode("utf-8", "surrogateescape"))  # back to the same bytes for git
    return _appended(environment, [(f"filter.{driver}.{key}", value) for driver in sorted(drivers) for key, value in _EMPTIED])


def _quoted(text):
    """Single-quoted the way git writes ``GIT_CONFIG_PARAMETERS``: a quote inside closes the
    quoting, is escaped and opens it again."""
    return "'" + text.replace("'", "'\\''") + "'"
