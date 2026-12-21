"""The ready run loop: a plan's confirmed targets, one at a time (T-172 plan 3.5, 3.7, 3.9, 3.10).

The loop holds the workspace's ``ready-run`` lease through a ``Keeper`` and writes every event
only while it still holds it (``store.event_fenced``): a loop that lost its lease writes nothing
more. Its ``RunGuard`` sits in ``store.run_guard`` for the whole run, so every new AI send of
this process asks it first. It never resumes a blocked task or one waiting for capacity, and it
never runs a task again that it did not start itself.
"""

from __future__ import annotations

import json
import logging
import threading
import time
import uuid
from datetime import date
from pathlib import Path

from agent_dev.adapters import (
    drift_check,
    failure_log,
    memory_room,
    ready_run_view,
    workspace_trust,
)
from agent_dev.adapters.ready_run_spend import (
    RUN_SECONDS,
    RunGuard,
    drift_usage_settled,
    start_figures,
)
from agent_dev.adapters.secrets import merged, require_readable
from agent_dev.domain import ready_run
from agent_dev.domain.errors import DomainError, ErrorCode
from agent_dev.domain.status import TaskStatus
from agent_dev.storage.process_registry import ProcessRegistry

logger = logging.getLogger(__name__)
LOOP_TTL, BEAT, RETRIES = 120, 30, (0.5, 1, 2)  # D28
MEMORY_WAIT, PROCESS_WAIT, LEASE_WAIT = (10, 120), (5, 60), (15, 600)  # (every, at most) seconds, D14 D15 D27
FINISHED_AGAIN = "이미 끝난 차례 실행입니다. 새로 확인해 시작하세요."
OTHER_DAY = "다른 날 시작한 차례 실행은 이어 가지 않습니다. 새로 확인해 시작하세요."
STALE = "확인한 뒤 대상이나 비용 조건이 바뀌었습니다. 다시 확인하세요."
RUN_ACTIVE = "다른 차례 실행이 진행 중입니다. 그 실행이 끝난 뒤 다시 확인하세요."
FAILING = {"RUN_FAILED", "LEASE_LOST", "UNEXPECTED_STATE"}


class LeaseLost(Exception):
    """The loop's lease is gone: it writes nothing more."""


class Keeper:
    """The loop's own hold on ``ready-run`` (D28): a beat every 30 s, three retries (0.5, 1, 2 s)
    before it counts as lost; ``alive`` checks the row itself every time."""

    def __init__(self, safety, store, holder, *, clock=time.time, wait=None):
        self.safety, self.store, self.holder, self.clock = safety, store, holder, clock
        self.wait = wait or threading.Event().wait
        self.lease: dict = {}
        self.lost = False
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    def acquire(self):
        try:
            self.lease = self.safety.acquire(ready_run.LEASE, self.holder, ttl=LOOP_TTL)
        except DomainError as exc:
            if exc.code == ErrorCode.LEASE_CONFLICT:
                raise DomainError(ErrorCode.LEASE_CONFLICT, RUN_ACTIVE) from exc
            raise
        self._thread = threading.Thread(target=self._beat, name="devroster-ready-run", daemon=True)
        self._thread.start()

    def _beat(self):
        while not self._stop.wait(BEAT):
            for delay in (0, *RETRIES):
                if delay and self._stop.wait(delay):
                    return
                try:
                    self.safety.heartbeat(self.lease, ttl=LOOP_TTL)
                    break
                except Exception as exc:  # noqa: BLE001 - retried, then the lease counts as lost
                    logger.warning("ready-run lease beat failed (%s)", type(exc).__name__)
            else:
                self.lost = True
                return

    def alive(self) -> bool:
        if self.lost or not self.lease:
            return False
        try:
            with self.store.db.transaction() as connection:
                self.store.assert_lease(connection, self.lease)
            return True
        except DomainError:
            return False

    def require(self):
        if not self.alive():
            raise LeaseLost()

    def release(self):
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=5)
        if self.lease:
            try:
                self.safety.release(self.lease)
            except Exception as exc:  # noqa: BLE001 - it expires on its own
                logger.warning("ready-run lease release failed (%s)", type(exc).__name__)


