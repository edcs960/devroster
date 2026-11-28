"""Audit invariants (T-35): standards from the 2026-11-20 audit, held by tests.

Remaining violations are listed (like tests/test_architecture.py's KNOWN_*) and the lists only
shrink: a new violation fails, and a fixed one fails until it is removed from its list. Later
work moves them in one direction only — T-33 (English messages), T-39 (process lifecycle), T-51
(module size), T-30 (sensitive-path rules, which will add its own checks here).
"""

import json
import tomllib
from collections import Counter
from pathlib import Path
from types import SimpleNamespace

import audit_scan as A
import pytest
from cli_fakes import route_runs

# Modules allowed to create processes directly (subprocess.Popen, os.system/spawn*/exec*, ...).
# `subprocess.run`/`check_output` (short synchronous calls) are out of scope here.
# AI CLIs start only through `runners.process.run_cli` (T-39), which uses pipe_ownership.spawn.
KNOWN_PROCESS_SPAWNERS = {
    "agent_dev/adapters/cli_login.py",
    "agent_dev/adapters/external_tools.py",
    "agent_dev/adapters/guarded_verification.py",
    "agent_dev/adapters/pipe_ownership.py",
    "agent_dev/adapters/preview_host.py",
    "agent_dev/adapters/process_guard.py",
    "agent_dev/adapters/source_jobs.py",
    "agent_dev/adapters/stdio_transport.py",
}

LARGE_MODULE_LIMIT = 800
# Modules over the limit and their ceiling (decision D1: lines on 2026-11-27 + 50, fixed — the
# test never recalculates or raises it). Going over means splitting the module (T-51) or raising
# the number in the same PR with the reason in a comment next to it, where review sees it.
KNOWN_LARGE_MODULES = {
    "agent_dev/adapters/agent_console.py": 949,
    "agent_dev/adapters/backup.py": 1183,
    "agent_dev/adapters/command_line.py": 1189,
    "agent_dev/adapters/deliverable_drafts.py": 871,
    "agent_dev/adapters/development_review.py": 886,
    "agent_dev/adapters/integrations.py": 855,
    "agent_dev/adapters/messenger.py": 863,
    "agent_dev/adapters/project_setup.py": 1615,
    "agent_dev/adapters/requirement_changes.py": 1195,
    "agent_dev/adapters/state/sqlite/store.py": 1059,
    "agent_dev/adapters/storage_migration.py": 1182,
    "agent_dev/adapters/studio_generation.py": 1306,
    "agent_dev/adapters/studio_handoff.py": 852,
    "agent_dev/adapters/traceability.py": 1107,
    "agent_dev/adapters/wiki_knowledge.py": 958,
    "agent_dev/adapters/workflow_runtime.py": 885,
    "agent_dev/application/studio.py": 1071,
    "agent_dev/application/workflow_dag.py": 968,
}

KNOWN_ENGLISH_FILE = Path(__file__).with_name("audit_known_english.json")


@pytest.fixture(scope="module")
def sources():
    return dict(A.modules())


def test_only_known_modules_create_processes(sources):
    spawning = {path for path, source in sources.items() if A.spawn_calls(source)}
    new = sorted(spawning - KNOWN_PROCESS_SPAWNERS)
    assert not new, f"새 모듈이 프로세스를 직접 만듭니다(러너 공통 수명주기 T-39를 쓰세요): {new}"
    gone = sorted(KNOWN_PROCESS_SPAWNERS - spawning)
    assert not gone, f"더 이상 프로세스를 직접 만들지 않습니다. KNOWN_PROCESS_SPAWNERS에서 지우세요: {gone}"


def test_runners_never_create_processes_themselves(sources):
    direct = sorted(p for p, s in sources.items() if p.startswith("agent_dev/runners/") and A.spawn_calls(s))
    assert not direct, f"러너가 프로세스를 직접 만듭니다. runners.process.run_cli를 쓰세요(T-39): {direct}"


