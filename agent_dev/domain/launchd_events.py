"""The launchd override event record: merging observers, checking a read file, keeping it small (T-197 (A)).

Several processes watch at once (the app, a CLI command, a check server), so the same change is
often seen two or three times. ``merge`` folds an observation into the record kept in
``launchd-watch/events.json`` (P7 of the plan):

- a change (and an ambiguous-name, malformed-line or flood event) merges into the stored event with
  the same key whose observed interval overlaps most, within a day; the interval becomes the
  intersection, since the change happened inside both. Observations across time nobody watched
  (phase ``outside``) and watched ones never merge with each other, and an outside one is never
  dropped because a watched one looks like it (every such rule could be steered past a real
  disable): a change both a watcher and a later baseline saw is kept twice, on the safe side;
- a status event with a digest merges with the same digest whenever it was seen (an unremovable
  planted line is reported once); one without a digest merges when it continues within 10 minutes;
- a merge that raises the grade, or brings a notice to an event the user already marked seen, gives
  the event a new number so it shows again: new information never hides behind "확인함".

``check_record`` reads the file back as untrusted (another process, an old version or a damaged
disk wrote it) and drops what does not fit; ``trim`` keeps the file bounded without dropping a
notice the user has not seen, unless the hard cap is reached, which leaves a notice of its own.
Pure: ``agent_dev.adapters.launchd_records`` holds the files and locks.
"""

from __future__ import annotations

import json
import re
from typing import Any, cast

from agent_dev.domain.launchd_overrides import (
    AMBIGUOUS_MOST,
    DISABLED,
    DOMAINS,
    ENABLED,
    FLOOD,
    ID_LENGTH,
    NONE,
    Event,
    event_key,
    moment,
    named,
)

VERSION = 1
DAY = 86_400.0
MERGE_WINDOW = DAY
STATUS_CONTINUES = 600.0
KEEP_SEEN = 200
KEEP_DAYS = 90
SHOW_DAYS = 30
HARD_COUNT = 2000
HARD_BYTES = 1_536 * 1024
INT_MOST = 2**53  # numbers and counts read back (a JSON integer of any length would pass otherwise)
TYPES = ("change", "ambiguous", "malformed", "flood", "status")
GRADES = ("notice", "record")
VALUES = (ENABLED, DISABLED, NONE)
OUTSIDE = "outside"  # the phase of a comparison across time nobody watched
PHASES = ("running", "grace", "handoff", OUTSIDE)
KINDS = ("gate", "phase", "check", "hook", "scan", "preview", "mcp", "cli")
STATUSES = ("none", "one_side", "conflict", "partial", "unknown", "cross_check", "record_reset",
            "record_partial", "record_trimmed", "handoff_too_large", "last_too_large", "switch_off")
REASONS = ("", "exec", "timeout", "frame", "too_large", "malformed", "ambiguous")
COUNTS = ("malformed", "ambiguous", "lines", "dropped", "trimmed", "mismatched", "warned")  # status count names
REPEATING = ("none", "one_side")  # statuses a flaky launchctl can repeat: one notice a day
_ID = re.compile(f"[0-9a-f]{{{ID_LENGTH}}}")
_EPOCH = re.compile(r"[0-9a-f]{16}")
# Handoffs whose pending events are already in the record (``<marker>:<16 hex of their hash>``),
# so a crash between saving the record and settling the handoff never adds them twice.
_COLLECTED = re.compile(r"[0-9]{1,10}-[0-9a-f]{8}:[0-9a-f]{16}")
COLLECTED_MOST = 200
TRIM_ROOM = 512  # bytes kept free under the hard cap: the trim note's own numbers grow
MAX_LIST = AMBIGUOUS_MOST
OBSERVED_MOST = 8  # newest observation ids an event keeps: one already merged is never merged again,
# and a recheck finds its own change by one
SEQ_MOST = 2**52  # a record numbered past this starts a new epoch (it stays far under INT_MOST)
_COMMON = ("type", "grade", "seq", "domains")
_SPAN = ("from", "to", "gap", "phase", "kinds", "observers", "recorded")
# The only fields read back: anything else is dropped at the boundary (it is never written back).
FIELDS: dict[str, tuple[str, ...]] = {
    "status": (*_COMMON, "status", "reason", "digest", "counts", "first", "last", "observed"),
    "change": (*_COMMON, *_SPAN, "label_id", "label", "before", "after", "verified", "plist_read", "ambiguous",
               "resolved", "warn", "before_confirmed", "superseded", "observed"),
    "ambiguous": (*_COMMON, *_SPAN, "label_id", "label", "values_before", "values_after", "plist_value", "observed"),
    "malformed": (*_COMMON, *_SPAN, "count", "digest", "observed"),
    "flood": (*_COMMON, *_SPAN, "count", "label_ids", "known", "digest", "warn", "observed"),
}
INCOMING = ("obs", "recheck")  # only on observations not yet merged


