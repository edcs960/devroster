"""Where an isolated command may write, and the tool settings it runs with (T-108).

An isolated verification command does not write the home folder: files written there (shell
start-up, tool settings, caches whose code runs later) would run outside isolation later. Tool
caches and virtual environments go to a per-project folder instead, ``<cache root>/<key>``, that
only this project's isolated commands write. DevRoster keeps its own records about that folder
beside it (``.state``, ``.locks``, ``.fill``, ``.empty``), where isolated commands cannot write.

DevRoster itself works inside ``<key>`` only through a folder descriptor opened without following
links: an isolated command may have replaced anything in there with a link to a home file.
"""

from __future__ import annotations

import ctypes
import hashlib
import json
import logging
import os
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import time
from pathlib import Path

try:
    import pwd
except ImportError:  # Windows: no account database (and no isolation)
    pwd = None

from agent_dev.adapters import failure_log, path_overlap
from agent_dev.core.io import locked, replace_file
from agent_dev.domain import public_failure

CACHE_OVERRIDE = "DEVROSTER_SANDBOX_CACHE"  # tests and unusual setups: the cache root itself
FILL_SWITCH = "DEVROSTER_SANDBOX_FILL"  # "off": never copy the user's caches in (tests: not the developer's)
KEY_LENGTH = 16
STATE, LOCKS, FILL, EMPTY = ".state", ".locks", ".fill", ".empty"
# Tool caches and homes, each to its own folder under <key> (the value is that folder).
CACHE_FOLDERS = {
    "XDG_CACHE_HOME": "xdg-cache", "XDG_STATE_HOME": "xdg-state",
    "npm_config_cache": "npm", "npm_config_store_dir": "pnpm-store", "npm_config_devdir": "node-gyp",
    "electron_config_cache": "electron", "YARN_CACHE_FOLDER": "yarn", "YARN_GLOBAL_FOLDER": "yarn-global",
    "COREPACK_HOME": "corepack", "BUN_INSTALL_CACHE_DIR": "bun", "DENO_DIR": "deno",
    "PIP_CACHE_DIR": "pip", "UV_CACHE_DIR": "uv", "POETRY_CACHE_DIR": "pypoetry", "HATCH_CACHE_DIR": "hatch",
    "PRE_COMMIT_HOME": "pre-commit", "MPLCONFIGDIR": "matplotlib", "IPYTHONDIR": "ipython",
    "JUPYTER_RUNTIME_DIR": "jupyter-runtime",
    "GOMODCACHE": "go-mod", "GOCACHE": "go-build", "CARGO_HOME": "cargo",
    "GRADLE_USER_HOME": "gradle", "ANDROID_USER_HOME": "android", "COURSIER_CACHE": "coursier",
    "CLANG_MODULE_CACHE_PATH": "clang-modules", "NUGET_PACKAGES": "nuget", "NUGET_HTTP_CACHE_PATH": "nuget-http",
    "NUGET_PLUGINS_CACHE_PATH": "nuget-plugins", "DOTNET_CLI_HOME": "dotnet", "SE_CACHE_PATH": "selenium",
    "BUNDLE_USER_HOME": "bundle", "GEM_SPEC_CACHE": "gem-specs", "COMPOSER_CACHE_DIR": "composer",
    "CACHE_DIR": "find-cache-dir", "WORKON_HOME": "virtualenvs", "HATCH_DATA_DIR": "hatch-data",
    # Chrome/Chromium's crash reports: by default under the home's config, which is not written
    # inside, and a full Chromium then stops at start-up (crashpad: "--database is required", T-127)
    "BREAKPAD_DUMP_LOCATION": "chrome-crash",
}  # fmt: skip
FIXED = {
    "POETRY_VIRTUALENVS_IN_PROJECT": "true", "PIPENV_VENV_IN_PROJECT": "1",  # .venv in the worktree
    "NO_UPDATE_NOTIFIER": "1", "npm_config_update_notifier": "false",
    "YARN_DISABLE_SELF_UPDATE_CHECK": "true", "NEXT_TELEMETRY_DISABLED": "1",
}  # fmt: skip
OFFLINE = {  # only for a command without the network: use what the project cache holds
    "UV_OFFLINE": "1", "npm_config_prefer_offline": "true", "CARGO_NET_OFFLINE": "true",
    "YARN_ENABLE_OFFLINE_MODE": "1",
}  # fmt: skip
UNSET = ("BASH_ENV", "ENV")  # start-up files a shell would read
# The user's own settings these tools read from their (redirected) homes, linked read-only.
READ_LINKS = {
    "gradle": ("gradle.properties", "init.gradle", "init.gradle.kts", "init.d", "jdks"),
    "cargo": ("config.toml", "config"),
}
FOLDER_LINKS = {"init.d", "jdks"}
KEY = re.compile(r"[A-Za-z_][A-Za-z0-9_]*\Z")
# Writable places outside the home whose files run later (N8): Homebrew whole, the rest as listed.
OUTSIDE = (
    "/opt/homebrew", "/home/linuxbrew/.linuxbrew", "/Applications", "/Library/Frameworks/Python.framework",
    *(f"/usr/local/{name}" for name in ("bin", "sbin", "lib", "opt", "Cellar", "Caskroom", "Homebrew", "var",
                                         "etc", "share", "include", "Frameworks")),
)  # fmt: skip
SYSTEM_PARENTS = ("/", "/Volumes", "/mnt", "/media", "/tmp", "/private/tmp", "/private/var/folders", "/home", "/Users")
CLI_NAMES = ("claude", "codex", "gemini")
LINUX_PRIVATE = ("/tmp", "/dev/shm")  # mounted fresh inside the Linux isolation (sandbox_ipc.linux_args)


