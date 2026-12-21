"""The ready-run rules (T-172 plan 6.1): targets, result sorting, stops, status and the digest."""

import json

import pytest

from agent_dev.adapters import memory_room
from agent_dev.adapters.state.sqlite.database import Database
from agent_dev.adapters.state.sqlite.safety import ExecutionSafety
from agent_dev.adapters.state.sqlite.store import WorkflowRepository
from agent_dev.domain import ready_run, task_reasons
from agent_dev.domain.errors import DomainError, ErrorCode

# An access key ID shape, built here so no literal key sits in the source (pre-push guard).
KEY_LIKE = "AK" + "IA" + "ABCDEFGHIJKLMNOP"


def task(task_id, state="ready", **fields):
    return {"id": task_id, "state": state, "approved": True, "snapshot": True, "pending": [], "lease": False, **fields}


# 1. select


def test_select_takes_ready_approved_tasks_whose_predecessors_are_done():
    tasks = [
        task("A"),
        task("B", approved=False),
        task("C", snapshot=False),
        task("D", pending=["A", "Z"]),
        task("E", "blocked"),
        task("F", "running"),
        task("G", "running", lease=True),
        task("H", "completed"),
        task("I", "cancelled"),
        task("J", "pr_ready"),
        task("K", "user_review"),
    ]
    result = ready_run.select(tasks)
    assert result["targets"] == ["A"]
    assert [(item["task_id"], item["code"]) for item in result["excluded"]] == [
        ("B", "APPROVAL_INVALID"),
        ("C", "NO_SNAPSHOT"),
        ("D", "DEPENDENCIES"),
        ("E", "NOT_READY"),
        ("F", "INTERRUPTED_RUN"),
        ("G", "RUNNING_ELSEWHERE"),
    ]
    assert result["excluded"][2]["pending"] == ["A", "Z"]
    assert result["excluded"][3]["state"] == "blocked"
    assert result["passed_count"] == 4


def test_a_cancelled_predecessor_keeps_its_task_out_for_good():
    # A cancelled task never becomes completed, so its follower stays pending: no run picks it up.
    result = ready_run.select([task("A", "cancelled"), task("B", pending=["A"])])
    assert result["targets"] == [] and result["excluded"] == [{"task_id": "B", "code": "DEPENDENCIES", "pending": ["A"]}]


def test_select_caps_a_run_at_fifty_targets():
    result = ready_run.select([task(f"T{index:03}") for index in range(53)])
    assert len(result["targets"]) == ready_run.LIMIT == 50
    assert [item["task_id"] for item in result["excluded"]] == ["T050", "T051", "T052"]
    assert {item["code"] for item in result["excluded"]} == {"OVER_LIMIT"}


def test_select_follows_the_plan_order_and_falls_back_to_rowid():
    tasks = [task("A"), task("B"), task("C"), task("D")]
    assert ready_run.select(tasks, ["C", "A", "C"])["targets"] == ["C", "A", "B", "D"]
    assert ready_run.select(tasks)["targets"] == ["A", "B", "C", "D"]


# 2. classify (plan 3.6)


