"""The ready run's guard on the real run path (T-172 plan 6.9: 45, 48, 51-55, 57).

``runtime.execute`` builds the profile's CLI runners itself (``runtime.runners()``, the real
registry and coordinator); only the CLI process is fake (tests/injection_fixtures.py ``install``).
The guard is either the real ``RunGuard`` (the cap changed between two sends) or a stub that
refuses from a given send on, so each path shows which send it holds back.
"""

import json
import os
import subprocess
from types import SimpleNamespace

import pytest
from injection_fixtures import Collector, app_home, install, make_runtime
from test_daily_cap import set_cap

from agent_dev.adapters import daily_spend, drift_check
from agent_dev.adapters.ready_run_spend import RunGuard, cost_fingerprint, unsettled_drift
from agent_dev.domain.errors import DomainError, ErrorCode

PASS = '```json\n{"handoff_status": "pass"}\n```'


def graph(**node):
    return {"schema_version": 1, "id": "d1", "name": "D1", "edges": [],
            "nodes": [{"id": "developer", "kind": "role", "role_id": "developer", **node}]}  # fmt: skip


def prepare(folder, providers=("codex_cli",), **node):
    """``make_runtime``'s project with one developer node, these CLI runners and a daily cap."""
    runtime = make_runtime(folder)
    runners = []
    for provider in providers:
        binary = folder / "bin" / (provider.split("_")[0] + (".cmd" if os.name == "nt" else ""))
        binary.parent.mkdir(exist_ok=True)
        binary.write_text("", encoding="utf-8")
        binary.chmod(0o755)
        runners.append({"id": provider, "provider": provider, "enabled": True, "authenticated": True,
                        "capabilities": ["code.read", "code.write"], "config": {"command": str(binary)}})  # fmt: skip
    row = runtime.store.db.rows("SELECT content_json FROM project_profile_versions ORDER BY version DESC LIMIT 1")[0]
    profile = json.loads(row["content_json"])
    profile.update(workflow={"document": graph(**node)}, allowed_paths=["source.txt"], runners=runners,
                   usage_policy={"daily_cap": 50.0})  # fmt: skip
    runtime.store.revise_profile("P", profile, 0)
    runtime.store.create_plan("P", "PLAN2", "D", 1, [{"id": "DAG", "title": "Implement"}])
    runtime.store.approve("plan", "PLAN2", 1, "user")
    runtime.store.create_snapshot("DAG", runtime.resolve_snapshot("DAG"))
    return runtime


def real_guard(runtime):
    targets = [{"task_id": "DAG", "metered": True}]
    runtime.safety.acquire("ready-run", "R1", ttl=600)
    started = {"targets": targets, "spend": {"started_at": 0.0, "run_limit": 1000.0},
               "cost_fingerprint": cost_fingerprint(runtime.store, targets, []), "drift": []}  # fmt: skip
    runtime.store.run_guard = RunGuard(runtime.store, "PLAN", "R1", started)
    return runtime.store.run_guard


class Stub:
    """Lets ``allowed`` sends through, then refuses each one (as RunGuard does once tripped)."""

    def __init__(self, allowed):
        self.allowed, self.sends, self.pending, self.tripped = allowed, 0, [], ""

    def check(self, task_id, pending=()):
        return None

    def require_send(self, task_id, pending=()):
        self.sends += 1
        self.pending.append(list(pending))
        if self.sends > self.allowed:
            self.tripped = "RUN_BUDGET"
            raise DomainError(ErrorCode.POLICY_VIOLATION, "READY_RUN_LIMIT")


def run(runtime, folder, monkeypatch, answer):
    collector = Collector(runtime.root, app_home(), roots={"<run>": folder})
    install(monkeypatch, collector, answer=answer)
    return collector, runtime.execute("DAG", "run")


def stopped(result):
    return result["state"] == "blocked" and result["reason"] == "READY_RUN_LIMIT", result


# 51, 57: the cap became unreadable after the main call; the repair is never sent


def test_a_repair_is_not_sent_once_the_cap_cannot_be_read(tmp_path, monkeypatch):
    runtime = prepare(tmp_path)
    guard = real_guard(runtime)

    def answer(index, record, argv, cwd):
        set_cap(runtime, "lots")  # saved while the call runs: the next send reads it
        return "work done, no block", "GOOD"  # no control block: the coordinator asks a repair

    collector, result = run(runtime, tmp_path, monkeypatch, answer)
    assert len(collector.records) == 1 and stopped(result)[0], result
    assert guard.tripped == "DAILY_CAP"
    assert not runtime.store.db.rows("SELECT 1 FROM events WHERE aggregate_id='DAG' AND kind='ControlRepairRequested'")


