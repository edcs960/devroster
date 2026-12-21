"""T-182 ④d: the keys of one opening (a batch) and the printed addresses of one listener race.

At most one key of a batch is used, a batch gives out nothing once it has ended, and of the
printed addresses of one listener only the one issued last works, also when another process
publishes a ticket while this one keeps a key in memory. The orders are fixed by stopping a
request inside the lock (``_remove`` is the first thing ``redeem`` does there after taking the
key) and by a lock that says when someone tries to take it.
"""

from __future__ import annotations

import contextlib
import itertools
import json
import os
import threading
import time
from pathlib import Path

import pytest

from agent_dev.ui import launch_records, session

_ports = itertools.count(41000)


@pytest.fixture
def port() -> int:
    """A listener no other test of this worker gives keys for (the key store is per process)."""
    return next(_ports)


@pytest.fixture
def clock(monkeypatch):
    """The time ``session`` reads; a test moves it."""
    now = [time.time()]
    monkeypatch.setattr(session, "_now", lambda: now[0])
    return now


class TellingLock:
    """``session._lock`` that says when a thread tries to take it."""

    def __init__(self) -> None:
        self.real = threading.RLock()
        self.tried = threading.Event()
        self.watch = False

    def __enter__(self):
        if self.watch and threading.current_thread() is not threading.main_thread():
            self.tried.set()
        self.real.acquire()
        return self

    def __exit__(self, *exc) -> None:
        self.real.release()

    def taken_elsewhere(self) -> bool:
        """Whether another thread could take it right now."""
        result: list[bool] = []

        def attempt() -> None:
            result.append(self.real.acquire(blocking=False))
            if result[0]:
                self.real.release()

        thread = threading.Thread(target=attempt)
        thread.start()
        thread.join(5)
        return result[0]


def tell(monkeypatch) -> TellingLock:
    """``session._lock`` and the printed-key lock, both saying when another thread tries them:
    a use takes the printed-key lock first, ``_lock`` after it."""
    lock = TellingLock()
    monkeypatch.setattr(session, "_lock", lock)
    real = session.locked

    @contextlib.contextmanager
    def locked(path, **options):
        if lock.watch and threading.current_thread() is not threading.main_thread():
            lock.tried.set()
        with real(path, **options):
            yield

    monkeypatch.setattr(session, "locked", locked)
    return lock


def root() -> Path:
    path = session.launch_dir()
    assert path is not None
    return path


def foreign(port: int, *, issued: float | None, auto: bool | None, batch: str = "", now: float | None = None) -> str:
    """A printed ticket another DevRoster wrote for this process's listener (a second start).
    ``issued``/``auto`` None: a ticket from before ④d, which has neither."""
    key = session.secrets.token_urlsafe(32)
    name = session.hashlib.sha256(key.encode("utf-8")).hexdigest()
    moment = time.time() if now is None else now
    record = {"expires": moment + session.TICKET_SECONDS, "port": port, "pid": os.getpid(), "batch": batch or name, "printed": True}
    if issued is not None:
        record["issued"] = issued
    if auto is not None:
        record["auto"] = auto
    (root() / name).write_text(json.dumps(record), encoding="utf-8")
    return key


def memory_printed(port: int) -> str:
    key = session.mint(port, printed=True)
    assert key is not None
    return key


# --- one key of a batch -------------------------------------------------------------------


def test_a_sibling_whose_file_could_not_be_removed_is_still_refused(port, monkeypatch):
    batch = session.new_batch()
    browser = session.mint(port, batch=batch)
    sibling = session.ticket(port, os.getpid(), batch=batch)
    assert browser and sibling
    monkeypatch.setattr(session, "_remove", lambda *paths: None)  # every removal fails
    assert session.redeem(browser, port)
    assert (root() / session._digest(sibling)).exists()
    assert not session.redeem(sibling, port)  # the batch was used


