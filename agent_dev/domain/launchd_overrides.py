"""Reading launchd's enable/disable overrides as attacker-chosen input (T-197 (A)).

An isolated run may call ``launchctl disable|enable`` on any name, and launchd keeps the override
(no root needed to set it, root needed to clear it from the database). DevRoster cannot stop that,
so it watches: ``launchctl print-disabled`` before, during and after isolated runs, and warns
about changes. The names in that output are chosen by whoever set them, so this module reads the
output as bytes and never trusts its layout beyond the measured frame:

- the frame is the measured shape: optional empty lines, ``\\tdisabled services = {``, entry lines
  ``\\t\\t"<name>" => enabled|disabled``, and the **last** line that is exactly ``\\t}``. Anything
  else between or after is a malformed line, kept only as a hash in a multiset, so one planted
  name with a newline cannot stop the watch (the domain becomes ``partial``, not ``unknown``);
- a name is identified by the sha256 of its raw bytes (``label_id``). A name that shows up on two
  or more lines (one real, one forged through a newline inside another name) is *ambiguous*: the
  output alone cannot tell which line is real, so its values are kept as a multiset and its real
  value comes from launchd's own override file (``parse_plist``), looked up by exact key;
- the override file is read only to check: a change is ``verified`` only when the file holds the
  exact name with the new value, and only a verified change gets a revert command.

Pure: no process, no file. ``agent_dev.adapters.launchd_watch`` runs ``launchctl`` and reads the
file; ``agent_dev.adapters.launchd_records`` keeps what was seen.
"""

from __future__ import annotations

import hashlib
import json
import plistlib
import re
from collections import Counter
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field, replace
from typing import Any, cast

HEAD = b"\tdisabled services = {"
CLOSE = b"\t}"
# Greedy on purpose: in ``"a" => enabled" => disabled`` the name is ``a" => enabled``, the value
# is the one launchd printed last on the line.
ENTRY = re.compile(rb'\t\t"(.+)" => (enabled|disabled)')
ENABLED, DISABLED = "enabled", "disabled"
MAX_BYTES = 8 * 1024 * 1024
MAX_LINES = 65_536
MAX_LINE = 4096
ID_LENGTH = 32  # 128 bits of sha256: names are chosen by an attacker, collisions must stay out of reach

# Sample states (one domain).
OK, PARTIAL, UNKNOWN, FAILED, NO_GUI = "ok", "partial", "unknown", "failed", "no_gui"
FRAME, TOO_LARGE, EXEC, TIMEOUT = "frame", "too_large", "exec", "timeout"
GOOD = frozenset({OK, PARTIAL})


def label_id(name: bytes) -> str:
    """The stored identity of a name: a hash of its raw bytes, never the bytes."""
    return hashlib.sha256(name).hexdigest()[:ID_LENGTH]


def _digest(parts: list[str]) -> str:
    return hashlib.sha256("\n".join(parts).encode("utf-8")).hexdigest()[:ID_LENGTH]


@dataclass(frozen=True)
class DomainRead:
    """One domain's ``print-disabled`` output, read.

    ``values`` holds names seen on exactly one line; ``ambiguous`` holds the sorted values of names
    seen on two or more; ``malformed`` the sorted hashes of lines that are not entries. ``names``
    keeps the decoded text of names that may be shown (``display_name``), by ``label_id``.
    """

    state: str
    reason: str = ""
    values: dict[str, str] = field(default_factory=dict[str, str])
    ambiguous: dict[str, tuple[str, ...]] = field(default_factory=dict[str, tuple[str, ...]])
    malformed: tuple[str, ...] = ()
    names: dict[str, str] = field(default_factory=dict[str, str])
    digest: str = ""
    lines: int = 0  # for ``too_large``: how many lines the output had

    @property
    def good(self) -> bool:
        return self.state in GOOD


def failed(reason: str) -> DomainRead:
    """``launchctl`` could not be run (``EXEC``) or did not answer in time (``TIMEOUT``)."""
    return DomainRead(FAILED, reason)


# A name is kept for display only when it looks like a launchd label; anything else is shown by
# count, never by text (the text is chosen by whoever set the override).
SHOWN_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9._@:+-]{0,254}")


def display_name(name: bytes) -> str:
    try:
        text = name.decode("utf-8")
    except UnicodeDecodeError:
        return ""
    return text if SHOWN_NAME.fullmatch(text) else ""


