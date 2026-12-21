"""T-26 2/3: cost, budgets and screens read the per-call records; old attempts read as before."""

import json
import time
from pathlib import Path
from types import SimpleNamespace

import pytest
from conftest import browser_timeout
from test_budget_pause import GRAPH, PRICE, USAGE, runtime_with

from agent_dev.adapters.ai_calls import call_record, check_gate, deliver
from agent_dev.adapters.runner_registry import RunnerCandidate
from agent_dev.adapters.usage_events import (
    attempt_usage,
    report_calls,
    select,
    task_rows,
    usage_calls,
)
from agent_dev.domain.contracts import PhaseResult, ToolConnection
from agent_dev.domain.errors import DomainError, ErrorCode
from agent_dev.domain.usage_policy import estimate, normalize_policy
from agent_dev.domain.usage_report import report

POLICY = {"estimated_budget": 10.0, "price_book": PRICE}


def call(attempt, failed=False, purpose="phase", call_id=None, at=None):
    record = call_record("codex_cli", "gpt-x", USAGE, {}, failed=failed, purpose=purpose, attempt_id=attempt, phase_id="developer")
    if call_id:
        record["call_id"] = call_id
    if at is not None:
        record["recorded_at"] = at
    return record


def runner_usage(attempt, *, calls=True, seconds=5.0, ai_call=True):
    return {"attempt_id": attempt, "phase_id": "developer", "provider": "codex_cli", "usage": USAGE,
            "selection": {"model": "gpt-x"}, "runner_seconds": seconds, "ai_call": ai_call,
            **({"usage_mode": "calls"} if calls else {})}  # fmt: skip


def write(runtime, kind, payload):
    runtime.store.event("T", kind, payload)


def test_each_attempt_reads_one_source_and_no_call_counts_twice(tmp_path):
    runtime = runtime_with(tmp_path, POLICY)
    write(runtime, "RunnerUsage", runner_usage("OLD", calls=False))  # before T-26: one call
    write(runtime, "AICallUsage", call("NEW", failed=True, call_id="c1"))
    write(runtime, "AICallUsage", call("NEW", call_id="c2"))
    write(runtime, "AICallUsage", call("NEW", call_id="c2"))  # the same call written twice
    write(runtime, "RunnerUsage", runner_usage("NEW"))  # its merged usage is not added again
    write(runtime, "RunnerUsage", runner_usage("NONE"))  # marked, but no call was made
    write(runtime, "AICallUsage", call("RUNNING", purpose="cross_check"))  # no RunnerUsage yet
    write(runtime, "RunnerUsage", runner_usage("MEMBER", calls=False, ai_call=False))
    calls = usage_calls(runtime.store.db, "T")
    assert sorted(c["attempt_id"] for c in calls) == ["NEW", "NEW", "OLD", "RUNNING"]
    summary = estimate(normalize_policy(POLICY), calls, 2)
    assert summary["known_cost"] == 4.0 and summary["failed_calls"] == 1
    assert summary["purposes"] == {"cross_check": 1, "phase": 3}
    # The attempt summary counts all of a call attempt's tokens, the failed call's too.
    events = {e["attempt_id"]: e for e in attempt_usage(task_rows(runtime.store.db, ["T"]))}
    assert events["NEW"]["usage"]["input_tokens"] == 2 * USAGE["input_tokens"]
    assert events["NEW"]["runner_seconds"] == 5.0 and events["NONE"]["usage"] == {}
    assert events["RUNNING"]["usage"] == USAGE and events["OLD"]["usage"] == USAGE


def test_failed_calls_are_counted_even_without_a_price_book():
    calls = [dict(call("A", failed=True), call_id="x"), dict(call("A", failed=True), call_id="x"), call("B")]
    summary = estimate(None, calls)
    assert summary["configured"] is False and summary["failed_calls"] == 1


