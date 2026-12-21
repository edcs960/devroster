"""Canonical serialization and secret-safe bounded content, without environment access."""

import bisect
import functools
import hashlib
import itertools
import json
import re
import urllib.parse
from typing import Any

from agent_dev.domain.honeytoken import DecoyText

# Values under matching keys are stored as "****" in events and artifacts. Name non-secret
# fields without these words (e.g. `resume_session`, not `resume_token`).
_SECRET_KEY = re.compile(
    r"(?:password|passwd|secret|token|api[_-]?key|authorization|private[_-]?key)", re.IGNORECASE
)
# Where a key may start. The earlier start (before T-155) stays for the backup check of stored
# data (``_STORED_TEXT``); the masking of new writes also starts after an encoded backslash escape.
_EARLIER_START = r"(?:(?<![A-Za-z0-9])|(?<=\\[nrtfvb])|(?<=%[0-9A-Fa-f]{2})|(?<=\\u[0-9A-Fa-f]{4}))"
_TOKEN_START = r"(?:" + _EARLIER_START + r"|(?<=%5[Cc][nrtfvb]))"
_TOKEN_END = r"(?![A-Za-z0-9])"
# Key formats found by their own prefix (T-133). Each is a published, fixed shape, so text that
# only mentions a prefix ("xoxb-…", "AKIA…") or a placeholder ("xoxb-your-token") stays intact.
# AWS's documented example key (ending in EXAMPLE) is left alone; Stripe test keys are not
# matched, only live ones. A match of these formats whose body after the prefix is one or two
# repeated characters ("glpat-xxxx…", "xoxb-0000-0000-xxxx") is a placeholder too (``_placeholder``, T-153).
_EARLIER_FORMATS = (
    r"sk-[A-Za-z0-9_-]{12,}",  # OpenAI, Anthropic
    r"gh[pousr]_[A-Za-z0-9_]{12,}",  # GitHub classic
)
_KEY_FORMATS = (
    *_EARLIER_FORMATS,
    "github" + r"_pat_[A-Za-z0-9_]{22,}",  # GitHub fine-grained (split: the commit guard flags the prefix)
    r"gl(?:pat|rt|dt|ptt|cbt|soat)-[A-Za-z0-9_-]{20,}",  # GitLab access, runner, deploy, trigger tokens
    # AWS key id: base32 only, so most upper-case identifiers with 0, 1, 8 or 9 stay intact.
    r"(?:AKIA|ASIA)(?![A-Z2-7]{9}EXAMPLE" + _TOKEN_END + r")[A-Z2-7]{16}" + _TOKEN_END,
    r"x(?:ox[a-z](?:\.xox[a-z])?|app)-[0-9]+-[A-Za-z0-9-]{10,}",  # Slack bot/user/app/refresh
    # Slack session cookie (URL-encoded, no number groups); stops before an encoded quote, '&',
    # '=', ';', ',' or space so the text around it in a URL-encoded value stays readable.
    r"xoxd-(?:[A-Za-z0-9+/=_-]|%(?!2[026Cc]|3[BbDd])[0-9A-Fa-f]{2}){20,}",
    r"AIza[0-9A-Za-z_-]{35}(?![A-Za-z0-9_-])",  # Google API key
    r"[rs]k_live_[A-Za-z0-9]{16,}",  # Stripe live
    r"whsec_[A-Za-z0-9]{24,}",  # Stripe webhook signing secret
)
_PEM = r"-----BEGIN [^-]*PRIVATE KEY-----[\s\S]*?-----END [^-]*PRIVATE KEY-----"
_SLASH = r"(?:/|\\{1,7}/|%(?:25){0,2}2[Ff])"  # plain, JSON-escaped up to three times, URL-encoded up to three times
_SECRET_TEXT = re.compile(
    # Token prefixes must start a word so "task-verify-…" or "risk-assessment-…" stay intact,
    # while escaped (\n, \t, \u0022) and URL-encoded (%3D, %22) neighbours still count as a start.
    # The start is checked once for all formats: one check per position keeps masking of large
    # logs as fast as with two formats.
    r"(?:" + _TOKEN_START + r"(?:" + "|".join(_KEY_FORMATS) + r")"
    # Slack incoming webhook and workflow trigger paths, plain, JSON-escaped or URL-encoded;
    # Slack's documented placeholder (T00000000/B00000000/XXXX…) stays.
    r"|(?i:hooks\.slack\.com" + _SLASH + r"(?:services|workflows|triggers)" + _SLASH + r")"
    r"(?!T0+" + _SLASH + r"B0+" + _SLASH + r"X+(?![A-Za-z0-9_-]))(?:[A-Za-z0-9_-]|" + _SLASH + r"){20,}"
    r"|" + _PEM + r")"
)
# The formats masked before T-133. Stored data written by an earlier version was masked with
# these only, so backup checks of rows and bundle files use them (``redact_stored``): a row
# holding a format added later is not proof of a broken masking, and refusing it would block
# every backup and restore of that workspace for good. New writes use ``_SECRET_TEXT``.
_STORED_TEXT = re.compile(r"(?:" + _EARLIER_START + r"(?:" + "|".join(_EARLIER_FORMATS) + r")|" + _PEM + r")")


