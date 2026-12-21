"""Pure transition policies; facts are supplied by the application, never inferred.

These policies do not authorize legacy execution or perform persistence.
Callers must gather trustworthy evidence and commit with an optimistic lock.
"""

from dataclasses import dataclass
from types import MappingProxyType

from agent_dev.domain.errors import DomainError, ErrorCode
from agent_dev.domain.status import PhaseAttemptStatus, ProjectStatus, TaskStatus


@dataclass(frozen=True)
class TransitionContext:
    design_approved: bool = False
    plan_approved: bool = False
    snapshot_created: bool = False
    dependencies_completed: bool = False
    preflight_passed: bool = False
    lease_acquired: bool = False
    capacity_exhausted: bool = False
    phases_passed: bool = False
    verification_passed: bool = False
    pr_created: bool = False
    ci_passed: bool = False
    user_approved: bool = False
    merge_policy_satisfied: bool = False
    no_blocking_findings: bool = False
    expected_version: int | None = None
    current_version: int | None = None


PROJECT_TRANSITIONS = MappingProxyType(
    {
        ProjectStatus.DRAFT: frozenset({ProjectStatus.PLANNING, ProjectStatus.ARCHIVED}),
        ProjectStatus.PLANNING: frozenset({ProjectStatus.ACTIVE, ProjectStatus.ARCHIVED}),
        ProjectStatus.ACTIVE: frozenset({ProjectStatus.REVIEW_PENDING, ProjectStatus.ARCHIVED}),
        ProjectStatus.REVIEW_PENDING: frozenset({ProjectStatus.COMPLETED, ProjectStatus.ARCHIVED}),
        ProjectStatus.COMPLETED: frozenset({ProjectStatus.ARCHIVED}),
        ProjectStatus.ARCHIVED: frozenset(),
    }
)

_TASK_FORWARD = {
    TaskStatus.PLANNED: {TaskStatus.APPROVAL_PENDING},
    TaskStatus.APPROVAL_PENDING: {TaskStatus.READY},
    TaskStatus.READY: {TaskStatus.RUNNING},
    TaskStatus.RUNNING: {TaskStatus.VERIFYING, TaskStatus.WAITING_FOR_CAPACITY},
    TaskStatus.WAITING_FOR_CAPACITY: {TaskStatus.READY},
    TaskStatus.VERIFYING: {TaskStatus.PR_READY},
    TaskStatus.PR_READY: {TaskStatus.USER_REVIEW},
    TaskStatus.USER_REVIEW: {TaskStatus.COMPLETED, TaskStatus.FEEDBACK_REQUIRED},
    TaskStatus.FEEDBACK_REQUIRED: {TaskStatus.APPROVAL_PENDING},
    TaskStatus.BLOCKED: {TaskStatus.READY},
    TaskStatus.COMPLETED: set(),
    TaskStatus.CANCELLED: set(),
}
TASK_TRANSITIONS = MappingProxyType(
    {
        state: frozenset(
            targets | ({TaskStatus.BLOCKED, TaskStatus.CANCELLED} - {state})
            if state not in {TaskStatus.COMPLETED, TaskStatus.CANCELLED}
            else targets
        )
        for state, targets in _TASK_FORWARD.items()
    }
)
del _TASK_FORWARD

PHASE_ATTEMPT_TRANSITIONS = MappingProxyType(
    {
        PhaseAttemptStatus.QUEUED: frozenset(
            {
                PhaseAttemptStatus.RUNNING,
                PhaseAttemptStatus.WAITING_FOR_CAPACITY,
            }
        ),
        PhaseAttemptStatus.RUNNING: frozenset(
            {
                PhaseAttemptStatus.PASSED,
                PhaseAttemptStatus.FAILED,
                PhaseAttemptStatus.INTERRUPTED,
                PhaseAttemptStatus.SUPERSEDED,
                PhaseAttemptStatus.WAITING_FOR_CAPACITY,
            }
        ),
        PhaseAttemptStatus.PASSED: frozenset(),
        PhaseAttemptStatus.FAILED: frozenset(),
        PhaseAttemptStatus.INTERRUPTED: frozenset(),
        PhaseAttemptStatus.SUPERSEDED: frozenset(),
        # Resuming capacity creates a new attempt, not a queued version of this one.
        PhaseAttemptStatus.WAITING_FOR_CAPACITY: frozenset(),
    }
)


def _check_version(context: TransitionContext) -> None:
    expected, current = context.expected_version, context.current_version
    if expected is None and current is None:
        return
    if type(expected) is not int or type(current) is not int or expected < 0 or current < 0:
        raise DomainError(ErrorCode.INVALID_INPUT, "버전 값은 0 이상의 정수여야 합니다.")
    if expected != current:
        raise DomainError(ErrorCode.STALE_VERSION, "그 사이 상태가 바뀌었습니다. 화면을 새로 고친 뒤 다시 시도하세요.")


