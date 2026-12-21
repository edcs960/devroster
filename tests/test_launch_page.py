"""The start page and its script (T-182 PR④a: D20, D22 개정 10, D34, D36, D37, D39)."""

import hashlib
import os
import re
import shutil
import subprocess
import urllib.parse
import urllib.request
from importlib.resources import files
from pathlib import Path

import pytest
from conftest import browser_timeout
from launch_client import key_of
from test_web_session import Served, good_cookie

from agent_dev.ui import session
from agent_dev.ui.shared_assets import ASSET_PATHS, LAUNCH_SCRIPT, NAVIGATION_ASSETS

SCRIPT = files("agent_dev.ui").joinpath("assets", "launch.js")


@pytest.fixture
def served(tmp_path, monkeypatch):
    from agent_dev.ui.studio_server import make_server

    monkeypatch.setenv("DEVROSTER_HOME", str(tmp_path / "home"))
    server = Served(make_server(tmp_path / "project", 0))
    yield server
    server.close()


def test_the_start_script_is_served_only_under_its_content_hash(served):
    data = SCRIPT.read_bytes()
    assert LAUNCH_SCRIPT == "/launch-" + hashlib.sha256(data).hexdigest()[:16] + ".js"
    assert NAVIGATION_ASSETS[LAUNCH_SCRIPT] == ("launch.js", "text/javascript") and ASSET_PATHS[LAUNCH_SCRIPT] == "launch.js"
    status, headers, body = served.get(LAUNCH_SCRIPT)  # no cookie, no key: the first tab has neither
    assert status == 200 and body.encode("utf-8") == data and headers["Content-Type"].startswith("text/javascript")
    keyed = {session.TAB_HEADER: session.tab_for(served.port)}
    # Not listed: refused at the gate without this tab's key (D22), and no server answers it.
    assert served.get("/launch.js")[0] == 403 and served.get("/launch.js", cookie=good_cookie())[0] == 403
    assert served.get("/launch.js", cookie=good_cookie(), headers=keyed)[0] == 404
    for other in ("/launch-0123456789abcdef.js", "/launch-.js", LAUNCH_SCRIPT.replace(".js", "0.js")):
        # D22·5.4: a start script under another hash is not here, with or without a session.
        for cookie, headers in ((None, None), (good_cookie(), None), (good_cookie(), keyed)):
            assert served.get(other, cookie=cookie, headers=headers)[0] == 404, other


def _servers(root):
    from agent_dev.ui import dashboard, local_web, setup_server, studio_server
    from agent_dev.ui.navigation_server import NavigationWeb

    yield "studio", studio_server.make_server(root / "a", 0)
    yield "setup", setup_server.make_server(root / "b", 0)
    yield "dashboard", dashboard.make_server(root / "c", 0)
    yield "local_web", local_web.make_server(NavigationWeb(root / "d"), 0)


def test_every_screen_server_serves_the_start_page_and_script_without_a_session(tmp_path, monkeypatch):
    """D22 개정 10: the first tab has neither cookie nor key, whichever server printed the address."""
    monkeypatch.setenv("DEVROSTER_HOME", str(tmp_path / "home"))
    data = SCRIPT.read_bytes()
    for name, instance in _servers(tmp_path):
        server = Served(instance)
        try:
            status, _headers, body = server.get(LAUNCH_SCRIPT)
            assert status == 200 and body.encode("utf-8") == data, name
            assert server.get("/launch-0123456789abcdef.js")[0] == 404, name  # 5.4: another hash
            status, headers, body = server.get("/launch?n=0&next=%2F")
            assert status == 200 and LAUNCH_SCRIPT in body, name
            assert headers["Cross-Origin-Opener-Policy"] == "noopener-allow-popups", name
        finally:
            server.close()


def test_every_response_writer_sends_coop(tmp_path, monkeypatch):
    """D20 ②: the four writers (responses.send, WorkflowWeb.send, the dashboard's, screen_gate.send)."""
    from agent_dev.ui import dashboard, studio_server

    monkeypatch.setenv("DEVROSTER_HOME", str(tmp_path / "home"))
    studio = Served(studio_server.make_server(tmp_path / "s", 0))
    board = Served(dashboard.make_server(tmp_path / "d", 0))
    try:
        for server, path, cookie in (
            (studio, "/setup", good_cookie()),
            (studio, "/workflows", good_cookie()),
            (studio, "/api/studio/bootstrap", good_cookie()),
            (studio, "/setup", None),
            (board, "/dashboard", good_cookie()),
            (board, "/api/tasks", None),
        ):
            status, headers, _body = server.get(path, cookie=cookie)
            assert status < 500 and headers["Cross-Origin-Opener-Policy"] == "same-origin", path
    finally:
        studio.close()
        board.close()