def test_the_period_uses_each_call_time_and_runner_time_once():
    midnight = time.mktime(time.strptime("2027-01-02", "%Y-%m-%d"))
    rows = [
        {"task_id": "T", "kind": "AICallUsage", "payload": call("A", at=midnight - 60), "created_at": midnight - 60},
        {"task_id": "T", "kind": "RunnerUsage", "payload": runner_usage("A"), "created_at": midnight + 60},
        {"task_id": "T", "kind": "AICallUsage", "payload": call("D", failed=True, purpose="drift", at=midnight + 70), "created_at": midnight + 70},
        {"task_id": "T", "kind": "RunnerUsage", "payload": runner_usage("D", seconds=2.0), "created_at": midnight + 80},
        {"task_id": "T", "kind": "RunnerUsage", "payload": runner_usage("D", seconds=2.0), "created_at": midnight + 81},
    ]
    calls, timed = select(rows)
    assert [r["kind"] for r in calls] == ["AICallUsage", "AICallUsage"] and len(timed) == 3
    tasks = [{"id": "T", "title": "t", "state": "running"}]
    policies = {"T": normalize_policy(POLICY)}
    today = report(tasks, report_calls(rows), policies, since=midnight)["totals"]
    # Yesterday's call is not today's; its attempt ended today, so its runner time is.
    assert today["calls"] == 1 and today["failed_calls"] == 1 and today["purposes"] == {"drift": 1}
    assert today["runner_seconds"] == 7.0 and today["cost"] == {"USD": 1.0}
    whole = report(tasks, report_calls(rows), policies)["totals"]
    assert whole["calls"] == 2 and whole["cost"] == {"USD": 2.0} and whole["runner_seconds"] == 7.0


def test_the_usage_page_counts_failed_and_extra_calls(tmp_path):
    from agent_dev.adapters.usage_dashboard import summary

    runtime = runtime_with(tmp_path, POLICY)
    write(runtime, "AICallUsage", call("A", failed=True))
    write(runtime, "AICallUsage", call("A", purpose="repair"))
    write(runtime, "AICallUsage", call("A", purpose="cross_check"))
    write(runtime, "RunnerUsage", runner_usage("A", seconds=3.0))
    totals = summary(runtime.root, days=0)["totals"]
    assert totals["calls"] == 3 and totals["failed_calls"] == 1 and totals["runner_seconds"] == 3.0
    assert totals["purposes"] == {"cross_check": 1, "phase": 1, "repair": 1}
    assert totals["cost"] == {"USD": 3.0}


class Recording:
    """A runner that records its calls the way the CLI/API adapters do."""

    provider = "codex_cli"
    usage_sink = None
    call_gate = None

    def __init__(self, *failures):
        self.failures, self.started = list(failures), 0

    def execute(self, request):
        check_gate(self.call_gate, request)
        self.started += 1
        failure = self.failures.pop(0) if self.failures else None
        deliver(self.usage_sink, call("", failed=bool(failure)) | {"attempt_id": request.attempt_id, "purpose": request.purpose})
        if failure:
            raise failure
        root = Path(json.loads(request.context)["repositories"]["source"]["worktree"])
        (root / "source.txt").write_text(f"step {self.started}", encoding="utf-8")
        return PhaseResult('```json\n{"handoff_status":"pass","summary":"done"}\n```', provider="codex_cli",
                           usage=USAGE, selection={"model": "gpt-x"})  # fmt: skip


def registry_for(runtime, runner):
    connection = ToolConnection("c", "P", frozenset({"code.read", "code.write", "text.generate"}), True, True, True)
    policy = runtime.store.snapshot("T")["resolved"].get("usage_policy")
    return runtime.registry("T", [RunnerCandidate(connection, runner)], policy)


@pytest.mark.parametrize("graph", [None, GRAPH], ids=["phases", "workflow-graph"])
def test_a_retry_after_a_paid_failure_waits_for_the_budget(tmp_path, graph):
    budget = {"estimated_budget": 1.0, "pause_at_budget": True, "alert_thresholds": [1.0], "price_book": PRICE}
    runtime = runtime_with(tmp_path, budget, graph)
    runner = Recording(DomainError(ErrorCode.EXTERNAL_TRANSIENT, "timed out"))
    registry = registry_for(runtime, runner)
    assert registry.records_calls is True
    first = runtime.execute("T", "run-1", runner=registry)
    # The failed call cost the whole budget: the registry's retry stops before calling again.
    assert first["state"] == "blocked" and runner.started == 1
    db = runtime.store.db
    kinds = [r["kind"] for r in db.rows("SELECT kind FROM events WHERE aggregate_id='T' AND kind IN ('AICallUsage','UsageThresholdReached','RunnerUsage') ORDER BY version")]
    assert kinds[:2] == ["AICallUsage", "UsageThresholdReached"]  # the alert came right after the call
    blocked = [json.loads(r["payload_json"]) for r in db.rows("SELECT payload_json FROM events WHERE aggregate_id='T' AND kind='ExecutionBlocked'")]
    assert blocked[-1]["reason"] == "BUDGET_PAUSE"
    usage = [json.loads(r["payload_json"]) for r in db.rows("SELECT payload_json FROM events WHERE aggregate_id='T' AND kind='RunnerUsage'")]
    assert usage and all(u.get("usage_mode") == "calls" for u in usage)
    resumed = runtime.execute("T", "run-2", runner=registry)
    assert runner.started == 2 and resumed["state"] == "blocked"  # one more budget, then the next pause
    # The successful attempt's RunnerUsage also carries its usage; it is not added again.
    assert estimate(normalize_policy(budget), usage_calls(db, "T"), 2)["known_cost"] == 2.0


