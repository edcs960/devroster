"""CLI supervisor: end the provider's whole process group on exit, parent loss or lease loss.

Two modes share one structure (T-39, D2): the supervisor leads its own session and starts the
command in another session, observes the command's exit without reaping it (the group stays
pinned), and always ends that group before it exits itself, so "the supervisor is gone" means
"the command group was cleaned up".

- Lease mode (``--db --resource --holder --token``): runners, DAG verification, previews.
- Parent mode (``--parent`` only, POSIX): checks and the final verification gate end when the
  process that started them dies (``run_bounded(watch_parent=True)``). ``--status-fd`` reports
  whether the command started (``ok`` / ``err <errno>`` / ``unavailable``); ``--record`` is the
  wait entry the caller created before starting us, removed only after the command group is gone
  or when the command was never started.
"""

import argparse
import contextlib
import importlib
import json
import os
import signal
import sqlite3
import subprocess
import sys
import time
from pathlib import Path

if sys.platform != "win32":
    import resource

try:
    from agent_dev.adapters import sandbox_cache_use
    from agent_dev.adapters.process_group import (
        exited_unreaped,
        parent_alive,
        parent_gone,
        pin_check,
        signal_owned_group,
        terminate_tree,
    )
    from agent_dev.adapters.windows_launch import windows_command
except ImportError:  # started as a script without the package on sys.path (same folder)
    sandbox_cache_use = importlib.import_module("sandbox_cache_use")
    from process_group import (  # type: ignore[no-redef]
        exited_unreaped,
        parent_alive,
        parent_gone,
        pin_check,
        signal_owned_group,
        terminate_tree,
    )
    from windows_launch import windows_command  # type: ignore[no-redef]

__all__ = ["GUARD_GRACE", "WATCH_INTERVAL", "main", "parent_alive", "terminate_tree"]

# Shorter than every outer wait (runner GRACE 5 s, preview 5 s, verification 5 s) so the command
# group is never orphaned by an outer SIGKILL of the supervisor.
GUARD_GRACE = 2.0
WATCH_INTERVAL = 0.2


def _exited(child):
    return exited_unreaped(child) if os.name != "nt" else child.poll() is not None


def shutdown(child, grace=GUARD_GRACE):
    """End the command group and reap the command; idempotent."""
    if child.returncode is not None:
        return
    if os.name == "nt":
        terminate_tree(child)
        child.wait()
        return
    if not exited_unreaped(child):
        signal_owned_group(child, signal.SIGTERM)
        deadline = time.monotonic() + grace
        while time.monotonic() < deadline and not exited_unreaped(child):
            time.sleep(0.02)
    # Exited (or did not within the grace): pinned group, then reap (D13: no wait once exited).
    signal_owned_group(child, signal.SIGKILL)
    child.wait()


def _lease_valid(args):
    try:
        connection = sqlite3.connect(Path(args.db).resolve().as_uri() + "?mode=ro", uri=True, timeout=1)
        try:
            row = connection.execute(
                "SELECT holder,token,expires_at FROM leases WHERE resource=?", (args.resource,)
            ).fetchone()
        finally:
            connection.close()
    except (OSError, sqlite3.Error):
        return False
    return bool(row and row[0] == args.holder and row[1] == args.token and row[2] > time.time())


def _write_status(fd, text):
    if fd is None:
        return
    with contextlib.suppress(OSError):
        os.write(fd, (text + "\n").encode("ascii"))
    with contextlib.suppress(OSError):
        os.close(fd)


def _note_record(path):
    """Add our identity to the caller's wait entry (diagnostics only, atomic replace)."""
    if not path:
        return
    with contextlib.suppress(OSError, ValueError):
        record = Path(path)
        value = json.loads(record.read_text(encoding="utf-8"))
        value.update(state="supervising", supervisor=os.getpid(), supervisor_started=time.time())
        scratch = record.with_name(record.name + ".tmp")
        scratch.write_text(json.dumps(value), encoding="utf-8")
        os.replace(scratch, record)


def _drop_record(path):
    if path:
        with contextlib.suppress(OSError):
            Path(path).unlink()


def _detach_stdio():
    null = os.open(os.devnull, os.O_RDWR)
    try:
        for fd in (0, 1, 2):
            os.dup2(null, fd)
    finally:
        os.close(null)


