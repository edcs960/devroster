"""Write, remove, copy and read one file under a base folder without ever following a link on the
way (T-154).

A role (or a preview service, a recording hook, a process that left its group) may write in a
worktree while DevRoster writes there too, so a folder checked a moment ago can be a symbolic link
by the time it is used. POSIX walks with ``dir_fd`` and ``O_NOFOLLOW``, as ``safe_remove`` does: a
parent swapped for a link is never entered. A file is written to a new temporary name in the same
folder and renamed over the target, so a target that is a link (or a hard link) is replaced itself
and what it points at is left alone. Windows has neither, so every parent is checked first (links
and junctions) and the short gap that leaves is accepted: Windows runs no isolation at all, so code
there can already write anywhere.
"""

import os
import secrets
import shutil
import stat
import sys
import tempfile
from pathlib import Path

from agent_dev.core.io import replace_file

_POSIX = sys.platform != "win32"
# Never fall back to following links: on a POSIX system without these flags every call is refused
# (``_flags``), while importing still works so the servers that do not write here start as usual.
_NOFOLLOW = getattr(os, "O_NOFOLLOW", None)
_OPEN_DIRECTORY = getattr(os, "O_DIRECTORY", None)
_NONBLOCK = getattr(os, "O_NONBLOCK", None)
# Opens a folder that may be searched but not listed (x without r), as git and a path walk do.
# macOS has O_SEARCH, but a Python built with an older SDK does not name it (GitHub's 3.11): O_EXEC | O_DIRECTORY.
_SEARCH = getattr(os, "O_PATH", None) or getattr(os, "O_SEARCH", None) or (0x40100000 if sys.platform == "darwin" else None)


def _flags() -> tuple[int, int, int]:
    """(folder, existing file, new file) open flags, all without following a link."""
    if _NOFOLLOW is None or _OPEN_DIRECTORY is None or _NONBLOCK is None:
        raise OSError("this system cannot open files without following links")
    return (os.O_RDONLY | _OPEN_DIRECTORY | _NOFOLLOW, os.O_RDONLY | _NOFOLLOW | _NONBLOCK,
            os.O_WRONLY | os.O_CREAT | os.O_EXCL | _NOFOLLOW)  # fmt: skip


def is_link(path):
    """A symlink or a Windows junction: removing it must never touch what it points to."""
    try:
        info = os.lstat(path)
    except OSError:
        return False
    reparse = getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400)
    return stat.S_ISLNK(info.st_mode) or bool(getattr(info, "st_file_attributes", 0) & reparse)


class LinkInPath(OSError):
    """A folder on the way is a symbolic link (or junction): never gone through."""


def _parts(relative) -> tuple[str, ...]:
    path = Path(relative)
    parts = path.parts
    if not parts or ".." in parts or path.is_absolute() or path.drive or path.root:
        raise OSError(f"not inside: {relative}")
    return parts


def _folder(base, parts, create: bool) -> int:
    """A descriptor of ``base/parts`` reached without following a link; missing folders are made
    when ``create`` (FileNotFoundError otherwise)."""
    directory = _flags()[0]
    fd = os.open(base, directory)
    try:
        for part in parts:
            try:
                child = os.open(part, directory, dir_fd=fd)
            except FileNotFoundError:
                if not create:
                    raise
                try:
                    os.mkdir(part, 0o777, dir_fd=fd)
                except FileExistsError:
                    pass  # made meanwhile: opened below without following it
                child = os.open(part, directory, dir_fd=fd)
            except OSError as error:
                # A link there (ELOOP; macOS says ENOTDIR) is refused as LinkInPath. A file where
                # a folder was listed is a path that is not there, as Path.is_file said before.
                try:
                    kind = os.stat(part, dir_fd=fd, follow_symlinks=False).st_mode
                except FileNotFoundError:
                    raise FileNotFoundError(part) from None
                except PermissionError:
                    if create:
                        raise
                    # This folder cannot be searched: nothing in it is there for a read.
                    raise FileNotFoundError(part) from None
                if stat.S_ISLNK(kind):
                    raise LinkInPath(f"goes through a link: {part}") from error
                if not create and not stat.S_ISDIR(kind):
                    raise FileNotFoundError(part) from None
                if create or not isinstance(error, PermissionError):
                    raise
                child = _search_only(part, fd)
            os.close(fd)
            fd = child
        return fd
    except BaseException:
        os.close(fd)
        raise


