import os
import signal
import subprocess
import sys
import time
from types import SimpleNamespace
from typing import ClassVar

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


posix = pytest.mark.skipif(os.name == "nt", reason="the stand-in Job ends a POSIX process group")


class StandInJob:
    """A kill-on-close Job for a POSIX run: close() ends the tool's group, like the Windows Job."""

    made: ClassVar[list] = []

    def __init__(self, process, kills=True):
        self.process, self.kills, self.closes = process, kills, 0
        StandInJob.made.append(self)

    def close(self):
        self.closes += 1
        if self.kills and self.closes == 1:
            try:
                os.killpg(self.process.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass  # the group is already gone


@pytest.fixture
def windows_tools(monkeypatch):
    """external_tools as on Windows: the gated spawn hands back the process with its Job."""
    from agent_dev.adapters import external_tools

    StandInJob.made = []
    calls = []

    def gated(command, keep_stdin=False, **kwargs):
        calls.append((command, keep_stdin, kwargs.get("start_new_session")))
        process = subprocess.Popen(command, **dict(kwargs, start_new_session=True))
        return process, StandInJob(process)

    monkeypatch.setattr(external_tools, "os", SimpleNamespace(name="nt", environ=os.environ))
    monkeypatch.setattr(external_tools, "spawn", gated)
    monkeypatch.setattr(external_tools, "find_executable", lambda name, cwd=None: None)  # not found: kept
    monkeypatch.setattr(external_tools, "DRAIN_SECONDS", 1)
    return SimpleNamespace(made=StandInJob.made, calls=calls)


@posix
def test_a_tool_on_windows_starts_behind_the_job_gate_with_its_input(tmp_path, monkeypatch, windows_tools):
    # The tool name is pinned first; the gate keeps stdin open for the tool's own input.
    from agent_dev.adapters import external_tools

    monkeypatch.setattr(external_tools, "find_executable", lambda name, cwd=None: sys.executable)
    script = "import sys; sys.stdout.write(sys.stdin.read().upper() + '\\r\\nend')"
    output = ProcessOperation(["python", "-c", script], tmp_path, input_text="안녕 ok").execute(30)
    assert output == "안녕 OK\nend"
    assert windows_tools.calls == [([sys.executable, "-c", script], True, False)]
    assert [job.closes for job in windows_tools.made] == [1]


@posix
def test_a_timed_out_tool_on_windows_is_ended_through_its_job(tmp_path, windows_tools):
    operation = ProcessOperation([sys.executable, "-c", "import time; time.sleep(30)"], tmp_path)
    with pytest.raises(DomainError) as error:
        operation.execute(1)
    assert error.value.code == ErrorCode.EXTERNAL_TRANSIENT
    assert [job.closes for job in windows_tools.made] == [2]  # the kill, then the final close


def test_input_that_utf8_cannot_carry_is_replaced_like_text_pipes(tmp_path):
    script = "import sys; sys.stdout.write(sys.stdin.read())"
    output = ProcessOperation([sys.executable, "-c", script], tmp_path, input_text="a\ud800b").execute(30)
    assert output == "a?b"


@posix
def test_a_tool_that_exited_first_does_not_leave_its_descendants_holding_the_output(tmp_path, windows_tools):
    # The tool exits at once; a descendant keeps its stdout open (taskkill /T cannot find it then).
    script = "import subprocess,sys; subprocess.Popen([sys.executable,'-c','import time; time.sleep(30)'])"
    operation = ProcessOperation([sys.executable, "-c", script], tmp_path)
    started = time.monotonic()
    with pytest.raises(DomainError) as error:
        operation.execute(1)
    assert error.value.code == ErrorCode.EXTERNAL_TRANSIENT and time.monotonic() - started < 5
    assert [job.closes for job in windows_tools.made] == [2]


@posix
def test_the_wait_after_the_kill_is_bounded(tmp_path, monkeypatch, windows_tools):
    # A Job that ends nothing: the output stays held, yet the call returns after DRAIN_SECONDS.
    from agent_dev.adapters import external_tools

    def gated(command, keep_stdin=False, **kwargs):
        process = subprocess.Popen(command, **dict(kwargs, start_new_session=True))
        return process, StandInJob(process, kills=False)

    monkeypatch.setattr(external_tools, "spawn", gated)
    operation = ProcessOperation([sys.executable, "-c", "import time; time.sleep(30)"], tmp_path)
    started = time.monotonic()
    try:
        with pytest.raises(DomainError) as error:
            operation.execute(1)
        assert error.value.code == ErrorCode.EXTERNAL_TRANSIENT and time.monotonic() - started < 5
    finally:
        os.killpg(windows_tools.made[0].process.pid, signal.SIGKILL)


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
