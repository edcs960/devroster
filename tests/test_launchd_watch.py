"""The launchd override watch: run lifetime, sampling, handoffs, reports (T-197 (A), adapters.launchd_watch).

Every case drives a ``Monitor`` with fake ``launchctl`` output, a fake override file and fake
clocks; no real ``launchctl`` runs here (the darwin-only OS test reads the real one, read-only).
"""

from __future__ import annotations

import plistlib
import subprocess
import threading
import time
import types

import pytest

from agent_dev.adapters import launchd_records as lr
from agent_dev.adapters import launchd_screen
from agent_dev.adapters import launchd_watch as lw
from agent_dev.domain import launchd_overrides as lo
from agent_dev.domain import launchd_text as lt

A = "com.example.alpha"


def output(*entries: tuple[str, str]) -> bytes:
    body = b"".join(b'\t\t"' + name.encode() + b'" => ' + value.encode() + b"\n" for name, value in entries)
    return b"\n\tdisabled services = {\n" + body + b"\t}\n"


class Launchd:
    """Fake ``print-disabled``: both domains print ``self.now`` unless told otherwise."""

    def __init__(self, *entries: tuple[str, str]):
        self.now = output(*entries)
        self.calls: list[tuple[str, int]] = []
        self.fail: set[str] = set()
        self.boom: BaseException | None = None

    def set(self, *entries: tuple[str, str]) -> None:
        self.now = output(*entries)

    def __call__(self, domain: str, uid: int) -> lo.DomainRead:
        self.calls.append((domain, uid))
        if self.boom is not None:
            raise self.boom
        return lo.failed(lo.EXEC) if domain in self.fail else lo.parse(self.now)


class Clock:
    def __init__(self):
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


def plist_of(values: dict[str, bool]):
    return lambda: lo.parse_plist(plistlib.dumps(values))


def monitor(tmp_path, launchd: Launchd, clock: Clock, *, app: bool = False, pid: int = 4242,
            values: dict[str, bool] | None = None) -> lw.Monitor:
    store = lr.Store(tmp_path / "launchd-watch", clock=clock, alive=lambda p, s: p != 9999)
    return lw.Monitor(store, read=launchd, plist=plist_of(values or {}), uid=501, console=lambda: 501,
                      clock=clock, mono=clock, pid=pid, app=app, spawn=False, period=5.0, grace=60.0)


def record(tmp_path) -> list[dict]:
    found = lr.Store(tmp_path / "launchd-watch").record()
    return [] if found is None else found["events"]


def test_a_run_takes_a_baseline_an_end_sample_and_a_grace_period(tmp_path):
    launchd, clock = Launchd((A, "enabled")), Clock()
    mon = monitor(tmp_path, launchd, clock)
    run = mon.begin("gate")
    assert mon.state == lw.ACTIVE and len(launchd.calls) == 2
    run.end()
    run.end()  # counted once
    assert mon.state == lw.GRACE_STATE and len(launchd.calls) == 4 and mon.count == 0
    assert [name for name, _ in mon.store().markers()] == [mon.marker]
    clock.now += 61
    mon.tick()
    assert mon.state == lw.IDLE and mon.store().markers() == []
    assert mon.store().read_last() is not None


def test_a_change_during_a_run_is_recorded_and_reported(tmp_path):
    launchd, clock, values = Launchd((A, "enabled")), Clock(), {A: False}
    mon = monitor(tmp_path, launchd, clock, values=values)  # the file confirms the value before
    seen: list = []
    mon.reporters.append(seen.append)
    run = mon.begin("mcp")
    launchd.set((A, "disabled"))
    values[A] = True
    clock.now += 5
    mon.tick()
    [event] = [e for e in record(tmp_path) if e["type"] == "change"]
    assert (event["before"], event["after"], event["phase"], event["kinds"], event["verified"]) == (
        "enabled", "disabled", "running", ["mcp"], True)
    notices = [m for m in seen if isinstance(m, lt.Notice)]
    assert len(notices) == 1 and notices[0].command == "launchctl enable gui/501/com.example.alpha"
    run.end()


def test_a_change_in_the_grace_period_is_marked_grace(tmp_path):
    launchd, clock = Launchd((A, "enabled")), Clock()
    mon = monitor(tmp_path, launchd, clock)
    mon.begin("hook").end()
    launchd.set((A, "disabled"))
    clock.now += 30
    mon.tick()
    [event] = [e for e in record(tmp_path) if e["type"] == "change"]
    assert event["phase"] == "grace" and event["kinds"] == ["hook"]


def test_a_new_run_in_the_grace_period_continues_the_chain(tmp_path):
    launchd, clock = Launchd((A, "enabled")), Clock()
    mon = monitor(tmp_path, launchd, clock)
    mon.begin("gate").end()
    calls = len(launchd.calls)
    run = mon.begin("gate")
    assert mon.state == lw.ACTIVE and len(launchd.calls) == calls  # no new baseline
    mon.tick()
    assert mon.store().markers() == []  # its own handoff is withdrawn
    run.end()


def test_overlapping_runs_end_once_when_the_last_one_ends(tmp_path):
    launchd, clock = Launchd(), Clock()
    mon = monitor(tmp_path, launchd, clock)
    one, two = mon.begin("gate"), mon.begin("cli")
    one.end()
    assert mon.state == lw.ACTIVE and mon.count == 1
    two.end()
    assert mon.state == lw.GRACE_STATE


def test_an_interrupted_baseline_restores_the_state(tmp_path):
    launchd, clock = Launchd(), Clock()
    mon = monitor(tmp_path, launchd, clock)
    launchd.boom = KeyboardInterrupt()
    with pytest.raises(KeyboardInterrupt):
        mon.begin("gate")
    assert (mon.state, mon.count) == (lw.IDLE, 0)
    launchd.boom = None
    mon.begin("gate").end()
    assert mon.state == lw.GRACE_STATE


def test_begin_waits_for_a_baseline_in_progress(tmp_path):
    launchd, clock = Launchd(), Clock()
    started, release = threading.Event(), threading.Event()
    slow = lw.Monitor(None, read=lambda d, u: (started.set(), release.wait(5), lo.parse(output()))[2],
                      plist=lambda: None, uid=501, console=lambda: 501, clock=clock, mono=clock, spawn=False)
    first: list = []
    thread = threading.Thread(target=lambda: first.append(slow.begin("gate")))
    thread.start()
    started.wait(5)
    waiter: list = []
    second = threading.Thread(target=lambda: waiter.append(slow.begin("cli")))
    second.start()
    time.sleep(0.05)
    assert not waiter  # still waiting for the baseline
    release.set()
    thread.join(5)
    second.join(5)
    assert slow.state == lw.ACTIVE and slow.count == 2
    del launchd


def test_the_handoff_carries_pending_events_and_is_cleared_after_a_save(tmp_path, monkeypatch):
    launchd, clock = Launchd((A, "enabled")), Clock()
    mon = monitor(tmp_path, launchd, clock)
    run = mon.begin("cli")
    launchd.set((A, "disabled"))
    monkeypatch.setattr(lr.Store, "add", lambda self, events, own=None, **_: None)  # busy at the end
    run.end()  # the end sample sees the change; the handoff is written before any save
    monkeypatch.undo()
    [(_, head)] = mon.store().markers()
    assert [e["after"] for e in head["pending"] if e["type"] == "change"] == ["disabled"]
    assert head["start"] is None or isinstance(head["start"], str)
    mon.tick()  # saved: the handoff is rewritten without pending events
    [(_, head)] = mon.store().markers()
    assert head["pending"] == []


def test_a_newer_record_saves_nothing_and_the_handoff_keeps_its_pending_events(tmp_path, monkeypatch):
    launchd, clock = Launchd((A, "enabled")), Clock()
    mon = monitor(tmp_path, launchd, clock)
    run = mon.begin("cli")
    launchd.set((A, "disabled"))

    def newer(self, events, own=None, **_):
        raise lr.NewerRecord
    monkeypatch.setattr(lr.Store, "add", newer)  # the save at the end meets a newer record too
    run.end()
    monkeypatch.undo()
    events = mon.store().events_path
    events.parent.mkdir(parents=True, exist_ok=True)
    events.write_text('{"version": 2}', encoding="utf-8")
    mon.tick()  # the save fails: nothing is reported and the pending events stay for a later DevRoster
    [(_, head)] = mon.store().markers()
    assert [e["type"] for e in head["pending"] if e["type"] == "change"] == ["change"]
    assert events.read_text(encoding="utf-8") == '{"version": 2}'


def test_a_saved_handoff_is_marked_collected_in_the_same_write(tmp_path, monkeypatch):
    launchd, clock = Launchd((A, "enabled")), Clock()
    mon = monitor(tmp_path, launchd, clock)
    run = mon.begin("cli")
    launchd.set((A, "disabled"))
    run.end()
    monkeypatch.setattr(lw.Monitor, "_mark", lambda self, generation: None)  # stops before clearing
    mon.tick()
    record = lr.Store(tmp_path / "launchd-watch").record()
    assert record is not None and [m.split(":")[0] for m in record["collected"]] == [mon.marker]


def test_a_baseline_whose_outside_changes_were_not_saved_never_moves_the_kept_sample(tmp_path, monkeypatch):
    launchd, clock = Launchd((A, "enabled")), Clock()
    mon = monitor(tmp_path, launchd, clock)
    mon.begin("gate").end()
    clock.now += 61
    mon.tick()  # kept: enabled
    assert mon.store().read_last() is not None
    launchd.set((A, "disabled"))
    clock.now += 100
    monkeypatch.setattr(lr.Store, "add", lambda self, events, own=None, **_: None)  # the record is busy
    other = monitor(tmp_path, launchd, clock, pid=4343)
    other.begin("gate").end()
    clock.now += 61
    other.tick()
    assert not other.advanced and mon.store().read_last()[0] < clock.now - 100  # not moved
    monkeypatch.undo()
    other.tick()  # retried: saved, then it may keep samples
    assert other.advanced
    changes = [e for e in record(tmp_path) if e["type"] == "change" and e["phase"] == "outside"]
    assert [(e["before"], e["after"]) for e in changes] == [("enabled", "disabled")]


def test_the_app_follows_a_finished_commands_handoff(tmp_path):
    launchd, clock = Launchd((A, "enabled")), Clock()
    cli = monitor(tmp_path, launchd, clock, pid=9999)  # 9999: gone right after (see monitor())
    cli.begin("cli").end()
    app = monitor(tmp_path, launchd, clock, app=True, pid=1111)
    app.serve()
    app.tick()  # start: baseline against the kept sample, then follow the handoff
    launchd.set((A, "disabled"))
    clock.now += 5
    app.tick()
    changes = [e for e in record(tmp_path) if e["type"] == "change"]
    assert [(e["after"], e["phase"]) for e in changes] == [("disabled", "handoff")]
    clock.now += 120
    app.tick()
    assert app.mono() >= app.following_until


