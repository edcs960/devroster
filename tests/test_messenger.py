"""Slack messenger: command parsing, settings, the listener and the settings page."""

import json
import threading
import urllib.error
import urllib.request

import pytest

from agent_dev.adapters import messenger
from agent_dev.adapters.workflow_runtime import WorkflowRuntime
from agent_dev.domain.errors import DomainError, ErrorCode

USER, OTHER, BOT = "U0ALLOWED1", "U0STRANGER", "B0PICKLE01"
CHANNEL = "C0DEVROST1"


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("도움말", {"kind": "help"}),
        ("<@U0BOT0001> help", {"kind": "help"}),
        ("상태", {"kind": "status", "task_id": ""}),
        ("status TASK-001", {"kind": "status", "task_id": "TASK-001"}),
        ("실행 TASK-001", {"kind": "run", "action": "run", "task_id": "TASK-001"}),
        ("resume TASK-001", {"kind": "run", "action": "resume", "task_id": "TASK-001"}),
        ("승인 설계 DESIGN-1 2", {"kind": "approve", "target": "design", "id": "DESIGN-1", "version": 2}),
        ("approve plan PLAN-1", {"kind": "approve", "target": "plan", "id": "PLAN-1"}),
        (
            "승인 단계 TASK-001 approve-analysis",
            {"kind": "approve", "target": "step", "task_id": "TASK-001", "node_id": "approve-analysis"},
        ),
        ("요청 회원 탈퇴\n탈퇴 시 데이터 삭제", {"kind": "request", "title": "회원 탈퇴", "brief": "탈퇴 시 데이터 삭제"}),
        ("요청 로그인 개선", {"kind": "request", "title": "로그인 개선", "brief": "로그인 개선"}),
        ("안녕하세요", {"kind": "unknown"}),
        ("", None),
    ],
)
def test_parse(text, expected):
    assert messenger.parse(text) == expected


def test_parse_rejects_malformed_arguments_and_honors_the_prefix():
    assert messenger.parse("실행")["kind"] == "invalid"
    assert messenger.parse("실행 TASK-001; rm -rf /")["kind"] == "invalid"
    assert messenger.parse("승인 설계 DESIGN-1")["kind"] == "invalid"
    assert messenger.parse("요청")["kind"] == "invalid"
    assert messenger.parse("상태", prefix="devroster") is None
    assert messenger.parse("devroster 상태", prefix="devroster") == {"kind": "status", "task_id": ""}


def test_settings_validation(tmp_path):
    root = tmp_path
    assert messenger.read_settings(root)["commands"]["approve"] is False
    with pytest.raises(DomainError):
        messenger.save_settings(root, {"enabled": True, "channel_id": CHANNEL})  # no allowlist
    with pytest.raises(DomainError):
        messenger.save_settings(root, {"channel_id": "general"})
    with pytest.raises(DomainError):
        messenger.save_settings(root, {"poll_seconds": 5})
    saved = messenger.save_settings(
        root, {"enabled": True, "channel_id": CHANNEL, "allowed_bot_ids": [BOT, BOT]}
    )
    assert saved["allowed_bot_ids"] == [BOT]
    assert messenger.read_settings(root)["enabled"] is True


def test_token_is_stored_privately_and_never_listed(tmp_path):
    with pytest.raises(DomainError):
        messenger.save_token("not-a-token")
    messenger.save_token("xoxb-fixture-secret")
    assert messenger.token_saved()
    assert "xoxb-fixture-secret" not in json.dumps(messenger.status(tmp_path))
    messenger.delete_token()
    assert not messenger.token_saved()


class FakeSlack:
    def __init__(self):
        self.messages, self.posts = [], []

    def history(self, channel, oldest, limit=50):
        assert channel == CHANNEL
        return [m for m in self.messages if float(m["ts"]) > float(oldest)]

    def post(self, channel, text, thread_ts=None):
        self.posts.append((thread_ts, text))
        return {"ok": True}


class FakeConsole:
    def __init__(self):
        self.started, self.rows = [], {}

    def start(self, payload):
        self.started.append(payload)
        self.rows[payload["request_id"]] = {"id": payload["request_id"], "state": "running"}

    def history(self, limit=50):
        return list(self.rows.values())


