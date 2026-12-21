"""The ready run loop on a real store and worktrees with a fake runner (T-172 plan 6.2).

Each test plans several tasks of one project, confirms with ``preview`` and runs ``run`` with the
digest and run limit it showed; waits use an injected clock and wait, never a fixed sleep.
"""

import json
import subprocess
import sys
import threading
from pathlib import Path
from types import SimpleNamespace

import pytest
from test_budget_pause import GRAPH, PRICE, USAGE
from test_daily_cap import set_cap

from agent_dev.adapters import ready_run_loop, ready_run_spend, ready_run_view, ready_runs
from agent_dev.adapters.workflow_runtime import WorkflowRuntime
from agent_dev.domain import ready_run
from agent_dev.domain.contracts import PhaseResult
from agent_dev.domain.errors import DomainError, ErrorCode

OK = {"state": "ok", "free_percent": 50, "pressure": "normal"}
ONE_ROLE = {"schema_version": 1, "id": "one", "name": "One", "edges": [{"from": "d1", "to": "verify"}],
            "nodes": [{"id": "d1", "kind": "role", "role_id": "developer"},
                      {"id": "verify", "kind": "verification", "gate_ids": ["unit"]}]}  # fmt: skip


def git(root, *args):
    subprocess.run(["git", "-C", str(root), *args], check=True, capture_output=True)


class Runner:
    """Writes the worktree and passes; ``plan`` maps a call number to what that call does."""

    def __init__(self, plan=None):
        self.calls, self.plan = [], plan or {}

    def execute(self, request):
        self.calls.append((request.task.task_id, request.phase_id))
        action = self.plan.get(len(self.calls))
        if callable(action):
            action(request)
        root = Path(json.loads(request.context)["repositories"]["source"]["worktree"])
        (root / "source.txt").write_text(f"step {len(self.calls)}", encoding="utf-8")
        status = "blocked" if action == "block" else "pass"
        return PhaseResult(
            f'```json\n{{"handoff_status":"{status}","summary":"done"}}\n```',
            provider="codex_cli",
            usage=USAGE,
            selection={"model": "gpt-x", "effort": "medium", "reason": "test"},
        )


def metered(graph):
    """Every role on the priced CLI, so the tasks pay per use the way the confirmation sees them."""
    nodes = [dict(node, provider="codex_cli") if node["kind"] == "role" else node for node in graph["nodes"]]
    return dict(graph, nodes=nodes)


def plan_runtime(tmp_path, *, tasks=("A", "B", "C"), policy=None, graph=ONE_ROLE, depends=None, extra=None):
    source = tmp_path / "source"
    source.mkdir()
    (source / "source.txt").write_text("base", encoding="utf-8")
    git(source, "init", "-q")
    git(source, "add", "-A")
    git(source, "-c", "user.name=T", "-c", "user.email=t@example.test", "commit", "-qm", "base")
    root = tmp_path / "app"
    (root / "config").mkdir(parents=True)
    (root / "config/runtime.json").write_text(json.dumps({"orchestrator_v2": {"execute": True}}), encoding="utf-8")
    runtime = WorkflowRuntime(root)
    runtime.store.register_project("P", "Project", {
        "repositories": {"source": {"path": str(source), "allowed_paths": ["source.txt"]}},
        "phases": [{"id": "developer", "capabilities": ["code.write"]}],
        "verification": {"commands": [{"name": "unit", "repository": "source", "command": [sys.executable, "-c", "print(1)"]}],
                         "required_gates": ["unit"]},
        "usage_policy": {"price_book": PRICE, "daily_cap": 50.0, **(policy or {})},
        **({"workflow": {"document": metered(graph)}} if graph else {}),
        **(extra or {}),
    })  # fmt: skip
    runtime.store.design("P", "D", "## Scope\nS\n## Acceptance\nA\n## Constraints\nC")
    runtime.store.approve("design", "D", 1, "user")
    items = [{"id": task, "title": f"Task {task}", **({"depends_on": depends[task]} if depends and task in depends else {})}
             for task in tasks]  # fmt: skip
    runtime.store.create_plan("P", "PLAN", "D", 1, items)
    runtime.store.approve("plan", "PLAN", 1, "user")
    for task in tasks:
        runtime.store.create_snapshot(task, runtime.resolve_snapshot(task))
    return runtime


class Clock:
    def __init__(self, now=None):
        import time

        self.now = time.time() if now is None else now

    def __call__(self):
        return self.now

    def wait(self, seconds):
        self.now += seconds
        return False


def start(runtime, runner=None, *, limit=None, request_id="R1", memory=lambda: OK, clock=None, **kwargs):
    view = ready_run_view.preview(runtime, "PLAN", limit)
    amount = (view["run_limit"] or {}).get("amount") if limit is None else limit
    clock = clock or Clock()
    return ready_run_loop.run(
        runtime, "PLAN", view["digest"], amount, actor="tester", request_id=request_id, runner=runner or Runner(),
        memory=memory, clock=clock, wait=clock.wait, **kwargs,
    )  # fmt: skip


def kinds(runtime, plan="PLAN"):
    return [row["kind"] for row in runtime.store.db.rows(
        "SELECT kind FROM events WHERE aggregate_id=? ORDER BY version", (plan,)) if row["kind"].startswith("ReadyRun")]  # fmt: skip


def finished(runtime):
    rows = runtime.store.db.rows("SELECT payload_json FROM events WHERE aggregate_id='PLAN' AND kind='ReadyRunFinished'")
    return [json.loads(row["payload_json"]) for row in rows]


