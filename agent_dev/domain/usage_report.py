"""Project-wide AI usage, estimated cost and task progress from recorded calls.

Pure aggregation: callers pass tasks, RunnerUsage payloads and each task's approved
usage_policy. Costs reuse price_call, so they are the same price-book estimates the
per-task view shows (the owner's prices, then the automatic list), never real bills.
A session member that shared another node's AI call (ai_call false) is not a call and
is skipped.

Studio planning calls are not tasks. They arrive with studio_id instead of task_id
and are linked to the tasks that a handoff of that Studio project created, so a
feature's cost covers planning as well as development.
"""

from agent_dev.domain.price_catalog import CURRENCY, SOURCE_NAME
from agent_dev.domain.status import STATE_GROUP
from agent_dev.domain.usage_policy import CACHED_INSIDE_INPUT, CACHED_SEPARATE, price_call

TOKEN_KEYS = ("input_tokens", "output_tokens", "cached_input_tokens")
# Cache hit rate (T-32): input read from the provider's cache over all input, from calls that
# reported both counts. Anthropic and Claude CLI report cached input next to the rest; the
# others count it inside input. A call that reported no cached count is left out, never 0.
CACHE_KEYS = ("cache_read_measured", "cache_input_measured", "cache_measured_calls")
# Task states grouped by what the user should do about them (the shared definition, T-24 K3).
STATE_GROUPS = STATE_GROUP
GROUPS = ("in_progress", "needs_user", "blocked", "planned", "completed", "cancelled")
# Order for the open-task list: what needs attention first.
ATTENTION = {"blocked": 0, "needs_user": 1, "in_progress": 2, "planned": 3}
OPEN_LIMIT = 50


def _bucket():
    # ``cost`` adds every priced call (as before); ``kinds`` splits it into pay-per-use,
    # subscription (API prices, not money spent) and previous (priced by the earlier rules).
    return {"calls": 0, **dict.fromkeys(TOKEN_KEYS, 0), "total_tokens": 0, **dict.fromkeys(CACHE_KEYS, 0),
            "cost": {}, "kinds": {}}


def _cache_counts(usage, provider):
    """(cached, all input) of one call for the cache hit rate, or None when it cannot count."""
    if "input_tokens" not in usage or "cached_input_tokens" not in usage:
        return None
    read, given = usage["cached_input_tokens"], usage["input_tokens"]
    if provider in CACHED_SEPARATE:
        return read, given + read
    if provider in CACHED_INSIDE_INPUT and read <= given:
        return read, given
    return None


def _add(bucket, usage, parts, provider=""):
    """One call: its legacy token counters and its priced parts [(kind, currency, cost)]."""
    bucket["calls"] += 1
    for key in TOKEN_KEYS:
        bucket[key] += usage.get(key, 0)
    counted = _cache_counts(usage, provider)
    if counted:
        bucket["cache_read_measured"] += counted[0]
        bucket["cache_input_measured"] += counted[1]
        bucket["cache_measured_calls"] += 1
    bucket["total_tokens"] += usage.get("input_tokens", 0) + usage.get("output_tokens", 0)
    for kind, currency, cost in parts:
        if cost is None:
            continue
        bucket["cost"][currency] = bucket["cost"].get(currency, 0.0) + cost
        split = bucket["kinds"].setdefault(kind, {})
        split[currency] = split.get(currency, 0.0) + cost


def _add_cost(bucket, kind, currency, cost):
    """A priced part's cost only (its call and tokens are counted where the call is)."""
    if cost is None:
        return
    bucket["cost"][currency] = bucket["cost"].get(currency, 0.0) + cost
    split = bucket["kinds"].setdefault(kind, {})
    split[currency] = split.get(currency, 0.0) + cost


