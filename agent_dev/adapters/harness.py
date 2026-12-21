"""Untrusted agent output must satisfy a bounded, explicit control schema."""

import json
import re

from agent_dev.adapters import honeytoken_checks
from agent_dev.domain.control_format import MALFORMED, NOT_ONE_BLOCK
from agent_dev.domain.errors import DomainError, ErrorCode

_FIELDS = {
    "handoff_status",
    # Session nodes list the files they changed so each change is checked against its role.
    "changed_paths",
    "issue_type",
    "owning_agent_id",
    "root_cause",
    "reentry_step_id",
    "summary",
    # Code roles write the commit message in the project's language (see output_language).
    "commit_message",
}


def _unique_fields(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("Duplicate JSON field")
        result[key] = value
    return result


def _trailing_object(output):
    """A control object written without a code fence at the very end of the output.

    Smaller models often drop the fence. Only an object that ends the output counts, so a
    JSON example quoted earlier in the text is never taken as the result.
    """
    text = output.rstrip()
    if not text.endswith("}"):
        return None
    window = len(text) - min(len(text), 20000)
    start = text.rfind("{", window)
    while start >= window:
        candidate = text[start:]
        if "handoff_status" in candidate:
            try:
                json.loads(candidate)
            except ValueError:
                pass
            else:
                return candidate
        start = text.rfind("{", window, start)
    return None


def parse_harness(output: str, allowed_phases: set[str] | None = None) -> dict:
    # A decoy spelled with JSON escapes anywhere in the answer (T-143 ⑥(g)): before any block is
    # read and before the size check, so no format error or repair request comes first.
    if isinstance(output, str):
        honeytoken_checks.decoded(output)
    if not isinstance(output, str) or len(output) > honeytoken_checks.CONTROL_LIMIT:
        raise DomainError(ErrorCode.INVALID_INPUT, "AI 출력이 Harness Control 해석 한도(2,000,000자)를 넘습니다.")
    controls = []
    blocks = re.findall(r"```(?:json)?\s*(.*?)\s*```", output, re.DOTALL)
    if not any("handoff_status" in block for block in blocks):
        trailing = _trailing_object(output)
        if trailing:
            blocks = [trailing]
    for block in blocks:
        if "handoff_status" not in block:
            continue
        try:
            payload = json.loads(block, object_pairs_hook=_unique_fields)
        except ValueError:
            raise DomainError(ErrorCode.INVALID_INPUT, MALFORMED) from None
        if not isinstance(payload, dict) or set(payload) - _FIELDS:
            raise DomainError(ErrorCode.INVALID_INPUT, "Harness Control에 알 수 없는 항목이 있습니다.")
        if any(not isinstance(value, str) or len(value) > 12000 for value in payload.values()):
            raise DomainError(ErrorCode.INVALID_INPUT, "Harness Control 항목은 12,000자 이하 문자열이어야 합니다.")
        if payload.get("handoff_status") not in {"pass", "issue", "blocked", "rework"}:
            raise DomainError(ErrorCode.INVALID_INPUT, "Harness Control 상태(handoff_status)는 pass·issue·blocked·rework 중 하나여야 합니다.")
        if (
            payload["handoff_status"] != "pass"
            and not {"issue_type", "root_cause", "reentry_step_id"} <= payload.keys()
        ):
            raise DomainError(ErrorCode.INVALID_INPUT, "pass가 아닌 결과에는 issue_type·root_cause·reentry_step_id가 있어야 합니다.")
        owner = payload.get("reentry_step_id", "")
        if owner and allowed_phases is not None and owner not in allowed_phases:
            raise DomainError(ErrorCode.POLICY_VIOLATION, "재진입 단계(reentry_step_id)가 이 Workflow에 없습니다.")
        if payload["handoff_status"] == "pass" and owner:
            raise DomainError(ErrorCode.INVALID_INPUT, "pass 결과에는 재진입 단계(reentry_step_id)를 쓸 수 없습니다.")
        controls.append(payload)
    if len(controls) != 1:
        raise DomainError(ErrorCode.INVALID_INPUT, NOT_ONE_BLOCK)
    return controls[0]
