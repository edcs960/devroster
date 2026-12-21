"""The verification isolation settings and what the approved snapshot records (D-29, T-60).

Moved out of gate_sandbox (T-199 D12); gate_sandbox imports these names again, so callers keep
reading them from there.
"""

from __future__ import annotations

import sys

from agent_dev.adapters import sandbox_ipc
from agent_dev.core import ui_ports
from agent_dev.domain import local_ports as ports_rule
from agent_dev.domain.errors import DomainError, ErrorCode

MODES = ("off", "prefer", "require")
DEFAULT_MODE = "prefer"
COMMAND_PORTS = "검증 명령의 '허용 로컬 포트'"
BOTH = "'네트워크 허용'을 켠 명령에는 허용 로컬 포트를 적지 않습니다(이미 모든 포트에 접속합니다)."
PORTS_VERSION = "local_ports_version"  # T-199 D17: written by the engine into the snapshot, never by a profile
NOTE_LINUX_LOCAL_PORTS = "허용한 로컬 포트({ports})는 Linux 격리에서 쓰이지 않음 — 이 명령은 이 컴퓨터의 로컬 서버에 닿지 않음"
NOTE_BEFORE_PORTS = "이 작업은 허용 로컬 포트를 쓰기 전에 승인되어 포트를 열지 않음 — 작업을 새로 승인하세요"
NOTE_DROPPED_PORTS = "허용한 로컬 포트 {ports}은(는) 이 버전에서 허용하지 않는 포트(DevRoster 화면·디버그 포트 또는 49152 이상)라 열지 않음"


def _invalid(message):
    raise DomainError(ErrorCode.INVALID_INPUT, message)


def check_mode(value) -> str:
    if value not in MODES:
        _invalid("검증 격리는 '우선 사용(prefer)', '필수(require)', '끔(off)' 중 하나여야 합니다.")
    return value


def check_profile(profile) -> None:
    """A profile from the database or the CLI is checked like one the setup screen saved."""
    verification = (profile or {}).get("verification") if isinstance(profile, dict) else None
    if verification is None:
        return
    if not isinstance(verification, dict):
        _invalid("프로필의 verification 형식이 올바르지 않아 승인할 수 없습니다.")
    if "sandbox" in verification:
        check_mode(verification["sandbox"])
    commands = verification.get("commands", [])
    if not isinstance(commands, list):
        _invalid("프로필의 검증 명령 목록 형식이 올바르지 않아 승인할 수 없습니다.")
    for item in commands:
        if isinstance(item, dict) and ("network" in item or "local_ports" in item):
            network_field(item)  # T-199: the same checks as a save (the CLI saves through here too)


def check_override(override) -> None:
    """A task's config_override never changes isolation (plan items and quick fixes may carry
    AI-written content): no verification that is not a mapping, no sandbox, no network."""
    if not isinstance(override, dict) or "verification" not in override:
        return
    verification = override["verification"]
    if not isinstance(verification, dict):
        _invalid("작업별 설정으로 검증 설정 전체를 바꿀 수 없습니다.")
    if "sandbox" in verification:
        _invalid("작업별 설정으로 검증 격리를 바꿀 수 없습니다.")
    commands = verification.get("commands")
    if commands is None:
        return
    if not isinstance(commands, list) or any(not isinstance(item, dict) for item in commands):
        _invalid("작업별 설정의 검증 명령 목록 형식이 올바르지 않습니다.")
    if any("network" in item for item in commands):
        _invalid("작업별 설정으로 검증 명령의 네트워크 허용을 바꿀 수 없습니다.")
    if any("local_ports" in item for item in commands):  # T-199 D10
        _invalid("작업별 설정으로 검증 명령의 허용 로컬 포트를 바꿀 수 없습니다.")


def read_settings(profile, value) -> None:
    """The setup screen's verification scope and isolation, read from the saved profile."""
    verification = (profile or {}).get("verification") or {}
    value["verification_scope"] = verification.get("scope", "all")
    value["verification_sandbox"] = verification.get("sandbox", DEFAULT_MODE)


def save_settings(value, result, scopes) -> None:
    """Defaults are not stored, so existing profiles keep their bytes and digest."""
    scope = value.get("verification_scope", "all")
    if scope not in scopes:
        _invalid("검증 범위를 확인해주세요.")
    value["verification_scope"] = scope
    if scope != "all":
        result["verification"]["scope"] = scope
    mode = check_mode(value.get("verification_sandbox", DEFAULT_MODE))
    value["verification_sandbox"] = mode
    if mode != DEFAULT_MODE:
        result["verification"]["sandbox"] = mode


