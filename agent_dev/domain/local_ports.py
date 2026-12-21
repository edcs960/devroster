"""Reading ``netstat -an -p tcp|udp`` for the ports already in use on this computer (T-183).

A command without the network may still reach ``localhost`` on macOS (its own test servers, a
Gradle daemon it starts). What was listening before it started (a database, a local proxy, a
development server, another task's server) is refused by port: the profile cannot tell a port a
command opened from one opened outside, so the snapshot is taken just before it starts.
"""

from __future__ import annotations

from collections.abc import Collection, Iterable
from typing import TypeGuard, cast

from agent_dev.domain.errors import DomainError, ErrorCode

MOST = 256  # more ports than this: every local address is refused (a long rule list crashed sandbox-exec)
HEADER = "Local Address"


def parse(text: str, proto: str) -> tuple[bool, frozenset[int]]:
    """(header seen, ports): TCP rows in ``LISTEN``, every UDP row whose local port is a number
    (a bound socket, connected or not). Any other row is skipped: unbound ``*.*`` sockets, closed
    TCP rows, cut IPv6 addresses keep their port after the last dot."""
    header = False
    ports: set[int] = set()
    for line in text.splitlines():
        if HEADER in line:
            header = True
            continue
        parts = line.split()
        if len(parts) < 5 or not parts[0].startswith(proto):
            continue
        if proto == "tcp" and (len(parts) < 6 or parts[5] != "LISTEN"):
            continue
        port = parts[3].rsplit(".", 1)[-1]
        if port.isascii() and port.isdigit() and 0 < int(port) < 65536:
            ports.add(int(port))
    return header, frozenset(ports)


# ---- ports a command without the network is approved to reach (T-199) ----------------------------

ALLOWED_MOST = 16  # per command or hook: a few databases, caches and development servers
# macOS hands ports from here on to any socket that binds port 0, and the profile refuses only the port a
# bind names: an isolated run could take an approved port here while its server is down (T-199, review 5).
EPHEMERAL_FIRST = 49152
# Known ports whose server runs commands or opens the network for its client: warned, never refused
# (a local adb or WebDriver test is legitimate). Shown as written on every approval surface.
RISKY: dict[int, str] = {
    2375: "Docker API — 격리 밖에서 컨테이너를 띄워 이 컴퓨터를 조작할 수 있음",
    2376: "Docker API — 격리 밖에서 컨테이너를 띄워 이 컴퓨터를 조작할 수 있음",
    8001: "kubectl proxy — 클러스터 API를 인증 없이 엶",
    8888: "Jupyter — 격리 밖에서 코드 실행",
    4444: "WebDriver — 격리 밖 브라우저를 조작",
    9515: "WebDriver — 격리 밖 브라우저를 조작",
    5037: "adb — 연결된 기기에서 명령 실행",
    1080: "SOCKS 프록시 — 외부 접속 통로",
    9050: "SOCKS 프록시 — 외부 접속 통로",
    3128: "HTTP 프록시 — 외부 접속 통로",
    7890: "HTTP 프록시 — 외부 접속 통로",
}


def is_port(value: object) -> TypeGuard[int]:
    """A TCP port a rule may name: an int (never a bool) from 1 to 65535 (``localhost:0`` breaks the profile)."""
    return type(value) is int and 0 < value < 65536


def _items(value: object) -> tuple[object, ...]:
    return tuple(cast("Iterable[object]", value)) if isinstance(value, (list, tuple)) else ()


def check_allowed(value: object, refused: Collection[int], what: str) -> tuple[int, ...]:
    """The sorted ports of a saved ``local_ports``; ``what`` names the field in the message."""
    items = _items(value)
    found = [p for p in items if is_port(p)]
    if not isinstance(value, list) or len(found) != len(items):
        raise DomainError(ErrorCode.INVALID_INPUT, f"{what}는 1~{EPHEMERAL_FIRST - 1} 사이 정수 목록이어야 합니다.")
    ports = tuple(sorted(set(found)))
    if len(ports) > ALLOWED_MOST:
        raise DomainError(ErrorCode.INVALID_INPUT, f"{what}는 {ALLOWED_MOST}개까지 적을 수 있습니다.")
    for port in ports:
        if port in refused:
            raise DomainError(ErrorCode.INVALID_INPUT, f"{what}: 포트 {port}은(는) DevRoster 화면·디버그 포트라 허용할 수 없습니다.")
        if port >= EPHEMERAL_FIRST:
            raise DomainError(
                ErrorCode.INVALID_INPUT,
                f"{what}: 포트 {port}은(는) macOS가 빈 포트를 자동으로 나눠 주는 범위({EPHEMERAL_FIRST}~65535)라 허용할 수 없습니다. "
                f"서버 포트를 {EPHEMERAL_FIRST - 1} 이하로 바꿔주세요.",
            )
    return ports


def kept(value: object, refused: Collection[int]) -> tuple[int, ...]:
    """What a run opens of a value read back: only valid ports that are not refused, none at all when
    there are too many (never more opened than was approved; nothing raised)."""
    ports = tuple(sorted({p for p in _items(value) if is_port(p) and p not in refused and p < EPHEMERAL_FIRST}))
    return ports if len(ports) <= ALLOWED_MOST else ()


def bound(value: object) -> tuple[int, ...]:
    """Ports refused as servers, read back: every valid port kept (never fewer refused), no limit."""
    return tuple(sorted({p for p in _items(value) if is_port(p)}))


def warnings(ports: Iterable[int]) -> tuple[str, ...]:
    """The warnings shown with approved ports: the known risky ones, as ``"5037: adb — …"``."""
    return tuple(f"{p}: {RISKY[p]}" for p in ports if p in RISKY)