def test_two_keys_of_a_batch_used_at_once_give_one_session(port, monkeypatch):
    batch = session.new_batch()
    first = session.mint(port, batch=batch)
    second = session.ticket(port, os.getpid(), batch=batch)
    assert first and second
    lock = tell(monkeypatch)
    remove = session._remove
    inside = threading.Event()

    def stop_first(*paths):
        if threading.current_thread().name == "first" and not inside.is_set():
            inside.set()
            lock.watch = True
            assert lock.tried.wait(5)  # the second one is at the lock now
        remove(*paths)

    monkeypatch.setattr(session, "_remove", stop_first)
    results: dict[str, bool] = {}
    threads = [threading.Thread(target=lambda name=name, key=key: results.update({name: session.redeem(key, port)}), name=name)
               for name, key in (("first", first), ("second", second))]  # fmt: skip
    threads[0].start()
    assert inside.wait(5)
    threads[1].start()
    for thread in threads:
        thread.join(10)
    assert sorted(results.values()) == [False, True]


def test_the_time_is_read_after_waiting_for_the_lock(port, clock, monkeypatch):
    key = session.mint(port)
    lock = tell(monkeypatch)
    result: list[bool] = []
    lock.real.acquire()
    lock.watch = True
    thread = threading.Thread(target=lambda: result.append(session.redeem(key, port)))
    thread.start()
    assert lock.tried.wait(5)
    clock[0] += session.TICKET_SECONDS + 1  # the key ended while the request waited
    lock.real.release()
    thread.join(10)
    assert result == [False]


def test_a_used_batch_is_forgotten_only_after_every_key_of_it_has_ended(port, clock):
    batch = session.new_batch()
    key = session.mint(port, batch=batch)
    assert key and session.redeem(key, port)
    session.purge(clock[0] + session.TICKET_SECONDS)
    assert batch in session._used
    session.purge(clock[0] + 2 * session.TICKET_SECONDS + 1)
    assert batch not in session._used


# --- a batch that has ended ---------------------------------------------------------------


def test_an_ended_batch_gives_out_nothing_also_after_a_purge(port, clock, monkeypatch):
    batch = session.new_batch()
    assert session.mint(port, batch=batch)
    clock[0] += session.TICKET_SECONDS + 1
    session.purge(clock[0])  # whatever was kept about the batch is gone now
    before = set(os.listdir(root()))
    assert session.mint(port, batch=batch) is None
    assert session.ticket(port, os.getpid(), batch=batch) is None
    assert session.ticket(port, os.getpid(), batch=batch, printed=True) is None
    base = f"http://127.0.0.1:{port}"
    assert session.printed_file(base, "/setup", batch=batch)[0] is None
    assert session.printed_address(base, "/setup", batch=batch) is None
    monkeypatch.setattr(session, "writable_dir", lambda: None)  # the key-in-memory branch
    assert session.printed_file(base, "/setup", batch=batch) == (None, "")
    assert session.printed_address(base, "/setup", batch=batch) is None
    assert set(os.listdir(root())) - {"printed.lock"} == before - {"printed.lock"} and port not in session._printed


def test_a_batch_key_ends_with_its_batch(port, clock):
    batch = session.new_batch()
    clock[0] += session.TICKET_SECONDS - session.LAST_SECONDS - 5
    key = session.mint(port, batch=batch)
    assert key and session._keys[key][1] <= clock[0] + session.LAST_SECONDS + 5
    clock[0] += session.LAST_SECONDS + 5
    assert not session.pending(key) and not session.redeem(key, port)


def test_a_printed_ticket_that_ends_while_waiting_keeps_the_address_before(port, clock):
    before = session.ticket(port, os.getpid(), printed=True)
    assert before
    batch = session.new_batch()

    def late(key: str) -> str:  # writing the opener file is the last step before the withdrawal
        clock[0] += session.TICKET_SECONDS + 1
        return f"http://127.0.0.1:{port}/launch#k={key}"

    assert session.ticket(port, os.getpid(), printed=True, batch=batch, opener=late) is None
    assert (root() / session._digest(before)).exists()
    assert not [name for name in os.listdir(root()) if name.startswith("tmp-")]
    clock[0] = time.time()
    assert session.redeem(before, port)