def refused_local_ports() -> tuple:
    """Ports never approved for reaching: DevRoster's screens and the debugging ports (later rules refuse them anyway)."""
    return tuple(dict.fromkeys((*ui_ports.reserved(), *sandbox_ipc.DEBUG_PORTS)))


def screen_rules() -> dict:
    """What the settings screen checks before saving (T-199 PR②): the same limits ``checked_ports`` applies."""
    return {
        "most": ports_rule.ALLOWED_MOST,
        "ephemeral_first": ports_rule.EPHEMERAL_FIRST,
        "refused": sorted(refused_local_ports()),
        "risky": {str(port): text for port, text in ports_rule.RISKY.items()},
    }


def checked_ports(value, network, what) -> tuple:
    """A saved ``local_ports`` (T-199): valid, not refused, never with the network on (it reaches every port)."""
    ports = ports_rule.check_allowed(value, refused_local_ports(), what)
    if ports and network:
        _invalid(BOTH if what == COMMAND_PORTS else f"{what}는 network: true와 함께 쓰지 않습니다(이미 모든 포트에 접속합니다).")
    return ports


def network_field(command) -> dict:
    """A verification command's "network allowed" and the local ports it may reach (each stored only when set)."""
    value = command.get("network", False)
    if not isinstance(value, bool):
        _invalid("검증 명령의 '네트워크 허용'은 참/거짓이어야 합니다.")
    ports = checked_ports(command["local_ports"], value, COMMAND_PORTS) if "local_ports" in command else ()
    return {"network": True} if value else {"local_ports": list(ports)} if ports else {}


def local_ports_of(item) -> dict:
    """The keyword a command's spec is made with (T-199): its approved ports, or nothing at all (so a
    stand-in ``spec(network, timeout)`` keeps working). Valid numbers only; spec_for decides the rest."""
    if not isinstance(item, dict) or item.get("network") is True:
        return {}
    ports = ports_rule.bound(item.get("local_ports"))
    return {"local_ports": ports} if ports else {}


def mark_ports(resolved: dict) -> dict:
    """D17: a snapshot approved by a version that knew ``local_ports``. A top-level key no profile or task
    override can hold (both are refused with an unknown key since the first version), so an approval
    made before this one can never carry it, whatever it copied from a task's own settings."""
    resolved[PORTS_VERSION] = 1
    return resolved


def ports_known(resolved) -> bool:
    """D17: only a snapshot approved by a version that knew ``local_ports`` opens or refuses them."""
    value = resolved.get(PORTS_VERSION) if isinstance(resolved, dict) else None
    return type(value) is int and value == 1


def opened_ports(resolved, given, network, platform=sys.platform) -> tuple:
    """(ports this command opens, notes): none with the network (all open) or from an older approval,
    and those that are DevRoster's own ports in this version left out and said so."""
    given = ports_rule.bound(given)
    if not given or network:
        return (), []
    if not ports_known(resolved):
        return (), [NOTE_BEFORE_PORTS]
    ports = ports_rule.kept(given, refused_local_ports())
    notes = [NOTE_DROPPED_PORTS.format(ports=_joined(p for p in given if p not in ports))] if ports != given else []
    if platform.startswith("linux") and ports:
        notes.append(NOTE_LINUX_LOCAL_PORTS.format(ports=_joined(ports)))
    return ports, notes


def approved_ports(resolved) -> tuple:
    """D15: every port this task approved for reaching (its verification commands and hooks), refused as a
    server to all of its isolated runs. Never fewer: every valid number, no limit."""
    if not ports_known(resolved):
        return ()
    verification = resolved.get("verification")
    commands = verification.get("commands") if isinstance(verification, dict) else None
    hooks = resolved.get("project_hooks")
    events = hooks.get("events") if isinstance(hooks, dict) else None
    rows = [*(commands if isinstance(commands, list) else ()),
            *(row for rows in (events.values() if isinstance(events, dict) else ()) if isinstance(rows, list) for row in rows)]  # fmt: skip
    found = (p for row in rows if isinstance(row, dict) for p in ports_rule.bound(row.get("local_ports")))
    return tuple(sorted(set(found)))


def _joined(ports) -> str:
    return "·".join(str(p) for p in ports)


def snapshot_verification(verification: dict) -> dict:
    """What the approved snapshot records: the mode always written out, the CPU limit on."""
    value = dict(verification or {})
    value["sandbox"] = check_mode(value.get("sandbox", DEFAULT_MODE))
    value["cpu_limit"] = True
    return value
