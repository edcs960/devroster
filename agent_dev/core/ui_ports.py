"""The ports DevRoster's own screens may use (T-182 D2, D23, D32).

Every screen server (app, setup, Studio, status) listens only on these ports, so isolated code can
be refused the whole range, servers opened later included. The range is fixed here and never read
from the environment: an app and a CLI started from different environments use the same one.
``TEST_BLOCK`` is set by the test suite only (a block per test worker, apart from every other test
port range); servers pick from it, and isolation refuses it too.
"""

from __future__ import annotations

import errno
import sys
from collections.abc import Callable

from agent_dev.domain.errors import DomainError, ErrorCode

LEGACY = (8768, 8767, 8766)  # the defaults of earlier versions: setup, Studio, status
BLOCK = tuple(range(11760, 11800))  # below every test range and the OS ephemeral ranges
TEST_BLOCK: tuple[int, ...] = ()
KINDS = ("setup", "studio", "dashboard")
DEFAULTS: dict[str, int] = dict(zip(KINDS, LEGACY))
NAMES: dict[str, str] = {"setup": "설정", "studio": "Studio", "dashboard": "현황"}
RANGE = "8766~8768, 11760~11799"
OUT_OF_RANGE = f"화면 서버 포트는 {RANGE} 중에서만 쓸 수 있습니다."
SAVED_INVALID = f"설정·Studio·현황 포트는 서로 다른 {RANGE} 값이어야 합니다."
NO_FREE = (
    "화면 서버에 쓸 빈 포트가 없습니다(11760~11799를 모두 쓰는 중). "
    "쓰지 않는 DevRoster 화면을 닫은 뒤 다시 실행해주세요."
)
MOVED = (
    "저장된 {names} 포트가 허용 범위({range}) 밖이거나 다른 화면 포트와 겹쳐 {ports}로 바꿨습니다"
    "(설정을 다시 저장하면 이 값이 저장됩니다). 실제로 연 주소는 서버가 시작하며 알려 줍니다."
)
START_FAILED = "화면 서버를 시작하지 못했습니다(이 컴퓨터의 연결 자원이 부족할 수 있음). 다른 프로그램을 줄인 뒤 다시 실행해주세요."
BUSY = "포트 {port}은(는) 다른 프로그램이 쓰는 중입니다. 다른 포트({range} 중)를 지정하거나 --port 없이 실행해주세요."


def reserved() -> tuple[int, ...]:
    """Every port a DevRoster screen may listen on (isolation refuses all of them)."""
    return LEGACY + BLOCK + tuple(TEST_BLOCK)


def allowed(port) -> bool:
    return type(port) is int and port in reserved()


def busy(error: OSError) -> bool:
    """A port another program holds, as opposed to any other failure. On Windows an exclusive bind
    that collides is also refused as access denied (WSAEACCES)."""
    if sys.platform == "win32":
        return error.errno == errno.EADDRINUSE or getattr(error, "winerror", None) in (10048, 10013)
    return error.errno == errno.EADDRINUSE


def pick(bind: Callable[[int], None]) -> int:
    """Bind the first free port of the spare block (the test block while tests run). Only a busy
    port moves on to the next one; any other failure (no sockets left...) is raised as it is."""
    for port in tuple(TEST_BLOCK) or BLOCK:
        try:
            bind(port)
        except OSError as error:
            if not busy(error):
                raise
            continue
        return port
    raise DomainError(ErrorCode.CAPABILITY_UNAVAILABLE, NO_FREE)


def valid_saved(ports) -> bool:
    return (
        isinstance(ports, dict)
        and set(ports) == set(KINDS)
        and all(allowed(port) for port in ports.values())
        and len(set(ports.values())) == len(KINDS)
    )


def normalize_saved(ports) -> tuple[dict, str]:
    """Saved (setup, Studio, status) ports made usable, and a notice when any had to change.

    Ports already in range are kept first (an earlier kind wins a duplicate); only the others get
    their default when it is free, else the first free port of the spare block."""
    ports = ports if isinstance(ports, dict) else {}
    kept: dict = {}
    for kind in KINDS:
        if allowed(ports.get(kind)) and ports[kind] not in kept.values():
            kept[kind] = ports[kind]
    moved = [kind for kind in KINDS if kind not in kept]
    for kind in moved:
        spare = [DEFAULTS[kind], *BLOCK]
        kept[kind] = next(port for port in spare if port not in kept.values())
    result = {kind: kept[kind] for kind in KINDS}
    if not moved or not ports:
        return result, ""
    names = "·".join(NAMES[kind] for kind in moved)
    return result, MOVED.format(names=names, range=RANGE, ports="·".join(str(result[kind]) for kind in moved))


def start_port(given, settings: Callable[[], dict], kind: str) -> int:
    """The port a standalone screen server opens on: ``--port`` if given (in range only), else the
    saved one (a notice once when it had to change)."""
    if given is not None:
        if not allowed(given):
            raise DomainError(ErrorCode.INVALID_INPUT, OUT_OF_RANGE)
        return given
    value = settings()
    if value.get("ports_notice"):
        print(value["ports_notice"], file=sys.stderr, flush=True)
    return value["ports"][kind]


def open_screen(serve: Callable[[object, int], object], root, given, settings: Callable[[], dict], kind: str):
    """Start a standalone screen server: a busy saved port gives way to a free one of the spare
    block, a busy ``--port`` is refused in Korean (no OS text)."""
    port = start_port(given, settings, kind)
    try:
        return serve(root, port)
    except OSError as error:
        if not busy(error):
            raise DomainError(ErrorCode.CAPABILITY_UNAVAILABLE, START_FAILED) from None
    if given is not None:
        raise DomainError(ErrorCode.INVALID_INPUT, BUSY.format(port=given, range=RANGE))
    try:
        return serve(root, 0)
    except OSError:
        raise DomainError(ErrorCode.CAPABILITY_UNAVAILABLE, START_FAILED) from None
