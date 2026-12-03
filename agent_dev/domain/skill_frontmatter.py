"""SKILL.md front matter: the `name`/`description`/`roles` header every skill folder starts with.

Shared by the catalog store, project skills (.ai/skills) and the built-in role skills, so the
three read one format.
"""

from __future__ import annotations

import re


def frontmatter(text: str) -> dict:
    """name/description from SKILL.md front matter, including folded `>`/`|` scalars."""
    match = re.match(r"---\r?\n(.*?)\r?\n---", text, re.DOTALL)
    result: dict[str, str] = {}
    if not match:
        return result
    lines = match.group(1).splitlines()
    index = 0
    while index < len(lines):
        found = re.match(r"([A-Za-z_][\w-]*):\s*(.*)$", lines[index])
        index += 1
        if not found:
            continue
        key, value = found.group(1), found.group(2).strip()
        if value in {">", ">-", "|", "|-", ">+", "|+"}:
            block = []
            while index < len(lines) and (not lines[index].strip() or lines[index][:1].isspace()):
                block.append(lines[index].strip())
                index += 1
            value = (" " if value.startswith(">") else "\n").join(p for p in block if p)
        elif len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
            value = value[1:-1]
        result[key] = value
    return result


def skill_roles(value: str) -> list[str]:
    """`roles: [a, b]` as a sorted list; empty means every role."""
    value = value.strip().strip("[]")
    return sorted({part.strip().strip("\"'") for part in value.split(",") if part.strip().strip("\"'")})
