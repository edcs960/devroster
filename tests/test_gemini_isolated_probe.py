"""T-73 1c-2a: Gemini's --admin-policy check inside the OS isolation, through the call's own
lifecycle (not a call: no usage), never cached, within one time budget with the call."""

import json
import subprocess
from pathlib import Path
from types import SimpleNamespace

import pytest
from cli_fakes import route_runs

from agent_dev.core.models import AgentConfig, PipelineStep, Task
from agent_dev.domain.errors import DomainError, ErrorCode
from agent_dev.runners import gemini_cli, process
from agent_dev.runners.gemini_cli import GeminiCliRunner


def runner_with(tmp_path, monkeypatch, *, help_text="Usage: gemini --admin-policy", main_err="", main_code=0):
    (tmp_path / "work").mkdir(exist_ok=True)
    started = []

    class Process:
        pid = 991099

        def __init__(self, argv, **kwargs):
            self.argv, self.env = list(argv), kwargs["env"]
            self.returncode = 0 if "--help" in argv else main_code
            started.append((self.argv, Path(kwargs["env"]["GEMINI_CLI_SYSTEM_SETTINGS_PATH"]).name))

        def communicate(self, **kwargs):
            if "--help" in self.argv:
                return help_text, ""
            return (json.dumps({"response": "done"}), main_err)

    monkeypatch.setattr("agent_dev.runners.gemini_cli.subprocess.Popen", Process)
    route_runs(monkeypatch, Process)
    monkeypatch.setattr(gemini_cli, "central_policy_dirs", list)
    monkeypatch.setattr(gemini_cli, "login_state", lambda env, **kw: {"kind": "api_key", "message": ""})
    monkeypatch.setattr(gemini_cli, "cli_help", lambda *a, **k: pytest.fail("no check outside the isolation"))
    runner = GeminiCliRunner({"workspace_path": str(tmp_path / "work"), "process_registry_path": str(tmp_path / "p.json")})
    runner.cli_wrap = lambda command, env: (list(command), env)  # what cli_sandbox.wrapper sets (1c-2b)
    return runner, started


def run(runner):
    task, step = Task.from_dict({"id": "T-fixture", "title": "개발"}), PipelineStep("dev", "dev", "output", "prompt")
    return runner.run(task, AgentConfig("dev", "dev", "", False, ""), step, "prompt")


def test_the_check_runs_inside_with_the_call_s_settings_and_is_not_the_call(tmp_path, monkeypatch):
    runner, started = runner_with(tmp_path, monkeypatch)
    kinds = []
    real = process.launch

    def spy(runner_, command, **kwargs):
        kinds.append((kwargs["kind"], kwargs.get("probe", False), kwargs.get("timeout")))
        if kwargs["kind"] == "gemini_help":
            out = real(runner_, command, **kwargs)
            assert runner_.call_started is False  # the check is not a call
            return out
        return real(runner_, command, **kwargs)

    monkeypatch.setattr(gemini_cli.lifecycle, "launch", spy)
    assert run(runner) == "done"
    assert [k[:2] for k in kinds] == [("gemini_help", True), ("gemini_cli", False)]
    assert started[0][1] == started[1][1] == "settings.json"  # the call's own settings, not the home's
    assert kinds[0][2] <= gemini_cli.HELP_SECONDS and kinds[1][2] < runner.timeout_seconds  # one budget
    assert [p.name for p in runner.cli_inputs] == ["policy.toml", "settings.json", "sensitive.ignore"]
    run(runner)
    assert [k[0] for k in kinds].count("gemini_help") == 2  # never cached


@pytest.mark.parametrize("help_text", ["Usage: gemini", ""])
def test_no_policy_support_inside_stops_before_the_call(tmp_path, monkeypatch, help_text):
    runner, started = runner_with(tmp_path, monkeypatch, help_text=help_text)
    with pytest.raises(DomainError) as stopped:
        run(runner)
    assert stopped.value.code == ErrorCode.CAPABILITY_UNAVAILABLE and "격리 안에서" in str(stopped.value)
    assert len(started) == 1 and runner.call_started is False  # the call never started


def test_an_unknown_admin_policy_option_is_said_as_an_old_cli(tmp_path, monkeypatch):
    runner, _ = runner_with(tmp_path, monkeypatch, main_code=1, main_err="Unknown arguments: admin-policy")
    with pytest.raises(DomainError) as stopped:
        run(runner)
    assert stopped.value.code == ErrorCode.CAPABILITY_UNAVAILABLE and "--admin-policy" in str(stopped.value)


def test_no_time_left_starts_nothing():
    runner = SimpleNamespace(timeout_seconds=5, process_env={}, call_started=False)
    with pytest.raises(subprocess.TimeoutExpired):
        process.launch(runner, ["x"], kind="k", task_id="T", phase="p", input_text="", env={}, timeout=0)
    assert runner.call_started is False


def test_the_isolation_set_up_counts_against_the_budget(monkeypatch):
    """A wrapper that takes the time left starts no process (T-73 1c-2a review)."""
    clock = [100.0]
    monkeypatch.setattr(process.time, "monotonic", lambda: clock[0])
    monkeypatch.setattr(process, "pin_executable", lambda command, env: list(command))
    monkeypatch.setattr(process, "run_cli", lambda *a, **k: pytest.fail("no process after the budget"))

    def slow_wrap(command, env):
        clock[0] += 3
        return command, env

    runner = SimpleNamespace(timeout_seconds=60, process_env={}, call_started=False, cli_wrap=slow_wrap,
                             lease_config=None, process_registry_path=None, workspace_path=".", _keep_usage=None)  # fmt: skip
    with pytest.raises(subprocess.TimeoutExpired):
        process.launch(runner, ["x"], kind="k", task_id="T", phase="p", input_text="", env={}, timeout=1)
    seen = []
    monkeypatch.setattr(process, "run_cli", lambda *a, **k: seen.append(k) or SimpleNamespace(stats={}))
    process.launch(runner, ["x"], kind="k", task_id="T", phase="p", input_text="", env={}, timeout=10, probe=True)
    assert seen[0]["timeout"] == 7 and seen[0]["on_partial"] is None  # what is left; a probe records no usage


def test_an_unisolated_call_keeps_its_own_timeout(tmp_path, monkeypatch):
    runner, _ = runner_with(tmp_path, monkeypatch)
    runner.cli_wrap = None
    monkeypatch.setattr(gemini_cli, "cli_help", lambda *a, **k: SimpleNamespace(returncode=0, stdout="--admin-policy"))
    seen = []
    real = process.launch
    monkeypatch.setattr(gemini_cli.lifecycle, "launch", lambda r, c, **k: seen.append(k) or real(r, c, **k))
    run(runner)
    assert [k["kind"] for k in seen] == ["gemini_cli"] and seen[0]["timeout"] is None  # the runner's own, as before
