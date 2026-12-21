"""Final argv of the Claude, Codex and Gemini CLIs (T-36, T-74): every single-value option at
most once, Codex `-c` keys never repeated, the isolation and approval options exactly once.

The argv comes from the product paths themselves (CliRunnerAdapter.execute(), Studio
cli_generate(), resume) with a fake Popen; nothing re-creates the extra arguments by hand.
"""

import contextlib
import json
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace
from typing import ClassVar

import pytest
from cli_fakes import route_runs

pytest_plugins = ["test_workflow_runtime"]

from test_workflow_dag import prepare
from test_workflow_session_execution import graph

from agent_dev.domain.contracts import PhaseRequest
from agent_dev.domain.errors import DomainError, ErrorCode
from agent_dev.domain.role_policy import policy, session_policy

# Options each CLI may receive and how many values each takes. An option missing here fails
# the test, so a new option is added here on purpose (and checked for repeats).
OPTIONS = {
    "claude_cli": {
        "--print": 0, "--verbose": 0, "--strict-mcp-config": 0,
        "--output-format": 1, "--permission-mode": 1, "--model": 1, "--effort": 1, "--resume": 1,
        "--add-dir": 1, "--mcp-config": 1, "--setting-sources": 1, "--settings": 1,
        "--append-system-prompt": 1, "--tools": 1, "--allowedTools": 1, "--disable-slash-commands": 0,
    },
    "codex_cli": {
        "--skip-git-repo-check": 0, "--json": 0, "--ignore-rules": 0,
        "-C": 1, "--sandbox": 1, "--output-last-message": 1, "--add-dir": 1, "--model": 1, "-c": 1,
    },
    "gemini_cli": {
        "--output-format": 1, "--approval-mode": 1, "--admin-policy": 1, "--prompt": 1, "--model": 1,
        "--include-directories": 1,
    },
}
REPEATABLE = {
    "claude_cli": {"--add-dir", "--mcp-config"},
    "codex_cli": {"-c", "--add-dir"},
    "gemini_cli": {"--include-directories"},
}


def provider_argv(argv):
    """The provider CLI's own argv (after `process_guard ... --` when a lease is held)."""
    argv = [str(part) for part in argv]
    if "--" in argv and argv[0] == sys.executable:
        argv = argv[argv.index("--") + 1 :]
    return argv


def check(provider, argv):
    """Counts of each option, failing on unknown options, repeats and repeated `-c` keys."""
    argv = provider_argv(argv)
    index = 1
    if provider == "codex_cli":
        assert argv[1] == "exec", argv
        index = 4 if argv[2:3] == ["resume"] else 2
        positional_tail = 1  # the prompt or "-"
    else:
        positional_tail = 0
    end = len(argv) - positional_tail
    seen, keys = {}, []
    while index < end:
        option = argv[index]
        assert option in OPTIONS[provider], f"표에 없는 옵션 {option}: {argv}"
        values = OPTIONS[provider][option]
        seen[option] = seen.get(option, 0) + 1
        if option == "-c":
            keys.append(argv[index + 1].split("=", 1)[0])
        index += 1 + values
    assert index == end, argv
    repeated = [option for option, count in seen.items() if count > 1 and option not in REPEATABLE[provider]]
    assert not repeated, (repeated, argv)
    assert len(keys) == len(set(keys)), (keys, argv)
    return seen, keys, argv


class Popen:
    """Records argv; answers with a usable handoff so the product path completes."""

    calls: ClassVar[list] = []

    def __init__(self, argv, **kwargs):
        Popen.calls.append(argv)
        self.pid, self.returncode = 424242, 0
        self.stdout = self.stderr = None

    def communicate(self, *args, **kwargs):
        return '```json\n{"handoff_status":"pass"}\n```', ""

    def poll(self):
        return 0

    def wait(self, *args, **kwargs):
        return 0


RUNNER_MODULES = ("claude_cli", "codex_cli", "gemini_cli", "common")