def empty(epoch: str) -> dict[str, Any]:
    return {"version": VERSION, "epoch": epoch, "next_seq": 1, "events": [], "collected": []}


def _overlap(one: Event, two: Event) -> float:
    return min(one["to"], two["to"]) - max(one["from"], two["from"])


def _number(record: dict[str, Any], event: Event) -> None:
    event["seq"] = record["next_seq"]
    record["next_seq"] += 1


def _recent(old: Event, now: float) -> bool:
    """Within the last day; one dated ahead by more than a day (a wrong clock) never holds back
    later notices."""
    return now - DAY <= old["first"] <= now + DAY


def merge(record: dict[str, Any], incoming: list[Event], through: int, now: float) -> list[Event]:
    """Fold observations into ``record`` (changed in place). Returns the notice events that got a
    new number here: the ones this process should report. Work is linear in the record size."""
    index: dict[tuple[str, ...], list[Event]] = {}
    for old in record["events"]:
        index.setdefault(event_key(old), []).append(old)
    numbered: list[Event] = []
    for raw in incoming:
        event = dict(raw)
        recheck = bool(event.pop("recheck", False))
        obs = event.pop("obs", None)
        same = index.get(event_key(event), [])
        if recheck:
            # Only the stored change this very observation went into (never a later one that
            # merely overlaps); gone or unknown means nothing to correct.
            target = next((old for old in same if obs and obs in old.get("observed", ())), None)
            if target is not None:
                target["verified"] = True
            continue
        merged = next((old for old in same if obs and obs in old.get("observed", ())), None)
        if merged is not None:
            # This very observation is already in (its writer stopped before clearing it): no new
            # number or observer; only a confirmation it gained since (a folded recheck) is kept.
            if merged["type"] == "change" and event.get("verified"):
                merged["verified"] = True
            continue
        if event["type"] == "status":
            target = _status_target(same, event)
        else:  # outside and watched observations stay apart (neither rewrites the other's facts)
            outside = event.get("phase") == OUTSIDE
            target = _target([old for old in same if (old.get("phase") == OUTSIDE) == outside], event, now)
        if target is None:
            if event["type"] == "status" and event["status"] in REPEATING and event["grade"] == "notice" and any(
                _recent(old, now) for old in same
            ):
                event["grade"] = "record"  # a flaky launchctl: one notice a day for the same reason
            if event["type"] != "status":
                event["recorded"], event["observers"] = now, 1
            event["observed"] = [obs] if obs else []
            _number(record, event)
            record["events"].append(event)
            index.setdefault(event_key(event), []).append(event)
            if event["grade"] == "notice":
                numbered.append(event)
            continue
        if obs:
            target["observed"] = [*target.get("observed", []), obs][-OBSERVED_MOST:]
        raised = target["grade"] == "record" and event["grade"] == "notice"
        if event["type"] == "status" and event["status"] in REPEATING:
            raised = raised and not any(old is not target and old["grade"] == "notice" and _recent(old, now)
                                        for old in same)
        if event["type"] == "status":
            # Each status event is a new occurrence (the chain reports one per stretch): one the
            # user already saw comes back with a new number, except a flaky launchctl's (daily).
            again = (target["seq"] <= through and event["grade"] == "notice" and target["grade"] == "notice"
                     and event["status"] not in REPEATING)
            target["last"] = max(target["last"], event["last"])
            target["domains"] = sorted({*target["domains"], *event["domains"]})  # a digest merges across domains
            target["grade"] = "notice" if raised else target["grade"]
            if (raised or again) and not target.get("digest"):
                _number(record, target)
                numbered.append(target)
            continue
        seen = target["seq"] <= through and event["grade"] == "notice"
        target["from"], target["to"] = max(target["from"], event["from"]), min(target["to"], event["to"])
        target["kinds"] = sorted({*target["kinds"], *event["kinds"]})
        target["domains"] = sorted({*target["domains"], *event["domains"]})
        target["observers"] = target["observers"] + 1
        target["gap"] = target["gap"] or event["gap"]
        target["verified"] = bool(target.get("verified") or event.get("verified"))
        # Ambiguous in any observation stays ambiguous; a confirmed "before" must hold in all (no command otherwise).
        target["ambiguous"] = bool(target.get("ambiguous") or event.get("ambiguous"))
        target["before_confirmed"] = bool(target.get("before_confirmed") and event.get("before_confirmed"))
        target["warn"] = bool(target.get("warn") or event.get("warn"))
        if target.get("label") is None and event.get("label"):
            target["label"] = event["label"]
        if raised:
            target["grade"], target["phase"] = "notice", event["phase"]
        if raised or seen:
            _number(record, target)
            numbered.append(target)
    _mark_superseded(record["events"])
    return numbered


