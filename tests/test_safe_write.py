"""T-154: writing and reading one file under a folder never follows a link on the way."""

import os
import stat
import sys

import pytest

from agent_dev.adapters import safe_write

posix = pytest.mark.skipif(sys.platform == "win32", reason="symbolic links need extra rights on Windows")


def leftovers(folder):
    return [p.name for p in folder.rglob(".devroster-write-*")]


def test_writes_make_folders_keep_the_mode_and_leave_no_temporary_file(tmp_path):
    safe_write.write(tmp_path, "a/b/c.txt", b"one")
    target = tmp_path / "a/b/c.txt"
    assert target.read_bytes() == b"one" and leftovers(tmp_path) == []
    if os.name != "nt":
        umask = os.umask(0o022)
        os.umask(umask)
        assert stat.S_IMODE(target.stat().st_mode) == 0o666 & ~umask  # as a plain write would
        target.chmod(0o755)
        safe_write.write(tmp_path, "a/b/c.txt", b"two")
        assert target.read_bytes() == b"two" and stat.S_IMODE(target.stat().st_mode) == 0o755
        safe_write.write(tmp_path, "a/b/c.txt", b"three", 0o600)
        assert stat.S_IMODE(target.stat().st_mode) == 0o600


@pytest.mark.parametrize("relative", ["../x", "/abs", "", "a/../../x"])
def test_a_path_outside_is_refused(tmp_path, relative):
    with pytest.raises(OSError):
        safe_write.write(tmp_path / "base", relative, b"x")


@posix
def test_a_parent_that_is_a_link_is_never_written_through(tmp_path):
    base, outside = tmp_path / "base", tmp_path / "outside"
    base.mkdir()
    outside.mkdir()
    (outside / "c.txt").write_bytes(b"outside")
    (base / "a").symlink_to(outside, target_is_directory=True)
    with pytest.raises(OSError):
        safe_write.write(base, "a/c.txt", b"x")
    with pytest.raises(OSError):
        safe_write.write(base, "a/new/c.txt", b"x")
    assert (outside / "c.txt").read_bytes() == b"outside" and not (outside / "new").exists()
    with pytest.raises(OSError):
        safe_write.read_regular(base, "a/c.txt", 100)
    with pytest.raises(OSError):
        safe_write.copy_regular(base, "a/c.txt", tmp_path / "copy")
    with pytest.raises(OSError):
        safe_write.unlink(base, "a/c.txt")
    assert (outside / "c.txt").read_bytes() == b"outside"


@posix
def test_a_target_that_is_a_link_is_replaced_not_written_through(tmp_path):
    base, victim = tmp_path / "base", tmp_path / "victim.txt"
    base.mkdir()
    victim.write_bytes(b"victim")
    (base / "c.txt").symlink_to(victim)
    safe_write.write(base, "c.txt", b"mine")
    assert victim.read_bytes() == b"victim"
    assert not (base / "c.txt").is_symlink() and (base / "c.txt").read_bytes() == b"mine"


def test_a_folder_in_the_way_is_refused_and_nothing_is_left(tmp_path):
    (tmp_path / "c.txt").mkdir()
    with pytest.raises(OSError):
        safe_write.write(tmp_path, "c.txt", b"x")
    assert leftovers(tmp_path) == []


@posix
def test_reading_returns_regular_files_only_and_never_waits_on_a_fifo(tmp_path):
    (tmp_path / "file").write_bytes(b"data")
    (tmp_path / "link").symlink_to(tmp_path / "file")
    os.mkfifo(tmp_path / "fifo")
    (tmp_path / "folder").mkdir()
    assert safe_write.read_regular(tmp_path, "file", 100) == b"data"
    for name in ("link", "fifo", "folder", "missing", "none/x"):
        assert safe_write.read_regular(tmp_path, name, 100) is None, name
        assert not safe_write.copy_regular(tmp_path, name, tmp_path / "copy" / name), name
    with pytest.raises(OSError):
        safe_write.read_regular(tmp_path, "file", 2)
    (tmp_path / "file").chmod(0o640)
    assert safe_write.copy_regular(tmp_path, "file", tmp_path / "copy" / "file")
    copied = tmp_path / "copy" / "file"
    assert copied.read_bytes() == b"data" and stat.S_IMODE(copied.stat().st_mode) == 0o640
    assert copied.stat().st_mtime_ns == (tmp_path / "file").stat().st_mtime_ns