def test_a_change_a_command_watched_is_not_recorded_again_as_unwatched(tmp_path):
    # Review 15: the command keeps its sample at the handoff, so neither the app's baseline nor
    # its end of following compares time the command watched.
    launchd, clock = Launchd((A, "enabled")), Clock()
    cli = monitor(tmp_path, launchd, clock, pid=9999)
    run = cli.begin("cli")
    cli.tick()  # its baseline went through advance
    assert cli.advanced
    launchd.set((A, "disabled"))
    clock.now += 5
    run.end()
    app = monitor(tmp_path, launchd, clock, app=True, pid=1111)
    app.serve()
    app.tick()
    clock.now += 120
    app.tick()
    app.tick()
    changes = [e for e in record(tmp_path) if e["type"] == "change"]
    assert [(e["after"], e["phase"], e["observers"], e.get("warn", False)) for e in changes] == [
        ("disabled", "running", 1, False)]


def test_time_nobody_watched_is_recorded_at_the_next_baseline(tmp_path):
    launchd, clock = Launchd((A, "enabled")), Clock()
    first = monitor(tmp_path, launchd, clock)
    first.begin("gate").end()
    clock.now += 61
    first.tick()  # grace over: last.json kept
    launchd.set((A, "disabled"))
    clock.now += 3600
    second = monitor(tmp_path, launchd, clock, pid=4343)
    second.begin("gate")
    second.tick()
    [event] = [e for e in record(tmp_path) if e["type"] == "change"]
    assert (event["phase"], event["grade"], event["warn"]) == ("outside", "record", True)


def test_a_busy_record_keeps_the_events_for_the_next_round(tmp_path, monkeypatch):
    launchd, clock = Launchd((A, "enabled")), Clock()
    mon = monitor(tmp_path, launchd, clock)
    run = mon.begin("gate")
    launchd.set((A, "disabled"))
    monkeypatch.setattr(lr.Store, "add", lambda self, events, own=None, **_: None)
    mon.tick()
    assert [e["type"] for e in mon.queue if e["type"] != "status"] == ["change"]
    monkeypatch.undo()
    mon.tick()
    assert mon.queue == [] and [e["type"] for e in record(tmp_path) if e["type"] != "status"] == ["change"]
    run.end()


def test_the_first_begin_reminds_of_unseen_notices(tmp_path):
    launchd, clock = Launchd((A, "enabled")), Clock()
    old = monitor(tmp_path, launchd, clock)
    run = old.begin("gate")
    launchd.set((A, "disabled"))
    old.tick()
    run.end()
    fresh = monitor(tmp_path, launchd, clock, pid=4343)
    seen: list = []
    fresh.reporters.append(seen.append)
    fresh.begin("gate")
    fresh.tick()
    assert seen == [lt.reminder(1)]


def test_no_gui_session_is_not_a_failure_to_report(tmp_path):
    launchd, clock = Launchd(), Clock()
    launchd.fail = {"gui"}
    mon = lw.Monitor(lr.Store(tmp_path / "w", clock=clock), read=launchd, plist=lambda: None, uid=501,
                     console=lambda: 0, clock=clock, mono=clock, spawn=False)
    mon.begin("gate").end()
    mon.tick()
    kept = lr.Store(tmp_path / "w").record()
    assert kept is None or not [e for e in kept["events"] if e["type"] == "status"]
    assert mon.chain.views().keys() == {"user"}


def test_the_module_functions_never_raise_and_honour_the_switch(monkeypatch, tmp_path):
    assert lw.begin("gate", isolated=False) is lw.NOT_WATCHED
    monkeypatch.setenv(lw.SWITCH, "off")
    previous = lw.install(monitor(tmp_path, Launchd(), Clock()))
    try:
        assert lw.begin("gate", isolated=True) is lw.NOT_WATCHED
        lw.serve_handoffs()
        monkeypatch.delenv(lw.SWITCH)
        broken = types.SimpleNamespace(begin=lambda kind: (_ for _ in ()).throw(RuntimeError("x")))
        lw.install(broken)  # type: ignore[arg-type]
        assert lw.begin("gate", isolated=True) is lw.NOT_WATCHED
    finally:
        lw.install(previous)
    lw.NOT_WATCHED.end()


class Wrapped:
    def __init__(self, state: str, fail: bool = False):
        self.isolation = {"state": state}
        self.order: list[str] = []
        self.fail = fail

    def release(self) -> None:
        self.order.append("release")
        if self.fail:
            raise OSError("x")


def test_watched_releases_first_and_always_ends(tmp_path, monkeypatch):
    mon = monitor(tmp_path, Launchd(), Clock())
    previous = lw.install(mon)
    monkeypatch.delenv(lw.SWITCH, raising=False)
    try:
        wrapped = Wrapped("isolated")
        with lw.watched(wrapped, "gate"):
            assert mon.count == 1
        assert wrapped.order == ["release"] and mon.count == 0
        with pytest.raises(OSError), lw.watched(Wrapped("isolated", fail=True), "gate"):
            pass
        assert mon.count == 0
        with lw.watched(Wrapped("off"), "gate") as run:
            assert run is lw.NOT_WATCHED
    finally:
        lw.install(previous)


def test_end_when_gone_ends_even_after_a_signal(tmp_path):
    mon = monitor(tmp_path, Launchd(), Clock())
    run = mon.begin("preview")
    done = types.SimpleNamespace(poll=lambda: -9, returncode=-9)
    released: list = []
    assert lw.end_when_gone(done, run, lambda: released.append(1), every=0) is False
    assert released == [] and mon.count == 0


def test_the_default_reader_runs_only_print_disabled_with_a_fixed_environment(monkeypatch):
    seen: dict = {}

    def run(argv, **kwargs):
        seen.update(argv=argv, **kwargs)
        return types.SimpleNamespace(returncode=0, stdout=output((A, "enabled")))

    fake = types.SimpleNamespace(run=run, DEVNULL=subprocess.DEVNULL, TimeoutExpired=subprocess.TimeoutExpired)
    monkeypatch.setattr(lw, "subprocess", fake)
    assert lw.read_domain("gui", 501).values
    assert seen["argv"] == ["/bin/launchctl", "print-disabled", "gui/501"]
    assert seen["env"] == {"PATH": "/usr/bin:/bin", "LC_ALL": "C"} and seen["timeout"] == 1.0
    assert seen["stdin"] == subprocess.DEVNULL and seen["capture_output"] and seen["check"] is False

    def slow(argv, **kwargs):
        raise subprocess.TimeoutExpired(argv, 1)

    fake.run = slow
    assert lw.read_domain("user", 501).reason == lo.TIMEOUT
    fake.run = lambda argv, **kwargs: types.SimpleNamespace(returncode=113, stdout=b"")
    assert lw.read_domain("gui", 501).reason == lo.EXEC


def test_the_override_file_is_parsed_again_only_when_it_changes(tmp_path, monkeypatch):
    folder = tmp_path / "db"
    folder.mkdir()
    path = folder / "disabled.501.plist"
    path.write_bytes(plistlib.dumps({A: True}))
    reader = lw.PlistReader(501, str(folder))
    calls: list = []
    real = lo.parse_plist
    monkeypatch.setattr(lo, "parse_plist", lambda data: (calls.append(1), real(data))[1])
    assert reader() is not None and reader() is not None and len(calls) == 1
    path.write_bytes(plistlib.dumps({A: False, "com.example.beta": True}))
    assert reader() is not None and len(calls) == 2
    path.unlink()
    assert reader() is None


def test_the_thread_runs_the_grace_period_and_stops(tmp_path):
    launchd = Launchd((A, "enabled"))
    store = lr.Store(tmp_path / "launchd-watch")
    mon = lw.Monitor(store, read=launchd, plist=lambda: None, uid=501, console=lambda: 501,
                     period=0.02, grace=0.2)
    mon.begin("gate").end()
    deadline = time.monotonic() + 5
    while mon.thread is not None and time.monotonic() < deadline:
        time.sleep(0.02)
    assert mon.thread is None and mon.state == lw.IDLE and store.markers() == []
    assert len(launchd.calls) > 4


def test_keeping_the_last_sample_survives_a_newer_record_and_a_busy_one(tmp_path, monkeypatch):
    launchd, clock = Launchd((A, "enabled")), Clock()
    mon = monitor(tmp_path, launchd, clock)
    mon.begin("gate").end()
    clock.now += 61
    mon.tick()
    kept = mon.store().read_last()
    assert kept is not None and mon.advanced
    calls: list[str] = []
    for answer in ("newer", "busy"):
        run = mon.begin("gate")
        mon.tick()  # its baseline went through advance (the real one)
        assert mon.advanced
        before = mon.store().read_last()
        def fake(self, views, at, first=None, answer=answer):
            calls.append(answer)
            if answer == "newer":
                raise lr.NewerRecord
        monkeypatch.setattr(lr.Store, "advance", fake)
        run.end()
        clock.now += 61
        mon.tick()  # keeping the sample at the end of the grace period never raises out of the loop
        assert mon.store().read_last() == before  # not moved, and nothing was raised
        monkeypatch.undo()
    assert calls == ["newer", "newer", "busy", "busy"]  # at the handoff and at the end of the grace


def test_the_sample_is_kept_only_after_its_own_changes_are_saved(tmp_path, monkeypatch):
    # Review 16: keeping a sample past a change still queued would lose it on a stop.
    launchd, clock = Launchd((A, "enabled")), Clock()
    mon = monitor(tmp_path, launchd, clock)
    run = mon.begin("gate")
    mon.tick()
    kept = mon.store().read_last()
    launchd.set((A, "disabled"))
    clock.now += 5
    monkeypatch.setattr(lr.Store, "add", lambda self, events, own=None, **_: None)  # the record is busy
    run.end()
    clock.now += 61
    mon.tick()
    assert mon.store().read_last() == kept and mon.queue  # not moved past the queued change
    monkeypatch.undo()
    mon.tick()
    assert [e["after"] for e in record(tmp_path) if e["type"] == "change"] == ["disabled"]


def failing_add(monkeypatch, store: lr.Store, full: list[bool]):
    real = store.add

    def add(incoming, own=None):
        if full[0] and incoming:
            raise OSError(28, "no space")  # the disk filled up by code inside the run
        return real(incoming, own=own)
    monkeypatch.setattr(store, "add", add)


def test_a_change_the_record_could_not_save_is_told_kept_and_saved_later(tmp_path, monkeypatch):
    # Review a2-1: a failed save never drops what was seen, nor moves the kept sample past it.
    launchd, clock, values = Launchd((A, "enabled")), Clock(), {A: False}
    mon = monitor(tmp_path, launchd, clock, values=values)
    seen: list = []
    mon.reporters.append(seen.append)
    run = mon.begin("gate")
    mon.tick()
    full = [True]
    failing_add(monkeypatch, mon.store(), full)
    launchd.set((A, "disabled"))
    values[A] = True
    clock.now += 5
    mon.tick()
    assert [m.title for m in seen if isinstance(m, lt.Notice)] and mon.unsaved and mon._busy()
    run.end()
    clock.now += 61
    mon.tick()
    assert mon.store().read_last()[0] == 1000.0  # still before the change
    [(_, head)] = mon.store().markers()  # kept past the grace: a collector saves what is unsaved
    assert [e.get("after") for e in head["pending"] if e["type"] == "change"] == ["disabled"]
    full[0] = False
    told = len(seen)
    clock.now += 5
    mon.tick()
    assert [(e["after"], e["grade"]) for e in record(tmp_path) if e["type"] == "change"] == [("disabled", "notice")]
    assert len(seen) == told and not mon.unsaved  # saved, not told twice
    assert mon.store().markers() == []  # nothing left to hand off: the handoff goes (review a2-3)


