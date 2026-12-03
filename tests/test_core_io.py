"""Exercise native file locking across processes on every supported OS."""

import subprocess
import sys

import pytest

from agent_dev.core.io import locked, read_json, write_json


def test_concurrent_json_updates_do_not_lose_writes(tmp_path):
    store = tmp_path / "counter.json"
    write_json(store, {"count": 0})
    script = """
import sys
from pathlib import Path
from agent_dev.core.io import locked, read_json, write_json
store = Path(sys.argv[1])
for _ in range(30):
    with locked(store):
        data = read_json(store)
        data['count'] += 1
        write_json(store, data)
"""
    processes = []
    try:
        with locked(store):
            for _ in range(4):
                processes.append(
                    subprocess.Popen(
                        [sys.executable, "-c", script, str(store)],
                        stdout=subprocess.PIPE,
                        stderr=subprocess.PIPE,
                    )
                )
        for process in processes:
            stdout, stderr = process.communicate(timeout=30)
            assert process.returncode == 0, (stdout, stderr)
        assert read_json(store) == {"count": 120}
    finally:
        for process in processes:
            if process.poll() is None:
                process.kill()
                process.communicate(timeout=5)


def test_lock_released_on_exception(tmp_path):
    store = tmp_path / "counter.json"
    with pytest.raises(RuntimeError), locked(store):
        raise RuntimeError("operation failed")
    script = """
import sys
from pathlib import Path
from agent_dev.core.io import locked, write_json
store = Path(sys.argv[1])
with locked(store):
    write_json(store, {'recovered': True})
"""
    result = subprocess.run(
        [sys.executable, "-c", script, str(store)],
        capture_output=True,
        timeout=20,
        check=False,
    )
    assert result.returncode == 0, result.stderr
    assert read_json(store) == {"recovered": True}


def test_io_module_import_does_not_require_unix_locking():
    script = """
import builtins
original_import = builtins.__import__
def import_without_fcntl(name, *args, **kwargs):
    if name == 'fcntl':
        raise ModuleNotFoundError('fcntl unavailable')
    return original_import(name, *args, **kwargs)
builtins.__import__ = import_without_fcntl
from agent_dev.core.io import locked, read_json, write_json
assert callable(locked) and callable(read_json) and callable(write_json)
"""
    result = subprocess.run(
        [sys.executable, "-c", script], capture_output=True, timeout=10, check=False
    )
    assert result.returncode == 0, result.stderr


# --- T-58: one lock-wait contract on every platform, bounded reads of plain files ---------------

import errno
import os
import types

import agent_dev.core.io as core_io
from agent_dev.core.io import UnsafeFile, read_regular_file


class _WindowsOs:
    """os as seen from core.io on Windows, without changing os.name for pathlib."""

    name = "nt"

    def __getattr__(self, attribute):
        return getattr(os, attribute)


def _fake_msvcrt(monkeypatch, failures, error=errno.EACCES):
    calls = []

    def locking(_fd, mode, _size):
        calls.append(mode)
        if mode == fake.LK_NBLCK and failures:
            failures.pop()
            raise OSError(error, "locked")

    fake = types.SimpleNamespace(LK_LOCK=1, LK_NBLCK=2, LK_UNLCK=0, locking=locking)
    monkeypatch.setitem(sys.modules, "msvcrt", fake)
    monkeypatch.setattr(core_io, "os", _WindowsOs())
    return calls


def test_windows_unbounded_lock_waits_past_the_old_ten_second_limit(monkeypatch, tmp_path):
    calls = _fake_msvcrt(monkeypatch, failures=[1] * 15)
    pauses = []
    monkeypatch.setattr("time.sleep", pauses.append)
    entered = False
    with locked(tmp_path / "store.json"):
        entered = True
    assert entered
    assert calls.count(2) == 16 and 1 not in calls  # LK_NBLCK until free, never LK_LOCK
    assert max(pauses) == 0.5 and pauses[0] == 0.02


def test_windows_lock_raises_other_errors_at_once(monkeypatch, tmp_path):
    _fake_msvcrt(monkeypatch, failures=[1], error=errno.EBADF)
    monkeypatch.setattr("time.sleep", lambda _s: pytest.fail("must not wait on a non-contention error"))
    with pytest.raises(OSError) as raised, locked(tmp_path / "store.json"):
        pass
    assert raised.value.errno == errno.EBADF


