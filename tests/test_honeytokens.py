"""Decoy files, registry, rotation and voided conversations (T-143 plan S5, S8 for the adapter)."""

import json
import os
import signal
import stat
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest

from agent_dev.adapters import honeytoken_command, honeytokens
from agent_dev.core import io as core_io
from agent_dev.domain import honeytoken as ht

pytestmark = pytest.mark.honeytoken_trip  # these tests make values match on purpose

ROOT = Path(__file__).resolve().parents[1]
DAY = 24 * 3600
POSIX = os.name != "nt"


@pytest.fixture(autouse=True)
def _state(monkeypatch):
    monkeypatch.setattr(honeytokens, "DEFAULT_ENABLED", True)
    honeytokens._cache.clear()
    honeytokens._unwritten.clear()
    monkeypatch.setattr(honeytokens, "_suspect", False)
    yield
    honeytokens._cache.clear()
    honeytokens._unwritten.clear()


def home():
    return Path(os.environ["DEVROSTER_HOME"])


def paths():
    return honeytokens._paths()


def registry():
    return json.loads(paths().registry.read_text())


def tokens(row, place="H1"):
    return row["tokens"][place]


def current():
    data = registry()
    return next(row for row in data["generations"] if row["id"] == data["current"])


def start():
    wire = honeytokens.tripwire()
    assert wire is not None and wire.scanner is not None
    return wire


def clock(monkeypatch, offset):
    base = time.time()
    monkeypatch.setattr(honeytokens, "now", lambda: base + offset)


def can_link(tmp_path):
    try:
        (tmp_path / "probe-link").symlink_to(tmp_path / "probe-target")
    except OSError:
        return False
    return True


# --- S5: planting and file safety ----------------------------------------------------------


def test_off_by_default_creates_nothing(monkeypatch):
    monkeypatch.setattr(honeytokens, "DEFAULT_ENABLED", False)
    assert honeytokens.tripwire() is None
    assert not (home() / "credentials").exists() and not (home() / "api-tokens.json").exists()
    assert honeytokens.mask_values() == () and honeytokens.scanner() is None
    assert honeytoken_command.doctor_line() is None


def test_first_run_plants_only_in_the_management_folder(monkeypatch, tmp_path):
    fake_home = tmp_path / "user-home"
    fake_home.mkdir()
    monkeypatch.setenv("HOME", str(fake_home))
    with start() as wire:
        place = paths().places
        for name, path in place.items():
            data = path.read_bytes()
            assert path.resolve().is_relative_to(home().resolve())
            assert wire.scanner.check(data) is not None, name
            if POSIX:
                assert stat.S_IMODE(path.stat().st_mode) == 0o600
        if POSIX:
            assert stat.S_IMODE(paths().registry.stat().st_mode) == 0o600
        assert len(list(paths().runs.iterdir())) == 1  # this run's marker
        assert not any(name.startswith(".env") for name in [p.name for p in place.values()])
    assert list(paths().runs.iterdir()) == []
    assert list(fake_home.iterdir()) == []
    assert paths().fingerprints.is_file()


def test_planting_is_idempotent():
    with start():
        first = {name: path.read_bytes() for name, path in paths().places.items()}
        before = registry()
    with start():
        assert {name: path.read_bytes() for name, path in paths().places.items()} == first
        assert registry() == before


def test_no_registry_and_no_decoys_inside_or_above_a_registered_project(monkeypatch):
    """Its tokens would sit in the project: a tool reading the project would trip."""
    monkeypatch.setattr(honeytokens.registry_state, "roots", lambda: [str(home().parent)])
    assert honeytokens.tripwire() is None and honeytokens.ensure()["exists"] is False
    assert honeytokens.rotate() == "off" and not paths().registry.exists()
    assert honeytokens.switch(True)["left"] == [] and honeytokens.switch(False)["left"] == []
    assert not paths().registry.exists()
    assert not any(path.exists() for path in paths().places.values())
    status, message, fix = honeytoken_command.doctor_line()
    assert status == "warn" and "프로젝트 폴더 안이나 위" in message and "밖으로 옮기" in fix


def test_a_registry_already_there_keeps_its_check_when_a_project_overlaps(monkeypatch):
    honeytokens.ensure()
    for path in paths().places.values():
        path.unlink()
    monkeypatch.setattr(honeytokens.registry_state, "roots", lambda: [str(home().parent)])
    with start() as wire:
        assert wire.scanner is not None
        assert not any(path.exists() for path in paths().places.values())
    assert registry()["blocked"] == "overlap"
    status, message, fix = honeytoken_command.doctor_line()
    assert status == "warn" and "프로젝트 폴더 안이나 위" in message and "옮기세요" in fix


