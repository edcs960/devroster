"""What ``explain`` says about a task: one Korean sentence and next action per reason code.

The CLI (`task explain`), the work room, the messenger and the dashboard read the same table
(T-107 D7). ``{task}`` in an action is the task ID."""

REPEAT_ACTION = (
    "실패한 검사 출력을 확인하고 작업 폴더에서 원인을 고친 뒤 이어서 실행하세요. 아무것도 바꾸지 않고 이어서 "
    "실행하면 같은 검사가 다시 실패해 곧 멈춥니다. 작업실 '차단 원인'에 시도별 기록이 나오면 시도마다 실패한 검사와 "
    "바뀐 파일을 비교할 수 있습니다(CLI: devroster task explain {task}의 blocked_report). 원인을 알면 메모를 붙여 "
    "한 번 더 시도할 수 있습니다(devroster task resume {task} --note FILE). 범위를 바꿔야 하면 "
    "작업을 취소하고 새 계획을 승인하세요. (devroster task resume {task})"
)

# T-176: a person's note waits for the next resume; the action names where the retry starts.
NOTE_READY = "이어서 실행하면 사람 메모와 함께 {target} 단계부터 {n}단계를 다시 실행합니다(AI 호출이 생깁니다). (devroster task resume {task})"
NOTE_KEPT = "사람 메모는 준비된 채 남아 있습니다. 위 원인을 해결하고 이어서 실행하면 메모와 함께 실행됩니다."

