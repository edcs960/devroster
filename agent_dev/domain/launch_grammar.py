"""The narrow launch grammar a stdio MCP confirmation can stand behind (T-118).

launch_policy refuses what fetches or wraps code at run time; this module refuses what the
confirmation cannot measure: hosts whose real program is not a file argument (``go run``,
``java -jar``), runs that pick their own files (``node --test``, ``deno test``) or restart on
changes after the confirmation (``--watch``), and interpreter options outside a known table. An
option missing from a table is refused, not read as a flag: the measurement and this judgment use
the same table, so they agree on which argument is the entry script. Pure: no file access.
"""

from __future__ import annotations

import os
import re

# Hosts whose program the confirmation cannot measure (a package, a jar, a project to build).
HOSTS = {
    "go": "go run은 실행할 때 빌드합니다. `go build -o 경로`로 만든 실행 파일을 등록하세요.",
    "java": "java가 실행할 jar·클래스는 실행 확인이 측정하지 못합니다. 실행 파일로 설치된 MCP 서버를 등록하세요.",
    "dotnet": "dotnet이 실행할 어셈블리·프로젝트는 실행 확인이 측정하지 못합니다. 게시(publish)한 실행 파일을 등록하세요.",
    "py": "Windows py 실행기는 버전을 스스로 고릅니다. python 실행 파일 경로(.venv\\Scripts\\python.exe 등)를 등록하세요.",
    "pypy": "PyPy는 지원하지 않습니다. CPython 실행 파일 경로를 등록하세요.",
}
for _name in ("javaw",):
    HOSTS[_name] = HOSTS["java"]
for _name in ("pyw",):
    HOSTS[_name] = HOSTS["py"]
for _name in ("ruby", "perl", "php", "cscript", "wscript", "mshta", "osascript", "tsx", "ts-node", "nodemon", "make",
              "gmake", "ninja", "cmake", "msbuild", "cargo", "awk", "gawk", "mawk", "swift", "lua", "luajit", "r",
              "rscript", "julia", "tclsh", "jbang", "rake", "irb", "pipenv"):  # fmt: skip
    HOSTS[_name] = f"{_name}로 실행하는 명령은 실행 확인이 지원하지 않습니다. 설치된 MCP 실행 파일이나 node·python 스크립트를 등록하세요."

_PATHEXT = r"\.(?:exe|com|bat|cmd|ps1)$"  # Windows' default PATHEXT, and PowerShell scripts
# python3, python3.13t, pythonw, python3.12w, debug builds (python3.14d, python_d, python3.12-dbg)
_PYTHON = re.compile(r"^python(?:\d+(?:\.\d+)*)?[mtdw]*(?:_d)?(?:-(?:dbg|intel64|arm64|32|64))?$")


def program_name(value: str) -> str:
    """``/usr/bin/Python3.12.EXE`` -> ``python``; ``python3.13t`` -> ``python``; ``nodejs`` ->
    ``node``; ``uvw.exe`` -> ``uv``; ``pypy3.10`` -> ``pypy``; ``npx-cli.js`` -> ``npx``; ``pnpm.cjs`` -> ``pnpm``."""
    name = re.split(r"[\\/]", str(value))[-1].lower()
    name = re.sub(_PATHEXT, "", name)
    name = re.sub(r"(?:-cli)?\.(?:c|m)?js$", "", name)
    if _PYTHON.match(name):
        return "python"
    if name.startswith("pypy"):
        return "pypy"
    name = re.sub(r"(?<=[a-z])[0-9][0-9.]*$", "", name)
    return {"nodejs": "node", "uvw": "uv"}.get(name, name)  # uvw: Windows' uv without a console window


def host_reason(names) -> str:
    """Why a host program is refused, '' when it is not one of HOSTS."""
    return next((HOSTS[name] for name in sorted(names) if name in HOSTS), "")


RESTART = "확인한 뒤 바뀐 파일을 다시 확인하지 않고 재시작하는 감시 모드(--watch·--hot)는 쓸 수 없습니다."
TESTS = "테스트 실행기는 실행할 파일을 스스로 찾으므로 MCP 서버로 등록할 수 없습니다. 서버 진입 스크립트 경로를 등록하세요."