def test_a_change_is_told_when_there_is_no_record_at_all(tmp_path):
    launchd, clock, values = Launchd((A, "enabled")), Clock(), {A: False}

    def no_folder() -> lr.Store:
        raise OSError("no management folder")
    mon = lw.Monitor(no_folder, read=launchd, plist=plist_of(values), uid=501, console=lambda: 501,
                     clock=clock, mono=clock, pid=4242, spawn=False, period=5.0, grace=60.0)
    seen: list = []
    mon.reporters.append(seen.append)
    run = mon.begin("gate")
    launchd.set((A, "disabled"))
    values[A] = True
    clock.now += 5
    mon.tick()
    run.end()
    assert len([m for m in seen if isinstance(m, lt.Notice)]) == 1


def test_an_end_while_the_thread_saves_hands_off_those_events_and_keeps_the_sample(tmp_path, monkeypatch):
    # Review a2-1: events taken by a flush still under way go into the handoff, and the kept
    # sample moves only once they are saved.
    launchd, clock, values = Launchd((A, "enabled")), Clock(), {A: False}
    mon = monitor(tmp_path, launchd, clock, values=values)
    store = mon.store()
    run = mon.begin("gate")
    mon.tick()
    real, gate, inside = store.add, threading.Event(), threading.Event()

    def add(incoming, own=None):
        if incoming and not gate.is_set():
            inside.set()
            gate.wait(10)
        return real(incoming, own=own)
    monkeypatch.setattr(store, "add", add)
    launchd.set((A, "disabled"))
    values[A] = True
    clock.now += 5
    saver = threading.Thread(target=mon.tick)
    saver.start()
    assert inside.wait(10)
    ender = threading.Thread(target=run.end)
    ender.start()
    deadline = time.monotonic() + 10
    while not store.markers() and time.monotonic() < deadline:
        time.sleep(0.01)
    [(_, head)] = store.markers()
    assert [(e["type"], e.get("after")) for e in head["pending"] if e["type"] == "change"] == [("change", "disabled")]
    assert store.read_last()[0] == 1000.0  # not moved while the change is unsaved
    gate.set()
    saver.join(10)
    ender.join(10)
    assert [e["after"] for e in record(tmp_path) if e["type"] == "change"] == ["disabled"]


def test_a_followed_handoff_is_not_followed_again_when_the_apps_own_grace_ends(tmp_path):
    # Review a2-1: the followed map keeps each handoff's generation until it expires.
    launchd, clock, values = Launchd((A, "enabled")), Clock(), {A: False}
    app = monitor(tmp_path, launchd, clock, app=True, pid=777, values=values)
    cli = monitor(tmp_path, launchd, clock, pid=4242, values=values)
    app.serve()
    app.tick()
    app.begin("gate").end()  # the app's own grace until 1060
    clock.now = 1050.0
    cli.begin("hook").end()  # a handoff until 1110
    clock.now = 1052.0
    app.tick()
    launchd.set((A, "disabled"))
    values[A] = True
    clock.now = 1055.0
    app.tick()
    clock.now = 1061.0
    app.tick()  # the app's grace ends
    assert app.followed == {cli.marker: (1, 1110.0)}
    clock.now = 1200.0
    app.tick()
    app.tick()
    assert [e["observers"] for e in record(tmp_path) if e["type"] == "change"] == [1]


def test_past_the_unsaved_cap_the_newest_stay_and_the_kept_sample_never_moves(tmp_path, monkeypatch):
    # Review a2-2: decoys filling the unsaved list never push out a later change unsaid; once
    # something was dropped, the next baseline compares across it again (the kept sample stays).
    monkeypatch.setattr(lw, "UNSAVED_MOST", 3)
    names = [f"com.example.d{index}" for index in range(4)]
    launchd, clock, values = Launchd(*((name, "enabled") for name in names), (A, "enabled")), Clock(), {}
    mon = monitor(tmp_path, launchd, clock, values=values)
    run = mon.begin("gate")
    mon.tick()
    full = [True]
    failing_add(monkeypatch, mon.store(), full)
    launchd.set(*((name, "disabled") for name in names), (A, "enabled"))
    clock.now += 5
    mon.tick()
    launchd.set(*((name, "disabled") for name in names), (A, "disabled"))
    clock.now += 5
    mon.tick()
    assert [e.get("label") for e in mon.unsaved][-1] == A and mon.lost
    full[0] = False
    run.end()
    clock.now += 61
    mon.tick()
    assert mon.store().read_last()[0] == 1000.0  # never moved past what was dropped
    clock.now += 600
    again = monitor(tmp_path, launchd, clock, pid=5151, values=values)
    again.begin("gate").end()
    again.tick()
    outside = [e for e in record(tmp_path) if e["type"] == "change" and e.get("phase") == "outside"]
    assert A in [e.get("label") for e in outside]


def test_a_newer_record_keeps_the_sample_where_it_was(tmp_path, monkeypatch):
    launchd, clock, values = Launchd((A, "enabled")), Clock(), {A: False}
    mon = monitor(tmp_path, launchd, clock, values=values)
    seen: list = []
    mon.reporters.append(seen.append)
    run = mon.begin("gate")
    mon.tick()

    def newer(incoming, own=None):
        raise lr.NewerRecord
    monkeypatch.setattr(mon.store(), "add", newer)
    launchd.set((A, "disabled"))
    values[A] = True
    clock.now += 5
    mon.tick()
    run.end()
    clock.now += 61
    mon.tick()
    assert [m for m in seen if isinstance(m, lt.Notice)] and mon.lost
    assert mon.store().read_last()[0] == 1000.0


def test_an_end_while_unsaved_events_are_saved_again_hands_them_off(tmp_path, monkeypatch):
    # Review a2-2: the batch being saved again is in flight too.
    launchd, clock, values = Launchd((A, "enabled")), Clock(), {A: False}
    mon = monitor(tmp_path, launchd, clock, values=values)
    store = mon.store()
    run = mon.begin("gate")
    mon.tick()
    full = [True]
    failing_add(monkeypatch, store, full)
    launchd.set((A, "disabled"))
    values[A] = True
    clock.now += 5
    mon.tick()
    assert mon.unsaved
    failing = store.add
    gate, inside = threading.Event(), threading.Event()

    def slow(incoming, own=None):
        if incoming and not gate.is_set():
            inside.set()
            gate.wait(10)
        return failing(incoming, own=own)
    monkeypatch.setattr(store, "add", slow)
    clock.now += 5
    saver = threading.Thread(target=mon.tick)
    saver.start()
    assert inside.wait(10)
    ender = threading.Thread(target=run.end)
    ender.start()
    deadline = time.monotonic() + 10
    while not store.markers() and time.monotonic() < deadline:
        time.sleep(0.01)
    [(_, head)] = store.markers()
    assert [e.get("after") for e in head["pending"] if e["type"] == "change"] == ["disabled"]
    gate.set()
    saver.join(10)
    ender.join(10)
    assert store.read_last()[0] == 1000.0  # still unsaved: not moved


def test_a_newer_record_met_only_at_the_end_keeps_the_sample_where_it_was(tmp_path, monkeypatch):
    # Review a2-3: a short run sees the change only in its end sample; the keep that follows
    # must not move the kept sample past what it could not save.
    launchd, clock, values = Launchd((A, "enabled")), Clock(), {A: False}
    mon = monitor(tmp_path, launchd, clock, values=values)
    run = mon.begin("gate")
    mon.tick()

    def newer(incoming, own=None):
        raise lr.NewerRecord
    monkeypatch.setattr(mon.store(), "add", newer)
    launchd.set((A, "disabled"))
    values[A] = True
    clock.now += 1
    run.end()
    assert mon.lost and mon.store().read_last()[0] == 1000.0


B = "com.example.beta"


def test_a_batch_still_saving_stays_in_the_handoff_after_an_unsaved_one_is_saved(tmp_path, monkeypatch):
    # Review a2-4: saving the unsaved batch rewrites the handoff; the batch taken this round
    # (here: the record busy for it) must still be in its pending.
    launchd, clock, values = Launchd((A, "enabled"), (B, "enabled")), Clock(), {A: False, B: False}
    mon = monitor(tmp_path, launchd, clock, values=values)
    store = mon.store()
    real = store.add
    run = mon.begin("gate")
    mon.tick()
    failing_add(monkeypatch, store, [True])
    launchd.set((A, "disabled"), (B, "enabled"))
    values[A] = True
    clock.now += 5
    mon.tick()
    assert mon.unsaved

    def busy_for_beta(incoming, own=None):
        return None if any(e.get("label") == B for e in incoming) else real(incoming, own=own)
    monkeypatch.setattr(store, "add", busy_for_beta)
    launchd.set((A, "disabled"), (B, "disabled"))
    values[B] = True
    clock.now += 1
    run.end()
    [(_, head)] = store.markers()
    assert B in [e.get("label") for e in head["pending"] if e["type"] == "change"]


def test_a_failed_keep_never_fails_the_end(tmp_path, monkeypatch):
    launchd, clock, values = Launchd((A, "enabled")), Clock(), {A: False}
    mon = monitor(tmp_path, launchd, clock, values=values)
    run = mon.begin("gate")
    mon.tick()

    def full(*args, **kwargs):
        raise OSError(28, "no space")
    monkeypatch.setattr(mon.store(), "advance", full)
    launchd.set((A, "disabled"))
    values[A] = True
    clock.now += 1
    assert run.end() is True  # the end sample's notice is still told to the run log


def test_a_new_run_keeps_a_handoff_that_still_holds_unsaved_events(tmp_path, monkeypatch):
    # Review a2-4: a run beginning in the grace period clears the handoff only when nothing is unsaved.
    launchd, clock, values = Launchd((A, "enabled")), Clock(), {A: False}
    mon = monitor(tmp_path, launchd, clock, values=values)
    run = mon.begin("gate")
    mon.tick()
    failing_add(monkeypatch, mon.store(), [True])
    launchd.set((A, "disabled"))
    values[A] = True
    clock.now += 5
    mon.tick()
    run.end()
    again = mon.begin("gate")
    mon.tick()
    [(_, head)] = mon.store().markers()
    assert [e.get("after") for e in head["pending"] if e["type"] == "change"] == ["disabled"]
    again.end()