# --- which printed address of a listener is the newer ------------------------------------


def test_a_printed_ticket_published_after_the_memory_key_wins(port, clock):
    memory = memory_printed(port)
    clock[0] += 1
    disk = foreign(port, issued=clock[0], auto=False)
    assert not session.redeem(memory, port)
    assert session.redeem(disk, port)


def test_using_the_newer_ticket_ends_the_memory_key(port, clock):
    memory = memory_printed(port)
    clock[0] += 1
    disk = foreign(port, issued=clock[0], auto=False)
    assert session.redeem(disk, port)
    assert memory not in session._keys and not session.redeem(memory, port)


def test_a_newer_ticket_that_loses_its_batch_still_ends_the_memory_key(port, clock):
    memory = memory_printed(port)
    batch = session.new_batch()
    browser = session.mint(port, batch=batch)
    assert browser and session.redeem(browser, port)
    clock[0] += 1
    disk = foreign(port, issued=clock[0], auto=False, batch=batch)  # published after that use
    assert not session.redeem(disk, port)  # taken, refused: its batch was used
    assert not session.redeem(memory, port)


def test_removing_a_newer_sibling_ends_the_memory_key(port, clock):
    memory = memory_printed(port)
    batch = session.new_batch()
    browser = session.mint(port, batch=batch)
    clock[0] += 1
    foreign(port, issued=clock[0], auto=False, batch=batch)
    assert browser and session.redeem(browser, port)  # its sibling, the printed ticket, goes
    assert not session.redeem(memory, port)


def test_a_memory_key_issued_while_the_ticket_is_used_keeps_working(port, clock, monkeypatch):
    disk = foreign(port, issued=clock[0], auto=False)
    remove = session._remove
    issued: list[str | None] = []
    waiting = threading.Thread(target=lambda: issued.append(session.mint(port, printed=True)))

    def meanwhile(*paths):
        if not waiting.is_alive() and not issued:
            clock[0] += 1
            waiting.start()  # waits for the lock the use of the ticket holds
        remove(*paths)

    monkeypatch.setattr(session, "_remove", meanwhile)
    assert session.redeem(disk, port)
    waiting.join(10)
    monkeypatch.setattr(session, "_remove", remove)
    [later] = issued
    assert later and session.redeem(later, port)


def test_a_memory_key_issued_later_but_ending_sooner_is_the_newer(port, clock):
    disk = foreign(port, issued=clock[0], auto=False)
    batch = f"{'0' * 16}-{int(clock[0]) + 120}"  # an opening that ends in two minutes
    clock[0] += 1
    later = session.mint(port, printed=True, batch=batch)
    assert later and session._keys[later][1] < clock[0] + session.TICKET_SECONDS
    assert not session.redeem(disk, port)  # the older printed address
    assert session.redeem(later, port)


def test_a_second_starts_fallback_leaves_the_memory_key_alone(port, clock):
    memory = memory_printed(port)
    clock[0] += 1
    fallback = foreign(port, issued=clock[0], auto=True)
    assert session.redeem(fallback, port)
    assert session.redeem(memory, port)


def test_a_fallback_from_before_this_change_leaves_the_memory_key_alone(port, clock):
    """④c3 gave a second start's fallback the opening's batch, an explicit one its own hash."""
    memory = memory_printed(port)
    fallback = foreign(port, issued=None, auto=None, batch="a" * 16)
    assert session.redeem(memory, port)
    assert session.redeem(fallback, port)


def test_an_explicit_ticket_from_before_this_change_counts_as_newer(port, clock):
    """It does not say when it was published: its deadline was set before waiting for the lock,
    so the memory key may have come between (Codex ④d plan round 3)."""
    reckoned = clock[0]
    clock[0] += 1
    memory = memory_printed(port)
    disk = foreign(port, issued=None, auto=None, now=reckoned)
    assert not session.redeem(memory, port)
    assert session.redeem(disk, port)