@pytest.fixture
def workspace(tmp_path):
    root = tmp_path / "app"
    (root / "config").mkdir(parents=True)
    (root / "config/runtime.json").write_text(json.dumps({"orchestrator_v2": {}}), encoding="utf-8")
    WorkflowRuntime(root).store.register_project("P", "Project", {})
    messenger.save_settings(
        root,
        {
            "enabled": True,
            "channel_id": CHANNEL,
            "allowed_user_ids": [USER],
            "allowed_bot_ids": [BOT],
        },
    )
    return root


def listener(root, slack, console, clock):
    return messenger.MessengerListener(
        root, client_factory=lambda: slack, console=console, clock=lambda: clock[0]
    )


def test_listener_handles_only_new_allowlisted_messages_once(workspace):
    slack, console, clock = FakeSlack(), FakeConsole(), [1000.0]
    app = listener(workspace, slack, console, clock)
    assert "started" in app.poll_once()  # first start: cursor only, no history replay
    slack.messages = [
        {"ts": "999.0", "user": USER, "text": "도움말"},  # before the cursor
        {"ts": "1001.0", "user": USER, "text": "도움말"},
        {"ts": "1002.0", "user": OTHER, "text": "실행 TASK-001"},  # not allowlisted
        {"ts": "1003.0", "bot_id": BOT, "subtype": "bot_message", "text": "상태"},
        {"ts": "1004.0", "user": USER, "text": "실행 TASK-001", "thread_ts": "1001.0"},  # reply
        {"ts": "1005.0", "user": USER, "subtype": "message_changed", "text": "실행 TASK-001"},
        {"ts": "1006.0", "user": USER, "text": "승인 계획 PLAN-1"},  # approve is off
        {"ts": "1007.0", "user": USER, "text": "점심 뭐 먹지"},
    ]
    assert app.poll_once() == {"handled": 4}
    replies = dict(slack.posts)
    assert replies["1001.0"].startswith("*DevRoster 명령*")
    assert replies["1003.0"] == "작업이 없습니다."
    assert "꺼져 있습니다" in replies["1006.0"]
    assert "도움말" in replies["1007.0"]
    assert not console.started
    assert app.poll_once() == {"handled": 0}  # each message once
    assert messenger.status(workspace)["handled"] == 4


def test_run_is_queued_and_its_result_posted_to_the_thread(workspace):
    slack, console, clock = FakeSlack(), FakeConsole(), [1000.0]
    app = listener(workspace, slack, console, clock)
    app.poll_once()
    slack.messages = [{"ts": "1001.5", "user": USER, "text": "실행 TASK-001"}]
    app.poll_once()
    (payload,) = console.started
    assert payload["operation"] == "task.run" and payload["fields"] == {"task_id": "TASK-001"}
    assert payload["request_id"] == "slack-C0DEVROST1-1001-5"
    assert "접수" in slack.posts[-1][1]
    console.rows[payload["request_id"]] = {
        "id": payload["request_id"],
        "state": "completed",
        "result": {"state": "verifying"},
    }
    app.poll_once()
    assert slack.posts[-1] == ("1001.5", "🔍 *TASK-001* 실행 끝 — 작업 상태 *결과 검증이 필요해요*")
    assert messenger.status(workspace)["pending"] == 0


def test_only_one_listener_runs(workspace):
    clock = [1000.0]
    first = listener(workspace, FakeSlack(), FakeConsole(), clock)
    first.poll_once()
    second = listener(workspace, FakeSlack(), FakeConsole(), clock)
    with pytest.raises(DomainError) as error:
        second.poll_once()
    assert error.value.code == ErrorCode.POLICY_VIOLATION
    clock[0] += 1000  # the first listener stopped beating
    assert "handled" in second.poll_once()


def test_disabled_settings_do_not_poll(workspace):
    settings = messenger.read_settings(workspace)
    messenger.save_settings(workspace, dict(settings, enabled=False))
    app = listener(workspace, None, FakeConsole(), [1000.0])
    assert app.poll_once() == {"skipped": "disabled"}


