"""T-172 PR⑤ (plan 6.7): the Slack summary of a ready run that ended.

No real Slack or AI: the listener posts to a fake client, runs use the fake runner of
test_ready_runs or events written directly."""

import pytest
from test_messenger import BOT, CHANNEL, USER, FakeConsole, FakeSlack, FlakySlack, listener
from test_ready_runs import plan_runtime, start

from agent_dev.adapters import messenger, ready_run_notice, secrets
from agent_dev.domain import ready_run
from agent_dev.domain.errors import DomainError, ErrorCode


@pytest.fixture
def setup(tmp_path):
    runtime = plan_runtime(tmp_path, tasks=("A", "B"))
    messenger.save_settings(runtime.root, {
        "enabled": True, "channel_id": CHANNEL, "allowed_user_ids": [USER], "allowed_bot_ids": [BOT],
    })  # fmt: skip
    return runtime


def app_for(runtime, slack):
    app = listener(runtime.root, slack, FakeConsole(), [1000.0])
    app._tasks = list  # the task notices are test_messenger's; only the run summary is posted
    app.poll_once()  # first start: cursor only
    return app


def ended(runtime, run_id, stop=None, done=()):
    """A run written as events: started over A and B, ``done`` tasks finished ready, then
    finished with ``stop`` (None leaves it without a lease: interrupted)."""
    store = runtime.store
    store.event("PLAN", ready_run.STARTED, {"run_id": run_id, "targets": [{"task_id": "A"}, {"task_id": "B"}]})
    for task in done:
        store.event("PLAN", ready_run.TASK_STARTED, {"run_id": run_id, "task_id": task})
        store.event("PLAN", ready_run.TASK_FINISHED, {"run_id": run_id, "task_id": task, "outcome": "pr_ready", "code": ""})
    if stop:
        store.event("PLAN", ready_run.FINISHED, {"run_id": run_id, "stop": stop, "counts": {}, "not_started": ["B"]})


def summaries(slack):
    return [text for _, text in slack.posts if text.startswith("🧾")]


def test_the_first_poll_records_and_each_ended_run_is_told_once(setup):
    runtime, slack = setup, FakeSlack()
    ended(runtime, "OLD", stop="USER_STOP", done=("A",))
    app = app_for(runtime, slack)
    app.poll_once()
    assert summaries(slack) == []  # ended before the listener knew: recorded only
    start(runtime, request_id="R1")
    app.poll_once()
    app.poll_once()
    assert summaries(slack) == [
        "🧾 차례 실행 PLAN 끝 — 게시 준비 2\n• *A* Task A — 게시 준비\n• *B* Task B — 게시 준비\n작업실에서 결과를 확인하세요."
    ]
    assert messenger.status(runtime.root)["recent"][-1]["kind"] == "ready_run"


def test_an_interrupted_run_is_told_once_and_again_only_when_it_ends_later(setup):
    runtime, slack = setup, FakeSlack()
    app = app_for(runtime, slack)
    app.poll_once()
    ended(runtime, "X", done=("A",))
    ended(runtime, "Y")
    app.poll_once()
    app.poll_once()
    told = summaries(slack)
    assert len(told) == 2 and all(text.startswith("🧾 차례 실행 PLAN 중단됨") for text in told)
    assert "• *B* Task B — 대기" in told[0]
    # X is closed by the next run (nothing new to tell); Y is resumed and stopped by the user.
    runtime.store.event("PLAN", ready_run.FINISHED, {"run_id": "X", "stop": "INTERRUPTED", "counts": {}, "not_started": []})
    runtime.store.event("PLAN", ready_run.FINISHED, {"run_id": "Y", "stop": "USER_STOP", "counts": {}, "not_started": ["A", "B"]})
    app.poll_once()
    app.poll_once()
    told = summaries(slack)
    assert len(told) == 3
    assert told[2].splitlines()[:2] == ["🧾 차례 실행 PLAN 멈춤 — 시작 안 함 2", "멈춘 이유: 사용자가 멈춤(다음 작업부터)"]


def hold_lease(runtime, run_id, expires_at):
    with runtime.store.db.transaction() as connection:
        connection.execute("DELETE FROM leases WHERE resource=?", (ready_run.LEASE,))
        connection.execute(
            "INSERT INTO leases(resource,holder,token,expires_at,heartbeat_at) VALUES(?,?,1,?,?)",
            (ready_run.LEASE, run_id, expires_at, expires_at - 60),
        )


