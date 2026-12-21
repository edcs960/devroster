"""Wording for launchd override events (T-197 (A), domain.launchd_text)."""

from __future__ import annotations

import pytest

from agent_dev.domain import launchd_overrides as lo
from agent_dev.domain import launchd_text as lt

ID = lo.label_id(b"com.example.alpha")


def when(at: float) -> str:
    return f"t{int(at)}"


def change(**extra) -> dict:
    base = {"type": "change", "label_id": ID, "label": "com.example.alpha", "before": "enabled", "after": "disabled",
            "ambiguous": False, "verified": True, "plist_read": True, "from": 10.0, "to": 15.0, "gap": False,
            "domains": ["gui", "user"], "phase": "running", "kinds": ["gate", "cli"], "grade": "notice",
            "before_confirmed": True}
    return {**base, **extra}


def test_a_change_marked_superseded_gets_no_command_in_the_report_made_at_once():
    notice = lt.warning(change(superseded=True), 501, when)  # what ``le.merge`` hands back (review b-20)
    assert notice.command is None and lt.NO_COMMAND["later"] in notice.lines


def test_a_verified_change_gets_the_framed_name_the_origin_sentence_and_a_command():
    notice = lt.warning(change(), 501, when)
    assert notice.title == lt.TITLE
    assert notice.lines[0] == ("t10~t15 사이에 이름(격리 안 코드가 정할 수 있음): 'com.example.alpha'의 설정이 "
                               "켜짐으로 고정에서 꺼짐으로 고정(으)로 바뀐 것을 관측했습니다.")
    assert notice.lines[1] == "그동안 DevRoster 격리 실행(검증, AI CLI)이 돌고 있었습니다."
    assert lt.ORIGIN in notice.lines
    assert notice.command == "launchctl enable gui/501/com.example.alpha"
    assert lt.cli_lines(notice)[-1] == "  직접 바꾸지 않았다면 되돌리려면: launchctl enable gui/501/com.example.alpha"


@pytest.mark.parametrize(("extra", "why"), [
    ({"verified": False}, "differ"), ({"verified": False, "plist_read": False}, "unread"),
    ({"before": "none"}, "before_none"), ({"after": "none"}, "after_none"),
    ({"label": None}, "name"), ({"label": "a" * 81}, "name"), ({"ambiguous": True}, "twice"),
])
def test_no_command_without_a_confirmed_whole_unique_name(extra, why):
    notice = lt.warning(change(**extra), 501, when)
    assert notice.command is None and lt.NO_COMMAND[why] in notice.lines
    assert not any("launchctl" in line for line in notice.lines)


def test_record_grade_has_no_command_and_no_reason_line():
    notice = lt.warning(change(grade="record", phase="outside"), 501, when)
    assert notice.command is None and "DevRoster가 마지막으로 확인한 뒤 바뀌었습니다(다른 DevRoster 감시가 이미 알렸을 수 있음)." in notice.lines
    assert not set(lt.NO_COMMAND.values()) & set(notice.lines)


def test_the_user_domain_is_used_when_only_it_saw_the_change_and_disable_reverts_a_disabled_name():
    notice = lt.warning(change(domains=["user"], before="disabled", after="enabled"), 501, when)
    assert notice.command == "launchctl disable user/501/com.example.alpha"


def test_names_are_cut_framed_or_replaced():
    assert lt.display_label("a" * 80, ID) == (f"이름(격리 안 코드가 정할 수 있음): '{'a' * 80}'", True)
    text, whole = lt.display_label("b" * 81, ID)
    assert not whole and text.endswith("…'") and len(text.split("'")[1]) == 80
    assert lt.display_label(None, ID) == (f"표시할 수 없는 이름(식별값 {ID[:8]})", False)


def test_apple_names_get_a_sentence_that_does_not_vouch_for_them():
    notice = lt.warning(change(label="com.apple.thing"), 501, when)
    assert lt.APPLE in notice.lines and "보장하지 않지만" in lt.APPLE


def test_gap_ambiguous_and_phases():
    notice = lt.warning(change(gap=True, ambiguous=True, resolved=True), 501, when)
    assert lt.GAP in notice.lines and any(line.startswith(lt.TWICE) for line in notice.lines)
    earlier = lt.warning(change(ambiguous=True), 501, when).lines
    assert not any(line.startswith(lt.TWICE) for line in earlier)
    assert any(line.startswith("이 이름으로 된 줄이 이전이나 지금 표본에") for line in earlier)
    for phase, start in (("grace", "DevRoster 격리 실행(검증, AI CLI)이 끝난 뒤"), ("handoff", "다른 DevRoster 명령")):
        assert lt.warning(change(phase=phase), 501, when).lines[1].startswith(start)


