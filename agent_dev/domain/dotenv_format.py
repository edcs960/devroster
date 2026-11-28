"""`.env` parsing that gives the same result as the dotenv `parse` Gemini CLI bundles (T-58, D12).

Gemini CLI 0.71.1 bundles dotenv 17.1.0. Its `parse` runs one JavaScript regular expression over
the text; this module is that expression and that function translated with JavaScript's meaning
kept where Python differs (``\\w`` is ASCII, ``\\s`` and ``trim`` include U+FEFF and the other
Unicode spaces, ``.``, ``^`` and ``$`` also treat U+2028/U+2029 as line ends, ``obj["__proto__"]``
stores nothing). tests/fixtures/dotenv_golden.json holds the real dotenv's output for fixed
inputs (scripts/verify_gemini_env.py); refresh it whenever the Gemini CLI version changes.

Used by both the Gemini login judgment (adapters.gemini_login) and the run environment
(runners.gemini_env) so the file that decides the login kind is read exactly as Gemini reads it.
"""

from __future__ import annotations

import re

# JavaScript \s and String.prototype.trim (WhiteSpace + LineTerminator).
_SPACE = (
    "\t\n\v\f\r   "
    + "".join(chr(code) for code in range(0x2000, 0x200B))
    + "    　﻿"
)
_S = f"[{_SPACE}]"
_LINE_END = "\n\r  "
_DOT = f"[^{_LINE_END}]"
_BOL = f"(?:(?<=[{_LINE_END}])|(?<![\\s\\S]))"  # ^ with the m flag
_EOL = f"(?=[{_LINE_END}]|(?![\\s\\S]))"  # $ with the m flag

# var LINE = /(?:^|^)\s*(?:export\s+)?([\w.-]+)(?:\s*=\s*?|:\s+?)(\s*'(?:\\'|[^'])*'|\s*"(?:\\"|[^"])*"|\s*`(?:\\`|[^`])*`|[^#\r\n]+)?\s*(?:#.*)?(?:$|$)/mg
_LINE = re.compile(
    f"{_BOL}{_S}*(?:export{_S}+)?([A-Za-z0-9_.-]+)(?:{_S}*={_S}*?|:{_S}+?)"
    f"({_S}*'(?:\\\\'|[^'])*'|{_S}*\"(?:\\\\\"|[^\"])*\"|{_S}*`(?:\\\\`|[^`])*`|[^#\r\n]+)?"
    f"{_S}*(?:#{_DOT}*)?{_EOL}"
)
# value.replace(/^(['"`])([\s\S]*)\1$/mg, "$2")
_QUOTED = re.compile(f"{_BOL}(['\"`])([\\s\\S]*)\\1{_EOL}")


def parse(text: str) -> dict[str, str]:
    """Names and values as dotenv's parse returns them; a later line with the same name wins."""
    lines = re.sub("\r\n?", "\n", text)
    values: dict[str, str] = {}
    for match in _LINE.finditer(lines):
        name = match.group(1)
        value = (match.group(2) or "").strip(_SPACE)
        quote = value[:1]
        value = _QUOTED.sub(r"\2", value)
        if quote == '"':
            value = value.replace("\\n", "\n").replace("\\r", "\r")
        if name == "__proto__":
            continue  # a JavaScript object ignores a string assigned to __proto__
        values[name] = value
    return values


def parse_bytes(data: bytes) -> dict[str, str]:
    """Node's readFileSync(path, "utf-8"): invalid bytes become U+FFFD, a BOM is kept (and then
    skipped as whitespace by the pattern)."""
    return parse(data.decode("utf-8", errors="replace"))


# Any `name =` or `name:` at a line start, including lines inside multi-line quoted values: a
# superset of the names parse() can return, for hiding names without trusting the parse.
_ANY_NAME = re.compile(f"{_S}*(?:export{_S}+)?([A-Za-z0-9_.-]+){_S}*[=:]")


def names_anywhere(text: str) -> list[str]:
    """Every name a line of ``text`` could assign, in order, without duplicates."""
    seen: dict[str, None] = {}
    for line in re.split(f"[{_LINE_END}]", text):
        match = _ANY_NAME.match(line)
        if match:
            seen.setdefault(match.group(1))
    for name in parse(text):
        seen.setdefault(name)
    return list(seen)
