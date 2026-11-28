"""Approved designs of one task, shown beside its preview captures on the review screen (T-28 4/4).

Only the designs frozen in the task's snapshot are listed or served; every read checks the
record and asset against their digests again. Text shown comes from the frozen screen links and
is masked with the values registered now.
"""

from agent_dev.adapters import design_assets
from agent_dev.adapters.design_delivery import RECOVERY
from agent_dev.adapters.design_references import read_approval
from agent_dev.domain.design_reference import IMAGE_NAME
from agent_dev.domain.errors import DomainError, ErrorCode


def _frozen(context):
    records = context.resolved.get("approved_design_records") or []
    return {record["id"]: record for record in records if isinstance(record, dict) and "id" in record}


def _verified(cache_root, frozen):
    """The current record when it still matches the frozen one; DomainError otherwise (an
    unreadable file counts as changed)."""
    try:
        return _check(cache_root, frozen)
    except OSError:
        raise DomainError(ErrorCode.POLICY_VIOLATION, RECOVERY) from None


def _check(cache_root, frozen):
    record = read_approval(cache_root, frozen["id"])
    if record.get("content_digest") != frozen.get("content_digest") or [
        asset["name"] for asset in record.get("assets", [])
    ] != frozen.get("assets"):
        raise DomainError(ErrorCode.POLICY_VIOLATION, RECOVERY)
    for name in frozen.get("assets", []):
        design_assets.read(cache_root, name)
    return record


def _label(context, link):
    if not isinstance(link, dict):
        return ""
    value = link.get("screen_id") if link.get("kind") == "studio" else link.get("value")
    return context.public(str(value or ""))[:200]


def designs(context, cache_root):
    """``[{id, provider, content_digest, screens, images, status}]``; ``[]`` without designs."""
    result = []
    for key, frozen in _frozen(context).items():
        try:
            _verified(cache_root, frozen)
            status = "ok"
        except DomainError:
            status = "broken"
        result.append(
            {
                "id": key,
                "provider": frozen.get("provider", ""),
                "content_digest": frozen.get("content_digest", ""),
                "screens": [label for label in (_label(context, link) for link in frozen.get("screens", [])) if label],
                "images": [name for name in frozen.get("assets", []) if IMAGE_NAME.fullmatch(name)],
                "status": status,
            }
        )
    return result


def checked(context, cache_root, approval_id, name):
    """``{approval_id, name, content_digest}`` of one image of a design frozen in this task."""
    frozen = _frozen(context).get(approval_id) if isinstance(approval_id, str) else None
    if frozen is None or not isinstance(name, str) or not IMAGE_NAME.fullmatch(name) or name not in frozen.get("assets", []):
        raise DomainError(ErrorCode.INVALID_INPUT, "이 작업의 확정 디자인 이미지가 아닙니다.")
    try:
        _verified(cache_root, frozen)
    except DomainError:
        # A changed record is a stale view, not a bad request (409 with the recovery text).
        raise DomainError(ErrorCode.STALE_VERSION, RECOVERY) from None
    return {"approval_id": approval_id, "name": name, "content_digest": frozen["content_digest"]}


def image(context, cache_root, approval_id, name):
    """(bytes, media type) of one checked image."""
    checked(context, cache_root, approval_id, name)
    try:
        return design_assets.read(cache_root, name)
    except (DomainError, OSError):
        raise DomainError(ErrorCode.STALE_VERSION, RECOVERY) from None
