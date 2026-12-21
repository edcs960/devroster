"""User wording for launchd override events (T-197 (A)): app notice, CLI stderr, doctor.

Every name shown here was chosen by whoever set the override, possibly code inside an isolated
run, and the text may reach an AI tool's context (a user can run ``devroster`` from inside one).
So a name is always cut to 80 characters and framed as a name the isolated code may have chosen;
a revert command is offered only for a change the override file confirmed (``verified``), on a
name seen once and shown whole. Nothing here says where a change came from: it cannot be known.
"""

from __future__ import annotations

import shlex
import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from agent_dev.domain.launchd_overrides import DISABLED, ENABLED, NONE

SHOWN = 80
TITLE = "사용자 서비스 켜기·끄기 설정이 바뀌었습니다(어디서 바꿨는지 확인할 수 없음)"
STATUS_TITLE = "사용자 서비스 켜기·끄기 설정 감시에 확인이 필요합니다"
VALUE = {ENABLED: "켜짐으로 고정", DISABLED: "꺼짐으로 고정", NONE: "명시 설정 없음(서비스 기본값)"}
KIND = {"gate": "검증", "phase": "단계 검사", "check": "확인 명령", "hook": "훅", "scan": "보안 검사",
        "preview": "미리보기", "mcp": "MCP 서버", "cli": "AI CLI"}
REASON = {"exec": "실행 실패", "timeout": "시간 초과", "frame": "형식이 낯섦", "too_large": "너무 큼"}
ORIGIN = ("이 변경이 격리 안의 코드에서 왔는지, 사용자 본인·brew services·macOS(로그인 항목 설정·업데이트)나 "
          "다른 프로그램이 바꾼 것인지는 확인할 수 없습니다. DevRoster는 자동으로 되돌리지 않습니다.")
GAP = "이 구간 중 일부는 설정을 읽지 못해 관측 공백이 있습니다."
APPLE = ("com.apple.로 시작하는 이름입니다. 이름은 누구나 정할 수 있어 출처를 보장하지 않지만, 시스템 설정의 "
         "로그인 항목·백그라운드 항목 토글이나 macOS 업데이트가 이런 이름의 값을 바꾸기도 합니다.")
TWICE = "이 이름으로 된 줄이 둘 이상 있어(위조 줄이 섞였을 수 있음) 출력만으로는 실제 값을 확인할 수 없습니다."
NO_COMMAND = {
    "later": ("그 뒤 같은 이름이 다시 바뀌었을 수 있는 기록이 있어 이 알림의 되돌림 명령은 안내하지 않습니다. "
              "되돌리면 그 뒤의 변경이나 서비스 기본값까지 덮어쓸 수 있으니, 지금 값과 서비스 기본값을 확인한 뒤 정하세요."),
    "differ": "목록 출력과 설정 파일이 달라 명령을 안내하지 않습니다.",
    "unread": "설정 파일을 읽지 못해 이 변경을 확인할 수 없어 명령을 안내하지 않습니다.",
    "before_none": ("이전에는 명시 설정이 없었습니다. 명시 설정을 지우는 명령은 없어(관리자 권한 필요) 일률적인 되돌림 "
                    "명령을 안내하지 않습니다. 서비스 정의 파일(~/Library/LaunchAgents 등)의 기본값을 확인한 뒤 켜 둘지 "
                    "꺼 둘지 정하세요."),
    "after_none": "명시 설정 항목이 사라졌습니다(보통 관리자 권한이 필요한 변경). 명령은 안내하지 않습니다.",
    "name": "이름을 그대로 보여 줄 수 없어 명령을 안내하지 않습니다.",
    "twice": "여러 번 나온 이름이라 명령을 안내하지 않습니다.",
    "before": "바뀌기 전 값을 설정 파일로 확인하지 못해 명령을 안내하지 않습니다.",
    "domain": "변경을 본 영역을 알 수 없어 명령을 안내하지 않습니다.",
}
# The app screen shows a notice later than the change: the value may have moved on since (review b-10).
# The check runs DevRoster's own command rule (②a) again, by its own code: both domains, the
# override file by exact key, a name listed twice, a failed or late read (reviews b-10 to b-15; a
# one-line copy of the rule kept drifting from it).
CHECK_FIRST = ("되돌리기 전에 터미널에서 {check} 를 실행해 지금 값을 확인하세요. '맞음'이 나올 때만 아래 명령을 "
               "실행하고, '다름'이나 오류가 나오면 실행하지 마세요(감지 뒤에 다시 바뀌었거나 지금 확인할 수 없는 "
               "상태라, 실행하면 그 변경이나 서비스 기본값을 덮어씁니다).")