# 1: three independent tasks


def test_three_ready_tasks_run_in_order_and_each_is_published_ready(tmp_path):
    runtime = plan_runtime(tmp_path)
    runner = Runner()
    result = start(runtime, runner)
    assert result["stop"] == "DONE" and result["state"] == "finished", result
    assert [row["state"] for row in result["rows"]] == ["pr_ready"] * 3
    assert [call[0] for call in runner.calls] == ["A", "B", "C"]
    assert kinds(runtime) == ["ReadyRunStarted"] + ["ReadyRunTaskStarted", "ReadyRunTaskFinished"] * 3 + ["ReadyRunFinished"]
    assert runtime.store.run_guard is None
    lease = ready_run_view.lease_row(runtime.store.db, ready_run.LEASE)
    assert lease["expires_at"] == 0  # released


# 2: a task whose predecessor is not completed is left out


def test_a_task_waiting_for_another_is_left_out_of_the_targets(tmp_path):
    runtime = plan_runtime(tmp_path, tasks=("A", "B"), depends={"B": ["A"]})
    view = ready_run_view.preview(runtime, "PLAN")
    assert [t["task_id"] for t in view["targets"]] == ["A"]
    assert view["excluded"] == [{"task_id": "B", "code": "DEPENDENCIES", "pending": ["A"]}]


# 3: two blocked tasks in a row stop the run


def test_two_blocked_tasks_in_a_row_stop_the_run(tmp_path):
    runtime = plan_runtime(tmp_path)
    runner = Runner({1: "block", 2: "block"})
    result = start(runtime, runner)
    assert result["stop"] == "BLOCKED_STREAK", result
    assert [row["state"] for row in result["rows"]] == ["blocked", "blocked", "not_started"]
    assert [call[0] for call in runner.calls] == ["A", "B"]
    assert finished(runtime)[0]["not_started"] == ["C"]


# 5 (b), 6, 44: the run limit stops the next role of the same task


def test_the_run_limit_stops_the_next_role_and_the_run(tmp_path):
    runtime = plan_runtime(tmp_path, graph=GRAPH)  # three roles, 1.0 USD each
    runner = Runner()
    result = start(runtime, runner, limit=1.5)
    assert result["stop"] == "RUN_BUDGET", result
    assert len(runner.calls) == 2 and result["rows"][0]["state"] == "blocked"
    assert result["rows"][0]["code"] == "RUN_BUDGET"
    assert [row["state"] for row in result["rows"][1:]] == ["not_started", "not_started"]


# 5 (a), 7, 8: what refuses a start, and nothing is written


def today_is(**figures):
    def change(runtime):
        runtime.store.spend_limit.today = lambda *a: {"cap": 1.0, "currency": "USD", "spent": 1.0, **figures}

    return change


@pytest.mark.parametrize(
    ("change", "code"),
    [
        (lambda runtime: set_cap(runtime, None), "DAILY_CAP_NONE"),
        (lambda runtime: set_cap(runtime, "lots"), "DAILY_CAP_UNREADABLE"),
        (today_is(reached=True), "DAILY_CAP_REACHED"),
        (today_is(cap=9.0, reached=False, unknown_calls=2), "PRICE_UNKNOWN"),
    ],
    ids=["no-cap", "unreadable", "reached", "unknown-calls-today"],
)
def test_a_refused_start_writes_nothing(tmp_path, change, code):
    runtime = plan_runtime(tmp_path)
    change(runtime)
    view = ready_run_view.preview(runtime, "PLAN")
    assert view["refusal"]["code"] == code
    runner = Runner()
    with pytest.raises(DomainError) as caught:
        ready_run_loop.run(runtime, "PLAN", view["digest"], None, actor="t", request_id="R1", runner=runner, memory=lambda: OK)
    assert caught.value.code == ErrorCode.POLICY_VIOLATION and str(caught.value) == view["refusal"]["message"]
    assert kinds(runtime) == [] and runner.calls == []


def test_subscription_tools_alone_start_without_a_cap(tmp_path):
    runtime = plan_runtime(tmp_path, policy={"price_book": []})
    set_cap(runtime, None)
    view = ready_run_view.preview(runtime, "PLAN")
    assert view["refusal"] is None and view["run_limit"] is None and not any(t["metered"] for t in view["targets"])


# 9: stopping


def test_stop_after_the_task_under_way(tmp_path):
    runtime = plan_runtime(tmp_path)
    runner = Runner({1: lambda request: ready_runs.stop(runtime, "PLAN", now=False, actor="t")})
    result = start(runtime, runner)
    assert result["stop"] == "USER_STOP", result
    assert [row["state"] for row in result["rows"]] == ["pr_ready", "not_started", "not_started"]


def test_stop_now_holds_back_the_next_ai_call(tmp_path):
    runtime = plan_runtime(tmp_path, graph=GRAPH)
    answers = []
    runner = Runner({1: lambda request: answers.append(ready_runs.stop(runtime, "PLAN", now=True, actor="t"))})
    result = start(runtime, runner)
    assert result["stop"] == "USER_STOP_NOW" and len(runner.calls) == 1, result
    assert result["rows"][0]["state"] == "blocked" and answers[0]["message"] == ready_runs.STOP_NOW


def test_stop_without_a_live_run_is_refused_and_writes_nothing(tmp_path):
    runtime = plan_runtime(tmp_path)
    with pytest.raises(DomainError, match=ready_runs.NO_RUN):
        ready_runs.stop(runtime, "PLAN", now=False, actor="t")
    assert kinds(runtime) == []