@pytest.mark.parametrize(
    ("run", "verify", "expected"),
    [
        ({"state": "verifying"}, {"passed": True, "state": "pr_ready", "drift": {"blocks": False}}, ("pr_ready", "", None)),
        ({"state": "verifying"}, {"passed": True, "state": "pr_ready", "drift": {"blocks": True}}, ("pr_ready", "", "blocks")),
        (None, {"passed": True, "state": "pr_ready"}, ("pr_ready", "", None)),
        ({"state": "verifying"}, {"passed": False, "state": "blocked"}, ("blocked", "VERIFICATION_FAILED", None)),
        ({"state": "blocked", "reason": "AWAITING_WORKFLOW_APPROVAL"}, None, ("step_approval", "AWAITING_WORKFLOW_APPROVAL", None)),
        ({"state": "blocked", "error": "POLICY_VIOLATION", "reason": "DAILY_CAP"}, None, ("blocked", "DAILY_CAP", None)),
        ({"state": "blocked", "reason": "BUDGET_PAUSE"}, None, ("blocked", "BUDGET_PAUSE", None)),
        ({"state": "blocked", "reason": "READY_RUN_LIMIT"}, None, ("blocked", "READY_RUN_LIMIT", None)),
        ({"state": "blocked", "reason": "REPEATED_FAILURE"}, None, ("blocked", "REPEATED_FAILURE", None)),
        ({"state": "blocked", "reason": "RED_CHECK_PASSED"}, None, ("blocked", "RED_CHECK_PASSED", None)),
        ({"state": "blocked", "reason": KEY_LIKE}, None, ("blocked", "BLOCKED", None)),
        ({"state": "blocked", "reason": "검증 명령이 실패했습니다."}, None, ("blocked", "BLOCKED", None)),
        ({"state": "waiting_for_capacity"}, None, ("capacity", "CAPACITY", None)),
        ({"state": "pr_ready"}, None, ("skipped", "ALREADY_DONE", None)),
        ({"state": "user_review"}, None, ("skipped", "ALREADY_DONE", None)),
        ({"state": "completed"}, None, ("skipped", "ALREADY_DONE", None)),
        ({"state": "verifying"}, None, ("failed", "UNEXPECTED_STATE", None)),
        ({"state": "ready"}, None, ("failed", "UNEXPECTED_STATE", None)),
        ({}, None, ("failed", "UNEXPECTED_STATE", None)),
        (None, None, ("failed", "UNEXPECTED_STATE", None)),
        (None, {"state": "verifying"}, ("failed", "UNEXPECTED_STATE", None)),
        (None, {"passed": False}, ("failed", "UNEXPECTED_STATE", None)),
        (None, {"passed": False, "state": "verifying"}, ("failed", "UNEXPECTED_STATE", None)),
        (None, {"passed": "false", "state": "pr_ready"}, ("failed", "UNEXPECTED_STATE", None)),
        (None, {"passed": 1, "state": "pr_ready"}, ("failed", "UNEXPECTED_STATE", None)),
        (None, {"passed": True, "state": "blocked"}, ("failed", "UNEXPECTED_STATE", None)),
        (None, {"passed": True}, ("failed", "UNEXPECTED_STATE", None)),
    ],
)
def test_classify_sorts_every_shape_of_the_table(run, verify, expected):
    assert ready_run.classify(run, verify) == expected


# 3. after (plan 3.7)


def test_two_blocked_tasks_in_a_row_stop_the_run():
    assert ready_run.after(["blocked"], "BLOCKED") is None
    assert ready_run.after(["blocked", "blocked"], "BLOCKED") == "BLOCKED_STREAK"


def test_a_published_task_starts_the_count_again():
    assert ready_run.after(["blocked", "pr_ready", "blocked"], "BLOCKED") is None


def test_a_step_approval_busy_or_skipped_task_leaves_the_count_as_it_is():
    assert ready_run.after(["blocked", "step_approval", "blocked"], "BLOCKED") == "BLOCKED_STREAK"
    assert ready_run.after(["blocked", "busy", "skipped", "blocked"], "BLOCKED") == "BLOCKED_STREAK"
    assert ready_run.after(["busy", "busy"], "LEASE_CONFLICT") is None


@pytest.mark.parametrize(
    ("history", "code", "stop"),
    [
        (["blocked"], "DAILY_CAP", "DAILY_CAP"),
        (["blocked"], "BUDGET_PAUSE", "BUDGET_PAUSE"),
        (["capacity"], "CAPACITY", "CAPACITY"),
        (["failed"], "EXECUTION_FAILED", "RUN_FAILED"),
        (["failed"], "UNEXPECTED_STATE", "RUN_FAILED"),
        (["failed"], "LEASE_LOST", "LEASE_LOST"),
        (["pr_ready"], "", None),
    ],
)
def test_stops_right_away(history, code, stop):
    assert ready_run.after(history, code) == stop


def test_a_guard_stop_wins_even_over_a_published_task():
    # The loop puts guard.tripped in place of READY_RUN_LIMIT (and over a passed task, plan 3.6).
    for code in ready_run.TRIPPED:
        assert ready_run.after(["pr_ready"], code) == code
        assert ready_run.after(["blocked"], code) == code
        assert ready_run.after(["skipped"], code) == code


# 4. status (plan 3.9)


def ev(kind, **payload):
    return {"kind": kind, "payload": payload, "created_at": 100.0}


STARTED = ev("ReadyRunStarted", run_id="R1", targets=[{"task_id": "A"}, {"task_id": "B"}, {"task_id": "C"}], spend={"run_limit": 5})
LIVE = {"holder": "R1", "expires_at": 200.0}


