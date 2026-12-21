"""The ready run's guard before every new AI send (T-172 plan 6.9, PR②).

The guard is put in ``store.run_guard`` directly (no loop yet). It stops the next send, never one
under way; with no guard nothing changes (the existing runtime, daily cap and drift tests).
"""

import json
import time
from types import SimpleNamespace

import pytest
from test_approval_prices import approve_plan, project  # noqa: F401  (pytest fixture)
from test_budget_pause import GRAPH, PRICE, Runner, runtime_with
from test_daily_cap import set_cap
from test_multi_ai import api_config, api_server  # noqa: F401  (pytest fixture)

from agent_dev.adapters import daily_spend, ready_run_spend, runner_calls
from agent_dev.adapters.api_runner import ApiRunnerAdapter
from agent_dev.adapters.cli_runner import CliRunnerAdapter
from agent_dev.adapters.ready_run_spend import RunGuard, cost_fingerprint, unsettled_drift
from agent_dev.adapters.studio_generation import cli_generate
from agent_dev.domain.errors import DomainError, ErrorCode


def guard_for(runtime, *, run_limit=100.0, started_at=None, fingerprint=None, run_id="R1", hold=True, budget=None, drift=()):
    targets = [{"task_id": "T", "metered": True}]
    if hold:
        runtime.safety.acquire("ready-run", run_id, ttl=120)
    started = {
        "targets": targets,
        "spend": {"started_at": time.time() - 1 if started_at is None else started_at, "run_limit": run_limit},
        "cost_fingerprint": cost_fingerprint(runtime.store, targets, list(drift)) if fingerprint is None else fingerprint,
        "drift": list(drift),
    }
    guard = RunGuard(runtime.store, "PLAN", run_id, started)
    runtime.store.run_guard = guard
    return guard


def capped(tmp_path, **policy):
    return runtime_with(tmp_path, {"price_book": PRICE, "daily_cap": 50.0, **policy}, GRAPH)


def blocked_by_guard(result):
    return result["state"] == "blocked" and result["reason"] == "READY_RUN_LIMIT"


# 44, 6: the run limit stops the next role; the role under way finished


def test_the_run_limit_stops_the_next_role_and_no_later_role_runs(tmp_path):
    runtime = capped(tmp_path)
    guard = guard_for(runtime, run_limit=1.5)  # each call costs 1.0 USD
    runner = Runner()
    result = runtime.execute("T", "run-1", runner=runner)
    assert blocked_by_guard(result) and len(runner.calls) == 2 and guard.tripped == "RUN_BUDGET"
    reasons = [json.loads(r["payload_json"]).get("reason") for r in runtime.store.db.rows(
        "SELECT payload_json FROM events WHERE aggregate_id='T' AND kind='ExecutionBlocked'")]  # fmt: skip
    assert reasons == ["READY_RUN_LIMIT"]


@pytest.mark.parametrize(
    ("setup", "code"),
    [
        (lambda runtime: guard_for(runtime, hold=False), "LEASE_LOST"),
        (lambda runtime: guard_for(runtime, started_at=time.time() - ready_run_spend.RUN_SECONDS - 1), "RUN_TIME_LIMIT"),
        (lambda runtime: guard_for(runtime, fingerprint="other"), "COST_SETTINGS_CHANGED"),
        (lambda runtime: guard_for(runtime, run_limit=0.0), "RUN_BUDGET"),
    ],
    ids=["lease", "time", "cost-settings", "limit"],
)
def test_each_stop_holds_back_the_first_call(tmp_path, setup, code):
    runtime = capped(tmp_path)
    guard = setup(runtime)
    runner = Runner()
    assert blocked_by_guard(runtime.execute("T", "run-1", runner=runner)) and runner.calls == []
    assert guard.tripped == code