@pytest.mark.skipif(not POSIX, reason="symbolic links need a privilege on Windows")
def test_link_at_a_decoy_place_is_left_alone(tmp_path):
    outside = tmp_path / "outside.txt"
    outside.write_bytes(b"keep me")
    target = paths().places["H2"]
    target.parent.mkdir(parents=True, exist_ok=True)
    target.symlink_to(outside)
    with start():
        assert outside.read_bytes() == b"keep me" and target.is_symlink()
        assert registry()["foreign"] == ["H2"]
        assert honeytokens.status()["places"] == {"H1": "ok", "H2": "foreign"}
        status, message, _ = honeytoken_command.doctor_line()
        assert status == "warn" and "api-tokens.json" in message


@pytest.mark.skipif(not POSIX, reason="FIFOs are POSIX")
def test_fifo_at_a_decoy_place_does_not_block():
    target = paths().places["H1"]
    target.parent.mkdir(parents=True, exist_ok=True)
    os.mkfifo(target)
    started = time.monotonic()
    with start():
        assert time.monotonic() - started < 2
        assert registry()["foreign"] == ["H1"]


def test_a_file_someone_else_wrote_is_not_overwritten():
    target = paths().places["H2"]
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text("{}\n")
    with start():
        assert target.read_text() == "{}\n" and registry()["foreign"] == ["H2"]
    target.unlink()
    with start():  # once removed, planted again
        assert ht.decoy_tokens(target.read_bytes()) is not None and registry()["foreign"] == []


@pytest.mark.skipif(not POSIX, reason="symbolic links need a privilege on Windows")
@pytest.mark.parametrize("content", [b"", b"plain text\n"])
def test_registry_lock_link_is_never_followed(tmp_path, content):
    target = tmp_path / "target"
    target.write_bytes(content)
    lock = paths().lock()
    lock.parent.mkdir(parents=True, exist_ok=True)
    lock.symlink_to(target)
    started = time.monotonic()
    with start():
        pass
    assert time.monotonic() - started < 5 and target.read_bytes() == content


@pytest.mark.skipif(not POSIX, reason="FIFOs are POSIX")
def test_registry_lock_fifo_does_not_block():
    lock = paths().lock()
    lock.parent.mkdir(parents=True, exist_ok=True)
    os.mkfifo(lock)
    started = time.monotonic()
    with start():
        pass
    assert time.monotonic() - started < 5


def test_run_marker_names_outside_the_rule_are_not_live(tmp_path):
    runs = paths().runs
    runs.mkdir(parents=True)
    (runs / "0123456789abcdef.lock.lock").write_bytes(b"")
    (runs / "note.txt").write_bytes(b"")
    if can_link(tmp_path):
        (runs / "fedcba9876543210.lock").symlink_to(tmp_path / "elsewhere")
    with start():
        pass
    honeytokens.record_trip("stdout", "H1", ht.CURRENT)
    before = current()["id"]
    with start():
        assert current()["id"] != before  # nothing counted as a live run: rotated
    assert sorted(p.name for p in runs.iterdir()) == []


def test_a_failure_after_taking_the_marker_leaves_none(monkeypatch):
    def broken(decoys):
        raise ValueError("scanner")

    monkeypatch.setattr(honeytokens.ht, "Scanner", broken)
    wire = honeytokens.tripwire()
    assert wire is not None and wire.scanner is None and wire.notices == (ht.UNAVAILABLE,)
    assert not paths().runs.exists() or list(paths().runs.iterdir()) == []


# --- S5: tampering -------------------------------------------------------------------------


def planted():
    with start():
        pass
    return current()


def test_registry_grown_past_its_limit_is_set_aside_and_the_decoys_taken_back():
    row = planted()
    paths().registry.write_text("x" * (70 * 1024))
    with start() as wire:
        assert wire.notices == (ht.TAMPERED,)
        assert wire.scanner.check(tokens(row)[0]) is not None  # the old value is still detected
    broken = [p for p in paths().registry.parent.iterdir() if ".broken-" in p.name]
    assert len(broken) == 1
    assert registry()["tampered"] is not None
    with start() as wire:  # shown on every run until a manual rotation
        assert wire.notices == (ht.TAMPERED,)
    assert honeytokens.rotate() == "rotated"
    with start() as wire:
        assert wire.notices == ()


@pytest.mark.skipif(not POSIX, reason="symbolic links need a privilege on Windows")
def test_registry_replaced_by_a_link_is_removed_by_name(tmp_path):
    row = planted()
    elsewhere = tmp_path / "elsewhere.json"
    elsewhere.write_text("{}")
    paths().registry.unlink()
    paths().registry.symlink_to(elsewhere)
    with start() as wire:
        assert wire.scanner.check(tokens(row, "H2")[1]) is not None
    assert elsewhere.read_text() == "{}" and not paths().registry.is_symlink()


def test_registry_removed_is_tampering():
    row = planted()
    paths().registry.unlink()
    with start() as wire:
        assert wire.notices == (ht.TAMPERED,)
        # adopted, then rotated at once (no run was live): the old value is still detected
        assert wire.scanner.check(tokens(row)[1]).generation == ht.RETIRED
    assert registry()["rotation_pending"] is False and len(registry()["generations"]) == 2