@posix
def test_a_hard_link_or_a_broken_link_at_the_target_is_replaced(tmp_path):
    base, victim = tmp_path / "base", tmp_path / "victim.txt"
    base.mkdir()
    victim.write_bytes(b"victim")
    os.link(victim, base / "hard.txt")
    (base / "broken.txt").symlink_to(tmp_path / "nowhere")
    safe_write.write(base, "hard.txt", b"mine")
    safe_write.write(base, "broken.txt", b"mine")
    assert victim.read_bytes() == b"victim" and not (tmp_path / "nowhere").exists()
    assert (base / "hard.txt").read_bytes() == b"mine" and not (base / "broken.txt").is_symlink()


@posix
def test_unlink_removes_files_and_links_but_never_a_folder(tmp_path):
    (tmp_path / "f").write_bytes(b"x")
    (tmp_path / "l").symlink_to(tmp_path / "f")
    (tmp_path / "d").mkdir()
    (tmp_path / "d" / "keep").write_bytes(b"k")
    for name in ("l", "f", "d", "missing", "none/x"):
        safe_write.unlink(tmp_path, name)
    assert not (tmp_path / "f").exists() and not (tmp_path / "l").is_symlink()
    assert (tmp_path / "d" / "keep").read_bytes() == b"k"


def test_a_new_file_follows_the_umask(tmp_path):
    if os.name == "nt":
        pytest.skip("POSIX permission bits")
    for umask, expected in ((0o077, 0o600), (0o002, 0o664)):
        previous = os.umask(umask)
        try:
            safe_write.write(tmp_path, f"new-{umask}.txt", b"x")
        finally:
            os.umask(previous)
        assert stat.S_IMODE((tmp_path / f"new-{umask}.txt").stat().st_mode) == expected



@posix
def test_posix_always_takes_the_descriptor_walk(tmp_path, monkeypatch):
    """The walk by folder descriptor is what keeps a link out; the path check is only Windows'.
    (``os.replace`` is never in ``os.supports_dir_fd``, so it cannot decide this.)"""

    def refuse(*_arguments):
        raise AssertionError("the path check ran on POSIX")

    monkeypatch.setattr(safe_write, "_windows_path", refuse)
    safe_write.write(tmp_path, "a/b.txt", b"x")
    assert safe_write.read_regular(tmp_path, "a/b.txt", 10) == b"x"
    assert safe_write.copy_regular(tmp_path, "a/b.txt", tmp_path / "copy")
    safe_write.unlink(tmp_path, "a/b.txt")


@posix
def test_a_failed_copy_leaves_no_descriptor_open(tmp_path):
    (tmp_path / "file").write_bytes(b"data")
    (tmp_path / "blocked").write_bytes(b"a file where the copy folder should be")
    before = len(os.listdir("/dev/fd"))
    for _ in range(20):
        with pytest.raises(OSError):
            safe_write.copy_regular(tmp_path, "file", tmp_path / "blocked" / "copy")
    assert len(os.listdir("/dev/fd")) <= before


@posix
def test_a_system_without_no_follow_flags_is_refused_not_followed(tmp_path, monkeypatch):
    monkeypatch.setattr(safe_write, "_OPEN_DIRECTORY", None)
    for call in (lambda: safe_write.write(tmp_path, "a.txt", b"x"), lambda: safe_write.unlink(tmp_path, "a.txt"),
                 lambda: safe_write.read_regular(tmp_path, "a.txt", 1)):  # fmt: skip
        with pytest.raises(OSError):
            call()
    assert not (tmp_path / "a.txt").exists()