def test_a_stop_now_request_of_this_run_holds_back_the_next_call(tmp_path):
    runtime = capped(tmp_path)
    guard = guard_for(runtime)
    runtime.store.event("PLAN", "ReadyRunStopRequested", {"run_id": "R0", "now": True})  # another run's
    assert guard.check("T") is None
    runtime.store.event("PLAN", "ReadyRunStopRequested", {"run_id": "R1", "now": False})  # after this task
    assert guard.check("T") is None
    runtime.store.event("PLAN", "ReadyRunStopRequested", {"run_id": "R1", "now": True})
    assert guard.check("T") == ("READY_RUN_LIMIT", {"tripped": "USER_STOP_NOW", "task_id": "T"})


# 46, 4: a removed cap stops, with or without the store's daily cap object


def test_a_removed_cap_stops_even_where_the_store_has_no_cap_check(tmp_path):
    runtime = capped(tmp_path)
    guard = guard_for(runtime)
    set_cap(runtime, None)
    runner = Runner()
    assert blocked_by_guard(runtime.execute("T", "run-1", runner=runner)) and runner.calls == []
    assert guard.tripped == "DAILY_CAP_REMOVED"
    runtime.store.spend_limit = None  # the branch that returns early without a cap
    guard.tripped = ""
    assert guard.check("T")[1]["tripped"] == "DAILY_CAP_REMOVED"


# 57: the current daily cap counts too, for every send


def test_a_cap_lowered_during_the_run_stops_the_next_send(tmp_path):
    runtime = capped(tmp_path)
    guard = guard_for(runtime, run_limit=10.0)
    runner = Runner()
    set_cap(runtime, 50.0)
    runtime.execute("T", "run-1", runner=runner)  # runs to the end (3 USD)
    set_cap(runtime, 1.0)
    guard.tripped = ""
    with pytest.raises(DomainError, match="READY_RUN_LIMIT"):
        guard.require_send("T")
    assert guard.tripped == "DAILY_CAP"


def test_a_cap_that_cannot_be_read_stops(tmp_path):
    runtime = capped(tmp_path)
    guard = guard_for(runtime)
    set_cap(runtime, "lots")
    assert guard.check("T")[1]["tripped"] == "DAILY_CAP"


# D31: a task whose budget pause is off stops at its budget


def test_a_task_without_a_budget_pause_stops_at_its_budget(tmp_path):
    runtime = capped(tmp_path, estimated_budget=1.5)
    guard = guard_for(runtime)
    runner = Runner()
    assert blocked_by_guard(runtime.execute("T", "run-1", runner=runner)) and len(runner.calls) == 2
    assert guard.tripped == "BUDGET_EXCEEDED"


# 48: records not saved yet count


def test_unsaved_records_are_counted_as_pending(tmp_path):
    runtime = capped(tmp_path)
    guard = guard_for(runtime, run_limit=0.5)
    record = {"call_id": "c1", "attempt_id": "A", "phase_id": "developer", "purpose": "phase", "provider": "codex_cli",
              "model": "gpt-x", "usage": {"input_tokens": 600_000, "output_tokens": 400_000}, "failed": False,
              "recorded_at": time.time()}  # fmt: skip
    assert guard.check("T") is None
    gate = runner_calls.send_gate(runtime.store, "T", lambda: None, {"unsaved": {"A": [record]}})
    with pytest.raises(DomainError, match="READY_RUN_LIMIT"):
        gate()
    assert guard.tripped == "RUN_BUDGET"


# 58: the contract of the two entry points


def test_check_returns_and_require_send_raises(tmp_path, monkeypatch):
    runtime = capped(tmp_path)
    guard = guard_for(runtime)
    assert guard.check("T") is None and guard.require_send("T") is None
    monkeypatch.setattr(ready_run_spend, "unsettled_drift", lambda *a: (_ for _ in ()).throw(OSError("disk")))
    assert guard.check("T") == ("READY_RUN_LIMIT", {"tripped": "READ_FAILED", "task_id": "T"})  # never raises
    with pytest.raises(DomainError) as caught:
        guard.require_send("T")
    assert caught.value.code == ErrorCode.POLICY_VIOLATION and str(caught.value) == "READY_RUN_LIMIT"
    assert guard.tripped == "READ_FAILED"  # the first code is kept


