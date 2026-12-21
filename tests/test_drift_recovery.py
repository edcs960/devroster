"""A drift check whose process stopped (T-54 stage 2, plan §3.2-1, B3): only the latest started
check counts; it runs while its own lease lives (or briefly before it could take it), otherwise
it stopped and can be started again. A replaced check never calls the AI late and never writes a
result over the current one."""

import json
import threading
from pathlib import Path
from typing import Any, cast

import pytest
from crash_harness import Child, expire, no_way_out  # noqa: F401 - no_way_out is an autouse fixture

from agent_dev.adapters import drift_check
from agent_dev.domain.errors import DomainError

HIGH = {"findings": [{"category": "logic_shortcut", "severity": "high", "requirement_id": "REQ-001", "title": "고정값"}]}


def drift_task(tmp_path, monkeypatch):
    """A handed-off task (requirements, a diff, a passed verification) with the drift gate on block."""
    from test_project_journey import prepared
    from test_project_journey import workspace as journey_workspace

    from agent_dev.adapters.workflow_runtime import WorkflowRuntime

    root, repo, _source, _target = cast(Any, journey_workspace).__wrapped__(tmp_path)
    profile = json.loads(repo.db.rows("SELECT content_json FROM project_profile_versions")[0]["content_json"])
    profile["phases"] = [{"id": "developer", "capabilities": ["code.write"]}]
    profile["drift"] = {"gate": "block"}
    repo.revise_profile("P1", profile, 0)
    first, _imported = prepared((root, repo, _source, _target))
    task = first["selection"]["tasks"][0]["id"]
    runtime = WorkflowRuntime(root)
    runtime.store.create_snapshot(task, runtime.resolve_snapshot(task))
    binding = next(iter(runtime.store.snapshot(task)["resolved"]["repositories"].values()))
    (Path(binding["worktree"]) / "tests/test_acceptance.py").write_text("def test_acceptance():\n    assert True\n", encoding="utf-8")
    monkeypatch.setattr(drift_check, "reviewer", lambda config_root, developer, trust=None: ("claude_cli", "m", {}))
    # The diff above changed the verified code; these tests are about running/stopped, not
    # staleness (tested in test_drift): treat the current code as the verified one.
    monkeypatch.setattr(drift_check, "_verified", lambda db, task_id: drift_check.evidence(drift_check._resolved(db, task_id)))
    (tmp_path / "crash").mkdir(exist_ok=True)
    return root, runtime.store, task


def fake(answer=None, calls=None, wait=None):
    def generator(kind, data, provider, model, folder, grant):
        if calls is not None:
            calls.append(kind)
        grant["usage_sink"](provider, model or "m", {"input_tokens": 1, "output_tokens": 1})
        if wait is not None:
            assert wait.wait(30)
        return answer or {"findings": []}

    return generator


def events(store, task, kind):
    return [json.loads(r["payload_json"]) for r in store.db.rows(
        "SELECT payload_json FROM events WHERE aggregate_id=? AND kind=? ORDER BY version", (task, kind))]  # fmt: skip


def child(tmp_path, root, task, point, action="exit", **keys):
    return Child(tmp_path, {"root": str(root), "entry": "drift", "task": task, "point": point, "action": action, **keys})


def test_a_check_killed_holding_its_lease_runs_until_the_lease_ends_then_stops(tmp_path, monkeypatch):
    """B3ⓐ: while its lease lives it is running (publishing blocked as running); once the lease
    ended it stopped — at once, no grace — the gate says to check again, and a new check clears it."""
    root, store, task = drift_task(tmp_path, monkeypatch)
    with child(tmp_path, root, task, "drift_lease_taken") as crashed:
        crashed.crashed("drift_lease_taken")
    state = drift_check.status(store.db, task)
    assert state["running"] and state["gate"]["state"] == "running" and state["gate"]["blocks"]
    with pytest.raises(DomainError, match="이미 진행 중"):
        drift_check.start(root, store.db, task, generator=fake())
    expire(store.db.path, "drift:" + task)
    monkeypatch.setattr(drift_check, "START_GRACE", 10**6)  # the grace is for a check that never had its lease
    state = drift_check.status(store.db, task)
    assert not state["running"] and state["failure"] == drift_check.STOPPED
    assert state["gate"]["state"] == "failed" and state["gate"]["blocks"]
    after = drift_check.start(root, store.db, task, generator=fake(), wait=True)
    assert not after["running"] and after["failure"] == "" and after["gate"]["state"] == "clear"
    drift_check.require_clear(store.db, task)


