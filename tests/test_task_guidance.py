"""T-24 U3 (K3·K4): one state wording, group and next action for every screen."""

import json

import trust_helper
from conftest import browser_timeout
from test_reusable_workspace import approved, workspace  # noqa: F401 -- pytest fixture

from agent_dev.adapters import task_guidance
from agent_dev.adapters.task_guidance import guidance
from agent_dev.adapters.task_queries import TaskQueries
from agent_dev.domain.status import STATE_GROUP, STATE_LABEL
from agent_dev.domain.usage_report import STATE_GROUPS


def run(state, fact=None, enabled=True, prepared=False):
    return guidance({"id": "T+한", "state": state}, fact, execution_enabled=enabled, preparation_mode=prepared)


def test_one_wording_and_group_for_every_state():
    assert STATE_GROUPS is STATE_GROUP  # the usage report's contract is the shared one
    for state in STATE_LABEL:
        result = run(state)
        assert result["label"] == STATE_LABEL[state] and result["group"] == STATE_GROUP[state]
        assert result["next"]["href"].startswith(("/agent?", "/workflows?"))


def test_next_action_rules():
    assert run("ready")["next"]["id"] == "task.run"
    assert run("waiting_for_capacity")["next"]["id"] == "task.resume"
    assert run("verifying")["next"]["id"] == "task.verify"
    assert run("blocked")["next"]["id"] == "task.explain"
    # A step waiting for a person is a step approval, not an error.
    rejected = run("blocked", {"gate": "design", "rejected": True})["next"]
    assert rejected["id"] == "task.explain" and "반려" in rejected["note"]  # rejection wins over waiting approvals
    gate = run("blocked", {"gate": "design"})["next"]
    assert gate["id"] == "step-approval" and gate["href"] == "/agent?task=T%2B%ED%95%9C&panel=steps"
    # Execution off or preparation mode: run and resume both explain why, with the way out.
    for state in ("ready", "waiting_for_capacity"):
        off = run(state, enabled=False)["next"]
        assert off["id"] == "task.explain" and "refactor configure execute" in off["note"]
        prep = run(state, prepared=True)["next"]
        assert prep["id"] == "task.explain" and "준비 모드" in prep["note"]
    assert run("completed")["next"]["id"] == "task.show"
    assert run("unknown-state")["next"]["id"] == "task.show"


def test_publish_review_and_complete_follow_every_required_repository():
    two = {"required": ["api", "web"], "published": {}, "module": "web"}
    first = run("pr_ready", two)["next"]
    assert first["id"] == "task.publish" and first["fields"] == {"repository": "api"}
    assert "repository=api" in first["href"]
    half = dict(two, published={"api": "P1"})
    assert run("pr_ready", half)["next"]["fields"] == {"repository": "web"}  # not review yet
    done = dict(two, published={"api": "P1", "web": "P2"})
    assert run("pr_ready", done)["next"]["id"] == "task.review"
    complete = run("user_review", done)["next"]
    assert complete["id"] == "task.complete" and complete["fields"]["publish_id"] in {"P1", "P2"}
    # Without a snapshot list the handoff module is the one to publish.
    assert run("pr_ready", {"module": "web", "published": {}})["next"]["fields"] == {"repository": "web"}
    # Publishing is only allowed from pr_ready: a review missing a record explains instead.
    for fact in ({"module": "web", "published": {}}, half):
        assert run("user_review", fact)["next"]["id"] == "task.explain"


