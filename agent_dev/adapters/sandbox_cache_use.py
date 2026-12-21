"""The project's isolation cache held in use while an isolated command runs (T-111, POSIX only).

DevRoster itself holds the lock: ``gate_sandbox.wrap`` takes it shared before the cache and the
project's temporary folder are prepared, and the caller lets it go once the command and everything
it started are gone (``Wrapped.release``). The supervisor that ends the command holds a copy until
the command group is gone, and takes it again on its own to hand on to the command
(``guard_args``): a command left running when its supervisor was killed by force still holds it,
and whatever a command does to its own hold (unlock, close) never touches the others'. The locks
are hidden inside the isolation (no command can take another project's lock). A clear takes it
exclusively without waiting and is refused while any command holds it; a command starting during
a clear waits for it, then prepares the cache again. Nothing here runs a process.

An MCP server records its cache once it holds it (``then``, sandbox_env.note_mcp, T-125 1b).
"""

import os
import sys
import time

if sys.platform != "win32":  # Windows: nothing runs isolated, nothing to hold
    import fcntl

WAIT = 30.0  # a clear holds it only while it removes the folders
BUSY = "격리 캐시를 비우는 중이라 실행하지 않았습니다. 잠시 뒤 다시 실행하세요."


class Busy(OSError):
    """DevRoster's own sentence, shown as is (public_failure.own_sentence reads the mark; this
    module imports nothing of DevRoster: the supervisor loads it alone)."""

    OWN_SENTENCE = True


def lock_path(cache_root, key) -> str:
    """The lock of one project's cache (beside the one its filling uses)."""
    return os.path.join(str(cache_root), ".locks", f"{key}.use")


class Hold:
    """A held lock; ``close`` lets it go (once: a second call does nothing)."""

    def __init__(self, fd, path=""):
        self.fd, self.path = fd, path

    def close(self) -> None:
        fd, self.fd = self.fd, -1
        if fd >= 0:
            os.close(fd)


def _open(lock) -> int:
    os.makedirs(os.path.dirname(lock), mode=0o700, exist_ok=True)
    return os.open(lock, os.O_RDONLY | os.O_CREAT | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_CLOEXEC", 0), 0o600)


def hold_shared(lock, wait=WAIT, then=None):
    """For a command: the lock held shared (waiting for a clear to finish), or OSError (BUSY).
    ``then()`` runs once it is held (an MCP server's cache recorded, T-125); its failure lets it go."""
    if sys.platform == "win32":
        return Hold(-1)
    fd = _open(lock)
    deadline = time.monotonic() + wait
    try:
        while True:
            try:
                fcntl.flock(fd, fcntl.LOCK_SH | fcntl.LOCK_NB)
                if then is not None:
                    then()
                return Hold(fd, lock)
            except BlockingIOError:
                if time.monotonic() > deadline:
                    raise Busy(BUSY) from None
                time.sleep(0.05)
    except BaseException:
        os.close(fd)
        raise


def hold_exclusive(lock):
    """For a clear: the lock held exclusively, or None while a command uses the cache."""
    if sys.platform == "win32":
        return Hold(-1)
    fd = _open(lock)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        os.close(fd)
        return None
    except BaseException:
        os.close(fd)
        raise
    return Hold(fd, lock)


def fds(held) -> tuple:
    """The descriptor of a hold (or of a Wrapped's), for ``pass_fds``; () when there is none."""
    held = getattr(held, "held", held)
    fd = getattr(held, "fd", -1)
    return (fd,) if isinstance(fd, int) and fd >= 0 else ()


def guard_args(held) -> list:
    """process_guard options: the supervisor takes the lock again (its own open, so nothing the
    command does to its copy reaches DevRoster's or the supervisor's) and hands that on to the
    command, so a command left running after its supervisor was killed still holds the cache."""
    held = getattr(held, "held", held)
    path = getattr(held, "path", "")
    return ["--keep-lock", path] if path and fds(held) else []


def hold_for_command(path):
    """In the supervisor: a separate shared hold for the command it starts (None if not taken)."""
    try:
        return hold_shared(path, wait=0)
    except OSError:
        return None


def release_when_gone(process, release, every=0.5) -> bool:
    """``release()`` once the supervisor ``process`` has ended on its own (after it ended the
    command group). Ended by a signal (a stopped supervisor killed by force), the command it
    started in its own session may still run: the cache stays held (a clear stays refused until
    DevRoster restarts). Polled, never waited on: a wait holds the lock that kill needs."""
    while process.poll() is None:
        time.sleep(every)
    if process.returncode is None or process.returncode < 0:
        return False
    release()
    return True