def fake_runner_processes(monkeypatch, run):
    """Fake process creation inside the runner modules only (git and the rest stay real)."""
    import importlib

    for name in RUNNER_MODULES:
        module = importlib.import_module(f"agent_dev.runners.{name}")
        proxy = SimpleNamespace(**{key: getattr(subprocess, key) for key in dir(subprocess) if not key.startswith("__")})
        proxy.Popen, proxy.run = Popen, run
        if hasattr(module, "subprocess"):  # a runner without its own subprocess use (T-39)
            monkeypatch.setattr(module, "subprocess", proxy)
        if hasattr(module, "login_state"):  # Gemini login is judged elsewhere (test_gemini_login)
            monkeypatch.setattr(module, "login_state", lambda env: {"kind": "api_key", "ready": True, "message": ""})
        if hasattr(module, "windows_command"):  # a .cmd CLI on a Windows PATH would give one string
            monkeypatch.setattr(module, "windows_command", lambda command, **_: [str(part) for part in command])
    # Runners start CLIs only through run_cli (T-39): route it to the same Popen fake.
    route_runs(monkeypatch, lambda argv, **kwargs: Popen([str(part) for part in argv], **kwargs))


@pytest.fixture
def fake_cli(monkeypatch):
    Popen.calls = []
    help_calls = []

    def run(argv, **kwargs):
        help_calls.append(argv)
        return SimpleNamespace(returncode=0, stdout="Usage: gemini --admin-policy | claude --disable-slash-commands", stderr="")

    fake_runner_processes(monkeypatch, run)
    return help_calls


def adapter_call(runtime, tmp_path, monkeypatch, provider, member, config=None, resume=""):
    from agent_dev.adapters.cli_runner import CliRunnerAdapter

    prepare(runtime, graph())
    worktree = tmp_path / "worktree"
    worktree.mkdir(exist_ok=True)
    subprocess.run(["git", "init", "-q", str(worktree)], check=True)
    union = session_policy([policy(member, project_paths=["source.txt"])])
    context = {
        "repositories": {"source": {"worktree": str(worktree), "allowed_paths": ["source.txt"]}},
        "role_policy": union,
        "node_config": {},
    }
    adapter = CliRunnerAdapter(provider, dict({"process_env": {"PATH": "/bin"}}, **(config or {})), tmp_path)
    extra = tmp_path / "extra"
    extra.mkdir(exist_ok=True)
    adapter.runner.add_dirs = [extra]
    real = adapter.runner.run

    def run(*args):
        with contextlib.suppress(Exception):  # only the argv matters here
            real(*args)
        return '```json\n{"handoff_status":"pass"}\n```'

    monkeypatch.setattr(adapter.runner, "run", run)
    request = PhaseRequest(
        runtime.store.task("DAG"), member, "fixture", "digest", 0,
        frozenset(union["capabilities"]), json.dumps(context),
        resume_session=f"{provider}:{resume}" if resume else "",
    )
    adapter.execute(request)
    return adapter, request


ROUTED = {"model": "fixture-model", "effort": "high"}


@pytest.mark.parametrize("member", ["planner", "developer"])
@pytest.mark.parametrize("resume", ["", "S-1"])
@pytest.mark.skill_probe
def test_claude_role_argv(runtime, tmp_path, monkeypatch, fake_cli, member, resume):
    adapter_call(runtime, tmp_path, monkeypatch, "claude_cli", member, ROUTED, resume)
    seen, _, argv = check("claude_cli", Popen.calls[-1])
    assert seen["--setting-sources"] == 1 and argv[argv.index("--setting-sources") + 1] == ""
    assert seen["--strict-mcp-config"] == 1 and seen["--settings"] == 1
    tools = "Read,Grep,Glob,Edit,Write" if member == "developer" else "Read,Grep,Glob"
    assert argv[argv.index("--tools") + 1] == tools
    assert (argv[argv.index("--resume") + 1] == resume) if resume else "--resume" not in argv
    # The only help check: does this Claude know --disable-slash-commands (T-104)? Then once.
    assert {tuple(call[-1:]) for call in fake_cli} <= {("--help",)} and seen["--disable-slash-commands"] == 1