@posix
def test_the_reader_opens_and_stats_regular_files_only_and_refuses_links_on_the_way(tmp_path):
    """T-156: Reader keeps one folder open between files; links on the way raise LinkInPath, a
    link or FIFO at the end is not a file, a folder replaced by a file is not there."""
    (tmp_path / "a").mkdir()
    (tmp_path / "a" / "f").write_bytes(b"one")
    (tmp_path / "a" / "g").write_bytes(b"two")
    (tmp_path / "a" / "l").symlink_to(tmp_path / "a" / "f")
    os.mkfifo(tmp_path / "a" / "p")
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "f").write_bytes(b"outside")
    (tmp_path / "linked").symlink_to(outside, target_is_directory=True)
    (tmp_path / "file").write_bytes(b"x")
    with safe_write.Reader(tmp_path) as reader:
        stream, info = reader.open_regular("a/f")
        with stream:
            assert stream.read() == b"one" and stat.S_ISREG(info.st_mode)
        assert reader.regular_status("a/g").st_size == 3
        assert reader.open_regular("a/l") is None and reader.regular_status("a/l") is None
        assert reader.open_regular("a/p") is None and reader.regular_status("a/p") is None
        assert reader.open_regular("file/x") is None and reader.regular_status("missing/x") is None
        for call in (reader.open_regular, reader.regular_status):
            with pytest.raises(safe_write.LinkInPath):
                call("linked/f")



@pytest.mark.skipif(sys.platform == "win32", reason="POSIX folder permissions")
@pytest.mark.parametrize("search_flag", ["system", "missing"])
@pytest.mark.parametrize("mode", [0, 0o111, 0o600])
def test_reading_through_a_folder_that_cannot_be_listed_or_searched(tmp_path, monkeypatch, search_flag, mode):
    """T-156 review P2-3: x without r is read through (or refused where it cannot be opened);
    a folder that cannot be searched has nothing in it for a read."""
    if os.geteuid() == 0:
        pytest.skip("root enters anything")
    if search_flag == "missing":
        monkeypatch.setattr(safe_write, "_SEARCH", None)
    (tmp_path / "d" / "e").mkdir(parents=True)
    (tmp_path / "d" / "e" / "f.txt").write_bytes(b"inside")
    (tmp_path / "d").chmod(mode)
    try:
        if not mode & 0o100:
            assert safe_write.open_regular(tmp_path, "d/e/f.txt") is None
        elif search_flag == "missing":
            with pytest.raises(PermissionError):
                safe_write.open_regular(tmp_path, "d/e/f.txt")
        else:
            found = safe_write.open_regular(tmp_path, "d/e/f.txt")
            assert found is not None
            with found[0] as stream:
                assert stream.read() == b"inside"
    finally:
        (tmp_path / "d").chmod(0o755)


@pytest.mark.skipif(sys.platform == "win32" or safe_write._SEARCH is None, reason="O_SEARCH folders")
@pytest.mark.parametrize("swap", ["link", "file"])
def test_a_search_only_folder_swapped_before_it_is_opened_is_never_entered(tmp_path, monkeypatch, swap):
    """T-157 1-11: the folder that may only be searched became a link (or a file) between the first
    open and the search-only one; the error came out raw (macOS: NotADirectoryError) instead of
    being judged: a link is refused, a file is a path that is not there."""
    if os.geteuid() == 0:
        pytest.skip("root enters anything")
    (tmp_path / "d").mkdir()
    (tmp_path / "d" / "b.txt").write_bytes(b"inside")
    (tmp_path / "d").chmod(0o111)
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "b.txt").write_bytes(b"OUTSIDE")
    real_open, swapped = os.open, []

    def swap_then_open(path, flags, *args, **kwargs):
        if path == "d" and flags & safe_write._SEARCH == safe_write._SEARCH and not swapped:  # the search-only open
            swapped.append(path)
            os.rename(tmp_path / "d", tmp_path / "d.old")
            if swap == "link":
                os.symlink(outside, tmp_path / "d", target_is_directory=True)
            else:
                (tmp_path / "d").write_bytes(b"")
        return real_open(path, flags, *args, **kwargs)

    monkeypatch.setattr(safe_write.os, "open", swap_then_open)
    try:
        if swap == "link":
            with pytest.raises(safe_write.LinkInPath):
                safe_write.open_regular(tmp_path, "d/b.txt")
        else:
            assert safe_write.open_regular(tmp_path, "d/b.txt") is None
    finally:
        monkeypatch.undo()
        (tmp_path / "d.old").chmod(0o755)
    assert swapped


