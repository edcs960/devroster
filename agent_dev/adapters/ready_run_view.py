"""What a ready run would do, read without changing anything (T-172 plan 3.2-3.4, 3.8).

``preview`` is the confirmation: the plan's targets and why the others are left out, what each
target may cost, the refusal (if any) and the digest the person confirms with the run limit they
saw. The loop calls ``check`` again with its own run excluded before it starts or resumes.
"""

from __future__ import annotations

import json
import shlex
from datetime import date

from agent_dev.adapters import memory_room, ready_run_spend
from agent_dev.adapters.preparation import MESSAGE as PREPARATION
from agent_dev.adapters.preparation import require_ai
from agent_dev.adapters.ready_run_spend import cost_fingerprint, midnight, unsettled_drift
from agent_dev.adapters.secrets import registered_secrets
from agent_dev.domain import ready_run
from agent_dev.domain.content import redact
from agent_dev.domain.errors import DomainError, ErrorCode

CLI_KEYS = ("task:run:", "task:resume:", "task:verify:", "task:quick:", "task:run-ready:")
WEB_OPERATIONS = frozenset({"task.run", "task.resume", "task.verify", "task.quick", "task.run-ready"})
NO_PLAN = "없는 계획입니다. 계획 ID를 확인하세요."
NOTICES = (
    "실행하는 동안 같은 저장소 게시는 바로 거부되고, 백업·업그레이드는 실행이 끝날 때까지 거부됩니다.",
    "같은 프로젝트의 수동 실행(실행·이어서 실행·검증·빠른 수정)은 차례 실행이 끝날 때까지 거부됩니다.",
    "컴퓨터가 잠자기에 들어가면 실행도 멈춥니다. 오래 돌릴 때는 잠자기를 끄세요.",
    "'지금 멈춤'이나 12시간 상한은 다음 AI 호출부터 듣습니다. 진행 중인 호출 하나는 끝까지 갑니다.",
)
OVER_BUDGET = "예산을 넘으면 멈춥니다(예산 일시정지가 꺼진 작업): {tasks}"


def plan_events(db, plan_id) -> list[dict]:
    return [
        {"kind": row["kind"], "payload": json.loads(row["payload_json"]), "created_at": row["created_at"]}
        for row in db.rows(
            "SELECT kind,payload_json,created_at FROM events WHERE aggregate_id=? ORDER BY version", (plan_id,)
        )
    ]


def lease_row(db, resource) -> dict | None:
    rows = db.rows("SELECT holder,token,expires_at FROM leases WHERE resource=?", (resource,))
    return dict(rows[0]) if rows else None


def planned_order(events) -> list[str]:
    order: list[str] = []
    for event in events:
        if event["kind"] in {"PlanCreated", "PlanTasksMaterialized"}:
            order += [str(item) for item in event["payload"].get("task_ids") or ()]
    return order


def task_rows(runtime, plan_id) -> list[dict]:
    """The plan's tasks as ``ready_run.select`` reads them."""
    store, now = runtime.store, runtime.store.clock()
    rows = []
    for row in store.db.rows("SELECT id,title,state,version FROM tasks WHERE plan_id=? ORDER BY rowid", (plan_id,)):
        try:
            store.snapshot(row["id"])
            snapshot = True
        except DomainError:
            snapshot = False
        pending = [
            item["id"]
            for item in store.db.rows(
                "SELECT t.id FROM task_dependencies d JOIN tasks t ON t.id=d.depends_on_task_id "
                "WHERE d.task_id=? AND t.state<>'completed'",
                (row["id"],),
            )
        ]
        lease = lease_row(store.db, "task:" + row["id"])
        rows.append(dict(row, approved=store.approved(row["id"]), snapshot=snapshot, pending=pending,
                         lease=bool(lease and lease["expires_at"] > now)))  # fmt: skip
    return rows


def live(runtime, own_run="") -> str:
    """RUN_ACTIVE, LIVE_RUNS or "" (plan 3.8): another loop, a live task lease, or a live task
    command row (CLI keys and web rows by operation). The run's own rows are left out."""
    db, now = runtime.store.db, runtime.store.clock()
    lease = lease_row(db, ready_run.LEASE)
    if lease and lease["expires_at"] > now and lease["holder"] != own_run:
        return "RUN_ACTIVE"
    # A task the run's own crashed process left running is the run's own while that process's
    # command lease for it lives too (it was taken before the task lease and dies with it): the
    # same request waits for the task lease before the task (plan 6.4 33) instead of refusing.
    mine = {str(row["key"])[len(own_run) + 1 :].rsplit(":", 1)[0] for row in db.rows(
        "SELECT c.key FROM commands c JOIN leases l ON l.resource='command:'||c.key WHERE substr(c.key,1,?)=? "
        "AND c.state IN('queued','running') AND l.expires_at>?", (len(own_run) + 1, f"{own_run}:", now))} if own_run else set()  # fmt: skip
    for row in db.rows("SELECT resource FROM leases WHERE resource LIKE 'task:%' AND expires_at>?", (now,)):
        if str(row["resource"])[len("task:") :] not in mine:
            return "LIVE_RUNS"
    own = {f"task:run-ready:{own_run}", f"web:{own_run}"} if own_run else set()
    for row in db.rows(
        "SELECT c.key,c.result_json FROM commands c LEFT JOIN leases ck ON ck.resource='command:'||c.key "
        "LEFT JOIN leases wl ON wl.resource='agent-web:'||c.key WHERE c.state IN('queued','running') AND "
        "(ck.expires_at>? OR wl.expires_at>? OR (c.state='queued' AND c.created_at+60>? AND wl.resource IS NULL))",
        (now, now, now),
    ):
        key = str(row["key"])
        if key in own:
            continue
        if key.startswith(CLI_KEYS):
            return "LIVE_RUNS"
        if key.startswith("web:"):
            try:
                operation = json.loads(row["result_json"] or "{}").get("operation")
            except (ValueError, AttributeError):
                operation = None
            if operation in WEB_OPERATIONS:
                return "LIVE_RUNS"
    return ""


