"""Registered tool grants and abortable operations; no ambient tool permissions."""

import json
from dataclasses import asdict
from urllib.parse import urlparse

from agent_dev.adapters.state.sqlite.store import identifier
from agent_dev.domain.content import redact
from agent_dev.domain.contracts import ToolConnection
from agent_dev.domain.errors import DomainError, ErrorCode

PRIVILEGED = {"design.write", "security.active_scan", "github.write"}


class ToolGateway:
    def __init__(self, repository):
        self.repository = repository

    def register(self, connection: ToolConnection) -> None:
        value = asdict(connection)
        value["capabilities"] = sorted(connection.capabilities)
        with self.repository.db.transaction() as sql:
            sql.execute(
                "INSERT INTO tool_connections VALUES(?,?,?) ON CONFLICT(id) DO UPDATE SET content_json=excluded.content_json",
                (connection.connection_id, connection.project_id, self.repository._json(value)),
            )
            self.repository._event(
                sql,
                connection.project_id,
                "ToolRegistered",
                {"connection_id": connection.connection_id},
            )

    def connection(self, connection_id):
        rows = self.repository.db.rows(
            "SELECT content_json FROM tool_connections WHERE id=?", (connection_id,)
        )
        if not rows:
            raise DomainError(ErrorCode.CAPABILITY_UNAVAILABLE, "등록되지 않은 도구입니다. 연결 설정에서 도구 연결을 등록하세요.")
        value = json.loads(rows[0]["content_json"])
        value["capabilities"] = frozenset(value["capabilities"])
        value["allowlist"] = tuple(value["allowlist"])
        return ToolConnection(**value)

    def grant(self, connection_id, capability, scope, actor, *, task_id, phase_id):
        connection = self.connection(connection_id)
        task = self.repository.task(task_id)
        phases = self.repository.snapshot(task_id)["resolved"].get("phases", [])
        if (
            task.project_id != connection.project_id
            or not self.repository.approved(task_id)
            or phase_id not in {phase["id"] for phase in phases}
        ):
            raise DomainError(
                ErrorCode.APPROVAL_REQUIRED, "도구 승인은 승인된 작업과 단계에서만 쓸 수 있습니다."
            )
        if (
            not actor
            or capability not in PRIVILEGED
            or capability not in connection.capabilities
            or scope not in connection.allowlist
        ):
            raise DomainError(
                ErrorCode.POLICY_VIOLATION,
                "권한이 큰 기능, 승인자, 등록된 범위가 모두 필요합니다.",
            )
        grant_id = identifier()
        with self.repository.db.transaction() as sql:
            sql.execute(
                "INSERT INTO capability_grants VALUES(?,?,?,?,?,?,?,?,?,'approved')",
                (
                    grant_id,
                    connection_id,
                    task.project_id,
                    task_id,
                    phase_id,
                    capability,
                    scope,
                    actor,
                    self.repository.clock() + 300,
                ),
            )
            self.repository._event(
                sql,
                task_id,
                "ToolGrantIssued",
                {
                    "approval_id": grant_id,
                    "capability": capability,
                    "scope": scope,
                    "phase_id": phase_id,
                },
            )
        return grant_id

    def call(
        self,
        connection: ToolConnection,
        capability: str,
        scope: str,
        operation,
        *,
        approval_id: str = "",
        timeout_seconds: int = 30,
        task_id: str = "",
        phase_id: str = "",
    ):
        registered = self.connection(connection.connection_id)
        if registered != connection:
            raise DomainError(ErrorCode.STALE_VERSION, "도구 연결이 바뀌었습니다. 다시 승인하세요.")
        if (
            not connection.enabled
            or not connection.healthy
            or capability not in connection.capabilities
        ):
            raise DomainError(
                ErrorCode.CAPABILITY_UNAVAILABLE, "도구 기능이 꺼져 있거나 상태가 좋지 않습니다. 연결 상태를 확인하세요."
            )
        if not connection.authenticated:
            raise DomainError(ErrorCode.AUTH_REQUIRED, "도구 인증이 필요합니다. 연결 설정에서 인증하세요.")
        if scope not in connection.allowlist or not 1 <= timeout_seconds <= 1800:
            raise DomainError(ErrorCode.POLICY_VIOLATION, "허용되지 않은 도구 범위나 시간 제한입니다. 연결의 허용 목록에 있는 범위와 1~1800초 시간 제한을 쓰세요.")
        if capability.startswith(("browser.", "security.active")) and urlparse(
            scope
        ).scheme not in {"http", "https"}:
            raise DomainError(ErrorCode.POLICY_VIOLATION, "시험 URL이 올바르지 않습니다. http·https 주소를 쓰세요.")
        if not hasattr(operation, "execute"):
            raise DomainError(
                ErrorCode.INVALID_INPUT, "도구 작업에는 시간 제한과 취소가 있어야 합니다."
            )
        if capability in PRIVILEGED:
            with self.repository.db.transaction() as sql:
                row = sql.execute(
                    "SELECT * FROM capability_grants WHERE id=? AND state='approved'",
                    (approval_id,),
                ).fetchone()
                if row is None:
                    raise DomainError(
                        ErrorCode.APPROVAL_REQUIRED, "권한이 큰 도구는 한 번 쓸 때마다 승인이 필요합니다."
                    )
                if (
                    row["capability"] != capability
                    or row["connection_id"] != connection.connection_id
                    or row["scope"] != scope
                    or row["task_id"] != task_id
                    or row["phase_id"] != phase_id
                    or row["expires_at"] <= self.repository.clock()
                    or not self.repository._approved(sql, task_id)
                ):
                    raise DomainError(
                        ErrorCode.POLICY_VIOLATION,
                        "도구 승인의 작업·단계·범위가 다릅니다. 승인이 만료되었을 수 있으니 다시 승인하세요.",
                    )
                sql.execute(
                    "UPDATE capability_grants SET state='consumed' WHERE id=?", (approval_id,)
                )
        outcome = "failed"
        try:
            value = operation.execute(timeout_seconds)
            outcome = "passed"
            return redact(value, self.repository.secrets)
        finally:
            self.repository.event(
                connection.project_id,
                "ToolCall",
                {
                    "connection_id": connection.connection_id,
                    "capability": capability,
                    "scope": scope,
                    "outcome": outcome,
                },
            )