def test_a_failed_windows_overwrite_of_a_read_only_file_leaves_no_temporary_file(tmp_path, monkeypatch):
    """T-157 1-8b: on Windows a read-only temporary file could not be removed after the replace
    failed, and that cleanup error hid the first one."""
    import errno
    import stat as stat_module

    from agent_dev.adapters import safe_write

    (tmp_path / "keep.txt").write_bytes(b"old")
    calls = []
    real_chmod, real_unlink = os.chmod, os.unlink

    def chmod(path, mode, *args, **kwargs):
        calls.append(("chmod", os.path.basename(str(path)), mode))
        return real_chmod(path, mode, *args, **kwargs)

    def unlink(path, *args, **kwargs):
        calls.append(("unlink", os.path.basename(str(path))))
        return real_unlink(path, *args, **kwargs)

    def refuse(_source, _target):
        raise PermissionError(errno.EACCES, "read-only target")

    monkeypatch.setattr(safe_write, "_POSIX", False)
    monkeypatch.setattr(safe_write, "replace_file", refuse)
    monkeypatch.setattr(os, "chmod", chmod)
    monkeypatch.setattr(os, "unlink", unlink)
    with pytest.raises(PermissionError, match="read-only target"):
        safe_write.write(tmp_path, "keep.txt", b"new", 0o444)
    monkeypatch.undo()
    assert sorted(p.name for p in tmp_path.iterdir()) == ["keep.txt"]
    temporary = next(name for kind, name, *_ in calls if kind == "unlink")
    order = [(kind, rest[0] if rest else None) for kind, name, *rest in calls if name == temporary]
    assert order.index(("chmod", stat_module.S_IWRITE)) < order.index(("unlink", None))


def test_a_windows_overwrite_of_a_read_only_file_replaces_it_or_leaves_it_read_only(tmp_path, monkeypatch):
    """T-157 1-8b: Windows refuses to replace a read-only file; the write lifts it first, and puts
    it back when the replace fails anyway."""
    import errno
    import stat as stat_module

    from agent_dev.adapters import safe_write

    target = tmp_path / "keep.txt"
    target.write_bytes(b"old")
    os.chmod(target, 0o444)
    real_replace, fail = safe_write.replace_file, []

    def windows_replace(source, destination):
        if not os.stat(destination).st_mode & stat_module.S_IWRITE or fail:
            raise PermissionError(errno.EACCES, "read-only target")
        return real_replace(source, destination)

    monkeypatch.setattr(safe_write, "_POSIX", False)
    monkeypatch.setattr(safe_write, "replace_file", windows_replace)
    safe_write.write(tmp_path, "keep.txt", b"new")
    assert target.read_bytes() == b"new" and sorted(p.name for p in tmp_path.iterdir()) == ["keep.txt"]
    os.chmod(target, 0o444)
    fail.append(True)
    with pytest.raises(PermissionError):
        safe_write.write(tmp_path, "keep.txt", b"newer")
    monkeypatch.undo()
    assert target.read_bytes() == b"new" and not os.stat(target).st_mode & stat_module.S_IWRITE
    os.chmod(target, 0o644)