def parse(stdout: bytes) -> DomainRead:
    """Read one domain's output. Never raises; unreadable shapes become ``unknown``."""
    # Physical lines, with or without a newline after the last one (P5).
    physical = stdout.count(b"\n") + (1 if stdout and not stdout.endswith(b"\n") else 0)
    if len(stdout) > MAX_BYTES or physical > MAX_LINES:
        return DomainRead(UNKNOWN, TOO_LARGE, digest=hashlib.sha256(stdout).hexdigest()[:ID_LENGTH],
                          lines=physical)
    lines = stdout.split(b"\n")
    start = next((i for i, line in enumerate(lines) if line), len(lines))
    if start == len(lines) or lines[start] != HEAD:
        return DomainRead(UNKNOWN, FRAME)
    end = max((i for i in range(start + 1, len(lines)) if lines[i] == CLOSE), default=0)
    if not end:
        return DomainRead(UNKNOWN, FRAME)
    seen: dict[str, list[str]] = {}
    names: dict[str, str] = {}
    bad: list[str] = []
    # After the last closing line nothing is an entry, whatever its shape (P5).
    bad.extend(hashlib.sha256(line).hexdigest()[:ID_LENGTH] for line in lines[end + 1:] if line)
    for line in lines[start + 1:end]:
        found = ENTRY.fullmatch(line) if len(line) <= MAX_LINE else None
        if found is None:
            bad.append(hashlib.sha256(line).hexdigest()[:ID_LENGTH])
            continue
        key = label_id(found.group(1))
        seen.setdefault(key, []).append(found.group(2).decode("ascii"))
        if shown := display_name(found.group(1)):
            names[key] = shown
    values = {key: found[0] for key, found in seen.items() if len(found) == 1}
    ambiguous = {key: tuple(sorted(found)) for key, found in seen.items() if len(found) > 1}
    malformed = tuple(sorted(bad))
    if not ambiguous and not malformed:
        return DomainRead(OK, values=values, names=names)
    digest = _digest([*malformed, "", *(f"{key}={','.join(found)}" for key, found in sorted(ambiguous.items()))])
    return DomainRead(PARTIAL, values=values, ambiguous=ambiguous, malformed=malformed, names=names, digest=digest)


@dataclass(frozen=True)
class PlistRead:
    """launchd's override file for this user, read: ``label_id`` -> ``enabled``/``disabled``."""

    values: dict[str, str]


def parse_plist(data: bytes) -> PlistRead | None:
    """Read ``disabled.<uid>.plist``. Anything but a dict of text keys to booleans is ``None``.

    ``True`` is read as ``disabled`` (measured on real machines; ``verify`` checks the meaning
    again against the listed names every time and refuses a file that reads inverted).
    """
    if len(data) > MAX_BYTES:
        return None
    try:
        loaded: object = plistlib.loads(data)
    except Exception:  # noqa: BLE001 - any parser failure (plistlib raises AttributeError too): unreadable
        return None
    if not isinstance(loaded, dict):
        return None
    values: dict[str, str] = {}
    for key, value in cast("dict[object, object]", loaded).items():
        if not isinstance(key, str) or not isinstance(value, bool):
            return None
        try:
            values[label_id(key.encode("utf-8"))] = DISABLED if value else ENABLED
        except UnicodeEncodeError:
            continue  # a key no output line can match (lone surrogates): it cannot confirm anything
    return PlistRead(values)


@dataclass(frozen=True)
class Check:
    """The override file against one domain's output.

    ``mismatched``: names seen on one line whose value the file does not hold (missing or other
    value). ``resolved``: the file's value for ambiguous names it holds by exact key.
    """

    mismatched: frozenset[str]
    resolved: dict[str, str]
    agrees: bool = True  # the file holds every name both list at the listed value


