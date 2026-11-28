"""Preview service registrations as stored in the project profile: validation only.

Project setup validates them on save and the preview host on use; this module sits below both.
"""

from __future__ import annotations

import re
from pathlib import PurePosixPath
from typing import NoReturn

from agent_dev.domain.errors import DomainError, ErrorCode

SERVICE_KEYS = {
    "id",
    "module",
    "argv",
    "cwd",
    "env_refs",
    "host",
    "port",
    "readiness_path",
    "startup_timeout",
    "allowed_origins",
}
LOOPBACK = {"127.0.0.1", "localhost"}


def fail(message, code=ErrorCode.INVALID_INPUT) -> NoReturn:
    raise DomainError(code, message)


def _origin_ok(value) -> bool:
    match = re.fullmatch(r"http://(127\.0\.0\.1|localhost):(\d{2,5})", value or "")
    return bool(match) and 1024 <= int(match.group(2)) <= 65535


def normalize_services(value, repositories, secrets=()) -> list[dict]:
    """Validated preview service registrations (profile data, never request input)."""
    from agent_dev.adapters.environment import validate_key

    if value is None:
        return []
    if not isinstance(value, list) or len(value) > 10:
        fail("미리보기 서비스는 10개까지 등록할 수 있습니다.")
    result, seen = [], set()
    for row in value:
        if not isinstance(row, dict) or set(row) - SERVICE_KEYS:
            fail("미리보기 서비스 항목을 확인해주세요.")
        service_id = row.get("id")
        if not isinstance(service_id, str) or not re.fullmatch(r"[a-z][a-z0-9_-]{0,39}", service_id) or service_id in seen:
            fail("미리보기 서비스 ID는 영문 소문자로 시작하는 고유 이름이어야 합니다.")
        seen.add(service_id)
        if row.get("module") not in repositories:
            fail(f"'{service_id}' 서비스의 모듈이 등록되지 않았습니다.")
        argv = row.get("argv", [])
        if not isinstance(argv, list) or len(argv) > 30 or any(not isinstance(a, str) or not a or len(a) > 500 for a in argv):
            fail(f"'{service_id}' 실행 명령은 실행파일과 인수 배열로 입력해주세요.")
        if any(secret and secret in arg for secret in secrets for arg in argv):
            fail(f"'{service_id}' 실행 명령에 비밀 값을 넣지 말고 환경변수 참조를 사용해주세요.")
        cwd = row.get("cwd", ".")
        if not isinstance(cwd, str) or PurePosixPath(cwd).is_absolute() or ".." in PurePosixPath(cwd).parts or "\\" in cwd:
            fail(f"'{service_id}' 실행 폴더는 모듈 안의 상대 경로여야 합니다.")
        env_refs = row.get("env_refs", [])
        if not isinstance(env_refs, list) or len(env_refs) > 30:
            fail(f"'{service_id}' 환경변수 참조를 확인해주세요.")
        for key in env_refs:
            validate_key(key)
        host = row.get("host", "127.0.0.1")
        port = row.get("port")
        if host not in LOOPBACK or type(port) is not int or not 1024 <= port <= 65535:
            fail(f"'{service_id}'은 이 컴퓨터의 주소(127.0.0.1)와 1024–65535 포트만 사용할 수 있습니다.")
        readiness = row.get("readiness_path", "/")
        if not isinstance(readiness, str) or not readiness.startswith("/") or readiness.startswith("//") or len(readiness) > 300:
            fail(f"'{service_id}' 준비 확인 경로는 /로 시작해야 합니다.")
        timeout = row.get("startup_timeout", 30)
        if type(timeout) is not int or not 1 <= timeout <= 180:
            fail(f"'{service_id}' 시작 대기 시간은 1–180초입니다.")
        origins = row.get("allowed_origins", [])
        if not isinstance(origins, list) or len(origins) > 10 or not all(_origin_ok(o) for o in origins):
            fail(f"'{service_id}' 허용 origin은 http://127.0.0.1:포트 형식만 가능합니다.")
        result.append(
            {
                "id": service_id,
                "module": row["module"],
                "argv": list(argv),
                "cwd": cwd,
                "env_refs": list(env_refs),
                "host": host,
                "port": port,
                "readiness_path": readiness,
                "startup_timeout": timeout,
                "allowed_origins": list(origins),
            }
        )
    return result