def test_large_modules_are_listed_and_do_not_grow(sources):
    sizes = {path: A.line_count(source) for path, source in sources.items()}
    new = sorted(path for path, size in sizes.items() if size > LARGE_MODULE_LIMIT and path not in KNOWN_LARGE_MODULES)
    assert not new, f"{LARGE_MODULE_LIMIT}줄을 넘는 새 모듈입니다(나누세요): {[(p, sizes[p]) for p in new]}"
    shrunk = sorted(path for path in KNOWN_LARGE_MODULES if sizes.get(path, 0) <= LARGE_MODULE_LIMIT)
    assert not shrunk, f"{LARGE_MODULE_LIMIT}줄 이하가 됐습니다. KNOWN_LARGE_MODULES에서 지우세요: {shrunk}"
    grown = sorted((path, sizes[path], cap) for path, cap in KNOWN_LARGE_MODULES.items() if sizes[path] > cap)
    assert not grown, f"상한을 넘었습니다(나누거나, 같은 PR에서 상한과 이유를 적으세요): {grown}"


def test_english_user_messages_only_shrink(sources):
    known = Counter(tuple(item) for item in json.loads(KNOWN_ENGLISH_FILE.read_text(encoding="utf-8"))["messages"])
    missing = [key for key in A.BASES if key[0] not in sources or f"class {key[1]}(" not in sources[key[0]]]
    assert not missing, f"오류 기준 클래스가 옮겨졌습니다. audit_scan.BASES를 고치세요: {missing}"
    current = Counter(A.english_messages(sources))
    new = sorted((current - known).elements())
    assert not new, f"사용자에게 보이는 오류 문구는 한국어로 쓰세요(새 영어 문구): {new[:10]}"
    fixed = sorted((known - current).elements())
    assert not fixed, f"번역되었거나 사라진 문구입니다. {KNOWN_ENGLISH_FILE.name}에서 지우세요: {fixed[:10]}"


# ---- sensitive paths and runner permissions (current baseline; T-30 adds its rules) ---------


@pytest.mark.parametrize(
    "name",
    [
        ".ssh", "credentials", "secrets",
        ".env", ".env.local", ".ENV.production",
        "server.pem", "tls.key", "cert.p12", "store.pfx", "CERT.PEM", "id.KEY",
        "id_rsa", "id_ed25519", "credentials.json", "service-account.json",
    ],
)
def test_source_explorer_blocks_every_sensitive_branch(name):
    from agent_dev.adapters.source_explorer import forbidden

    assert forbidden(name), name


@pytest.mark.parametrize("name", ["main.py", "env.py", "keys.py", "README.md", "environment.ts", "secret_sauce.py", "keyboard.js"])
def test_source_explorer_allows_ordinary_names(name):
    from agent_dev.adapters.source_explorer import forbidden

    assert not forbidden(name), name


BYPASS_FLAGS = ("--dangerously-skip-permissions", "bypassPermissions", "--yolo", "danger-full-access", "--dangerously-bypass-approvals-and-sandbox")


@pytest.mark.parametrize("provider", ["claude_cli", "codex_cli"])
def test_runner_argv_has_no_permission_bypass(tmp_path, monkeypatch, provider):
    from agent_dev.core.models import AgentConfig, PipelineStep, Task
    from agent_dev.runners.claude_cli import ClaudeCliRunner
    from agent_dev.runners.codex_cli import CodexCliRunner

    calls = []

    class Process:
        pid = 123456789
        returncode = 0

        def __init__(self, command, **kwargs):
            calls.append(command)

        def communicate(self, **kwargs):
            return "done", ""

    monkeypatch.setattr("subprocess.Popen", Process)
    route_runs(monkeypatch, Process)
    # `codex exec --help` / `mcp list` probes: no real CLI is started.
    monkeypatch.setattr("subprocess.run", lambda *a, **k: SimpleNamespace(returncode=0, stdout="", stderr=""))
    factory = ClaudeCliRunner if provider == "claude_cli" else CodexCliRunner
    runner = factory(
        {
            "load_env_files": False,
            "inject_shared_mcp": False,
            "inline_prompt": True,
            "workspace_path": str(tmp_path),
            "process_registry_path": str(tmp_path / "registry.json"),
        }
    )
    step = PipelineStep("developer", "dev", "output.md", "prompt.md")
    runner.run(Task.from_dict({"id": "T", "title": "작업"}), AgentConfig("dev", "dev", "", True, ""), step, "prompt")
    assert isinstance(calls[-1], list), calls[-1]
    argv = " ".join(map(str, calls[-1]))
    assert not [flag for flag in BYPASS_FLAGS if flag in argv], argv


