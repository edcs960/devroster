"""/deliverables in a real browser (T-13 4/5). Opt in with the Playwright module and a browser."""

import os
import shutil
import subprocess
import threading
from pathlib import Path

import pytest
from conftest import browser_timeout
from test_deliverable_drafts import Fake, ready, wait
from test_project_journey import workspace  # noqa: F401  (pytest fixture)

from agent_dev.adapters.studio_store import StudioStore
from agent_dev.domain import deliverables as rules
from agent_dev.ui.deliverables_server import DeliverablesWeb
from agent_dev.ui.local_web import make_server

HOSTILE = '</textarea><img src=x onerror="window.__xss=1"><script>window.__xss=2</script>'


def test_deliverables_page_in_a_browser(workspace):  # noqa: F811
    module = os.environ.get("AGENT_DEV_TEST_PLAYWRIGHT_MODULE")
    executable = os.environ.get("AGENT_DEV_TEST_BROWSER_EXECUTABLE")
    if not module or not executable or not shutil.which("node"):
        pytest.skip("Opt in to installed Playwright/browser; no installation.")
    fake = Fake({"content": "## 개요\n" + HOSTILE, "checks": [HOSTILE]})
    drafts, import_id = ready(workspace, fake)
    assert wait(drafts, drafts.start(import_id, rules.DATA_MIGRATION))["state"] == "done"
    drafts.close()
    with StudioStore(workspace[0]).transaction() as db:
        db.execute("UPDATE projects SET title=? WHERE id='STUDIO-001'", ("메모 " + HOSTILE,))
    web = DeliverablesWeb(workspace[0], generator=fake, ai_settings=False)
    server = make_server(web)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        result = subprocess.run(
            [
                "node",
                str(Path(__file__).with_name("deliverables_browser.cjs")),
                module,
                executable,
                f"http://127.0.0.1:{server.server_address[1]}",
                os.environ.get("AGENT_DEV_TEST_SCREENSHOTS", ""),
            ],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=browser_timeout(120),
            check=False,
        )
        assert result.returncode == 0, result.stdout + result.stderr
    finally:
        server.shutdown()
        server.server_close()
        web.close()
        thread.join(timeout=5)