REASONS: dict[str, tuple[str, str]] = {
    "DESIGN_APPROVAL_REQUIRED": ("현재 설계 승인이 없거나 무효가 되었습니다.", "최신 설계 버전을 검토하고 승인하세요."),
    "PLAN_APPROVAL_REQUIRED": ("계획 승인이 없거나 무효가 되었습니다.", "계획을 검토하고 승인하세요. (devroster plan approve PLAN-ID)"),
    "SNAPSHOT_MISSING": ("작업 실행 조건(스냅샷)이 아직 없습니다.", "연결된 계획을 승인하면 실행 조건과 작업 폴더가 준비됩니다."),
    "DEPENDENCY_PENDING": ("선행 작업이 끝나지 않았습니다.", "선행 작업을 먼저 완료하세요."),
    "EXECUTION_DISABLED": ("이 작업 공간은 승인 기반 실행이 꺼져 있습니다(기존 자료를 옮겨 온 작업 공간).", "이전 비교 결과를 확인한 뒤 터미널에서 실행을 켜세요: devroster refactor configure execute"),
    "CAPACITY_WAIT": ("AI 도구 사용량 한도로 대기 중입니다.", "한도가 풀린 뒤 이어서 실행하세요. (devroster task resume {task})"),
    "OPEN_FINDINGS": ("검토 지적 사항이 남아 있습니다.", "담당 단계와 아래 근거를 확인한 뒤 이어서 실행하세요."),
    "VERIFICATION_FAILED": ("최근 필수 검증이 통과하지 않았습니다.", "검증 근거를 확인하고 수정한 뒤 다시 검증하세요."),
    "SNAPSHOT_RELOCATION": ("다른 작업 공간의 폴더를 가리키는 과거 실행 조건입니다.", "대상 저장소 설정을 확인하고 새 계획·작업을 승인하세요. 과거 작업은 이어서 실행하지 않습니다."),
    "RUNNER_CONFIGURATION": ("승인된 실행 조건에 사용 가능한(로그인된) AI 도구가 없습니다.", "AI 도구 설정을 확인하고 작업을 새로 승인하세요. 승인된 실행 조건은 바뀌지 않습니다."),
    "WORKFLOW_APPROVAL_PENDING": ("단계 승인을 기다리고 있습니다. 오류가 아닙니다.", "작업실의 '실행 상태·단계 승인'에서 결과를 확인하고 승인·반려한 뒤 이어서 실행하세요. 개발 흐름 화면의 실행 탭에서도 할 수 있습니다."),
    "EXECUTION_STOPPED": ("실행이 중간에 멈췄습니다. 실행하던 프로그램이 끝나 단계가 완료되지 않았습니다.", "이어서 실행하면 멈춘 단계부터 다시 합니다. 그 단계가 권한 밖 파일을 바꿨다면 먼저 확인을 요청합니다. (devroster task resume {task})"),
    "TASK_BLOCKED": ("작업이 차단되었습니다.", "최근 기록에서 원인을 해결한 뒤 이어서 실행하세요. (devroster task resume {task})"),
    "VERIFICATION_PENDING": ("단계 실행이 끝났고 완료 확인(검증)이 남았습니다.", "검증을 실행하세요. (devroster task verify {task})"),
    "REVIEW_PENDING": ("검증을 통과했습니다. 게시와 완료 처리가 남았습니다.", "변경 검토 후 게시하고 완료하세요. 로컬 완료면 완료할 때 기본 브랜치에 병합되고, GitHub 방식이면 PR·CI 통과가 필요합니다."),
    "FEEDBACK_PENDING": ("사용자 피드백을 반영할 수정 계획 승인이 필요합니다.", "피드백을 검토하고 새 계획을 승인하세요."),
    "INTERRUPTED_CHANGES": ("중단된 단계가 역할 권한 밖의 파일 변경을 남겼습니다. 변경은 작업 폴더의 .attempts에 복사해 두었습니다.", "복사본을 확인한 뒤 이어서 실행하면 그 파일들을 단계 시작 시점으로 되돌리고 다시 실행합니다. (devroster task resume {task})"),
    "BUDGET_PAUSE": ("예상 비용이 설정한 예산에 도달해 다음 AI 호출 전에 멈췄습니다.", "사용량을 확인한 뒤 계속하려면 이어서 실행하세요. 이어서 실행하면 예산만큼 더 진행하고 다시 멈춥니다. (devroster task resume {task})"),
    "SKILLS_CHANGED": ("이 작업의 단계나 검사가 작업 폴더의 .ai/skills를 바꿔 다음 AI 호출 전에 멈췄습니다. 역할은 계속 승인 때 고정한 스킬만 받습니다.", "실행 기록의 '스킬 확인'에서 바뀐 파일을 확인하세요. 의도한 변경이면 이어서 실행(본 상태 그대로 확인한 것으로 기록), 아니면 작업 폴더에서 되돌린 뒤 이어서 실행하세요. 바뀐 스킬은 병합 뒤 새로 승인한 작업부터 쓰입니다. (devroster task resume {task})"),
    "SKILL_UNAVAILABLE": ("승인한 스킬을 확인하지 못해 다음 AI 호출 전에 멈췄습니다(승인 사본이 없거나 바뀜·실행 중 등록한 비밀값, 또는 카탈로그 스킬 캐시가 바뀜).", "카탈로그 스킬이면 관리 폴더 skills 아래 그 스킬의 캐시 폴더를 지우고 devroster skills sync로 다시 받은 뒤 이어서 실행하세요. 그 스킬 없이 계속하려면 이어서 실행하고, 승인 때 내용이 꼭 필요하면 계획을 새로 승인하세요. (devroster task resume {task})"),
    "DAILY_CAP": ("오늘 종량제 추정 비용이 하루 상한에 도달했거나 상한·사용량을 읽지 못해 다음 AI 호출 전에 멈췄습니다. 진행 중이던 호출은 끝까지 실행했습니다.", "/usage에서 오늘 사용량을 확인하세요. 계속하려면 프로젝트 설정 → 예상 비용에서 하루 상한을 올리거나 비운 뒤, 또는 내일(이 컴퓨터 시간 자정 이후) 이어서 실행하세요. 상한 아래가 되면 이어서 실행할 때 그대로 계속합니다. (devroster task resume {task})"),
    "READY_RUN_LIMIT": ("준비된 작업 차례 실행의 관문이 다음 AI 호출 전에 멈췄습니다(실행 한도·하루 상한 변경·가격 모름·비용 설정 변경·예산 초과·시간 상한·지금 멈춤 중 하나). 진행 중이던 호출은 끝까지 실행했습니다.", "차례 실행 결과에서 멈춘 이유를 확인하고, 차례 실행이 끝난 뒤 이어서 실행하세요. (devroster task resume {task})"),  # T-172
    "EXECUTION_LIMIT_REACHED": ("승인된 실행 횟수 또는 AI 실행 시간을 모두 사용했습니다.", "사용량과 지적 사항을 확인하세요. 추가 범위는 새 작업으로 승인해야 하며, 이어서 실행해도 한도는 초기화되지 않습니다."),
    "LEGACY_RECORD": ("기존 방식으로 관리되는 작업입니다.", "기존 체크포인트와 기존 명령으로 진행하세요."),
    "OPERATOR_ACTION_REQUIRED": ("검토 단계가 되돌아갈 단계를 허용된 단계 중에서 고르지 못해 사람의 판단이 필요합니다.", "검토 지적과 근거를 확인하고 작업 폴더에서 고친 뒤 이어서 실행하세요. 범위를 바꿔야 하면 새 계획을 승인하세요. (devroster task resume {task})"),
    "EXECUTION_INTERRUPTED": ("실행 중 예상하지 못한 오류로 단계가 중단되었습니다.", "실행 기록에서 멈춘 단계를 확인한 뒤 이어서 실행하세요. 같은 자리에서 다시 멈추면 작업을 취소하고 새 계획을 승인하세요. (devroster task resume {task})"),
    "VERIFICATION_CHANGED_SOURCE": ("검증 단계가 소스를 바꾸거나 Git HEAD를 옮겼습니다(예: 시험 스크립트가 git commit을 실행함).", "변경 검토 화면에서 작업 브랜치에 DevRoster가 만들지 않은 커밋을 확인해 되돌린 뒤 이어서 실행하세요. (devroster task resume {task})"),
    "REPEATED_FAILURE": ("같은 검사 실패가 반복되어 멈췄습니다(다른 접근 메모 1회 뒤).", REPEAT_ACTION),
    "UNCHANGED_RETRY": ("수정 단계가 파일을 바꾸지 않아 같은 실패가 반복될 것으로 보고 멈췄습니다.", REPEAT_ACTION),
    # T-170: the reentry budget of a finding ran out (the block's cause, never guessed from its text).
    "REENTRY_SPENT": ("같은 지적으로 앞 단계에 되돌아가 고치는 횟수(재진입 한도)를 모두 써서 멈췄습니다.", REPEAT_ACTION),
    # T-176: the generic wording; explain names the target and the step count (note_ready).
    "RESUME_NOTE_READY": ("사람 메모가 준비되어 있습니다.", "이어서 실행하면 사람 메모와 함께 멈춘 단계부터 다시 실행합니다(AI 호출이 생깁니다). (devroster task resume {task})"),
}