def test_claude_check_tool_is_attached_after_tools_and_removed_again(runtime, tmp_path, monkeypatch, fake_cli):
    checks = [{"name": "unit", "command": ["pytest"], "cwd": str(tmp_path), "timeout": 60}]
    adapter, request = adapter_call(runtime, tmp_path, monkeypatch, "claude_cli", "developer", {"project_checks": checks})
    first = check("claude_cli", Popen.calls[-1])[2]
    assert first.index("--allowedTools") > first.index("--tools")
    # detached again after the call: the next call starts from the plain tools argument
    assert adapter.runner.extra_args == ["--tools", "Read,Grep,Glob,Edit,Write"]
    mcp_config = list(adapter.runner.mcp_config)
    adapter.execute(request)
    seen, _, second = check("claude_cli", Popen.calls[-1])
    assert second.index("--allowedTools") > second.index("--tools")
    assert seen["--allowedTools"] == 1 and seen["--mcp-config"] == first.count("--mcp-config")
    assert adapter.runner.mcp_config == mcp_config


@pytest.mark.parametrize("member", ["planner", "developer"])
@pytest.mark.parametrize("resume", ["", "S-1"])
def test_codex_role_argv(runtime, tmp_path, monkeypatch, fake_cli, member, resume):
    from agent_dev.core.cli_home import isolated_environment
    from agent_dev.runners import codex_skills

    # This Codex knows --ignore-rules (T-104); the skill-off check itself is test_codex_skills.
    monkeypatch.setattr(codex_skills, "ignore_rules_args", lambda command, env, *, resume: ["--ignore-rules"])
    private = Path(isolated_environment({"PATH": "/bin"})["CODEX_HOME"])
    (private / "config.toml").write_text(
        '[mcp_servers.one]\ncommand="unused"\n[mcp_servers.two]\ncommand="unused"\n', encoding="utf-8"
    )
    adapter_call(runtime, tmp_path, monkeypatch, "codex_cli", member, ROUTED, resume)
    seen, keys, argv = check("codex_cli", Popen.calls[-1])
    assert keys.count("approval_policy") == 1
    assert argv[argv.index('approval_policy="never"') - 1] == "-c"
    assert {"mcp_servers.one.enabled", "mcp_servers.two.enabled", "project_doc_max_bytes"} <= set(keys)
    assert argv[argv.index("skills.include_instructions=false") - 1] == "-c"  # T-104, resume too
    assert {"skills.include_instructions", "skills.bundled.enabled"} <= set(keys) and seen["--ignore-rules"] == 1
    for flag in ("-a", "--ask-for-approval", "--approve-for-me", "--dangerously-bypass-approvals-and-sandbox"):
        assert flag not in argv
    if resume:
        assert argv[2:4] == ["resume", resume] and "--sandbox" not in seen and keys.count("sandbox_mode") == 1
        assert "sandbox_workspace_write.writable_roots" in keys
    else:
        assert seen["--sandbox"] == 1 and "sandbox_mode" not in keys
    assert not fake_cli  # its help checks (skill-off, --ignore-rules) are test_codex_skills'


@pytest.mark.parametrize("member", ["planner", "developer"])
def test_gemini_role_argv(runtime, tmp_path, monkeypatch, fake_cli, member):
    adapter_call(runtime, tmp_path, monkeypatch, "gemini_cli", member, {"model": "fixture-model"})
    seen, _, _ = check("gemini_cli", Popen.calls[-1])
    assert seen["--admin-policy"] == 1


@pytest.mark.parametrize("provider", ["claude_cli", "codex_cli", "gemini_cli"])
def test_studio_planning_argv(tmp_path, monkeypatch, fake_cli, provider):
    from agent_dev.adapters import studio_generation

    grant = {"db": str(tmp_path / "studio.db"), "holder": "JOB-x", "resource": "studio:JOB-x", "token": 1,
             "trust_scope": None}  # no repository behind this call (D-32)
    with contextlib.suppress(Exception):  # only the argv matters here
        studio_generation.cli_generate("specs", {"brief": "목록 화면"}, provider, "fixture-model", tmp_path, grant)
    seen, keys, argv = check(provider, Popen.calls[-1])
    if provider == "claude_cli":
        assert argv[argv.index("--tools") + 1] == "" and seen["--setting-sources"] == 1
    elif provider == "codex_cli":
        assert keys.count("project_doc_max_bytes") == 1 and keys.count("approval_policy") == 1
        assert "features.shell_tool" in keys and "web_search" in keys
    else:
        assert seen["--admin-policy"] == 1