def test_a_run_beginning_while_the_app_reads_a_handoff_keeps_its_chain(tmp_path, monkeypatch):
    # Review a2-5: the chain is replaced only if nothing began while the handoff was read.
    launchd, clock = Launchd((A, "enabled")), Clock()
    app = monitor(tmp_path, launchd, clock, app=True, pid=777)
    monitor(tmp_path, launchd, clock, pid=4242).begin("cli").end()
    app.serve()
    app.tick()  # start, then follow the first handoff
    monitor(tmp_path, launchd, clock, pid=4343).begin("hook").end()
    clock.now += 1
    store = app.store()
    real = store.body
    runs: list = []

    def body(name, head):
        runs.append(app.begin("gate"))  # following: the run takes over the current chain
        return real(name, head)
    monkeypatch.setattr(store, "body", body)
    chain = app.chain
    app.tick()
    assert runs and app.state == lw.ACTIVE and app.chain is chain
    runs[0].end()


def test_a_handoff_whose_body_could_not_be_read_is_read_again(tmp_path, monkeypatch):
    # Review a2-5: a generation counts as followed only once its sample was taken over.
    launchd, clock = Launchd((A, "enabled")), Clock()
    app = monitor(tmp_path, launchd, clock, app=True, pid=777)
    app.serve()
    app.tick()
    cli = monitor(tmp_path, launchd, clock, pid=4242)
    cli.begin("cli").end()
    store = app.store()
    real = store.body
    monkeypatch.setattr(store, "body", lambda name, head: None)  # a write was under way
    app.tick()
    assert cli.marker not in app.followed
    monkeypatch.setattr(store, "body", real)
    app.tick()
    assert cli.marker in app.followed and app.keep_due


def test_an_end_whose_handoff_failed_still_saves_what_it_saw(tmp_path, monkeypatch):
    # Review a2-5: a short command saves its events at the end even before its baseline was compared.
    launchd, clock = Launchd((A, "enabled")), Clock()
    mon = monitor(tmp_path, launchd, clock)
    run = mon.begin("check")
    assert not mon.advanced  # the thread has not compared the baseline yet
    launchd.set((A, "disabled"))

    def refuse(*args, **kwargs):
        raise OSError(28, "no space")
    monkeypatch.setattr(mon.store(), "write_marker", refuse)
    run.end()
    assert [e["after"] for e in record(tmp_path) if e["type"] == "change"] == ["disabled"]


def test_a_command_without_the_app_collects_a_stopped_commands_pending_events(tmp_path, monkeypatch):
    # Review a2-5: every new baseline collects handoffs left with unsaved events, changes or not.
    launchd, clock = Launchd((A, "enabled")), Clock()
    gone = monitor(tmp_path, launchd, clock, pid=9999)  # 9999: gone right after (see monitor())
    run = gone.begin("check")
    launchd.set((A, "disabled"))
    monkeypatch.setattr(lr.Store, "add", lambda self, events, own=None, **_: None)  # busy to the end
    run.end()
    assert gone.queue and record(tmp_path) == []
    monkeypatch.undo()
    later = monitor(tmp_path, launchd, clock, pid=4343)
    later.begin("gate")
    later._run_tasks()
    later._flush()  # nothing of its own to save: the collection alone saves them
    assert [e["after"] for e in record(tmp_path) if e["type"] == "change"] == ["disabled"]


def test_a_keep_the_record_was_too_busy_for_is_tried_again(tmp_path, monkeypatch):
    # Review a2-5: a busy record at the end of the grace period keeps the keep due.
    launchd, clock = Launchd((A, "enabled")), Clock()
    mon = monitor(tmp_path, launchd, clock, app=True)
    mon.begin("gate")
    mon.tick()
    assert mon.advanced
    mon.count, mon.kinds["gate"] = 1, 1
    real, busy = lr.Store.advance, [False]

    def advance(self, views, at, first=None):
        if busy[0]:
            busy[0] = False
            return None
        return real(self, views, at, first=first)
    monkeypatch.setattr(lr.Store, "advance", advance)
    mon.finish("gate")
    launchd.set((A, "disabled"))
    clock.now += 30
    mon.tick()
    before = mon.store().read_last()
    busy[0] = True
    clock.now += 31
    mon.tick()  # the grace ends; the record is busy
    assert mon.keep_due and mon._busy() and mon.store().read_last() == before
    mon.tick()
    assert not mon.keep_due and mon.store().read_last() != before


class NoThread(threading.Thread):
    def start(self):
        raise RuntimeError("can't start new thread")


def test_a_thread_that_cannot_start_leaves_the_watch_usable(tmp_path, monkeypatch):
    # Review a2-5: no thread is only a missing grace period, never a run stuck in its baseline.
    launchd, clock = Launchd((A, "enabled")), Clock()
    mon = monitor(tmp_path, launchd, clock)
    mon.spawn = True
    monkeypatch.setattr(lw.threading, "Thread", NoThread)
    run = mon.begin("gate")
    assert mon.state == lw.ACTIVE and mon.thread is None and mon.count == 1
    monkeypatch.undo()
    mon.spawn = False
    run.end()
    assert mon.state == lw.GRACE_STATE and mon.count == 0


def test_a_short_command_leaves_its_sample_even_before_its_thread_compared_the_baseline(tmp_path):
    # Review a2-6: the end runs the baseline's comparison itself, so last.json is kept.
    launchd, clock = Launchd((A, "enabled")), Clock()
    first = monitor(tmp_path, launchd, clock)
    first.begin("cli").end()  # no tick: it exits before its thread ran
    assert first.store().read_last() is not None
    launchd.set((A, "disabled"))  # while nobody watched
    clock.now += 7200
    later = monitor(tmp_path, launchd, clock, pid=4343)
    later.begin("cli")
    later._run_tasks()
    assert [(e["after"], e["phase"]) for e in record(tmp_path) if e["type"] == "change"] == [("disabled", "outside")]


def test_the_app_compares_every_handoff_and_reads_again_only_those_it_could_not(tmp_path, monkeypatch):
    # Review a2-6/7: each handoff counts as followed once its sample was compared.
    launchd, clock = Launchd((A, "enabled")), Clock()
    app = monitor(tmp_path, launchd, clock, app=True, pid=777)
    app.serve()
    app.tick()
    first = monitor(tmp_path, launchd, clock, pid=4242)
    first.begin("cli").end()
    clock.now += 2
    second = monitor(tmp_path, launchd, clock, pid=4343)
    second.begin("hook").end()
    store = app.store()
    real, read = store.body, []

    def body(name, head):
        read.append(name)
        if len(read) == 1:
            raise PermissionError(13, "denied")
        return real(name, head)
    monkeypatch.setattr(store, "body", body)
    app.tick()
    assert set(app.followed) == {second.marker}
    app.tick()
    assert read == [first.marker, second.marker, first.marker]
    assert set(app.followed) == {first.marker, second.marker}


def test_a_change_only_a_later_handoff_shows_is_not_lost(tmp_path):
    # Review a2-7: the later sample is compared too, not only the oldest.
    launchd, clock = Launchd((A, "enabled")), Clock()
    app = monitor(tmp_path, launchd, clock, app=True, pid=777)
    app.serve()
    app.tick()
    launchd.set((A, "disabled"))
    monitor(tmp_path, launchd, clock, pid=4242).begin("cli").end()
    launchd.set((A, "enabled"))
    clock.now += 1
    monitor(tmp_path, launchd, clock, pid=4343).begin("hook").end()
    launchd.set((A, "disabled"))
    clock.now += 1
    app.tick()
    assert ("enabled", "disabled", "handoff") in [
        (e["before"], e["after"], e["phase"]) for e in record(tmp_path) if e["type"] == "change"]


def test_a_run_beginning_before_the_app_took_a_handoff_over_takes_its_own_baseline(tmp_path, monkeypatch):
    # Review a2-7: following starts only once the sample was taken over.
    launchd, clock = Launchd((A, "disabled")), Clock()
    app = monitor(tmp_path, launchd, clock, app=True, pid=777)
    app.serve()
    app.tick()
    launchd.set((A, "enabled"))
    monitor(tmp_path, launchd, clock, pid=4242).begin("cli").end()
    clock.now += 1
    store = app.store()
    real, runs = store.body, []

    def body(name, head):
        runs.append(app.begin("gate"))
        return real(name, head)
    monkeypatch.setattr(store, "body", body)
    app.tick()
    launchd.set((A, "disabled"))
    clock.now += 5
    app.tick()
    runs[0].end()
    assert ("enabled", "disabled", "running") in [
        (e["before"], e["after"], e["phase"]) for e in record(tmp_path) if e["type"] == "change"]


def test_an_end_waits_for_the_baseline_comparison_the_thread_is_doing(tmp_path, monkeypatch):
    # Review a2-7: a comparison taken by the thread but not finished is waited for, not skipped.
    launchd, clock = Launchd((A, "enabled")), Clock()
    mon = monitor(tmp_path, launchd, clock)
    run = mon.begin("cli")
    entered, go = threading.Event(), threading.Event()
    real = mon._outside

    def slow(at, chain=None):
        entered.set()
        go.wait(5)
        real(at, chain)
    monkeypatch.setattr(mon, "_outside", slow)
    worker = threading.Thread(target=mon._run_tasks)
    worker.start()
    assert entered.wait(5)
    ender = threading.Thread(target=run.end)
    ender.start()
    ender.join(0.3)
    assert ender.is_alive()  # waiting for the thread's comparison
    go.set()
    worker.join(5)
    ender.join(5)
    assert not ender.is_alive() and mon.advanced and mon.store().read_last() is not None


def test_a_failing_reminder_never_stops_the_end_from_saving(tmp_path, monkeypatch):
    # Review a2-7: each task fails on its own.
    launchd, clock = Launchd((A, "enabled")), Clock()
    mon = monitor(tmp_path, launchd, clock)
    run = mon.begin("cli")
    launchd.set((A, "disabled"))

    def broken():
        raise OSError(5, "read error")
    monkeypatch.setattr(mon.store(), "unseen", broken)
    run.end()
    assert [e["after"] for e in record(tmp_path) if e["type"] == "change"] == ["disabled"]
    assert [name for name, _ in mon.store().markers()] == [mon.marker]


def test_a_late_removal_never_removes_the_handoff_a_later_end_wrote(tmp_path):
    # Review a2-7: the removal a new run asked for is dropped once that run ended again.
    launchd, clock = Launchd((A, "enabled")), Clock()
    mon = monitor(tmp_path, launchd, clock)
    mon.begin("cli").end()
    run = mon.begin("cli")  # in the grace period: the handoff is to go
    with mon._cv:
        late, mon.tasks = mon.tasks, []  # taken by the thread, which stalls
    run.end()  # a new handoff
    assert ("unmark", None) in late
    mon._unmark()
    assert [name for name, _ in mon.store().markers()] == [mon.marker]


def test_a_handoff_read_while_the_app_runs_is_still_compared(tmp_path, monkeypatch):
    # Review a2-8: the app's own chain stays, the handoff's sample is compared with now apart.
    launchd, clock = Launchd((A, "enabled")), Clock()
    monkeypatch.setattr(lr.Store, "advance", lambda self, views, at, first=None: None)  # never kept
    monitor(tmp_path, launchd, clock, pid=4242).begin("cli").end()
    monkeypatch.undo()
    launchd.set((A, "disabled"))
    clock.now += 1
    app = monitor(tmp_path, launchd, clock, app=True, pid=777)
    app.serve()
    run = app.begin("gate")  # its baseline already sees the change
    app.tick()
    run.end()
    assert ("enabled", "disabled", "handoff") in [
        (e["before"], e["after"], e["phase"]) for e in record(tmp_path) if e["type"] == "change"]


