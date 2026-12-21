"""The evidence lines an isolated command's output starts with, and the hints added when it failed
(moved out of ``gate_sandbox`` for room, T-183; ``gate_sandbox`` still exports these names)."""

from __future__ import annotations

_BASE_HINT = (
    "격리 실행에서 막힌 접근(파일 쓰기·네트워크)이 원인일 수 있습니다. 격리 실행은 홈 폴더와 정해 둔 위치에 "
    "쓰지 못하고, 도구 캐시는 DevRoster가 프로젝트별 폴더로 돌립니다. 홈에 직접 쓰는 테스트는 임시 폴더를 쓰게 "
    "바꾸고, xcodebuild는 -derivedDataPath, SwiftPM은 --cache-path를 작업 폴더 안으로 지정하세요. macOS에서는 폴더·"
    "소켓을 작업 폴더·캐시·임시 폴더 안에서만 만들 수 있으니 /tmp 경로를 직접 쓰지 말고 TMPDIR을 쓰세요. 이 컴퓨터에서 "
    "실행 중인 다른 프로그램(소켓·디버그 포트)과 시스템 서비스(앱 열기·클립보드 등)에는 닿지 못할 수 있습니다. "
)
# One advice whatever the port list did (T-183): a hint that changed with it would also change the failure key
# of the same output (failure_repeat), so the condition is in the words, read with the first line.
_LOCAL_HINT = (
    "네트워크를 막은 명령은 실행 전부터 이 컴퓨터에서 떠 있던 로컬 서버(DB·개발 서버·도구 데몬 등)에도 닿지 못하고 "
    "그 포트를 쓰지도 못하니, 같은 포트를 쓰는 바깥 서버를 끄거나 다른 포트(0번 포트로 자동 배정)를 쓰세요. "
    "다만 첫 줄이 '포트 목록을 읽지 못해 로컬 포함 모두'이면 명령이 직접 여는 서버(0번 포트 포함)도 막혔으니 다시 실행해 보세요. "
)
# T-199: the remedy names where the command's isolation is set: a verification command's settings, or the hook file (S7).
_SETTING_REMEDY = (
    "이미 떠 있는 로컬 서버가 필요한 명령이면 설정에서 그 명령의 '허용 로컬 포트'에 그 포트를 적고(macOS. 격리 안 명령이 "
    "직접 외부로 나가는 것은 계속 막히지만 그 서버가 허락하는 일은 모두 격리 밖에서 일어남), 외부 네트워크가 필요하면 "
    "'네트워크 허용'을 켜세요(외부 네트워크까지 열림). "
)
_HOOK_REMEDY = (
    "이미 떠 있는 로컬 서버나 네트워크가 필요한 훅이면 .ai/hooks/hooks.json의 그 훅에 \"local_ports\": [포트](macOS. 그 서버가 "
    "허락하는 일은 모두 격리 밖에서 일어남)나 \"network\": true(외부 네트워크까지 열림)를 적은 뒤 설정 > 프로젝트 훅에서 다시 승인하세요. "
)
_PORT_TIPS = (
    "허용한 포트에 접속이 막히면 localhost 대신 127.0.0.1로 접속하세요. 허용한 포트로 서버를 열지 못하면(이 작업이 접속하도록 "
    "허용한 포트는 격리 안에서 서버로 열 수 없음) 다른 포트를 쓰거나 그 포트를 허용 목록에서 빼세요."
)
BLOCKED_HINT = _BASE_HINT + _LOCAL_HINT + _SETTING_REMEDY + _PORT_TIPS
HOOK_BLOCKED_HINT = _BASE_HINT + _LOCAL_HINT + _HOOK_REMEDY + _PORT_TIPS
_CACHE_AGAIN = (
    "내 컴퓨터의 도구 캐시가 그 뒤 채워졌다면 프로젝트 격리 캐시를 비우면(devroster worktree cache-clear --apply) 다음 "
    "실행 때 다시 복사합니다."
)
OFFLINE_HINT = (
    "네트워크가 막힌 격리 실행에서 받을 패키지가 프로젝트 캐시에 없었을 수 있습니다. 설정 > 개발·검증에서 이 "
    "명령의 '네트워크 허용'을 켜고 한 번 실행해 캐시를 채운 뒤 다시 끄세요. " + _CACHE_AGAIN
)
HOOK_OFFLINE_HINT = (
    "네트워크가 막힌 격리 실행에서 받을 패키지가 프로젝트 캐시에 없었을 수 있습니다. .ai/hooks/hooks.json의 그 훅에 "
    "\"network\": true를 적고 설정 > 프로젝트 훅에서 다시 승인해 한 번 실행해 캐시를 채운 뒤 되돌리세요. " + _CACHE_AGAIN
)
_OFFLINE_SIGNS = ("network was disabled", "failed to lookup address", "ENOTCACHED", "ENOTFOUND", "EAI_AGAIN",
                  "--offline was specified", "failed to download", "No cached version", "dial tcp: lookup",
                  "module lookup disabled", "Failed to establish a new connection")  # fmt: skip