def test_lists_load_facts_without_per_row_queries(workspace, monkeypatch):  # noqa: F811
    runtime = approved(workspace)
    runtime.store.create_plan("EXAMPLE", "PLAN2", "D", 1, [{"id": f"T{i}", "title": f"Task {i}", "system_name": "Example"} for i in range(40)])
    runtime.store.approve("plan", "PLAN2", 1, "user")
    counts = []
    for limit in (2, 40):
        queries = TaskQueries(workspace)
        calls = []
        real = queries.db.rows
        monkeypatch.setattr(queries.db, "rows", lambda sql, params=(), _real=real, _calls=calls: (_calls.append(sql), _real(sql, params))[1])
        result = queries.tasks(limit)
        assert len(result["tasks"]) == limit and all("next" in row for row in result["tasks"])
        counts.append(len(calls))
    assert counts[0] == counts[1], counts
    assert sum(result["group_counts"].values()) == result["total"]


def test_home_and_work_room_agree(workspace, monkeypatch):  # noqa: F811
    from agent_dev.ui.journey_server import JourneyWeb

    approved(workspace)
    listed = {row["id"]: row for row in TaskQueries(workspace).tasks(100)["tasks"]}
    home = JourneyWeb(workspace)._home_bootstrap({"project_id": "EXAMPLE"})
    for row in home["tasks_in_progress"]:
        assert row["next"] == listed[row["id"]]["next"], row["id"]
    assert home["primary_action"]["href"] == listed[home["current_task"]["id"]]["next"]["href"]


def test_gates_keep_passed_and_add_label_and_verdict(workspace):  # noqa: F811
    runtime = approved(workspace)
    db = runtime.store.db
    with db.transaction() as sql:
        sql.execute("INSERT INTO verification_runs(id,task_id,state,policy_digest,created_at) VALUES('V','T','failed','d',1)")
        sql.execute("INSERT INTO verification_results(id,run_id,gate,passed,required,exit_code,evidence) VALUES('R','V','unit',0,1,1,'x')")
    gates = TaskQueries(workspace).explain("T")["gates"]
    assert gates[0]["passed"] == 0 and gates[0]["verdict"] == "fail" and gates[0]["label"] == "단위 테스트"
    assert TaskQueries(workspace).explain("T")["guidance"]["next"]["id"]
    assert json.dumps(gates)
    assert task_guidance.link("/x", a="b c") == "/x?a=b+c"


def test_home_and_work_room_in_a_real_browser(workspace, tmp_path, monkeypatch):  # noqa: F811
    import os
    import shutil
    import subprocess
    import threading
    from pathlib import Path

    import pytest

    from agent_dev.ui.studio_server import make_server

    module = os.environ.get("AGENT_DEV_TEST_PLAYWRIGHT_MODULE")
    executable = os.environ.get("AGENT_DEV_TEST_BROWSER_EXECUTABLE")
    if not module or not executable or not shutil.which("node"):
        pytest.skip("Opt in to installed Playwright/browser; no installation.")
    monkeypatch.setenv("DEVROSTER_HOME", str(tmp_path / "app-home"))

    trust_helper.trust(workspace)
    runtime = approved(workspace)
    runtime.store.create_plan("EXAMPLE", "PLAN2", "D", 1, [{"id": f"E{i}", "title": f"Ended {i}", "system_name": "Example"} for i in range(2)])
    runtime.store.approve("plan", "PLAN2", 1, "user")
    with runtime.store.db.transaction() as sql:
        sql.execute("UPDATE tasks SET state='completed' WHERE id='E0'")
        sql.execute("UPDATE tasks SET state='cancelled' WHERE id='E1'")
        sql.execute("INSERT INTO verification_runs(id,task_id,state,policy_digest,created_at) VALUES('V','T','failed','d',1)")
        sql.execute("INSERT INTO verification_results(id,run_id,gate,passed,required,exit_code,evidence) VALUES('R','V','unit',0,1,1,'x')")
    server = make_server(workspace, port=0)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        result = subprocess.run(
            ["node", str(Path(__file__).with_name("task_guidance_browser.cjs")), module, executable,
             f"http://127.0.0.1:{server.server_port}"],
            capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=browser_timeout(180), check=False,
        )  # fmt: skip
        assert result.returncode == 0, result.stdout + result.stderr
    finally:
        server.shutdown()
        server.studio.close()
        server.server_close()
        thread.join(timeout=5)


