"""Ready runs against each other and against manual runs (T-172 plan 6.3).

Threads meet at a ``threading.Barrier`` or an ``Event``; nothing waits a fixed time. The other
side is a second ``WorkflowRuntime`` on the same app folder, the way a second process sees it.
"""

import json
import threading

import pytest
from test_budget_pause import GRAPH
from test_ready_runs import OK, Runner, finished, kinds, plan_runtime, start

from agent_dev.adapters import command_line, ready_run_loop, ready_run_view, ready_runs
from agent_dev.adapters.workflow_runtime import WorkflowRuntime
from agent_dev.domain import ready_run
from agent_dev.domain.errors import DomainError, ErrorCode

WAIT = 30  # seconds an Event may take before the test fails; never slept


def confirmed(runtime):
    view = ready_run_view.preview(runtime, "PLAN")
    return view["digest"], view["run_limit"]["amount"]


def cli(root, *arguments):
    _args, envelope, rejected = command_line.execute([*arguments, "--root", str(root), "--json"])
    return rejected, envelope


# 22: two loops started together: one starts, the other is told a run is under way


def test_two_loops_started_together_only_one_starts(tmp_path):
    runtime = plan_runtime(tmp_path, tasks=("A",))
    other = WorkflowRuntime(runtime.root)
    digest, limit = confirmed(runtime)
    together, refused = threading.Barrier(2), threading.Event()
    results = {}

    def hold(request):
        assert refused.wait(WAIT)

    def go(side, request_id):
        together.wait(WAIT)
        try:
            results[request_id] = ready_run_loop.run(side, "PLAN", digest, limit, actor="t", request_id=request_id,
                                                     runner=Runner({1: hold}), memory=lambda: OK)  # fmt: skip
        except DomainError as exc:
            results[request_id] = exc
            refused.set()

    threads = [threading.Thread(target=go, args=pair) for pair in ((runtime, "R1"), (other, "R2"))]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(WAIT * 2)
    errors = [value for value in results.values() if isinstance(value, DomainError)]
    runs = [value for value in results.values() if isinstance(value, dict)]
    assert len(errors) == 1 and len(runs) == 1, results
    assert errors[0].code == ErrorCode.LEASE_CONFLICT and str(errors[0]) == ready_run_loop.RUN_ACTIVE
    assert runs[0]["stop"] == "DONE" and kinds(runtime).count(ready_run.STARTED) == 1


# 23, 24: manual runs of the loop's project are refused through the CLI; another project's are not


def test_manual_cli_runs_of_the_same_project_are_refused_and_others_are_not(tmp_path):
    runtime = plan_runtime(tmp_path)
    root = runtime.root
    profile = json.loads(runtime.store.db.rows(
        "SELECT content_json FROM project_profile_versions WHERE project_id='P' ORDER BY version DESC LIMIT 1")[0]["content_json"])
    runtime.store.register_project("Q", "Other", profile)
    runtime.store.design("Q", "QD", "## Scope\nS\n## Acceptance\nA\n## Constraints\nC")
    runtime.store.approve("design", "QD", 1, "user")
    runtime.store.create_plan("Q", "QPLAN", "QD", 1, [{"id": "X", "title": "Other"}])
    answers = {}

    def manual(request):
        for action in ("run", "resume", "verify"):
            answers[action] = cli(root, "task", action, "B")
        tasks = runtime.store.db.rows("SELECT COUNT(*) AS n FROM tasks")[0]["n"]
        answers["quick"] = cli(root, "task", "quick", "m", "Fix", "source", "--project", "P")
        answers["quick_tasks"] = runtime.store.db.rows("SELECT COUNT(*) AS n FROM tasks")[0]["n"] - tasks
        answers["other"] = cli(root, "task", "run", "X")
        answers["explain"] = cli(root, "task", "explain", "B")

    start(runtime, Runner({1: manual}))
    for action in ("run", "resume", "verify", "quick"):
        rejected, envelope = answers[action]
        assert rejected and envelope["error"]["code"] == ErrorCode.LEASE_CONFLICT.value, (action, envelope)
        message = envelope["error"]["message"]
        assert "PLAN" in message and "0/3" in message and "run-ready-stop PLAN" in message
    assert answers["quick_tasks"] == 0
    rejected, envelope = answers["other"]
    assert ready_runs.BUSY.split("{")[0] not in str(envelope)  # another project: not the loop's refusal
    rejected, envelope = answers["explain"]
    assert not rejected, envelope


def test_quick_without_a_project_in_a_one_project_workspace_is_refused(tmp_path):
    runtime = plan_runtime(tmp_path, tasks=("A",))
    answers = {}

    def manual(request):
        answers["quick"] = cli(runtime.root, "task", "quick", "m", "Fix", "source")

    start(runtime, Runner({1: manual}))
    rejected, envelope = answers["quick"]
    assert rejected and envelope["error"]["code"] == ErrorCode.LEASE_CONFLICT.value, envelope


# 25: who comes first wins


def test_a_live_manual_run_refuses_the_loop(tmp_path):
    runtime = plan_runtime(tmp_path)
    digest, limit = confirmed(runtime)
    runtime.safety.acquire("task:B", "someone", ttl=600)
    with pytest.raises(DomainError) as caught:
        ready_run_loop.run(runtime, "PLAN", digest, limit, actor="t", request_id="R1", runner=Runner(), memory=lambda: OK)
    assert caught.value.code == ErrorCode.POLICY_VIOLATION and str(caught.value) == ready_run_spend_message("LIVE_RUNS")
    assert kinds(runtime) == []