def _search_only(part, fd) -> int:
    """Open the folder ``part`` that may not be listed (x without r: git and a path walk still
    read what is in it, so it is read here too, T-156 review P2-3); one that cannot be searched
    either has nothing there for a read, as Path.is_file said before."""
    if _SEARCH is None:
        if os.access(part, os.X_OK, dir_fd=fd, follow_symlinks=False):
            raise PermissionError(f"cannot open a folder that may be searched: {part}")
        raise FileNotFoundError(part)
    try:
        return os.open(part, _SEARCH | _flags()[0], dir_fd=fd)
    except PermissionError:
        raise FileNotFoundError(part) from None
    except OSError as error:
        # Swapped since the first open (T-157 1-11): a link there (macOS says ENOTDIR) is refused
        # as _folder refuses it, a file is a path that is not there; every way out raises.
        try:
            kind = os.stat(part, dir_fd=fd, follow_symlinks=False).st_mode
        except OSError:
            raise FileNotFoundError(part) from None
        if stat.S_ISLNK(kind):
            raise LinkInPath(f"goes through a link: {part}") from error
        if not stat.S_ISDIR(kind):
            raise FileNotFoundError(part) from None
        raise


def _windows_path(base, parts) -> Path:
    path = Path(base)
    for part in parts[:-1]:
        path = path / part
        if is_link(path):
            raise LinkInPath(f"goes through a link: {Path(*parts)}")
    return Path(base, *parts)


def link_on_way(base, relative) -> str | None:
    """The first folder or file of ``relative`` under ``base`` that is a symbolic link (or a Windows
    junction), as a POSIX path from ``base``; None when there is none up to where the path ends.
    For a user's own sync where checking first is enough (T-157); a write a role may race goes
    through ``write``/``unlink``, which never go through a link at all."""
    path, walked = Path(base), []
    for part in _parts(relative):
        path, walked = path / part, [*walked, part]
        if is_link(path):
            return "/".join(walked)
        if not os.path.lexists(path):
            return None
    return None


def write(base, relative, data: bytes, mode: int | None = None) -> None:
    """Write ``data`` to ``base/relative`` (folders made as needed). ``mode`` None keeps the
    permission bits of an existing regular file; a new file gets the process umask, as a plain
    write would. A target that is a link is replaced by the file; a folder there is refused."""
    parts = _parts(relative)
    if not _POSIX:
        path = _windows_path(base, parts)
        path.parent.mkdir(parents=True, exist_ok=True)
        if mode is None and path.is_file() and not is_link(path):
            mode = stat.S_IMODE(path.lstat().st_mode)
        handle, temporary = tempfile.mkstemp(dir=path.parent, prefix=".devroster-write-")
        read_only = None
        try:
            with os.fdopen(handle, "wb") as stream:
                stream.write(data)
            if mode is not None:
                os.chmod(temporary, mode)
            if path.is_file() and not is_link(path) and not path.stat().st_mode & stat.S_IWRITE:
                read_only = stat.S_IMODE(path.stat().st_mode)
                os.chmod(path, stat.S_IWRITE)  # Windows cannot replace a read-only file (as safe_remove)
            replace_file(temporary, path)
        except BaseException:
            _discard(temporary)  # the first error is the one raised
            if read_only is not None:
                _keep_mode(path, read_only)  # not replaced: left read-only as it was
            raise
        return
    folder = _folder(base, parts[:-1], create=True)
    name = parts[-1]
    try:
        if mode is None:
            try:
                info = os.stat(name, dir_fd=folder, follow_symlinks=False)
                mode = stat.S_IMODE(info.st_mode) if stat.S_ISREG(info.st_mode) else None
            except FileNotFoundError:
                pass
        temporary = f".devroster-write-{secrets.token_hex(8)}"
        handle = os.open(temporary, _flags()[2], 0o666, dir_fd=folder)  # the umask applies to a new file
        try:
            with os.fdopen(handle, "wb") as stream:
                stream.write(data)
                stream.flush()
                if mode is not None:
                    os.chmod(stream.fileno(), mode)  # by descriptor: never a path that could move
            os.rename(temporary, name, src_dir_fd=folder, dst_dir_fd=folder)  # replaces on POSIX
        except BaseException:
            try:
                os.unlink(temporary, dir_fd=folder)
            except FileNotFoundError:
                pass
            raise
    finally:
        os.close(folder)