def _write(store, keeper, aggregate_id, kind, payload):
    try:
        return store.event_fenced(keeper.lease, aggregate_id, kind, payload)
    except DomainError as exc:
        if exc.code == ErrorCode.LEASE_CONFLICT:
            keeper.lost = True
            raise LeaseLost() from exc
        raise


def _stop_request(db, plan_id, run_id) -> str:
    code = ""
    for row in db.rows(
        "SELECT payload_json FROM events WHERE aggregate_id=? AND kind=?", (plan_id, ready_run.STOP_REQUESTED)
    ):
        payload = json.loads(row["payload_json"])
        if payload.get("run_id") == run_id:
            code = "USER_STOP_NOW" if payload.get("now") else code or "USER_STOP"
    return code


def _close_interrupted(store, keeper, run_id):
    """Earlier runs that never finished (the app closed, a crash): their record is closed now (3.9)."""
    for row in store.db.rows("SELECT aggregate_id,payload_json FROM events WHERE kind=?", (ready_run.STARTED,)):
        other = json.loads(row["payload_json"]).get("run_id")
        if other == run_id or store.db.rows(
            "SELECT 1 FROM events WHERE aggregate_id=? AND kind=? AND json_extract(payload_json,'$.run_id')=?",
            (row["aggregate_id"], ready_run.FINISHED, other),
        ):
            continue
        _write(store, keeper, row["aggregate_id"], ready_run.FINISHED,
               {"run_id": other, "stop": "INTERRUPTED", "counts": {}, "not_started": [], "closed_by": run_id})  # fmt: skip


def _task(db, task_id) -> dict:
    row = db.rows("SELECT state,version FROM tasks WHERE id=?", (task_id,))[0]
    attempt = db.rows("SELECT id FROM phase_attempts WHERE task_id=? ORDER BY rowid DESC LIMIT 1", (task_id,))
    return {"state": row["state"], "version": row["version"], "attempt": attempt[0]["id"] if attempt else ""}


def _command(db, key):
    rows = db.rows("SELECT state,result_json FROM commands WHERE key=?", (key,))
    if rows and rows[0]["state"] == "completed" and rows[0]["result_json"]:
        return json.loads(rows[0]["result_json"])
    return None


def _waited(check, quick, every_most, wait, clock) -> str | None:
    """Call ``check`` until it says "" (go on) or time is up; a stop from ``quick`` wins (D29).
    Returns the stop code, the check's own code when the time ran out, or None."""
    every, most = every_most
    deadline = clock() + most
    while True:
        code = quick()
        if code:
            return code
        found = check()
        if not found:
            return None
        if clock() >= deadline:
            return found
        wait(every)


def _leases(runtime, run_id, task_id) -> list[str]:
    names = [f"task:{task_id}", f"command:{run_id}:{task_id}:run", f"command:{run_id}:{task_id}:verify", f"drift:{task_id}"]
    try:
        repositories = runtime.store.snapshot(task_id)["resolved"].get("repositories") or {}
        names += sorted({f"repository:{item['common_dir']}" for item in repositories.values() if item.get("common_dir")})
    except DomainError:
        pass
    return names


def _leftover(db_path, previous) -> str:
    path = Path(db_path).parent / "data/process_registry.json"
    if not previous or not path.exists():  # no file: unknown, never created here (D15)
        return ""
    try:
        live = [item for item in ProcessRegistry(path, lock_timeout=5).active(previous) if item.get("confirmed")]
    except Exception as exc:  # noqa: BLE001 - unreadable: unknown, the run goes on
        logger.warning("ready-run could not read the process registry (%s)", type(exc).__name__)
        return ""
    return "LEFTOVER_PROCESS" if live else ""


