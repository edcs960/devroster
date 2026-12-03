import sys
import time

import pytest

from agent_dev.adapters.external_tools import ProcessOperation
from agent_dev.adapters.runner_registry import CapabilityRunnerRegistry, RunnerCandidate
from agent_dev.adapters.state.sqlite.database import Database
from agent_dev.adapters.state.sqlite.safety import ExecutionSafety
from agent_dev.adapters.state.sqlite.store import WorkflowRepository
from agent_dev.adapters.tool_gateway import ToolGateway
from agent_dev.domain.contracts import PhaseRequest, PhaseResult, TaskRecord, ToolConnection
from agent_dev.domain.errors import DomainError, ErrorCode
from agent_dev.domain.status import TaskStatus


@pytest.fixture
def gateway(tmp_path):
    repository = WorkflowRepository(Database(tmp_path / "state.db"), secrets=("private-value",))
    repository.register_project("P", "Project", {})
    design = "## Scope\nDesign\n## Acceptance\nPass\n## Constraints\nExplicit tools only"
    repository.design("P", "D", design)
    repository.approve("design", "D", 1, "user")
    repository.create_plan("P", "PLAN", "D", 1, [{"id": "T", "title": "Design task"}])
    repository.approve("plan", "PLAN", 1, "user")
    repository.create_snapshot("T", {"design": design, "phases": [{"id": "designer"}]})
    return ToolGateway(repository)


def connection(capabilities=("design.read",), allowlist=("scope",), **changes):
    values = {
        "connection_id": "tool",
        "project_id": "P",
        "capabilities": frozenset(capabilities),
        "enabled": True,
        "authenticated": True,
        "healthy": True,
        "allowlist": allowlist,
    }
    return ToolConnection(**dict(values, **changes))


class ResultOperation:
    def execute(self, timeout_seconds):
        return {"token": "private-value", "text": "private-value"}


def test_grant_consumed_before_call_and_scope_bound(gateway):
    tool = connection(("design.write",), ("scope", "different"))
    gateway.register(tool)
    approval = gateway.grant(
        "tool", "design.write", "scope", "user", task_id="T", phase_id="designer"
    )
    with pytest.raises(DomainError):
        gateway.call(
            tool,
            "design.write",
            "different",
            ResultOperation(),
            approval_id=approval,
            task_id="T",
            phase_id="designer",
        )
    result = gateway.call(
        tool,
        "design.write",
        "scope",
        ResultOperation(),
        approval_id=approval,
        task_id="T",
        phase_id="designer",
    )
    assert "private-value" not in str(result)
    with pytest.raises(DomainError) as error:
        gateway.call(
            tool,
            "design.write",
            "scope",
            ResultOperation(),
            approval_id=approval,
            task_id="T",
            phase_id="designer",
        )
    assert error.value.code == ErrorCode.APPROVAL_REQUIRED
    assert gateway.repository.db.rows("SELECT * FROM events WHERE kind='ToolCall'")[0][
        "payload_json"
    ]


@pytest.mark.parametrize(
    "change,code",
    [
        ({"enabled": False}, ErrorCode.CAPABILITY_UNAVAILABLE),
        ({"healthy": False}, ErrorCode.CAPABILITY_UNAVAILABLE),
        ({"authenticated": False}, ErrorCode.AUTH_REQUIRED),
    ],
)
def test_ineligible_tools_do_not_dispatch(gateway, change, code):
    tool = connection(**change)
    gateway.register(tool)
    with pytest.raises(DomainError) as error:
        gateway.call(tool, "design.read", "scope", ResultOperation())
    assert error.value.code == code


def test_process_timeout_kills_descendants(tmp_path):
    marker = tmp_path / "late"
    script = "import subprocess,sys,time; subprocess.Popen([sys.executable,'-c',sys.argv[1]]);time.sleep(10)"
    child = f"import time;from pathlib import Path;time.sleep(2);Path({str(marker)!r}).write_text('unsafe')"
    operation = ProcessOperation([sys.executable, "-c", script, child], tmp_path)
    with pytest.raises(DomainError) as error:
        operation.execute(1)
    assert error.value.code == ErrorCode.EXTERNAL_TRANSIENT
    time.sleep(1.2)
    assert not marker.exists()


