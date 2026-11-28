"""Studio source readiness for a development handoff (T-24 K15).

One pure function decides whether the current Studio spec and mock may be handed over: the
handoff registration (``studio_handoff._read_bundle``), the final ZIP and the Studio screen all
read it, so they cannot disagree. Inputs come from one database snapshot; nothing is read here.

Each condition is ``{key, label, ok, detail, code, message}``; ``message``/``code`` are the error
the registration raises for the first failing condition (kept identical to the earlier checks).
"""

import json

from agent_dev.domain.content import digest
from agent_dev.domain.spec_review import blocking


def _payload(row):
    value = row.get("payload") if row else None
    return json.loads(value) if isinstance(value, str) else (value or {})


def conditions(*, project, latest_spec, latest_mock, spec, mock, approvals, comments, running, findings=None, registration=False):
    """``findings=None`` leaves out the independent-review condition (traceability reads the
    source without it; registration checks it separately, the ZIP and the screen include it).
    ``registration`` adds the checks only the registration makes (payload hashes, requirement IDs,
    acceptance format); the screen says those are checked again at registration."""
    rows = []

    def add(key, label, ok, detail="", code="INVALID_INPUT", message=""):
        rows.append({"key": key, "label": label, "ok": bool(ok), "detail": "" if ok else detail,
                     "code": code, "message": message or detail})

    add("latest", "최신 명세서·목업", project.get("spec_revision") == latest_spec and project.get("mock_revision") == latest_mock,
        "프로젝트가 가리키는 명세서·목업이 최신 버전이 아닙니다.", "STALE_VERSION",
        "최신 명세서·목업 revision과 프로젝트 포인터가 일치해야 합니다.")
    add("approved", "명세서 확정·목업 있음", bool(spec and spec.get("approved") and mock),
        "명세서를 확정하고 목업을 만들어주세요.", "APPROVAL_REQUIRED", "현재 명세서·목업 확정이 필요합니다.")
    spec_payload, mock_payload = _payload(spec), _payload(mock)
    if spec and mock:
        ok = mock.get("spec_revision") == spec.get("revision")
        if registration:
            ok = ok and digest(spec_payload) == spec.get("digest") and digest(mock_payload) == mock.get("digest")
        add("mock_spec", "목업이 현재 명세서 기준", ok,
            "목업이 현재 명세서 버전으로 만들어지지 않았습니다.", "STALE_VERSION", "Studio 원본 버전·해시가 일치하지 않습니다.")
    screens = mock_payload.get("screens", [])
    screen_ids = {s.get("id") for s in screens}
    spec_screens = spec_payload.get("screens", [])
    spec_ids = {s.get("id") for s in spec_screens}

    def distinct(ids, items):
        return bool(ids) and len(ids) == len(items) and all(isinstance(i, str) and i.strip() for i in ids)

    if mock:
        add("screens", "명세서·목업 화면 범위", distinct(screen_ids, screens) and distinct(spec_ids, spec_screens) and screen_ids == spec_ids,
            "명세서와 목업의 화면 목록이 다릅니다.", "INVALID_INPUT", "현재 명세서와 목업의 화면 범위가 일치해야 합니다.")
        add("screens_approved", "모든 화면 확정", {a["screen_id"] for a in approvals} == screen_ids,
            f"확정한 화면 {len({a['screen_id'] for a in approvals} & screen_ids)}/{len(screen_ids)}개입니다.",
            "APPROVAL_REQUIRED", "모든 현재 화면 확정이 필요합니다.")
        add("approval_digest", "화면 확정 근거", all(
            a["digest"] == digest({"mock": mock.get("digest"), "spec": (spec or {}).get("digest"), "screen": a["screen_id"]})
            for a in approvals), "화면 확정 근거가 현재 명세·목업과 다릅니다. 화면을 다시 확정해주세요.",
            "APPROVAL_REQUIRED", "모든 현재 화면 확정이 필요합니다.")
    open_changes = sum(1 for c in comments if c.get("state") == "open" and c.get("kind") == "change")
    add("changes", "미해결 수정 요청 없음", not open_changes, f"미해결 수정 요청 {open_changes}개가 있습니다.",
        "APPROVAL_REQUIRED", "삭제된 요소의 의견을 포함한 미해결 수정 요청을 모두 처리해주세요.")
    add("idle", "진행 중인 AI 생성 없음", not running, "AI 생성이 끝난 뒤 인계할 수 있습니다.", "STALE_VERSION",
        "AI 생성 완료 후 인계해주세요.")
    if spec and registration:
        requirements = spec_payload.get("requirements", [])
        add("requirements", "요구사항 ID", requirements and len({r.get("id") for r in requirements}) == len(requirements),
            "고유한 요구사항 ID가 필요합니다.")
        add("acceptance", "수용 기준 형식", all(
            isinstance(r.get("acceptance", []), list) and all(isinstance(a, str) and a.strip() for a in r.get("acceptance", []))
            for r in requirements), "수용 기준은 비어 있지 않은 문자열 배열이어야 합니다.")
    if findings is not None:
        high = blocking(findings, "handoff")
        add("review", "독립 검토 심각 지적 없음", not high,
            f"열린 심각한 지적 {len(high)}건이 있습니다. 반영하거나 이유를 적어 수용·반박해주세요.", "APPROVAL_REQUIRED",
            f"독립 검토의 심각한 지적 {len(high)}건이 열려 있습니다. Studio에서 반영하거나 이유를 적어 수용·반박한 뒤 개발 인계해주세요.")
    return rows


def first_failure(rows):
    return next((row for row in rows if not row["ok"]), None)
