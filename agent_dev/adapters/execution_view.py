"""Execution and cost view model (EX-01/CO-01) over existing canonical records.

Reads tasks, attempts, workflow node runs, events, leases, verification and
publish rows; nothing is written on GET and no new timeline store exists.
Event payloads are reduced to known safe fields, so outputs and any private
reasoning never reach the screen.
"""

from __future__ import annotations

import json
import time

from agent_dev.adapters.execution_cost import cost, task_policy  # noqa: F401 - kept importable here
from agent_dev.adapters.state.sqlite.store import WorkflowRepository
from agent_dev.adapters.usage_events import usage_calls  # noqa: F401 - kept importable here
from agent_dev.domain.content import redact
from agent_dev.domain.errors import DomainError, ErrorCode
from agent_dev.domain.status import STATE_LABEL

TERMINAL = {"completed", "cancelled"}
EVENT_LABELS = {
    "TaskApproved": "작업 승인·실행 준비",
    "TaskStateChanged": "작업 상태 변경",
    "PhaseStarted": "단계 시작",
    "PhaseFinished": "단계 종료",
    "RunnerUsage": "AI 실행 기록",
    "AICallUsage": "AI 호출 사용량",
    "RunnerSelected": "AI 도구·모델 선택",
    "ExecutionBlocked": "실행 차단",
    "ResumeNoteApplied": "사람 메모로 다시 시도",
    "SkillCheck": "스킬 확인(멈춤 사유)",
    "SkillCheckAccepted": "스킬 확인 후 계속",
    "SkillSourceChanged": "승인 뒤 원본 스킬 바뀜(이 작업은 승인 내용 유지)",
    "VerificationFinished": "검증 완료",
    "VerificationStarted": "검증 시작",
    "CancelRequested": "취소 요청",
    "TaskCancelled": "작업 취소",
    "FindingDetected": "검토 지적",
    "UsageThresholdReached": "예상 비용 알림",
    "ReviewDecisionRecorded": "검토 결정",
    "PreviewStarted": "미리보기 연결",
    "PreviewCaptured": "화면 캡처",
    "PublishRecorded": "게시 기록",
    "HookRun": "프로젝트 훅 실행",
    "FailureRepeatChecked": "같은 실패 확인",
}
SAFE_FIELDS = {
    "phase_id", "state", "from", "to", "code", "reason", "provider", "attempt_id",
    "gate", "passed", "decision", "kind", "threshold", "session_id", "generation",
    "runner_seconds", "node_id", "purpose", "failed", "verdict", "streak",
}
STATE_LABELS = STATE_LABEL  # the shared wording (T-24 K3)


def next_actions(reasons, task_id):
    """``explain`` already words each reason and action (domain.task_reasons, T-107 D7)."""
    return [dict(row) for row in reasons]


def _safe(payload, secrets):
    values: dict = {k: v for k, v in payload.items() if k in SAFE_FIELDS and isinstance(v, (str, int, float, bool))}
    selection = payload.get("selection") if isinstance(payload.get("selection"), dict) else {}
    for key in ("model", "effort", "reason", "mode"):
        if isinstance(selection.get(key), str):
            values["selection_" + key] = selection[key][:200]
    usage = payload.get("usage") if isinstance(payload.get("usage"), dict) else None
    if usage is not None:
        values["usage"] = {k: v for k, v in usage.items() if isinstance(v, int)}
    return redact(values, secrets)


