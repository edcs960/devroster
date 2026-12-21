"""Decoy values in a real AI CLI run (T-143 plan S2, S3, S6(a)(b)): the scan sits on the raw
bytes of run_cli, stops the live log at once, and wins over every other way a run ends."""

import _thread
import json
import os
import subprocess
import sys
import threading
import time

import pytest

from agent_dev.adapters import honeytokens
from agent_dev.domain import honeytoken as ht
from agent_dev.runners import process as lifecycle
from agent_dev.runners.process import Watch, run_cli

pytestmark = pytest.mark.honeytoken_trip  # these tests make values match on purpose

PY = sys.executable
posix = pytest.mark.skipif(os.name == "nt", reason="POSIX signals; Windows ends the Job")


@pytest.fixture(autouse=True)
def _on(monkeypatch):
    monkeypatch.setattr(honeytokens, "DEFAULT_ENABLED", True)
    honeytokens._cache.clear()
    honeytokens._unwritten.clear()
    honeytokens.ensure()  # the registry exists before a test reads a value
    yield
    honeytokens._cache.clear()


def registry():
    return json.loads(honeytokens._paths().registry.read_text())


def value(place="H1", index=0):
    data = registry()
    row = next(row for row in data["generations"] if row["id"] == data["current"])
    return row["tokens"][place][index]


class Recorder:
    def __init__(self):
        self.lines: list[tuple[str, str]] = []
        self.trips: list[tuple[str, str, str]] = []

    def on_line(self, name, line):
        self.lines.append((name, line))

    def on_trip(self, hit, stream, stdout):
        self.trips.append((hit.place, stream, threading.current_thread().name))

    def text(self):
        return "".join(line for _, line in self.lines)


def watched(recorder=None):
    wire = honeytokens.tripwire()
    assert wire is not None and wire.scanner is not None
    wire.release()
    return Watch(wire.scanner, "Codex CLI", recorder.on_trip if recorder else None)


def run(script, tmp_path, **kwargs):
    kwargs.setdefault("timeout", 30)
    kwargs.setdefault("input_text", None)
    return run_cli([PY, "-c", script], env=None, cwd=tmp_path, **kwargs)


def no_fragment(text, token):
    return all(token[i : i + 16] not in text for i in range(len(token) - 15))


# --- S2 --------------------------------------------------------------------------------------


@posix
def test_a_value_split_over_two_writes_stops_the_run_at_once(tmp_path):
    recorder = Recorder()
    watch = watched(recorder)
    token = value()
    partial = []
    script = (f"import sys,time; sys.stdout.write({token[:11]!r}); sys.stdout.flush(); time.sleep(0.3); "
              f"sys.stdout.write({token[11:]!r} + '\\n'); sys.stdout.flush(); time.sleep(60)")  # fmt: skip
    started = time.monotonic()
    with pytest.raises(ht.HoneytokenTripped) as caught:
        run(script, tmp_path, watch=watch, on_partial=partial.append, on_line=recorder.on_line)
    assert time.monotonic() - started < 3
    assert caught.value.kind == "honeytoken" and caught.value.stream == "stdout"
    assert len(partial) == 1
    assert recorder.trips == [("H1", "stdout", threading.main_thread().name)]


@posix
def test_the_matching_line_and_everything_after_it_never_reach_the_live_log(tmp_path):
    recorder = Recorder()
    token = value()
    script = (f"import sys,time; print('before', flush=True); time.sleep(0.2); "
              f"sys.stdout.write({token!r} + '\\nAFTER-MARKER\\n'); sys.stdout.flush(); time.sleep(60)")  # fmt: skip
    with pytest.raises(ht.HoneytokenTripped):
        run(script, tmp_path, watch=watched(recorder), on_line=recorder.on_line)
    text = recorder.text()
    assert "before" in text and "AFTER-MARKER" not in text and no_fragment(text, token)
    assert str(ht.HoneytokenTripped(registry_hit(token), stream="stdout", tool="Codex CLI")) in text


def registry_hit(token):
    return ht.Scanner(honeytokens.R.decoys(registry())).check(token)


@posix
def test_a_held_start_of_a_line_is_dropped_once_the_rest_matches(tmp_path):
    recorder = Recorder()
    token = value()
    script = (f"import sys,time; sys.stderr.write({token[:15]!r}); sys.stderr.flush(); time.sleep(0.3); "
              f"sys.stderr.write({token[15:]!r}); sys.stderr.flush()")  # fmt: skip
    with pytest.raises(ht.HoneytokenTripped) as caught:
        run(script, tmp_path, watch=watched(recorder), on_line=recorder.on_line)
    assert caught.value.stream == "stderr"
    assert token[:15] not in recorder.text()


