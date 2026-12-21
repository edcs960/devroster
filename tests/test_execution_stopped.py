"""A task whose process stopped mid-step says so (T-54 stage 2, plan §3.2-3): once the task lease
is gone, explain and the execution view show EXECUTION_STOPPED with a resume action instead of
the "running" next action."""

import json
import time

import pytest
from test_budget_pause import runtime_with
from test_interrupted_changes import PHASES, POLICY

from agent_dev.adapters import execution_view
from agent_dev.adapters.task_queries import TaskQueries
from agent_dev.domain import task_reasons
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
    assert task_reasons.IDLE_RUNNING not in explained["next_actions"]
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
    from agent_dev.domain.task_reasons import REASONS as NEXT_ACTIONS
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


def test_explain_names_the_pending_dependency_in_korean(tmp_path):
    runtime, _lease, expires = stopped_task(tmp_path)
    with runtime.store.db.connect() as connection:  # a copy of T (still open) that T waits for
        columns = [row[1] for row in connection.execute("PRAGMA table_info(tasks)")]
        picked = ", ".join("'T0'" if name == "id" else name for name in columns)
        connection.execute(f"INSERT INTO tasks({', '.join(columns)}) SELECT {picked} FROM tasks WHERE id='T'")
        connection.execute("INSERT INTO task_dependencies(task_id, depends_on_task_id) VALUES('T','T0')")
    explained = TaskQueries(runtime.root).explain("T", now=expires - 10)
    (row,) = [r for r in explained["reasons"] if r["code"] == "DEPENDENCY_PENDING"]
    assert row == {"code": "DEPENDENCY_PENDING", "message": "선행 작업이 끝나지 않았습니다(T0).", "action": "선행 작업을 먼저 완료하세요."}
    shown = execution_view.view(runtime.root, "T", now=expires - 10)["next_actions"]
    assert row in shown


@pytest.mark.parametrize(
    ("code", "said", "wording"),
    [
        ("VERIFICATION_FAILED", "WORKFLOW_VERIFICATION_FAILED", "VERIFICATION_FAILED"),
        ("VERIFICATION_FAILED", "RED_CHECK_PASSED", "VERIFICATION_FAILED"),
        ("POLICY_VIOLATION", "OPERATOR_ACTION_REQUIRED", "OPERATOR_ACTION_REQUIRED"),
        ("EXTERNAL_TRANSIENT", "EXECUTION_INTERRUPTED", "EXECUTION_INTERRUPTED"),
        ("POLICY_VIOLATION", "SOMETHING_NEW", "TASK_BLOCKED"),
    ],
)
def test_a_blocked_step_internal_reason_is_worded_in_korean(tmp_path, code, said, wording):
    # A step that blocked with an internal code (WorkflowDag.block) never shows the code itself.
    runtime, lease, _expires = stopped_task(tmp_path)
    runtime.store.event("T", "ExecutionBlocked", {"code": code, "reason": said})
    version = runtime.store.task("T").version
    runtime.store.transition("T", TaskStatus.BLOCKED, TransitionContext(expected_version=version), lease)
    message, action = task_reasons.text(wording, "T")
    explained = TaskQueries(runtime.root).explain("T")
    (row,) = [r for r in explained["reasons"] if r["code"] == code]
    assert row == {"code": code, "message": message, "action": action}
    assert said not in json.dumps(explained["reasons"]) and said not in json.dumps(explained["next_actions"])
    assert row in execution_view.view(runtime.root, "T")["next_actions"]


def test_a_blocked_step_sentence_passes_as_is(tmp_path):
    runtime, lease, _expires = stopped_task(tmp_path)
    runtime.store.event("T", "ExecutionBlocked", {"code": "POLICY_VIOLATION", "reason": "수정 허용 경로 밖 파일을 바꿨습니다."})
    version = runtime.store.task("T").version
    runtime.store.transition("T", TaskStatus.BLOCKED, TransitionContext(expected_version=version), lease)
    (row,) = [r for r in TaskQueries(runtime.root).explain("T")["reasons"] if r["code"] == "POLICY_VIOLATION"]
    assert row["message"] == "수정 허용 경로 밖 파일을 바꿨습니다." and row["action"] == task_reasons.POLICY_ACTION.format(task="T")


def test_every_explain_reason_and_action_is_korean(tmp_path):
    from audit_scan import is_english

    runtime, _lease, expires = stopped_task(tmp_path)
    for now in (expires - 10, expires + 1):
        explained = TaskQueries(runtime.root).explain("T", now=now)
        texts = [r["message"] for r in explained["reasons"]] + [r["action"] for r in explained["reasons"]]
        assert texts and not any(is_english(text) for text in texts + explained["next_actions"]), texts
