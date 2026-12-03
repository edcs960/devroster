"""Which stdio MCP launch commands DevRoster refuses outright (T-114, U1).

Steering, not the boundary: a launch only runs after the user confirmed its executable, its
contents, its arguments and the environment names it gets. This table refuses the commands
that fetch or build code at run time (whatever version they name), shells, downloaders and
wrapper commands (``env x``) that would make the confirmed executable not the one that runs.
Arbitrary code given to an interpreter (``python -c``, ``node -e``) is not judged here: the
launch confirmation shows it as it is.
"""

from __future__ import annotations

import re
from urllib.parse import unquote, urlsplit

SHELLS = frozenset({"sh", "bash", "zsh", "dash", "ksh", "fish", "csh", "tcsh", "pwsh", "powershell", "cmd"})
DOWNLOADERS = frozenset({"curl", "wget"})
WRAPPERS = frozenset({"env", "sudo", "doas", "nohup", "nice", "timeout", "command", "exec", "time", "stdbuf", "xargs",
                      "wsl", "mise", "volta", "pixi", "nix", "poetry", "pdm", "hatch", "conda"})  # fmt: skip
INSTALL_ON_RUN = frozenset({"npx", "pnpx", "bunx", "uvx", "pipx", "npm", "pip", "dx", "dnx", "corepack", "pkgx"})
INTERPRETERS = frozenset({"node", "bun", "deno"})
REMOTE_PACKAGE = re.compile(r"^(?:git\+|github:|gitlab:|bitbucket:)", re.IGNORECASE)
REMOTE_MODULE = re.compile(r"^(?:npm:|jsr:|https?://)", re.IGNORECASE)
PINNED_IMAGE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._/:-]*@sha256:[0-9a-f]{64}$")
CONTAINER_FLAGS = frozenset({"--rm", "-i", "--interactive"})
CONTAINER_ENV_FLAGS = frozenset({"-e", "--env"})
# Options of node/bun/deno whose value is a file the runtime loads before the entry script.
FILE_OPTIONS = {
    "node": frozenset({"-r", "--require", "--import", "--loader", "--experimental-loader"}),
    "bun": frozenset({"-r", "--preload", "--require", "--import"}),  # bun --loader maps extensions
    "deno": frozenset({"--preload"}),
}
CODE_OPTIONS = frozenset({"-e", "--eval", "-p", "--print"})  # inline code: shown as it is, not judged


def option_name(arg: str) -> str:
    """``--env_file=x`` -> ``--env-file``: node reads ``_`` in long option names as ``-``."""
    name = arg.partition("=")[0]
    return name.replace("_", "-") if name.startswith("--") else name


def code_takes_next(name: str, args, index: int) -> bool:
    """Inline code takes the next argument: always for ``-e``/``--eval``/``-pe``; for ``-p``/
    ``--print`` only when the next argument is not an option (``node -p --run x`` prints nothing)."""
    if name in ("-p", "--print"):
        return index + 1 < len(args) and not args[index + 1].startswith("-")
    return True


def is_code(name: str) -> bool:
    return name in CODE_OPTIONS or bool(re.fullmatch(r"-[ep]{2,}", name))