def test_an_explicit_ticket_from_before_this_change_ends_the_memory_key_when_used(port, clock):
    memory = memory_printed(port)
    disk = foreign(port, issued=None, auto=None)
    assert session.redeem(disk, port)
    assert memory not in session._keys


def test_an_ended_ticket_from_before_this_change_is_not_newer(port, clock):
    foreign(port, issued=None, auto=None, now=clock[0] - session.TICKET_SECONDS - 1)
    memory = memory_printed(port)
    assert session.redeem(memory, port)


def test_a_ticket_of_another_listener_or_process_is_not_compared(port, clock):
    memory = memory_printed(port)
    clock[0] += 1
    foreign(port + 1, issued=clock[0], auto=False)
    other = foreign(port, issued=clock[0], auto=False)
    path = root() / session._digest(other)
    record = json.loads(path.read_text(encoding="utf-8"))
    path.write_text(json.dumps(dict(record, pid=os.getpid() + 1)), encoding="utf-8")
    assert session.redeem(memory, port)


def test_printed_tickets_say_when_and_whether_automatic(port):
    base = f"http://127.0.0.1:{port}"
    explicit, name = session.printed_file(base, "/setup", by_address=True)
    assert explicit and name
    record = json.loads((root() / name).read_text(encoding="utf-8"))
    assert record["auto"] is False and isinstance(record["issued"], float)
    fallback, name = session.printed_file(base, "/setup", by_address=True, pid=os.getpid() + 1, keep_newer=True)
    assert fallback and json.loads((root() / name).read_text(encoding="utf-8"))["auto"] is True


def test_a_ticket_that_waited_for_the_lock_counts_from_when_it_was_published(port, clock):
    """Its deadline was reckoned before the printed-key lock; when it was published is later."""
    reckoned = clock[0]
    clock[0] += 1
    memory = memory_printed(port)
    clock[0] += 1
    disk = foreign(port, issued=clock[0], auto=False, now=reckoned)
    assert not session.redeem(memory, port)
    assert session.redeem(disk, port)


def test_an_older_ticket_stays_refused_after_the_newer_memory_key_was_used(port, clock):
    disk = foreign(port, issued=clock[0], auto=False)
    clock[0] += 1
    memory = memory_printed(port)
    assert session.redeem(memory, port)
    assert not session.redeem(disk, port)


def test_a_ticket_that_ends_while_being_written_keeps_the_address_before(port, clock):
    before = session.ticket(port, os.getpid(), printed=True)
    assert before
    batch = session.new_batch()

    def still() -> bool:  # asked once the new ticket is complete, before anything is withdrawn
        clock[0] += session.TICKET_SECONDS + 1
        return True

    assert session.ticket(port, os.getpid(), printed=True, batch=batch, still=still) is None
    assert (root() / session._digest(before)).exists()
    assert not [name for name in os.listdir(root()) if name.startswith("tmp-")]
    clock[0] = time.time()
    assert session.redeem(before, port)


def test_a_key_in_memory_that_ends_while_waiting_keeps_the_address_before(port, clock, monkeypatch):
    monkeypatch.setattr(session, "writable_dir", lambda: None)
    base = f"http://127.0.0.1:{port}"
    before, _name = session.printed_file(base, "/setup")
    assert before
    batch = session.new_batch()

    def still() -> bool:  # asked under the printed-key lock, before anything is withdrawn
        clock[0] += session.TICKET_SECONDS + 1
        return True

    assert session.printed_file(base, "/setup", batch=batch, still=still) == (None, "")
    clock[0] = time.time()
    assert session.redeem(before.split("#k=", 1)[1], port)


def test_a_used_batch_is_not_pending_and_gives_out_nothing_more(port, monkeypatch):
    batch = session.new_batch()
    browser = session.mint(port, batch=batch)
    sibling = session.ticket(port, os.getpid(), batch=batch)
    assert browser and sibling
    monkeypatch.setattr(session, "_remove", lambda *paths: None)  # the sibling's file stays
    assert session.redeem(browser, port)
    assert session.mint(port, batch=batch) is None


