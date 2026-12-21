"""T-206: a worktree file that also has a name outside the worktrees stops an isolated run."""

import os
import subprocess
import sys

import pytest

from agent_dev.adapters import hard_links as H

pytestmark = pytest.mark.skipif(sys.platform == "win32", reason="no isolation on Windows")


@pytest.fixture
def place(tmp_path):
    worktree, outside = tmp_path / "worktree", tmp_path / "outside"
    for folder in (worktree / "pkg", outside):
        folder.mkdir(parents=True)
    (outside / "original").write_text("ORIGINAL", encoding="utf-8")
    return worktree, outside


def problem(*worktrees, **more):
    return H.problem([str(w) for w in worktrees], pause=lambda _: None, **more)


def test_a_file_with_a_name_outside_is_a_problem(place):
    worktree, outside = place
    (worktree / "pkg" / "own").write_text("own", encoding="utf-8")
    assert problem(worktree) == ""
    os.link(outside / "original", worktree / "pkg" / "linked")
    why = problem(worktree)
    assert "파일 1개" in why
    (outside / "second").write_text("2", encoding="utf-8")
    os.link(outside / "second", worktree / "again")
    assert "파일 2개" in problem(worktree)


def test_a_file_named_twice_inside_and_once_outside_is_a_problem(place):
    worktree, outside = place
    os.link(outside / "original", worktree / "one")
    os.link(outside / "original", worktree / "two")
    assert problem(worktree)


def test_links_only_inside_the_worktrees_are_fine(place, tmp_path):
    worktree, _ = place
    (worktree / "deps").write_text("built", encoding="utf-8")
    os.link(worktree / "deps", worktree / "pkg" / "deps")  # what Cargo does in target/
    other = tmp_path / "other"
    other.mkdir()
    os.link(worktree / "deps", other / "deps")
    assert problem(worktree, other) == ""
    assert problem(worktree)  # the second worktree not opened: its name is outside


def test_nested_worktrees_do_not_count_a_name_twice(place):
    worktree, outside = place
    os.link(outside / "original", worktree / "pkg" / "linked")
    assert "파일 1개" in problem(worktree, worktree / "pkg", worktree)


def test_links_to_folders_and_files_are_not_followed(place):
    worktree, outside = place
    os.link(outside / "original", outside / "copy")
    (worktree / "folder").symlink_to(outside, target_is_directory=True)
    (worktree / "file").symlink_to(outside / "original")
    (outside / "a link").symlink_to("original")
    os.link(outside / "a link", worktree / "a link", follow_symlinks=False)  # not a file's content
    assert problem(worktree) == ""


def test_a_worktree_that_is_a_link_is_a_problem(place, tmp_path):
    """Never walked through, and never passed without a walk."""
    worktree, _ = place
    (tmp_path / "alias").symlink_to(worktree, target_is_directory=True)
    assert "읽을 수 없" in problem(tmp_path / "alias")


def test_a_link_made_while_walking_is_looked_at_again(place, monkeypatch):
    """A build linking its own files while the walk runs: the next walk counts both names."""
    worktree, _ = place
    (worktree / "pkg" / "early").write_text("x", encoding="utf-8")
    real, walks = H.walk, []

    def walk(*args):
        walks.append(1)
        found = real(*args)
        if len(walks) == 1:
            return H.Found(files={(1, 1): H.Entry(2, 1)})
        return found

    monkeypatch.setattr(H, "walk", walk)
    assert problem(worktree) == "" and len(walks) == 2


def test_the_last_walk_decides(place, monkeypatch):
    worktree, outside = place
    os.link(outside / "original", worktree / "linked")
    pauses, real, walks = [], H.walk, []
    monkeypatch.setattr(H, "walk", lambda *args: walks.append(1) or real(*args))
    assert H.problem([str(worktree)], pause=pauses.append)
    assert len(walks) == H.WALKS == 3 and len(pauses) == 2


@pytest.mark.parametrize("instead", ["nothing", "file", "link", "nothing before its stat"])
def test_a_folder_gone_while_walking_is_walked_again(place, monkeypatch, instead):
    worktree, outside = place
    (worktree / "gone").write_text("x", encoding="utf-8")
    real, done = os.scandir, []

    def scandir(where):
        listing = real(where)

        class Listing:
            def __enter__(self):
                return iter(self)

            def __exit__(self, *_):
                listing.close()

            def __iter__(self):
                for entry in listing:
                    if entry.name == "pkg" and "stat" not in instead:
                        entry.stat(follow_symlinks=False)  # kept: listed as a folder, gone when opened
                    if entry.name == "gone":
                        (worktree / "gone").unlink()
                    elif entry.name == "pkg" and entry.is_dir(follow_symlinks=False) and not done:
                        done.append(1)
                        (worktree / "pkg").rmdir()
                        if instead == "file":
                            (worktree / "pkg").write_text("x", encoding="utf-8")
                        elif instead == "link":
                            (worktree / "pkg").symlink_to(outside)
                    yield entry

        return Listing()

    monkeypatch.setattr(H.os, "scandir", scandir)
    assert H.walk([str(worktree)], lambda: None).moved
    assert problem(worktree) == ""


