"""The detailed usage record of AI calls (T-16, schema 2). Pure rules, no I/O.

Beside the legacy ``usage`` counters (``execution_limits.safe_usage``), which every cost and budget
still reads, a call records ``usage_detail``:

    {"schema": 2, "calls": [{"provider", "scope", "resumed", "session", "parts", "cache_write_ttl"}]}

One entry per provider response (a format repair or a session fallback adds one). Each part is one
model with disjoint counters: ``input`` is fresh input (neither read from nor written to the
prompt cache), ``cache_read`` and ``cache_write`` are apart from it, ``output`` includes reasoning.
``None`` means the provider did not report it, 0 means it reported zero. ``reported_input`` keeps
the provider's own input number, so a missing cache count never turns into a guess.

``scope`` says where the counters came from (Claude's ``modelUsage`` and ``usage`` may count
different things, for example after a resumed session), so totals of different scope are never
compared blindly. Cache-write lifetimes (5 minutes, 1 hour) sit in the part when the provider ties
them to the model, otherwise at call level, never split by guess.
"""

from __future__ import annotations

import re

SCHEMA = 2
MAX_CALLS = 20
MAX_PARTS = 20
LIMIT = 10**12
SCOPES = {"model_usage", "usage", "response", "turns", "stats"}
# Providers that report cache reads (and writes) inside their input number (OpenAI style).
INSIDE_INPUT = {
    "codex_cli", "openai_api", "xai_api", "exaone_api", "compatible_api", "gemini_cli", "gemini_api"
}  # fmt: skip
# Of those, the providers whose reports may carry cache writes; a missing write count there leaves
# the fresh share unknown (it could hold writes).
WRITES_REPORTED = {"codex_cli", "openai_api"}
_MODEL = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:/@\[\]-]{0,199}")
_SESSION = re.compile(r"[A-Za-z0-9._:-]{1,100}")


def count(value):
    """A reported counter, or None when absent or not a sane non-negative integer."""
    return value if type(value) is int and 0 <= value <= LIMIT else None


def part(provider, model, *, observed, input_reported, output, cache_read=None, cache_write=None, ttl=None):
    """One model's counters, made disjoint by the provider's reporting contract."""
    model = model if isinstance(model, str) and _MODEL.fullmatch(model) else ""
    reported, read, written = count(input_reported), count(cache_read), count(cache_write)
    if provider in INSIDE_INPUT:
        # The input number includes cached reads and writes; fresh input is what is left, known
        # only when every part of the cache that the provider may report is known.
        # A write count that was given but is not a sane number is unknown, not zero.
        writes = written if provider in WRITES_REPORTED or cache_write is not None else 0
        cached = read + writes if read is not None and writes is not None else None
        fresh = reported - cached if reported is not None and cached is not None else None
        if reported is not None and (read or 0) + (written or 0) > reported:
            fresh = read = written = None  # Inconsistent report: keep only the provider's own input.
    else:
        fresh = reported
    value = {
        "model": model,
        "observed": bool(observed and model),
        "input": fresh,
        "output": count(output),
        "cache_read": read,
        "cache_write": written,
        "reported_input": reported,
    }
    if isinstance(ttl, dict):
        five, hour = count(ttl.get("5m")), count(ttl.get("1h"))
        if five is not None and hour is not None and (written is None or five + hour == written):
            value["cache_write_5m"], value["cache_write_1h"] = five, hour
    return value


def call(provider, scope, parts, *, resumed=False, session="", ttl=None, ttl_scope="usage"):
    """One provider response. ``ttl`` is a call-level lifetime split that no part could take,
    kept with the scope it was counted in."""
    parts = [p for p in parts if isinstance(p, dict)][:MAX_PARTS]
    value = {
        "provider": provider if isinstance(provider, str) and _MODEL.fullmatch(provider) else "",
        "scope": scope if scope in SCOPES else "usage",
        "resumed": bool(resumed),
        "session": session if isinstance(session, str) and _SESSION.fullmatch(session) else "",
        "parts": parts,
    }
    if isinstance(ttl, dict):
        five, hour = count(ttl.get("5m")), count(ttl.get("1h"))
        if five is not None and hour is not None:
            value["cache_write_ttl"] = {"5m": five, "1h": hour, "scope": ttl_scope if ttl_scope in SCOPES else "usage"}
    return value


def detail(*calls):
    """A record of one or more provider responses; {} when there is nothing to record."""
    kept = [c for c in calls if isinstance(c, dict) and c.get("parts")][:MAX_CALLS]
    return {"schema": SCHEMA, "calls": kept} if kept else {}


def merge(*details):
    """Several records of one paid node (repairs, fallbacks) as one record."""
    calls = []
    for item in details:
        if isinstance(item, dict) and item.get("schema") == SCHEMA:
            calls.extend(c for c in item.get("calls") or [] if isinstance(c, dict))
    return detail(*calls)


def valid(value):
    """``value`` when it has the shape this module writes, else {} (stored events stay readable)."""
    if not isinstance(value, dict) or value.get("schema") != SCHEMA or not isinstance(value.get("calls"), list):
        return {}
    return value if len(value["calls"]) <= MAX_CALLS else {}


def legacy(record):
    """The legacy ``usage`` counters the same responses give (tests compare the two)."""
    total = {}
    for item in valid(record).get("calls", []):
        inside = item.get("provider") in INSIDE_INPUT
        for p in item["parts"]:
            reported, read, written, output = p["reported_input"], p["cache_read"], p["cache_write"], p["output"]
            if reported is not None:
                # Legacy: Anthropic-style cache writes join the input; inside-input providers as reported.
                total["input_tokens"] = total.get("input_tokens", 0) + reported + (0 if inside else written or 0)
            if output is not None:
                total["output_tokens"] = total.get("output_tokens", 0) + output
            if read is not None:
                total["cached_input_tokens"] = total.get("cached_input_tokens", 0) + read
    return total

