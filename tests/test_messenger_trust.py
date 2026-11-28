"""The Slack listener reads a project's channel with this computer's token only for a folder whose
settings are trusted here, and stops when that trust goes away (T-58, D3)."""

import json
import shutil
import threading
import time
from typing import ClassVar

import pytest
import trust_helper

from agent_dev.adapters import messenger, trust_outside, workspace_trust
from agent_dev.adapters.workflow_runtime import WorkflowRuntime
from agent_dev.domain.errors import DomainError, ErrorCode
from agent_dev.ui.messenger_server import MessengerWeb

CHANNEL, USER = "C0DEVROST1", "U0DEVROST1"
SETTINGS = {"enabled": True, "channel_id": CHANNEL, "allowed_user_ids": [USER], "allowed_bot_ids": []}


class Slack:
    def __init__(self):
        self.calls = 0

    def history(self, channel, oldest, limit=50):
        self.calls += 1
        return []

    def post(self, channel, text, thread_ts=None):
        self.calls += 1


class Socket:
    made: ClassVar[list] = []

    def __init__(self, token, channel, wake, stop, report):
        Socket.made.append(self)
        self.stop, self.ended = stop, threading.Event()

    def run(self):
        self.stop.wait(20)
        self.ended.set()


@pytest.fixture
def socket(monkeypatch):
    from agent_dev.adapters import slack_socket

    Socket.made = []
    monkeypatch.setattr(slack_socket, "SocketMode", Socket)
    real = messenger.CredentialStore.shared_entry
    monkeypatch.setattr(
        messenger.CredentialStore, "shared_entry",
        staticmethod(lambda name: dict(real(name), SLACK_APP_TOKEN="xapp-fixture", SLACK_BOT_TOKEN="xoxb-fixture")),
    )  # fmt: skip
    return Socket


def made_here(tmp_path, **extra):
    root = tmp_path / "app"
    (root / "config").mkdir(parents=True)
    (root / "config/runtime.json").write_text(json.dumps({"orchestrator_v2": {}}), encoding="utf-8")
    WorkflowRuntime(root).store.register_project("P", "Project", {})
    messenger.save_settings(root, dict(SETTINGS, **extra))
    return root


def cloned(tmp_path, **extra):
    clone = tmp_path / "clone"
    shutil.copytree(made_here(tmp_path, **extra), clone)
    assert workspace_trust.status(clone)["needs_trust"] and not workspace_trust.is_trusted(clone)
    return clone


def listener(root, slack):
    return messenger.MessengerListener(root, client_factory=lambda: slack, clock=time.time)


def test_untrusted_poll_makes_no_slack_call_and_stops(tmp_path):
    slack = Slack()
    app = listener(cloned(tmp_path), slack)
    assert app.poll_once() == {"skipped": "trust_required"}
    assert slack.calls == 0 and app._stop.is_set()
    assert "설정 신뢰" in app.state()["last_error"]


def test_start_and_run_refuse_before_any_thread_or_socket(tmp_path, socket):
    app = listener(cloned(tmp_path, socket_mode=True), Slack())
    for call in (app.start, app.run):
        with pytest.raises(DomainError) as raised:
            call()
        assert raised.value.code == ErrorCode.APPROVAL_REQUIRED
    assert not app.running and socket.made == []


def test_terminal_listen_refuses(tmp_path, socket):
    from types import SimpleNamespace

    clone = cloned(tmp_path)
    with pytest.raises(DomainError) as raised:
        messenger.run_cli(SimpleNamespace(root=clone, action="listen"))
    assert raised.value.code == ErrorCode.APPROVAL_REQUIRED and socket.made == []


def test_app_start_does_not_start_an_untrusted_listener(tmp_path, socket):
    web = MessengerWeb(cloned(tmp_path))
    web.autostart()
    assert web.listener is None or not web.listener.running
    status = messenger.status(web.root, web.listener)
    assert status["trust_required"] is True and "시작하지 않았습니다" in status["last_error"]
    with pytest.raises(DomainError) as raised:
        web.post("listener", {"action": "start"})
    assert raised.value.code == ErrorCode.APPROVAL_REQUIRED


def test_trusted_listener_runs_and_stops_itself_when_the_pin_breaks(tmp_path, socket):
    clone = cloned(tmp_path, socket_mode=True)
    trust_helper.trust(clone)
    slack = Slack()
    app = listener(clone, slack)
    app.start()
    deadline = time.time() + 5
    while not app.state().get("cursor") and time.time() < deadline:
        time.sleep(0.02)
    assert app.running and len(socket.made) == 1
    path = trust_outside.messenger_path(clone)
    value = json.loads(path.read_text(encoding="utf-8"))
    value["slack"]["channel_id"] = "C0OTHER001"  # changed outside DevRoster
    path.write_text(json.dumps(value), encoding="utf-8")
    calls = slack.calls
    app._wake.set()
    app._thread.join(5)
    assert not app.running and socket.made[0].ended.wait(5)
    assert slack.calls == calls
    state = app.state()
    assert state.get("owner") == "" and state["socket"]["state"] == "off"
    assert messenger.status(clone, app)["trust_required"] is True


def test_save_and_restart_leaves_an_untrusted_listener_stopped(tmp_path, socket):
    clone = cloned(tmp_path)
    trust_helper.trust(clone)
    web = MessengerWeb(clone)
    web._listener().client_factory = Slack
    web.post("listener", {"action": "start"})
    assert web.listener.running
    path = trust_outside.messenger_path(clone)
    value = json.loads(path.read_text(encoding="utf-8"))
    value["slack"]["prefix"] = "x"
    path.write_text(json.dumps(value), encoding="utf-8")  # trust lost
    status = web.post("save", {"settings": dict(SETTINGS, socket_mode=True)})
    assert not web.listener.running and status["trust_required"] is True and socket.made == []
    web.close()


def test_trusted_folder_polls_normally(tmp_path):
    root = made_here(tmp_path)
    slack = Slack()
    app = listener(root, slack)
    assert "started" in app.poll_once()
    assert app.poll_once() == {"handled": 0} and slack.calls == 1
    assert messenger.status(root)["trust_required"] is False


@pytest.mark.parametrize("change", ["disabled", "damaged"])
def test_a_switched_off_or_damaged_file_still_stops_the_listener(tmp_path, change):
    clone = cloned(tmp_path)
    trust_helper.trust(clone)
    slack = Slack()
    app = listener(clone, slack)
    assert "started" in app.poll_once()
    path = trust_outside.messenger_path(clone)
    if change == "disabled":
        value = json.loads(path.read_text(encoding="utf-8"))
        value["slack"]["enabled"] = False
        path.write_text(json.dumps(value), encoding="utf-8")
    else:
        path.write_text("{damaged", encoding="utf-8")
    assert app.poll_once() == {"skipped": "trust_required"} and app._stop.is_set()