def test_a_stop_while_waiting_for_memory_stops_before_any_call(tmp_path):
    runtime = plan_runtime(tmp_path)
    asked = []

    def memory():
        asked.append(1)
        if len(asked) == 2:
            ready_runs.stop(runtime, "PLAN", now=False, actor="t")
        return {"state": "low"}

    runner = Runner()
    result = start(runtime, runner, memory=memory)
    assert result["stop"] == "USER_STOP" and runner.calls == [] and len(asked) == 2, result


# 10, 11: memory and leftover processes


def test_low_memory_for_two_minutes_stops_the_run(tmp_path):
    runtime = plan_runtime(tmp_path)
    runner = Runner()
    result = start(runtime, runner, memory=lambda: {"state": "low"})
    assert result["stop"] == "MEMORY_LOW" and runner.calls == []


def test_low_then_enough_memory_goes_on_and_unknown_is_noted(tmp_path):
    runtime = plan_runtime(tmp_path, tasks=("A",))
    states = iter([{"state": "low"}, {"state": "unknown"}])
    result = start(runtime, memory=lambda: next(states, {"state": "unknown"}))
    assert result["stop"] == "DONE"
    row = runtime.store.db.rows("SELECT payload_json FROM events WHERE kind='ReadyRunTaskFinished'")[0]
    assert json.loads(row["payload_json"])["memory"] == "unknown"


def test_a_leftover_ai_process_of_the_previous_task_stops_the_run(tmp_path, monkeypatch):
    runtime = plan_runtime(tmp_path, tasks=("A", "B"))
    registry = Path(runtime.store.db.path).parent / "data/process_registry.json"
    registry.parent.mkdir(parents=True, exist_ok=True)
    registry.write_text('{"processes": []}', encoding="utf-8")
    monkeypatch.setattr(ready_run_loop.ProcessRegistry, "active", lambda self, task=None: [{"confirmed": task == "A"}])
    result = start(runtime)
    assert result["stop"] == "LEFTOVER_PROCESS" and [r["state"] for r in result["rows"]] == ["pr_ready", "not_started"]


def test_no_process_registry_file_is_unknown_and_never_created(tmp_path):
    runtime = plan_runtime(tmp_path, tasks=("A", "B"))
    registry = Path(runtime.store.db.path).parent / "data/process_registry.json"
    registry.unlink(missing_ok=True)
    assert ready_run_loop._leftover(runtime.store.db.path, "A") == "" and not registry.exists()


# 12, 13: capacity and a repository held by someone else


def test_a_task_waiting_for_capacity_stops_the_run(tmp_path):
    runtime = plan_runtime(tmp_path)

    def busy(request):
        raise DomainError(ErrorCode.CAPACITY_EXHAUSTED, "한도")

    result = start(runtime, Runner({1: busy}))
    assert result["stop"] == "CAPACITY" and result["rows"][0]["state"] == "capacity", result


def test_a_repository_held_too_long_skips_the_task_as_busy(tmp_path, monkeypatch):
    monkeypatch.setattr(ready_run_loop, "LOOP_TTL", 10**6)  # the fake clock jumps; the real beat keeps up
    runtime = plan_runtime(tmp_path, tasks=("A", "B"))
    common = runtime.store.snapshot("A")["resolved"]["repositories"]["source"]["common_dir"]
    clock = Clock()
    runtime.safety.acquire(f"repository:{common}", "someone", ttl=10_000)  # longer than the wait
    runner = Runner()
    result = start(runtime, runner, clock=clock)
    assert [row["state"] for row in result["rows"]] == ["busy", "busy"] and runner.calls == []
    assert result["stop"] == "DONE"


# 14: a failure's own words never leave the log


RAW = "/Users/someone/.ssh/id_rsa sk-" + "x" * 24


def raw_free(runtime, result):
    text = json.dumps(result, ensure_ascii=False) + json.dumps(
        [row["payload_json"] for row in runtime.store.db.rows("SELECT payload_json FROM events")]
        + [row["payload_json"] for row in runtime.store.db.rows("SELECT payload_json FROM notification_outbox")]
    )
    return "id_rsa" not in text and "sk-xxxx" not in text and "/Users/someone" not in text


def test_a_failure_of_the_loop_is_described_without_its_raw_text(tmp_path, monkeypatch):
    runtime = plan_runtime(tmp_path)

    def broken(*args, **kwargs):
        raise OSError(RAW)

    monkeypatch.setattr(runtime, "execute", broken)
    result = start(runtime)
    assert result["stop"] == "RUN_FAILED" and result["passed"] is False and result["error"] == "RUN_FAILED", result
    assert raw_free(runtime, result)


def test_a_runner_that_breaks_leaves_an_unknown_cost_and_no_raw_text(tmp_path):
    runtime = plan_runtime(tmp_path)

    def broken(request):
        raise OSError(RAW)

    result = start(runtime, Runner({1: broken}))
    assert result["stop"] == "PRICE_UNKNOWN" and result["rows"][0]["state"] == "blocked", result
    assert raw_free(runtime, result)


# 15, 16: the confirmation no longer matches; a task changed before its turn