# node options before the entry script: "flag" takes nothing, "value" takes the next argument or
# an attached ``=value``, "attached" only ``--name=value``. Every "value" option is in
# launch_policy.INTERPRETER_VALUE_OPTIONS or FILE_OPTIONS (the measurement's table); a test checks.
NODE_OPTIONS = {
    **dict.fromkeys(("-r", "--require", "--import", "--loader", "--experimental-loader", "-C", "--conditions",
                     "--env-file", "--env-file-if-exists", "--title", "--disable-warning", "--input-type",
                     "--dns-result-order", "--unhandled-rejections", "--snapshot-blob", "--max-http-header-size",
                     "--experimental-default-type"), "value"),
    **dict.fromkeys(("--max-old-space-size", "--max-semi-space-size", "--stack-size", "--stack-trace-limit",
                     "--allow-fs-read", "--allow-fs-write"), "attached"),
    **dict.fromkeys(("--enable-source-maps", "--no-warnings", "--no-deprecation", "--throw-deprecation",
                     "--trace-warnings", "--trace-deprecation", "--trace-uncaught", "--trace-exit", "--pending-deprecation",
                     "--experimental-strip-types", "--no-experimental-strip-types", "--experimental-transform-types",
                     "--experimental-vm-modules", "--experimental-require-module", "--no-experimental-require-module",
                     "--experimental-detect-module", "--no-experimental-detect-module", "--experimental-json-modules",
                     "--experimental-specifier-resolution=node", "--experimental-wasm-modules", "--experimental-fetch",
                     "--no-experimental-fetch", "--experimental-websocket", "--no-experimental-websocket",
                     "--experimental-global-webcrypto", "--experimental-sqlite", "--no-experimental-global-navigator",
                     "--permission", "--experimental-permission", "--allow-child-process", "--allow-worker",
                     "--allow-addons", "--allow-wasi", "--use-openssl-ca", "--use-bundled-ca", "--use-system-ca",
                     "--openssl-legacy-provider", "--tls-min-v1.2", "--tls-min-v1.3", "--expose-gc",
                     "--preserve-symlinks", "--preserve-symlinks-main", "--no-addons", "--frozen-intrinsics",
                     "--disable-proto=delete", "--disable-proto=throw", "--abort-on-uncaught-exception",
                     "--force-node-api-uncaught-exceptions-policy"), "flag"),
}  # fmt: skip
CODE_OPTIONS = frozenset({"-e", "--eval", "-p", "--print"})  # inline code: shown as it is, not judged


def _option_name(arg: str) -> str:
    name = arg.partition("=")[0]
    return name.replace("_", "-") if name.startswith("--") else name


def _is_code(name: str) -> bool:
    return name in CODE_OPTIONS or bool(re.fullmatch(r"-[ep]{2,}", name))


def node_reason(args) -> str:
    """'' when every node option before the entry script is in NODE_OPTIONS."""
    index = 0
    while index < len(args):
        arg = args[index]
        if arg == "--" or not arg.startswith("-") or arg == "-":
            entry = args[index + 1] if arg == "--" and index + 1 < len(args) else arg
            return "node가 표준 입력에서 읽는 스크립트(-)는 확인할 수 없습니다." if entry == "-" else ""
        name, has_value = _option_name(arg), "=" in arg
        if name.startswith(("--watch", "--hot")):
            return RESTART
        if name.startswith(("--test", "--experimental-test")):
            return TESTS
        if _is_code(name):
            takes = not has_value and (name not in ("-p", "--print") or (index + 1 < len(args) and not args[index + 1].startswith("-")))
            index += 2 if takes else 1
            continue
        kind = NODE_OPTIONS.get(arg) or NODE_OPTIONS.get(name)
        if kind is None or (kind == "flag" and has_value and arg not in NODE_OPTIONS) or (kind == "attached" and not has_value):
            hint = " 붙여 쓴 짧은 옵션은 띄어 쓰세요(`-r ./x`)." if re.fullmatch(r"-[A-Za-z].+", name) else ""
            return f"node 옵션 `{name}`는 실행 확인이 판단할 수 있는 옵션 표에 없어 쓸 수 없습니다.{hint}"
        value = arg.partition("=")[2] if has_value else (args[index + 1] if index + 1 < len(args) else "")
        if kind == "value" and name in URL_OPTIONS and url_like(value, wide=True):
            return url_reason(name, value, wide=True)
        if kind == "value" and name in PRELOADS and package_dot(value):
            return DOT_PACKAGE.format(name=name, value=value)
        index += 2 if kind == "value" and not has_value else 1
    return ""


