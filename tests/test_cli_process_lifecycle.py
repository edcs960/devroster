"""One lifecycle for AI CLI runs (T-39): however a run ends, nothing it started is left.

Real Python children stand in for the CLIs. Each grandchild records its pid and start identity
so the `finally` cleanup only ever kills that very process. Waits are deadline-style.
"""

import _thread
import codecs
import json
import os
import signal
import sqlite3
import subprocess
import sys
import time
from pathlib import Path

import pytest
from process_helpers import (
    GONE_WAIT,
    alive,
    cleanup_record,
    identity_source,
    recorded_pid,
    wait_gone,
)

from agent_dev.adapters import process_guard
from agent_dev.adapters.bounded_process import run_bounded
from agent_dev.domain.errors import DomainError, ErrorCode
from agent_dev.runners import process as lifecycle
from agent_dev.runners.process import decode, pin_executable, run_cli

posix = pytest.mark.skipif(os.name == "nt", reason="POSIX groups and signals; Windows uses the Job object")
PY = sys.executable


def spawner(record, *, then="exit", detach=False, close_output=False):
    """A CLI that leaves a grandchild (same group unless detached) and then exits or hangs."""
    grandchild = ("import os; " + ("os.close(1); os.close(2); " if close_output else "")
                  + identity_source(record) + "; import time; time.sleep(60)")  # fmt: skip
    return (
        "import os,subprocess,sys,time,pathlib\n"
        f"subprocess.Popen([sys.executable,'-c',{grandchild!r}]{', start_new_session=True' if detach else ''})\n"
        f"p=pathlib.Path({str(record)!r})\nwhile not p.exists(): time.sleep(0.01)\n"
        + {"exit": "print('done', flush=True)\n", "hang": "print('ready', flush=True)\ntime.sleep(60)\n"}[then]
    )


def run(script, tmp_path, **kwargs):
    kwargs.setdefault("timeout", 30)
    kwargs.setdefault("input_text", None)
    return run_cli([PY, "-c", script], env=None, cwd=tmp_path, **kwargs)


@posix
def test_normal_exit_ends_the_grandchild_before_returning(tmp_path):
    record = tmp_path / "grandchild.json"
    partial = []
    try:
        result = run(spawner(record), tmp_path, on_partial=partial.append)
        assert result.returncode == 0 and result.stdout == "done\n" and partial == []
        assert result.stats["stdout_bytes"] == 5
        assert wait_gone([recorded_pid(record)])
    finally:
        cleanup_record(record)


@posix
def test_a_detached_grandchild_holding_stdout_does_not_hang_the_run(tmp_path):
    record = tmp_path / "grandchild.json"
    try:
        started = time.monotonic()
        result = run(spawner(record, detach=True), tmp_path, timeout=60)
        assert result.returncode == 0 and time.monotonic() - started < 30  # no endless wait (§2.3)
        assert wait_gone([recorded_pid(record)])  # left the group but held our pipe: owned
    finally:
        cleanup_record(record)


@posix
def test_timeout_keeps_the_last_line_written_on_sigterm(tmp_path):
    script = (
        "import signal,sys,time\n"
        "def stop(*_):\n    print('{\"usage\": 7}', flush=True); sys.exit(0)\n"
        "signal.signal(signal.SIGTERM, stop)\nprint('ready', flush=True)\ntime.sleep(60)\n"
    )
    partial = []
    with pytest.raises(subprocess.TimeoutExpired) as timed_out:
        run(script, tmp_path, timeout=5, on_partial=partial.append)
    assert '{"usage": 7}' in timed_out.value.output and partial == [timed_out.value.output]


@posix
def test_a_cli_that_ignores_sigterm_is_killed_after_the_grace(tmp_path):
    record = tmp_path / "self.json"
    script = f"import signal,time; signal.signal(signal.SIGTERM, signal.SIG_IGN); {identity_source(record)}; time.sleep(60)"
    try:
        with pytest.raises(subprocess.TimeoutExpired):
            run(script, tmp_path, timeout=5, grace=0.3)
        assert not alive(recorded_pid(record))
    finally:
        cleanup_record(record)


