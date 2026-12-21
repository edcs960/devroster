"""The shape of the honeytoken registry and its generations (T-143), without any path.

``agent_dev.adapters.honeytokens`` owns the files and the lock; this module only checks, builds
and changes the registry value, so the paths stay known to one module.
"""

from __future__ import annotations

import hashlib
import json
import math
import re
import secrets

from agent_dev.domain import honeytoken as ht

FORMAT = 1
RETIRED_CAP = 8
VOID_CAP = 256
VOID_LENGTH = 32  # hex characters of sha256: 128 bits


class Unreadable(Exception):
    """The registry or fingerprint copy is there but is not a plain, well-formed file of ours.
    ``claimed``: a well-formed registry the copy does not cover; recovery may take back a
    generation of it only where the decoy bytes on disk match its fingerprints."""

    def __init__(self, reason: str, claimed: dict | None = None):
        super().__init__(reason)
        self.claimed = claimed


TOP_KEYS = {"format", "current", "generations", "rotation_pending", "rotation_skipped", "rotated_at",
            "void", "tampered", "foreign", "blocked"}  # fmt: skip


TIMES = ("created", "retired_at")


def valid_time(value: object, *, empty: bool = False) -> bool:
    """A finite time from 1970 on; None where ``empty``. Times after now are read as now
    (``clamp``): a clock set back reads its own registry, and a forged far-future retirement
    holds a generation no longer than 30 days."""
    if value is None:
        return empty
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value) and value >= 0


def clamp(registry: dict, at: float) -> None:
    """Every time after ``at`` becomes ``at``."""
    for row in registry["generations"]:
        for key in TIMES:
            if row[key] is not None and row[key] > at:
                row[key] = at
    for key in ("tampered", "rotated_at"):
        if registry[key] is not None and registry[key] > at:
            registry[key] = at


def valid_generation(row: object) -> bool:
    """Both places with exactly two tokens of one anchor, and each fingerprint is the sha256 of
    the decoy file those tokens make: a registry naming other values than the decoys on disk
    cannot pass as ours."""
    if not isinstance(row, dict) or set(row) != {"id", "tokens", "fingerprints", "created", "retired_at"}:
        return False
    tokens, prints = row["tokens"], row["fingerprints"]
    if not isinstance(row["id"], str) or not re.fullmatch(r"[0-9a-f]{16}", row["id"]):
        return False
    if not isinstance(tokens, dict) or set(tokens) != set(ht.PLACES):
        return False
    if not isinstance(prints, dict) or set(prints) != set(ht.PLACES):
        return False
    pairs = list(tokens.values())
    if not all(isinstance(pair, list) and len(pair) == ht.TOKENS_PER_PLACE for pair in pairs):
        return False
    values = [token for pair in pairs for token in pair]
    if not all(map(ht.valid_token, values)) or len({token[: ht.ANCHOR_LENGTH] for token in values}) != 1:
        return False
    for place, pair in tokens.items():
        if prints[place] != digest(ht.decoy_file((pair[0], pair[1]), place)):
            return False
    return valid_time(row["created"]) and valid_time(row["retired_at"], empty=True)


def valid(registry: object) -> bool:
    if not isinstance(registry, dict) or registry.get("format") != FORMAT:
        return False
    if set(registry) - {"enabled"} != TOP_KEYS or not isinstance(registry.get("enabled", True), bool):
        return False
    generations = registry["generations"]
    if not isinstance(generations, list) or not 1 <= len(generations) <= RETIRED_CAP + 1:
        return False
    if not all(valid_generation(row) for row in generations):
        return False
    ids = [row["id"] for row in generations]
    void, foreign = registry["void"], registry["foreign"]
    return (
        len(set(ids)) == len(ids)
        and registry["current"] in ids
        and (registry["rotation_pending"] == "writing" or isinstance(registry["rotation_pending"], bool))
        and registry["rotation_skipped"] in ("", "cap")
        and registry["blocked"] in ("", "overlap", "unknown")
        and isinstance(void, list)
        and len(void) <= VOID_CAP
        and all(isinstance(item, str) and re.fullmatch(r"[0-9a-f]{32}", item) for item in void)
        and isinstance(foreign, list)
        and all(isinstance(place, str) and place in ht.PLACES for place in foreign)
        and valid_time(registry["tampered"], empty=True)
        and valid_time(registry["rotated_at"], empty=True)
    )


def parse(data: bytes) -> object:
    """JSON, every failure as Unreadable (deep nesting raises RecursionError on Python 3.11)."""
    try:
        return json.loads(data)
    except Exception:  # noqa: BLE001 - any parse failure (RecursionError on 3.11) is unreadable
        raise Unreadable("json") from None


