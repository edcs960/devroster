"""What a stdio MCP launch really runs, by content (T-114).

The confirmed launch covers the resolved executable's bytes and the bytes of script files given
as arguments (``node server.js``): a binary or script replaced at the same path asks again. The
measurement taken right before a launch is never cached and checks that the file did not change
while it was read; the cached one is for listing screens only.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import sys
import tomllib
from collections import Counter
from pathlib import Path

from agent_dev.domain.launch_grammar import DOT_PACKAGE, package_dot, python_safe_path, uv_script
from agent_dev.domain.launch_policy import (
    AUTO_CONFIG,
    FILE_OPTIONS,
    INTERPRETERS,
    REMOTE_MODULE,
    bun_config,
    entry_word,
    interpreter_files,
    local_path,
    option_name,
    program_name,
    python_parts,
    workdir,
)

SCRIPT_SUFFIXES = (".js", ".mjs", ".cjs", ".ts", ".mts", ".cts", ".jsx", ".tsx", ".py", ".sh", ".rb", ".pl", ".php")
NODE_TRIES = ("", ".js", ".json", ".node")  # what require() adds to a path, in order
MAX_SCRIPTS = 8
MAX_SCRIPT_BYTES = 10 * 1024 * 1024
MAX_EXECUTABLE_BYTES = 1024 * 1024 * 1024
_CACHE: dict = {}


def resolve(root, program: str) -> str:
    """The executable a launch starts: absolute, relative to the project, or found on PATH."""
    if os.path.isabs(program):
        found = program if os.path.isfile(program) else ""
    elif os.sep in program or (os.altsep and os.altsep in program):
        candidate = Path(root) / program
        found = str(candidate) if candidate.is_file() else ""
    else:
        found = shutil.which(program) or ""
    return os.path.abspath(found) if found else ""


def _identity(info):
    return (info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns)


def _same_file(path: str, real: str, opened) -> bool:
    """The path given and its resolved target still name the file that was read."""
    try:
        return (os.path.realpath(path) == real and _identity(os.stat(path)) == _identity(opened)
                and _identity(os.stat(real)) == _identity(opened))  # fmt: skip
    except OSError:
        return False


def content(path: str, limit: int, fresh: bool = True) -> str:
    """sha256 of a regular file, '' when it cannot be read whole and unchanged."""
    real = os.path.realpath(path)
    try:
        before = os.stat(real)
    except OSError:
        return ""
    if before.st_size > limit:
        return ""
    key = (real, *_identity(before))
    if not fresh and key in _CACHE:
        return _CACHE[key]
    digest = hashlib.sha256()
    try:
        with open(real, "rb") as handle:
            opened = os.fstat(handle.fileno())
            if _identity(opened) != _identity(before):
                return ""
            for chunk in iter(lambda: handle.read(1024 * 1024), b""):
                digest.update(chunk)
            if _identity(os.fstat(handle.fileno())) != _identity(opened):
                return ""  # written while read
        if not _same_file(path, real, opened):
            return ""  # the path now names another file than the one read
    except OSError:
        return ""
    value = digest.hexdigest()
    if len(_CACHE) > 256:
        _CACHE.clear()
    _CACHE[key] = value
    return value


def _located(base, value: str):
    path = Path(value) if os.path.isabs(value) else Path(base) / value
    return path if path.is_file() else None


# node and bun read a preload as a path only after ./ or ../ (or a root): `.evil/x.js` is a package
# in node_modules (measured, T-136). Windows also takes .\ and ..\.
_RELATIVE = re.compile(r"^\.{1,2}(?:[\\/]|$)" if os.name == "nt" else r"^\.{1,2}(?:/|$)")


def _real(path) -> str:
    try:
        return os.path.realpath(path)
    except ValueError:  # a NUL or a lone surrogate in a row saved before T-136: kept as written
        return str(path)


def _a_path(value: str) -> bool:
    return bool(_RELATIVE.match(value)) or os.path.isabs(value)


def _up(value: str) -> bool:
    """A ``..`` step: bun and deno remove it from the text (``lnk/../x`` is ``x``) while the
    file system follows the link first, so the two name different files. Not confirmable."""
    return ".." in re.split(r"[\\/]", value)


def _node_index(folder: Path):
    return next((f for f in (_located(folder, "index" + tail) for tail in NODE_TRIES[1:]) if f), None)


def _trailing(value: str) -> bool:
    """``./d/``, ``d/.``, ``..``: require() takes it as a folder only."""
    return value in (".", "..") or value.endswith(("/", "\\", "/.", "\\.", "/..", "\\.."))


def _first_file(path: Path):
    return next((c for c in (Path(str(path) + tail) for tail in NODE_TRIES) if c.is_file()), None)


def _module_file(base, value: str, runtime: str, main: bool = False):
    """The file a runtime loads for a preload path, None when it cannot be told exactly.

    node follows require() on the resolved path (``sub/.`` is ``sub``, ``./`` the folder itself):
    the path, then with ``.js .json .node`` (not for a folder-only request like ``./d/``; the main
    entry is resolved first, so ``node sub/`` tries sub.js); a folder's package.json ``main`` (as a
    file, then as a folder's index), then the folder's own index. bun and deno resolve
    differently, so only an exact file path is measured for them."""
    if runtime != "node":
        return None if _up(value) else _located(base, value)
    folder = Path(os.path.normpath(os.path.join(str(base), value)))
    found = _first_file(folder) if main or not _trailing(value) else None
    if found:
        return found
    if not folder.is_dir():
        return None
    manifest = folder / "package.json"
    field = ""
    if manifest.exists():
        try:
            data = json.loads(manifest.read_text(encoding="utf-8-sig"))  # node accepts a byte order mark
        except (OSError, ValueError):
            return None  # node may read it differently: not confirmable
        field = data.get("main") if isinstance(data, dict) else None
        if field is not None and not isinstance(field, str):
            return None
        field = field or ""
    if isinstance(field, str) and field:
        target = Path(os.path.normpath(os.path.join(str(folder), field)))
        found = _first_file(target)
        if not found and target.is_dir():
            found = _node_index(target)
        if found:
            return found
    return _node_index(folder)


def _script_paths(root, argv, real_path: str):
    """[(argument, file or None)]: script files among the arguments (``--x=FILE`` too), and the
    files node/bun/deno preload (``--require ./preload``, ``file:`` URLs, folders; resolved like
    the runtime; a path that names no file is None). Relative paths start from the folder the
    program runs in: the project, or the one ``uv --directory``/``bun --cwd`` switches to.
    A preloaded package name (``-r dotenv/config``) is not a file here."""
    found, seen = [], set()
    names = {program_name(argv[0]), program_name(real_path)}
    switched = next((workdir(name, argv[1:]) for name in names if workdir(name, argv[1:])), "")
    base = Path(root) / switched if switched else Path(root)  # an absolute folder replaces root
    base = Path(_real(base))  # the runtime starts in it and reads ../x from where it really is

    def add(arg, path):
        # One file written two ways (node ./a/../x.js) is listed once; a refusal (None) or a skip is
        # never folded into a file of the same name (an env file that also sets NODE_OPTIONS).
        marks = {id(None): "refused", id(_SKIP): "skip", id(_PACKAGE): "package"}
        key = (marks[id(path)], arg) if id(path) in marks else _real(path)
        if key not in seen:
            seen.add(key)
            found.append((arg, path))

    if "bun" in names and _up(switched):  # bun --cwd lnk/..: bun tidies the text, the measure follows the link
        add(switched, None)
    # A preloaded package (-r evil/x.js) loads from node_modules: a project file of that name is
    # not what runs, so it is not listed as if it were (T-136). Packages stay unmeasured (ADR 0015).
    # Only the argument in the preload option's own place is left out: the same text given to the
    # server later (node -r evil/x.js ./runner.js evil/x.js) is still a file it reads.
    packages = Counter(value for runtime in names & {"node", "bun"} for value in interpreter_files(runtime, argv[1:])[0]
                       if local_path(value) is value and not _a_path(value))  # fmt: skip
    preload_names = set().union(*(FILE_OPTIONS.get(runtime, frozenset()) for runtime in names))
    previous = ""
    for arg in argv[1:]:
        value = arg.split("=", 1)[1] if arg.startswith("-") and "=" in arg else arg
        attached = arg.startswith("-") and "=" in arg
        option = option_name(arg.partition("=")[0] if attached else "" if "=" in previous else previous)  # --experimental_loader
        previous = arg
        if option in preload_names and packages[value] > 0:
            packages[value] -= 1
            continue
        if value.lower().endswith(SCRIPT_SUFFIXES) and _located(base, value):
            add(value, _located(base, value))  # taken literally: only runtimes read file: URLs
    for runtime in names & INTERPRETERS:
        loaded: list = []
        files, words = interpreter_files(runtime, argv[1:], loaded)
        for value in files:
            path = local_path(value)
            if path is value and not _a_path(path):
                continue  # a package, resolved inside node_modules: not measured (ADR 0015)
            add(value, _module_file(base, path, runtime) if path else None)
        automatic = [] if runtime == "bun" and bun_config(argv[1:]) else AUTO_CONFIG.get(runtime, ())
        for value in [*loaded, *automatic]:
            if REMOTE_MODULE.match(value):
                add(value, None)  # fetched when it runs: not confirmable
                continue
            path = _located(base, value)  # an option's file name is taken literally
            if runtime != "node" and _up(value):
                add(value, None)
            elif path and _sets_runtime_options(path):
                add(value, None)  # NODE_OPTIONS/BUN_OPTIONS in an env file could preload anything
            elif path:
                add(value, path)  # a missing one stops the runtime itself, or is not read
        if runtime == "bun":
            chosen = bun_config(argv[1:])
            configs = [chosen] if chosen else ["bunfig.toml"]  # --config replaces the default
            for value in [item for config in configs for item in _bunfig_preloads(base, config)]:
                loose = os.name != "nt" and "\\" in value  # bun reads \ loosely: said as that, first
                if value and package_dot(value) and not loose:  # .evil/x.ts (no ./) is a package to bun (T-136)
                    add(value, _PACKAGE)
                    continue
                literal = value and not _up(value) and not loose
                add(value, _located(base, value) if literal else None)
        for value in entry_word(runtime, words):
            add(value, _entry_file(base, value, runtime))
    if "python" in names:
        kind, value = python_parts(argv[1:])
        if kind == "script":  # python server (no suffix), server.pyw: the file python runs
            add(value, _located(base, value))
    if "uv" in names:  # uv run --no-sync PATH.py runs the project's .venv python on it (T-118)
        script = uv_script(argv[1:])
        add(script or "uv", _located(base, script) if script else None)
        venv = base / ".venv"
        python = venv / "Scripts" / "python.exe" if os.name == "nt" else venv / "bin" / "python"  # what uv runs here
        add(UV_PYTHON, python if python.is_file() else None)
        for name in ("pyvenv.cfg",):
            add(f".venv/{name}", _located(venv, name))
        for name in ("pyproject.toml", ".python-version", "uv.toml"):
            path = _located(base, name)
            if path or name == "pyproject.toml":
                add(name, path)
    return [(arg, path) for arg, path in found if path is not _SKIP]


_SKIP = Path()
_PACKAGE = Path("<package>")  # a bunfig preload bun reads as a package: refused with its own reason
UV_PYTHON = ".venv python"
UV_FILES = (UV_PYTHON, ".venv/pyvenv.cfg", "pyproject.toml")
MODULE_SUFFIXES = (".py", ".pyw", ".pyc", ".so", ".pyd", ".dylib")


def _self_reference(root, argv, runtimes) -> str:
    """node and bun resolve a preloaded package named like the nearest package.json (the
    project's, or the first one above it) through its ``exports`` and conditions: code of the
    project, not measured. Refused with the path to write instead (T-136); a package.json that
    cannot be read counts as a match."""
    base = Path(root) / (workdir("bun", argv[1:]) if "bun" in runtimes else "")
    wanted = set()
    configured = []
    if "bun" in runtimes:  # bunfig.toml (or --config) preloads too
        chosen = bun_config(argv[1:])
        configured = [item for config in ([chosen] if chosen else ["bunfig.toml"]) for item in _bunfig_preloads(base, config, packages=True)]
    for runtime in runtimes & {"node", "bun"}:
        for value in [*interpreter_files(runtime, argv[1:])[0], *(configured if runtime == "bun" else [])]:
            if local_path(value) is value and not _a_path(value):
                parts = value.split("/")
                wanted.add("/".join(parts[:2]) if value.startswith("@") else parts[0])
    if not wanted:
        return ""
    real = Path(_real(base))  # a NUL or a lone surrogate saved before T-136 does not raise here either
    for folder in [real, *real.parents]:
        manifest = folder / "package.json"
        if not manifest.is_file():
            continue
        objects: list = []
        try:
            text = manifest.read_text(encoding="utf-8-sig")  # node accepts a byte order mark
            data = json.loads(text, object_pairs_hook=lambda pairs, seen=objects: seen.append(pairs) or dict(pairs))
        except (OSError, ValueError):
            return f"`{manifest}`을 읽지 못해 미리 불러오는 패키지가 이 프로젝트 자신인지 확인할 수 없습니다."
        # Every "name" pair counts: node's reader may keep the first, a later one or an escaped
        # key ("n\u0061me") another way than json here (T-136).
        top = objects[-1] if isinstance(data, dict) and objects else []
        names = {value for key, value in top if key == "name" and isinstance(value, str)}
        name = next(iter(names & wanted), None)
        if name:
            return (f"미리 불러오는 `{name}`은 이 프로젝트 자신의 패키지 이름이라 확인할 파일을 정할 수 없습니다. "
                    "`./dist/index.js`처럼 파일 경로로 적으세요.")
        return ""  # only the nearest package.json scope resolves its own name
    return ""


def _module_shadow(root, argv) -> str:
    """``python -m NAME`` puts the working folder (the project) first on sys.path: a file or
    folder of that name there runs instead of the installed module, and so does a module of the
    standard library imported while ``-m`` starts (runpy, pkgutil...: a file, or a folder with
    ``__init__``), unless -I or -P keeps the folder off sys.path."""
    args = argv[1:]
    kind, module = python_parts(args)
    if kind != "module" or not module or python_safe_path(args):
        return ""
    top = module.split(".")[0]
    try:
        entries = os.listdir(root)
    except OSError:
        return "프로젝트 폴더를 읽지 못해 `python -m`이 실행할 모듈을 확인할 수 없습니다."
    for entry in sorted(entries):
        stem, path = entry.split(".")[0], os.path.join(root, entry)
        if stem != top and stem not in sys.stdlib_module_names:
            continue
        if entry == stem and os.path.isdir(path):
            try:  # __init__.py, __init__.abi3.so, __init__.cpython-39-darwin.so...
                package = any(f.startswith("__init__.") and f.lower().endswith(MODULE_SUFFIXES) for f in os.listdir(path))
            except OSError:
                package = True  # cannot be told: counted as shadowing
            found = entry == top or package  # a folder without __init__ yields to an installed one
        else:
            found = entry != stem and entry.lower().endswith(MODULE_SUFFIXES)
        if found:
            return (f"프로젝트 폴더의 `{entry}`가 설치된 모듈 대신 `python -m {module}`에서 실행됩니다. "
                    "실행할 스크립트 경로를 직접 등록하거나 `-P`(또는 `-I`)를 붙이세요.")  # fmt: skip
    return ""


def _inline_dependencies(path) -> bool:
    """A PEP 723 ``# /// script`` block: uv builds a separate environment for it at run time."""
    try:
        with open(path, "rb") as handle:
            text = handle.read(MAX_SCRIPT_BYTES).decode("utf-8", errors="replace")
    except OSError:
        return True
    return bool(re.search(r"(?m)^# /// script\s*$", text))


def _uv_project(base, script, written="") -> str:
    """uv looks for the project from the script's folder upward: the nearest pyproject.toml must
    be the one of the folder it runs in, whose .venv was measured."""
    if ".." in Path(written).parts:  # the script as written (a --directory ../x is the folder's own business)
        return "uv 스크립트 경로에 `..`을 쓰지 말고 프로젝트 폴더 안의 경로를 등록하세요."
    # As written (uv does not resolve links) and as resolved (the file measured): both must find
    # the run folder's project, so a linked script cannot point uv at another project's .venv.
    for script_folder, folder_run in ((Path(os.path.abspath(script)).parent, Path(os.path.abspath(base))),
                                      (Path(os.path.realpath(script)).parent, Path(os.path.realpath(base)))):  # fmt: skip
        found = next((p for p in (script_folder, *script_folder.parents) if (p / "pyproject.toml").is_file()), None)
        if found != folder_run:
            break
    else:
        return ""
    return ("uv는 스크립트 폴더에서 위로 가장 가까운 pyproject.toml의 프로젝트로 실행합니다. 스크립트가 들어 있는 "
            "프로젝트 폴더를 --directory로 지정하세요(그 폴더의 .venv를 확인함).")  # fmt: skip


def _uv_workspace(base) -> str:
    """'' when uv runs ``base``'s own project: refused when a folder above declares a uv workspace
    (its root's .venv would run instead) or a pyproject cannot be read."""
    for folder in [Path(base).resolve(), *Path(base).resolve().parents]:
        manifest = folder / "pyproject.toml"
        if not manifest.is_file():
            continue
        try:
            data = tomllib.loads(manifest.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return f"`{manifest.name}`를 읽지 못해 uv가 쓸 환경을 확인할 수 없습니다."
        tool = data.get("tool")
        uv = tool.get("uv") if isinstance(tool, dict) else None
        if folder != Path(base).resolve() and isinstance(uv, dict) and "workspace" in uv:
            return "uv 작업공간(workspace) 구성원은 등록할 수 없습니다. 작업공간 루트를 --directory로 지정하세요."
    return ""


def _sets_runtime_options(path: Path) -> bool:
    """An env file that sets the runtime's own options (``NODE_OPTIONS=--require ./x``)."""
    try:  # whatever its name: node reads any file given to --env-file as an env file
        with open(path, "rb") as handle:
            text = handle.read(MAX_SCRIPT_BYTES).decode("utf-8", errors="replace")
    except OSError:
        return True
    return bool(re.search(r"(?m)^\s*(?:export\s+)?(?:NODE|BUN|DENO)_OPTIONS\s*=", text))


def _unique_keys(pairs) -> dict:
    """A JSON object whose keys are all different: bun keeps the first of a repeated key."""
    keys = [key for key, _ in pairs]
    if len(keys) != len(set(keys)):
        raise ValueError("repeated key")
    return dict(pairs)


def _plain_json(text: str) -> str:
    """JSON with comments and trailing commas (JSONC, as bun reads a non-TOML config) made plain."""
    out, index, quote = [], 0, False
    while index < len(text):
        char = text[index]
        if quote:
            out.append(char)
            if char == "\\" and index + 1 < len(text):
                out.append(text[index + 1])
                index += 1
            elif char == '"':
                quote = False
        elif char == '"':
            quote = True
            out.append(char)
        elif text.startswith("//", index):
            index = text.find("\n", index)
            index = len(text) if index < 0 else index
            continue
        elif text.startswith("/*", index):
            end = text.find("*/", index + 2)
            index = len(text) if end < 0 else end + 2
            continue
        elif char == "," and re.match(r"\s*(?://[^\n]*\n\s*|/\*.*?\*/\s*)*[}\]]", text[index + 1 :], re.DOTALL):
            pass  # a trailing comma, outside any string
        else:
            out.append(char)
        index += 1
    return "".join(out)


def _bunfig_preloads(base, config: str = "bunfig.toml", packages: bool = False) -> list:
    """Local files a bun config (``bunfig.toml``, or the TOML or JSON file ``--config`` names)
    tells bun to preload (top level and ``[run]``; ``file:`` URLs as local paths); package names
    are left out like ``-r dotenv/config`` (``packages`` gives only them). An unreadable config or
    URL gives "": not confirmable."""
    path = Path(config) if os.path.isabs(config) else Path(base) / config
    if not path.is_file():
        return [] if config == "bunfig.toml" else [""]
    try:
        text = path.read_text(encoding="utf-8-sig")  # a byte order mark is accepted like bun does
        if "\u2028" in text or "\u2029" in text:
            return [""]  # line separators end comments differently in bun's parser: not confirmable
        data = (tomllib.loads(text) if path.suffix.lower() == ".toml"
                else json.loads(_plain_json(text), object_pairs_hook=_unique_keys))  # fmt: skip
    except (OSError, ValueError):
        return [""]
    if not isinstance(data, dict):
        return [""]
    run = data.get("run")
    tables: list[dict] = [data, run if isinstance(run, dict) else {}]
    found, others = [], []
    for table in tables:
        value = table.get("preload", [])
        for item in [value] if isinstance(value, str) else value if isinstance(value, list) else [""]:
            if not isinstance(item, str):
                return [""]
            if item.lower().startswith("file:"):
                found.append(local_path(item))  # "" when it cannot be told here
            elif item.startswith(".") or os.path.isabs(item):
                found.append(item)  # .evil/x.ts (no ./) is refused where it is measured
            else:
                others.append(item)
    return others if packages else found


def _entry_file(base, value: str, runtime: str):
    """The entry script a runtime starts: node resolves it like require() (``node ./server`` runs
    server.js); for bun and deno a path must name the file exactly, and a bare word is their
    subcommand (``deno serve``), measured through the suffix scan instead."""
    path = local_path(value) if runtime == "deno" else value  # node and bun take the name literally
    if not path:
        return None
    if runtime == "node":
        return _module_file(base, path, "node", main=True)
    if path.lower().endswith(SCRIPT_SUFFIXES) or path.startswith(".") or os.path.isabs(path) or re.search(r"[\\/]", path):
        return None if _up(path) else _located(base, path)
    return _SKIP


def measure(root, argv, fresh: bool = True) -> dict:
    """{executable, real_path, content, scripts: [[path, sha256]], problem}."""
    executable = resolve(root, str(argv[0])) if argv else ""
    result = {"executable": executable, "real_path": os.path.realpath(executable) if executable else "",
              "content": "", "scripts": [], "problem": ""}  # fmt: skip
    if not executable:
        return result
    result["content"] = content(result["real_path"], MAX_EXECUTABLE_BYTES, fresh)
    if result["content"] and os.path.realpath(executable) != result["real_path"]:
        result["content"] = ""  # a link that moved while measured: the name judged is not the file read
    if not result["content"]:
        result["problem"] = "실행 파일 내용을 확인하지 못했습니다(읽기 실패·확인 중 변경·1GiB 초과)."
        if "windowsapps" in executable.lower():  # a Microsoft Store alias opens no file to read
            result["problem"] += " Microsoft Store 앱 별칭(WindowsApps)은 읽을 수 없으니 실제 설치 경로의 실행 파일을 등록하세요."
        return result
    argv = [str(a) for a in argv]
    runtimes = {program_name(argv[0]), program_name(result["real_path"])}
    result["problem"] = _module_shadow(root, argv) if "python" in runtimes else _self_reference(root, argv, runtimes)
    if result["problem"]:
        return result
    scripts = []
    for arg, path in _script_paths(root, argv, result["real_path"]):
        if path is None and arg in UV_FILES:
            result["problem"] = "uv 프로젝트 폴더에 pyproject.toml과 .venv가 없습니다. 먼저 `uv sync`로 환경을 만든 뒤 확인하세요."
            return result
        if path is None and _up(arg) and runtimes & {"bun", "deno"}:
            result["problem"] = (f"`{arg}`: bun·deno는 경로의 `..`를 글자 그대로 지우고 파일 시스템은 링크를 먼저 따라가 "
                                 "다른 파일을 열 수 있어 확인할 수 없습니다. `..` 없는 경로나 절대 경로로 적으세요.")  # fmt: skip
            return result
        if path is None and "\\" in arg and os.name != "nt" and runtimes & {"bun"}:
            result["problem"] = f"`{arg}`: bun은 `\\`를 경로 구분자로 읽을 수 있어 확인한 파일과 다를 수 있습니다. `/`로 적으세요."
            return result
        if path is _PACKAGE:
            result["problem"] = DOT_PACKAGE.format(name="preload", value=arg)
            return result
        if path is None:
            result["problem"] = f"`{arg}`이 실행할 파일을 정확히 찾지 못해 내용을 확인할 수 없습니다(없는 경로·다른 컴퓨터의 file: 주소·bun·deno의 확장자 없는 경로)."
            return result
        if len(scripts) >= MAX_SCRIPTS:
            result["problem"] = f"스크립트 인수는 {MAX_SCRIPTS}개까지 확인할 수 있습니다."
            return result
        value = content(str(path), MAX_SCRIPT_BYTES, fresh)
        if not value:
            result["problem"] = f"스크립트 `{arg}`의 내용을 확인하지 못했습니다(읽기 실패·확인 중 변경·10MB 초과)."
            return result
        scripts.append([arg, value])
    if "uv" in {program_name(argv[0]), program_name(result["real_path"])}:
        base = Path(root) / (workdir("uv", argv[1:]) or ".")  # an absolute --directory replaces root
        result["problem"] = _uv_project(base, base / uv_script(argv[1:]), uv_script(argv[1:])) or _uv_workspace(base) or (
            "인라인 의존성(# /// script)이 있는 스크립트는 uv가 실행할 때 따로 설치하므로 등록할 수 없습니다."
            if _inline_dependencies(base / uv_script(argv[1:])) else "")  # fmt: skip
        if result["problem"]:
            return result
    result["scripts"] = scripts
    return result