def verify(read: DomainRead, plist: PlistRead | None) -> Check | None:
    """Check ``read`` against the file. ``None`` when there is no usable file.

    A file that disagrees on every one of at least two names both sides list reads inverted
    (the meaning of ``True`` changed), so it is not used at all.
    """
    if plist is None or not read.good:
        return None
    common = [key for key in read.values if key in plist.values]
    if len(common) >= 2 and all(plist.values[key] != read.values[key] for key in common):
        return None
    mismatched = frozenset(key for key, value in read.values.items() if plist.values.get(key) != value)
    # A file that disagrees on a name both list may lag or read inverted: it settles no ambiguous
    # name. (A name only the output lists is no sign of lag: a planted line makes one for good.)
    # Nor does a value no listed line has (the file lags the lines): that name keeps its last
    # confirmed value and time (``held``) until the file catches up (review 13).
    agrees = all(plist.values[key] == read.values[key] for key in common)
    resolved = ({key: plist.values[key] for key, listed in read.ambiguous.items()
                 if key in plist.values and plist.values[key] in listed} if agrees else {})
    return Check(mismatched, resolved, agrees)


# --- views, the two domains together, and the chain of samples ------------------------------------

NONE = "none"  # no explicit override for a name
GUI, USER = "gui", "user"
DOMAINS = (GUI, USER)
FLOOD = 20  # more new names than this in one sample become one summary event
KNOWN_MOST = 100  # changes to already listed names past this many in one sample are summarised too
AMBIGUOUS_MOST = 64  # values kept for one ambiguous name (more lines than that are cut)
Event = dict[str, Any]


@dataclass(frozen=True)
class View:
    """What one good sample of one domain says, after the override file was consulted.

    ``values``: names whose value is known (seen once, or seen more than once and found by exact
    key in the file). ``ambiguous``: every name seen more than once, with its listed values.
    ``unresolved``: the ambiguous names the file did not settle; they are left out of comparisons.
    ``confirmed``: names whose value here the file held by exact key (now or, unchanged, earlier):
    only a change from a confirmed value gets a revert command. ``held``: names the file did not
    settle now, kept at their last known value, with the time it was last known; their next change
    is marked ``gap`` and its interval starts there. ``gap``: a sample of this domain failed after
    this view (kept through a handoff, so the next comparison is still marked ``gap``).
    """

    at: float
    values: dict[str, str]
    ambiguous: dict[str, tuple[str, ...]]
    unresolved: frozenset[str]
    malformed: tuple[str, ...]
    names: dict[str, str]
    confirmed: frozenset[str] = frozenset()
    held: dict[str, float] = field(default_factory=dict[str, float])
    gap: bool = False


def view(read: DomainRead, check: Check | None, at: float, before: View | None = None) -> View:
    resolved = check.resolved if check else {}
    values = {**read.values, **resolved}
    unresolved = frozenset(key for key in read.ambiguous if key not in resolved)
    # An ambiguous name the file does not settle now keeps its last known value (P2-3 of review 2).
    carried = {key: before.values[key] for key in unresolved if key in before.values} if before else {}
    held = {key: before.held.get(key, before.at) for key in carried} if before else {}
    if check is not None:
        confirmed = frozenset((read.values.keys() - check.mismatched) | resolved.keys())
    elif before is not None:
        confirmed = frozenset(key for key in before.confirmed if key in values and values[key] == before.values.get(key))
    else:
        confirmed = frozenset[str]()
    return View(
        at, {**values, **carried}, dict(read.ambiguous), unresolved - carried.keys(), read.malformed, dict(read.names),
        confirmed - carried.keys(), held,
    )


def still(reads: dict[str, DomainRead], plist: PlistRead | None, key: str, value: str) -> bool:
    """Whether a sample now still holds ``key`` at ``value`` the way a revert command needs.

    ``devroster launchd-check`` before a revert (review b-15): ②a's rule on the same reads and file,
    stricter — the two domains as one (``both`` or ``user_only``), each read whole (no line out of
    shape, no name twice), the file usable and agreeing with every listed name, and holding ``key``
    at ``value`` as every good domain lists it.
    """
    if plist is None or plist.values.get(key) != value:
        return False
    if combine(reads[GUI], reads[USER]) not in ("both", "user_only"):
        return False
    for read in (read for read in reads.values() if read.good):
        check = verify(read, plist)
        if read.state != OK or check is None or check.mismatched or read.values.get(key) != value:
            return False
    return True


def combine(gui: DomainRead, user: DomainRead) -> str:
    """``both``, ``user_only`` (no GUI session for this user), ``one_side``, ``conflict`` or ``none``."""
    if gui.good and user.good:
        return "conflict" if gui.values != user.values else "both"
    if user.good:
        return "user_only" if gui.state == NO_GUI else "one_side"
    return "one_side" if gui.good else NONE


