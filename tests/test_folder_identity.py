"""A held dependency folder is released only when it was made again (T-99).

Linux hands a deleted folder's inode number to the next new folder, so device and inode alone
took a reinstalled node_modules package for the same folder and never released the hold (found
by the public CI on Linux). The birth time tells them apart where Linux records one.
"""

import os
import sys
import time

import pytest

from agent_dev.adapters import ignored_watch
from agent_dev.core import file_birth


def package(tmp_path):
    source, worktree = tmp_path / "source", tmp_path / "work"
    (source / "node_modules" / "pkg").mkdir(parents=True)
    (source / "node_modules" / "pkg" / "index.js").write_text("good", encoding="utf-8")
    worktree.mkdir()
    bindings = {"source": {"worktree": str(worktree), "path": str(source)}}
    info = os.lstat(source / "node_modules" / "pkg")
    return bindings, info


def held(identity):
    return {"source": {"shared": {"node_modules/pkg": identity}, "source_states": {}}}


def still(bindings, identity):
    return ignored_watch.still_held(bindings, held(identity)).get("source", {}).get("shared", [])


def test_the_same_inode_born_again_is_a_folder_made_again(tmp_path, monkeypatch):
    """What Linux does: same device and inode, another birth time: released."""
    bindings, info = package(tmp_path)
    monkeypatch.setattr(ignored_watch, "born", lambda path, follow=True: (os.lstat(path).st_ino, 222))
    assert still(bindings, [info.st_dev, info.st_ino, 111]) == []


def test_the_same_folder_stays_held(tmp_path, monkeypatch):
    bindings, info = package(tmp_path)
    monkeypatch.setattr(ignored_watch, "born", lambda path, follow=True: (os.lstat(path).st_ino, 111))
    assert still(bindings, [info.st_dev, info.st_ino, 111]) == ["node_modules/pkg"]


def test_a_hold_recorded_without_a_birth_time_compares_device_and_inode(tmp_path, monkeypatch):
    """A hold written before birth times were recorded (or on a filesystem without one)."""
    bindings, info = package(tmp_path)
    monkeypatch.setattr(ignored_watch, "born", lambda path, follow=True: (os.lstat(path).st_ino, 111))
    assert still(bindings, [info.st_dev, info.st_ino]) == ["node_modules/pkg"]
    assert still(bindings, [info.st_dev, info.st_ino + 1]) == []


def test_no_birth_time_keeps_device_and_inode(tmp_path, monkeypatch):
    bindings, info = package(tmp_path)
    monkeypatch.setattr(ignored_watch, "born", lambda path, follow=True: None)
    assert ignored_watch._root_id(tmp_path / "source" / "node_modules" / "pkg") == [info.st_dev, info.st_ino]
    assert still(bindings, [info.st_dev, info.st_ino, 111]) == ["node_modules/pkg"]  # cannot tell: held


def test_a_birth_time_of_another_file_is_not_used(tmp_path, monkeypatch):
    """The path changed between lstat and statx: the shorter identity."""
    _, info = package(tmp_path)
    monkeypatch.setattr(ignored_watch, "born", lambda path, follow=True: (info.st_ino + 1, 5))
    assert ignored_watch._root_id(tmp_path / "source" / "node_modules" / "pkg") == [info.st_dev, info.st_ino]


def test_snapshot_entries_from_before_birth_times_are_unchanged():
    """A baseline saved by the version before compares as unchanged when only the birth time
    was added: an attempt left across an upgrade is not held for nothing."""
    same = ignored_watch._same_entry
    assert same(["d", [1, 2], False], ["d", [1, 2, 9], False])
    assert not same(["d", [1, 2, 8], False], ["d", [1, 2, 9], False])
    assert not same(["d", [1, 2], False], ["e", [1, 2, 9], False])
    assert same(None, None) and not same(None, ["d", [1, 2], False])


@pytest.mark.skipif(not sys.platform.startswith("linux"), reason="statx is Linux only")
def test_linux_tells_a_folder_made_again(tmp_path):
    """The real thing on Linux: a folder deleted and made again at the same path is another
    root identity, even when the filesystem reuses its inode number."""
    folder = tmp_path / "pkg"
    folder.mkdir()
    birth = file_birth.born(folder, follow=False)
    if birth is None:
        pytest.skip("this filesystem records no birth time")
    assert birth[0] == os.lstat(folder).st_ino
    first = ignored_watch._root_id(folder)
    folder.rmdir()
    time.sleep(0.05)  # the birth time is coarse (a jiffy): made again in another tick
    folder.mkdir()
    assert ignored_watch._root_id(folder) != first


def test_no_birth_time_off_linux(tmp_path):
    if sys.platform.startswith("linux"):
        pytest.skip("Linux")
    assert file_birth.born(tmp_path) is None


def test_a_git_refusal_compares_shared_entries_like_the_check(tmp_path, monkeypatch):
    """The Git-refusal path judges the shared part too: a baseline without birth times (saved
    by the version before) does not make every unchanged package look changed."""
    bindings, _ = package(tmp_path)
    monkeypatch.setattr(ignored_watch, "born", lambda path, follow=True: None)
    before_shared, ids, states = ignored_watch._shared_part(
        bindings["source"], tmp_path / "work", {"node_modules": "l"}, ignored_watch._Walk(0), None)  # fmt: skip
    monkeypatch.setattr(ignored_watch, "born", lambda path, follow=True: (os.lstat(path).st_ino, 7))
    old = {"links": {"node_modules": "l"}, "shared": before_shared, "source_ids": ids, "source_states": states}
    held = ignored_watch.shared_without_git(bindings, {"t0": 0, "repos": {"source": old}})
    assert "shared" not in held.get("source", {})  # only the worktree cleanup a Git refusal always holds