def before_task(runtime, keeper, guard, plan_id, run_id, previous, target, memory, wait, clock,
                lease_wait=LEASE_WAIT, spent=None) -> tuple[str, str, dict]:
    """(stop code, "busy" or "", notes) before ``target`` (plan 3.7 ①-⑨); ⑨ waits ``lease_wait``
    and adds the seconds it took to ``spent`` when given."""
    db = runtime.store.db

    def quick():
        if not keeper.alive():
            return "LEASE_LOST"
        return _stop_request(db, plan_id, run_id)

    code = quick()
    if code:
        return code, "", {}
    if clock() - float(guard.spend.get("started_at") or clock()) >= RUN_SECONDS:
        return "RUN_TIME_LIMIT", "", {}
    stopped = guard.check(target["task_id"])
    if stopped:
        return stopped[1]["tripped"], "", {}
    notes: dict = {}

    def low():
        found = memory()
        notes["memory"] = found.get("state")
        return "MEMORY_LOW" if found.get("state") == "low" else ""

    code = _waited(low, quick, MEMORY_WAIT, wait, clock)
    if code:
        return code, "", notes
    code = _waited(lambda: _leftover(db.path, previous), quick, PROCESS_WAIT, wait, clock)
    if code:
        return code, "", notes
    names = _leases(runtime, run_id, target["task_id"])

    def held():
        now = runtime.store.clock()
        return "BUSY" if any((row := ready_run_view.lease_row(db, name)) and row["expires_at"] > now for name in names) else ""

    began = clock()
    code = _waited(held, quick, lease_wait, wait, clock)
    if spent is not None:
        spent.append(clock() - began)
    if code == "BUSY":
        return "", "busy", notes
    return code or "", "", notes


def still_eligible(runtime, run_id, target, started) -> dict:
    """What to do with ``target`` right before it runs (plan 3.10, D27, D40, D45)."""
    store, db, task_id = runtime.store, runtime.store.db, target["task_id"]
    task = _task(db, task_id)
    state, mine = task["state"], task_id in started
    try:
        same = store.snapshot(task_id)["digest"] == target.get("snapshot_digest")
    except DomainError:
        same = False
    if state == TaskStatus.READY:
        if task["version"] != target.get("version"):
            return {"kind": "skip", "code": "STATE_CHANGED"}
        if not same or not store.approved(task_id):
            return {"kind": "skip", "code": "APPROVAL_INVALID"}
        if not store.dependencies_complete(task_id):
            return {"kind": "skip", "code": "DEPENDENCIES"}
        return {"kind": "run"}
    if state == TaskStatus.RUNNING:
        return {"kind": "run"} if mine and same and store.approved(task_id) else {"kind": "skip", "code": "STATE_CHANGED"}
    if state == TaskStatus.VERIFYING:
        return {"kind": "verify", "run_result": _command(db, f"{run_id}:{task_id}:run")} if mine and same else {"kind": "skip", "code": "STATE_CHANGED"}
    if state in ready_run.FINISHED_STATES:
        verified = _command(db, f"{run_id}:{task_id}:verify") if mine else None
        if verified is None:
            return {"kind": "skip", "code": "ALREADY_DONE"}
        gate = drift_check.status(db, task_id)["gate"]
        if gate.get("state") in {"missing", "stale"}:
            return {"kind": "drift", "verify_result": verified}
        return {"kind": "outcome", "verify_result": dict(verified, drift=gate), "unrecorded": not drift_usage_settled(db, task_id),
                "running": gate.get("state") == "running"}  # fmt: skip
    if state == TaskStatus.BLOCKED and mine:
        rows = db.rows(
            "SELECT payload_json FROM events WHERE aggregate_id=? AND kind='ExecutionBlocked' ORDER BY version DESC LIMIT 1", (task_id,)
        )
        reason = json.loads(rows[0]["payload_json"]).get("reason") if rows else ""
        return {"kind": "outcome", "run_result": {"state": "blocked", "reason": reason}}
    return {"kind": "skip", "code": "STATE_CHANGED"}