# ESM loaders (and bun/deno preloads) read their value as a URL against the working folder:
# ``./x.mjs?v``, ``x%2Emjs`` and ``x.mjs#f`` load x.mjs while the measurement hashes the name as
# written; a URL parser also drops tabs and newlines, trims spaces and turns \ into /. Only values
# of characters it keeps as they are pass (a file: URL too, after its prefix). For node (measured,
# T-136) other letters and inner spaces pass too: the parser percent-encodes them and node decodes
# them back to the same file; bun and deno keep the narrow set (not measured here).
URL_OPTIONS = frozenset({"--import", "--loader", "--experimental-loader", "--preload"})
# node and bun read a preload as a file only after ./ or ../: `.evil/x.js` is node_modules/.evil/x.js
# while a project file of that name would be shown and measured (T-136).
PRELOADS = frozenset({"-r", "--require", "--import", "--loader", "--experimental-loader", "--preload"})
DOT_PACKAGE = "`{name}` 값 `{value}`는 런타임이 패키지 이름으로 읽습니다(node_modules 안). 프로젝트 파일이면 `./`로 시작하게 적으세요."


def package_dot(value: str) -> bool:
    """POSIX node reads .\\x.js as a package as well; Windows takes .\\ like ./."""
    relative = r"^\.{1,2}(?:[\\/]|$)" if os.name == "nt" else r"^\.{1,2}(?:/|$)"
    return value.startswith(".") and not re.match(relative, value)


URL_REASON = ("`{name}` 값은 영문·숫자와 `. _ / @ + ~ -`로만 된 경로나 패키지 이름으로 적으세요(공백·`?`·`#`·`%`·`\\` "
              "같은 글자는 URL로 읽혀 확인한 파일과 다른 파일을 불러올 수 있음).")  # fmt: skip
NODE_URL_REASON = ("`{name}` 값에는 앞뒤 공백, 탭·줄바꿈 같은 제어 문자, `?`·`#`·`%`·`\\`·`|`, `file:///C:/` 밖의 `:`를 "
                   "쓸 수 없습니다(URL로 읽혀 확인한 파일과 다른 파일을 불러올 수 있음). 한글과 가운데 공백은 됩니다.")  # fmt: skip
WINDOWS_HINT = " Windows 경로는 `C:/폴더/파일.mjs`처럼 `/`로 적으세요."
NODE_WINDOWS_HINT = " Windows 경로는 `file:///C:/폴더/파일.mjs`나 `./폴더/파일.mjs`처럼 적으세요."
_DRIVE = re.compile(r"^[A-Za-z]:")
_SAFE = re.compile(r"^/?(?:[A-Za-z]:/)?[A-Za-z0-9._/@+~-]+$")
_WIDE_UNSAFE = re.compile(r"[\x00-\x1f\x7f?#%\\|]")  # | : a file URL reads C| as the drive C:


def url_like(value: str, wide: bool = False) -> bool:
    """A value a URL parser would read differently from the path measured. ``wide`` (node) also
    lets other letters and inner spaces through, and refuses ``C:/x``: node reads ``C:`` as the
    scheme and stops, so a drive goes in a file: URL."""
    rest = re.sub(r"^file:(?://(?:localhost)?)?", "", value, flags=re.IGNORECASE)
    if not wide:
        return not _SAFE.match(rest)
    path = re.sub(r"^/?[A-Za-z]:/", "", rest) if rest != value else value
    return not rest or rest != rest.strip() or bool(_WIDE_UNSAFE.search(rest)) or ":" in path


def url_reason(name: str, value: str, wide: bool = False) -> str:
    windows = "\\" in value or (wide and _DRIVE.match(value))
    hint = "" if not windows else NODE_WINDOWS_HINT if wide else WINDOWS_HINT
    return (NODE_URL_REASON if wide else URL_REASON).format(name=name) + hint


# frozen_modules=off makes the startup modules (runpy, which starts ``-m``) files on sys.path.
# python's one-letter options: flags may be bundled (``-Iu``); W and X take a value attached or
# next; m and c end the options. Others (-i, -x, -d, -h, -V) are refused.
PYTHON_FLAGS = frozenset("BbEIOPqRsSuv")
PYTHON_X = re.compile(r"^(?:dev|utf8(?:=[01])?|importtime(?:=2)?|faulthandler|tracemalloc(?:=\d+)?|warn_default_encoding|"
                      r"no_debug_ranges|frozen_modules=on|int_max_str_digits=\d+|gil=[01]|cpu_count=(?:\d+|default)|"
                      r"perf|perf_jit|showrefcount|context_aware_warnings(?:=[01])?|thread_inherit_context(?:=[01])?)$")  # fmt: skip