def _target(same: list[Event], event: Event, now: float) -> Event | None:
    event["from"] = min(event["from"], event["to"])  # the wall clock went back
    best: Event | None = None
    for old in same:
        if old["type"] == "status" or old.get("recorded", 0) < now - MERGE_WINDOW:
            continue
        if _overlap(old, event) >= 0 and (best is None or _overlap(old, event) > _overlap(best, event)):
            best = old
    return best


def _status_target(same: list[Event], event: Event) -> Event | None:
    for old in reversed(same):  # every stored one: a late handoff may have stored an older one last
        if old["type"] != "status":
            continue
        # Within ten minutes on either side.
        if event.get("digest") or (old["last"] >= event["first"] - STATUS_CONTINUES
                                   and event["last"] >= old["first"] - STATUS_CONTINUES):
            return old
    return None


def unseen(record: dict[str, Any], through: int, now: float) -> list[Event]:
    """Notices not marked seen, from the last 30 days, oldest number first. A change the record
    holds a later change of (``later``) comes as a copy marked ``later``: its revert command would
    undo that one too (review b-16)."""
    def when(event: Event) -> float:
        return event["last"] if event["type"] == "status" else event["recorded"]

    found = [event for event in record["events"]
             if event["grade"] == "notice" and event["seq"] > through and when(event) >= now - SHOW_DAYS * DAY]
    later = _superseded(record["events"])
    marked = [{**event, "later": True} if event["type"] == "change" and (event.get("superseded") or id(event) in later)
              else event for event in found]
    return sorted(marked, key=lambda event: event["seq"])


WIDE = ("record_trimmed", "record_partial", "record_reset")  # events cut, or dropped as unreadable
_OTHER = "other"  # an ambiguous or summed-up observation of a name: never a copy of a change