def cache_root(home: Path, environ=None, platform=None) -> Path:
    """The folder holding every project's isolation cache (outside DevRoster's backups)."""
    environ = os.environ if environ is None else environ
    if environ.get(CACHE_OVERRIDE):
        return Path(environ[CACHE_OVERRIDE])
    if (platform or sys.platform) == "darwin":
        return home / "Library" / "Caches" / "DevRoster" / "sandbox"
    return Path(environ.get("XDG_CACHE_HOME") or home / ".cache") / "devroster" / "sandbox"


def cache_key(anchor) -> str:
    return hashlib.sha256(os.path.realpath(anchor).encode("utf-8")).hexdigest()[:KEY_LENGTH]


def homes(home: Path, passwd_home=None) -> tuple:
    """The home folder as Python sees it and as the account database has it (they can differ)."""
    found = [os.path.realpath(home)]
    getuid, lookup = getattr(os, "getuid", None), getattr(pwd, "getpwuid", None)
    if passwd_home is None and lookup is not None and getuid is not None:
        try:
            passwd_home = lookup(getuid()).pw_dir
        except KeyError:
            passwd_home = None
    if passwd_home:
        found.append(os.path.realpath(passwd_home))
    return tuple(dict.fromkeys(found))


def _writable(path) -> bool:
    return os.path.exists(path) and os.access(path, os.W_OK)


def _outside(path, home_list) -> bool:
    return not any(Path(path).is_relative_to(h) for h in home_list)


def outside_home(home_list, environ=None, bindings=(), keep=()) -> tuple:
    """Writable places outside the home whose files run later outside isolation (§4.4).

    ``keep`` are folders that must stay open (the temporary folder, the cache key): a binding's
    parent holding one of them is left out (the binding itself stays protected)."""
    environ = os.environ if environ is None else environ
    places = [p for p in OUTSIDE if _writable(p)]
    user = environ.get("USER") or ""
    if user and _writable(f"/private/var/tmp/_bazel_{user}"):
        places.append(f"/private/var/tmp/_bazel_{user}")
    places += [p for p in (sys.prefix, sys.base_prefix, str(Path(__file__).resolve().parents[2])) if _writable(p)]
    for name in CLI_NAMES:
        found = shutil.which(name, path=environ.get("PATH"))
        if found and _writable(os.path.dirname(os.path.realpath(found))):
            places.append(os.path.dirname(os.path.realpath(found)))
    places += [p for p in (environ.get("PATH") or "").split(os.pathsep) if p and os.path.isabs(p) and _writable(p)]
    # Repositories outside the home: their neighbours (other repositories, their hooks and
    # virtual environments) are not this task's to write (N3). A system folder keeps only the binding.
    for binding in bindings:
        parent = os.path.dirname(os.path.realpath(binding))
        if parent not in SYSTEM_PARENTS and not any(Path(k).is_relative_to(parent) for k in keep if k):
            places.append(parent)
    real = (os.path.realpath(p) for p in places)
    return tuple(dict.fromkeys(p for p in real if _outside(p, home_list) and p != "/"))


# ---- the environment an isolated command runs with -------------------------------------------


def _inside(value, folders) -> bool:
    try:
        real = Path(os.path.realpath(value))
    except (OSError, ValueError):
        return False
    return any(real.is_relative_to(folder) for folder in folders if folder)


def _go_proxy(env, home: Path, platform) -> str:
    if env.get("GOPROXY"):
        return env["GOPROXY"]
    settings = home / ("Library/Application Support/go/env" if platform == "darwin" else ".config/go/env")
    try:
        for line in settings.read_text(encoding="utf-8").splitlines():
            if line.startswith("GOPROXY="):
                return line.split("=", 1)[1].strip()
    except OSError:
        pass
    return "https://proxy.golang.org,direct"


