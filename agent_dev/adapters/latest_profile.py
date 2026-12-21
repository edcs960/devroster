"""A project's latest saved profile, read right before a call for the settings whose latest value
counts on an approved task too (untrusted repository, the repository's hooks on publish)."""

import contextlib
import json
import sqlite3
from pathlib import Path

UNREADABLE = (sqlite3.Error, OSError, ValueError, TypeError)


def latest_profile(db_path, project_id, never_saved=None):
    """The profile as stored (``never_saved`` when there is none), read only; raises one of
    ``UNREADABLE`` when it cannot be read."""
    uri = Path(db_path).resolve().as_uri() + "?mode=ro"
    with contextlib.closing(sqlite3.connect(uri, uri=True, timeout=5)) as connection:
        row = connection.execute(
            "SELECT content_json FROM project_profile_versions WHERE project_id=? ORDER BY version DESC LIMIT 1",
            (project_id,),
        ).fetchone()
    return never_saved if row is None else json.loads(row[0])