def test_a_changed_plan_after_the_confirmation_is_stale_and_writes_nothing(tmp_path):
    runtime = plan_runtime(tmp_path)
    view = ready_run_view.preview(runtime, "PLAN")
    from agent_dev.domain.status import TaskStatus
    from agent_dev.domain.transitions import TransitionContext

    with runtime.safety.lease("task:C") as lease:
        runtime.store.transition("C", TaskStatus.CANCELLED, TransitionContext(expected_version=runtime.store.task("C").version), lease)
    with pytest.raises(DomainError) as caught:
        ready_run_loop.run(runtime, "PLAN", view["digest"], view["run_limit"]["amount"], actor="t", request_id="R1",
                           runner=Runner(), memory=lambda: OK)  # fmt: skip
    assert caught.value.code == ErrorCode.STALE_VERSION and kinds(runtime) == []


def test_a_task_cancelled_before_its_turn_is_skipped(tmp_path):
    runtime = plan_runtime(tmp_path)
    from agent_dev.domain.status import TaskStatus
    from agent_dev.domain.transitions import TransitionContext

    def cancel(request):
        with runtime.safety.lease("task:C") as lease:
            runtime.store.transition("C", TaskStatus.CANCELLED, TransitionContext(expected_version=runtime.store.task("C").version), lease)

    result = start(runtime, Runner({1: cancel}))
    assert [(row["state"], row["code"]) for row in result["rows"]][2] == ("skipped", "STATE_CHANGED")
    assert result["stop"] == "DONE"


# 18: the outbox gets one line per run event, no task events, no amounts or actor


def test_the_outbox_keeps_run_events_only_without_amounts(tmp_path):
    runtime = plan_runtime(tmp_path, tasks=("A",))
    start(runtime)
    rows = [json.loads(row["payload_json"]) for row in runtime.store.db.rows("SELECT payload_json FROM notification_outbox")]
    mine = [row for row in rows if row["kind"].startswith("ReadyRun")]
    assert [row["kind"] for row in mine] == ["ReadyRunStarted", "ReadyRunFinished"]
    assert all(row["project_id"] == "P" for row in mine)
    assert not any(key in row["payload"] for row in mine for key in ("spend", "actor", "drift"))


# 19: the CLI's three actions


def args(**values):
    base = {"action": "run-ready", "plan_id": "PLAN", "digest": None, "limit": None, "dry_run": False, "actor": "t",
            "request_id": "R1", "now": False}  # fmt: skip
    return SimpleNamespace(**dict(base, **values))


def test_the_cli_previews_needs_a_digest_and_stops(tmp_path):
    runtime = plan_runtime(tmp_path, tasks=("A",))
    shown = ready_runs.dispatch(runtime, args(dry_run=True), runtime.root)
    assert shown["digest"] and shown["targets"][0]["task_id"] == "A" and shown["resume_command"] is None
    with pytest.raises(DomainError, match="--dry-run"):
        ready_runs.dispatch(runtime, args(), runtime.root)
    with pytest.raises(DomainError, match="실행 한도"):
        ready_runs.dispatch(runtime, args(digest="x", limit="lots"), runtime.root)
    assert ready_runs.dispatch(runtime, SimpleNamespace(action="list"), runtime.root) is None


# 21: twelve hours


def test_twelve_hours_after_the_start_no_next_task_starts(tmp_path, monkeypatch):
    monkeypatch.setattr(ready_run_loop, "LOOP_TTL", 10**6)  # the fake clock jumps; the real beat keeps up
    runtime = plan_runtime(tmp_path)
    clock = Clock()
    result = start(runtime, Runner({1: lambda request: setattr(clock, "now", clock.now + 12 * 3600)}), clock=clock)
    assert result["stop"] == "RUN_TIME_LIMIT" and [r["state"] for r in result["rows"]] == ["pr_ready", "not_started", "not_started"]


# 23 (part): a manual run of the same project is refused while the run lives


def test_a_manual_run_of_the_same_project_is_refused_while_the_run_lives(tmp_path):
    runtime = plan_runtime(tmp_path)
    refused = []

    def manual(request):
        for action, extra in (("run", {"task_id": "B"}), ("verify", {"task_id": "C"}), ("quick", {"project": ""})):
            try:
                ready_runs.refuse_manual(runtime, SimpleNamespace(action=action, dry_run=False, **extra))
            except DomainError as exc:
                refused.append((exc.code, str(exc)))

    start(runtime, Runner({1: manual}))
    assert len(refused) == 3 and all(code == ErrorCode.LEASE_CONFLICT for code, _ in refused)
    assert "PLAN" in refused[0][1] and "run-ready-stop PLAN --now" in refused[0][1] and "0/3" in refused[0][1]
    ready_runs.refuse_manual(runtime, SimpleNamespace(action="run", dry_run=False, task_id="B"))  # the run ended: allowed


# 32, 36, 37: the same request again after the process died, and a new request after it


class Died(BaseException):
    pass


def test_the_same_request_carries_on_after_a_crash_and_another_day_does_not(tmp_path):
    runtime = plan_runtime(tmp_path)
    clock = Clock()
    asked = []

    def memory():
        asked.append(1)
        if len(asked) == 2:  # before the second task
            raise Died()
        return OK

    view = ready_run_view.preview(runtime, "PLAN")
    runner = Runner()
    with pytest.raises(Died):
        ready_run_loop.run(runtime, "PLAN", view["digest"], view["run_limit"]["amount"], actor="t", request_id="R1",
                           runner=runner, memory=memory, clock=clock, wait=clock.wait)  # fmt: skip
    assert ready_run_view.preview(runtime, "PLAN")["running"]["state"] == "interrupted"
    tomorrow = Clock(clock.now + 86_400)
    with pytest.raises(DomainError, match="다른 날"):
        ready_run_loop.run(runtime, "PLAN", view["digest"], view["run_limit"]["amount"], actor="t", request_id="R1",
                           runner=runner, memory=lambda: OK, clock=tomorrow, wait=tomorrow.wait)  # fmt: skip
    again = ready_run_loop.run(runtime, "PLAN", view["digest"], view["run_limit"]["amount"], actor="t", request_id="R1",
                               runner=runner, memory=lambda: OK, clock=clock, wait=clock.wait)  # fmt: skip
    assert again["stop"] == "DONE" and [call[0] for call in runner.calls] == ["A", "B", "C"], again
    with pytest.raises(DomainError, match="이미 끝난"):
        ready_run_loop.run(runtime, "PLAN", view["digest"], view["run_limit"]["amount"], actor="t", request_id="R1",
                           runner=runner, memory=lambda: OK, clock=clock, wait=clock.wait)  # fmt: skip