def test_the_registry_asks_the_gate_only_before_calling_again():
    from agent_dev.adapters.runner_registry import CapabilityRunnerRegistry
    from agent_dev.domain.contracts import PhaseRequest, TaskRecord, TaskStatus

    asked = []

    def gate(request):
        asked.append(request.purpose)
        raise DomainError(ErrorCode.POLICY_VIOLATION, "BUDGET_PAUSE")

    class Flaky:
        provider = "codex_cli"

        def __init__(self, failures):
            self.failures, self.started = failures, 0

        def execute(self, request):
            self.started += 1
            if self.started <= self.failures:
                raise DomainError(ErrorCode.EXTERNAL_TRANSIENT, "timed out")
            return PhaseResult("out", "codex_cli", {}, {})

    def run(purpose, failures):
        runner = Flaky(failures)
        connection = ToolConnection("c", "P", frozenset({"code.write"}), True, True, True)
        registry = CapabilityRunnerRegistry([RunnerCandidate(connection, runner)], SimpleNamespace(available=lambda _id: True))
        registry.call_gate = gate
        task = TaskRecord("T", "P", TaskStatus.RUNNING, 1, {"id": "T"}, None, None)
        request = PhaseRequest(task, "developer", "A1", "d", 1, frozenset({"code.write"}), "{}", purpose=purpose)
        try:
            registry.execute(request)
        except DomainError as exc:
            return runner.started, str(exc)
        return runner.started, "done"

    # A first call (also a fallback right after a paid session) is never stopped here.
    assert run("phase", 0) == (1, "done") and asked == []
    # Calling again after a failed call waits for the budget.
    assert run("phase", 1) == (1, "BUDGET_PAUSE") and asked == ["phase"]
    # A repair or cross-check continues paid work: its retry is not stopped halfway.
    assert run("repair", 1) == (2, "done") and asked == ["phase"]


def test_a_restarted_session_asks_the_gate():
    from agent_dev.adapters.cli_runner import CliRunnerAdapter

    class Fake:
        resume_session_id, started = "s1", 0

        def run(self, *args):
            self.started += 1
            return "out"

    adapter = CliRunnerAdapter.__new__(CliRunnerAdapter)
    adapter.provider, adapter.runner = "claude_cli", Fake()
    adapter.call_gate = lambda request: (_ for _ in ()).throw(DomainError(ErrorCode.POLICY_VIOLATION, "BUDGET_PAUSE"))
    request = SimpleNamespace(attempt_id="A", phase_id="d", purpose="phase", context="{}")
    with pytest.raises(DomainError):
        adapter._restart(None, None, None, request)
    assert adapter.runner.started == 0 and adapter.runner.resume_session_id == "s1"


@pytest.mark.parametrize("lost", [True, False], ids=["never-saved", "saved-on-retry"])
def test_an_unsaved_call_record_never_hides_the_attempt_cost(tmp_path, monkeypatch, lost):
    runtime = runtime_with(tmp_path, POLICY)
    event, failures = runtime.store.event, []

    def flaky(task_id, kind, payload):
        if kind == "AICallUsage" and (lost or not failures):
            failures.append(kind)
            raise RuntimeError("database is locked")
        return event(task_id, kind, payload)

    monkeypatch.setattr(runtime.store, "event", flaky)
    monkeypatch.setattr("agent_dev.adapters.runner_calls.time.sleep", lambda _s: None)
    runner = Recording()
    runtime.execute("T", "run-1", runner=registry_for(runtime, runner))
    db = runtime.store.db
    usage = [json.loads(r["payload_json"]) for r in db.rows("SELECT payload_json FROM events WHERE aggregate_id='T' AND kind='RunnerUsage'")]
    records = db.rows("SELECT 1 FROM events WHERE aggregate_id='T' AND kind='AICallUsage'")
    assert runner.started == 3
    assert {u["usage_mode"] for u in usage} == {"calls"}
    if lost:  # Each attempt's RunnerUsage carries its unsaved record: the cost is still there.
        assert records == [] and all(len(u["unsaved_calls"]) == 1 for u in usage)
    else:  # The record was saved on the second try, once.
        assert len(records) == 3 and not any("unsaved_calls" in u for u in usage)
    assert estimate(normalize_policy(POLICY), usage_calls(db, "T"), 2)["known_cost"] == 3.0


