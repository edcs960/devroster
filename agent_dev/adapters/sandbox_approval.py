"""The approval screen's one line about verification isolation (T-103, T-108).

What the tasks about to be approved (or approved snapshots) will run under on this computer: the
mode, whether this computer can isolate, and the network commands. Never blocks an approval.
"""

from __future__ import annotations

from agent_dev.adapters import gate_sandbox

MODE_LABELS = {"off": "끔", "prefer": "우선 사용", "require": "필수"}
TOOL_LABELS = {"sandbox-exec": "macOS 격리 가능(sandbox-exec)", "bwrap": "Linux 격리 가능(bubblewrap)"}
HOME_NOTE = "홈 폴더 쓰기 막음(도구 캐시는 프로젝트별 복사본)"  # T-108: also for tasks approved earlier
APPROVAL_REQUIRED = (
    "검증 격리가 '필수'인데 이 컴퓨터에서는 격리 실행을 쓸 수 없습니다({reason}). 이대로 승인하면 이 작업의 "
    "검증·확인 명령·훅이 실행 전에 멈춥니다. Linux라면 bubblewrap을 설치하고, 아니면 격리를 쓸 수 있는 "
    "컴퓨터에서 실행하거나 프로젝트 설정에서 '우선 사용'으로 바꾸세요."
)
APPROVAL_OFF = "검증 격리: 끔(권장하지 않음) — 검증·확인 명령·훅이 격리 없이 실행됩니다."


def approval_summary(modes, network_names=(), probe=None) -> dict:
    """{"note", "warning"} for the tasks about to be approved; never blocks the approval (D8).

    ``modes`` holds each task's mode. A required isolation this computer cannot give and an
    isolation turned off are warnings; preferring one that is missing only says so (D-29)."""
    modes = [mode for mode in modes if mode in gate_sandbox.MODES]
    if not modes:
        return {"note": "", "warning": ""}
    counts = {mode: modes.count(mode) for mode in gate_sandbox.MODES if mode in modes}
    label = (
        MODE_LABELS[modes[0]]
        if len(counts) == 1
        else "·".join(f"{MODE_LABELS[mode]}({count}개 작업)" for mode, count in counts.items())
    )
    tool, reason = (probe or gate_sandbox.available)() if set(counts) - {"off"} else (None, "")  # all off: no probe
    note = f"검증 격리: {label}"
    if set(counts) - {"off"}:
        note += f" · 이 컴퓨터: {TOOL_LABELS.get(tool, '격리 가능') if tool else f'격리 없이 실행됩니다({reason})'}"
        note += f" · {HOME_NOTE}" if tool else ""
    names = list(dict.fromkeys(name for name in network_names if isinstance(name, str) and name))
    if names:
        note += " · 네트워크 허용 명령: " + ", ".join(names)
    warnings = []
    if "require" in counts and not tool:
        warnings.append(APPROVAL_REQUIRED.format(reason=reason))
    if "off" in counts:
        warnings.append(APPROVAL_OFF)
    return {"note": note, "warning": " ".join(warnings)}


def approval_inputs(profiles, missing=gate_sandbox.DEFAULT_MODE) -> tuple:
    """(modes, network command names) of profiles about to be approved (no key: the default) or of
    approved snapshots (``missing="off"``: approved before isolation existed, like ``mode_of``)."""
    modes, names = [], []
    for profile in profiles:
        verification = (profile or {}).get("verification") if isinstance(profile, dict) else None
        verification = verification if isinstance(verification, dict) else {}
        modes.append(verification.get("sandbox", missing))
        names += [
            command.get("name")
            for command in verification.get("commands") or []
            if isinstance(command, dict) and command.get("network") is True
        ]
    return modes, names
