"""The app's two launchd watch routes (T-197 PR②b), behind the same checks as ``/api/app/quit``.

``GET /api/app/launchd`` lists the notices not marked seen (session cookie and tab key, like every
API). ``POST /api/app/launchd-seen`` marks them seen up to the number the page showed, only while
they read as the page showed them (``stamp``); it also needs a header a plain form cannot send and
a small JSON body. Neither starts the keychain read other
screens' API calls start (the page asks every 30 seconds).
"""

from __future__ import annotations

import json
import re
from typing import Any

from agent_dev.adapters import launchd_screen
from agent_dev.domain import launchd_events
from agent_dev.domain.studio import StudioError

LIST, SEEN = "/api/app/launchd", "/api/app/launchd-seen"
PATHS = frozenset({LIST, SEEN})
BODY_MOST = 1024
UNREAD = "감지 기록을 읽지 못했습니다. 잠시 뒤 다시 확인합니다."
UNSAVED = "확인 표시를 저장하지 못했습니다. 잠시 뒤 다시 눌러 주세요."
CHANGED = "알림 목록이 바뀌었습니다. 새 목록을 확인한 뒤 다시 눌러 주세요."
_LENGTH = re.compile(r"[0-9]+")
_STAMP = re.compile(r"[0-9a-f]{64}")


def listing() -> tuple[dict[str, Any], int]:
    try:
        return launchd_screen.notices(), 200
    except launchd_screen.Unreadable:
        return {"error": UNREAD}, 503


def seen(handler: Any) -> tuple[dict[str, Any], int]:
    headers = handler.headers
    if headers.get("X-DevRoster-Action") != "launchd-seen":
        raise StudioError("화면을 새로고침한 뒤 다시 시도해주세요.", 403)
    if headers.get("Transfer-Encoding") is not None:
        raise StudioError("입력 형식을 확인해주세요.", 400)
    if headers.get("Content-Type", "").split(";")[0].strip() != "application/json":
        raise StudioError("JSON 요청이 필요합니다.", 415)
    lengths = headers.get_all("Content-Length") or []
    if not lengths:
        raise StudioError("입력 크기를 알 수 없습니다.", 411)
    if len(lengths) != 1 or not _LENGTH.fullmatch(lengths[0].strip()):
        raise StudioError("입력 형식을 확인해주세요.", 400)
    digits = lengths[0].strip().lstrip("0") or "0"  # 00000043 is 43
    length = int(digits) if len(digits) <= 7 else BODY_MOST + 1  # a long number: too big
    if not 0 < length <= BODY_MOST:
        raise StudioError("입력 크기를 1KB 이하로 줄여주세요.", 413)
    raw = handler.rfile.read(length)
    try:
        payload = json.loads(raw.decode("utf-8")) if len(raw) == length else None
    except (UnicodeDecodeError, ValueError):
        payload = None
    if not isinstance(payload, dict):
        raise StudioError("입력 형식을 확인해주세요.", 400)
    epoch, through, stamp = payload.get("epoch"), payload.get("through"), payload.get("stamp")
    if (not launchd_events.is_epoch(epoch) or type(through) is not int or through < 1
            or not isinstance(stamp, str) or not _STAMP.fullmatch(stamp)):
        raise StudioError("입력 형식을 확인해주세요.", 400)
    try:
        marked = launchd_screen.mark_seen(str(epoch), through, stamp)
    except launchd_screen.Unreadable:
        return {"error": UNSAVED}, 503
    return ({"seen": True}, 200) if marked else ({"error": CHANGED}, 409)