def _status(status: str, grade: str, at: float, domains: list[str], *, reason: str = "", digest: str = "",
            counts: dict[str, int] | None = None) -> Event:
    return {"type": "status", "grade": grade, "status": status, "reason": reason, "digest": digest,
            "counts": counts or {}, "domains": domains, "first": at, "last": at}


def _multiset_change(before: tuple[str, ...], after: tuple[str, ...]) -> int:
    gone, came = Counter(before), Counter(after)
    return sum(((gone - came) + (came - gone)).values())


@dataclass
class _Domain:
    last: View | None = None
    gap: bool = False
    first: View | None = None  # the first good view of this chain (where its watching began)


@dataclass
class Chain:
    """Successive samples of both domains, turned into events (``observe``).

    Every comparison is between a domain's consecutive good samples; a failed sample in between
    only marks the next events ``gap``. ``phase`` and ``kinds`` describe the interval that ends
    at the sample (what was running), and are copied onto its events.
    """

    domains: dict[str, _Domain] = field(default_factory=lambda: {name: _Domain() for name in DOMAINS})
    conflicts: int = 0
    mismatches: int = 0
    stretch: str = ""  # the combined state of the previous sample when it was not good
    recheck: list[Event] = field(default_factory=list[Event])
    statuses: set[str] = field(default_factory=set[str])  # status digests already reported

    def seed(self, views: dict[str, View]) -> None:
        """Start from a sample taken elsewhere (another process's handoff)."""
        for name, seen in views.items():
            self.domains[name] = _Domain(replace(seen, gap=False), seen.gap, seen)

    def views(self) -> dict[str, View]:
        return {name: replace(state.last, gap=state.gap) for name, state in self.domains.items()
                if state.last is not None}

    def firsts(self) -> dict[str, View]:
        """Each domain's first good view: what time nobody watched is compared up to (changes
        after it are this chain's own events)."""
        return {name: state.first for name, state in self.domains.items() if state.first is not None}

    def observe(self, at: float, reads: dict[str, DomainRead], plist: Callable[[], PlistRead | None],
                phase: str, kinds: list[str]) -> list[Event]:
        """Events for one sample. ``plist`` is called at most once, only when something changed,
        a name is ambiguous, or an earlier change is still unverified."""
        gui, user = reads[GUI], reads[USER]
        state = combine(gui, user)
        events = self._statuses(at, state, reads)
        good = {name: read for name, read in reads.items() if read.good}
        # The file is read for a baseline too: only a value it confirmed gets a revert command later.
        wanted = bool(self.recheck) or self.mismatches > 0 or any(read.ambiguous for read in good.values()) or any(
            (last := self.domains[name].last) is None or _differs(last, read) for name, read in good.items()
        )
        file = plist() if wanted else None
        checks = {name: verify(read, file) for name, read in good.items()} if wanted else {}
        if file is not None and good and any(check is None for check in checks.values()):
            file, checks = None, {}  # the file reads inverted against either domain: as good as unreadable
        if not all(check.agrees for check in checks.values() if check is not None):
            # One file, one meaning: a disagreement seen through either domain settles no ambiguous name.
            checks = {name: check and Check(check.mismatched, {}, False) for name, check in checks.items()}
        if not wanted:
            self.mismatches = 0
        # A name listed twice in any domain, now or in its last sample, is ambiguous for every
        # change of it, whichever transition each domain saw, and is never confirmed later (review 3·4).
        twice = {key for read in good.values() for key in read.ambiguous} | {
            key for state in self.domains.values() if state.last is not None for key in state.last.ambiguous}
        if wanted:
            events += self._cross_check(at, file, checks, good)
            events += self._recheck(file, good, twice)
        listed = _listed(state.last for state in self.domains.values())
        found: dict[tuple[str, ...], Event] = {}
        for name, read in good.items():
            before = self.domains[name].last
            now = view(read, checks.get(name), at, before)
            if before is not None:
                for event in _compare(before, now, self.domains[name].gap):
                    _join(found, event, name, phase, kinds)
            self.domains[name] = _Domain(now, first=self.domains[name].first or now)
        for name in reads:
            if name not in good and self.domains[name].last is not None:
                self.domains[name].gap = True
        for event in found.values():  # before the flood cap: confirmed changes are kept first
            if event["type"] == "change":
                event["ambiguous"] = event["ambiguous"] or event["label_id"] in twice
                event["plist_read"] = file is not None
                event["verified"] = (event["after"] != NONE and file is not None
                                     and file.values.get(event["label_id"]) == event["after"])
        changes = _flood([*found.values()], listed)
        for event in changes:
            if event["type"] == "change" and event["after"] != NONE and not event["verified"]:
                self.recheck.append(event)  # once more next sample (the writer may lag or the file was unread)
        del self.recheck[KNOWN_MOST:]
        return _observed([*events, *changes], at)

    def _statuses(self, at: float, state: str, reads: dict[str, DomainRead]) -> list[Event]:
        events: list[Event] = []
        bad = [name for name, read in reads.items() if not read.good and read.state != NO_GUI]
        reason = next((reads[name].reason for name in bad), "")
        if state in (NONE, "one_side") and self.stretch != state:
            events.append(_status(state, "notice" if state == NONE else "record", at, bad, reason=reason))
        self.stretch = state if state in (NONE, "one_side") else ""
        self.conflicts = self.conflicts + 1 if state == "conflict" else 0
        if self.conflicts == 2:
            events.append(_status("conflict", "notice", at, [*DOMAINS]))
        for digest in dict.fromkeys(read.digest for read in reads.values() if read.digest):
            same = [name for name, read in reads.items() if read.digest == digest]
            if all(f"{digest}@{name}" in self.statuses for name in same):
                continue  # sent again only when it shows in a new domain (the record merges it, no new number)
            self.statuses.update(f"{digest}@{name}" for name in same)
            read = reads[same[0]]
            counts = {"malformed": len(read.malformed), "ambiguous": len(read.ambiguous)}
            if read.reason == TOO_LARGE:
                counts = {"lines": read.lines}
            events.append(_status(read.state, "notice", at, same, reason=read.reason or (
                "malformed" if read.malformed else "ambiguous"), digest=digest, counts=counts))
        for name, read in reads.items():
            if read.state == UNKNOWN and read.reason == FRAME and f"{name}:frame" not in self.statuses:
                self.statuses.add(f"{name}:frame")
                events.append(_status(UNKNOWN, "notice", at, [name], reason=FRAME))
        return events

    def _cross_check(self, at: float, file: PlistRead | None, checks: dict[str, Check | None],
                     good: dict[str, DomainRead]) -> list[Event]:
        mismatched = sorted({key for check in checks.values() if check for key in check.mismatched})
        self.mismatches = self.mismatches + 1 if mismatched else 0
        if self.mismatches < 2 or file is None:
            return []
        digest = _digest(mismatched)
        if f"cross:{digest}" in self.statuses:
            return []
        self.statuses.add(f"cross:{digest}")
        return [_status("cross_check", "record", at, sorted(good), digest=digest,
                        counts={"mismatched": len(mismatched)})]

    def _recheck(self, file: PlistRead | None, good: dict[str, DomainRead], twice: set[str]) -> list[Event]:
        """Changes the file did not confirm, checked at the next sample that reads the file (the
        writer may lag, or the file was unread then).

        Confirmed only while every domain that saw the change reads well and still lists the name
        once with the new value: a name that became ambiguous since may have had a forged line."""
        pending, self.recheck = self.recheck, []
        if file is None:
            # Kept until a sample reads the file, but only while every domain that saw the change
            # still reads well and lists the name once with the new value: a value that went back
            # (or a sample that could not tell) in between drops it (review 6).
            self.recheck = [event for event in pending if event["label_id"] not in twice and _single(good, event)]
            return []
        return [dict(event, verified=True, recheck=True) for event in pending
                if file.values.get(event["label_id"]) == event["after"] and event["label_id"] not in twice
                and _single(good, event)]


