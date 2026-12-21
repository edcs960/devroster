"""Ready run commands (T-172 plan 3.8, 3.11): ``task run-ready``, ``task run-ready-stop``,
``task run-ready-drift-checked`` and the refusal of a manual run of the project a ready run is
working on. The command line hands every ``task`` action here first (``dispatch``); None means
"not ours, go on"."""

from __future__ import annotations

import math

from agent_dev.adapters import ready_run_loop, ready_run_view
from agent_dev.adapters.integrations import Integrations
from agent_dev.adapters.quick_fix import project_of
from agent_dev.adapters.ready_run_spend import ACKNOWLEDGED, unsettled_drift
from agent_dev.domain import ready_run
from agent_dev.domain.errors import DomainError, ErrorCode

MANUAL = frozenset({"run", "resume", "verify", "quick"})
NEED_DIGEST = "먼저 --dry-run으로 대상과 비용을 확인한 뒤, 나온 확인 지문과 실행 한도를 붙여 다시 실행하세요."
BAD_LIMIT = "실행 한도는 --dry-run이 보여 준 숫자(종량제 대상이 없으면 -)를 그대로 넣으세요."
BUSY = (
    "같은 프로젝트의 준비된 작업 차례 실행({plan}, {done}/{total} 진행)이 돌고 있어 이 실행을 시작하지 않았습니다. "
    "끝난 뒤 다시 시도하거나, `devroster task run-ready-stop {plan}`(다음 작업부터 멈춤)·"
    "`devroster task run-ready-stop {plan} --now`(다음 AI 호출 전에 멈춤)로 멈추세요."
)
STARTING = "준비된 작업 차례 실행이 시작하는 중이라 이 실행을 시작하지 않았습니다. 잠시 뒤 다시 시도하세요."
NO_RUN = "진행 중인 차례 실행이 없습니다."
STOP_NEXT = "지금 작업이 검증까지 끝나면 멈춥니다."
STOP_NOW = "다음 AI 호출 전에 멈춥니다. 진행 중인 호출은 끝까지 갑니다. 멈춘 작업은 차단됨으로 남고, 나중에 이어서 실행할 수 있습니다."
NOT_UNSETTLED = "비용이 확정되지 않은 드리프트 검사가 아닙니다. 차례 실행 확인 화면(--dry-run)의 검사 ID를 확인하세요."


def dispatch(runtime, args, root):
    """A ready run action's result, a refusal (raised) for a manual run the loop's project
    would collide with, or None for every other ``task`` action."""
    action = args.action
    if action in MANUAL:
        refuse_manual(runtime, args)
        return None
    if action == "run-ready":
        if args.dry_run:
            return ready_run_view.preview(runtime, args.plan_id)
        if not args.digest:
            raise DomainError(ErrorCode.INVALID_INPUT, NEED_DIGEST)
        return ready_run_loop.run(
            runtime, args.plan_id, args.digest, _limit(args.limit), actor=args.actor, request_id=args.request_id,
            tools=Integrations(root).call,
        )  # fmt: skip
    if action == "run-ready-stop":
        return stop(runtime, args.plan_id, now=bool(getattr(args, "now", False)), actor=args.actor)
    if action == "run-ready-drift-checked":
        return acknowledge(runtime, args.check_id, args.actor)
    return None


def outer_request(args, request) -> dict:
    """The CLI request key of ``task run-ready`` (D27): the resume command repeats the run, not
    how it was printed, so ``--json`` and the limit's spelling (50, 50.0, -) are left out of it."""
    if (getattr(args, "namespace", ""), getattr(args, "action", "")) != ("task", "run-ready") or request.get("dry_run"):
        return request
    return {**{key: value for key, value in request.items() if key != "json"}, "limit": _limit(request.get("limit"))}


