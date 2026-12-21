"""What the launchd watch reads besides ``launchctl``: the override file, the console owner, and
the record for ``devroster doctor``.

``disabled.<uid>.plist`` holds the real value of each name (``launchctl print-disabled`` may list
one twice); it is read only when it changed, since anything that can register names can grow it.
"""

from __future__ import annotations

import os
from collections.abc import Callable
from pathlib import Path

from agent_dev.adapters.launchd_records import Store
from agent_dev.core.io import read_regular_file
from agent_dev.domain import launchd_events as le
from agent_dev.domain import launchd_overrides as lo
from agent_dev.domain import launchd_text as lt

PLIST_FOLDER = "/private/var/db/com.apple.xpc.launchd"


def console_owner() -> int | None:
    try:
        return os.stat("/dev/console").st_uid
    except OSError:
        return None


class PlistReader:
    """``disabled.<uid>.plist``, parsed again only when the file changed (an attacker can grow it)."""

    def __init__(self, uid: int, folder: str = PLIST_FOLDER):
        self.path = Path(folder) / f"disabled.{uid}.plist"
        self.key: tuple[int, int, int] | None = None
        self.value: lo.PlistRead | None = None

    def __call__(self) -> lo.PlistRead | None:
        try:
            info = self.path.lstat()
            key = (info.st_ino, info.st_mtime_ns, info.st_size)
            if key != self.key:
                self.key, self.value = key, lo.parse_plist(read_regular_file(self.path, lo.MAX_BYTES))
        except (OSError, ValueError):
            self.key, self.value = None, None
        return self.value


Doctor = tuple[str, str, str]
READ_FAILED: Doctor = ("warn", "사용자 서비스 설정 감지 기록을 읽지 못했습니다.",
                       "관리 폴더의 launchd-watch 폴더가 링크나 다른 파일로 바뀌지 않았는지 확인하세요.")


def doctor(store: Store, uid: int, plist: Callable[[], lo.PlistRead | None] | None, now: float, off: bool) -> Doctor:
    """``devroster doctor``'s line from the record. Names appear only in their frame (P8); this
    never reaches an AI input (P10)."""
    if off:
        return "warn", lt.SWITCH_OFF, "DevRoster를 실행하는 환경에서 이 환경 변수를 지워주세요."
    try:
        record, notices, last = store.record(), store.unseen()[1], store.read_last()
        # A broken link or a linked folder (as the screen): a failed read, not "no record".
        if store.folder.is_symlink() or (record is None and os.path.lexists(store.events_path)):
            return READ_FAILED
    except Exception:  # noqa: BLE001 - doctor never fails on this check
        return READ_FAILED
    recent = [event for event in (record or {}).get("events", [])
              if (event["last"] if event["type"] == "status" else event["recorded"]) >= now - le.SHOW_DAYS * le.DAY]
    warns = [f"확인하지 않은 사용자 서비스 설정 변경 감지 {len(notices)}건" + (
        ": " + " / ".join(lt.warning(event, uid).lines[0] for event in notices[:5]) if notices else "")] if notices else []
    warned = [event for event in recent if event.get("warn")]
    warns += [lt.outside_warning(event) for event in warned[:5]]
    if len(warned) > 5:
        warns.append(lt.more_warnings(len(warned) - 5))
    views = lo.expand(last[1]) if last is not None else None
    twice = max((len(view.ambiguous) for view in (views or {}).values()), default=0)
    hidden = bool(twice) and (plist is None or plist() is None)
    if hidden:
        warns.append(lt.hidden_names(twice))
    if warns:
        return "warn", " ".join(warns), lt.fix(bool(notices), bool(warned), hidden)
    kept = [event for event in recent if event["grade"] == "record"]
    if kept:
        shown = " / ".join(lt.warning(event, uid).lines[0] for event in kept[:3])
        return "pass", f"알림 없이 기록만 남긴 사용자 서비스 설정 관측 {len(kept)}건: {shown}", ""
    return "pass", "격리 실행 중 사용자 서비스 설정 변경을 감지하지 않았습니다.", ""
