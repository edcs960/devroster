"""How verification and traceability records read in a delivery report. Pure rules, no I/O.

A report must never show more than the records prove: a gate skipped because its repository did
not change is not a passed test, a review approval is not an acceptance test, and only a
requirement link the traceability evaluation still finds verified counts as proven.
"""

from __future__ import annotations

import json
import re

# Optional test level of a verification command (project settings). "check" is a build, lint or
# type check: run as a gate, but not a test level of a test report.
LEVELS = {"unit": "단위 시험", "integration": "통합 시험", "system": "시스템 시험", "check": "검사(빌드·lint 등)"}
UNCLASSIFIED = "unclassified"
LEVEL_LABELS = {**LEVELS, UNCLASSIFIED: "미분류"}
# Rows verification adds itself; they guard the run, they are not tests.
INTERNAL_GATES = {"source_unchanged", "commit_unchanged"}
SKIPPED_SCOPE = "skipped_scope"
GATE_VERDICTS = {
    "passed": "실행·통과",
    "failed": "실행·실패",
    SKIPPED_SCOPE: "변경이 없어 실행하지 않음",
    "missing_required": "필수 검증 결과 없음",
    "not_run": "실행 기록 없음",
    "unknown": "판정할 수 없음",
}
# Traceability link states after re-evaluation (traceability.STATES) plus "missing" from the
# requirement summary. Only "verified" proves anything.
TRACE_VERDICTS = {
    "verified": "테스트 실행으로 확인됨",
    "mapped": "연결됨, 실행으로 확인되지 않음",
    "stale": "근거가 현재 코드·요구사항과 다름",
    "missing": "연결된 근거 없음",
    "historical": "이전 요구사항의 근거",
    "retired": "폐기된 요구사항",
    "unchanged_reference": "변경 없는 이전 근거 참조",
}
DECISION_KINDS = {"code": "코드 검토", "screen": "실제 화면 검토"}
DECISIONS = {"approved": "승인", "rejected": "수정 요청"}
# Fixed evidence DevRoster writes for a gate it could not run, or for a check that changed what it
# checks (T-107 D15), by evidence ID. EVIDENCE_TEXT is what the user reads and may be reworded.
# LEGACY_EVIDENCE is the English these points wrote before T-107, kept byte for byte: a failure's
# repeat key is computed from it (phase_catalog repeat_basis, failure_repeat.gate_items), so a key
# stored before the upgrade still matches (D18). Never edit LEGACY_EVIDENCE.
EVIDENCE_TEXT = {
    "timeout": "검사가 정해진 시간 안에 끝나지 않았습니다.",
    "unavailable": "검사 명령을 실행할 수 없습니다(실행 파일이 없거나 실행 권한이 없음).",
    "output_truncated": "[출력이 길어 마지막 12000바이트만 남겼습니다.]",
    "output_limit": "검사 출력이 한도(2000000바이트)를 넘었습니다.",
    "cleanup_unproven": "검사 명령의 프로세스 정리를 확인할 수 없습니다.",
    "source_changed": "검증 중에 실행 소스가 바뀌었습니다.",
    "source_modified": "검증 중에 실행 소스가 바뀌었습니다.",
    "commit_changed": "검증 중에 Git 리비전이 바뀌었습니다.",
}
LEGACY_EVIDENCE = {
    "timeout": "Verification timeout.",
    "unavailable": "Verification executable unavailable.",
    "output_truncated": "[Output truncated; last 12000 bytes retained.]",
    "output_limit": "Verification output limit exceeded (2000000 bytes).",
    "cleanup_unproven": "Verification process cleanup could not be proven.",
    "source_changed": "Verification changed executable source.",  # verification.py
    "source_modified": "Verification modified executable source.",  # phase_catalog.verify_node
    "commit_changed": "Verification changed Git revision.",
}
# What worktrees.skipped_gate_evidence wrote before results carried a status.
_LEGACY_SKIP = re.compile(r"Skipped: repository '.+' has no changes since base commit [0-9a-f]{0,12} \(verification scope: changed\)\.")


def level_of(command) -> str:
    """The command's test level; anything else (absent, empty, a wrong type) is unclassified."""
    level = command.get("level") if isinstance(command, dict) else None
    return level if isinstance(level, str) and level in LEVELS else UNCLASSIFIED


def invalid_levels(commands) -> list:
    """Names of verification commands whose ``level`` is set to something not in LEVELS."""
    return [
        str(command.get("name", ""))
        for command in commands if isinstance(command, dict)
        if "level" in command and not (isinstance(command["level"], str) and command["level"] in LEVELS)
    ]  # fmt: skip


def _evidence(raw):
    """The stored evidence: {"text", "status"?} JSON, or plain text from older rows."""
    if isinstance(raw, dict):
        return raw
    try:
        value = json.loads(raw) if isinstance(raw, str) else None
    except ValueError:
        value = None
    return value if isinstance(value, dict) else {"text": raw if isinstance(raw, str) else ""}


def gate_verdict(row) -> str:
    """Verdict of one verification_results row (gate, passed, exit_code, evidence)."""
    evidence = _evidence(row.get("evidence"))
    raw_text = evidence.get("text")
    text: str = raw_text if isinstance(raw_text, str) else ""
    passed, code = bool(row.get("passed")), row.get("exit_code")
    if evidence.get("status") == SKIPPED_SCOPE or (passed and code is None and _LEGACY_SKIP.fullmatch(text)):
        return SKIPPED_SCOPE
    if not passed and code is None and text == "Required gate missing.":
        return "missing_required"
    if code is None:
        return "unknown"
    return "passed" if passed and code == 0 else "failed"


def gate_verdicts(commands, rows):
    """Each approved verification command with its verdict, and the other rows apart.

    ``commands``: the verification commands of the task's approved snapshot (their level comes
    from there, never from today's settings). ``rows``: verification_results of one run.
    """
    by_name = {row.get("gate"): row for row in rows}
    tests = []
    for command in commands:
        row = by_name.get(command.get("name"))
        tests.append(
            {
                "name": command.get("name", ""),
                "level": level_of(command),
                "required": command.get("required", True) is not False,
                "verdict": gate_verdict(row) if row is not None else "not_run",
                "exit_code": row.get("exit_code") if row is not None else None,
            }
        )
    named = {command.get("name") for command in commands}
    hooks = [row for row in rows if str(row.get("gate", "")).startswith("hook:")]
    internal = [row for row in rows if row.get("gate") in INTERNAL_GATES]
    other = [
        row
        for row in rows
        if row.get("gate") not in named and row not in hooks and row not in internal
    ]
    return {"tests": tests, "hooks": hooks, "internal": internal, "other": other}


def trace_verdict(state) -> str:
    """Label of a re-evaluated traceability state; unknown states are never shown as proven."""
    return TRACE_VERDICTS.get(state, "판정할 수 없음")


def proven(state) -> bool:
    return state == "verified"


def decision_history(rows):
    """Recorded code/screen review decisions: a 검토 결정 이력, not acceptance test results."""
    return [
        {
            "kind": DECISION_KINDS.get(row.get("kind"), str(row.get("kind", ""))),
            "decision": DECISIONS.get(row.get("decision"), str(row.get("decision", ""))),
            "actor": str(row.get("actor", "")),  # as recorded; not an authenticated signature
            "at": row.get("created_at"),
            "evidence_digest": str(row.get("evidence_digest", "")),
        }
        for row in rows
    ]