def check(runtime, task_ids, own_run="", limit=None, mine=()) -> dict:
    """Every start rule for these targets (plan 3.4): their views, today's figures, the refusal,
    the cost settings fingerprint and the drift plan. Raises nothing for a rule that refuses.
    ``mine``: tasks the same request already started; their own unsettled drift check does not
    refuse the carry-on, which stops on it with USAGE_UNRECORDED instead (plan 6.4 34-4)."""
    store, now = runtime.store, runtime.store.clock()
    candidates = ready_run_spend.drift_candidates(runtime.root)
    views = [ready_run_spend.target_view(store, task_id, candidates, now) for task_id in task_ids]
    daily = ready_run_spend.today(store)
    unsettled = unsettled_drift(store.db, midnight(now), now)
    others = [item for item in unsettled if item["task_id"] not in set(mine)]
    refusal = ready_run_spend.refusal(store, views, daily, live(runtime, own_run), others)
    if refusal is None:
        try:
            require_ai(runtime.root)
        except DomainError:
            refusal = {"code": "PREPARATION", "message": PREPARATION}
    drift_plan = [view["_drift"] for view in views if view["_drift"]]
    targets = [{"task_id": view["task_id"]} for view in views]
    return {
        "views": views,
        "daily": daily,
        "refusal": refusal,
        "unsettled": unsettled,
        "run_limit": ready_run_spend.run_limit(daily, limit),
        "cost_fingerprint": cost_fingerprint(store, targets, drift_plan),
        "drift": drift_plan,
    }


def preview(runtime, plan_id, limit=None, *, own_run="") -> dict:
    """The confirmation (plan 3.3). ``limit`` is the run limit the person confirmed; the digest is
    made with it (or with the limit shown when there is none yet)."""
    store = runtime.store
    plan = store.db.rows("SELECT id,project_id FROM task_plans WHERE id=?", (plan_id,))
    if not plan:
        raise DomainError(ErrorCode.INVALID_INPUT, NO_PLAN)
    events = plan_events(store.db, plan_id)
    tasks = task_rows(runtime, plan_id)
    chosen = ready_run.select(tasks, planned_order(events))
    found = check(runtime, chosen["targets"], own_run)
    by_id = {task["id"]: task for task in tasks}
    targets = []
    for view in found["views"]:
        task = by_id[view["task_id"]]
        public = {key: value for key, value in view.items() if not key.startswith("_")}
        targets.append(dict(public, title=task["title"], version=task["version"]))
    shown = found["run_limit"]
    confirmed = shown if limit is None or shown is None else {"amount": float(limit), "currency": shown["currency"]}
    price_rows = sorted(
        {(row["provider"], row["model"]): row for view in found["views"] for row in view["_price_rows"]}.values(),
        key=lambda row: (row["provider"], row["model"]),
    )
    billing_unknown = sorted({item for view in found["views"] for item in view["_billing_unknown"]})
    now = store.clock()
    day = date.fromtimestamp(now).isoformat()
    digest = ready_run.confirm_digest(ready_run.confirm_input(
        plan_id, targets, found["daily"], price_rows, billing_unknown, day, confirmed, found["cost_fingerprint"], found["drift"],
    ))  # fmt: skip
    over = [t["task_id"] for t in targets if t["budget"] and not t["budget"]["pause"]]
    status = ready_run.status(events, lease_row(store.db, ready_run.LEASE), now)
    result = {
        "plan_id": plan_id,
        "project_id": plan[0]["project_id"],
        "targets": targets,
        "excluded": chosen["excluded"],
        "passed_count": chosen["passed_count"],
        "daily": found["daily"],
        "day": day,
        "run_limit": shown,
        "price": {"rows": price_rows, "problem": next((v["_price_problem"] for v in found["views"] if v["_price_problem"]), "")},
        "cost_fingerprint": found["cost_fingerprint"],
        "drift": found["drift"],
        "billing_unknown": billing_unknown,
        "unsettled_drift": found["unsettled"],
        "memory": memory_room.check(),
        "notices": [*NOTICES, *([OVER_BUDGET.format(tasks=", ".join(over))] if over else [])],
        "refusal": found["refusal"],
        "running": status,
        "resume_command": resume_command(store.db, plan_id, status),
        "digest": digest,
    }
    return redact(result, registered_secrets(runtime.root))


def resume_command(db, plan_id, status) -> str | None:
    """The CLI line that carries on an interrupted run the CLI started (same digest, limit and
    request id, plan 3.11), or None."""
    if not status or status["state"] != "interrupted":
        return None
    run_id = status["run_id"]
    if not db.rows("SELECT 1 FROM commands WHERE key=?", (f"task:run-ready:{run_id}",)):
        return None
    started = next(
        (e["payload"] for e in plan_events(db, plan_id) if e["kind"] == ready_run.STARTED and e["payload"].get("run_id") == run_id),
        {},
    )
    limit = (started.get("spend") or {}).get("confirmed_limit")
    shown = "-" if limit is None else f"{limit}"
    actor = shlex.quote(str(started.get("actor") or "local-user"))
    return f"devroster task run-ready {plan_id} {started.get('digest', '')} {shown} --request-id {run_id} --actor {actor}"

