"""A person's note applied to a stopped task in one transaction (T-176).

The stop is checked again inside the transaction (the same binding rule as the stop report),
the note is recorded, the repeat state is kept as "already given another try", and one reentry
is made: the task stays blocked with its note prepared, and whichever resume runs next hands
the note to the reentry's first step. Anything refused leaves events, versions, the generation
and findings as they were. The note itself stays in the events table: the outbox that may go
to a messenger carries only its length and digest.
"""

import json
import uuid
from collections.abc import Callable
from typing import Any, Protocol

from agent_dev.adapters.state.sqlite import reentry
from agent_dev.adapters.state.sqlite.database import Database
from agent_dev.domain import resume_note
from agent_dev.domain.blocked_report import bound_stop
from agent_dev.domain.content import digest
from agent_dev.domain.errors import DomainError, ErrorCode
from agent_dev.domain.execution_limits import limits

KIND = "ResumeNoteApplied"
_MOVED = "막힘 상태가 바뀌었습니다. 차단 원인을 다시 보세요(백업 복원 포함)."


class RepositoryCore(Protocol):
    db: Database
    secrets: tuple[str, ...]
    clock: Callable[[], float]

    def _event(self, connection: Any, aggregate_id: Any, kind: Any, payload: Any) -> str: ...

    @staticmethod
    def _task_lease(task_id: str, lease: dict[str, Any]) -> None: ...

    def assert_lease(self, connection: Any, lease: dict[str, Any]) -> None: ...

    def assert_change_allowed(self, task_id: Any, connection: Any = None) -> Any: ...

    def _approved(self, connection: Any, task_id: str) -> bool: ...


def outbound(kind: str, payload: dict[str, Any]) -> dict[str, Any]:
    """What the notification outbox keeps of an event: a note only as its size and target."""
    if kind != KIND:
        return payload
    return {key: payload.get(key) for key in ("chars", "digest", "target", "generation")}


def snapshot_in(connection: Any, task_id: str) -> dict[str, Any]:
    """The task's approved run conditions, read in the caller's transaction and checked."""
    row = connection.execute(
        "SELECT s.* FROM input_snapshots s JOIN tasks t ON t.snapshot_id=s.id WHERE t.id=?", (task_id,)
    ).fetchone()
    if row is None:
        raise DomainError(ErrorCode.APPROVAL_REQUIRED, "승인된 실행 조건(스냅샷)이 필요합니다. 작업을 다시 승인하세요.")
    resolved = json.loads(row["resolved_json"])
    if digest(resolved) != row["digest"]:
        raise DomainError(ErrorCode.POLICY_VIOLATION, "실행 조건(스냅샷) 해시가 승인한 값과 다릅니다.")
    return resolved


def prompted(connection: Any, task_id: str, phase_id: str, generation: int) -> bool:
    """Whether ``phase_id`` wrote its prompt in ``generation``: its context, note included, was built."""
    return connection.execute(
        "SELECT 1 FROM artifacts a JOIN phase_attempts p ON p.id=a.attempt_id WHERE a.task_id=? "
        "AND a.kind='phase_prompt' AND p.phase_id=? AND p.generation=? LIMIT 1",
        (task_id, phase_id, generation),
    ).fetchone() is not None


def stopped_after(connection: Any, task_id: str, version: int, *, finding: bool = False) -> bool:
    """A stop recorded after ``version`` that really blocked the task (a run that lost its lease
    records its stop but cannot move the task). ``finding``: only a finding's stop, which is bound
    once its own blocked transition succeeded (``ExecutionBlockLinked``); otherwise any stop whose
    next state change moved the task to blocked or waiting (a daily cap, a skill check)."""
    if finding:
        query = (
            "SELECT EXISTS(SELECT 1 FROM events b JOIN events l ON l.aggregate_id=b.aggregate_id "
            "AND l.kind='ExecutionBlockLinked' AND json_extract(l.payload_json,'$.event_id')=b.id "
            "WHERE b.aggregate_id=? AND b.kind='ExecutionBlocked' AND b.version>? "
            "AND json_extract(b.payload_json,'$.fingerprint') IS NOT NULL)"
        )
    else:
        query = (
            "SELECT EXISTS(SELECT 1 FROM events b WHERE b.aggregate_id=? AND b.kind='ExecutionBlocked' AND b.version>? "
            "AND (SELECT json_extract(s.payload_json,'$.to') FROM events s WHERE s.aggregate_id=b.aggregate_id "
            "AND s.kind='TaskStateChanged' AND s.version>b.version ORDER BY s.version LIMIT 1) "
            "IN ('blocked','waiting_for_capacity'))"
        )
    return connection.execute(query, (task_id, version)).fetchone()[0] == 1