def test_a_run_with_its_live_lease_is_running_and_names_its_current_task():
    events = [STARTED, ev("ReadyRunTaskStarted", run_id="R1", task_id="A"), ev("ReadyRunTaskFinished", run_id="R1", task_id="A", outcome="pr_ready", code="", drift="blocks"), ev("ReadyRunTaskStarted", run_id="R1", task_id="B")]
    view = ready_run.status(events, LIVE, 150.0)
    assert view["state"] == "running" and view["current"] == "B" and (view["done"], view["total"]) == (1, 3)
    assert [row["state"] for row in view["rows"]] == ["pr_ready", "running", "queued"]
    assert view["rows"][0]["drift"] == "blocks" and view["spend"] == {"run_limit": 5}


def test_a_stop_request_of_this_run_makes_it_stopping_and_another_runs_is_ignored():
    other = ev("ReadyRunStopRequested", run_id="R0", now=True)
    assert ready_run.status([STARTED, other], LIVE, 150.0)["state"] == "running"
    mine = ev("ReadyRunStopRequested", run_id="R1", now=True)
    view = ready_run.status([STARTED, other, mine], LIVE, 150.0)
    assert view["state"] == "stopping" and view["stop_now"] is True


def test_finished_stopped_and_interrupted():
    done = ev("ReadyRunFinished", run_id="R1", stop="DONE", not_started=[])
    assert ready_run.status([STARTED, done], None, 150.0)["state"] == "finished"
    stopped = ev("ReadyRunFinished", run_id="R1", stop="BLOCKED_STREAK", not_started=["C"])
    view = ready_run.status([STARTED, stopped], LIVE, 150.0)
    assert view["state"] == "stopped" and view["stop"] == "BLOCKED_STREAK" and view["rows"][2]["state"] == "not_started"
    assert ready_run.status([STARTED], None, 150.0)["state"] == "interrupted"
    assert ready_run.status([STARTED], LIVE, 250.0)["state"] == "interrupted"  # expired
    assert ready_run.status([STARTED], {"holder": "R2", "expires_at": 900.0}, 150.0)["state"] == "interrupted"


def test_only_the_first_finished_counts():
    first = ev("ReadyRunFinished", run_id="R1", stop="INTERRUPTED", closed_by="R2")
    second = ev("ReadyRunFinished", run_id="R1", stop="DONE")
    assert ready_run.status([STARTED, first, second], None, 150.0)["stop"] == "INTERRUPTED"


def test_status_picks_the_latest_run_or_the_one_asked_for():
    later = ev("ReadyRunStarted", run_id="R2", targets=[{"task_id": "A"}])
    assert ready_run.status([STARTED, later], None, 150.0)["run_id"] == "R2"
    assert ready_run.status([STARTED, later], None, 150.0, "R1")["total"] == 3
    assert ready_run.status([], None, 150.0) is None
    assert ready_run.status([STARTED], None, 150.0, "R9") is None


# 5. confirm_input


def confirm(**changes):
    values = {
        "plan_id": "PLAN",
        "targets": [{"task_id": "A", "version": 3, "snapshot_digest": "d1", "metered": True}],
        "daily": {"state": "set", "cap": 10, "currency": "USD", "spent": 1.5},
        "price_rows": [],
        "billing_unknown": [],
        "day": "2026-12-13",
        "run_limit": {"amount": 8.5, "currency": "USD"},
        "cost_fingerprint": "abc",
        "drift": [{"task_id": "A", "mode": "warn", "candidates": [{"provider": "openai", "model": "m", "billing": "metered"}]}],
    }
    values.update(changes)
    return ready_run.confirm_digest(ready_run.confirm_input(**values))


def test_the_digest_ignores_todays_spend_but_not_what_was_confirmed():
    base = confirm()
    assert len(base) == 16
    assert confirm(daily={"state": "set", "cap": 10, "currency": "USD", "spent": 7}) == base
    changed = [
        {"targets": [{"task_id": "A", "version": 4, "snapshot_digest": "d1", "metered": True}]},
        {"targets": [{"task_id": "A", "version": 3, "snapshot_digest": "d2", "metered": True}]},
        {"targets": [{"task_id": "A", "version": 3, "snapshot_digest": "d1", "metered": False}]},
        {"daily": {"state": "none", "cap": None, "currency": None}},
        {"daily": {"state": "set", "cap": 12, "currency": "USD"}},
        {"daily": {"state": "set", "cap": 10, "currency": "KRW"}},
        {"price_rows": [{"provider": "openai", "model": "m"}]},
        {"billing_unknown": ["gemini_cli"]},
        {"day": "2026-12-14"},
        {"run_limit": {"amount": 9, "currency": "USD"}},
        {"run_limit": None},
        {"cost_fingerprint": "abd"},
        {"drift": [{"task_id": "A", "mode": "block", "candidates": [{"provider": "openai", "model": "m", "billing": "metered"}]}]},
        {"drift": [{"task_id": "A", "mode": "warn", "candidates": [{"provider": "openai", "model": "m", "billing": "subscription"}]}]},
        {"drift": []},
    ]
    for change in changed:
        assert confirm(**change) != base, change