def test_without_a_guard_the_send_gate_is_the_skill_check_alone(tmp_path):
    runtime = capped(tmp_path)
    seen = []
    runner_calls.send_gate(runtime.store, "T", lambda: seen.append("skill"), {})()
    assert seen == ["skill"]

    def changed():
        raise DomainError(ErrorCode.POLICY_VIOLATION, "SKILLS_CHANGED")

    guard_for(runtime, run_limit=0.0)
    with pytest.raises(DomainError, match="SKILLS_CHANGED"):  # the skill lock still comes first
        runner_calls.send_gate(runtime.store, "T", changed, {})()


# The runtime's own runners carry the gate; an API send and its retry are held back (45, 53)


def test_the_runtimes_runners_ask_the_guard_before_every_send(project):  # noqa: F811
    from agent_dev.adapters.workflow_runtime import WorkflowRuntime

    approve_plan(project, lambda profile: None)
    runtime = WorkflowRuntime(project)
    registry = runtime.runners("T")
    asked = []
    runtime.store.run_guard = SimpleNamespace(require_send=lambda task_id, pending: asked.append(task_id))
    for candidate in registry.candidates:
        candidate.runner.skill_gate()
    assert asked == ["T"] * len(registry.candidates) and asked

    def refuse(task_id, pending):
        raise DomainError(ErrorCode.POLICY_VIOLATION, "READY_RUN_LIMIT")

    runtime.store.run_guard = SimpleNamespace(require_send=refuse)
    with pytest.raises(DomainError, match="READY_RUN_LIMIT"):
        registry.candidates[0].runner.skill_gate()


def test_an_api_retry_is_not_sent_once_the_guard_refuses(api_server):  # noqa: F811
    sends = []

    def gate():
        sends.append(1)
        if len(sends) > 1:
            raise DomainError(ErrorCode.POLICY_VIOLATION, "READY_RUN_LIMIT")

    adapter = ApiRunnerAdapter("compatible_api", dict(api_config("compatible_api", api_server.url), skill_gate=gate))
    adapter.pause = lambda _seconds: None
    api_server.status = 503
    with pytest.raises(DomainError, match="READY_RUN_LIMIT"):
        adapter.generate("a", {"title": "t"}, "developer", 30, purpose="cross_check", tries=3)
    assert len(api_server.calls) == 1 and len(sends) == 2


def test_a_cli_repair_send_is_held_back(tmp_path):
    def gate():
        raise DomainError(ErrorCode.POLICY_VIOLATION, "READY_RUN_LIMIT")

    adapter = CliRunnerAdapter("claude_cli", {"skill_gate": gate}, tmp_path)
    started = []
    adapter.runner.run = lambda *a: started.append(a) or ""
    request = SimpleNamespace(purpose="repair", attempt_id="a", phase_id="developer", task=SimpleNamespace(definition={}))
    with pytest.raises(DomainError, match="READY_RUN_LIMIT"):
        adapter._call({}, {}, {}, "{}", request)
    assert started == []


def test_an_optional_review_never_swallows_the_guard():
    import inspect

    from agent_dev.adapters import runner_registry

    assert '"SKILLS_CHANGED", "SKILL_UNAVAILABLE", "READY_RUN_LIMIT"' in inspect.getsource(runner_registry)


# 54, 55: the drift check's sends


class Process:
    def __init__(self):
        self.runs, self.extra_args, self.call_started = [], [""], None

    def run(self, *args):
        self.runs.append(args)
        self.call_started = True
        return '{"ok": true}'


def drift_runner(monkeypatch, gate):
    process = Process()

    def adapter(provider, config, workspace, grant):
        made = CliRunnerAdapter.__new__(CliRunnerAdapter)
        made.runner, made.skill_gate = process, config.get("skill_gate")
        return made

    monkeypatch.setattr("agent_dev.adapters.studio_generation.CliRunnerAdapter", adapter)
    reports = []
    grant = {"runner_config": {"skill_gate": gate} if gate else {}, "usage_sink": lambda *a, **k: reports.append(a), "holder": "J"}
    return process, reports, grant


