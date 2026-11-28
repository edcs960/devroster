"""The process registry knows its own processes by their OS start identity (T-95): a process that
re-executes itself (a framework Python behind a venv) stays ours, a PID the OS gave to another
process is dropped, and an entry that cannot be identified is kept but never confirmed."""

import json
import os
import subprocess
import sys
import time

import pytest

from agent_dev.storage import process_registry
from agent_dev.storage.process_registry import (
    GONE,
    ProcessRegistry,
    entry_state,
    is_process_alive,
    start_identity,
)

posix = pytest.mark.skipif(os.name == "nt", reason="POSIX shell exec")
SUPPORTED = sys.platform == "darwin" or sys.platform.startswith("linux") or os.name == "nt"


# Children get a minimal environment, never this process's own (secrets stay out).
CHILD_ENV = {name: os.environ[name] for name in ("PATH", "SYSTEMROOT", "WINDIR") if name in os.environ}


def run(command):
    return subprocess.Popen(command, env=CHILD_ENV)


def shown(pid):
    """What ps shows as the command line of ``pid`` (POSIX)."""
    return subprocess.run(["ps", "-o", "command=", "-p", str(pid)], check=False, env=CHILD_ENV, capture_output=True, text=True, encoding="utf-8", errors="replace").stdout


def entries(registry):
    return registry.read()["processes"]


@pytest.fixture
def registry(tmp_path):
    return ProcessRegistry(tmp_path / "registry.json")


@posix
@pytest.mark.skipif(not SUPPORTED, reason="no start identity on this OS")
def test_a_process_that_execs_itself_stays_ours(registry):
    """T1: the recorded command no longer matches what the process shows after exec — still ours."""
    child = run(["/bin/sh", "-c", "exec /bin/sleep 30"])
    try:
        registry.register(task_id="T", phase="p", pid=child.pid, command=["/bin/sh", "-c", "exec /bin/sleep 30"])
        deadline = time.monotonic() + 10
        while True:  # wait until the exec really happened (before it, ps shows "/bin/sh -c exec …sleep…")
            line = shown(child.pid)
            if "sleep" in line and "/bin/sh" not in line:
                break
            assert time.monotonic() < deadline, line
            time.sleep(0.02)
        active = registry.active()
        assert [item["pid"] for item in active] == [child.pid] and active[0]["confirmed"] is True
        assert entries(registry)[0]["pid"] == child.pid  # kept in the file
    finally:
        child.kill()
        child.wait()


@pytest.mark.skipif(not SUPPORTED, reason="no start identity on this OS")
def test_a_pid_now_owned_by_another_process_is_dropped(registry):
    """T2: same PID, another start identity: not ours — dropped, never confirmed."""
    # No command: the ps command-line check before T-95 always kept such an entry.
    registry.register(task_id="T", phase="p", pid=os.getpid(), command=[])
    data = registry.read()
    data["processes"][0]["start"] = "darwin:1.000001" if sys.platform == "darwin" else "linux:other:1"
    registry.path.write_text(json.dumps(data), encoding="utf-8")
    assert registry.active() == [] and entries(registry) == []


def test_an_entry_from_before_t95_is_kept_unconfirmed(registry):
    """T3: no recorded start (older entry) and alive: kept, unconfirmed."""
    registry.path.write_text(json.dumps({"processes": [{"pid": os.getpid(), "command": ["elsewhere"], "task_id": "T"}]}), encoding="utf-8")
    active = registry.active()
    assert [item["confirmed"] for item in active] == [False] and len(entries(registry)) == 1
    assert "confirmed" not in entries(registry)[0]  # never written to the file


def test_an_identity_that_cannot_be_read_keeps_the_entry(registry, monkeypatch):
    """T4: alive but unreadable now: kept, unconfirmed (never dropped as if gone)."""
    registry.register(task_id="T", phase="p", pid=os.getpid(), command=["x"])
    monkeypatch.setattr(process_registry, "start_identity", lambda pid: None)
    assert [item["confirmed"] for item in registry.active()] == [False] and len(entries(registry)) == 1


def test_a_dead_pid_is_removed_from_the_file(registry):
    """T5: a process that ended: gone from the result and from the file."""
    child = run([sys.executable, "-c", "pass"])
    child.wait()
    registry.register(task_id="T", phase="p", pid=child.pid, command=["x"])
    assert registry.active() == [] and entries(registry) == []


@posix
def test_a_zombie_is_gone(registry):
    """T6: a child that exited but was not reaped yet is a zombie: gone."""
    child = run(["/bin/sh", "-c", "exit 0"])
    deadline = time.monotonic() + 5
    while start_identity(child.pid) != GONE and time.monotonic() < deadline:
        time.sleep(0.02)
    try:
        assert start_identity(child.pid) == GONE
        registry.register(task_id="T", phase="p", pid=child.pid, command=["x"])
        assert registry.active() == []
    finally:
        child.wait()


