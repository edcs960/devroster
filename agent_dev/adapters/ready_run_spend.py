"""What a ready run may still spend, asked right before every new AI send (T-172 plan 3.15).

``RunGuard`` sits in the store's role-start check (``check``), in every runner send and in the
drift check's sends (``require_send``, which raises). It stops the next send, never one under
way: a run goes over its limit by at most the call in flight. The helpers here are the ones the
guard needs: the cost settings fingerprint, what the workspace spent since the run started and
the drift checks whose cost is not on record yet.
"""

from __future__ import annotations

import json
import logging
import time
from datetime import date, datetime
from datetime import time as dtime

from agent_dev.adapters import approval_prices, price_catalog
from agent_dev.adapters.daily_spend import UNREADABLE, current_policy
from agent_dev.adapters.project_setup import ai_defaults
from agent_dev.adapters.studio_generation import runner_config
from agent_dev.adapters.usage_events import pending_calls, usage_calls
from agent_dev.domain import drift, ready_run
from agent_dev.domain.content import digest
from agent_dev.domain.errors import DomainError, ErrorCode
from agent_dev.domain.model_routing import select_model
from agent_dev.domain.usage_policy import billing_kind, cost_basis, estimate, unpriced_metered

logger = logging.getLogger(__name__)
RUN_SECONDS = 12 * 3600  # D30: no new send after twelve hours
REASON = "READY_RUN_LIMIT"
# The user checked a drift check's cost by hand ({"check_id"}): it no longer stops a ready run (D52).
ACKNOWLEDGED = "DriftUsageAcknowledged"


def midnight(when: float) -> float:
    """Local midnight of the day ``when`` falls on (the daily cap's period starts there)."""
    return datetime.combine(date.fromtimestamp(when), dtime.min).timestamp()


def _resolved(store, task_id) -> dict:
    return store.snapshot(task_id)["resolved"]


def _providers(resolved) -> set:
    names = {str((row or {}).get("provider") or "") for row in resolved.get("runners") or ()}
    graph = resolved.get("workflow_graph") if isinstance(resolved.get("workflow_graph"), dict) else {}
    names |= {str(node.get("provider")) for node in graph.get("nodes") or () if isinstance(node, dict) and node.get("provider")}
    return {name for name in names if name}


def cost_fingerprint(store, targets, drift_plan) -> str:
    """The cost settings a run was confirmed under (D37): each target's approved price policy
    (its own price book, rates and billing, and the automatic prices of the providers it can
    call), today's rates of the current settings, and how the current settings bill each drift
    reviewer candidate. Today's spend is not in it."""
    candidates = {item.get("task_id"): item.get("candidates") or [] for item in drift_plan or ()}
    now = current_policy(store.db)
    parts = []
    for target in targets:
        task_id = target["task_id"] if isinstance(target, dict) else target
        resolved = _resolved(store, task_id)
        policy = price_catalog.resolve(resolved.get("usage_policy"))
        providers = _providers(resolved) | {c.get("provider") for c in candidates.get(task_id, ())}
        if policy is not None:
            listed = policy.get("auto_prices")
            auto = [row for row in (listed if isinstance(listed, (list, tuple)) else ()) if row.get("provider") in providers]
            policy = dict(policy, auto_prices=auto)
        parts.append([task_id, policy])
    billing = sorted(
        {(c.get("provider"), billing_kind(now, c.get("provider"))) for items in candidates.values() for c in items},
        key=str,
    )
    rates = None if now is None else [now.get("currency"), now.get("exchange_rate")]
    return digest({"targets": parts, "rates": rates, "drift_billing": billing})[:16]