def test_a_drift_cli_send_is_held_back_by_its_gate_and_studio_is_unchanged(monkeypatch):
    def refuse():
        raise daily_spend.DailyCapReached(daily_spend.READY_RUN)

    process, reports, grant = drift_runner(monkeypatch, refuse)
    with pytest.raises(daily_spend.DailyCapReached):
        cli_generate("drift", {"diff": "x", "language": "Korean", "requirements": []}, "claude_cli", "m", None, grant)
    assert process.runs == [] and reports == []
    process, reports, grant = drift_runner(monkeypatch, None)  # Studio and drafts: no gate
    assert cli_generate("drift", {"diff": "x", "language": "Korean", "requirements": []}, "claude_cli", "m", None, grant) == {"ok": True}
    assert len(process.runs) == 1


def test_a_drift_api_send_is_held_back_by_its_gate(api_server):  # noqa: F811
    def refuse():
        raise daily_spend.DailyCapReached(daily_spend.READY_RUN)

    grant = {"runner_config": dict(api_config("compatible_api", api_server.url), skill_gate=refuse), "holder": "J"}
    with pytest.raises(daily_spend.DailyCapReached):
        cli_generate("drift", {"diff": "x", "language": "Korean", "requirements": []}, "compatible_api", "fixture-model", None, grant)
    assert api_server.calls == []


def test_the_studio_gate_turns_the_guards_refusal_into_a_daily_cap_stop(tmp_path, monkeypatch):
    monkeypatch.setattr(daily_spend, "for_workspace", lambda *a: None)  # no state DB: the cap passes

    def refuse():
        raise DomainError(ErrorCode.POLICY_VIOLATION, "READY_RUN_LIMIT")

    with pytest.raises(daily_spend.DailyCapReached) as caught:
        daily_spend.studio_gate(tmp_path, extra=refuse)()
    assert str(caught.value) == daily_spend.READY_RUN
    daily_spend.studio_gate(tmp_path)()  # without extra: as before
    seen = []
    daily_spend.studio_gate(tmp_path, extra=lambda: seen.append(1))()
    assert seen == [1]


def test_a_reviewer_other_than_confirmed_starts_no_drift_check(tmp_path, monkeypatch):
    from agent_dev.adapters import drift_check

    runtime = capped(tmp_path)
    guard = guard_for(runtime, drift=[{"task_id": "T", "mode": "warn", "candidates": [{"provider": "x", "model": "y", "billing": "metered"}]}])
    with pytest.raises(DomainError, match="READY_RUN_LIMIT"):
        guard.drift("T", "claude_cli", "m")
    assert guard.tripped == "DRIFT_POLICY_CHANGED"
    other = guard_for(runtime, run_id="R1", hold=False)  # a task without confirmed drift candidates
    with pytest.raises(DomainError):
        other.drift("T", "x", "y")
    monkeypatch.setattr(drift_check, "status", lambda db, task_id: {"gate": {"state": "missing"}, "running": False})
    monkeypatch.setattr(drift_check, "requirements", lambda db, task_id: [{"id": "R", "acceptance": []}])
    monkeypatch.setattr(drift_check, "reviewer", lambda *a: ("claude_cli", "m", {}))
    monkeypatch.setattr("agent_dev.adapters.workspace_trust.require", lambda *a: None)
    monkeypatch.setattr("agent_dev.adapters.secrets.require_readable", lambda root: ())
    result = drift_check.after_verification(runtime.root, runtime.store.db, "T", guard=guard)
    assert result["state"] == "skipped"
    assert not runtime.store.db.rows("SELECT 1 FROM events WHERE kind='DriftStarted'")


# 10 (D45, D48, D51): drift checks whose cost is not on record


