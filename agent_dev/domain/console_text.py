"""Browser console errors from a preview capture, made safe to store and show (T-18).

The text comes from the page under review, so it is untrusted and may carry personal data or
credentials that are not registered secrets. Registered secrets are masked by the caller first
(``public``), on the full text; these rules then remove what can be recognised without knowing
the value, and only then is the text cut to its display length.
"""

import re
from urllib.parse import urlsplit

TEXT_LIMIT = 300
SOURCE_LIMIT = 200
MAX_ENTRIES = 50

# Each pattern starts only where a word starts, so a long text is scanned once (no re-scan per position).
_EMAIL = re.compile(r"(?<![\w.+-])[\w.+-]+@[\w-]+(?:\.[\w-]+)+")
_URL = re.compile(r"\b(?:https?|wss?)://[^\s'\"<>()]+", re.IGNORECASE)
_DATA_URL = re.compile(r"\b(?:data|blob):[^\s'\"<>()]+", re.IGNORECASE)
# "name: value" / "name=value" / JSON "name":value. The scanner reads forward once: the name and
# separator first, then the whole value only when the name holds a credential word.
_NAME = re.compile(r"(?<![\w-])([\"']?)([\w-]+)\1(\s*[:=]\s*)")
_CREDENTIAL_WORD = re.compile(
    r"password|passwd|pwd|token|secret|api[_-]?key|access[_-]?key|authorization|session[_-]?id|cookie",
    re.IGNORECASE,
)
# Header-like names whose value runs to the end of the line (a scheme and its value, several cookies).
_LINE_WORD = re.compile(r"cookie|authorization", re.IGNORECASE)
_BARE_END = re.compile(r"[\s,;&}\]]")
_BEARER = re.compile(r"\b(bearer|basic)\s+[A-Za-z0-9._~+/=-]{8,}", re.IGNORECASE)
_HOME = re.compile(r"(/Users/|/home/|[A-Za-z]:\\\\?Users\\\\?)[^/\\\s'\"]+", re.IGNORECASE)


def _bare_url(match):
    """scheme://host/path only: no user info, query or fragment."""
    try:
        parts = urlsplit(match.group(0))
        host = parts.hostname or ""
        port = f":{parts.port}" if parts.port else ""
    except ValueError:
        return "[주소]"
    return f"{parts.scheme}://{host}{port}{parts.path}"


def _string_end(text, i):
    """Index after the quoted string starting at ``i`` (escapes honoured; the text end if open)."""
    quote, i = text[i], i + 1
    while i < len(text):
        if text[i] == "\\":
            i += 2
        elif text[i] == quote:
            return i + 1
        else:
            i += 1
    return len(text)


def _line_end(text, i):
    found = text.find("\n", i)
    return len(text) if found < 0 else found


def _value_end(text, i, cookie):
    """Index after the value starting at ``i``: a whole string, a whole nested array or object,
    the rest of the line for a Cookie header, or a bare word."""
    if i >= len(text):
        return i
    if text[i] in "\"'":
        return _string_end(text, i)
    if text[i] in "[{":
        depth = 0
        while i < len(text):
            char = text[i]
            if char in "\"'":
                i = _string_end(text, i)
                continue
            depth += char in "[{"
            depth -= char in "]}"
            i += 1
            if depth == 0:
                return i
        return len(text)
    if cookie:
        return _line_end(text, i)
    found = _BARE_END.search(text, i)
    return found.start() if found else len(text)


def _mask_credentials(text):
    """Mask the whole value after each credential name; other names' values are read on as text."""
    out, pos = [], 0
    while (match := _NAME.search(text, pos)) is not None:
        if _CREDENTIAL_WORD.search(match.group(2)):
            start = match.end()
            line = bool(_LINE_WORD.search(match.group(2)))
            if line:  # a header: the rest of its line (or its quoted string), whatever follows
                end = _string_end(text, start) if start < len(text) and text[start] in "\"'" else _line_end(text, start)
            elif text.startswith("[가림]", start):  # the marker as printed by the page: the word goes
                found = _BARE_END.search(text, start + len("[가림]"))
                end = found.start() if found else len(text)
            else:
                end = _value_end(text, start, False)
            out.append(text[pos:start] + "[가림]")
            pos = max(end, start)
        else:
            out.append(text[pos : match.end()])
            pos = match.end()
    out.append(text[pos:])
    return "".join(out)


def scrub(text):
    """Remove what looks like personal data or a credential (run once, when an entry is stored)."""
    # A lone surrogate (a page can print one) cannot be stored as UTF-8: replace it first.
    text = str(text).encode("utf-8", "replace").decode("utf-8")
    # Credentials first, on the original text: later replacements must not move a value's end.
    text = _mask_credentials(text)
    text = _DATA_URL.sub(lambda m: m.group(0).split(":", 1)[0] + ":…", text)
    text = _URL.sub(_bare_url, text)
    text = _EMAIL.sub("[이메일]", text)
    text = _BEARER.sub(lambda m: m.group(1) + " [가림]", text)
    return _HOME.sub(lambda m: m.group(1) + "[사용자]", text)


def source(url, line):
    """Where an error was printed: origin and path plus line, or a placeholder."""
    if not isinstance(url, str) or not url:
        return ""
    url = url.encode("utf-8", "replace").decode("utf-8")
    if url.split(":", 1)[0].lower() in {"data", "blob"}:
        return "(인라인 스크립트)"
    try:
        parts = urlsplit(url)
        host, port = parts.hostname or "", f":{parts.port}" if parts.port else ""
    except ValueError:  # e.g. a port that is not a number (a script can name its own source)
        return ""
    if parts.scheme not in {"http", "https"}:
        return ""
    where = f"{parts.scheme}://{host}{port}{parts.path}"
    return where + (f":{line}" if isinstance(line, int) and not isinstance(line, bool) and line > 0 else "")


def entries(raw, public, dropped=0):
    """(entries, total, truncated) from the worker's raw events.

    Each raw event: {kind: console|exception, text, url, line (1-based)}. Identical entries are
    merged with a count; ``total`` counts every event including the ``dropped`` ones the worker
    could not keep, ``truncated`` says entries were left out.
    """
    dropped = dropped if isinstance(dropped, int) and not isinstance(dropped, bool) and dropped > 0 else 0
    # Identical events are counted before the (costlier) masking, so a repeated error costs once.
    seen, total = {}, dropped
    for event in raw if isinstance(raw, list) else []:
        if not isinstance(event, dict):
            continue
        kind = "exception" if event.get("kind") == "exception" else "console"
        key = (kind, str(event.get("text") or ""), event.get("url"), event.get("line"))
        seen[key] = seen.get(key, 0) + 1
        total += 1
    merged = {}
    for (kind, text, url, line), count in seen.items():
        text = scrub(public(text))[:TEXT_LIMIT]
        where = scrub(public(source(url, line)))[:SOURCE_LIMIT]
        merged[(kind, text, where)] = merged.get((kind, text, where), 0) + count
    rows = [{"kind": k, "text": t, "source": w, "count": c} for (k, t, w), c in merged.items()]
    return rows[:MAX_ENTRIES], total, len(rows) > MAX_ENTRIES or dropped > 0


def shown(rows, public):
    """Stored entries with today's registered secrets masked again (secrets registered after the
    capture). The pattern rules already ran when the entries were stored."""
    return [
        dict(row, text=public(str(row.get("text", "")))[:TEXT_LIMIT], source=public(str(row.get("source", "")))[:SOURCE_LIMIT])
        for row in rows if isinstance(row, dict)
    ]  # fmt: skip