def unsettled_drift(db, since: float, now: float) -> list[dict]:
    """Drift checks of the whole workspace whose cost may count from ``since`` but is not on
    record (D45, D48, D51, D52): started after ``since``, or with a result saved after it, or
    ended without a result. A check's cost is recorded at its call's end (ai_calls.py), and
    nothing else shows when a call without a record ended: a lost or released lease does not
    stop an API request under way, and a later check of the task says nothing about this one's
    call. So a check without a result stays unsettled however long ago it started, until the
    user says they checked its cost (``ACKNOWLEDGED``, D52). A check still holding its lease is
    not counted, with or without a result (its usage is written when it ends); one with a
    RunnerUsage row, or stopped by the daily cap before any call, is settled."""
    rows = db.rows(
        "SELECT aggregate_id,kind,payload_json,created_at FROM events WHERE kind IN ('DriftStarted','DriftChecked','DriftFailed',?) "
        "ORDER BY created_at",
        (ACKNOWLEDGED,),
    )
    started: dict[str, str] = {}
    results: dict[str, dict] = {}
    acknowledged: set[str] = set()
    for row in rows:
        payload = json.loads(row["payload_json"])
        check = str(payload.get("id") or payload.get("check_id") or "")
        if row["kind"] == "DriftStarted":
            started[check] = row["aggregate_id"]
        elif row["kind"] == ACKNOWLEDGED:
            acknowledged.add(check)
        else:
            results[check] = dict(payload, _kind=row["kind"], _at=row["created_at"], _task=row["aggregate_id"])
    checks: dict[str, str] = {}
    for check, task_id in started.items():
        result = results.get(check)
        if result is None or result["_at"] >= since:  # a result before since: its call ended before
            checks[check] = task_id
    for check, result in results.items():  # started before the events kept, result saved after since
        if check not in started and result["_at"] >= since:
            checks[check] = result["_task"]
    checks = {check: task for check, task in checks.items() if check not in acknowledged}
    if not checks:
        return []
    usage = {
        str(row["attempt_id"])
        for row in db.rows(
            "SELECT json_extract(payload_json,'$.attempt_id') AS attempt_id FROM events WHERE kind='RunnerUsage' "
            "AND json_extract(payload_json,'$.phase_id')='drift'"
        )
    }
    leases = {
        row["resource"]: row
        for row in db.rows("SELECT resource,holder,expires_at FROM leases WHERE resource LIKE 'drift:%'")
    }
    unsettled = []
    for check, task_id in sorted(checks.items()):
        result = results.get(check)
        if check in usage:
            continue
        if result is not None and result["_kind"] == "DriftFailed" and result.get("cause") == "DailyCapReached":
            continue  # stopped before its call
        lease = leases.get("drift:" + task_id)
        if lease is not None and lease["holder"] == check and lease["expires_at"] > now:
            continue  # still running: its usage is written when it ends
        unsettled.append({"task_id": task_id, "check_id": check})
    return unsettled


def since_start(spend_limit, setting, task_id, pending, started_at) -> dict:
    """The workspace's figures from the run's start (outside calls included: plan 3.7 ⑥)."""
    return spend_limit.spent(setting, task_id, pending, since=started_at)


# -- what a run may start with (plan 3.3, 3.4) ---------------------------------------------------

REFUSALS = {
    "NO_TARGETS": "지금 차례로 실행할 수 있는 작업이 없습니다. 제외 이유를 확인하세요.",
    "DAILY_CAP_NONE": "종량제 AI(작업·드리프트 검사·API 키 Gemini CLI 포함)를 쓸 수 있는 작업이 있어 하루 상한 없이 차례 실행을 "
    "시작하지 않습니다. 프로젝트 설정 → 예상 비용에서 하루 상한을 정한 뒤 다시 확인하세요.",
    "DAILY_CAP_UNREADABLE": UNREADABLE,
    "DAILY_CAP_REACHED": "오늘 하루 상한에 이미 닿았습니다. 상한을 올리거나 내일 다시 시작하세요.",
    "PRICE_UNKNOWN": "가격을 모르는 종량제 모델(또는 환산할 수 없는 통화)이 있어 하루 상한이 이 호출을 셀 수 없습니다. "
    "프로젝트 설정 → 예상 비용에서 단가·환율을 넣은 뒤 다시 확인하세요.",
    "BILLING_UNKNOWN": "Gemini CLI가 구독으로 도는지 API 키로 도는지 정해지지 않았습니다. 프로젝트 설정 → 예상 비용의 결제 방식에서 "
    "고른 뒤 다시 확인하세요.",
    "DRIFT_POLICY_MISMATCH": "드리프트 검사에 쓸 AI의 결제 방식이 작업을 승인할 때와 지금이 달라 비용을 정확히 셀 수 없습니다. "
    "AI 설정의 결제 방식을 승인 때와 같게 맞추거나, 바뀐 설정으로 새 작업·계획을 만들어 승인한 뒤 확인하세요.",
    "RUN_ACTIVE": "다른 차례 실행이 진행 중입니다. 그 실행이 끝난 뒤 다시 확인하세요.",
    "LIVE_RUNS": "실행 중인 작업이 있습니다. 그 실행이 끝난 뒤 시작하세요.",
}
UNSETTLED = (
    "비용 기록이 빠진 드리프트 검사가 {n}건({tasks}) 있어 하루 상한이 실제 사용액을 셀 수 없습니다. /usage에서 확인한 뒤 "
    "`devroster task run-ready-drift-checked 검사ID`로 확인했다고 남기고 다시 시작하세요."
)