def test_a_resumed_run_keeps_its_interrupted_mark_while_it_runs(setup):
    runtime, slack = setup, FakeSlack()
    app = app_for(runtime, slack)
    app.poll_once()
    ended(runtime, "X")
    app.poll_once()
    assert len(summaries(slack)) == 1
    hold_lease(runtime, "X", 4_000_000_000.0)  # resumed: running again
    app.poll_once()
    assert app.state()["ready_runs"] == {"X": "interrupted"}
    hold_lease(runtime, "X", 1.0)  # interrupted again before it ended
    app.poll_once()
    assert len(summaries(slack)) == 1


def test_the_time_is_read_before_the_lease(setup, monkeypatch):
    """A lease renewed right after an old expiry was read would look lapsed; the time comes first."""
    runtime, slack = setup, FakeSlack()
    app = app_for(runtime, slack)
    app.poll_once()
    ended(runtime, "X")
    hold_lease(runtime, "X", 2000.0)

    def clock():
        hold_lease(runtime, "X", 2100.0)  # the loop's heartbeat, just as the notice looks
        return 2001.0

    monkeypatch.setattr(ready_run_notice.time, "time", clock)
    app.poll_once()
    assert summaries(slack) == []


def test_titles_and_ids_are_masked_before_the_slack_escaping(setup, monkeypatch):
    runtime, slack = setup, FakeSlack()
    value = "tok&en<visible-secret-123>"
    with runtime.store.db.transaction() as connection:
        connection.execute("UPDATE tasks SET title=? WHERE id='A'", (f"Fix {value}\nsecond line",))
    monkeypatch.setattr(secrets, "redaction", lambda root: ((value,), []))
    app = app_for(runtime, slack)
    app.poll_once()
    ended(runtime, "X", stop="DONE", done=("A",))
    app.poll_once()
    text = summaries(slack)[0]
    assert "visible-secret" not in text and "tok&amp;en" not in text and "visible-secret" not in str(app.state())
    assert "• *A* Fix **** second line — 게시 준비" in text.splitlines()


def test_a_value_completed_by_joining_lines_is_masked_in_the_text_and_the_record(setup, monkeypatch):
    runtime, slack = setup, FakeSlack()
    value = "tok en-value-123"
    with runtime.store.db.transaction() as connection:
        connection.execute("UPDATE tasks SET title=? WHERE id='A'", ("tok\nen-value-123",))
    monkeypatch.setattr(secrets, "redaction", lambda root: ((value,), []))
    app = app_for(runtime, slack)
    app.poll_once()
    ended(runtime, "X", stop="DONE", done=("A",))
    app.poll_once()
    assert "en-value-123" not in summaries(slack)[0] and "en-value-123" not in str(app.state())


def test_a_value_with_its_own_line_break_is_masked_before_the_title_is_made_one_line(setup, monkeypatch):
    runtime, slack = setup, FakeSlack()
    value = '{"user":"bot",\n"password":"opaque-value-123"}'
    with runtime.store.db.transaction() as connection:
        connection.execute("UPDATE tasks SET title=? WHERE id='A'", (f"Fix {value}",))
    monkeypatch.setattr(secrets, "redaction", lambda root: ((value,), []))
    app = app_for(runtime, slack)
    app.poll_once()
    ended(runtime, "X", stop="DONE", done=("A",))
    app.poll_once()
    assert "opaque-value-123" not in summaries(slack)[0] and "opaque-value-123" not in str(app.state())


def test_masking_never_touches_the_state_and_reason_codes(setup, monkeypatch):
    runtime, slack = setup, FakeSlack()
    monkeypatch.setattr(secrets, "redaction", lambda root: (("finished", "pr_ready", "USER_STOP"), []))
    app = app_for(runtime, slack)
    app.poll_once()
    ended(runtime, "X", stop="DONE", done=("A",))
    app.poll_once()
    assert summaries(slack)[0].splitlines()[:2] == ["🧾 차례 실행 PLAN 끝 — 게시 준비 1 · 시작 안 함 1", "• *A* Task A — 게시 준비"]


def test_the_values_are_read_once_so_a_later_failure_cannot_record_a_notice_as_told(setup, monkeypatch):
    runtime, slack = setup, FakeSlack()
    app = app_for(runtime, slack)
    app.poll_once()
    ended(runtime, "X", stop="DONE")
    monkeypatch.setattr(ready_run_notice, "strict_secrets", lambda root: ())

    def unreadable(root):
        raise DomainError(ErrorCode.POLICY_VIOLATION, "읽지 못함")

    monkeypatch.setattr(secrets, "strict_secrets", unreadable)  # what the listener's own post reads
    app.poll_once()
    assert len(summaries(slack)) == 1 and messenger.UNREADABLE_NOTICE not in [text for _, text in slack.posts]


