"""T-39 acceptance through the real entry points: the adapter with a real check server, the three
runners with a fake CLI executable, the supervisor's start race, and the run_cli edges found in
review (Ctrl+C during cleanup, cut output, the single deadline, a pinned batch file).

Real Python children stand in for the CLIs; every recorded process is killed in `finally` only
when its start identity still matches (process_helpers).
"""

import _thread
import contextlib
import errno
import json
import os
import signal
import subprocess
import sys
import threading
import time
from pathlib import Path
from types import SimpleNamespace

import pytest
from process_helpers import (
    GONE_WAIT,
    alive,
    cleanup_record,
    identity_source,
    recorded_pid,
    wait_gone,
)

from agent_dev.adapters import bounded_process, process_guard
from agent_dev.domain.errors import DomainError, ErrorCode
from agent_dev.runners import process as lifecycle
from agent_dev.runners.process import run_cli

posix = pytest.mark.skipif(os.name == "nt", reason="POSIX groups and signals; Windows uses the Job object")
PY = sys.executable
ROOT = str(Path(process_guard.__file__).parents[2])  # this checkout, for child Pythons


def run(script, tmp_path, **kwargs):
    kwargs.setdefault("timeout", 30)
    kwargs.setdefault("input_text", None)
    return run_cli([PY, "-c", script], env=None, cwd=tmp_path, **kwargs)


def wait_for(path, deadline=30, alive_process=None):
    end = time.monotonic() + deadline
    while not Path(path).exists():
        assert time.monotonic() < end and (alive_process is None or alive_process.poll() is None)
        time.sleep(0.02)


# --- run_cli edges ---------------------------------------------------------------------------


def user_handler(signum, frame):  # an application's own Ctrl+C handler that raises
    raise KeyboardInterrupt("user handler")


@pytest.fixture
def sigint_handler():
    saved = signal.getsignal(signal.SIGINT)
    yield
    signal.signal(signal.SIGINT, saved)


@posix
@pytest.mark.parametrize("how", ["interrupt_main", "real_sigint", "user_handler"])
def test_ctrl_c_during_the_cleanup_does_not_cut_it_short(tmp_path, how, sigint_handler):
    record = tmp_path / "self.json"
    script = f"import signal,time; signal.signal(signal.SIGTERM, signal.SIG_IGN); {identity_source(record)}; time.sleep(60)"
    calls = []
    if how == "user_handler":
        signal.signal(signal.SIGINT, user_handler)
    send = _thread.interrupt_main if how == "interrupt_main" else (lambda: os.kill(os.getpid(), signal.SIGINT))
    expected_handler = user_handler if how == "user_handler" else signal.default_int_handler
    # Deadline at 1 s, then SIGTERM and a 1.5 s grace: the interrupt lands inside the grace.
    timer = threading.Timer(1.6, send)
    timer.start()
    started = time.monotonic()
    try:
        with pytest.raises(KeyboardInterrupt) as raised:
            run(script, tmp_path, timeout=1, grace=1.5,
                on_partial=lambda text: calls.append("partial"), on_end=lambda pid: calls.append("end"))  # fmt: skip
        if how == "user_handler":
            assert str(raised.value) == "user handler"  # the application's own handler ran
        assert time.monotonic() - started >= 2.4  # not cut short: the whole grace ran
        assert not alive(recorded_pid(record))  # SIGKILLed after the grace, not left running
        assert calls == ["partial", "end"]
        assert signal.getsignal(signal.SIGINT) is expected_handler  # restored
    finally:
        timer.cancel()
        cleanup_record(record)


@posix
def test_a_handler_that_does_not_raise_lets_the_run_finish(tmp_path, sigint_handler):
    seen = []
    signal.signal(signal.SIGINT, lambda signum, frame: seen.append(signum))
    timer = threading.Timer(0.3, lambda: os.kill(os.getpid(), signal.SIGINT))
    timer.start()
    try:
        result = run("import time; time.sleep(1); print('done')", tmp_path)
    finally:
        timer.cancel()
    assert result.stdout == "done\n" and seen == [signal.SIGINT]  # delivered once, in the watch loop


