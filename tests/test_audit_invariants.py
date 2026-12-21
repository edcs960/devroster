"""Audit invariants (T-35): standards from the 2026-11-20 audit, held by tests.

Remaining violations are listed (like tests/test_architecture.py's KNOWN_*) and the lists only
shrink: a new violation fails, and a fixed one fails until it is removed from its list. Later
work moves them in one direction only — T-33 (English messages), T-39 (process lifecycle), T-51
(module size and imports inside functions, frozen per file by T-97), T-30 (sensitive-path rules,
which will add its own checks here).
"""

import json
import tomllib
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
    "agent_dev/adapters/command_line.py": 1184,
    "agent_dev/adapters/deliverable_drafts.py": 871,
    "agent_dev/adapters/development_review.py": 886,
    "agent_dev/adapters/messenger.py": 863,
    "agent_dev/adapters/project_setup.py": 1612,
    "agent_dev/adapters/requirement_changes.py": 1195,
    "agent_dev/adapters/state/sqlite/store.py": 1059,
    "agent_dev/adapters/storage_migration.py": 1182,
    "agent_dev/adapters/studio_generation.py": 1306,
    "agent_dev/adapters/studio_handoff.py": 852,
    "agent_dev/adapters/traceability.py": 1107,
    "agent_dev/adapters/wiki_knowledge.py": 958,
    "agent_dev/application/studio.py": 1071,
    "agent_dev/application/workflow_dag.py": 968,
}

# Modules that still replace a file without core.io.replace_file (T-102). Windows cannot replace a
# file another handle has open, so every save goes through replace_file, which waits that out.
# These stay as they are: each target is a new unique name or the failure is already swallowed by
# design, and the first two carry the T-39 run lifecycle's timing contract.
KNOWN_DIRECT_REPLACES = {
    "agent_dev/adapters/bounded_process.py",  # a fresh unique entry name, nothing to collide with
    "agent_dev/adapters/process_guard.py",  # supervisor start record, OSError already swallowed
    "agent_dev/adapters/live_log.py",  # a failed move keeps the log beside its folder by design
    "agent_dev/core/io.py",  # replace_file itself
}

# Imports inside functions per file (T-97): only shrink. New code imports at module level; a
# platform-only module goes under a module-level `if sys.platform == ...:` guard instead.
KNOWN_LAZY_IMPORTS_FILE = Path(__file__).with_name("audit_known_lazy_imports.json")


@pytest.fixture(scope="module")
def sources():
    return dict(A.modules())


def test_only_known_modules_create_processes(sources):
    spawning = {path for path, source in sources.items() if A.spawn_calls(source)}
    new = sorted(spawning - KNOWN_PROCESS_SPAWNERS)
    assert not new, f"새 모듈이 프로세스를 직접 만듭니다(러너 공통 수명주기 T-39를 쓰세요): {new}"
    gone = sorted(KNOWN_PROCESS_SPAWNERS - spawning)
    assert not gone, f"더 이상 프로세스를 직접 만들지 않습니다. KNOWN_PROCESS_SPAWNERS에서 지우세요: {gone}"


def test_only_known_modules_replace_files_directly(sources):
    replacing = {path for path, source in sources.items() if A.replace_calls(source)}
    new = sorted(replacing - KNOWN_DIRECT_REPLACES)
    assert not new, f"새 모듈이 파일을 직접 교체합니다(Windows 공유 위반을 기다리는 core.io.replace_file을 쓰세요): {new}"
    gone = sorted(KNOWN_DIRECT_REPLACES - replacing)
    assert not gone, f"더 이상 파일을 직접 교체하지 않습니다. KNOWN_DIRECT_REPLACES에서 지우세요: {gone}"


def test_the_replace_scanner_sees_aliases_and_paths():
    source = """
import os as system
from os import replace as swap
system.replace("a", "b")
swap("a", "b")
Path("a").replace(target)
Path("a").replace(target=other)
"text".replace("a", "b")
moment.replace(tzinfo=None)
"""
    assert A.replace_calls(source) == [4, 5, 6, 7]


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


# English user-facing error messages (T-35, T-33, T-107): none, anywhere. The scanner must still
# see the error classes (BASES) and follow inheritance and imports, checked with a canary below.
CANARY_MODULE = "agent_dev/adapters/zz_audit_canary.py"
CANARY_SOURCE = (
    "from agent_dev.domain.errors import DomainError, ErrorCode\n"
    "from agent_dev.adapters.cli_sandbox import CliSandboxRefused\n"
    "def first():\n"
    "    raise DomainError(ErrorCode.INVALID_INPUT, 'Canary base message here.')\n"
    "def second():\n"
    "    raise CliSandboxRefused('Canary subclass message here.')\n"
)
CANARY_MESSAGES = {"Canary base message here.", "Canary subclass message here."}