def one_task(runtime, keeper, target, run_id, verdict, runner, tools) -> tuple[str, str, str | None]:
    """Run (or verify, or drift-check) one target and classify it (plan 3.5, 3.6)."""
    store, task_id = runtime.store, target["task_id"]
    if verdict["kind"] == "outcome":
        return ready_run.classify(verdict.get("run_result"), verdict.get("verify_result"))
    before = _task(store.db, task_id)
    run_result, verify_result = verdict.get("run_result"), None
    try:
        if verdict["kind"] == "run":
            keeper.require()
            run_result = runtime.execute(task_id, f"{run_id}:{task_id}:run", runner=runner, tools=tools)
        wants = verdict["kind"] == "verify" or (run_result or {}).get("state") == TaskStatus.VERIFYING
        if wants and _task(store.db, task_id)["state"] == TaskStatus.VERIFYING:
            keeper.require()
            verify_result = runtime.execute(task_id, f"{run_id}:{task_id}:verify", verify=True)
        if verdict["kind"] == "drift":
            keeper.require()
            guard = {} if store.run_guard is None else {"guard": store.run_guard}
            drift_check.after_verification(runtime.root, store.db, task_id, **guard)
            verify_result = verdict["verify_result"]
        if verify_result is not None:  # D46: blocks as the gate stands now, not as the check returned
            verify_result = dict(verify_result, drift=drift_check.status(store.db, task_id)["gate"])
        return ready_run.classify(run_result, verify_result)
    except LeaseLost:
        raise
    except DomainError as exc:
        if exc.code == ErrorCode.LEASE_CONFLICT:
            return ("busy", "LEASE_CONFLICT", None) if _task(store.db, task_id) == before else ("failed", "LEASE_LOST", None)
        failure_log.log(logger, logging.WARNING, "ready-run task", exc, root=runtime.root)
        return "failed", exc.code.value, None
    except Exception as exc:  # noqa: BLE001 - the rest of the run stops; the cause goes to the log only
        failure_log.log(logger, logging.WARNING, "ready-run task", exc, root=runtime.root)
        return "failed", "EXECUTION_FAILED", None


def _begin(runtime, plan_id, run_id, confirmed, limit, actor, write, clock) -> dict:
    """The run's ReadyRunStarted payload: the one already written (same request again, D27) or a
    new one after the confirmation was checked again with the lease held (plan 3.4)."""
    events = ready_run_view.plan_events(runtime.store.db, plan_id)
    mine = [event for event in events if event["payload"].get("run_id") == run_id]
    started = next((event["payload"] for event in mine if event["kind"] == ready_run.STARTED), None)
    if started is not None:
        if any(event["kind"] == ready_run.FINISHED for event in mine):
            raise DomainError(ErrorCode.POLICY_VIOLATION, FINISHED_AGAIN)
        if confirmed != started.get("digest"):  # the resume command carries the digest it started with
            raise DomainError(ErrorCode.STALE_VERSION, STALE)
        if (started.get("spend") or {}).get("day") != date.fromtimestamp(clock()).isoformat():
            raise DomainError(ErrorCode.POLICY_VIOLATION, OTHER_DAY)
        begun = {event["payload"].get("task_id") for event in mine if event["kind"] == ready_run.TASK_STARTED}
        found = ready_run_view.check(runtime, [t["task_id"] for t in started.get("targets") or ()], own_run=run_id, mine=begun)
        if found["refusal"]:
            raise DomainError(ErrorCode.POLICY_VIOLATION, found["refusal"]["message"])
        if found["cost_fingerprint"] != started.get("cost_fingerprint"):
            raise DomainError(ErrorCode.STALE_VERSION, STALE)
        return started
    shown = ready_run_view.preview(runtime, plan_id, limit, own_run=run_id)
    if shown["digest"] != confirmed:
        raise DomainError(ErrorCode.STALE_VERSION, STALE)
    if shown["refusal"]:
        raise DomainError(ErrorCode.POLICY_VIOLATION, shown["refusal"]["message"])
    payload = {
        "run_id": run_id,
        "actor": actor,
        "digest": confirmed,
        "targets": [
            {key: target[key] for key in ("task_id", "version", "snapshot_digest", "metered")} for target in shown["targets"]
        ],
        "excluded_count": len(shown["excluded"]),
        "spend": start_figures(shown["daily"], limit, clock()),
        "cost_fingerprint": shown["cost_fingerprint"],
        "drift": shown["drift"],
    }
    write(ready_run.STARTED, payload)
    return payload