@posix
def test_ctrl_c_just_before_the_handler_is_restored_never_reaches_the_next_run(tmp_path, monkeypatch):
    original = signal.signal

    def restore_after_ctrl_c(signum, handler):
        if signum == signal.SIGINT and handler is signal.default_int_handler:
            os.kill(os.getpid(), signal.SIGINT)  # lands on the noting handler, right before restore
        return original(signum, handler)

    monkeypatch.setattr(signal, "signal", restore_after_ctrl_c)
    with pytest.raises(KeyboardInterrupt):
        run("print('first')", tmp_path)  # this run is the one interrupted
    monkeypatch.setattr(signal, "signal", original)
    assert run("print('second')", tmp_path).stdout == "second\n"  # nothing carried over


@posix
def test_a_second_ctrl_c_right_after_the_restore_leaves_no_note_behind(tmp_path, monkeypatch):
    original = signal.signal

    def ctrl_c_around_restore(signum, handler):
        if signum != signal.SIGINT or handler is not signal.default_int_handler:
            return original(signum, handler)
        os.kill(os.getpid(), signal.SIGINT)  # first: noted
        previous = original(signum, handler)
        os.kill(os.getpid(), signal.SIGINT)  # second: the restored handler raises here
        return previous

    monkeypatch.setattr(signal, "signal", ctrl_c_around_restore)
    with pytest.raises(KeyboardInterrupt):
        run("print('first')", tmp_path)
    monkeypatch.setattr(signal, "signal", original)
    assert not lifecycle._DeferredInterrupt._noted
    assert run("print('second')", tmp_path).stdout == "second\n"  # nothing carried over


@posix
def test_a_run_interrupted_inside_on_partial_still_unregisters_the_outer_run(tmp_path):
    calls = []

    def outer_partial(text):
        calls.append("outer_partial")
        timer = threading.Timer(0.3, lambda: os.kill(os.getpid(), signal.SIGINT))
        timer.start()
        try:
            run("import time; time.sleep(60)", tmp_path, timeout=10, grace=0.3,
                on_end=lambda pid: calls.append("inner_end"))  # fmt: skip
        finally:
            timer.cancel()

    with pytest.raises(KeyboardInterrupt):
        run("import time; time.sleep(60)", tmp_path, timeout=1, grace=0.3,
            on_partial=outer_partial, on_end=lambda pid: calls.append("outer_end"))  # fmt: skip
    assert calls == ["outer_partial", "inner_end", "outer_end"]


@posix
def test_ctrl_c_reaches_a_run_started_inside_another(tmp_path):
    """A run started from a callback of another (nested) reacts at once; both are cleaned up."""
    outer_record, inner_record = tmp_path / "outer.json", tmp_path / "inner.json"
    inner_seen = []

    def start_inner(pid, deadline):
        timer = threading.Timer(0.3, lambda: os.kill(os.getpid(), signal.SIGINT))
        timer.start()
        started = time.monotonic()
        try:
            run(f"{identity_source(inner_record)}; import time; time.sleep(60)", tmp_path, timeout=10, grace=0.3)
        except KeyboardInterrupt:
            inner_seen.append(time.monotonic() - started)
            raise
        finally:
            timer.cancel()

    try:
        with pytest.raises(KeyboardInterrupt):
            run(f"{identity_source(outer_record)}; import time; time.sleep(60)", tmp_path, timeout=30,
                grace=0.3, on_start=start_inner)  # fmt: skip
        assert inner_seen and inner_seen[0] < 5  # not only at the inner deadline (10 s)
        for record in (outer_record, inner_record):
            if record.exists():
                assert not alive(recorded_pid(record))
        assert signal.getsignal(signal.SIGINT) is signal.default_int_handler
    finally:
        cleanup_record(outer_record)
        cleanup_record(inner_record)


@posix
def test_ctrl_c_while_the_cli_starts_is_raised_after_cleanup(tmp_path, monkeypatch):
    record = tmp_path / "self.json"
    original = lifecycle.spawn_cli

    def interrupted_spawn(*args, **kwargs):
        started = original(*args, **kwargs)
        os.kill(os.getpid(), signal.SIGINT)  # arrives before run_cli holds the process
        return started

    monkeypatch.setattr(lifecycle, "spawn_cli", interrupted_spawn)
    try:
        with pytest.raises(KeyboardInterrupt):
            run(f"{identity_source(record)}; import time; time.sleep(60)", tmp_path, grace=0.3)
        if record.exists():
            assert not alive(recorded_pid(record))
    finally:
        cleanup_record(record)