class Runner:
    def __init__(self, result):
        self.result, self.calls = result, 0

    def execute(self, request):
        self.calls += 1
        if isinstance(self.result, Exception):
            raise self.result
        return PhaseResult(self.result)


def test_capacity_failover_persists_cooldown(gateway):
    safety = ExecutionSafety(gateway.repository)
    first = Runner(DomainError(ErrorCode.CAPACITY_EXHAUSTED, "capacity"))
    second = Runner("ok")
    registry = CapabilityRunnerRegistry(
        [
            RunnerCandidate(connection(("code.read",)), first),
            RunnerCandidate(connection(("code.read",), connection_id="backup"), second),
        ],
        safety,
    )
    request = PhaseRequest(
        TaskRecord("T", "P", TaskStatus.RUNNING, 1, {}, "s", "plan"),
        "phase",
        "attempt",
        "digest",
        0,
        frozenset({"code.read"}),
        "",
    )
    assert registry.execute(request).output == "ok"
    assert registry.execute(request).output == "ok"
    assert first.calls == 1
    assert second.calls == 2
    assert not ExecutionSafety(gateway.repository).available("tool")


def test_conversation_owner_runs_first(gateway):
    claude, codex = Runner("claude"), Runner("codex")
    claude.provider, codex.provider = "claude_cli", "codex_cli"
    registry = CapabilityRunnerRegistry(
        [
            RunnerCandidate(connection(("code.read",)), claude),
            RunnerCandidate(connection(("code.read",), connection_id="backup"), codex),
        ],
        ExecutionSafety(gateway.repository),
    )

    def request(token):
        return PhaseRequest(
            TaskRecord("T", "P", TaskStatus.RUNNING, 1, {}, "s", "plan"),
            "phase",
            "attempt",
            "digest",
            1,
            frozenset({"code.read"}),
            "",
            resume_session=token,
        )

    assert registry.execute(request("codex_cli:t-1")).output == "codex"
    assert registry.execute(request("claude_cli:s-1")).output == "claude"
    assert registry.execute(request("")).output == "claude"


def test_unknown_capability_does_not_spend_capacity(gateway):
    runner = Runner("ok")
    registry = CapabilityRunnerRegistry(
        [RunnerCandidate(connection(), runner)], ExecutionSafety(gateway.repository)
    )
    request = PhaseRequest(
        TaskRecord("T", "P", TaskStatus.RUNNING, 1, {}, None, None),
        "phase",
        "attempt",
        "digest",
        0,
        frozenset({"code.write"}),
        "",
    )
    with pytest.raises(DomainError) as error:
        registry.execute(request)
    assert error.value.code == ErrorCode.CAPABILITY_UNAVAILABLE
    assert runner.calls == 0


# ---- T-38: the step's time is one budget; an API runner retries inside its own call ---------


class Timed(Runner):
    """Spends ``cost`` seconds of a fake clock per call and records the timeout it was given."""

    def __init__(self, results, clock, cost, retries_itself=False):
        super().__init__(None)
        self.results, self.clock, self.cost, self.timeouts = list(results), clock, cost, []
        self.retries_itself = retries_itself

    def execute(self, request):
        self.calls += 1
        self.timeouts.append(request.timeout_seconds)
        self.clock[0] += self.cost
        result = self.results.pop(0)
        if isinstance(result, Exception):
            raise result
        return PhaseResult(result)


def timed_request(timeout):
    return PhaseRequest(TaskRecord("T", "P", TaskStatus.RUNNING, 1, {}, "s", "plan"), "phase", "attempt", "digest", 0,
                        frozenset({"code.read"}), "", timeout_seconds=timeout)  # fmt: skip


@pytest.fixture
def fake_time(monkeypatch):
    from agent_dev.adapters import runner_registry

    clock, sleeps = [100.0], []
    monkeypatch.setattr(runner_registry.time, "monotonic", lambda: clock[0])
    monkeypatch.setattr(runner_registry.time, "sleep", sleeps.append)
    return clock, sleeps