def _superseded(events: list[Event]) -> set[int]:
    """``id``s of the change events the record holds a later change of the same name of (review b-16):
    another observation of the name ending after the change began — not a copy of it (same values,
    overlapping times: watched and outside observations are kept apart, review b-17) — or, after it
    began, a summary whose names were cut or a record cut or dropped as unreadable (b-18, b-19).
    One pass by name (review b-19: the pairwise check grew with the square of the events)."""
    wide = float("-inf")
    ends: dict[str, dict[object, float]] = {}  # name -> values (or _OTHER) -> latest end
    starts: dict[tuple[str, object], list[tuple[float, int]]] = {}  # name, values -> two latest starts
    for event in events:
        if event["type"] == "status":
            if event["status"] in WIDE:
                wide = max(wide, event["last"])
            continue
        if event["type"] == "flood":
            keys, values = list(event["label_ids"]), _OTHER
            if event["count"] > len(event["label_ids"]):
                wide = max(wide, event["to"])
        elif event["type"] in ("change", "ambiguous"):
            keys = [event["label_id"]]
            values = (event["before"], event["after"]) if event["type"] == "change" else _OTHER
        else:
            continue
        for key in keys:
            by_values = ends.setdefault(key, {})
            by_values[values] = max(by_values.get(values, float("-inf")), event["to"])
            if values != _OTHER:
                top = starts.setdefault((key, values), [])
                top.append((event["from"], id(event)))
                top.sort(reverse=True)
                del top[2:]
    found: set[int] = set()
    for event in events:
        if event["type"] != "change":
            continue
        key, values, start = event["label_id"], (event["before"], event["after"]), event["from"]
        other = any(end > start for kind, end in ends.get(key, {}).items() if kind != values)
        again = next((begin for begin, ident in starts.get((key, values), []) if ident != id(event)), None)
        if wide > start or other or (again is not None and again > event["to"]):
            found.add(id(event))
    return found


def _mark_superseded(events: list[Event]) -> None:
    """Keep ``superseded`` on the event: it stays when what showed it is cut or a merge narrows it,
    and when the event comes back with a new number (review b-19). Never cleared."""
    later = _superseded(events)
    for event in events:
        if id(event) in later:
            event["superseded"] = True


def size(value: object) -> int:
    """Bytes of the compact JSON form the record is stored in (``atomic_json(indent=None)``)."""
    return len(json.dumps(value, ensure_ascii=False, separators=(",", ":")).encode("utf-8")) + 1


def trim(record: dict[str, Any], through: int, now: float) -> list[Event]:
    """Keep seen and record-grade events to the newest 200 within 90 days; keep every unseen
    notice, and the newest 200 unwatched disables doctor warns about (``warn``). Should more such
    disables be cut for the count, or the whole stored file pass the hard cap (then the oldest
    go: seen and unwarned events first, then warned records, unseen notices last), say so in one
    ``record_trimmed`` notice that grows while it is not seen. Returns that notice when it was
    made here (a new number to report)."""
    def when(event: Event) -> float:
        return event["last"] if event["type"] == "status" else event["recorded"]

    _mark_superseded(record["events"])  # before anything is cut: the mark outlives what showed it
    events = sorted(record["events"], key=lambda event: event["seq"])
    # Unseen notices, and unwatched disables for doctor (``warn``), are not cut for room.
    warned = {event["seq"] for event in events if event.get("warn") and event["grade"] == "record"
              and when(event) >= now - KEEP_DAYS * DAY}
    warned = set(sorted(warned)[-KEEP_SEEN:])
    pinned = [event for event in events if (event["grade"] == "notice" and event["seq"] > through)
              or event["seq"] in warned]
    held = {event["seq"] for event in pinned}
    rest = [event for event in events if event["seq"] not in held and when(event) >= now - KEEP_DAYS * DAY][-KEEP_SEEN:]
    kept = sorted([*pinned, *rest], key=lambda event: event["seq"])
    record["events"] = kept
    total = size(record)
    staying = {event["seq"] for event in kept}
    # Warned disables past the newest 200 that the count (not age) cut: never dropped unsaid.
    lost = sum(1 for event in events if event.get("warn") and event["grade"] == "record"
               and when(event) >= now - KEEP_DAYS * DAY and event["seq"] not in staying)
    over = len(kept) > HARD_COUNT or total > HARD_BYTES
    if not over and not lost:
        return []
    made: list[Event] = []
    # An unseen one only: a seen one kept as a witness (b-17) must not grow unsaid (review b-18).
    note: Event | None = next(
        (event for event in pinned if event["type"] == "status" and event["status"] == "record_trimmed"
         and event["seq"] > through), None)
    if note is None:
        note = {"type": "status", "grade": "notice", "status": "record_trimmed", "reason": "", "digest": "",
                "counts": {"trimmed": 0}, "domains": [], "first": now, "last": now}
        _number(record, note)
        made.append(note)
        total += size(note)
    else:
        pinned.remove(note)
        note["last"] = now
    gone: set[int] = set()
    count = len(kept) + (note not in kept)
    over = over or count > HARD_COUNT or total > HARD_BYTES  # the notice itself may pass the cap
    # Seen and unwarned events go first (oldest first), then warned records, unseen notices last;
    # confirmed changes last of all: planted names can flood unconfirmed events, never confirmed ones.
    order = [*(event for event in kept if event["seq"] not in held),
             *sorted(pinned, key=lambda event: (event["grade"] == "notice",
                                                event["type"] == "change" and bool(event.get("verified")), event["seq"]))]
    warned = lost
    for event in order:
        if not over or (count <= HARD_COUNT and total <= HARD_BYTES - TRIM_ROOM):
            break
        gone.add(event["seq"])
        warned += bool(event.get("warn"))
        total -= size(event)
        count -= 1
    note["counts"]["trimmed"] = note["counts"].get("trimmed", 0) + len(gone) + lost
    if warned:
        note["counts"]["warned"] = note["counts"].get("warned", 0) + warned
    record["events"] = sorted([*(event for event in kept if event["seq"] not in gone and event is not note), note],
                              key=lambda event: event["seq"])
    _mark_superseded(record["events"])
    return made