def drift_event(runtime, kind, payload, at, task="T"):
    store = runtime.store
    with store.db.transaction() as connection:
        version = connection.execute("SELECT COALESCE(MAX(version),0)+1 FROM events WHERE aggregate_id=?", (task,)).fetchone()[0]
        connection.execute(
            "INSERT INTO events VALUES(?,?,?,?,?,?)", (kind + payload.get("id", "") + str(version), task, version, kind, json.dumps(payload), at)
        )


def drift_lease(runtime, task, holder, expires_at):
    runtime.safety.acquire("drift:" + task, holder, ttl=120)
    with runtime.store.db.transaction() as connection:
        connection.execute("UPDATE leases SET expires_at=? WHERE resource=?", (expires_at, "drift:" + task))


def test_unsettled_drift_checks_are_found_and_settled_ones_are_not(tmp_path):
    runtime = capped(tmp_path)
    db, since, now = runtime.store.db, 10_000.0, 20_000.0
    drift_event(runtime, "DriftStarted", {"id": "A"}, since + 5)  # no result, no lease: interrupted
    drift_event(runtime, "DriftStarted", {"id": "B"}, since + 6)
    drift_event(runtime, "RunnerUsage", {"attempt_id": "B", "phase_id": "drift"}, since + 9)  # settled
    drift_event(runtime, "DriftStarted", {"id": "C"}, since + 7)
    drift_event(runtime, "DriftFailed", {"id": "C", "cause": "DailyCapReached"}, since + 8)  # before its call
    drift_event(runtime, "DriftStarted", {"id": "D"}, since - 60)  # before midnight, result after it (D51)
    drift_event(runtime, "DriftChecked", {"id": "D"}, since + 30)
    drift_event(runtime, "DriftStarted", {"id": "G"}, since - 100)
    drift_event(runtime, "DriftChecked", {"id": "G"}, since - 50)  # all before: yesterday's
    drift_event(runtime, "DriftStarted", {"id": "E"}, since - 5000, "T2")  # its lease ended before since:
    drift_lease(runtime, "T2", "E", 0)  # released (0 says no time), and an API call outlives its lease (Codex P1)
    drift_event(runtime, "DriftStarted", {"id": "F"}, since - 5000, "T3")
    drift_lease(runtime, "T3", "F", since - 4000)  # expired before since: the call may still have ended after
    drift_event(runtime, "DriftStarted", {"id": "H"}, since - 5000, "T4")  # a later check finished before since
    drift_event(runtime, "DriftStarted", {"id": "H2"}, since - 3000, "T4")
    drift_event(runtime, "DriftChecked", {"id": "H2"}, since - 2900, "T4")  # says nothing about H's call
    drift_event(runtime, "DriftStarted", {"id": "I"}, since - 90_000, "T5")  # however long ago
    drift_event(runtime, "DriftStarted", {"id": "J"}, since + 10, "T6")  # result saved, usage not yet, lease alive
    drift_event(runtime, "DriftChecked", {"id": "J"}, since + 20, "T6")
    drift_lease(runtime, "T6", "J", now + 60)
    drift_event(runtime, "DriftStarted", {"id": "K"}, since - 5000, "T7")  # the user checked its cost (D52)
    drift_event(runtime, ready_run_spend.ACKNOWLEDGED, {"check_id": "K"}, since + 50, "T7")
    assert [item["check_id"] for item in unsettled_drift(db, since, now)] == ["A", "D", "E", "F", "H", "I"]


def test_a_running_drift_check_is_not_counted_until_it_ends(tmp_path):
    runtime = capped(tmp_path)
    drift_event(runtime, "DriftStarted", {"id": "A"}, time.time())
    runtime.safety.acquire("drift:T", "A", ttl=120)
    assert unsettled_drift(runtime.store.db, time.time() - 100, time.time()) == []


def test_an_unsettled_drift_check_stops_the_run(tmp_path):
    runtime = capped(tmp_path)
    guard = guard_for(runtime)
    drift_event(runtime, "DriftStarted", {"id": "A"}, time.time())
    assert guard.check("T")[1]["tripped"] == "PRICE_UNKNOWN"