def test_a_new_request_closes_the_interrupted_run(tmp_path):
    runtime = plan_runtime(tmp_path, tasks=("A", "B"))

    def memory():
        raise Died()

    view = ready_run_view.preview(runtime, "PLAN")
    with pytest.raises(Died):
        ready_run_loop.run(runtime, "PLAN", view["digest"], view["run_limit"]["amount"], actor="t", request_id="R1",
                           runner=Runner(), memory=memory)  # fmt: skip
    result = start(runtime, request_id="R2")
    assert result["stop"] == "DONE"
    closed = [item for item in finished(runtime) if item["run_id"] == "R1"]
    assert closed == [{"run_id": "R1", "stop": "INTERRUPTED", "counts": {}, "not_started": [], "closed_by": "R2"}]


# D52: a drift check whose cost was never recorded refuses a start until the person checked it


def test_an_unsettled_drift_check_refuses_until_acknowledged(tmp_path):
    runtime = plan_runtime(tmp_path)
    runtime.store.event("A", "DriftStarted", {"id": "DRIFT-1"})
    view = ready_run_view.preview(runtime, "PLAN")
    assert view["refusal"]["code"] == "PRICE_UNKNOWN" and "A" in view["refusal"]["message"]
    assert view["unsettled_drift"] == [{"task_id": "A", "check_id": "DRIFT-1"}]
    with pytest.raises(DomainError):
        ready_runs.acknowledge(runtime, "DRIFT-0", "t")
    assert ready_runs.acknowledge(runtime, "DRIFT-1", "t")["state"] == "acknowledged"
    assert ready_run_view.preview(runtime, "PLAN")["refusal"] is None
    with pytest.raises(DomainError):
        ready_runs.acknowledge(runtime, "DRIFT-1", "t")  # settled now


# 4: a step approval leaves the task waiting and the run goes on

APPROVAL = {"schema_version": 1, "id": "ask", "name": "Ask",
            "nodes": [{"id": "d1", "kind": "role", "role_id": "developer"}, {"id": "a1", "kind": "approval", "actor": "user"},
                      {"id": "d2", "kind": "role", "role_id": "developer"}, {"id": "verify", "kind": "verification", "gate_ids": ["unit"]}],
            "edges": [{"from": "d1", "to": "a1"}, {"from": "a1", "to": "d2"}, {"from": "d2", "to": "verify"}]}  # fmt: skip


def test_a_step_approval_waits_and_the_next_task_runs(tmp_path):
    runtime = plan_runtime(tmp_path, tasks=("A", "B"), graph=APPROVAL)
    assert ready_run_view.preview(runtime, "PLAN")["targets"][0]["approval_nodes"] == 1
    result = start(runtime)
    assert [(row["state"], row["code"]) for row in result["rows"]] == [("step_approval", "AWAITING_WORKFLOW_APPROVAL")] * 2
    assert result["stop"] == "DONE"


# 5 (라): the cap removed while a task runs stops its next role


def test_removing_the_cap_stops_the_next_role_of_the_task(tmp_path):
    runtime = plan_runtime(tmp_path, graph=GRAPH)
    runner = Runner({1: lambda request: set_cap(runtime, None)})
    result = start(runtime, runner)
    assert len(runner.calls) == 1 and result["stop"] == "DAILY_CAP_REMOVED", result
    assert result["rows"][0]["state"] == "blocked"


# 5 (사): the confirmation holds for its own day only


def test_a_confirmation_from_another_day_is_stale(tmp_path):
    runtime = plan_runtime(tmp_path)
    view = ready_run_view.preview(runtime, "PLAN")
    tomorrow = Clock(Clock().now + 86_400)
    runtime.store.clock = tomorrow
    with pytest.raises(DomainError) as caught:
        ready_run_loop.run(runtime, "PLAN", view["digest"], view["run_limit"]["amount"], actor="t", request_id="R1",
                           runner=Runner(), memory=lambda: OK, clock=tomorrow, wait=tomorrow.wait)  # fmt: skip
    assert caught.value.code == ErrorCode.STALE_VERSION and kinds(runtime) == []


# 6: a task budget stops the run; the loop never approves a pause


def test_a_budget_pause_stops_the_run_without_approving_it(tmp_path):
    runtime = plan_runtime(tmp_path, graph=GRAPH, policy={"estimated_budget": 2.0, "pause_at_budget": True})
    runner = Runner()
    result = start(runtime, runner)
    assert result["stop"] == "BUDGET_PAUSE" and result["rows"][0]["state"] == "blocked", result
    assert len(runner.calls) == 2
    assert runtime.store.db.rows("SELECT 1 FROM events WHERE kind='BudgetPauseApproved'") == []