def test_a_live_cli_command_row_refuses_the_loop(tmp_path):
    runtime = plan_runtime(tmp_path)
    digest, limit = confirmed(runtime)
    with runtime.store.db.transaction() as connection:
        connection.execute(
            "INSERT INTO commands(key,request_digest,state,created_at,result_json) VALUES(?,?,?,?,?)",
            ("task:run:other", "x", "running", runtime.store.clock(), "{}"),
        )
    runtime.safety.acquire("command:task:run:other", "cli", ttl=600)
    with pytest.raises(DomainError) as caught:
        ready_run_loop.run(runtime, "PLAN", digest, limit, actor="t", request_id="R1", runner=Runner(), memory=lambda: OK)
    assert str(caught.value) == ready_run_spend_message("LIVE_RUNS") and kinds(runtime) == []


def ready_run_spend_message(code):
    from agent_dev.adapters.ready_run_spend import REFUSALS

    return REFUSALS[code]


# 26: a loop whose own hold ran out but whose task still runs keeps the next loop out


def test_an_expired_loop_with_a_live_task_lease_still_refuses_a_new_loop(tmp_path):
    runtime = plan_runtime(tmp_path, tasks=("A", "B"))
    digest, limit = confirmed(runtime)
    answers = {}

    def expire_and_try(request):
        with runtime.store.db.transaction() as connection:
            connection.execute("UPDATE leases SET expires_at=0 WHERE resource=?", (ready_run.LEASE,))
        other = WorkflowRuntime(runtime.root)
        try:
            ready_run_loop.run(other, "PLAN", digest, limit, actor="t", request_id="R2", runner=Runner(), memory=lambda: OK)
        except DomainError as exc:
            answers["second"] = exc

    result = ready_run_loop.run(runtime, "PLAN", digest, limit, actor="t", request_id="R1",
                                runner=Runner({1: expire_and_try}), memory=lambda: OK)  # fmt: skip
    assert "second" in answers and answers["second"].code in {ErrorCode.POLICY_VIOLATION, ErrorCode.STALE_VERSION}
    assert not [e for e in ready_run_view.plan_events(runtime.store.db, "PLAN") if e["payload"].get("run_id") == "R2"]
    assert result["stop"] == "LEASE_LOST"


# 27: a stop and the end of the run meet: exactly one of them counts


def test_a_stop_after_the_end_is_refused_and_one_before_it_counts(tmp_path):
    runtime = plan_runtime(tmp_path, tasks=("A",))
    start(runtime)
    with pytest.raises(DomainError, match=ready_runs.NO_RUN):
        ready_runs.stop(runtime, "PLAN", now=False, actor="t")
    assert [e["kind"] for e in ready_run_view.plan_events(runtime.store.db, "PLAN")].count(ready_run.STOP_REQUESTED) == 0


def test_a_stop_from_another_process_reaches_the_loop(tmp_path):
    runtime = plan_runtime(tmp_path, graph=GRAPH)
    other = WorkflowRuntime(runtime.root)
    runner = Runner({1: lambda request: cli(other.root, "task", "run-ready-stop", "PLAN", "--now")})
    result = start(runtime, runner)
    assert result["stop"] == "USER_STOP_NOW" and len(runner.calls) == 1, result
    assert len(finished(runtime)) == 1


# 28: publishing while the loop runs the same repository is refused at once; the loop goes on


def test_publishing_during_the_run_meets_the_repository_lease(tmp_path):
    runtime = plan_runtime(tmp_path, tasks=("A", "B"))
    (runtime.root / "config/runtime.json").write_text(
        json.dumps({"orchestrator_v2": {"execute": True, "publish": True}}), encoding="utf-8")
    answers = {}

    def publish(request):  # B runs and holds the repository; A is ready to publish
        answers["publish"] = cli(runtime.root, "task", "publish", "A", "source")

    result = start(runtime, Runner({2: publish}))
    rejected, envelope = answers["publish"]
    assert rejected and envelope["error"]["code"] == ErrorCode.LEASE_CONFLICT.value, envelope
    assert "run-ready-stop" not in envelope["error"]["message"]  # the repository's refusal, not the loop's
    assert result["stop"] == "DONE" and [row["state"] for row in result["rows"]] == ["pr_ready", "pr_ready"]
    for action in ("complete", "cancel", "checkpoint", "explain"):
        assert action not in ready_runs.MANUAL


# 25 (Codex P2-2): between the loop's lease and its ReadyRunStarted a manual run is refused too


def test_a_manual_run_while_the_loop_is_starting_is_refused(tmp_path, monkeypatch):
    runtime = plan_runtime(tmp_path, tasks=("A",))
    original, answers = ready_run_loop._begin, {}

    def begin(*args, **kwargs):  # the lease is held, nothing is written yet
        answers["manual"] = cli(runtime.root, "task", "run", "A")
        return original(*args, **kwargs)

    monkeypatch.setattr(ready_run_loop, "_begin", begin)
    result = start(runtime)
    rejected, envelope = answers["manual"]
    assert rejected and envelope["error"]["code"] == ErrorCode.LEASE_CONFLICT.value
    assert envelope["error"]["message"] == ready_runs.STARTING and result["stop"] == "DONE"