def test_settings_page_saves_without_echoing_the_token(workspace):
    from agent_dev import app

    server = app.make_server(workspace, 0)
    try:
        threading.Thread(target=server.serve_forever, daemon=True).start()
        base = f"http://127.0.0.1:{server.server_port}"
        with urllib.request.urlopen(base + "/messengers", timeout=5) as page:
            assert "외부 메신저 연결" in page.read().decode()
        with urllib.request.urlopen(base + "/api/messengers/bootstrap", timeout=5) as response:
            boot = json.loads(response.read())
        assert boot["settings"]["channel_id"] == CHANNEL and boot["token_saved"] is False

        def post(path, payload, token=boot["token"]):
            request = urllib.request.Request(
                base + path,
                data=json.dumps(payload).encode(),
                headers={"Content-Type": "application/json", "X-Local-Token": token},
                method="POST",
            )
            with urllib.request.urlopen(request, timeout=5) as response:
                return json.loads(response.read())

        saved = post("/api/messengers/token", {"value": "xoxb-page-secret"})
        assert saved["token_saved"] is True and "xoxb-page-secret" not in json.dumps(saved)
        saved = post("/api/messengers/app-token", {"value": "xapp-page-secret"})
        assert saved["app_token_saved"] is True and "xapp-page-secret" not in json.dumps(saved)
        assert post("/api/messengers/app-token", {"delete": True})["app_token_saved"] is False
        with pytest.raises(urllib.error.HTTPError) as error:
            post("/api/messengers/save", {"settings": {"channel_id": "general"}})
        assert error.value.code == 400
        with pytest.raises(urllib.error.HTTPError) as error:
            post("/api/messengers/token", {"value": "xoxb-x"}, token="wrong")
        assert error.value.code == 403
    finally:
        server.shutdown()
        server.studio.close()
        server.server_close()


class FakeStudioWeb:
    def __init__(self):
        self.created, self.started, self.job_state = [], [], "running"
        outer = self

        class Store:
            def detail(self, project_id):
                return {"jobs": [{"state": outer.job_state, "message": "timeout"}]}

        class Studio:
            store = Store()

            def create(self, title, brief):
                outer.created.append((title, brief))
                return {"project": {"id": "STUDIO-1", "version": 1}}

        class Jobs:
            def start(self, project_id, version, kind):
                outer.started.append((project_id, version, kind))

        self.studio, self.jobs = Studio(), Jobs()


def test_request_creates_a_studio_draft_and_reports_the_spec(workspace):
    slack, clock, studio = FakeSlack(), [1000.0], FakeStudioWeb()
    app = messenger.MessengerListener(
        workspace, studio_web=studio, client_factory=lambda: slack, console=FakeConsole(),
        clock=lambda: clock[0],
    )
    app.poll_once()
    slack.messages = [{"ts": "1001.0", "user": USER, "text": "요청 회원 탈퇴\n본문"}]
    app.poll_once()
    assert studio.created == [("회원 탈퇴", "본문")] and studio.started == [("STUDIO-1", 1, "specs")]
    studio.job_state = "done"
    app.poll_once()
    assert slack.posts[-1] == ("1001.0", "✅ *STUDIO-1* 명세 생성 완료. Studio에서 검토해주세요.")


def test_bot_messages_only_run_the_commands_allowed_for_bots(workspace):
    """A bot relays text other people wrote, so by default it may only read status."""
    settings = messenger.read_settings(workspace)
    assert settings["bot_commands"] == {"request": False, "status": True, "run": False}
    settings["commands"]["approve"] = True
    messenger.save_settings(workspace, settings)
    slack, clock, studio, console = FakeSlack(), [1000.0], FakeStudioWeb(), FakeConsole()
    app = messenger.MessengerListener(
        workspace, studio_web=studio, client_factory=lambda: slack, console=console,
        clock=lambda: clock[0],
    )
    app.poll_once()
    bot = {"bot_id": BOT, "subtype": "bot_message"}
    slack.messages = [
        {"ts": "1001.0", **bot, "text": "요청 회원 탈퇴\n본문"},
        {"ts": "1002.0", **bot, "text": "실행 TASK-001"},
        {"ts": "1003.0", **bot, "text": "승인 계획 PLAN-1"},
        {"ts": "1004.0", **bot, "text": "상태"},
        {"ts": "1005.0", **bot, "text": "도움말"},
        # The bot's own user ID on the allow-list does not turn its message into a person's.
        {"ts": "1006.0", "bot_id": BOT, "user": USER, "text": "실행 TASK-001"},
    ]
    app.poll_once()
    replies = dict(slack.posts)
    for ts in ("1001.0", "1002.0", "1003.0", "1006.0"):
        assert replies[ts].startswith("🚫 봇이 올린 메시지"), replies[ts]
    assert replies["1004.0"] == "작업이 없습니다."
    assert replies["1005.0"].startswith("*DevRoster 명령*")
    assert not studio.created and not console.started


