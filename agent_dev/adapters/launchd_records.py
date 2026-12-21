"""The files behind the launchd override watch (T-197 (A)): events, seen mark, handoffs, last sample.

Everything lives in ``<management folder>/launchd-watch/`` (0700): isolated runs can neither write
nor read the management folder, so code inside a run cannot forge, erase or read this record.

- ``events.json``: the event record (``domain.launchd_events``), changed only under its lock with
  an atomic replace. A file that does not read back is moved aside (newest three kept) and a new
  record starts with a new random ``epoch`` and a ``record_reset`` notice.
- ``seen.json``: ``{"epoch", "through"}``, the last number the user marked seen; only grows, and a
  different epoch means nothing was seen (a reset record never hides new events below an old mark).
- ``handoff/<pid>-<8 hex>.json`` (head, at most 64 KiB) and ``.values.json`` (body, at most 4 MiB):
  a short CLI process hands its grace period and its unsaved events to the app. The body is
  written first and the head carries its hash. Any process adding events collects the pending
  events of a head whose process is gone, or that is an hour past its grace, reading heads only.
- ``last.json``: the last good sample any process kept, compared at the next baseline to record
  changes made while nobody watched; replaced only by a newer sample.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import secrets
import time
from collections.abc import Callable
from dataclasses import replace
from pathlib import Path
from typing import Any, cast

from agent_dev.core.io import (
    UnsafeFile,
    atomic_json,
    locked,
    private_directory,
    read_regular_file,
    replace_file,
)
from agent_dev.domain import launchd_events as events_rules
from agent_dev.domain.launchd_overrides import (
    MAX_COMPACT,
    Event,
    View,
    compact,
    expand,
    label_id,
    moment,
    outside,
)
from agent_dev.storage.process_registry import GONE, is_process_alive, start_identity

FOLDER = "launchd-watch"
LOCK_WAIT = 1.0
RECORD_LIMIT = 2 * 1024 * 1024
SEEN_LIMIT = 4096
HEAD_LIMIT = 64 * 1024
PENDING_MOST = 50
COLLECT_MOST = 100  # new handoffs taken by one ``add`` (``collected`` keeps 200 marks)
STALE_MARKER = 3600.0
STALE_TEMP = 3600.0
KEEP_CORRUPT = 3
MARKER = re.compile(r"[0-9]{1,10}-[0-9a-f]{8}")
SHA256 = re.compile(r"[0-9a-f]{64}")
START = re.compile(r"[\x21-\x7e]{1,128}")  # a process start identity: printable ASCII


PID_MOST = 2**31 - 1
FUTURE = 86_400.0  # a kept sample dated further ahead than this is treated as damaged
TOO_LARGE_DIGEST = label_id(b"last_too_large")  # a fixed digest: the status stays one event


def _alive(pid: int, start: str | None) -> bool:
    try:
        if not is_process_alive(pid):
            return False
        if start is None:
            return True
        now = start_identity(pid)
    except (OSError, OverflowError, ValueError):
        return False
    return now is None or (now != GONE and now == start)


def canonical(value: object) -> str:
    """A hash of the JSON value (ASCII form: a lone surrogate JSON accepted never breaks it)."""
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(",", ":")).encode("ascii")).hexdigest()


def _read(path: Path, limit: int) -> object:
    """JSON from a plain file; FileNotFoundError when there is none, ValueError when unusable."""
    try:
        data = read_regular_file(path, limit)
    except UnsafeFile as exc:
        raise ValueError(str(exc)) from None
    try:
        return json.loads(data.decode("utf-8"))
    except RecursionError:
        raise ValueError("nested too deeply") from None  # as damaged as any other unreadable JSON


class NewerRecord(Exception):
    """The record was written by a newer DevRoster: leave it alone (do not reset it)."""


class Store:
    """One ``launchd-watch`` folder. Every method may raise ``OSError`` or ``DomainError`` (a link
    where a private file or folder should be); the caller logs once and carries on."""

    def __init__(self, folder: Path, *, alive: Callable[[int, str | None], bool] = _alive,
                 clock: Callable[[], float] = time.time, token: Callable[[], str] = lambda: secrets.token_hex(8)):
        self.folder, self.alive, self.clock, self.token = Path(folder), alive, clock, token
        self.events_path = self.folder / "events.json"
        self.seen_path = self.folder / "seen.json"
        self.last_path = self.folder / "last.json"
        self.handoff = self.folder / "handoff"
        # One lock for writing, settling and removing handoffs, across processes (review 2 P2-6).
        self.handoff_lock = self.folder / "handoff-files"
        self._cache: tuple[tuple[int, ...], tuple[dict[str, Any] | None, int]] | None = None

    # --- events ---------------------------------------------------------------------------------

    def add(self, incoming: list[Event], own: str | None = None) -> list[Event] | None:
        """Merge events (and the pending events of dead handoffs) into the record. Returns the
        notices numbered here, or ``None`` when the lock was busy (try again later). Raises
        ``NewerRecord`` when the record is a newer DevRoster's (or too large to tell): nothing was
        saved, and the file is left alone.

        ``own``: the caller's handoff. When ``incoming`` holds every pending event it hands over,
        the same write marks it collected, so stopping before clearing it never adds them again."""
        private_directory(self.folder)
        now = self.clock()
        incoming = [event for event in map(events_rules.clean_new, incoming) if event is not None]
        try:
            with locked(self.events_path, timeout=LOCK_WAIT, plain=True):
                record, notes = self._load(now)
                through = self._through(record["epoch"], record["next_seq"] - 1)
                collected, pending, marks = self._collect(now, record["collected"])
                numbered = events_rules.merge(record, [*notes, *incoming, *pending], through, now)
                mark = self._own_mark(own, incoming) if own else None
                if mark and mark not in marks and len(marks) < events_rules.COLLECTED_MOST:
                    marks.append(mark)
                record["collected"] = marks  # kept until their handoff is settled: never added twice
                numbered += events_rules.trim(record, through, now)
                atomic_json(self.events_path, record, indent=None)
                for name, generation, until in collected:
                    self._settle(name, generation, until, now)
                self._sweep(now)
                return numbered
        except TimeoutError:
            return None

    def _load(self, now: float) -> tuple[dict[str, Any], list[Event]]:
        try:
            data = _read(self.events_path, RECORD_LIMIT)
        except FileNotFoundError:
            return events_rules.empty(self.token()), []
        except ValueError:
            if _oversize(self.events_path, RECORD_LIMIT):
                raise NewerRecord from None  # too large to tell its version: left alone (doctor warns)
            data = None
        if isinstance(data, dict):
            version = cast("dict[str, object]", data).get("version")
            if isinstance(version, int) and not isinstance(version, bool) and version > events_rules.VERSION:
                raise NewerRecord
        record, dropped = events_rules.check_record(data)
        if record is None or events_rules.worn(record):
            self._set_aside(now)
            return events_rules.empty(self.token()), [_note("record_reset", now)]
        return record, [_note("record_partial", now, {"dropped": dropped})] if dropped else []

    def _set_aside(self, now: float) -> None:
        replace_file(self.events_path, self.folder / f"events.corrupt-{int(now * 1000)}.json")
        kept = sorted(self.folder.glob("events.corrupt-*.json"))
        for old in kept[:-KEEP_CORRUPT]:
            old.unlink(missing_ok=True)

    def _through(self, epoch: str, most: int) -> int:
        """The seen mark; 0 when it is for another epoch or past the last number (damaged)."""
        try:
            data = _read(self.seen_path, SEEN_LIMIT)
        except (FileNotFoundError, ValueError):
            return 0
        if not isinstance(data, dict) or data.get("epoch") != epoch:
            return 0
        through = data.get("through")
        return through if isinstance(through, int) and not isinstance(through, bool) and 0 <= through <= most else 0

    def record(self) -> dict[str, Any] | None:
        """The record as stored, or ``None`` when there is none or it does not read back."""
        try:
            return events_rules.check_record(_read(self.events_path, RECORD_LIMIT))[0]
        except (FileNotFoundError, ValueError):
            return None

    def unseen(self) -> tuple[str, list[Event]]:
        """``(epoch, notices not marked seen)``. The files' reads are cached while neither changes;
        the 30 days (notices then leave the list) are applied at each call, with the clock
        ``mark_seen`` uses (review b-3)."""
        # Read again each hour too, and after a refused mark (a file changed in place, its stamp the same).
        key = (*_stamp(self.events_path), *_stamp(self.seen_path), int(self.clock() // 3600))
        cached = self._cache  # read once: another thread may replace it meanwhile
        if cached is None or cached[0] != key:
            record = self.record()
            cached = (key, (record, 0 if record is None else self._through(record["epoch"], record["next_seq"] - 1)))
            self._cache = cached
        record, through = cached[1]
        return ("", []) if record is None else (record["epoch"], events_rules.unseen(record, through, self.clock()))

    def mark_seen(self, epoch: str, through: int, limit: Callable[[list[Event]], int | None] | None = None) -> bool:
        """Mark numbers up to ``through`` seen; only grows. False when ``epoch`` is not current.
        ``limit`` gets the notices not seen, read under the lock: the highest number it lets be
        marked, or ``None`` (False here) when they are no longer the ones the caller showed."""
        private_directory(self.folder)
        # Under the record's lock too: an ``add`` between reading the mark and saving would merge a
        # new observation into an event just marked seen, without a new number (review 3).
        with locked(self.events_path, timeout=LOCK_WAIT, plain=True), \
                locked(self.seen_path, timeout=LOCK_WAIT, plain=True):
            record = self.record()
            if record is None and os.path.lexists(self.events_path):
                raise ValueError("the record does not read back")  # damaged: not a new epoch
            if record is None or record["epoch"] != epoch:
                self._cache = None
                return False
            most = record["next_seq"] - 1
            marked = self._through(epoch, most)
            cap = most if limit is None else limit(events_rules.unseen(record, marked, self.clock()))
            if cap is None:
                self._cache = None  # the screen reads the files again for its new list
                return False
            through = min(through, most, cap)
            atomic_json(self.seen_path, {"epoch": epoch, "through": max(marked, through)}, indent=None)
        return True

    # --- handoff markers ------------------------------------------------------------------------

    def write_marker(self, name: str, head: dict[str, Any], body: dict[str, Any] | None) -> None:
        """Write a handoff: the body first, then the head with the body's hash."""
        if not MARKER.fullmatch(name):
            raise ValueError("marker name")
        private_directory(self.handoff)
        pending = events_rules.fold([event for event in map(events_rules.clean_new, head.get("pending", []))
                                     if event is not None])
        # When it must be cut, confirmed changes are kept longest (planted names cannot push them out).
        pending.sort(key=lambda event: event.get("type") == "change" and bool(event.get("verified")))
        head = {**head, "pending": pending[-PENDING_MOST:]}
        fits = body is not None and events_rules.size(body) <= MAX_COMPACT
        head.update(body_sha256=canonical(body) if fits else "", too_large=body is not None and not fits)
        while head["pending"] and events_rules.size(head) > HEAD_LIMIT:
            head["pending"] = head["pending"][1:]
        with locked(self.handoff_lock, timeout=LOCK_WAIT, plain=True):
            if fits:
                atomic_json(self.handoff / f"{name}.values.json", body, indent=None)
            else:
                (self.handoff / f"{name}.values.json").unlink(missing_ok=True)
            atomic_json(self.handoff / f"{name}.json", head, indent=None)

    def remove_marker(self, name: str) -> None:
        with locked(self.handoff_lock, timeout=LOCK_WAIT, plain=True):
            self._unlink_marker(name)

    def _unlink_marker(self, name: str) -> None:
        if self.handoff.is_symlink():
            return  # never removes through a linked folder
        for path in (self.handoff / f"{name}.json", self.handoff / f"{name}.values.json"):
            path.unlink(missing_ok=True)

    def _remove_if_invalid(self, name: str) -> None:
        """Remove a head that does not fit, read again under the lock: a writer may have just
        replaced it with a good one."""
        with locked(self.handoff_lock, timeout=LOCK_WAIT, plain=True):
            try:
                head = _read(self.handoff / f"{name}.json", HEAD_LIMIT)
            except FileNotFoundError:
                return
            except ValueError:
                if _oversize(self.handoff / f"{name}.json", HEAD_LIMIT):
                    return  # too large to tell its version: left alone
                head = None
            if not _head(head) and not (isinstance(head, dict) and _newer(cast("dict[str, object]", head))):
                self._unlink_marker(name)

    def markers(self) -> list[tuple[str, dict[str, Any]]]:
        """Valid heads, by name. A head that does not fit is removed with its body."""
        return self._scan()[0]

    def _scan(self) -> tuple[list[tuple[str, dict[str, Any]]], set[str] | None]:
        """Valid heads, and the names that are there but could not be judged now (unreadable,
        too large, a newer version); ``None`` for those when the folder itself was not listed."""
        found: list[tuple[str, dict[str, Any]]] = []
        unjudged: set[str] = set()
        if self.handoff.is_symlink():
            return [], None  # never listed or cleaned through a link
        try:  # iterdir reports a listing error (glob may swallow it and look empty)
            paths = sorted(path for path in self.handoff.iterdir() if path.suffix == ".json")
        except FileNotFoundError:
            return [], set()  # no folder: no handoff is left
        except OSError:
            return [], None
        for path in paths:
            if path.name.endswith(".values.json") or not MARKER.fullmatch(path.stem):
                continue
            try:
                head = _read(path, HEAD_LIMIT)
            except ValueError:
                if _oversize(path, HEAD_LIMIT):
                    unjudged.add(path.stem)
                    continue  # too large to tell its version: left alone
                head = None
            except FileNotFoundError:
                continue  # gone meanwhile
            except OSError:
                unjudged.add(path.stem)
                continue  # unreadable now: one file never stops the others
            if isinstance(head, dict) and _newer(cast("dict[str, object]", head)):
                unjudged.add(path.stem)
                continue  # a newer DevRoster's handoff: not ours to judge or remove
            if _head(head):
                checked = _head_only(cast("dict[str, Any]", head))
                now = self.clock()
                if max(checked["until"], checked["at"]) > now + FUTURE:
                    # Written under a clock far ahead (or damaged): its grace is over long ago, so
                    # it is collected and removed instead of being followed for years.
                    checked["until"] = now - 2 * STALE_MARKER
                found.append((path.stem, checked))
                continue
            try:
                self._remove_if_invalid(path.stem)
            except OSError:
                continue
        return found, unjudged

    def body(self, name: str, head: dict[str, Any]) -> dict[str, Any] | None:
        """The sample a head hands over, if its body is there and matches the head's hash."""
        if head.get("too_large") or not head.get("body_sha256") or self.handoff.is_symlink():
            return None
        try:
            data = _read(self.handoff / f"{name}.values.json", MAX_COMPACT)
        except (FileNotFoundError, ValueError):
            return None
        if canonical(data) != head["body_sha256"] or expand(data) is None:
            return None
        return cast("dict[str, Any]", data)

    def _own_mark(self, name: str, incoming: list[Event]) -> str | None:
        if not MARKER.fullmatch(name) or self.handoff.is_symlink():
            return None
        try:
            head = _read(self.handoff / f"{name}.json", HEAD_LIMIT)
        except (OSError, ValueError):
            return None
        if not _head(head):
            return None
        pending = cast("dict[str, Any]", head)["pending"]
        given = {canonical(event) for event in [*incoming, *events_rules.fold(incoming)]}  # as write_marker stores them
        if not pending or not all(canonical(event) in given for event in pending):
            return None
        return f"{name}:{canonical(pending)[:16]}"

    def _collect(self, now: float, done: list[str]) -> tuple[list[tuple[str, float, float]], list[Event], list[str]]:
        """Pending events of handoffs whose process is gone, or that are an hour past their grace.

        A gone process's handoff is the normal case (a short CLI command wrote it and ended), so
        before its grace ends only its pending events are taken; the head stays for the app.
        Returns the handoffs to settle, their pending events, and the marks to keep: a handoff's
        mark stays while the handoff is there (``done`` taken earlier is not taken again), and
        no new handoff is taken once the marks would not fit."""
        listed, unjudged = self._scan()
        heads = [(name, head, f"{name}:{canonical(head['pending'])[:16]}") for name, head in listed]
        current = {mark for *_, mark in heads}
        # A mark leaves only when its head is seen settled, rewritten or gone; while a head (or the
        # folder) cannot be read now, its mark stays.
        kept = [mark for mark in done
                if mark in current or unjudged is None or mark.split(":", 1)[0] in unjudged]
        room = min(COLLECT_MOST, events_rules.COLLECTED_MOST - 1 - len(kept))  # one left for the caller's own
        names: list[tuple[str, float, float]] = []
        pending: list[Event] = []
        for name, head, mark in heads:
            stale = head["until"] + STALE_MARKER < now
            if not stale and self.alive(head["pid"], head.get("start")):
                continue
            if not (head["pending"] or stale or head["until"] < now):
                continue
            if mark in kept:
                names.append((name, head["generation"], head["until"]))  # taken before: settle again
            elif room > 0:
                room -= 1
                kept.append(mark)
                names.append((name, head["generation"], head["until"]))
                pending += [event for event in map(events_rules.clean_new, head["pending"]) if event is not None]
        return names, pending, kept

    def _settle(self, name: str, generation: float, until: float, now: float) -> None:
        """After its pending events are saved: remove a handoff whose grace is over, or keep it
        with no pending events. Left alone when its process wrote a newer one meanwhile."""
        path = self.handoff / f"{name}.json"
        try:
            with locked(self.handoff_lock, timeout=LOCK_WAIT, plain=True):  # no new head slips in between
                try:
                    head = _read(path, HEAD_LIMIT)
                except ValueError:
                    return
                if not _head(head) or cast("dict[str, Any]", head)["generation"] != generation:
                    return
                if until < now:
                    self._unlink_marker(name)
                else:  # only the checked fields are written back
                    atomic_json(path, {**_head_only(cast("dict[str, Any]", head)), "pending": []}, indent=None)
        except OSError:
            return

    # --- the last kept sample -------------------------------------------------------------------

    def read_last(self) -> tuple[float, dict[str, Any]] | None:
        try:
            data = _read(self.last_path, MAX_COMPACT + HEAD_LIMIT)
        except (FileNotFoundError, ValueError):
            return None
        if not isinstance(data, dict):
            return None
        kept = cast("dict[str, Any]", data)
        views = expand(kept.get("views")) if kept.get("version") == 1 and moment(kept.get("at")) else None
        if views is None or any(view.at > kept["at"] for view in views.values()):
            return None  # a view dated after its own sample is damage: it must not block newer views
        if kept["at"] > self.clock() + FUTURE:
            return None  # dated far ahead (a wrong clock or damage): it must not block replacing it
        return float(kept["at"]), kept["views"]

    def swap_last(self, views: dict[str, Any], at: float,
                  first: dict[str, Any] | None = None) -> tuple[bool, dict[str, Any] | None]:
        """``advance`` for a caller that only needs to know whether ``views`` was kept, and the
        kept sample it was compared with (``None`` when there was none, it was refused before
        being read, or the lock was busy). ``False`` covers a refusal, a busy record and a sample
        too large to keep alike; notices it numbered stay unseen in the record. Raises
        ``NewerRecord`` like ``add``."""
        _, old, kept = self._move(views, at, first)
        return kept, old[1] if old else None

    def advance(self, views: dict[str, Any], at: float, first: dict[str, Any] | None = None) -> list[Event] | None:
        """Move the kept sample forward to ``views``. Changes between each domain's kept view and
        the caller's first view of that domain (``first``: each domain's first good view of the
        caller's chain; a domain it lacks, or all when omitted, is taken from ``views``) are saved
        first: that is the time nobody watched. Changes after ``first`` are the caller's own
        events and must be saved before it calls this (they are not compared here). Only then is
        ``views`` kept, so a stop or a busy record in between never loses them (they are compared
        again next time). A sample too large to keep is still compared, the kept one stays, and a
        ``last_too_large`` status is recorded (one event, however often). Returns the notices
        numbered (``[]`` also when refused: a newer kept sample, a bad time, a ``first`` later
        than ``views``), or ``None`` when the record or its lock was busy (nothing moved). Raises
        ``NewerRecord`` like ``add``."""
        return self._move(views, at, first)[0]

    def _move(self, views: dict[str, Any], at: float, first: dict[str, Any] | None) -> tuple[
            list[Event] | None, tuple[float, dict[str, Any]] | None, bool]:
        private_directory(self.folder)
        try:
            with locked(self.last_path, timeout=LOCK_WAIT, plain=True):
                return self._moved(views, at, first)
        except TimeoutError:
            return None, None, False  # another process is moving it: busy, like a busy record

    def _moved(self, views: dict[str, Any], at: float, first: dict[str, Any] | None) -> tuple[
            list[Event] | None, tuple[float, dict[str, Any]] | None, bool]:
        old, merged, valid = self._next_last(views, at)
        fresh = expand(views)
        given = expand(first) if first else {}
        if not valid or fresh is None or given is None or any(
                name not in fresh or view.at > fresh[name].at for name, view in given.items()):
            return [], old, False  # refused (a newer kept sample, a bad time or first): nothing compared
        seen = {name: given.get(name, view) for name, view in fresh.items()}
        before = expand(old[1]) if old else None
        # Compared and saved even when the kept sample cannot move (too large).
        events = outside(before, seen, at, old[0] if old else None) if before and seen else []
        if merged is None:
            events.append({**_note("last_too_large", at), "digest": TOO_LARGE_DIGEST})  # one event
        numbered = self.add(events) if events else []
        if numbered is None:
            return None, old, False
        if merged is None:
            return numbered, old, False
        atomic_json(self.last_path, {"version": 1, "at": at, "views": merged}, indent=None)
        return numbered, old, True

    def _next_last(self, views: dict[str, Any], at: float) -> tuple[
            tuple[float, dict[str, Any]] | None, dict[str, Any] | None, bool]:
        """The kept sample, what replaces it (``None`` when it is not replaced), and whether
        ``views`` passed the checks (only its merged size may have kept it out). Under the lock."""
        if self._newer_last():
            return None, None, False  # a newer DevRoster's sample: not ours to replace
        old = self.read_last()
        if old is not None and old[0] >= at:
            return None, None, False  # only a strictly newer sample replaces it
        fresh = expand(views)
        if not moment(at) or at > self.clock() + FUTURE or fresh is None or any(view.at > at for view in fresh.values()):
            return old, None, False  # read back it would count as damage: never written or compared
        # Per domain the newest view wins (expanded first: a stored "user": "gui" means a copy of
        # the GUI view of that sample, never of a later one); a domain this sample could not read
        # keeps its last good view with that view's own time.
        kept = (expand(old[1]) if old else None) or {}
        merged = compact({name: _newest(kept.get(name), fresh.get(name)) for name in (*kept, *fresh)})
        # Too large together: the kept sample stays (no domain's view is dropped; ``advance`` still
        # saves the changes it compared).
        return old, (merged if events_rules.size(merged) <= MAX_COMPACT else None), True

    def _newer_last(self) -> bool:
        """A newer DevRoster's sample, or one too large to tell: either way not replaced."""
        try:
            data = _read(self.last_path, MAX_COMPACT + HEAD_LIMIT)
        except FileNotFoundError:
            return False
        except ValueError:
            try:
                return self.last_path.lstat().st_size > MAX_COMPACT + HEAD_LIMIT
            except OSError:
                return False
        return isinstance(data, dict) and _newer(cast("dict[str, object]", data))

    # --- housekeeping ---------------------------------------------------------------------------

    def _sweep(self, now: float) -> None:
        """Remove temporary files an interrupted save left behind (older than an hour)."""
        for folder in (self.folder, self.handoff):
            if folder.is_symlink():
                continue  # never cleaned through a link
            try:
                leftovers = list(folder.glob(".setup-*.tmp"))
            except OSError:
                continue
            for path in leftovers:
                try:
                    if path.lstat().st_mtime < now - STALE_TEMP:
                        path.unlink()
                except OSError:
                    continue


