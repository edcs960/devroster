"""Preview service registrations as stored in the project profile: validation only.

Project setup validates them on save and the preview host on use; this module sits below both.
"""

from __future__ import annotations

import re
from pathlib import PurePosixPath
from typing import NoReturn

from agent_dev.core import ui_ports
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
BOUND_PORT = (
    "미리보기 서비스 '{service}'의 {what} 포트 {port}은(는) 이 작업의 검증 명령·훅이 접속하도록 허용한 로컬 포트라 "
    "이 작업에서 서버로 열 수 없습니다. 미리보기 포트를 바꾸거나 그 포트를 허용 목록에서 빼고 작업을 새로 승인하세요."
)
SCREEN_PORT = (
    "'{service}' 서비스의 {what} 포트 {port}은(는) DevRoster 화면이 쓰는 포트라 미리보기에 쓸 수 없습니다"
    f"({ui_ports.RANGE} 제외). 서비스를 다른 포트로 옮겨주세요."
)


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


def registered_services(value, repositories, secrets=(), kept=()) -> list[dict]:
    """Preview services as saved in the profile: validated, and none on a DevRoster screen port. A row
    kept exactly as it was saved before is not refused again, so an unrelated save (another setting,
    an AI tool switch) goes on; it is still refused wherever it would connect."""
    services = normalize_services(value, repositories, secrets)
    for service in services:
        if service not in list(kept or ()):
            refuse_screen_ports(service)
    return services


def _ports(service) -> tuple:
    origins = (("허용 origin", int(o.rsplit(":", 1)[1])) for o in service.get("allowed_origins", ()))
    return (("서비스", service.get("port")), *origins)


def refuse_bound_ports(service, bound) -> None:
    """A service, or one of its extra origins, on a port this task approved for reaching is stopped before it
    starts (T-199 S1): the isolation refuses serving it (D15), so it would only fail later, less clearly."""
    for what, port in _ports(service):
        if port in bound:
            fail(BOUND_PORT.format(service=service.get("id"), what=what, port=port))


def refuse_screen_ports(service, agent_port=None) -> None:
    """A service, or one of its extra origins, on a DevRoster screen port (this screen's included) is refused
    on save and wherever a connection starts (T-182 D11). Snapshots approved before are still read: their
    captures, design data and stop go on (normalize_services does not refuse them)."""
    for what, port in _ports(service):
        if port == agent_port or ui_ports.allowed(port):
            fail(SCREEN_PORT.format(service=service.get("id"), what=what, port=port))