def cpu_limit(seconds):
    """preexec_fn setting RLIMIT_CPU for the command (inherited by its children; T-60, D-10).

    Kept within an existing hard limit so a parent that already limits CPU time never makes the
    command fail to start. This supervisor is single-threaded, so preexec_fn is safe here."""
    if sys.platform == "win32":
        raise OSError("RLIMIT_CPU is not available on Windows")

    def apply():
        _, hard = resource.getrlimit(resource.RLIMIT_CPU)
        new_hard = seconds + 5 if hard == resource.RLIM_INFINITY else min(seconds + 5, hard)
        resource.setrlimit(resource.RLIMIT_CPU, (min(seconds, new_hard), new_hard))

    return apply


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--parent", type=int, required=True)
    parser.add_argument("--db")
    parser.add_argument("--resource")
    parser.add_argument("--holder")
    parser.add_argument("--token", type=int)
    parser.add_argument("--status-fd", type=int)
    parser.add_argument("--record")
    parser.add_argument("--cpu-seconds", type=int)
    parser.add_argument("--keep-lock")  # the isolation cache's use lock, taken again for the command (T-111)
    # An MCP server talks over the pipes it inherits (T-125): the supervisor lets its own copies go
    # once the server has them, so the client sees the server's EOF and a closed stdin at once.
    parser.add_argument("--detach-stdio", action="store_true")
    parser.add_argument("command", nargs=argparse.REMAINDER)
    args = parser.parse_args()
    lease = [args.db, args.resource, args.holder, args.token]
    if any(value is not None for value in lease) and not all(value is not None for value in lease):
        parser.error("lease arguments must be given together")
    leased = args.db is not None
    if not leased and os.name == "nt":
        parser.error("parent mode is POSIX only")
    command = args.command[1:] if args.command[:1] == ["--"] else args.command

    stop = {"signal": None}

    def requested(signum, _frame):  # only a flag: cleanup runs in the loop below
        stop["signal"] = signum

    # Before Popen: a SIGTERM that arrives while the command starts is never lost.
    signal.signal(signal.SIGTERM, requested)
    signal.signal(signal.SIGINT, requested)
    if os.name != "nt":
        try:
            pin_check()
        except OSError:
            _drop_record(args.record)  # never started: the caller must not wait for it
            _write_status(args.status_fd, "unavailable")
            return 125
    if stop["signal"] is not None or parent_gone(args.parent):
        _drop_record(args.record)  # never started: nothing to clean up
        _write_status(args.status_fd, "unavailable")
        return 125
    _note_record(args.record)
    if stop["signal"] is not None or parent_gone(args.parent):  # re-checked right before (D22)
        _drop_record(args.record)
        _write_status(args.status_fd, "unavailable")
        return 125
    try:
        limit = cpu_limit(args.cpu_seconds) if args.cpu_seconds and os.name != "nt" else None
        # Single-threaded supervisor: preexec_fn is safe here (see cpu_limit).
        kept = sandbox_cache_use.hold_for_command(args.keep_lock) if args.keep_lock and os.name != "nt" else None
        child = subprocess.Popen(windows_command(command), start_new_session=True, preexec_fn=limit,  # noqa: PLW1509
                                 pass_fds=(kept.fd,) if kept else ())  # fmt: skip
        if kept:
            kept.close()  # the command holds its own; the supervisor keeps the one it was given
    except OSError as exc:
        _drop_record(args.record)
        _write_status(args.status_fd, f"err {exc.errno or 0}")
        return 127
    _write_status(args.status_fd, "ok")
    try:
        if args.detach_stdio:  # inside: a failure here still ends the command group below
            _detach_stdio()
        while not _exited(child):
            if stop["signal"] is not None or parent_gone(args.parent):
                break
            if leased and not _lease_valid(args):
                break
            time.sleep(WATCH_INTERVAL)
    finally:
        shutdown(child)
        _drop_record(args.record)  # only now: the command group is gone
    code = child.returncode
    if not leased and code is not None and code < 0 and os.name != "nt":
        # Same returncode for the caller as a directly started command (-N).
        with contextlib.suppress(OSError, ValueError):  # SIGKILL/SIGSTOP cannot be changed
            signal.signal(-code, signal.SIG_DFL)
        os.kill(os.getpid(), -code)
    return code


if __name__ == "__main__":
    sys.exit(main())