CHECK_SAME = ("맞음: 지금 값이 알림의 바뀐 값과 같고 목록과 설정 파일이 맞습니다. 그 사이 직접 바꿨다가 다시 같은 값으로 "
              "돌려 둔 것이 아니라면 알림의 되돌림 명령을 실행할 수 있습니다.")
CHECK_DIFFERENT = ("다름: 지금 값이 감지한 값과 다르거나, 목록과 설정 파일이 맞지 않아 확인할 수 없습니다. "
                   "되돌림 명령을 실행하지 마세요.")
CHECK_USAGE = "사용법: devroster launchd-check <서비스 이름> enabled|disabled (macOS에서만)"
RUN_LOG_LINE = "사용자 서비스 설정 변경 감지 — 앱 화면이나 devroster doctor에서 확인"
FIX_UNSEEN = "확인하지 않은 알림은 앱 화면 상단 알림에서 확인함을 누르면 빠집니다(앱을 쓰지 않으면 30일 뒤 빠집니다)."
FIX_WARNED = ("감시하지 않던 시간의 꺼짐 고정은 기록된 뒤 30일 동안 이 경고에 남습니다(확인함으로 지우지 않음). "
              "직접 바꾸지 않았다면 그 서비스를 확인하세요.")
FIX_HIDDEN = "마지막으로 보관한 표본에서 같은 이름이 더 이상 여러 번 나오지 않거나 설정 파일을 읽을 수 있게 되면 빠집니다."
SWITCH_OFF = "시험용 스위치(DEVROSTER_TEST_LAUNCHD_WATCH)로 서비스 설정 감시가 꺼져 있습니다."


@dataclass(frozen=True)
class Notice:
    title: str
    lines: tuple[str, ...]
    command: str | None = None


def display_label(label: str | None, label_id: str) -> tuple[str, bool]:
    """The framed name and whether it is shown whole."""
    if not label:
        return f"표시할 수 없는 이름(식별값 {label_id[:8]})", False
    cut = label if len(label) <= SHOWN else label[: SHOWN - 1] + "…"
    return f"이름(격리 안 코드가 정할 수 있음): '{cut}'", cut == label


def local_time(at: float, today: float | None = None) -> str:
    day = time.strftime("%Y-%m-%d", time.localtime(today if today is not None else time.time()))
    stamp = time.localtime(at)
    return time.strftime("%H:%M:%S" if time.strftime("%Y-%m-%d", stamp) == day else "%m-%d %H:%M:%S", stamp)


def _phase(event: dict[str, Any]) -> str:
    kinds = ", ".join(KIND.get(str(kind), str(kind)) for kind in event.get("kinds", [])) or "종류 미상"
    return {
        "running": f"그동안 DevRoster 격리 실행({kinds})이 돌고 있었습니다.",
        "grace": f"DevRoster 격리 실행({kinds})이 끝난 뒤 60초 안이었습니다.",
        "handoff": "다른 DevRoster 명령의 격리 실행이 끝난 뒤 60초 안이었습니다.",
        "outside": "DevRoster가 마지막으로 확인한 뒤 바뀌었습니다(다른 DevRoster 감시가 이미 알렸을 수 있음).",
    }.get(event.get("phase", ""), "")


def _command(event: dict[str, Any], uid: int, whole: bool) -> tuple[str | None, str]:
    """The revert command, or why there is none."""
    if event.get("grade") != "notice":
        return None, ""
    # ``later`` comes from ``le.unseen`` (review b-16); ``superseded`` is the mark ``le.merge`` leaves on the
    # event itself, so the report made right after a merge drops the command too (review b-20)
    if event.get("later") or event.get("superseded"):
        return None, NO_COMMAND["later"]
    if event.get("ambiguous"):
        return None, NO_COMMAND["twice"]
    if event["before"] == NONE:
        return None, NO_COMMAND["before_none"]
    if event["after"] == NONE:
        return None, NO_COMMAND["after_none"]
    if not whole:
        return None, NO_COMMAND["name"]
    if not event.get("verified"):
        return None, NO_COMMAND["differ" if event.get("plist_read") else "unread"]
    if not event.get("before_confirmed"):
        return None, NO_COMMAND["before"]
    domains = [name for name in event.get("domains", []) if name in ("gui", "user")]
    if not domains:
        return None, NO_COMMAND["domain"]
    domain = "gui" if "gui" in domains else "user"
    verb = "enable" if event["before"] == ENABLED else "disable"
    target = shlex.quote(f"{domain}/{uid}/{event['label']}")
    return f"launchctl {verb} {target}", ""