def _single(good: dict[str, DomainRead], event: Event) -> bool:
    key = event["label_id"]
    return all(name in good and good[name].values.get(key) == event["after"] and key not in good[name].ambiguous
               for name in event["domains"])


def _differs(before: View, read: DomainRead) -> bool:
    return before.values != read.values or before.ambiguous != read.ambiguous or before.malformed != read.malformed


def _compare(before: View, now: View, gap: bool) -> list[Event]:
    """Events between two good samples of one domain (without domains, phase or kinds)."""
    span = {"from": min(before.at, now.at), "to": now.at, "gap": gap}
    events: list[Event] = []
    skip = before.unresolved | now.unresolved
    for key in sorted((before.values.keys() | now.values.keys()) - skip):
        old, new = before.values.get(key, NONE), now.values.get(key, NONE)
        if old != new:
            twice = key in before.ambiguous or key in now.ambiguous
            events.append({"type": "change", "label_id": key, "label": now.names.get(key) or before.names.get(key),
                           "before": old, "after": new, "ambiguous": twice, "resolved": key in now.ambiguous,
                           "verified": False, "before_confirmed": key in before.confirmed,
                           **span, "gap": gap or key in before.held,
                           "from": min(span["from"], before.held.get(key, span["from"]))})
    for key in sorted(before.ambiguous.keys() | now.ambiguous.keys()):
        old_values = before.ambiguous.get(key) or ((before.values[key],) if key in before.values else ())
        new_values = now.ambiguous.get(key) or ((now.values[key],) if key in now.values else ())
        if before.ambiguous.get(key) != now.ambiguous.get(key):
            events.append({"type": "ambiguous", "label_id": key, "label": None,
                           "values_before": sorted(old_values)[:AMBIGUOUS_MOST],
                           "values_after": sorted(new_values)[:AMBIGUOUS_MOST],
                           # only a value the file settled now, never one carried from before
                           "plist_value": now.values.get(key) if key in now.ambiguous and key not in now.held else None,
                           **span})
    if before.malformed != now.malformed:
        events.append({"type": "malformed", "count": _multiset_change(before.malformed, now.malformed),
                       "digest": _digest([*now.malformed]), **span})
    return events