def _rounded(bucket):
    measured = bucket["cache_input_measured"]
    return dict(
        bucket,
        cache_hit_rate=round(bucket["cache_read_measured"] / measured, 4) if measured else None,
        cost={k: round(v, 6) for k, v in sorted(bucket["cost"].items())},
        kinds={kind: {k: round(v, 6) for k, v in sorted(costs.items())} for kind, costs in sorted(bucket["kinds"].items())},
    )


def _usage(value):
    if not isinstance(value, dict):
        return {}
    return {
        k: v for k, v in value.items() if k in TOKEN_KEYS and type(v) is int and 0 <= v <= 10**12
    }


def progress(tasks):
    """Current task states; independent of the reporting period."""
    states: dict[str, int] = {}
    groups: dict[str, int] = dict.fromkeys(GROUPS, 0)
    for task in tasks:
        states[task["state"]] = states.get(task["state"], 0) + 1
        groups[STATE_GROUPS.get(task["state"], "planned")] += 1
    countable = len(tasks) - groups["cancelled"]
    open_tasks = sorted(
        (
            {
                "id": t["id"],
                "title": t["title"],
                "state": t["state"],
                "group": STATE_GROUPS.get(t["state"], "planned"),
                "updated_at": t.get("updated_at"),
            }
            for t in tasks
            if STATE_GROUPS.get(t["state"]) not in {"completed", "cancelled"}
        ),
        key=lambda t: (ATTENTION[t["group"]], -(t["updated_at"] or 0)),
    )
    return {
        "total": len(tasks),
        "groups": groups,
        "states": dict(sorted(states.items())),
        "completion_rate": round(groups["completed"] / countable, 4) if countable else None,
        "open": open_tasks[:OPEN_LIMIT],
        "open_total": len(open_tasks),
    }


