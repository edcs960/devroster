"""T-172 PR④: the work room's ready run routes (agent_server → ready_run_web).

No real AI: runs use the fake runner of test_ready_runs; the start route's console job is caught."""

import json
from itertools import pairwise

import pytest
from test_ready_runs import Runner, plan_runtime, start

from agent_dev.adapters import ready_run_view
from agent_dev.domain.content import digest
from agent_dev.domain.errors import DomainError, ErrorCode
from agent_dev.ui.agent_server import AgentWeb


@pytest.fixture
def web(tmp_path):
    runtime = plan_runtime(tmp_path, tasks=("A", "B"))
    web = AgentWeb(runtime.root)
    yield web, runtime
    web.close()


def refused(call, code=ErrorCode.INVALID_INPUT):
    with pytest.raises(DomainError) as caught:
        call()
    assert caught.value.code == code
    return str(caught.value)


def test_an_empty_workspace_offers_no_plan(tmp_path):
    web = AgentWeb(tmp_path)
    try:
        assert web.get("ready-run-plans", {}) == {"plans": []}
        refused(lambda: web.get("ready-run", {"plan": "PLAN"}))
    finally:
        web.close()


def test_the_plans_with_targets_and_their_confirmation(web):
    web, runtime = web
    assert web.get("ready-run-plans", {}) == {
        "plans": [{"plan_id": "PLAN", "project_id": "P", "targets": 2, "state": "", "state_label": ""}]
    }
    shown = web.post("ready-run-preview", {"plan_id": "PLAN"})
    assert [item["task_id"] for item in shown["targets"]] == ["A", "B"] and shown["refusal"] is None
    assert [item["longest_call_seconds"] for item in shown["targets"]] == [1800, 1800]
    assert shown["digest"] == ready_run_view.preview(runtime, "PLAN")["digest"]
    with runtime.store.db.transaction() as connection:
        connection.execute("UPDATE tasks SET state='blocked' WHERE id='B'")
    again = web.post("ready-run-preview", {"plan_id": "PLAN"})
    assert again["excluded"] == [{"task_id": "B", "code": "NOT_READY", "state": "blocked", "label": "실행할 수 있는 상태가 아님"}]
    assert web.get("ready-run", {"plan": "PLAN"}) == {"plan_id": "PLAN", "run": None}
    for bad in ("", None, 7, "x" * 201):
        refused(lambda bad=bad: web.post("ready-run-preview", {"plan_id": bad}))
    refused(lambda: web.post("ready-run-preview", {"plan_id": "NOPE"}))


def test_the_start_is_a_console_job_with_the_confirmed_digest_and_limit(web, monkeypatch):
    web, _runtime = web
    shown = web.post("ready-run-preview", {"plan_id": "PLAN"})
    asked = []
    monkeypatch.setattr(web.console, "start", lambda payload: asked.append(payload) or {"id": payload["request_id"], "state": "queued"})
    job = web.post("ready-run-start", {"plan_id": "PLAN", "digest": shown["digest"], "limit": shown["run_limit"]["amount"], "request_id": "W1"})
    assert job == {"id": "W1", "state": "queued"}
    fields = {"plan_id": "PLAN", "digest": shown["digest"], "limit": "50.0"}
    sent = {"operation": "task.run-ready", "fields": fields, "options": {}}
    assert asked == [dict(sent, request_id="W1", preview_digest=digest(sent))]
    web.post("ready-run-start", {"plan_id": "PLAN", "digest": shown["digest"], "limit": "-", "request_id": "W2"})
    assert asked[-1]["fields"]["limit"] == "-"
    for bad in ({"digest": "nothex!"}, {"digest": None}, {"limit": -1}, {"limit": True}, {"limit": "50"}, {"limit": float("nan")}):
        refused(lambda bad=bad: web.post("ready-run-start", {"plan_id": "PLAN", "digest": shown["digest"], "limit": 1, **bad}))
    assert len(asked) == 2


