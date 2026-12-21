from __future__ import annotations

import contextlib
import json
import os
import stat
import tempfile
from collections.abc import Iterator
from pathlib import Path
from typing import Any

from agent_dev.domain.errors import DomainError, ErrorCode


def contended(exc: OSError) -> bool:
    """True when a non-blocking lock attempt failed only because someone else holds the lock.

    One set for both lock waits (bounded and unbounded) so they can never disagree."""
    import errno

    return exc.errno in (errno.EAGAIN, errno.EWOULDBLOCK, errno.EACCES, errno.EDEADLK)


def _retry(attempt, timeout: float | None) -> None:
    """Retry a non-blocking lock attempt while it is contended.

    A finite ``timeout`` raises TimeoutError at the deadline (T-39 run lifecycle); None waits until
    the lock is free, backing off up to 0.5 seconds between attempts (the POSIX ``LOCK_EX`` contract)."""
    import time

    deadline = None if timeout is None else time.monotonic() + timeout
    pause = 0.02
    while True:
        try:
            attempt()
            return
        except OSError as exc:
            if not contended(exc):
                raise  # not "another process holds it"
            if deadline is not None and time.monotonic() >= deadline:
                raise TimeoutError("lock wait timed out") from None
            time.sleep(pause)
            if deadline is None:
                pause = min(pause * 2, 0.5)


@contextlib.contextmanager
def locked(path: Path, timeout: float | None = None, plain: bool = False) -> Iterator[None]:
    """Advisory cross-process file lock so read-modify-write sequences on the
    same JSON store (e.g. two Orchestrator instances) don't lose each other's
    updates. Held for the duration of the `with` block.

    ``timeout`` (seconds) bounds the wait and raises TimeoutError; None waits until the lock is
    free on every platform (Windows retries ``LK_NBLCK`` instead of ``LK_LOCK``, which gives up
    after about ten seconds).

    ``plain``: the lock file is opened without following a link and never waited on (a FIFO), and
    must be a plain file of its own (OSError otherwise), for a folder others could write (T-157)."""
    path.parent.mkdir(parents=True, exist_ok=True)
    lock_path = path.with_suffix(path.suffix + ".lock")
    with _open_lock(lock_path, plain) as lock_file:
        if os.name == "nt":
            import msvcrt

            # Windows locks a byte range; reserve the same byte for every caller.
            lock_file.seek(0, os.SEEK_END)
            if lock_file.tell() == 0:
                lock_file.write(b"\0")
                lock_file.flush()
            lock_file.seek(0)
            _retry(lambda: msvcrt.locking(lock_file.fileno(), msvcrt.LK_NBLCK, 1), timeout)
            try:
                yield
            finally:
                lock_file.seek(0)
                msvcrt.locking(lock_file.fileno(), msvcrt.LK_UNLCK, 1)
        else:
            import fcntl

            if timeout is None:
                fcntl.flock(lock_file, fcntl.LOCK_EX)
            else:
                _retry(lambda: fcntl.flock(lock_file, fcntl.LOCK_EX | fcntl.LOCK_NB), timeout)
            try:
                yield
            finally:
                fcntl.flock(lock_file, fcntl.LOCK_UN)


def _open_lock(lock_path: Path, plain: bool):
    if not plain:
        return lock_path.open("a+b")
    flags = os.O_RDWR | os.O_CREAT | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
    fd = os.open(lock_path, flags | getattr(os, "O_BINARY", 0), 0o600)
    info = os.fstat(fd)
    if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
        os.close(fd)
        raise OSError(f"lock is not a plain file: {lock_path}")
    return os.fdopen(fd, "a+b")


class UnsafeFile(ValueError):
    """The path is not a plain file DevRoster may read: a link (when links are refused), a folder,
    a FIFO, a device, a socket, or larger than the limit. ``reason`` is "link", "not_regular" or
    "too_large"."""

    def __init__(self, reason: str):
        super().__init__(reason)
        self.reason = reason