@posix
def test_a_prompt_the_cli_never_reads_cannot_block_past_the_deadline(tmp_path):
    started = time.monotonic()
    with pytest.raises(subprocess.TimeoutExpired):
        run("import time; time.sleep(60)", tmp_path, input_text="x" * 8_000_000, timeout=1, grace=0.3)
    assert time.monotonic() - started < 20


@posix
def test_output_over_the_limit_stops_the_run_and_keeps_usage_once(tmp_path):
    partial = []
    with pytest.raises(DomainError) as refused:
        run("import sys\nwhile True: sys.stdout.write('x'*4096)", tmp_path, limit=100_000, on_partial=partial.append)
    assert refused.value.code == ErrorCode.INVALID_INPUT and "MB" in str(refused.value)
    assert len(partial) == 1 and len(partial[0]) <= 100_000


@posix
def test_a_long_line_never_reaches_the_live_log(tmp_path, monkeypatch):
    monkeypatch.setattr(lifecycle, "STDOUT_LINE_LIMIT", 1024)
    secret = "THINKING-" + "a" * 5000
    lines = []
    line = json.dumps({"type": "assistant", "thinking": secret})
    result = run(f"print({line!r}); print('after')", tmp_path, on_line=lambda stream, text: lines.append(text))
    assert secret in result.stdout  # kept for usage parsing
    assert not any("THINKING" in text for text in lines)
    assert any("실시간 로그에 표시하지 않습니다" in text for text in lines) and "after\n" in lines


@posix
def test_unbounded_stderr_without_newlines_keeps_only_the_tail(tmp_path):
    result = run("import sys; sys.stderr.write('e'*2_000_000); sys.stderr.write('END')", tmp_path, on_line=lambda *a: None)
    assert result.returncode == 0 and result.stderr.endswith("END") and len(result.stderr) <= lifecycle.STDERR_TAIL


@posix
def test_a_registration_failure_leaves_no_process(tmp_path):
    record = tmp_path / "grandchild.json"
    calls = []

    def refuse(pid, deadline):
        calls.append("start")
        raise DomainError(ErrorCode.POLICY_VIOLATION, "registry")

    try:
        with pytest.raises(DomainError):
            run(spawner(record, then="hang"), tmp_path, on_start=refuse,
                on_partial=lambda text: calls.append("partial"), on_end=lambda pid: calls.append("end"), grace=0.3)  # fmt: skip
        assert calls == ["start", "partial", "end"]
        if record.exists():
            assert wait_gone([recorded_pid(record)])
    finally:
        cleanup_record(record)


@posix
def test_ctrl_c_ends_the_tree_and_keeps_usage_after_cleanup(tmp_path):
    record = tmp_path / "grandchild.json"
    partial = []

    def on_line(stream, text):
        if text == "ready\n":
            _thread.interrupt_main()

    try:
        with pytest.raises(KeyboardInterrupt):
            run(spawner(record, then="hang"), tmp_path, on_line=on_line, on_partial=partial.append, grace=0.3)
        assert partial and "ready" in partial[0]
        assert wait_gone([recorded_pid(record)])
    finally:
        cleanup_record(record)


@pytest.mark.parametrize("size", [1, 2, 3, 7, 64])
def test_bytes_decode_like_the_previous_text_pipes(size):
    data = "a\r\nb\rc\n한글\r\n끝".encode() + b"\xff\xfe" + "마지막".encode()[:-1]
    expected = data.decode("utf-8", errors="replace").replace("\r\n", "\n").replace("\r", "\n")
    assert decode(data) == expected
    stream = lifecycle._Stream("stdout", keep=10**6, tail=0, line_limit=10**6, on_line=lambda s, t: lines.append(t))
    lines = []
    for start in range(0, len(data), size):
        stream.feed(data[start : start + size])
    stream.finish()
    assert "".join(lines) == expected


