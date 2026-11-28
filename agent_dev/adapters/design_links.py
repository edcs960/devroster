"""Which approved designs belong to which Studio screens (T-28 3/4).

The starting point is always one profile's ``approved_designs`` list: designs of other
projects or released approvals never appear. Studio display and the ZIP use the workspace
project's profile; a development handoff uses the selected target project's profile.
"""

from agent_dev.adapters import design_assets
from agent_dev.adapters.design_references import read_approval
from agent_dev.domain.design_reference import approval_ids, screen_key
from agent_dev.domain.errors import DomainError, ErrorCode

RECOVERY = (
    "확정 디자인 기록 또는 이미지가 바뀌었거나 없습니다. 화면 참고 자료에서 다시 확정한 뒤 다시 "
    "인계해주세요."
)
CONFLICT = (
    "한 화면에 확정 디자인이 둘 이상 연결되어 있습니다. 화면 참고 자료에서 한쪽을 확정 해제하거나 "
    "화면 연결을 정리한 뒤 다시 시도해주세요."
)


def linked_designs(cache_root, profile, studio_id, screens, spec_revision, *, strict=False):
    """Approved designs linked to the current Studio screens.

    ``screens`` are the current spec screens ({id, title}). A Studio link counts when its
    project and screen match (``revision_changed`` when it was made for another spec
    revision); a name link counts when exactly one screen has that name (else ``ambiguous``).
    ``strict`` (handoff, ZIP) refuses broken records and screens with two designs.
    """
    by_id = {screen["id"] for screen in screens}
    by_name = {}
    for screen in screens:
        key = screen_key({"kind": "name", "value": " ".join(str(screen.get("title", "")).split())})
        by_name.setdefault(key, []).append(screen["id"])
    designs, broken, ambiguous = [], [], []
    for key in approval_ids((profile or {}).get("approved_designs", [])):
        try:
            record = read_approval(cache_root, key)
            for asset in record["assets"]:
                design_assets.read(cache_root, asset["name"])
        except DomainError:
            if strict:
                raise DomainError(ErrorCode.POLICY_VIOLATION, RECOVERY) from None
            broken.append(key)
            continue
        matched, changed = set(), False
        for link in record["screens"]:
            if link["kind"] == "studio":
                if link["studio_project_id"] == studio_id and link["screen_id"] in by_id:
                    matched.add(link["screen_id"])
                    changed = changed or link["spec_revision"] != spec_revision
            else:
                name = " ".join(str(link.get("value", "")).split())
                found = by_name.get(screen_key({"kind": "name", "value": name}), [])
                if len(found) == 1:
                    matched.add(found[0])
                elif found:
                    ambiguous.append({"approval_id": key, "screens": sorted(found)})
        if matched:
            designs.append(
                {
                    "approval_id": key,
                    "content_digest": record["content_digest"],
                    "provider": record["provider"],
                    "screens": sorted(matched),
                    "revision_changed": changed,
                    "assets": [
                        {"name": a["name"], "media_type": a["media_type"], "kind": a["kind"]}
                        for a in record["assets"]
                    ],
                    "note": record["note"],
                    "warnings": [w.get("message", "") for w in record.get("warnings", [])],
                    "locator": record["locator"],
                }
            )
    designs.sort(key=lambda item: item["approval_id"])
    counts = {}
    for item in designs:
        for screen in item["screens"]:
            counts[screen] = counts.get(screen, 0) + 1
    conflicts = sorted(screen for screen, count in counts.items() if count > 1)
    if strict and conflicts:
        raise DomainError(ErrorCode.INVALID_INPUT, CONFLICT)
    return {"designs": designs, "conflicts": conflicts, "ambiguous": ambiguous, "broken": broken}


def evidence(designs):
    """What a handoff document or ZIP may carry: fixed fields, no free text (T-28 3/4)."""
    return [
        {
            "approval_id": item["approval_id"],
            "content_digest": item["content_digest"],
            "provider": item["provider"],
            "screens": item["screens"],
            "revision_changed": item["revision_changed"],
        }
        for item in designs
    ]