def test_two_tickets_of_an_old_shared_batch_give_one_session(port, monkeypatch):
    """A batch from before ④d (16 hex digits, no deadline) is still used once."""
    first = session.ticket(port, os.getpid(), batch="b" * 16)
    second = session.ticket(port, os.getpid(), batch="b" * 16)
    assert first and second
    monkeypatch.setattr(session, "_remove", lambda *paths: None)
    assert session.redeem(first, port)
    assert not session.redeem(second, port)


CHILD = """
import json, os, sys, time
from pathlib import Path
from agent_dev.ui import launch_records, session
port, pid, signal = int(sys.argv[1]), int(sys.argv[2]), Path(sys.argv[3])

def opener(key):  # inside the printed-key lock, before the ticket is written
    (signal / "paused").write_text("1", encoding="utf-8")
    while not (signal / "go").exists():
        time.sleep(0.01)
    return "http://127.0.0.1:%d/launch#k=%s" % (port, key)

key = session.ticket(port, pid, printed=True, opener=opener)
print(json.dumps(key))
"""


def test_a_key_kept_in_memory_waits_for_a_ticket_another_process_is_publishing(port, tmp_path, monkeypatch):
    """The other process holds the printed-key lock while it writes; the key in memory is issued
    after it, under the same lock, so it is the newer one and the ticket is withdrawn."""
    import subprocess
    import sys

    keep = ("PATH", "HOME", "TMPDIR", "LANG", "SYSTEMROOT", "WINDIR", "DEVROSTER_HOME", "DEVROSTER_VAULT", "DEVROSTER_TEST_ACCOUNT_HOME")
    environment = {name: value for name, value in os.environ.items() if name in keep}
    environment["PYTHONPATH"] = str(Path(session.__file__).resolve().parents[2])
    child = subprocess.Popen([sys.executable, "-c", CHILD, str(port), str(os.getpid()), str(tmp_path)],
                             stdout=subprocess.PIPE, text=True, encoding="utf-8", env=environment)  # fmt: skip
    try:
        deadline = time.monotonic() + 30
        while not (tmp_path / "paused").exists():
            assert child.poll() is None and time.monotonic() < deadline
            time.sleep(0.01)
        monkeypatch.setattr(session, "writable_dir", lambda: None)  # this process keeps keys in memory
        tried, held, minted = threading.Event(), threading.Event(), []
        real_locked, real_mint = session.locked, session.mint

        @contextlib.contextmanager
        def locked(path, **options):
            tried.set()
            with real_locked(path, **options):
                held.set()
                try:
                    yield
                finally:
                    held.clear()

        def mint(*args, **options):
            minted.append(held.is_set())  # issued while the printed-key lock is held
            return real_mint(*args, **options)

        monkeypatch.setattr(session, "locked", locked)
        monkeypatch.setattr(session, "mint", mint)
        made: list[tuple[str | None, str]] = []
        thread = threading.Thread(target=lambda: made.append(session.printed_file(f"http://127.0.0.1:{port}", "/setup")))
        thread.start()
        assert tried.wait(10)  # at the lock the other process holds
        assert not held.is_set() and not made
        (tmp_path / "go").write_text("1", encoding="utf-8")
        out, _ = child.communicate(timeout=30)
        thread.join(10)
    finally:
        (tmp_path / "go").write_text("1", encoding="utf-8")
        if child.poll() is None:
            child.kill()
            child.wait()
    disk = json.loads(out)
    [(text, _name)] = made
    assert disk and text and minted == [True]
    assert not session.redeem(disk, port)  # withdrawn by the newer key
    assert session.redeem(text.split("#k=", 1)[1], port)


def test_a_batch_gives_no_new_key_in_its_last_seconds(port, clock):
    """Printed that close to the end it would not last; the old address is kept instead."""
    batch = session.new_batch()
    clock[0] = float(batch.rsplit("-", 1)[1]) - session.LAST_SECONDS + 1
    assert session.mint(port, batch=batch) is None
    assert session.ticket(port, os.getpid(), printed=True, batch=batch) is None