def run(runtime, plan_id, confirmed, limit, *, actor, request_id, runner=None, tools=None, clock=time.time,
        wait=None, memory=memory_room.check, guard_type=RunGuard) -> dict:  # fmt: skip
    """One ready run of ``plan_id`` (plan 3.5). ``confirmed`` is the digest and ``limit`` the run
    limit the person confirmed; the same ``request_id`` carries on a run the CLI started (D27)."""
    store = runtime.store
    # What execute checks before a task, checked before the run writes anything (plan 3.4).
    workspace_trust.require(runtime.root, "차례 실행")
    store.secrets = merged(store.secrets, require_readable(runtime.root))
    runtime.require_flag("execute")
    run_id = request_id or uuid.uuid4().hex
    wait = wait or threading.Event().wait
    keeper = Keeper(runtime.safety, store, run_id, clock=clock, wait=wait)
    keeper.acquire()

    def write(kind, payload):
        return _write(store, keeper, plan_id, kind, payload)

    stop, error = None, None
    try:
        started = _begin(runtime, plan_id, run_id, confirmed, limit, actor, write, clock)
        _close_interrupted(store, keeper, run_id)
        guard = guard_type(store, plan_id, run_id, started, clock=clock, keeper=keeper)
        store.run_guard = guard
        stop = _loop(runtime, keeper, guard, plan_id, run_id, started, runner, tools, memory, wait, clock, write)
    except LeaseLost:
        stop = "LEASE_LOST"
    except DomainError as exc:
        error = exc
    finally:
        store.run_guard = None
        keeper.release()
    if error is not None:
        raise error
    return summary(runtime, plan_id, run_id, stop)


def _judged(runtime, keeper, guard, plan_id, run_id, previous, target, begun, memory, wait, clock) -> tuple[str, str, dict, dict]:
    """(stop, "busy" or "", notes, verdict) for ``target`` after the checks before it. A drift
    check still running (someone started another one right after the wait) is waited for and
    judged again; ⑨ and this wait share one LEASE_WAIT (the memory and process waits keep their
    own), past it the task counts busy (plan 3.10)."""
    spent: list[float] = []
    while True:
        left = (LEASE_WAIT[0], max(0.0, LEASE_WAIT[1] - sum(spent)))
        stop, busy, notes = before_task(runtime, keeper, guard, plan_id, run_id, previous, target, memory, wait, clock,
                                        left, spent)  # fmt: skip
        if stop or busy:
            return stop, busy, notes, {"kind": "skip", "code": ""}
        verdict = still_eligible(runtime, run_id, target, begun)
        if not verdict.get("running"):
            return "", "", notes, verdict
        if sum(spent) >= LEASE_WAIT[1]:
            return "", "busy", notes, {"kind": "skip", "code": ""}
        began = clock()
        wait(LEASE_WAIT[0])
        spent.append(clock() - began)


