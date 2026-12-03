"""A verification that committed its result but died before its command finished (T-54 stage 2,
plan §3.2-5, B1c, D10/D23): retrying returns the stored result instead of refusing, without
running the gates again — only while that result is still the task's latest word and the
verified source is unchanged."""

import json

import pytest
from crash_harness import Child, no_way_out, restarted, state  # noqa: F401 - no_way_out is an autouse fixture
from process_helpers import outside_repos
from test_budget_pause import runtime_with
from test_crash_recovery import counting_gate, runs
from test_interrupted_changes import PHASES, POLICY

from agent_dev.domain.errors import DomainError


def verified_then_killed(tmp_path, monkeypatch):
    from crash_harness import Runner

    (tmp_path / "crash").mkdir()
    log, gate = counting_gate(tmp_path)
    runtime = runtime_with(tmp_path, POLICY, None, PHASES, gate)
    assert runtime.execute("T", "run-1", runner=Runner(tmp_path / "crash"))["state"] == "verifying"
    with Child(tmp_path, {"root": str(runtime.root), "entry": "verify", "request": "verify-1", "point": "verify_returned",
                          "action": "exit"}) as child:  # fmt: skip
        child.crashed("verify_returned")
    return runtime, log


def drift_calls(monkeypatch):
    from agent_dev.adapters import drift_check

    calls = []
    monkeypatch.setattr(drift_check, "after_verification",
                        lambda root, db, task_id, generator=None: calls.append(task_id) or {"state": "off"})  # fmt: skip
    return calls


def test_the_retry_returns_the_stored_result_without_running_the_gates(tmp_path, monkeypatch):
    runtime, log = verified_then_killed(tmp_path, monkeypatch)
    assert runtime.store.task("T").state.value == "pr_ready" and ("verify-1", "running") in state(runtime)["commands"]
    stored = runtime.store.db.rows("SELECT id FROM verification_runs WHERE task_id='T'")[0]["id"]
    drift = drift_calls(monkeypatch)
    later = restarted(runtime.root)
    same = later.execute("T", "verify-1", verify=True)
    assert same["passed"] and same["run_id"] == stored and same["reused"] is True and same["state"] == "pr_ready"
    assert [g["gate"] for g in same["gates"]] == ["unit"] and runs(log) == 1  # the gate did not run again
    assert ("verify-1", "completed") in state(later)["commands"] and drift == ["T"]  # the step after it goes on
    fresh = later.execute("T", "verify-2", verify=True)
    assert fresh["run_id"] == stored and fresh["reused"] is True and runs(log) == 1
    assert len(later.store.db.rows("SELECT 1 FROM verification_runs")) == 1


def test_a_changed_source_is_never_reused(tmp_path, monkeypatch):
    from pathlib import Path

    runtime, log = verified_then_killed(tmp_path, monkeypatch)
    worktree = Path(runtime.store.snapshot("T")["resolved"]["repositories"]["source"]["worktree"])
    (worktree / "source.txt").write_text("changed after verification", encoding="utf-8")
    with pytest.raises(DomainError, match="Task phases have not completed"):
        restarted(runtime.root).execute("T", "verify-2", verify=True)
    assert runs(log) == 1


def test_a_later_state_change_ends_the_reuse(tmp_path, monkeypatch):
    """The stored result answers only while the verification made the task's latest state change."""
    from agent_dev.adapters.verification import VerificationAdapter
    from agent_dev.domain.status import TaskStatus
    from agent_dev.domain.transitions import TransitionContext

    runtime, _log = verified_then_killed(tmp_path, monkeypatch)
    later = restarted(runtime.root)
    lease = later.safety.acquire("task:T", "reviewer")
    task = later.store.task("T")
    later.store.transition("T", TaskStatus.USER_REVIEW, TransitionContext(pr_created=True, ci_passed=True,
                                                                          expected_version=task.version), lease)  # fmt: skip
    with pytest.raises(DomainError, match="Task phases have not completed"):
        VerificationAdapter(later.store, later.artifacts, later.root).verify("T", lease)


def test_a_stored_failure_is_returned_as_a_failure(tmp_path):
    """A blocked task whose latest verification failed: the retry says failed again, gates not rerun."""
    import sys

    from crash_harness import Runner

    (tmp_path / "crash").mkdir()
    log = outside_repos(tmp_path) / "gate-runs.log"
    gate = [sys.executable, "-c", f"import pathlib,sys; pathlib.Path({str(log)!r}).open('a').write('run\\n'); sys.exit(1)"]
    runtime = runtime_with(tmp_path, POLICY, None, PHASES, gate)
    assert runtime.execute("T", "run-1", runner=Runner(tmp_path / "crash"))["state"] == "verifying"
    first = runtime.execute("T", "verify-1", verify=True)
    assert not first["passed"] and runtime.store.task("T").state.value == "blocked" and runs(log) == 1
    again = runtime.execute("T", "verify-2", verify=True)
    assert again["run_id"] == first["run_id"] and again["passed"] is False and again["reused"] is True and runs(log) == 1
    assert json.dumps(again)  # same shape as a fresh result