def test_a_use_of_the_batch_waits_until_the_printed_ticket_is_published(port, monkeypatch):
    """The browser key of the same opening arrives while what was printed before is withdrawn:
    it is used after the new ticket has its name, and then takes it along as its sibling."""
    before = session.ticket(port, os.getpid(), printed=True)
    batch = session.new_batch()
    browser = session.mint(port, batch=batch)
    assert before and browser
    lock = tell(monkeypatch)
    withdraw = session._drop_printed
    used: list[bool] = []
    user = threading.Thread(target=lambda: used.append(session.redeem(browser, port)))

    def meanwhile(*args):
        lock.watch = True
        user.start()
        assert lock.tried.wait(5) and not used  # the use waits
        withdraw(*args)

    monkeypatch.setattr(session, "_drop_printed", meanwhile)
    printed = session.ticket(port, os.getpid(), printed=True, batch=batch)
    user.join(10)
    assert printed and used == [True]
    assert not (root() / session._digest(printed)).exists()  # removed with the batch it belongs to


def test_a_use_of_the_batch_waits_until_the_key_in_memory_is_issued(port, monkeypatch):
    root()  # the folder exists: what was printed there is withdrawn too
    monkeypatch.setattr(session, "writable_dir", lambda: None)
    batch = session.new_batch()
    browser = session.mint(port, batch=batch)
    assert browser
    lock = tell(monkeypatch)
    withdraw = session._drop_printed
    used: list[bool] = []
    user = threading.Thread(target=lambda: used.append(session.redeem(browser, port)))

    def meanwhile(*args):
        lock.watch = True
        user.start()
        assert lock.tried.wait(5) and not used
        withdraw(*args)

    monkeypatch.setattr(session, "_drop_printed", meanwhile)
    text, _name = session.printed_file(f"http://127.0.0.1:{port}", "/setup", batch=batch)
    user.join(10)
    assert text and used == [True]  # issued before the use, which then withdrew it with the batch
    assert not session.redeem(text.split("#k=", 1)[1], port)


def test_a_key_in_memory_is_issued_as_of_its_last_check(port, clock, monkeypatch):
    """The batch passes its last check with a moment to spare and crosses ``LAST_SECONDS`` while
    what was printed before is removed: the key is issued all the same (it was judged once)."""
    root()
    monkeypatch.setattr(session, "writable_dir", lambda: None)
    batch = session.new_batch()
    end = float(batch.rsplit("-", 1)[1])
    clock[0] = end - session.LAST_SECONDS - 0.1
    drop = session._drop_printed

    def slow(*args):
        clock[0] += 0.2
        drop(*args)

    monkeypatch.setattr(session, "_drop_printed", slow)
    text, _name = session.printed_file(f"http://127.0.0.1:{port}", "/setup", batch=batch)
    assert text and session.redeem(text.split("#k=", 1)[1], port)


@pytest.mark.parametrize("kept", ["file", "memory"])
def test_a_use_waits_while_the_tickets_to_withdraw_are_read(port, monkeypatch, kept):
    """Reading them opens every ticket; on Windows a ticket open there cannot be removed by a use
    at the same moment, so the use waits (Codex ④d round 4)."""
    root()
    other = session.ticket(port, os.getpid())  # a browser key of another opening
    assert other
    if kept == "memory":
        monkeypatch.setattr(session, "writable_dir", lambda: None)
    lock = tell(monkeypatch)
    scan = session._printed_files
    used: list[bool] = []
    user = threading.Thread(target=lambda: used.append(session.redeem(other, port)))

    def reading(*args):
        if not user.is_alive() and not used:
            assert lock.taken_elsewhere() is False  # this reading holds the lock a use needs
            lock.watch = True
            user.start()
            assert lock.tried.wait(5) and not used  # the use waits for the reading
        return scan(*args)

    monkeypatch.setattr(session, "_printed_files", reading)
    text, _name = session.printed_file(f"http://127.0.0.1:{port}", "/setup")
    user.join(10)
    assert text and used == [True]