def test_a_trusted_bot_can_be_given_request_but_never_approve(workspace):
    settings = messenger.read_settings(workspace)
    settings["bot_commands"]["request"] = True
    messenger.save_settings(workspace, settings)
    slack, clock, studio = FakeSlack(), [1000.0], FakeStudioWeb()
    app = messenger.MessengerListener(
        workspace, studio_web=studio, client_factory=lambda: slack, console=FakeConsole(),
        clock=lambda: clock[0],
    )
    app.poll_once()
    slack.messages = [{"ts": "1001.0", "bot_id": BOT, "subtype": "bot_message", "text": "요청 회원 탈퇴\n본문"}]
    app.poll_once()
    assert studio.created == [("회원 탈퇴", "본문")]
    with pytest.raises(DomainError):
        messenger.save_settings(workspace, {**settings, "bot_commands": {**settings["bot_commands"], "approve": True}})
    # Turning the command off for everyone also turns it off for bots.
    settings["commands"]["request"] = False
    messenger.save_settings(workspace, settings)
    slack.messages = [{"ts": "1002.0", "bot_id": BOT, "subtype": "bot_message", "text": "요청 둘째\n본문"}]
    app.poll_once()
    assert "꺼져 있습니다" in dict(slack.posts)["1002.0"] and len(studio.created) == 1


def test_approvals_use_the_cli_rules_and_record_the_slack_actor(workspace):
    settings = messenger.read_settings(workspace)
    settings["commands"]["approve"] = True
    messenger.save_settings(workspace, settings)
    slack, clock = FakeSlack(), [1000.0]
    app = listener(workspace, slack, FakeConsole(), clock)
    app.poll_once()
    slack.messages = [
        {"ts": "1001.0", "user": USER, "text": "승인 계획 PLAN-404"},
        {"ts": "1002.0", "user": USER, "text": "승인 단계 TASK-404 approve-analysis"},
    ]
    app.poll_once()
    replies = dict(slack.posts)
    assert replies["1001.0"].startswith("❌ 계획 *PLAN-404* 승인 실패")
    assert "처리하지 못했습니다" in replies["1002.0"] or "승인 대기 상태가 아닙니다" in replies["1002.0"]


def test_design_approval_from_slack_is_recorded_with_the_slack_actor(workspace):
    settings = messenger.read_settings(workspace)
    settings["commands"]["approve"] = True
    messenger.save_settings(workspace, settings)
    runtime = WorkflowRuntime(workspace)
    runtime.store.design("P", "D", "## Scope\nx\n## Acceptance\ny\n## Constraints\nz")
    slack, clock = FakeSlack(), [1000.0]
    app = listener(workspace, slack, FakeConsole(), clock)
    app.poll_once()
    slack.messages = [{"ts": "1001.0", "user": USER, "text": "승인 설계 D 1"}]
    app.poll_once()
    assert slack.posts[-1] == ("1001.0", "✅ 설계 *D* v1 승인 완료")
    rows = WorkflowRuntime(workspace).store.db.rows("SELECT * FROM approvals")
    assert [row["actor"] for row in rows] == ["slack:" + USER]


def test_state_changes_are_posted_after_a_silent_baseline(workspace):
    slack, console, clock = FakeSlack(), FakeConsole(), [1000.0]
    app = listener(workspace, slack, console, clock)
    tasks = [{"id": "TASK-001", "title": "로그인", "state": "ready"}, {"id": "TASK-002", "title": "목록", "state": "completed"}]
    app._tasks = lambda: tasks
    app.poll_once()  # cursor and baseline: nothing posted
    app.poll_once()
    assert slack.posts == []
    slack.messages = [{"ts": "1001.5", "user": USER, "text": "실행 TASK-001"}]
    tasks[0] = dict(tasks[0], state="running")
    app.poll_once()
    # The run command's thread receives the task's own changes.
    assert slack.posts[-1] == ("1001.5", "⏳ *TASK-001* 로그인\n시작할 수 있어요 → *작업 진행 중*")
    tasks.append({"id": "TASK-003", "title": "신규", "state": "approval_pending"})
    app.poll_once()
    assert slack.posts[-1] == (None, "📝 *TASK-003* 신규\n새 작업 → *승인을 기다려요*")
    assert messenger.status(workspace)["recent"][0]["kind"] == "notify"


