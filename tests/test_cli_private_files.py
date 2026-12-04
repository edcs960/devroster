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