# Options of each runtime that take their value as the next argument (``--title npm``); every
# other option is a flag. Options whose value may only be attached (``--lock[=FILE]``) are not here.
INTERPRETER_VALUE_OPTIONS = {
    "node": frozenset({
        "--title", "--input-type", "-C", "--conditions", "--env-file", "--env-file-if-exists", "--inspect-port",
        "--redirect-warnings", "--report-dir", "--report-directory", "--report-filename", "--diagnostic-dir",
        "--cpu-prof-dir", "--cpu-prof-name", "--heap-prof-dir", "--heap-prof-name", "--openssl-config",
        "--tls-cipher-list", "--icu-data-dir", "--unhandled-rejections", "--watch-path",
        "--experimental-default-type", "--disable-warning", "--localstorage-file", "--dns-result-order",
        "--secure-heap", "--secure-heap-min", "--max-http-header-size", "--snapshot-blob",
        "--trace-event-categories", "--trace-event-file-pattern", "--test-reporter", "--test-reporter-destination",
        "--test-name-pattern", "--test-skip-pattern", "--heapsnapshot-signal", "--experimental-sea-config",
    }),
    "bun": frozenset({
        "--cwd", "--env-file", "-c", "--config", "--tsconfig-override", "-d", "--define", "-l", "--loader",
        "--main-fields", "--extension-order", "--jsx-factory", "--jsx-fragment", "--jsx-import-source", "--port",
        "--console-depth", "--conditions", "--title", "-F", "--filter", "--shell",
    }),
    "deno": frozenset({"-c", "--config", "--import-map", "--cert", "--location", "--seed", "--ext"}),
}  # fmt: skip
# Options whose file the runtime reads and acts on (a startup snapshot, an env file that may set
# NODE_OPTIONS, a config with preloads or import maps): hashed like scripts. Each is also in
# INTERPRETER_VALUE_OPTIONS. AUTO_CONFIG files are read from the folder without an option.
LOADED_OPTIONS = {
    "node": frozenset({"--snapshot-blob", "--env-file", "--env-file-if-exists", "--openssl-config"}),
    "bun": frozenset({"--env-file", "-c", "--config", "--tsconfig-override"}),
    "deno": frozenset({"-c", "--config", "--import-map"}),
}
AUTO_CONFIG = {"bun": ("bunfig.toml",), "deno": ("deno.json", "deno.jsonc")}
RUN_WORD = {"bun": frozenset({"run"}), "deno": frozenset({"run", "serve", "test", "bench"})}  # node has no subcommands: `node run` runs ./run
RUNNER_WORDS = frozenset({"run", "tool", "exec"})  # subcommands before the program a runner starts
WORKDIR_OPTIONS = {"uv": ("--directory",), "bun": ("--cwd",)}
# Package managers start whatever a script, a bin link or a package names: a wrapper (R2).
PACKAGE_MANAGERS = frozenset({"pnpm", "yarn"})
RUNNER_VALUE_OPTIONS = {
    "uv": frozenset({"--directory", "--project", "--cache-dir", "--config-file", "--python", "-p", "--color",
                     "--index", "--default-index", "--index-url", "-i", "--extra-index-url", "--find-links", "-f",
                     "--python-preference", "--allow-insecure-host", "--link-mode", "--keyring-provider",
                     "--index-strategy", "--resolution", "--prerelease", "--exclude-newer", "--refresh-package",
                     "--reinstall-package", "--upgrade-package", "-P", "--from", "--with", "-w", "--with-editable",
                     "--with-requirements", "--extra", "--group", "--package", "--env-file"}),
    "go": frozenset({"-C", "-exec", "-tags", "-mod", "-modfile", "-ldflags", "-gcflags", "-asmflags",
                     "-overlay", "-pgo", "-p", "-pkgdir", "-toolexec", "-buildmode", "-compiler",
                     "-installsuffix", "-covermode", "-coverpkg", "-o"}),
}  # fmt: skip
SUBCOMMANDS = {"bun": (["x"],), "deno": (["x"], ["install"], ["i"], ["repl"]), "uv": (["tool"],)}  # uv tool run / uvx / install: packages fetched for the tool
UV_WITH = frozenset({"--with", "-w", "--with-editable", "--with-requirements"})
_PYTHON_VALUE_FLAGS = frozenset("WX")  # -W arg / -X opt take a value, attached or next
_PYTHON_LONG_VALUE = frozenset({"--check-hash-based-pycs"})
_INSTALL_MODULES = frozenset({"pip", "pipx", "uv", "venv", "ensurepip"})
MANAGER_REASON = "패키지 관리자(pnpm·yarn)로 감싸 실행하지 말고 설치된 MCP 서버 실행 파일을 직접 등록하세요."
INSTALL_REASON = "실행할 때 패키지를 내려받는 실행기 대신 미리 설치한 MCP 실행 파일을 등록하세요."


def program_name(value: str) -> str:
    """``/usr/bin/Python3.12.EXE`` -> ``python``; ``npx-cli.js`` -> ``npx``; ``pnpm.cjs`` -> ``pnpm``."""
    name = re.split(r"[\\/]", str(value))[-1].lower()
    name = re.sub(r"\.(exe|cmd|bat|ps1)$", "", name)
    name = re.sub(r"(?:-cli)?\.(?:c|m)?js$", "", name)
    return re.sub(r"(?<=[a-z])[0-9][0-9.]*$", "", name)