def test_real_snapshot_and_publish_records_drive_the_publish_step(workspace, monkeypatch):  # noqa: F811
    """Real rows: snapshot publish_required (default true, explicit false), publish records and a
    workflow step waiting for approval, read through the task list with a fixed query count."""
    runtime = approved(workspace)
    db = runtime.store.db
    tasks = [{"id": f"R{i}", "title": f"Review {i}", "system_name": "Example"} for i in range(3)]
    runtime.store.create_plan("EXAMPLE", "PLAN3", "D", 1, tasks)
    runtime.store.approve("plan", "PLAN3", 1, "user")
    for i in range(3):
        resolved = runtime.resolve_snapshot(f"R{i}")
        source = resolved["repositories"]["source"]
        resolved["repositories"] = {"api": dict(source), "docs": dict(source, publish_required=False), "web": dict(source)}
        resolved["repositories"]["api"].pop("publish_required", None)  # default: required
        runtime.store.create_snapshot(f"R{i}", resolved)
    with db.transaction() as sql:
        sql.execute("UPDATE tasks SET state='pr_ready' WHERE id IN ('R0','R1')")
        sql.execute("UPDATE tasks SET state='user_review' WHERE id='R2'")
        sql.execute("UPDATE tasks SET state='blocked' WHERE id='T'")
        for record, task, repository in [("P1", "R1", "api"), ("P2", "R2", "api"), ("P3", "R2", "web")]:
            sql.execute(
                "INSERT INTO publish_records(id,task_id,repository,branch,ci_state,merge_state,idempotency_key) VALUES(?,?,?,'b','passed','merged',?)",
                (record, task, repository, record),
            )
        sql.execute("INSERT INTO workflow_node_runs(task_id,node_id,generation,state,input_digest,result_json,version) VALUES('T','design',0,'awaiting_approval','d','{}',0)")
    queries = TaskQueries(workspace)
    calls = []
    real = queries.db.rows
    monkeypatch.setattr(queries.db, "rows", lambda sql, params=(), _real=real: (calls.append(sql), _real(sql, params))[1])
    rows = {row["id"]: row for row in queries.tasks(100)["tasks"]}
    fact_queries = [sql for sql in calls if "publish_records" in sql or "workflow_node_runs" in sql or "input_snapshots" in sql]
    assert len(fact_queries) == 3, fact_queries
    assert rows["R0"]["next"]["fields"] == {"repository": "api"}  # docs is not required
    assert rows["R1"]["next"]["fields"] == {"repository": "web"}
    assert rows["R2"]["next"]["id"] == "task.complete" and rows["R2"]["next"]["fields"]["publish_id"] in {"P2", "P3"}
    assert rows["T"]["next"]["id"] == "step-approval" and rows["T"]["next"]["href"] == "/agent?task=T&panel=steps"


def test_unreadable_ai_setup_blocks_run_instead_of_looking_ready(workspace, monkeypatch):  # noqa: F811
    from agent_dev.adapters import preparation as module
    from agent_dev.ui.agent_server import AgentWeb

    runtime = approved(workspace)
    with runtime.store.db.transaction() as sql:
        sql.execute("UPDATE tasks SET state='ready' WHERE id='T'")
    assert TaskQueries(workspace).tasks(100)["tasks"][0]["next"]["id"] == "task.run"  # control

    def broken(root):
        raise ValueError("workspace_settings is missing AI fields")

    monkeypatch.setattr(module, "is_preparation", broken)
    listed = TaskQueries(workspace).tasks(100)
    assert listed["preparation_mode"] is True
    row = next(row for row in listed["tasks"] if row["id"] == "T")
    assert row["next"]["id"] == "task.explain" and row["next"]["note"]
    web = AgentWeb(workspace)
    try:
        assert web.get("bootstrap", {})["context"]["preparation_mode"] is True
    finally:
        web.close()