def test_unreadable_values_hold_the_summary_until_they_can_be_read(setup, monkeypatch):
    runtime, slack = setup, FakeSlack()
    app = app_for(runtime, slack)
    app.poll_once()
    ended(runtime, "X", stop="DONE")
    real = ready_run_notice.strict_secrets

    def unreadable(root):
        raise DomainError(ErrorCode.POLICY_VIOLATION, "읽지 못함")

    monkeypatch.setattr(ready_run_notice, "strict_secrets", unreadable)
    app.poll_once()
    assert summaries(slack) == []
    monkeypatch.setattr(ready_run_notice, "strict_secrets", real)
    app.poll_once()
    assert len(summaries(slack)) == 1


def test_no_summary_while_notices_are_off(setup):
    runtime, slack = setup, FakeSlack()
    app = app_for(runtime, slack)
    app.poll_once()
    messenger.save_settings(runtime.root, dict(messenger.read_settings(runtime.root), notify=False))
    ended(runtime, "X", stop="DONE")
    app.poll_once()
    assert summaries(slack) == [] and "ready_runs" not in app.state()
    messenger.save_settings(runtime.root, dict(messenger.read_settings(runtime.root), notify=True))
    app.poll_once()  # switched on again: records first, as the task notices do
    assert summaries(slack) == []


def test_a_slack_failure_tells_the_run_at_the_next_poll_without_repeating(setup):
    runtime, slack = setup, FlakySlack(fail_on=2)
    app = app_for(runtime, slack)
    app.poll_once()
    ended(runtime, "X", stop="DONE")
    ended(runtime, "Y", stop="DONE")
    with pytest.raises(OSError):
        app.poll_once()  # X told, Y fails
    app.poll_once()
    app.poll_once()
    told = summaries(slack)
    assert len(told) == 2 and slack.calls == 3


def test_only_the_latest_runs_are_kept_and_older_ones_are_never_told_again(setup):
    runtime, slack = setup, FakeSlack()
    app = app_for(runtime, slack)
    app.poll_once()
    for number in range(ready_run_notice.KEEP + 5):
        ended(runtime, f"R{number}", stop="DONE")
    app.poll_once()
    assert len(summaries(slack)) == ready_run_notice.KEEP
    assert len(app.state()["ready_runs"]) == ready_run_notice.KEEP
    app.poll_once()
    assert len(summaries(slack)) == ready_run_notice.KEEP


def test_the_summary_has_at_most_twenty_lines_and_escapes_titles():
    rows = [{"task_id": f"T{n}", "state": "blocked", "code": "REQUIRED_GATE_FAILED"} for n in range(30)]
    rows[0] = {"task_id": "T0", "state": "pr_ready", "code": "", "drift": "unchecked"}
    run = {"plan_id": "P<1>", "state": "stopped", "stop": "BLOCKED_STREAK", "rows": rows,
           "titles": {"T0": "<!channel> & <https://x.test|y>"}}  # fmt: skip
    lines = ready_run_notice.summary(run).splitlines()
    assert len(lines) == ready_run_notice.LINES
    assert lines[0] == "🧾 차례 실행 P&lt;1&gt; 멈춤 — 게시 준비 1 · 차단 29"
    assert lines[1] == "멈춘 이유: 차단이 연속 2번 나옴"
    assert lines[2] == "• *T0* &lt;!channel&gt; &amp; &lt;https://x.test|y&gt; — 게시 준비(드리프트 확인 필요)"
    assert lines[-2] == "… 외 14개" and lines[-1] == "작업실에서 결과를 확인하세요."
    assert lines[3].startswith("• *T1* — 차단: ")


def test_parse_and_mention_stay_importable_from_messenger():
    from agent_dev.adapters.messenger import MENTION, parse

    assert parse("<@U0BOT1> 상태 TASK-1") == {"kind": "status", "task_id": "TASK-1"}
    assert MENTION.sub("", "<@U0BOT1> 상태") == "상태"


def test_no_workspace_db_means_nothing_to_tell(tmp_path):
    assert ready_run_notice.latest(tmp_path) == []