# The prefixes of the formats added in T-133 (the webhook path has its own placeholder rule).
_NEWER_PREFIX = re.compile(
    "github" + r"_pat_|gl(?:pat|rt|dt|ptt|cbt|soat)-|AKIA|ASIA|x(?:ox[a-z](?:\.xox[a-z])?|app)-|AIza|[rs]k_live_|whsec_"
)


def _placeholder(token: str) -> bool:
    """A match of a format added in T-133 that is a documentation placeholder: everything after
    its prefix holds at most two distinct letters or digits ("glpat-xxxx…", "xoxb-0000-0000-xxxx").
    The whole body counts, so a real key followed by repeated characters is still masked; a real
    key's random body never qualifies. The earlier formats keep matching exactly as before."""
    prefix = _NEWER_PREFIX.match(token)
    if prefix is None:
        return False
    return len({c.lower() for c in token[prefix.end():] if c.isalnum()}) <= 2


def _masked(match: re.Match) -> str:
    token = match.group(0)
    return token if _placeholder(token) else "****"


class Unmasked(str):
    """Machine data that holds no secret value by construction (hex of file names and digests):
    stored as is. Masking a registered value inside it would only corrupt it (a value such as
    "1" occurs in any hex text)."""


def redact(value: Any, secrets: tuple[str, ...] = ()) -> Any:
    return _redact(value, secrets, _SECRET_TEXT, True)


def redact_stored(value: Any, secrets: tuple[str, ...] = ()) -> Any:
    """``redact`` with the formats stored data was masked with (see ``_STORED_TEXT``), and the
    spellings of registered values it looked for (raw and JSON, not the URL forms of T-155)."""
    return _redact(value, secrets, _STORED_TEXT, False)


def _redact(value: Any, secrets: tuple[str, ...], text: re.Pattern, encoded: bool) -> Any:
    if isinstance(value, Unmasked):
        return str(value)
    if isinstance(value, dict):
        result: dict[str, Any] = {}
        for k, v in value.items():
            key = str(k)
            result[_stored_key(key, secrets, encoded, result)] = (
                "****"
                if _SECRET_KEY.search(key)
                and isinstance(v, (str, dict, list))
                and v
                and not (key == "token_mode" and isinstance(v, str) and v in {"off", "balanced", "aggressive"})
                and not (key == "token_measurement" and isinstance(v, str) and v in {"estimated", "actual"})
                and not key.endswith(("_ref", "_refs"))
                else _redact(v, secrets, text, encoded)
            )
        return result
    if isinstance(value, (list, tuple)):
        return [_redact(item, secrets, text, encoded) for item in value]
    if isinstance(value, str):
        # Every spelling of a registered value is found in the original text and replaced once
        # (T-27 2/2): replacing one value after another could cut a longer value written in its
        # JSON-escaped form, which the masking applied when content is sent would then miss.
        # A value made of "*" only is what masking writes: masking it again would only grow the
        # text (each "*" becomes "****") and never settle (T-155).
        return _mask_all(value, tuple(s for s in secrets if s.strip("*")), text, encoded)
    return value


def _stored_key(key: str, secrets: tuple[str, ...], encoded: bool, taken: dict[str, Any]) -> str:
    """``key`` with decoy values masked (T-143: a decoy written as an object key), made longer when
    it would replace a key already kept, so neither value is lost. Only decoys: a registered value
    may be any string (``id`` would take a required field away), and keys were never masked with
    those; a decoy is random text of 16 or more characters, no field name and no number."""
    values = tuple(s for s in secrets if isinstance(s, DecoyText))
    masked = _apply(key, _spans(key, values, None, encoded)) if values else key
    name = masked
    while name in taken:  # one more "*": no character a registered value could be made of
        name += "*"
    return name


