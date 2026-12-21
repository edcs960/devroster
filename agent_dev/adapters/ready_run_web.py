"""The work room's ready run panel (T-172 plan 3.12): the plans it can run, a run's progress, the
confirmation, the stop request and the acknowledgement of a drift check's cost (D52).

Each call opens the workspace's runtime and only reads, except ``stop`` and ``acknowledge`` which
write one event each, as the CLI does. Starting a run goes through the console like every other
web action (agent_server)."""

from __future__ import annotations

import re

from agent_dev.adapters import ready_run_spend, ready_run_view, ready_runs
from agent_dev.adapters.secrets import registered_secrets
from agent_dev.adapters.studio_generation import CALL_SECONDS
from agent_dev.adapters.workflow_runtime import WorkflowRuntime
from agent_dev.adapters.workspace_locator import workspace_locations
from agent_dev.domain import ready_run
from agent_dev.domain.content import redact
from agent_dev.domain.errors import DomainError, ErrorCode
from agent_dev.domain.workflow_graph import session_spans

ACTOR = "web"
LIVE = frozenset({"running", "stopping", "interrupted"})
NO_WORKSPACE = "이 작업 공간에는 아직 계획이 없습니다."
BAD_PLAN = "계획 ID를 확인하세요."
BAD_CHECK = "드리프트 검사 ID를 확인하세요."
BAD_LIMIT = "실행 한도는 확인 화면이 보여 준 값이어야 합니다."


def _runtime(root) -> WorkflowRuntime:
    db = workspace_locations(root).state_db
    if not db.is_file():
        raise DomainError(ErrorCode.INVALID_INPUT, NO_WORKSPACE)
    return WorkflowRuntime(root, db)


def plan_id(value) -> str:
    if not isinstance(value, str) or not value.strip() or len(value) > 200 or "\x00" in value:
        raise DomainError(ErrorCode.INVALID_INPUT, BAD_PLAN)
    return value


def limit(value) -> str:
    """The run limit as the console's ``task.run-ready`` field: the number shown, or ``-``."""
    if value is None or value == "-":
        return "-"
    if isinstance(value, bool) or not isinstance(value, int | float) or not value >= 0 or value == float("inf"):
        raise DomainError(ErrorCode.INVALID_INPUT, BAD_LIMIT)
    return repr(float(value))


def plans(root) -> dict:
    """The plans with something to run now, and any plan whose run is live or interrupted."""
    if not workspace_locations(root).state_db.is_file():
        return {"plans": []}
    runtime = _runtime(root)
    db, now = runtime.store.db, runtime.store.clock()
    lease = ready_run_view.lease_row(db, ready_run.LEASE)
    found = []
    for row in db.rows("SELECT id,project_id FROM task_plans ORDER BY rowid"):
        events = ready_run_view.plan_events(db, row["id"])
        targets = ready_run.select(ready_run_view.task_rows(runtime, row["id"]), ready_run_view.planned_order(events))
        status = ready_run.status(events, lease, now)
        state = status["state"] if status and status["state"] in LIVE else ""
        if targets["targets"] or state:
            found.append({
                "plan_id": row["id"], "project_id": row["project_id"], "targets": len(targets["targets"]),
                "state": state, "state_label": ready_run.label(state) if state else "",
            })  # fmt: skip
    return redact({"plans": found}, registered_secrets(root))


def preview(root, plan, shown_limit=None) -> dict:
    """The confirmation, with the Korean name of each exclusion for the panel."""
    runtime = _runtime(root)
    found = ready_run_view.preview(runtime, plan_id(plan), None if limit(shown_limit) == "-" else float(limit(shown_limit)))
    found["excluded"] = [dict(item, label=ready_run.label(item["code"])) for item in found["excluded"]]
    checked = {item["task_id"] for item in found["drift"]}  # a drift check may follow its verification
    for target in found["targets"]:
        target["longest_call_seconds"] = longest_call(
            runtime.store.snapshot(target["task_id"])["resolved"], drift=target["task_id"] in checked
        )
    return found


