"""T-73 1b-1: the AI CLI isolation setting, its snapshot and the decision before each call."""

import json
import sys
from types import SimpleNamespace

import pytest
from test_budget_pause import git

from agent_dev.adapters import cli_sandbox
from agent_dev.adapters.cli_runner import CliRunnerAdapter
from agent_dev.adapters.cli_sandbox import CliSandboxRefused
from agent_dev.adapters.workflow_runtime import WorkflowRuntime
from agent_dev.domain.errors import DomainError, ErrorCode


def runtime(tmp_path, profile_extra=None, override=None):
    source = tmp_path / "source"
    source.mkdir(parents=True)
    (source / "a.txt").write_text("a", encoding="utf-8")
    git(source, "init", "-q")
    git(source, "add", "-A")
    git(source, "-c", "user.name=T", "-c", "user.email=t@example.test", "commit", "-qm", "base")
    root = tmp_path / "app"
    (root / "config").mkdir(parents=True)
    (root / "config/runtime.json").write_text(json.dumps({"orchestrator_v2": {"execute": True}}), encoding="utf-8")
    rt = WorkflowRuntime(root)
    profile = {"repositories": {"source": {"path": str(source), "allowed_paths": ["a.txt"]}},
               "phases": [{"id": "developer", "capabilities": ["code.write"]}],
               "verification": {"commands": [{"name": "unit", "repository": "source",
                                               "command": [sys.executable, "-c", "print(1)"]}], "required_gates": ["unit"]},
               **(profile_extra or {})}  # fmt: skip
    rt.store.register_project("P", "Project", profile)
    rt.store.design("P", "D", "## Scope\nS\n## Acceptance\nA\n## Constraints\nC")
    rt.store.approve("design", "D", 1, "user")
    task = {"id": "T", "title": "Execution task", **({"config_override": override} if override is not None else {})}
    rt.store.create_plan("P", "PLAN", "D", 1, [task])
    rt.store.approve("plan", "PLAN", 1, "user")
    return rt


@pytest.mark.parametrize("value", [None, "on", 1, {"mode": "require"}, "REQUIRE", ""])
def test_a_profile_value_that_is_not_a_mode_is_refused(value):
    with pytest.raises(DomainError) as refused:
        cli_sandbox.check_profile({"cli_sandbox": value})
    assert refused.value.code == ErrorCode.INVALID_INPUT
    for mode in cli_sandbox.MODES:
        cli_sandbox.check_profile({"cli_sandbox": mode})
    cli_sandbox.check_profile({})
    from agent_dev.adapters import repository_trust

    with pytest.raises(DomainError):  # `devroster project register/profile` checks it before saving
        repository_trust.check_profile({"cli_sandbox": value})


@pytest.mark.parametrize("value", ["off", "prefer", "require", None, {}])
def test_a_task_override_never_names_it(value):
    with pytest.raises(DomainError) as refused:
        cli_sandbox.check_override({"cli_sandbox": value})
    assert refused.value.code == ErrorCode.POLICY_VIOLATION
    with pytest.raises(DomainError):
        cli_sandbox.check_override(["cli_sandbox"])  # not an object at all
    cli_sandbox.check_override({"verification": {}})
    cli_sandbox.check_override(None)


def test_every_new_snapshot_names_the_mode_and_an_old_one_reads_off(tmp_path):
    plain = runtime(tmp_path / "a")
    assert plain.resolve_snapshot("T")["cli_sandbox"] == "off"
    chosen = runtime(tmp_path / "b", {"cli_sandbox": "prefer"})
    assert chosen.resolve_snapshot("T")["cli_sandbox"] == "prefer"
    assert cli_sandbox.mode_of({}) == "off"  # approved before T-73
    assert cli_sandbox.mode_of({"cli_sandbox": "bogus"}) == "require"  # unreadable: never unisolated by mistake


def test_a_task_override_cannot_turn_it_off_and_a_bad_profile_is_refused_at_approval(tmp_path):
    with pytest.raises(DomainError) as refused:
        runtime(tmp_path / "a", {"cli_sandbox": "require"}, override={"cli_sandbox": "off"}).resolve_snapshot("T")
    assert refused.value.code == ErrorCode.POLICY_VIOLATION
    with pytest.raises(DomainError):
        runtime(tmp_path / "b", {"cli_sandbox": None}).resolve_snapshot("T")


def test_the_decision_comes_before_anything_of_the_cli_runs():
    off = cli_sandbox.Decision()
    assert cli_sandbox.decide("off", "claude_cli") == off and cli_sandbox.decide("require", "openai_api") == off
    assert "격리 없이 실행" in cli_sandbox.decide("prefer", "gemini_cli").note
    for provider in cli_sandbox.CLI_PROVIDERS:  # Claude without a maker: a call path not wired (Studio)
        with pytest.raises(CliSandboxRefused) as refused:
            cli_sandbox.decide("require", provider)
        assert "AI를 호출하지 않고" in str(refused.value) and "새로 승인" in str(refused.value)
    assert cli_sandbox.decide("prefer", "claude_cli").state == "unisolated"
    adapter = CliRunnerAdapter("claude_cli", {"cli_sandbox": "require"}, ".")
    with pytest.raises(CliSandboxRefused):
        adapter._execute(SimpleNamespace())  # stops on its first line: no capture, no --help, no call
    assert CliRunnerAdapter("claude_cli", {}, ".").cli_sandbox == "off"  # Studio and other callers


