"""Which command rows still count as running work (T-54 stage 2, plan §3.2-2): a row whose lease
is gone belongs to a process that died, and must not block a backup or an upgrade forever."""

import sqlite3
import time

import pytest

from agent_dev.adapters.state.sqlite.safety import live_commands


@pytest.fixture
def sql():
    connection = sqlite3.connect(":memory:")
    connection.executescript(
        "CREATE TABLE commands(key TEXT PRIMARY KEY, request_digest TEXT NOT NULL, state TEXT NOT NULL,"
        " result_json TEXT, created_at REAL NOT NULL);"
        "CREATE TABLE leases(resource TEXT PRIMARY KEY, holder TEXT, token INTEGER, expires_at REAL, heartbeat_at REAL);"
    )
    yield connection
    connection.close()


def command(sql, key, state="running", age=0.0):
    sql.execute("INSERT INTO commands VALUES(?,?,?,NULL,?)", (key, "d", state, time.time() - age))


def lease(sql, resource, alive=True):
    sql.execute("INSERT INTO leases VALUES(?,?,1,?,?)", (resource, "h", time.time() + (100 if alive else -1), time.time()))


def test_a_running_command_counts_only_while_its_lease_lives(sql):
    command(sql, "run-1")
    lease(sql, "command:run-1", alive=False)
    assert live_commands(sql, time.time()) == 0
    sql.execute("UPDATE leases SET expires_at=? WHERE resource='command:run-1'", (time.time() + 100,))
    assert live_commands(sql, time.time()) == 1


def test_a_web_command_counts_while_its_agent_lease_lives(sql):
    command(sql, "web:R1")
    lease(sql, "agent-web:web:R1")
    assert live_commands(sql, time.time()) == 1


def test_a_queued_web_request_counts_for_a_minute_before_its_lease_exists(sql):
    command(sql, "web:R2", state="queued")
    assert live_commands(sql, time.time()) == 1  # about to run
    sql.execute("UPDATE commands SET created_at=? WHERE key='web:R2'", (time.time() - 61,))
    assert live_commands(sql, time.time()) == 0
    sql.execute("UPDATE commands SET created_at=? WHERE key='web:R2'", (time.time(),))
    lease(sql, "agent-web:web:R2", alive=False)  # its lease came and went: not live any more
    assert live_commands(sql, time.time()) == 0


def test_the_callers_own_row_and_finished_rows_never_count(sql):
    command(sql, "web:own")
    lease(sql, "agent-web:web:own")
    command(sql, "done", state="completed")
    lease(sql, "command:done")
    assert live_commands(sql, time.time(), exclude="web:own") == 0


def test_backup_and_upgrade_ignore_dead_rows_but_wait_for_live_ones(sql):
    from agent_dev.adapters import backup, upgrades
    from agent_dev.domain.errors import DomainError

    sql.executescript("CREATE TABLE tasks(state TEXT); CREATE TABLE phase_attempts(state TEXT); CREATE TABLE jobs(state TEXT);")
    command(sql, "task:run:old")
    lease(sql, "command:task:run:old", alive=False)
    command(sql, "web:Q", state="queued", age=120)
    backup._quiescent(sql, "canonical")
    upgrades.idle(sql)
    command(sql, "web:fresh", state="queued")  # a request that is about to start
    with pytest.raises(DomainError):
        upgrades.idle(sql)
    with pytest.raises(DomainError):
        backup._quiescent(sql, "canonical")


def test_diagnostics_warn_for_a_stopped_task_but_not_for_a_dead_command_row(tmp_path):
    """D9: 'recovery' warns while something must be resumed (a running attempt or a running task
    without its lease), never only because a stopped process left its command row."""
    from test_budget_pause import runtime_with
    from test_interrupted_changes import PHASES, POLICY

    from agent_dev.adapters.diagnostics import diagnose
    from agent_dev.domain.status import TaskStatus
    from agent_dev.domain.transitions import TransitionContext

    runtime = runtime_with(tmp_path, POLICY, None, PHASES)

    def recovery():
        return next(c for c in diagnose(runtime.root)["checks"] if c["check"] == "recovery")["status"]

    assert recovery() == "pass"
    with runtime.store.db.transaction() as connection:
        connection.execute("INSERT INTO commands VALUES('task:run:old','d','running',NULL,?)", (time.time(),))
    assert recovery() == "pass"  # a dead command row alone
    lease = runtime.safety.acquire("task:T", "stopped-process", ttl=300)
    runtime.store.transition("T", TaskStatus.RUNNING, TransitionContext(expected_version=runtime.store.task("T").version,
                                                                         preflight_passed=True, lease_acquired=True), lease)  # fmt: skip
    assert recovery() == "pass"  # its lease still lives
    runtime.safety.release(lease)
    assert recovery() == "warn"