def test_nameless_events():
    ambiguous = {"type": "ambiguous", "label_id": ID, "label": None, "values_before": ["enabled"],
                 "values_after": ["disabled", "enabled"], "plist_value": "disabled", "from": 1.0, "to": 2.0,
                 "gap": False, "domains": ["gui"], "phase": "running", "kinds": [], "grade": "notice"}
    lines = lt.warning(ambiguous, 501, when).lines
    assert lines[0] == f"t1~t2 사이에 여러 번 나온 이름(식별값 {ID[:8]})의 줄 값이 바뀌었습니다."
    assert "설정 파일 기준 실제 값: 꺼짐으로 고정" in lines and "com.example" not in " ".join(lines)
    malformed = {**ambiguous, "type": "malformed", "count": 3}
    assert lt.warning(malformed, 501, when).lines[0] == "해석할 수 없는 줄 3개가 바뀌었습니다(이름은 확인할 수 없음)."
    flood = {**ambiguous, "type": "flood", "count": 37}
    notice = lt.warning(flood, 501, when)
    assert notice.lines[0].startswith("새 이름 37개") and notice.command is None


@pytest.mark.parametrize(("status", "reason", "counts", "start"), [
    ("none", "timeout", {}, "격리 실행 중 사용자 서비스 설정을 읽지 못해(시간 초과) t1~t2"),
    ("partial", "malformed", {"malformed": 2, "ambiguous": 1}, "설정 목록에 해석할 수 없는 줄 2개·여러 번 나온 이름 1개"),
    ("unknown", "frame", {}, "설정 목록의 형식이 낯설어"), ("unknown", "too_large", {}, "설정 목록이 너무 커서"),
    ("one_side", "exec", {}, "gui·user 중 한쪽만 읽혀 읽힌 쪽으로만 비교했습니다(실행 실패)."),
    ("conflict", "", {}, "gui와 user의 값이"), ("cross_check", "", {}, "설정 목록 출력과"),
    ("record_reset", "", {}, "감지 기록 파일을"), ("record_partial", "", {"dropped": 4}, "감지 기록의 일부 항목을 읽지 못해 뺐습니다(4건)."),
    ("record_trimmed", "", {"trimmed": 5}, "감지 기록이 너무 많아 오래된 5건"),
    ("record_trimmed", "", {"trimmed": 5, "warned": 2}, "감지 기록이 너무 많아 오래된 5건을 지웠습니다. 그중 2건은 꺼짐으로 고정됐다는 경고입니다."),
    ("handoff_too_large", "", {}, "다른 명령이 넘긴 표본이"), ("switch_off", "", {}, "시험용 스위치"),
])
def test_status_lines(status, reason, counts, start):
    event = {"type": "status", "status": status, "reason": reason, "counts": counts, "first": 1.0, "last": 2.0,
             "digest": "", "domains": ["gui"], "grade": "notice"}
    assert lt.status_line(event, when).startswith(start)
    assert lt.warning(event, 501, when).command is None


def test_doctor_and_reminder_lines():
    assert lt.outside_warning(change()).startswith(
        "DevRoster가 마지막으로 확인한 뒤 이름(격리 안 코드가 정할 수 있음): 'com.example.alpha'의 설정이 꺼짐으로 고정됐습니다."
        " 다른 DevRoster 감시가 이미 알렸을 수 있고")
    assert "숨겨질 수 있습니다" in lt.hidden_names(2)
    assert lt.reminder(3).startswith("확인하지 않은 사용자 서비스 설정 변경 감지 3건")
    assert "com." not in lt.RUN_LOG_LINE


def test_local_time_shows_the_date_only_on_another_day():
    assert len(lt.local_time(1_000_000.0, 1_000_000.0)) == 8
    assert len(lt.local_time(1_000_000.0, 1_000_000.0 + 3 * 86_400)) == 14



def test_no_command_when_the_file_never_confirmed_the_value_before():
    notice = lt.warning(change(before_confirmed=False), 501, when)
    assert notice.command is None and lt.NO_COMMAND["before"] in notice.lines