def longest_call(resolved, *, drift=False) -> int:
    """The longest one AI call of the task may take, as the runner limits it: a role's own limit
    under the phase limit (a session's role too: one the session's answer left out runs alone),
    a session's roles added up under the session limit (workflow_dag session_request), all under
    the task's AI time; a drift check's call has its own limit outside the task's AI time. 'Stop
    now' and the 12-hour limit wait for it."""
    limits = resolved.get("execution_limits") or {}
    phase = int(limits.get("phase_timeout_seconds") or 0)
    graph = resolved.get("workflow_graph") if isinstance(resolved.get("workflow_graph"), dict) else None
    longest = phase
    if phase and graph:
        roles = {n["id"]: n for n in graph.get("nodes") or () if isinstance(n, dict) and n.get("kind") == "role"}
        each = {key: min(int(node.get("timeout_seconds") or phase), phase) for key, node in roles.items()}
        longest = max([*each.values(), 0])
        for members in session_spans(graph).values():
            total = sum(each.get(key, 0) for key in members)
            if limits.get("session_timeout_seconds"):
                total = min(total, int(limits["session_timeout_seconds"]))
            longest = max(longest, total)
    if limits.get("max_runner_seconds"):
        longest = min(longest, int(limits["max_runner_seconds"]))
    return max(longest, CALL_SECONDS) if drift else longest


def state(root, plan) -> dict:
    """The plan's latest run as the panel shows it: names in Korean, titles, what it spent."""
    runtime = _runtime(root)
    store, plan = runtime.store, plan_id(plan)
    if not store.db.rows("SELECT 1 FROM task_plans WHERE id=?", (plan,)):
        raise DomainError(ErrorCode.INVALID_INPUT, ready_run_view.NO_PLAN)
    status = ready_run.status(
        ready_run_view.plan_events(store.db, plan), ready_run_view.lease_row(store.db, ready_run.LEASE), store.clock()
    )
    if status is None:
        return {"plan_id": plan, "run": None}
    titles = {row["id"]: row["title"] for row in store.db.rows("SELECT id,title FROM tasks WHERE plan_id=?", (plan,))}
    rows = [_row(row, titles) for row in status["rows"]]
    run = dict(
        status,
        rows=rows,
        state_label=ready_run.label(status["state"]),
        stop_label=ready_run.label(status["stop"]) if status["stop"] else "",
        used=_used(store, status) if status["state"] in {"running", "stopping"} else None,
        resume_command=ready_run_view.resume_command(store.db, plan, status),
    )
    return redact({"plan_id": plan, "run": run}, registered_secrets(root))


def _row(row, titles) -> dict:
    reason = ready_run.label(row["code"]) if row["code"] else ""
    return dict(row, title=titles.get(row["task_id"], ""), label=ready_run.label(row["state"]), reason=reason)


def _used(store, status) -> float | None:
    """Metered spending since the run started, the gate's own figure (D25: past midnight too), or
    None when it cannot be read."""
    spend_limit, started_at = store.spend_limit, (status.get("spend") or {}).get("started_at")
    if spend_limit is None or started_at is None:
        return None
    try:
        setting = spend_limit.setting()
        if setting is None or setting.get("currency") != (status.get("spend") or {}).get("currency"):
            return None  # no cap now, or a cap in another currency than the run's (its limit's)
        figures = ready_run_spend.since_start(spend_limit, setting, None, (), float(started_at))
    except Exception:  # noqa: BLE001 - a figure the screen cannot read is shown as unknown
        return None
    return round(float(figures["spent"]), 6)


def stop(root, plan, now) -> dict:
    return ready_runs.stop(_runtime(root), plan_id(plan), now=now is True, actor=ACTOR)


def acknowledge(root, check_id) -> dict:
    if not isinstance(check_id, str) or not re.fullmatch(r"[A-Za-z0-9_.:-]{1,120}", check_id):
        raise DomainError(ErrorCode.INVALID_INPUT, BAD_CHECK)
    return ready_runs.acknowledge(_runtime(root), check_id, ACTOR)
