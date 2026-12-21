"""Loads the stop report of a blocked task (T-170): one consistent read, secrets masked first.

The rules live in domain/blocked_report; this reads the task row, its events and its attempts in
one read transaction, so a stop written between two reads cannot pair with another state.
"""

import json

from agent_dev.adapters.state.sqlite import note_store
from agent_dev.domain import blocked_report, resume_note
from agent_dev.domain.content import digest, redact
from agent_dev.domain.execution_limits import limits

# Only these events feed the report: the rest (check output, prompts) is never read here.
KINDS = (
    "ExecutionBlocked", "ExecutionBlockLinked", "FindingDetected", "FailureRepeatChecked", "FindingReentry",
    "PhaseStarted", "AttemptBaselineSaved", "AttemptChangesChecked", "WorkflowRoleResult",
    "StructuredRoleEditsApplied",
)  # fmt: skip


def load(db, task_id, secrets=()):
    """The report dict, or None when the task is not stopped by a finding's repeat or budget."""
    connection = db.connect()
    try:
        connection.execute("BEGIN")
        task = connection.execute("SELECT state,version,generation FROM tasks WHERE id=?", (task_id,)).fetchone()
        if task is None or task["state"] != "blocked":
            return None
        events, attempts = _read(connection, task_id, secrets)
        resolved, snapshot_ok = _snapshot(connection, task_id)
        retries = {r["fingerprint"]: int(r["retries"]) for r in connection.execute(
            "SELECT fingerprint,retries FROM findings WHERE task_id=? AND state='open'", (task_id,))}  # fmt: skip
    finally:
        connection.rollback()
        connection.close()
    budget = limits(resolved.get("execution_limits"))["max_reentries"] if resolved is not None else 1
    return blocked_report.build(dict(task), events, attempts, tuple(secrets), resolved, snapshot_ok, retries, budget)


def note(db, task_id, secrets=()):
    """Where the task's latest person's note is (T-176 3.2), or None without one: worked out on
    each read from the note, the task and whether its target wrote the prompt since."""
    connection = db.connect()
    try:
        connection.execute("BEGIN")
        task = connection.execute("SELECT state,generation FROM tasks WHERE id=?", (task_id,)).fetchone()
        row = connection.execute(
            "SELECT id,version,payload_json FROM events WHERE aggregate_id=? AND kind=? ORDER BY version DESC LIMIT 1",
            (task_id, note_store.KIND),
        ).fetchone()
        if task is None or row is None:
            return None
        payload = _payload(row["payload_json"], secrets)
        target, generation = str(payload.get("target", "")), payload.get("generation")
        given = isinstance(generation, int) and note_store.prompted(connection, task_id, target, generation)
        restopped = note_store.stopped_after(connection, task_id, row["version"], finding=True)
        skipped = isinstance(generation, int) and not given and note_store.passed_by(connection, task_id, target, generation)
        blocked_since = note_store.stopped_after(connection, task_id, row["version"])
    finally:
        connection.rollback()
        connection.close()
    return {
        "status": resume_note.status(generation, task["generation"], task["state"], given, restopped, skipped),
        "note_id": row["id"], "version": row["version"], "target": blocked_report.text(target, secrets=tuple(secrets)),
        "phases": [blocked_report.text(p, secrets=tuple(secrets)) for p in payload.get("phases") or []],
        "generation": generation, "chars": payload.get("chars"), "beyond_limit": bool(payload.get("beyond_limit")),
        "note_text": blocked_report.note_text(payload.get("note", ""), secrets=tuple(secrets)),
        "blocked_since": blocked_since,  # any stop since (a daily cap too): its reason comes first
    }  # fmt: skip


def _snapshot(connection, task_id):
    """The approved run conditions ({} without them) and whether their hash still matches."""
    row = connection.execute(
        "SELECT s.digest,s.resolved_json FROM input_snapshots s JOIN tasks t ON t.snapshot_id=s.id WHERE t.id=?",
        (task_id,),
    ).fetchone()
    if row is None:
        return {}, True
    try:
        resolved = json.loads(row["resolved_json"])
    except ValueError:
        return {}, False
    if not isinstance(resolved, dict):
        return {}, False
    return resolved, digest(resolved) == row["digest"]


def read(db, task_id, secrets=()):
    """The events the report reads and the task's attempts, in one read transaction (T-176)."""
    connection = db.connect()
    try:
        connection.execute("BEGIN")
        return _read(connection, task_id, secrets)
    finally:
        connection.rollback()
        connection.close()


def _read(connection, task_id, secrets):
    marks = ",".join("?" * len(KINDS))
    events = [
        {"id": row["id"], "version": row["version"], "kind": row["kind"], "payload": _payload(row["payload_json"], secrets)}
        for row in connection.execute(
            f"SELECT id,version,kind,payload_json FROM events WHERE aggregate_id=? AND kind IN ({marks}) ORDER BY version",
            (task_id, *KINDS),
        )
    ]  # fmt: skip
    attempts = [
        dict(row) for row in connection.execute(
            "SELECT id,phase_id,attempt_no,generation FROM phase_attempts WHERE task_id=?", (task_id,)
        )
    ]  # fmt: skip
    return events, attempts


def _payload(raw, secrets):
    try:
        value = json.loads(raw)
    except ValueError:
        return {}
    if not isinstance(value, dict):
        return {}
    # Masked here as stored, and again on each shown text by the report (after decoding, before cuts).
    return redact(value, tuple(secrets)) if isinstance(value, dict) else {}