@posix
def test_the_cli_is_pinned_to_an_absolute_path_entry(tmp_path, monkeypatch):
    work, tools = tmp_path / "work", tmp_path / "tools"
    work.mkdir()
    tools.mkdir()
    for folder in (work, tools):
        fake = folder / "fakecli"
        fake.write_text("#!/bin/sh\n", encoding="utf-8")
        fake.chmod(0o755)
    monkeypatch.chdir(work)
    env = {"PATH": os.pathsep.join([".", "", str(tools)])}
    assert pin_executable(["fakecli", "--x"], env) == [str(tools / "fakecli"), "--x"]
    for wrong in (["./fakecli"], ["missing-cli"]):
        with pytest.raises(DomainError) as refused:
            pin_executable(wrong, env)
        assert "실행 파일을 찾지 못했습니다" in str(refused.value)


def lease_db(path, expires_at):
    with sqlite3.connect(path) as db:
        db.execute("CREATE TABLE leases(resource TEXT, holder TEXT, token INTEGER, expires_at REAL)")
        db.execute("INSERT INTO leases VALUES('r','h',1,?)", (expires_at,))


def guarded(db, script):
    return [PY, process_guard.__file__, "--parent", str(os.getpid()), "--db", str(db),
            "--resource", "r", "--holder", "h", "--token", "1", "--", PY, "-c", script]  # fmt: skip


@posix
def test_the_lease_supervisor_ends_the_cli_group_after_a_normal_exit(tmp_path):
    record, db = tmp_path / "grandchild.json", tmp_path / "lease.db"
    lease_db(db, time.time() + 600)
    try:
        result = run_cli(guarded(db, spawner(record)), env=None, cwd=tmp_path, input_text=None, timeout=30)
        assert result.returncode == 0 and "done" in result.stdout
        assert wait_gone([recorded_pid(record)])
    finally:
        cleanup_record(record)


@posix
def test_the_lease_supervisor_ends_the_cli_when_the_lease_expires(tmp_path):
    record, db = tmp_path / "grandchild.json", tmp_path / "lease.db"
    lease_db(db, time.time() + 600)

    def expire(stream, text):
        if text == "ready\n":
            with sqlite3.connect(db) as connection:
                connection.execute("UPDATE leases SET expires_at=0")

    try:
        run_cli(guarded(db, spawner(record, then="hang")), env=None, cwd=tmp_path, input_text=None,
                timeout=30, on_line=expire)  # fmt: skip
        assert wait_gone([recorded_pid(record)])
    finally:
        cleanup_record(record)


@posix
def test_terminate_tree_never_signals_a_reaped_child(monkeypatch):
    from agent_dev.adapters.process_group import terminate_tree

    child = subprocess.Popen([PY, "-c", "pass"], start_new_session=True)
    child.wait()
    monkeypatch.setattr(os, "killpg", lambda *a: pytest.fail("signalled a reusable PID"))
    terminate_tree(child)


def test_checks_left_running_fail_the_call(tmp_path):
    from agent_dev.adapters.cli_runner import CliRunnerAdapter

    adapter = CliRunnerAdapter.__new__(CliRunnerAdapter)
    adapter.CHECK_SETTLE = 0.2
    adapter._checks_folder = tmp_path
    adapter._checks_settled = False
    adapter._settle_checks()  # no records folder: nothing ran
    adapter._checks_settled = False  # a new call
    (tmp_path / "records").mkdir()
    (tmp_path / "records" / "1-x.json").write_text("{}", encoding="utf-8")
    with pytest.raises(DomainError) as refused:
        adapter._settle_checks()
    assert refused.value.code == ErrorCode.CAPABILITY_UNAVAILABLE
    adapter._checks_settled = False
    adapter._settle_checks(raising=False)  # on an error path the first error wins


@posix
def test_a_watched_gate_ends_when_its_parent_is_killed(tmp_path):
    record = tmp_path / "gate.json"
    script = identity_source(record) + "; import time; time.sleep(60)"
    helper = (
        "import sys\nfrom agent_dev.adapters.bounded_process import run_bounded\n"
        f"run_bounded([sys.executable,'-c',{script!r}], cwd={str(tmp_path)!r}, env=None, timeout=60, "
        f"limit=1000, watch_parent=True, record_dir={str(tmp_path / 'records')!r})\n"
    )
    parent = subprocess.Popen([PY, "-c", helper], cwd=os.getcwd())
    try:
        deadline = time.monotonic() + 30
        while not record.exists():
            assert time.monotonic() < deadline and parent.poll() is None
            time.sleep(0.02)
        parent.kill()
        parent.wait()
        assert wait_gone([recorded_pid(record)])
        # The supervisor removes its entry right after it reaped the gate.
        deadline = time.monotonic() + GONE_WAIT
        while list((tmp_path / "records").glob("*.json")):
            assert time.monotonic() < deadline, "the supervisor's wait entry was left behind"
            time.sleep(0.02)
    finally:
        cleanup_record(record)
        if parent.poll() is None:
            parent.kill()
            parent.wait()