def test_a_failed_reading_leaves_no_opener_file(port, monkeypatch):
    def refuse(*args):
        raise PermissionError(13, "denied")

    monkeypatch.setattr(session, "_printed_files", refuse)
    before = {name for name in os.listdir(root()) if name.startswith("open-")}
    assert session.ticket(port, os.getpid(), printed=True, opener=lambda key: f"http://127.0.0.1:{port}/launch#k={key}") is None
    assert {name for name in os.listdir(root()) if name.startswith("open-")} == before


@pytest.mark.parametrize("text", [
    '{"expires": NaN, "port": 1, "pid": 1, "batch": "b"}',
    '{"expires": Infinity, "port": 1, "pid": 1, "batch": "b"}',
    '{"expires": 1, "port": 1, "pid": 1, "batch": ""}',
    "[" * 200000,
    '{"expires": 1, "port": 1, "pid": 1, "batch": "' + "b" * 5000 + '"}',
])
def test_a_damaged_record_is_no_ticket(tmp_path, text):
    """Never a ticket: one that never ends, an empty batch every batchless key would share, or a
    file too deep or too large to read under the locks (adversarial review ④d)."""
    path = tmp_path / "record"
    path.write_text(text, encoding="utf-8")
    assert launch_records.read(path) is None


def test_a_damaged_issue_time_is_compared_as_it_is(port, clock):
    memory = memory_printed(port)
    foreign(port, issued=10**309, auto=False)  # larger than any float: compared, not converted
    assert not session.redeem(memory, port)


SECOND_START = """
import json, sys, time
from pathlib import Path
from agent_dev.ui import launch_records, session
port, pid, signal, batch, browser = int(sys.argv[1]), int(sys.argv[2]), Path(sys.argv[3]), sys.argv[4], sys.argv[5]

def still():  # a second start's fallback asks whether its browser key is still unused, then stops
    wanted = session.pending(browser)
    (signal / "paused").write_text("1", encoding="utf-8")
    while not (signal / "go").exists():
        time.sleep(0.01)
    return wanted

key = session.ticket(port, pid, printed=True, batch=batch, still=still, keep_newer=True, auto=True)
print(json.dumps(key))
"""


def second_start(*args: str):
    """Another process (a second ``devroster app``) issuing a fallback for this process's listener;
    it stops right after asking ``still()``, holding the printed-key lock."""
    import subprocess
    import sys

    keep = ("PATH", "HOME", "TMPDIR", "LANG", "SYSTEMROOT", "WINDIR", "DEVROSTER_HOME", "DEVROSTER_VAULT", "DEVROSTER_TEST_ACCOUNT_HOME")
    environment = {name: value for name, value in os.environ.items() if name in keep}
    environment["PYTHONPATH"] = str(Path(session.__file__).resolve().parents[2])
    return subprocess.Popen([sys.executable, "-c", SECOND_START, *args], stdout=subprocess.PIPE, text=True,
                            encoding="utf-8", env=environment)  # fmt: skip


@contextlib.contextmanager
def paused_second_start(tmp_path: Path, port: int, batch: str, browser: str):
    child = second_start(str(port), str(os.getpid()), str(tmp_path), batch, browser)
    try:
        deadline = time.monotonic() + 30
        while not (tmp_path / "paused").exists():
            assert child.poll() is None and time.monotonic() < deadline
            time.sleep(0.01)
        with pytest.raises(TimeoutError), session.locked(root() / "printed", timeout=0.05, plain=True):
            pass  # it holds the printed-key lock now
        yield child
    finally:
        (tmp_path / "go").write_text("1", encoding="utf-8")
        if child.poll() is None:
            try:
                child.wait(30)
            except Exception:  # noqa: BLE001 - a child that does not end is killed
                child.kill()
                child.wait()