def test_gemini_runner_passes_a_deny_all_admin_policy(tmp_path, monkeypatch):
    from agent_dev.core.models import AgentConfig, PipelineStep, Task
    from agent_dev.runners.gemini_cli import GeminiCliRunner

    monkeypatch.setattr("agent_dev.runners.gemini_cli.subprocess.run", lambda *a, **k: SimpleNamespace(returncode=0, stdout="--admin-policy"))
    monkeypatch.setattr(GeminiCliRunner, "preflight", lambda self: None)
    captured = []

    class Process:
        pid, returncode = 991098, 0

        def __init__(self, argv, **kwargs):
            assert isinstance(argv, list), argv
            captured.append((argv, Path(argv[argv.index("--admin-policy") + 1]).read_text(encoding="utf-8")))

        def communicate(self, **kwargs):
            return json.dumps({"response": "ok"}), ""

    monkeypatch.setattr("agent_dev.runners.gemini_cli.subprocess.Popen", Process)
    route_runs(monkeypatch, Process)
    runner = GeminiCliRunner({"workspace_path": str(tmp_path), "process_registry_path": str(tmp_path / "p.json")})
    step = PipelineStep("dev", "dev", "output", "prompt")
    runner.run(Task.from_dict({"id": "T", "title": "작업"}), AgentConfig("dev", "dev", "", True, ""), step, "prompt")
    argv, policy = captured[-1]
    assert not [flag for flag in BYPASS_FLAGS if flag in " ".join(argv)]
    rules = tomllib.loads(policy)["rule"]
    assert any(r.get("toolName") == "*" and r.get("decision") == "deny" and isinstance(r.get("priority"), int) for r in rules), rules


# ---- the scanners themselves -----------------------------------------------------------------


@pytest.mark.parametrize(
    "source",
    [
        "import subprocess\nsubprocess.Popen(['x'])",
        "import subprocess as sp\nsp.Popen(['x'])",
        "from subprocess import Popen as launch\nlaunch(['x'])",
        "def f():\n    import subprocess\n    subprocess.Popen(['x'])",
        "import subprocess\ngetattr(subprocess, 'Popen')(['x'])",
        "import os\nos.system('x')",
        "import os\nos.execvp('x', ['x'])",
        "import os\nos.spawnl(os.P_WAIT, 'x')",
        "import asyncio\nasyncio.create_subprocess_exec('x')",
        "import pty\npty.spawn('x')",
    ],
)
def test_spawn_scanner_finds(source):
    assert A.spawn_calls(source), source


@pytest.mark.parametrize(
    "source",
    [
        "import subprocess\nsubprocess.run(['x'])",
        "import subprocess\nsubprocess.check_output(['x'])",
        "class P:\n    def Popen(self): pass\nP().Popen()",
        "import os\nos.path.exists('x')",
        "import subprocess\nname = 'Popen'\ngetattr(subprocess, name)",
    ],
)
def test_spawn_scanner_ignores(source):
    assert not A.spawn_calls(source), source


ERRORS = "class DomainError(Exception):\n    def __init__(self, code, message):\n        super().__init__(message)\n"
STUDIO = "class StudioError(ValueError):\n    def __init__(self, message, status=400):\n        super().__init__(message)\n"


def _messages(**files):
    sources = {"agent_dev/domain/errors.py": ERRORS, "agent_dev/domain/studio.py": STUDIO}
    sources.update({f"agent_dev/{name}.py": source for name, source in files.items()})
    return sorted(m for _, _, m in A.english_messages(sources))


def test_message_scanner_reads_positions_forms_and_helpers():
    found = _messages(
        a=(
            "from agent_dev.domain.errors import DomainError\n"
            "from agent_dev.domain.studio import StudioError\n"
            "MESSAGE = 'Constant message here.'\n"
            "def invalid(message):\n    raise DomainError('X', message)\n"
            "DomainError('INPUT', 'Positional English text.')\n"
            "DomainError('INPUT', message='Keyword English text.')\n"
            "DomainError('INPUT', f'Formatted {name} text.')\n"
            "DomainError('INPUT', 'Joined text ' + name)\n"
            "DomainError('INPUT', MESSAGE)\n"
            "DomainError('INPUT', '한국어 문구입니다.')\n"
            "DomainError('INTERRUPTED_CHANGES', 'INTERRUPTED_CHANGES')\n"
            "invalid('Helper English text.')\n"
            "StudioError('Studio English text.', 409)\n"
        ),
        b="def invalid(value):\n    return value\ninvalid('Not an error helper.')\n",
        c="from agent_dev.a import invalid as bad\nbad('Imported helper text.')\n",
    )
    assert found == sorted([
        "Positional English text.", "Keyword English text.", "Formatted {} text.", "Joined text {}",
        "Constant message here.", "Helper English text.", "Studio English text.", "Imported helper text.",
    ])