def test_the_app_follows_a_handoff_past_its_own_grace_period(tmp_path):
    # Review a2-8: a handoff read during the app's own grace is followed to its own end.
    launchd, clock = Launchd((A, "enabled")), Clock()
    app = monitor(tmp_path, launchd, clock, app=True, pid=777)
    app.serve()
    app.tick()
    app.begin("gate").end()  # the app's own grace until 1060
    clock.now = 1050.0
    monitor(tmp_path, launchd, clock, pid=4242).begin("hook").end()  # a handoff until 1110
    clock.now = 1052.0
    app.tick()
    clock.now = 1061.0
    app.tick()  # the app's grace ends
    launchd.set((A, "disabled"))
    clock.now = 1065.0
    app.tick()
    assert ("disabled", "handoff") in [(e["after"], e["phase"]) for e in record(tmp_path) if e["type"] == "change"]


def test_the_handoff_carries_every_event_older_than_its_sample(tmp_path, monkeypatch):
    # Review a2-8: the sample and the pending events are taken under one lock.
    launchd, clock = Launchd((A, "enabled")), Clock()
    mon = monitor(tmp_path, launchd, clock)
    run = mon.begin("cli")
    monkeypatch.setattr(lr.Store, "add", lambda self, events, own=None, **_: None)  # busy to the end
    real = mon._run_tasks

    def tasks(final=False):
        real(final=final)
        launchd.set((A, "disabled"))
        mon._step("grace")  # the thread samples between the end's sample and its handoff
    monkeypatch.setattr(mon, "_run_tasks", tasks)
    run.end()
    [(_, head)] = mon.store().markers()
    assert [e["after"] for e in head["pending"] if e["type"] == "change"] == ["disabled"]


def test_the_grace_periods_last_round_samples_before_it_closes(tmp_path):
    # Review a2-8: a change in the last seconds of the grace period is seen.
    launchd, clock = Launchd((A, "enabled")), Clock()
    mon = monitor(tmp_path, launchd, clock)
    mon.begin("gate").end()
    clock.now += 55
    mon.tick()
    launchd.set((A, "disabled"))
    clock.now += 5
    mon.tick()
    assert mon.state == lw.IDLE
    assert [(e["after"], e["phase"]) for e in record(tmp_path) if e["type"] == "change"] == [("disabled", "grace")]


def test_a_baseline_compared_again_after_later_samples_still_compares_its_first_view(tmp_path, monkeypatch):
    # Review a2-8: a retried comparison uses each domain's first view, not one past the baseline time.
    launchd, clock = Launchd((A, "enabled")), Clock()
    first = monitor(tmp_path, launchd, clock)
    first.begin("gate").end()
    clock.now += 61
    first.tick()
    launchd.set((A, "disabled"))
    clock.now += 100
    monkeypatch.setattr(lr.Store, "add", lambda self, events, own=None, **_: None)  # busy
    mon = monitor(tmp_path, launchd, clock, pid=4343)
    run = mon.begin("gate")
    mon.tick()
    clock.now += 5
    mon.tick()  # later samples
    monkeypatch.undo()
    mon.tick()  # the retried comparison itself saves it (not only the end's keep)
    assert ("enabled", "disabled", "outside") in [
        (e["before"], e["after"], e["phase"]) for e in record(tmp_path) if e["type"] == "change"]
    run.end()


def test_a_followed_handoffs_last_round_samples_before_following_ends(tmp_path):
    # Review a2-9: like the app's own grace period, following ends with one last sample.
    launchd, clock = Launchd((A, "enabled")), Clock()
    monitor(tmp_path, launchd, clock, pid=4242).begin("cli").end()  # a handoff until 1060
    app = monitor(tmp_path, launchd, clock, app=True, pid=777)
    app.serve()
    app.tick()
    clock.now = 1056.0
    app.tick()
    launchd.set((A, "disabled"))
    clock.now = 1061.0
    app.tick()
    assert ("disabled", "handoff") in [(e["after"], e["phase"]) for e in record(tmp_path) if e["type"] == "change"]


def test_a_late_round_never_closes_a_newer_grace_period(tmp_path, monkeypatch):
    # Review a2-9: the round closes only the grace period it saw ending.
    launchd, clock = Launchd((A, "enabled")), Clock()
    mon = monitor(tmp_path, launchd, clock)
    mon.begin("gate").end()
    clock.now += 60
    real, done = mon._step, []

    def step(phase, only_status=False):
        found = real(phase, only_status)
        if not done:
            done.append(phase)
            mon.begin("gate").end()  # a new run begins and ends right after the last sample
        return found
    monkeypatch.setattr(mon, "_step", step)
    mon.tick()
    assert mon.state == lw.GRACE_STATE
    launchd.set((A, "disabled"))
    clock.now += 30
    mon.tick()
    assert [(e["after"], e["phase"]) for e in record(tmp_path) if e["type"] == "change"] == [("disabled", "grace")]


def test_a_handoff_whose_events_met_a_newer_record_stays_for_a_collector(tmp_path, monkeypatch):
    # Review a2-9: events this version could not save are left in the handoff, not removed with it.
    launchd, clock = Launchd((A, "enabled")), Clock()
    mon = monitor(tmp_path, launchd, clock)
    run = mon.begin("check")
    launchd.set((A, "disabled"))

    def newer(self, events, own=None, **_):
        raise lr.NewerRecord
    monkeypatch.setattr(lr.Store, "add", newer)
    run.end()
    monkeypatch.undo()
    clock.now += 61
    mon.tick()
    [(_, head)] = mon.store().markers()
    assert [e["after"] for e in head["pending"] if e["type"] == "change"] == ["disabled"]


def test_a_baseline_that_read_nothing_is_compared_at_the_first_good_view(tmp_path):
    # Review a2-9: the time nobody watched is compared once a view is there.
    launchd, clock = Launchd((A, "enabled")), Clock()
    first = monitor(tmp_path, launchd, clock)
    first.begin("gate").end()
    clock.now += 61
    first.tick()  # kept: enabled
    launchd.set((A, "disabled"))
    launchd.fail = set(lo.DOMAINS)
    clock.now += 100
    mon = monitor(tmp_path, launchd, clock, pid=4343)
    run = mon.begin("gate")
    mon.tick()  # nothing read: nothing compared yet
    launchd.fail = set()
    clock.now += 5
    mon.tick()  # the first good view
    mon.tick()
    assert ("enabled", "disabled", "outside") in [
        (e["before"], e["after"], e["phase"]) for e in record(tmp_path) if e["type"] == "change"]
    run.end()


def test_a_handoff_compared_in_a_round_whose_reads_failed_is_compared_again(tmp_path, monkeypatch):
    # Review a2-10: a handoff counts as followed only once a sample of now was compared with it.
    launchd, clock = Launchd((A, "enabled")), Clock()
    monkeypatch.setattr(lr.Store, "advance", lambda self, views, at, first=None: None)  # never kept
    monitor(tmp_path, launchd, clock, pid=4242).begin("cli").end()
    monkeypatch.undo()
    launchd.set((A, "disabled"))
    clock.now += 1
    app = monitor(tmp_path, launchd, clock, app=True, pid=777)
    app.serve()
    run = app.begin("gate")
    launchd.fail = set(lo.DOMAINS)
    app.tick()
    launchd.fail = set()
    clock.now += 5
    app.tick()
    run.end()
    assert ("enabled", "disabled", "handoff") in [
        (e["before"], e["after"], e["phase"]) for e in record(tmp_path) if e["type"] == "change"]


def test_a_first_good_view_in_the_last_grace_round_is_still_compared(tmp_path):
    # Review a2-10: the comparison a failed baseline left due runs right after the sample.
    launchd, clock = Launchd((A, "enabled")), Clock()
    first = monitor(tmp_path, launchd, clock)
    first.begin("gate").end()
    clock.now += 61
    first.tick()  # kept: enabled
    launchd.set((A, "disabled"))
    launchd.fail = set(lo.DOMAINS)
    clock.now += 100
    mon = monitor(tmp_path, launchd, clock, pid=4343)
    mon.begin("gate").end()
    launchd.fail = set()
    clock.now += 60
    mon.tick()  # the grace period's last round: its first good view
    assert ("enabled", "disabled", "outside") in [
        (e["before"], e["after"], e["phase"]) for e in record(tmp_path) if e["type"] == "change"]


def test_a_run_beginning_before_followings_last_round_keeps_the_followed_chain(tmp_path):
    # Review a2-10: following's last comparison is not pushed out by a run that begins first.
    launchd, clock = Launchd((A, "enabled")), Clock()
    monitor(tmp_path, launchd, clock, pid=4242).begin("cli").end()  # a handoff until 1060
    app = monitor(tmp_path, launchd, clock, app=True, pid=777)
    app.serve()
    app.tick()
    launchd.set((A, "disabled"))
    clock.now = 1061.0
    run = app.begin("gate")  # before the thread's round that ends following
    app.tick()
    run.end()
    assert ("enabled", "disabled", "running") in [
        (e["before"], e["after"], e["phase"]) for e in record(tmp_path) if e["type"] == "change"]


def test_the_app_start_compares_the_chain_it_observed(tmp_path, monkeypatch):
    # Review a2-10: a run beginning during the start's sample never takes its comparison over.
    launchd, clock = Launchd((A, "enabled")), Clock()
    first = monitor(tmp_path, launchd, clock)
    first.begin("gate").end()
    clock.now += 61
    first.tick()  # kept: enabled
    launchd.set((A, "disabled"))
    clock.now += 100
    app = monitor(tmp_path, launchd, clock, app=True, pid=777)
    real, runs = app._reads, []

    def reads():
        found = real()
        if not runs:
            worker = threading.Thread(target=lambda: runs.append(app.begin("gate")))
            runs.append(worker)
            worker.start()
            deadline = time.monotonic() + 5
            while app.state != lw.STARTING and time.monotonic() < deadline:
                time.sleep(0.01)
            launchd.set((A, "enabled"))  # back before the run's own baseline
        return found
    monkeypatch.setattr(app, "_reads", reads)
    app.serve()
    app.tick()
    runs[0].join(5)
    runs[1].end()
    assert ("enabled", "disabled", "outside") in [
        (e["before"], e["after"], e["phase"]) for e in record(tmp_path) if e["type"] == "change"]


def test_a_run_beginning_just_before_followings_last_sample_keeps_the_chain(tmp_path, monkeypatch):
    # Review a2-11: following's end counts as run only after its last sample.
    launchd, clock = Launchd((A, "enabled")), Clock()
    monitor(tmp_path, launchd, clock, pid=4242).begin("cli").end()  # a handoff until 1060
    app = monitor(tmp_path, launchd, clock, app=True, pid=777)
    app.serve()
    app.tick()
    launchd.set((A, "disabled"))
    clock.now = 1061.0
    real, runs = app._step, []

    def step(phase, only_status=False):
        if phase == "handoff" and not runs:
            runs.append(app.begin("gate"))  # begins between the round's start and its sample
        return real(phase, only_status)
    monkeypatch.setattr(app, "_step", step)
    app.tick()
    runs[0].end()
    assert [e for e in record(tmp_path)
            if e["type"] == "change" and e["after"] == "disabled" and e["phase"] != "outside"]


