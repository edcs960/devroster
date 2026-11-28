"""The one rule for a resumable conversation id (T-49, D6).

A session id comes from a CLI's event stream, is kept in the state DB as ``provider:ID`` and
later becomes a command-line argument (`codex exec resume <ID>`, `claude --resume <ID>`). It is the
only value that reaches a runner's argv from a stored record rather than an approved snapshot,
so it is checked where it is read, where it is taken back out of the DB, and right before a run:
letters and digits first (never an option), then letters, digits, `_` and `-`, 100 at most.
"""

from __future__ import annotations

import re

PATTERN = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,99}")
PROVIDERS = frozenset({"claude_cli", "codex_cli", "gemini_cli"})  # CLIs that resume a conversation


def valid(value) -> bool:
    return isinstance(value, str) and PATTERN.fullmatch(value) is not None


def split(stored) -> tuple[str, str]:
    """(provider, id) of a stored ``provider:ID``; ("", "") when it is not one."""
    if not isinstance(stored, str) or ":" not in stored:
        return "", ""
    provider, _, value = stored.partition(":")
    # Which CLI may resume it is the adapter's own prefix check; here only the shape counts.
    return (provider, value) if provider and valid(value) else ("", "")