def today(store) -> dict:
    """Today's cap figures, read the way the gate reads them: none, unreadable (any error) or set."""
    spend_limit = store.spend_limit
    if spend_limit is None:
        return {"state": "none"}
    try:
        day = spend_limit.today()
    except Exception as exc:  # noqa: BLE001 - any failure is "cannot be read" (plan 3.4)
        logger.warning("ready-run could not read the daily cap (%s)", type(exc).__name__)
        return {"state": "unreadable"}
    if day is None:
        return {"state": "none"}
    keys = ("cap", "currency", "spent", "reached", "unknown_calls", "unconverted_calls")
    return {"state": "set", **{key: day.get(key) for key in keys}}


def drift_candidates(config_root) -> list[dict]:
    """Every reviewer a drift check could pick, with the model it would call (plan 3.3 ②): the
    developer is not known before the run, so every enabled AI tool is a candidate."""
    ai = ai_defaults(config_root)
    found = []
    for provider, row in sorted(ai["runners"].items()):
        if row.get("enabled"):
            selection = select_model(runner_config(config_root, ai, provider), {"title": "Drift check", "scope": []}, "drift")
            found.append({"provider": provider, "model": selection["model"]})
    return found


def target_view(store, task_id, candidates, now) -> dict:
    """One target as the confirmation shows it: what makes it pay per use, its drift reviewers
    billed under its approved settings, and what cannot be priced or billed (plan 3.3)."""
    snapshot = store.snapshot(task_id)
    resolved = snapshot["resolved"]
    policy = price_catalog.resolve(resolved.get("usage_policy"))
    current = current_policy(store.db)
    providers = _providers(resolved)
    metered_by = [f"runner:{p}" for p in sorted(providers) if billing_kind(policy, p) == "metered"]
    listed_billing = (policy or {}).get("billing")
    billing: dict = listed_billing if isinstance(listed_billing, dict) else {}
    unknown_billing = ["gemini_cli"] if "gemini_cli" in providers and "gemini_cli" not in billing else []
    checked = approval_prices.approved(store, [task_id], clock=lambda: now, basis=2)  # every metered model, basis 1 too
    rows = list(checked["rows"])
    entry, mismatch = None, False
    mode = drift.gate_mode(resolved)
    if mode != "off":
        listed = []
        for item in candidates:
            kind = billing_kind(policy, item["provider"])
            mismatch = mismatch or kind != billing_kind(current, item["provider"])
            listed.append(dict(item, billing=kind))
            rows += unpriced_metered(policy, [(item["provider"], item["model"])], now)
        if any(item["billing"] == "metered" for item in listed):
            metered_by.append("drift")
        entry = {"task_id": task_id, "mode": mode, "candidates": listed}
    if unknown_billing:
        metered_by.append("gemini_cli")
    limits = resolved.get("execution_limits") or {}
    budget = (policy or {}).get("estimated_budget")
    graph = resolved.get("workflow_graph") if isinstance(resolved.get("workflow_graph"), dict) else {}
    return {
        "task_id": task_id,
        "snapshot_digest": snapshot["digest"],
        "metered": bool(metered_by),
        "metered_by": metered_by,
        "budget": None if not budget else {"amount": budget, "currency": (policy or {}).get("currency"), "pause": bool((policy or {}).get("pause_at_budget"))},
        "limits": {key: limits.get(key) for key in ("max_attempts", "max_runner_seconds", "max_reentries", "phase_timeout_seconds", "session_timeout_seconds")},
        "approval_nodes": sum(1 for node in graph.get("nodes") or () if isinstance(node, dict) and node.get("kind") == "approval"),
        "_price_rows": rows,
        "_price_problem": checked["problem"],
        "_billing_unknown": unknown_billing,
        "_drift": entry,
        "_drift_mismatch": mismatch,
    }