def test_a_busy_app_start_comparison_is_retried_with_its_own_chain(tmp_path, monkeypatch):
    # Review a2-11: the retry keeps the start's first views; nothing moves last.json past it meanwhile.
    launchd, clock = Launchd((A, "enabled")), Clock()
    first = monitor(tmp_path, launchd, clock)
    first.begin("gate").end()
    clock.now += 61
    first.tick()  # kept: enabled
    launchd.set((A, "disabled"))
    clock.now += 100
    app = monitor(tmp_path, launchd, clock, app=True, pid=777)
    real, busy = lr.Store.advance, [True]

    def advance(self, views, at, first=None):
        if busy[0]:
            busy[0] = False
            return None
        return real(self, views, at, first=first)
    monkeypatch.setattr(lr.Store, "advance", advance)
    app.serve()
    app.tick()  # the start's comparison met a busy record
    launchd.set((A, "enabled"))
    clock.now += 5
    run = app.begin("gate")  # a new baseline: enabled again
    app.tick()
    run.end()
    assert ("enabled", "disabled", "outside") in [
        (e["before"], e["after"], e["phase"]) for e in record(tmp_path) if e["type"] == "change"]


def test_a_retried_app_start_comparison_is_never_passed_by_a_newer_baseline(tmp_path, monkeypatch):
    # Review a2-12: the busy older comparison goes first; a newer one waits behind it.
    launchd, clock = Launchd((A, "enabled")), Clock()
    first = monitor(tmp_path, launchd, clock)
    first.begin("gate").end()
    clock.now += 61
    first.tick()  # kept: enabled
    launchd.set((A, "disabled"))
    clock.now += 100
    app = monitor(tmp_path, launchd, clock, app=True, pid=777)
    real, runs = lr.Store.advance, []

    def advance(self, views, at, first=None):
        if not runs:  # the start's comparison waits for the lock while a run begins
            launchd.set((A, "enabled"))
            clock.now += 1
            runs.append(app.begin("gate"))
            return None
        return real(self, views, at, first=first)
    monkeypatch.setattr(lr.Store, "advance", advance)
    app.serve()
    app.tick()
    app.tick()
    runs[0].end()
    assert ("enabled", "disabled", "outside") in [
        (e["before"], e["after"], e["phase"]) for e in record(tmp_path) if e["type"] == "change"]


def test_a_change_whose_save_was_put_off_in_the_grace_period_goes_into_the_handoff(tmp_path, monkeypatch):
    # Review a2-12: the handoff's pending follows a busy record; its end stays the grace period's.
    launchd, clock = Launchd((A, "enabled")), Clock()
    mon = monitor(tmp_path, launchd, clock)
    mon.begin("cli").end()
    [(_, head)] = mon.store().markers()
    until = head["until"]
    launchd.set((A, "disabled"))
    clock.now += 5
    monkeypatch.setattr(lr.Store, "add", lambda self, events, own=None, **_: None)  # busy
    mon.tick()
    [(_, head)] = mon.store().markers()
    assert [e["after"] for e in head["pending"] if e["type"] == "change"] == ["disabled"]
    assert head["until"] == until


def test_a_change_put_off_in_the_grace_periods_last_round_goes_into_the_handoff(tmp_path, monkeypatch):
    # Review a2-13: the last round's sample closes the grace period; its busy save still reaches the handoff.
    launchd, clock = Launchd((A, "enabled")), Clock()
    mon = monitor(tmp_path, launchd, clock)
    mon.begin("cli").end()
    launchd.set((A, "disabled"))
    clock.now += 60
    monkeypatch.setattr(lr.Store, "add", lambda self, events, own=None, **_: None)  # busy
    mon.tick()
    assert mon.state == lw.IDLE
    [(_, head)] = mon.store().markers()
    assert [e["after"] for e in head["pending"] if e["type"] == "change"] == ["disabled"]


def chain_at(launchd: Launchd, at: float) -> lo.Chain:
    chain = lo.Chain()
    chain.observe(at, {domain: launchd(domain, 501) for domain in lo.DOMAINS}, plist_of({}), "running", ["gate"])
    return chain


def test_comparisons_put_off_together_stay_in_order_before_a_newer_one(tmp_path, monkeypatch):
    # Review a2-13: a batch puts back its busy comparison and the ones after it, all before a newer one.
    launchd, clock = Launchd((A, "enabled")), Clock()
    first = monitor(tmp_path, launchd, clock)
    first.begin("gate").end()
    clock.now += 61
    first.tick()  # kept: enabled
    app = monitor(tmp_path, launchd, clock, app=True, pid=777)
    older = [("outside", (clock.now + 1, chain_at(launchd, clock.now + 1)))]
    launchd.set((A, "disabled"))
    older.append(("outside", (clock.now + 2, chain_at(launchd, clock.now + 2))))  # only it saw the disable
    launchd.set((A, "enabled"))
    newer = ("outside", (clock.now + 3, chain_at(launchd, clock.now + 3)))
    real, calls = lr.Store.advance, []

    def advance(self, views, at, first=None):
        calls.append(at)
        if len(calls) == 1:  # busy while a run begins and adds its baseline's comparison
            app.tasks.append(newer)
            return None
        return real(self, views, at, first=first)
    monkeypatch.setattr(lr.Store, "advance", advance)
    app.tasks = list(older)
    app._run_tasks()
    app._run_tasks()
    assert ("enabled", "disabled", "outside") in [
        (e["before"], e["after"], e["phase"]) for e in record(tmp_path) if e["type"] == "change"]


def test_a_handoff_followed_past_the_apps_own_grace_keeps_its_last_sample(tmp_path):
    # Review a2-14: following's end keeps its last sample, not the app's own grace end before it.
    launchd, clock = Launchd((A, "enabled")), Clock()
    app = monitor(tmp_path, launchd, clock, app=True, pid=777)
    app.serve()
    app.tick()
    app.begin("gate").end()  # the app's own grace until 1060
    clock.now = 1050.0
    monitor(tmp_path, launchd, clock, pid=4242).begin("hook").end()  # a handoff until 1110
    clock.now = 1052.0
    app.tick()
    launchd.set((A, "disabled"))
    clock.now = 1061.0
    app.tick()  # the app's grace ends: kept disabled
    launchd.set((A, "enabled"))
    clock.now = 1065.0
    app.tick()
    clock.now = 1111.0
    app.tick()  # following ends: its last sample (enabled) is kept
    launchd.set((A, "disabled"))
    clock.now = 1200.0
    monitor(tmp_path, launchd, clock, pid=5555).begin("gate").end()
    assert ("enabled", "disabled", "outside") in [
        (e["before"], e["after"], e["phase"]) for e in record(tmp_path) if e["type"] == "change"]


def test_a_run_beginning_as_following_ends_keeps_the_followed_chain(tmp_path, monkeypatch):
    # Review a2-15: following counts as closed only after its last sample was kept.
    launchd, clock = Launchd((A, "enabled")), Clock()
    app = monitor(tmp_path, launchd, clock, app=True, pid=777)
    app.serve()
    app.tick()
    app.begin("gate").end()  # the app's own grace until 1060
    clock.now = 1050.0
    monitor(tmp_path, launchd, clock, pid=4242).begin("hook").end()  # a handoff until 1110
    clock.now = 1052.0
    app.tick()
    launchd.set((A, "disabled"))
    clock.now = 1061.0
    app.tick()  # the app's grace ends: kept disabled
    launchd.set((A, "enabled"))
    clock.now = 1065.0
    app.tick()
    real, runs = lw.Monitor._keep_last, []

    def keep(self):
        if not runs:  # a run begins, the service off again, just before following's last keep
            launchd.set((A, "disabled"))
            runs.append(self.begin("gate"))
        real(self)
    monkeypatch.setattr(lw.Monitor, "_keep_last", keep)
    clock.now = 1111.0
    app.tick()
    monkeypatch.setattr(lw.Monitor, "_keep_last", real)
    runs[0].end()
    app.tick()
    assert [e["phase"] for e in record(tmp_path)
            if e["type"] == "change" and e["after"] == "disabled" and e["from"] >= 1065.0] == ["running"]


def test_a_new_handoff_never_replaces_a_chain_still_followed(tmp_path):
    # Review a2-15: the app keeps following its own chain; a later handoff's is compared apart.
    launchd, clock = Launchd((A, "disabled")), Clock()
    monitor(tmp_path, launchd, clock, pid=4242).begin("cli").end()  # a handoff until 1060
    app = monitor(tmp_path, launchd, clock, app=True, pid=777)
    app.serve()
    app.tick()
    launchd.set((A, "enabled"))
    clock.now = 1005.0
    app.tick()  # followed: enabled
    launchd.set((A, "disabled"))
    clock.now = 1010.0
    monitor(tmp_path, launchd, clock, pid=5555).begin("cli").end()  # its baseline already disabled
    app._follow()  # read before the app's next sample
    clock.now = 1015.0
    app.tick()
    print("EV", [(e["before"], e["after"], e["phase"], e["from"], e["to"]) for e in record(tmp_path) if e["type"] == "change"]); assert ("enabled", "disabled") in [(e["before"], e["after"]) for e in record(tmp_path) if e["type"] == "change"]


def test_a_new_run_keeps_a_handoff_whose_events_still_wait_for_the_record(tmp_path, monkeypatch):
    # Review a2-15: a handoff stays while its events are queued, not only while unsaved.
    launchd, clock = Launchd((A, "enabled")), Clock()
    mon = monitor(tmp_path, launchd, clock)
    run = mon.begin("cli")
    launchd.set((A, "disabled"))
    monkeypatch.setattr(lr.Store, "add", lambda self, events, own=None, **_: None)  # busy
    run.end()
    assert mon.queue and mon.store().markers()
    mon.begin("cli")
    mon._run_tasks()
    assert mon.store().markers()


def test_a_run_beginning_while_followings_keep_waits_carries_the_chain_on(tmp_path, monkeypatch):
    # Review a2-16: a busy keep leaves the followed chain in place for the next run.
    launchd, clock = Launchd((A, "enabled")), Clock()
    app = monitor(tmp_path, launchd, clock, app=True, pid=777)
    app.serve()
    app.tick()
    app.begin("gate").end()  # the app's own grace until 1060
    clock.now = 1050.0
    monitor(tmp_path, launchd, clock, pid=4242).begin("hook").end()  # a handoff until 1110
    clock.now = 1052.0
    app.tick()
    launchd.set((A, "disabled"))
    clock.now = 1061.0
    app.tick()  # the app's grace ends: kept disabled
    launchd.set((A, "enabled"))
    clock.now = 1065.0
    app.tick()
    real = lr.Store.advance
    monkeypatch.setattr(lr.Store, "advance", lambda self, views, at, first=None: None)  # the keep is busy
    clock.now = 1111.0
    app.tick()
    monkeypatch.setattr(lr.Store, "advance", real)
    launchd.set((A, "disabled"))
    clock.now = 1112.0
    app.begin("gate").end()
    app.tick()
    assert [e["phase"] for e in record(tmp_path)
            if e["type"] == "change" and e["after"] == "disabled" and e["from"] >= 1065.0] == ["running"]


