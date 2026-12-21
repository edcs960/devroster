"""One lifecycle for every AI CLI run (T-39, audit #7).

``run_cli`` starts the CLI in its own session (POSIX) or Job (Windows), with or without a lease
supervisor in front, and does not return before everything the run started is gone, however it
ends: normal exit, failure, timeout, output overflow, Ctrl+C or a registry failure.

- One deadline, taken before the start, covers registration, the stdin prompt, reading and the
  wait for exit; cleanup steps have their own small bounds.
- Output is bounded while it is read (kept stdout, stderr tail, live-log line buffers). A line
  over the live-log limit is replaced by a fixed notice so no raw model reasoning reaches the log.
- The group is ended on every path, also after a normal exit: SIGTERM -> grace -> pinned SIGKILL
  while the CLI still runs, a pinned SIGKILL at once when it already exited (D13).
- Every byte read (also by the pipe cleanup) passes the decoy scanner (T-143). A match stops the
  live log at once, ends the run like a timeout and wins over every other error found later.
"""

from __future__ import annotations

import codecs
import contextlib
import io
import json
import logging
import os
import selectors
import signal
import subprocess
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, field

from agent_dev.adapters import honeytokens, launchd_report, launchd_watch
from agent_dev.adapters.bounded_process import wait_options
from agent_dev.adapters.pipe_ownership import cleanup_pipe, spawn
from agent_dev.adapters.process_group import exited_unreaped, signal_owned_group, terminate_tree
from agent_dev.adapters.sandbox_cache_use import fds, guard_args
from agent_dev.domain.errors import DomainError, ErrorCode
from agent_dev.domain.honeytoken import OUTBOUND, Hit, HoneytokenTripped, Scanner, chosen, seen
from agent_dev.runners.usage import claude_session, codex_session

logger = logging.getLogger(__name__)

GRACE = 5.0  # the runners' previous communicate(timeout=5)
DRAIN_AFTER_EXIT = 2.0
STDOUT_LIMIT = 64 * 1024 * 1024
STDERR_TAIL = 256 * 1024
STDOUT_LINE_LIMIT = 1024 * 1024
STDERR_LINE_LIMIT = 64 * 1024
REGISTRY_WAIT = 5.0

OVERFLOW = "AI 도구의 출력이 {size}MB를 넘어 실행을 멈췄습니다. 같은 단계를 다시 실행하거나 작업 범위를 줄여주세요."
NOT_PROVEN = (
    "AI 도구가 남긴 프로세스를 모두 정리했는지 확인하지 못해 이번 결과를 쓰지 않았습니다. "
    "같은 단계를 다시 실행해주세요. 반복되면 진단(doctor) 결과와 함께 알려주세요."
)
LINE_SKIPPED = "(출력 한 줄이 {size}KB를 넘어 실시간 로그에 표시하지 않습니다)\n"
LINE_CUT = "(출력 읽기가 중간에 끝나 마지막 줄을 실시간 로그에 표시하지 않습니다)\n"
OUTPUT_CUT = (
    "AI 도구의 출력을 끝까지 읽지 못해 이번 결과를 쓰지 않았습니다. "
    "같은 단계를 다시 실행해주세요. 반복되면 진단(doctor) 결과와 함께 알려주세요."
)


TOOLS = {"claude_cli": "Claude Code", "codex_cli": "Codex CLI", "gemini_cli": "Gemini CLI", "gemini_help": "Gemini CLI"}


@dataclass
class Watch:
    """The decoy check of one run (T-143): the scanner, the tool named in the message, and what a
    detection records, called on the main thread once the cleanup is over (hit, stream, stdout)."""

    scanner: Scanner
    tool: str = "AI 도구"
    on_trip: Callable[[Hit, str, str], object] | None = None
    # One short lock orders the match and the start of every live-log line: once either stream's
    # bytes matched, no line starts. A slow live log never delays the match (Codex review).
    lock: threading.Condition = field(default_factory=threading.Condition)
    handing: int = 0  # lines started before the match and still being handed on

    def settle(self, timeout: float = 1.0) -> bool:
        """Waits a moment for lines already being handed on, so the notice comes after them;
        False when one is still stuck."""
        with self.lock:
            return self.lock.wait_for(lambda: self.handing == 0, timeout)