@functools.lru_cache(maxsize=64)
def _shortest(secrets: tuple[str, ...]) -> int:
    """The length of the shortest value: no spelling of a value (escaped, encoded or inside an
    escaped literal) is shorter than the value, so shorter text holds none."""
    return min((len(secret) for secret in secrets if secret), default=0)


def _mask_all(value: str, secrets: tuple[str, ...], text: re.Pattern, encoded: bool = True) -> str:
    """Registered values and key formats masked together (T-153): spans of both are found in the
    original text and merged, so a registered value that is part of a key no longer leaves the
    rest of the key behind (masking the value first broke the key's shape for the pattern).
    An escaped JSON literal holding a registered value is masked the same way inside, so a key
    in it is masked whole too; other formats in a literal are caught by the pass over the result."""
    def inner(decoded, values):
        return _mask_all(decoded, values, text, encoded)

    registered = _spans(value, secrets, inner, encoded)
    if not registered:
        return text.sub(_masked, value)
    found = [(m.start(), m.end(), None) for m in text.finditer(value) if not _placeholder(m.group(0))]
    masked = text.sub(_masked, _apply(value, _merge(registered + found)))
    # Masking can bring a value next to text that completes another spelling of it (a value
    # ending in a quote at the end of a JSON literal): masked again until nothing changes, so
    # masking what is already masked changes nothing (a stored draft is confirmed, T-155).
    for _ in range(2):
        again = _apply(masked, _spans(masked, secrets, inner, encoded))
        again = text.sub(_masked, again)
        if again == masked:
            break
        masked = again
    return masked


class OutboundCollision(ValueError):
    """Masking would merge two object keys of content about to be sent."""


# A JSON string literal inside other text (a code block in a description, a stored payload).
_LITERAL = re.compile(r'"(?:[^"\\\n]|\\.)*"')


def _forms(secret: str, encoded: bool = True) -> list[str]:
    """A value as written raw and as JSON writes it inside a string (quotes, newlines, non-ASCII
    escaped). Other spellings of the same string (``\\/``, ``\\u`` for any letter) are found
    by decoding the JSON string literals of the text (``_literals``)."""
    forms = [secret, json.dumps(secret, ensure_ascii=False)[1:-1], json.dumps(secret)[1:-1]]
    # As a URL or form value writes it (T-155): upper- and lower-case escapes, "+" or "%20".
    for written in (urllib.parse.quote(secret, safe=""), urllib.parse.quote_plus(secret, safe="")) if encoded else ():
        forms += [written, re.sub(r"%[0-9A-F]{2}", lambda escape: escape.group(0).lower(), written)]
    return list(dict.fromkeys(forms))


@functools.lru_cache(maxsize=64)
def _all_forms(secrets: tuple[str, ...], encoded: bool = True) -> tuple[str, ...]:
    return tuple(dict.fromkeys(form for secret in secrets if secret for form in _forms(secret, encoded)))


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


def unescaped(text: str) -> str:
    """``text`` with every JSON escape written as the character it stands for, quoted or not (an
    escape JSON does not know stays as written; surrogate pairs stay two characters). No map back
    to ``text`` is built: a large answer is decoded in one pass."""
    return _ESCAPE.sub(_one_escape, text) if "\\" in text else text


def _one_escape(match: re.Match[str]) -> str:
    code: str = match.group(1)
    if len(code) == 5:
        return chr(int(code[1:], 16))
    return _ESCAPES.get(code, match.group(0))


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