def test_an_app_start_comparison_that_failed_to_save_is_tried_again(tmp_path, monkeypatch):
    # Review a2-16: a failed save is retried with the start's own first view, like a busy one.
    launchd, clock = Launchd((A, "enabled")), Clock()
    first = monitor(tmp_path, launchd, clock)
    first.begin("gate").end()
    clock.now += 61
    first.tick()  # kept: enabled
    launchd.set((A, "disabled"))
    clock.now += 100
    app = monitor(tmp_path, launchd, clock, app=True, pid=777)
    real = lr.Store.advance

    def full(self, views, at, first=None):
        raise OSError("disk full")
    monkeypatch.setattr(lr.Store, "advance", full)
    app.serve()
    app.tick()
    assert app.tasks and app.pause_until > clock.now  # again after a round's wait, never at once
    monkeypatch.setattr(lr.Store, "advance", real)
    launchd.set((A, "enabled"))
    clock.now += 6
    app.tick()
    assert ("enabled", "disabled", "outside") in [
        (e["before"], e["after"], e["phase"]) for e in record(tmp_path) if e["type"] == "change"]


def test_a_run_beginning_as_the_apps_grace_closes_carries_its_chain_on(tmp_path, monkeypatch):
    # Review a2-16: the grace's last sample is kept before a new run may take a new baseline.
    launchd, clock = Launchd((A, "disabled")), Clock()
    app = monitor(tmp_path, launchd, clock, app=True, pid=777)
    app.serve()
    app.tick()  # kept: disabled
    app.begin("gate").end()  # grace until 1060
    launchd.set((A, "enabled"))
    clock.now = 1030.0
    app.tick()
    real, runs = lw.Monitor._keep_last, []

    def keep(self):
        if not runs:  # off again and a run begins, between the grace's close and its keep
            launchd.set((A, "disabled"))
            runs.append(self.begin("gate"))
        real(self)
    monkeypatch.setattr(lw.Monitor, "_keep_last", keep)
    clock.now = 1061.0
    app.tick()
    monkeypatch.setattr(lw.Monitor, "_keep_last", real)
    runs[0].end()
    app.tick()
    assert ("enabled", "disabled") in [(e["before"], e["after"]) for e in record(tmp_path) if e["type"] == "change"]


def test_an_app_closed_in_its_grace_period_has_kept_what_it_watched(tmp_path):
    # Review a2-17: the app keeps at a run's end like a short command (it may be closed in the grace).
    launchd, clock = Launchd((A, "disabled")), Clock()
    app = monitor(tmp_path, launchd, clock, app=True, pid=777)
    app.serve()
    app.tick()  # kept: disabled
    clock.now += 10
    run = app.begin("gate")
    app.tick()  # its baseline compared: disabled
    launchd.set((A, "enabled"))
    clock.now += 5
    run.end()  # seen in the run and kept: enabled; the app is closed before its grace ends
    app.tick()
    launchd.set((A, "disabled"))  # a detached child turns it off again
    clock.now += 300
    monitor(tmp_path, launchd, clock, pid=5555).begin("gate").end()
    assert ("enabled", "disabled", "outside") in [
        (e["before"], e["after"], e["phase"]) for e in record(tmp_path) if e["type"] == "change"]


def test_the_apps_exit_keeps_a_followed_sample(tmp_path):
    # Review a2-17: closing the app keeps the latest sample it watched (best effort).
    launchd, clock = Launchd((A, "disabled")), Clock()
    monitor(tmp_path, launchd, clock, pid=4242).begin("cli").end()  # a handoff until 1060, kept disabled
    app = monitor(tmp_path, launchd, clock, app=True, pid=777)
    app.serve()
    app.tick()
    launchd.set((A, "enabled"))
    clock.now = 1005.0
    app.tick()  # followed: enabled
    app.close()
    assert lo.expand(app.store().read_last()[1])  # kept
    assert app.store().read_last()[0] == 1005.0


def test_a_comparison_that_keeps_failing_to_save_is_tried_once_more(tmp_path, monkeypatch):
    # Review a2-17: a lasting save failure never piles comparisons up.
    launchd, clock = Launchd((A, "enabled")), Clock()
    app = monitor(tmp_path, launchd, clock, app=True, pid=777)

    def full(self, views, at, first=None):
        raise OSError("disk full")
    monkeypatch.setattr(lr.Store, "advance", full)
    app.serve()
    for _ in range(5):
        app.begin("gate").end()
        clock.now += 61
        app.tick()
        app.tick()
    assert len([task for task in app.tasks if task[0] == "outside"]) <= 1  # only the latest, still waiting


def test_a_chain_without_views_holds_no_keep(tmp_path):
    # Review a2-17: nothing to keep never keeps the thread waiting for a keep.
    launchd, clock = Launchd((A, "enabled")), Clock()
    mon = monitor(tmp_path, launchd, clock)
    mon.advanced, mon.keep_due, mon.chain = True, True, lo.Chain()
    mon._keep_last()
    assert not mon.keep_due and not mon._busy()


def test_a_change_saved_mid_run_is_kept_the_round_after(tmp_path):
    # Review a2-18: a window closed (no exit hook) or a long run never leaves a saved change unkept.
    launchd, clock = Launchd((A, "disabled")), Clock()
    app = monitor(tmp_path, launchd, clock, app=True, pid=777)
    app.serve()
    app.tick()  # kept: disabled
    clock.now += 10
    app.begin("preview")
    app.tick()  # its baseline compared
    launchd.set((A, "enabled"))
    for _ in range(3):
        clock.now += 5
        app.tick()  # seen, saved, then kept while the run goes on
    launchd.set((A, "disabled"))  # the app's window is closed; a detached child turns it off again
    clock.now += 300
    monitor(tmp_path, launchd, clock, pid=5555).begin("gate").end()
    assert ("enabled", "disabled", "outside") in [
        (e["before"], e["after"], e["phase"]) for e in record(tmp_path) if e["type"] == "change"]


def test_a_failed_comparison_waits_its_round_before_the_retry(tmp_path, monkeypatch):
    # Review a2-18: a woken thread never retries a failed comparison at once.
    launchd, clock = Launchd((A, "enabled")), Clock()
    app = monitor(tmp_path, launchd, clock, app=True, pid=777)
    calls = []

    def full(self, views, at, first=None):
        calls.append(at)
        raise OSError("disk full")
    monkeypatch.setattr(lr.Store, "advance", full)
    app.serve()
    app.tick()
    app._run_tasks()  # woken at once (a run's end, say): the retry still waits
    assert len(calls) == 1 and app.tasks
    clock.now += 6
    app._run_tasks()
    assert len(calls) == 2


def test_a_monitor_without_its_own_thread_registers_no_exit_keep(tmp_path, monkeypatch):
    # Review a2-18: tests (spawn=False) leave nothing to run at the interpreter's exit.
    registered = []
    monkeypatch.setattr(lw.atexit, "register", registered.append)
    monitor(tmp_path, Launchd((A, "enabled")), Clock(), app=True).serve()
    assert registered == []


def test_the_apps_exit_compares_a_baseline_still_due_before_it_keeps(tmp_path, monkeypatch):
    # Review a2-18: like a short command's end, the exit runs the comparison still due first.
    launchd, clock = Launchd((A, "disabled")), Clock()
    app = monitor(tmp_path, launchd, clock, app=True, pid=777)
    app.serve()
    app.tick()  # kept: disabled
    real, busy = lr.Store.advance, [True]

    def advance(self, views, at, first=None):
        if busy[0]:
            busy[0] = False
            return None
        return real(self, views, at, first=first)
    monkeypatch.setattr(lr.Store, "advance", advance)
    clock.now += 10
    run = app.begin("gate")
    app._run_tasks()  # its baseline's comparison: busy, still due
    launchd.set((A, "enabled"))
    clock.now += 5
    run.end()  # seen; not kept (the comparison is still due)
    app.close()
    launchd.set((A, "disabled"))
    clock.now += 300
    monitor(tmp_path, launchd, clock, pid=5555).begin("gate").end()
    assert ("enabled", "disabled", "outside") in [
        (e["before"], e["after"], e["phase"]) for e in record(tmp_path) if e["type"] == "change"]


def test_a_change_saved_while_following_is_kept_the_round_after(tmp_path):
    # Review a2-19: following a handoff never puts off the keep of a saved change.
    launchd, clock = Launchd((A, "disabled")), Clock()
    monitor(tmp_path, launchd, clock, pid=4242).begin("cli").end()  # a handoff until 1060, kept disabled
    app = monitor(tmp_path, launchd, clock, app=True, pid=777)
    app.serve()
    app.tick()
    launchd.set((A, "enabled"))
    for _ in range(2):
        clock.now += 5
        app.tick()  # seen and saved, then kept while following
    launchd.set((A, "disabled"))  # the window is closed before following ends; a detached child turns it off
    clock.now += 600
    monitor(tmp_path, launchd, clock, pid=5555).begin("gate").end()
    assert ("enabled", "disabled", "outside") in [
        (e["before"], e["after"], e["phase"]) for e in record(tmp_path) if e["type"] == "change"]


def test_a_change_saved_on_its_second_try_is_kept_too(tmp_path, monkeypatch):
    # Review a2-19: a change saved from the unsaved list asks for the keep like one saved at once.
    launchd, clock = Launchd((A, "disabled")), Clock()
    app = monitor(tmp_path, launchd, clock, app=True, pid=777)
    app.serve()
    app.tick()  # kept: disabled
    clock.now += 10
    app.begin("preview")
    app.tick()
    real, failed = lr.Store.add, []

    def add(self, events, own=None, **kwargs):
        if not failed and any(event["type"] == "change" for event in events):
            failed.append(True)
            raise OSError("disk full")
        return real(self, events, own=own, **kwargs)
    monkeypatch.setattr(lr.Store, "add", add)
    launchd.set((A, "enabled"))
    for _ in range(3):
        clock.now += 5
        app.tick()  # not saved, saved again, kept
    launchd.set((A, "disabled"))
    clock.now += 300
    monitor(tmp_path, launchd, clock, pid=5555).begin("gate").end()
    assert ("enabled", "disabled", "outside") in [
        (e["before"], e["after"], e["phase"]) for e in record(tmp_path) if e["type"] == "change"]


def test_a_short_commands_end_retries_a_failed_comparison_without_waiting(tmp_path, monkeypatch):
    # Review a2-19: the end is the last chance; the round's wait is for a woken thread only.
    launchd, clock = Launchd((A, "enabled")), Clock()
    first = monitor(tmp_path, launchd, clock)
    first.begin("gate").end()
    clock.now += 61
    first.tick()  # kept: enabled
    launchd.set((A, "disabled"))
    clock.now += 100
    mon = monitor(tmp_path, launchd, clock, pid=5555)
    real = lr.Store.advance

    def full(self, views, at, first=None):
        raise OSError("disk full")
    monkeypatch.setattr(lr.Store, "advance", full)
    run = mon.begin("gate")
    mon._run_tasks()  # the thread's first try fails
    monkeypatch.setattr(lr.Store, "advance", real)
    clock.now += 2
    run.end()
    assert ("enabled", "disabled", "outside") in [
        (e["before"], e["after"], e["phase"]) for e in record(tmp_path) if e["type"] == "change"]