# --- reading the file back -----------------------------------------------------------------------

def _num(value: object) -> bool:
    return moment(value)


def _int(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and 0 <= value <= INT_MOST


def _strs(value: object, allowed: tuple[str, ...], most: int = MAX_LIST) -> bool:
    return isinstance(value, list) and len(cast("list[object]", value)) <= most and all(
        item in allowed for item in cast("list[object]", value))


def _pos(value: object) -> bool:  # numbers start at 1 (0 is the "nothing seen" mark)
    return _int(value) and cast(int, value) >= 1


def _id(value: object) -> bool:
    return isinstance(value, str) and bool(_ID.fullmatch(value))


def _span(event: dict[str, object]) -> bool:
    return (_num(event.get("from")) and _num(event.get("to")) and isinstance(event.get("gap"), bool)
            and event.get("phase") in PHASES and _strs(event.get("kinds"), KINDS)
            and _int(event.get("observers")) and _num(event.get("recorded")))


def _fits(event: dict[str, object]) -> bool:
    kind = event.get("type")
    if kind not in TYPES or event.get("grade") not in GRADES or not _pos(event.get("seq")):
        return False
    if not _strs(event.get("domains"), DOMAINS, 2):
        return False
    observed = event.get("observed", [])
    if not (isinstance(observed, list) and len(cast("list[object]", observed)) <= OBSERVED_MOST
            and all(_id(item) for item in cast("list[object]", observed))):
        return False
    if kind != "status" and not event.get("domains"):
        return False  # a change belongs to the domains that saw it
    if kind == "status":
        counts = event.get("counts")
        return (event.get("status") in STATUSES and event.get("reason") in REASONS
                and (event.get("digest") == "" or _id(event.get("digest")))
                and isinstance(counts, dict) and len(cast("dict[object, object]", counts)) <= 4
                and all(k in COUNTS and _int(v) for k, v in cast("dict[object, object]", counts).items())
                and (event.get("status") != "record_trimmed" or "trimmed" in cast("dict[object, object]", counts))
                and _num(event.get("first")) and _num(event.get("last")))
    if not _span(event):
        return False
    if kind == "change":
        label = event.get("label")
        return (_id(event.get("label_id")) and event.get("before") in VALUES and event.get("after") in VALUES
                and (label is None or named(str(event.get("label_id")), label))
                and all(isinstance(event.get(flag, False), bool)
                        for flag in ("verified", "plist_read", "ambiguous", "resolved", "warn", "before_confirmed",
                                     "superseded")))
    if kind == "ambiguous":
        plist_value = event.get("plist_value")
        return (_id(event.get("label_id")) and event.get("label") is None
                and _strs(event.get("values_before"), (ENABLED, DISABLED)) and _strs(event.get("values_after"), (ENABLED, DISABLED))
                and (plist_value is None or plist_value in (ENABLED, DISABLED)))
    ids = event.get("label_ids", [])
    return (_int(event.get("count")) and isinstance(event.get("known", False), bool) and _id(event.get("digest")) and isinstance(ids, list)
            and isinstance(event.get("warn", False), bool)
            and len(cast("list[object]", ids)) <= FLOOD and all(_id(item) for item in cast("list[object]", ids)))


def _only(event: dict[str, object], extra: tuple[str, ...] = ()) -> dict[str, Any]:
    allowed = FIELDS.get(str(event.get("type")), ())
    return {key: value for key, value in event.items() if key in allowed or key in extra}


def clean_new(event: object) -> Event | None:
    """An event not yet numbered (one handed over by another process) in the stored shape, with
    only the known fields; ``None`` when it does not fit."""
    if not isinstance(event, dict):
        return None
    item = _only(cast("dict[str, object]", event), INCOMING)
    obs, recheck = item.get("obs"), item.get("recheck", False)
    if item.get("type") != "change" and recheck:
        return None
    if not (obs is None or _id(obs)) or not isinstance(recheck, bool):
        return None
    extra: dict[str, object] = {"seq": 1} if item.get("type") == "status" else {"seq": 1, "observers": 1, "recorded": 0.0}
    probe = {key: value for key, value in item.items() if key not in INCOMING}
    return item if _fits({**probe, **extra}) else None


def fold(events: list[Event]) -> list[Event]:
    """A recheck whose original observation is in the same list becomes that original, verified
    (so a cap never keeps the recheck and drops what it confirms). Returns new dicts."""
    out = [dict(event) for event in events]
    originals = {event["obs"]: event for event in out if event.get("obs") and not event.get("recheck")}
    kept: list[Event] = []
    for event in out:
        original = originals.get(event.get("obs") or "") if event.get("recheck") else None
        if original is not None:
            original["verified"] = True
            continue
        kept.append(event)
    return kept


def worn(record: dict[str, Any]) -> bool:
    """Numbered so far that it should start a new epoch (only a damaged record gets there)."""
    return record["next_seq"] > SEQ_MOST


def is_epoch(value: object) -> bool:
    """A record epoch's shape (what the screen may send back when it marks notices seen)."""
    return isinstance(value, str) and _EPOCH.fullmatch(value) is not None


def fits_new(event: object) -> bool:
    return clean_new(event) is not None


def check_record(data: object) -> tuple[dict[str, Any] | None, int]:
    """The record if its frame fits (events that do not fit are dropped and counted), else ``None``."""
    if not isinstance(data, dict):
        return None, 0
    top = cast("dict[str, object]", data)
    epoch, next_seq, events = top.get("epoch"), top.get("next_seq"), top.get("events")
    if top.get("version") != VERSION or not (isinstance(epoch, str) and _EPOCH.fullmatch(epoch)) or not _pos(next_seq) or not isinstance(events, list):
        return None, 0
    kept: list[Event] = []
    numbers: set[int] = set()
    for item in cast("list[object]", events):
        event = _only(cast("dict[str, object]", item)) if isinstance(item, dict) else None
        if event is not None and _fits(event) and event["seq"] not in numbers:
            numbers.add(event["seq"])
            kept.append(event)
    dropped = len(cast("list[object]", events)) - len(kept)
    collected = top.get("collected", [])
    if not isinstance(collected, list):
        return None, 0
    marks = [str(item) for item in cast("list[object]", collected) if isinstance(item, str) and _COLLECTED.fullmatch(item)]
    return {"version": VERSION, "epoch": epoch, "next_seq": max([cast(int, next_seq), *(n + 1 for n in numbers)]),
            "events": kept, "collected": marks[-COLLECTED_MOST:]}, dropped
