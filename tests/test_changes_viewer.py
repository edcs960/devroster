"""T-24 U5 (K9): /traceability can show one task's evidence without changing coverage."""

import pytest
import trust_helper
from conftest import browser_timeout
from test_project_journey import actual_run, prepared, workspace  # noqa: F401 -- pytest fixture

from agent_dev.adapters import traceability
from agent_dev.domain.errors import DomainError


def test_link_task_filter_narrows_links_only(workspace):  # noqa: F811
    first, result = prepared(workspace)
    run_id, task_id = actual_run(workspace, first)
    _root, repo, _source, target = workspace
    link = traceability.create_link(repo.db, {
        "import_id": result["import_id"], "requirement_id": "REQ-001", "kind": "test", "target_ref": target,
        "task_id": task_id, "module_id": "backend", "criteria_ids": ["REQ-001:AC-01"],
        "verification_run_id": run_id, "request_id": "LINK-T", "expected_version": 0,
    })  # fmt: skip
    whole = traceability.query(repo.db, {"import_id": result["import_id"]})
    mine = traceability.query(repo.db, {"import_id": result["import_id"], "link_task_id": task_id})
    assert link["id"] in [row["id"] for row in mine["links"]]
    assert all(row["task_id"] == task_id for row in mine["links"])
    assert len(mine["links"]) < len(whole["links"]) or all(row["task_id"] == task_id for row in whole["links"])
    # Requirement states and coverage keep the whole scope (the filter only narrows the list).
    assert mine["coverage"] == whole["coverage"]
    assert [r["requirement_id"] for r in mine["requirements"]] == [r["requirement_id"] for r in whole["requirements"]]
    assert mine["link_task_id"] == task_id
    other = next(t["id"] for t in first["selection"]["tasks"] if t["id"] != task_id)
    theirs = traceability.query(repo.db, {"import_id": result["import_id"], "link_task_id": other})
    assert all(row["task_id"] == other for row in theirs["links"]) and link["id"] not in [row["id"] for row in theirs["links"]]
    assert theirs["coverage"] == whole["coverage"]
    with pytest.raises(DomainError):
        traceability.query(repo.db, {"import_id": result["import_id"], "link_task_id": "NOT-A-TASK"})
    # The link editor's own task filter (verification runs) is unchanged.
    editor = traceability.query(repo.db, {"import_id": result["import_id"], "task_id": task_id})
    assert any(run["id"] == run_id for run in editor["runs"])


def test_source_viewer_badge_and_tabs_in_a_real_browser(tmp_path, monkeypatch):
    import os
    import shutil
    import subprocess
    import threading
    from pathlib import Path

    from test_reusable_workspace import workspace as reusable

    from agent_dev.ui.studio_server import make_server

    module = os.environ.get("AGENT_DEV_TEST_PLAYWRIGHT_MODULE")
    executable = os.environ.get("AGENT_DEV_TEST_BROWSER_EXECUTABLE")
    if not module or not executable or not shutil.which("node"):
        pytest.skip("Opt in to installed Playwright/browser; no installation.")
    root = reusable.__wrapped__(tmp_path)  # pyright: ignore[reportAttributeAccessIssue]
    monkeypatch.setenv("DEVROSTER_HOME", str(tmp_path / "app-home"))

    trust_helper.trust(root)
    server = make_server(root, port=0)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        result = subprocess.run(
            ["node", str(Path(__file__).with_name("source_viewer_browser.cjs")), module, executable,
             f"http://127.0.0.1:{server.server_port}"],
            capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=browser_timeout(180), check=False,
        )  # fmt: skip
        assert result.returncode == 0, result.stdout + result.stderr
    finally:
        server.shutdown()
        server.studio.close()
        server.server_close()
        thread.join(timeout=5)


def test_task_filter_keeps_other_cursors_on_the_whole_scope(monkeypatch):
    calls = []
    monkeypatch.setattr(traceability, "_query", lambda db, params: (calls.append(dict(params)), {"links": [], "next_cursor": None})[1])
    traceability.query(None, {"import_id": "I", "link_task_id": "T", "cursor": "L", "requirements_cursor": "R", "tasks_cursor": "K", "runs_cursor": "U"})
    narrowed, whole = calls
    assert narrowed["link_task_id"] == "T" and narrowed["cursor"] == "L"
    assert not {"requirements_cursor", "tasks_cursor", "runs_cursor"} & set(narrowed)
    assert "link_task_id" not in whole and "cursor" not in whole
    assert (whole["requirements_cursor"], whole["tasks_cursor"], whole["runs_cursor"]) == ("R", "K", "U")
