"""T-24 U4 (K5·K6): the pinned Workflow version in execution state, and step approval routing."""

import json

import pytest
import trust_helper
from conftest import browser_timeout
from test_reusable_workspace import approved, workspace  # noqa: F401 -- pytest fixture
from test_workflow_dag import Passing, branch, prepare

from agent_dev.adapters.workflow_definitions import WorkflowDefinitions
from agent_dev.domain.content import digest
from agent_dev.domain.errors import DomainError, ErrorCode
from agent_dev.domain.workflow_graph import normalize

pytest_plugins = ["test_workflow_runtime"]


def _awaiting(runtime):
    prepare(runtime, branch(), {"workstreams": ["frontend"]})
    runtime.execute("DAG", "first", runner=Passing())
    return WorkflowDefinitions(runtime=runtime)


def test_legacy_flow_has_no_saved_version(runtime):
    state = WorkflowDefinitions(runtime=runtime).execution_state("T")
    assert state["legacy"] is True and state["workflow"] is None
    assert state["state_label"] and state["document"]["nodes"]


def test_directly_given_graph_reports_missing_version_parts(runtime):
    state = _awaiting(runtime).execution_state("DAG")
    assert state["legacy"] is False
    assert state["workflow"] == {"id": None, "version": None, "digest": None}
    assert state["nodes"]["human"]["state"] == "awaiting_approval"
    assert state["state"] == "blocked" and state["state_label"] == "차단됨"


def test_saved_workflow_version_is_reported(runtime):
    graph = normalize(branch(), modules={"source"}, gates={"unit"})
    profile = json.loads(runtime.store.db.rows("SELECT content_json FROM project_profile_versions ORDER BY version DESC LIMIT 1")[0]["content_json"])
    profile["workflow"] = {"id": "dag", "version": 3, "digest": digest(graph), "document": branch()}
    profile["allowed_paths"] = ["source.txt"]
    runtime.store.revise_profile("P", profile, 0)
    runtime.store.create_plan("P", "PLAN2", "D", 1, [{"id": "DAG", "title": "Implement", "workstreams": ["frontend"]}])
    runtime.store.approve("plan", "PLAN2", 1, "user")
    runtime.store.create_snapshot("DAG", runtime.resolve_snapshot("DAG"))
    state = WorkflowDefinitions(runtime=runtime).execution_state("DAG")
    assert state["workflow"] == {"id": "dag", "version": 3, "digest": digest(graph)}
    assert "document" not in state["workflow"]  # the graph stays in its own key


def test_approval_records_only_and_server_keeps_the_rules(runtime):
    service = _awaiting(runtime)
    node = service.execution_state("DAG")["nodes"]["human"]
    with pytest.raises(DomainError) as wrong_actor:
        service.approve("DAG", "human", "someone-else", "approved", node["version"])
    assert wrong_actor.value.code == ErrorCode.POLICY_VIOLATION
    service.approve("DAG", "human", "user", "approved", node["version"], "결정 메모")
    after = service.execution_state("DAG")
    assert after["nodes"]["human"]["state"] == "passed" and after["state"] == "blocked"  # no auto-resume (B2)
    with pytest.raises(DomainError) as stale:
        service.approve("DAG", "human", "user", "approved", node["version"])
    assert stale.value.code == ErrorCode.STALE_VERSION


def test_rejected_step_cannot_be_approved_again(runtime):
    service = _awaiting(runtime)
    node = service.execution_state("DAG")["nodes"]["human"]
    service.approve("DAG", "human", "user", "rejected", node["version"])
    after = service.execution_state("DAG")["nodes"]["human"]
    assert after["state"] == "rejected"
    with pytest.raises(DomainError):
        service.approve("DAG", "human", "user", "approved", after["version"])


def two_approvals(gate):
    return {"schema_version": 1, "id": "two", "name": "Two approvals", "nodes": [
        {"id": "plan", "kind": "role", "role_id": "planner"}, {"id": "a1", "kind": "approval", "actor": "user"},
        {"id": "a2", "kind": "approval", "actor": "user"}, {"id": "join", "kind": "merge"},
        {"id": "developer", "kind": "role", "role_id": "developer"}, {"id": "verify", "kind": "verification", "gate_ids": [gate]}],
        "edges": [{"from": "plan", "to": "a1"}, {"from": "plan", "to": "a2"}, {"from": "a1", "to": "join"},
                  {"from": "a2", "to": "join"}, {"from": "join", "to": "developer"}, {"from": "developer", "to": "verify"}]}  # fmt: skip


def _use_graph(runtime, graph):
    profile = json.loads(runtime.store.db.rows("SELECT content_json FROM project_profile_versions ORDER BY version DESC LIMIT 1")[0]["content_json"])
    profile["workflow"] = {"document": graph}
    version = runtime.store.db.rows("SELECT version FROM projects WHERE id='EXAMPLE'")[0]["version"]
    runtime.store.revise_profile("EXAMPLE", profile, version)
    return profile


def test_execution_state_keeps_every_key_cli_and_slack_read(runtime):
    state = _awaiting(runtime).execution_state("DAG")
    # `devroster workflow state` prints this JSON; Slack approval reads nodes[*].state/version.
    assert {"task_id", "state", "generation", "snapshot_digest", "document", "nodes", "artifacts"} <= set(state)
    assert {"state", "version"} <= set(state["nodes"]["human"])
    assert json.loads(json.dumps(state))["workflow"] == state["workflow"]


def _workspace_dag(runtime, task_id, plan_id):
    runtime.store.create_plan("EXAMPLE", plan_id, "D", 1, [{"id": task_id, "title": "Steps " + task_id, "system_name": "Example", "workstreams": ["frontend"]}])
    runtime.store.approve("plan", plan_id, 1, "user")
    runtime.store.create_snapshot(task_id, runtime.resolve_snapshot(task_id))
    runtime.execute(task_id, "first-" + task_id, runner=Passing())


