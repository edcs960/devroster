"""The arguments a shared connection's read tool is called with: the caller's, kept inside the
scope registered for the connection and its fixed arguments (moved from integrations, T-125)."""

from typing import NoReturn
from urllib.parse import unquote

from agent_dev.domain.content import canonical
from agent_dev.domain.errors import DomainError, ErrorCode

RESOURCE_KEYS = {
    "parent",
    "file_key",
    "fileKey",
    "fileId",
    "project_id",
    "projectId",
    "project_ref",
    "project_path",
    "relative_path",
    "path",
    "repo",
    "repository",
    "owner",
    "url",
    "name",
    "cloudId",
    "organization_slug",
}


def invalid(message, code=ErrorCode.INVALID_INPUT) -> NoReturn:
    raise DomainError(code, message)


def bound_arguments(row, arguments, scope):
    if not isinstance(arguments, dict) or len(canonical(arguments)) > 20_000:
        invalid("도구 입력은 제한된 JSON 객체가 필요합니다.")
    if scope not in row["scopes"]:
        invalid("이 연결에 등록된 자료 범위를 선택해주세요.", ErrorCode.POLICY_VIOLATION)
    fixed = dict(row["bound_arguments"])
    for key, value in arguments.items():
        if key in RESOURCE_KEYS and isinstance(value, str):
            decoded = unquote(value)
            if "\\" in decoded or any(part in {".", ".."} for part in decoded.split("/")):
                invalid("자료 범위에 경로 이동을 사용할 수 없습니다.", ErrorCode.POLICY_VIOLATION)
        if key in fixed and value != fixed[key]:
            invalid("등록된 도구 자료 범위를 변경할 수 없습니다.", ErrorCode.POLICY_VIOLATION)
        if (
            key in RESOURCE_KEYS
            and key not in fixed
            and (
                not isinstance(value, str)
                or not (
                    value == scope
                    or value.startswith(scope.rstrip("/") + "/")
                    or key in {"name", "parent"}
                    and (value == "projects/" + scope.rstrip("/")
                         or value.startswith("projects/" + scope.rstrip("/") + "/"))
                )
            )
        ):
            invalid(
                "도구 입력 자료가 등록 범위를 벗어납니다. 고정 입력값을 등록해주세요.",
                ErrorCode.POLICY_VIOLATION,
            )
    fixed.update(arguments)
    if (
        row["provider"] == "github"
        and "method" in fixed
        and fixed["method"]
        not in {
            "get",
            "get_diff",
            "get_files",
            "get_comments",
            "get_reviews",
            "get_status",
            "get_review_comments",
        }
    ):
        invalid("GitHub 읽기 메서드만 사용할 수 있습니다.", ErrorCode.POLICY_VIOLATION)
    if row["provider"] == "dbhub" and any(k.lower() in {"sql", "query"} for k in fixed):
        invalid(
            "DBHub는 metadata 조회를 사용하세요. SQL 실행에는 별도 read-only 검증 경로가 필요합니다.",
            ErrorCode.POLICY_VIOLATION,
        )
    return fixed
