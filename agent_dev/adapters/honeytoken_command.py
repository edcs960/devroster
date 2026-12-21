"""``devroster honeytoken status|on|off|rotate`` and the doctor line of the decoy check (T-143).

What it shows is counts, states and place names, never a value. Turning the check off removes
only the decoy files DevRoster wrote; masking stored text and refusing voided conversations go
on either way (task-specs/T-143-plan.md §6).
"""

from agent_dev.adapters import honeytokens
from agent_dev.domain import honeytoken as ht

ROTATED = {
    "rotated": "미끼 값을 새로 바꿨습니다. 옛 값은 30일 동안 계속 감지합니다.",
    "deferred": "진행 중인 AI 실행이 있어 그 실행이 끝나면 미끼 값을 바꿉니다.",
    "capped": "30일이 안 된 은퇴 세대가 8개라 미끼 값 교체를 미뤘습니다. 가장 오래된 세대가 30일을 넘기면 바꿉니다.",
    "off": "출력 미끼 확인이 꺼져 있어 바꾸지 않았습니다. `devroster honeytoken on`으로 켜세요.",
    "": "미끼 값을 바꾸지 못했습니다. `devroster doctor`로 상태를 확인하세요.",
}


def run(args) -> dict:
    """One action; the result carries the status doctor shows and a line to read."""
    action = args.action
    left = honeytokens.switch(action == "on")["left"] if action in ("on", "off") else []
    outcome = honeytokens.rotate() if action == "rotate" else None
    message = "" if outcome is None else ROTATED.get(outcome, ROTATED[""])
    line = doctor_line()
    if outcome == "off" and line and line[0] == "warn":  # never started here, not turned off
        message = line[1]
    if not message:
        message = line[1] if line else "출력 미끼 확인이 꺼져 있습니다."
    if action == "off":
        message += " 저장 가림과 감지된 대화 이어하기 막기는 계속합니다."
    if left:  # checking stopped; the file DevRoster wrote is still there
        names = ", ".join(ht.PLACE_NAMES[place] for place in left)
        message += f" 미끼 파일({names})을 지우지 못했습니다."
        return {"check": honeytokens.status(), "message": message, "fix": "그 파일의 권한을 확인한 뒤 off를 다시 실행하세요.", "left": left}
    if action == "off":
        message += " DevRoster가 심은 미끼 파일은 지웠습니다."
    return {"check": honeytokens.status(), "message": message, "fix": line[2] if line else ""}


def doctor_line() -> tuple[str, str, str] | None:
    """(status, message, fix) for ``devroster doctor``; None while the check is off and was
    never used. Counts and place names only, never values."""
    state = honeytokens.status()
    if not state["exists"] and not state["enabled"]:
        return None
    if not state["readable"]:
        return (
            "warn",
            "출력 미끼 기록 파일을 읽지 못했습니다. 다음 AI 실행 때 다시 만들고 실행마다 알립니다.",
            f"관리 폴더의 {honeytokens.REGISTRY_SHOWN}이 링크나 다른 파일로 바뀌지 않았는지 확인하세요.",
        )
    if not state["exists"] and state.get("blocked"):
        return (
            "warn",
            "관리 폴더가 등록한 프로젝트 폴더 안이나 위에 있거나 프로젝트 목록을 읽지 못해 출력 미끼 확인을 시작하지 않았습니다.",
            "관리 폴더를 프로젝트 폴더 밖으로 옮기거나 프로젝트 목록을 확인하세요.",
        )
    if not state["exists"]:
        return "pass", "출력 미끼 확인이 켜져 있습니다. 첫 AI 실행 때 미끼를 심습니다.", ""
    if not state["enabled"]:
        return "pass", "출력 미끼 확인이 꺼져 있습니다.", ""
    problems = []
    if state["tampered"]:
        problems.append("미끼 기록 파일이 바뀌었거나 없어져 다시 만들었습니다")
    foreign = [ht.PLACE_NAMES[place] for place, value in state["places"].items() if value == "foreign"]
    if foreign:
        problems.append("미끼 자리에 DevRoster가 만들지 않은 항목이 있습니다(" + ", ".join(foreign) + ")")
    if state["rotation"] == "capped":
        problems.append("30일이 안 된 은퇴 세대가 8개라 미끼 값 교체를 미뤘습니다")
    if state["unwritten"]:
        problems.append(f"최근 감지 {state['unwritten']}건을 기록 파일에 쓰지 못했습니다")
    if state["suspect"]:
        problems.append("가림 목록을 읽지 못한 적이 있습니다")
    if state.get("stale"):
        problems.append(f"미끼 기록 잠금 자리에 지우지 못한 항목이 남아 있습니다({honeytokens.REGISTRY_SHOWN}.lock.stale-*)")
    if state["blocked"]:
        problems.append(
            "관리 폴더가 등록한 프로젝트 폴더 안이나 위에 있어 미끼를 심지 않았습니다"
            if state["blocked"] == "overlap"
            else "프로젝트 목록을 읽지 못해 미끼를 심지 않았습니다"
        )
    if problems:
        fix = "저장소가 관리 폴더에 쓰는 링크를 두었는지 확인하세요."
        if state["blocked"] == "overlap":
            fix = "관리 폴더를 프로젝트 폴더 밖으로 옮기세요. " + fix
        if foreign:
            fix = "그 항목을 확인해 지우면 다음 AI 실행 때 다시 심습니다. " + fix
        return "warn", ". ".join(problems) + ".", fix
    planted = sum(value == "ok" for value in state["places"].values())
    extra = ", 교체 대기 중" if state["rotation"] in ("pending", "writing") else ""
    message = f"출력 미끼 확인이 켜져 있습니다(미끼 {planted}곳, 은퇴 세대 {state['retired']}개{extra})."
    if planted < len(ht.PLACES):
        message += " 빠진 미끼는 다음 AI 실행 때 심습니다."
    return "pass", message, ""
