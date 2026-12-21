"""Portable bounded NDJSON pipes, shared deadlines and owned process-tree cleanup."""

import contextlib
import os
import queue
import re
import signal
import subprocess
import sys
import threading
import time

# The Windows bootstrap below also runs directly, before any package imports.
if __name__ == "__main__":
    # The parent assigns this gated bootstrap to its Job before releasing it.
    # Descendants inherit the Job, even if their immediate parent exits first.
    if os.read(sys.stdin.fileno(), 1) != b"\n":
        sys.exit(1)
    from windows_launch import windows_command  # same folder; the package is not imported yet

    sys.exit(subprocess.Popen(windows_command(sys.argv[1:])).wait())

from agent_dev.adapters.bounded_process import (
    exited_unreaped,
    guard_command,
    signal_owned_group,
    start_status,
    terminate,
    wait_options,
)
from agent_dev.adapters.pipe_ownership import cleanup_pipe
from agent_dev.adapters.sandbox_cache_use import fds
from agent_dev.adapters.windows_job import WindowsJob
from agent_dev.domain.content import redact
from agent_dev.domain.errors import DomainError, ErrorCode
from agent_dev.domain.mcp_protocol import MAX_BYTES, decode_object


class TransportTimeout(DomainError):
    def __init__(self):
        super().__init__(
            ErrorCode.EXTERNAL_TRANSIENT, "MCP 응답/쓰기 전체 실행 시간이 초과되었습니다."
        )


REAP_WAIT = 5.0  # after SIGKILL of the whole group: a reap past this is reported, never waited on