def test_a_budget_without_pause_stops_the_next_role_once_spent(tmp_path):
    runtime = plan_runtime(tmp_path, graph=GRAPH, policy={"estimated_budget": 1.5})
    runner = Runner()
    result = start(runtime, runner)
    assert result["stop"] == "BUDGET_EXCEEDED" and len(runner.calls) == 2, result


# 13: the loop's own hold lost while a task runs


def test_a_lost_hold_stops_the_loop_and_it_writes_nothing_more(tmp_path):
    runtime = plan_runtime(tmp_path)

    def take(request):
        with runtime.store.db.transaction() as connection:
            connection.execute("UPDATE leases SET holder='other', token=token+1 WHERE resource=?", (ready_run.LEASE,))

    result = start(runtime, Runner({1: take}))
    assert result["stop"] == "LEASE_LOST" and finished(runtime) == [], result
    assert kinds(runtime) == ["ReadyRunStarted", "ReadyRunTaskStarted"]


class Safety:
    """A fake lease keeper whose heartbeat fails ``fails`` times and says when it was called."""

    def __init__(self, fails, calls_to_wait):
        import threading

        self.fails, self.calls, self.done = fails, 0, threading.Event()
        self.calls_to_wait = calls_to_wait

    def acquire(self, resource, holder, ttl):
        return {"resource": resource, "holder": holder, "token": 1}

    def heartbeat(self, lease, ttl):
        self.calls += 1
        if self.calls >= self.calls_to_wait:
            self.done.set()
        if self.calls <= self.fails:
            raise OSError("busy")

    def release(self, lease):
        pass


@pytest.mark.parametrize(("fails", "lost"), [(1, False), (4, True)])
def test_one_failed_beat_is_retried_and_four_lose_the_hold(monkeypatch, fails, lost):
    monkeypatch.setattr(ready_run_loop, "BEAT", 0.001)
    monkeypatch.setattr(ready_run_loop, "RETRIES", (0.001, 0.001, 0.001))
    safety = Safety(fails, calls_to_wait=4 if lost else 2)
    keeper = ready_run_loop.Keeper(safety, SimpleNamespace(), "me")
    keeper.acquire()
    assert safety.done.wait(10)
    if lost:
        keeper._thread.join(10)
    keeper._stop.set()
    keeper._thread.join(10)
    assert keeper.lost is lost


# 16: a design approved again makes the remaining tasks ineligible, not a failure


def test_a_new_design_version_skips_the_remaining_tasks(tmp_path):
    runtime = plan_runtime(tmp_path)
    asked = []

    def memory():  # between the first task and the second
        asked.append(1)
        if len(asked) == 2:
            runtime.store.design("P", "D", "## Scope\nS2\n## Acceptance\nA\n## Constraints\nC")
        return OK

    result = start(runtime, memory=memory)
    assert [row["state"] for row in result["rows"]] == ["pr_ready", "skipped", "skipped"], result
    assert {row["code"] for row in result["rows"][1:]} == {"APPROVAL_INVALID"} and result["stop"] == "DONE"
    assert ready_run_view.preview(runtime, "PLAN")["targets"] == []


# 17: the linear path (no workflow graph) the same way


def test_the_linear_path_runs_the_same_way(tmp_path):
    runtime = plan_runtime(tmp_path, graph=None)
    result = start(runtime)
    assert result["stop"] == "DONE" and [row["state"] for row in result["rows"]] == ["pr_ready"] * 3, result


# Codex PR③ verification: what was missing


REQUIREMENT = {"id": "REQ-001", "title": "t", "description": "d", "acceptance": [{"id": "REQ-001:AC-01", "text": "a"}]}
HIGH = {"category": "criterion_unmet", "severity": "high", "requirement_id": "REQ-001", "title": "기준 미충족", "detail": "d"}


def drifted(monkeypatch, findings=()):
    """A drift reviewer that answers ``findings`` without any AI: the candidate the confirmation lists."""
    import agent_dev.adapters.studio_generation as generation
    from agent_dev.adapters import drift_check

    calls = []

    def reviewer(kind, data, provider, model, workdir, grant):
        calls.append(provider)
        grant["usage_sink"](provider, model or "reviewer-model", {"input_tokens": 5, "output_tokens": 5})
        return {"findings": list(findings)}

    monkeypatch.setattr(drift_check, "requirements", lambda db, task_id: [REQUIREMENT])
    monkeypatch.setattr(drift_check, "reviewer", lambda config_root, developer, trust=None: ("claude_cli", "", {}))
    monkeypatch.setattr(generation, "cli_generate", reviewer)
    return calls


# 20: a drift check that holds the task after verification; the blocked streak starts again


def test_a_drift_check_that_holds_the_task_is_published_ready_needing_a_look(tmp_path, monkeypatch):
    runtime = plan_runtime(tmp_path, tasks=("A", "B"), extra={"drift": {"gate": "block"}})
    calls = drifted(monkeypatch, [HIGH])
    monkeypatch.setattr(ready_run_spend, "drift_candidates", lambda root: [{"provider": "claude_cli", "model": ""}])
    result = start(runtime)
    assert [(row["state"], row.get("drift")) for row in result["rows"]] == [("pr_ready", "blocks")] * 2, result
    assert calls == ["claude_cli", "claude_cli"] and result["stop"] == "DONE"


# P1: a pay-per-use CLI without a price refuses the start whatever basis its snapshot has