def _limit(value):
    if value in (None, "", "-"):
        return None
    try:
        amount = float(value)
    except ValueError:
        raise DomainError(ErrorCode.INVALID_INPUT, BAD_LIMIT) from None
    if not math.isfinite(amount) or amount < 0:
        raise DomainError(ErrorCode.INVALID_INPUT, BAD_LIMIT)
    return amount


def running(runtime) -> dict | None:
    """The live run (its plan, project and status) while the ``ready-run`` lease lives, else None.
    Between the lease and ReadyRunStarted the plan is not known yet: plan and project are None."""
    db, now = runtime.store.db, runtime.store.clock()
    lease = ready_run_view.lease_row(db, ready_run.LEASE)
    if not lease or lease["expires_at"] <= now:
        return None
    rows = db.rows(
        "SELECT e.aggregate_id,p.project_id FROM events e JOIN task_plans p ON p.id=e.aggregate_id "
        "WHERE e.kind=? AND json_extract(e.payload_json,'$.run_id')=?",
        (ready_run.STARTED, lease["holder"]),
    )
    if not rows:
        return {"plan_id": None, "project_id": None, "status": {}}
    plan_id = rows[0]["aggregate_id"]
    status = ready_run.status(ready_run_view.plan_events(db, plan_id), lease, now, lease["holder"]) or {}
    return {"plan_id": plan_id, "project_id": rows[0]["project_id"], "status": status}


def refuse_manual(runtime, args):
    """D16: a manual run, resume, verify or quick fix of the project a ready run works on is
    refused while the run lives (plan 3.8); another project's runs are not."""
    if getattr(args, "dry_run", False):
        return
    live = running(runtime)
    if live is None:
        return
    if live["project_id"] is None:  # starting: its project is not written yet, so refuse every one
        raise DomainError(ErrorCode.LEASE_CONFLICT, STARTING)
    if args.action == "quick":
        project = project_of(runtime.store, getattr(args, "project", ""))
    else:
        rows = runtime.store.db.rows("SELECT project_id FROM tasks WHERE id=?", (args.task_id,))
        if not rows:
            return  # the command reports an unknown task itself
        project = rows[0]["project_id"]
    if project == live["project_id"]:
        status = live["status"]
        raise DomainError(
            ErrorCode.LEASE_CONFLICT,
            BUSY.format(plan=live["plan_id"], done=status.get("done", 0), total=status.get("total", 0)),
        )


def stop(runtime, plan_id, *, now, actor) -> dict:
    """Ask the plan's live run to stop: after the task under way, or (``now``) before its next AI
    call (D13, D41). It is a row in the DB, so any CLI or screen can stop a run another started."""
    db = runtime.store.db
    status = ready_run.status(
        ready_run_view.plan_events(db, plan_id), ready_run_view.lease_row(db, ready_run.LEASE), runtime.store.clock()
    )
    if not status or status["state"] not in {"running", "stopping"}:
        raise DomainError(ErrorCode.POLICY_VIOLATION, NO_RUN)
    runtime.store.event(plan_id, ready_run.STOP_REQUESTED, {"run_id": status["run_id"], "actor": actor, "now": now})
    return {"plan_id": plan_id, "run_id": status["run_id"], "state": "stopping", "message": STOP_NOW if now else STOP_NEXT}


def acknowledge(runtime, check_id, actor) -> dict:
    """D52: the person checked the cost of a drift check whose usage was never recorded; it no
    longer stops a ready run. Only a check that is unsettled now can be acknowledged."""
    store = runtime.store
    found = next((item for item in unsettled_drift(store.db, 0.0, store.clock()) if item["check_id"] == check_id), None)
    if found is None:
        raise DomainError(ErrorCode.INVALID_INPUT, NOT_UNSETTLED)
    store.event(check_id, ACKNOWLEDGED, {"check_id": check_id, "task_id": found["task_id"], "actor": actor})
    return {"check_id": check_id, "task_id": found["task_id"], "state": "acknowledged"}