@posix
@pytest.mark.parametrize("provider", ["claude_cli", "codex_cli"])
def test_a_cut_reasoning_event_never_reaches_the_live_log(tmp_path, provider):
    from agent_dev.adapters import live_log as logs

    marker = "REASONING-" + os.urandom(4).hex()
    event = (
        {"type": "assistant", "message": {"content": [{"type": "thinking", "thinking": marker + " more"}]}}
        if provider == "claude_cli"
        else {"type": "item.completed", "item": {"type": "reasoning", "text": marker + " more"}}
    )
    cut = json.dumps(event)[: json.dumps(event).index(marker) + len(marker)]  # stops mid string
    path = tmp_path / ".attempts" / "A1.log"
    log = logs.LiveLog(path, provider)
    script = f"import sys,time; sys.stdout.write({cut!r}); sys.stdout.flush(); print('ready', file=sys.stderr, flush=True); time.sleep(60)"
    with pytest.raises(subprocess.TimeoutExpired):
        run(script, tmp_path, timeout=2, grace=0.3, on_line=log.write)
    text = logs.read(path)[0]
    assert marker not in text and "표시하지 않습니다" in text


# The first line reaches the (stuck) live log alone; the rest waits in the pipe, small enough
# for any pipe buffer so the CLI exits while its reader is still busy.
TWO_PARTS = "import sys,time; t={lines!r}; i=t.index(chr(10))+1; sys.stdout.write(t[:i]); sys.stdout.flush(); time.sleep(0.2); sys.stdout.write(t[i:]); sys.stdout.flush()"


@posix
def test_a_reader_stopped_before_eof_still_returns_everything_written(tmp_path, monkeypatch):
    monkeypatch.setattr(lifecycle, "DRAIN_AFTER_EXIT", 0.1)
    first = []

    def slow(stream, line):  # a live log stuck in its first write
        if not first:
            first.append(line)
            time.sleep(1.0)

    lines = "".join(f"line {n}\n" for n in range(40))
    result = run(TWO_PARTS.format(lines=lines), tmp_path, on_line=slow)
    assert result.stdout == lines  # the stopped reader's rest was read, not discarded


@posix
def test_bytes_read_by_the_pipe_cleanup_are_counted(tmp_path, monkeypatch):
    def late_writer(fd, sink=None):  # a holder outside the group wrote after the reader stopped
        if sink is not None:
            sink(b"x" * 50)

    monkeypatch.setattr(lifecycle, "cleanup_pipe", late_writer)
    with pytest.raises(DomainError) as refused:
        run("print('ok')", tmp_path, limit=20)
    assert refused.value.code == ErrorCode.INVALID_INPUT  # counted, so over the limit


def test_a_stream_without_end_of_file_is_never_a_success():
    out = lifecycle._Stream("stdout", keep=100, tail=0, line_limit=100, on_line=None)
    err = lifecycle._Stream("stderr", keep=0, tail=100, line_limit=100, on_line=None)
    out.eof = True
    refused = lifecycle._verdict((out, err), False, 100)
    assert isinstance(refused, DomainError) and str(refused) == lifecycle.OUTPUT_CUT
    err.eof = True
    assert lifecycle._verdict((out, err), False, 100) is None


@posix
def test_the_pipe_cleanup_hands_every_byte_to_the_sink():
    from agent_dev.adapters.pipe_ownership import cleanup_pipe

    read_end, write_end = os.pipe()
    try:
        os.write(write_end, b"tail bytes")
        os.close(write_end)
        write_end = None
        kept = []
        cleanup_pipe(read_end, sink=kept.append)
        assert b"".join(kept) == b"tail bytes"
    finally:
        os.close(read_end)
        if write_end is not None:
            os.close(write_end)


@posix
def test_an_exit_seen_only_after_the_deadline_is_a_timeout(tmp_path):
    with pytest.raises(subprocess.TimeoutExpired):
        run("print('done')", tmp_path, timeout=1, on_start=lambda pid, deadline: time.sleep(1.5))


