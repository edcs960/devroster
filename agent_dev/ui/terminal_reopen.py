"""The terminal side of a screen server started from a terminal (T-182 D38, D41, D42, D53):
printing an opener file's address (or the key address where asked), a new one on each Enter, and
removing what was printed in time. Moved out of ``session`` (T-182 PR④c3), which keeps the keys."""

from __future__ import annotations

import io
import os
import queue
import signal
import sys
import threading
import time

from agent_dev.ui import launch_text, session

_writers_lock = threading.Lock()
_raw_writers: dict[int, io.FileIO] = {}


def say(text: str, stream=None) -> None:
    """Write a line to the terminal from a thread that may still be writing when the process ends
    (Enter, a late fallback of the browser opening). Not through ``print``: a daemon thread stuck
    writing to a paused terminal (Ctrl+S, a selection in a Windows console) inside the buffered
    writer would hold its lock while the interpreter shuts down. An unbuffered writer on the same
    descriptor has no such lock (on a Windows console it is the console writer, which takes UTF-8)."""
    target = sys.stdout if stream is None else stream
    try:
        fd = target.fileno()
    except (AttributeError, ValueError, OSError):  # not a real file (a test's buffer)
        print(text, file=target, flush=True)
        return
    with _writers_lock:
        raw = _raw_writers.get(fd)
        if raw is None:
            raw = _raw_writers[fd] = open(fd, "wb", buffering=0, closefd=False)  # noqa: SIM115 - kept for the process
    encoding = "utf-8" if sys.platform == "win32" else (getattr(target, "encoding", None) or "utf-8")
    data = memoryview((text + "\n").encode(encoding, "replace"))
    try:
        while data:
            written = raw.write(data)
            if not written:  # not a blocking descriptor after all: give up the line
                return
            data = data[written:]
    except OSError:  # the terminal went away
        return


def _foreground(fd: int) -> bool:
    """Whether this process may read the terminal on ``fd`` now. A job started in the background
    (``devroster studio &``) would be stopped by the terminal on its first read."""
    if sys.platform == "win32":
        return True
    try:
        return os.tcgetpgrp(fd) == os.getpgrp()
    except OSError:
        return False


def background_reads_fail() -> None:
    """A read after the job was sent to the background fails instead of stopping the whole server."""
    if sys.platform != "win32" and threading.current_thread() is threading.main_thread():
        signal.signal(signal.SIGTTIN, signal.SIG_IGN)


class Speaker:
    """Lines for the terminal, written in order by one daemon thread (T-182 ④c3): a terminal that
    stopped taking output (Ctrl+S, a full pipe) holds back none of the app's start, its opening of
    the browser or its fallback address, which only queue a line."""

    def __init__(self, stream=None):
        self.stream = stream
        self._lines: queue.SimpleQueue[str] = queue.SimpleQueue()
        self._thread = threading.Thread(target=self._write, name="devroster-speaker", daemon=True)
        self._thread.start()

    def speak(self, text: str) -> None:
        self._lines.put(text)

    def _write(self) -> None:
        while True:
            say(self._lines.get(), self.stream)