def _value(arg: str) -> str:
    """``--require=./x.js`` -> ``./x.js``; other arguments as they are."""
    return arg.split("=", 1)[1] if arg.startswith("-") and "=" in arg else arg


def positionals(args, value_options, limit: int, keep_going=frozenset(), code=frozenset(),
                loaded=frozenset(), sink=None, file_options=frozenset()) -> tuple[list, list]:
    """(values of ``file_options``, the first positional arguments) of a program's argument list.

    Options listed in ``value_options`` consume the next argument; ``--name=value`` carries its
    own; every other option is a flag. Collection stops after ``limit`` positionals, or after the
    first one unless it is in ``keep_going`` (``bun run SCRIPT``). After inline code (``-e``)
    there is no entry script, but preload options anywhere later are still collected."""
    files, found, index, inline = [], [], 0, False
    while index < len(args) and len(found) < limit:
        arg = args[index]
        if arg == "--":
            if not inline:
                found.extend(args[index + 1 : index + 1 + limit - len(found)])
            break
        if arg.startswith("-") and len(arg) > 1:
            _, has_value, value = arg.partition("=")
            name = option_name(arg)
            if code and is_code(name):  # -e, --print, -pe
                inline = True
                index += 1 if has_value or not code_takes_next(name, args, index) else 2  # the code itself
                continue
            takes = name in file_options or name in value_options
            if takes and not has_value and index + 1 < len(args):
                value = args[index + 1]
                index += 1
            if name in file_options and (has_value or takes):
                files.append(value)
            if name in loaded and sink is not None and (has_value or takes):
                sink.append(value)
            index += 1
            continue
        if inline:
            index += 1  # an argument of the inline code
            continue
        found.append(arg)
        if arg not in keep_going:
            break
        index += 1
    return files, found


def interpreter_files(runtime: str, args, loaded=None) -> tuple[list, list]:
    """(preloaded files, entry script or subcommand words) of node/bun/deno arguments; the
    values of LOADED_OPTIONS go to ``loaded`` when given."""
    return positionals(args, INTERPRETER_VALUE_OPTIONS.get(runtime, frozenset()), 2,
                       keep_going=RUN_WORD.get(runtime, frozenset()), code=CODE_OPTIONS,
                       loaded=LOADED_OPTIONS.get(runtime, frozenset()), sink=loaded,
                       file_options=FILE_OPTIONS.get(runtime, frozenset()))  # fmt: skip


def entry_word(runtime: str, words) -> list:
    """The entry script among a runtime's leading words: after ``run`` (bun, deno) or deno's
    ``serve``/``test``/``bench``."""
    if words[:1] and words[0] in RUN_WORD.get(runtime, ()):
        return words[1:2]
    return words[:1]


def _leading(runtime: str, args, words=frozenset()) -> list:
    """[(option name, its value or '')] a runtime itself reads: before its entry script, skipping
    the leading ``words`` (bun's ``run``). Inline code (``-e``, ``-pe``) takes the next argument."""
    values = INTERPRETER_VALUE_OPTIONS.get(runtime, frozenset()) | FILE_OPTIONS.get(runtime, frozenset())
    found, index = [], 0
    while index < len(args) and args[index] != "--":
        arg = args[index]
        if not arg.startswith("-") or len(arg) == 1:
            if arg in words:
                index += 1
                continue
            break
        _, has_value, value = arg.partition("=")
        name = option_name(arg)
        takes = not has_value and (name in values or (is_code(name) and code_takes_next(name, args, index)))
        if takes:
            value = args[index + 1] if index + 1 < len(args) else ""
        found.append((name, value))
        index += 2 if takes else 1
    return found


def _leading_options(runtime: str, args) -> list:
    """Names of the options a runtime itself reads: those before its entry script."""
    return [name for name, _ in _leading(runtime, args)]


def bun_config(args) -> str:
    """The config file ``bun --config FILE`` / ``-c FILE`` uses instead of bunfig.toml, '' if none."""
    chosen = [value for name, value in _leading("bun", args, RUN_WORD["bun"]) if name in ("-c", "--config")]
    return chosen[-1] if chosen else ""


