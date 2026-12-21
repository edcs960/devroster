"""T-24 U1·U2 (D-28): menu groups by scope, requirement tabs and work-room deep links."""

import os
import shutil
import subprocess
import threading
from pathlib import Path

import pytest
import trust_helper
from conftest import browser_timeout
from test_reusable_workspace import approved, workspace  # noqa: F401 -- pytest fixture

from agent_dev.ui.journey_server import _link
from agent_dev.ui.studio_server import make_server

SPECIAL = "T+한=&3"


def test_links_encode_free_task_ids():
    assert _link("/agent", operation="task.run", task_id="T") == "/agent?operation=task.run&task_id=T"
    assert _link("/workflows", task=SPECIAL) == "/workflows?task=T%2B%ED%95%9C%3D%263"


def test_pages_carry_the_new_groups_and_requirement_tabs():
    assets = Path(__file__).parents[1] / "agent_dev/ui/assets"
    for page in ("traceability", "changes"):
        html = (assets / f"{page}.html").read_text(encoding="utf-8")
        assert '<nav class="local-tabs" aria-label="요구사항">' in html
        assert f'<a href="/{page}" aria-current="page">' in html
    for page in assets.glob("*.html"):
        text = page.read_text(encoding="utf-8")
        assert "설정·자료" not in text and "개발·검토" not in text and "기획·설계" not in text, page.name


def test_menu_and_deep_links_in_a_real_browser(workspace, tmp_path, monkeypatch):  # noqa: F811
    module = os.environ.get("AGENT_DEV_TEST_PLAYWRIGHT_MODULE")
    executable = os.environ.get("AGENT_DEV_TEST_BROWSER_EXECUTABLE")
    if not module or not executable or not shutil.which("node"):
        pytest.skip("Opt in to installed Playwright/browser; no installation.")
    monkeypatch.setenv("DEVROSTER_HOME", str(tmp_path / "app-home"))

    trust_helper.trust(workspace)
    runtime = approved(workspace)
    runtime.store.create_plan("EXAMPLE", "PLAN2", "D", 1, [{"id": "T2", "title": "Second task", "system_name": "Example"}, {"id": SPECIAL, "title": "Special id", "system_name": "Example"}])
    runtime.store.approve("plan", "PLAN2", 1, "user")
    server = make_server(workspace, port=0)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        result = subprocess.run(
            ["node", str(Path(__file__).with_name("ia_navigation_browser.cjs")), module, executable,
             f"http://127.0.0.1:{server.server_port}", SPECIAL],
            capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=browser_timeout(180), check=False,
        )  # fmt: skip
        assert result.returncode == 0, result.stdout + result.stderr
    finally:
        server.shutdown()
        server.studio.close()
        server.server_close()
        thread.join(timeout=5)
