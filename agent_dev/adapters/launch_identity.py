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
import tomllib
from pathlib import Path

from agent_dev.domain.launch_policy import (
    AUTO_CONFIG,
    INTERPRETERS,
    REMOTE_MODULE,
    bun_config,
    entry_word,
    interpreter_files,
    local_path,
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


def _node_index(folder: Path):
    return next((f for f in (_located(folder, "index" + tail) for tail in NODE_TRIES[1:]) if f), None)


def _module_file(base, value: str, runtime: str):
    """The file a runtime loads for a preload path, None when it cannot be told exactly.

    node follows require(): the path, then with ``.js .json .node``; a folder's package.json
    ``main`` (as a file, then as a folder's index), then the folder's own index. bun and deno
    resolve differently, so only an exact file path is measured for them."""
    if runtime != "node":
        return _located(base, value)
    for tail in NODE_TRIES:
        found = _located(base, value + tail)
        if found:
            return found
    folder = Path(value) if os.path.isabs(value) else Path(base) / value
    if not folder.is_dir():
        return None
    manifest = folder / "package.json"
    main = ""
    if manifest.exists():
        try:
            data = json.loads(manifest.read_text(encoding="utf-8-sig"))  # node accepts a byte order mark
        except (OSError, ValueError):
            return None  # node may read it differently: not confirmable
        main = data.get("main") if isinstance(data, dict) else None
        if main is not None and not isinstance(main, str):
            return None
        main = main or ""
    if isinstance(main, str) and main:
        found = next((f for f in (_located(folder, main + tail) for tail in NODE_TRIES) if f), None)
        if not found and (folder / main).is_dir():
            found = _node_index(folder / main)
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

    def add(arg, path):
        key = str(path) if path else arg
        if key not in seen:
            seen.add(key)
            found.append((arg, path))

    for arg in argv[1:]:
        value = arg.split("=", 1)[1] if arg.startswith("-") and "=" in arg else arg
        if value.lower().endswith(SCRIPT_SUFFIXES) and _located(base, value):
            add(value, _located(base, value))  # taken literally: only runtimes read file: URLs
    for runtime in names & INTERPRETERS:
        loaded: list = []
        files, words = interpreter_files(runtime, argv[1:], loaded)
        for value in files:
            path = local_path(value)
            if path is value and not (path.startswith(".") or os.path.isabs(path)):
                continue  # a package, resolved inside node_modules: not measured (ADR 0015)
            add(value, _module_file(base, path, runtime) if path else None)
        automatic = [] if runtime == "bun" and bun_config(argv[1:]) else AUTO_CONFIG.get(runtime, ())
        for value in [*loaded, *automatic]:
            if REMOTE_MODULE.match(value):
                add(value, None)  # fetched when it runs: not confirmable
                continue
            path = _located(base, value)  # an option's file name is taken literally
            if path and _sets_runtime_options(path):
                add(value, None)  # NODE_OPTIONS/BUN_OPTIONS in an env file could preload anything
            elif path:
                add(value, path)  # a missing one stops the runtime itself, or is not read
        if runtime == "bun":
            chosen = bun_config(argv[1:])
            configs = [chosen] if chosen else ["bunfig.toml"]  # --config replaces the default
            for value in [item for config in configs for item in _bunfig_preloads(base, config)]:
                add(value, _located(base, value) if value else None)
        for value in entry_word(runtime, words):
            add(value, _entry_file(base, value, runtime))
    if "python" in names:
        kind, value = python_parts(argv[1:])
        if kind == "script":  # python server (no suffix), server.pyw: the file python runs
            add(value, _located(base, value))
    return [(arg, path) for arg, path in found if path is not _SKIP]


_SKIP = Path()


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


def _bunfig_preloads(base, config: str = "bunfig.toml") -> list:
    """Local files a bun config (``bunfig.toml``, or the TOML or JSON file ``--config`` names)
    tells bun to preload (top level and ``[run]``; ``file:`` URLs as local paths); package names
    are left out like ``-r dotenv/config``. An unreadable config or URL gives "": not confirmable."""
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
    found = []
    for table in tables:
        value = table.get("preload", [])
        for item in [value] if isinstance(value, str) else value if isinstance(value, list) else [""]:
            if not isinstance(item, str):
                return [""]
            if item.lower().startswith("file:"):
                found.append(local_path(item))  # "" when it cannot be told here
            elif item.startswith(".") or os.path.isabs(item):
                found.append(item)
    return found


def _entry_file(base, value: str, runtime: str):
    """The entry script a runtime starts: node resolves it like require() (``node ./server`` runs
    server.js); for bun and deno a path must name the file exactly, and a bare word is their
    subcommand (``deno serve``), measured through the suffix scan instead."""
    path = local_path(value) if runtime == "deno" else value  # node and bun take the name literally
    if not path:
        return None
    if runtime == "node":
        return _module_file(base, path, "node")
    if path.lower().endswith(SCRIPT_SUFFIXES) or path.startswith(".") or os.path.isabs(path) or re.search(r"[\\/]", path):
        return _located(base, path)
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
    scripts = []
    for arg, path in _script_paths(root, [str(a) for a in argv], result["real_path"]):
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
    result["scripts"] = scripts
    return result