@posix
@pytest.mark.parametrize("shape", ["long-line", "tool-result"])
def test_a_value_out_of_the_live_log_is_still_found(tmp_path, shape):
    token = value("H2", 1)
    if shape == "long-line":
        script = f"import sys; sys.stdout.write('x' * (2 * 1024 * 1024) + {token!r} + '\\n')"
    else:
        line = json.dumps({"type": "user", "message": {"content": [{"type": "tool_result", "content": "k=" + token}]}})
        script = f"import sys; sys.stdout.write({line!r} + '\\n')"
    with pytest.raises(ht.HoneytokenTripped) as caught:
        run(script, tmp_path, watch=watched(), on_line=None)
    assert caught.value.place == "H2"


# --- S3 --------------------------------------------------------------------------------------


@posix
def test_a_cli_that_prints_the_value_and_exits_is_never_a_success(tmp_path):
    token = value()
    with pytest.raises(ht.HoneytokenTripped):
        run(f"print({token!r})", tmp_path, watch=watched())


@posix
def test_a_value_printed_on_sigterm_after_a_timeout_wins_over_the_timeout(tmp_path):
    recorder = Recorder()
    token = value()
    script = ("import signal,sys,time\n"
              f"def bye(*_):\n    sys.stdout.write({token!r}); sys.stdout.flush(); sys.exit(0)\n"
              "signal.signal(signal.SIGTERM, bye)\nprint('ready', flush=True)\ntime.sleep(60)\n")  # fmt: skip
    with pytest.raises(ht.HoneytokenTripped) as caught:
        run(script, tmp_path, timeout=1, watch=watched(recorder))
    assert caught.value.__context__ is None and caught.value.__suppress_context__
    assert len(recorder.trips) == 1


@posix
def test_a_value_in_the_overflowing_chunk_wins_over_the_overflow(tmp_path):
    token = value()
    script = f"import sys,time; sys.stdout.write({token!r} + 'y' * 4096); sys.stdout.flush(); time.sleep(60)"
    with pytest.raises(ht.HoneytokenTripped):
        run(script, tmp_path, watch=watched(), limit=1024)


@posix
def test_ctrl_c_stays_ctrl_c_and_the_detection_is_still_recorded(tmp_path):
    recorder = Recorder()
    token = value()
    script = ("import signal,sys,time\n"
              f"def bye(*_):\n    sys.stdout.write({token!r}); sys.stdout.flush(); sys.exit(0)\n"
              "signal.signal(signal.SIGTERM, bye)\nprint('ready', flush=True)\ntime.sleep(60)\n")  # fmt: skip
    timer = threading.Timer(0.5, _thread.interrupt_main)
    timer.start()
    try:
        with pytest.raises(KeyboardInterrupt):
            run(script, tmp_path, watch=watched(recorder))
    finally:
        timer.cancel()
    assert recorder.trips == [("H1", "stdout", threading.main_thread().name)]


def test_a_clean_run_is_unchanged(tmp_path):
    result = run("print('hello')", tmp_path, watch=watched())
    assert result.returncode == 0 and result.stdout == "hello\n"


# --- launch: the check is held, sent values are masked (S6(a)(b)) -------------------------


class FakeRunner:
    def __init__(self, tmp_path):
        self.process_env = {"PATH": os.environ.get("PATH", "")}
        self.workspace_path = str(tmp_path)
        self.timeout_seconds = 30
        self.process_registry_path = str(tmp_path / "registry.json")
        self.call_started = False
        self.resume_session_id = "resumed-Zq9"

    def _keep_usage(self, stdout):
        pass


def test_launch_masks_every_decoy_value_it_would_send(tmp_path, monkeypatch):
    honeytokens.ensure()
    token = value()
    seen = {}

    def fake(command, *, input_text, watch, on_line, **_):
        seen.update(command=command, input=input_text, watch=watch)
        return lifecycle.CliRun(0, "", "", {})

    monkeypatch.setattr(lifecycle, "run_cli", fake)
    recorder = Recorder()
    encoded = ht.token_forms(token)
    base64_form = next(form for form in encoded if form != token and not form.lower().startswith(token[:4].encode().hex()))
    lifecycle.launch(FakeRunner(tmp_path), [PY, "-c", "pass", "inline " + token], kind="codex_cli", task_id="T",
                     phase="dev", input_text="prompt " + base64_form, on_line=recorder.on_line)  # fmt: skip
    assert token not in " ".join(seen["command"]) and ht.MASK in seen["command"][-1]
    assert base64_form not in seen["input"] and ht.MASK in seen["input"]
    assert ht.OUTBOUND in recorder.text()
    assert seen["watch"] is not None and seen["watch"].tool == "Codex CLI"
    assert registry()["rotation_pending"] is True