def report(tasks, calls, policies, *, since=None, day=None, days=(), studios=None, bases=None):
    """Usage and cost for calls at or after ``since`` plus current progress.

    calls: dicts with task_id (or studio_id for planning calls), payload (a RunnerUsage
    shaped payload) and created_at; policy_key picks the price book when present. A call
    record (T-26) carries call_id, failed and purpose; a row marked ``timed`` adds only its
    attempt's runner time (that attempt's calls are its call records).
    policies: task id (or policy_key) -> normalized usage_policy or None.
    day: created_at -> "YYYY-MM-DD" label; days: the labels the daily series covers.
    studios: Studio project id -> {"title", "tasks": [task ids its handoffs created]}.
    bases: task id -> cost basis of its approved snapshot (missing = 1). Studio calls carry
    their own basis and billing kind in ``priced``.
    """
    bases = bases or {}
    titles = {t["id"]: t for t in tasks}
    studios = studios or {}
    totals = dict(_bucket(), runner_seconds=0.0, unmeasured_calls=0, task_calls=0, studio_calls=0, failed_calls=0)
    purposes = {}
    models, roles, per_task, per_studio = {}, {}, {}, {}
    daily = {label: _bucket() for label in days}
    known_calls, unknown_calls, auto_calls, reasons, unpriced = 0, 0, 0, {}, set()
    kind_counts, flag_counts = {}, {}
    converted = 0  # Automatically priced calls shown through a project's exchange rate.
    seen, timed = set(), set()
    for call in calls:
        payload = call["payload"] if isinstance(call.get("payload"), dict) else {}
        created = call.get("created_at") or 0
        if payload.get("ai_call") is False or (since is not None and created < since):
            continue
        if call.get("timed"):
            # The attempt's calls are its call records; this row adds only its runner time, once.
            key = (call.get("task_id") or "", payload.get("attempt_id") or "")
            seconds = payload.get("runner_seconds")
            if key not in timed and isinstance(seconds, (int, float)) and not isinstance(seconds, bool) and 0 <= seconds < 10**7:
                totals["runner_seconds"] += seconds
            timed.add(key)
            continue
        attempt = payload.get("call_id") or payload.get("attempt_id")
        if attempt:
            if attempt in seen:
                continue
            seen.add(attempt)
        totals["failed_calls"] += payload.get("failed") is True
        purpose = payload.get("purpose") or "phase"
        purposes[purpose] = purposes.get(purpose, 0) + 1
        task_id, studio_id = call.get("task_id") or "", call.get("studio_id") or ""
        usage = _usage(payload.get("usage"))
        selection = payload["selection"] if isinstance(payload.get("selection"), dict) else {}
        provider = payload.get("provider") or ""
        model = selection.get("model") or ""
        key = call.get("policy_key") or task_id
        policy = policies.get(key)
        parts = []  # (kind, currency, cost, reason, provider, model)
        if isinstance(call.get("priced"), dict):
            # Priced when recorded (Studio jobs freeze the price book at queue time).
            priced = call["priced"]
            currency = priced.get("currency")
            stored = priced.get("parts") if priced.get("basis") == 2 and isinstance(priced.get("parts"), list) else None
            entries = stored if stored else [
                {"kind": priced.get("billing") if priced.get("basis") == 2 else "previous", "cost": priced.get("cost"),
                 "reason": priced.get("reason"), "provider": provider, "model": model}
            ]  # fmt: skip
            for entry in entries:
                if not isinstance(entry, dict):
                    continue
                kind = entry.get("kind") if entry.get("kind") in ("metered", "subscription", "previous") else "previous"
                cost, reason = entry.get("cost"), str(entry.get("reason") or "price_missing")
                if not isinstance(cost, (int, float)) or isinstance(cost, bool) or cost < 0 or not currency:
                    cost = None
                    reason = reason if reason not in ("estimated", "estimated_auto") else "price_missing"
                parts.append((kind, currency, cost, reason, str(entry.get("provider") or provider), str(entry.get("model") or model)))
                for flag in entry.get("flags") or []:
                    if isinstance(flag, str) and len(flag) <= 40:
                        flag_counts[flag] = flag_counts.get(flag, 0) + 1
        elif policy is None:
            parts.append(("previous", None, None, "price_book_missing", provider, model))
        else:
            basis = bases.get(task_id, 1) if task_id else 1
            entry = {"provider": provider, "model": model, "usage": usage, "created_at": created,
                     "usage_detail": payload.get("usage_detail")}  # fmt: skip
            for part in price_call(policy, entry, basis):
                parts.append((part["kind"], policy["currency"], part["cost"], part["reason"], part["provider"], part["model"]))
                for flag in part["flags"]:
                    flag_counts[flag] = flag_counts.get(flag, 0) + 1
        for kind, currency, cost, reason, _provider, _model in parts:
            counts = kind_counts.setdefault(kind, {"known_calls": 0, "unknown_calls": 0})
            if cost is None:
                if reason == "price_book_missing":
                    unpriced.add(key)
                unknown_calls += 1
                counts["unknown_calls"] += 1
                reasons[reason] = reasons.get(reason, 0) + 1
            else:
                known_calls += 1
                counts["known_calls"] += 1
                auto_calls += reason == "estimated_auto"
                converted += reason == "estimated_auto" and currency != CURRENCY
        priced_parts = [(kind, currency, cost) for kind, currency, cost, _reason, _p, _m in parts]
        seconds = payload.get("runner_seconds")
        if isinstance(seconds, (int, float)) and not isinstance(seconds, bool) and 0 <= seconds < 10**7:
            totals["runner_seconds"] += seconds
        if "input_tokens" not in usage or "output_tokens" not in usage:
            totals["unmeasured_calls"] += 1
        _add(totals, usage, priced_parts, provider)
        # Calls and tokens go to the selected model; each part's cost to the model that answered.
        _add(models.setdefault((provider, model), _bucket()), usage, [], provider)
        for kind, currency, cost, _reason, part_provider, part_model in parts:
            _add_cost(models.setdefault((part_provider or provider, part_model or model), _bucket()), kind, currency, cost)
        _add(roles.setdefault(payload.get("phase_id") or "", _bucket()), usage, priced_parts, provider)
        if studio_id:
            totals["studio_calls"] += 1
            _add(per_studio.setdefault(studio_id, _bucket()), usage, priced_parts, provider)
        else:
            totals["task_calls"] += 1
            row = per_task.setdefault(task_id, dict(_bucket(), last_call_at=0))
            _add(row, usage, priced_parts, provider)
            row["last_call_at"] = max(row["last_call_at"], created)
        label = day(created) if day else None
        if label in daily:
            _add(daily[label], usage, priced_parts, provider)
    def by_cost(row):
        return (-sum(row[1]["cost"].values()), -row[1]["total_tokens"], str(row[0]))

    totals["runner_seconds"] = round(totals["runner_seconds"], 3)
    return {
        "progress": progress(tasks),
        "totals": dict(_rounded(totals), purposes=dict(sorted(purposes.items()))),
        "cost": {
            "known_calls": known_calls,
            "auto_calls": auto_calls,
            "unknown_calls": unknown_calls,
            "reasons": dict(sorted(reasons.items())),
            "kinds": dict(sorted(kind_counts.items())),
            "flags": dict(sorted(flag_counts.items())),
            "unpriced_tasks": len(unpriced),
            "note": (
                "작업마다 승인된 가격표로 계산한 추정치입니다. "
                + (
                    f"{auto_calls}회는 직접 입력한 가격이 없어 자동 가격표({SOURCE_NAME} 공개 단가)로 "
                    "계산했습니다. "
                    if auto_calls
                    else ""
                )
                + (
                    "USD가 아닌 프로젝트는 그 단가를 프로젝트에 입력한 환율로 바꿨습니다. "
                    if converted
                    else ""
                )
                + "실제 청구액이 아닙니다."
            ),
        },
        "by_model": [
            dict(_rounded(b), provider=p, model=m) for (p, m), b in sorted(models.items(), key=by_cost)
        ],
        "by_role": [dict(_rounded(b), role=r) for r, b in sorted(roles.items(), key=by_cost)],
        "by_task": [
            dict(
                _rounded(b),
                id=t,
                title=titles.get(t, {}).get("title", t),
                state=titles.get(t, {}).get("state", ""),
            )
            for t, b in sorted(per_task.items(), key=lambda r: -r[1]["last_call_at"])
        ],
        "daily": [dict(_rounded(daily[label]), day=label) for label in days],
        "by_studio": _features(studios, per_studio, per_task, titles),
    }