def check_first(event: dict[str, Any]) -> str:
    """The line the app screen puts before a revert command: ``devroster launchd-check`` says
    whether the value it undoes is still there (only called with a command: a name shown whole)."""
    return CHECK_FIRST.format(check=shlex.join(["devroster", "launchd-check", str(event.get("label") or ""),
                                                str(event["after"])]))


def warning(event: dict[str, Any], uid: int, when: Callable[[float], str] = local_time) -> Notice:
    """The words for one stored event."""
    kind = event["type"]
    if kind == "status":
        return Notice(STATUS_TITLE, (status_line(event, when),))
    span = f"{when(event['from'])}~{when(event['to'])}"
    tail = (GAP,) if event.get("gap") else ()
    if kind == "change":
        name, whole = display_label(event.get("label"), event["label_id"])
        seen = f"{span} 사이에 {name}의 설정이 {VALUE[event['before']]}에서 {VALUE[event['after']]}(으)로 바뀐 것을 관측했습니다."
        lines = [seen, _phase(event)]
        if event.get("resolved"):
            lines.append(f"{TWICE} 설정 파일 기준 실제 값: {VALUE[event['after']]}")
        elif event.get("ambiguous"):
            lines.append("이 이름으로 된 줄이 이전이나 지금 표본에 둘 이상 있어(위조 줄이 섞였을 수 있음) 이전 값은 확인할 수 없습니다.")
        if (event.get("label") or "").startswith("com.apple."):
            lines.append(APPLE)
        command, why = _command(event, uid, whole)
        lines += [*tail, ORIGIN, *((why,) if why else ())]
        return Notice(TITLE, tuple(line for line in lines if line), command)
    if kind == "ambiguous":
        lines = [f"{span} 사이에 여러 번 나온 이름(식별값 {event['label_id'][:8]})의 줄 값이 바뀌었습니다.", TWICE]
        if event.get("plist_value"):
            lines.append(f"설정 파일 기준 실제 값: {VALUE[event['plist_value']]}")
    elif kind == "malformed":
        lines = [f"해석할 수 없는 줄 {event['count']}개가 바뀌었습니다(이름은 확인할 수 없음)."]
    elif event.get("known"):
        lines = [(f"이미 있던 이름 {event['count']}개의 설정이 한 번에 더 바뀌었습니다(이름은 격리 안 코드가 정할 수 있음). "
                  "명령은 안내하지 않습니다.")]
    else:
        lines = [(f"새 이름 {event['count']}개의 명시 설정이 한 번에 생겼습니다(이름은 격리 안 코드가 정할 수 있음). "
                  "명령은 안내하지 않습니다.")]
    return Notice(TITLE, tuple(line for line in [*lines, _phase(event), *tail, ORIGIN] if line))


