"""Decoy checks beside the places that keep or show content (T-143 PR3): one order everywhere,
the scanner of the moment, the masked record through ``honeytokens.record_trip``, never a value.

A backup is never refused for a decoy value (they are not secrets, ⑥(e')): it says whether its
content still holds one, or that it could not check. Output that is kept (gates, hooks, final
verification) is only recorded (D16); control JSON and Studio input are refused.
"""

from __future__ import annotations

import hashlib
import json
import logging
import threading
from collections import OrderedDict

from agent_dev.adapters import honeytokens
from agent_dev.domain import honeytoken as ht
from agent_dev.domain.content import unescaped

LOG = logging.getLogger(__name__)
RECORDED_CAP = 256  # control answers whose detection is recorded (the same answer is parsed again)
_recorded: OrderedDict[str, None] = OrderedDict()
_recorded_lock = threading.Lock()


DECODE_LEVELS = 8  # decoded until nothing changes: JSON in JSON in JSON, each level escaped again
CONTROL_LIMIT = 2_000_000  # parse_harness refuses a longer answer right after: one level is enough


def _found(scanner: ht.Scanner, text: str, levels: int = DECODE_LEVELS) -> ht.Hit | None:
    """The match a detection records (a current value first, as every stream records), in
    ``text`` as written and with its JSON escapes decoded, level by level (what masking where it
    is stored finds too: a decoy recorded nowhere but masked would hide the signal)."""
    hits: list[ht.Hit | None] = []
    for _level in range(levels + 1):
        hits += [hit for _start, _end, hit in scanner.spans(text.encode("utf-8", "surrogatepass"))]
        decoded = unescaped(text)
        if decoded == text:
            break
        text = decoded
    return ht.chosen(hits)


def note(text: str, stream: str) -> None:
    """Record-only check of output that is kept (gate, hook and final verification output, D16):
    the step goes on as before and masking hides the value where it is stored; the detection is
    recorded (the rotation is booked). Never raises."""
    try:
        scanner = honeytokens.scanner()
        hit = _found(scanner, text) if scanner is not None and isinstance(text, str) else None
        if hit is not None:
            honeytokens.record_trip(stream, hit.place, hit.generation)
    except Exception as exc:  # noqa: BLE001 - a record-only check never stops the step it watches
        LOG.warning("Honeytoken record-only check failed: %s", type(exc).__name__)


def decoded(output: str) -> None:
    """A control answer (⑥(g)): a decoy spelled with JSON escapes anywhere in it (a control value
    or key, a block whose control key is itself spelled that way, a block without fences) is found
    in the decoded text; the output scan saw only the escapes. The step stops every time; the
    detection is recorded once per answer (the same answer is parsed several times)."""
    if "\\" not in output:  # nothing spelled differently: the output scan saw it as it is
        return
    scanner = honeytokens.scanner()
    if scanner is None:
        return
    hit = _found(scanner, output, DECODE_LEVELS if len(output) <= CONTROL_LIMIT else 1)
    if hit is None:
        return
    key = hashlib.sha256(output.encode("utf-8", "surrogatepass")).hexdigest()
    with _recorded_lock:
        first = key not in _recorded
        _recorded[key] = None
        _recorded.move_to_end(key)
        while len(_recorded) > RECORDED_CAP:
            _recorded.popitem(last=False)
    if first:
        honeytokens.record_trip("decoded", hit.place, hit.generation)
    raise ht.HoneytokenTripped(hit, stream="decoded")


def answer(value: object) -> object:
    """A decoded AI answer (Studio specs, mocks and reviews, ⑥(g)): a decoy the output scan saw
    only spelled with JSON escapes is a plain value now. The step stops like any detection, before
    the answer is used or stored; otherwise the answer as it is."""
    scanner = honeytokens.scanner()
    if scanner is None:
        return value
    hit = _found(scanner, json.dumps(value, ensure_ascii=False, default=str))
    if hit is None:
        return value
    honeytokens.record_trip("decoded", hit.place, hit.generation)
    raise ht.HoneytokenTripped(hit, stream="decoded")


def studio_input(data: object) -> bool:
    """Whether Studio input holds a decoy value (D20): recorded, and the caller refuses it (masking
    would break the spec's quotes of the brief)."""
    scanner = honeytokens.scanner()
    if scanner is None:
        return False
    text = data if isinstance(data, str) else json.dumps(data, ensure_ascii=False, default=str)
    hit = _found(scanner, text)
    if hit is None:
        return False
    honeytokens.record_trip("studio_input", hit.place, hit.generation)
    return True


def backup_scanner() -> tuple[ht.Scanner | None, str]:
    """(scanner, state) for a backup: "none" when no decoy was ever planted (nothing to say),
    "unchecked" when the check is off or the record cannot be read, otherwise "clean" with the
    scanner the content is checked with."""
    state = honeytokens.status()
    if not state["exists"]:
        return None, "none"
    if not state["readable"] or not state["enabled"]:
        return None, "unchecked"
    scanner = honeytokens.scanner()
    return scanner, "clean" if scanner is not None else "unchecked"


def backup_result(state: str, found: bool) -> dict[str, str]:
    """What the backup result says about decoy values: nothing, or the state and one line."""
    if state == "none":
        return {}
    if state == "unchecked":
        return {"decoy_check": "unchecked", "warning": ht.BACKUP_UNCHECKED}
    if found:
        return {"decoy_check": "found", "warning": ht.BACKUP_FOUND}
    return {"decoy_check": "clean"}