# ---- what extra_args may not carry ----------------------------------------------------------


def _claude(tmp_path, extra):
    from agent_dev.runners.claude_cli import ClaudeCliRunner

    runner = ClaudeCliRunner({"load_env_files": False, "inject_shared_mcp": False, "workspace_path": str(tmp_path)})
    runner.extra_args = list(extra)
    return runner


def _codex(tmp_path, extra, **config):
    from agent_dev.runners.codex_cli import CodexCliRunner

    runner = CodexCliRunner(dict({"load_env_files": False, "inject_shared_mcp": False, "workspace_path": str(tmp_path)}, **config))
    runner.extra_args = list(extra)
    return runner


def _run(runner):
    from agent_dev.core.models import AgentConfig, PipelineStep, Task

    step = PipelineStep("dev", "dev", "output.md", "prompt.md")
    return runner.run(Task.from_dict({"id": "T", "title": "작업"}), AgentConfig("dev", "dev", "", True, ""), step, "prompt")


def test_claude_runner_alone_passes_the_isolation_options_once(tmp_path, fake_cli):
    with contextlib.suppress(Exception):  # only the argv matters here
        _run(_claude(tmp_path, []))
    seen, _, argv = check("claude_cli", Popen.calls[-1])
    assert seen["--setting-sources"] == 1 and argv[argv.index("--setting-sources") + 1] == ""


@pytest.mark.parametrize(
    "extra",
    [
        ["--setting-sources", "user"], ["--setting-sources=project"], ["--strict-mcp-config"],
        ["--settings", "x"], ["--settings=x"], ["--append-system-prompt", "y"], ["--append-system-prompt=y"],
    ],
)
def test_claude_refuses_isolation_options_in_extra_args(tmp_path, fake_cli, extra):
    with pytest.raises(DomainError) as raised:
        _run(_claude(tmp_path, ["--tools", "Read", *extra]))
    assert raised.value.code == ErrorCode.POLICY_VIOLATION and not Popen.calls


@pytest.mark.parametrize(
    "extra",
    [
        ["-a", "never"], ["--ask-for-approval=never"], ["-s", "danger-full-access"], ["-sdanger-full-access"],
        ["--sandbox=danger-full-access"], ["--full-auto"], ["-p", "x"], ["-px"], ["--profile=x"],
        ["--approve-for-me"], ["--dangerously-bypass-approvals-and-sandbox"], ["--yolo"],
        ["--dangerously-bypass-hook-trust"],
        ["-c", 'approval_policy="on-request"'], ["--config", 'approval_policy="on-request"'],
        ['--config=approvals_reviewer="auto_review"'], ["-capproval_policy=never"],
        ["-c", " approval_policy =never"], ["-c", '"approval_policy"=never'],
        ["-c", 'sandbox_mode="danger-full-access"'], ["-c", "sandbox_workspace_write.network_access=true"],
        ["-c", 'profile="x"'], ["-c", "profiles.x.model=y"], ["-c", "novalue"], ["-c"], ["--config"],
        ['-c=approval_policy="on-request"'], ['-c=sandbox_mode="danger-full-access"'], ["-c", "=x"],
        ["-a=never"], ["-s=danger-full-access"],
    ],
)
def test_codex_refuses_approval_and_sandbox_overrides_before_anything_runs(tmp_path, monkeypatch, fake_cli, extra):
    from agent_dev.runners import codex_cli

    created = []
    monkeypatch.setattr(codex_cli, "run_folder", lambda *a, **k: created.append(1))
    with pytest.raises(DomainError) as raised:
        _run(_codex(tmp_path, extra))
    assert raised.value.code == ErrorCode.POLICY_VIOLATION
    assert not Popen.calls and not fake_cli and not created


@pytest.mark.parametrize(
    "extra",
    [
        ["-c", "mcp_servers.x.enabled=false"], ["-c", "features.hooks=false"], ["-c", 'web_search="disabled"'],
        ["-c", "sandbox_mode_note=x"], ["-c", "approval_policy_hint=x"],
    ],
)
def test_codex_allows_the_overrides_the_product_uses(tmp_path, fake_cli, extra):
    with contextlib.suppress(Exception):  # only the argv matters here
        _run(_codex(tmp_path, extra))
    check("codex_cli", Popen.calls[-1])


