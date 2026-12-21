"""The app screen's side of the launchd override watch (T-197 PR②b): the notices not marked seen,
in the words the CLI uses, and marking them seen.

A record that is there but cannot be read is ``Unreadable`` (the screen keeps what it shows and asks
again), not an empty list; an empty list means there is nothing to show. Names reach the screen only
through ``launchd_text.warning`` (cut to 80 characters, framed as a name the isolated code may have
chosen) and are put into the page as text.
"""

from __future__ import annotations

import hashlib
import json
import os
import sys
import threading
from pathlib import Path
from typing import Any

from agent_dev.adapters.launchd_records import Store
from agent_dev.adapters.launchd_watch import log_once, record_folder
from agent_dev.domain import launchd_text as lt

SHOWN = 10  # notices per screen; the rest follow once these are marked seen
NOTHING: dict[str, Any] = {"epoch": "", "notices": [], "more": 0, "stamp": ""}
WATCHED = sys.platform == "darwin"  # the watch runs on macOS only (tests set this to read a record anywhere)

_STORES: dict[Path, Store] = {}  # one per folder: its unseen() cache lasts across requests
_STORES_LOCK = threading.Lock()


class Unreadable(Exception):
    """The record (or the seen mark) is there but could not be read or written just now."""


def _store() -> Store:
    folder = record_folder()
    with _STORES_LOCK:
        return _STORES.setdefault(folder, Store(folder))


def _uid() -> int:
    if sys.platform == "darwin":
        return os.getuid()
    return 0


def _shown(found: list[Any]) -> tuple[list[dict[str, Any]], str]:
    """The first ``SHOWN`` notices in the screen's words, and their stamp (a merge can change a
    notice's words, its command say, without a new number). A revert command comes after a line
    to check the value it undoes is still there: the screen shows it later than the change, and
    whether the value moved on since is not something the record can tell for sure (review b-10)."""
    uid, shown = _uid(), []
    for event in found[:SHOWN]:
        words = lt.warning(event, uid)
        lines = [*words.lines, lt.check_first(event)] if words.command else list(words.lines)
        shown.append({"seq": event["seq"], "title": words.title, "lines": lines, "command": words.command})
    text = json.dumps(shown, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return shown, hashlib.sha256(text.encode("utf-8")).hexdigest()


def notices() -> dict[str, Any]:
    """``{"epoch", "notices": [{"seq", "title", "lines", "command"}], "more", "stamp"}``, oldest
    first; ``stamp`` goes back with 확인함."""
    if not WATCHED:
        return dict(NOTHING)
    try:
        store = _store()
        epoch, found = store.unseen()
        # A broken link too; and a linked folder, which 확인함 could never write through (review b-3).
        damaged = (not epoch and os.path.lexists(store.events_path)) or store.folder.is_symlink()
    except Exception as exc:  # re-raised as Unreadable: a link where the folder should be, a read error
        log_once("unseen")
        raise Unreadable from exc
    if damaged:  # there, but it does not read back: doctor warns; the screen keeps what it shows
        log_once("unseen")
        raise Unreadable
    shown, stamp = _shown(found)
    return {"epoch": epoch, "notices": shown, "more": max(0, len(found) - SHOWN), "stamp": stamp}


def mark_seen(epoch: str, through: int, stamp: str) -> bool:
    """Mark the notices shown with ``stamp`` seen, up to ``through``. False when ``epoch`` is no
    longer the record's or those notices changed since (a new list to show first); ``Unreadable``
    when the files could not be locked, read or written."""
    if not WATCHED:
        return False

    def limit(found: list[Any]) -> int | None:
        shown, now = _shown(found)
        return max((notice["seq"] for notice in shown), default=0) if now == stamp else None
    try:
        return _store().mark_seen(epoch, through, limit)
    except Exception as exc:  # re-raised as Unreadable: lock wait over, a full disk, a link
        log_once("seen")
        raise Unreadable from exc
