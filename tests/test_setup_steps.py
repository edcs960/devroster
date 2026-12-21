"""T-24 U8 (K17·K18·K19): step saves on /setup and task-based model choice on /ai, in a browser."""

import os
import shutil
import subprocess
import threading
from pathlib import Path

import pytest
import trust_helper
from conftest import browser_timeout
from test_reusable_workspace import approved, workspace  # noqa: F401 -- pytest fixture


def test_step_saves_and_ai_routing_in_a_real_browser(workspace, tmp_path, monkeypatch):  # noqa: F811
    from agent_dev.ui.studio_server import make_server

    module = os.environ.get("AGENT_DEV_TEST_PLAYWRIGHT_MODULE")
    executable = os.environ.get("AGENT_DEV_TEST_BROWSER_EXECUTABLE")
    if not module or not executable or not shutil.which("node"):
        pytest.skip("Opt in to installed Playwright/browser; no installation.")
    monkeypatch.setenv("DEVROSTER_HOME", str(tmp_path / "app-home"))

    trust_helper.trust(workspace)
    approved(workspace)
    server = make_server(workspace, port=0)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        result = subprocess.run(
            ["node", str(Path(__file__).with_name("setup_steps_browser.cjs")), module, executable,
             f"http://127.0.0.1:{server.server_port}"],
            capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=browser_timeout(), check=False,
        )  # fmt: skip
        assert result.returncode == 0, result.stdout + result.stderr
    finally:
        server.shutdown()
        server.studio.close()
        server.server_close()
        thread.join(timeout=5)