def local_path(value: str) -> str:
    """``file:///C:/x/a.js?q#f`` -> ``C:/x/a.js``; other values as they are. A ``file:`` URL
    naming another host (``file://server/share/x.js``, a Windows UNC share) or a relative one
    (``file:tmp/x.js``) gives ''."""
    if not value.lower().startswith("file:"):
        return value
    parts = urlsplit(value)
    if parts.netloc and parts.netloc.lower() != "localhost":
        return ""
    path = unquote(parts.path)
    if not path.startswith("/"):
        return ""  # file:tmp/x.js: resolved by the runtime against its own base, not measurable here
    return path[1:] if re.match(r"^/[A-Za-z]:", path) else path


def workdir(name: str, args) -> str:
    """The folder a runner switches to before running (``uv --directory D run x.py``), '' if none.
    Only the runner's own options count: reading stops at what it runs, so a server's argument
    (``uv run server.py --directory sub``) never moves where scripts are measured."""
    if name in INTERPRETERS:  # bun --preload ./p.ts --cwd sub: every value option is skipped alike
        chosen = [value for option, value in _leading(name, args, RUN_WORD.get(name, frozenset()))
                  if option in WORKDIR_OPTIONS.get(name, ())]  # fmt: skip
        return chosen[-1] if chosen else ""
    options = RUNNER_VALUE_OPTIONS.get(name, frozenset())
    found, index = "", 0
    while index < len(args):
        arg = args[index]
        if arg == "--":
            break
        option, has_value, value = arg.partition("=")
        if arg.startswith("-") and len(arg) > 1:
            takes = not has_value and (option in options or option in WORKDIR_OPTIONS.get(name, ()))
            if option in WORKDIR_OPTIONS.get(name, ()):
                found = value if has_value else (args[index + 1] if index + 1 < len(args) else "")
            index += 2 if takes else 1
            continue
        if arg not in RUNNER_WORDS:
            break
        index += 1
    return found


def python_parts(args) -> tuple[str, str]:
    """(kind, value) of ``python [options] ...``: ("module", NAME) for ``-m NAME`` (``-Im pip``,
    ``-W x -m pip``, ``-mpip``), ("code", "") for ``-c``, ("script", PATH) for the script file
    whatever its name, ("", "") for none."""
    index = 0
    while index < len(args):
        arg = args[index]
        if arg == "--":
            return ("script", args[index + 1]) if index + 1 < len(args) else ("", "")
        if arg == "-" or not arg.startswith("-"):
            return ("script", arg) if arg != "-" else ("", "")
        if arg.startswith("--"):
            index += 2 if arg in _PYTHON_LONG_VALUE else 1
            continue
        cluster = arg[1:]
        for position, flag in enumerate(cluster):
            rest = cluster[position + 1 :]
            if flag == "m":
                return "module", rest or (args[index + 1] if index + 1 < len(args) else "")
            if flag == "c":
                return "code", ""
            if flag in _PYTHON_VALUE_FLAGS:
                index += 0 if rest else 1  # the value is the next argument
                break
        index += 1
    return "", ""


def _container(args) -> str:
    """'' for ``run [--rm|-i|-e NAME]... IMAGE@sha256:<64 hex> [args]``, else why not."""
    if not args or args[0] != "run":
        return "컨테이너는 `run` 하위 명령으로 고정 이미지(@sha256:)만 실행할 수 있습니다."
    index = 1
    while index < len(args):
        arg = args[index]
        if arg in CONTAINER_FLAGS:
            index += 1
        elif arg in CONTAINER_ENV_FLAGS and index + 1 < len(args) and "=" not in args[index + 1]:
            index += 2  # a name only: the value comes from the confirmed environment
        elif arg.startswith("-"):
            return f"컨테이너 옵션 `{arg}`는 실행 확인으로 판단할 수 없어 쓸 수 없습니다."
        else:
            break
    image = args[index] if index < len(args) else ""
    if not PINNED_IMAGE.match(image):
        return "컨테이너 이미지는 내용으로 고정해야 합니다(`이름@sha256:<64자리>`)."
    return ""