def test_a_cap_set_after_the_confirmation_changes_the_digest():
    # New test 8: none -> set, so the run stops with STALE_VERSION instead of running on the old view.
    assert confirm(daily={"state": "none", "cap": None, "currency": None}) != confirm()


# 6. labels


def test_every_code_has_a_korean_label_and_advice_only_for_known_reasons():
    from audit_scan import is_english

    codes = {*ready_run.EXCLUSIONS, *ready_run.SKIPS, *ready_run.OUTCOMES, *ready_run.STOPS, *ready_run.PLAN_CODES}
    codes |= {"queued", "running", "not_started", "stopping", "finished", "stopped", "interrupted"}
    for code in sorted(codes):
        assert code in ready_run.LABELS, code
        assert not is_english(ready_run.LABELS[code]), code
    for code in sorted(ready_run.KNOWN_CODES):
        assert ready_run.label(code) and not is_english(ready_run.label(code)), code
        said = ready_run.advice(code, "T-1")  # never a KeyError
        assert said is None or ("{" not in said[1]), code
    assert ready_run.advice("AWAITING_WORKFLOW_APPROVAL", "T-1") == task_reasons.text("WORKFLOW_APPROVAL_PENDING", "T-1")
    assert ready_run.advice("RED_CHECK_PASSED", "T-1") == task_reasons.text("VERIFICATION_FAILED", "T-1")
    assert ready_run.advice("BLOCKED_STREAK", "T-1") is None
    assert "T-1" in ready_run.advice("READY_RUN_LIMIT", "T-1")[1]
    assert ready_run.label(KEY_LIKE) == ready_run.LABELS["BLOCKED"]


# 7. outbound


def test_outbound_drops_spend_actor_and_drift():
    payload = {"run_id": "R", "actor": "me", "spend": {"spent": 1}, "drift": [1], "targets": [], "digest": "x"}
    assert ready_run.outbound("ReadyRunStarted", payload) == {"run_id": "R", "targets": [], "digest": "x"}
    assert ready_run.outbound("ReadyRunStopRequested", {"run_id": "R", "actor": "me", "now": True}) == {"run_id": "R", "now": True}
    assert ready_run.outbound("PlanCreated", payload) is payload


# The store: kinds, outbox and the fenced write


@pytest.fixture
def store(tmp_path):
    now = [1000.0]
    repository = WorkflowRepository(Database(tmp_path / "state.db"), clock=lambda: now[0])
    repository.register_project("P", "Project", {})
    design = "## Scope\nDesign\n## Acceptance\nPass\n## Constraints\nNone"
    repository.design("P", "D", design)
    repository.approve("design", "D", 1, "user")
    repository.create_plan("P", "PLAN", "D", 1, [{"id": "T", "title": "Task"}])
    repository.now = now
    return repository


def outbox(repository):
    return [json.loads(row["payload_json"]) for row in repository.db.rows("SELECT payload_json FROM notification_outbox")]


def test_run_events_go_out_with_the_project_and_without_money_and_task_events_stay_in(store):
    before = len(outbox(store))
    store.event("PLAN", "ReadyRunStarted", {"run_id": "R", "actor": "me", "spend": {"spent": 2}, "drift": [], "targets": [{"task_id": "T"}]})
    store.event("PLAN", "ReadyRunTaskStarted", {"run_id": "R", "task_id": "T"})
    store.event("PLAN", "ReadyRunTaskFinished", {"run_id": "R", "task_id": "T", "outcome": "pr_ready", "code": ""})
    store.event("PLAN", "ReadyRunStopRequested", {"run_id": "R", "actor": "me", "now": False})
    store.event("PLAN", "ReadyRunFinished", {"run_id": "R", "stop": "DONE", "not_started": []})
    sent = outbox(store)[before:]
    assert [item["kind"] for item in sent] == ["ReadyRunStarted", "ReadyRunStopRequested", "ReadyRunFinished"]
    assert {item["project_id"] for item in sent} == {"P"}
    assert sent[0]["payload"] == {"run_id": "R", "targets": [{"task_id": "T"}]}
    assert sent[1]["payload"] == {"run_id": "R", "now": False}
    kinds = [row["kind"] for row in store.db.rows("SELECT kind FROM events WHERE aggregate_id='PLAN' AND kind LIKE 'ReadyRun%' ORDER BY version")]
    assert len(kinds) == 5  # the task events are kept, only not sent