def test_attacker_values_are_never_adopted():
    planted()
    mine = ["A1b2C3" + "x" * 26, "A1b2C3" + "y" * 26]
    paths().places["H1"].write_bytes(ht.decoy_file((mine[0], mine[1]), "H1"))
    paths().registry.unlink()
    with start() as wire:
        assert wire.scanner.check(mine[0]) is None
        assert registry()["foreign"] == ["H1"]
    assert not any(mine[0] in value or mine[0][:16] == value for value in honeytokens.mask_values())


def test_mask_values_never_raise_on_a_broken_registry():
    planted()
    values = honeytokens.mask_values()
    assert values and tokens(current())[0] in values
    paths().registry.write_text("not json")
    assert honeytokens.mask_values() == values  # the last list read
    assert honeytokens.status()["suspect"] is True
    honeytokens._cache.clear()
    assert honeytokens.mask_values() == ()
    assert honeytokens.scanner() is None


def test_a_run_and_an_api_call_withhold_with_the_forms_their_scanner_looks_for():
    """T-193: the forms come from the very read the scanner is made of, the run marker last."""
    planted()
    forms = honeytokens.mask_values()
    with start() as wire:
        assert wire.values == forms and tokens(current())[0] in wire.values
        assert all(wire.scanner.check(form) for form in wire.values if len(form) >= 16)
    values, scan = honeytokens.snapshot()
    assert values == forms and scan is not None and scan.check(tokens(current())[0])


def test_off_the_forms_stay_without_a_scanner_and_broken_gives_the_last_list():
    planted()
    forms = honeytokens.mask_values()
    honeytokens.switch(False)
    assert honeytokens.tripwire() is None
    assert honeytokens.snapshot() == (honeytokens.mask_values(), None) and honeytokens.mask_values()
    honeytokens.switch(True)
    forms = honeytokens.mask_values()
    paths().registry.write_text("not json")
    assert honeytokens.snapshot() == (forms, None)  # no hang: the fallback reads outside the lock
    honeytokens._cache.clear()
    assert honeytokens.snapshot() == ((), None)