def test_windows_bounded_lock_still_times_out(monkeypatch, tmp_path):
    _fake_msvcrt(monkeypatch, failures=[1] * 1000)
    clock = [0.0]
    monkeypatch.setattr("time.monotonic", lambda: clock[0])
    monkeypatch.setattr("time.sleep", lambda seconds: clock.__setitem__(0, clock[0] + seconds))
    with pytest.raises(TimeoutError), locked(tmp_path / "store.json", timeout=0.1):
        pass


def test_bounded_and_unbounded_waits_share_one_contention_rule(monkeypatch, tmp_path):
    monkeypatch.setattr(core_io, "contended", lambda exc: exc.errno in (errno.EACCES, errno.EBADF))
    monkeypatch.setattr("time.sleep", lambda _s: None)
    for timeout in (None, 5.0):
        _fake_msvcrt(monkeypatch, failures=[1, 1], error=errno.EBADF)
        with locked(tmp_path / "store.json", timeout=timeout):
            pass


def test_read_regular_file_limits_and_kinds(tmp_path):
    plain = tmp_path / "plain"
    plain.write_bytes(b"x" * 10)
    assert read_regular_file(plain, 10) == b"x" * 10
    with pytest.raises(UnsafeFile) as raised:
        read_regular_file(plain, 9)
    assert raised.value.reason == "too_large"
    with pytest.raises(UnsafeFile) as raised:
        read_regular_file(tmp_path, 10)
    assert raised.value.reason == "not_regular"
    with pytest.raises(FileNotFoundError):
        read_regular_file(tmp_path / "missing", 10)
    link = tmp_path / "link"
    link.symlink_to(plain)
    with pytest.raises(UnsafeFile) as raised:
        read_regular_file(link, 10)
    assert raised.value.reason == "link"
    assert read_regular_file(link, 10, follow_links=True) == b"x" * 10


@pytest.mark.skipif(not hasattr(os, "mkfifo"), reason="POSIX FIFO")
def test_read_regular_file_never_blocks_on_a_fifo(tmp_path):
    import threading

    fifo = tmp_path / "fifo"
    os.mkfifo(fifo)
    outcome = []

    def read():
        try:
            read_regular_file(fifo, 10, follow_links=True)
        except UnsafeFile as exc:
            outcome.append(exc.reason)

    worker = threading.Thread(target=read, daemon=True)
    worker.start()
    worker.join(timeout=5)
    assert outcome == ["not_regular"]


def test_read_regular_file_windows_branch(monkeypatch, tmp_path):
    monkeypatch.setattr(core_io, "os", _WindowsOs())
    plain = tmp_path / "plain"
    plain.write_bytes(b"abc")
    assert read_regular_file(plain, 3) == b"abc"
    link = tmp_path / "link"
    link.symlink_to(plain)
    with pytest.raises(UnsafeFile):
        read_regular_file(link, 3)
    assert read_regular_file(link, 3, follow_links=True) == b"abc"
    with pytest.raises(UnsafeFile):
        read_regular_file(tmp_path, 3)


def test_read_regular_file_without_nofollow(monkeypatch, tmp_path):
    monkeypatch.delattr(os, "O_NOFOLLOW", raising=False)
    plain = tmp_path / "plain"
    plain.write_bytes(b"abc")
    assert read_regular_file(plain, 3) == b"abc"
    link = tmp_path / "link"
    link.symlink_to(plain)
    with pytest.raises(UnsafeFile):
        read_regular_file(link, 3)


# --- T-102: Windows cannot replace a file another handle has open -------------------------------

from agent_dev.core.io import atomic_json, write_text


def _windows_error(code):
    exc = PermissionError(errno.EACCES, "denied")
    exc.winerror = code
    return exc


class _ReplacingOs(_WindowsOs):
    """Windows-looking os whose replace fails with the queued errors first."""

    def __init__(self, failures, name="nt"):
        self.name = name
        self.failures = list(failures)
        self.attempts = 0

    def replace(self, source, target):
        self.attempts += 1
        if self.failures:
            failure = self.failures.pop(0)
            if failure is not None:
                raise failure
        os.replace(source, target)


def _fake_clock(monkeypatch):
    clock = [0.0]
    pauses = []
    monkeypatch.setattr("time.monotonic", lambda: clock[0])

    def sleep(seconds):
        pauses.append(seconds)
        clock[0] += seconds

    monkeypatch.setattr("time.sleep", sleep)
    return pauses