def environment(cache: str, env, *, home: Path, network: bool, keep=(), platform=None) -> tuple:
    """(variables to set, places outside the home a command value pointed to). A value the command
    already has wins only when it points into what the command may write anyway (``keep``)."""
    platform = platform or sys.platform
    keep = (*keep, cache)
    values, elsewhere = {}, []
    for name, folder in CACHE_FOLDERS.items():
        current = env.get(name)
        if current and _inside(current, keep):
            continue
        real = os.path.realpath(current) if current and os.path.isabs(current) else ""
        # Linux: the isolation has its own /tmp and /dev/shm, so a value there never reaches the
        # host; protecting the host's would bind it back over the private one (Codex review, T-127)
        if real and not (platform.startswith("linux") and any(Path(x).is_relative_to(p) for x in (os.path.normpath(current), real)
                                                                for p in LINUX_PRIVATE)):  # fmt: skip
            elsewhere.append(real)
        values[name] = os.path.join(cache, folder)
    values["JULIA_DEPOT_PATH"] = os.path.join(cache, "julia") + os.pathsep  # the default depot read after it
    values.update(FIXED)
    if platform.startswith("linux"):
        values["UV_LINK_MODE"] = "copy"  # never a hard link into a shared cache
    if not network:
        values.update(OFFLINE)
    caches = home / ".gradle" / "caches"
    if caches.is_dir() and "GRADLE_RO_DEP_CACHE" not in env:
        values["GRADLE_RO_DEP_CACHE"] = str(caches)
    maven = f"-Dmaven.repo.local={os.path.join(cache, 'm2')}"
    if (home / ".m2" / "repository").is_dir():
        maven += f" -Dmaven.repo.local.tail={home / '.m2' / 'repository'}"
    if not any(ch.isspace() for ch in maven):  # MAVEN_OPTS is split at spaces: such paths are left out
        values["MAVEN_OPTS"] = f"{env['MAVEN_OPTS']} {maven}" if env.get("MAVEN_OPTS") else maven
    modules = home / "go" / "pkg" / "mod" / "cache" / "download"
    if modules.is_dir():
        values["GOPROXY"] = f"{modules.as_uri()},{_go_proxy(env, home, platform)}"
    for name, value in values.items():
        if not KEY.match(name) or "\0" in value:
            raise ValueError(name)
    return values, tuple(dict.fromkeys(elsewhere))


def darwin_prefix(values, unset=()) -> list:
    """``env`` sets the variables, ``sh`` then runs the program as an argument: a program path
    holding ``=`` would be read by ``env`` as one more variable (N5). A non-interactive sh reads no
    start-up file, and the two variables that would make it read one are removed."""
    unset = [part for name in (*UNSET, *unset) for part in ("-u", name)]
    return ["/usr/bin/env", *unset, *(f"{k}={v}" for k, v in values.items()), "/bin/sh", "-c", 'exec "$@"', "sh"]


def bwrap_env(values, unset=()) -> list:
    return [*(part for name in (*UNSET, *unset) for part in ("--unsetenv", name)),
            *(part for k, v in values.items() for part in ("--setenv", k, v))]  # fmt: skip


# ---- the cache folder: made by DevRoster, outside isolation ------------------------------------


def link_paths(cache: str) -> tuple:
    """The read-only links (paths inside <key>), fixed against change from inside."""
    return tuple(os.path.join(cache, folder, name) for folder, names in READ_LINKS.items() for name in names)


def link_source(home: Path, link: str) -> Path:
    folder, name = Path(link).parent.name, Path(link).name
    return home / f".{folder}" / name


PREPARE_FAILED = "캐시 폴더를 준비하지 못함"


class CacheChanged(Exception):
    """<key> is not what DevRoster made: a link or another owner where a folder should be."""


def _changed(exc: CacheChanged, what: str) -> str:
    """Its Korean text for the user; a system error behind it (``from exc``) to the masked log."""
    if exc.__cause__ is not None:
        failure_log.log(logging.getLogger(__name__), logging.WARNING, what, exc)
    return str(exc)


def _open_folder(path, dir_fd=None) -> int:
    flags = os.O_RDONLY | getattr(os, "O_DIRECTORY", 0) | getattr(os, "O_NOFOLLOW", 0)
    try:
        return os.open(path, flags, dir_fd=dir_fd)
    except OSError as exc:
        raise CacheChanged(public_failure.describe(exc, subject=str(path))) from exc


def _check_owner(fd) -> None:
    getuid = getattr(os, "getuid", None)
    if getuid is not None and os.fstat(fd).st_uid != getuid():
        raise CacheChanged("소유자가 다름")


def _skeleton(folder: Path, home: Path, linux: bool) -> None:
    """The read-only links: macOS a link to the user's own file, Linux a placeholder the real file
    is bound over at run time (a link would let bwrap follow it)."""
    for sub, names in READ_LINKS.items():
        (folder / sub).mkdir()
        for name in names:
            target = folder / sub / name
            if linux:
                if name in FOLDER_LINKS:
                    target.mkdir()
                else:
                    target.touch()
            else:
                target.symlink_to(link_source(home, str(target)))


