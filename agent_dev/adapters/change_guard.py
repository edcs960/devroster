"""Whether a task may still run after an approved requirement change, and the secret checks it uses.

The workflow store asks before every transition; requirement_changes, which imports the store,
shares these functions. Kept below both so neither imports the other.
"""

import contextlib
import json
from typing import Any, NoReturn
from urllib.parse import urlencode

from agent_dev.domain.content import canonical, redact
from agent_dev.domain.errors import DomainError, ErrorCode


def fail(message, code=ErrorCode.INVALID_INPUT) -> NoReturn:
    raise DomainError(code, message)


def secret_values(db):
    from agent_dev.adapters.secrets import registered_secrets

    return tuple(registered_secrets(db.path.parent))


def safe_value(value: Any, secrets: tuple[str, ...], field: str = "") -> Any:
    """Redact descriptive content; reject secrets in operational identities and paths."""
    text_fields = {
        "title", "name", "brief", "description", "source_quote", "acceptance",
        "reason", "actor", "exclusion_reason", "unchanged_followup_reason",
        # Wording change records (T-22 2/2): find→replace pairs and changed field text.
        "old", "new", "before", "after",
        "spec_source", "notes", "note", "comment", "summary", "explanation", "error",
    }
    if isinstance(value, dict):
        if any(redact(str(k), secrets) != str(k) for k in value):
            fail("등록된 비밀 값이 데이터 필드 이름에 포함되어 있습니다.")
        return {k: safe_value(v, secrets, k) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [safe_value(v, secrets, field) for v in value]
    if isinstance(value, str):
        if field in {"proposal_json", "definition_json", "content_json", "payload_json"}:
            return canonical(safe_value(json.loads(value), secrets))
        safe = redact(value, secrets)
        if safe != value and field not in text_fields:
            fail("등록된 비밀 값이 식별자·경로·실행 설정에 포함되어 있습니다. 해당 값을 제거해주세요.")
        return safe
    return value


def guard_in_transaction(conn, task_id, *, enforce=False):
    rows = [
        dict(r)
        for r in conn.execute(
            "SELECT i.*,c.target_import_id,h.design_id,h.plan_id FROM requirement_change_impacts i JOIN requirement_changes c ON c.id=i.change_id LEFT JOIN handoff_imports h ON h.id=c.target_import_id WHERE i.task_id=? AND c.state='applied' AND i.disposition IN ('changed','removed','unknown')",
            (task_id,),
        )
    ]
    actions = [
        {
            "href": "/changes?" + urlencode({"change_id": r["change_id"]}),
            "label": "새 설계·계획 및 후속 작업 확인",
            "followup_task_id": r["followup_task_id"],
            "design_id": r["design_id"],
            "plan_id": r["plan_id"],
        }
        for r in rows
    ]
    result = {
        "blocked": bool(rows),
        "task_id": task_id,
        "change_impacts": rows,
        "next_actions": actions,
    }
    if rows and enforce:
        fail(
            "적용된 요구사항 변경의 이전 작업입니다. 새 설계·계획을 승인하고 후속 작업에서 검증해주세요. "
            + canonical(actions),
            ErrorCode.APPROVAL_REQUIRED,
        )
    return result


def execution_guard(canonical_db, task_id, *, enforce=False):
    safe_value({"task_id": task_id}, secret_values(canonical_db))
    with contextlib.closing(canonical_db.connect()) as conn:
        conn.execute("BEGIN")
        return guard_in_transaction(conn, task_id, enforce=enforce)
