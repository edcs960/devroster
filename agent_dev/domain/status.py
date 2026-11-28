"""Canonical lifecycle states, separate from legacy storage strings."""

from enum import StrEnum


class ProjectStatus(StrEnum):
    DRAFT = "draft"
    PLANNING = "planning"
    ACTIVE = "active"
    REVIEW_PENDING = "review_pending"
    COMPLETED = "completed"
    ARCHIVED = "archived"


class TaskStatus(StrEnum):
    PLANNED = "planned"
    APPROVAL_PENDING = "approval_pending"
    READY = "ready"
    RUNNING = "running"
    BLOCKED = "blocked"
    WAITING_FOR_CAPACITY = "waiting_for_capacity"
    VERIFYING = "verifying"
    PR_READY = "pr_ready"
    USER_REVIEW = "user_review"
    FEEDBACK_REQUIRED = "feedback_required"
    COMPLETED = "completed"
    CANCELLED = "cancelled"


class PhaseAttemptStatus(StrEnum):
    QUEUED = "queued"
    RUNNING = "running"
    PASSED = "passed"
    FAILED = "failed"
    INTERRUPTED = "interrupted"
    SUPERSEDED = "superseded"
    WAITING_FOR_CAPACITY = "waiting_for_capacity"


# Plain-language (label, explanation) per task state, for screens and messages.
STATE_TEXT = {
    "planned": ("계획 작성 중", "요구사항과 실행 계획을 정리하는 단계입니다."),
    "approval_pending": ("승인을 기다려요", "설계와 계획을 확인한 뒤 승인하면 작업을 준비합니다."),
    "ready": ("시작할 수 있어요", "작업 준비가 끝났습니다. 필요한 조치를 확인하세요."),
    "running": ("작업 진행 중", "AI가 작업 중입니다. 진행 단계와 결과가 자동으로 갱신됩니다."),
    "blocked": ("문제 해결이 필요해요", "작업이 멈췄습니다. 아래 원인과 해결 안내를 확인하세요."),
    "waiting_for_capacity": (
        "실행 여유를 기다려요",
        "사용량 한도 또는 실행 가능한 AI가 준비될 때까지 기다립니다.",
    ),
    "verifying": (
        "결과 검증이 필요해요",
        "개발 단계가 끝났습니다. 테스트와 필수 검사를 확인하세요.",
    ),
    "pr_ready": ("변경사항 검토 준비", "검증이 끝났습니다. 변경사항과 게시 정책을 검토하세요."),
    "user_review": ("최종 확인을 기다려요", "PR과 CI 결과를 확인하고 완료 여부를 결정하세요."),
    "feedback_required": ("수정 요청을 반영해요", "피드백을 확인하고 수정 계획을 승인해야 합니다."),
    "completed": ("완료", "작업이 완료되었습니다. 기록과 검증 결과를 확인할 수 있습니다."),
    "cancelled": ("취소됨", "취소된 작업입니다. 기존 기록은 계속 확인할 수 있습니다."),
}


# T-24 K3: one wording and one grouping per task state for every screen (lists, badges, chips,
# summaries). STATE_TEXT above stays the longer sentence form for details and messenger replies.
STATE_LABEL = {
    "planned": "계획됨", "approval_pending": "승인 대기", "ready": "실행 준비", "running": "실행 중",
    "blocked": "차단됨", "waiting_for_capacity": "AI 사용량 대기", "verifying": "검증 중",
    "pr_ready": "게시 준비", "user_review": "사용자 검토", "feedback_required": "피드백 필요",
    "completed": "완료", "cancelled": "취소됨",
}
# Grouped by what the user should do about them (the usage report's contract).
STATE_GROUP = {
    "ready": "in_progress", "running": "in_progress", "verifying": "in_progress", "waiting_for_capacity": "in_progress",
    "approval_pending": "needs_user", "user_review": "needs_user", "feedback_required": "needs_user", "pr_ready": "needs_user",
    "blocked": "blocked", "planned": "planned", "completed": "completed", "cancelled": "cancelled",
}
GROUP_LABEL = {
    "blocked": "조치 필요", "needs_user": "확인·승인 필요", "in_progress": "진행 중", "planned": "계획 중",
    "completed": "완료", "cancelled": "취소됨",
}
# Verification gate names shown to people (unknown gates show their own name).
GATE_LABELS = {"diff_check": "변경 형식 검사", "lint": "코드 형식 검사", "test": "자동 테스트", "build": "빌드", "unit": "단위 테스트"}