def test_an_api_runner_is_not_called_again_by_the_registry(gateway, fake_time):
    clock, sleeps = fake_time
    api = Timed([DomainError(ErrorCode.EXTERNAL_TRANSIENT, "retried inside")], clock, 1, retries_itself=True)
    registry = CapabilityRunnerRegistry([RunnerCandidate(connection(("code.read",)), api)], ExecutionSafety(gateway.repository))
    with pytest.raises(DomainError):
        registry.execute(timed_request(600))
    assert api.calls == 1 and sleeps == []


def test_a_cli_retry_gets_the_time_left_or_is_not_made(gateway, fake_time):
    clock, sleeps = fake_time
    cli = Timed([DomainError(ErrorCode.EXTERNAL_TRANSIENT, "Runner timed out."), "ok"], clock, 7)
    registry = CapabilityRunnerRegistry([RunnerCandidate(connection(("code.read",)), cli)], ExecutionSafety(gateway.repository))
    assert registry.execute(timed_request(20)).output == "ok"
    assert cli.timeouts == [20, 13] and sleeps == [0.1]
    clock[0] = 100.0
    late = Timed([DomainError(ErrorCode.EXTERNAL_TRANSIENT, "Runner timed out.")], clock, 17)
    registry = CapabilityRunnerRegistry([RunnerCandidate(connection(("code.read",)), late)], ExecutionSafety(gateway.repository))
    with pytest.raises(DomainError) as caught:
        registry.execute(timed_request(20))  # 3 seconds left: no second call, the real reason kept
    assert late.calls == 1 and str(caught.value) == "Runner timed out."


def test_the_next_tool_gets_the_time_left_and_a_capacity_wait_stays_one(gateway, fake_time):
    clock, _ = fake_time
    busy = Timed([DomainError(ErrorCode.CAPACITY_EXHAUSTED, "quota")], clock, 5)
    backup = Timed(["ok"], clock, 1)
    candidates = [RunnerCandidate(connection(("code.read",)), busy),
                  RunnerCandidate(connection(("code.read",), connection_id="backup"), backup)]  # fmt: skip
    assert CapabilityRunnerRegistry(candidates, ExecutionSafety(gateway.repository)).execute(timed_request(30)).output == "ok"
    assert backup.timeouts == [25]
    clock[0] = 100.0
    busy = Timed([DomainError(ErrorCode.CAPACITY_EXHAUSTED, "quota")], clock, 27)
    backup = Timed(["ok"], clock, 1)
    candidates = [RunnerCandidate(connection(("code.read",), connection_id="busy2"), busy),
                  RunnerCandidate(connection(("code.read",), connection_id="backup2"), backup)]  # fmt: skip
    with pytest.raises(DomainError) as caught:
        CapabilityRunnerRegistry(candidates, ExecutionSafety(gateway.repository)).execute(timed_request(30))
    assert caught.value.code == ErrorCode.CAPACITY_EXHAUSTED and backup.calls == 0  # waits for capacity, not blocked


def test_a_waiting_tool_keeps_the_task_waiting_and_says_why_the_others_stopped(gateway, fake_time):
    clock, _ = fake_time
    safety = ExecutionSafety(gateway.repository)
    safety.cooldown("waiting", 600)
    waiting = Timed(["ok"], clock, 1)
    cli = Timed([DomainError(ErrorCode.EXTERNAL_TRANSIENT, "Runner timed out.")], clock, 17)
    candidates = [RunnerCandidate(connection(("code.read",), connection_id="waiting"), waiting),
                  RunnerCandidate(connection(("code.read",), connection_id="cli3"), cli)]  # fmt: skip
    with pytest.raises(DomainError) as caught:
        CapabilityRunnerRegistry(candidates, safety).execute(timed_request(20))
    assert caught.value.code == ErrorCode.CAPACITY_EXHAUSTED and "Runner timed out." in str(caught.value)
    assert waiting.calls == 0 and cli.calls == 1