def test_an_approval_gate_names_the_slack_command(workspace):
    settings = messenger.read_settings(workspace)
    settings["commands"]["approve"] = True
    messenger.save_settings(workspace, settings)
    slack, clock = FakeSlack(), [1000.0]
    app = listener(workspace, slack, FakeConsole(), clock)
    tasks = [{"id": "TASK-001", "title": "로그인", "state": "running"}]
    app._tasks = lambda: tasks
    app._explain = lambda task_id: {"node_states": {"planner": "passed", "approve-analysis": "awaiting_approval"}}
    app.poll_once()
    app.poll_once()
    tasks[0] = dict(tasks[0], state="blocked")
    app.poll_once()
    assert slack.posts[-1][1] == (
        "🙋 *TASK-001* 로그인 — *승인 대기* (`approve-analysis`)\n"
        "승인: `승인 단계 TASK-001 approve-analysis`"
    )


def test_notifications_can_be_turned_off(workspace):
    settings = messenger.read_settings(workspace)
    messenger.save_settings(workspace, dict(settings, notify=False))
    slack, clock = FakeSlack(), [1000.0]
    app = listener(workspace, slack, FakeConsole(), clock)
    tasks = [{"id": "TASK-001", "title": "로그인", "state": "ready"}]
    app._tasks = lambda: tasks
    app.poll_once()
    app.poll_once()
    tasks[0] = dict(tasks[0], state="running")
    app.poll_once()
    assert slack.posts == []


def test_slack_text_from_tasks_cannot_mention_or_link(workspace):
    slack, clock = FakeSlack(), [1000.0]
    app = listener(workspace, slack, FakeConsole(), clock)
    tasks = [{"id": "TASK-001", "title": "<!channel> & <https://x.test|y>", "state": "ready"}]
    app._tasks = lambda: tasks
    app.poll_once()
    app.poll_once()
    tasks[0] = dict(tasks[0], state="running")
    app.poll_once()
    text = slack.posts[-1][1]
    assert "<!channel>" not in text and "&lt;!channel&gt; &amp; &lt;https://x.test|y&gt;" in text


class FlakySlack(FakeSlack):
    """Slack that fails one post, as a network drop would."""

    def __init__(self, fail_on):
        super().__init__()
        self.fail_on, self.calls = fail_on, 0

    def post(self, channel, text, thread_ts=None):
        self.calls += 1
        if self.calls == self.fail_on:
            raise OSError("network down")
        return super().post(channel, text, thread_ts)


def test_a_failed_reply_does_not_resend_earlier_replies(workspace):
    slack, clock = FlakySlack(fail_on=2), [1000.0]
    app = listener(workspace, slack, FakeConsole(), clock)
    app._tasks = list
    app.poll_once()
    slack.messages = [
        {"ts": "1001.0", "user": USER, "text": "도움말"},
        {"ts": "1002.0", "user": USER, "text": "도움말"},
        {"ts": "1003.0", "user": USER, "text": "도움말"},
    ]
    with pytest.raises(OSError):
        app.poll_once()  # first reply sent, second fails
    app.poll_once()
    threads = [thread for thread, _ in slack.posts]
    # 1001 answered once; 1002 was recorded before its reply failed (at most once); 1003 answered.
    assert threads == ["1001.0", "1003.0"]


def test_a_failed_notification_does_not_repeat_earlier_ones(workspace):
    slack, clock = FlakySlack(fail_on=2), [1000.0]
    app = listener(workspace, slack, FakeConsole(), clock)
    tasks = [{"id": f"TASK-00{i}", "title": "t", "state": "ready"} for i in (1, 2, 3)]
    app._tasks = lambda: tasks
    app.poll_once()
    app.poll_once()  # baseline
    for index in range(3):
        tasks[index] = dict(tasks[index], state="running")
    with pytest.raises(OSError):
        app.poll_once()  # TASK-001 posted, TASK-002 fails
    app.poll_once()
    posted = [text.split("*")[1] for _, text in slack.posts]
    assert posted == ["TASK-001", "TASK-003"]