def event_key(event: Event) -> tuple[str, ...]:
    """What makes two observations the same event (P7)."""
    if event["type"] in ("change",):
        return ("change", event["label_id"], event["before"], event["after"])
    if event["type"] == "ambiguous":
        return ("ambiguous", event["label_id"], ",".join(event["values_before"]), ",".join(event["values_after"]))
    if event["type"] in ("malformed", "flood"):
        return (event["type"], event.get("digest", ""), str(event.get("count", "")))
    if event.get("digest"):  # once per digest, whichever domains showed it
        return ("status", event["status"], event.get("reason", ""), "", event["digest"])
    return ("status", event["status"], event.get("reason", ""), ",".join(event["domains"]), "")


def _join(found: dict[tuple[str, ...], Event], event: Event, name: str, phase: str, kinds: list[str]) -> None:
    """Add one domain's observation; the same change in both domains is one event whose interval
    is the intersection of the two (the change happened inside both)."""
    key = event_key(event)
    same = found.get(key)
    if same is not None and max(same["from"], event["from"]) > min(same["to"], event["to"]):
        key, same = (*key, name), found.get((*key, name))  # seen at times that do not overlap: two events
    if same is None:
        found[key] = {**event, "domains": [name], "phase": phase, "kinds": sorted(set(kinds)),
                      "grade": "record" if phase == "outside" else "notice"}
        return
    same["domains"] = sorted({*same["domains"], name})
    same["from"] = max(same["from"], event["from"])
    same["to"] = min(same["to"], event["to"])
    same["gap"] = same["gap"] or event["gap"]
    if same["type"] == "change":  # ambiguous in either domain stays ambiguous: no command
        same["ambiguous"] = same["ambiguous"] or event["ambiguous"]
        same["resolved"] = same["resolved"] and event["resolved"]
        same["before_confirmed"] = same["before_confirmed"] and event["before_confirmed"]


def _observed(events: list[Event], at: float) -> list[Event]:
    """Give each observation its own id (kept by a recheck, which reuses the original's): the record
    merges one observation once, and a recheck corrects only the change it went into."""
    for event in events:
        if "obs" not in event:
            event["obs"] = _digest([json.dumps(event, sort_keys=True), repr(at)])
    return events


def _listed(views: Iterable[View | None]) -> set[str]:
    """Every name the given samples listed, in any domain (once or more)."""
    return {key for view in views if view is not None
            for key in (*view.values, *view.ambiguous, *view.unresolved)}