def _merge(*buckets):
    merged = _bucket()
    for bucket in buckets:
        for key in ("calls", *TOKEN_KEYS, "total_tokens", *CACHE_KEYS):
            merged[key] += bucket[key]
        for currency, amount in bucket["cost"].items():
            merged["cost"][currency] = merged["cost"].get(currency, 0.0) + amount
        for kind, costs in bucket.get("kinds", {}).items():
            split = merged["kinds"].setdefault(kind, {})
            for currency, amount in costs.items():
                split[currency] = split.get(currency, 0.0) + amount
    return merged


def _features(studios, per_studio, per_task, titles):
    """Each Studio plan with its own generation usage and its handed-off tasks' execution."""
    rows = []
    for studio_id in sorted(set(studios) | set(per_studio)):
        info = studios.get(studio_id, {})
        linked = [t for t in info.get("tasks", []) if t in titles]
        planning = per_studio.get(studio_id, _bucket())
        execution = _merge(*(per_task[t] for t in linked if t in per_task))
        if not planning["calls"] and not execution["calls"]:
            continue
        rows.append(
            {
                "id": studio_id,
                "title": info.get("title") or studio_id,
                "tasks": [
                    {"id": t, "title": titles[t]["title"], "state": titles[t]["state"]} for t in linked
                ],
                "planning": _rounded(planning),
                "execution": _rounded(execution),
                "total": _rounded(_merge(planning, execution)),
            }
        )
    return sorted(rows, key=lambda r: (-sum(r["total"]["cost"].values()), -r["total"]["total_tokens"], r["id"]))