def test_a_plan_approval_reply_carries_the_price_warning(workspace, monkeypatch):
    settings = messenger.read_settings(workspace)
    settings["commands"]["approve"] = True
    messenger.save_settings(workspace, settings)
    envelopes = {
        "PLAN-1": {"status": "completed", "result": {"price_warning": "비용을 추정할 수 없는 종량제 AI 모델: exaone_api · K-EXAONE."}},
        "PLAN-2": {"status": "completed", "result": {"sandbox_warning": "검증 격리: 끔(권장하지 않음)", "sandbox_note": "안내만"}},
        "PLAN-3": {"status": "rejected", "error": {"message": "없음"}, "result": {"price_warning": "x"}},
    }
    idle = {"status": "completed", "result": {"tasks": []}}
    monkeypatch.setattr(
        messenger.MessengerListener, "_cli", lambda self, *a, **k: envelopes.get(a[2], idle) if len(a) > 2 else idle
    )
    slack, clock = FakeSlack(), [1000.0]
    app = listener(workspace, slack, FakeConsole(), clock)
    app.poll_once()
    slack.messages = [{"ts": f"100{i}.0", "user": USER, "text": f"승인 계획 PLAN-{i}"} for i in (1, 2, 3)]
    app.poll_once()
    replies = dict(slack.posts)
    assert replies["1001.0"] == "✅ 계획 *PLAN-1* 승인 완료\n⚠️ 비용을 추정할 수 없는 종량제 AI 모델: exaone_api · K-EXAONE."
    assert replies["1002.0"] == "✅ 계획 *PLAN-2* 승인 완료\n⚠️ 검증 격리: 끔(권장하지 않음)"  # T-103: no note
    assert replies["1003.0"].startswith("❌") and "⚠️" not in replies["1003.0"]


def test_a_refused_studio_request_is_answered_and_polling_goes_on(workspace):
    from agent_dev.adapters.repository_trust import REFUSED
    from agent_dev.domain.studio import StudioError

    slack, clock, studio = FakeSlack(), [1000.0], FakeStudioWeb()

    def refused(project_id, version, kind):
        raise StudioError(REFUSED, 409)  # D-32: Codex is the only tool of an untrusted repository

    studio.jobs.start = refused
    app = messenger.MessengerListener(
        workspace, studio_web=studio, client_factory=lambda: slack, console=FakeConsole(),
        clock=lambda: clock[0],
    )
    app.poll_once()
    slack.messages = [{"ts": "1001.0", "user": USER, "text": "요청 회원 탈퇴\n본문"}]
    app.poll_once()
    assert slack.posts[-1][1].startswith("❌ 처리하지 못했습니다") and "Codex CLI" in slack.posts[-1][1]
    slack.messages = [{"ts": "1002.0", "user": USER, "text": "도움말"}]
    app.poll_once()  # the listener still answers
    assert slack.posts[-1][0] == "1002.0"


# --- T-102: Windows refuses to replace a file another handle has open -------------------------