def _positional_indexes(args, value_options, limit: int) -> list:
    """Indexes of the first ``limit`` positional arguments, option values skipped (not searched
    for by text, so ``uv run -P node node …`` finds the second ``node``)."""
    found, index = [], 0
    while index < len(args) and len(found) < limit:
        arg = args[index]
        if arg == "--":
            found.extend(range(index + 1, min(len(args), index + 1 + limit - len(found))))
            break
        if arg.startswith("-") and len(arg) > 1:
            index += 2 if "=" not in arg and _takes_value(arg, value_options) else 1
            continue
        found.append(index)
        index += 1
    return found


def _takes_value(arg: str, value_options) -> bool:
    """Whether a runner option takes the next argument: as written, or with one or two dashes
    (go reads ``--tags`` as ``-tags``). Short clusters (``-qP``, ``-Pzp``) are not read here:
    uv refuses them in its own options (``_runner``)."""
    bare = arg.lstrip("-")
    return arg in value_options or f"-{bare}" in value_options or f"--{bare}" in value_options


def _runner(name: str, args) -> str:
    """Install-on-run reason for a package manager or interpreter's own subcommand."""
    options = INTERPRETER_VALUE_OPTIONS.get(name) or RUNNER_VALUE_OPTIONS.get(name, frozenset())
    words = positionals(args, options, 2, keep_going=frozenset({"tool"}))[1]
    if any(words[: len(command)] == list(command) for command in SUBCOMMANDS.get(name, ())):
        return INSTALL_REASON
    if name == "uv" and words[:1] == ["run"]:
        where = _positional_indexes(args, RUNNER_VALUE_OPTIONS["uv"], 2)  # [index of run, index of target]
        own = args[: where[1]] if len(where) > 1 else list(args)  # uv's own options only
        if any(re.fullmatch(r"-[A-Za-z]{2,}.*", a) for a in own):
            # -qP node / -Pzp: a cluster or an attached value cannot be told apart without uv's full table
            return "uv 자신의 짧은 옵션은 붙여 쓰지 말고 따로 적어 주세요(예: -q -P 이름)."
        if any(REMOTE_PACKAGE.match(_value(a)) for a in own) or any(
            a.split("=")[0] in UV_WITH or re.fullmatch(r"-[A-Za-z]*w.*", a) for a in own if not a.startswith("--")
        ) or any(a.split("=")[0] in UV_WITH for a in own):
            return INSTALL_REASON  # uv run --with/-w/-qw PACKAGE: fetched for this run
        if len(where) > 1:
            if REMOTE_MODULE.match(args[where[1]]) or REMOTE_PACKAGE.match(args[where[1]]):
                return "실행할 때 내려받는 스크립트 대신 미리 설치한 MCP 실행 파일을 등록하세요."
            target = args[where[1] :]
            reason = blocked(target)  # uv run starts any command: judged like the command itself
            if reason:
                return reason
    go_where = _positional_indexes(args, RUNNER_VALUE_OPTIONS["go"], 2) if name == "go" else []
    go_own = args[: go_where[1]] if len(go_where) > 1 else list(args)  # go's options, not the program's
    if name == "go" and any(option_name(a).lstrip("-") in ("exec", "toolexec") for a in go_own if a.startswith("-")):
        return "go가 다른 프로그램을 거쳐 실행하는 -exec·-toolexec 대신 설치된 MCP 실행 파일을 등록하세요."
    if name == "go":
        run = positionals(args, RUNNER_VALUE_OPTIONS["go"], 2, keep_going=frozenset({"run"}))[1]
        if run[:1] == ["run"] and len(run) > 1 and "@" in run[1]:
            return "실행할 때 내려받는 모듈 대신 미리 설치한 MCP 실행 파일을 등록하세요."
    return ""