def _keep_mode(path, mode: int) -> None:
    try:
        os.chmod(path, mode)
    except OSError:
        pass


def _discard(temporary) -> None:
    """Remove a temporary file a failed write left (made writable first: Windows cannot remove a
    read-only file), never hiding the error that failed the write."""
    try:
        os.chmod(temporary, stat.S_IWRITE)
        os.unlink(temporary)
    except OSError:
        pass


class NotPlainFile(OSError):
    """The name holds a link, a FIFO, a device or a file hard-linked elsewhere: never added to."""


def append(base, relative, data: bytes) -> None:
    """Add ``data`` at the end of ``base/relative`` (folders and file made as needed) in one
    ``O_APPEND`` write, so two callers never lose each other's lines; never through a link on the
    way or at the name, never into a FIFO or device (never waited on) or a file hard-linked
    elsewhere (NotPlainFile)."""
    parts = _parts(relative)
    if not _POSIX:
        path = _windows_path(base, parts)
        path.parent.mkdir(parents=True, exist_ok=True)
        if is_link(path) or (path.exists() and (not path.is_file() or path.stat().st_nlink > 1)):
            raise NotPlainFile(f"not a plain file: {relative}")
        with open(path, "ab") as stream:
            stream.write(data)
        return
    folder = _folder(base, parts[:-1], create=True)
    try:
        flags = os.O_WRONLY | os.O_APPEND | os.O_CREAT | (_flags()[1] & ~os.O_RDONLY)  # no link, no wait
        try:
            handle = os.open(parts[-1], flags, 0o666, dir_fd=folder)
        except OSError as error:  # a link (ELOOP), or a FIFO nobody reads (ENXIO)
            raise NotPlainFile(f"not a plain file: {relative}") from error
        with os.fdopen(handle, "ab") as stream:
            info = os.fstat(stream.fileno())
            if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
                raise NotPlainFile(f"not a plain file: {relative}")
            stream.write(data)
    finally:
        os.close(folder)


def unlink(base, relative) -> None:
    """Remove the file or link at ``base/relative`` (never a folder, never through a link on the
    way); a missing one is fine."""
    parts = _parts(relative)
    if not _POSIX:
        path = _windows_path(base, parts)
        if is_link(path) or path.is_file():
            path.unlink(missing_ok=True)
        return
    try:
        folder = _folder(base, parts[:-1], create=False)
    except FileNotFoundError:
        return
    try:
        info = os.stat(parts[-1], dir_fd=folder, follow_symlinks=False)
        if not stat.S_ISDIR(info.st_mode):
            os.unlink(parts[-1], dir_fd=folder)
    except FileNotFoundError:
        pass
    finally:
        os.close(folder)


def _open_regular(base, parts):
    """(binary file, status) of a regular file at ``base/parts``, or None (missing, a link, a FIFO,
    a folder, a socket). A parent that is a link raises OSError."""
    try:
        folder = _folder(base, parts[:-1], create=False)
    except FileNotFoundError:
        return None
    try:
        return _open_leaf(folder, parts[-1])
    finally:
        os.close(folder)


def _open_leaf(folder, name):
    """(binary file, status) of the regular file ``name`` in the open ``folder``, or None."""
    try:
        handle = os.open(name, _flags()[1], dir_fd=folder)
    except FileNotFoundError:
        return None
    except OSError:
        # A link (ELOOP), a socket (EOPNOTSUPP / ENXIO), ...: judged again by what is there.
        try:
            info = os.stat(name, dir_fd=folder, follow_symlinks=False)
        except (FileNotFoundError, PermissionError):
            return None  # PermissionError: the folder may be listed but not searched
        if stat.S_ISREG(info.st_mode):
            raise
        return None
    try:
        info = os.fstat(handle)
    except BaseException:
        os.close(handle)
        raise
    if not stat.S_ISREG(info.st_mode):
        os.close(handle)
        return None
    return os.fdopen(handle, "rb"), info