def english_problems(sources):
    """The failure text for English user-facing error messages, or "" when there are none."""
    missing = [key for key in A.BASES if key[0] not in sources or f"class {key[1]}(" not in sources[key[0]]]
    if missing:
        return f"오류 기준 클래스가 옮겨졌습니다. audit_scan.BASES를 고치세요: {missing}"
    seen = {message for path, _, message in A.english_messages({**sources, CANARY_MODULE: CANARY_SOURCE})
            if path == CANARY_MODULE}  # fmt: skip
    if seen != CANARY_MESSAGES:
        return f"스캐너가 상속·import를 따라가지 못합니다(카나리아 문구 중 찾은 것: {sorted(seen)}). audit_scan을 고치세요."
    found = A.english_messages(sources)
    if found:
        return f"사용자에게 보이는 오류 문구는 한국어로 쓰세요(영어 문구 {len(found)}개): {sorted(found)[:10]}"
    return ""


def test_no_english_user_messages(sources):
    problems = english_problems(sources)
    assert not problems, problems


def test_english_problems_catch_a_moved_base_class(sources):
    renamed = {**sources, "agent_dev/domain/errors.py": sources["agent_dev/domain/errors.py"].replace(
        "class DomainError(", "class DomainFailure(")}  # fmt: skip
    assert "audit_scan.BASES" in english_problems(renamed)
    without = {path: source for path, source in sources.items() if path != "agent_dev/domain/errors.py"}
    assert "audit_scan.BASES" in english_problems(without)
    assert "audit_scan.BASES" in english_problems({})


def test_english_problems_catch_a_broken_import_trail(sources, monkeypatch):
    # The subclass is found through its import: with the trail cut, the canary shows it.
    cut = {**sources, "agent_dev/adapters/cli_sandbox.py": sources["agent_dev/adapters/cli_sandbox.py"].replace(
        "class CliSandboxRefused(DomainError)", "class CliSandboxRefused(Exception)")}  # fmt: skip
    assert "카나리아" in english_problems(cut)
    monkeypatch.setattr(A, "error_classes", lambda trees, bound: {})
    assert "카나리아" in english_problems(sources)


def test_english_problems_show_a_new_english_message(sources):
    added = {**sources, "agent_dev/adapters/zz_new.py": CANARY_SOURCE}
    text = english_problems(added)
    assert "영어 문구 2개" in text and "Canary base message here." in text


def lazy_import_problems(sources, baseline):
    """The failure text for imports inside functions (T-97), or "" when the counts match."""
    found = {path: A.lazy_imports(source) for path, source in sources.items()}
    current = {path: len(items) for path, items in found.items() if items}
    grown, new, shrunk, gone = A.lazy_import_drift(current, baseline)
    lines = []
    if grown or new:
        lines.append("함수 안 import가 늘었습니다. 새 import는 모듈 최상위에 두세요(T-97). "
                     "git diff에서 새로 넣은 함수 안 import를 찾으세요:")
        for path, old, now in grown + new:
            lines.append(f"  {path}: 상한 {old} → 현재 {now}")
            lines += [f"    {line}행 {function}: {module}" for line, function, module in found[path]]
    if shrunk or gone:
        lines.append(f"함수 안 import가 줄었습니다. {KNOWN_LAZY_IMPORTS_FILE.name}을 이렇게 고치세요"
                     "(쉼표는 앞뒤 항목에 맞추세요):")
        lines += [f'  "{path}": {now}' for path, _, now in shrunk]
        lines += [f"  {path}: 지우세요" for path, _, _ in gone]
    if lines:
        lines.append(f"합계: 기준선 {sum(baseline.values())} → 현재 {sum(current.values())}")
    return "\n".join(lines)


def test_imports_inside_functions_only_shrink(sources):
    baseline = A.validate_lazy_baseline(KNOWN_LAZY_IMPORTS_FILE.read_text(encoding="utf-8"))
    problems = lazy_import_problems(sources, baseline)
    assert not problems, problems