def status_line(event: dict[str, Any], when: Callable[[float], str] = local_time) -> str:
    status, reason, counts = event["status"], REASON.get(event.get("reason", ""), "이유 미상"), event.get("counts", {})
    return {
        "none": (f"격리 실행 중 사용자 서비스 설정을 읽지 못해({reason}) {when(event['first'])}~{when(event['last'])} "
                 "사이의 변경은 확인하지 못했습니다."),
        "partial": (f"설정 목록에 해석할 수 없는 줄 {counts.get('malformed', 0)}개·여러 번 나온 이름 "
                    f"{counts.get('ambiguous', 0)}개가 있습니다(지울 수 없는 이상한 이름이 등록된 것일 수 있음). "
                    "그 줄과 이름의 변경은 이름 없이 알립니다."),
        "unknown": f"설정 목록이 너무 커서({counts.get('lines', 0)}줄) 읽지 않았습니다. 목록이 바뀌면 다시 알립니다."
        if event.get("reason") == "too_large"
        else "설정 목록의 형식이 낯설어 읽지 않았습니다(macOS가 형식을 바꿨을 수 있음).",
        "one_side": f"gui·user 중 한쪽만 읽혀 읽힌 쪽으로만 비교했습니다({reason}).",
        "conflict": "gui와 user의 값이 두 번 연속 서로 달라(평소에는 같음) 각각 따로 비교했습니다.",
        "cross_check": "설정 목록 출력과 launchd 설정 파일의 내용이 달랐습니다.",
        "record_reset": "감지 기록 파일을 읽지 못해 새로 시작했습니다(이전 기록은 옆에 보관).",
        "record_partial": f"감지 기록의 일부 항목을 읽지 못해 뺐습니다({counts.get('dropped', 0)}건).",
        "record_trimmed": f"감지 기록이 너무 많아 오래된 {counts.get('trimmed', 0)}건을 지웠습니다."
        + (f" 그중 {counts['warned']}건은 꺼짐으로 고정됐다는 경고입니다." if counts.get("warned") else ""),
        "handoff_too_large": "다른 명령이 넘긴 표본이 너무 커서 이어서 비교하지 못했습니다.",
        "last_too_large": "마지막 표본이 너무 커서 남기지 못했습니다. 감시하지 않던 시간의 변경을 놓칠 수 있습니다.",
        "switch_off": SWITCH_OFF,
    }.get(status, "감시 상태를 알 수 없습니다.")


def outside_warning(event: dict[str, Any]) -> str:
    """doctor's line for a non-Apple name fixed to disabled since the last kept sample (no
    command), or for a summary of many changes that holds one. Another DevRoster process may have
    watched that time and told it already, so the line does not say nobody watched."""
    again = " 다른 DevRoster 감시가 이미 알렸을 수 있고, 어디서 바꿨는지는 확인할 수 없습니다."
    if event["type"] == "flood":
        return (f"DevRoster가 마지막으로 확인한 뒤 사용자 서비스 {event['count']}개의 설정이 바뀌었고, 그중 꺼짐으로"
                " 고정된 것이 있습니다." + again)
    name, _ = display_label(event.get("label"), event["label_id"])
    return f"DevRoster가 마지막으로 확인한 뒤 {name}의 설정이 꺼짐으로 고정됐습니다." + again


def more_warnings(count: int) -> str:
    return f"꺼짐 고정 경고 {count}건이 더 있습니다."


def hidden_names(count: int) -> str:
    return f"여러 번 나온 이름 {count}개가 있고 설정 파일을 읽지 못해 이 이름들의 변경은 숨겨질 수 있습니다."


def fix(unseen: bool, warned: bool, hidden: bool) -> str:
    """doctor's fix for a ``warn``: what clears each reason present (only unseen notices clear by
    the app's 확인함)."""
    return " ".join(text for present, text in ((unseen, FIX_UNSEEN), (warned, FIX_WARNED), (hidden, FIX_HIDDEN))
                    if present)


def reminder(count: int) -> str:
    return f"확인하지 않은 사용자 서비스 설정 변경 감지 {count}건 — 앱 화면이나 devroster doctor에서 확인"


def cli_lines(notice: Notice) -> list[str]:
    """CLI stderr form: ``[DevRoster 경고] <title>``, indented lines, then the command if any."""
    out = [f"[DevRoster 경고] {notice.title}", *(f"  {line}" for line in notice.lines)]
    if notice.command:
        out.append(f"  직접 바꾸지 않았다면 되돌리려면: {notice.command}")
    return out


# The watch's steps, for its one-line log when a step is skipped (the log can reach stderr).
STEPS = {"store": "기록 폴더", "record": "새 버전 기록", "save": "기록 저장", "handoff": "넘김 표식", "tick": "표본 회차",
         "report": "알림 보고", "end": "실행 끝", "begin": "실행 시작", "serve": "넘김 따라보기", "unseen": "알림 읽기",
         "seen": "확인 표시", "child": "확인 서버 감시", "thread": "감시 스레드", "run log": "실행 로그",
         "outside": "감시 밖 비교", "unmark": "넘김 표식 지우기", "remind": "첫 안내", "start": "앱 시작 비교"}
