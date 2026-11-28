"""Names of project environment values that are used as credentials (T-27, D-21 A).

A value the user marked as a plain setting is left out of the mask list. A value used to log in
must never be left out, whatever order the classification and the credential reference were
saved in: the setup save refuses the overlap, and the mask list masks these names anyway.
"""

import json
import sqlite3

from agent_dev.adapters.state.sqlite.database import Database
from agent_dev.adapters.workspace_locator import workspace_locations
from agent_dev.domain.errors import DomainError


def _names(refs):
    return {name for name in refs if isinstance(name, str) and name}


def connection_refs(item) -> set:
    """One integration (tool_connections row): its credential, the variables it passes, and
    a shared connection that reads this project's value (``project:KEY``)."""
    shared = str((item.get("shared") or {}).get("credential") or "")
    return _names(
        [
            item.get("credential_ref"),
            *(item.get("environment_keys") or []),
            shared[len("project:") :] if shared.startswith("project:") else None,
        ]
    )


def profile_refs(profile) -> set:
    """The project's own AI runners and preview services, in the setup screen form
    (``ai.runners`` by provider) and the saved profile form (``runners[].config``)."""
    names = set()
    for row in (((profile or {}).get("ai") or {}).get("runners") or {}).values():
        if isinstance(row, dict):
            names |= _names([row.get("credential_ref")])
    runners = (profile or {}).get("runners")
    for row in runners if isinstance(runners, list) else []:
        if isinstance(row, dict) and isinstance(row.get("config"), dict):
            names |= _names([row["config"].get("credential_ref")])
    for service in (profile or {}).get("preview_services") or []:
        if isinstance(service, dict):
            names |= _names(service.get("env_refs") or [])
    return names


def shared_ai_refs() -> set:
    """The key names of the shared AI tools: a project that selects one reads that name from
    its own environment (Studio and runs)."""
    from agent_dev.adapters.global_ai import GlobalAi

    tools = (GlobalAi().read()["values"] or {}).get("tools") or {}
    return _names(config.get("credential_ref") for config in tools.values() if isinstance(config, dict))


def stored_refs(root) -> set:
    """Integrations and the latest saved profiles of the project's state DB."""
    names = set()
    db_path = workspace_locations(root).state_db
    if not db_path.is_file():
        return names
    db = Database(db_path, read_only=True)
    tables = {row["name"] for row in db.rows("SELECT name FROM sqlite_master WHERE type='table'")}
    if "tool_connections" in tables:
        for row in db.rows("SELECT content_json FROM tool_connections"):
            names |= connection_refs(json.loads(row["content_json"]))
    if "project_profile_versions" in tables:
        for row in db.rows(
            "SELECT content_json FROM project_profile_versions AS p WHERE version="
            "(SELECT MAX(version) FROM project_profile_versions WHERE project_id=p.project_id)"
        ):
            names |= profile_refs(json.loads(row["content_json"]))
    if "input_snapshots" in tables:
        # Approved tasks keep running with the references frozen in their snapshot, even after
        # the profile no longer uses them.
        for row in db.rows(
            "SELECT json_extract(r.value,'$.config.credential_ref') AS name "
            "FROM input_snapshots AS s, json_each(s.resolved_json,'$.runners') AS r "
            "WHERE json_type(r.value,'$.config.credential_ref')='text' "
            "UNION SELECT e.value FROM input_snapshots AS s, "
            "json_each(s.resolved_json,'$.preview_services') AS p, json_each(p.value,'$.env_refs') AS e "
            "WHERE e.type='text'"
        ):
            names |= _names([row["name"]])
    return names


def in_use(root):
    """Every name used as a credential now, or None when it cannot be read (then the caller
    must mask every value)."""
    try:
        return stored_refs(root) | shared_ai_refs()
    except (DomainError, OSError, ValueError, sqlite3.Error):
        return None
