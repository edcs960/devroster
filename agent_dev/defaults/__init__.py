"""Built-in operating rules, roles, phase guides, skill and default pipeline config.

These files ship inside the package and are the only rule source: customer
project folders are never read for rules, so every installation runs the same
instructions. Repository-root copies used while developing this project are
generated from here by ``scripts/sync_defaults.py``.
"""

from __future__ import annotations

import re
from pathlib import Path

from agent_dev.core.io import read_text
from agent_dev.domain.content import content_digest, digest
from agent_dev.domain.skill_frontmatter import frontmatter, skill_roles

DEFAULTS_DIR = Path(__file__).resolve().parent
CONFIG_DEFAULTS_DIR = DEFAULTS_DIR / "config"

# The shared rules every role receives in its prompt: AGENTS.md only (plus a domain pack's
# section). Procedures that only some roles need are built-in role skills (ROLE_SKILLS_DIR),
# and the interactive dev-pipeline material (modes, handoff template) stays in that skill.
GLOBAL_RULE_FILES = (("AGENTS.md", "AGENTS.md"),)
ROLE_SKILLS_DIR = DEFAULTS_DIR / "role_skills"
_ROLE_SKILL_NAME = re.compile(r"^[a-z0-9][a-z0-9-]{0,63}$")

# Bundled path prefix -> repository-root prefix for scripts/sync_defaults.py.
ROOT_SYNC_MAP = (
    ("AGENTS.md", "AGENTS.md"),
    ("CLAUDE.md", "CLAUDE.md"),
    ("roles/", "agent/"),
    ("skills/", ".agents/skills/"),
    ("role_skills/", ".agents/skills/"),
    ("prompts/", "prompts/"),
)

ROLE_ALIASES = {"design": "designer"}


def role_name(role_file: str) -> str:
    stem = Path(role_file).stem
    return ROLE_ALIASES.get(stem, stem)


# Domain packs: a project's domain may replace bundled roles, phase guides and
# prompts with its own copies and append its own section to AGENTS.md. Everything else
# stays generic, so a project without a domain never receives another domain's rules.
DOMAINS_DIR = DEFAULTS_DIR / "domains"
GENERIC = "generic"


def domain_name(value) -> str:
    """A bundled domain pack name, or "generic"."""
    if (
        isinstance(value, str)
        and re.fullmatch(r"[a-z][a-z0-9-]{0,40}", value)
        and (DOMAINS_DIR / value).is_dir()
    ):
        return value
    return GENERIC


def bundled_path(relative: str, domain: str | None = None) -> Path:
    """The domain pack's copy of a bundled file when it has one, else the generic file."""
    name = domain_name(domain)
    if name != GENERIC:
        candidate = DOMAINS_DIR / name / relative
        if candidate.is_file():
            return candidate
    return DEFAULTS_DIR / relative


def agents_text(domain: str | None = None) -> str:
    """AGENTS.md followed by the domain pack's own rules section, if any."""
    text = (DEFAULTS_DIR / "AGENTS.md").read_text(encoding="utf-8")
    name = domain_name(domain)
    extra = DOMAINS_DIR / name / "AGENTS.md"
    if name != GENERIC and extra.is_file():
        text = text.rstrip("\n") + "\n\n---\n\n" + extra.read_text(encoding="utf-8")
    return text


def role_path(role_file: str, domain: str | None = None) -> Path | None:
    if not role_file:
        return None
    path = bundled_path(f"roles/{role_name(role_file)}.md", domain)
    return path if path.is_file() else None


def role_text(role_file: str, limit_chars: int | None = None, domain: str | None = None) -> str:
    path = role_path(role_file, domain)
    if path is None:
        return f"[missing built-in role: {role_file}]"
    return read_text(path, limit_chars=limit_chars)


def global_rules(domain: str | None = None) -> list[tuple[str, str]]:
    """The shared rules as (label, text) rows, never truncated (bundled and size-controlled)."""
    return [(label, agents_text(domain)) for label, _relative in GLOBAL_RULE_FILES]


def phase_guides(
    step_id: str, limit_chars: int | None = None, domain: str | None = None
) -> list[tuple[str, str]]:
    names = ["README.md", f"{step_id}.md"]
    paths = [(name, bundled_path(f"phases/{name}", domain)) for name in names]
    return [
        (f"phases/{name}", read_text(path, limit_chars=limit_chars))
        for name, path in paths
        if path.is_file()
    ]


def operating_rules(domain: str | None = None) -> str:
    """Global rules as one text block for snapshot-bound (v2) phase contexts."""
    return "\n\n".join(f"# `{label}`\n\n{text}" for label, text in global_rules(domain))


def role_skills() -> dict:
    """Built-in role skills (role_skills/<name>/SKILL.md) in the shape of project skills.

    Approval freezes this into the snapshot (``builtin_skills``); a node receives the skills
    whose ``roles`` list its role. ``path`` is a logical name, never a file to open.
    """
    items = {}
    if ROLE_SKILLS_DIR.is_dir():
        for folder in sorted(p for p in ROLE_SKILLS_DIR.iterdir() if p.is_dir()):
            if not _ROLE_SKILL_NAME.match(folder.name):
                continue
            text = (folder / "SKILL.md").read_text(encoding="utf-8")
            meta = frontmatter(text)
            items[folder.name] = {
                "path": f"builtin:{folder.name}/SKILL.md",
                "description": meta.get("description", "").strip()[:600],
                "roles": skill_roles(meta.get("roles", "")),
                "digest": content_digest(text.encode("utf-8")),
                "text": text,
            }
    return {"items": items, "digest": digest([[name, item["digest"]] for name, item in items.items()])}


def config_file(name: str) -> Path:
    return CONFIG_DEFAULTS_DIR / name


def workspace_or_default(local_base: Path, relative: str | Path, default_base: Path) -> Path:
    """Workspace path when present, otherwise the bundled default (profiles, templates)."""
    relative = Path(relative)
    if relative.is_absolute():
        return relative
    local = Path(local_base) / relative
    return local if local.exists() else Path(default_base) / relative