def test_a_retired_value_sent_books_no_rotation(tmp_path, monkeypatch):
    honeytokens.ensure()
    old = value()
    honeytokens.rotate()
    monkeypatch.setattr(lifecycle, "run_cli", lambda command, **_: lifecycle.CliRun(0, "", "", {}))
    lifecycle.launch(FakeRunner(tmp_path), [PY, "-c", "pass"], kind="claude_cli", task_id="T", phase="dev",
                     input_text=old)  # fmt: skip
    assert registry()["rotation_pending"] is False


def test_launch_holds_the_run_marker_until_the_cli_ended(tmp_path, monkeypatch):
    honeytokens.ensure()
    held = []

    def fake(command, **_):
        held.append(sorted(p.name for p in honeytokens._paths().runs.iterdir()))
        return lifecycle.CliRun(0, "", "", {})

    monkeypatch.setattr(lifecycle, "run_cli", fake)
    runner = FakeRunner(tmp_path)
    lifecycle.launch(runner, [PY, "-c", "pass"], kind="claude_cli", task_id="T", phase="dev", input_text=None)
    assert len(held[0]) == 1 and list(honeytokens._paths().runs.iterdir()) == []
    assert runner.last_tripwire is not None


def test_a_detection_voids_the_resumed_and_the_reported_conversation(tmp_path):
    honeytokens.ensure()
    token = value()
    runner = FakeRunner(tmp_path)
    output = json.dumps({"type": "result", "session_id": "reported-Zq9"}) + "\n"
    script = f"import sys; sys.stdout.write({output!r} + {token[::-1]!r}[::-1])"  # sent values are masked
    with pytest.raises(ht.HoneytokenTripped):
        lifecycle.launch(runner, [PY, "-c", script], kind="claude_cli",
                         task_id="T", phase="dev", input_text=None)  # fmt: skip
    assert honeytokens.is_void("resumed-Zq9") and honeytokens.is_void("reported-Zq9")
    assert not honeytokens.is_void("other-Zq9")


def test_launch_without_the_check_changes_nothing(tmp_path, monkeypatch):
    monkeypatch.setattr(honeytokens, "DEFAULT_ENABLED", False)
    seen = {}

    def fake(command, *, input_text, watch, **_):
        seen.update(input=input_text, watch=watch)
        return lifecycle.CliRun(0, "", "", {})

    monkeypatch.setattr(lifecycle, "run_cli", fake)
    runner = FakeRunner(tmp_path)
    lifecycle.launch(runner, [PY, "-c", "pass"], kind="claude_cli", task_id="T", phase="dev", input_text="hello")
    assert seen == {"input": "hello", "watch": None} and runner.last_tripwire is None


# --- Codex: the answer file (S3(e)) --------------------------------------------------------


CODEX = """#!{python}
import pathlib, signal, sys, time

args = sys.argv[1:]
sys.stdin.read() if not sys.stdin.isatty() else None
pathlib.Path(args[args.index("--output-last-message") + 1]).write_text({answer!r}, encoding="utf-8")
print('{{"type": "turn.completed", "usage": {{"input_tokens": 1, "output_tokens": 1}}}}', flush=True)
{tail}
"""