def test_an_optional_review_does_not_swallow_a_required_isolation_stop():
    from agent_dev.adapters.runner_registry import CapabilityRunnerRegistry, RunnerCandidate
    from agent_dev.domain.contracts import (
        PhaseRequest,
        PhaseResult,
        TaskRecord,
        TaskStatus,
        ToolConnection,
    )

    class Reviewer:
        provider = "gemini_cli"

        def execute(self, request):
            raise CliSandboxRefused(cli_sandbox.NOT_YET.format(provider="gemini_cli"))

    connection = ToolConnection("r", "P", frozenset({"text.generate"}), True, True, True)
    registry = CapabilityRunnerRegistry([RunnerCandidate(connection, Reviewer())], SimpleNamespace(available=lambda _id: True))
    task = TaskRecord("T", "P", TaskStatus.RUNNING, 1, {"id": "T"}, None, None)
    request = PhaseRequest(task, "developer", "A1", "d", 1, frozenset({"code.write"}), "{}")
    with pytest.raises(CliSandboxRefused):
        registry.cross_check(request, PhaseResult("out", "openai_api", {}, {}))


def test_an_unisolated_call_is_recorded_even_without_a_live_log():
    from agent_dev.adapters.runner_registry import CapabilityRunnerRegistry, RunnerCandidate
    from agent_dev.domain.contracts import (
        PhaseRequest,
        PhaseResult,
        TaskRecord,
        TaskStatus,
        ToolConnection,
    )

    class Reviewer:
        provider = "gemini_cli"
        isolation_note = cli_sandbox.NOT_ISOLATED.format(provider="gemini_cli")

        def execute(self, request):
            return PhaseResult("CROSS_CHECK_RESULT: PASS", "gemini_cli", {}, {})

    events = []
    repository = SimpleNamespace(event=lambda task_id, kind, payload: events.append((task_id, kind, payload)))
    safety = SimpleNamespace(available=lambda _id: True, repository=repository)
    connection = ToolConnection("r", "P", frozenset({"text.generate"}), True, True, True)
    registry = CapabilityRunnerRegistry([RunnerCandidate(connection, Reviewer())], safety)
    task = TaskRecord("T", "P", TaskStatus.RUNNING, 1, {"id": "T"}, None, None)
    request = PhaseRequest(task, "developer", "A1", "d", 1, frozenset({"code.write"}), "{}")
    registry.cross_check(request, PhaseResult("out", "openai_api", {}, {}))
    assert events == [("T", "CliSandboxNotIsolated", {"provider": "r", "purpose": "cross_check", "node": "developer"})]


@pytest.mark.parametrize("override", [None, False, 0, "", 42, ["x"], "text"])
def test_an_override_that_is_not_an_object_is_refused_or_empty_never_a_crash(tmp_path, override):
    rt = runtime(tmp_path, {"cli_sandbox": "prefer"}, override=override)
    if override in (None, False, 0, ""):
        assert rt.resolve_snapshot("T")["cli_sandbox"] == "prefer"  # no override
    else:
        with pytest.raises(DomainError) as refused:
            rt.resolve_snapshot("T")
        assert refused.value.code == ErrorCode.INVALID_INPUT


def test_a_note_that_cannot_be_saved_never_loses_the_result():
    import sqlite3

    from agent_dev.adapters.runner_registry import CapabilityRunnerRegistry, RunnerCandidate
    from agent_dev.domain.contracts import (
        PhaseRequest,
        PhaseResult,
        TaskRecord,
        TaskStatus,
        ToolConnection,
    )

    class Reviewer:
        provider = "gemini_cli"
        isolation_note = cli_sandbox.NOT_ISOLATED.format(provider="gemini_cli")

        def execute(self, request):
            return PhaseResult("CROSS_CHECK_RESULT: PASS", "gemini_cli", {}, {})

    def locked(*args):
        raise sqlite3.OperationalError("database is locked")

    safety = SimpleNamespace(available=lambda _id: True, repository=SimpleNamespace(event=locked))
    connection = ToolConnection("r", "P", frozenset({"text.generate"}), True, True, True)
    registry = CapabilityRunnerRegistry([RunnerCandidate(connection, Reviewer())], safety)
    task = TaskRecord("T", "P", TaskStatus.RUNNING, 1, {"id": "T"}, None, None)
    request = PhaseRequest(task, "developer", "A1", "d", 1, frozenset({"code.write"}), "{}")
    outcome = registry.cross_check(request, PhaseResult("out", "openai_api", {}, {}))
    assert outcome and outcome.get("state") != "error", outcome