@pytest.mark.skipif(not SUPPORTED, reason="no start identity on this OS")
def test_register_records_the_start_identity(registry):
    """T7: the start is stored with its OS prefix; two processes started apart differ; a missing
    PID records null and does not raise."""
    first = run([sys.executable, "-c", "import time; time.sleep(5)"])
    time.sleep(0.05)  # timer resolution on Linux (10 ms) and Windows (~15 ms)
    second = run([sys.executable, "-c", "import time; time.sleep(5)"])
    try:
        registry.register(task_id="T", phase="p", pid=first.pid, command=["x"])
        registry.register(task_id="T", phase="p", pid=second.pid, command=["x"])
        starts = [item["start"] for item in entries(registry)]
        prefix = "darwin:" if sys.platform == "darwin" else "nt:" if os.name == "nt" else "linux:"
        assert all(start.startswith(prefix) for start in starts) and starts[0] != starts[1]
    finally:
        for child in (first, second):
            child.kill()
            child.wait()
    registry.register(task_id="T", phase="p", pid=2**22 + 12345, command=["x"])
    assert entries(registry)[-1]["start"] is None


def test_register_survives_an_identity_read_error(registry, monkeypatch):
    """T7b: reading the identity fails: the process is still registered (start null)."""

    def broken(pid):
        raise OSError("unreadable")

    monkeypatch.setattr(process_registry, "start_identity", broken)
    registry.register(task_id="T", phase="p", pid=os.getpid(), command=["x"])
    assert [item["start"] for item in entries(registry)] == [None]


def test_the_linux_stat_parser(tmp_path, monkeypatch):
    """T8: a name holding ") " is parsed from the right; Z is gone; the boot id is included."""
    stat = tmp_path / "stat"
    boot = tmp_path / "boot_id"
    boot.write_text("boot-1\n", encoding="utf-8")
    fields = ["S", *[str(n) for n in range(4, 22)], "777"]  # fields 3..22 (22 = starttime)
    real = process_registry.Path

    def fake(path):
        return stat if str(path).endswith("/stat") else boot if str(path).endswith("boot_id") else real(path)

    monkeypatch.setattr(process_registry, "Path", fake)
    stat.write_text("123 (evil) name) " + " ".join(fields) + "\n", encoding="utf-8")
    assert process_registry._linux_identity(123) == "linux:boot-1:777"
    stat.write_text("123 (z) " + " ".join(["Z", *fields[1:]]) + "\n", encoding="utf-8")
    assert process_registry._linux_identity(123) == GONE
    stat.write_text("123 (cut", encoding="utf-8")
    assert process_registry._linux_identity(123) is None


def test_the_storage_move_check_ignores_a_reused_pid(tmp_path):
    """T9: the move refuses while one of our processes runs; a PID now held by another process
    (other start) does not block it; an entry without start still blocks (as before)."""
    from agent_dev.adapters.storage_migration import _active_processes

    path = tmp_path / "registry.json"

    def check(**entry):
        path.write_text(json.dumps({"processes": [dict({"pid": os.getpid()}, **entry)]}), encoding="utf-8")
        return len(_active_processes([path]))

    own = start_identity(os.getpid())
    if SUPPORTED:
        assert check(start=own) == 1
        assert check(start="darwin:1.000001" if sys.platform == "darwin" else "linux:x:1") == 0
    assert check() == 1


@pytest.mark.skipif(os.name != "nt", reason="Windows only")
def test_windows_liveness_never_sends_a_console_event(monkeypatch):
    """T10: on Windows os.kill(pid, 0) is CTRL_C_EVENT: the check must not call it."""
    monkeypatch.setattr(os, "kill", lambda *a: pytest.fail("os.kill on Windows"))
    assert is_process_alive(os.getpid()) is True
    child = run([sys.executable, "-c", "pass"])
    child.wait()
    assert is_process_alive(child.pid) is False


def test_the_registry_has_no_signal_path():
    """T11: the registry only records and reads; it never signals a process and runs nothing."""
    import inspect

    assert not hasattr(ProcessRegistry, "interrupt")
    source = inspect.getsource(process_registry)
    assert "import subprocess" not in source and "import signal" not in source


@pytest.mark.parametrize("pid", [0, -1, True, False, None, "1"])
def test_odd_pids_are_never_alive(pid):
    assert is_process_alive(pid) is False and entry_state({"pid": pid}) == GONE