def test_a_run_is_shown_in_korean_and_can_be_stopped_from_the_screen(web):
    web, runtime = web
    seen = []

    def stop_after_a(request):  # while A runs, the screen polls and asks to stop after it
        seen.append(web.get("ready-run", {"plan": "PLAN"})["run"])
        seen.append(web.post("ready-run-stop", {"plan_id": "PLAN", "now": False}))
        seen.append(web.get("ready-run-plans", {})["plans"][0])

    result = start(runtime, Runner({1: stop_after_a}))
    assert result["stop"] == "USER_STOP"
    live, stopped, listed = seen
    assert (live["state"], live["state_label"], live["current"], live["done"], live["total"]) == ("running", "실행 중", "A", 0, 2)
    assert live["used"] == 0.0 and live["resume_command"] is None
    assert stopped["state"] == "stopping" and stopped["message"].startswith("지금 작업이 검증까지 끝나면")
    assert (listed["state"], listed["state_label"], listed["targets"]) == ("stopping", "멈추는 중", 1)  # B is still ready
    run = web.get("ready-run", {"plan": "PLAN"})["run"]
    assert (run["state"], run["stop_label"], run["used"]) == ("stopped", "사용자가 멈춤(다음 작업부터)", None)
    assert [(row["task_id"], row["title"], row["label"]) for row in run["rows"]] == [("A", "Task A", "게시 준비"), ("B", "Task B", "시작 안 함")]
    message = refused(lambda: web.post("ready-run-stop", {"plan_id": "PLAN", "now": True}), ErrorCode.POLICY_VIOLATION)
    assert message == "진행 중인 차례 실행이 없습니다."


def test_stop_now_from_the_screen_is_the_clis(web):
    web, runtime = web

    def now(request):
        web.post("ready-run-stop", {"plan_id": "PLAN", "now": True})

    result = start(runtime, Runner({1: now}))
    assert result["stop"] == "USER_STOP_NOW"
    rows = runtime.store.db.rows("SELECT payload_json FROM events WHERE kind='ReadyRunStopRequested'")
    assert [json.loads(row["payload_json"])["actor"] for row in rows] == ["web"]
    assert json.loads(rows[0]["payload_json"])["now"] is True


def test_a_drift_checks_cost_is_acknowledged_from_the_screen(web):
    web, runtime = web
    runtime.store.event("A", "DriftStarted", {"id": "DRIFT-1"})
    runtime.store.event("A", "DriftChecked", {"id": "DRIFT-1"})
    shown = web.post("ready-run-preview", {"plan_id": "PLAN"})
    assert shown["unsettled_drift"] == [{"task_id": "A", "check_id": "DRIFT-1"}] and shown["refusal"]["code"] == "PRICE_UNKNOWN"
    for bad in ("", None, "a b", "x" * 121, "../x/"):
        refused(lambda bad=bad: web.post("ready-run-drift-checked", {"check_id": bad}))
    assert refused(lambda: web.post("ready-run-drift-checked", {"check_id": "DRIFT-2"})).startswith("비용이 확정되지 않은")
    assert web.post("ready-run-drift-checked", {"check_id": "DRIFT-1"}) == {"check_id": "DRIFT-1", "task_id": "A", "state": "acknowledged"}
    after = web.post("ready-run-preview", {"plan_id": "PLAN"})
    assert after["unsettled_drift"] == [] and after["refusal"] is None
    rows = runtime.store.db.rows("SELECT payload_json FROM events WHERE kind='DriftUsageAcknowledged'")
    assert [json.loads(row["payload_json"])["actor"] for row in rows] == ["web"]


def test_the_runs_spending_is_counted_from_its_start_past_midnight(web, monkeypatch):
    from agent_dev.adapters import ready_run_spend, ready_run_web

    _web, runtime = web
    asked = []
    monkeypatch.setattr(ready_run_spend, "since_start", lambda *a: asked.append(a[-1]) or {"spent": 3.5})
    yesterday = runtime.store.clock() - 86400  # D25: the run carries on past midnight
    assert ready_run_web._used(runtime.store, {"spend": {"started_at": yesterday, "day": "2000-01-01", "currency": "USD"}}) == 3.5
    assert asked == [yesterday]
    assert ready_run_web._used(runtime.store, {"spend": {}}) is None

    def broken(*args):
        raise OSError("/Users/x/.ssh/id")

    monkeypatch.setattr(ready_run_spend, "since_start", broken)
    assert ready_run_web._used(runtime.store, {"spend": {"started_at": yesterday, "currency": "USD"}}) is None