@pytest.mark.parametrize("value", ["", None, "on-request", "untrusted", 1])
def test_codex_approval_setting_is_fixed_to_never(tmp_path, value):
    with pytest.raises(DomainError) as raised:
        _codex(tmp_path, [], approval=value)
    assert raised.value.code == ErrorCode.POLICY_VIOLATION


def test_codex_argv_is_the_same_whatever_the_help_says(tmp_path, monkeypatch):
    """Old CLIs listed --ask-for-approval under `exec --help`; 0.163 only at the top level. The
    runner never asks, so the argv does not depend on it."""
    argvs = []
    asked = []
    for help_text in ("--ask-for-approval <POLICY>", "Usage: codex [OPTIONS]\n  -a, --ask-for-approval"):
        Popen.calls = []

        def run(*args, help_text=help_text, **kwargs):  # answers like that CLI version, if asked
            asked.append(args)
            return SimpleNamespace(returncode=0, stdout=help_text, stderr="")

        fake_runner_processes(monkeypatch, run)
        with contextlib.suppress(Exception):  # only the argv matters here
            _run(_codex(tmp_path, [], approval="never"))
        _, keys, argv = check("codex_cli", Popen.calls[-1])
        argvs.append([part if "output" not in part else "<output>" for part in argv])
        assert keys.count("approval_policy") == 1 and 'approval_policy="never"' in argv
        assert "-a" not in argv and "--ask-for-approval" not in argv
    assert argvs[0] == argvs[1] and not asked


def test_an_isolated_claude_runs_wrapped_with_no_help_probe_and_no_check_tool(runtime, tmp_path, monkeypatch, fake_cli):
    """T-73 1b-2b: the probe would run outside the isolation and the check server too."""
    from agent_dev.adapters import cli_sandbox, gate_sandbox
    from agent_dev.runners import common

    common.clear_cli_help_cache()
    monkeypatch.setattr(gate_sandbox, "available", lambda: ("sandbox-exec", ""))
    seen = []

    def wrapper(maker, runner, provider):
        def wrap(command, env):
            seen.append(list(command))
            return ["/usr/bin/sandbox-exec", "-p", "P", *command], dict(env, DISABLE_AUTOUPDATER="1")

        return wrap

    monkeypatch.setattr(cli_sandbox, "wrapper", wrapper)
    checks = [{"name": "unit", "command": ["pytest"], "cwd": str(tmp_path), "timeout": 60}]
    config = {"project_checks": checks, "cli_sandbox": "prefer", "cli_spec": object()}
    adapter, request = adapter_call(runtime, tmp_path, monkeypatch, "claude_cli", "developer", config)
    argv = Popen.calls[-1]
    assert argv[:3] == ["/usr/bin/sandbox-exec", "-p", "P"] and argv[3:] == seen[-1]
    assert "--allowedTools" not in argv and "--disable-slash-commands" not in argv and fake_cli == []
    assert adapter.isolation.state == "isolated" and adapter.runner.inline_instruction.endswith(cli_sandbox.CHECKS_NOTE)
    adapter.cli_sandbox = "off"  # the next call as before: plain argv, the note gone
    Popen.calls.clear()
    adapter.execute(request)
    assert Popen.calls[-1][0] != "/usr/bin/sandbox-exec" and cli_sandbox.CHECKS_NOTE not in adapter.runner.inline_instruction


