"""When an AI API call is sent again, and after how long (T-38, audit #4).

Pure: the caller passes the clock and the random unit. A request the server refused as
temporary (408, 409, 425, 429 and the overload/gateway 5xx) is sent again inside one call's
deadline, at most ``MAX_TRIES`` times in all, after an exponential wait with jitter or the wait
the provider asked for (capped). Requests the server answered otherwise, or that may already
have been billed, are never sent again (that is decided by the caller from where it failed).
"""

from __future__ import annotations

import math
import re
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime

MAX_TRIES = 4  # sends in all, the first included
BASE = 2.0  # the n-th retry waits within [BASE·2^(n-1)/2, BASE·2^(n-1)] seconds: 1–2, 2–4, 4–8
MAX_HINT = 60.0  # a longer wait asked by the provider is not waited for
MIN_TRY = 5.0  # a retry needs at least this much time left after its wait
HEADER_WIDTH = 64  # header values longer than this are not read

RETRYABLE = frozenset({408, 409, 425, 429, 500, 502, 503, 504, 529, 520, 521, 522, 523, 524})
_DURATION = re.compile(r"(?:(\d{1,4})h)?(?:(\d{1,4})m(?!s))?(?:(\d{1,6}(?:\.\d{1,6})?)s)?(?:(\d{1,9})ms)?")
_SECONDS = re.compile(r"\d{1,9}(?:\.\d{1,6})?")


CONNECTION = "connection"  # the request never fully reached the server (refused, reset while sending)


def retryable_status(status) -> bool:
    return status == CONNECTION or (isinstance(status, int) and not isinstance(status, bool) and status in RETRYABLE)


def header(headers, name):
    """The first value of ``name`` (case-insensitive), or None when absent or too long."""
    if headers is None:
        return None
    getter = getattr(headers, "get", None)
    value = getter(name) if getter else None
    if value is None and isinstance(headers, dict):
        value = next((v for k, v in headers.items() if str(k).lower() == name.lower()), None)
    if isinstance(value, (list, tuple)):
        value = value[0] if value else None
    if not isinstance(value, str) or len(value) > HEADER_WIDTH:
        return None
    return value.strip()


def _seconds(text):
    if text is not None and text.isdigit() and len(text) > 9:
        return float("1e9")  # absurdly long, but a number: over the cap, so the call stops
    if text is None or not _SECONDS.fullmatch(text):
        return None
    try:
        value = float(text)
    except ValueError:
        return None
    return value if math.isfinite(value) and value >= 0 else None


def _duration(text):
    """Go-style durations OpenAI and xAI use: "1s", "6m0s", "20ms", "1h2m3.5s"."""
    if not text:
        return None
    match = _DURATION.fullmatch(text)
    if not match or not any(match.groups()):
        return None
    hours, minutes, seconds, millis = match.groups()
    return (int(hours or 0) * 3600 + int(minutes or 0) * 60 + float(seconds or 0) + int(millis or 0) / 1000)


def _instant(text):
    """An HTTP date or an RFC 3339 time as a UTC datetime, or None."""
    if not text:
        return None
    try:
        moment = datetime.fromisoformat(text)  # 3.11+: "Z" is accepted
    except ValueError:
        try:
            moment = parsedate_to_datetime(text)
        except (TypeError, ValueError, IndexError, OverflowError):
            return None
    return moment if moment.tzinfo else moment.replace(tzinfo=UTC)


def _base(headers, now):
    """The time the response was made (its Date header), so the server's clock is compared with
    itself; ``now`` (epoch seconds) when it has none."""
    moment = _instant(header(headers, "date"))
    return moment.timestamp() if moment else now


def hint_seconds(status, headers, body, now) -> float | None:
    """The wait the provider asked for, in seconds, or None.

    Order: ``retry-after-ms``, ``Retry-After`` (seconds or an HTTP date), then for 429 only the
    reset of an exhausted rate limit (Anthropic ``anthropic-ratelimit-*``, OpenAI/xAI
    ``x-ratelimit-*``) or Gemini's ``RetryInfo``. Past times give 0; malformed values None."""
    millis = _seconds(header(headers, "retry-after-ms"))
    if millis is not None:
        return millis / 1000
    after = header(headers, "retry-after")
    if after is not None:
        value = _seconds(after)
        if value is not None:
            return value
        moment = _instant(after)
        if moment is not None:
            return max(0.0, moment.timestamp() - _base(headers, now))
        return None
    if status != 429:
        return None
    waits = []
    for kind in ("requests", "tokens", "input-tokens", "output-tokens"):
        if header(headers, f"anthropic-ratelimit-{kind}-remaining") == "0":
            moment = _instant(header(headers, f"anthropic-ratelimit-{kind}-reset"))
            if moment is not None:
                waits.append(max(0.0, moment.timestamp() - _base(headers, now)))
        if header(headers, f"x-ratelimit-remaining-{kind}") == "0":
            value = _duration(header(headers, f"x-ratelimit-reset-{kind}"))
            if value is not None:
                waits.append(value)
    if waits:
        return max(waits)
    return _retry_info(body)


def _retry_info(body):
    """Gemini: ``error.details[@type=…RetryInfo].retryDelay`` ("37s")."""
    error = body.get("error") if isinstance(body, dict) else None
    details = error.get("details") if isinstance(error, dict) else None
    for item in details if isinstance(details, list) else []:
        if isinstance(item, dict) and str(item.get("@type", "")).endswith("RetryInfo"):
            delay = item.get("retryDelay")
            if isinstance(delay, str) and len(delay) <= HEADER_WIDTH:
                return _duration(delay)
    return None


def quota_spent(status, body) -> bool:
    """OpenAI's 429 ``insufficient_quota``: no wait helps, the plan is out of credit."""
    error = body.get("error") if isinstance(body, dict) else None
    return status == 429 and isinstance(error, dict) and error.get("code") == "insufficient_quota"


def backoff(number, unit) -> float:
    """The wait before the ``number``-th retry (1-based): half to all of BASE·2^(number-1)."""
    top = BASE * 2 ** (number - 1)
    return top * (0.5 + 0.5 * min(max(unit, 0.0), 1.0))


def plan(status, number, hint, now, deadline, *, unit=0.5, should_retry=None, quota=False):
    """``(seconds, "")`` to wait and send again, or ``(None, reason)`` to stop, after the ``number``-th send failed with
    ``status``; ``now``/``deadline`` on one monotonic clock. ``should_retry``: the provider's
    ``x-should-retry`` header (only "false" counts: it never makes a status retryable); ``unit``:
    a random number in [0, 1] for the jitter."""
    if number >= MAX_TRIES:
        return None, "tries"
    if not retryable_status(status):
        return None, "status"
    if should_retry == "false":
        return None, "provider"
    if quota:
        return None, "quota"
    if hint is not None and hint > MAX_HINT:
        return None, "hint"
    delay = max(hint or 0.0, backoff(number, unit))  # never sooner than the backoff
    return (None, "time") if now + delay + MIN_TRY > deadline else (delay, "")