def test_lazy_import_scanner_counts_what_runs_when_called():
    lines = [
        "import os",                                   # 1 module level
        "if os.name == 'nt':",
        "    import msvcrt",                           # 3 module-level guard
        "try:",
        "    import tomllib",                          # 5 module-level try
        "except ImportError:",
        "    tomllib = None",
        "from typing import TYPE_CHECKING",
        "if TYPE_CHECKING:",
        "    from agent_dev.domain import x",          # 10
        "class Top:",
        "    import json",                             # 12 class body
        "    def method(self):",
        "        from . import sibling",               # 14 counted
        "        if self:",
        "            import a.b, c",                   # 16 counted once
        "def outer(arg=__import__('json')):",          # 17 default of a def: counted (conservative)
        "    async def inner():",
        "        from ..pkg import mod",               # 19 counted
        "    class Local:",
        "        import inside_class",                 # 21 counted (inside a function)
        "        def m(self):",
        "            import deep",                     # 23 counted
        "    with open('x'):",
        "        from x import (y, z)",                # 25 counted once
        "    return lambda: __import__('lazy')",       # 26 counted
        "text = 'import nothing'  # import nothing",
        "",
    ]
    source = "\n".join(lines)
    assert A.lazy_imports(source) == [
        (14, "Top.method", "."),
        (16, "Top.method", "a.b, c"),
        (17, "outer", "json"),
        (19, "outer.inner", "..pkg"),
        (21, "outer", "inside_class"),
        (23, "outer.Local.m", "deep"),
        (25, "outer", "x"),
        (26, "outer.<lambda>", "lazy"),
    ]


def test_lazy_import_scanner_follows_dynamic_import_aliases():
    lines = [
        "import importlib",
        "import builtins",
        "from importlib import import_module as load",
        "again = grab",  # bound before grab itself: aliases are followed until nothing changes
        "grab = __import__",
        "def f(name):",
        "    importlib.import_module('a')",
        "    load('b')",
        "    import_module(name)",
        "    grab('c')",
        "    again('d')",
        "    builtins.__import__('e')",
        "    importlib.__import__('f')",
        "    other(name)",
        "",
    ]
    source = "\n".join(lines)
    assert [module for _, _, module in A.lazy_imports(source)] == ["a", "b", "?", "c", "d", "e", "f"]
    assert A.lazy_imports("load = __import__\nload('x')\n") == []  # module level


def test_lazy_import_scanner_counts_references_and_indirect_forms():
    lines = [
        "import importlib as il",
        "from typing import Any, Callable",
        "typed: Callable[[str], Any] = il.import_module",
        "def a(name, importer=il.import_module):",          # 4 default argument: a reference
        "    return importer(name)",
        "def b(name):",
        "    return typed(name)",                           # 7 annotated alias
        "def c():",
        "    return getattr(il, 'import_module')('colorsys')",  # 9 literal getattr
        "def d():",
        "    return __builtins__['__import__']('wave')",    # 11 literal subscript
        "def e(name):",
        "    if (load := il.import_module):",               # 13 walrus binds an alias
        "        return load(name)",                        # 14 and its call counts again
        "def f(names):",
        "    return list(map(il.import_module, names))",    # 16 passed on as a value
        "class C:",
        "    pick = lambda self: 1",
        "",
    ]
    assert A.lazy_imports("\n".join(lines)) == [
        (4, "a", "?"), (7, "b", "?"), (9, "c", "colorsys"), (11, "d", "wave"),
        (13, "e", "?"), (14, "e", "?"), (16, "f", "?"),
    ]
    assert A.lazy_imports("class C:\n    pick = lambda: __import__('x')\n") == [(2, "C.<lambda>", "x")]


def test_lazy_import_drift_reports_every_direction():
    baseline = {"agent_dev/a.py": 3, "agent_dev/b.py": 2, "agent_dev/c.py": 1}
    current = {"agent_dev/a.py": 4, "agent_dev/b.py": 1, "agent_dev/d.py": 1}
    assert A.lazy_import_drift(current, baseline) == (
        [("agent_dev/a.py", 3, 4)], [("agent_dev/d.py", 0, 1)],
        [("agent_dev/b.py", 2, 1)], [("agent_dev/c.py", 1, 0)],
    )
    # Moving one import between files keeps the total but still fails on both files.
    assert A.lazy_import_drift({"agent_dev/a.py": 2, "agent_dev/b.py": 3}, {"agent_dev/a.py": 3, "agent_dev/b.py": 2}) == (
        [("agent_dev/b.py", 2, 3)], [], [("agent_dev/a.py", 3, 2)], [],
    )
    assert A.lazy_import_drift(dict(baseline), baseline) == ([], [], [], [])


