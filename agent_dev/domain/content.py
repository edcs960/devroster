"""Canonical serialization and secret-safe bounded content, without environment access."""

import bisect
import functools
import hashlib
import json
import re
from typing import Any

# Values under matching keys are stored as "****" in events and artifacts. Name non-secret
# fields without these words (e.g. `resume_session`, not `resume_token`).
_SECRET_KEY = re.compile(
    r"(?:password|passwd|secret|token|api[_-]?key|authorization|private[_-]?key)", re.IGNORECASE
)
_TOKEN_START = r"(?:(?<![A-Za-z0-9])|(?<=\\[nrtfvb])|(?<=%[0-9A-Fa-f]{2})|(?<=\\u[0-9A-Fa-f]{4}))"
_SECRET_TEXT = re.compile(
    # Token prefixes must start a word so "task-verify-…" or "risk-assessment-…" stay intact,
    # while escaped (\n, \t, \u0022) and URL-encoded (%3D, %22) neighbours still count as a start.
    r"(?:" + _TOKEN_START + r"sk-[A-Za-z0-9_-]{12,}|" + _TOKEN_START + r"gh[pousr]_[A-Za-z0-9_]{12,}|"
    r"-----BEGIN [^-]*PRIVATE KEY-----[\s\S]*?-----END [^-]*PRIVATE KEY-----)"
)


class Unmasked(str):
    """Machine data that holds no secret value by construction (hex of file names and digests):
    stored as is. Masking a registered value inside it would only corrupt it (a value such as
    "1" occurs in any hex text)."""


def redact(value: Any, secrets: tuple[str, ...] = ()) -> Any:
    if isinstance(value, Unmasked):
        return str(value)
    if isinstance(value, dict):
        return {
            str(k): (
                "****"
                if _SECRET_KEY.search(str(k))
                and isinstance(v, (str, dict, list))
                and v
                and not (str(k) == "token_mode" and isinstance(v, str) and v in {"off", "balanced", "aggressive"})
                and not (str(k) == "token_measurement" and isinstance(v, str) and v in {"estimated", "actual"})
                and not str(k).endswith(("_ref", "_refs"))
                else redact(v, secrets)
            )
            for k, v in value.items()
        }
    if isinstance(value, (list, tuple)):
        return [redact(item, secrets) for item in value]
    if isinstance(value, str):
        # Every spelling of a registered value is found in the original text and replaced once
        # (T-27 2/2): replacing one value after another could cut a longer value written in its
        # JSON-escaped form, which the masking applied when content is sent would then miss.
        return _SECRET_TEXT.sub("****", _mask_text(value, tuple(secrets)))
    return value


class OutboundCollision(ValueError):
    """Masking would merge two object keys of content about to be sent."""


# A JSON string literal inside other text (a code block in a description, a stored payload).
_LITERAL = re.compile(r'"(?:[^"\\\n]|\\.)*"')


def _forms(secret: str) -> list[str]:
    """A value as written raw and as JSON writes it inside a string (quotes, newlines, non-ASCII
    escaped). Other spellings of the same string (``\\/``, ``\\u`` for any letter) are found
    by decoding the JSON string literals of the text (``_literals``)."""
    forms = [secret, json.dumps(secret, ensure_ascii=False)[1:-1], json.dumps(secret)[1:-1]]
    return list(dict.fromkeys(forms))


@functools.lru_cache(maxsize=64)
def _all_forms(secrets: tuple[str, ...]) -> tuple[str, ...]:
    return tuple(dict.fromkeys(form for secret in secrets if secret for form in _forms(secret)))


def _unescaped(text: str) -> tuple[str, list[tuple[int, int, int]]]:
    """``text`` with every JSON escape written as the character it stands for, quoted or not
    (``\\/``, ``\\u0061``, surrogate pairs), and the segments (view start, text start, text
    length per view character: 1, or the escape's length) that map the view back to ``text``."""
    view: list[str] = []
    segments: list[tuple[int, int, int]] = []
    length, position = 0, 0
    escapes = list(_ESCAPE.finditer(text))
    index = 0
    while index < len(escapes):
        match = escapes[index]
        code = match.group(1)
        if len(code) == 5:
            char = chr(int(code[1:], 16))
            width = len(match.group(0))
            if 0xD800 <= ord(char) < 0xDC00 and index + 1 < len(escapes):
                after = escapes[index + 1]
                low = after.group(1)
                if after.start() == match.end() and len(low) == 5 and 0xDC00 <= int(low[1:], 16) < 0xE000:
                    char = chr(0x10000 + ((ord(char) - 0xD800) << 10) + (int(low[1:], 16) - 0xDC00))
                    width = after.end() - match.start()
                    index += 1
        elif code in _ESCAPES:
            char, width = _ESCAPES[code], 2
        else:
            index += 1
            continue  # not an escape JSON knows: left as written
        if match.start() > position:
            segments.append((length, position, 1))
            view.append(text[position : match.start()])
            length += match.start() - position
        segments.append((length, match.start(), width))
        view.append(char)
        length += 1
        position = match.start() + width
        index += 1
    segments.append((length, position, 1))
    view.append(text[position:])
    return "".join(view), segments