def blocked(argv, real_name: str = "") -> str:
    """Why this launch command is refused, or '' when only the user's confirmation decides.

    Options are read with the table of options that take a value (an option not in it is a
    flag); a runtime's loaded files and its entry script are judged, a server's own arguments
    after the entry script are not."""
    argv = [str(arg) for arg in argv or []]
    if not argv:
        return ""
    names = {program_name(argv[0])} | ({program_name(real_name)} if real_name else set())
    args = argv[1:]
    if names & WRAPPERS:
        if program_name(argv[0]) not in WRAPPERS:  # node found on PATH is a mise/volta shim
            return "등록한 실행 파일이 버전 관리 도구(mise·volta 등)의 shim입니다. 실제 설치 경로의 실행 파일을 등록하세요."
        return "감싸는 명령(env·timeout 등) 없이 MCP 서버 실행 파일을 직접 등록하세요."
    if names & SHELLS:
        return "셸로 실행하는 명령 대신 설치된 MCP 실행 파일을 등록하세요."
    if names & DOWNLOADERS:
        return "내려받아 실행하는 명령 대신 설치된 MCP 실행 파일을 등록하세요."
    loaded: list = []
    if "node" in names and {"--experimental-config-file", "--experimental-default-config-file"} & set(_leading_options("node", args)):
        return "node 설정 파일(node.config.json)로 실행하는 방식은 확인할 수 없어 쓸 수 없습니다."
    if "node" in names and "--run" in _leading_options("node", args):
        return "package.json 스크립트를 실행하는 대신 설치된 MCP 실행 파일을 등록하세요."
    for runtime in names & INTERPRETERS:  # node .../npx-cli.js, node --require .../npx-cli.js: the launcher itself
        read: list = []
        files, words = interpreter_files(runtime, args, read)
        if any(REMOTE_MODULE.match(value) for value in read):  # deno --import-map=https://…
            return "실행할 때 내려받는 설정·모듈 대신 로컬 파일을 등록하세요."
        entry = entry_word(runtime, words)
        if runtime == "bun" and entry and not re.match(r"^(?:\.{1,2}[\\/]|[\\/]|[A-Za-z]:[\\/])", entry[0]):
            # bun runs a package.json script before a file of the same name: only ./ or absolute paths
            return "bun은 package.json 스크립트가 같은 이름의 파일보다 먼저 실행되므로 `./server.ts`처럼 ./로 시작하는 경로나 절대 경로를 등록하세요."
        if runtime == "deno" and words[:1] == ["task"]:
            return "deno.json 작업(task) 대신 실행할 파일 경로를 등록하세요(`deno run 경로.ts`)."
        current = files + entry
        loaded += current
        for script in current:  # URLs only where the runtime reads one: a preload, a deno entry
            name = local_path(script).split("?")[0] if script in files or runtime == "deno" else script
            launcher = program_name(name)
            if launcher in INSTALL_ON_RUN:
                return INSTALL_REASON
            if launcher in PACKAGE_MANAGERS:
                return MANAGER_REASON
            if launcher in SUBCOMMANDS and script in entry:
                reason = _runner(launcher, args[args.index(script) + 1 :])
                if reason:
                    return reason
    if names & INSTALL_ON_RUN:
        return INSTALL_REASON
    if names & PACKAGE_MANAGERS:
        return MANAGER_REASON
    for name in names & (set(SUBCOMMANDS) | {"go"}):
        reason = _runner(name, args)
        if reason:
            return reason
    kind, value = python_parts(args) if "python" in names else ("", "")
    if kind == "module" and value.split(".")[0] in _INSTALL_MODULES:
        return "python -m으로 패키지를 설치·실행하는 대신 미리 설치한 MCP 실행 파일을 등록하세요."
    if "deno" in names:  # deno test/bench run every module they are given
        ends = args.index("--") if "--" in args else len(args)  # after -- come the tests' own arguments
        where = _positional_indexes(args[:ends], INTERPRETER_VALUE_OPTIONS["deno"], ends)
        if where and args[where[0]] in ("test", "bench") and any(REMOTE_MODULE.match(args[i]) for i in where[1:]):
            return "실행할 때 내려받는 모듈 대신 미리 설치한 MCP 실행 파일을 등록하세요."
    if any(REMOTE_MODULE.match(value) for value in loaded):
        return "실행할 때 내려받는 모듈 대신 미리 설치한 MCP 실행 파일을 등록하세요."
    if names & {"docker", "podman"} and args[:1] != ["mcp"]:
        reason = _container(args)
        if reason:
            return reason
    if any(REMOTE_PACKAGE.match(_value(arg)) for arg in loaded):  # a server's own arguments are its business
        return "저장소 주소(git+·github: 등)에서 받는 패키지 대신 미리 설치한 MCP 실행 파일을 등록하세요."
    return ""