def _flood(events: list[Event], listed: set[str]) -> list[Event]:
    """Changes to names the previous sample already listed come first; more than ``FLOOD`` new
    names in one sample collapse into one summary event, so planted names cannot bury real ones
    (save disables doctor warns about, kept one by one up to ``KNOWN_MOST`` so their names show),
    and changes to listed names past ``KNOWN_MOST`` collapse into another (bounded work per sample)."""
    def new(event: Event) -> bool:  # listed in no domain's previous sample, whether once or twice now
        return event["type"] in ("change", "ambiguous") and event["label_id"] not in listed

    old = [event for event in events if not new(event)]
    fresh = [event for event in events if new(event)]
    known = [event for event in old if event["type"] in ("change", "ambiguous")]
    # Confirmed changes first, then other changes, then ambiguous-name events.
    # (a change doctor warns about comes first too; one folded all the same leaves its summary
    # marked ``warn``)
    known.sort(key=lambda event: (event["type"] != "change", not event.get("warn"), not event.get("verified")))
    rest = [event for event in old if event["type"] not in ("change", "ambiguous")]
    out = [*rest, *known[:KNOWN_MOST]]
    if len(known) > KNOWN_MOST:
        out.append(_summary(known[KNOWN_MOST:], known=True))
    many = len({event["label_id"] for event in fresh}) > FLOOD  # names, not domain values
    if not many:
        return [*out, *fresh]
    # Among many new names too, a disable doctor warns about stays its own event (up to the cap):
    # its name is what the user needs; the rest are summed up.
    warned = [event for event in fresh if event.get("warn")][:KNOWN_MOST]
    folded = [event for event in fresh if not any(event is kept for kept in warned)]
    return [*out, *warned, *([_summary(folded, known=False)] if folded else [])]


def _summary(events: list[Event], *, known: bool) -> Event:
    ids = sorted({event["label_id"] for event in events})
    head = events[0]
    return {
        "type": "flood", "grade": head["grade"], "count": len(ids), "label_ids": ids[:FLOOD], "known": known,
        "digest": _digest(sorted(ids)), "domains": sorted({name for event in events for name in event["domains"]}),
        # A summary covers every change in it (each one's own interval is an intersection already).
        "from": min(event["from"] for event in events), "to": max(event["to"] for event in events),
        "gap": any(event["gap"] for event in events), "phase": head["phase"], "kinds": head["kinds"],
        # A disable doctor warns about stays visible through the summary it was folded into.
        "warn": any(bool(event.get("warn")) for event in events),
    }


# --- the last good sample, kept between processes (handoff bodies, ``last.json``) ----------------

MAX_COMPACT = 4 * 1024 * 1024


def compact(views: dict[str, View], *, names: bool = True) -> dict[str, Any]:
    """A JSON form of the last good views; a domain equal to the GUI one is stored as ``"gui"``.
    ``names=False`` leaves the shown names out (a handoff: the app shows names from its own sample)."""
    out: dict[str, Any] = {}
    for name, seen in views.items():
        body = {"at": seen.at, "values": seen.values, "ambiguous": {k: list(v) for k, v in seen.ambiguous.items()},
                "unresolved": sorted(seen.unresolved), "malformed": list(seen.malformed),
                "names": seen.names if names else {}, "confirmed": sorted(seen.confirmed), "held": seen.held,
                "gap": seen.gap}
        out[name] = GUI if name == USER and GUI in views and views[GUI] == seen else body
    return out


def _ids(value: object) -> bool:
    return isinstance(value, str) and len(value) == ID_LENGTH and all(c in "0123456789abcdef" for c in value)


TIME_MOST = 32_503_680_000.0  # 3000-01-01: later stamps are damage, not time


def moment(value: object) -> bool:
    """A stored time: a finite number from 0 to ``TIME_MOST`` (huge ints and inf are refused)."""
    if not isinstance(value, (int, float)) or isinstance(value, bool):
        return False
    try:
        return 0.0 <= float(value) <= TIME_MOST
    except OverflowError:
        return False


def named(label_id_value: str, label: object) -> bool:
    """A stored shown name belongs to its ``label_id`` (a damaged name must not reach a command)."""
    return (isinstance(label, str) and bool(SHOWN_NAME.fullmatch(label))
            and label_id(label.encode("utf-8")) == label_id_value)