def _raw_holds(text: str, secrets: tuple[str, ...], encoded: bool = True) -> bool:
    return any(form in text for form in _all_forms(tuple(secrets), encoded)) or any(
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


def _escaped_literals(text: str, shortest: int = 0):
    """(start, end, decoded) of the JSON string literals in ``text`` that hold an escape, i.e.
    whose decoded value is spelled differently (literals without one are covered by the raw
    search). Every quote is tried as a start: a quote in prose before a JSON example must not make
    the scan step over the opening quote of a value. Literals whose content is shorter than
    ``shortest`` are not decoded (no value fits in them)."""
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
        if match and match.end() - match.start() - 2 >= shortest:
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
    return _apply(text, _spans(text, secrets))


def _apply(text: str, merged: list[tuple[int, int, str | None]]) -> str:
    if not merged:
        return text
    parts, position = [], 0
    for begin, end, replacement in merged:
        parts += [text[position:begin], "****" if replacement is None else replacement]
        position = end
    parts.append(text[position:])
    return "".join(parts)


def _spans(text: str, secrets: tuple[str, ...], inner=None, encoded: bool = True) -> list[tuple[int, int, str | None]]:
    """The places ``_mask_text`` replaces, merged: (start, end, replacement or None for ****).
    ``inner`` masks the decoded content of an escaped literal (default ``_mask_text``)."""
    if not secrets or len(text) < _shortest(tuple(secrets)):
        return []
    spans: list[tuple[int, int, str | None]] = []
    for form in _all_forms(tuple(secrets), encoded):
        at = text.find(form)
        while at != -1:
            spans.append((at, at + len(form), None))
            at = text.find(form, at + 1)
    spans += [(begin, end, None) for begin, end in _escaped_spans(text, secrets)]
    for begin, end, decoded in _holding(list(_escaped_literals(text, _shortest(tuple(secrets)))), tuple(secrets), encoded):
        masked = (inner or _mask_text)(decoded, secrets)
        if masked != decoded:  # rewritten only when something in it is masked: escapes kept
            spans.append((begin, end, _encoded(masked)))
    return _merge(spans)


def value_spans(text: str, secrets: tuple[str, ...]) -> list[tuple[int, int]]:
    """Every place a value is found in ``text`` as ``redact`` finds it (each spelling, values
    written with JSON escapes, and the whole of an escaped JSON string literal that holds one),
    one by one and not merged: a caller that maps the places back to the lines it read drops a
    place that runs over a line end without losing another one inside the line (T-192)."""
    secrets = tuple(secrets)
    if not secrets or len(text) < _shortest(secrets):
        return []
    found: set[tuple[int, int]] = set()
    for form in _all_forms(secrets):
        at = text.find(form)
        while at != -1:
            found.add((at, at + len(form)))
            at = text.find(form, at + 1)
    found.update(_escaped_spans(text, secrets))
    for begin, end, _decoded in _holding(list(_escaped_literals(text, _shortest(secrets))), secrets, True):
        found.add((begin, end))
    return sorted(found)


def _holding(
    literals: list[tuple[int, int, str]], secrets: tuple[str, ...], encoded: bool
) -> list[tuple[int, int, str]]:
    """The literals whose decoded text holds a value (as ``holds_value`` decides), found with one
    search of each spelling over all of them: one search per literal made text of many short
    escaped literals slow to mask with a long list (T-143)."""
    shortest = _shortest(secrets)
    literals = [literal for literal in literals if len(literal[2]) >= shortest]
    if not literals:
        return []
    joined = "\0".join(decoded for _begin, _end, decoded in literals)
    starts = list(itertools.accumulate((len(decoded) + 1 for _b, _e, decoded in literals[:-1]), initial=0))
    found: set[int] = set()
    for form in _all_forms(secrets, encoded):
        at = joined.find(form)
        while at != -1:
            index = bisect.bisect_right(starts, at) - 1
            if at + len(form) <= starts[index] + len(literals[index][2]):  # inside one literal
                found.add(index)
            at = joined.find(form, at + 1)
    return [
        literal
        for index, literal in enumerate(literals)
        if index in found or ("\\" in literal[2] and holds_value(literal[2], secrets, encoded))
    ]


def _merge(spans: list[tuple[int, int, str | None]]) -> list[tuple[int, int, str | None]]:
    spans = sorted(spans, key=lambda span: (span[0], span[0] - span[1]))  # by start, the longest first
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


def holds_value(value: Any, secrets: tuple[str, ...], encoded: bool = True) -> bool:
    """Whether any key or string inside ``value`` holds one of ``secrets``: raw, JSON-escaped, or
    inside an escaped JSON string literal of the text in any spelling (nested JSON included).
    ``encoded`` False leaves out the URL spellings (the backup check, T-155)."""
    if isinstance(value, str):
        return _raw_holds(value, secrets, encoded) or any(
            holds_value(decoded, secrets, encoded) for _begin, _end, decoded in _escaped_literals(value)
        )
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return holds_value(str(value), secrets, encoded)  # a registered value stored as a JSON number
    if isinstance(value, dict):
        return any(holds_value(str(k), secrets, encoded) or holds_value(v, secrets, encoded) for k, v in value.items())
    if isinstance(value, (list, tuple)):
        return any(holds_value(item, secrets, encoded) for item in value)
    return False


def canonical(value: Any) -> str:
    return json.dumps(
        value, sort_keys=True, ensure_ascii=False, separators=(",", ":"), allow_nan=False
    )


def digest(value: Any) -> str:
    return hashlib.sha256(canonical(value).encode()).hexdigest()


def content_digest(content: bytes) -> str:
    return hashlib.sha256(content).hexdigest()
