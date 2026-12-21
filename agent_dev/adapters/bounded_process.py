"""Subprocess output with a fixed memory budget and one wall-clock deadline."""

import io
import json
import logging
import os
import selectors
import signal
import subprocess
import sys
import threading
import time
import uuid
from contextlib import nullcontext
from dataclasses import dataclass
from pathlib import Path
from typing import cast

from agent_dev.adapters.pipe_ownership import cleanup_pipe, spawn
from agent_dev.adapters.process_group import (  # re-exported: stdio_transport and tests import them here
    GroupPinUnavailable,
    exited_unreaped,
    pin_check,
    signal_owned_group,
    terminate_tree,
)
from agent_dev.adapters.sandbox_cache_use import fds, guard_args
from agent_dev.domain.errors import DomainError, ErrorCode

logger = logging.getLogger(__name__)


def wait_options():
    """Fail before spawning when the group cannot be pinned (Korean DomainError for callers)."""
    try:
        return pin_check()
    except GroupPinUnavailable:
        raise DomainError(
            ErrorCode.CAPABILITY_UNAVAILABLE,
            "회수 전 프로세스 그룹 소유권을 확인할 수 없습니다.",
        ) from None


@dataclass(frozen=True)
class ProcessOutput:
    returncode: int
    output: bytes
    truncated: bool
    overflow: bool


GUARD_GRACE = 2.0  # process_guard.GUARD_GRACE (the supervisor's own grace for the command)
SUPERVISOR = Path(__file__).with_name("process_guard.py")


def supervisor_python() -> list:
    """How every supervisor starts: -E ignores PYTHONPATH and the other PYTHON* variables a command
    may be given (a sitecustomize.py in the worktree would run before the supervisor), -s leaves
    out the user's site folder. The script's own folder stays first: DevRoster's adapters, which
    process_guard falls back to when the package is not importable (T-137)."""
    return [sys.executable, "-E", "-s", str(SUPERVISOR)]


# DevRoster's package folder goes just before the first site folder (site.getsitepackages(): also
# dist-packages and Windows' prefix), after the standard library; it is not added when it already
# comes by then (a wheel's folder is site-packages itself). A later copy (another checkout's .pth)
# cannot come first (T-148).
_RUN_MODULE = ("import os, runpy, site, sys; root, name = sys.argv[1:3]; del sys.argv[1:3]; "
               "same = lambda p: os.path.normcase(os.path.realpath(p)); sites = {same(p) for p in site.getsitepackages()}; "
               "first = next((i for i, p in enumerate(sys.path) if same(p) in sites), len(sys.path)); "
               "same(root) in [same(p) for p in sys.path[:first + 1]] or sys.path.insert(first, root); "
               "runpy.run_module(name, run_name='__main__', alter_sys=True)")  # fmt: skip


def module_python(module: str) -> list:
    """``python -m MODULE`` for a DevRoster module another program starts in a worktree (an AI
    CLI's MCP server): -m would put that folder first on sys.path, so a worktree's own
    ``agent_dev/`` would run instead. -I keeps the folder and PYTHONPATH out; DevRoster's own
    package folder is put in explicitly, before site-packages (T-137, T-148)."""
    return [sys.executable, "-I", "-c", _RUN_MODULE, str(Path(__file__).resolve().parents[2]), module]


def _terminate(process, supervised=False, wait=None):
    """End the process group (a supervisor first gets the grace to end its command's group);
    ``wait`` bounds the final reap (subprocess.TimeoutExpired past it)."""
    if os.name != "nt":
        if supervised and not exited_unreaped(process):
            # The supervisor ends the command's own group first; an immediate SIGKILL of the
            # supervisor would orphan that group (T-39).
            signal_owned_group(process, signal.SIGTERM)
            deadline = time.monotonic() + GUARD_GRACE + 1
            while time.monotonic() < deadline and not exited_unreaped(process):
                time.sleep(0.02)
        signal_owned_group(process, signal.SIGKILL)
    else:
        terminate_tree(process)
    process.wait(timeout=wait)


terminate = _terminate  # an MCP server's supervisor too (stdio_transport, T-125)


def _wait_entry(record_dir):
    """The caller's wait entry, created before the supervisor starts (T-39, D22)."""
    folder = Path(record_dir)
    folder.mkdir(parents=True, exist_ok=True)
    entry = folder / f"{os.getpid()}-{uuid.uuid4().hex}.json"
    scratch = entry.with_name(entry.name + ".tmp")
    scratch.write_text(json.dumps({"state": "starting", "caller": os.getpid(), "created": time.time()}), encoding="utf-8")
    os.replace(scratch, entry)
    return entry


def _status(fd, deadline):
    """The supervisor's one status line: ok / err N / unavailable; "" at EOF; None on timeout."""
    data = b""
    with selectors.DefaultSelector() as selector:
        selector.register(fd, selectors.EVENT_READ)
        while b"\n" not in data:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                return None
            if not selector.select(timeout=min(remaining, 0.05)):
                continue
            chunk = os.read(fd, 64)
            if not chunk:
                break
            data += chunk
    return data.decode("ascii", errors="replace").strip()


start_status = _status  # an MCP server's supervisor too (stdio_transport, T-125)


def guard_command(command, status_fd, *, keep=None, record=None, cpu_seconds=None, extra=()) -> list:
    """process_guard's parent-mode argv for ``command`` (POSIX)."""
    return [
        *supervisor_python(), "--parent", str(os.getpid()),
        "--status-fd", str(status_fd), *(["--record", str(record)] if record else []),
        *(["--cpu-seconds", str(int(cpu_seconds))] if cpu_seconds else []), *guard_args(keep), *extra, "--", *command,
    ]  # fmt: skip