def test_the_longest_call_is_the_runners_limit():
    from agent_dev.adapters.ready_run_web import longest_call

    def role(key, session=None, timeout=None):
        return {"id": key, "kind": "role", "role_id": key, **({"session": session} if session else {}),
                **({"timeout_seconds": timeout} if timeout else {})}  # fmt: skip

    def graph(*nodes):
        ids = [node["id"] for node in nodes]
        return {"schema_version": 1, "id": "g", "name": "G", "nodes": list(nodes),
                "edges": [{"from": a, "to": b} for a, b in pairwise(ids)]}  # fmt: skip

    limits = {"phase_timeout_seconds": 1800, "session_timeout_seconds": 0, "max_runner_seconds": 7200}
    assert longest_call({"execution_limits": limits}) == 1800  # linear: one phase
    two = graph(role("a", "s"), role("b", "s"))
    assert longest_call({"execution_limits": limits, "workflow_graph": two}) == 3600  # Codex 2nd: the session adds up
    assert longest_call({"execution_limits": dict(limits, session_timeout_seconds=2400), "workflow_graph": two}) == 2400
    # Codex 3rd: a short session limit, but a role the session's answer left out runs alone for its own
    assert longest_call({"execution_limits": dict(limits, session_timeout_seconds=600), "workflow_graph": two}) == 1800
    assert longest_call({"execution_limits": dict(limits, max_runner_seconds=3000), "workflow_graph": two}) == 3000
    mixed = graph(role("a", timeout=600), role("b", "s", timeout=300), role("c", "s", timeout=9000))
    assert longest_call({"execution_limits": limits, "workflow_graph": mixed}) == 2100
    assert longest_call({"execution_limits": {}}) == 0
    # Codex 4th: a drift check's call keeps its own 900 seconds, not under the task's AI time
    short = {"phase_timeout_seconds": 60, "max_runner_seconds": 300}
    assert longest_call({"execution_limits": short}) == 60
    assert longest_call({"execution_limits": short}, drift=True) == 900
    assert longest_call({"execution_limits": limits, "workflow_graph": two}, drift=True) == 3600


def test_a_cap_in_another_currency_shows_no_spending(web, monkeypatch):
    from agent_dev.adapters import ready_run_spend, ready_run_web

    _web, runtime = web
    monkeypatch.setattr(ready_run_spend, "since_start", lambda *a: {"spent": 1300.0})
    started = {"started_at": runtime.store.clock(), "currency": "USD"}
    assert ready_run_web._used(runtime.store, {"spend": started}) == 1300.0  # the plan's cap is USD
    assert ready_run_web._used(runtime.store, {"spend": dict(started, currency="KRW")}) is None


def test_the_panel_in_a_real_browser(tmp_path, monkeypatch):
    import os
    import shutil
    import subprocess
    import threading
    from pathlib import Path

    import trust_helper
    from conftest import browser_timeout

    from agent_dev.ui.studio_server import make_server

    module = os.environ.get("AGENT_DEV_TEST_PLAYWRIGHT_MODULE")
    executable = os.environ.get("AGENT_DEV_TEST_BROWSER_EXECUTABLE")
    if not module or not executable or not shutil.which("node"):
        pytest.skip("Opt in to installed Playwright/browser; no installation.")
    monkeypatch.setenv("DEVROSTER_HOME", str(tmp_path / "app-home"))
    runtime = plan_runtime(tmp_path, tasks=("A", "B"))
    trust_helper.trust(runtime.root)
    shots = tmp_path / "shots"
    shots.mkdir()
    server = make_server(runtime.root, port=0)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        result = subprocess.run(
            ["node", str(Path(__file__).with_name("ready_run_browser.cjs")), module, executable,
             f"http://127.0.0.1:{server.server_port}", str(shots)],
            capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=browser_timeout(240), check=False,
        )  # fmt: skip
        assert result.returncode == 0, result.stdout + result.stderr
    finally:
        server.shutdown()
        server.studio.close()
        server.server_close()
        thread.join(timeout=5)