@dataclass
class CliRun:
    returncode: int
    stdout: str
    stderr: str
    stats: dict = field(default_factory=dict)


def decode(data: bytes | bytearray) -> str:
    """Bytes as the previous text pipes gave them: UTF-8 with replacement, universal newlines."""
    text = codecs.getincrementaldecoder("utf-8")(errors="replace")
    lines = io.IncrementalNewlineDecoder(text, translate=True)
    return lines.decode(bytes(data), final=True)


class _Stream:
    """One output pipe: kept bytes (all, or a tail), live-log lines, read errors."""

    def __init__(self, name, *, keep, tail, line_limit, on_line, watch: Watch | None = None):
        self.name, self.keep, self.tail, self.line_limit, self.on_line = name, keep, tail, line_limit, on_line
        self.watch = watch
        self.scan = watch.scanner.stream() if watch is not None else None
        self.found = False  # this stream saw the run's first decoy value
        self._guard = watch.lock if watch is not None else contextlib.nullcontext()
        self.data = bytearray()
        self.total = 0
        self.overflow = False
        self.errors: list[OSError] = []
        self.done = threading.Event()
        self.eof = False  # end of file was read (by the reader or by the pipe cleanup)
        self.thread: threading.Thread | None = None
        self.longest = 0
        self.skipped_lines = 0
        self._line = 0  # characters of the current line seen so far
        self._pending = ""
        self._skipping = False
        self._decoder = (
            io.IncrementalNewlineDecoder(codecs.getincrementaldecoder("utf-8")(errors="replace"), translate=True)
            if on_line is not None
            else None
        )

    def feed(self, chunk: bytes):
        self.keep_bytes(chunk)
        if self.tripped():  # from the matching chunk on, nothing more reaches the live log
            self._pending, self._skipping = "", True
        elif self._decoder is not None:
            self._lines(self._decoder.decode(chunk))

    def tripped(self) -> bool:
        return self.watch is not None and self.watch.scanner.hit is not None

    def keep_bytes(self, chunk: bytes):
        """Scanned, counted and kept (all, or the tail), without the live log."""
        if self.scan is not None and not self.tripped():
            with self._guard:
                if not self.tripped() and self.scan.feed(chunk) is not None:
                    self.found = True
        self.total += len(chunk)
        if self._decoder is None:  # line lengths for the stats, counted on the raw bytes
            newline = chunk.rfind(b"\n")
            if newline < 0:
                self._line += len(chunk)
            else:
                first = chunk.find(b"\n")
                self.longest = max(self.longest, self._line + first, max(map(len, chunk[:newline].split(b"\n"))))
                self._line = len(chunk) - newline - 1
            self.longest = max(self.longest, self._line)
        if self.tail:
            self.data.extend(chunk)
            del self.data[: -self.tail]
        elif not self.overflow:
            room = self.keep - len(self.data)
            self.data.extend(chunk[: max(room, 0)])
            if len(chunk) > room:
                self.overflow = True

    def finish(self, complete=True):
        """``complete``: end of file was read. A line cut by a stopped read never reaches the log
        as raw text (a half JSON event would be shown unparsed: model reasoning)."""
        if self._decoder is not None and not self.tripped():
            self._lines(self._decoder.decode(b"", final=True), final=True, complete=complete)

    def _emit(self, line, notice=False):
        """``notice``: DevRoster's own fixed line; no other line starts once a decoy value was
        seen on either stream. The live log is called outside the lock."""
        watch = self.watch
        if watch is not None:
            with watch.lock:
                if self.tripped() and not notice:
                    return
                watch.handing += 1
        try:
            with contextlib.suppress(Exception):  # a live-log failure never breaks the run
                assert self.on_line is not None
                self.on_line(self.name, line)
        finally:
            if watch is not None:
                with watch.lock:
                    watch.handing -= 1
                    watch.lock.notify_all()

    def _lines(self, text, final=False, complete=True):
        while text:
            newline = text.find("\n")
            piece = text if newline < 0 else text[: newline + 1]
            text = "" if newline < 0 else text[newline + 1 :]
            self._line += len(piece)
            self.longest = max(self.longest, self._line)
            if not self._skipping:
                self._pending += piece
                if len(self._pending) > self.line_limit:
                    # The raw line never reaches the log, not even its start (model reasoning).
                    self._pending, self._skipping = "", True
                    self.skipped_lines += 1
                    self._emit(LINE_SKIPPED.format(size=self.line_limit // 1024))
            if newline >= 0:
                if not self._skipping:
                    self._emit(self._pending)
                self._pending, self._skipping, self._line = "", False, 0
        if final and self._pending and not self._skipping:
            self._emit(self._pending if _whole(self._pending, complete) else LINE_CUT)
            self._pending = ""


def _whole(piece, complete):
    """A last line without a newline is shown as is only when the read reached end of file and
    it is not a cut structured event (a killed CLI stops mid JSON: raw reasoning, #2)."""
    if not complete:
        return False
    if not piece.lstrip().startswith(("{", "[")):
        return True
    try:
        json.loads(piece)
    except ValueError:
        return False
    return True


def _read(stream: _Stream, pipe, stop: threading.Event):
    try:
        fd = pipe.fileno()
        if os.name != "nt":
            os.set_blocking(fd, False)
            with selectors.DefaultSelector() as selector:
                selector.register(fd, selectors.EVENT_READ)
                while not stop.is_set():
                    if not selector.select(timeout=0.05):
                        continue
                    try:
                        chunk = os.read(fd, 65536)
                    except BlockingIOError:
                        continue
                    if not chunk:
                        stream.eof = True
                        break
                    stream.feed(chunk)
        else:
            while not stop.is_set():
                chunk = pipe.read1(65536)
                if not chunk:
                    stream.eof = True
                    break
                stream.feed(chunk)
    except OSError as exc:
        stream.errors.append(exc)
    finally:
        with contextlib.suppress(Exception):
            stream.finish(complete=stream.eof)
        stream.done.set()


class _DeferredInterrupt:
    """Ctrl+C never cuts a run's cleanup short (main thread only).

    While any run is active, SIGINT is only noted. The original handler (the standard one that
    raises KeyboardInterrupt, or the caller's own) runs at a safe point: in a watch loop, where
    what it raises ends the run through the normal cleanup, or after the outermost run cleaned
    up. Nested runs (a run started from a callback of another) share the note, so the inner run
    reacts at once, and only the outermost one restores the handler.
    """

    _depth = 0
    _saved = None
    _noted = False
    _frame = None

    def __init__(self):
        self.active = threading.current_thread() is threading.main_thread()

    def __enter__(self):
        if not self.active:
            return self
        cls = _DeferredInterrupt
        if cls._depth == 0:
            with contextlib.suppress(ValueError, OSError):
                current = signal.getsignal(signal.SIGINT)
                if callable(current):  # SIG_DFL/SIG_IGN keep their meaning
                    cls._saved = current
                    signal.signal(signal.SIGINT, cls._note)
        cls._depth += 1
        return self

    @staticmethod
    def _note(signum, frame):
        _DeferredInterrupt._noted, _DeferredInterrupt._frame = True, frame

    @property
    def pending(self):
        return self.active and _DeferredInterrupt._noted

    @property
    def outermost(self):
        return self.active and _DeferredInterrupt._depth == 1

    def deliver(self):
        """At a safe point before the cleanup: run the original handler now."""
        cls = _DeferredInterrupt
        if self.pending and cls._saved is not None:
            cls._noted = False
            cls._saved(signal.SIGINT, cls._frame)

    def __exit__(self, *exc):
        if not self.active:
            return False
        cls = _DeferredInterrupt
        cls._depth -= 1
        if cls._depth > 0:
            return False  # the outer run delivers it
        saved, cls._saved = cls._saved, None
        try:
            if saved is not None:
                # Restore first, then read the note: a Ctrl+C from here on reaches the original
                # handler directly and can never stay noted for the next run.
                with contextlib.suppress(ValueError, OSError):
                    if signal.getsignal(signal.SIGINT) is cls._note:
                        signal.signal(signal.SIGINT, saved)
        finally:
            # One statement without calls: never split by a handler, and always run, even when a
            # second Ctrl+C reaches the restored handler and raises above.
            noted, frame, cls._noted, cls._frame = cls._noted, cls._frame, False, None
        if saved is not None and noted:
            saved(signal.SIGINT, frame)  # what it raises follows the run's own outcome
        return False


def _write(pipe, data: bytes, stop: threading.Event):
    """The prompt, without ever blocking past ``stop`` (a reader that never reads stdin)."""
    try:
        if os.name != "nt":
            fd = pipe.fileno()
            os.set_blocking(fd, False)
            view = memoryview(data)
            with selectors.DefaultSelector() as selector:
                selector.register(fd, selectors.EVENT_WRITE)
                while view and not stop.is_set():
                    if not selector.select(timeout=0.05):
                        continue
                    try:
                        written = os.write(fd, view[:65536])
                    except BlockingIOError:
                        continue
                    view = view[written:]
        else:
            for start in range(0, len(data), 65536):
                if stop.is_set():
                    break
                pipe.write(data[start : start + 65536])
            pipe.flush()
    except (BrokenPipeError, OSError):
        pass  # the CLI closed its input: it reads what it needs or fails on its own


def spawn_cli(command, *, env, cwd, stdin, keep_fds=()):
    """Start the CLI in its own session (POSIX) or behind the Job gate (Windows). ``keep_fds``: held
    by the process started (the lease supervisor in front of an isolated CLI, T-111)."""
    if os.name != "nt":
        wait_options()  # refuse before starting when the group cannot be pinned
    return spawn(
        command, cwd=cwd, env=env, stdin=stdin, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        start_new_session=os.name != "nt", keep_stdin=stdin == subprocess.PIPE,
        pass_fds=tuple(keep_fds),
    )  # fmt: skip


def _exited(process):
    return exited_unreaped(process) if os.name != "nt" else process.poll() is not None


def stop_cli(process, job, *, grace=GRACE):
    """End the CLI's group or Job (pipes and threads are run_cli's)."""
    if os.name == "nt":
        if job is not None:
            job.close()
        else:
            terminate_tree(process)
        return
    if _exited(process):
        signal_owned_group(process, signal.SIGKILL)  # nothing to wait for (D13)
        return
    signal_owned_group(process, signal.SIGTERM)
    deadline = time.monotonic() + grace
    while time.monotonic() < deadline and not _exited(process):
        time.sleep(0.02)
    signal_owned_group(process, signal.SIGKILL)


def run_cli(
    command,
    *,
    env,
    cwd,
    input_text,
    timeout,
    on_line: Callable[[str, str], object] | None = None,
    on_start: Callable[[int, float], object] | None = None,
    on_partial: Callable[[str], object] | None = None,
    on_end: Callable[[int], object] | None = None,
    limit=STDOUT_LIMIT,
    grace=GRACE,
    keep_fds=(),
    watch: Watch | None = None,
) -> CliRun:
    deadline = time.monotonic() + timeout
    stdin = subprocess.DEVNULL if input_text is None else subprocess.PIPE
    out = _Stream("stdout", keep=limit, tail=0, line_limit=STDOUT_LINE_LIMIT, on_line=on_line, watch=watch)
    err = _Stream("stderr", keep=0, tail=STDERR_TAIL, line_limit=STDERR_LINE_LIMIT, on_line=on_line, watch=watch)
    with _DeferredInterrupt() as interrupt:
        process, job = spawn_cli(command, env=env, cwd=cwd, stdin=stdin, keep_fds=keep_fds)
        return _watch(process, job, command, interrupt, out, err, input_text, timeout, deadline,
                      on_start, on_partial, on_end, limit, grace)  # fmt: skip


def _watch(process, job, command, interrupt, out, err, input_text, timeout, deadline,
           on_start, on_partial, on_end, limit, grace) -> CliRun:  # fmt: skip
    stop = threading.Event()
    threads: list[threading.Thread] = []
    remembered: BaseException | None = None
    try:
        if on_start is not None:
            on_start(process.pid, deadline)
        if input_text is not None:
            data = input_text.replace("\n", os.linesep).encode("utf-8", errors="replace")
            threads.append(threading.Thread(target=_write_and_close, args=(process.stdin, data, stop), daemon=True))
        out.thread = threading.Thread(target=_read, args=(out, process.stdout, stop), daemon=True)
        err.thread = threading.Thread(target=_read, args=(err, process.stderr, stop), daemon=True)
        threads += [out.thread, err.thread]
        for thread in threads:
            thread.start()
        while True:
            interrupt.deliver()  # a noted Ctrl+C: its handler runs here, before the cleanup
            if out.tripped():
                raise _tripped((out, err))
            if out.overflow:
                raise DomainError(ErrorCode.INVALID_INPUT, OVERFLOW.format(size=limit // (1024 * 1024)))
            # The deadline first: an exit seen only after it (a slow registration) is a timeout.
            if time.monotonic() >= deadline:
                raise subprocess.TimeoutExpired(command, timeout)
            if _exited(process):
                drain = time.monotonic() + min(DRAIN_AFTER_EXIT, max(deadline - time.monotonic(), 0))
                while time.monotonic() < drain and not (out.done.is_set() and err.done.is_set()):
                    time.sleep(0.01)
                break
            time.sleep(0.02)
    except BaseException as exc:  # noqa: BLE001 -- cleaned up below, then raised again
        remembered = exc
    remembered, stdout_text, stderr_text = _finish(
        process, job, threads, (out, err), stop, remembered, grace, limit, on_partial, on_end
    )
    if remembered is None and interrupt.pending and interrupt.outermost and on_partial is not None:
        with contextlib.suppress(Exception):  # Ctrl+C during the cleanup of a complete run: keep its usage
            on_partial(stdout_text)
    if remembered is not None:
        raise remembered
    assert process.returncode is not None
    stats = {"stdout_bytes": out.total, "longest_line": out.longest, "skipped_lines": out.skipped_lines}
    return CliRun(process.returncode, stdout_text, stderr_text, stats)


def _verdict(streams, proof_failed, limit) -> BaseException | None:
    """The error of a run whose CLI exited on its own, or None: success needs every byte counted
    up to end of file, no read error, no overflow and a proven cleanup."""
    out, err = streams
    # A last chunk may have overflowed, or a read failed, after the exit was seen (#5).
    if out.overflow:
        return DomainError(ErrorCode.INVALID_INPUT, OVERFLOW.format(size=out.keep // (1024 * 1024)))
    if out.errors or err.errors:
        return (out.errors or err.errors)[0]
    if proof_failed:
        return DomainError(ErrorCode.CAPABILITY_UNAVAILABLE, NOT_PROVEN)
    if not all(stream.eof for stream in streams):
        return DomainError(ErrorCode.CAPABILITY_UNAVAILABLE, OUTPUT_CUT)
    return None


def _tripped(streams) -> HoneytokenTripped:
    out, err = streams
    assert out.watch is not None and out.watch.scanner.hit is not None
    name = "stderr" if err.found and not out.found else "stdout"
    return HoneytokenTripped(out.watch.scanner.hit, stream=name, tool=out.watch.tool)


def _finish(process, job, threads, streams, stop, remembered, grace, limit, on_partial, on_end):
    """Cleanup in its fixed order, the final judgement, then usage and registry removal. A decoy
    value seen at any point (also in the last bytes the cleanup read) wins over a timeout, an
    overflow, a read error or an unproven cleanup; Ctrl+C and exit stay as they are (T-143)."""
    out, err = streams
    proof_failed = _cleanup(process, job, threads, streams, stop, remembered, grace)
    stdout_text, stderr_text = decode(out.data), decode(err.data)
    trip = _tripped(streams) if out.tripped() else None
    if trip is not None and not isinstance(remembered, (KeyboardInterrupt, SystemExit)):
        remembered = trip
        trip.__context__, trip.__suppress_context__ = None, True
    elif remembered is None:
        remembered = _verdict(streams, proof_failed, limit)
    if trip is not None:
        assert out.watch is not None
        _record(out.watch, trip, stdout_text)
        if out.watch.settle():
            out._emit(str(trip) + "\n", notice=True)
        else:  # a live log stuck on an earlier line: the notice never holds up the end of the run
            notice = threading.Thread(target=out._emit, args=(str(trip) + "\n", True), daemon=True)
            notice.start()
    try:
        if remembered is not None:
            if isinstance(remembered, subprocess.TimeoutExpired):
                remembered.output = stdout_text
                remembered.stderr = stderr_text  # pyright: ignore[reportAttributeAccessIssue]
            if on_partial is not None:
                try:
                    on_partial(stdout_text)
                except Exception:
                    logger.warning("Usage of an interrupted AI run could not be kept", exc_info=True)
    finally:  # also when on_partial is interrupted (a nested run's Ctrl+C)
        if on_end is not None:
            try:
                on_end(process.pid)
            except Exception:
                logger.warning("The AI run could not be removed from the process registry", exc_info=True)
    return remembered, stdout_text, stderr_text


def _record(watch, trip, stdout_text):
    """The detection's record (registry, app.log); its own failure never changes the outcome."""
    if watch is not None and watch.on_trip is not None:
        try:
            watch.on_trip(trip.hit, trip.stream, stdout_text)
        except Exception as exc:  # noqa: BLE001 - a record never changes the outcome; the type only (its text may hold the value)
            logger.warning("A decoy detection could not be recorded (%s)", type(exc).__name__)


def _write_and_close(pipe, data, stop):
    try:
        _write(pipe, data, stop)
    finally:
        with contextlib.suppress(OSError):
            pipe.close()


def _cleanup(process, job, threads, streams, stop, remembered, grace) -> bool:
    """Fixed order; True when we could not prove that nothing is left (D6)."""
    proof_failed = False
    try:
        stop_cli(process, job, grace=grace)  # readers keep collecting during the grace
    except Exception:
        logger.warning("Could not end the AI CLI process group", exc_info=True)
        proof_failed = True

    def finished(stream):  # a reader that never started (an on_start failure) has nothing left
        return stream.done.is_set() or stream.thread is None or stream.thread.ident is None

    end = time.monotonic() + 0.5
    while time.monotonic() < end and not all(finished(s) for s in streams):
        time.sleep(0.01)
    stop.set()
    for thread in threads:
        if thread.ident is not None:
            thread.join(timeout=1)
    if any(thread.is_alive() for thread in threads):
        proof_failed = True
    pipes = (process.stdout, process.stderr)
    if os.name != "nt":
        for stream, pipe in zip(streams, pipes, strict=True):
            if pipe is None or not finished(stream):
                continue
            try:
                # The exited CLI's last bytes and a writer that left the group but holds our pipe:
                # every byte read here is counted, and end of file proves the stream complete.
                cleanup_pipe(pipe.fileno(), sink=stream.keep_bytes)
                stream.eof = True
            except DomainError:
                if remembered is None:
                    proof_failed = True
                else:
                    logger.warning("Process cleanup could not be proven; preserving the original error.")
    try:
        process.wait(timeout=grace)
    except subprocess.TimeoutExpired:
        proof_failed = True
    for stream, pipe in zip(streams, pipes, strict=True):
        if pipe is not None and finished(stream):
            with contextlib.suppress(OSError):
                pipe.close()
    writer_running = any(t.is_alive() and t not in (s.thread for s in streams) for t in threads)
    if process.stdin is not None and not writer_running:
        with contextlib.suppress(OSError):
            process.stdin.close()  # never handed to a writer, or the writer is done
    return proof_failed

MISSING = (
    "{name} 실행 파일을 찾지 못했습니다. 설치한 뒤 PATH에 절대 경로로 등록하거나 "
    "프로젝트 설정에 절대 경로를 적어주세요."
)
REGISTRY_FAILED = (
    "실행 중인 AI 도구를 기록하지 못해 실행을 멈췄습니다. 관리 폴더의 쓰기 권한과 "
    "디스크 공간을 확인한 뒤 다시 실행해주세요."
)


def _missing(name) -> DomainError:
    return DomainError(ErrorCode.CAPABILITY_UNAVAILABLE, MISSING.format(name=name))


def pin_executable(command, env):
    """The CLI as an absolute path (D14): an absolute setting, or a bare name found only through
    absolute PATH entries. Never a relative path, an empty/relative PATH entry or the current
    folder: the work folder (where a supervisor runs) is writable by the AI. Windows tries the
    PATHEXT suffixes like windows_launch.find_executable."""
    from pathlib import Path, PureWindowsPath

    first = str(command[0])
    nt = os.name == "nt"
    if nt:
        suffixes = [s.lower() for s in (os.environ.get("PATHEXT") or ".COM;.EXE;.BAT;.CMD").split(";") if s]
        names = [first] if Path(first).suffix.lower() in suffixes else [first + s for s in suffixes]
        absolute = PureWindowsPath(first).is_absolute()  # needs a drive or UNC share
    else:
        names, absolute = [first], Path(first).is_absolute()
    if absolute:
        candidates = [Path(name) for name in names]
    elif "/" in first or "\\" in first or (nt and PureWindowsPath(first).drive):  # C:cli is relative
        raise _missing(first)
    else:
        source = (env if env is not None else os.environ) if not nt else os.environ
        folders = [d for d in source.get("PATH", "").split(os.pathsep) if d and Path(d).is_absolute()]
        candidates = [Path(folder) / name for folder in folders for name in names]
    for candidate in candidates:
        if candidate.is_file() and (nt or os.access(candidate, os.X_OK)):
            return [str(candidate), *command[1:]]
    raise _missing(Path(first).name or first)


def launch(runner, command, *, kind, task_id, phase, input_text, on_line=None, env=None, probe=False, timeout=None):
    """A runner's CLI call: pinned executable, lease supervisor, process registry, one lifecycle.

    ``probe`` (a capability check such as ``--help`` inside the isolation, T-73): the same
    lifecycle, but it is not the call (``call_started`` and usage stay as they are). ``timeout``:
    what is left of the call's time; the isolation set up before the process counts against it,
    and none left starts nothing. Without it the runner's own timeout, as before."""
    ends = None if timeout is None else time.monotonic() + timeout
    if timeout is not None and timeout <= 0:
        raise subprocess.TimeoutExpired(list(command), 0)

    from agent_dev.core.cli_home import isolated_environment
    from agent_dev.storage.process_registry import ProcessRegistry

    env = isolated_environment(runner.process_env) if env is None else env
    command = pin_executable(command, env)
    wrap = getattr(runner, "cli_wrap", None)  # T-73: the CLI inside the OS isolation, the guard outside it
    wire, watch_run, run_log, stop_log = None, launchd_watch.NOT_WATCHED, None, None
    owned = "held_tripwire" not in vars(runner)  # the call's own check, None too, is not taken again (T-193)
    try:
        wire = runner.last_tripwire = honeytokens.tripwire() if owned else runner.held_tripwire  # held until the CLI ended (T-143)
        watch, command, input_text = _prepare_watch(runner, wire, kind, command, input_text, on_line)
        command, env = wrap(command, env) if wrap else (command, env)
        isolated = getattr(getattr(runner, "cli_held", None), "isolation", {}).get("state") == "isolated"
        watch_run = launchd_watch.begin("cli", isolated=wrap is not None and isolated)  # T-197
        if watch_run is not launchd_watch.NOT_WATCHED and getattr(runner, "live_log", None) is not None:
            run_log = launchd_report.RunLog(runner.live_log.note)  # one line, no name (P10)
            stop_log = launchd_watch.report_to(run_log)
        grant = getattr(runner, "lease_config", None)
        if grant:
            from agent_dev.adapters.bounded_process import supervisor_python

            command = [*supervisor_python(), "--parent", str(os.getpid()),
                       "--db", grant["db"], "--resource", grant["resource"],
                       "--holder", grant["holder"], "--token", str(grant["token"]),
                       *guard_args(getattr(runner, "cli_held", None)), "--", *command]  # fmt: skip
        path = getattr(runner, "process_registry_path", None)
        held: dict = {}

        def on_start(pid, deadline):
            if not probe:
                runner.call_started = True
            try:
                wait = max(0.0, min(REGISTRY_WAIT, deadline - time.monotonic()))
                registry = ProcessRegistry(path, lock_timeout=wait) if path else ProcessRegistry(lock_timeout=wait)
                registry.register(task_id=task_id, phase=phase, pid=pid, command=command, kind=kind)
            except (OSError, ValueError) as exc:  # TimeoutError is an OSError
                raise DomainError(ErrorCode.POLICY_VIOLATION, REGISTRY_FAILED) from exc
            registry.lock_timeout = REGISTRY_WAIT
            held["registry"] = registry

        def on_end(pid):
            if "registry" in held:
                held["registry"].unregister(pid)

        timeout = runner.timeout_seconds if ends is None else ends - time.monotonic()  # after the wrapper's set-up
        if timeout <= 0:
            raise subprocess.TimeoutExpired(list(command), 0)
        run = run_cli(
            command, env=env, cwd=runner.workspace_path, input_text=input_text,
            timeout=timeout, on_line=on_line, on_start=on_start,
            on_partial=None if probe else runner._keep_usage, on_end=on_end,
            keep_fds=fds(getattr(runner, "cli_held", None)) if grant else (),  # the guard holds the cache (T-111)
            watch=watch,
        )  # fmt: skip
        # Numbers only (D20): the size of real outputs, to check the limits against.
        logger.info("AI CLI output %s: %s", kind, run.stats)
        return run
    finally:  # the project cache an isolated call held (T-111), let go once the CLI ended
        if wire is not None and owned:
            wire.release()
        cache = getattr(runner, "cli_held", None)
        try:
            if cache is not None:
                runner.cli_held = None
                cache.release()
        finally:  # after the cache: the last sample may take up to 2s (T-197)
            if watch_run.end() and run_log is not None:
                run_log.write()
            if stop_log is not None:
                stop_log()


def _resumed(runner, stdout_text) -> tuple[str, ...]:
    """The conversations a detection voids: the one resumed and the one the output named."""
    found = (getattr(runner, "resume_session_id", ""), claude_session(stdout_text), codex_session(stdout_text))
    return tuple(dict.fromkeys(item for item in found if item))


def _prepare_watch(runner, wire, kind, command, input_text, on_line):
    """The run's watch, and what is sent with every decoy value masked (T-143 D11: sent masked,
    recorded, the rotation booked). The live log gets the check's notices."""
    if wire is None:
        return None, command, input_text
    for notice in wire.notices:
        if on_line is not None:
            with contextlib.suppress(Exception):
                on_line("stderr", notice + "\n")
    if wire.scanner is None:
        return None, command, input_text
    scanner = wire.scanner
    texts = [str(part) for part in command] + ([input_text] if input_text is not None else [])
    found = [hit for text in texts for _, _, hit in scanner.spans(text.encode("utf-8", "surrogatepass"))]
    first = chosen(found)  # a current value books the rotation, whichever matched first
    if first is not None:
        honeytokens.record_trip("outbound", first.place, first.generation)
        seen(first, "outbound")
        if on_line is not None:
            with contextlib.suppress(Exception):
                on_line("stderr", OUTBOUND + "\n")
        command = [scanner.mask(str(part))[0] for part in command]
        input_text = scanner.mask(input_text)[0] if input_text is not None else None

    def on_trip(hit, stream, stdout_text):
        wire.on_trip(hit, stream, _resumed(runner, stdout_text))

    return Watch(scanner, TOOLS.get(kind, "AI 도구"), on_trip), command, input_text


def watching(runner) -> bool:
    """Whether the runner's last run had a working decoy check."""
    wire = getattr(runner, "last_tripwire", None)
    return wire is not None and wire.scanner is not None


def check_answer(runner, answer, stdout_text="") -> None:
    """A final answer read from a file (Codex) passes the run's scanner too: a decoy value there
    stops the step like one in the output, also when the run itself failed (T-143 ⑥(c))."""
    wire = getattr(runner, "last_tripwire", None)
    if wire is None or wire.scanner is None or not answer:
        return
    hit = wire.scanner.check(answer)
    if hit is None:
        return
    trip = HoneytokenTripped(hit, stream="answer", tool=TOOLS["codex_cli"])
    try:
        wire.on_trip(hit, "answer", _resumed(runner, stdout_text))
    except Exception as exc:  # noqa: BLE001 - a record never changes the outcome; the type only (its text may hold the value)
        logger.warning("A decoy detection could not be recorded (%s)", type(exc).__name__)
    raise trip from None