def test_a_folder_put_in_place_of_another_is_not_walked_as_it(place, monkeypatch):
    """The folder opened is the one listed: names elsewhere never make up for one outside."""
    worktree, outside = place
    os.link(outside / "original", worktree / "linked")
    real = os.open

    def opened(path, flags, *args, **more):
        if str(path).endswith("/pkg"):
            (worktree / "pkg").rename(worktree / "moved")
            outside.rename(worktree / "pkg") if outside.exists() else None
        return real(path, flags, *args, **more)

    monkeypatch.setattr(H.os, "open", opened)
    found = H.walk([str(worktree)], lambda: None)
    assert found.short(), "the names in the folder swapped in were counted"
    assert found.moved


@pytest.mark.parametrize("swaps", [1, H.WALKS])
def test_a_walk_a_folder_moved_in_never_passes_by_itself(place, monkeypatch, swaps):
    """Nothing short in it proves nothing: the folder put there was not read."""
    worktree, _ = place
    real, walks = H.walk, []

    def walk(*args):
        found = real(*args)
        walks.append(1)
        found.moved = len(walks) <= swaps
        return found

    monkeypatch.setattr(H, "walk", walk)
    why = problem(worktree)
    assert ("바뀌어" in why) if swaps == H.WALKS else why == "" and len(walks) == 2


@pytest.mark.skipif(getattr(os, "geteuid", lambda: 0)() == 0, reason="root reads every folder")
def test_a_folder_that_cannot_be_read_is_a_problem(place):
    worktree, _ = place
    (worktree / "pkg").chmod(0)
    try:
        why = problem(worktree)
    finally:
        (worktree / "pkg").chmod(0o700)
    assert "읽을 수 없" in why


@pytest.mark.skipif(getattr(os, "geteuid", lambda: 0)() == 0, reason="root reads every folder")
@pytest.mark.parametrize("mode, passes", [(0o000, True), (0o100, False)])
def test_another_users_folder_is_left_out_only_when_nothing_in_it_can_be_reached(place, monkeypatch, mode, passes):
    """Not listed, yet a file in it opened by its name: what it holds has to be known."""
    worktree, _ = place
    me = os.geteuid()
    monkeypatch.setattr(H.os, "geteuid", lambda: me + 1)
    (worktree / "pkg").chmod(mode)
    try:
        assert (problem(worktree) == "") is passes
    finally:
        (worktree / "pkg").chmod(0o700)


def test_a_time_passed_in_the_last_folder_is_a_problem(place):
    worktree, _ = place
    (worktree / "pkg").rmdir()
    ticks = iter([0.0, 0.0])
    assert f"{H.SECONDS}초" in problem(worktree, clock=lambda: next(ticks, H.SECONDS + 1.0))


def test_a_walk_past_its_time_is_a_problem(place):
    worktree, _ = place
    ticks = iter([0.0, *[H.SECONDS + 1.0] * 50])
    assert f"{H.SECONDS}초" in problem(worktree, clock=lambda: next(ticks))


def test_no_name_the_project_chose_is_in_the_message(place):
    """A name may hold a registered value, and each caller masks (and cuts) in its own way: the user
    finds the files with the command given."""
    worktree, outside = place
    os.link(outside / "original", worktree / "secret-value")
    counted = problem(worktree)
    (worktree / "secret-folder").mkdir(mode=0)
    try:
        unread = problem(worktree)
    finally:
        (worktree / "secret-folder").chmod(0o700)
    text = H.REFUSED.format(reason=counted)
    assert counted and "secret" not in counted + unread and str(worktree) not in counted + unread
    assert H.FIND in text and len(text) < 300  # the AI CLI's refusal keeps 300 characters of it
    found = subprocess.run(H.FIND.split(), cwd=worktree, capture_output=True, text=True, encoding="utf-8", check=True).stdout
    assert found.split() == ["./secret-value"]


def test_a_moving_folder_is_not_called_a_link_outside(place, monkeypatch):
    """A name may be in the folder that was not read: what is short then proves nothing."""
    worktree, outside = place
    os.link(outside / "original", worktree / "linked")
    real = H.walk

    def walk(*args):
        found = real(*args)
        found.moved = True
        return found

    monkeypatch.setattr(H, "walk", walk)
    why = problem(worktree)
    assert "바뀌어" in why and "파일" not in why


def test_a_worktree_that_is_gone_is_left_to_the_other_checks(tmp_path):
    assert problem(tmp_path / "none") == ""
    assert problem() == ""
