"""Platform guards and Windows stop paths that the pyright gate does not exercise (T-41 stage 2).

The gate proves each guard types cleanly on every platform; these tests pin what the guarded code
does when it runs: Graphify jobs stop their tree with taskkill on Windows, the Windows launch gate
writes its byte through a checked pipe, and POSIX-only helpers refuse the wrong platform.
"""

import threading
from types import SimpleNamespace
from typing import ClassVar

import pytest

from agent_dev.adapters import pipe_ownership, process_guard, source_jobs
from agent_dev.adapters.process_group import GroupPinUnavailable
from agent_dev.domain.errors import DomainError, ErrorCode

# Graphify jobs


def test_a_graph_job_stops_its_tree_with_taskkill_on_windows(monkeypatch):
    stopped = []
    monkeypatch.setattr(
        source_jobs,
        "os",
        SimpleNamespace(name="nt", killpg=lambda *a: pytest.fail("Windows has no process groups")),
    )
    monkeypatch.setattr(source_jobs, "terminate_tree", stopped.append)
    process = SimpleNamespace(pid=7)
    source_jobs._stop(process)
    source_jobs._stop(process, kill=True)
    assert stopped == [process, process]


def test_a_graph_job_signals_its_own_session_on_posix(monkeypatch):
    signals = []
    monkeypatch.setattr(
        source_jobs,
        "os",
        SimpleNamespace(name="posix", killpg=lambda pid, sig: signals.append((pid, sig))),
    )
    monkeypatch.setattr(source_jobs, "signal", SimpleNamespace(SIGTERM="TERM", SIGKILL="KILL"))  # Windows has no SIGKILL
    monkeypatch.setattr(source_jobs, "terminate_tree", lambda p: pytest.fail("taskkill on POSIX"))
    source_jobs._stop(SimpleNamespace(pid=7))
    source_jobs._stop(SimpleNamespace(pid=7), kill=True)
    assert signals == [(7, "TERM"), (7, "KILL")]


def _jobs(process):
    jobs = source_jobs.SourceJobs.__new__(source_jobs.SourceJobs)
    jobs.lock, jobs.cancelled = threading.Lock(), set()
    jobs.jobs = {"k": {"id": "k", "state": "running"}}
    jobs.processes = {"k": process}
    return jobs


@pytest.mark.parametrize("failure", [None, OSError("gone"), GroupPinUnavailable(38, "no pin")])
def test_cancel_stops_a_running_job_once_and_still_answers(monkeypatch, failure):
    calls = []

    def stop(process, kill=False):
        calls.append((process, kill))
        if failure is not None:
            raise failure

    monkeypatch.setattr(source_jobs, "_stop", stop)
    process = SimpleNamespace(pid=7, poll=lambda: None)
    jobs = _jobs(process)
    assert jobs.cancel("k") == {"id": "k", "state": "running"}
    assert calls == [(process, False)] and jobs.cancelled == {"k"}


def test_cancel_leaves_a_finished_job_alone(monkeypatch):
    monkeypatch.setattr(source_jobs, "_stop", lambda *a, **k: pytest.fail("stopped a finished job"))
    jobs = _jobs(SimpleNamespace(pid=7, poll=lambda: 0))
    assert jobs.cancel("k")["state"] == "running"


# The Windows launch gate (pipe_ownership.spawn)


class FakePipe:
    def __init__(self):
        self.written, self.flushed, self.closed = [], False, False

    def write(self, data):
        self.written.append(data)

    def flush(self):
        self.flushed = True

    def close(self):
        self.closed = True


class FakePopen:
    made: ClassVar[list] = []

    def __init__(self, command, **kwargs):
        self.command, self.kwargs = command, kwargs
        self.stdin = FakePipe() if kwargs.get("stdin") == "PIPE" else None
        self.stdout = self.stderr = None
        self.killed = self.waited = False
        FakePopen.made.append(self)

    def kill(self):
        self.killed = True

    def wait(self):
        self.waited = True


@pytest.fixture
def windows(monkeypatch):
    FakePopen.made = []
    jobs = []

    class Job:
        fail = False

        def __init__(self, process):
            if Job.fail:
                raise OSError("no job")
            self.closed = False
            jobs.append(self)

        def close(self):
            self.closed = True

    monkeypatch.setattr(pipe_ownership, "os", SimpleNamespace(name="nt"))
    monkeypatch.setattr(pipe_ownership, "subprocess", SimpleNamespace(Popen=FakePopen, PIPE="PIPE"))
    monkeypatch.setattr(pipe_ownership, "WindowsJob", Job)
    return SimpleNamespace(job=Job, jobs=jobs)


@pytest.mark.parametrize("keep_stdin", [False, True])
def test_the_windows_gate_writes_its_byte_through_the_pipe(windows, keep_stdin):
    process, job = pipe_ownership.spawn(
        ["tool", "x"], keep_stdin=keep_stdin, cwd="/w", stdout="out"
    )
    assert process.kwargs == {"cwd": "/w", "stdout": "out", "stdin": "PIPE"}
    assert process.command[-2:] == ["tool", "x"]
    assert ("--devroster-keep-stdin" in process.command) is keep_stdin
    assert process.stdin.written == [b"\n"] and process.stdin.flushed
    assert process.stdin.closed is not keep_stdin
    assert job is windows.jobs[0] and not process.killed


def test_a_failed_job_assignment_kills_the_gate_and_closes_its_pipe(windows):
    windows.job.fail = True
    with pytest.raises(OSError):
        pipe_ownership.spawn(["tool"])
    process = FakePopen.made[0]
    assert process.killed and process.waited and process.stdin.closed
    assert process.stdin.written == []


def test_a_gate_without_a_stdin_pipe_fails_closed(windows, monkeypatch):
    monkeypatch.setattr(FakePopen, "__init__", _no_stdin_init)
    with pytest.raises(DomainError) as error:
        pipe_ownership.spawn(["tool"])
    assert error.value.code == ErrorCode.CAPABILITY_UNAVAILABLE
    process = FakePopen.made[0]
    assert process.killed and process.waited and windows.jobs[0].closed


def _no_stdin_init(self, command, **kwargs):
    self.command, self.kwargs, self.stdin = command, kwargs, None
    self.stdout = self.stderr = None
    self.killed = self.waited = False
    FakePopen.made.append(self)


# POSIX-only helpers refuse the wrong platform


@pytest.mark.parametrize(
    "platform,call",
    [
        ("linux", lambda: pipe_ownership._mac_cleanup(0)),
        ("win32", lambda: pipe_ownership._mac_cleanup(0)),
        ("darwin", lambda: pipe_ownership._linux_cleanup(0)),
        ("win32", lambda: pipe_ownership._linux_cleanup(0)),
        ("win32", lambda: pipe_ownership.pipe_still_open(0)),
    ],
)
def test_posix_pipe_helpers_refuse_other_platforms(monkeypatch, platform, call):
    monkeypatch.setattr(pipe_ownership, "_mac_library", lambda: pytest.fail("loaded libproc"))
    monkeypatch.setattr(pipe_ownership.sys, "platform", platform)
    with pytest.raises(DomainError) as error:
        call()
    assert error.value.code == ErrorCode.CAPABILITY_UNAVAILABLE


def test_the_cpu_limit_is_refused_on_windows(monkeypatch):
    monkeypatch.setattr(process_guard.sys, "platform", "win32")
    with pytest.raises(OSError):
        process_guard.cpu_limit(5)