def test_an_isolated_gemini_checks_and_runs_inside_with_its_own_sandbox_off(runtime, tmp_path, monkeypatch, fake_cli):
    """T-73 1c-2b: guard -> isolation -> gemini, its --help check inside too (never outside)."""
    from agent_dev.adapters import cli_sandbox, gate_sandbox

    monkeypatch.setattr(gate_sandbox, "available", lambda: ("sandbox-exec", ""))
    seen = []

    def wrapper(maker, runner, provider):
        def wrap(command, env):
            settings = json.loads(Path(env["GEMINI_CLI_SYSTEM_SETTINGS_PATH"]).read_text(encoding="utf-8"))
            seen.append((provider, list(command), settings["tools"].get("sandbox")))
            return ["/usr/bin/sandbox-exec", "-p", "P", *command], dict(env, GEMINI_SANDBOX="false")

        return wrap

    monkeypatch.setattr(cli_sandbox, "wrapper", wrapper)
    answers = {"--help": ("Usage: gemini --admin-policy <file>", "")}
    monkeypatch.setattr(Popen, "communicate", lambda self, *a, **k: answers.get(Popen.calls[-1][-1], ('{"response": "x"}', "")))
    adapter, _request = adapter_call(runtime, tmp_path, monkeypatch, "gemini_cli", "developer", {"cli_sandbox": "require", "cli_spec": object()})
    calls = [provider_argv(c) for c in Popen.calls]
    assert [c[:3] for c in calls] == [["/usr/bin/sandbox-exec", "-p", "P"]] * 2 and fake_cli == []
    assert calls[0][3:][1:] == ["--help"] and calls[1][3:] == seen[1][1]
    check("gemini_cli", calls[1][3:])
    assert [s[0] for s in seen] == ["gemini_cli"] * 2 and seen[0][2] is seen[1][2] is False
    assert adapter.isolation.state == "isolated"


def test_a_gemini_login_judged_after_an_isolated_run_says_it_ran_isolated(runtime, tmp_path, monkeypatch, fake_cli):
    from agent_dev.adapters import cli_sandbox, gate_sandbox

    monkeypatch.setattr(gate_sandbox, "available", lambda: ("sandbox-exec", ""))
    monkeypatch.setattr(cli_sandbox, "wrapper", lambda maker, runner, provider: lambda command, env: (command, env))
    adapter, request = adapter_call(runtime, tmp_path, monkeypatch, "gemini_cli", "developer",
                                    {"cli_sandbox": "prefer", "cli_spec": object()})  # fmt: skip
    said = []
    for started in (True, False):
        def run(*args, started=started):
            adapter.runner.call_started = started
            raise DomainError(ErrorCode.AUTH_REQUIRED, "Gemini 로그인이 필요합니다.")

        monkeypatch.setattr(adapter.runner, "run", run)
        with pytest.raises(DomainError) as raised:
            adapter.execute(request)
        said.append(raised.value)
    assert said[0].code == said[1].code == ErrorCode.AUTH_REQUIRED
    assert "홈에 쓰지 못해" in str(said[0]) and str(said[1]) == "Gemini 로그인이 필요합니다."  # only once it ran


def test_a_stop_before_the_call_never_takes_the_last_call_s_wording(runtime, tmp_path, monkeypatch, fake_cli):
    """1c-2b review: a reused adapter starts every call with call_started False (a skill lock stop
    keeps its exact text); a timeout or quota once the isolated run started is said so."""
    from agent_dev.adapters import cli_sandbox, gate_sandbox
    from agent_dev.domain import runner_failure

    monkeypatch.setattr(gate_sandbox, "available", lambda: ("sandbox-exec", ""))
    monkeypatch.setattr(cli_sandbox, "wrapper", lambda maker, runner, provider: lambda command, env: (command, env))
    adapter, request = adapter_call(runtime, tmp_path, monkeypatch, "gemini_cli", "developer",
                                    {"cli_sandbox": "prefer", "cli_spec": object()})  # fmt: skip
    adapter.runner.call_started = True  # left by the last call

    def locked():
        raise DomainError(ErrorCode.POLICY_VIOLATION, "SKILLS_CHANGED")

    adapter.skill_gate = locked
    with pytest.raises(DomainError) as raised:
        adapter.execute(request)
    assert str(raised.value) == "SKILLS_CHANGED"
    adapter.skill_gate = None

    def timed_out(*args):
        adapter.runner.call_started = True
        raise subprocess.TimeoutExpired(["gemini"], 1)

    monkeypatch.setattr(adapter.runner, "run", timed_out)
    with pytest.raises(DomainError) as raised:
        adapter.execute(request)
    plain = runner_failure.timeout("gemini_cli")
    assert raised.value.code == plain.code and raised.value.kind == plain.kind and "홈에 쓰지 못해" in str(raised.value)
