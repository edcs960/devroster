"""T-24 U11 (K27): success feedback is a toast on /setup, /ai, /source, /workflows, /review, /wiki and
/changes; warnings, partial results and failures stay on the status line (real browser, opt-in).

The browser script also checks one announcement path per event, focus after the action (mouse and
keyboard), reduced motion and overflow at four widths with a toast shown. /review, /wiki and /changes
answer from fixed replies inside the script; the rest uses this temporary workspace.
"""

import os
import shutil
import subprocess
import threading
from pathlib import Path

import pytest
import trust_helper
from conftest import browser_timeout


def test_success_feedback_is_a_toast_in_a_real_browser(tmp_path, monkeypatch):
    module = os.environ.get("AGENT_DEV_TEST_PLAYWRIGHT_MODULE")
    executable = os.environ.get("AGENT_DEV_TEST_BROWSER_EXECUTABLE")
    if not module or not executable or not shutil.which("node"):
        pytest.skip("Opt in to installed Playwright/browser; no installation.")
    from test_reusable_workspace import workspace as reusable

    from agent_dev.ui.studio_server import make_server

    root = reusable.__wrapped__(tmp_path)  # pyright: ignore[reportAttributeAccessIssue]
    monkeypatch.setenv("DEVROSTER_HOME", str(tmp_path / "app-home"))
    trust_helper.trust(root)
    server = make_server(root, port=0)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        result = subprocess.run(
            ["node", str(Path(__file__).with_name("success_toast_browser.cjs")), module, executable,
             f"http://127.0.0.1:{server.server_port}"],
            capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=browser_timeout(240), check=False,
        )  # fmt: skip
        assert result.returncode == 0, result.stdout + result.stderr
        assert result.stdout.strip().endswith("ok")
    finally:
        server.shutdown()
        server.studio.close()
        server.server_close()
        thread.join(timeout=5)
