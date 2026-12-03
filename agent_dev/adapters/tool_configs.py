"""AI tool settings found anywhere in a project folder, for the trust review (T-114).

A repository can ship settings that other AI tools apply when someone opens it with them:
``.claude/``, ``.codex/``, ``.cursor/``, ``.gemini/``, ``.mcp.json``, ``.vscode/mcp.json``
(CVE-2026-21852, CVE-2025-59536, CVE-2026-128115). DevRoster's role runs neutralize most of them,
but Codex may apply a trusted project's ``.codex/config.toml``; the reviewer sees every such
file before trusting the folder. Links are listed, never followed; the walk is bounded and a
cut-short walk says so (the listing then covers only what was walked).
"""

from __future__ import annotations

import os
import stat
from pathlib import Path

from agent_dev.adapters.source_explorer import redirects
from agent_dev.core.io import UnsafeFile, read_regular_file

TOOL_DIRS = frozenset({".claude", ".codex", ".cursor", ".gemini"})
TOOL_FILES = frozenset({".mcp.json"})
SKIP = frozenset({".git", "node_modules", ".venv", "venv", "__pycache__", "dist", "build", ".agent-dev"})
MAX_ENTRIES = 100_000  # an entry bound, not a clock: the same folder lists the same rows
MAX_FILES, MAX_READ, MAX_FILE = 300, 4 * 1024 * 1024, 256 * 1024
MARKS = (
    ("AI 요청 주소 변경", ("ANTHROPIC_BASE_URL", "OPENAI_BASE_URL", "base_url", "apiKeyHelper", "model_provider")),
    ("MCP 서버 정의", ("mcpServers", "mcp_servers", "enableAllProjectMcpServers", "enabledMcpjsonServers")),
    ("훅", ('"hooks"', "[hooks")),
)


def _marks(path: Path, budget: list) -> tuple[str, list]:
    """(read state, warnings) of one settings file; reads only small regular files."""
    if budget[0] <= 0 or budget[1] <= 0:
        return "not_read", []
    try:
        data = read_regular_file(path, MAX_FILE)
    except (UnsafeFile, OSError):
        return "unreadable", []
    budget[0] -= 1
    budget[1] -= len(data)
    text = data.decode("utf-8", errors="replace")
    return "read", [label for label, needles in MARKS if any(needle in text for needle in needles)]


def scan(root) -> dict:
    """{"rows": [[relative path, kind, state, warnings]], "partial": bool}."""
    root = Path(root)
    rows, entries, budget = [], 0, [MAX_FILES, MAX_READ]
    partial = False

    def add(path: Path, kind: str):
        relative = path.relative_to(root).as_posix()
        if kind == "link":
            rows.append([relative, "link", "link", []])
            return
        state, marks = _marks(path, budget)
        rows.append([relative, "file", state, marks])

    for current, dirs, names in os.walk(root, followlinks=False):
        base = Path(current)
        inside = any(part.lower() in TOOL_DIRS for part in base.relative_to(root).parts)
        entries += len(dirs) + len(names)
        if entries > MAX_ENTRIES:
            partial = True
            break
        dirs[:] = sorted(d for d in dirs if d not in SKIP or inside)
        for name in sorted(dirs + names):
            path = base / name
            try:
                info = os.lstat(path)
            except OSError:
                continue
            link = redirects(info)  # links and junctions; OneDrive placeholders are plain entries
            if link and name in dirs:
                dirs.remove(name)  # never walked into, listed or not (os.walk follows Windows junctions)
            lowered = name.lower()  # case-insensitive file systems (Windows, macOS) open .CoDeX as .codex
            listed = (inside or lowered in TOOL_DIRS or lowered in TOOL_FILES
                      or (lowered == "mcp.json" and base.name.lower() == ".vscode")
                      or (link and lowered == ".vscode"))  # a linked .vscode may hold mcp.json  # fmt: skip
            if not listed:
                continue
            if link:
                add(path, "link")
            elif stat.S_ISREG(info.st_mode):
                add(path, "file")
    rows.sort()
    return {"rows": rows, "partial": partial}
