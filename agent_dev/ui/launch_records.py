"""What a launch key's batch and a ticket record say (T-182): pure reading, no state.

``session`` keeps the keys, the files and the locks; this module only answers questions about the
strings and records they hold, so the rules for which printed address is newer (④d) read in one
place.
"""

from __future__ import annotations

import json
import math
import re
from pathlib import Path

_BATCH = re.compile(r"[0-9a-f]{16}-([0-9]{1,12})\Z")  # an opening's batch, with its deadline (④d)
_LARGEST = 4096  # a ticket's record is a few hundred bytes; a larger file is not one


def until(batch: str) -> float | None:
    """When the opening ``batch`` belongs to ends; None for a batch without one (before ④d)."""
    match = _BATCH.match(batch)
    return float(match.group(1)) if match else None


def deadline(batch: str, moment: float, seconds: float) -> float:
    """A key issued at ``moment`` works ``seconds``, at most until its batch ends."""
    end = until(batch)
    return moment + seconds if end is None else min(moment + seconds, end)


def _number(value) -> bool:
    if isinstance(value, bool):
        return False
    return isinstance(value, int) or (isinstance(value, float) and math.isfinite(value))


def read(path: Path) -> dict | None:
    """A ticket's record; None for anything else (an older plain-number ticket included)."""
    try:
        with path.open(encoding="utf-8") as handle:
            text = handle.read(_LARGEST + 1)
        record = json.loads(text) if len(text) <= _LARGEST else None
    except (OSError, ValueError, RecursionError):
        return None
    if not isinstance(record, dict):
        return None
    if not all(_number(record.get(name)) for name in ("expires", "port", "pid")):
        return None
    if not isinstance(record.get("batch"), str) or not record["batch"]:
        return None
    return record


def automatic(name: str, record: dict) -> bool:
    """A second start's fallback. A ticket from before ④d says so by its batch: ④c3 gave an explicit
    ``--no-browser`` ticket its own hash as batch, a fallback the start's batch."""
    auto = record.get("auto")
    return auto if isinstance(auto, bool) else record["batch"] != name


def issued(record: dict) -> float | None:
    """When a printed ticket was published; None for one from before ④d."""
    when = record.get("issued")
    return when if isinstance(when, (int, float)) and not isinstance(when, bool) else None


def newer(name: str, record: dict, memory_issued: float, moment: float) -> bool:
    """Whether the printed ticket ``name`` came after a memory printed key issued at
    ``memory_issued``. A second start's fallback never counts (④d). A ticket from before ④d does
    not say when it was published, so it counts as newer while it works (an older one has ended)."""
    if not record.get("printed") or automatic(name, record):
        return False
    when = issued(record)
    return record["expires"] > moment if when is None else when >= memory_issued