def _check_skeleton(fd, home: Path, linux: bool, cache: str) -> None:
    for sub, names in READ_LINKS.items():
        sub_fd = _open_folder(sub, dir_fd=fd)
        try:
            _check_owner(sub_fd)
            for name in names:
                try:
                    info = os.lstat(name, dir_fd=sub_fd)
                except FileNotFoundError:
                    raise CacheChanged(f"{sub}/{name} 없음") from None
                if linux:
                    expected = (name in FOLDER_LINKS and _is_dir(info)) or (name not in FOLDER_LINKS and _is_file(info))
                    if not expected:
                        raise CacheChanged(f"{sub}/{name}")
                elif not _is_link(info) or os.readlink(name, dir_fd=sub_fd) != str(
                    link_source(home, os.path.join(cache, sub, name))
                ):
                    raise CacheChanged(f"{sub}/{name}")
        finally:
            os.close(sub_fd)


def _is_dir(info) -> bool:
    return stat.S_ISDIR(info.st_mode)


def _is_file(info) -> bool:
    return stat.S_ISREG(info.st_mode)


def _is_link(info) -> bool:
    return stat.S_ISLNK(info.st_mode)


def prepare(cache: str, home: Path, *, platform=None, environ=None, protected=()) -> tuple:
    """(why not, note): make <key> if it is missing, check it is still what DevRoster made, and
    fill tool caches the user has that it does not have yet (copies of the user's own). Runs
    outside isolation, before the command is wrapped; ``why`` is "" when the command may run.
    A user cache holding a ``protected`` path (or inside one) is not copied: the copy would show
    what the isolation hides there (T-197)."""
    platform = platform or sys.platform
    linux = platform.startswith("linux")
    folder = Path(cache)
    root = folder.parent
    try:
        for name in (STATE, LOCKS, FILL, EMPTY):
            (root / name).mkdir(parents=True, exist_ok=True)
        with locked(root / LOCKS / folder.name, timeout=LOCK_TIMEOUT):
            state = _read_state(root, folder.name)
            if not os.path.lexists(folder):
                made = Path(tempfile.mkdtemp(prefix=f"{folder.name}-", dir=root / FILL))
                try:
                    _skeleton(made, home, linux)
                    os.rename(made, folder)
                except OSError:
                    shutil.rmtree(made, ignore_errors=True)
                    raise
                state = {"made": time.time(), "links": list(link_paths(cache)), "filled": {}}
                _write_state(root, folder.name, state)
            fd = _open_folder(cache)
            try:
                _check_owner(fd)
                _check_skeleton(fd, home, linux, cache)
                test = path_overlap.overlap_test(protected)
                if _stale_copy(state, cache, home, environ, platform, test):
                    return STALE_COPY, ""  # copied before the path was protected: the copy shows it (T-197)
                if "made" not in state:  # the record was lost with no copy left: a new one
                    state = {"made": time.time(), "links": list(link_paths(cache)), "filled": {}}
                    _write_state(root, folder.name, state)
                if not isinstance(state.get("filled"), dict):
                    state["filled"] = {}
                # A user cache left out as it holds or lies in a protected path: recorded before the tool makes
                # its own cache there from inside, or that would be taken for an old copy (T-197).
                hidden = [(source, place) for _, source, place in _fill_rows(home, os.environ if environ is None else environ, platform)
                          if place not in state["filled"] and not os.path.lexists(os.path.join(cache, place)) and _overlaps(source, test)]  # fmt: skip
                for source, place in hidden:
                    state["filled"][place] = {"source": str(source), "skipped": "가린 경로와 겹침", "at": time.time()}
                if hidden:
                    _write_state(root, folder.name, state)
                # Each source (a real folder, not a link) by its real path, once: what is checked is what is copied and recorded
                sources = [(tool, Path(os.path.realpath(source)), place) for tool, source, place in fill_sources(home, environ, platform)
                           if _own_folder(source)]  # a link as the cache itself: never followed and copied
                sources = [row for row in sources if not _overlaps(row[1], test)]
                note = _fill(fd, root, folder.name, state, sources, platform)
            finally:
                os.close(fd)
    except CacheChanged as exc:
        return _changed(exc, "sandbox cache prepare refused"), ""
    except TimeoutError:
        return f"{PREPARE_FAILED}: 다른 실행이 캐시를 채우는 중", ""
    except OSError as exc:
        return failure_log.public_text(exc, subject=PREPARE_FAILED, what="sandbox cache prepare failed"), ""
    return "", note


