"""Fake AI CLI runs for runner tests (T-39): runners start CLIs only through process.run_cli.

``route_runs(monkeypatch, popen)`` keeps the tests' existing Popen-style fakes: every run_cli
call builds ``popen(command, **kwargs)`` and drives it with ``communicate`` the way the runners
used to, calling ``on_start``/``on_partial``/``on_end`` in run_cli's order. The executable is not
pinned (fake commands are not installed), so argv assertions see the configured name.

T-143 FP1: the output of every fake run is replayed into the run's decoy scanner in 7-byte
pieces (also a timeout's partial output), so the whole suite measures false matches on real
fake outputs; ``COUNTS`` says how much was replayed on which path.
"""

import subprocess
import time

from agent_dev.domain.honeytoken import HoneytokenTripped
from agent_dev.runners import process as lifecycle

COUNTS = {"calls": 0, "bytes": 0, "ok": 0, "nonzero": 0, "timeout": 0}


def replay(watch, stdout, stderr, path):
    """Feed a fake run's output to the run's scanner like the real readers do; a match raises
    like the real run (recorded first)."""
    if watch is None:
        return
    COUNTS["calls"] += 1
    COUNTS[path] += 1
    for name, text in (("stdout", stdout), ("stderr", stderr)):
        data = text if isinstance(text, bytes) else (text or "").encode("utf-8", "surrogatepass")
        COUNTS["bytes"] += len(data)
        stream = watch.scanner.stream()
        for start in range(0, len(data), 7):
            hit = stream.feed(data[start : start + 7])
            if hit is not None:
                if watch.on_trip is not None:
                    watch.on_trip(hit, name, stdout if isinstance(stdout, str) else "")
                raise HoneytokenTripped(hit, stream=name, tool=watch.tool)


def route_runs(monkeypatch, popen, *, on_call=None):
    calls = []

    def run_cli(command, *, env, cwd, input_text, timeout, on_line=None, on_start=None,
                on_partial=None, on_end=None, watch=None, **_unused):  # fmt: skip
        if on_call is not None:
            on_call(command, env, cwd, input_text)
        calls.append({"command": command, "env": env, "cwd": cwd, "input": input_text})
        process = popen(
            list(command), env=env, cwd=cwd, text=True, encoding="utf-8", errors="replace",
            stdin=subprocess.DEVNULL if input_text is None else subprocess.PIPE,
            stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        )  # fmt: skip
        pid = getattr(process, "pid", 0)
        if on_start is not None:
            on_start(pid, time.monotonic() + timeout)
        try:
            kwargs = {} if input_text is None else {"input": input_text}
            stdout, stderr = process.communicate(timeout=timeout, **kwargs)
        except subprocess.TimeoutExpired as exc:
            if on_partial is not None:
                on_partial(exc.output or "")
            replay(watch, exc.output, exc.stderr, "timeout")
            raise
        finally:
            if on_end is not None:
                on_end(pid)
        stdout, stderr = stdout or "", stderr or ""
        replay(watch, stdout, stderr, "ok" if process.returncode == 0 else "nonzero")
        if on_line is not None:
            for line in stdout.splitlines(True):
                on_line("stdout", line)
        return lifecycle.CliRun(process.returncode, stdout, stderr, {})

    monkeypatch.setattr(lifecycle, "run_cli", run_cli)
    monkeypatch.setattr(lifecycle, "pin_executable", lambda command, env: list(command))
    return calls
