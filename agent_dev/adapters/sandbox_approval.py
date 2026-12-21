"""The approval screen's one line about verification isolation (T-103, T-108).

What the tasks about to be approved (or approved snapshots) will run under on this computer: the
mode, whether this computer can isolate, and the network commands. Never blocks an approval.
"""

from __future__ import annotations

from agent_dev.adapters import gate_sandbox, sandbox_settings
from agent_dev.domain import local_ports as ports_rule

MODE_LABELS = {"off": "끔", "prefer": "우선 사용", "require": "필수"}
TOOL_LABELS = {"sandbox-exec": "macOS 격리 가능(sandbox-exec)", "bwrap": "Linux 격리 가능(bubblewrap)"}
HOME_NOTE = "홈 폴더 쓰기 막음(도구 캐시는 프로젝트별 복사본)"  # T-108: also for tasks approved earlier
APPROVAL_REQUIRED = (
    "검증 격리가 '필수'인데 이 컴퓨터에서는 격리 실행을 쓸 수 없습니다({reason}). 이대로 승인하면 이 작업의 "
    "검증·확인 명령·훅이 실행 전에 멈춥니다. Linux라면 bubblewrap을 설치하고, 아니면 격리를 쓸 수 있는 "
    "컴퓨터에서 실행하거나 프로젝트 설정에서 '우선 사용'으로 바꾸세요."
)
APPROVAL_OFF = "검증 격리: 끔(권장하지 않음) — 검증·확인 명령·훅이 격리 없이 실행됩니다."
# T-199 S7: what an approved local port means where these tasks will run (this computer, the modes approved).
PORTS_WHERE = {
    "sandbox-exec": "macOS, 격리 밖 서버에 접속 — 그 서버가 허락하는 일은 격리 밖에서 일어나니 테스트 전용 서버만",
    "bwrap": "Linux에서는 쓰이지 않음 — 로컬 서버에 닿지 않음",
    "": "격리 없음 — 모든 로컬 서버와 네트워크에 접속",
}
PORTS_STOPPED = "격리 '필수' 작업은 이 컴퓨터에서 실행 전에 멈춤"
# T-201: when this computer could not be checked, the three items still show and nothing is asserted.
UNKNOWN_HERE = "확인하지 못함"
PORTS_UNKNOWN = "이 컴퓨터에서의 격리 여부를 확인하지 못함"
REQUIRED_UNKNOWN = "격리를 쓸 수 있는지 확인하지 못했습니다. 쓸 수 없으면 실행 전에 멈춥니다."
RISKY_WARNING = "허용 로컬 포트 주의(격리 밖 서버): {ports}"


def approval_summary(modes, network_names=(), local_ports=(), probe=None) -> dict:
    """{"note", "warning"} for the tasks about to be approved; never blocks the approval (D8).

    ``modes`` holds each task's mode. A required isolation this computer cannot give and an
    isolation turned off are warnings; preferring one that is missing only says so (D-29).
    ``local_ports``: ``(label, ports)`` of each command or hook approved to reach local ports (T-199)."""
    modes = [mode for mode in modes if mode in gate_sandbox.MODES]
    if not modes:
        return {"note": "", "warning": ""}
    counts = {mode: modes.count(mode) for mode in gate_sandbox.MODES if mode in modes}
    label = (
        MODE_LABELS[modes[0]]
        if len(counts) == 1
        else "·".join(f"{MODE_LABELS[mode]}({count}개 작업)" for mode, count in counts.items())
    )
    known = True
    try:
        tool, reason = (probe or gate_sandbox.available)() if set(counts) - {"off"} else (None, "")  # all off: no probe
    except Exception:  # noqa: BLE001 -- T-201: the line stays; only this computer's part is unknown
        tool, reason, known = None, "", False
    note = f"검증 격리: {label}"
    if set(counts) - {"off"}:
        here = f"격리 없이 실행됩니다({reason})" if "prefer" in counts else f"격리 실행을 쓸 수 없습니다({reason})"  # 'require' stops
        here = here if known else UNKNOWN_HERE
        note += f" · 이 컴퓨터: {TOOL_LABELS.get(tool, '격리 가능') if tool else here}"
        note += f" · {HOME_NOTE}" if tool else ""
    names = list(dict.fromkeys(name for name in network_names if isinstance(name, str) and name))
    if names:
        note += " · 네트워크 허용 명령: " + ", ".join(names) + "(외부와 실행 전부터 떠 있던 로컬 서버에 접속)"
    rows = list(dict.fromkeys((label, tuple(ports)) for label, ports in local_ports if label and ports))
    if rows:
        where = _ports_where(counts, tool, known)
        note += " · 로컬 포트 허용 명령: " + ", ".join(f"{label}({'·'.join(map(str, ports))})" for label, ports in rows) + f"({where})"
    warnings = []
    risky = ports_rule.warnings(sorted({p for _, ports in rows for p in ports}))
    if risky:
        warnings.append(RISKY_WARNING.format(ports=", ".join(risky)))
    if "require" in counts and not tool:
        warnings.append(APPROVAL_REQUIRED.format(reason=reason) if known else REQUIRED_UNKNOWN)
    if "off" in counts:
        warnings.append(APPROVAL_OFF)
    return {"note": note, "warning": " ".join(warnings)}