def test_a_check_killed_before_its_lease_waits_out_the_grace(tmp_path, monkeypatch):
    """B3ⓑ: started but never got its lease: running during the start grace, stopped after it."""
    root, store, task = drift_task(tmp_path, monkeypatch)
    with child(tmp_path, root, task, "drift_before_lease") as crashed:
        crashed.crashed("drift_before_lease")
    monkeypatch.setattr(drift_check, "START_GRACE", 10**6)
    assert drift_check.status(store.db, task)["running"]
    with pytest.raises(DomainError, match="이미 진행 중"):
        drift_check.start(root, store.db, task, generator=fake())
    monkeypatch.setattr(drift_check, "START_GRACE", 0)
    state = drift_check.status(store.db, task)
    assert not state["running"] and state["failure"] == drift_check.STOPPED
    assert drift_check.start(root, store.db, task, generator=fake(), wait=True)["gate"]["state"] == "clear"


def test_two_starts_never_both_run(tmp_path, monkeypatch):
    """B3b: while one check holds its lease (its reviewer still working), another start is refused."""
    root, store, task = drift_task(tmp_path, monkeypatch)
    release = threading.Event()
    drift_check.start(root, store.db, task, generator=fake(wait=release))
    try:
        assert drift_check.status(store.db, task)["running"]
        with pytest.raises(DomainError, match="이미 진행 중"):
            drift_check.start(root, store.db, task, generator=fake())
    finally:
        release.set()
    for _ in range(300):
        if not drift_check.status(store.db, task)["running"]:
            break
        threading.Event().wait(0.05)
    assert len(events(store, task, "DriftChecked")) == 1


def test_a_replaced_check_that_wakes_up_with_its_result_writes_nothing(tmp_path, monkeypatch):
    """B3c: check A stalls in its reviewer; its lease ends; check B finishes with a high finding.
    A wakes and returns: no DriftChecked or DriftFailed for A, its usage stays recorded, the gate
    is still B's (open, blocking)."""
    root, store, task = drift_task(tmp_path, monkeypatch)
    with child(tmp_path, root, task, "drift_generator", action="pause", heartbeat=False) as stalled:
        stalled.reached("drift_generator")
        first = events(store, task, "DriftStarted")[-1]["id"]
        expire(store.db.path, "drift:" + task)  # A had its lease: no grace is involved
        current = drift_check.start(root, store.db, task, generator=fake(HIGH), wait=True)
        assert current["gate"]["state"] == "open"
        stalled.resume("drift_generator")
        stalled.wait(0)
    assert first not in [e["id"] for e in events(store, task, "DriftChecked") + events(store, task, "DriftFailed")]
    assert first in [e["attempt_id"] for e in events(store, task, "RunnerUsage")]  # what it really spent
    state = drift_check.status(store.db, task)
    assert state["latest"]["id"] != first and state["gate"]["state"] == "open" and state["gate"]["blocks"]


def test_a_check_replaced_before_it_took_its_lease_never_calls_the_ai(tmp_path, monkeypatch):
    """B3e: check A stalls before taking its lease; check B starts and finishes; A wakes, takes the
    free lease with a new token, sees it is no longer current and stops: no reviewer call, no records."""
    root, store, task = drift_task(tmp_path, monkeypatch)
    with child(tmp_path, root, task, "drift_before_lease", action="pause") as stalled:
        stalled.reached("drift_before_lease")
        first = events(store, task, "DriftStarted")[-1]["id"]
        monkeypatch.setattr(drift_check, "START_GRACE", 0)
        assert drift_check.start(root, store.db, task, generator=fake(HIGH), wait=True)["gate"]["state"] == "open"
        stalled.resume("drift_before_lease")
        stalled.wait(0)
    assert not (tmp_path / "crash" / "drift-calls.log").exists()  # the child's reviewer never ran
    for kind in ("DriftChecked", "DriftFailed"):
        assert first not in [e["id"] for e in events(store, task, kind)]
    assert first not in [e.get("attempt_id") for e in events(store, task, "RunnerUsage")]
    assert drift_check.status(store.db, task)["gate"]["state"] == "open"