def dump(value: object) -> str:
    return json.dumps(value, ensure_ascii=True, sort_keys=True, indent=1) + "\n"


def digest(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def random(length: int) -> str:
    return "".join(secrets.choice(ht.ALPHABET) for _ in range(length))


def pair(anchor: str) -> list[str]:
    return [anchor + random(ht.TOKEN_LENGTH - ht.ANCHOR_LENGTH) for _ in range(ht.TOKENS_PER_PLACE)]


def new_generation(at: float, anchor: str = "", places: dict[str, list[str]] | None = None) -> dict:
    anchor = anchor or random(ht.ANCHOR_LENGTH)
    tokens = dict(places or {})
    for place in ht.PLACES:
        tokens.setdefault(place, pair(anchor))
    prints = {place: digest(ht.decoy_file((pair[0], pair[1]), place)) for place, pair in tokens.items()}
    return {"id": secrets.token_hex(8), "tokens": tokens, "fingerprints": prints, "created": at, "retired_at": None}


def fresh(at: float) -> dict:
    first = new_generation(at)
    return {
        "format": FORMAT,
        "current": first["id"],
        "generations": [first],
        "rotation_pending": False,
        "rotation_skipped": "",
        "rotated_at": None,
        "void": [],
        "tampered": None,
        "foreign": [],
        "blocked": "",
    }


def anchor(row: dict) -> str:
    """A generation's anchor. New generations keep the installation's anchor, so the scanner's
    needles stay six however many generations it holds (plan §4 ⑪: 64 MiB in under a second)."""
    first = next(iter(row["tokens"].values()))
    return first[0][: ht.ANCHOR_LENGTH]


def current(registry: dict) -> dict:
    return next(row for row in registry["generations"] if row["id"] == registry["current"])


def decoys(registry: dict) -> list[ht.Decoy]:
    return [
        ht.Decoy(token, place, ht.CURRENT if row["id"] == registry["current"] else ht.RETIRED)
        for row in registry["generations"]
        for place, pair in row["tokens"].items()
        for token in pair
    ]


def mask_forms(registry: dict) -> tuple[ht.DecoyText, ...]:
    """Every form of every token, once each: what the store masks and what withholds the
    criteria, read from the same registry as the scanner (T-193)."""
    forms = (form for decoy in decoys(registry) for form in ht.token_forms(decoy.token))
    return tuple(ht.DecoyText(form) for form in dict.fromkeys(forms))


def void_key(session_id: str) -> str:
    return hashlib.sha256(session_id.encode("utf-8")).hexdigest()[:VOID_LENGTH]


def apply_trip(registry: dict, trip: dict) -> None:
    if trip["generation"] == ht.CURRENT and registry["rotation_pending"] is False:
        registry["rotation_pending"] = True
    for key in trip["void"]:
        if key not in registry["void"]:
            registry["void"].append(key)
    del registry["void"][:-VOID_CAP]


def valid_copy(value: object) -> bool:
    """The fingerprint copy's shape: ``{"format", "enabled", "generations": {id: {place: sha}}}``."""
    if not isinstance(value, dict) or set(value) != {"format", "enabled", "generations"}:
        return False
    rows = value["generations"]
    if value["enabled"] not in (None, True, False) or not isinstance(rows, dict):
        return False
    for key, row in rows.items():
        if not re.fullmatch(r"[0-9a-f]{16}", key) or not isinstance(row, dict) or set(row) != set(ht.PLACES):
            return False
        if not all(isinstance(sha, str) and re.fullmatch(r"[0-9a-f]{64}", sha) for sha in row.values()):
            return False
    return True


def rebuilt(at: float, adopted: dict[str, dict[str, list[str]]], claimed: dict | None) -> dict:
    """The registry recovery writes: a generation per adopted fingerprint set of one anchor (the
    first current, the rest retired now), a rotation booked, marked tampered; the voided
    conversations of ``claimed`` kept, and its switch kept on when it had one. Generations no
    decoy on disk confirms are not kept: without the copy nothing vouches for them."""
    registry = fresh(at)
    if claimed is not None:
        registry["void"] = list(claimed["void"])
        if claimed.get("enabled") is not None:  # set once: kept on (an unconfirmed "off" is not taken)
            registry["enabled"] = True
    rows = []
    for places in adopted.values():
        anchors = {pair[0][: ht.ANCHOR_LENGTH] for pair in places.values()}
        if len(anchors) == 1:
            rows.append(new_generation(at, anchors.pop(), places))
    if rows:
        for row in rows[1:]:
            row["retired_at"] = at
        registry.update(current=rows[0]["id"], generations=rows, rotation_pending=True)
    registry["tampered"] = at
    return registry