@posix
def test_a_last_chunk_handled_after_the_exit_still_overflows(tmp_path, monkeypatch):
    original = lifecycle._Stream.feed

    def late(self, chunk):
        time.sleep(0.3)  # the main loop sees the exit before this chunk is counted
        original(self, chunk)

    monkeypatch.setattr(lifecycle._Stream, "feed", late)
    with pytest.raises(DomainError) as refused:
        run("import sys; sys.stdout.write('x'*1001)", tmp_path, limit=1000)
    assert refused.value.code == ErrorCode.INVALID_INPUT


@posix
def test_a_read_error_is_never_a_success(tmp_path, monkeypatch):
    def broken(self, chunk):
        raise OSError(errno.EIO, "read failed")

    monkeypatch.setattr(lifecycle._Stream, "feed", broken)
    with pytest.raises(OSError) as raised:
        run("print('answer')", tmp_path)
    assert raised.value.errno == errno.EIO


def test_a_pinned_batch_file_keeps_the_cmd_quoting_whatever_the_child_pathext(tmp_path, monkeypatch):
    from agent_dev.adapters.windows_launch import UnsafeBatchArgument, windows_command

    script = tmp_path / "cli.cmd"
    script.write_text("@echo off\n", encoding="utf-8")
    monkeypatch.setenv("PATHEXT", ".EXE")  # the bootstrap's own environment knows no .CMD
    line = windows_command([str(script), "a&calc"], nt=True)
    assert isinstance(line, str) and "/c" in line and '"a&calc"' in line
    with pytest.raises(UnsafeBatchArgument):
        windows_command([str(script), "%PATH%"], nt=True)


# --- the supervisor's start status (§5-16) ---------------------------------------------------


@posix
def test_a_supervisor_that_dies_before_its_status_is_126(tmp_path, monkeypatch):
    from agent_dev.adapters import check_server

    silent = tmp_path / "silent_guard.py"
    silent.write_text("import sys\nsys.exit(3)\n", encoding="utf-8")
    monkeypatch.setattr(bounded_process, "SUPERVISOR", silent)
    marker = tmp_path / "ran"
    command = [PY, "-c", f"open({str(marker)!r}, 'w').close()"]
    with pytest.raises(DomainError) as refused:
        bounded_process.run_bounded(command, cwd=tmp_path, env=None, timeout=10, limit=100, watch_parent=True)
    assert refused.value.code == ErrorCode.CAPABILITY_UNAVAILABLE
    text = check_server.run_check({"name": "unit", "command": command, "cwd": str(tmp_path), "timeout": 10})
    assert "exit code: 126" in text and not marker.exists()


# --- checks through the real adapter (§5-15) -------------------------------------------------


FAKE_MCP_CLI = """#!{python}
# A Claude CLI stand-in: starts the MCP check server from --mcp-config as its own child (same
# group), runs the check, then ends as ENDING: exit, hang (timeout) or server (SIGTERM only it).
import json, os, pathlib, subprocess, sys, time
args = sys.argv[1:]
sys.stdin.read()
config = json.loads(pathlib.Path(args[len(args) - 1 - args[::-1].index("--mcp-config") + 1]).read_text())
spec = config["mcpServers"]["devroster"]
# The code under test (this checkout), as the installed app would run its own check server.
server = subprocess.Popen([spec["command"], *spec["args"]], stdin=subprocess.PIPE,
                          stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, text=True,
                          env=dict(os.environ, PYTHONPATH={root!r}))
for ident, method, params in ((1, "initialize", {{}}),
                              (2, "tools/call", {{"name": {tool!r}, "arguments": {{"gate": "slow"}}}})):
    server.stdin.write(json.dumps({{"jsonrpc": "2.0", "id": ident, "method": method, "params": params}}) + "\\n")
    server.stdin.flush()
record = pathlib.Path({record!r})
while not record.exists():
    time.sleep(0.01)
if {ending!r} == "server":
    server.terminate()
    server.wait()
if {ending!r} == "hang":
    time.sleep(60)
print(json.dumps({{"type": "result", "result": "done", "session_id": "S1", "usage": {{}}}}), flush=True)
"""