def test_an_unpriced_metered_cli_refuses_even_on_an_old_basis(tmp_path, monkeypatch):
    from agent_dev.adapters import approval_prices

    runtime = plan_runtime(tmp_path, policy={"price_book": [], "billing": {"codex_cli": "metered"}},
                           extra={"runners": [{"provider": "codex_cli", "enabled": True, "model": "gpt-unpriced"}]})  # fmt: skip
    monkeypatch.setattr(approval_prices, "cost_basis", lambda resolved: 1)  # an older snapshot
    view = ready_run_view.preview(runtime, "PLAN")
    assert view["refusal"]["code"] == "PRICE_UNKNOWN" and view["price"]["rows"], view["price"]


def test_a_price_check_that_could_not_run_refuses(tmp_path, monkeypatch):
    from agent_dev.adapters import approval_prices

    runtime = plan_runtime(tmp_path)

    def broken(*args, **kwargs):
        raise OSError("price list")

    monkeypatch.setattr(approval_prices, "unpriced_metered", broken)
    view = ready_run_view.preview(runtime, "PLAN")
    assert view["refusal"]["code"] == "PRICE_UNKNOWN" and view["price"]["problem"] == approval_prices.NOT_CHECKED


# P2-5: an untrusted workspace or an unreadable secret store refuses before the first event


def test_an_untrusted_workspace_writes_nothing_and_leaves_the_old_run_open(tmp_path, monkeypatch):
    from agent_dev.adapters import workspace_trust

    runtime = plan_runtime(tmp_path, tasks=("A", "B"))

    def memory():
        raise Died()

    view = ready_run_view.preview(runtime, "PLAN")
    with pytest.raises(Died):
        ready_run_loop.run(runtime, "PLAN", view["digest"], view["run_limit"]["amount"], actor="t", request_id="R1",
                           runner=Runner(), memory=memory)  # fmt: skip
    before = kinds(runtime)
    monkeypatch.setattr(workspace_trust, "status", lambda root: {"trusted": False})
    with pytest.raises(DomainError) as caught:
        start(runtime, request_id="R2")
    assert caught.value.code == ErrorCode.APPROVAL_REQUIRED and kinds(runtime) == before


# 14: the cause goes to the log masked; the CLI exits 1


def test_a_failed_run_logs_only_the_masked_cause_and_the_cli_exits_one(tmp_path, monkeypatch, caplog):
    from agent_dev.adapters import command_line

    runtime = plan_runtime(tmp_path, tasks=("A",))

    def broken(*args, **kwargs):
        raise OSError(RAW)

    monkeypatch.setattr("agent_dev.adapters.workflow_runtime.WorkflowRuntime.execute", broken)
    original = ready_run_loop.run
    monkeypatch.setattr(ready_run_loop, "run", lambda *a, **k: original(*a, **dict(k, runner=Runner(), memory=lambda: OK)))
    view = ready_run_view.preview(runtime, "PLAN")
    with caplog.at_level("WARNING"):
        _args, envelope, rejected = command_line.execute(
            ["task", "run-ready", "PLAN", view["digest"], str(view["run_limit"]["amount"]), "--root", str(runtime.root), "--json"])
    assert rejected and envelope["error"]["code"] == "RUN_FAILED", envelope
    logged = caplog.text  # the cause stays in the log, its secrets and the home folder masked
    assert "OSError" in logged and "sk-xxxx" not in logged and str(Path.home()) not in logged
    assert "id_rsa" not in json.dumps(envelope, ensure_ascii=False)


# P2-3: the resume command the confirmation shows carries the run on through the real CLI


def test_the_shown_resume_command_carries_on_through_the_cli(tmp_path, monkeypatch):
    import shlex

    from agent_dev.adapters import command_line

    runtime = plan_runtime(tmp_path)
    asked, runner = [], Runner()

    def memory():
        asked.append(1)
        if len(asked) == 2:
            raise Died()
        return OK

    original = ready_run_loop.run
    monkeypatch.setattr(ready_run_loop, "run", lambda *a, **k: original(*a, **dict(k, runner=runner, memory=memory)))
    view = ready_run_view.preview(runtime, "PLAN")
    with pytest.raises(Died):
        command_line.execute(["task", "run-ready", "PLAN", view["digest"], "50", "--request-id", "R1", "--json",
                              "--actor", "someone else", "--root", str(runtime.root)])  # fmt: skip
    shown = ready_run_view.preview(runtime, "PLAN")["resume_command"]
    assert shown and shown.startswith("devroster task run-ready PLAN ") and "--request-id R1" in shown
    _args, envelope, rejected = command_line.execute([*shlex.split(shown)[1:], "--root", str(runtime.root), "--json"])
    assert not rejected and envelope["result"]["stop"] == "DONE", envelope
    assert [call[0] for call in runner.calls] == ["A", "B", "C"]


# Codex PR③ 2nd, 3rd: a drift check still running when the same request carries on is waited for,
# also when someone starts another one right after the first ended


def settled(runtime, task_id, check_id):
    """Wait (on a condition, never a fixed time) until ``check_id`` ended and its usage is stored."""
    from agent_dev.adapters import drift_check

    tick = threading.Event()
    for _ in range(600):
        usage = runtime.store.db.rows(
            "SELECT 1 FROM events WHERE kind='RunnerUsage' AND json_extract(payload_json,'$.attempt_id')=?", (check_id,))
        if usage and not drift_check.status(runtime.store.db, task_id)["running"]:
            return
        tick.wait(0.05)
    raise AssertionError(f"drift check {check_id} never ended")


