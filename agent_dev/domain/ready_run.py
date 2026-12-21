"""Running a plan's ready tasks one after another (T-172): the rules, no outside access.

The loop (adapters/ready_run_loop) picks the targets with ``select``, runs each task, sorts its
result with ``classify`` and asks ``after`` whether to go on. ``status`` rebuilds a run from its
events and lease. ``confirm_input`` is what the start confirmation digest covers: what a person
saw (targets, cap, prices, the run limit), never today's spend, which moves all the time.
Events carry IDs, codes and numbers only: no titles, reason sentences or paths (plan 3.14).
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any, cast

from agent_dev.domain.content import digest
from agent_dev.domain.status import TaskStatus
from agent_dev.domain.task_reasons import ALIASES, REASONS, text

STARTED = "ReadyRunStarted"
TASK_STARTED = "ReadyRunTaskStarted"
TASK_FINISHED = "ReadyRunTaskFinished"
STOP_REQUESTED = "ReadyRunStopRequested"
FINISHED = "ReadyRunFinished"
KINDS = frozenset({STARTED, TASK_STARTED, TASK_FINISHED, STOP_REQUESTED, FINISHED})
# Per-task events stay out of the notification outbox (D32): the summary goes out once at the end.
TASK_KINDS = frozenset({TASK_STARTED, TASK_FINISHED})
LEASE = "ready-run"
LIMIT = 50  # targets in one run; the rest wait for the next one (OVER_LIMIT)
STREAK = 2  # blocked tasks in a row that stop the run (D8)

DONE_STATES = frozenset({TaskStatus.COMPLETED, TaskStatus.CANCELLED, TaskStatus.PR_READY, TaskStatus.USER_REVIEW})
FINISHED_STATES = frozenset({TaskStatus.PR_READY, TaskStatus.USER_REVIEW, TaskStatus.COMPLETED})

# Why a task of the plan is not a target (plan 3.2).
EXCLUSIONS = ("DEPENDENCIES", "APPROVAL_INVALID", "NO_SNAPSHOT", "NOT_READY", "INTERRUPTED_RUN", "RUNNING_ELSEWHERE", "OVER_LIMIT")
# Why a target was passed over just before it ran (plan 3.10).
SKIPS = ("ALREADY_DONE", "STATE_CHANGED", "APPROVAL_INVALID", "DEPENDENCIES")
OUTCOMES = ("pr_ready", "blocked", "step_approval", "capacity", "skipped", "busy", "failed")
# The run guard's stop codes (plan 3.15): the call it refused leaves the task blocked(READY_RUN_LIMIT).
TRIPPED = (
    "RUN_BUDGET",
    "DAILY_CAP_REMOVED",
    "PRICE_UNKNOWN",
    "COST_SETTINGS_CHANGED",
    "BUDGET_EXCEEDED",
    "RUN_TIME_LIMIT",
    "USER_STOP_NOW",
    "LEASE_LOST",
    "DRIFT_POLICY_CHANGED",
    "USAGE_UNRECORDED",
    "READ_FAILED",
)
STOPS = (
    "DONE",
    "USER_STOP",
    "DAILY_CAP",
    "BUDGET_PAUSE",
    "MEMORY_LOW",
    "LEFTOVER_PROCESS",
    "BLOCKED_STREAK",
    "CAPACITY",
    "RUN_FAILED",
    "INTERRUPTED",
    *TRIPPED,
)
PLAN_CODES = frozenset(
    {
        "AWAITING_WORKFLOW_APPROVAL",
        "WORKFLOW_APPROVAL_REJECTED",
        "READY_RUN_LIMIT",
        "BLOCKED",
        "UNEXPECTED_STATE",
        "LEASE_CONFLICT",
        "EXECUTION_FAILED",
        *STOPS,
        *SKIPS,
    }
)
# A blocked task's code is kept only when it is one of these; anything else is BLOCKED, so a
# value that merely looks like a code (an access key ID) never reaches an event (plan 3.6).
KNOWN_CODES = frozenset(REASONS) | frozenset(ALIASES) | PLAN_CODES
IMMEDIATE = {"DAILY_CAP": "DAILY_CAP", "BUDGET_PAUSE": "BUDGET_PAUSE", **{code: code for code in TRIPPED}}

LABELS: dict[str, str] = {
    # outcomes
    "pr_ready": "게시 준비",
    "blocked": "차단",
    "step_approval": "단계 승인 대기",
    "capacity": "사용량 한도 대기",
    "skipped": "건너뜀",
    "busy": "저장소 사용 중이라 건너뜀",
    "failed": "실행 실패",
    "queued": "대기",
    "running": "실행 중",
    "not_started": "시작 안 함",
    # run states
    "stopping": "멈추는 중",
    "finished": "끝남",
    "stopped": "멈춤",
    "interrupted": "중단됨(앱 종료나 오류)",
    # exclusions and skips
    "DEPENDENCIES": "선행 작업이 아직 끝나지 않음",
    "APPROVAL_INVALID": "설계·계획이 바뀌어 다시 승인 필요",
    "NO_SNAPSHOT": "실행 조건이 없거나 맞지 않아 다시 승인 필요",
    "NOT_READY": "실행할 수 있는 상태가 아님",
    "INTERRUPTED_RUN": "중단된 실행 — 먼저 이어서 실행",
    "RUNNING_ELSEWHERE": "다른 실행 중",
    "OVER_LIMIT": "이번 차례에서 빠짐(다음에 다시)",
    "ALREADY_DONE": "이미 끝남",
    "STATE_CHANGED": "확인한 뒤 작업 상태가 바뀜",
    # stops
    "DONE": "모든 대상을 처리함",
    "USER_STOP": "사용자가 멈춤(다음 작업부터)",
    "USER_STOP_NOW": "사용자가 멈춤(다음 AI 호출 전)",
    "DAILY_CAP": "하루 상한에 닿았거나 읽지 못함",
    "DAILY_CAP_REMOVED": "실행 중 하루 상한이 지워짐",
    "BUDGET_PAUSE": "작업 예산 일시정지",
    "BUDGET_EXCEEDED": "일시정지가 꺼진 작업이 예산을 넘음",
    "RUN_BUDGET": "이번 실행 한도에 닿음",
    "PRICE_UNKNOWN": "가격을 모르는 호출이 생김",
    "COST_SETTINGS_CHANGED": "실행 중 단가·환율·결제 방식이 바뀜",
    "DRIFT_POLICY_CHANGED": "드리프트 검사 AI의 결제 방식이 바뀜",
    "USAGE_UNRECORDED": "드리프트 검사 사용량이 기록되지 않아 비용을 모름",
    "RUN_TIME_LIMIT": "실행 시간 12시간이 지남",
    "READ_FAILED": "비용·실행 상태를 읽지 못함",
    "LEASE_LOST": "차례 실행 점유를 잃음",
    "MEMORY_LOW": "메모리 여유가 부족함",
    "LEFTOVER_PROCESS": "이전 작업의 AI 도구 프로세스가 남아 있음",
    "BLOCKED_STREAK": "차단이 연속 2번 나옴",
    "CAPACITY": "AI 도구 사용량 한도",
    "RUN_FAILED": "작업 실행 중 오류",
    "INTERRUPTED": "앱 종료나 오류로 중단됨",
    # codes of a single task
    "AWAITING_WORKFLOW_APPROVAL": "단계 승인 대기",
    "WORKFLOW_APPROVAL_REJECTED": "단계 승인이 반려됨",
    "READY_RUN_LIMIT": "실행 관문이 다음 AI 호출을 막음",
    "BLOCKED": "차단(원인은 작업 기록 참고)",
    "UNEXPECTED_STATE": "예상하지 못한 실행 결과",
    "LEASE_CONFLICT": "저장소 사용 중",
    "EXECUTION_FAILED": "실행 중 오류",
}


def label(code: str) -> str:
    """The Korean name of an outcome, state or code (the code itself only for a REASONS-only code)."""
    if code in LABELS:
        return LABELS[code]
    return REASONS[code][0] if code in REASONS else LABELS["BLOCKED"]


def advice(code: str, task: str) -> tuple[str, str] | None:
    """``task_reasons.text`` for a code it knows (KeyError never reaches a caller), else None."""
    code = "WORKFLOW_APPROVAL_PENDING" if code == "AWAITING_WORKFLOW_APPROVAL" else ALIASES.get(code, code)
    return text(code, task) if code in REASONS else None


def order(tasks: Sequence[Mapping[str, Any]], planned: Sequence[str]) -> list[Mapping[str, Any]]:
    """The tasks in the plan's order (PlanCreated/PlanTasksMaterialized task_ids), the rest after
    in the order given (rowid)."""
    rank = {task_id: index for index, task_id in enumerate(dict.fromkeys(planned))}
    return sorted(tasks, key=lambda task: rank.get(str(task["id"]), len(rank)))


def select(tasks: Sequence[Mapping[str, Any]], planned: Sequence[str] = ()) -> dict[str, Any]:
    """Targets and exclusions of a plan.

    Each task: ``id``, ``state``, ``approved`` (store.approved), ``snapshot`` (its snapshot is
    there and matches), ``pending`` (predecessors not completed), ``lease`` (its task lease
    is alive). A finished task is only counted (``passed_count``)."""
    targets: list[str] = []
    excluded: list[dict[str, Any]] = []
    passed = 0
    for task in order(tasks, planned):
        task_id, state = str(task["id"]), str(task["state"])
        code = ""
        if state in DONE_STATES:
            passed += 1
            continue
        if state == TaskStatus.RUNNING:
            code = "RUNNING_ELSEWHERE" if task.get("lease") else "INTERRUPTED_RUN"
        elif state != TaskStatus.READY:
            code = "NOT_READY"
        elif not task.get("approved"):
            code = "APPROVAL_INVALID"
        elif not task.get("snapshot"):
            code = "NO_SNAPSHOT"
        elif task.get("pending"):
            code = "DEPENDENCIES"
        elif len(targets) >= LIMIT:
            code = "OVER_LIMIT"
        if not code:
            targets.append(task_id)
            continue
        entry: dict[str, Any] = {"task_id": task_id, "code": code}
        if code == "DEPENDENCIES":
            entry["pending"] = sorted(str(item) for item in task.get("pending") or ())
        if code == "NOT_READY":
            entry["state"] = state
        excluded.append(entry)
    return {"targets": targets, "excluded": excluded, "passed_count": passed}


def _blocked(reason: Any) -> str:
    code = str(reason or "")
    return code if code in KNOWN_CODES else "BLOCKED"


def classify(
    run_result: Mapping[str, Any] | None, verify_result: Mapping[str, Any] | None
) -> tuple[str, str, str | None]:
    """``(outcome, code, drift)`` of one task from what execute returned (plan 3.6).

    ``verify_result["drift"]`` is the drift gate's status now (``blocks``), not what the check
    returned. ``drift`` is ``"blocks"`` when a passed task still waits for its drift check."""
    if verify_result is not None:
        passed, state = verify_result.get("passed"), verify_result.get("state")
        if passed is True and state in FINISHED_STATES:
            blocks = bool(_map(verify_result.get("drift")).get("blocks"))
            return "pr_ready", "", "blocks" if blocks else None
        if passed is False and state == TaskStatus.BLOCKED:
            return "blocked", "VERIFICATION_FAILED", None
        return "failed", "UNEXPECTED_STATE", None
    if run_result is None:
        return "failed", "UNEXPECTED_STATE", None
    state = run_result.get("state")
    if state in FINISHED_STATES:
        return "skipped", "ALREADY_DONE", None
    if state == TaskStatus.WAITING_FOR_CAPACITY:
        return "capacity", "CAPACITY", None
    if state == TaskStatus.BLOCKED:
        reason = run_result.get("reason")
        if reason == "AWAITING_WORKFLOW_APPROVAL":
            return "step_approval", "AWAITING_WORKFLOW_APPROVAL", None
        return "blocked", _blocked(reason), None
    return "failed", "UNEXPECTED_STATE", None


def after(history: Sequence[str], code: str) -> str | None:
    """The stop code after a task finished with outcome ``history[-1]`` and ``code``, else None.

    Two blocked tasks in a row stop the run; a published one (pr_ready) starts the count again,
    a step approval, a busy repository or a skipped task leave it as it is (plan 3.7)."""
    if code in IMMEDIATE:
        return IMMEDIATE[code]
    last = history[-1] if history else ""
    if last == "capacity":
        return "CAPACITY"
    if last == "failed":
        return "LEASE_LOST" if code == "LEASE_LOST" else "RUN_FAILED"
    streak = 0
    for outcome in reversed(history):
        if outcome == "blocked":
            streak += 1
            if streak >= STREAK:
                return "BLOCKED_STREAK"
        elif outcome == "pr_ready":
            break
    return None


def _map(value: object) -> Mapping[str, Any]:
    return cast("Mapping[str, Any]", value) if isinstance(value, Mapping) else {}


def _list(value: object) -> list[Any]:
    return list(cast("Sequence[Any]", value)) if isinstance(value, (list, tuple)) else []


def _payload(event: Mapping[str, Any]) -> Mapping[str, Any]:
    return _map(event.get("payload"))


def status(
    events: Sequence[Mapping[str, Any]], lease: Mapping[str, Any] | None, now: float, run_id: str | None = None
) -> dict[str, Any] | None:
    """One run (``run_id``, else the latest started) rebuilt from the plan's events, in order.

    Only the first ReadyRunFinished of a run counts; a stop request of another run is ignored.
    None when the plan has no such run."""
    mine: list[Mapping[str, Any]] = [event for event in events if event.get("kind") in KINDS]
    starts = [event for event in mine if event.get("kind") == STARTED]
    if run_id is None and starts:
        run_id = str(_payload(starts[-1]).get("run_id") or "")
    own = [event for event in mine if _payload(event).get("run_id") == run_id]
    started = next((event for event in own if event.get("kind") == STARTED), None)
    if started is None:
        return None
    finished = next((event for event in own if event.get("kind") == FINISHED), None)
    stop_requests = [_payload(event) for event in own if event.get("kind") == STOP_REQUESTED]
    holder = lease is not None and lease.get("holder") == run_id and float(lease.get("expires_at") or 0) > now
    if finished is not None:
        stop = str(_payload(finished).get("stop") or "")
        state = "finished" if stop == "DONE" else "stopped"
    elif holder:
        stop = ""
        state = "stopping" if stop_requests else "running"
    else:
        stop, state = "", "interrupted"
    targets = [str(_map(item).get("task_id")) for item in _list(_payload(started).get("targets"))]
    rows = {task_id: {"task_id": task_id, "state": "queued", "code": ""} for task_id in targets}
    current = ""
    for event in own:
        payload = _payload(event)
        task_id = str(payload.get("task_id") or "")
        if task_id not in rows:
            continue
        if event.get("kind") == TASK_STARTED:
            rows[task_id]["state"], current = "running", task_id
        elif event.get("kind") == TASK_FINISHED:
            rows[task_id].update(state=str(payload.get("outcome") or "failed"), code=str(payload.get("code") or ""))
            if payload.get("drift"):
                rows[task_id]["drift"] = str(payload.get("drift"))
            current = "" if current == task_id else current
    if finished is not None:
        for item in _list(_payload(finished).get("not_started")):
            if str(item) in rows and rows[str(item)]["state"] == "queued":
                rows[str(item)]["state"] = "not_started"
    done = sum(1 for row in rows.values() if row["state"] not in {"queued", "running", "not_started"})
    return {
        "run_id": run_id,
        "state": state,
        "stop": stop,
        "stop_now": any(bool(item.get("now")) for item in stop_requests),
        "started_at": started.get("created_at"),
        "spend": dict(_map(_payload(started).get("spend"))),
        "current": current if state in {"running", "stopping"} else "",
        "done": done,
        "total": len(rows),
        "rows": list(rows.values()),
    }


def confirm_input(
    plan_id: str,
    targets: Sequence[Mapping[str, Any]],
    daily: Mapping[str, Any],
    price_rows: Sequence[Mapping[str, Any]],
    billing_unknown: Sequence[str],
    day: str,
    run_limit: Mapping[str, Any] | None,
    cost_fingerprint: str,
    drift: Sequence[Mapping[str, Any]],
) -> dict[str, Any]:
    """What the confirmation digest covers (plan 3.3). Today's spend is left out on purpose."""
    return {
        "plan_id": plan_id,
        "targets": [
            [item.get("task_id"), item.get("version"), item.get("snapshot_digest"), bool(item.get("metered"))]
            for item in targets
        ],
        "daily": [daily.get("state"), daily.get("cap"), daily.get("currency")],
        "price": [[row.get("provider"), row.get("model")] for row in price_rows],
        "billing_unknown": sorted(billing_unknown),
        "day": day,
        "run_limit": None if run_limit is None else [run_limit.get("amount"), run_limit.get("currency")],
        "cost": cost_fingerprint,
        "drift": [
            [
                item.get("task_id"),
                item.get("mode"),
                [[_map(c).get("provider"), _map(c).get("model"), _map(c).get("billing")] for c in _list(item.get("candidates"))],
            ]
            for item in drift
        ],
    }


def confirm_digest(value: Mapping[str, Any]) -> str:
    """The 16 hex characters a person confirms and the run checks again (not a secret)."""
    return digest(dict(value))[:16]


def outbound(kind: str, payload: dict[str, Any]) -> dict[str, Any]:
    """What the notification outbox keeps of a run event: no spend, actor or drift candidates."""
    if kind not in KINDS:
        return payload
    return {key: value for key, value in payload.items() if key not in {"spend", "actor", "drift"}}