def _newest(kept: View | None, fresh: View | None) -> View:
    """The later of two views of one domain; the same observation keeps a failure either noted."""
    if kept is None or fresh is None:
        return cast(View, kept or fresh)
    if kept.at == fresh.at:
        return replace(fresh, gap=kept.gap or fresh.gap)
    return fresh if fresh.at > kept.at else kept


def _oversize(path: Path, limit: int) -> bool:
    try:
        return path.lstat().st_size > limit
    except OSError:
        return False


def _note(status: str, now: float, counts: dict[str, int] | None = None) -> Event:
    return {"type": "status", "grade": "record", "status": status, "reason": "", "digest": "",
            "counts": counts or {}, "domains": [], "first": now, "last": now}


def _stamp(path: Path) -> tuple[int, int, int]:
    """Raises other errors than a missing file (a file where the folder should be): a failed read."""
    try:
        info = path.lstat()
    except FileNotFoundError:
        return (0, 0, -1)
    return (info.st_ino, info.st_mtime_ns, info.st_size)


def _newer(value: dict[str, object]) -> bool:
    version = value.get("version")
    return isinstance(version, int) and not isinstance(version, bool) and version > 1


def _head(value: object) -> bool:
    if not isinstance(value, dict):
        return False
    pid, start, pending = value.get("pid"), value.get("start"), value.get("pending")
    return (value.get("version") == 1 and isinstance(pid, int) and not isinstance(pid, bool) and 0 < pid <= PID_MOST
            and (start is None or (isinstance(start, str) and bool(START.fullmatch(start)))) and moment(value.get("until"))
            and moment(value.get("at")) and moment(value.get("generation"))
            and isinstance(kinds := value.get("kinds"), list) and len(cast("list[object]", kinds)) <= len(events_rules.KINDS)
            and all(kind in events_rules.KINDS for kind in cast("list[object]", kinds)) and isinstance(pending, list) and len(pending) <= PENDING_MOST
            and isinstance(sha := value.get("body_sha256"), str) and (sha == "" or bool(SHA256.fullmatch(sha)))
            and isinstance(value.get("too_large"), bool))


HEAD_FIELDS = ("version", "pid", "start", "generation", "until", "at", "kinds", "pending", "body_sha256", "too_large")


def _head_only(head: dict[str, Any]) -> dict[str, Any]:
    return {key: head[key] for key in HEAD_FIELDS if key in head}
