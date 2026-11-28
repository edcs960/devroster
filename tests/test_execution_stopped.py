"""A task whose process stopped mid-step says so (T-54 stage 2, plan §3.2-3): once the task lease
is gone, explain and the execution view show EXECUTION_STOPPED with a resume action instead of
"Execution is already running."."""

import time

from test_budget_pause import runtime_with
from test_interrupted_changes import PHASES, POLICY

from agent_dev.adapters import execution_view
from agent_dev.adapters.task_queries import TaskQueries
from agent_dev.domain.status import TaskStatus
from agent_dev.domain.transitions import TransitionContext


def stopped_task(tmp_path):
    """T is running, its lease held by a process that then stopped (the lease is left to expire)."""
    runtime = runtime_with(tmp_path, POLICY, None, PHASES)
    lease = runtime.safety.acquire("task:T", "stopped-process", ttl=300)
    version = runtime.store.task("T").version
    runtime.store.transition("T", TaskStatus.RUNNING, TransitionContext(expected_version=version, preflight_passed=True,
                                                                         lease_acquired=True), lease)  # fmt: skip
    expires = runtime.store.db.rows("SELECT expires_at FROM leases WHERE resource='task:T'")[0]["expires_at"]
    return runtime, lease, expires


def codes(explained):
    return [r["code"] for r in explained["reasons"]]


def test_a_live_lease_still_reads_as_running(tmp_path):
    runtime, _lease, expires = stopped_task(tmp_path)
    explained = TaskQueries(runtime.root).explain("T", now=expires - 10)
    assert "EXECUTION_STOPPED" not in codes(explained)


def test_after_the_lease_the_task_says_it_stopped_and_how_to_go_on(tmp_path):
    runtime, _lease, expires = stopped_task(tmp_path)
    explained = TaskQueries(runtime.root).explain("T", now=expires + 1)
    assert "EXECUTION_STOPPED" in codes(explained)
    assert any("task resume T" in action for action in explained["next_actions"])
    assert "Execution is already running." not in explained["next_actions"]
    runtime.safety.release(_lease)  # a released lease (expires_at 0) with the task still running: stopped
    assert "EXECUTION_STOPPED" in codes(TaskQueries(runtime.root).explain("T"))


def test_the_execution_view_uses_one_clock_for_the_lease_and_the_reasons(tmp_path):
    runtime, _lease, expires = stopped_task(tmp_path)
    view = execution_view.view(runtime.root, "T", now=expires + 1)
    assert view["wait"]["lease_expires_at"] is None
    assert any(row.get("code") == "EXECUTION_STOPPED" and "task resume T" in row["action"] for row in view["next_actions"]), view["next_actions"]
    later = execution_view.view(runtime.root, "T", now=expires - 10)
    assert later["wait"]["lease_expires_at"] == expires
    assert not any(row.get("code") == "EXECUTION_STOPPED" for row in later["next_actions"])


def test_the_screen_has_words_for_it():
    from agent_dev.adapters.execution_view import NEXT_ACTIONS
    from agent_dev.ui.presentation import REASONS

    assert "EXECUTION_STOPPED" in REASONS and "멈췄" in REASONS["EXECUTION_STOPPED"][0]
    assert "EXECUTION_STOPPED" in NEXT_ACTIONS


def test_resuming_clears_it(tmp_path):
    from crash_harness import Runner, restarted

    runtime, _lease, _expires = stopped_task(tmp_path)
    (tmp_path / "crash").mkdir()
    later = restarted(runtime.root)
    assert later.execute("T", "run-2", runner=Runner(tmp_path / "crash"))["state"] == "verifying"
    assert "EXECUTION_STOPPED" not in codes(TaskQueries(runtime.root).explain("T", now=time.time() + 1000))