def test_step_approval_in_a_real_browser(workspace, tmp_path, monkeypatch):  # noqa: F811
    import os
    import shutil
    import subprocess
    import threading
    from pathlib import Path

    from agent_dev.ui.studio_server import make_server

    module = os.environ.get("AGENT_DEV_TEST_PLAYWRIGHT_MODULE")
    executable = os.environ.get("AGENT_DEV_TEST_BROWSER_EXECUTABLE")
    if not module or not executable or not shutil.which("node"):
        pytest.skip("Opt in to installed Playwright/browser; no installation.")
    monkeypatch.setenv("DEVROSTER_HOME", str(tmp_path / "app-home"))

    trust_helper.trust(workspace)
    runtime = approved(workspace)
    profile = json.loads(runtime.store.db.rows("SELECT content_json FROM project_profile_versions ORDER BY version DESC LIMIT 1")[0]["content_json"])
    graph = branch()
    for node in graph["nodes"]:
        if node["kind"] == "verification":
            node["gate_ids"] = [profile["verification"]["commands"][0]["name"]]
    profile["workflow"] = {"document": graph}
    version = runtime.store.db.rows("SELECT version FROM projects WHERE id='EXAMPLE'")[0]["version"]
    runtime.store.revise_profile("EXAMPLE", profile, version)
    for index, task_id in enumerate(("DAG", "DAG2", "DAG3", "DAG4", "DAG5", "DAG6", "DAG7", "DAG9", "DAG10")):
        _workspace_dag(runtime, task_id, f"PLAN{index + 2}")
    gate = profile["verification"]["commands"][0]["name"]
    _use_graph(runtime, two_approvals(gate))
    _workspace_dag(runtime, "DAG8", "PLAN20")
    server = make_server(workspace, port=0)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        result = subprocess.run(
            ["node", str(Path(__file__).with_name("step_approval_browser.cjs")), module, executable,
             f"http://127.0.0.1:{server.server_port}"],
            capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=browser_timeout(300), check=False,
        )  # fmt: skip
        assert result.returncode == 0, result.stdout + result.stderr
    finally:
        server.shutdown()
        server.studio.close()
        server.server_close()
        thread.join(timeout=5)


def test_approval_through_the_app_server_needs_the_workflow_token_and_origin(workspace, tmp_path, monkeypatch):  # noqa: F811
    import http.client
    import threading

    from agent_dev.ui.studio_server import make_server

    monkeypatch.setenv("DEVROSTER_HOME", str(tmp_path / "app-home"))

    trust_helper.trust(workspace)
    runtime = approved(workspace)
    profile = json.loads(runtime.store.db.rows("SELECT content_json FROM project_profile_versions ORDER BY version DESC LIMIT 1")[0]["content_json"])
    graph = branch()
    for node in graph["nodes"]:
        if node["kind"] == "verification":
            node["gate_ids"] = [profile["verification"]["commands"][0]["name"]]
    profile["workflow"] = {"document": graph}
    version = runtime.store.db.rows("SELECT version FROM projects WHERE id='EXAMPLE'")[0]["version"]
    runtime.store.revise_profile("EXAMPLE", profile, version)
    _workspace_dag(runtime, "DAG", "PLAN2")
    runtime.store.create_plan("EXAMPLE", "PLAN3", "D", 1, [{"id": "NEW", "title": "Not prepared", "system_name": "Example"}])
    runtime.store.approve("plan", "PLAN3", 1, "user")
    server = make_server(workspace, port=0)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    port = server.server_port
    host = f"127.0.0.1:{port}"

    def call(method, path, body=None, headers=None):
        connection = http.client.HTTPConnection("127.0.0.1", port, timeout=30)
        data = json.dumps(body).encode("utf-8") if body is not None else None
        connection.request(method, path, body=data, headers={"Host": host, **({"Content-Type": "application/json"} if data else {}), **(headers or {})})
        response = connection.getresponse()
        payload = json.loads(response.read().decode("utf-8") or "{}")
        connection.close()
        return response.status, payload

    try:
        _, boot = call("GET", "/api/workflows/bootstrap")
        _, agent = call("GET", "/api/agent/bootstrap")
        # A task without a run record: screens get an empty state, the plain read keeps its error.
        assert call("GET", "/api/workflows/executionstate?task_id=NEW&optional=1") == (200, {"task_id": "NEW", "empty": True})
        assert call("GET", "/api/workflows/executionstate?task_id=NEW")[0] == 400
        _, state = call("GET", "/api/workflows/executionstate?task_id=DAG")
        assert state["workflow"] == {"id": None, "version": None, "digest": None} and state["legacy"] is False
        body = {"task_id": "DAG", "node_id": "human", "actor": "user", "decision": "approved", "expected_version": state["nodes"]["human"]["version"]}
        status, _ = call("POST", "/api/workflows/approve", body, {"X-Workflow-Token": agent["token"]})
        assert status == 403, "the work room's own token is not a Workflow token"
        status, _ = call("POST", "/api/workflows/approve", body, {"X-Workflow-Token": boot["token"], "Origin": "http://evil.example"})
        assert status == 403
        status, result = call("POST", "/api/workflows/approve", body, {"X-Workflow-Token": boot["token"], "Origin": "http://" + host})
        assert status == 200 and result["decision"] == "approved"
        status, _ = call("POST", "/api/workflows/approve", body, {"X-Workflow-Token": boot["token"]})
        assert status == 409, "a second decision on the same version is stale"
    finally:
        server.shutdown()
        server.studio.close()
        server.server_close()
        thread.join(timeout=5)
