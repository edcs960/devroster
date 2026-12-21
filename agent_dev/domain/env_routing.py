"""Environment variable names that change where AI requests go or how they are sent (T-58, D7).

Shown as a warning in the trust review list; nothing is blocked by name (a user may set them on
purpose for a company proxy or a gateway). One place for the list.
"""

from __future__ import annotations

from agent_dev.domain.exec_policy import PROXY

PREFIXES = ("ANTHROPIC_", "CLAUDE_", "OPENAI_", "CODEX_", "GEMINI_", "GOOGLE_")
SUFFIXES = ("_BASE_URL",)
NAMES = frozenset({*PROXY, "NODE_OPTIONS", "NODE_EXTRA_CA_CERTS"})  # the proxy list is exec_policy's (T-183)


def routes_ai_requests(name: str) -> bool:
    upper = name.upper()
    return upper in NAMES or upper.startswith(PREFIXES) or upper.endswith(SUFFIXES)