def _python_value(flag: str, value: str) -> str:
    if flag == "X" and not PYTHON_X.match(value):
        return f"python -X `{value}`는 실행 확인이 판단할 수 있는 값이 아닙니다."
    if flag == "W" and "." in (value.split(":") + ["", "", ""])[2]:
        return "python -W의 경고 종류는 모듈을 불러오지 않는 내장 이름만 쓸 수 있습니다."
    return ""


def python_reason(args) -> str:
    """'' when every python option before the script, ``-m`` or ``-c`` is in the table."""
    index = 0
    while index < len(args):
        arg = args[index]
        if arg == "--" or arg == "-" or not arg.startswith("-"):
            entry = args[index + 1] if arg == "--" and index + 1 < len(args) else arg
            return "python이 표준 입력에서 읽는 스크립트(-)는 확인할 수 없습니다." if entry == "-" else ""
        if arg.startswith("--"):
            if arg.partition("=")[0] != "--check-hash-based-pycs":
                return f"python 옵션 `{arg}`는 실행 확인이 판단할 수 있는 옵션 표에 없어 쓸 수 없습니다."
            index += 1 if "=" in arg else 2
            continue
        cluster = arg[1:]
        for position, flag in enumerate(cluster):
            rest = cluster[position + 1 :]
            if flag in "mc":
                return ""
            if flag in "WX":
                value = rest or (args[index + 1] if index + 1 < len(args) else "")
                index += 0 if rest else 1
                reason = _python_value(flag, value)
                if reason:
                    return reason
                break
            if flag not in PYTHON_FLAGS:
                return f"python 옵션 `-{flag}`는 실행 확인이 판단할 수 있는 옵션 표에 없어 쓸 수 없습니다."
        index += 1
    return ""


UV_FORM = ("uv는 `uv run --no-sync [--directory 폴더] 경로.py [서버 인수]`로만 등록할 수 있습니다"
           "(실행 때 설치·동기화 없이 이미 만든 .venv로 실행). 기존 `uv run 경로.py`는 --no-sync를 붙여 다시 등록하세요.")  # fmt: skip


def uv_script(args) -> str:
    """The script of ``uv [--directory D] run [--no-sync | --directory D]... PATH.py [server args]``
    with --no-sync given (no install, sync, build or package target at run time), '' otherwise."""
    index, run, no_sync = 0, False, False
    while index < len(args):
        arg = args[index]
        if arg.partition("=")[0] == "--directory":
            index += 1 if "=" in arg else 2
            continue
        if run and arg == "--no-sync":
            no_sync = True
        elif not run and arg == "run":
            run = True
        elif run and not arg.startswith("-"):
            local = not _SCHEME.match(arg) or bool(re.match(r"^[A-Za-z]:[\\/]", arg))  # C:\\x.py is a path
            return arg if no_sync and local and arg.lower().endswith(".py") else ""
        else:
            return ""
        index += 1
    return ""


def uv_reason(args) -> str:
    return "" if uv_script(args) else UV_FORM


def python_safe_path(args) -> bool:
    """``-I`` or ``-P`` before the script: python does not put the working folder first on
    sys.path, so a project file cannot stand in for the module ``-m`` names."""
    index = 0
    while index < len(args):
        arg = args[index]
        if arg in ("--", "-") or not arg.startswith("-"):
            return False
        if arg.startswith("--"):
            index += 1 if "=" in arg else 2  # --check-hash-based-pycs VALUE, the only long option
            continue
        for position, flag in enumerate(arg[1:]):
            if flag in "IP":
                return True
            if flag in "mc":
                return False
            if flag in "WX":
                index += 0 if arg[position + 2 :] else 1
                break
        index += 1
    return False


_SCHEME = re.compile(r"^[A-Za-z][A-Za-z0-9+.-]*:")  # https:, git+ssh:, file: — fetched or not a plain path
UV_ENVIRONMENT = ("VIRTUAL_ENV",)