def test_two_recoveries_at_once_make_one_generation():
    planted()
    paths().registry.write_text("[]")
    barrier = threading.Barrier(2)
    seen = []

    def run():
        barrier.wait()
        with start():
            seen.append(registry()["current"])

    threads = [threading.Thread(target=run) for _ in range(2)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert len(set(seen)) == 1


def test_set_aside_files_stay_few_and_small():
    planted()
    for round_ in range(5):
        paths().registry.write_text("{" * (round_ + 1))
        with start():
            pass
    broken = [p for p in paths().registry.parent.iterdir() if ".broken-" in p.name]
    assert len(broken) == honeytokens.BROKEN_KEEP
    paths().registry.write_bytes(b"z" * (2 * 1024 * 1024))
    with start():
        pass
    assert all(p.stat().st_size <= honeytokens.BROKEN_LIMIT for p in paths().registry.parent.iterdir() if ".broken-" in p.name)


def test_voided_list_stays_under_the_registry_limit():
    planted()
    honeytokens.record_trip("stdout", "H1", ht.RETIRED, tuple(f"session-{n}" for n in range(300)))
    data = registry()
    assert len(data["void"]) == honeytokens.VOID_CAP
    assert paths().registry.stat().st_size <= honeytokens.REGISTRY_LIMIT
    assert honeytokens.is_void("session-299") and not honeytokens.is_void("session-0")


# --- S8: generations and rotation ----------------------------------------------------------


def test_rotation_retires_the_old_values_for_thirty_days(monkeypatch):
    old = planted()
    honeytokens.record_trip("stdout", "H1", ht.CURRENT)
    assert registry()["rotation_pending"] is True
    with start() as wire:
        new = current()
        assert new["id"] != old["id"] and tokens(new)[0][:6] == tokens(old)[0][:6]
        assert wire.scanner.check(tokens(old)[0]).generation == ht.RETIRED
        assert ht.decoy_tokens(paths().places["H1"].read_bytes()) == tuple(tokens(new))
    clock(monkeypatch, 30 * DAY - 60)
    with start() as wire:
        assert wire.scanner.check(tokens(old)[0]) is not None
    clock(monkeypatch, 31 * DAY)
    with start() as wire:
        assert wire.scanner.check(tokens(old)[0]) is None
        assert len(registry()["generations"]) == 1


def test_a_retired_generation_still_on_disk_is_kept_past_thirty_days(monkeypatch):
    old = planted()
    monkeypatch.setattr(honeytokens.registry_state, "roots", lambda: [str(home().parent)])
    honeytokens.record_trip("stdout", "H1", ht.CURRENT)
    with start():  # rotated, but the new decoys could not be planted here
        assert current()["id"] != old["id"]
    clock(monkeypatch, 31 * DAY)
    with start() as wire:
        assert wire.scanner.check(paths().places["H1"].read_bytes()) is not None
        assert old["id"] in {row["id"] for row in registry()["generations"]}


def test_retired_value_stops_but_books_no_rotation():
    planted()
    honeytokens.record_trip("stdout", "H2", ht.RETIRED)
    assert registry()["rotation_pending"] is False


def test_partial_rotation_keeps_every_value_detectable(monkeypatch):
    old = planted()
    honeytokens.record_trip("stdout", "H1", ht.CURRENT)
    real = honeytokens.write_private

    def failing(path, text):
        if path == paths().places["H2"]:
            raise OSError("disk full")
        real(path, text)

    monkeypatch.setattr(honeytokens, "write_private", failing)
    wire = honeytokens.tripwire()
    assert wire.scanner is None  # preparation failed: this run goes without the check
    data = registry()
    assert data["rotation_pending"] == "writing"
    names = {row["id"] for row in data["generations"]}
    assert old["id"] in names and len(names) == 2
    for path in paths().places.values():  # every value on disk is still in the list
        assert ht.Scanner(honeytokens.R.decoys(data)).check(path.read_bytes()) is not None
    monkeypatch.setattr(honeytokens, "write_private", real)
    clock(monkeypatch, 31 * DAY)  # a long wait does not drop what is still on disk
    honeytokens.ensure()
    assert registry()["rotation_pending"] is False
    assert all(honeytokens.status()["places"][place] == "ok" for place in ht.PLACES)


def test_registry_lost_right_after_the_decoys_were_written_is_taken_back(monkeypatch):
    planted()
    honeytokens.record_trip("stdout", "H1", ht.CURRENT)
    real = honeytokens._plant

    def lose(paths_, registry_):
        real(paths_, registry_)
        raise OSError("crash after step two")

    monkeypatch.setattr(honeytokens, "_plant", lose)
    honeytokens.tripwire()
    monkeypatch.setattr(honeytokens, "_plant", real)
    on_disk = ht.decoy_tokens(paths().places["H1"].read_bytes())
    paths().registry.unlink()
    with start() as wire:
        assert wire.scanner.check(on_disk[0]) is not None  # the fingerprint copy was written first


def test_eight_recent_retired_generations_hold_the_rotation():
    planted()
    for _ in range(honeytokens.RETIRED_CAP):
        assert honeytokens.rotate() == "rotated"
    assert honeytokens.rotate() == "capped"
    assert honeytokens.status()["rotation"] == "capped"
    assert honeytoken_command.doctor_line()[0] == "warn"


def test_rotation_waits_for_a_run_in_this_process():
    first = planted()
    running = start()
    try:
        honeytokens.record_trip("stdout", "H1", ht.CURRENT)
        honeytokens.record_trip("stdout", "H2", ht.CURRENT)
        with start():
            assert current()["id"] == first["id"]
            assert ht.decoy_tokens(paths().places["H1"].read_bytes()) == tuple(tokens(first))
        assert running.scanner.check(tokens(first)[1]) is not None
        assert honeytokens.rotate() == "deferred"
    finally:
        running.release()
    with start() as wire:
        assert current()["id"] != first["id"]
        assert wire.scanner.check(tokens(current())[0]).generation == ht.CURRENT


def test_first_run_that_trips_does_not_rotate_under_itself():
    with start() as running:
        hit = running.scanner.check(paths().places["H1"].read_bytes())
        running.on_trip(hit, "stdout")
        before = paths().places["H1"].read_bytes()
        honeytokens.ensure()
        assert paths().places["H1"].read_bytes() == before
    honeytokens.ensure()
    assert paths().places["H1"].read_bytes() != before


def child_env():
    return {
        "PATH": os.environ.get("PATH", ""),
        "PYTHONPATH": str(ROOT),
        "DEVROSTER_HOME": os.environ["DEVROSTER_HOME"],
        "DEVROSTER_VAULT": "file",
        "HOME": os.environ["DEVROSTER_HOME"],
        **({"SYSTEMROOT": os.environ["SYSTEMROOT"]} if "SYSTEMROOT" in os.environ else {}),
    }


CHILD = """
import sys, time
from agent_dev.adapters import honeytoken_command, honeytokens

wire = honeytokens.tripwire()
print("ready" if wire is not None and wire.scanner is not None else "none", flush=True)
time.sleep(60)
"""


def switch_on():
    """Write the switch as PR4's command will: registry and fingerprint copy together (the child
    keeps the module default, off)."""
    for path in (paths().registry, paths().fingerprints):
        data = json.loads(path.read_text())
        data["enabled"] = True
        path.write_text(json.dumps(data))


def run_child():
    switch_on()
    child = subprocess.Popen(
        [sys.executable, "-I", "-c", f"import sys; sys.path.insert(0, {str(ROOT)!r})\n" + CHILD],
        stdout=subprocess.PIPE, env=child_env(), text=True,
    )  # fmt: skip
    assert child.stdout.readline().strip() == "ready"
    return child


def test_a_killed_run_releases_its_marker():
    first = planted()
    child = run_child()
    honeytokens.record_trip("stdout", "H1", ht.CURRENT)
    honeytokens.ensure()
    assert current()["id"] == first["id"]
    child.kill()
    child.wait(10)
    honeytokens.ensure()
    assert current()["id"] != first["id"]
    assert list(paths().runs.iterdir()) == []


@pytest.mark.skipif(not POSIX, reason="SIGSTOP is POSIX")
def test_a_stopped_run_holds_the_rotation():
    first = planted()
    child = run_child()
    try:
        os.kill(child.pid, signal.SIGSTOP)
        honeytokens.record_trip("stdout", "H1", ht.CURRENT)
        honeytokens.record_trip("stderr", "H2", ht.CURRENT)
        honeytokens.ensure()
        assert current()["id"] == first["id"]
    finally:
        os.kill(child.pid, signal.SIGCONT)
        child.kill()
        child.wait(10)


# --- S8: voided conversations --------------------------------------------------------------


def test_voided_conversations_never_expire(monkeypatch):
    assert honeytokens.is_void("conversation-Zq9") is False  # no registry: resume
    planted()
    honeytokens.record_trip("stdout", "H1", ht.CURRENT, ("conversation-Zq9", ""))
    assert honeytokens.is_void("conversation-Zq9") and not honeytokens.is_void("other")
    assert "conversation-Zq9" not in paths().registry.read_text()  # kept as a digest only
    clock(monkeypatch, 400 * DAY)
    with start():
        pass
    assert honeytokens.is_void("conversation-Zq9")


def test_unreadable_or_tampered_registry_voids_every_conversation():
    planted()
    paths().registry.write_text("broken")
    assert honeytokens.is_void("any")
    with start():
        pass  # recovered, tampered until a manual rotation
    assert honeytokens.is_void("any")
    honeytokens.rotate()
    assert not honeytokens.is_void("any")


def test_lock_timeout_voids_too(monkeypatch):
    planted()
    monkeypatch.setattr(honeytokens, "LOCK_TIMEOUT", 0.2)
    with core_io.locked(paths().registry, plain=True):
        result = []
        thread = threading.Thread(target=lambda: result.append(honeytokens.is_void("any")))
        thread.start()
        thread.join()
    assert result == [True]


def test_a_detection_that_could_not_be_written_is_replayed(monkeypatch):
    planted()
    monkeypatch.setattr(honeytokens, "LOCK_TIMEOUT", 0.2)
    with core_io.locked(paths().registry, plain=True):
        thread = threading.Thread(target=honeytokens.record_trip, args=("stdout", "H1", ht.CURRENT, ("s-1",)))
        thread.start()
        thread.join()
    assert honeytokens.status()["unwritten"] == 1
    assert honeytoken_command.doctor_line()[0] == "warn"
    honeytokens.ensure()
    assert honeytokens.status()["unwritten"] == 0
    assert honeytokens.is_void("s-1")
    assert registry()["rotation_pending"] is False and len(registry()["generations"]) == 2  # rotated


# --- doctor and boundaries -----------------------------------------------------------------


def test_doctor_line_counts_never_values():
    status, message, fix = honeytoken_command.doctor_line()
    assert status == "pass" and "첫 AI 실행" in message and fix == ""
    planted()
    status, message, _ = honeytoken_command.doctor_line()
    assert status == "pass" and "미끼 2곳" in message
    assert all(value not in message for value in honeytokens.mask_values())


def test_only_the_adapter_knows_the_registry_paths():
    names = ("honeytokens.json", "honeytoken-fingerprints", "honeytoken-runs")
    holders = {
        path.relative_to(ROOT).as_posix()
        for path in (ROOT / "agent_dev").rglob("*.py")
        if any(name in path.read_text(encoding="utf-8") for name in names)
    }
    assert holders == {"agent_dev/adapters/honeytokens.py"}


def test_doctor_shows_the_line_only_once_the_check_is_used(tmp_path, monkeypatch):
    from agent_dev.adapters.diagnostics import diagnose

    root = tmp_path / "project"
    root.mkdir()
    monkeypatch.setattr(honeytokens, "DEFAULT_ENABLED", False)
    assert "honeytoken" not in {c["check"] for c in diagnose(root)["checks"]}
    monkeypatch.setattr(honeytokens, "DEFAULT_ENABLED", True)
    planted()
    line = {c["check"]: c for c in diagnose(root)["checks"]}["honeytoken"]
    assert line["status"] == "pass" and "미끼 2곳" in line["message"]


# --- review round 1 (2026-12-11) ------------------------------------------------------------


@pytest.mark.skipif(not POSIX, reason="symbolic links need a privilege on Windows")
def test_runs_folder_replaced_by_a_link_touches_nothing_behind_it(tmp_path):
    first = planted()
    outside = tmp_path / "documents"
    outside.mkdir()
    for name in ("notes.txt", "0123456789abcdef.lock"):
        (outside / name).write_text("keep")
    paths().runs.rmdir()
    paths().runs.symlink_to(outside)
    honeytokens.record_trip("stdout", "H1", ht.CURRENT)
    honeytokens.ensure()
    assert sorted(p.name for p in outside.iterdir()) == ["0123456789abcdef.lock", "notes.txt"]
    assert current()["id"] == first["id"] and registry()["rotation_pending"] is True  # waits


def test_runs_folder_that_is_not_a_folder_holds_the_rotation():
    first = planted()
    paths().runs.rmdir()
    paths().runs.write_text("x")
    honeytokens.record_trip("stdout", "H1", ht.CURRENT)
    honeytokens.ensure()
    assert current()["id"] == first["id"] and paths().runs.read_text() == "x"


def forge(change):
    data = registry()
    change(data)
    paths().registry.write_text(json.dumps(data))


def other_token(token):
    return token[:6] + ("A" if token[6] != "A" else "B") + token[7:]


@pytest.mark.parametrize(
    "change",
    [
        pytest.param(lambda d: d["generations"][0]["tokens"]["H1"].__setitem__(0, other_token(d["generations"][0]["tokens"]["H1"][0])), id="tokens-only"),
        pytest.param(lambda d: d["generations"][0].__setitem__("created", float("inf")), id="infinite-time"),
        pytest.param(lambda d: d.__setitem__("foreign", [{}]), id="foreign-shape"),
        pytest.param(lambda d: d["generations"][0]["tokens"].pop("H2"), id="one-place"),
        pytest.param(lambda d: d.__setitem__("extra", "x" * 60000), id="unknown-key"),
        pytest.param(lambda d: d.__setitem__("rotation_pending", 0), id="number-for-bool"),
    ],
)
def test_forged_or_odd_registry_is_tampering_never_an_error(change):
    row = planted()
    forge(change)
    honeytokens.mask_values()  # never raises
    assert honeytokens.scanner() is None
    assert honeytoken_command.doctor_line()[0] == "warn"
    assert honeytokens.is_void("conversation-Zq9")
    with start() as wire:
        assert wire.notices == (ht.TAMPERED,)
        assert wire.scanner.check(tokens(row)[0]) is not None  # the real values, taken back
    assert honeytokens.status()["places"] == {"H1": "ok", "H2": "ok"}


def test_deeply_nested_registry_or_copy_is_tampering():
    planted()
    paths().registry.write_text("[" * 100000 + "]" * 100000)
    with start() as wire:
        assert wire.notices == (ht.TAMPERED,)
    paths().fingerprints.write_text("[" * 100000 + "]" * 100000)
    paths().registry.unlink()
    with start() as wire:
        assert wire.notices == (ht.TAMPERED,)


def test_lock_name_taken_by_a_folder_is_cleared():
    planted()
    lock = paths().lock()
    lock.unlink()
    lock.mkdir()
    (lock / "inside").write_text("x")
    with start() as wire:
        assert wire.notices == ()
    assert lock.is_file()


def test_only_devroster_set_aside_names_are_kept():
    planted()
    junk = paths().registry.with_name(paths().registry.name + ".broken-~")
    junk.write_text("x")
    paths().registry.write_text("{")
    with start():
        pass
    family = [p.name for p in paths().registry.parent.iterdir() if ".broken-" in p.name]
    assert len(family) == 1 and not junk.exists()
    paths().registry.unlink()
    paths().registry.mkdir()  # a folder at the registry's name is removed, not kept
    (paths().registry / "big").write_bytes(b"x" * 1024)
    with start():
        pass
    assert paths().registry.is_file()
    assert len([p for p in paths().registry.parent.iterdir() if ".broken-" in p.name]) == 1


def test_registry_is_saved_before_the_first_decoys(monkeypatch):
    real = honeytokens.write_private

    def failing(path, text):
        if path == paths().registry:
            raise OSError("disk full")
        real(path, text)

    monkeypatch.setattr(honeytokens, "write_private", failing)
    wire = honeytokens.tripwire()
    assert wire.scanner is None
    assert not any(path.exists() for path in paths().places.values())


def test_outbound_checks_leave_the_run_hit_alone():
    with start() as wire:
        value = tokens(current())[0]
        assert wire.scanner.mask(f"prompt {value}")[1] is not None
        assert wire.scanner.check(value) is not None
        assert wire.scanner.hit is None
        assert wire.scanner.stream().feed(b"clean output") is None


def test_expired_retired_generations_do_not_count_toward_the_cap(monkeypatch):
    planted()
    for _ in range(honeytokens.RETIRED_CAP):
        honeytokens.rotate()
    clock(monkeypatch, 31 * DAY)
    assert honeytokens.rotate() == "rotated"
    assert len(registry()["generations"]) == 2


def test_failed_preparation_keeps_detections_to_write(monkeypatch):
    planted()
    monkeypatch.setattr(honeytokens, "LOCK_TIMEOUT", 0.2)
    with core_io.locked(paths().registry, plain=True):
        thread = threading.Thread(target=honeytokens.record_trip, args=("stdout", "H1", ht.CURRENT, ("s-2",)))
        thread.start()
        thread.join()

    def broken(*_):
        raise OSError("disk full")

    monkeypatch.setattr(honeytokens, "_plant", broken)
    assert honeytokens.tripwire().scanner is None
    assert honeytokens.status()["unwritten"] == 1


def test_ensure_and_rotate_create_nothing_while_unused(monkeypatch):
    monkeypatch.setattr(honeytokens, "DEFAULT_ENABLED", False)
    assert honeytokens.rotate() == "off"
    assert honeytokens.ensure()["exists"] is False
    assert not (home() / "credentials").exists()


def test_hits_say_which_token_matched_without_recording_it():
    with start() as wire:
        second = tokens(current(), "H2")[1]
        hit = wire.scanner.check(second)
        assert hit.token >= 0 and "token" not in hit.fields()
        assert wire.scanner.check(tokens(current(), "H2")[0]).token != hit.token


# --- review round 2 (PR2) ------------------------------------------------------------------


def test_switch_changed_in_the_registry_alone_reads_as_on_and_tampered():
    row = planted()
    forge(lambda d: d.__setitem__("enabled", False))
    honeytokens.record_trip("stdout", "H1", ht.RETIRED)  # a save outside the preparation
    assert "_changed" not in registry()
    assert honeytokens.scanner() is not None
    assert honeytoken_command.doctor_line()[0] == "warn"
    with start() as wire:
        assert wire.notices == (ht.TAMPERED,)
        assert wire.scanner.check(tokens(row)[0]) is not None
    assert registry()["enabled"] is True


def test_a_clock_set_back_reads_its_own_registry(monkeypatch):
    row = planted()
    clock(monkeypatch, -10 * DAY)
    with start() as wire:
        assert wire.notices == ()
        assert wire.scanner.check(tokens(row)[0]) is not None
    assert honeytoken_command.doctor_line()[0] == "pass"
    assert not honeytokens.is_void("conversation-Zq9")


def test_a_far_future_retirement_holds_no_longer_than_thirty_days(monkeypatch):
    old = planted()
    honeytokens.rotate()
    data = registry()
    retired = next(row for row in data["generations"] if row["id"] == old["id"])
    retired["retired_at"] = time.time() + 400 * DAY
    for path in (paths().registry,):
        path.write_text(json.dumps(data))
    for path in paths().places.values():  # nothing of the old generation left on disk
        assert ht.Scanner(honeytokens.R.decoys(registry())).check(path.read_bytes()).generation == ht.CURRENT
    honeytokens.ensure()
    assert not registry()["tampered"]
    clock(monkeypatch, 31 * DAY)
    honeytokens.ensure()
    assert old["id"] not in {row["id"] for row in registry()["generations"]}


def test_fingerprint_copy_removed_takes_back_what_the_disk_confirms(monkeypatch):
    old = planted()
    honeytokens.rotate()
    switch_on()
    monkeypatch.setattr(honeytokens, "DEFAULT_ENABLED", False)
    honeytokens.record_trip("stdout", "H1", ht.RETIRED, ("conversation-Zq9",))
    now = current()
    paths().fingerprints.unlink()
    with start() as wire:  # still on: the switch was set once
        assert wire.notices == (ht.TAMPERED,)
        assert wire.scanner.check(tokens(now)[0]) is not None
        assert wire.scanner.check(tokens(old)[0]) is None  # no decoy vouches for it any more
    assert honeytokens.status()["places"] == {"H1": "ok", "H2": "ok"}
    assert honeytokens.R.void_key("conversation-Zq9") in registry()["void"]


def test_a_forged_generation_beside_the_real_one_without_the_copy_is_not_adopted():
    row = planted()
    forged = honeytokens.R.new_generation(time.time(), "Zz9Zz9")
    data = registry()
    data.update(generations=[*data["generations"], forged], current=forged["id"], enabled=False)
    paths().registry.write_text(json.dumps(data))
    paths().fingerprints.unlink()
    with start() as wire:  # an unconfirmed "off" is not taken
        assert wire.scanner.check(tokens(row)[0]) is not None
    assert not any(value.startswith("Zz9Zz9") for value in honeytokens.mask_values())
    assert not any("Zz9Zz9" in path.read_text() for path in paths().places.values())  # never planted


def test_an_emptied_copy_is_still_the_only_witness():
    row = planted()
    paths().fingerprints.write_text(json.dumps({"format": 1, "enabled": None, "generations": {}}))
    honeytokens.ensure()
    assert honeytokens.status()["places"] == {"H1": "foreign", "H2": "foreign"}
    assert tokens(row)[0] not in honeytokens.mask_values()


def test_a_forged_registry_and_decoy_beside_a_valid_copy_are_not_adopted():
    planted()
    forged = honeytokens.R.new_generation(time.time(), "Zz9Zz9")
    data = registry()
    data.update(generations=[forged], current=forged["id"])
    paths().registry.write_text(json.dumps(data))
    pair = forged["tokens"]["H2"]
    paths().places["H2"].write_bytes(ht.decoy_file((pair[0], pair[1]), "H2"))
    honeytokens.ensure()
    assert not any(value.startswith("Zz9Zz9") for value in honeytokens.mask_values())
    assert honeytokens.status()["places"]["H2"] == "foreign"


def test_a_forged_registry_without_its_copy_adopts_nothing():
    row = planted()
    forge(lambda d: d.__setitem__("generations", [honeytokens.R.new_generation(time.time(), "Zz9Zz9")]))
    data = registry()
    data["current"] = data["generations"][0]["id"]
    paths().registry.write_text(json.dumps(data))
    paths().fingerprints.unlink()
    honeytokens.ensure()
    assert honeytokens.status()["places"] == {"H1": "foreign", "H2": "foreign"}
    assert not any(token.startswith("Zz9Zz9") for token in honeytokens.mask_values())
    assert tokens(row)[0] not in honeytokens.mask_values()


@pytest.mark.parametrize("step", ["expiry", "rotation"])
def test_a_registry_write_that_fails_is_not_tampering(monkeypatch, step):
    planted()
    honeytokens.rotate()
    real = honeytokens.write_private

    def failing(path, text):
        if path == paths().registry:
            raise OSError("disk full")
        real(path, text)

    if step == "expiry":
        clock(monkeypatch, 31 * DAY)  # the retired generation is dropped by this save
    monkeypatch.setattr(honeytokens, "write_private", failing)
    with pytest.raises(OSError):
        honeytokens.ensure() if step == "expiry" else honeytokens.rotate()
    monkeypatch.setattr(honeytokens, "write_private", real)
    assert honeytokens.status()["readable"]
    assert not honeytokens.is_void("conversation-Zq9")
    with start() as wire:
        assert wire.notices == ()


def test_an_unlocked_reader_during_a_save_reads_again(monkeypatch):
    planted()
    real = honeytokens._read_registry
    calls = []

    def once(paths_):
        calls.append(1)
        if len(calls) == 1:
            raise honeytokens.R.Unreadable("copy")
        return real(paths_)

    monkeypatch.setattr(honeytokens, "_read_registry", once)
    assert honeytokens.mask_values()
    assert not honeytokens.status()["suspect"]


def test_recovery_whose_first_save_fails_writes_no_decoy(monkeypatch):
    planted()
    for path in [paths().registry, *paths().places.values()]:
        path.unlink()
    real = honeytokens.write_private

    def failing(path, text):
        if path == paths().registry:
            raise OSError("disk full")
        real(path, text)

    monkeypatch.setattr(honeytokens, "write_private", failing)
    assert honeytokens.tripwire().scanner is None
    assert not any(path.exists() for path in paths().places.values())


@pytest.mark.skipif(not POSIX or os.geteuid() == 0, reason="needs a folder its owner cannot empty")
def test_lock_folder_that_cannot_be_emptied_is_moved_aside_and_shown():
    planted()
    lock = paths().lock()
    lock.unlink()
    (lock / "sub").mkdir(parents=True)
    (lock / "sub" / "x").write_text("x")
    (lock / "sub").chmod(0)
    try:
        with start() as wire:
            assert wire.notices == ()
        assert honeytoken_command.doctor_line()[0] == "warn"
        assert "stale" in honeytoken_command.doctor_line()[1]
    finally:
        for path in honeytokens._stale(paths()):
            (path / "sub").chmod(0o700)
    honeytokens.ensure()
    assert honeytokens._stale(paths()) == []
    assert honeytoken_command.doctor_line()[0] == "pass"


@pytest.mark.skipif(not POSIX, reason="the folder descriptor path is POSIX")
def test_marker_check_never_creates_a_file():
    with start():
        runs = paths().runs
        folder = os.open(runs, os.O_RDONLY | os.O_DIRECTORY)
        try:
            (live,) = [p.name for p in runs.iterdir()]
            assert honeytokens._held(runs, folder, live)
            with pytest.raises(FileNotFoundError):
                honeytokens._held(runs, folder, "00112233445566aa.lock")
        finally:
            os.close(folder)
        assert sorted(p.name for p in runs.iterdir()) == [live]