class StdioTransport:
    """``supervise`` (POSIX; a gate_sandbox.Wrapped or anything with ``held``): the server runs
    under process_guard's parent mode (T-125), which ends it when DevRoster dies, keeps the
    isolation cache's use lock as long as the server lives (``--keep-lock``) and lets its own
    copies of the pipes go (``--detach-stdio``), so EOF still means the server closed them."""

    def __init__(self, argv, *, cwd, env, deadline, secrets=(), supervise=None):
        if time.monotonic() >= deadline:
            raise TransportTimeout()
        self.supervised = supervise is not None and os.name != "nt"
        self.stop = threading.Event()
        self.incoming = queue.Queue(maxsize=16)
        self.outgoing = queue.Queue(maxsize=1)
        self.buffer = bytearray()
        self.last_frame_bytes = 0
        self.secrets = tuple(secrets)
        self._diagnostics = ""
        self.closed = False
        self.job = None
        self.threads = []
        command = argv if os.name != "nt" else [sys.executable, "-E", "-s", __file__, *argv]  # the gate ignores PYTHONPATH (T-148)
        if os.name != "nt":
            wait_options()
        status_read = status_write = -1
        if self.supervised:
            status_read, status_write = os.pipe()
            command = guard_command(argv, status_write, keep=supervise, extra=["--detach-stdio"])
        try:
            self.process = subprocess.Popen(
                command,
                cwd=cwd,
                env=env,
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                bufsize=0,
                start_new_session=os.name != "nt",
                pass_fds=(status_write, *fds(supervise)) if self.supervised else (),
            )
        except BaseException:
            if status_read >= 0:
                os.close(status_read)
            raise
        finally:
            if status_write >= 0:
                os.close(status_write)
        try:
            if self.supervised:
                try:
                    self._started(start_status(status_read, deadline))
                finally:
                    os.close(status_read)
            if os.name == "nt":
                self.job = WindowsJob(self.process)
            self.threads = [
                threading.Thread(target=target, name="mcp-" + name, daemon=True)
                for name, target in [
                    ("stdout", self._reader),
                    ("stderr", self._stderr),
                    ("writer", self._writer),
                ]
            ]
            for thread in self.threads:
                thread.start()
            if os.name == "nt":
                self.write(b"\n", deadline)
            if time.monotonic() >= deadline:
                raise TransportTimeout()
        except BaseException:
            self.close()
            raise

    @staticmethod
    def _started(status):
        if status == "ok":
            return
        if status is None:
            raise TransportTimeout()
        if status.startswith("err "):
            code = int(status.split()[1] or 0)
            raise OSError(code, os.strerror(code))  # FileNotFoundError / PermissionError like Popen
        raise DomainError(ErrorCode.CAPABILITY_UNAVAILABLE, "회수 전 프로세스 그룹 소유권을 확인할 수 없습니다.")

    @property
    def diagnostics(self):
        return self._diagnostics

    def _put(self, value):
        while not self.stop.is_set():
            try:
                self.incoming.put(value, timeout=0.05)
                return
            except queue.Full:
                pass

    def _reader(self):
        assert self.process.stdout is not None
        try:
            while not self.stop.is_set():
                chunk = os.read(self.process.stdout.fileno(), 65536)
                self._put(chunk)
                if not chunk:
                    break
        except OSError:
            self._put(b"")

    def _stderr(self):
        assert self.process.stderr is not None
        pending, discarded = b"", False
        try:
            while not self.stop.is_set():
                chunk = os.read(self.process.stderr.fileno(), 4096)
                if not chunk:
                    if pending and not discarded:
                        self._diagnostic(pending)
                    break
                for part in chunk.splitlines(keepends=True):
                    pending += part
                    if len(pending) > 8192:
                        pending, discarded = b"", True
                    if part.endswith((b"\n", b"\r")):
                        if not discarded:
                            self._diagnostic(pending)
                        pending, discarded = b"", False
        except OSError:
            pass

    def _diagnostic(self, raw):
        text = redact(raw.decode("utf-8", errors="replace"), self.secrets)
        text = re.sub(
            r"(?i)(authorization|password|token|secret|api[_-]?key)\s*[:=]\s*\S+", r"\1=****", text
        )
        self._diagnostics = (self._diagnostics + text)[-4096:]

    def _writer(self):
        assert self.process.stdin is not None
        while not self.stop.is_set():
            try:
                data, done, errors = self.outgoing.get(timeout=0.05)
            except queue.Empty:
                continue
            try:
                view = memoryview(data)
                while view and not self.stop.is_set():
                    count = os.write(self.process.stdin.fileno(), view)
                    view = view[count:]
            except OSError:
                errors.append(True)
            finally:
                done.set()

    def write(self, data, deadline):
        if len(data) > MAX_BYTES + 1:
            raise DomainError(ErrorCode.INVALID_INPUT, "MCP stdio 요청 크기 한도를 초과했습니다.")
        done, errors = threading.Event(), []
        remaining = deadline - time.monotonic()
        if self.closed or remaining <= 0:
            raise TransportTimeout()
        while not self.closed:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise TransportTimeout()
            try:
                self.outgoing.put((data, done, errors), timeout=min(remaining, 0.05))
                break
            except queue.Full:
                continue
        while not done.is_set() and not self.closed:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise TransportTimeout()
            done.wait(min(remaining, 0.05))
        if errors or self.closed:
            raise DomainError(ErrorCode.EXTERNAL_TRANSIENT, "MCP 프로세스 쓰기가 종료되었습니다.")

    def read(self, deadline):
        while True:
            if b"\n" in self.buffer:
                raw, _, rest = self.buffer.partition(b"\n")
                self.buffer = bytearray(rest)
                if len(raw) > MAX_BYTES:
                    raise DomainError(
                        ErrorCode.INVALID_INPUT, "MCP stdio 응답 크기 한도를 초과했습니다."
                    )
                self.last_frame_bytes = len(raw)
                return decode_object(raw)
            if len(self.buffer) > MAX_BYTES:
                raise DomainError(
                    ErrorCode.INVALID_INPUT, "MCP stdio 응답 크기 한도를 초과했습니다."
                )
            remaining = deadline - time.monotonic()
            if self.closed or remaining <= 0:
                raise TransportTimeout()
            try:
                chunk = self.incoming.get(timeout=min(remaining, 0.1))
            except queue.Empty:
                continue
            if not chunk:
                if self.buffer:
                    raise DomainError(
                        ErrorCode.INVALID_INPUT, "MCP NDJSON framing: 마지막 개행이 없습니다."
                    )
                raise DomainError(ErrorCode.EXTERNAL_TRANSIENT, "MCP 프로세스가 종료되었습니다.")
            self.buffer.extend(chunk)

    def close(self):
        """End the server and let every pipe and reader go; each step runs even when one before it
        failed (a second close does nothing)."""
        if self.closed:
            return
        self.closed = True
        self.stop.set()
        try:
            self._end()
        finally:
            for thread in self.threads:
                if thread.ident is not None:  # only the ones that started
                    thread.join(timeout=1)
            for pipe in (self.process.stdin, self.process.stdout, self.process.stderr):
                if pipe:
                    with contextlib.suppress(OSError):
                        pipe.close()

    def _end(self):
        if self.job:
            self.job.close()
        elif self.supervised:
            # The supervisor ends the server's group first, within its grace: an immediate SIGKILL
            # of the supervisor would leave the server, in a session of its own, running.
            try:
                terminate(self.process, supervised=True, wait=REAP_WAIT)
            finally:
                self._reclaim()
            return
        elif os.name != "nt":
            try:
                signal_owned_group(self.process, signal.SIGTERM)
                deadline = time.monotonic() + 0.15
                while not exited_unreaped(self.process) and time.monotonic() < deadline:
                    time.sleep(0.005)
                # Even an exited leader pins the group until both signals finish.
                signal_owned_group(self.process, signal.SIGKILL)
                self._reclaim()
            finally:
                self.process.wait(timeout=2)
            return
        else:
            self.process.kill()
        self.process.wait(timeout=2)

    def _reclaim(self):
        failed = []
        for pipe in (self.process.stdout, self.process.stderr):
            if pipe is not None:
                try:
                    cleanup_pipe(pipe.fileno())
                except (DomainError, OSError, ValueError) as exc:  # the other pipe is still reclaimed
                    failed.append(exc)
        if failed:
            raise failed[0]