def test_a_saved_failed_call_stays_counted_when_a_later_record_is_lost(tmp_path, monkeypatch):
    runtime = runtime_with(tmp_path, POLICY)
    event, writes = runtime.store.event, []

    def flaky(task_id, kind, payload):
        if kind == "AICallUsage":
            writes.append(payload["call_id"])
            if len(set(writes)) == 2:  # the retry's record is never saved
                raise RuntimeError("database is locked")
        return event(task_id, kind, payload)

    monkeypatch.setattr(runtime.store, "event", flaky)
    monkeypatch.setattr("agent_dev.adapters.runner_calls.time.sleep", lambda _s: None)
    transient = DomainError(ErrorCode.EXTERNAL_TRANSIENT, "timed out")
    runner = Recording(transient, transient)
    result = runtime.execute("T", "run-1", runner=registry_for(runtime, runner))
    assert result["state"] == "blocked" and runner.started == 2
    summary = estimate(normalize_policy(POLICY), usage_calls(runtime.store.db, "T"), 2)
    assert summary["known_cost"] == 2.0 and summary["failed_calls"] == 2


def test_an_alert_failure_never_undoes_the_call_record(tmp_path, monkeypatch):
    runtime = runtime_with(tmp_path, POLICY)

    def broken(*args):
        raise RuntimeError("alert store down")

    monkeypatch.setattr(runtime.store, "record_usage_thresholds", broken)
    runtime._call_sink("T", None)(call("A"))  # no exception reaches the adapter
    assert len(runtime.store.db.rows("SELECT 1 FROM events WHERE aggregate_id='T' AND kind='AICallUsage'")) == 1


def test_a_registry_with_a_runner_that_cannot_record_writes_no_call_records(tmp_path):
    runtime = runtime_with(tmp_path, POLICY)

    class Plain:
        provider = "codex_cli"

    recording = Recording()
    connection = ToolConnection("c", "P", frozenset({"code.write"}), True, True, True)
    registry = runtime.registry("T", [RunnerCandidate(connection, recording), RunnerCandidate(connection, Plain())], None)
    # Partial records would hide the other runner's calls from readers: none are written.
    assert registry.records_calls is False and recording.usage_sink is None and recording.call_gate is not None



def test_the_usage_page_names_failed_and_extra_calls(tmp_path):
    import os
    import shutil
    import subprocess
    import threading

    from agent_dev.ui.local_web import make_server
    from agent_dev.ui.usage_server import UsageWeb

    module = os.environ.get("AGENT_DEV_TEST_PLAYWRIGHT_MODULE")
    executable = os.environ.get("AGENT_DEV_TEST_BROWSER_EXECUTABLE")
    if not module or not executable or not shutil.which("node"):
        pytest.skip("Opt in to installed Playwright/browser; no installation.")
    runtime = runtime_with(tmp_path, POLICY)
    write(runtime, "AICallUsage", call("A", failed=True))
    write(runtime, "AICallUsage", call("A", purpose="repair"))
    write(runtime, "AICallUsage", call("A", purpose="cross_check"))
    write(runtime, "RunnerUsage", runner_usage("A"))
    server = make_server(UsageWeb(runtime.root))
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        result = subprocess.run(
            ["node", str(Path(__file__).with_name("usage_failed_browser.cjs")), module, executable,
             f"http://127.0.0.1:{server.server_address[1]}"],
            capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=browser_timeout(120), check=False,
        )  # fmt: skip
        assert result.returncode == 0, result.stdout + result.stderr
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


@pytest.mark.parametrize("graph", [None, GRAPH], ids=["phases", "workflow-graph"])
def test_an_unsaved_paid_failure_still_stops_the_retry(tmp_path, monkeypatch, graph):
    budget = {"estimated_budget": 1.0, "pause_at_budget": True, "price_book": PRICE}
    runtime = runtime_with(tmp_path, budget, graph)
    event = runtime.store.event

    def lost(task_id, kind, payload):
        if kind == "AICallUsage":
            raise RuntimeError("database is locked")
        return event(task_id, kind, payload)

    monkeypatch.setattr(runtime.store, "event", lost)
    monkeypatch.setattr("agent_dev.adapters.runner_calls.time.sleep", lambda _s: None)
    runner = Recording(DomainError(ErrorCode.EXTERNAL_TRANSIENT, "timed out"))
    result = runtime.execute("T", "run-1", runner=registry_for(runtime, runner))
    assert result["state"] == "blocked" and runner.started == 1
    assert estimate(normalize_policy(budget), usage_calls(runtime.store.db, "T"), 2)["known_cost"] == 1.0
