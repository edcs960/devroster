"""`devroster honeytoken status|on|off|rotate`, the default and turning the check off (T-143 S9)."""

import json
import os
from pathlib import Path
from types import SimpleNamespace

import pytest

from agent_dev.adapters import command_line, honeytoken_command, honeytokens


@pytest.fixture(autouse=True)
def _state():
    honeytokens._cache.clear()
    honeytokens._unwritten.clear()
    yield
    honeytokens._cache.clear()
    honeytokens._unwritten.clear()


def places():
    return honeytokens._paths().places


def command(tmp_path, action):
    _args, envelope, rejected = command_line.execute(["honeytoken", action, "--root", str(tmp_path)])
    assert not rejected, envelope
    return envelope["result"]


@pytest.mark.honeytoken_state
def test_the_check_is_on_by_default_and_plants_at_the_first_run():
    assert honeytokens.DEFAULT_ENABLED is True
    wire = honeytokens.tripwire()
    assert wire is not None and wire.scanner is not None
    wire.release()
    assert all(path.is_file() for path in places().values())


def test_off_removes_only_the_decoys_devroster_wrote_and_scans_nothing(tmp_path):
    honeytokens.ensure()
    masked = honeytokens.mask_values()
    h2 = places()["H2"]
    h2.unlink()
    h2.write_text("the user's own file", encoding="utf-8")  # not ours: left as it is
    result = command(tmp_path, "off")
    assert not places()["H1"].exists() and h2.read_text(encoding="utf-8") == "the user's own file"
    assert result["check"]["enabled"] is False and "끄" not in result["fix"]
    assert "저장 가림" in result["message"]
    assert honeytokens.tripwire() is None and honeytokens.scanner() is None
    assert honeytokens.mask_values() == masked  # stored text is still masked
    assert honeytoken_command.doctor_line()[1] == "출력 미끼 확인이 꺼져 있습니다."


def test_off_before_any_run_keeps_the_choice_without_planting(tmp_path):
    command(tmp_path, "off")
    assert not any(path.exists() for path in places().values())
    assert honeytokens.tripwire() is None and honeytokens.ensure()["enabled"] is False


def test_on_plants_again_and_the_runs_scan(tmp_path):
    command(tmp_path, "off")
    result = command(tmp_path, "on")
    assert result["check"]["enabled"] is True
    assert all(path.is_file() for path in places().values())
    wire = honeytokens.tripwire()
    assert wire is not None and wire.scanner is not None
    wire.release()


@pytest.mark.parametrize("state", ["on", "off"])
def test_rotate_and_status_say_what_happened_without_values(tmp_path, state):
    honeytokens.ensure()
    before = json.dumps(honeytokens._read_registry(honeytokens._paths()))
    command(tmp_path, state)
    result = command(tmp_path, "rotate")
    assert result["message"] == honeytoken_command.ROTATED["rotated" if state == "on" else "off"]
    status = command(tmp_path, "status")
    shown = json.dumps(status, ensure_ascii=False)
    for token in json.loads(before)["generations"][0]["tokens"].values():
        assert all(part not in shown for part in token)
    assert status["check"]["enabled"] is (state == "on")


def test_the_command_is_listed_with_its_actions():
    help_text = command_line.parser().format_help()
    assert "honeytoken" in help_text
    for action in ("status", "on", "off", "rotate"):
        args = command_line.parser().parse_args(["honeytoken", action, "--root", os.curdir])
        assert (args.namespace, args.action) == ("honeytoken", action)
    assert Path(honeytoken_command.__file__).name == "honeytoken_command.py"


def test_on_clears_the_tampering_mark(tmp_path):
    honeytokens.ensure()
    honeytokens._paths().registry.write_text("{not json", encoding="utf-8")  # changed behind DevRoster
    assert honeytokens.ensure()["tampered"] is True
    assert command(tmp_path, "on")["check"]["tampered"] is False


def test_off_never_removes_a_folder_put_at_a_decoy_place(tmp_path, monkeypatch):
    honeytokens.ensure()
    h1 = places()["H1"]
    real = honeytokens._owner

    def swapped(registry, place, digest):  # the decoy is read and judged ours, then a folder takes its name
        found = real(registry, place, digest)
        if place == "H1" and h1.is_file():
            h1.unlink()
            h1.mkdir()
            (h1 / "kept.txt").write_text("kept", encoding="utf-8")
        return found

    monkeypatch.setattr(honeytokens, "_owner", swapped)
    result = command(tmp_path, "off")
    assert (h1 / "kept.txt").read_text(encoding="utf-8") == "kept" and not places()["H2"].exists()
    assert "left" not in result and result["check"]["enabled"] is False