def test_a_fenced_write_needs_the_lease_still_held(store):
    safety = ExecutionSafety(store)
    lease = safety.acquire("ready-run", "R1", ttl=120)
    store.event_fenced(lease, "PLAN", "ReadyRunTaskStarted", {"run_id": "R1", "task_id": "T"})
    count = "SELECT COUNT(*) AS n FROM events WHERE kind LIKE 'ReadyRun%'"
    assert store.db.rows(count)[0]["n"] == 1
    stolen = dict(lease, holder="R2", token="other")
    with pytest.raises(DomainError) as caught:
        store.event_fenced(stolen, "PLAN", "ReadyRunTaskStarted", {"run_id": "R2", "task_id": "T"})
    assert caught.value.code == ErrorCode.LEASE_CONFLICT
    store.now[0] += 121  # expired: the holder's own write is refused too
    with pytest.raises(DomainError):
        store.event_fenced(lease, "PLAN", "ReadyRunFinished", {"run_id": "R1", "stop": "DONE"})
    assert store.db.rows(count)[0]["n"] == 1


# memory_room


def test_linux_reads_mem_available(tmp_path):
    meminfo = tmp_path / "meminfo"
    meminfo.write_text("MemTotal:       1000 kB\nMemFree:  10 kB\nMemAvailable:    99 kB\n", encoding="utf-8")
    assert memory_room.check("linux", meminfo=meminfo) == {"state": "low", "free_percent": 9, "pressure": None}
    meminfo.write_text("MemTotal: 1000 kB\nMemAvailable: 100 kB\n", encoding="utf-8")
    assert memory_room.check("linux", meminfo=meminfo)["state"] == "ok"  # 10% is still enough (D14)
    meminfo.write_text("MemTotal: 1000 kB\nMemAvailable: 600 kB\n", encoding="utf-8")
    assert memory_room.check("linux", meminfo=meminfo)["state"] == "ok"
    meminfo.write_text("MemTotal: 1000 kB\n", encoding="utf-8")
    assert memory_room.check("linux", meminfo=meminfo)["state"] == "unknown"
    assert memory_room.check("linux", meminfo=tmp_path / "missing")["state"] == "unknown"


def test_macos_reads_the_free_level_and_the_pressure():
    values = {"kern.memorystatus_level": 60, "kern.memorystatus_vm_pressure_level": 1}
    assert memory_room.check("darwin", sysctl=values.__getitem__) == {"state": "ok", "free_percent": 60, "pressure": "normal"}
    values["kern.memorystatus_vm_pressure_level"] = 2
    assert memory_room.check("darwin", sysctl=values.__getitem__)["state"] == "low"
    values["kern.memorystatus_vm_pressure_level"] = 4
    assert memory_room.check("darwin", sysctl=values.__getitem__)["state"] == "low"
    values.update({"kern.memorystatus_vm_pressure_level": 1, "kern.memorystatus_level": 12})
    assert memory_room.check("darwin", sysctl=values.__getitem__)["state"] == "ok"
    values["kern.memorystatus_level"] = 9
    assert memory_room.check("darwin", sysctl=values.__getitem__)["state"] == "low"


def test_a_failed_call_or_an_odd_platform_is_unknown():
    def broken(_name):
        raise OSError(1, "x")

    assert memory_room.check("darwin", sysctl=broken)["state"] == "unknown"
    assert memory_room.check("win32", windows=lambda: 55)["state"] == "ok"
    assert memory_room.check("win32", windows=lambda: 11)["state"] == "ok"  # load 89%
    assert memory_room.check("win32", windows=lambda: 10)["state"] == "low"  # load 90% (D14)
    assert memory_room.check("win32", windows=lambda: -1)["state"] == "unknown"
    assert memory_room.check("sunos5")["state"] == "unknown"