@posix
def test_start_failures_keep_the_127_contract_and_remove_the_entry(tmp_path):
    records = tmp_path / "records"
    for supervised in (False, True):
        with pytest.raises(FileNotFoundError):
            run_bounded([str(tmp_path / "missing")], cwd=tmp_path, env=None, timeout=10, limit=100,
                        watch_parent=supervised, record_dir=records if supervised else None)  # fmt: skip
    assert not list(records.glob("*.json"))
    started = run_bounded([PY, "-c", "import sys; sys.exit(127)"], cwd=tmp_path, env=None, timeout=10,
                          limit=100, watch_parent=True)  # fmt: skip
    assert started.returncode == 127  # started, then 127: no exception
    killed = run_bounded([PY, "-c", "import os,signal; os.kill(os.getpid(), signal.SIGTERM)"], cwd=tmp_path,
                         env=None, timeout=10, limit=100, watch_parent=True)  # fmt: skip
    assert killed.returncode == -signal.SIGTERM


@posix
def test_the_supervisor_runs_as_a_script_without_the_package(tmp_path):
    result = subprocess.run(
        [PY, "-S", "-E", process_guard.__file__, "--parent", str(os.getpid()), "--", PY, "-c", "print('ok')"],
        cwd=tmp_path, capture_output=True, text=True, encoding="utf-8", timeout=30, check=False,
        env={"PATH": os.environ.get("PATH", "")},
    )  # fmt: skip
    assert result.returncode == 0 and result.stdout.strip() == "ok", result.stderr


@posix
def test_registry_lock_wait_is_bounded(tmp_path):
    import fcntl

    from agent_dev.storage.process_registry import ProcessRegistry

    path = tmp_path / "registry.json"
    registry = ProcessRegistry(path, lock_timeout=0.2)
    with open(str(path) + ".lock", "a+b") as held:
        fcntl.flock(held, fcntl.LOCK_EX)
        started = time.monotonic()
        with pytest.raises(TimeoutError):
            registry.register(task_id="T", phase="p", pid=1, command=["x"])
        assert time.monotonic() - started < 5


def test_decoder_matches_codecs_for_invalid_bytes():
    data = b"ok\x80\n"
    assert decode(data) == codecs.decode(data, "utf-8", errors="replace")


@posix
def test_a_detached_process_holding_only_stdin_cannot_block_cleanup(tmp_path):
    record = tmp_path / "holder.json"
    holder = "import os; os.close(1); os.close(2); " + identity_source(record) + "; import time; time.sleep(60)"
    script = (
        "import subprocess,sys,time,pathlib\n"
        f"subprocess.Popen([sys.executable,'-c',{holder!r}], start_new_session=True, stdin=sys.stdin)\n"
        f"p=pathlib.Path({str(record)!r})\nwhile not p.exists(): time.sleep(0.01)\nprint('done', flush=True)\n"
    )
    try:
        started = time.monotonic()
        result = run(script, tmp_path, input_text="x" * 4_000_000, timeout=60)
        assert result.returncode == 0 and time.monotonic() - started < 30  # the writer stopped
    finally:
        cleanup_record(record)  # left the group and our output pipes: out of reach (§4)


@posix
def test_permission_denied_keeps_the_127_contract_in_both_modes(tmp_path):
    script = tmp_path / "not-executable"
    script.write_text("#!/bin/sh\n", encoding="utf-8")
    script.chmod(0o644)
    for supervised in (False, True):
        with pytest.raises(PermissionError):
            run_bounded([str(script)], cwd=tmp_path, env=None, timeout=10, limit=100, watch_parent=supervised)