def read_regular_file(path: Path, limit: int, *, follow_links: bool = False) -> bytes:
    """Read at most ``limit`` bytes of a regular file without ever blocking on a FIFO or device.

    Missing files raise FileNotFoundError and permission problems PermissionError (both OSError);
    anything that is not a plain file, or is larger than ``limit``, raises UnsafeFile. POSIX opens
    with O_NONBLOCK (and O_NOFOLLOW unless links are followed) and checks the opened file; Windows
    checks with lstat before opening and the opened file's size after."""
    if os.name == "nt":
        if not follow_links and os.path.islink(path):
            raise UnsafeFile("link")
        info = os.stat(path) if follow_links else os.lstat(path)
        import stat as stat_module

        if not stat_module.S_ISREG(info.st_mode):
            raise UnsafeFile("not_regular")
        with open(path, "rb") as file:
            if not stat_module.S_ISREG(os.fstat(file.fileno()).st_mode):
                raise UnsafeFile("not_regular")
            data = file.read(limit + 1)
    else:
        import errno
        import stat as stat_module

        flags = os.O_RDONLY | getattr(os, "O_NONBLOCK", 0) | getattr(os, "O_CLOEXEC", 0)
        if not follow_links:
            nofollow = getattr(os, "O_NOFOLLOW", 0)
            if not nofollow and os.path.islink(path):
                raise UnsafeFile("link")  # a platform without O_NOFOLLOW: checked before opening
            flags |= nofollow
        try:
            descriptor = os.open(path, flags)
        except OSError as exc:
            if not follow_links and exc.errno == errno.ELOOP:
                raise UnsafeFile("link") from None
            if exc.errno in (errno.EISDIR, errno.ENXIO):
                raise UnsafeFile("not_regular") from None
            raise
        try:
            regular = stat_module.S_ISREG(os.fstat(descriptor).st_mode)
        except OSError:
            os.close(descriptor)
            raise
        if not regular:
            os.close(descriptor)
            raise UnsafeFile("not_regular")
        with os.fdopen(descriptor, "rb") as file:
            data = file.read(limit + 1)
    if len(data) > limit:
        raise UnsafeFile("too_large")
    return data


def read_json(path: Path) -> Any:
    try:
        with path.open("r", encoding="utf-8") as file:
            return json.load(file)
    except json.JSONDecodeError:
        backup_path = path.with_suffix(path.suffix + ".bak")
        if backup_path.exists():
            with backup_path.open("r", encoding="utf-8") as file:
                return json.load(file)
        raise


REPLACE_PATIENCE = 1.0  # seconds a Windows replace keeps retrying a file someone else has open
_SHARING = (5, 32)  # ERROR_ACCESS_DENIED, ERROR_SHARING_VIOLATION


def replace_file(source, target) -> None:
    """``os.replace`` that waits out a reader on Windows.

    Windows cannot replace a file another handle has open without delete sharing (Python's
    ``open`` never grants it), so an atomic save fails while a background check, an antivirus scan
    or an indexer is reading the target. Only those two errors are retried, for up to a second; the
    last original error is raised after that. POSIX renames over open files, so it never waits."""
    import time

    deadline = None
    pause = 0.01
    while True:
        try:
            os.replace(source, target)
            return
        except OSError as exc:
            if os.name != "nt" or getattr(exc, "winerror", None) not in _SHARING:
                raise
            now = time.monotonic()
            if deadline is None:
                deadline = now + REPLACE_PATIENCE
            if now >= deadline:
                raise
            time.sleep(min(pause, deadline - now))
            pause = min(pause * 2, 0.2)


def write_json(path: Path, data: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.exists():
        backup_path = path.with_suffix(path.suffix + ".bak")
        try:
            backup_path.write_bytes(path.read_bytes())
        except OSError:
            pass
    tmp_path = path.with_suffix(path.suffix + ".tmp")
    with tmp_path.open("w", encoding="utf-8") as file:
        json.dump(data, file, ensure_ascii=False, indent=2)
        file.write("\n")
    replace_file(tmp_path, path)


def read_text(path: Path, limit_chars: int | None = None) -> str:
    text = path.read_text(encoding="utf-8")
    if limit_chars is None or len(text) <= limit_chars:
        return text
    return text[:limit_chars] + "\n\n[truncated]\n"


def write_text(path: Path, content: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = path.with_suffix(path.suffix + ".tmp")
    tmp_path.write_text(content, encoding="utf-8")
    replace_file(tmp_path, path)


def private_directory(path) -> None:
    """Create a private folder (0700 on POSIX) without following a symbolic link."""
    path = Path(path)
    if path.is_symlink():
        raise DomainError(ErrorCode.INVALID_INPUT, "비공개 저장 위치에 심볼릭 링크를 사용할 수 없습니다.")
    path.mkdir(parents=True, exist_ok=True, mode=0o700)
    if os.name != "nt":
        path.chmod(0o700)


def atomic_json(path: Path, value: Any, *, indent: int | None = 2) -> None:
    """Replace a private JSON file in one step (0600, fsync, never through a symlink).

    ``indent=None`` writes the compact form (``separators=(",", ":")``), so a caller can bound the
    file size by the same ``json.dumps`` it measures with."""
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.is_symlink():
        raise DomainError(ErrorCode.INVALID_INPUT, "설정 파일에 심볼릭 링크를 사용할 수 없습니다.")
    descriptor, name = tempfile.mkstemp(dir=path.parent, prefix=".setup-", suffix=".tmp")
    try:
        # The compact form keeps "\n" on Windows too: its size is what the caller measured.
        with os.fdopen(descriptor, "w", encoding="utf-8", newline="\n" if indent is None else None) as output:
            json.dump(value, output, ensure_ascii=False, indent=indent,
                      separators=(",", ":") if indent is None else None)
            output.write("\n")
            output.flush()
            os.fsync(output.fileno())
        Path(name).chmod(0o600)
        replace_file(name, path)
    finally:
        Path(name).unlink(missing_ok=True)