_BLOCKED_SIGNS = ("Operation not permitted", "EPERM", "Name or service not known",
                  "nodename nor servname", "Temporary failure in name resolution", "Read-only file system")  # fmt: skip


# The first line's network words (T-183): what a command without the network still reaches locally.
OFFLINE = {
    "outside_blocked": "네트워크 차단(실행 전부터 떠 있던 로컬 서버도 차단)",  # macOS: its own servers only
    "all_blocked": "네트워크 차단(포트 목록을 읽지 못해 로컬 포함 모두)",  # macOS: the port list could not be read
}
LINUX_OFFLINE = "네트워크 차단(로컬은 이 명령이 연 서버만)"  # its own network namespace


def evidence_line(isolation) -> str:
    """The first evidence line (Korean, shown to the user)."""
    state = (isolation or {}).get("state")
    if state == "isolated":
        tool = "macOS sandbox-exec" if isolation.get("tool") == "sandbox-exec" else "bubblewrap"
        if isolation.get("network"):
            net = "네트워크 허용(이 명령)"
        elif isolation.get("tool") != "sandbox-exec":
            net = LINUX_OFFLINE
        else:  # a record from before T-183, an MCP server or a scanner: no local key, the words as before
            net = OFFLINE.get(isolation.get("local", ""), "네트워크 차단")
            if isolation.get("local_ports") and net.endswith(")"):  # T-199 D11: the approved ports, the same every run
                net = net[:-1] + ", 허용한 로컬 포트 " + "·".join(str(p) for p in isolation["local_ports"]) + " 제외)"
        cache = f"\n{isolation['cache']}" if isolation.get("cache") else ""
        notes = "".join(f"\n[격리 참고: {note}]" for note in isolation.get("notes", ()))
        return f"[격리 실행: {tool} · {net}]{cache}{notes}"
    if state == "unavailable":
        return f"[격리 없이 실행: {isolation.get('reason')}. 홈 폴더 파일과 네트워크에 접근할 수 있었습니다.]"
    return ""


def with_evidence(evidence: str, isolation, failed: bool, hook: bool = False) -> str:
    """``hook``: a project hook's output, whose isolation is set in the hook file, not the settings (T-199 S7)."""
    line = evidence_line(isolation)
    if not line:
        return evidence
    text = line + "\n" + evidence
    if failed and isolation.get("state") == "isolated" and any(sign in evidence for sign in _BLOCKED_SIGNS):
        text += "\n" + (HOOK_BLOCKED_HINT if hook else BLOCKED_HINT)
    if failed and isolation.get("state") == "isolated" and not isolation.get("network") and any(
        sign in evidence for sign in _OFFLINE_SIGNS
    ):
        text += "\n" + (HOOK_OFFLINE_HINT if hook else OFFLINE_HINT)
    return text