@pytest.mark.parametrize("put", ["folder", "file", "large"])
def test_off_knows_another_thing_that_got_the_decoys_number(tmp_path, monkeypatch, put):
    """Linux may give a removed file's inode number to the next thing made there."""
    honeytokens.ensure()
    h1, real, lstat = places()["H1"], honeytokens._owner, os.lstat
    number, kept = lstat(h1).st_ino, "kept" * (2000 if put == "large" else 1)  # over the size a decoy is read to

    def numbered(path, *args, **kwargs):
        info = lstat(path, *args, **kwargs)
        if Path(path) != h1:
            return info
        return SimpleNamespace(**{name: getattr(info, name) for name in dir(info) if name.startswith("st_")} | {"st_ino": number})

    def swapped(registry, place, digest):
        found = real(registry, place, digest)
        if place == "H1" and h1.is_file():
            h1.unlink()
            if put == "folder":
                h1.mkdir()
            else:
                h1.write_text(kept, encoding="utf-8")
            monkeypatch.setattr(honeytokens.os, "lstat", numbered)
        return found

    monkeypatch.setattr(honeytokens, "_owner", swapped)
    result = command(tmp_path, "off")
    assert h1.is_dir() if put == "folder" else h1.read_text(encoding="utf-8") == kept
    assert "left" not in result


@pytest.mark.parametrize("then", ["touched", "unreadable"])
def test_off_says_so_when_the_decoy_is_still_there_after_a_change(tmp_path, monkeypatch, then):
    """Judged ours, then its times change or its folder cannot be looked into: it stays, and off says so."""
    honeytokens.ensure()
    h1, real, lstat, judged = places()["H1"], honeytokens._owner, os.lstat, []

    def closed(path, *args, **kwargs):
        if Path(path) == h1:
            raise PermissionError("closed")
        return lstat(path, *args, **kwargs)

    def changed(registry, place, digest):
        found = real(registry, place, digest)
        if place == "H1" and not judged:
            judged.append(place)
            if then == "touched":
                os.utime(h1, (1, 1))
            else:
                monkeypatch.setattr(honeytokens.os, "lstat", closed)
        return found

    monkeypatch.setattr(honeytokens, "_owner", changed)
    result = command(tmp_path, "off")
    monkeypatch.setattr(honeytokens.os, "lstat", lstat)
    assert h1.is_file() and result["left"] == ["H1"]


def test_off_says_which_decoy_it_could_not_remove(tmp_path, monkeypatch):
    honeytokens.ensure()
    h1, real = places()["H1"], os.unlink

    def refused(path, *args, **kwargs):
        if Path(path) == h1:
            raise PermissionError("refused")
        return real(path, *args, **kwargs)

    monkeypatch.setattr(os, "unlink", refused)
    result = command(tmp_path, "off")
    monkeypatch.setattr(os, "unlink", real)
    assert result["left"] == ["H1"] and "credentials/recovery-keys.json" in result["message"]
    assert "지웠습니다" not in result["message"] and result["fix"]
    assert places()["H1"].exists() and not places()["H2"].exists()


def test_the_command_needs_no_project(tmp_path, monkeypatch):
    from agent_dev.adapters import secrets, workflow_runtime, workspace

    def broken(*_args):
        raise command_line.DomainError(command_line.ErrorCode.INVALID_INPUT, "project unreadable")

    for module, name in ((workflow_runtime, "project_root"), (workspace, "default_root"),
                         (workspace, "configuration_root"), (secrets, "registered_secrets")):  # fmt: skip
        monkeypatch.setattr(module, name, broken)
    assert command(tmp_path, "off")["check"]["enabled"] is False
    _args, envelope, rejected = command_line.execute(["honeytoken", "status"])  # no --root either
    assert not rejected and envelope["result"]["check"]["enabled"] is False


def test_rotate_where_a_project_overlaps_says_why_it_never_started(tmp_path, monkeypatch):
    monkeypatch.setattr(honeytokens.registry_state, "roots", lambda: [str(honeytokens._paths().root.parent)])
    result = command(tmp_path, "rotate")
    assert "프로젝트 폴더 안이나 위" in result["message"] and "꺼져" not in result["message"]
    assert not honeytokens._paths().registry.exists()
