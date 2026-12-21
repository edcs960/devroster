"""T-73 1c-0: DevRoster's own files in the CLI homes and Gemini's per-call input files.

The CLI homes are written by the CLIs (and, isolated, by what runs inside them): DevRoster never
writes or reads its files there through a link, never waits on a FIFO put at their names, and
keeps Gemini's policy and settings for a call out of the user's temporary folder, where another
project's checked or isolated command could change them between their writing and Gemini's read.
"""

import os
import threading

import pytest

from agent_dev.core import cli_home


@pytest.mark.skipif(os.name == "nt", reason="links and FIFOs")
def test_a_link_or_fifo_at_a_kept_name_is_replaced_not_followed(tmp_path):
    target = tmp_path / "zshrc"
    target.write_text("MINE", encoding="utf-8")
    kept = tmp_path / "home" / "system-settings.json"
    kept.parent.mkdir()
    kept.symlink_to(target)
    assert cli_home.read_private(kept) is None
    cli_home._write_if_changed(kept, "{}\n")
    assert target.read_text(encoding="utf-8") == "MINE" and not kept.is_symlink()
    assert cli_home.read_private(kept) == "{}\n"
    fifo = tmp_path / "home" / "context-file-name"
    os.mkfifo(fifo)
    done = []
    worker = threading.Thread(target=lambda: done.append(cli_home.read_private(fifo)))
    worker.start()
    worker.join(5)
    assert done == [None]  # read without waiting for a writer
    cli_home.write_private(fifo, "x\n")
    assert cli_home.read_private(fifo) == "x\n"
    assert not [p for p in kept.parent.iterdir() if p.name.startswith(".")]  # no draft left


@pytest.mark.skipif(os.name == "nt", reason="links")
def test_the_context_file_name_is_never_read_through_a_link(tmp_path, monkeypatch):
    monkeypatch.setenv("DEVROSTER_HOME", str(tmp_path / "app"))
    store = cli_home.cli_homes()["GEMINI_CLI_HOME"] / "context-file-name"
    store.parent.mkdir(parents=True)
    planted = tmp_path / "planted"
    planted.write_text("DEVROSTER-" + "a" * 20 + ".md\n", encoding="utf-8")
    store.symlink_to(planted)
    name = cli_home.gemini_context_file()
    assert name != "DEVROSTER-" + "a" * 20 + ".md" and not store.is_symlink()
    assert planted.read_text(encoding="utf-8") == "DEVROSTER-" + "a" * 20 + ".md\n"


def test_a_run_folder_is_private_new_and_removed(tmp_path, monkeypatch):
    monkeypatch.setenv("DEVROSTER_HOME", str(tmp_path / "app"))
    with cli_home.run_folder("gemini-run") as folder:
        assert folder.parent == cli_home.app_home() / "cli" / "gemini-run" and folder.is_dir()
        if os.name != "nt":
            assert (os.stat(folder).st_mode & 0o777) == 0o700
        cli_home.new_private(folder / "policy.toml", "rules")
        with pytest.raises(FileExistsError):
            cli_home.new_private(folder / "policy.toml", "other")  # never opened through a name already there
    assert not folder.exists()


@pytest.mark.skipif(os.name == "nt", reason="links")
def test_a_linked_run_base_is_refused(tmp_path, monkeypatch):
    monkeypatch.setenv("DEVROSTER_HOME", str(tmp_path / "app"))
    (tmp_path / "app" / "cli").mkdir(parents=True)
    (tmp_path / "app" / "cli" / "gemini-run").symlink_to(tmp_path)
    with pytest.raises(OSError), cli_home.run_folder("gemini-run"):
        pass


def test_a_run_folder_a_killed_call_left_is_swept_after_a_day(tmp_path, monkeypatch):
    monkeypatch.setenv("DEVROSTER_HOME", str(tmp_path / "app"))
    base = cli_home.app_home() / "cli" / "gemini-run"
    (base / ("a" * 16)).mkdir(parents=True)
    (base / ("b" * 16)).mkdir()
    old = __import__("time").time() - cli_home.RUN_LEFTOVER_SECONDS - 60
    os.utime(base / ("a" * 16), (old, old))
    with cli_home.run_folder("gemini-run"):
        pass
    assert not (base / ("a" * 16)).exists() and (base / ("b" * 16)).exists()  # a running call's folder stays
    assert sorted(p.name for p in base.iterdir()) == ["b" * 16]  # no lock file left behind either


def test_a_call_running_past_a_day_keeps_its_folder(tmp_path, monkeypatch):
    """T-157 review P3-3: age alone said "left by a killed call"; a call still running holds its lock."""
    monkeypatch.setenv("DEVROSTER_HOME", str(tmp_path / "app"))
    old = __import__("time").time() - cli_home.RUN_LEFTOVER_SECONDS - 60
    with cli_home.run_folder("codex-output") as running:
        (running / "last-message.md").write_text("답", encoding="utf-8")
        os.utime(running, (old, old))
        lock = running.with_name(running.name + ".lock")
        os.utime(lock, (old, old))
        with cli_home.run_folder("codex-output") as other:
            assert other != running
        assert (running / "last-message.md").read_text(encoding="utf-8") == "답"
    assert not running.exists() and not lock.exists()
    stale = running.with_name("e" * 16 + ".lock")  # a lock a killed call left without its folder
    stale.write_bytes(b"")
    os.utime(stale, (old, old))
    with cli_home.run_folder("codex-output"):
        pass
    assert not stale.exists()