POLICY_ACTION = "위 사유의 안내를 따르세요. 이어서 실행할 수 있으면: devroster task resume {task}"


# When no reason applies: a finished task, a running one, or one that can start.
IDLE_TERMINAL = "실행할 일이 없습니다. 끝난 작업의 근거는 그대로 볼 수 있습니다."
IDLE_RUNNING = "실행 중입니다. 끝날 때까지 기다리세요."
IDLE_READY = "실행하세요. (devroster task run {task})"


def note_ready(target: str, steps: int, task: str, *, kept: bool = False) -> tuple[str, str]:
    """RESUME_NOTE_READY naming where the note's retry starts; ``kept``: a later stop comes first."""
    action = NOTE_READY.format(target=target, n=steps, task=task)
    return (NOTE_KEPT if kept else REASONS["RESUME_NOTE_READY"][0]), action


def text(code: str, task: str) -> tuple[str, str]:
    """``(message, action)`` for a known ``code``; KeyError for an unknown one."""
    message, action = REASONS[code]
    return message, action.format(task=task)


# Internal reasons a blocked step records that are worded as another code.
ALIASES = {"RED_CHECK_PASSED": "VERIFICATION_FAILED", "WORKFLOW_VERIFICATION_FAILED": "VERIFICATION_FAILED"}


def internal(reason: str) -> bool:
    """True for a reason that is an internal code (``WORKFLOW_VERIFICATION_FAILED``), not a sentence."""
    return bool(reason) and all(c.isascii() and (c.isupper() or c == "_") for c in reason)


def wording(reason: str, code: str) -> str:
    """The REASONS key that words an internal ``reason`` recorded with error ``code``."""
    if reason in REASONS:
        return reason
    if reason in ALIASES:
        return ALIASES[reason]
    return code if code in REASONS else "TASK_BLOCKED"


def dependencies(pending: list[str]) -> str:
    """The DEPENDENCY_PENDING sentence naming the tasks it waits for."""
    return f"선행 작업이 끝나지 않았습니다({', '.join(pending)})."