def _require(fact: bool, code: ErrorCode, message: str) -> None:
    if fact is not True:
        raise DomainError(code, message)


_DEFAULT_CONTEXT = TransitionContext()


def transition_task(
    current: TaskStatus,
    target: TaskStatus,
    context: TransitionContext = _DEFAULT_CONTEXT,
) -> TaskStatus:
    if not isinstance(current, TaskStatus) or not isinstance(target, TaskStatus):
        raise DomainError(ErrorCode.INVALID_INPUT, "작업 상태 전이에는 TaskStatus 값이 필요합니다.")
    _check_version(context)
    if target not in TASK_TRANSITIONS[current]:
        raise DomainError(ErrorCode.POLICY_VIOLATION, "지금 상태에서는 작업을 그 상태로 바꿀 수 없습니다.")

    if target == TaskStatus.READY:
        _require(
            context.design_approved,
            ErrorCode.APPROVAL_REQUIRED,
            "현재 디자인 승인이 필요합니다. 디자인을 승인한 뒤 다시 시도하세요.",
        )
        _require(
            context.plan_approved, ErrorCode.APPROVAL_REQUIRED, "현재 계획 승인이 필요합니다. 계획을 승인한 뒤 다시 시도하세요."
        )
        _require(context.snapshot_created, ErrorCode.POLICY_VIOLATION, "실행 조건(스냅샷)이 없습니다. 작업을 다시 준비하세요.")
    elif target == TaskStatus.RUNNING:
        _require(
            context.dependencies_completed, ErrorCode.POLICY_VIOLATION, "먼저 끝나야 하는 작업이 아직 끝나지 않았습니다."
        )
        _require(context.preflight_passed, ErrorCode.POLICY_VIOLATION, "사전 점검을 먼저 통과해야 합니다.")
        _require(context.lease_acquired, ErrorCode.LEASE_CONFLICT, "작업 점유가 없습니다. 다른 실행이 이 작업을 쓰고 있는지 확인하세요.")
    elif target == TaskStatus.VERIFYING:
        _require(context.phases_passed, ErrorCode.POLICY_VIOLATION, "해당 단계가 아직 모두 끝나지 않았습니다.")
    elif target == TaskStatus.WAITING_FOR_CAPACITY:
        _require(
            context.capacity_exhausted,
            ErrorCode.POLICY_VIOLATION,
            "아직 시도할 수 있는 실행기가 남아 있습니다.",
        )
    elif target == TaskStatus.PR_READY:
        _require(
            context.verification_passed, ErrorCode.VERIFICATION_FAILED, "필수 검사를 통과하지 못했습니다. 검사 결과를 확인하세요."
        )
    elif target == TaskStatus.USER_REVIEW:
        _require(context.pr_created, ErrorCode.POLICY_VIOLATION, "PR이 아직 없습니다. 먼저 게시하세요.")
        _require(context.ci_passed, ErrorCode.VERIFICATION_FAILED, "필수 CI 검사를 통과하지 못했습니다. CI 결과를 확인하세요.")
    elif target == TaskStatus.COMPLETED:
        _require(context.user_approved, ErrorCode.APPROVAL_REQUIRED, "사용자 승인이 필요합니다.")
        _require(
            context.merge_policy_satisfied, ErrorCode.POLICY_VIOLATION, "병합 조건을 아직 채우지 못했습니다."
        )
        _require(
            context.no_blocking_findings, ErrorCode.POLICY_VIOLATION, "막는 검토 지적이 남아 있습니다. 지적을 해결한 뒤 다시 시도하세요."
        )
    return target


def transition_project(current: ProjectStatus, target: ProjectStatus) -> ProjectStatus:
    if not isinstance(current, ProjectStatus) or not isinstance(target, ProjectStatus):
        raise DomainError(
            ErrorCode.INVALID_INPUT, "프로젝트 상태 전이에는 ProjectStatus 값이 필요합니다."
        )
    if target not in PROJECT_TRANSITIONS[current]:
        raise DomainError(ErrorCode.POLICY_VIOLATION, "지금 상태에서는 프로젝트를 그 상태로 바꿀 수 없습니다.")
    return target


def transition_phase_attempt(
    current: PhaseAttemptStatus,
    target: PhaseAttemptStatus,
) -> PhaseAttemptStatus:
    if not isinstance(current, PhaseAttemptStatus) or not isinstance(target, PhaseAttemptStatus):
        raise DomainError(
            ErrorCode.INVALID_INPUT, "단계 상태 전이에는 PhaseAttemptStatus 값이 필요합니다."
        )
    if target not in PHASE_ATTEMPT_TRANSITIONS[current]:
        raise DomainError(ErrorCode.POLICY_VIOLATION, "지금 상태에서는 단계 시도를 그 상태로 바꿀 수 없습니다.")
    return target