def check_script(record, child_record):
    """A check that leaves a child in its group and sleeps."""
    child = identity_source(child_record) + "; import time; time.sleep(60)"
    return (
        f"import subprocess,sys,time,pathlib\nsubprocess.Popen([sys.executable,'-c',{child!r}])\n"
        f"p=pathlib.Path({str(child_record)!r})\nwhile not p.exists(): time.sleep(0.01)\n"
        f"{identity_source(record)}\ntime.sleep(60)\n"
    )


@posix
@pytest.mark.parametrize("ending", ["exit", "hang", "server"])
def test_the_adapter_returns_only_after_its_checks_are_gone(tmp_path, monkeypatch, ending):
    """§5-15 ①②③ through the real runner lifecycle: the CLI's group (with the check server) is
    ended by run_cli; the check is gone when enforce runs and when execute returns."""
    from agent_dev.adapters import role_execution
    from agent_dev.adapters.check_server import TOOL
    from agent_dev.adapters.cli_runner import CliRunnerAdapter

    record, child_record = tmp_path / "check.json", tmp_path / "check-child.json"
    checks = [{"name": "slow", "command": [PY, "-c", check_script(record, child_record)],
               "cwd": str(tmp_path), "timeout": 60}]  # fmt: skip
    fake = tmp_path / "bin" / "claude"
    fake.parent.mkdir()
    fake.write_text(FAKE_MCP_CLI.format(python=PY, tool=TOOL, record=str(record), ending=ending, root=ROOT), encoding="utf-8")
    fake.chmod(0o755)
    adapter = CliRunnerAdapter("claude_cli", {"project_checks": checks, "command": str(fake),
                                              "process_registry_path": str(tmp_path / "registry.json")}, tmp_path)  # fmt: skip
    monkeypatch.setattr(adapter.runner, "ensure_required_mcp_servers", lambda step: None, raising=False)
    order, seen = [], []

    def settle(raising=True, original=adapter._settle_checks):
        order.append("settle")
        return original(raising=raising)

    def enforce(*args, **kwargs):
        order.append("enforce")
        # The moment the role's changes are inspected: no check, no entry (no polling here).
        pids = [recorded_pid(record), recorded_pid(child_record)]
        seen.extend(pids)
        assert not any(alive(pid) for pid in pids)
        folder = adapter._checks_folder
        assert folder is not None and not list((folder / "records").glob("*.json"))

    monkeypatch.setattr(adapter, "_settle_checks", settle)
    monkeypatch.setattr(role_execution, "enforce", enforce)
    monkeypatch.setattr(role_execution, "capture", lambda bindings: {})
    request = SimpleNamespace(
        capabilities=frozenset({"code.read", "code.write"}), context="{}", phase_id="developer",
        task=SimpleNamespace(definition={"id": "T", "title": "t"}), timeout_seconds=6 if ending == "hang" else 60,
        attempt_id="", purpose="", resume_session="",
    )  # fmt: skip
    try:
        if ending == "hang":
            with pytest.raises(DomainError):
                adapter.execute(request)  # timeout: SIGTERM to the CLI group, then the error
        else:
            adapter.execute(request)
            assert seen and order.index("settle") < order.index("enforce")
        pids = [recorded_pid(record), recorded_pid(child_record)]
        assert not any(alive(pid) for pid in pids)  # at the moment execute returned
    finally:
        cleanup_record(record)
        cleanup_record(child_record)


PAUSED_GUARD = """
import os, signal, sys
sys.path.insert(0, {root!r})
from agent_dev.adapters import process_guard
original = process_guard._note_record
def paused(path):  # after the first parent check passed, right before the entry is noted
    os.kill(os.getpid(), signal.SIGSTOP)
    original(path)
process_guard._note_record = paused
sys.argv = ["process_guard"] + sys.argv[1:]
sys.exit(process_guard.main())
"""


def stopped(pid):
    state = subprocess.run(["ps", "-o", "stat=", "-p", str(pid)], capture_output=True, text=True, check=False)
    return state.stdout.strip().startswith("T")