@pytest.mark.parametrize("checks", [1, 2], ids=["one-check", "another-right-after"])
def test_a_drift_check_still_running_is_waited_for_before_the_task_is_classified(tmp_path, monkeypatch, checks):
    from agent_dev.adapters import drift_check

    runtime = plan_runtime(tmp_path, tasks=("A", "B"), extra={"drift": {"gate": "advise"}})
    drifted(monkeypatch)
    monkeypatch.setattr(ready_run_spend, "drift_candidates", lambda root: [{"provider": "claude_cli", "model": ""}])
    original, died = drift_check.after_verification, []

    def dying(*args, **kwargs):  # the process stops after A's verification, before its drift check
        if not died:
            died.append(1)
            raise Died()
        return original(*args, **kwargs)

    monkeypatch.setattr(drift_check, "after_verification", dying)
    view = ready_run_view.preview(runtime, "PLAN")
    with pytest.raises(Died):
        ready_run_loop.run(runtime, "PLAN", view["digest"], view["run_limit"]["amount"], actor="t", request_id="R1",
                           runner=Runner(), memory=lambda: OK)  # fmt: skip
    started = []

    def by_hand():  # someone's drift check of A; it holds its lease until released
        entered, release = threading.Event(), threading.Event()

        def slow(kind, data, provider, model, workdir, grant):
            entered.set()
            assert release.wait(30)
            grant["usage_sink"](provider, "reviewer-model", {"input_tokens": 5, "output_tokens": 5})
            return {"findings": []}

        drift_check.start(runtime.root, runtime.store.db, "A", generator=slow)
        assert entered.wait(30)  # the reviewer is called: its lease is held
        check_id = runtime.store.db.rows(
            "SELECT json_extract(payload_json,'$.id') AS id FROM events WHERE aggregate_id='A' AND kind='DriftStarted' "
            "ORDER BY version DESC LIMIT 1")[0]["id"]  # fmt: skip
        started.append((check_id, release))

    by_hand()
    if checks == 2:  # another check starts right after the lease wait saw the first one end
        plain, again = ready_run_loop.before_task, []

        def then_another(*args, **kwargs):
            outcome = plain(*args, **kwargs)
            if not again:
                again.append(1)
                by_hand()
            return outcome

        monkeypatch.setattr(ready_run_loop, "before_task", then_another)
    waited = []

    def wait(seconds):  # the run waits: let the running check end
        waited.append(seconds)
        if started:
            check_id, release = started.pop(0)
            release.set()
            settled(runtime, "A", check_id)
        return False

    clock = Clock()
    result = ready_run_loop.run(runtime, "PLAN", view["digest"], view["run_limit"]["amount"], actor="t", request_id="R1",
                                runner=Runner(), memory=lambda: OK, clock=clock, wait=wait)  # fmt: skip
    assert len(waited) >= checks, "the run never waited for the running drift check"
    assert result["stop"] == "DONE" and [row["state"] for row in result["rows"]] == ["pr_ready", "pr_ready"], result
    assert drift_check.status(runtime.store.db, "A")["gate"]["state"] == "clear" and not started


# Codex PR③ 4th: the lease wait (⑨) and the wait for a drift check still running share one LEASE_WAIT


def test_the_lease_wait_and_the_running_drift_wait_share_one_limit(monkeypatch):
    clock, budgets = Clock(1000.0), []

    def before(*args):  # memory waits 110 s (its own limit), then ⑨ 480 s, later all it may
        lease_wait, spent = args[-2], args[-1]
        budgets.append(lease_wait[1])
        if len(budgets) == 1:
            clock.now += 110.0
        took = min(480.0, lease_wait[1]) if len(budgets) == 1 else lease_wait[1]
        clock.now += took
        spent.append(took)
        return "", "", {"memory": "ok"}

    monkeypatch.setattr(ready_run_loop, "before_task", before)
    monkeypatch.setattr(ready_run_loop, "still_eligible", lambda *a: {"kind": "outcome", "running": True})
    stop, busy, notes, verdict = ready_run_loop._judged(None, None, None, "PLAN", "RUN", "", {"task_id": "A"}, set(),
                                                         lambda: OK, clock.wait, clock)  # fmt: skip
    assert (stop, busy, verdict["kind"]) == ("", "busy", "skip") and notes == {"memory": "ok"}
    assert budgets == [600.0, 105.0] and clock.now - 1000.0 == 110.0 + ready_run_loop.LEASE_WAIT[1]


# 34-7: during the run another project's drift check leaves a result without its usage


def test_an_unsettled_drift_check_elsewhere_stops_the_next_send(tmp_path):
    runtime = plan_runtime(tmp_path, graph=GRAPH)
    profile = json.loads(runtime.store.db.rows(
        "SELECT content_json FROM project_profile_versions WHERE project_id='P' ORDER BY version DESC LIMIT 1")[0]["content_json"])
    runtime.store.register_project("Q", "Other", profile)
    runtime.store.design("Q", "QD", "## Scope\nS\n## Acceptance\nA\n## Constraints\nC")
    runtime.store.approve("design", "QD", 1, "user")
    runtime.store.create_plan("Q", "QPLAN", "QD", 1, [{"id": "X", "title": "Other"}])

    def elsewhere(request):  # a manual drift check of X died after its result, before its usage
        runtime.store.event("X", "DriftStarted", {"id": "DRIFT-X"})
        runtime.store.event("X", "DriftChecked", {"id": "DRIFT-X"})

    runner = Runner({1: elsewhere})
    result = start(runtime, runner)
    assert result["stop"] == "PRICE_UNKNOWN" and len(runner.calls) == 1, result