@posix
def test_a_watched_gate_that_times_out_is_ended_with_its_group(tmp_path):
    record = tmp_path / "gate-child.json"
    gate = (
        "import subprocess,sys,time,pathlib\n"
        f"subprocess.Popen([sys.executable,'-c',{(identity_source(record) + '; import time; time.sleep(60)')!r}])\n"
        "time.sleep(60)\n"
    )
    try:
        with pytest.raises(subprocess.TimeoutExpired):
            run_bounded([PY, "-c", gate], cwd=tmp_path, env=None, timeout=5, limit=1000, watch_parent=True)
        if record.exists():
            assert wait_gone([recorded_pid(record)])
    finally:
        cleanup_record(record)


@posix
def test_a_failed_start_hook_returns_without_waiting_for_readers(tmp_path):
    started = time.monotonic()
    with pytest.raises(DomainError):
        run("import time; time.sleep(60)", tmp_path, input_text="prompt", grace=0.3,
            on_start=lambda pid, deadline: (_ for _ in ()).throw(DomainError(ErrorCode.POLICY_VIOLATION, "x")))  # fmt: skip
    assert time.monotonic() - started < 5


@posix
def test_line_lengths_are_counted_without_a_live_log(tmp_path):
    result = run("print('a'*300); print('b'*20)", tmp_path)
    assert result.stats["longest_line"] == 300


def test_a_lock_error_that_is_not_contention_is_not_retried(tmp_path, monkeypatch):
    import errno

    from agent_dev.core import io as core_io

    calls = []

    def broken():
        calls.append(1)
        raise OSError(errno.ENOLCK, "no locks")

    started = time.monotonic()
    with pytest.raises(OSError) as raised:
        core_io._retry(broken, 5)
    assert raised.value.errno == errno.ENOLCK and len(calls) == 1 and time.monotonic() - started < 1


def test_a_failed_settle_does_not_wait_twice(tmp_path):
    from agent_dev.adapters.cli_runner import CliRunnerAdapter

    adapter = CliRunnerAdapter.__new__(CliRunnerAdapter)
    adapter.CHECK_SETTLE = 0.3
    adapter._checks_folder, adapter._checks_settled = tmp_path, False
    (tmp_path / "records").mkdir()
    (tmp_path / "records" / "1-x.json").write_text("{}", encoding="utf-8")
    with pytest.raises(DomainError):
        adapter._settle_checks()
    started = time.monotonic()
    adapter._settle_checks(raising=False)
    assert time.monotonic() - started < 0.1


windows = pytest.mark.skipif(os.name != "nt", reason="Windows Job object (portable CI)")


@posix
def test_a_watched_command_killed_by_sigkill_reports_minus_nine(tmp_path):
    result = run_bounded([PY, "-c", "import os,signal; os.kill(os.getpid(), signal.SIGKILL)"], cwd=tmp_path,
                         env=None, timeout=10, limit=100, watch_parent=True)  # fmt: skip
    assert result.returncode == -signal.SIGKILL and b"Traceback" not in result.output


@posix
@pytest.mark.parametrize("ending", ["exit", "timeout"])
def test_an_unproven_pipe_cleanup(tmp_path, monkeypatch, ending):
    def refuse(fd, sink=None):
        raise DomainError(ErrorCode.CAPABILITY_UNAVAILABLE, "unproven")

    monkeypatch.setattr(lifecycle, "cleanup_pipe", refuse)
    partial = []
    script = "print('usage', flush=True)" if ending == "exit" else "print('usage', flush=True); import time; time.sleep(60)"
    expected = DomainError if ending == "exit" else subprocess.TimeoutExpired
    with pytest.raises(expected) as raised:
        run(script, tmp_path, timeout=5, grace=0.3, on_partial=partial.append)
    if ending == "exit":
        assert raised.value.code == ErrorCode.CAPABILITY_UNAVAILABLE and str(raised.value) == lifecycle.NOT_PROVEN
    assert partial == ["usage\n"]  # usage kept once, the first error kept on a timeout


