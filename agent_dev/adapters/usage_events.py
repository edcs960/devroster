"""AI calls recorded for tasks, read without the workflow store.

The store's budget checks, the task views and the /usage dashboard all read them; this module
sits below them all.

Two kinds of records exist (T-26, decision D-16 A):
- ``AICallUsage``: one per real provider call, written where the call ended (success or not).
- ``RunnerUsage``: one per workflow attempt with its runner time; before T-26 it also carried
  the attempt's only usage (the successful answer's).

Per (task, attempt) the source is chosen once: an attempt whose RunnerUsage says
``usage_mode: "calls"`` or that has any AICallUsage reads its call records (none = no call);
every other attempt is an old one and reads its RunnerUsage as before. A call record the sink
could not save is carried in its attempt's RunnerUsage (``unsaved_calls``) and read the same. Runner time always comes
from RunnerUsage, so it is never added twice.
"""

import json

KINDS = ("RunnerUsage", "AICallUsage")


def _payload(row):
    try:
        payload = json.loads(row["payload_json"])
    except (TypeError, ValueError):
        return {}
    return payload if isinstance(payload, dict) else {}


def task_rows(db, task_ids=None):
    """Both kinds of usage rows, oldest first, in one query (one consistent read)."""
    sql = (
        "SELECT aggregate_id,kind,payload_json,created_at FROM events "
        "WHERE kind IN ('RunnerUsage','AICallUsage')"
    )
    params = ()
    if task_ids is not None:
        task_ids = list(task_ids)
        if not task_ids:
            return []
        sql += " AND aggregate_id IN (" + ",".join("?" * len(task_ids)) + ")"
        params = tuple(task_ids)
    return [
        {"task_id": row["aggregate_id"], "kind": row["kind"], "payload": _payload(row), "created_at": row["created_at"]}
        for row in db.rows(sql + " ORDER BY created_at,aggregate_id,version", params)
    ]


def _key(row):
    return row["task_id"], str(row["payload"].get("attempt_id") or "")


def _with_unsaved(rows):
    """The rows plus the call records a RunnerUsage row carries because they could not be saved."""
    for row in rows:
        yield row
        unsaved = row["payload"].get("unsaved_calls") if row["kind"] == "RunnerUsage" else None
        for record in unsaved if isinstance(unsaved, list) else []:
            if isinstance(record, dict):
                yield {"task_id": row["task_id"], "kind": "AICallUsage", "payload": record, "created_at": row["created_at"]}


def select(rows):
    """(calls, timed) chosen per (task, attempt) from ``task_rows``.

    calls: AICallUsage rows of call attempts (a call_id counted once) and RunnerUsage rows of
    old attempts. timed: RunnerUsage rows of call attempts, read only for their runner time.
    """
    rows = list(_with_unsaved(rows))
    by_calls = {
        _key(row)
        for row in rows
        if row["kind"] == "AICallUsage" or row["payload"].get("usage_mode") == "calls"
    }
    calls, timed, seen = [], [], set()
    for row in rows:
        if row["kind"] == "AICallUsage":
            call_id = row["payload"].get("call_id")
            if call_id:
                if (row["task_id"], call_id) in seen:
                    continue
                seen.add((row["task_id"], call_id))
            calls.append(row)
        elif _key(row) in by_calls:
            timed.append(row)
        else:
            calls.append(row)
    return calls, timed


def _dict(value):
    return value if isinstance(value, dict) else {}


def _time(row):
    recorded = row["payload"].get("recorded_at")
    if isinstance(recorded, (int, float)) and not isinstance(recorded, bool) and recorded > 0:
        return recorded
    return row["created_at"]


def flat(row):
    """One call in the shape the pricers take (estimate, price_call)."""
    payload = row["payload"]
    if row["kind"] == "AICallUsage":
        return {
            "task_id": row["task_id"],
            "call_id": payload.get("call_id") or None,
            "attempt_id": payload.get("attempt_id") or "",
            "phase_id": payload.get("phase_id") or "",
            "purpose": payload.get("purpose") or "phase",
            "failed": payload.get("failed") is True,
            "provider": payload.get("provider") or "",
            "model": payload.get("model") or "",
            "usage": _dict(payload.get("usage")),
            "usage_detail": _dict(payload.get("usage_detail")),
            "created_at": _time(row),
            "source": "canonical",
        }
    selection = _dict(payload.get("selection"))
    return {
        "task_id": row["task_id"],
        "call_id": payload.get("attempt_id"),
        "attempt_id": payload.get("attempt_id") or "",
        "phase_id": payload.get("phase_id") or "",
        "purpose": "phase",
        "failed": False,
        "provider": payload.get("provider") or "",
        "model": selection.get("model") or "",
        "usage": _dict(payload.get("usage")),
        "usage_detail": _dict(payload.get("usage_detail")),
        "created_at": row["created_at"],
        "source": "canonical",
    }


def usage_calls(db, task_id):
    """The task's recorded calls (each old attempt is one call, call_id = attempt id)."""
    calls, _timed = select(task_rows(db, [task_id]))
    # A session member shares another node's call; counting it would add an unpriced call.
    return [flat(row) for row in calls if not (row["kind"] == "RunnerUsage" and row["payload"].get("ai_call") is False)]


def pending_calls(task_id, records):
    """Call records not saved yet, in the pricers' shape."""
    return [
        flat({"task_id": task_id, "kind": "AICallUsage", "payload": record, "created_at": record.get("recorded_at") or 0})
        for record in records
        if isinstance(record, dict)
    ]


def report_calls(rows):
    """The chosen rows in the /usage report's shape: {task_id, payload, created_at[, timed]}.

    A call record's payload is given the RunnerUsage shape the report reads (selection.model);
    a timed row only adds its attempt's runner time.
    """
    calls, timed = select(rows)
    result = []
    for row in calls:
        if row["kind"] == "AICallUsage":
            call = flat(row)
            payload = {key: call[key] for key in ("call_id", "attempt_id", "phase_id", "provider", "usage", "usage_detail", "failed", "purpose")}
            payload["selection"] = {"model": call["model"]}
            result.append({"task_id": row["task_id"], "payload": payload, "created_at": call["created_at"]})
        else:
            result.append({"task_id": row["task_id"], "payload": row["payload"], "created_at": row["created_at"]})
    result.extend(
        {"task_id": row["task_id"], "payload": row["payload"], "created_at": row["created_at"], "timed": True}
        for row in timed
    )
    return sorted(result, key=lambda call: call["created_at"])


def attempt_usage(rows):
    """RunnerUsage payloads for the attempt summary, a call attempt's usage being its calls' sum."""
    calls, timed = select(rows)
    sums = {}
    for row in calls:
        if row["kind"] != "AICallUsage":
            continue
        total = sums.setdefault(_key(row)[1], {})
        for key, count in _dict(row["payload"].get("usage")).items():
            if type(count) is int and count >= 0:
                total[key] = total.get(key, 0) + count
    events = [row["payload"] for row in calls if row["kind"] == "RunnerUsage"]
    seen = set()
    for row in timed:
        attempt = _key(row)[1]
        seen.add(attempt)
        events.append(dict(row["payload"], usage=sums.get(attempt, {})))
    # An attempt still running (or stopped before its RunnerUsage) already has calls.
    events.extend({"attempt_id": attempt, "usage": usage} for attempt, usage in sums.items() if attempt not in seen)
    return events