def _stages(db, task, resolved):
    graph = resolved.get("workflow_graph") or {}
    # Work the user waits on: roles, approvals, verification and tools (not routing/merge).
    work_nodes = [
        n["id"] for n in graph.get("nodes", []) if n.get("kind") in {"role", "approval", "verification", "tool"}
    ]
    phases = work_nodes or [p["id"] if isinstance(p, dict) else p for p in resolved.get("phases", [])]
    runs = {
        row["node_id"]: row["state"]
        for row in db.rows(
            "SELECT node_id,state FROM workflow_node_runs WHERE task_id=? AND generation=? ",
            (task["id"], task["generation"]),
        )
    }
    attempts = db.rows(
        "SELECT phase_id,state FROM phase_attempts WHERE task_id=? AND generation=? ORDER BY started_at,attempt_no",
        (task["id"], task["generation"]),
    )
    latest = {}
    for row in attempts:
        latest[row["phase_id"]] = row["state"]
    counts = {"total": len(phases), "passed": 0, "running": 0, "failed": 0, "skipped": 0, "awaiting_approval": 0, "not_started": 0}
    sessions = {n["id"]: n["session"] for n in graph.get("nodes", []) if n.get("kind") == "role" and n.get("session")}
    items = []
    for phase in phases:
        state = runs.get(phase) or latest.get(phase) or "not_started"
        bucket = {"queued": "running", "interrupted": "failed", "superseded": "failed", "rejected": "failed", "pending": "not_started", "waiting_for_capacity": "running"}.get(state, state)
        counts[bucket if bucket in counts else "not_started"] += 1
        item = {"id": phase, "state": state, "bucket": bucket if bucket in counts else "not_started"}
        if phase in sessions:
            item["session"] = sessions[phase]
        items.append(item)
    return counts, items


def _sessions(items):
    """Session progress in execution order (ADR 0002): one row per session span."""
    rows = {}
    for item in items:
        if item.get("session"):
            rows.setdefault(item["session"], []).append(item["bucket"])
    result = []
    for session, buckets in rows.items():
        if "failed" in buckets:
            state = "failed"
        elif all(b == "skipped" for b in buckets):
            state = "skipped"
        elif all(b in {"passed", "skipped"} for b in buckets):
            state = "passed"
        elif any(b in {"running", "passed"} for b in buckets):
            state = "running"
        else:
            state = "not_started"
        result.append({"id": session, "state": state, "roles": len(buckets)})
    return result


def view(root, task_id, cursor=0, now=None):
    from agent_dev.adapters.task_queries import TaskQueries

    queries = TaskQueries(root)
    if not queries.db:
        raise DomainError(ErrorCode.INVALID_INPUT, "프로젝트 작업 공간을 먼저 준비해주세요.")
    if type(cursor) is not int or cursor < 0:
        raise DomainError(ErrorCode.INVALID_INPUT, "cursor를 확인해주세요.")
    db, secrets = queries.db, queries.secrets
    now = time.time() if now is None else now
    explained = queries.explain(task_id, now=now)  # the same clock as the lease shown below
    task = db.rows("SELECT * FROM tasks WHERE id=?", (task_id,))[0]
    repository = WorkflowRepository(db)
    try:
        resolved = repository.snapshot(task_id)["resolved"] if task["snapshot_id"] else {}
    except DomainError:
        resolved = {}
    counts, stages = _stages(db, task, resolved)
    events = db.rows(
        "SELECT version,kind,payload_json,created_at FROM events WHERE aggregate_id=? AND version>? ORDER BY version LIMIT 100",
        (task_id, cursor),
    )
    timeline = [
        {
            "version": row["version"],
            "kind": row["kind"],
            "label": EVENT_LABELS.get(row["kind"], row["kind"]),
            "at": row["created_at"],
            "details": _safe(json.loads(row["payload_json"]), secrets),
        }
        for row in events
    ]
    last = db.rows("SELECT COALESCE(MAX(version),0) AS v FROM events WHERE aggregate_id=?", (task_id,))[0]["v"]
    # Current selection comes from the latest record, not the cursor-filtered page.
    latest_usage = db.rows(
        "SELECT payload_json FROM events WHERE aggregate_id=? AND kind='RunnerUsage' ORDER BY version DESC LIMIT 1",
        (task_id,),
    )
    current_attempt = db.rows(
        "SELECT phase_id,started_at FROM phase_attempts WHERE task_id=? AND state='running' ORDER BY started_at DESC LIMIT 1",
        (task_id,),
    )
    selected = _safe(json.loads(latest_usage[0]["payload_json"]), secrets) if latest_usage else {}
    # Prompt composition of the latest AI call: sizes only, never prompt text.
    prompt = json.loads(latest_usage[0]["payload_json"]).get("context_chars") if latest_usage else None
    lease = db.rows("SELECT expires_at FROM leases WHERE resource=?", ("task:" + task_id,))
    lease_expires = lease[0]["expires_at"] if lease and lease[0]["expires_at"] > now else None
    started = db.rows("SELECT MIN(started_at) AS s FROM phase_attempts WHERE task_id=?", (task_id,))[0]["s"]
    terminal = task["state"] in TERMINAL
    usage = queries.usage(task_id) if task["snapshot_id"] else {"usage": None, "limits": None}
    return {
        "task": {"id": task_id, "title": redact(task["title"], secrets), "state": task["state"], "state_label": STATE_LABELS.get(task["state"], task["state"]), "generation": task["generation"]},
        "terminal": terminal,
        "poll": {"active_ms": 0 if terminal else 3000, "hidden_ms": 0 if terminal else 30000},
        "started_at": started,
        "elapsed_seconds": round(now - started, 1) if started else None,
        "stages": counts,
        "prompt": prompt if isinstance(prompt, dict) else None,
        "stage_items": stages,
        "sessions": _sessions(stages),
        "current": {
            "phase": current_attempt[0]["phase_id"] if current_attempt else None,
            "provider": selected.get("provider"),
            "model": selected.get("selection_model") or None,
            "effort": selected.get("selection_effort") or None,
            "reason": selected.get("selection_reason") or None,
            "recorded": bool(selected),
        },
        "wait": {
            "capacity": task["state"] == "waiting_for_capacity",
            "lease_expires_at": lease_expires,
            "note": "실행 소유권(lease)이 만료되기 전에는 다른 실행을 시작할 수 없습니다." if lease_expires else "",
        },
        "next_actions": next_actions(explained.get("reasons", []), task_id),
        "timeline": timeline,
        "cursor": last,
        "usage": usage.get("usage"),
        "limits": usage.get("limits"),
        "cost": cost(db, task_id) if task["snapshot_id"] else None,
        "blocked_report": explained.get("blocked_report"),
        "resume_note": explained.get("resume_note"),  # T-176: where a person's note is
    }