@posix
def test_a_killed_check_server_takes_its_running_check_with_it(tmp_path):
    from agent_dev.adapters import check_server

    record, records = tmp_path / "check.json", tmp_path / "records"
    check = {
        "name": "slow", "cwd": str(tmp_path), "timeout": 60, "record_dir": str(records),
        "command": [PY, "-c", identity_source(record) + "; import time; time.sleep(60)"],
    }  # fmt: skip
    config = tmp_path / "checks.json"
    config.write_text(json.dumps({"checks": [check], "max_calls": 10}), encoding="utf-8")
    server = subprocess.Popen([PY, "-m", "agent_dev.adapters.check_server", str(config)], stdin=subprocess.PIPE,
                              stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, text=True)  # fmt: skip
    try:
        assert server.stdin is not None
        for message in (
            {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}},
            {"jsonrpc": "2.0", "id": 2, "method": "tools/call",
             "params": {"name": check_server.TOOL, "arguments": {"gate": "slow"}}},
        ):  # fmt: skip
            server.stdin.write(json.dumps(message) + "\n")
            server.stdin.flush()
        deadline = time.monotonic() + 30
        while not record.exists():
            assert time.monotonic() < deadline and server.poll() is None
            time.sleep(0.02)
        assert list(records.glob("*.json"))  # the wait entry exists while the check runs
        server.kill()  # no handler runs: only the supervisor's parent watch can end the check
        server.wait()
        assert wait_gone([recorded_pid(record)])
        deadline = time.monotonic() + GONE_WAIT
        while list(records.glob("*.json")):
            assert time.monotonic() < deadline, "the wait entry outlived the check"
            time.sleep(0.02)
    finally:
        cleanup_record(record)
        if server.poll() is None:
            server.kill()
            server.wait()


@posix
def test_codex_never_leaves_its_answer_file_behind(tmp_path, monkeypatch):
    import tempfile

    from cli_fakes import route_runs

    from agent_dev.core.models import AgentConfig, PipelineStep, Task
    from agent_dev.runners.codex_cli import CodexCliRunner

    class Failing:
        pid, returncode = 4242, 1

        def __init__(self, *args, **kwargs):
            pass

        def communicate(self, **kwargs):
            return "", "boom"

    route_runs(monkeypatch, Failing)
    monkeypatch.setattr(CodexCliRunner, "ensure_required_mcp_servers", lambda self, step: None)
    step_id = "t39-" + os.urandom(4).hex()
    runner = CodexCliRunner({"workspace_path": str(tmp_path), "process_registry_path": str(tmp_path / "r.json")})
    with pytest.raises(RuntimeError):
        runner.run(Task.from_dict({"id": "T", "title": "x"}), AgentConfig("dev", "dev", "", True, ""),
                   PipelineStep(step_id, step_id, "out", "prompt"), "prompt")  # fmt: skip
    from agent_dev.core.cli_home import app_home

    assert not list(Path(tempfile.gettempdir()).glob(f"*-{step_id}-codex-output.md"))
    assert not list((app_home() / "cli" / "codex-output").iterdir())  # the run folder is gone (T-157)


@windows
def test_windows_job_ends_the_grandchild_after_a_normal_exit(tmp_path):
    record = tmp_path / "grandchild.json"
    try:
        result = run(spawner(record), tmp_path)
        assert result.returncode == 0
        assert wait_gone([recorded_pid(record)])
    finally:
        cleanup_record(record)


@windows
def test_windows_passes_a_large_prompt_through_the_gate(tmp_path):
    result = run("import sys; print(len(sys.stdin.read()))", tmp_path, input_text="x" * 3_000_000)
    assert result.stdout.strip() == "3000000"


@windows
def test_windows_pins_a_cmd_cli_from_an_absolute_path_entry(tmp_path, monkeypatch):
    tools, work = tmp_path / "tools", tmp_path / "work"
    tools.mkdir()
    work.mkdir()
    (tools / "fakecli.cmd").write_text("@echo off\r\n", encoding="utf-8")
    (work / "fakecli.cmd").write_text("@echo off\r\n", encoding="utf-8")
    monkeypatch.chdir(work)
    monkeypatch.setenv("PATH", os.pathsep.join([".", str(tools)]))
    assert pin_executable(["fakecli"], None)[0].lower() == str(tools / "fakecli.cmd").lower()
    with pytest.raises(DomainError):
        pin_executable(["C:fakecli"], None)  # drive-relative: resolved against a current folder