def refusal(store, views, daily, live, unsettled) -> dict | None:
    """The first reason a run may not start (plan 3.4), or None. ``views`` are target_view rows,
    ``live`` the RUN_ACTIVE/LIVE_RUNS code or "", ``unsettled`` the unsettled drift checks."""
    if live:
        return {"code": live, "message": REFUSALS[live]}
    if not views:
        return {"code": "NO_TARGETS", "message": REFUSALS["NO_TARGETS"]}
    metered = any(view["metered"] for view in views)
    if daily["state"] == "unreadable":
        return {"code": "DAILY_CAP_UNREADABLE", "message": REFUSALS["DAILY_CAP_UNREADABLE"]}
    if daily["state"] == "none" and metered:
        return {"code": "DAILY_CAP_NONE", "message": REFUSALS["DAILY_CAP_NONE"]}
    if daily.get("reached"):
        return {"code": "DAILY_CAP_REACHED", "message": REFUSALS["DAILY_CAP_REACHED"]}
    if any(view["_billing_unknown"] for view in views):
        return {"code": "BILLING_UNKNOWN", "message": REFUSALS["BILLING_UNKNOWN"]}
    if any(view["_drift_mismatch"] for view in views):
        return {"code": "DRIFT_POLICY_MISMATCH", "message": REFUSALS["DRIFT_POLICY_MISMATCH"]}
    if unsettled:
        tasks = ", ".join(sorted({item["task_id"] for item in unsettled}))
        return {"code": "PRICE_UNKNOWN", "message": UNSETTLED.format(n=len(unsettled), tasks=tasks)}
    unknown = int(daily.get("unknown_calls") or 0) + int(daily.get("unconverted_calls") or 0)
    if any(view["_price_rows"] or view["_price_problem"] for view in views) or unknown:
        extra = f" 오늘 비용을 모르는 호출 {unknown}회가 있습니다." if unknown else ""
        return {"code": "PRICE_UNKNOWN", "message": REFUSALS["PRICE_UNKNOWN"] + extra}
    return None


def run_limit(daily, confirmed=None) -> dict | None:
    """What the run may spend (D25, D37): today's cap minus today's spend, never more than the
    limit the person confirmed. None without a cap."""
    if daily.get("state") != "set":
        return None
    left = max(0.0, float(daily["cap"]) - float(daily.get("spent") or 0))
    if confirmed is not None:
        left = min(left, float(confirmed))
    return {"amount": round(left, 6), "currency": daily.get("currency")}


def start_figures(daily, limit, started_at) -> dict:
    """ReadyRunStarted.spend: the day's figures at the start and the run's own limit."""
    return {
        "started_at": started_at,
        "day": date.fromtimestamp(started_at).isoformat(),
        "cap": daily.get("cap"),
        "currency": daily.get("currency"),
        "spent": daily.get("spent"),
        "unknown": daily.get("unknown_calls"),
        "unconverted": daily.get("unconverted_calls"),
        "confirmed_limit": limit,
        "run_limit": run_limit(daily, limit),
    }


def drift_usage_settled(db, task_id) -> bool:
    """Whether the task's last drift check has its cost on record (D45): a RunnerUsage row of the
    check, a check stopped by the daily cap before its call, the person's acknowledgement, or no
    check at all."""
    rows = db.rows(
        "SELECT payload_json FROM events WHERE aggregate_id=? AND kind='DriftStarted' ORDER BY version DESC LIMIT 1", (task_id,)
    )
    if not rows:
        return True
    check = str(json.loads(rows[0]["payload_json"]).get("id") or "")
    return not any(item["check_id"] == check for item in unsettled_drift(db, 0.0, time.time()))