def _view(body: object) -> View | None:
    if not isinstance(body, dict):
        return None
    data = cast("dict[str, object]", body)
    at, values, ambiguous = data.get("at"), data.get("values"), data.get("ambiguous")
    unresolved, malformed, names = data.get("unresolved"), data.get("malformed"), data.get("names")
    confirmed, held, gap = data.get("confirmed", []), data.get("held", {}), data.get("gap", False)
    if not isinstance(gap, bool) or not moment(at) or not isinstance(values, dict) or not isinstance(confirmed, list) or not isinstance(held, dict):
        return None
    kept = cast("dict[object, object]", held)
    if not all(_ids(k) for k in cast("list[object]", confirmed)) or not all(_ids(k) and moment(v) for k, v in kept.items()):
        return None
    if not isinstance(ambiguous, dict) or not isinstance(unresolved, list) or not isinstance(malformed, list):
        return None
    if not isinstance(names, dict):
        return None
    vals = cast("dict[object, object]", values)
    amb = cast("dict[object, object]", ambiguous)
    nms = cast("dict[object, object]", names)
    if not all(_ids(k) and v in (ENABLED, DISABLED) for k, v in vals.items()):
        return None
    if not all(_ids(k) and isinstance(v, list) and all(x in (ENABLED, DISABLED) for x in cast("list[object]", v))
               for k, v in amb.items()):
        return None
    if not all(_ids(k) for k in cast("list[object]", unresolved)) or not all(_ids(k) for k in cast("list[object]", malformed)):
        return None
    if not all(_ids(k) and named(str(k), v) for k, v in nms.items()):
        return None
    return View(
        float(cast(float, at)), {str(k): str(v) for k, v in vals.items()},
        {str(k): tuple(sorted(str(x) for x in cast("list[object]", v))) for k, v in amb.items()},
        frozenset(str(k) for k in cast("list[object]", unresolved)),
        tuple(sorted(str(k) for k in cast("list[object]", malformed))), {str(k): str(v) for k, v in nms.items()},
        frozenset(str(k) for k in cast("list[object]", confirmed)), {str(k): float(cast(float, v)) for k, v in kept.items()},
        gap,
    )


def expand(data: object) -> dict[str, View] | None:
    """Read ``compact``'s form back; anything malformed is ``None`` (the caller does not compare)."""
    if not isinstance(data, dict) or not data:
        return None
    raw = cast("dict[object, object]", data)
    if not set(raw) <= set(DOMAINS):
        return None
    views: dict[str, View] = {}
    for name in DOMAINS:
        if name not in raw:
            continue
        body = raw[name]
        if body == GUI and name == USER:
            if GUI not in views:
                return None
            views[USER] = views[GUI]
            continue
        found = _view(body)
        if found is None:
            return None
        views[name] = found
    return views


def outside(last: dict[str, View], now: dict[str, View], at: float, kept_at: float | None = None) -> list[Event]:
    """Changes between the last sample any process kept and a new baseline (time nobody watched).

    Recorded only (no app notice, no command); a non-Apple name fixed to ``disabled`` from
    ``enabled`` or from no override is marked ``warn`` for doctor (a summary holding one is too).
    Nothing when ``last`` is newer than the baseline.
    """
    found: dict[tuple[str, ...], Event] = {}
    newest = max((view.at for view in last.values()), default=at)
    stamp = max(newest, kept_at if kept_at is not None else newest)  # the kept sample's own time
    if newest > at:
        return []  # the kept sample is newer than this baseline: nothing unwatched to compare
    for name, seen in now.items():
        before = last.get(name)
        if before is None or before.at >= seen.at:
            continue  # only a domain observed after its kept view is compared
        # A domain's view kept from an earlier sample (it could not be read at the last one), or one
        # whose later sample failed: a gap.
        for event in _compare(before, View(seen.at, seen.values, seen.ambiguous, seen.unresolved, seen.malformed,
                                           seen.names), before.at < stamp or before.gap):
            _join(found, event, name, "outside", [])
    for event in found.values():  # before the cap, so a warned change stays its own event
        label = event.get("label") or ""
        # Off from on or from no override (most services have none): the most harmful direction.
        event["warn"] = bool(event["type"] == "change" and event["before"] in (ENABLED, NONE)
                             and event["after"] == DISABLED and not label.startswith("com.apple."))
    return _observed(_flood([*found.values()], _listed(last.values())), at)