@pytest.mark.parametrize("what", ["browser key of that opening", "key of another opening"])
def test_a_use_here_waits_for_another_process_issuing_for_this_listener(port, tmp_path, monkeypatch, what):
    """The other process reads (on Windows: holds open) the tickets and decides on ``still()``
    under the printed-key lock; a use here takes that lock too (Codex ④d rounds 5·6). A use of the
    same opening then comes after the fallback is published, and takes it along as its sibling."""
    batch = session.new_batch()
    browser = session.ticket(port, os.getpid(), batch=batch)
    other = session.ticket(port, os.getpid())
    assert browser and other
    lock = tell(monkeypatch)
    used: list[bool] = []
    key = browser if what.startswith("browser") else other
    user = threading.Thread(target=lambda: used.append(session.redeem(key, port)))
    with paused_second_start(tmp_path, port, batch, browser) as child:
        lock.watch = True
        user.start()
        assert lock.tried.wait(5) and not used  # at the lock the other process holds
        user.join(0.3)
        assert user.is_alive() and not used  # still waiting there, whichever key it is
        (tmp_path / "go").write_text("1", encoding="utf-8")
        out, _ = child.communicate(timeout=30)
    user.join(10)
    fallback = json.loads(out)
    assert fallback and used == [True]
    if what.startswith("browser"):  # the fallback came first, and went with the opening's use
        assert not (root() / session._digest(fallback)).exists()
    else:
        assert (root() / session._digest(fallback)).exists()


def test_while_another_process_holds_the_lock_too_long_a_use_is_refused_and_kept(port, tmp_path, monkeypatch):
    """Not gone through without the lock (Codex ④d round 6): the key stays for the next try."""
    batch = session.new_batch()
    browser = session.ticket(port, os.getpid(), batch=batch)
    assert browser
    elsewhere = foreign(port, issued=time.time(), auto=False)  # a printed one for another app
    path = root() / session._digest(elsewhere)
    path.write_text(json.dumps(dict(json.loads(path.read_text(encoding="utf-8")), pid=os.getpid() + 1)), encoding="utf-8")
    assert session.printed_alive(f"http://127.0.0.1:{port}", os.getpid() + 1)
    monkeypatch.setattr(session, "PRINTED_LOCK_SECONDS", 0.1)
    with paused_second_start(tmp_path, port, batch, browser):
        assert session.redeem(browser, port) is None  # not used: try again soon
        assert not session.printed_alive(f"http://127.0.0.1:{port}", os.getpid() + 1)  # not read now
        assert (root() / session._digest(browser)).exists()
    assert session.redeem(browser, port)


def test_a_lock_this_process_cannot_take_keeps_the_key(port, monkeypatch):
    """Only this process failing at the lock (file descriptors used up) is no reason to go on
    without it: another DevRoster may be issuing meanwhile (Codex ④d round 7)."""
    browser = session.ticket(port, os.getpid())
    assert browser
    locked = session.locked

    def broken(*args, **kwargs):
        raise OSError(24, "Too many open files")

    monkeypatch.setattr(session, "locked", broken)
    assert session.redeem(browser, port) is None
    assert not session.printed_alive(f"http://127.0.0.1:{port}", os.getpid())
    monkeypatch.setattr(session, "locked", locked)  # only this one put back: conftest's stay
    assert session.redeem(browser, port)


def test_the_start_page_says_to_open_the_same_address_again(monkeypatch, tmp_path):
    from launch_client import redeem
    from test_web_session import Served

    from agent_dev.ui import screen_gate
    from agent_dev.ui.studio_server import make_server

    server = Served(make_server(tmp_path / "project", 0))
    try:
        listener = int(server.base.rsplit(":", 1)[1])
        key = session.mint(listener)
        address = f"{server.base}/launch?n=1&next=%2F#k={key}"
        held = session._printed_held
        monkeypatch.setattr(session, "_printed_held", lambda root: None)  # the lock was not had in time
        status, _headers, answer = redeem(address)
        assert status == 503 and answer == {"error": screen_gate.BUSY, "code": "launch_busy"}
        monkeypatch.setattr(session, "_printed_held", held)
        status, _headers, answer = redeem(address)  # the same address, a moment later
        assert status == 200 and isinstance(answer.get("tab"), str)
    finally:
        server.close()