def passed_by(connection: Any, task_id: str, phase_id: str, generation: int) -> bool:
    """The run of ``generation`` went past ``phase_id`` (a condition skipped it, or it is done)."""
    return connection.execute(
        "SELECT 1 FROM workflow_node_runs WHERE task_id=? AND node_id=? AND generation=? "
        "AND state IN ('skipped','passed') LIMIT 1",
        (task_id, phase_id, generation),
    ).fetchone() is not None


def _result(note_id: str, payload: dict[str, Any]) -> dict[str, Any]:
    keys = ("target", "phases", "generation", "beyond_limit")
    return {"note_id": note_id, **{key: payload.get(key) for key in keys}}


class ResumeNoteStore:
    def apply_resume_note(
        self: RepositoryCore, task_id: str, lease: dict[str, Any], note: str, *, actor: str,
        request_id: str, block_version: int | None, task_version: int | None,
    ) -> dict[str, Any]:  # fmt: skip
        """Apply ``note`` (already masked) to the stop that blocks ``task_id`` now.

        ``block_version`` and ``task_version`` are what the person saw (None: the stop of now,
        from the command line only). The same ``request_id`` gives the same result while its
        note is still prepared in this generation (``replayed`` then marks the result)."""
        text = resume_note.clean(note)
        self._task_lease(task_id, lease)
        with self.db.transaction() as sql:
            self.assert_change_allowed(task_id, sql)
            self.assert_lease(sql, lease)
            task = sql.execute("SELECT * FROM tasks WHERE id=?", (task_id,)).fetchone()
            if task is None:
                raise DomainError(ErrorCode.INVALID_INPUT, "알 수 없는 작업 ID입니다. 작업 목록에서 ID를 확인하세요.")
            earlier = sql.execute(
                "SELECT id,version,payload_json FROM events WHERE aggregate_id=? AND kind=? "
                "AND json_extract(payload_json,'$.request_id')=? ORDER BY version DESC LIMIT 1",
                (task_id, KIND, request_id),
            ).fetchone()
            if earlier is not None:
                kept = json.loads(earlier["payload_json"])
                if task["state"] in ("cancelled", "completed"):
                    raise DomainError(ErrorCode.STALE_VERSION, _MOVED)
                spent = "이미 쓴 메모 요청입니다. 새 메모는 새 요청으로 내세요."
                # A finding's stop since the note ends its try, delivered or not (a new note answers it).
                if kept.get("generation") != task["generation"] or stopped_after(sql, task_id, earlier["version"], finding=True):
                    raise DomainError(ErrorCode.STALE_VERSION, spent)
                target = str(kept.get("target", ""))
                if prompted(sql, task_id, target, task["generation"]):  # cut off or stopped for another cause
                    raise DomainError(
                        ErrorCode.STALE_VERSION,
                        "이 메모는 이미 AI에 전달되었습니다. 이어서 실행하려면 메모 없이 다시 이어서 실행하세요.",
                    )
                if passed_by(sql, task_id, target, task["generation"]):
                    raise DomainError(
                        ErrorCode.STALE_VERSION,
                        "메모를 받을 단계를 이번 실행이 건너뛰어 메모는 전달되지 않았습니다. 이어서 실행은 메모 없이 진행됩니다.",
                    )
                if task["state"] in ("running", "waiting_for_capacity"):
                    raise DomainError(
                        ErrorCode.STALE_VERSION,
                        "메모는 아직 AI에 전달되지 않고 준비된 채 남아 있어 다시 낼 필요가 없습니다. "
                        "진행 중인 실행이나 다음 이어서 실행이 메모와 함께 진행합니다.",
                    )
                if task["state"] != "blocked":  # not delivered, yet the stop it answered is gone
                    raise DomainError(ErrorCode.STALE_VERSION, _MOVED)
                if kept.get("digest") != digest(text):
                    raise DomainError(
                        ErrorCode.POLICY_VIOLATION,
                        "같은 요청 ID에 다른 메모입니다. 그 사이 비밀값 목록이 바뀌었으면 새 요청으로 내세요.",
                    )
                return dict(_result(earlier["id"], kept), replayed=True)
            if task["state"] != "blocked":
                raise DomainError(ErrorCode.STALE_VERSION, _MOVED)
            if not self._approved(sql, task_id):
                raise DomainError(ErrorCode.APPROVAL_REQUIRED, "현재 작업 승인이 필요합니다. 설계 문서와 계획을 먼저 승인하세요.")
            events = [
                {"id": row["id"], "version": row["version"], "kind": row["kind"], "payload": json.loads(row["payload_json"])}
                for row in sql.execute(
                    "SELECT id,version,kind,payload_json FROM events WHERE aggregate_id=? "
                    "AND kind IN ('ExecutionBlocked','ExecutionBlockLinked') ORDER BY version",
                    (task_id,),
                )
            ]  # fmt: skip
            stop = bound_stop(dict(task), events)
            if stop is None:
                raise DomainError(
                    ErrorCode.STALE_VERSION,
                    "메모를 붙일 막힘이 없습니다. 이미 준비된 메모가 있으면 메모 없이 이어서 실행하세요.",
                )
            if block_version is not None and stop["version"] != block_version:
                raise DomainError(ErrorCode.STALE_VERSION, _MOVED)
            if task_version is not None and task["version"] != task_version:
                raise DomainError(ErrorCode.STALE_VERSION, _MOVED)
            cause = stop["payload"]
            resolved = snapshot_in(sql, task_id)
            refused = resume_note.refusal(cause, resolved)
            if refused:
                raise DomainError(ErrorCode.POLICY_VIOLATION, refused)
            fingerprint, target = str(cause["fingerprint"]), str(cause["target"])
            # The repeat state is kept as already given another try: the same failure stops at once.
            state = resume_note.repeat_state(cause)
            row = sql.execute(
                "SELECT * FROM findings WHERE task_id=? AND fingerprint=? AND state='open'", (task_id, fingerprint)
            ).fetchone()
            if row is not None:
                sql.execute("UPDATE findings SET evidence=COALESCE(?, evidence) WHERE id=?", (state, row["id"]))
            else:  # no reentry budget at all (max_reentries 0): the finding starts here
                sql.execute(
                    "INSERT INTO findings VALUES(?,?,?,'high',?,'open',?,0)",
                    (uuid.uuid4().hex, task_id, fingerprint, target, state or ""),
                )
            retries = int(row["retries"]) if row is not None else 0
            steps = resume_note.phases(resolved["workflow_graph"], target)
            generation = reentry.advance(self, sql, task_id, steps, lease)
            payload = {
                "note": text, "chars": len(text), "digest": digest(text), "actor": actor, "request_id": request_id,
                "block_event_id": stop["id"], "block_version": stop["version"], "task_version": task["version"],
                "fingerprint": fingerprint, "target": target, "phases": steps, "generation": generation,
                "retries": retries, "max_reentries": limits(resolved.get("execution_limits"))["max_reentries"],
                "repeat_state_saved": state is not None, "findings_created": row is None,
            }  # fmt: skip
            payload["beyond_limit"] = retries >= payload["max_reentries"]
            note_id = self._event(sql, task_id, KIND, payload)
            self._event(sql, task_id, "FindingReentry",
                        {"fingerprint": fingerprint, "generation": generation, "phases": steps, "human_note": note_id})  # fmt: skip
            return _result(note_id, payload)