def hook_isolation(mode, probe=None) -> dict:
    """T-199 S7: what a hook's approved ports mean on this computer under the project's verification mode.

    ``outside``: hooks at ``studio_confirmed`` run outside any task, never isolated."""
    mode = mode if mode in gate_sandbox.MODES else gate_sandbox.DEFAULT_MODE
    tool = (probe or gate_sandbox.available)()[0] if mode != "off" else None
    return {"mode": mode, "where": _ports_where({mode: 1}, tool), "outside": PORTS_WHERE[""]}


def _ports_where(counts, tool, known=True) -> str:
    """What the ports mean for each state these tasks will run in (isolated here, without isolation, stopped)."""
    states = {mode: PORTS_WHERE[""] if mode == "off" else PORTS_UNKNOWN if not known
              else PORTS_WHERE[tool] if tool in PORTS_WHERE else PORTS_STOPPED if mode == "require"
              else PORTS_WHERE[""] for mode in counts}  # fmt: skip
    if len(set(states.values())) == 1:
        return next(iter(states.values()))
    return " / ".join(f"{MODE_LABELS[mode]}: {text}" for mode, text in states.items())


def approval_inputs(profiles, missing=gate_sandbox.DEFAULT_MODE) -> tuple:
    """(modes, network command names, local ports) of profiles about to be approved (no key: the default)
    or of approved snapshots (``missing="off"``: approved before isolation existed, like ``mode_of``; their
    hooks too, and their local ports only when approved knowing them, T-199 D17)."""
    modes, names, ports = [], [], []
    for profile in profiles:
        verification = (profile or {}).get("verification") if isinstance(profile, dict) else None
        verification = verification if isinstance(verification, dict) else {}
        modes.append(verification.get("sandbox", missing))
        hooks = (profile or {}).get("project_hooks") if isinstance(profile, dict) else None
        events = hooks.get("events") if isinstance(hooks, dict) else None
        rows = [(command.get("name") or f"검증 명령 {index + 1}", command)  # a nameless row is still shown (CLI profiles)
                for index, command in enumerate(verification.get("commands") or []) if isinstance(command, dict)]  # fmt: skip
        # Event names in order: an approved snapshot stores them sorted (T-201 G3).
        rows += [(f"훅 {hook.get('name')}", hook) for _, hook_rows in sorted(events.items() if isinstance(events, dict) else ())
                 if isinstance(hook_rows, list) for hook in hook_rows if isinstance(hook, dict)]  # fmt: skip
        names += [name for name, row in rows if row.get("network") is True]
        known = missing != "off" or sandbox_settings.ports_known(profile)
        ports += [(name, ports_rule.bound(row.get("local_ports"))) for name, row in rows if known and row.get("network") is not True]
    return modes, names, [(name, found) for name, found in ports if found]