@pytest.mark.skipif(os.name == "nt", reason="parent mode is POSIX")
def test_a_sitecustomize_on_the_command_s_pythonpath_does_not_run_in_the_supervisor(tmp_path):
    """The supervisor is given the command's environment; its own Python ignores PYTHONPATH (T-137)."""
    from agent_dev.adapters.bounded_process import SUPERVISOR, supervisor_python

    evil, marker = tmp_path / "worktree", tmp_path / "ran"
    evil.mkdir()
    (evil / "sitecustomize.py").write_text(f"open({str(marker)!r}, 'a').write('x')\n", encoding="utf-8")
    env = {"PYTHONPATH": str(evil), "PATH": "/usr/bin:/bin"}
    tail = ["--parent", str(os.getpid()), "--", "/bin/sh", "-c", "exit 0"]
    subprocess.run([sys.executable, str(SUPERVISOR), *tail], env=env, timeout=30, check=False)
    assert marker.exists()  # the check itself works: a plain start runs it
    marker.unlink()
    done = subprocess.run([*supervisor_python(), *tail], env=env, timeout=30, check=False)
    assert done.returncode == 0 and not marker.exists()


def test_every_supervisor_starts_through_supervisor_python():
    """No launch site builds its own `python process_guard.py` (T-137), and every argv this Python
    starts (a list literal holding sys.executable, however it is split over lines) ignores the
    command's PYTHONPATH with -E or -I, except the bubblewrap probe that runs only `pass` (T-148)."""
    import ast

    root = Path(__file__).resolve().parents[1] / "agent_dev"
    found, starts = [], []
    for path in root.rglob("*.py"):
        text = path.read_text(encoding="utf-8")
        if path.name != "bounded_process.py" and ("process_guard.__file__" in text or 'with_name("process_guard.py")' in text):
            found.append(str(path.relative_to(root)))
        for node in ast.walk(ast.parse(text)):
            if not isinstance(node, ast.List):
                continue
            parts = [ast.unparse(item) for item in node.elts]
            if "sys.executable" not in parts:
                continue
            words = {item.value for item in node.elts if isinstance(item, ast.Constant)}
            if not words & {"-E", "-I"} and not ({"-c", "pass"} <= words and "__file__" not in parts):
                starts.append(f"{path.relative_to(root)}:{node.lineno}")
    assert found == [] and starts == []


def test_the_module_bootstrap_puts_the_package_folder_once_after_the_standard_library(tmp_path):
    from agent_dev.adapters.bounded_process import _RUN_MODULE

    (tmp_path / "probe.py").write_text("import json, sys; print(json.dumps(sys.path))\n", encoding="utf-8")
    run = subprocess.run([sys.executable, "-I", "-c", _RUN_MODULE, str(tmp_path), "probe"], capture_output=True,
                         text=True, timeout=30, check=True)  # fmt: skip
    path = json.loads(run.stdout)
    import site

    stdlib = os.path.dirname(os.__file__)
    known = {os.path.normcase(os.path.realpath(p)) for p in site.getsitepackages()}
    sites = [i for i, entry in enumerate(path) if os.path.normcase(os.path.realpath(entry)) in known]
    assert path.count(str(tmp_path)) == 1 and path.index(stdlib) < path.index(str(tmp_path))
    assert not sites or path.index(str(tmp_path)) < sites[0]
    # A folder already on the path (a wheel's site-packages) is not added again: `site` prints sys.path.
    again = subprocess.run([sys.executable, "-I", "-c", _RUN_MODULE, stdlib, "site"], capture_output=True, text=True,
                           timeout=30, check=True)  # fmt: skip
    assert again.stdout.splitlines().count(f"    {stdlib!r},") == 1, again.stdout