def run_bounded(command, *, cwd, env, timeout, limit, tail=None, stderr=subprocess.STDOUT,
                watch_parent=False, record_dir=None, cpu_seconds=None, keep=None):  # fmt: skip
    """Keep a prefix, or a tail, and terminate on deadline or total byte limit.

    ``watch_parent`` (POSIX): the command runs under a supervisor that ends it when this process
    dies, so a check or the final gate never outlives DevRoster or the check server (T-39).
    ``record_dir``: a wait entry there exists until the command group is gone (D22).
    ``cpu_seconds`` (POSIX, supervised only): RLIMIT_CPU for the command (T-60).
    ``keep`` (supervised only): the isolation cache's use lock (T-111): a copy held by the
    supervisor until the command group is gone, and taken again by it for the command.
    """
    if os.name != "nt":
        wait_options()  # Fail before spawning if safe group pinning is unavailable.
    deadline = time.monotonic() + timeout
    supervised = watch_parent and os.name != "nt"
    if supervised:
        process, job = _supervised(command, cwd, env, stderr, deadline, timeout, record_dir, cpu_seconds, keep)
    else:
        process, job = spawn(
            command, cwd=cwd, env=env, stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE, stderr=stderr, start_new_session=os.name != "nt",
        )
    output = bytearray()
    total = 0
    overflow = threading.Event()
    drained = threading.Event()
    stop = threading.Event()
    errors = []

    def collect():
        nonlocal total
        try:
            assert process.stdout is not None
            stream = cast(io.BufferedReader, process.stdout)
            fd = stream.fileno()
            with selectors.DefaultSelector() if os.name != "nt" else nullcontext() as selector:
                if os.name != "nt" and selector is not None:
                    os.set_blocking(fd, False)
                    selector.register(fd, selectors.EVENT_READ)
                while not stop.is_set():
                    size = min(65536, limit + 1 - total)
                    if selector is not None:
                        if not selector.select(timeout=0.05):
                            continue
                        try:
                            chunk = os.read(fd, size)
                        except BlockingIOError:
                            continue
                    else:
                        chunk = stream.read1(size)
                    if not chunk:
                        break
                    total += len(chunk)
                    output.extend(chunk)
                    if tail is not None:
                        del output[:-tail]
                    if total > limit:
                        overflow.set()
                        break
        except OSError as exc:
            errors.append(exc)
        finally:
            drained.set()

    reader = threading.Thread(target=collect, daemon=True)
    try:
        reader.start()
        while True:
            if overflow.is_set():
                _terminate(process, supervised)
                break
            if drained.is_set() and (
                exited_unreaped(process) if os.name != "nt" else process.poll() is not None
            ):
                break
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise subprocess.TimeoutExpired(command, timeout)
            reader.join(timeout=min(0.02, remaining))
            if drained.is_set():
                time.sleep(min(0.01, remaining))
    finally:
        try:
            _terminate(process, supervised)
        finally:
            if job is not None:
                job.close()
            stop.set()
            if reader.ident is not None:
                reader.join(timeout=1)
            if process.stdout is not None:
                has_primary_error = sys.exc_info()[0] is not None
                try:
                    if os.name != "nt":
                        cleanup_pipe(process.stdout.fileno())
                except DomainError:
                    if not has_primary_error:
                        raise
                    logger.warning(
                        "Process cleanup could not be proven; preserving the original error."
                    )
                finally:
                    process.stdout.close()
    if errors:
        raise errors[0]
    return ProcessOutput(
        process.returncode, bytes(output[:limit]), total > (tail or limit), overflow.is_set()
    )


def _supervised(command, cwd, env, stderr, deadline, timeout, record_dir, cpu_seconds=None, keep=None):
    """Start ``command`` under process_guard's parent mode and wait for its start status."""
    entry = _wait_entry(record_dir) if record_dir else None
    read_end, write_end = os.pipe()
    guard = guard_command(command, write_end, keep=keep, record=entry, cpu_seconds=cpu_seconds)
    try:
        process, job = spawn(
            guard, cwd=cwd, env=env, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
            stderr=stderr, start_new_session=True, pass_fds=(write_end, *fds(keep)),
        )  # fmt: skip
    except BaseException:
        os.close(read_end)
        if entry is not None:
            entry.unlink(missing_ok=True)  # nothing was started
        raise
    finally:
        os.close(write_end)
    def abandon():
        _terminate(process, supervised=True)
        for pipe in (process.stdout, process.stderr):
            if pipe is not None:
                pipe.close()

    try:
        status = _status(read_end, deadline)
    except BaseException:  # SystemExit (a SIGTERM'd check server) or Ctrl+C while waiting
        abandon()
        raise
    finally:
        os.close(read_end)
    if status == "ok":
        return process, job

    if status is None:
        abandon()
        raise subprocess.TimeoutExpired(command, timeout)
    abandon()
    if status.startswith("err "):
        if entry is not None:
            entry.unlink(missing_ok=True)  # the command never started (we reaped the supervisor)
        code = int(status.split()[1] or 0)
        raise OSError(code, os.strerror(code))  # FileNotFoundError / PermissionError like Popen
    if status == "unavailable" and entry is not None:
        entry.unlink(missing_ok=True)
    raise DomainError(ErrorCode.CAPABILITY_UNAVAILABLE, "회수 전 프로세스 그룹 소유권을 확인할 수 없습니다.")