class Reopener:
    """The terminal side of a server started on its own (setup --web, studio, dashboard; T-182 D38,
    D41 ②, D42 ③). ``start`` prints the first one-time address; while standard input and output are
    both this terminal, each Enter prints a new one (the one before stops working). ``close`` (the
    server stops) withdraws the printed key, and no address is printed after it."""

    def __init__(self, title: str, base: str, path: str, *, stdin=None, stream=None, speaker: Speaker | None = None):
        self.title, self.base, self.path = title, base, path
        self.stdin = sys.stdin if stdin is None else stdin
        self.stream = stream
        self.speaker = speaker  # the app's: lines queued in the order they were issued (④c3)
        self.generation = 0  # addresses issued so far
        self._lock = threading.Lock()
        self._wake = threading.Condition(self._lock)
        self._closed = False
        self._issued: dict[str, float] = {}  # printed ticket name -> when its files are removed
        self._cleaner: threading.Thread | None = None

    def _say(self, text: str) -> None:
        if self.speaker is not None:
            self.speaker.speak(text)
        else:
            say(text, self.stream)

    @property
    def closed(self) -> bool:
        return self._closed

    def interactive(self) -> bool:
        if not (session.on_terminal(self.stream) and session.on_terminal(self.stdin)):
            return False
        try:
            return _foreground(self.stdin.fileno())
        except (AttributeError, ValueError, OSError):
            return False

    def start(self, *, issue: bool = True, by_address: bool = False, again: str = launch_text.SERVER_AGAIN,
              restart: str = launch_text.RESTART_AGAIN) -> None:  # fmt: skip
        """``issue``: print the first address now (the app opening a browser prints one only when
        that fails, ④c3). ``again``/``restart``: how to get one when the output is no terminal, or
        when Enter cannot be read here."""
        session.purge()  # files a server stopped by force left behind
        if not session.on_terminal(self.stream):
            if issue:
                self._line(f"{self.title}: {self.base}{self.path}")
                self._line(f"{launch_text.NOT_TERMINAL} {again}")
            return
        listening = self.interactive()
        if self.speaker is None:
            (sys.stdout if self.stream is None else self.stream).flush()  # earlier lines first
        if issue:
            self.issue(by_address=by_address)
        elif not listening:
            return  # the app's usual start: nothing to add when Enter cannot be read
        files = session.files_printed()
        self._say(f"{launch_text.ENTER_AGAIN} {launch_text.BY_ADDRESS}" if listening and files else launch_text.ENTER_AGAIN if listening else restart)
        if listening:
            background_reads_fail()
            threading.Thread(target=self._listen, name="devroster-reopen", daemon=True).start()

    def _line(self, text: str) -> None:
        if self.speaker is not None:
            self.speaker.speak(text)
        else:
            print(text, file=self.stream, flush=True)

    def issue(self, by_address: bool = False, *, batch: str = "", still=None, unless_after: int | None = None) -> None:
        """A new address. The app's fallback (④c3) passes its browser key's ``batch``, ``still()``
        (that key is still unused) and the generation seen before it opened the browser: nothing
        once an address was issued since (Enter), the user has one already."""
        if not session.on_terminal(self.stream):  # a file, a pipe or a log never gets a key (D41)
            return
        with self._lock:  # issuing and closing exclude each other; writing to the terminal does not
            if self._closed or (unless_after is not None and self.generation != unless_after):
                return
            text, name = session.printed_file(self.base, self.path, by_address=by_address, batch=batch, still=still)
            if text is not None:  # only an address the user got stops a later fallback
                self.generation += 1
            if name:  # a failed one at once (its opener file may be left), else at its expiry
                self._issued[name] = time.time() + (session.TICKET_SECONDS + 1 if text else 0)
                if self._cleaner is None:
                    self._cleaner = threading.Thread(target=self._clean, name="devroster-reopen-clean", daemon=True)
                    self._cleaner.start()
                self._wake.notify()
            if text is None and still is not None and not still():
                return  # the browser came after all: nothing to say
            line = f"{self.title}(Cmd/Ctrl+클릭으로, 한 번만, 10분 안에): {text}" if text else session.no_address()
            if self.speaker is not None:  # queued in the order issued; written outside the lock
                self.speaker.speak(line)
                return
        say(line, self.stream)

    def _clean(self) -> None:
        """One cleaner per listener: each printed pair goes at its expiry, also one whose ticket was
        used or replaced while its opener file could not be removed; a failed removal is retried."""
        with self._lock:
            while not self._closed:
                now = time.time()
                for name, due in list(self._issued.items()):
                    if due <= now:
                        if session.drop_pair(name):
                            del self._issued[name]
                        else:
                            self._issued[name] = now + session.RETRY_SECONDS
                self._wake.wait(max(0.05, min(self._issued.values(), default=now + 3600) - now))

    def _listen(self) -> None:
        # ``os.read`` and not ``sys.stdin``: a daemon thread blocked inside the buffered reader would
        # hold its lock while the interpreter shuts down.
        try:
            fd = self.stdin.fileno()
        except (AttributeError, ValueError, OSError):
            return
        pending = b""
        while not self._closed:
            try:
                chunk = os.read(fd, 1024)
            except OSError:  # The terminal went away, or the job was sent to the background.
                return
            if not chunk:
                return
            pending += chunk
            while b"\n" in pending and not self._closed:
                line, _, pending = pending.partition(b"\n")
                self.issue(by_address=line.strip().lower() == b"u")

    def close(self) -> None:
        with self._lock:
            self._closed = True
            self._wake.notify()
            names = list(self._issued)
            self._issued.clear()
        session.forget_printed(session.port_of(self.base))
        for name in names:  # an opener file left after its ticket went, too
            session.drop_pair(name)