def test_a_package_folder_already_after_the_site_folders_is_still_put_first(tmp_path):
    """Another copy reached through an earlier site folder (another checkout's .pth) must not win (T-148)."""
    import site

    from agent_dev.adapters.bounded_process import _RUN_MODULE

    mine, other = tmp_path / "mine", tmp_path / "other"
    for folder, label in ((mine, "mine"), (other, "other")):
        (folder / "devroster_probe_pkg").mkdir(parents=True)
        (folder / "devroster_probe_pkg" / "__init__.py").write_text(f"WHO = {label!r}\n", encoding="utf-8")
        (folder / "devroster_probe_pkg" / "__main__.py").write_text("from devroster_probe_pkg import WHO\nprint(WHO)\n", encoding="utf-8")
    first_site = next(iter(site.getsitepackages()))
    # The bootstrap sees sys.path = [stdlib..., <site>, ..., other, mine]: put both after the site folder.
    code = (f"import sys; sys.path[:] = [p for p in sys.path if p not in ({str(mine)!r}, {str(other)!r})]"
            f" + [{str(other)!r}, {str(mine)!r}]; exec({_RUN_MODULE!r})")  # fmt: skip
    run = subprocess.run([sys.executable, "-I", "-c", code, str(mine), "devroster_probe_pkg"], capture_output=True,
                         text=True, timeout=30, check=False)  # fmt: skip
    assert run.stdout.strip() == "mine", (run.stdout, run.stderr, first_site)


@posix
@pytest.mark.parametrize("kind", ["fifo", "link", "large", "regular", "none"])
@pytest.mark.parametrize("returncode", [0, 1])
def test_codex_answer_file_is_its_own_and_never_followed_or_waited_on(tmp_path, monkeypatch, kind, returncode):
    """T-157: the answer file is in DevRoster's own CLI folder (not the temporary folder every Codex
    sandbox may write); a FIFO, a link or an oversized file there is never waited on or followed."""
    from cli_fakes import route_runs

    from agent_dev.core.cli_home import app_home
    from agent_dev.core.models import AgentConfig, PipelineStep, Task
    from agent_dev.runners import common
    from agent_dev.runners.codex_cli import CodexCliRunner
    from agent_dev.runners.common import CliRunFailed

    outside = tmp_path / "outside.txt"
    outside.write_text("OUTSIDE-ANSWER", encoding="utf-8")
    monkeypatch.setattr(common, "ANSWER_LIMIT", 16)
    seen = []

    class Fake:
        pid = 4242

        def __init__(self, command, **kwargs):
            self.returncode = returncode
            answer = Path(command[command.index("--output-last-message") + 1])
            seen.append(answer)
            if kind == "fifo":
                os.mkfifo(answer)
            elif kind == "link":
                answer.symlink_to(outside)
            elif kind == "large":
                answer.write_text("x" * 100, encoding="utf-8")
            elif kind == "regular":
                answer.write_text("the answer", encoding="utf-8")

        def communicate(self, **kwargs):
            return "stdout text", "err"

    route_runs(monkeypatch, Fake)
    monkeypatch.setattr(CodexCliRunner, "ensure_required_mcp_servers", lambda self, step: None)
    runner = CodexCliRunner({"workspace_path": str(tmp_path), "process_registry_path": str(tmp_path / "r.json")})
    def run():  # in a thread with a time limit: a read that waits on the FIFO fails, never hangs
        import threading

        outcome = {}

        def target():
            try:
                outcome["value"] = runner.run(Task.from_dict({"id": "T", "title": "x"}), AgentConfig("dev", "dev", "", True, ""),
                                              PipelineStep("s", "s", "out", "prompt"), "prompt")  # fmt: skip
            except BaseException as error:  # noqa: BLE001 -- raised again in the test thread
                outcome["error"] = error

        worker = threading.Thread(target=target, daemon=True)
        worker.start()
        worker.join(15)
        if worker.is_alive():
            os.close(os.open(seen[0], os.O_WRONLY | os.O_NONBLOCK))  # let the hung read go
            worker.join(5)
            pytest.fail("the answer file was waited on")
        if "error" in outcome:
            raise outcome["error"]
        return outcome["value"]

    if returncode:
        with pytest.raises(CliRunFailed) as failed:
            run()
        assert "OUTSIDE-ANSWER" not in str(failed.value)
    elif kind in {"fifo", "link", "large"}:
        with pytest.raises(DomainError, match="마지막 답 파일"):
            run()
    else:
        assert run() == {"regular": "the answer", "none": "stdout text"}[kind]
    assert seen and seen[0].parent.parent == app_home() / "cli" / "codex-output"
    assert not seen[0].parent.exists()  # removed afterwards