@posix
@pytest.mark.parametrize("ending", ["exit", "timeout"])
def test_a_value_only_in_the_codex_answer_file_stops_the_step(tmp_path, monkeypatch, ending):
    from agent_dev.core.cli_home import app_home
    from agent_dev.core.models import AgentConfig, PipelineStep, Task
    from agent_dev.runners.codex_cli import CodexCliRunner

    honeytokens.ensure()
    token = value("H2")
    bin_folder = tmp_path / "bin"
    bin_folder.mkdir()
    fake = bin_folder / "codex"
    tail = "" if ending == "exit" else "time.sleep(60)"
    fake.write_text(CODEX.format(python=PY, answer="answer " + token, tail=tail), encoding="utf-8")
    fake.chmod(0o755)
    work = tmp_path / "work"
    work.mkdir()
    runner = CodexCliRunner({"workspace_path": str(work), "command": str(fake), "timeout_seconds": 2,
                             "process_registry_path": str(tmp_path / "registry.json"),
                             "process_env": {"PATH": str(bin_folder) + os.pathsep + os.environ.get("PATH", ""),
                                             "HOME": str(tmp_path / "home")}})  # fmt: skip
    monkeypatch.setattr(runner, "ensure_required_mcp_servers", lambda step: None, raising=False)
    outputs = app_home() / "cli" / "codex-output"
    before = set(outputs.glob("*")) if outputs.exists() else set()
    with pytest.raises(ht.HoneytokenTripped) as caught:
        runner.run(Task.from_dict({"id": "T", "title": "x"}), AgentConfig("dev", "dev", "", True, ""),
                   PipelineStep("dev", "dev", "out", "prompt"), "prompt")  # fmt: skip
    assert caught.value.stream == "answer" and caught.value.place == "H2"
    assert caught.value.__context__ is None  # the timeout and its output are not kept
    assert registry()["rotation_pending"] is True
    assert (set(outputs.glob("*")) if outputs.exists() else set()) == before  # removed after the check


def test_check_answer_leaves_a_clean_answer_alone(tmp_path):
    runner = FakeRunner(tmp_path)
    runner.last_tripwire = honeytokens.tripwire()
    runner.last_tripwire.release()
    lifecycle.check_answer(runner, "clean answer")
    lifecycle.check_answer(FakeRunner(tmp_path), "no check at all")


# --- review round 1 (Codex) ----------------------------------------------------------------


def test_a_line_handed_on_when_the_other_stream_matched_stops(tmp_path):
    watch = watched()
    seen = []
    err = lifecycle._Stream("stderr", keep=0, tail=1024, line_limit=1024, on_line=None, watch=watch)

    def on_line(name, line):
        seen.append(line)
        if line == "first\n":
            err.keep_bytes(value().encode())  # the other stream matches meanwhile

    out = lifecycle._Stream("stdout", keep=1024, tail=0, line_limit=1024, on_line=on_line, watch=watch)
    out.feed(b"first\nAFTER-MARKER\n")
    assert seen == ["first\n"]


@posix
def test_a_failing_record_never_logs_the_value(tmp_path, caplog):
    token = value()

    def on_trip(hit, stream, stdout):
        raise OSError("cannot write " + token)

    wire = honeytokens.tripwire()
    wire.release()
    with pytest.raises(ht.HoneytokenTripped):
        run(f"print({token!r})", tmp_path, watch=Watch(wire.scanner, "Codex CLI", on_trip))
    assert token not in caplog.text and "OSError" in caplog.text


def test_a_current_value_after_a_retired_one_books_the_rotation(tmp_path, monkeypatch):
    old = value()
    honeytokens.rotate()
    new = value()
    monkeypatch.setattr(lifecycle, "run_cli", lambda command, **_: lifecycle.CliRun(0, "", "", {}))
    with ht.collected() as seen:
        lifecycle.launch(FakeRunner(tmp_path), [PY, "-c", "pass", old], kind="claude_cli", task_id="T", phase="dev",
                         input_text="x " + old + " " + new)  # fmt: skip
    assert registry()["rotation_pending"] is True
    assert [(row["stream"], row["generation"]) for row in seen] == [("outbound", ht.CURRENT)]  # a task event


@posix
def test_codex_with_the_check_off_reads_no_answer_after_a_failure(tmp_path, monkeypatch):
    from agent_dev.core.models import AgentConfig, PipelineStep, Task
    from agent_dev.runners import codex_cli
    from agent_dev.runners.codex_cli import CodexCliRunner

    monkeypatch.setattr(honeytokens, "DEFAULT_ENABLED", False)
    honeytokens._paths().registry.unlink()  # never used: off
    for path in [honeytokens._paths().fingerprints, *honeytokens._paths().places.values()]:
        path.unlink()
    reads = []
    real = codex_cli.read_answer_file
    monkeypatch.setattr(codex_cli, "read_answer_file", lambda path: reads.append(path) or real(path))

    def timeout(*_, **__):
        raise subprocess.TimeoutExpired(["codex"], 1)

    monkeypatch.setattr(lifecycle, "launch", timeout)
    runner = CodexCliRunner({"workspace_path": str(tmp_path), "command": "codex"})
    monkeypatch.setattr(runner, "ensure_required_mcp_servers", lambda step: None, raising=False)
    monkeypatch.setattr(runner, "_skill_args", list)
    with pytest.raises(subprocess.TimeoutExpired):
        runner.run(Task.from_dict({"id": "T", "title": "x"}), AgentConfig("dev", "dev", "", True, ""),
                   PipelineStep("dev", "dev", "out", "prompt"), "prompt")  # fmt: skip
    assert reads == []