def test_an_interrupt_while_a_watch_begins_still_releases_the_cache(monkeypatch):
    # Review a2-19: begin runs inside the try, so the release never depends on it.
    released = []
    wrapped = types.SimpleNamespace(isolation={"state": "isolated"}, release=lambda: released.append(True))

    def interrupted(*args, **kwargs):
        raise KeyboardInterrupt
    monkeypatch.setattr(lw, "begin", interrupted)
    with pytest.raises(KeyboardInterrupt), lw.watched(wrapped, "gate"):
        pass
    assert released == [True]


def test_a_begin_interrupted_while_it_waits_for_a_baseline_counts_nothing(tmp_path, monkeypatch):
    # Review a2-20 (P3): a run counted before its wait would stay counted after an interrupt there.
    launchd, clock = Launchd(), Clock()
    mon = monitor(tmp_path, launchd, clock)
    with mon._cv:
        mon.state = lw.STARTING  # another run is taking the baseline
    generation = mon.generation

    def interrupted(predicate, timeout=None):
        raise KeyboardInterrupt
    monkeypatch.setattr(mon._cv, "wait_for", interrupted)
    with pytest.raises(KeyboardInterrupt):
        mon.begin("cli")
    assert (mon.count, mon.kinds["cli"], mon.generation, mon.interval) == (0, 0, generation, set())
    monkeypatch.undo()
    with mon._cv:
        mon.state = lw.IDLE  # the other run's baseline done
    mon.begin("gate").end()
    assert mon.state == lw.GRACE_STATE and mon.count == 0


def unexpected_add(monkeypatch, store: lr.Store, broken: list[bool]):
    real = store.add

    def add(incoming, own=None):
        if broken[0] and incoming:
            raise RuntimeError("outside the save's contract")
        return real(incoming, own=own)
    monkeypatch.setattr(store, "add", add)


def test_an_unexpected_save_error_keeps_the_change_for_the_next_round(tmp_path, monkeypatch):
    # Review a2-20 (P3): an error the save does not expect never drops the round's events.
    launchd, clock, values = Launchd((A, "enabled")), Clock(), {A: False}
    mon = monitor(tmp_path, launchd, clock, values=values)
    seen: list = []
    mon.reporters.append(seen.append)
    run = mon.begin("gate")
    mon.tick()
    broken = [True]
    unexpected_add(monkeypatch, mon.store(), broken)
    launchd.set((A, "disabled"))
    values[A] = True
    clock.now += 5
    mon.tick()
    told = [m for m in seen if isinstance(m, lt.Notice)]
    assert told and mon.unsaved
    broken[0] = False
    clock.now += 5
    mon.tick()
    assert [e["after"] for e in record(tmp_path) if e["type"] == "change"] == ["disabled"]
    assert [m for m in seen if isinstance(m, lt.Notice)] == told  # saved now, not told again
    run.end()


def test_an_unexpected_error_saving_the_unsaved_again_keeps_them(tmp_path, monkeypatch):
    # Review a2-20 (P3): the retry of events a full disk kept back fails the same way.
    launchd, clock, values = Launchd((A, "enabled")), Clock(), {A: False}
    mon = monitor(tmp_path, launchd, clock, values=values)
    run = mon.begin("gate")
    mon.tick()
    full = [True]
    failing_add(monkeypatch, mon.store(), full)
    launchd.set((A, "disabled"))
    values[A] = True
    clock.now += 5
    mon.tick()
    assert mon.unsaved
    monkeypatch.undo()
    broken = [True]
    unexpected_add(monkeypatch, mon.store(), broken)
    clock.now += 5
    mon.tick()
    assert mon.unsaved  # still kept
    broken[0] = False
    clock.now += 5
    mon.tick()
    assert [e["after"] for e in record(tmp_path) if e["type"] == "change"] == ["disabled"] and not mon.unsaved
    run.end()


def test_a_failed_collect_only_save_is_due_again(tmp_path, monkeypatch):
    # Review b-1 (P3): a round that only collects stopped processes' handoffs tries again next round.
    mon = monitor(tmp_path, Launchd((A, "enabled")), Clock())

    def broken(incoming, own=None):
        raise RuntimeError("outside the save's contract")
    monkeypatch.setattr(mon.store(), "add", broken)
    mon.collect_due = True
    mon._flush()
    assert mon.collect_due


def test_a_change_saved_while_the_last_sample_is_kept_is_kept_next_round(tmp_path, monkeypatch):
    # Review a2-20 (P3): the keep took its views, then a sample saved a change before it moved the
    # kept sample; clearing ``keep_due`` would leave the change's after-state out of last.json.
    launchd, clock, values = Launchd((A, "enabled")), Clock(), {A: False}
    mon = monitor(tmp_path, launchd, clock, values=values)
    run = mon.begin("gate")
    mon.tick()
    run.end()  # kept at the end; in the grace now
    mon.keep_due = True  # a keep is due again (a change saved in the grace, say)
    assert mon._keeping()
    real, once = mon._flush, [True]

    def flush():
        if once[0]:
            once[0] = False
            launchd.set((A, "disabled"))
            values[A] = True
            clock.now += 1
            mon._step("grace")
        real()
    monkeypatch.setattr(mon, "_flush", flush)
    mon._keep_last()
    assert mon.keep_due  # the next round keeps the sample that saw the change
    monkeypatch.undo()
    mon._keep_last()
    kept = lo.expand(mon.store().read_last()[1])
    assert any(view.values.get(lo.label_id(A.encode())) == lo.DISABLED for view in kept.values())


def test_a_late_keep_never_clears_the_keep_a_new_chain_asked_for(tmp_path, monkeypatch):
    # Review b-1 (P3): a keep that took the old chain returns early once a new run took over; the new
    # chain's own keep_due (a change it saved) stays.
    launchd, clock = Launchd((A, "enabled")), Clock()
    mon = monitor(tmp_path, launchd, clock)
    run = mon.begin("gate")
    mon.tick()
    run.end()
    mon.keep_due = True
    real, once = mon._flush, [True]

    def flush():
        if once[0]:
            once[0] = False
            with mon._cv:
                mon.chain = lo.Chain()  # a new run's chain, which saved a change
                mon.keep_due = True
        real()
    monkeypatch.setattr(mon, "_flush", flush)
    mon._keep_last()
    assert mon.keep_due


def test_a_collect_still_due_keeps_the_thread(tmp_path, monkeypatch):
    # Review b-1 (P3): a failed collect-only save is retried by the thread, which does not stop first.
    mon = monitor(tmp_path, Launchd((A, "enabled")), Clock())
    real = mon.store().add
    calls = []

    def flaky(incoming, own=None):
        calls.append(incoming)
        if len(calls) == 1:
            raise RuntimeError("outside the save's contract")
        return real(incoming, own=own)
    monkeypatch.setattr(mon.store(), "add", flaky)
    mon.collect_due = True
    mon._flush()
    with mon._cv:
        assert mon.collect_due and mon._busy()
    mon._flush()
    with mon._cv:
        assert len(calls) == 2 and not mon.collect_due and not mon._busy()


@pytest.mark.parametrize("failure", [OSError("disk"), lr.NewerRecord("newer")])
def test_a_late_keep_that_fails_never_clears_the_keep_a_new_chain_asked_for(tmp_path, monkeypatch, failure):
    # Review b-2 (P3): the keep passed the chain check, then a new run took over and asked for its
    # own keep before this keep's save failed; that failure drops only the old chain's keep.
    launchd, clock = Launchd((A, "enabled")), Clock()
    mon = monitor(tmp_path, launchd, clock)
    run = mon.begin("gate")
    mon.tick()
    run.end()
    mon.keep_due = True

    def advance(views, at, first=None):
        with mon._cv:
            mon.chain = lo.Chain()  # a new run's chain, which saved a change
            mon.keep_due = True
        raise failure
    monkeypatch.setattr(mon.store(), "advance", advance)
    mon._keep_last()
    assert mon.keep_due


def test_a_failed_keep_of_the_same_chain_is_dropped(tmp_path, monkeypatch):
    launchd, clock = Launchd((A, "enabled")), Clock()
    mon = monitor(tmp_path, launchd, clock)
    run = mon.begin("gate")
    mon.tick()
    run.end()
    mon.keep_due = True

    def advance(views, at, first=None):
        raise OSError("disk")
    monkeypatch.setattr(mon.store(), "advance", advance)
    mon._keep_last()
    assert not mon.keep_due  # the next baseline compares the kept sample


def test_a_collect_that_keeps_failing_lets_the_thread_end(tmp_path, monkeypatch):
    # Review b-2 (P3): the record's folder went bad for good; collecting is left to the next run
    # after a few rounds instead of a thread that never ends.
    mon = monitor(tmp_path, Launchd((A, "enabled")), Clock())

    def broken(incoming, own=None):
        raise OSError("gone")
    monkeypatch.setattr(mon.store(), "add", broken)
    mon.collect_due = True
    for _ in range(lw.COLLECT_TRIES - 1):
        mon._flush()
        with mon._cv:
            assert mon.collect_due and mon._busy()
    mon._flush()
    with mon._cv:
        assert mon.collect_due and not mon._busy()  # still due: the next run's begin tries again


def test_a_collect_that_keeps_finding_the_record_busy_lets_the_thread_end(tmp_path, monkeypatch):
    # Review b-3 (P3): a lock wait over every round counts as a failed collect too.
    mon = monitor(tmp_path, Launchd((A, "enabled")), Clock())

    def busy(incoming, own=None):
        return None
    monkeypatch.setattr(mon.store(), "add", busy)
    mon.collect_due = True
    for _ in range(lw.COLLECT_TRIES):
        mon._flush()
    with mon._cv:
        assert mon.collect_due and not mon._busy()


def test_the_screen_shows_the_revert_command_of_a_change_a_run_saw(tmp_path):
    # The plain path (a run sees a confirmed change, its end keeps the sample): the screen shows the
    # command, after the line to check the value now.
    launchd, clock, values = Launchd((A, "enabled")), Clock(), {A: False}
    mon = monitor(tmp_path, launchd, clock, values=values)
    run = mon.begin("mcp")
    launchd.set((A, "disabled"))
    values[A] = True
    clock.now += 5
    mon.tick()
    run.end()
    for _ in range(14):  # through the grace
        clock.now += 5
        mon.tick()
    shown, _ = launchd_screen._shown(mon.store().unseen()[1])
    [notice] = [notice for notice in shown if notice["command"]]
    assert notice["command"].startswith("launchctl enable gui/") and notice["command"].endswith("/com.example.alpha")
    assert "devroster launchd-check " in notice["lines"][-1]  # checked first (reviews b-10 to b-15)