# 52: a cross-check, optional or required, sends nothing once the guard refuses


@pytest.mark.parametrize("policy", ["optional", "required"])
def test_a_cross_check_sends_nothing_once_the_guard_refuses(tmp_path, monkeypatch, policy):
    runtime = prepare(tmp_path, ("codex_cli", "claude_cli"), provider="codex_cli", cross_check=policy)
    guard = runtime.store.run_guard = Stub(allowed=1)
    collector, result = run(runtime, tmp_path, monkeypatch, lambda index, record, argv, cwd: (PASS, "GOOD"))
    assert len(collector.records) == 1 and stopped(result)[0], result
    assert guard.sends == 2  # the author's call, then the review held back


# 45, 53: a CLI's quick retry after a timeout is held back


def test_a_cli_quick_retry_is_held_back(tmp_path, monkeypatch):
    runtime = prepare(tmp_path)
    guard = runtime.store.run_guard = Stub(allowed=1)

    def answer(index, record, argv, cwd):
        raise subprocess.TimeoutExpired(argv, 1)  # a passing failure: the registry retries the CLI once

    collector, result = run(runtime, tmp_path, monkeypatch, answer)
    assert len(collector.records) == 1 and stopped(result)[0], result
    assert guard.sends == 2


# 53: a session restart (the conversation is gone) goes through the same gate


def test_a_session_restart_is_held_back(tmp_path):
    runtime = prepare(tmp_path)
    runtime.store.run_guard = Stub(allowed=0)
    adapter = runtime.runners("DAG").candidates[0].runner
    started = []
    adapter.runner.run = lambda *args: started.append(args) or ""
    request = SimpleNamespace(purpose="phase", attempt_id="A", phase_id="developer", context="{}", task=None)
    with pytest.raises(DomainError, match="READY_RUN_LIMIT"):
        adapter._restart({}, {}, {}, request, "{}")
    assert started == []


# 48: records the sink could not save reach the guard through the runtime's registry


def test_unsaved_records_of_the_real_registry_reach_the_guard(tmp_path):
    runtime = prepare(tmp_path)
    guard = runtime.store.run_guard = Stub(allowed=5)
    registry = runtime.runners("DAG")
    record = {"call_id": "c1", "attempt_id": "A", "phase_id": "developer"}
    registry.unsaved["A"] = [record]
    registry.candidates[0].runner.skill_gate()
    assert guard.pending == [[record]]


# 54 (c), 55: the drift check's outer gate passes, the one right before the send refuses


def test_a_drift_send_refused_inside_is_a_stop_before_the_call_and_settled(tmp_path, monkeypatch):
    from test_drift import handed_off_task
    from test_drift import workspace as drift_workspace
    from test_ready_run_guard import drift_runner

    root, repo, task_id = handed_off_task(drift_workspace.__wrapped__(tmp_path))
    guard = SimpleNamespace(drift=lambda *a: None, sends=0)

    def require_send(task_id, pending=()):
        guard.sends += 1
        if guard.sends > 1:  # the outer gate passed; the cap was reached before the send
            raise DomainError(ErrorCode.POLICY_VIOLATION, "READY_RUN_LIMIT")

    guard.require_send = require_send
    monkeypatch.setattr(drift_check, "reviewer", lambda config_root, developer, trust=None: ("claude_cli", "m", {}))
    process, reports, _grant = drift_runner(monkeypatch, None)
    result = drift_check.start(root, repo.db, task_id, wait=True, guard=guard)
    assert process.runs == [] and reports == [] and guard.sends == 2
    failed = [json.loads(r["payload_json"]) for r in repo.db.rows("SELECT payload_json FROM events WHERE kind='DriftFailed'")]
    assert [item["cause"] for item in failed] == ["DailyCapReached"] and result["failure"] == daily_spend.READY_RUN
    assert unsettled_drift(repo.db, 0.0, 9e12) == []  # stopped before its call: its cost is settled


# P2-3 (Codex): a drift send the cap itself refuses still records why the run stops


def test_the_cap_refusal_still_asks_the_guard(tmp_path, monkeypatch):
    reached = SimpleNamespace(today=lambda: {"reached": True})
    monkeypatch.setattr(daily_spend, "for_workspace", lambda *a: reached)
    asked = []

    def guard():
        asked.append(1)
        raise DomainError(ErrorCode.POLICY_VIOLATION, "READY_RUN_LIMIT")

    with pytest.raises(daily_spend.DailyCapReached) as caught:
        daily_spend.studio_gate(tmp_path, extra=guard)()
    assert asked == [1] and str(caught.value) == daily_spend.REACHED  # the cap's own reason