def _read_state(root: Path, key: str) -> dict:
    try:
        value = json.loads((root / STATE / f"{key}.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return value if isinstance(value, dict) else {}


def _write_state(root: Path, key: str, value) -> None:
    target = root / STATE / f"{key}.json"
    temporary = target.with_suffix(".tmp")
    temporary.write_text(json.dumps(value, ensure_ascii=False), encoding="utf-8")
    replace_file(temporary, target)


# ---- filling it from the user's own caches (D18) ------------------------------------------------

TOOL_LIMIT = 1 << 30  # real copies (not clones): per tool
TOTAL_LIMIT = 3 << 30
FILE_LIMIT = 200_000
COPY_TIMEOUT = 300
FILL_BUDGET = 180.0  # seconds of filling per command; what is left is filled by the next one
LOCK_TIMEOUT = FILL_BUDGET + COPY_TIMEOUT + 60


STALE_COPY = ("프로젝트 격리 캐시에 지금은 격리 안에서 가리는 파일을 담았을 수 있는 사용자 캐시 사본이 있어 실행하지 않음 — "
              "프로젝트 격리 캐시를 비운 뒤(devroster worktree cache-clear --apply) 다시 실행하세요")


_NO_ENTRY = object()  # a place never recorded (JSON null is a damaged entry)


def _stale_copy(state: dict, cache: str, home: Path, environ, platform, test) -> bool:
    """A copy in <key> of a user cache that holds (or lies in) a protected path, whether copying is
    on now or not. Every copy record (finished or started) is checked by where its source really
    was, whether its place is still there or not (a copy moved inside <key> keeps what it holds);
    a copy recorded without that (an earlier version) is refused until the cache is cleared. With
    the whole record, or a place's own entry, damaged, where the copy came from is not known:
    refused while it is there. A place with no entry is the project's own cache unless the user
    cache copied there now is protected (the record is written whole, never from inside, T-197)."""
    rows = _fill_rows(home, os.environ if environ is None else environ, platform)
    filled = state.get("filled") if "made" in state else None
    if not isinstance(filled, dict):
        return any(os.path.lexists(os.path.join(cache, place)) for _, _, place in rows)
    for _, source, place in rows:
        row, there = filled.get(place, _NO_ENTRY), os.path.lexists(os.path.join(cache, place))
        damaged = row is not _NO_ENTRY and not (isinstance(row, dict) and isinstance(row.get("source"), str)
                                           and (row.get("skipped") or row.get("method") or row.get("pending")))  # fmt: skip
        if (row is _NO_ENTRY and there and _overlaps(source, test)) or (damaged and (there or _overlaps(source, test))):
            return True
    copies = [row for row in filled.values() if isinstance(row, dict) and (row.get("method") or row.get("pending"))]
    return any(not (isinstance(row.get("real"), str) and os.path.isabs(row["real"])) or any(_overlaps(row.get(key), test) for key in ("real", "source"))
               for row in copies)  # fmt: skip


def _overlaps(source, test) -> bool:
    """``source`` (its real path) is, lies in or holds a protected path (``path_overlap.overlap_test``)."""
    if not isinstance(source, (str, os.PathLike)) or not str(source):
        return False
    return test(os.path.realpath(source))


def fill_sources(home: Path, environ=None, platform=None) -> list:
    """(tool, user cache, place under <key>) for the caches a tool reads without the network.
    pip is left out (no index without the network); Gradle dependencies, Maven and Go modules are
    read from the user's own caches directly (environment())."""
    environ = os.environ if environ is None else environ
    if environ.get(FILL_SWITCH) == "off":
        return []
    return _fill_rows(home, environ, platform)


def _fill_rows(home: Path, environ, platform) -> list:
    mac = (platform or sys.platform) == "darwin"
    caches = home / ("Library/Caches" if mac else ".cache")
    rows = [
        ("uv", Path(environ.get("UV_CACHE_DIR") or home / ".cache" / "uv"), "uv"),
        ("npm", home / ".npm" / "_cacache", "npm/_cacache"),
        ("pnpm", home / ("Library/pnpm/store" if mac else ".local/share/pnpm/store"), "pnpm-store"),
        ("yarn", caches / ("Yarn" if mac else "yarn"), "yarn"),
        ("corepack", home / ".cache" / "node" / "corepack", "corepack"),
        ("cargo", home / ".cargo" / "registry", "cargo/registry"),
        ("cargo", home / ".cargo" / "git", "cargo/git"),
        ("Gradle 래퍼", home / ".gradle" / "wrapper" / "dists", "gradle/wrapper/dists"),
        ("poetry", caches / "pypoetry" / "cache", "pypoetry/cache"),
        ("poetry", caches / "pypoetry" / "artifacts", "pypoetry/artifacts"),
        ("bun", home / ".bun" / "install" / "cache", "bun"),
        ("deno", caches / "deno", "deno"),
        ("NuGet", home / ".nuget" / "packages", "nuget"),
    ]
    return rows


# Folders whose entries are looked at for links leading out of the home (and how deep).
# Riskiest first; each folder has its own budget, so a large one never hides the next (N-2).
OUTBOUND_SCAN = {"Library/LaunchAgents": 1, ".local/bin": 1, ".gradle": 1, ".cargo": 1, ".m2": 1, "go": 1, "": 1,
                 ".config": 2, ".local": 1, ".local/share": 2, "Library/Application Support": 2}  # fmt: skip
OUTBOUND_LIMIT = 1000  # entries looked at in each folder
SHARED = ("/dev", "/tmp", "/private/tmp", "/var/tmp", "/private/var/tmp")  # never denied as a whole


def user_sources(home: Path, environ=None, platform=None) -> list:
    """The user's own places the isolated command's tools reach through DevRoster: the read-only
    links, the read-only caches and the caches copied in."""
    environ = os.environ if environ is None else environ
    places = [link_source(home, link) for link in link_paths(os.path.join(os.sep, "k"))]
    places += [home / ".gradle" / "caches", home / ".m2" / "repository", home / "go/pkg/mod/cache/download"]
    return places + [source for _, source, _ in _fill_rows(home, environ, platform)]


def outbound(home_list, home: Path, environ=None, platform=None, keep=()) -> tuple:
    """Entries of the home that lead outside it: the home is not written, but a link in it (dotfiles
    kept on another disk, a tool folder moved away) would take a write elsewhere. The paths are
    given as found, so the caller keeps every link on the way in place too, not only where it
    ends (Z1). The usual folders are looked at to a small depth; the tools' own places always."""
    found = []
    for relative, depth in OUTBOUND_SCAN.items():
        seen, folders = 0, [(str(home / relative) if relative else str(home), 1)]
        while folders and seen < OUTBOUND_LIMIT:
            folder, level = folders.pop()
            try:
                with os.scandir(folder) as entries:
                    for entry in entries:
                        seen += 1
                        if entry.is_symlink():
                            found.append(entry.path)
                        elif level < depth and entry.is_dir(follow_symlinks=False):
                            folders.append((entry.path, level + 1))
                        if seen >= OUTBOUND_LIMIT:
                            break
            except OSError:
                continue
    found += [str(p) for p in user_sources(home, environ, platform)]
    wide = [os.path.realpath(k) for k in keep if k]
    return tuple(dict.fromkeys(
        p for p in found if _outside(real := os.path.realpath(p), home_list) and _deniable(real, wide)
    ))  # fmt: skip


def _deniable(path: str, keep) -> bool:
    """A place a link leads to that may be denied: not /dev/null (a history file linked there), not
    a shared temporary folder as a whole, not a top folder, not one holding a worktree or the cache."""
    if len(Path(path).parts) <= 2 or path in SHARED or Path(path).is_relative_to("/dev"):
        return False
    if os.path.exists(path) and not (os.path.isdir(path) or os.path.isfile(path)):
        return False  # a device or a socket
    return not any(Path(k).is_relative_to(path) for k in keep)


def _size(source: Path) -> tuple:
    total, count = 0, 0
    for folder, _, files in os.walk(source):
        for name in files:
            count += 1
            try:
                total += os.lstat(os.path.join(folder, name)).st_size
            except OSError:
                pass
            if count > FILE_LIMIT:
                return total, count
    return total, count


CLONE_NOFOLLOW = 0x0001


def _clone(source: Path, target: Path) -> bool:
    """macOS clonefile(2) of the whole tree: it fails (nothing made) where the file system cannot
    clone, unlike ``cp -c`` that silently copies in full (T-111). False where it is not there."""
    try:
        function = ctypes.CDLL(None, use_errno=True).clonefile
    except (OSError, AttributeError):
        return False
    return function(os.fsencode(str(source)), os.fsencode(str(target)), CLONE_NOFOLLOW) == 0


def _copy(source: Path, target: Path, platform, budget) -> tuple:
    """(method, bytes counted against the budget) or raises OSError. Links stay links (-R), and
    nothing is ever a hard link to the user's cache: a write inside isolation would reach it."""
    env = {"PATH": "/usr/bin:/bin"}
    same_disk = os.stat(source).st_dev == os.stat(target.parent).st_dev
    if platform == "darwin" and same_disk:  # a real clone or nothing: a full copy is counted below
        if _clone(source, target):
            return "복제", 0
        shutil.rmtree(target, ignore_errors=True)
    elif platform != "darwin":
        done = subprocess.run(["cp", "--reflink=always", "-R", str(source), str(target)], env=env,
                              capture_output=True, timeout=COPY_TIMEOUT, check=False)  # fmt: skip
        if done.returncode == 0:
            return "복제", 0
        shutil.rmtree(target, ignore_errors=True)
    size, count = _size(source)
    if size > TOOL_LIMIT or count > FILE_LIMIT:
        raise public_failure.Refusal("1GiB 또는 파일 20만 개 넘음")
    if size > budget:
        raise public_failure.Refusal("합계 3GiB 넘음")
    if shutil.disk_usage(target.parent).free < 2 * size:
        raise public_failure.Refusal("남은 디스크 부족")
    done = subprocess.run(["cp", "-R", str(source), str(target)], env=env, capture_output=True,
                          timeout=COPY_TIMEOUT, check=False)  # fmt: skip
    if done.returncode != 0:
        shutil.rmtree(target, ignore_errors=True)
        raise public_failure.Refusal("복사 실패")
    return "복사", size


def _own_folder(path: Path) -> bool:
    try:
        info = os.lstat(path)
    except OSError:
        return False
    getuid = getattr(os, "getuid", None)
    return stat.S_ISDIR(info.st_mode) and (getuid is None or info.st_uid == getuid())


def _fill(fd, root: Path, key: str, state: dict, sources, platform) -> str:
    """Copy each user cache <key> has not had yet into .fill, then rename it in place by the
    folder descriptor (never through a path an isolated command could have made a link)."""
    filled = state.setdefault("filled", {})
    done, started, budget = [], time.monotonic(), TOTAL_LIMIT
    for tool, source, place in sources:
        if place in filled or not _own_folder(source):
            continue
        if time.monotonic() - started > FILL_BUDGET:
            done.append((tool, "다음 실행에"))
            continue
        if _kept(fd, place):  # the project's own cache, filled by an earlier run: never pushed aside
            filled[place] = {"source": str(source), "skipped": "이미 있음", "at": time.time()}
            continue
        work = Path(tempfile.mkdtemp(prefix=f"{key}-", dir=root / FILL))
        try:
            method, used = _copy(source, work / "copy", platform, budget)
            budget -= used
            # Recorded before the copy is in place, with where it really came from: a run stopped
            # between the two still leaves the record a later protected path is checked against (T-197).
            filled[place] = {"source": str(source), "real": os.path.realpath(source), "pending": True, "at": time.time()}
            _write_state(root, key, state)
            _put(fd, place, work / "copy")
            filled[place] = {**filled[place], "pending": False, "method": method}
            done.append((tool, method))
        except (OSError, subprocess.SubprocessError, CacheChanged) as exc:
            what = "sandbox cache fill skipped"
            why = _changed(exc, what) if isinstance(exc, CacheChanged) else failure_log.public_text(exc, subject="복사하지 못함", what=what)
            filled[place] = {"source": str(source), "skipped": why, "at": time.time()}
            done.append((tool, f"건너뜀({why})"))
        finally:
            shutil.rmtree(work, ignore_errors=True)
    if not done:
        return ""
    _write_state(root, key, state)
    seconds = round(time.monotonic() - started)
    names = "·".join(dict.fromkeys(f"{tool} {how}" for tool, how in done))
    return f"[격리 캐시 준비: {names}({seconds}초)]"


def _kept(fd, place: str) -> bool:
    """<key>/<place> is already a real folder of this user (checked by descriptor, never followed)."""
    parts, opened = place.split("/"), [fd]
    try:
        for part in parts[:-1]:
            opened.append(_open_folder(part, dir_fd=opened[-1]))
        info = os.lstat(parts[-1], dir_fd=opened[-1])
    except (OSError, CacheChanged):
        return False
    finally:
        for item in opened[1:]:
            os.close(item)
    getuid = getattr(os, "getuid", None)
    return stat.S_ISDIR(info.st_mode) and (getuid is None or info.st_uid == getuid())


def _put(fd, place: str, source: Path) -> None:
    """Rename ``source`` to <key>/<place>, making the folders on the way, all by descriptor. What an
    isolated command left at that name first is moved aside, not followed."""
    parts = place.split("/")
    opened = [fd]
    try:
        for part in parts[:-1]:
            try:
                os.mkdir(part, dir_fd=opened[-1])
            except FileExistsError:
                pass
            opened.append(_open_folder(part, dir_fd=opened[-1]))
        parent, leaf = opened[-1], parts[-1]
        try:
            os.lstat(leaf, dir_fd=parent)
            os.rename(leaf, f".discarded-{os.urandom(6).hex()}", src_dir_fd=parent, dst_dir_fd=parent)
        except FileNotFoundError:
            pass
        os.rename(source, leaf, dst_dir_fd=parent)
    finally:
        for item in opened[1:]:
            os.close(item)


# ---- clearing it -------------------------------------------------------------------------------


def clear(cache: str) -> dict:
    """Remove <key> and its record so the next isolated command makes and fills it again. Refused
    where removing a tree could follow a link planted inside it."""
    folder, root = Path(cache), Path(cache).parent
    if not shutil.rmtree.avoids_symlink_attacks:
        raise public_failure.Refusal("이 컴퓨터에서는 안전하게 지울 수 없습니다. 폴더를 직접 지우세요: " + cache)
    if not os.path.lexists(folder):
        return {"cache": cache, "cleared": False}
    (root / FILL).mkdir(parents=True, exist_ok=True)
    with locked(root / LOCKS / folder.name):
        if os.path.islink(folder) or not os.path.isdir(folder):
            raise public_failure.Refusal("캐시 폴더가 폴더가 아닙니다(링크 등). 직접 확인하세요: " + cache)
        trash = root / FILL / f"trash-{folder.name}-{os.urandom(6).hex()}"
        os.rename(folder, trash)  # first: stopped before the record goes, the copies are gone already (T-197)
        (root / STATE / f"{folder.name}.json").unlink(missing_ok=True)
        _remove(trash)
    return {"cache": cache, "cleared": True}


def remove_tree(tree) -> None:
    """Remove a tree DevRoster made, never following a link (the project's temporary folder too)."""
    _remove(Path(tree))


def _remove(tree: Path) -> None:
    """Remove a tree some tools leave read-only (Go's module cache): every folder is first made
    writable for its owner through its own descriptor (fwalk never follows a link), then removed
    (rmtree does not follow links either)."""
    walk, change = getattr(os, "fwalk", None), getattr(os, "fchmod", None)  # not on Windows (no isolation)
    if walk is not None and change is not None:
        for _, _, _, folder_fd in walk(tree):
            change(folder_fd, stat.S_IRWXU)
    shutil.rmtree(tree)


# ---- MCP servers' caches (T-125 1b) ------------------------------------------------------------
#
# An MCP server's cache is one per connection (``cache_key`` of
# ``<config root>/mcp/<connection id>``), so no two servers share files. Its key cannot be found again
# from the workspace alone: it is recorded under the workspace's own key in the cache root's
# ``.state`` (hidden inside the isolation, like the locks) once the server holds its cache
# (sandbox_cache_use.``hold_shared(then=...)``), so a clear that removed it and forgot the key while the server waited
# records it again when that server starts. Only well-formed keys are read back, so a damaged record
# never names another folder.

MCP_KEY = re.compile(rf"[0-9a-f]{{{KEY_LENGTH}}}")
RECORD_WAIT = 10.0  # a record is read and written in a moment


def mcp_anchor(config_root, connection_id) -> Path:
    """What one connection's cache key is made from (never a folder that is made)."""
    return Path(config_root) / "mcp" / str(connection_id)


def mcp_record(root, workspace_key) -> str:
    """Where a workspace's MCP cache keys are recorded ("" without a cache root or key)."""
    if not root or not MCP_KEY.fullmatch(str(workspace_key or "")):
        return ""
    return os.path.join(str(root), STATE, f"{workspace_key}.mcp.json")


def mcp_keys(record) -> list[str]:
    """The recorded keys: none when there is no record yet, OSError when it cannot be read (never
    taken as empty: a write would drop the others' keys, a clear would miss their servers)."""
    try:
        data = json.loads(Path(record).read_text(encoding="utf-8"))
    except FileNotFoundError:
        return []
    except (OSError, ValueError) as exc:
        raise public_failure.Refusal(f"MCP 격리 캐시 기록을 읽지 못했습니다(지우면 다시 만듭니다): {record}") from exc
    if not isinstance(data, list):
        raise public_failure.Refusal(f"MCP 격리 캐시 기록을 읽지 못했습니다(지우면 다시 만듭니다): {record}")
    return sorted({k for k in data if isinstance(k, str) and MCP_KEY.fullmatch(k)})


def mcp_record_held(record):
    """The record's lock held (a ``with`` block): a server records its key and a clear reads the keys
    and takes their caches under it, so no server starts unseen in between."""
    path = Path(record)
    lock = path.parent.parent / LOCKS / f"{path.name}.lock"
    lock.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    return locked(lock, timeout=RECORD_WAIT)


def note_mcp(record, key) -> None:
    """Add ``key`` (OSError when it cannot be read or written)."""
    if not MCP_KEY.fullmatch(str(key)):
        raise public_failure.Refusal(f"MCP 격리 캐시 키 형식이 아닙니다: {key}")
    _change_record(record, lambda found: found | {key})


def forget_mcp(record, gone) -> None:
    """Remove the keys of caches that were cleared."""
    _change_record(record, lambda found: found - set(gone))


def _change_record(record, how) -> None:
    path = Path(record)
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    with mcp_record_held(path):
        found = set(mcp_keys(path))
        after = how(found)
        if after == found:
            return
        draft = path.with_name(f".{path.name}.{os.urandom(6).hex()}.draft")
        try:
            draft.write_text(json.dumps(sorted(after)), encoding="utf-8")
            replace_file(draft, path)
        finally:
            draft.unlink(missing_ok=True)