def _to_text(segments: list[tuple[int, int, int]], at: int, end: bool) -> int:
    """The ``text`` index of view index ``at`` (its end when ``end``)."""
    item = segments[bisect.bisect_right(segments, (at, float("inf"), 0)) - 1]
    begin = item[1] + (at - item[0]) * item[2] if item[2] == 1 else item[1]
    return begin + (item[2] if end else 0)


def _escaped_spans(text: str, secrets: tuple[str, ...]):
    """(start, end) in ``text`` of values written with JSON escapes anywhere, quoted or not."""
    if "\\" not in text:
        return
    view, segments = _unescaped(text)
    if view == text:
        return
    for secret in secrets:
        if not secret:
            continue
        at = view.find(secret)
        while at != -1:
            yield _to_text(segments, at, False), _to_text(segments, at + len(secret) - 1, True)
            at = view.find(secret, at + 1)


def _raw_holds(text: str, secrets: tuple[str, ...]) -> bool:
    return any(form in text for form in _all_forms(tuple(secrets))) or any(
        True for _span in _escaped_spans(text, secrets)
    )


_ESCAPES = {"n": "\n", "t": "\t", "r": "\r", "b": "\b", "f": "\f", "/": "/", "\\": "\\", '"': '"'}
_ESCAPE = re.compile(r"\\(u[0-9a-fA-F]{4}|.)", re.DOTALL)


def _decoded(literal: str) -> str | None:
    """The string a JSON string literal spells. Leniently: an escape JSON does not know (left by
    masking that cut one in half, e.g. ``\\****``) stays as written instead of hiding the rest."""
    try:
        value = json.loads(literal)
        return value if isinstance(value, str) else None
    except ValueError:
        pass

    def one(match: re.Match) -> str:
        code = match.group(1)
        if len(code) == 5:
            return chr(int(code[1:], 16))
        return _ESCAPES.get(code) or match.group(0)

    text = _ESCAPE.sub(one, literal[1:-1])
    try:
        return text.encode("utf-16", "surrogatepass").decode("utf-16")  # join surrogate pairs
    except UnicodeError:
        return text


_SURROGATE = re.compile("[\ud800-\udfff]")


def _encoded(text: str) -> str:
    """A JSON string literal for ``text``; a lone surrogate (from a lone ``\\ud800`` escape) is
    written as an escape again, so the result can still be encoded as UTF-8."""
    return _SURROGATE.sub(lambda m: f"\\u{ord(m.group()):04x}", json.dumps(text, ensure_ascii=False))


def _escaped_literals(text: str):
    """(start, end, decoded) of the JSON string literals in ``text`` that hold an escape, i.e.
    whose decoded value is spelled differently (literals without one are covered by the raw
    search). Every quote is tried as a start: a quote in prose before a JSON example must not make
    the scan step over the opening quote of a value."""
    if "\\" not in text:  # no escape at all: nothing is spelled differently
        return
    at = text.find('"')
    while at != -1:
        # A quote escaped in this text is content of an enclosing literal, searched once that
        # literal is decoded; trying it as a start here would rescan the literal for every one.
        before = at
        while before and text[before - 1] == "\\":
            before -= 1
        match = None if (at - before) % 2 else _LITERAL.match(text, at)
        if match:
            decoded = _decoded(match.group(0))
            if decoded is not None and decoded != match.group(0)[1:-1]:
                yield match.start(), match.end(), decoded
        at = text.find('"', at + 1)


def _mask_text(text: str, secrets: tuple[str, ...]) -> str:
    """``text`` with every spelling of a registered value replaced by ``****``.

    Every place to mask is found in the original text first and replaced once, so masking one
    value never hides another from the search: each spelling of a value (raw, JSON-escaped) and
    each escaped JSON string literal whose decoded content holds a value (masked inside and
    encoded again, so the surrounding JSON stays valid). A span inside a literal is left to the
    literal; spans that overlap otherwise are masked as one."""
    merged = _spans(text, secrets)
    if not merged:
        return text
    parts, position = [], 0
    for begin, end, replacement in merged:
        parts += [text[position:begin], "****" if replacement is None else replacement]
        position = end
    parts.append(text[position:])
    return "".join(parts)