@posix
def test_a_supervisor_paused_before_it_starts_never_runs_the_check(tmp_path):
    """§5-15 ④: the supervisor passed its first parent check and stops right before it notes
    its entry; its parent (the check server) dies; settle must not pass while the entry is
    there; resumed, the second check sees the parent gone and never starts the check."""
    from agent_dev.adapters.cli_runner import CliRunnerAdapter

    records = tmp_path / "records"
    records.mkdir()
    entry = records / "1-check.json"
    entry.write_text("{}", encoding="utf-8")
    marker = tmp_path / "ran"
    wrapper = tmp_path / "paused_guard.py"
    wrapper.write_text(PAUSED_GUARD.format(root=ROOT), encoding="utf-8")
    status_read, status_write = os.pipe()  # the supervisor's start status: ok / unavailable
    guard = [PY, str(wrapper), "--parent", "PARENT", "--status-fd", str(status_write), "--record", str(entry),
             "--", PY, "-c", f"open({str(marker)!r}, 'w').close()"]  # fmt: skip
    helper = (
        "import os,subprocess,time\n"
        f"guard={guard!r}\nguard[guard.index('PARENT')]=str(os.getpid())\n"
        f"g=subprocess.Popen(guard, pass_fds=({status_write},))\nprint(g.pid, flush=True)\ntime.sleep(60)\n"
    )
    parent = subprocess.Popen([PY, "-c", helper], stdout=subprocess.PIPE, text=True, pass_fds=(status_write,))
    os.close(status_write)
    guard_pid = None
    try:
        assert parent.stdout is not None
        guard_pid = int(parent.stdout.readline())
        deadline = time.monotonic() + 30
        while not stopped(guard_pid):
            assert time.monotonic() < deadline, "the supervisor never reached the pause point"
            time.sleep(0.02)
        parent.kill()
        parent.wait()
        adapter = CliRunnerAdapter.__new__(CliRunnerAdapter)
        adapter.CHECK_SETTLE = 0.5
        adapter._checks_folder, adapter._checks_settled = tmp_path, False
        with pytest.raises(DomainError):
            adapter._settle_checks()  # the entry stays while the supervisor is paused (D6)
        os.kill(guard_pid, signal.SIGCONT)
        deadline = time.monotonic() + GONE_WAIT + 10
        while entry.exists():
            assert time.monotonic() < deadline, "the resumed supervisor kept its entry"
            time.sleep(0.02)
        assert wait_gone([guard_pid]) and not marker.exists()
        with os.fdopen(status_read, "rb") as status:
            status_read = None
            assert status.read().strip() == b"unavailable"  # the command was never started
    finally:
        if status_read is not None:
            os.close(status_read)
        if guard_pid is not None and alive(guard_pid):
            with contextlib.suppress(OSError):
                os.kill(guard_pid, signal.SIGCONT)
        if parent.poll() is None:
            parent.kill()
            parent.wait()


# --- the three runners through their real entry point (§5-13) --------------------------------


FAKE_CLI = """#!{python}
import json, pathlib, subprocess, sys, time
args = sys.argv[1:]
sys.stdin.read()
name = pathlib.Path(sys.argv[0]).name
record = pathlib.Path({folder!r}) / (name + ".json")
subprocess.Popen([sys.executable, "-c", {identity!r}.replace("RECORD", str(record)) + "; import time; time.sleep(60)"])
while not record.exists():
    time.sleep(0.01)
if name == "codex":
    pathlib.Path(args[args.index("--output-last-message") + 1]).write_text("codex answer", encoding="utf-8")
    print(json.dumps({{"type": "item.completed", "item": {{"type": "agent_message", "text": "hello"}}}}))
    print(json.dumps({{"type": "turn.completed", "usage": {{"input_tokens": 1, "output_tokens": 1}}}}))
elif name == "claude":
    print(json.dumps({{"type": "assistant", "message": {{"content": [{{"type": "text", "text": "hello"}}]}}}}))
    print(json.dumps({{"type": "result", "result": "claude answer", "session_id": "S1",
                      "usage": {{"input_tokens": 1, "output_tokens": 1}}}}))
else:
    print(json.dumps({{"response": "gemini answer", "stats": {{}}}}))
sys.stdout.flush()
"""


