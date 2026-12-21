"""T-129: a connected preview session (no process, no lease) does not keep a backup waiting; a
launched one (lease) and one being prepared still do."""

import sqlite3

import pytest

from agent_dev.adapters import backup
from agent_dev.domain.errors import DomainError, ErrorCode


def _db():
    sql = sqlite3.connect(":memory:")
    sql.executescript(
        "CREATE TABLE leases(resource TEXT, holder TEXT, token TEXT, expires_at REAL);"
        "CREATE TABLE commands(key TEXT, state TEXT, result_json TEXT, lease_expires_at REAL);"
        "CREATE TABLE tasks(id TEXT, state TEXT);"
        "CREATE TABLE phase_attempts(id TEXT, state TEXT);"
        "CREATE TABLE preview_sessions(id TEXT, state TEXT, lease_resource TEXT);"
    )
    return sql


def test_a_connected_session_does_not_hold_a_backup(monkeypatch):
    from agent_dev.adapters.state.sqlite import safety

    monkeypatch.setattr(safety, "live_commands", lambda *a: 0)
    sql = _db()
    sql.execute("INSERT INTO preview_sessions VALUES('s1','active',NULL)")
    backup._quiescent(sql, "canonical")  # nothing running: no refusal
    for state, lease in (("active", "preview:t1"), ("preparing", None)):
        sql.execute("DELETE FROM preview_sessions")
        sql.execute("INSERT INTO preview_sessions VALUES('s2',?,?)", (state, lease))
        with pytest.raises(DomainError, match="실행 중인 작업") as refused:
            backup._quiescent(sql, "canonical")
        assert refused.value.code == ErrorCode.POLICY_VIOLATION