def _spans(text: str, secrets: tuple[str, ...]) -> list[tuple[int, int, str | None]]:
    """The places ``_mask_text`` replaces, merged: (start, end, replacement or None for ****)."""
    if not secrets:
        return []
    spans: list[tuple[int, int, str | None]] = []
    for form in _all_forms(tuple(secrets)):
        at = text.find(form)
        while at != -1:
            spans.append((at, at + len(form), None))
            at = text.find(form, at + 1)
    spans += [(begin, end, None) for begin, end in _escaped_spans(text, secrets)]
    for begin, end, decoded in _escaped_literals(text):
        if holds_value(decoded, secrets):
            spans.append((begin, end, _encoded(_mask_text(decoded, secrets))))
    spans.sort(key=lambda span: (span[0], span[0] - span[1]))  # by start, the longest first
    merged: list[tuple[int, int, str | None]] = []
    for begin, end, replacement in spans:
        if merged and begin < merged[-1][1]:
            if end > merged[-1][1]:  # a partial overlap: the union is masked as a whole
                merged[-1] = (merged[-1][0], end, None)
            continue  # inside the previous span, which already masks it
        merged.append((begin, end, replacement))
    return merged


def cut(text: str, limit: int, secrets: tuple[str, ...] = ()) -> str:
    """``text[:limit]`` that never ends inside a registered value: a value cut in half would no
    longer be found by the masking applied when the text is sent, so it is masked here."""
    if len(text) <= limit:
        return text
    for begin, end, _replacement in _spans(text, secrets):
        if begin < limit < end:
            return text[:begin] + "****"
    return text[:limit]


def outbound_strings(value: Any, secrets: tuple[str, ...] = ()) -> Any:
    """Content about to be sent, with registered values replaced in every string and object key
    (registered values only: text patterns are masked where content is stored).

    The structure stays (the receiver relies on it): no key-name based masking. Strings are
    masked by ``_mask_text``, which also finds values inside JSON held in a string, however its
    literals are escaped. Two keys that become equal raise ``OutboundCollision`` rather than one
    silently replacing the other."""
    if isinstance(value, str):
        return _mask_text(value, secrets)
    if isinstance(value, dict):
        result: dict = {}
        for key, item in value.items():
            masked = _mask_text(str(key), secrets)
            if masked in result:
                raise OutboundCollision("masking would merge two keys")
            result[masked] = outbound_strings(item, secrets)
        return result
    if isinstance(value, (list, tuple)):
        return [outbound_strings(item, secrets) for item in value]
    if isinstance(value, (int, float)) and not isinstance(value, bool) and holds_value(value, secrets):
        return "****"  # a registered value stored as a JSON number
    return value


def outbound_text(text: str, secrets: tuple[str, ...] = ()) -> str:
    """A prompt about to be sent, masked like ``outbound_strings``; returned unchanged (same
    bytes, so prompt caching is not disturbed) when it holds no registered value."""
    if not secrets or not holds_value(text, secrets):
        return text
    return _mask_text(text, secrets)


def holds_value(value: Any, secrets: tuple[str, ...]) -> bool:
    """Whether any key or string inside ``value`` holds one of ``secrets``: raw, JSON-escaped, or
    inside an escaped JSON string literal of the text in any spelling (nested JSON included)."""
    if isinstance(value, str):
        return _raw_holds(value, secrets) or any(
            holds_value(decoded, secrets) for _begin, _end, decoded in _escaped_literals(value)
        )
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return holds_value(str(value), secrets)  # a registered value stored as a JSON number
    if isinstance(value, dict):
        return any(holds_value(str(k), secrets) or holds_value(v, secrets) for k, v in value.items())
    if isinstance(value, (list, tuple)):
        return any(holds_value(item, secrets) for item in value)
    return False


def canonical(value: Any) -> str:
    return json.dumps(
        value, sort_keys=True, ensure_ascii=False, separators=(",", ":"), allow_nan=False
    )


def digest(value: Any) -> str:
    return hashlib.sha256(canonical(value).encode()).hexdigest()


def content_digest(content: bytes) -> str:
    return hashlib.sha256(content).hexdigest()