def _leftovers(folder, keep):
    return sorted(path.name for path in folder.iterdir() if path.name not in keep)


def test_windows_replace_retries_a_sharing_violation_then_succeeds(monkeypatch, tmp_path):
    target = tmp_path / "shared.json"
    atomic_json(target, {"value": "old"})
    fake = _ReplacingOs([_windows_error(5), _windows_error(5), _windows_error(32)])
    monkeypatch.setattr(core_io, "os", fake)
    pauses = _fake_clock(monkeypatch)
    atomic_json(target, {"value": "new"})
    assert read_json(target) == {"value": "new"}
    assert fake.attempts == 4 and pauses == [0.01, 0.02, 0.04]
    assert _leftovers(tmp_path, {"shared.json"}) == []


def test_windows_replace_gives_up_after_one_second_with_the_original_error(monkeypatch, tmp_path):
    target = tmp_path / "shared.json"
    atomic_json(target, {"value": "old"})
    original = _windows_error(5)
    monkeypatch.setattr(core_io, "os", _ReplacingOs([original] * 1000))
    pauses = _fake_clock(monkeypatch)
    with pytest.raises(PermissionError) as raised:
        atomic_json(target, {"value": "new"})
    assert raised.value is original
    assert pauses and max(pauses) == 0.2 and 0.99 <= sum(pauses) <= 1.2
    assert read_json(target) == {"value": "old"}
    assert _leftovers(tmp_path, {"shared.json"}) == []


def test_posix_replace_never_retries(monkeypatch, tmp_path):
    target = tmp_path / "shared.json"
    atomic_json(target, {"value": "old"})
    monkeypatch.setattr(core_io, "os", _ReplacingOs([_windows_error(5)], name="posix"))  # any host
    monkeypatch.setattr("time.sleep", lambda _s: pytest.fail("POSIX must not wait"))
    with pytest.raises(PermissionError):
        atomic_json(target, {"value": "new"})
    assert read_json(target) == {"value": "old"}


@pytest.mark.parametrize(
    "failure",
    [
        pytest.param(lambda: _windows_error(3), id="winerror-3"),
        pytest.param(lambda: FileNotFoundError(errno.ENOENT, "gone"), id="not-found"),
        pytest.param(lambda: OSError(errno.ENOSPC, "full"), id="disk-full"),
    ],
)
def test_windows_replace_raises_other_errors_at_once(monkeypatch, tmp_path, failure):
    target = tmp_path / "shared.json"
    atomic_json(target, {"value": "old"})
    error = failure()
    fake = _ReplacingOs([error])
    monkeypatch.setattr(core_io, "os", fake)
    monkeypatch.setattr("time.sleep", lambda _s: pytest.fail("must not wait on an unrelated error"))
    with pytest.raises(OSError) as raised:
        atomic_json(target, {"value": "new"})
    assert raised.value is error and fake.attempts == 1


@pytest.mark.parametrize("writer", ["write_json", "write_text"])
def test_other_writers_retry_too(monkeypatch, tmp_path, writer):
    target = tmp_path / "store.json"
    fake = _ReplacingOs([_windows_error(32), _windows_error(5)])
    monkeypatch.setattr(core_io, "os", fake)
    _fake_clock(monkeypatch)
    if writer == "write_json":
        write_json(target, {"value": 1})
        assert read_json(target) == {"value": 1}
    else:
        write_text(target, "hello")
        assert target.read_text(encoding="utf-8") == "hello"
    assert fake.attempts == 3


@pytest.mark.skipif(os.name != "nt", reason="real Windows sharing rules")
def test_windows_replace_survives_a_reader_holding_the_file(tmp_path):
    import threading

    target = tmp_path / "shared.json"
    atomic_json(target, {"round": -1})
    stop = threading.Event()
    reads = []

    def reader():
        while not stop.is_set():
            try:
                with target.open("rb") as handle:
                    handle.read()  # open only while reading: a replace must wait this out
                reads.append(1)
            except OSError:
                pass  # mid-replace (delete pending) or not there yet: keep reading
            stop.wait(0.005)  # closed most of the time, so a one-second retry always finds a gap

    worker = threading.Thread(target=reader, daemon=True)
    worker.start()
    try:
        for round_number in range(200):
            atomic_json(target, {"round": round_number})
    finally:
        stop.set()
        worker.join(timeout=5)
    assert read_json(target) == {"round": 199}
    assert reads