@pytest.mark.skipif(os.name == "nt", reason="links")
def test_a_linked_parent_or_a_failed_rename_leaves_nothing_written(tmp_path, monkeypatch):
    (tmp_path / "real").mkdir()
    (tmp_path / "home").symlink_to(tmp_path / "real")
    with pytest.raises(OSError, match="링크"):
        cli_home.write_private(tmp_path / "home" / "x.json", "{}")
    assert not list((tmp_path / "real").iterdir())  # nothing through the link
    target = tmp_path / "plain" / "x.json"

    def fail(source, dest):
        raise OSError("busy")

    monkeypatch.setattr(cli_home, "replace_file", fail)
    with pytest.raises(OSError, match="busy"):
        cli_home.write_private(target, "{}")
    assert not list(target.parent.iterdir())  # the draft is removed too


@pytest.mark.skipif(os.name == "nt", reason="links and FIFOs")
def test_a_link_or_fifo_at_a_lock_name_is_never_followed_or_waited_on(tmp_path, monkeypatch):
    """T-157 2b: the lock file was opened with "a+b", which followed a link put at its name (an outside
    file created or kept open) and waited on a FIFO; now the name itself is removed and a lock of its own made."""
    monkeypatch.setenv("DEVROSTER_HOME", str(tmp_path / "app"))
    base = cli_home.app_home() / "cli" / "gemini-run"
    (base / ("a" * 16)).mkdir(parents=True)
    outside = tmp_path / "outside.txt"
    (base / ("a" * 16 + ".lock")).symlink_to(outside)  # beside a leftover folder: a link to a file not there yet
    os.mkfifo(base / ("f" * 16 + ".lock"))  # a lock-only leftover that is a FIFO
    old = __import__("time").time() - cli_home.RUN_LEFTOVER_SECONDS - 60
    for name in ("a" * 16, "a" * 16 + ".lock", "f" * 16 + ".lock"):
        os.utime(base / name, (old, old), follow_symlinks=False)
    with cli_home.run_folder("gemini-run") as running:
        pass
    assert not outside.exists()  # nothing created through the link
    assert not os.path.lexists(base / ("a" * 16 + ".lock")) and not (base / ("a" * 16)).exists()
    assert not os.path.lexists(base / ("f" * 16 + ".lock"))
    assert not running.exists() and sorted(p.name for p in base.iterdir()) == []
    lock = tmp_path / "x" / "run.lock"
    lock.parent.mkdir()
    lock.symlink_to(outside)
    with pytest.raises(OSError), cli_home.locked(tmp_path / "x" / "run", plain=True):
        pass
    assert not outside.exists()
    lock.unlink()
    os.mkfifo(lock)
    with pytest.raises(OSError), cli_home.locked(tmp_path / "x" / "run", plain=True):  # not waited on
        pass


def test_the_sweep_never_stops_a_call(tmp_path, monkeypatch):
    base = tmp_path / "runs"
    base.mkdir()
    (base / ("c" * 16)).mkdir()

    def unreadable(path):
        raise OSError("denied")

    monkeypatch.setattr(cli_home.os, "scandir", unreadable)
    cli_home._sweep(base)  # a folder it cannot list: nothing happens
    monkeypatch.undo()

    class Gone:
        name, path = "d" * 16, str(base / ("d" * 16))

        def stat(self, follow_symlinks=True):
            raise OSError("gone")

    monkeypatch.setattr(cli_home.os, "scandir", lambda path: [Gone()])
    cli_home._sweep(base)  # an entry removed meanwhile: skipped
    assert (base / ("c" * 16)).is_dir()


@pytest.mark.skipif(os.name == "nt", reason="links and modes")
def test_a_cli_home_made_a_link_never_narrows_the_folder_it_points_at(tmp_path, monkeypatch):
    """T-157 1-5: chmod followed the link; the home is narrowed through a handle, a link left as is."""
    monkeypatch.setenv("DEVROSTER_HOME", str(tmp_path / "app"))
    homes = cli_home.cli_homes()
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir(mode=0o755)
    os.chmod(elsewhere, 0o755)
    first = next(iter(homes.values()))
    first.parent.mkdir(parents=True, exist_ok=True)
    os.symlink(elsewhere, first, target_is_directory=True)
    cli_home.isolation_variables()
    assert (os.stat(elsewhere).st_mode & 0o777) == 0o755
    others = [p for p in homes.values() if p != first and not p.is_symlink()]
    assert others and all((os.stat(p).st_mode & 0o777) == 0o700 for p in others)


@pytest.mark.skipif(os.name == "nt", reason="links and modes")
@pytest.mark.parametrize("kind", ["symlink", "hardlink", "loose"])
def test_the_settings_file_is_made_new_never_changed_through_what_is_at_its_name(tmp_path, monkeypatch, kind):
    monkeypatch.setenv("DEVROSTER_HOME", str(tmp_path / "app"))
    path = cli_home.claude_settings_file(tmp_path / "project")
    text = path.read_text(encoding="utf-8")
    outside = tmp_path / "outside.json"
    outside.write_text(text if kind != "symlink" else "{}", encoding="utf-8")
    os.chmod(outside, 0o644)
    path.unlink()
    if kind == "symlink":
        os.symlink(outside, path)
    elif kind == "hardlink":
        os.link(outside, path)  # same text: only the shared inode says it is not ours
    else:
        path.write_text(text, encoding="utf-8")
        os.chmod(path, 0o644)
    assert cli_home.claude_settings_file(tmp_path / "project") == path
    info = os.lstat(path)
    assert info.st_nlink == 1 and (info.st_mode & 0o777) == 0o600 and not path.is_symlink()
    if kind != "loose":
        assert (os.stat(outside).st_mode & 0o777) == 0o644
