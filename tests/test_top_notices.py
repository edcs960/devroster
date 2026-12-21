"""T-182 ③c: the app start's upgrade notices (D45) and moved screen ports (D47) on top of the screens."""

import http.client
import json
import os
import shutil
import subprocess
import threading
import time
from pathlib import Path
from types import SimpleNamespace

import pytest
from conftest import browser_timeout

from agent_dev import app
from agent_dev.adapters.project_setup import ProjectSetup
from agent_dev.core import ui_ports
from agent_dev.ui import session


class _Anonymous(http.client.HTTPConnection):
    session_cookie = False  # conftest.py gives every other local request the session cookie


@pytest.fixture
def served(tmp_path, monkeypatch):
    from agent_dev.ui.studio_server import make_server

    monkeypatch.setenv("DEVROSTER_HOME", str(tmp_path / "home"))
    server = make_server(tmp_path / "project", 0)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    yield server
    server.shutdown()
    server.studio.close()
    server.server_close()
    thread.join(timeout=5)


def _status(server, kind=http.client.HTTPConnection, headers=None):
    connection = kind("127.0.0.1", server.server_port, timeout=5)
    try:
        connection.request("GET", "/api/app/status", headers=headers or {})
        response = connection.getresponse()
        return response.status, json.loads(response.read())
    finally:
        connection.close()


def test_the_status_carries_the_notices_only_to_a_screen_with_the_session(served):
    status, plain = _status(served)
    assert status == 200 and "notices" not in plain  # nothing to say: no field (the exact answers stay)
    served.studio.notices = (app.UPGRADED, app.OLD_APP)
    status, shown = _status(served)
    assert status == 200 and shown == {**plain, "notices": [app.UPGRADED, app.OLD_APP]}
    status, anonymous = _status(served, _Anonymous)
    assert status == 200 and anonymous == {"can_quit": False}  # D17: only what finding the app needs
    forged = {"Cookie": f"{session.COOKIE_PREFIX}{served.server_port}=not-the-secret"}
    status, guessed = _status(served, _Anonymous, forged)
    assert status == 200 and guessed == {"can_quit": False}


class _Stop(Exception):
    pass


def test_the_app_hands_its_start_notices_to_the_screens(tmp_path, monkeypatch, capsys):
    def stop():
        raise _Stop

    studio = SimpleNamespace(quit=None, instance_secret="", notices=())
    server = SimpleNamespace(server_port=11770, shutdown=lambda: None, studio=studio)
    monkeypatch.setattr(app, "find_instance", lambda: (None, False))
    monkeypatch.setattr(app, "upgrade_notices", lambda unproven=False: ["첫 줄", "둘째 줄"])
    monkeypatch.setattr(app, "make_server", lambda root, port: server)
    monkeypatch.setattr(app, "record_instance", lambda port: "s" * 43)
    shown = []
    monkeypatch.setattr(app, "upgrade_shown", lambda: shown.append(studio.notices == ("첫 줄", "둘째 줄")))
    # Stop right after the notices are handed over (the next step starts the messenger listener).
    studio.setup = SimpleNamespace(features=SimpleNamespace(messenger=SimpleNamespace(autostart=stop)))
    with pytest.raises(_Stop):
        app.main(["--root", str(tmp_path), "--no-browser"])
    assert studio.notices == ("첫 줄", "둘째 줄")
    said = []
    deadline = time.monotonic() + 10
    while len(said) < 2 and time.monotonic() < deadline:  # written by the app's writer thread (T-182 ④c3)
        said += capsys.readouterr().out.splitlines()
        time.sleep(0.01)
    assert said[:2] == ["첫 줄", "둘째 줄"]  # the terminal says them too
    assert shown == [True]  # this release's notice counts as shown only once a server has it


def test_reopening_a_running_app_keeps_the_upgrade_notice_for_a_start_that_serves_it(monkeypatch, capsys):
    """A start that only reopens a running app does not mark the notice shown: the running app's
    screens show what it started with, so the next own start still shows this one."""
    monkeypatch.setattr(app, "find_instance", lambda: (("http://127.0.0.1:11770", 1), False))
    monkeypatch.setattr(app, "upgrade_notices", lambda unproven=False: [app.UPGRADED])
    monkeypatch.setattr(app, "upgrade_shown", lambda: pytest.fail("marked shown on a reopen"))
    monkeypatch.setattr(app, "reopen", lambda *args, **kwargs: None)
    app.main(["--no-browser"])
    assert app.UPGRADED in capsys.readouterr().out


def test_a_project_opened_from_the_app_shows_its_start_notices(tmp_path, monkeypatch):
    from agent_dev.app import remember_start
    from agent_dev.ui.workspace_sessions import WorkspaceSessions

    monkeypatch.setenv("DEVROSTER_HOME", str(tmp_path / "home"))
    project, current = tmp_path / "other", tmp_path / "current"
    for folder in (project, current):
        folder.mkdir()
        remember_start(folder, folder)
    made = []

    def factory(configuration, port=0):
        studio = SimpleNamespace(notices=(), close=lambda: None)
        made.append(SimpleNamespace(studio=studio, server_close=lambda: None))
        return made[-1]

    def bind(server, owner=False):
        raise _Stop  # the server got its notices before this; what follows is not what this checks

    sessions = WorkspaceSessions(factory)
    sessions.owner = SimpleNamespace(studio=SimpleNamespace(notices=("첫 줄",)))
    monkeypatch.setattr(sessions, "bind", bind)
    with pytest.raises(_Stop):
        sessions.open(str(project), str(current))
    assert [server.studio.notices for server in made] == [("첫 줄",)]


def test_notices_on_top_of_the_screens_in_a_real_browser(tmp_path, monkeypatch):
    module = os.environ.get("AGENT_DEV_TEST_PLAYWRIGHT_MODULE")
    executable = os.environ.get("AGENT_DEV_TEST_BROWSER_EXECUTABLE")
    if not module or not executable or not shutil.which("node"):
        pytest.skip("Opt in to installed Playwright/browser; no installation.")
    from agent_dev.ui.studio_server import make_server

    monkeypatch.setenv("DEVROSTER_HOME", str(tmp_path / "home"))
    root = tmp_path / "project"
    root.mkdir()
    service = ProjectSetup(root)
    value = service.read()
    monkeypatch.setattr(ui_ports, "valid_saved", lambda ports: True)  # an older version's save
    service.save(dict(value, ports={"setup": 8870, "studio": 8767, "dashboard": 8766}), check_auth=False)
    monkeypatch.undo()
    monkeypatch.setenv("DEVROSTER_HOME", str(tmp_path / "home"))
    assert service.read()["ports_notice"]
    server = make_server(root, 0)
    server.studio.notices = ("업그레이드 안내 첫 줄", "이전 버전 안내 둘째 줄")
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        result = subprocess.run(
            ["node", str(Path(__file__).with_name("top_notices_browser.cjs")), module, executable,
             f"http://127.0.0.1:{server.server_port}"],
            capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=browser_timeout(120), check=False,
        )  # fmt: skip
        assert result.returncode == 0, result.stdout + result.stderr
        assert result.stdout.strip().endswith("ok")
    finally:
        server.shutdown()
        server.studio.close()
        server.server_close()
        thread.join(timeout=5)