def environment_reason(names, environment_keys) -> str:
    """A uv launch given UV_* or VIRTUAL_ENV would run another environment than the measured one;
    bun puts BUN_OPTIONS before every run's own arguments (an install mode, a preload, --hot) and
    opens a debugger for BUN_INSPECT* (its client evaluates code in the server)."""
    keys = [key.upper() for key in environment_keys or ()]
    if "uv" in names and any(key.startswith("UV_") or key in UV_ENVIRONMENT for key in keys):
        return "uv 연결에는 UV_*·VIRTUAL_ENV 환경변수를 줄 수 없습니다(확인한 .venv가 아닌 환경으로 실행될 수 있음)."
    if "bun" in names and any(key == "BUN_OPTIONS" or key.startswith("BUN_INSPECT") for key in keys):
        return "bun 연결에는 BUN_OPTIONS·BUN_INSPECT* 환경변수를 줄 수 없습니다(확인하지 않은 bun 옵션이나 디버거가 실행 때 더해짐)."
    return ""


_SCRIPT = re.compile(r"\.(?:[cm]?[jt]sx?)$", re.IGNORECASE)  # .js .mjs .cjs .ts .mts .cts .jsx .tsx


# bun and deno options before the entry: flags here, value options from the measurement's table
# (``values``, so judgment and measurement agree); any other option is refused.
BUN_FLAGS = frozenset({"--smol", "--silent", "--bun", "-b", "--no-install", "--no-deprecation", "--throw-deprecation",
                       "--prefer-offline", "--no-macros", "--no-clear-screen"})  # fmt: skip
BUN_NOT = frozenset({"-F", "--filter", "--shell"})  # runs package.json scripts / another shell
# bun installs missing packages while it runs when no node_modules sits above an imported file
# (``auto``; bunfig.toml can say ``force`` or ``fallback``): that code was never measured. The
# command line wins over bunfig.toml, so --no-install is required, like uv's --no-sync (T-135).
BUN_FORM = ("bun은 `bun --no-install [옵션] ./경로.ts [서버 인수]`처럼 --no-install을 붙여 등록하세요"
            "(실행 때 확인하지 않은 패키지를 자동 설치하지 않게). 기존 `bun ./경로.ts`는 --no-install을 붙여 다시 등록하세요.")  # fmt: skip
# -R -W -N -E -S -I -P: deno 2's short --allow-read/-write/-net/-env/-sys/-import/--permission-set.
DENO_FLAGS = re.compile(r"^(?:-A|-[RWNESIP]|--allow-[a-z-]+|--deny-[a-z-]+|-q|--quiet|--no-prompt|--cached-only|--no-remote|"
                        r"--no-npm|--no-lock|--lock|--frozen|--node-modules-dir|--unstable(?:-[a-z-]+)?|--check|--no-check|"
                        r"--v8-flags|--no-config)$")  # fmt: skip


def runtime_reason(runtime: str, leading, words, values=frozenset()) -> str:
    """bun/deno: only ``run`` (deno also ``serve``) or a script path, no watch or test runs, bun
    with --no-install before its entry; a deno entry needs a script suffix (an extensionless one
    is resolved by deno, not measured).
    ``leading`` are the option names before the entry, ``words`` the leading positionals."""
    if any(name.startswith(("--watch", "--hot")) for name in leading):
        return RESTART
    for name in leading:
        known = (name in BUN_FLAGS or name in values) and name not in BUN_NOT if runtime == "bun" else (
            bool(DENO_FLAGS.match(name)) or name in values)  # fmt: skip
        if not known and not _is_code(name):
            return f"{runtime} 옵션 `{name}`는 실행 확인이 판단할 수 있는 옵션 표에 없어 쓸 수 없습니다."
    allowed = {"bun": ("run",), "deno": ("run", "serve")}[runtime]
    first = words[0] if words else ""
    if first in ("test", "bench"):
        return TESTS
    if runtime == "bun" and "--no-install" not in leading:  # after the entry it is the server's argument
        return BUN_FORM
    if runtime == "deno":
        entry = words[1] if first in allowed and len(words) > 1 else first
        if entry and entry not in allowed and not _SCRIPT.search(entry.split("?")[0].split("#")[0]):
            return "deno는 확장자가 있는 스크립트 경로(.ts·.js 등)를 `deno run 경로.ts`로 등록하세요(하위 명령과 확장자 없는 진입은 확인할 수 없음)."
        if entry and entry not in allowed and url_like(entry):  # deno reads its entry as a URL (data:, \, spaces...)
            return url_reason("deno 진입", entry)
    return ""