def test_the_start_script_keeps_the_key_out_of_everything_but_its_post():
    """Read by eye in review; kept here so a later edit cannot quietly break the order (D36 ⑦, D39 ①)."""
    text = SCRIPT.read_text(encoding="utf-8")
    order = [
        text.index("window.name = ''"),
        text.index("history.replaceState"),
        text.index("history.length !== 1 || window.opener !== null || window.top !== window"),
        text.index("say(pasted ? PASTED : NOT_FRESH)"),
        text.index("getRegistrations()"),
        text.index("fetch('/launch/redeem'"),
        text.index("localStorage.removeItem(NAME)"),
        text.index("sessionStorage.setItem(NAME, data.tab)"),
        text.index("location.replace(data.next)"),
    ]
    assert order == sorted(order)
    assert not re.search(r"localStorage\.setItem|postMessage|window\.open\(|\.name\s*=\s*[^'\s]", text)
    assert "devroster-tab" in text and "'devroster-tab'" in (files("agent_dev.ui").joinpath("assets", "session.js").read_text(encoding="utf-8"))


def test_the_start_page_loads_nothing_but_the_start_script(served):
    _status, _headers, body = served.get("/launch?n=1&next=%2Fsetup")
    assert body.count("<script") == 1
    assert re.search(r'<script src="/launch-[0-9a-f]{16}\.js" integrity="sha256-[A-Za-z0-9+/=]+" defer></script>', body)
    assert LAUNCH_SCRIPT in body and "/session.js" not in body
    assert "<meta http-equiv" not in body and "style=" not in body
    assert 'id="launch-message"' in body and "DevRoster를 열지 못했습니다" in body


def test_the_opener_file_points_at_the_start_address(monkeypatch):
    import html

    monkeypatch.setattr(session, "_wsl", lambda: False)
    opened = []
    session.open_in_browser("http://127.0.0.1:9", "/agent", opener=lambda target: opened.append(target) or True)
    file = Path(urllib.request.url2pathname(urllib.parse.urlsplit(opened[0]).path))
    address = html.unescape(re.search(r'url=([^"]+)"', file.read_text(encoding="utf-8")).group(1))
    assert address.startswith("http://127.0.0.1:9/launch?n=") and "next=%2Fagent#k=" in address
    assert session.pending(key_of(address))


def test_the_start_page_in_a_real_browser(tmp_path, monkeypatch):
    from agent_dev.ui.studio_server import make_server

    module = os.environ.get("AGENT_DEV_TEST_PLAYWRIGHT_MODULE")
    executable = os.environ.get("AGENT_DEV_TEST_BROWSER_EXECUTABLE")
    if not shutil.which("node") or not module or not executable:
        pytest.skip("Opt in with an installed Playwright module and browser executable; no auto install.")
    if not Path(module).exists() or not Path(executable).is_file():
        pytest.skip("Configured optional browser or Playwright module is unavailable.")
    monkeypatch.setenv("DEVROSTER_HOME", str(tmp_path / "home"))
    first, second = Served(make_server(tmp_path / "one", 0)), Served(make_server(tmp_path / "two", 0))
    try:
        # opened, failing, controlled, framed, pasted, worker, poisoned, second, newTab (launch_page_browser.cjs)
        addresses = [session.launch_url(first.base, "/setup") for _ in range(9)]
        # These browsers must earn their cookie and tab key: no preload file, only what node needs.
        environment = {
            key: value for key, value in os.environ.items()
            if key in {"PATH", "HOME", "TMPDIR", "LANG", "NODE_OPTIONS"} or key.startswith("DEVROSTER_TEST_BROWSER_SLOT")
        }  # the preload file stays (browser slots); without DEVROSTER_TEST_SESSION it gives no cookie or key
        result = subprocess.run(
            ["node", str(Path(__file__).with_name("launch_page_browser.cjs")), first.base, second.base, *addresses, module, executable],
            check=False,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=browser_timeout(90),
            env=environment,
        )
        assert result.returncode == 0, result.stdout + result.stderr
        used = [not session.pending(key_of(address)) for address in addresses]
        # refused tabs, frames and a start script that did not run left their keys unused
        assert used == [True, True, False, False, True, True, False, True, True]
    finally:
        first.close()
        second.close()