def test_lazy_import_problems_show_both_directions_at_once():
    sources = {"agent_dev/a.py": "def f():\n    import json\n    import os\n", "agent_dev/b.py": "x = 1\n"}
    text = lazy_import_problems(sources, {"agent_dev/a.py": 1, "agent_dev/b.py": 1})
    assert "상한 1 → 현재 2" in text and "2행 f: json" in text and "3행 f: os" in text
    assert "agent_dev/b.py: 지우세요" in text and "합계: 기준선 2 → 현재 2" in text
    assert lazy_import_problems(sources, {"agent_dev/a.py": 2}) == ""
    # A file that only shrank (not to 0) fails with the exact line to paste.
    text = lazy_import_problems(sources, {"agent_dev/a.py": 3})
    assert '  "agent_dev/a.py": 2' in text and "줄었습니다" in text and "늘었습니다" not in text
    # A new file starts from 0 and fails on its own, listing its imports.
    text = lazy_import_problems({**sources, "agent_dev/n.py": "def g():\n    import re\n"}, {"agent_dev/a.py": 2})
    assert "agent_dev/n.py: 상한 0 → 현재 1" in text and "2행 g: re" in text and "줄었습니다" not in text


@pytest.mark.parametrize("text", [
    '{"_comment": "", "files": {"agent_dev/a.py": 1, "agent_dev/a.py": 2}}',
    '{"_comment": "", "files": {"agent_dev/a.py": 0}}',
    '{"_comment": "", "files": {"agent_dev/a.py": true}}',
    '{"_comment": "", "files": {"agent_dev/a.py": 1.0}}',
    '{"_comment": "", "files": {"agent_dev/b.py": 1, "agent_dev/a.py": 1}}',
    '{"_comment": "", "files": {"scripts/a.py": 1}}',
    '{"_comment": "", "files": {"agent_dev/../a.py": 1}}',
    '{"_comment": "", "files": {}, "extra": 1}',
    '{"files": {}}',
])
def test_lazy_import_baseline_format_is_strict(text):
    with pytest.raises(ValueError):
        A.validate_lazy_baseline(text)


def test_lazy_import_baseline_file_is_sorted_json():
    text = KNOWN_LAZY_IMPORTS_FILE.read_text(encoding="utf-8")
    data = json.loads(text)
    assert text == json.dumps(data, ensure_ascii=False, indent=2) + "\n"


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


def test_message_scanner_reads_helpers_by_where_the_message_goes():
    """T-107: a helper is any module function that hands a parameter to an error class's message
    and raises or returns it, read at that parameter's place; a conditional message is read on
    both branches. A parameter that only shares a name with a message is no helper."""
    found = _messages(
        helpers=(
            "from agent_dev.domain.errors import DomainError\n"
            "def _require(fact, code, message):\n    if not fact:\n        raise DomainError(code, message)\n"
            "def _error(code, message):\n    return DomainError(code, message)\n"
            "def _keyed(*, text):\n    raise DomainError('X', message=text)\n"
            "def _either(short, long, fit):\n    if fit:\n        raise DomainError('X', short)\n    raise DomainError('X', long)\n"
            "_either('짧은 한국어입니다.', 'Second message place text.', True)\n"
            "_require(False, 'X', 'Third place text.')\n"
            "_require(False, 'X', message='Keyword place text.')\n"
            "raise _error('X', 'Returned helper text.')\n"
            "_keyed(text='Keyword only helper text.')\n"
            "DomainError('X', 'Left branch text.' if ok else 'Right branch text.')\n"
            "DomainError('X', '한국어 문구입니다.' if ok else 'Only one branch text.')\n"
        ),
        inputs=(
            "from agent_dev.domain.errors import DomainError\n"
            "def items_of(text):\n    if not text:\n        raise DomainError('X', '목록이 비었습니다.')\n    return text.split()\n"
            "def publish_repository(target, *, message):\n    if not target:\n        raise DomainError('X', '대상이 없습니다.')\n    return message\n"
            "items_of('Plain input text here.')\n"
            "publish_repository('t', message='Commit message text.')\n"
        ),
    )
    assert found == sorted([
        "Third place text.", "Keyword place text.", "Returned helper text.", "Keyword only helper text.",
        "Left branch text.", "Right branch text.", "Only one branch text.", "Second message place text.",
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