def open_regular(base, relative):
    """(binary file, status) of the regular file at ``base/relative``, opened without following a
    link on the way; None when it is missing or anything else. A parent that is a link raises
    OSError. The caller closes the file."""
    parts = _parts(relative)
    if not _POSIX:
        path = _windows_path(base, parts)
        if is_link(path) or not path.is_file():
            return None
        stream = open(path, "rb")  # noqa: SIM115 - returned to the caller, who closes it
        return stream, path.stat()  # by name: Windows marks .exe/.bat/.cmd executable from it
    return _open_regular(base, parts)


class Reader:
    """``open_regular`` for many files under one base, keeping the last folder open: files of one
    folder in a row (a sorted listing) walk the folders once (T-156). Use as a context manager."""

    def __init__(self, base):
        self.base = base
        self._parts: tuple[str, ...] | None = None
        self._folder: int | None = None

    def __enter__(self):
        return self

    def __exit__(self, *_exception):
        self._drop()

    def _drop(self):
        if self._folder is not None:
            os.close(self._folder)
        self._folder, self._parts = None, None

    def _enter(self, parts) -> bool:
        if parts[:-1] != self._parts:
            self._drop()
            try:
                self._folder = _folder(self.base, parts[:-1], create=False)
            except FileNotFoundError:
                return False
            self._parts = parts[:-1]
        return True

    def open_regular(self, relative):
        if not _POSIX:
            return open_regular(self.base, relative)
        parts = _parts(relative)
        if not self._enter(parts):
            return None
        assert self._folder is not None
        return _open_leaf(self._folder, parts[-1])

    def regular_status(self, relative):
        """The status of the regular file at ``relative`` (not opened, never through a link), or
        None when it is not one."""
        if not _POSIX:
            path = _windows_path(self.base, _parts(relative))
            return path.stat() if path.is_file() and not is_link(path) else None
        parts = _parts(relative)
        if not self._enter(parts):
            return None
        assert self._folder is not None
        try:
            info = os.stat(parts[-1], dir_fd=self._folder, follow_symlinks=False)
        except (FileNotFoundError, PermissionError):
            return None  # PermissionError: the folder may be listed but not searched
        return info if stat.S_ISREG(info.st_mode) else None


def copy_regular(base, relative, target) -> bool:
    """Copy the regular file at ``base/relative`` to ``target`` (a place no role writes), with its
    permission bits and times; False when there is none there (missing or not a regular file).
    Streams, so any size is copied as ``shutil.copy2`` did."""
    parts = _parts(relative)
    target = Path(target)
    if not _POSIX:
        source = _windows_path(base, parts)
        if is_link(source) or not source.is_file():
            return False
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(source, target)
        return True
    found = _open_regular(base, parts)
    if found is None:
        return False
    stream, info = found
    with stream:  # closed even when the copy fails
        target.parent.mkdir(parents=True, exist_ok=True)
        with open(target, "wb") as copy:
            shutil.copyfileobj(stream, copy)
    os.chmod(target, stat.S_IMODE(info.st_mode))
    os.utime(target, ns=(info.st_atime_ns, info.st_mtime_ns))
    return True


def read_regular(base, relative, limit: int) -> bytes | None:
    """The bytes of the regular file at ``base/relative`` (at most ``limit``, more raises
    OSError); None when it is missing or anything else. A parent that is a link raises OSError."""
    parts = _parts(relative)
    if not _POSIX:
        path = _windows_path(base, parts)
        if is_link(path) or not path.is_file():
            return None
        if path.stat().st_size > limit:
            raise OSError(f"too large: {relative}")
        return path.read_bytes()
    found = _open_regular(base, parts)
    if found is None:
        return None
    stream, info = found
    with stream:
        if info.st_size > limit:
            raise OSError(f"too large: {relative}")
        data = stream.read(limit + 1)
    if len(data) > limit:
        raise OSError(f"too large: {relative}")
    return data