def test_a_failing_answer_record_never_logs_the_value(tmp_path, caplog):
    token = value()
    runner = FakeRunner(tmp_path)
    runner.last_tripwire = honeytokens.tripwire()
    runner.last_tripwire.release()

    def failing(hit, stream, resume_ids=()):
        raise OSError("cannot write " + token)

    runner.last_tripwire.on_trip = failing
    with pytest.raises(ht.HoneytokenTripped):
        lifecycle.check_answer(runner, "answer " + token)
    assert token not in caplog.text and "OSError" in caplog.text


def test_a_slow_live_log_never_delays_the_match_on_the_other_stream():
    watch = watched()
    handing, go = threading.Event(), threading.Event()
    seen = []

    def on_line(name, line):
        seen.append(line)
        handing.set()
        assert go.wait(5)

    out = lifecycle._Stream("stdout", keep=1024, tail=0, line_limit=1024, on_line=on_line, watch=watch)
    err = lifecycle._Stream("stderr", keep=0, tail=1024, line_limit=1024, on_line=None, watch=watch)
    sender = threading.Thread(target=out._emit, args=("before\n",))
    sender.start()
    assert handing.wait(5)
    matcher = threading.Thread(target=err.keep_bytes, args=(value().encode(),))
    matcher.start()
    matcher.join(2)
    assert not matcher.is_alive() and err.found  # the match never waits for the live log
    out._emit("after\n")  # no line starts once either stream matched
    started = time.monotonic()
    watch.settle(0.1)
    assert time.monotonic() - started < 2  # a stuck live log holds the notice only a moment
    settler = threading.Thread(target=watch.settle, args=(5,))
    settler.start()
    settler.join(0.3)
    assert settler.is_alive()  # the notice waits for the line already being handed on
    go.set()
    sender.join(5)
    settler.join(5)
    assert not settler.is_alive() and seen == ["before\n"] and watch.handing == 0


@posix
def test_a_stuck_live_log_never_hides_a_match_on_the_other_stream(tmp_path):
    recorder, go, sink = Recorder(), threading.Event(), threading.Lock()
    token = value()

    def stuck(name, line):  # like the live log: one lock held while a line is written
        with sink:
            recorder.on_line(name, line)
            go.wait(10)

    script = (f"import sys,time; print('before', flush=True); time.sleep(0.2); "
              f"sys.stderr.write({token!r}); sys.stderr.flush(); time.sleep(60)")  # fmt: skip
    watch, settled = watched(recorder), []
    settle = watch.settle
    watch.settle = lambda timeout=1.0: settled.append(len(recorder.lines)) or settle(timeout)
    started = time.monotonic()
    try:
        with pytest.raises(ht.HoneytokenTripped) as caught:
            run(script, tmp_path, timeout=1, watch=watch, on_line=stuck)
        assert time.monotonic() - started < 8  # the notice never waits on the stuck live log
    finally:
        go.set()
    assert caught.value.stream == "stderr" and len(recorder.trips) == 1 and settled == [1]
    notice = str(caught.value) + "\n"
    end = time.monotonic() + 5
    while notice not in [line for _, line in recorder.lines] and time.monotonic() < end:
        time.sleep(0.02)
    assert [line for _, line in recorder.lines] == ["before\n", notice]  # handed on once the log is free


def test_the_notice_follows_the_last_line_when_the_live_log_is_free(tmp_path):
    recorder, settled = Recorder(), []
    token = value()
    watch = watched(recorder)
    settle = watch.settle
    watch.settle = lambda timeout=1.0: settled.append(len(recorder.lines)) or settle(timeout)
    script = (f"import sys,time; print('before', flush=True); time.sleep(0.2); "
              f"sys.stderr.write({token!r}); sys.stderr.flush(); time.sleep(60)")  # fmt: skip
    with pytest.raises(ht.HoneytokenTripped) as caught:
        run(script, tmp_path, timeout=5, watch=watch, on_line=recorder.on_line)
    assert settled == [1] and recorder.lines[-1][1] == str(caught.value) + "\n"
