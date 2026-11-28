"""Fake AI CLI runs for runner tests (T-39): runners start CLIs only through process.run_cli.

``route_runs(monkeypatch, popen)`` keeps the tests' existing Popen-style fakes: every run_cli
call builds ``popen(command, **kwargs)`` and drives it with ``communicate`` the way the runners
used to, calling ``on_start``/``on_partial``/``on_end`` in run_cli's order. The executable is not
pinned (fake commands are not installed), so argv assertions see the configured name.
"""

import subprocess
import time

from agent_dev.runners import process as lifecycle


def route_runs(monkeypatch, popen, *, on_call=None):
    calls = []

    def run_cli(command, *, env, cwd, input_text, timeout, on_line=None, on_start=None,
                on_partial=None, on_end=None, **_unused):  # fmt: skip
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
            raise
        finally:
            if on_end is not None:
                on_end(pid)
        stdout, stderr = stdout or "", stderr or ""
        if on_line is not None:
            for line in stdout.splitlines(True):
                on_line("stdout", line)
        return lifecycle.CliRun(process.returncode, stdout, stderr, {})

    monkeypatch.setattr(lifecycle, "run_cli", run_cli)
    monkeypatch.setattr(lifecycle, "pin_executable", lambda command, env: list(command))
    return calls
