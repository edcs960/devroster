"""Whether a project binding of a shared connection may be used now (read-only lookups).

Kept below shared_integrations and integrations so both can ask without importing each other.
"""

import json

from agent_dev.adapters.global_settings import GlobalStore


def definition(conn, connection_id, version):
    row = conn.execute(
        "SELECT * FROM global_connection_versions WHERE connection_id=? AND version=?",
        (connection_id, version),
    ).fetchone()
    return None if row is None else {"digest": row["digest"], **json.loads(row["content_json"])}


def binding_state(shared):
    """None when a binding may be used now; otherwise a stable blocking reason."""
    with GlobalStore().reader() as conn:
        if conn is None:
            return "SHARED_CONNECTION_MISSING"
        row = definition(conn, shared.get("connection_id"), shared.get("version"))
        state = conn.execute(
            "SELECT enabled FROM global_connection_state WHERE connection_id=?",
            (shared.get("connection_id"),),
        ).fetchone()
    if row is None or state is None or row["digest"] != shared.get("digest"):
        return "SHARED_CONNECTION_MISSING"
    return None if state["enabled"] == 1 else "SHARED_CONNECTION_DISABLED"