def _loop(runtime, keeper, guard, plan_id, run_id, started, runner, tools, memory, wait, clock, write) -> str:
    events = [e for e in ready_run_view.plan_events(runtime.store.db, plan_id) if e["payload"].get("run_id") == run_id]
    done = {e["payload"]["task_id"]: e["payload"] for e in events if e["kind"] == ready_run.TASK_FINISHED}
    begun = {e["payload"]["task_id"] for e in events if e["kind"] == ready_run.TASK_STARTED}
    history = [str(payload.get("outcome")) for payload in done.values()]
    previous = next((e["payload"]["task_id"] for e in reversed(events) if e["kind"] == ready_run.TASK_STARTED), "")
    remaining = [target for target in started.get("targets") or () if target["task_id"] not in done]
    stop, not_started = "", []
    for index, target in enumerate(remaining):
        task_id = target["task_id"]
        stored = still_eligible(runtime, run_id, target, begun) if task_id in begun else {"kind": ""}
        # A result this run already has is classified with nothing sent (D45); a drift check still
        # running waits for its lease in before_task (⑨) and is judged again (plan 3.10).
        if stored["kind"] == "outcome" and not stored.get("running"):
            stop, busy, notes, verdict = "", "", {}, stored
        else:
            stop, busy, notes, verdict = _judged(runtime, keeper, guard, plan_id, run_id, previous, target, begun, memory, wait, clock)
            if stop:
                not_started = [item["task_id"] for item in remaining[index:]]
                break
        if busy or verdict["kind"] == "skip":
            write(ready_run.TASK_FINISHED, {"run_id": run_id, "task_id": task_id, "outcome": "busy" if busy else "skipped",
                                            "code": "LEASE_CONFLICT" if busy else verdict["code"], **notes})  # fmt: skip
            history.append("busy" if busy else "skipped")
            continue
        stop = "LEASE_LOST" if not keeper.alive() else _stop_request(runtime.store.db, plan_id, run_id)
        if stop:
            not_started = [item["task_id"] for item in remaining[index:]]
            break
        if verdict["kind"] != "outcome":
            write(ready_run.TASK_STARTED, {"run_id": run_id, "task_id": task_id})
            begun.add(task_id)
        outcome, code, drift = one_task(runtime, keeper, target, run_id, verdict, runner, tools)
        if not keeper.alive():
            return "LEASE_LOST"
        if guard.tripped:  # D46: the guard's stop first, whatever the drift check did
            code = guard.tripped
        elif verdict.get("unrecorded"):
            code = "USAGE_UNRECORDED"
        write(ready_run.TASK_FINISHED, {"run_id": run_id, "task_id": task_id, "outcome": outcome, "code": code,
                                        **({"drift": drift} if drift else {}), **notes})  # fmt: skip
        history.append(outcome)
        previous = task_id
        after = guard.check(task_id)  # ⑯: what this task spent may already stop the run
        stop = ready_run.after(history, code) or (after[1]["tripped"] if after else "")
        if stop:
            not_started = [item["task_id"] for item in remaining[index + 1 :]]
            break
    if stop == "LEASE_LOST":
        return stop
    write(ready_run.FINISHED, {"run_id": run_id, "stop": stop or "DONE", "counts": _counts(history), "not_started": not_started})
    return stop or "DONE"


def _counts(history) -> dict:
    counts: dict = {}
    for outcome in history:
        counts[outcome] = counts.get(outcome, 0) + 1
    return counts


def summary(runtime, plan_id, run_id, stop) -> dict:
    """The run as the CLI returns it (plan 3.11): a failing stop exits with 1 (``passed`` False)."""
    db = runtime.store.db
    events = ready_run_view.plan_events(db, plan_id)
    status = ready_run.status(events, ready_run_view.lease_row(db, ready_run.LEASE), runtime.store.clock(), run_id) or {}
    rows = [dict(row, label=ready_run.label(row["code"] or row["state"])) for row in status.get("rows", ())]
    result = {
        "plan_id": plan_id,
        "run_id": run_id,
        "state": status.get("state", "interrupted"),
        "stop": stop or status.get("stop", ""),
        "stop_label": ready_run.label(stop) if stop else "",
        "rows": rows,
        "counts": _counts(row["state"] for row in rows),
    }
    if stop in FAILING:
        result.update(passed=False, error=stop, reason=failure_log.mask(ready_run.label(stop), root=runtime.root))
    return result