@pytest.mark.parametrize("earlier", [{"findings": []}, HIGH], ids=["clear", "open"])
def test_an_earlier_result_for_the_same_code_still_decides(tmp_path, monkeypatch, earlier):
    """B3d (D12): after a finished check, a new check of the same code is killed: while its lease
    lives the gate waits; after, the earlier result decides (clear passes, open blocks) and the
    stop is shown as information."""
    root, store, task = drift_task(tmp_path, monkeypatch)
    drift_check.start(root, store.db, task, generator=fake(earlier), wait=True)
    with child(tmp_path, root, task, "drift_lease_taken") as crashed:
        crashed.crashed("drift_lease_taken")
    assert drift_check.status(store.db, task)["gate"]["state"] == "running"
    expire(store.db.path, "drift:" + task)
    state = drift_check.status(store.db, task)
    assert state["failure"] == drift_check.STOPPED
    assert state["gate"]["state"] == ("clear" if earlier is not HIGH else "open")


def test_a_result_with_a_lost_lease_or_from_a_replaced_check_is_not_written(tmp_path, monkeypatch):
    """A6 (drift): the fenced result write refuses a lease that was taken over, and a check that
    is no longer the latest one."""
    from agent_dev.adapters.state.sqlite.safety import ExecutionSafety

    root, store, task = drift_task(tmp_path, monkeypatch)
    drift_check.start(root, store.db, task, generator=fake(), wait=True)
    current = events(store, task, "DriftStarted")[-1]["id"]
    safety = ExecutionSafety(store)
    old = safety.acquire("drift:" + task, current, ttl=120)
    expire(store.db.path, "drift:" + task)
    safety.acquire("drift:" + task, "someone-else", ttl=120)
    before = len(events(store, task, "DriftChecked"))
    assert drift_check._record_owned(store, old, task, current, "DriftChecked", {"id": current, "findings": []}) is False
    assert drift_check._record_owned(store, None, task, "DRIFT-replaced", "DriftChecked", {"id": "DRIFT-replaced"}) is False
    assert len(events(store, task, "DriftChecked")) == before


def test_a_drift_check_without_a_fake_reviewer_is_stopped_by_the_harness(no_way_out):  # noqa: F811
    """D22 check: the real generation entry is guarded (and the guard is noticed)."""
    from agent_dev.adapters import studio_generation

    with pytest.raises(RuntimeError, match="blocked"):
        studio_generation.cli_generate("drift", {}, "claude_cli", "", Path("."), {})
    assert no_way_out and no_way_out[0].startswith("Studio·드리프트 생성 호출")
    no_way_out.clear()


def test_a_replaced_checks_live_lease_never_makes_the_current_check_run(tmp_path, monkeypatch):
    """§5-2: the lease row names a replaced check and lives; the current check never took it and
    its grace is over: not running (only the current check's own lease counts)."""
    from agent_dev.adapters.state.sqlite.safety import ExecutionSafety

    root, store, task = drift_task(tmp_path, monkeypatch)
    drift_check.start(root, store.db, task, generator=fake(), wait=True)
    store.event(task, "DriftStarted", {"id": "DRIFT-current"})
    ExecutionSafety(store).acquire("drift:" + task, "DRIFT-replaced", ttl=120)
    monkeypatch.setattr(drift_check, "START_GRACE", 0)
    state = drift_check.status(store.db, task)
    assert not state["running"] and state["failure"] == drift_check.STOPPED
    monkeypatch.setattr(drift_check, "START_GRACE", 10**6)
    assert drift_check.status(store.db, task)["running"]  # within its own grace


def test_a_lost_heartbeat_after_the_result_adds_no_failure(tmp_path, monkeypatch):
    """The result was written inside the lease; the lease then reports a lost heartbeat on its way
    out: no DriftFailed is added after the result (only a lease never taken records one)."""
    from contextlib import contextmanager

    from agent_dev.adapters.state.sqlite.safety import ExecutionSafety
    from agent_dev.domain.errors import ErrorCode

    root, store, task = drift_task(tmp_path, monkeypatch)
    original = ExecutionSafety.lease

    @contextmanager
    def losing(self, resource, ttl=300, heartbeat_seconds=30, holder=None):
        with original(self, resource, ttl, heartbeat_seconds, holder) as grant:
            yield grant
        raise DomainError(ErrorCode.LEASE_CONFLICT, "작업 점유를 잃어 실행 신호를 갱신하지 못했습니다.")

    monkeypatch.setattr(ExecutionSafety, "lease", losing)
    state = drift_check.start(root, store.db, task, generator=fake(), wait=True)
    assert len(events(store, task, "DriftChecked")) == 1 and events(store, task, "DriftFailed") == []
    assert state["failure"] == "" and state["gate"]["state"] == "clear"