def test_message_scanner_resolves_imports_not_names():
    found = _messages(
        alias="from agent_dev.domain.errors import DomainError as DE\nDE('INPUT', 'Aliased class text.')\n",
        nested="def f():\n    from agent_dev.domain.errors import DomainError\n    DomainError('INPUT', 'Imported inside a function.')\n",
        reexport="from agent_dev.alias import DE\nDE('INPUT', 'Re-exported class text.')\n",
        unrelated="from somewhere.other import DomainError\nDomainError('INPUT', 'Unrelated class text.')\n",
        local="class DomainError(Exception):\n    pass\nDomainError('INPUT', 'Own unrelated class text.')\n",
        undefined="DomainError('INPUT', 'Never imported text.')\n",
    )
    assert found == ["Aliased class text.", "Imported inside a function.", "Re-exported class text."]


def test_message_scanner_checks_subclass_init_messages():
    found = _messages(
        sub=(
            "from agent_dev.domain.errors import DomainError\n"
            "class TransportTimeout(DomainError):\n"
            "    def __init__(self, seconds):\n"
            "        super().__init__('TIMEOUT', f'Transport timed out after {seconds}s.')\n"
            "class Plain(DomainError):\n    pass\n"
            "class Located(DomainError):\n"
            "    def __init__(self, message, *, node=None):\n"
            "        super().__init__('INPUT', message)\n"
            "class Keyed(DomainError):\n"
            "    def __init__(self, *, text):\n"
            "        super().__init__('INPUT', message=text)\n"
            "class Deeper(Located):\n    pass\n"
            "Plain('INPUT', 'Inherited positions text.')\n"
            "Located('Passed through text.', node='n')\n"
            "Located(message='Passed through keyword.')\n"
            "Keyed(text='Keyword only text.')\n"
            "Deeper('Grandchild text.')\n"
            "TransportTimeout(3)\n"
        ),
    )
    assert found == sorted([
        "Inherited positions text.", "Transport timed out after {}s.", "Passed through text.",
        "Passed through keyword.", "Keyword only text.", "Grandchild text.",
    ])


def test_is_english_rules():
    assert A.is_english("Runner timed out.")
    assert not A.is_english("시간이 초과됐습니다 (timeout).")
    assert not A.is_english("INTERRUPTED_CHANGES")
    assert not A.is_english("OK")


# ---- T-30: one list of secret names ------------------------------------------------------------

SECRET_LITERALS = {"id_rsa", "id_ed25519", ".pem", "credentials.json", ".ssh", "service-account.json", ".npmrc"}


def test_secret_names_live_in_one_module(sources):
    import ast

    stray = sorted(
        (path, node.lineno, node.value)
        for path, source in sources.items()
        if path != "agent_dev/domain/sensitive_paths.py"
        for node in ast.walk(ast.parse(source))
        if isinstance(node, ast.Constant) and isinstance(node.value, str) and node.value in SECRET_LITERALS
    )
    assert not stray, f"비밀 경로 이름은 agent_dev/domain/sensitive_paths.py 목록에만 두세요: {stray}"


def test_every_boundary_uses_the_whole_list(tmp_path, monkeypatch):
    """A name dropped from the list would vanish from the explorer and the Claude rules together."""
    from agent_dev.adapters.source_explorer import forbidden
    from agent_dev.core import cli_home
    from agent_dev.domain import sensitive_paths as S

    deny = cli_home.claude_permission_rules([tmp_path])["deny"]
    for name in [*S.SECRET_NAMES, *S.SECRET_DIRS, *(p + "x" for p in S.SECRET_PREFIXES), *("a" + s for s in S.SECRET_SUFFIXES)]:
        assert forbidden(name), name
    patterns = [cli_home._any_case(n) for n in [*S.SECRET_NAMES, *S.SECRET_DIRS, *S.SECRET_PREFIXES, *S.SECRET_SUFFIXES]]
    for tool in ("Read", "Edit"):  # reading and editing are denied separately; neither may go missing
        rules = " ".join(rule for rule in deny if rule.startswith(tool + "("))
        missing = [pattern for pattern in patterns if pattern not in rules]
        assert not missing, (tool, missing)