class RunGuard:
    """The ready run's check before each new AI send, in the loop's process only.

    ``started`` is the run's ReadyRunStarted payload: its targets, ``spend`` (started_at, day,
    run_limit, ...), ``cost_fingerprint`` and ``drift`` candidates. ``tripped`` keeps the first
    code that stopped a send; the loop stops with it after the task (D46)."""

    def __init__(self, store, plan_id, run_id, started, clock=time.time, keeper=None):
        self.store, self.plan_id, self.run_id, self.clock, self.keeper = store, plan_id, run_id, clock, keeper
        self.targets = list(started.get("targets") or ())
        self.spend = dict(started.get("spend") or {})
        self.fingerprint = started.get("cost_fingerprint") or ""
        self.drift_plan = list(started.get("drift") or ())
        self.tripped = ""

    def _metered(self) -> bool:
        return any(bool(target.get("metered")) for target in self.targets)

    def _lease_held(self) -> bool:
        if self.keeper is not None and getattr(self.keeper, "lost", False):
            return False
        row = self.store.db.rows("SELECT holder,expires_at FROM leases WHERE resource=?", (ready_run.LEASE,))
        return bool(row) and row[0]["holder"] == self.run_id and row[0]["expires_at"] > self.clock()

    def _stop_now(self) -> bool:
        for row in self.store.db.rows(
            "SELECT payload_json FROM events WHERE aggregate_id=? AND kind=?", (self.plan_id, ready_run.STOP_REQUESTED)
        ):
            payload = json.loads(row["payload_json"])
            if payload.get("run_id") == self.run_id and payload.get("now"):
                return True
        return False

    def _over_budget(self, task_id, pending) -> bool:
        """D31: a target whose budget pause is off stops at its estimated budget (the same
        estimate as the pause, without the pause switch and without resumed approvals)."""
        if task_id not in {target.get("task_id") for target in self.targets}:
            return False
        resolved = _resolved(self.store, task_id)
        policy = price_catalog.resolve(resolved.get("usage_policy"))
        if policy is None or policy.get("pause_at_budget") or not policy.get("estimated_budget"):
            return False
        calls = usage_calls(self.store.db, task_id) + pending_calls(task_id, pending)
        summary = estimate(policy, calls, cost_basis(resolved))
        spent = summary.get("budget_cost", summary.get("known_cost")) or 0
        return spent >= policy["estimated_budget"]

    def _daily(self, task_id, pending) -> str:
        spend_limit, setting = self.store.spend_limit, None
        if spend_limit is not None:
            try:
                setting = spend_limit.setting()
            except Exception:  # noqa: BLE001 - an unreadable cap: no call (the daily cap's rule)
                return "DAILY_CAP"
        if setting is None and self._metered():
            return "DAILY_CAP_REMOVED"  # D26: D4 holds for the whole run
        if self.fingerprint and cost_fingerprint(self.store, self.targets, self.drift_plan) != self.fingerprint:
            return "COST_SETTINGS_CHANGED"
        if setting is None:
            return ""
        figures = since_start(spend_limit, setting, task_id, pending, float(self.spend.get("started_at") or 0))
        limit = self.spend.get("run_limit")
        limit = limit.get("amount") if isinstance(limit, dict) else limit
        if limit is not None and figures["spent"] >= float(limit):
            return "RUN_BUDGET"
        if figures.get("unknown_calls") or figures.get("unconverted_calls"):
            return "PRICE_UNKNOWN"
        return ""

    def _judge(self, task_id, pending) -> str:
        if not self._lease_held():
            return "LEASE_LOST"
        if self._stop_now():
            return "USER_STOP_NOW"
        now = self.clock()
        started_at = float(self.spend.get("started_at") or now)
        if now - started_at >= RUN_SECONDS:
            return "RUN_TIME_LIMIT"
        code = self._daily(task_id, pending)
        if code:
            return code
        if self._over_budget(task_id, pending):
            return "BUDGET_EXCEEDED"
        if self.store.spend_limit is not None:
            try:
                day = self.store.spend_limit.today(task_id, pending)
            except Exception:  # noqa: BLE001 - unreadable: no call
                return "DAILY_CAP"
            if day is not None and day["reached"]:
                return "DAILY_CAP"
        if unsettled_drift(self.store.db, midnight(started_at), now):
            return "PRICE_UNKNOWN"
        return ""

    def check(self, task_id, pending=()) -> tuple[str, dict] | None:
        """``(READY_RUN_LIMIT, info)`` when the next send must not go, else None; never raises."""
        try:
            code = self._judge(task_id, list(pending or ()))
        except Exception as exc:  # noqa: BLE001 - what cannot be read stops the send
            logger.warning("ready-run guard could not read its figures (%s)", type(exc).__name__)
            code = "READ_FAILED"
        if not code:
            return None
        self.tripped = self.tripped or code
        return REASON, {"tripped": code, "task_id": task_id}

    def require_send(self, task_id, pending=()) -> None:
        """The send gate's contract (D50): raises when the send must not go, else returns None."""
        if self.check(task_id, pending) is not None:
            raise DomainError(ErrorCode.POLICY_VIOLATION, REASON)

    def drift(self, task_id, provider, model) -> None:
        """Before a drift check sends: the reviewer must be one confirmed for this task, and the
        current settings must still bill it as confirmed and as the task's approval did (D44)."""
        allowed = next((item for item in self.drift_plan if item.get("task_id") == task_id), None)
        try:
            ok = allowed is not None and drift.gate_mode(_resolved(self.store, task_id)) != "off"
            if ok and allowed is not None:
                now = current_policy(self.store.db)
                approved = price_catalog.resolve(_resolved(self.store, task_id).get("usage_policy"))
                listed: list = list(allowed.get("candidates") or [])
                match = [c for c in listed if c.get("provider") == provider and c.get("model") == model]
                ok = bool(match) and billing_kind(now, provider) == match[0].get("billing") == billing_kind(approved, provider)
        except Exception as exc:  # noqa: BLE001 - unreadable settings: no send
            logger.warning("ready-run guard could not check the drift reviewer (%s)", type(exc).__name__)
            ok = False
        if not ok:
            self.tripped = self.tripped or "DRIFT_POLICY_CHANGED"
            raise DomainError(ErrorCode.POLICY_VIOLATION, REASON)
        self.require_send(task_id)