def live_log(root, task_id, offset=0, attempt_id=""):
    """New lines of the task's latest attempt log.

    ``attempt_id`` and ``offset`` are what the caller has read so far; when a newer attempt
    has started, its log is returned from the beginning instead.
    """
    from agent_dev.adapters import live_log as logs
    from agent_dev.adapters.task_queries import TaskQueries

    queries = TaskQueries(root)
    if not queries.db:
        raise DomainError(ErrorCode.INVALID_INPUT, "프로젝트 작업 공간을 먼저 준비해주세요.")
    if type(offset) is not int or offset < 0:
        raise DomainError(ErrorCode.INVALID_INPUT, "offset을 확인해주세요.")
    db = queries.db
    if not db.rows("SELECT id FROM tasks WHERE id=?", (task_id,)):
        raise DomainError(ErrorCode.INVALID_INPUT, "작업을 찾을 수 없습니다.")
    attempts = db.rows(
        "SELECT id,phase_id,state FROM phase_attempts WHERE task_id=? ORDER BY started_at DESC, id DESC LIMIT 1",
        (task_id,),
    )
    empty = {"attempt_id": "", "phase_id": "", "running": False, "text": "", "offset": 0}
    if not attempts:
        return empty
    attempt = attempts[0]
    if attempt["id"] != attempt_id:
        offset = 0  # A new step started: its own log, from the start.
    try:
        bindings = WorkflowRepository(db).snapshot(task_id)["resolved"].get("repositories", {})
    except DomainError:
        return empty
    # After the task folder is cleaned up the log is read from the archive.
    text, next_offset = logs.read(logs.find(bindings, attempt["id"]), offset) if bindings else ("", 0)
    return {
        "attempt_id": attempt["id"],
        "phase_id": attempt["phase_id"],
        "running": attempt["state"] == "running",
        # Lines were masked when written; mask again in case secrets were added since.
        "text": redact(text, queries.secrets),
        "offset": next_offset,
    }