def _windows_io(monkeypatch, replace):
    """Make core.io behave as on Windows: os.name 'nt' and a scripted replace. Off Windows its
    msvcrt byte locks stand on flock, so core.io's Windows lock path keeps real exclusion."""
    import os
    import sys
    import types

    import agent_dev.core.io as core_io

    if os.name != "nt":
        import fcntl

        def locking(descriptor, mode, _size):
            try:
                fcntl.flock(descriptor, fcntl.LOCK_UN if mode == 0 else fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError as exc:
                raise OSError(13, "locked") from exc

        fake = types.SimpleNamespace(LK_LOCK=1, LK_NBLCK=2, LK_UNLCK=0, locking=locking)
        monkeypatch.setitem(sys.modules, "msvcrt", fake)

    class WindowsOs:
        name = "nt"

        def __getattr__(self, attribute):
            return getattr(os, attribute)

        def replace(self, source, target):
            replace(source, target)
            os.replace(source, target)

    monkeypatch.setattr(core_io, "os", WindowsOs())


def _sharing_violation():
    error = PermissionError(13, "Access is denied")
    error.winerror = 5
    return error


def _settings_server(workspace):
    from agent_dev import app

    server = app.make_server(workspace, 0)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{server.server_port}"
    with urllib.request.urlopen(base + "/api/messengers/bootstrap", timeout=5) as response:
        token = json.loads(response.read())["token"]

    def post(path, payload):
        request = urllib.request.Request(
            base + path,
            data=json.dumps(payload).encode(),
            headers={"Content-Type": "application/json", "X-Local-Token": token},
            method="POST",
        )
        with urllib.request.urlopen(request, timeout=10) as response:
            return json.loads(response.read())

    return server, post


def _close(server):
    server.shutdown()
    server.studio.close()
    server.server_close()


def test_second_token_save_survives_the_status_check_holding_the_file(monkeypatch, workspace):
    """The public Windows CI failure: the second save's replace meets the secrets-status reader."""
    from pathlib import Path

    from agent_dev.adapters import credential_store

    holding, refused = threading.Event(), threading.Event()
    seen = {"replaces": 0, "held": 0, "unmet": False}
    original_read = credential_store._read_shared

    def read_shared(connection_id, directory=None):
        if (
            threading.current_thread().name == "secrets-status"
            and connection_id == messenger.CONNECTION
            and seen["replaces"] in (1, 2)  # after the bot token, around the app token
            and not seen["held"]
        ):
            seen["held"] += 1
            holding.set()  # the reader has the file open
            refused.wait(2)
            holding.clear()
        return original_read(connection_id, directory)

    def replace(_source, target):
        if Path(target).name != messenger.CONNECTION + ".json":
            return
        seen["replaces"] += 1
        if seen["replaces"] == 2 and not holding.wait(2):
            seen["unmet"] = True  # the status check never opened the file: the race did not happen
        if holding.is_set():
            refused.set()
            raise _sharing_violation()

    monkeypatch.setattr(credential_store, "_read_shared", read_shared)
    _windows_io(monkeypatch, replace)
    server, post = _settings_server(workspace)
    try:
        assert post("/api/messengers/token", {"value": "xoxb-page-secret"})["token_saved"] is True
        assert post("/api/messengers/app-token", {"value": "xapp-page-secret"})["app_token_saved"] is True
        assert post("/api/messengers/app-token", {"delete": True})["app_token_saved"] is False
    finally:
        refused.set()  # never leave the status thread waiting
        _close(server)
    assert seen["unmet"] is False and seen["held"] == 1 and refused.is_set()


def test_a_save_that_stays_refused_answers_503_and_logs_the_cause(monkeypatch, workspace, caplog):
    from pathlib import Path

    from agent_dev.adapters import credential_store

    saves = []

    def replace(_source, target):
        if Path(target).name == messenger.CONNECTION + ".json":
            saves.append(1)
            if len(saves) > 1:
                raise _sharing_violation()

    _windows_io(monkeypatch, replace)
    server, post = _settings_server(workspace)
    try:
        assert post("/api/messengers/token", {"value": "xoxb-page-secret"})["token_saved"] is True
        with pytest.raises(urllib.error.HTTPError) as error:
            post("/api/messengers/app-token?code=query-secret", {"value": "xapp-page-secret"})
        assert error.value.code == 503
        assert json.loads(error.value.read()) == {"error": "파일/서버 접근에 실패했습니다."}
        assert messenger.status(workspace)["token_saved"] is True
        assert messenger.status(workspace)["app_token_saved"] is False
    finally:
        _close(server)
    folder = credential_store.shared_directory()
    assert sorted(path.name for path in folder.iterdir()) == [messenger.CONNECTION + ".json"]
    logged = [record for record in caplog.records if record.name == "agent_dev.ui.local_web"]
    # The cause is written by failure_log (masked), never as exc_info, which prints it raw (T-107).
    assert logged and logged[0].exc_info is None and "PermissionError" in logged[0].getMessage()
    assert "/api/messengers/app-token" in logged[0].getMessage()
    text = caplog.text
    assert "xapp-page-secret" not in text and "xoxb-page-secret" not in text
    assert "query-secret" not in text  # an OAuth callback carries its code in the query
