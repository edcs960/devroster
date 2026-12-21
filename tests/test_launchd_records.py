"""The files behind the launchd override watch (T-197 (A), adapters.launchd_records)."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import threading
from pathlib import Path

import pytest

from agent_dev.adapters import launchd_records as lr
from agent_dev.core.io import locked
from agent_dev.domain import launchd_events
from agent_dev.domain import launchd_overrides as lo

ID = lo.label_id(b"com.example.alpha")
POSIX = pytest.mark.skipif(os.name == "nt", reason="POSIX permission bits")


class Clock:
    def __init__(self, now: float = 1000.0):
        self.now = now

    def __call__(self) -> float:
        return self.now


def tokens():
    count = iter(range(10_000))
    return lambda: f"{next(count):016x}"


def store(tmp_path: Path, clock: Clock | None = None, alive=lambda pid, start: True, token=None) -> lr.Store:
    return lr.Store(tmp_path / "launchd-watch", alive=alive, clock=clock or Clock(), token=token or tokens())


def change(start: float = 0.0, end: float = 10.0, **extra) -> dict:
    return {"type": "change", "label_id": ID, "label": "com.example.alpha", "before": "enabled", "after": "disabled",
            "ambiguous": False, "verified": True, "plist_read": True, "from": start, "to": end, "gap": False,
            "domains": ["gui", "user"], "phase": "running", "kinds": ["gate"], "grade": "notice", **extra}


def test_two_stores_record_one_change_once(tmp_path):
    one, two = store(tmp_path), store(tmp_path)
    assert [e["seq"] for e in one.add([change()]) or []] == [1]
    assert two.add([change(5.0, 12.0)]) == []
    record = one.record()
    assert record is not None and len(record["events"]) == 1 and record["events"][0]["observers"] == 2
    epoch, unseen = two.unseen()
    assert epoch == record["epoch"] and [e["seq"] for e in unseen] == [1]


def test_a_busy_lock_returns_none(tmp_path):
    keeper = store(tmp_path)
    keeper.add([])
    held, release = threading.Event(), threading.Event()

    def hold():
        with locked(keeper.events_path, timeout=1, plain=True):
            held.set()
            release.wait(5)

    thread = threading.Thread(target=hold)
    thread.start()
    held.wait(5)
    try:
        assert store(tmp_path).add([change()]) is None
    finally:
        release.set()
        thread.join()


@pytest.mark.parametrize("content", [b"{not json", b'{"version": 0}', b"\xff\xfe", b"[]"])
def test_a_damaged_record_is_set_aside_and_new_numbers_are_not_hidden_by_the_old_mark(tmp_path, content):
    keeper = store(tmp_path)
    keeper.add([change()])
    record = keeper.record()
    assert record is not None and keeper.mark_seen(record["epoch"], 1)
    keeper.events_path.write_bytes(content)
    numbered = keeper.add([change(100.0, 110.0)])
    fresh = keeper.record()
    assert fresh is not None and fresh["epoch"] != record["epoch"]
    assert [e["status"] for e in fresh["events"] if e["type"] == "status"] == ["record_reset"]
    assert [e["seq"] for e in numbered or []] == [2]
    assert [e["type"] for e in keeper.unseen()[1]] == ["change"]
    assert len(list(keeper.folder.glob("events.corrupt-*.json"))) == 1


def test_only_three_damaged_records_are_kept(tmp_path):
    clock = Clock()
    keeper = store(tmp_path, clock)
    for i in range(5):
        clock.now += 1
        keeper.events_path.parent.mkdir(parents=True, exist_ok=True)
        keeper.events_path.write_bytes(b"bad")
        keeper.add([])
    assert len(list(keeper.folder.glob("events.corrupt-*.json"))) == 3


def test_events_that_do_not_fit_are_dropped_with_a_record_partial_note(tmp_path):
    keeper = store(tmp_path)
    keeper.add([change()])
    data = json.loads(keeper.events_path.read_text(encoding="utf-8"))
    data["events"].append({"type": "change", "seq": 99})
    keeper.events_path.write_text(json.dumps(data), encoding="utf-8")
    keeper.add([])
    record = keeper.record()
    assert record is not None
    assert [(e["status"], e["counts"]) for e in record["events"] if e["type"] == "status"] == [
        ("record_partial", {"dropped": 1})]


def test_mark_seen_only_grows_is_cut_to_the_last_number_and_checks_the_epoch(tmp_path):
    keeper = store(tmp_path)
    keeper.add([change(), change(100.0, 110.0, before="disabled", after="enabled")])
    epoch = keeper.unseen()[0]
    assert not keeper.mark_seen("f" * 16, 2)
    assert keeper.mark_seen(epoch, 99) and keeper.unseen()[1] == []
    assert keeper.mark_seen(epoch, 1)
    assert json.loads(keeper.seen_path.read_text(encoding="utf-8")) == {"epoch": epoch, "through": 2}


def test_concurrent_mark_seen_keeps_the_larger_mark(tmp_path):
    keeper = store(tmp_path)
    keeper.add([change(float(i * 100), float(i * 100 + 1), before="none" if i % 2 else "enabled")
                for i in range(6)])
    epoch = keeper.unseen()[0]
    marks = [1, 6, 3, 5, 2, 4] * 3
    threads = [threading.Thread(target=lr.Store(keeper.folder).mark_seen, args=(epoch, mark)) for mark in marks]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert json.loads(keeper.seen_path.read_text(encoding="utf-8"))["through"] == 6


def head(pid: int = 4242, **extra) -> dict:
    return {"version": 1, "pid": pid, "start": "darwin:1.2", "generation": 1, "until": 1060.0, "at": 995.0,
            "kinds": ["cli"], "pending": [], **extra}


def sample(names: bool = False) -> dict:
    chain = lo.Chain()
    chain.observe(1.0, {"gui": lo.parse(b"\n\tdisabled services = {\n\t\t\"com.example.alpha\" => enabled\n\t}\n"),
                          "user": lo.parse(b"\n\tdisabled services = {\n\t}\n")}, lambda: None, "running", [])
    return lo.compact(chain.views(), names=names)


def test_marker_body_first_head_with_hash_and_no_names_in_the_body(tmp_path):
    keeper = store(tmp_path)
    keeper.write_marker("4242-0a0b0c0d", head(pending=[change()]), sample())
    [(name, read)] = keeper.markers()
    assert name == "4242-0a0b0c0d" and read["body_sha256"] == lr.canonical(sample()) and not read["too_large"]
    assert keeper.body(name, read) == sample()
    assert "com.example" not in (keeper.handoff / f"{name}.values.json").read_text(encoding="utf-8")
    (keeper.handoff / f"{name}.values.json").write_text(json.dumps({"gui": "gui"}), encoding="utf-8")
    assert keeper.body(name, read) is None


def test_an_oversized_body_is_marked_too_large(tmp_path, monkeypatch):
    monkeypatch.setattr(lr, "MAX_COMPACT", 10)
    keeper = store(tmp_path)
    keeper.write_marker("4242-0a0b0c0d", head(), sample())
    [(name, read)] = keeper.markers()
    assert read["too_large"] and keeper.body(name, read) is None
    assert not (keeper.handoff / f"{name}.values.json").exists()


def test_bad_marker_names_and_heads_are_refused_or_removed(tmp_path):
    keeper = store(tmp_path)
    with pytest.raises(ValueError):
        keeper.write_marker("../x", head(), None)
    keeper.handoff.mkdir(parents=True)
    (keeper.handoff / "4242-deadbeef.json").write_text('{"version": 1}', encoding="utf-8")
    assert keeper.markers() == [] and not (keeper.handoff / "4242-deadbeef.json").exists()


def test_pending_of_a_dead_process_is_collected_reading_heads_only(tmp_path):
    dead = {4242}
    keeper = store(tmp_path, alive=lambda pid, start: pid not in dead)
    keeper.write_marker("4242-0a0b0c0d", head(pending=[change()]), sample())
    keeper.write_marker("4343-0a0b0c0d", head(4343, pending=[change(50.0, 60.0, before="none")]), sample())
    body = keeper.handoff / "4242-0a0b0c0d.values.json"
    body.write_bytes(b"\xff not json")  # collecting must not need the body
    numbered = keeper.add([])
    assert [e["before"] for e in numbered or []] == ["enabled"]
    # Before its grace ends the gone process's handoff stays for the app, without pending events.
    heads = dict(keeper.markers())
    assert sorted(heads) == ["4242-0a0b0c0d", "4343-0a0b0c0d"] and heads["4242-0a0b0c0d"]["pending"] == []
    assert keeper.add([]) == []  # nothing collected twice
    keeper.clock.now = 1061.0
    keeper.add([])
    assert [name for name, _ in keeper.markers()] == ["4343-0a0b0c0d"] and not body.exists()


def test_a_newer_record_or_handoff_is_left_alone(tmp_path):
    keeper = store(tmp_path)
    keeper.folder.mkdir(parents=True)
    keeper.events_path.write_text('{"version": 2, "future": true}', encoding="utf-8")
    with pytest.raises(lr.NewerRecord):  # nothing saved: the caller keeps its events
        keeper.add([change()])
    assert json.loads(keeper.events_path.read_text(encoding="utf-8")) == {"version": 2, "future": True}
    keeper.handoff.mkdir()
    newer = keeper.handoff / "4242-0a0b0c0d.json"
    newer.write_text('{"version": 2}', encoding="utf-8")
    assert keeper.markers() == [] and newer.exists()


def test_an_unreadable_head_does_not_stop_the_others(tmp_path):
    keeper = store(tmp_path, alive=lambda pid, start: False)
    keeper.write_marker("4242-0a0b0c0d", head(pending=[change()]), None)
    (keeper.handoff / "4343-0a0b0c0d.json").mkdir()
    assert len(keeper.add([]) or []) == 1


def test_a_huge_pid_counts_as_gone_and_never_breaks_add(tmp_path):
    assert not lr._alive(2**40, None)
    keeper = store(tmp_path)
    keeper.handoff.mkdir(parents=True)
    (keeper.handoff / "4242-0a0b0c0d.json").write_text(json.dumps(head(2**40)), encoding="utf-8")
    assert keeper.add([]) == [] and keeper.markers() == []


def test_an_hour_past_its_grace_a_live_marker_is_collected_too(tmp_path):
    clock = Clock(1060.0 + lr.STALE_MARKER + 1)
    keeper = store(tmp_path, clock)
    keeper.write_marker("4242-0a0b0c0d", head(pending=[change()]), None)
    assert len(keeper.add([]) or []) == 1 and keeper.markers() == []


def test_pending_that_does_not_fit_is_ignored(tmp_path):
    keeper = store(tmp_path, alive=lambda pid, start: False)
    keeper.write_marker("4242-0a0b0c0d", head(pending=[{"type": "change"}, change()]), None)
    assert len(keeper.add([]) or []) == 1


def test_process_liveness_uses_the_registry_not_a_signal():
    done = subprocess.run([sys.executable, "-c", "import os; print(os.getpid())"], capture_output=True,
                          encoding="utf-8", check=True)
    assert lr._alive(os.getpid(), None)
    assert not lr._alive(int(done.stdout), None)
    assert not lr._alive(os.getpid(), "someone-else")


def test_last_sample_is_replaced_only_by_a_newer_one(tmp_path):
    keeper = store(tmp_path)
    assert lo.expand(sample(names=True))["gui"].names == {ID: "com.example.alpha"}
    assert keeper.swap_last(sample(), 10.0) == (True, None)
    assert keeper.swap_last(sample(), 5.0) == (False, None)
    replaced, old = keeper.swap_last(sample(), 20.0)
    assert replaced and old == sample()
    assert keeper.read_last() == (20.0, sample())
    keeper.last_path.write_text('{"at": 1, "views": {"gui": 3}}', encoding="utf-8")
    assert keeper.read_last() is None


def test_old_temporary_files_are_swept(tmp_path):
    clock = Clock()
    keeper = store(tmp_path, clock)
    keeper.add([])
    old, new = keeper.folder / ".setup-old.tmp", keeper.folder / ".setup-new.tmp"
    old.write_text("x", encoding="utf-8")
    new.write_text("x", encoding="utf-8")
    os.utime(old, (0, 0))
    clock.now = new.stat().st_mtime + 10
    keeper.add([])
    assert not old.exists() and new.exists()


@POSIX
def test_links_and_fifos_are_not_read(tmp_path):
    keeper = store(tmp_path)
    keeper.add([change()])
    target = tmp_path / "elsewhere.json"
    target.write_text(keeper.events_path.read_text(encoding="utf-8"), encoding="utf-8")
    keeper.events_path.unlink()
    keeper.events_path.symlink_to(target)
    assert keeper.record() is None
    keeper.seen_path.unlink(missing_ok=True)
    os.mkfifo(keeper.seen_path)
    assert keeper._through("x" * 16, 10) == 0


@POSIX
def test_private_modes(tmp_path):
    keeper = store(tmp_path)
    keeper.add([change()])
    keeper.write_marker("4242-0a0b0c0d", head(), sample())
    assert keeper.folder.stat().st_mode & 0o777 == 0o700
    assert keeper.handoff.stat().st_mode & 0o777 == 0o700
    for path in (keeper.events_path, keeper.handoff / "4242-0a0b0c0d.json", keeper.handoff / "4242-0a0b0c0d.values.json"):
        assert path.stat().st_mode & 0o777 == 0o600


def test_stored_files_at_their_size_limits_read_back(tmp_path, monkeypatch):
    keeper = store(tmp_path)
    big = sample()
    filler = {lo.label_id(b"f%d" % i): "disabled" for i in range(2000)}
    big["gui"]["values"].update(filler)
    limit = le_size(big)
    monkeypatch.setattr(lr, "MAX_COMPACT", limit)
    assert keeper.swap_last(big, 10.0)[0] and keeper.read_last() == (10.0, big)
    keeper.write_marker("4242-0a0b0c0d", head(), big)
    [(name, read)] = keeper.markers()
    assert not read["too_large"] and keeper.body(name, read) == big
    assert (keeper.handoff / f"{name}.values.json").stat().st_size <= limit


def le_size(value) -> int:
    return launchd_events.size(value)


def test_a_far_future_or_infinite_last_sample_does_not_block_replacing(tmp_path):
    keeper = store(tmp_path)
    keeper.folder.mkdir(parents=True)
    for at in ("4102444800.0", "Infinity"):
        keeper.last_path.write_text(f'{{"version": 1, "at": {at}, "views": {json.dumps(sample())}}}', encoding="utf-8")
        assert keeper.read_last() is None
        assert keeper.swap_last(sample(), 900.0) == (True, None)


@POSIX
def test_links_in_the_handoff_folder_are_removed_not_followed(tmp_path):
    keeper = store(tmp_path)
    keeper.handoff.mkdir(parents=True)
    target = tmp_path / "outside.json"
    target.write_text(json.dumps(head()), encoding="utf-8")
    (keeper.handoff / "4242-0a0b0c0d.json").symlink_to(target)
    assert keeper.markers() == [] and target.exists()



def test_the_body_is_written_before_the_head(tmp_path, monkeypatch):
    written: list[str] = []
    real = lr.atomic_json
    monkeypatch.setattr(lr, "atomic_json", lambda path, value, **kw: written.append(path.name) or real(path, value, **kw))
    store(tmp_path).write_marker("4242-0a0b0c0d", head(), sample())
    assert written == ["4242-0a0b0c0d.values.json", "4242-0a0b0c0d.json"]


def test_pending_already_in_the_record_is_not_added_again_after_a_crash(tmp_path, monkeypatch):
    keeper = store(tmp_path, alive=lambda pid, start: False)
    keeper.write_marker("4242-0a0b0c0d", head(pending=[change()]), sample())
    monkeypatch.setattr(lr.Store, "_settle", lambda self, *args: None)  # stopped after saving the record
    assert [e["seq"] for e in keeper.add([]) or []] == [1]
    assert keeper.add([]) == []
    record = keeper.record()
    assert record is not None and record["events"][0]["observers"] == 1 and len(record["collected"]) == 1


def test_a_linked_handoff_folder_is_not_listed(tmp_path):
    keeper = store(tmp_path)
    elsewhere = tmp_path / "elsewhere"
    store(elsewhere).write_marker("4242-0a0b0c0d", head(), None)
    keeper.folder.mkdir(parents=True)
    keeper.handoff.symlink_to(elsewhere / "launchd-watch" / "handoff", target_is_directory=True)
    assert keeper.markers() == []
    assert (elsewhere / "launchd-watch" / "handoff" / "4242-0a0b0c0d.json").exists()


def test_a_newer_or_equal_or_broken_last_sample_is_not_replaced_by_this_one(tmp_path):
    keeper = store(tmp_path)
    keeper.folder.mkdir(parents=True)
    keeper.last_path.write_text(json.dumps({"version": 2, "at": 1.0, "views": {}}), encoding="utf-8")
    assert keeper.swap_last(sample(), 10.0) == (False, None) and json.loads(keeper.last_path.read_text(encoding="utf-8"))["version"] == 2
    keeper.last_path.unlink()
    assert keeper.swap_last(sample(), 10.0)[0] and keeper.swap_last(sample(), 10.0) == (False, None)
    assert keeper.swap_last({"gui": 3}, 20.0)[0] is False and keeper.swap_last(sample(), float("inf"))[0] is False


def test_the_compact_files_end_with_a_plain_newline(tmp_path):
    keeper = store(tmp_path)
    keeper.add([change()])
    data = keeper.events_path.read_bytes()
    assert data.endswith(b"}\n") and b"\r" not in data and launchd_events.size(keeper.record()) == len(data)


def test_unseen_notices_leave_after_thirty_days_without_any_file_changing(tmp_path):
    clock = Clock()
    keeper = store(tmp_path, clock=clock)
    keeper.add([change()])
    assert len(keeper.unseen()[1]) == 1
    clock.now += 31 * 86400
    assert keeper.unseen()[1] == []


def test_a_record_trimmed_note_made_by_add_is_reported(tmp_path, monkeypatch):
    monkeypatch.setattr(launchd_events, "HARD_COUNT", 2)
    keeper = store(tmp_path)
    keeper.add([change(0.0, 1.0)])
    keeper.add([change(0.0, 1.0, before="none")])
    numbered = keeper.add([change(0.0, 1.0, after="none")]) or []
    assert "record_trimmed" in [e.get("status") for e in numbered]



def test_add_never_cleans_through_a_linked_handoff_folder(tmp_path):
    keeper = store(tmp_path, clock=Clock(10_000.0))
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    old = elsewhere / ".setup-x.tmp"
    old.write_text("x", encoding="utf-8")
    os.utime(old, (0, 0))
    (elsewhere / "4242-0a0b0c0d.values.json").write_text("{}", encoding="utf-8")
    keeper.folder.mkdir(parents=True)
    keeper.handoff.symlink_to(elsewhere, target_is_directory=True)
    keeper.add([])
    keeper.remove_marker("4242-0a0b0c0d")
    assert old.exists() and (elsewhere / "4242-0a0b0c0d.values.json").exists()
    assert keeper.body("4242-0a0b0c0d", {"body_sha256": "x", "too_large": False}) is None


def test_mark_seen_waits_for_a_running_add(tmp_path):
    keeper = store(tmp_path)
    keeper.add([change()])
    epoch = keeper.unseen()[0]
    with locked(keeper.events_path, plain=True), pytest.raises(TimeoutError):
        keeper.mark_seen(epoch, 1)


def test_a_head_rewritten_good_is_not_removed_as_damaged(tmp_path, monkeypatch):
    keeper = store(tmp_path)
    keeper.write_marker("4242-0a0b0c0d", head(), None)
    keeper._remove_if_invalid("4242-0a0b0c0d")
    assert [name for name, _ in keeper.markers()] == ["4242-0a0b0c0d"]


def test_many_handoffs_taken_at_once_are_never_added_twice_after_a_crash(tmp_path, monkeypatch):
    keeper = store(tmp_path, alive=lambda pid, start: False)
    for i in range(lr.COLLECT_MOST + 5):
        keeper.write_marker(f"{1000 + i}-0a0b0c0d", head(1000 + i, pending=[change(float(i), float(i) + 0.5)]), None)
    monkeypatch.setattr(lr.Store, "_settle", lambda self, *args: None)  # every settle lost
    first = keeper.add([]) or []
    second = keeper.add([]) or []
    third = keeper.add([]) or []
    assert len(first) == lr.COLLECT_MOST and len(second) == 5 and third == []
    record = keeper.record()
    assert record is not None and all(e["observers"] == 1 for e in record["events"])


def test_a_head_with_a_lone_surrogate_does_not_stop_the_others(tmp_path):
    keeper = store(tmp_path, alive=lambda pid, start: False)
    keeper.write_marker("4242-0a0b0c0d", head(pending=[change()]), None)
    keeper.handoff.joinpath("4343-0a0b0c0d.json").write_text(
        json.dumps(head(4343, pending=[{"type": "x\ud800"}])), encoding="utf-8")
    assert [e["seq"] for e in keeper.add([]) or []] == [1]


def test_a_newer_last_sample_too_large_to_read_is_kept(tmp_path, monkeypatch):
    monkeypatch.setattr(lr, "MAX_COMPACT", 10)
    monkeypatch.setattr(lr, "HEAD_LIMIT", 10)
    keeper = store(tmp_path)
    keeper.folder.mkdir(parents=True)
    keeper.last_path.write_text(json.dumps({"version": 2, "at": 1.0, "views": {}, "pad": "x" * 100}), encoding="utf-8")
    assert keeper.swap_last(sample(), 10.0) == (False, None) and "pad" in keeper.last_path.read_text(encoding="utf-8")


def test_handoffs_kept_unsettled_over_many_adds_are_never_added_twice(tmp_path, monkeypatch):
    # Review 4: each round brings handoffs whose names sort before the earlier ones while every
    # settle is lost; the first round's marks must not be pushed out, so nothing is added twice.
    keeper = store(tmp_path, alive=lambda pid, start: False)
    settle = lr.Store._settle
    monkeypatch.setattr(lr.Store, "_settle", lambda self, *args: None)
    rounds = []
    for first in (3000, 2000, 1000):
        for i in range(lr.COLLECT_MOST):
            keeper.write_marker(f"{first + i}-0a0b0c0d",
                                head(first + i, pending=[change(float(first + i), float(first + i) + 0.5)]), None)
        rounds.append(len(keeper.add([]) or []))
    assert rounds == [lr.COLLECT_MOST, lr.events_rules.COLLECTED_MOST - 1 - lr.COLLECT_MOST, 0]  # one mark left for an owner
    monkeypatch.setattr(lr.Store, "_settle", settle)
    keeper.add([])  # settles the 200 taken ones and takes nothing new while their marks fill the room
    keeper.add([])
    keeper.add([])
    record = keeper.record()
    assert record is not None and len(record["events"]) == 3 * lr.COLLECT_MOST
    assert all(e["observers"] == 1 for e in record["events"])


def test_a_head_whose_start_cannot_be_written_back_is_refused(tmp_path):
    keeper = store(tmp_path, alive=lambda pid, start: False)
    keeper.write_marker("4242-0a0b0c0d", head(pending=[change()]), None)
    good = json.loads(keeper.handoff.joinpath("4242-0a0b0c0d.json").read_text(encoding="utf-8"))
    keeper.handoff.joinpath("4343-0a0b0c0d.json").write_text(
        json.dumps({**good, "pid": 4343, "start": "darwin:\ud800"}), encoding="utf-8")
    assert [name for name, _ in keeper.markers()] == ["4242-0a0b0c0d"]
    assert [e["seq"] for e in keeper.add([]) or []] == [1]


def test_an_oversized_record_or_head_is_kept_as_possibly_newer(tmp_path, monkeypatch):
    keeper = store(tmp_path)
    keeper.add([change()])
    monkeypatch.setattr(lr, "RECORD_LIMIT", 10)
    monkeypatch.setattr(lr, "HEAD_LIMIT", 10)
    before = keeper.events_path.read_bytes()
    keeper.handoff.mkdir(parents=True, exist_ok=True)
    big = keeper.handoff / "4242-0a0b0c0d.json"
    big.write_text(json.dumps(head(pad="x" * 100)), encoding="utf-8")
    with pytest.raises(lr.NewerRecord):
        keeper.add([change(100.0, 110.0)])
    assert keeper.events_path.read_bytes() == before and not list(keeper.folder.glob("events.corrupt-*.json"))
    assert keeper.markers() == [] and big.exists()


def test_a_seen_mark_past_the_last_number_hides_nothing(tmp_path):
    keeper = store(tmp_path)
    keeper.add([change()])
    epoch = keeper.unseen()[0]
    keeper.seen_path.write_text(json.dumps({"epoch": epoch, "through": 900}), encoding="utf-8")
    assert len(keeper.unseen()[1]) == 1
    keeper.add([change(100.0, 110.0, before="disabled", after="enabled")])
    assert len(keeper.unseen()[1]) == 2
    assert keeper.mark_seen(epoch, 1)
    assert json.loads(keeper.seen_path.read_text(encoding="utf-8"))["through"] == 1


def test_a_head_with_unknown_kinds_is_refused(tmp_path):
    keeper = store(tmp_path, alive=lambda pid, start: False)
    keeper.write_marker("4242-0a0b0c0d", head(pending=[change()]), None)
    good = json.loads(keeper.handoff.joinpath("4242-0a0b0c0d.json").read_text(encoding="utf-8"))
    keeper.handoff.joinpath("4343-0a0b0c0d.json").write_text(
        json.dumps({**good, "pid": 4343, "kinds": ["x\ud800"]}), encoding="utf-8")
    assert [name for name, _ in keeper.markers()] == ["4242-0a0b0c0d"]
    assert [e["seq"] for e in keeper.add([]) or []] == [1]


def test_a_head_unreadable_for_one_add_keeps_its_collected_mark(tmp_path, monkeypatch):
    # Review 5: the settle is lost, then the head cannot be read once; its mark must stay so the
    # pending events are not added again when it reads again.
    keeper = store(tmp_path, alive=lambda pid, start: False)
    keeper.write_marker("4242-0a0b0c0d", head(pending=[change()]), None)
    settle, read = lr.Store._settle, lr._read
    monkeypatch.setattr(lr.Store, "_settle", lambda self, *args: None)
    assert len(keeper.add([]) or []) == 1

    def refuse(path, limit):
        if path.name == "4242-0a0b0c0d.json":
            raise PermissionError(path)
        return read(path, limit)

    monkeypatch.setattr(lr, "_read", refuse)
    keeper.add([])
    monkeypatch.setattr(lr, "_read", read)
    monkeypatch.setattr(lr.Store, "_settle", settle)
    keeper.add([])
    record = keeper.record()
    assert record is not None and [e["observers"] for e in record["events"]] == [1]


@POSIX
def test_a_folder_that_cannot_be_listed_once_keeps_the_collected_marks(tmp_path, monkeypatch):
    # Review 6: a listing error (which glob may swallow and show as an empty folder) must not
    # drop the marks of handoffs already taken.
    keeper = store(tmp_path, alive=lambda pid, start: False)
    keeper.write_marker("4242-0a0b0c0d", head(pending=[change()]), None)
    settle = lr.Store._settle
    monkeypatch.setattr(lr.Store, "_settle", lambda self, *args: None)
    assert len(keeper.add([]) or []) == 1
    mode = keeper.handoff.stat().st_mode
    keeper.handoff.chmod(0o300)  # no read: not listable
    try:
        keeper.add([])
    finally:
        keeper.handoff.chmod(mode)
    monkeypatch.setattr(lr.Store, "_settle", settle)
    keeper.add([])
    record = keeper.record()
    assert record is not None and [e["observers"] for e in record["events"]] == [1]


def test_a_head_whose_hash_is_not_hex_is_refused(tmp_path):
    keeper = store(tmp_path, alive=lambda pid, start: False)
    keeper.write_marker("4242-0a0b0c0d", head(pending=[change()]), None)
    good = json.loads(keeper.handoff.joinpath("4242-0a0b0c0d.json").read_text(encoding="utf-8"))
    keeper.handoff.joinpath("4343-0a0b0c0d.json").write_text(
        json.dumps({**good, "pid": 4343, "body_sha256": "\ud800"}), encoding="utf-8")
    assert [name for name, _ in keeper.markers()] == ["4242-0a0b0c0d"]


def test_settling_writes_back_only_the_checked_head_fields(tmp_path):
    keeper = store(tmp_path, alive=lambda pid, start: False)
    keeper.write_marker("4242-0a0b0c0d", head(pending=[change()]), None)
    path = keeper.handoff.joinpath("4242-0a0b0c0d.json")
    path.write_text(json.dumps({**json.loads(path.read_text(encoding="utf-8")), "unused": "\ud800"}), encoding="utf-8")
    assert [e["seq"] for e in keeper.add([]) or []] == [1]
    kept = json.loads(path.read_text(encoding="utf-8"))
    assert "unused" not in kept and kept["pending"] == []


def test_a_record_numbered_up_to_the_integer_cap_starts_a_new_epoch_and_reads_back(tmp_path):
    keeper = store(tmp_path)
    keeper.add([change()])
    data = json.loads(keeper.events_path.read_text(encoding="utf-8"))
    keeper.events_path.write_text(json.dumps({**data, "next_seq": 2**53}), encoding="utf-8")
    keeper.add([change(100.0, 110.0)])
    record = keeper.record()
    assert record is not None and record["epoch"] != data["epoch"] and record["next_seq"] < 100


def test_a_handoff_saved_by_its_owner_is_never_collected_again(tmp_path):
    # Review 8: the owner saves its pending events and stops before clearing its handoff; later
    # observations push its id out of the event, and a collector must still not add it again.
    gone = {"dead": False}
    keeper = store(tmp_path, alive=lambda pid, start: not gone["dead"])
    mine = change(obs="ab" * 16)
    keeper.write_marker("4242-0a0b0c0d", head(pending=[mine]), None)
    assert [e["seq"] for e in keeper.add([mine], own="4242-0a0b0c0d") or []] == [1]
    for i in range(10):
        keeper.add([change(obs=f"{i:032x}")])
    epoch = keeper.unseen()[0]
    assert keeper.mark_seen(epoch, 1)
    gone["dead"] = True
    assert keeper.add([]) == []
    record = keeper.record()
    assert record is not None and [e["seq"] for e in record["events"]] == [1] and record["events"][0]["observers"] == 11


def test_a_capped_handoff_keeps_the_original_a_recheck_confirms(tmp_path, monkeypatch):
    monkeypatch.setattr(lr, "PENDING_MOST", 2)
    keeper = store(tmp_path)
    original = change(0.0, 10.0, verified=False, obs="ab" * 16)
    recheck = change(0.0, 10.0, verified=True, recheck=True, obs="ab" * 16)
    other = change(20.0, 30.0, verified=True, obs="cd" * 16, label_id=lo.label_id(b"com.example.beta"),
                   label="com.example.beta")
    keeper.write_marker("4242-0a0b0c0d", head(pending=[original, recheck, other]), None)
    [(_, kept)] = keeper.markers()
    assert sorted((e["obs"], e["verified"], e.get("recheck", False)) for e in kept["pending"]) == [
        ("ab" * 16, True, False), ("cd" * 16, True, False)]


def test_deeply_nested_json_counts_as_damaged(tmp_path):
    keeper = store(tmp_path, alive=lambda pid, start: False)
    keeper.write_marker("4242-0a0b0c0d", head(pending=[change()]), None)
    keeper.handoff.joinpath("4343-0a0b0c0d.json").write_text("[" * 200_000 + "]" * 200_000, encoding="utf-8")
    keeper.folder.joinpath("events.json").write_text("[" * 200_000 + "]" * 200_000, encoding="utf-8")
    assert [e["seq"] for e in keeper.add([]) or [] if e["type"] == "change"] == [2]
    record = keeper.record()
    assert record is not None and [e["status"] for e in record["events"] if e["type"] == "status"] == ["record_reset"]


def test_a_domain_this_sample_could_not_read_keeps_its_last_view(tmp_path):
    keeper = store(tmp_path)
    both = sample()
    assert keeper.swap_last(both, 10.0)[0]
    only_user = {"user": both["user"]}
    assert keeper.swap_last(only_user, 15.0)[0]
    kept = keeper.read_last()
    assert kept is not None and kept[1]["gui"] == both["gui"] and kept[1]["user"] == both["user"]


def test_a_user_view_stored_as_a_copy_of_gui_keeps_its_own_values(tmp_path):
    # Review 9: both domains equal (stored as "user": "gui"); later only gui is read, now
    # disabled. User must keep its earlier view, not follow the new gui view.
    keeper = store(tmp_path)
    both = sample()
    assert both["user"] == "gui" or both["user"] != both["gui"]
    same = {"gui": both["gui"], "user": "gui"}
    assert keeper.swap_last(same, 10.0)[0]
    chain = lo.Chain()
    chain.observe(1000.0, {"gui": lo.parse(b"\n\tdisabled services = {\n\t\t\"com.example.alpha\" => disabled\n\t}\n"),
                         "user": lo.failed(lo.EXEC)}, lambda: None, "running", [])
    assert keeper.swap_last(lo.compact(chain.views()), 1000.0)[0]
    kept = keeper.read_last()
    assert kept is not None
    views = lo.expand(kept[1])
    assert views is not None and views["user"].at == 1.0 and views["gui"].at == 1000.0
    assert views["user"].values == lo.expand(same)["gui"].values


def test_an_older_view_of_a_domain_does_not_replace_a_newer_one(tmp_path):
    keeper = store(tmp_path)
    base = lo.expand(sample())
    assert base is not None
    newer = {"gui": lo.View(19.0, base["gui"].values, {}, frozenset(), (), {}),
             "user": lo.View(19.0, {}, {}, frozenset(), (), {})}
    assert keeper.swap_last(lo.compact(newer), 19.0)[0]
    older_user = {"user": lo.View(5.0, base["gui"].values, {}, frozenset(), (), {}),
                  "gui": lo.View(25.0, {}, {}, frozenset(), (), {})}
    assert keeper.swap_last(lo.compact(older_user), 25.0)[0]
    views = lo.expand(keeper.read_last()[1])
    assert views is not None and views["user"].at == 19.0 and views["gui"].at == 25.0


def test_a_view_dated_after_its_sample_is_damage(tmp_path):
    keeper = store(tmp_path)
    good = sample()
    assert keeper.swap_last(good, 10.0)[0]
    data = json.loads(keeper.last_path.read_text(encoding="utf-8"))
    views = lo.expand(data["views"])
    assert views is not None
    late = {**views, "user": lo.View(3000.0, {}, {}, frozenset(), (), {})}
    keeper.last_path.write_text(json.dumps({**data, "views": lo.compact(late)}), encoding="utf-8")
    assert keeper.read_last() is None
    assert keeper.swap_last(lo.compact(late), 20.0)[0] is False  # nor is one written


def test_a_lower_mark_saved_while_a_higher_one_waits_never_wins(tmp_path, monkeypatch):
    # The low mark is held after reading the old value and before saving: without the locks the
    # high mark would be saved first and then overwritten by the low one.
    keeper = store(tmp_path)
    keeper.add([change(float(i * 100), float(i * 100 + 1), before="none" if i % 2 else "enabled") for i in range(3)])
    epoch = keeper.unseen()[0]
    saving, release = threading.Event(), threading.Event()
    write = lr.atomic_json

    def slow(path, value, **options):
        if threading.current_thread().name == "low" and path == keeper.seen_path:
            saving.set()
            release.wait(5)
        return write(path, value, **options)

    trying = threading.Event()
    lock = lr.locked

    def watched(path, **options):
        if threading.current_thread().name == "high":
            trying.set()  # about to take the lock "low" holds
        return lock(path, **options)

    monkeypatch.setattr(lr, "atomic_json", slow)
    monkeypatch.setattr(lr, "locked", watched)
    low = threading.Thread(target=lr.Store(keeper.folder).mark_seen, args=(epoch, 1), name="low")
    low.start()
    assert saving.wait(5)
    high = threading.Thread(target=lr.Store(keeper.folder).mark_seen, args=(epoch, 3), name="high")
    high.start()
    assert trying.wait(5)
    high.join(0.3)
    assert high.is_alive()  # waiting for the lock "low" holds
    release.set()
    low.join(5)
    high.join(5)
    assert not low.is_alive() and not high.is_alive()
    assert json.loads(keeper.seen_path.read_text(encoding="utf-8"))["through"] == 3


def test_a_new_baseline_moves_only_after_its_outside_changes_are_saved(tmp_path, monkeypatch):
    keeper = store(tmp_path)
    enabled = {"gui": lo.view(lo.parse(b"\n\tdisabled services = {\n\t\t\"com.example.alpha\" => enabled\n\t}\n"),
                              None, 10.0, None)}
    disabled = {"gui": lo.view(lo.parse(b"\n\tdisabled services = {\n\t\t\"com.example.alpha\" => disabled\n\t}\n"),
                               None, 20.0, None)}
    assert keeper.advance(lo.compact(enabled), 10.0) == []
    monkeypatch.setattr(lr.Store, "add", lambda self, events, own=None, **_: None)  # the record is busy
    assert keeper.advance(lo.compact(disabled), 20.0) is None
    kept = keeper.read_last()
    assert kept is not None and kept[0] == 10.0  # not moved: compared again next time
    monkeypatch.undo()
    assert keeper.advance(lo.compact(disabled), 20.0) == []  # record grade: no notice
    record = keeper.record()
    assert record is not None and [(e["before"], e["after"], e["warn"]) for e in record["events"]] == [
        ("enabled", "disabled", True)]
    assert keeper.read_last()[0] == 20.0


def test_advance_compares_nothing_for_a_sample_it_refuses(tmp_path):
    keeper = store(tmp_path)
    enabled = {"gui": lo.view(lo.parse(b"\n\tdisabled services = {\n\t\t\"com.example.alpha\" => enabled\n\t}\n"),
                              None, 10.0, None)}
    late = {"gui": lo.view(lo.parse(b"\n\tdisabled services = {\n\t\t\"com.example.alpha\" => disabled\n\t}\n"),
                           None, 25.0, None)}
    assert keeper.advance(lo.compact(enabled), 10.0) == []
    assert keeper.advance(lo.compact(late), 20.0) == []  # a view after its own sample time
    assert keeper.record() is None and keeper.read_last()[0] == 10.0


def test_the_same_view_kept_again_keeps_a_failure_noted_later(tmp_path):
    keeper = store(tmp_path)
    seen = lo.view(lo.parse(b"\n\tdisabled services = {\n\t}\n"), None, 10.0, None)
    assert keeper.swap_last(lo.compact({"gui": seen}), 10.0)[0]
    assert keeper.swap_last(lo.compact({"gui": lo.View(10.0, {}, {}, frozenset(), (), {}, gap=True)}), 15.0)[0]
    views = lo.expand(keeper.read_last()[1])
    assert views is not None and views["gui"].gap


def test_changes_are_saved_when_each_sample_fits_but_not_both_together(tmp_path, monkeypatch):
    keeper = store(tmp_path)
    names = [f"com.example.n{i:03d}".encode() for i in range(40)]
    body = b"".join(b'\t\t"' + name + b'" => enabled\n' for name in names)
    both = lo.view(lo.parse(b"\n\tdisabled services = {\n" + body + b"\t}\n"), None, 10.0, None)
    old = lo.compact({"gui": both, "user": both})  # stored as one view ("user": "gui")
    changed = lo.view(lo.parse(b"\n\tdisabled services = {\n" + body.replace(b"enabled", b"disabled", 1) + b"\t}\n"),
                      None, 20.0, None)
    new = lo.compact({"gui": changed})
    merged = lo.compact({"gui": changed, "user": both})
    assert keeper.advance(old, 10.0) == []
    monkeypatch.setattr(lr, "MAX_COMPACT", max(lr.events_rules.size(old), lr.events_rules.size(new)) + 1)
    assert lr.events_rules.size(merged) > lr.MAX_COMPACT
    assert keeper.advance(new, 20.0) == []
    record = keeper.record()
    assert record is not None and [(e["before"], e["after"]) for e in record["events"] if e["type"] == "change"] == [
        ("enabled", "disabled")]
    assert keeper.read_last()[0] == 10.0


def test_a_domain_first_read_after_the_baseline_is_compared_before_its_view_is_replaced(tmp_path):
    # Review 14: the baseline only read user; gui is read for the first time later. Keeping that
    # sample compares gui with its kept view first, so the change is saved.
    keeper = store(tmp_path)
    def at(values: bytes, when: float) -> lo.View:
        return lo.view(lo.parse(b"\n\tdisabled services = {\n" + values + b"\t}\n"), None, when, None)
    enabled, disabled = b'\t\t"com.example.alpha" => enabled\n', b'\t\t"com.example.alpha" => disabled\n'
    assert keeper.advance(lo.compact({"gui": at(enabled, 10.0), "user": at(b"", 10.0)}), 10.0) == []
    assert keeper.advance(lo.compact({"user": at(b"", 20.0)}), 20.0) == []
    assert keeper.swap_last(lo.compact({"gui": at(disabled, 30.0), "user": at(b"", 30.0)}), 30.0)[0]
    record = keeper.record()
    assert record is not None and [(e["before"], e["after"], e["domains"]) for e in record["events"]] == [
        ("enabled", "disabled", ["gui"])]




def frame(*entries: bytes) -> bytes:
    return b"\n\tdisabled services = {\n" + b"".join(b'\t\t"%s" => %s\n' % entry for entry in entries) + b"\t}\n"


def at_value(value: bytes, when: float) -> dict:
    return lo.compact({"gui": lo.view(lo.parse(frame((b"com.example.alpha", value))), None, when, None)})


def test_a_sample_dated_far_ahead_is_refused(tmp_path):
    keeper = store(tmp_path)
    assert keeper.advance(at_value(b"enabled", 10.0), 10.0) == []
    assert keeper.advance(at_value(b"disabled", 90_000.0), 90_000.0) == [] and keeper.read_last()[0] == 10.0
    assert keeper.record() is None  # nothing compared either


def test_a_sample_too_large_to_keep_is_still_compared_and_noted(tmp_path, monkeypatch):
    # Review 15: one large sample (names planted by an isolated command) must not turn the
    # comparison of unwatched time off; the kept sample stays and a status says why.
    keeper = store(tmp_path)
    assert keeper.advance(at_value(b"enabled", 10.0), 10.0) == []
    large = at_value(b"disabled", 20.0)
    monkeypatch.setattr(lr, "MAX_COMPACT", lr.events_rules.size(large) - 1)
    monkeypatch.setattr(lr, "HEAD_LIMIT", 10_000)
    assert keeper.swap_last(large, 20.0) == (False, keeper.read_last()[1]) and keeper.read_last()[0] == 10.0
    record = keeper.record()
    assert record is not None
    assert sorted((e["type"], e.get("status"), e.get("phase")) for e in record["events"]) == [
        ("change", None, "outside"), ("status", "last_too_large", None)]
    fresh = store(tmp_path / "other")  # nothing kept yet: the status alone
    assert fresh.advance(large, 20.0) == [] and fresh.read_last() is None
    assert [e.get("status") for e in fresh.record()["events"]] == ["last_too_large"]


def test_changes_the_caller_watched_are_not_recorded_again_as_unwatched(tmp_path):
    # Review 15: only the time before each domain's first view of the caller is compared.
    keeper, chain = store(tmp_path), lo.Chain()

    def look(at: float, value: bytes) -> list:
        reads = {"gui": lo.parse(frame((b"com.example.alpha", value))), "user": lo.parse(frame())}
        return chain.observe(at, reads, lambda: None, "running", ["gate"])

    look(10.0, b"enabled")
    assert keeper.advance(lo.compact(chain.views()), 10.0) == []
    keeper.add(look(20.0, b"disabled"))  # watched: not "outside", and seen by one process
    assert keeper.advance(lo.compact(chain.views()), 40.0, first=lo.compact(chain.firsts())) == []
    record = keeper.record()
    assert record is not None and all(e.get("phase") != "outside" and not e.get("warn") for e in record["events"])
    assert {e["observers"] for e in record["events"] if e["type"] == "change"} == {1}
    assert keeper.read_last()[0] == 40.0


def test_a_busy_last_lock_returns_none(tmp_path):
    keeper = store(tmp_path)
    keeper.advance(at_value(b"enabled", 10.0), 10.0)
    held, release = threading.Event(), threading.Event()

    def hold():
        with locked(keeper.last_path, timeout=1, plain=True):
            held.set()
            release.wait(5)

    thread = threading.Thread(target=hold)
    thread.start()
    held.wait(5)
    try:
        assert keeper.advance(at_value(b"disabled", 20.0), 20.0) is None
        assert keeper.swap_last(at_value(b"disabled", 20.0), 20.0) == (False, None)
    finally:
        release.set()
        thread.join(5)


def test_a_handoff_dated_far_ahead_is_over(tmp_path):
    keeper = store(tmp_path)
    keeper.write_marker("4242-0a0b0c0d", head(until=1000.0 + 4 * 365 * 86_400.0), sample())
    [(_, read)] = keeper.markers()
    assert read["until"] < 1000.0 - lr.STALE_MARKER


def test_a_status_dated_far_ahead_never_holds_back_later_notices(tmp_path):
    clock = Clock(1000.0 + 4 * 365 * 86_400.0)
    keeper = store(tmp_path, clock)

    def none(now: float) -> dict:
        return {**lr._note("none", now), "grade": "notice"}

    assert len(keeper.add([none(clock.now)])) == 1
    clock.now = 1000.0
    assert len(keeper.add([none(clock.now)])) == 1


def test_an_outside_observation_never_rewrites_a_watched_event(tmp_path):
    # Review 16: another process's baseline compares time this one watched; the watched event
    # keeps its facts (no warn, one observer, its confirmed "before" and command). Review 20: the
    # outside one is never dropped for looking like it either; both stay, on the safe side.
    keeper = store(tmp_path)
    assert keeper.advance(at_value(b"enabled", 10.0), 10.0) == []
    keeper.add([change(15.0, 20.0, before_confirmed=True, domains=["gui"])])
    assert store(tmp_path).advance(at_value(b"disabled", 25.0), 25.0) == []
    watched, outside = keeper.record()["events"]
    assert (watched["phase"], bool(watched.get("warn")), watched["observers"], watched["before_confirmed"]) == (
        "running", False, 1, True)
    assert (outside["phase"], outside["warn"], outside["grade"]) == ("outside", True, "record")


def test_a_watched_decoy_never_hides_a_later_unwatched_disable(tmp_path):
    # Review 17: turned off and on again while watched, then off while nobody watched. The
    # outside comparison (enabled -> disabled) is never dropped for the watched ones (review 20):
    # it stays its own warned event, whichever order the observations come in.
    for order in ("watched first", "outside first"):
        keeper = store(tmp_path / order.replace(" ", "-"))
        watched = [change(15.0, 20.0), change(20.0, 25.0, before="disabled", after="enabled")]
        outside = change(10.0, 40.0, phase="outside", grade="record", kinds=[], warn=True, verified=False)
        if order == "watched first":
            keeper.add(watched)
            keeper.add([outside])
        else:
            keeper.add([outside, *watched])
        events = keeper.record()["events"]
        assert [(e["phase"], e["after"], bool(e.get("warn"))) for e in events if e["phase"] == "outside"] == [
            ("outside", "disabled", True)], order


def test_outside_and_watched_observations_never_merge(tmp_path):
    # Review 17: an outside event stored first stays as it is (on the safe side: warned) when a
    # watched one of the same change arrives later; neither rewrites the other.
    keeper = store(tmp_path)
    assert keeper.advance(at_value(b"enabled", 10.0), 10.0) == []
    assert store(tmp_path).advance(at_value(b"disabled", 25.0), 25.0) == []
    numbered = keeper.add([change(15.0, 20.0, before_confirmed=True, domains=["gui"])])
    events = keeper.record()["events"]
    assert [(e["phase"], bool(e.get("warn"))) for e in events] == [("outside", True), ("running", False)]
    assert [e["seq"] for e in numbered] == [events[1]["seq"]] and events[1]["before_confirmed"]


def test_unwatched_disables_are_kept_through_the_cut_for_room(tmp_path):
    # Review 17: record-grade events (planted names flipped while nobody watched) never push
    # out the warned one doctor reports.
    keeper = store(tmp_path)
    keeper.add([change(10.0, 20.0, phase="outside", grade="record", kinds=[], warn=True, verified=False)])
    for step in range(3):
        keeper.add([change(30.0 + step, 31.0 + step, label_id=lo.label_id(b"com.apple.p%03d" % index),
                           label=f"com.apple.p{index:03d}", phase="outside", grade="record", kinds=[],
                           verified=False, after="disabled" if step % 2 == 0 else "enabled",
                           before="enabled" if step % 2 == 0 else "disabled")
                    for index in range(100)])
    assert [e["label"] for e in keeper.record()["events"] if e.get("warn")] == ["com.example.alpha"]


def test_a_sample_too_large_to_keep_stays_one_status_however_often(tmp_path, monkeypatch):
    clock = Clock()
    keeper = store(tmp_path, clock)
    assert keeper.advance(at_value(b"enabled", 10.0), 10.0) == []
    large = at_value(b"enabled", 20.0)
    monkeypatch.setattr(lr, "MAX_COMPACT", lr.events_rules.size(large) - 1)
    monkeypatch.setattr(lr, "HEAD_LIMIT", 10_000)
    for step in range(5):
        when = 20.0 + 700.0 * (step + 1)  # more than ten minutes apart
        clock.now = when + 1.0
        keeper.advance(at_value(b"enabled", when), when)
    assert [e.get("status") for e in keeper.record()["events"]] == ["last_too_large"]


def test_a_domain_missing_from_first_is_compared_through_views_and_a_later_first_is_refused(tmp_path):
    keeper = store(tmp_path)
    gui = lambda value, when: lo.view(lo.parse(frame((b"com.example.alpha", value))), None, when, None)
    user = lambda when: lo.view(lo.parse(frame()), None, when, None)
    assert keeper.advance(lo.compact({"gui": gui(b"enabled", 10.0), "user": user(10.0)}), 10.0) == []
    now = lo.compact({"gui": gui(b"disabled", 40.0), "user": user(40.0)})
    later = lo.compact({"user": user(50.0)})
    assert keeper.advance(now, 40.0, first=later) == [] and keeper.read_last()[0] == 10.0  # refused
    assert keeper.advance(now, 40.0, first=lo.compact({"user": user(20.0)})) == []
    assert [(e["before"], e["after"]) for e in keeper.record()["events"]] == [("enabled", "disabled")]


def test_a_watched_flood_never_hides_an_unwatched_disable(tmp_path):
    # Review 18: a re-enable folded into a watched flood (names unknown) next to an earlier
    # watched disable never hides a later unwatched one.
    keeper = store(tmp_path)
    keeper.add([change(15.0, 20.0)])
    assert keeper.add([{"type": "flood", "grade": "notice", "count": 150, "label_ids": [], "known": True,
                 "digest": "ab" * 16, "from": 25.0, "to": 30.0, "gap": False, "domains": ["gui"],
                 "phase": "running", "kinds": ["gate"]}]) != []  # stored (a valid flood)
    keeper.add([change(10.0, 40.0, phase="outside", grade="record", kinds=[], warn=True, verified=False)])
    assert [e["phase"] for e in keeper.record()["events"] if e["type"] == "change"] == ["running", "outside"]


def test_warned_records_go_before_unseen_notices_at_the_hard_cap(tmp_path, monkeypatch):
    # Review 18: unwatched disables kept for doctor never push out a notice the user has not seen.
    monkeypatch.setattr(launchd_events, "HARD_COUNT", 50)
    keeper = store(tmp_path)
    [notice] = keeper.add([change(15.0, 20.0, verified=False)])
    for step in range(3):
        keeper.add([change(30.0 + step, 31.0 + step, label_id=lo.label_id(b"com.example.p%03d" % index),
                           label=f"com.example.p{index:03d}", phase="outside", grade="record", kinds=[],
                           verified=False, warn=True) for index in range(30 * step, 30 * step + 30)])
    record = keeper.record()
    assert notice["seq"] in [e["seq"] for e in record["events"]]
    assert sum(1 for e in record["events"] if e.get("warn")) <= 50
    [note] = [e for e in record["events"] if e.get("status") == "record_trimmed"]
    assert note["counts"]["warned"] > 0  # read back from the file: the count says what went


def test_an_unwatched_disable_is_kept_while_the_kept_sample_cannot_move(tmp_path, monkeypatch):
    # Review 19: stuck kept sample, a watched decoy within the day, re-enabled and disabled again
    # while nobody watched: the comparison from the stuck sample is kept all the same.
    clock = Clock()
    keeper = store(tmp_path, clock)
    assert keeper.advance(at_value(b"enabled", 10.0), 10.0) == []
    keeper.add([change(15.0, 20.0, domains=["gui"])])  # the decoy, watched
    large = at_value(b"disabled", 40.0)
    monkeypatch.setattr(lr, "MAX_COMPACT", lr.events_rules.size(large) - 1)
    monkeypatch.setattr(lr, "HEAD_LIMIT", 10_000)
    keeper.advance(large, 40.0)
    events = keeper.record()["events"]
    assert [(e["phase"], bool(e.get("warn"))) for e in events if e["type"] == "change"] == [
        ("running", False), ("outside", True)]


def test_a_watched_change_in_another_domain_never_hides_an_unwatched_disable(tmp_path):
    keeper = store(tmp_path)
    keeper.add([change(15.0, 20.0, domains=["user"])])
    keeper.add([change(10.0, 40.0, phase="outside", grade="record", kinds=[], warn=True, verified=False,
                       domains=["gui"])])
    keeper.add([change(5.0, 10.0, label_id=lo.label_id(b"com.example.beta"), label="com.example.beta")])
    keeper.add([change(10.0, 40.0, label_id=lo.label_id(b"com.example.beta"), label="com.example.beta",
                       phase="outside", grade="record", kinds=[], warn=True, verified=False)])
    outside = [e["label"] for e in keeper.record()["events"] if e["phase"] == "outside"]
    assert outside == ["com.example.alpha", "com.example.beta"]