@posix
@pytest.mark.parametrize("provider", ["claude_cli", "codex_cli", "gemini_cli"])
def test_each_runner_leaves_nothing_behind(tmp_path, monkeypatch, provider):
    from agent_dev.adapters import live_log as logs
    from agent_dev.core.models import AgentConfig, PipelineStep, Task
    from agent_dev.runners.claude_cli import ClaudeCliRunner
    from agent_dev.runners.codex_cli import CodexCliRunner
    from agent_dev.runners.gemini_cli import GeminiCliRunner

    name = provider.split("_")[0]
    bin_folder, records = tmp_path / "bin", tmp_path / "records"
    bin_folder.mkdir()
    records.mkdir()
    fake = bin_folder / name
    identity = identity_source("RECORD")
    fake.write_text(FAKE_CLI.format(python=PY, folder=str(records), identity=identity), encoding="utf-8")
    fake.chmod(0o755)
    work = tmp_path / "work"
    work.mkdir()
    registry = tmp_path / "registry.json"
    config = {"workspace_path": str(work), "process_registry_path": str(registry), "command": str(fake),
              "process_env": {"PATH": str(bin_folder) + os.pathsep + os.environ.get("PATH", ""),
                              "HOME": str(tmp_path / "home")}}  # fmt: skip
    runner_class = {"claude_cli": ClaudeCliRunner, "codex_cli": CodexCliRunner, "gemini_cli": GeminiCliRunner}[provider]
    runner = runner_class(config)
    monkeypatch.setattr(runner, "ensure_required_mcp_servers", lambda step: None, raising=False)
    if provider == "gemini_cli":
        monkeypatch.setattr(runner, "preflight", lambda: None)
    log_path = tmp_path / ".attempts" / "A1.log"
    runner.live_log = logs.LiveLog(log_path, provider)
    from agent_dev.core.cli_home import app_home

    runs = app_home() / "cli" / "gemini-run"
    before = set(runs.glob("*"))
    record = records / f"{name}.json"
    try:
        answer = runner.run(Task.from_dict({"id": "T", "title": "x"}), AgentConfig("dev", "dev", "", True, ""),
                            PipelineStep("dev", "dev", "out", "prompt"), "prompt")  # fmt: skip
        assert "answer" in answer or "hello" in answer
        assert not alive(recorded_pid(record))  # the CLI's child, at the moment run() returned
        assert json.loads(registry.read_text(encoding="utf-8") or "{}") in ({}, [], {"processes": []}) or \
            not json.loads(registry.read_text(encoding="utf-8")).get("processes")
        if provider in ("claude_cli", "codex_cli"):
            assert "hello" in logs.read(log_path)[0]  # live lines arrived
        if provider == "gemini_cli":
            assert set(runs.glob("*")) == before  # the call's input folder is removed
    finally:
        if record.exists():
            cleanup_record(record)


@posix
def test_a_registry_that_cannot_be_written_starts_nothing(tmp_path, monkeypatch):
    from agent_dev.core.models import AgentConfig, PipelineStep, Task
    from agent_dev.runners.claude_cli import ClaudeCliRunner

    bin_folder, records = tmp_path / "bin", tmp_path / "records"
    bin_folder.mkdir()
    records.mkdir()
    fake = bin_folder / "claude"
    fake.write_text(FAKE_CLI.format(python=PY, folder=str(records), identity=identity_source("RECORD")), encoding="utf-8")
    fake.chmod(0o755)
    blocker = tmp_path / "not-a-folder"
    blocker.write_text("", encoding="utf-8")
    runner = ClaudeCliRunner({"workspace_path": str(tmp_path), "command": str(fake),
                              "process_registry_path": str(blocker / "registry.json")})  # fmt: skip
    monkeypatch.setattr(runner, "ensure_required_mcp_servers", lambda step: None, raising=False)
    record = records / "claude.json"
    try:
        with pytest.raises(DomainError) as refused:
            runner.run(Task.from_dict({"id": "T", "title": "x"}), AgentConfig("dev", "dev", "", True, ""),
                       PipelineStep("dev", "dev", "out", "prompt"), "prompt")  # fmt: skip
        assert str(refused.value) == lifecycle.REGISTRY_FAILED
        if record.exists():
            assert wait_gone([recorded_pid(record)])
    finally:
        if record.exists():
            cleanup_record(record)
