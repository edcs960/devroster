"""T-125 2a: a stdio MCP server started through ``McpClient(sandbox=...)`` runs under the
process_guard supervisor, keeps the isolation cache's use lock as long as it lives, sees EOF as
before, and every way the client ends (closed, failed, cancelled while starting, DevRoster killed)
lets the server and the lock go. ``gate_sandbox.wrap`` is replaced by one that only takes the lock,
so this runs wherever POSIX process groups do (the real isolation: test_mcp_sandbox_os)."""

import os
import signal
import subprocess
import sys
import time
from pathlib import Path

import pytest

from agent_dev.adapters import gate_sandbox, mcp_client, sandbox_cache_use
from agent_dev.adapters.mcp_client import McpClient
from agent_dev.domain.errors import DomainError

pytestmark = pytest.mark.skipif(os.name == "nt", reason="the supervisor's parent mode is POSIX only")

ECHO = """import json, sys
for line in sys.stdin:
    q = json.loads(line)
    if 'id' not in q: continue
    r = {'protocolVersion': '2025-06-18'} if q['method'] == 'initialize' else {'tools': [{'name': 'read', 'inputSchema': {'type': 'object'}}]}
    print(json.dumps({'jsonrpc': '2.0', 'id': q['id'], 'result': r}), flush=True)
"""


def _server(tmp_path, body=ECHO, name="server.py"):
    program = tmp_path / name
    program.write_text(body, encoding="utf-8")
    return {"transport": "stdio", "command": [sys.executable, str(program)]}


class Place:
    def __init__(self, tmp_path, monkeypatch, during=None):
        self.lock = sandbox_cache_use.lock_path(tmp_path / "root", "k" * 16)
        self.released = 0
        self.spec = gate_sandbox.Spec(mode="prefer")

        def wrap(argv, spec, *, env, cwd):
            assert spec is self.spec
            if during:
                during()
            held = sandbox_cache_use.hold_shared(self.lock)
            real = held.close

            def release():  # Wrapped.release closes its hold
                self.released += held.fd >= 0
                real()

            held.close = release  # type: ignore[method-assign]
            return gate_sandbox.Wrapped(list(argv), {"state": "isolated", "tool": "test", "network": False}, held)

        monkeypatch.setattr(gate_sandbox, "wrap", wrap)

    def free(self):
        held = sandbox_cache_use.hold_exclusive(self.lock)
        if held is None:
            return False
        held.close()
        return True


def _until(check, seconds):
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        if check():
            return True
        time.sleep(0.05)
    return check()


def test_a_server_runs_under_the_supervisor_and_holds_the_cache_while_it_lives(tmp_path, monkeypatch):
    place = Place(tmp_path, monkeypatch)
    with McpClient(_server(tmp_path), cwd=tmp_path, sandbox=place.spec) as client:
        assert client.transport.supervised and client.isolation["state"] == "isolated"
        assert client.tools()[0]["name"] == "read"
        assert not place.free()  # the supervisor and the server hold it too
        supervisor = client.process
    assert supervisor.poll() is not None and place.released == 1 and place.free()
    client.close()  # a second close does nothing
    assert place.released == 1


def test_without_a_sandbox_nothing_changes(tmp_path, monkeypatch):
    monkeypatch.setattr(gate_sandbox, "wrap", lambda *a, **k: pytest.fail("not isolated: never wrapped"))
    with McpClient(_server(tmp_path), cwd=tmp_path) as client:
        assert not client.transport.supervised and client.isolation is None
        assert client.tools()[0]["name"] == "read"


def test_a_refused_isolation_starts_nothing_and_says_so(tmp_path, monkeypatch):
    def refuse(*a, **k):
        raise gate_sandbox.SandboxUnavailable("격리 도구 없음")

    monkeypatch.setattr(gate_sandbox, "wrap", refuse)
    monkeypatch.setattr(mcp_client, "StdioTransport", lambda *a, **k: pytest.fail("nothing may start"))
    client = McpClient(_server(tmp_path), cwd=tmp_path, sandbox=gate_sandbox.Spec(mode="require"))
    with pytest.raises(gate_sandbox.SandboxUnavailable):
        client.__enter__()
    assert client.isolation["state"] == "refused" and "격리 도구 없음" in client.isolation["reason"]


def test_a_server_that_fails_to_negotiate_lets_everything_go(tmp_path, monkeypatch):
    place = Place(tmp_path, monkeypatch)
    client = McpClient(_server(tmp_path, "import sys; sys.exit(3)\n"), cwd=tmp_path, sandbox=place.spec, timeout=10)
    with pytest.raises(DomainError):
        client.__enter__()
    assert place.released == 1 and place.free() and client.process.poll() is not None
    assert client.isolation["state"] == "isolated"  # kept for the caller's record of this attempt


def test_a_close_while_it_waits_for_the_cache_starts_nothing(tmp_path, monkeypatch):
    holder = {}
    place = Place(tmp_path, monkeypatch, during=lambda: holder["client"].close())
    monkeypatch.setattr(mcp_client, "StdioTransport", lambda *a, **k: pytest.fail("nothing may start"))
    client = holder["client"] = McpClient(_server(tmp_path), cwd=tmp_path, sandbox=place.spec)
    with pytest.raises(DomainError, match="취소"):
        client.__enter__()
    assert place.released == 1 and place.free()


def test_a_close_right_after_the_server_started_ends_it(tmp_path, monkeypatch):
    place = Place(tmp_path, monkeypatch)
    real, made = mcp_client.StdioTransport, []

    def started(*args, **kwargs):
        transport = real(*args, **kwargs)
        made.append(transport)
        client.close()  # another thread cancels before the start hands the server over
        return transport

    monkeypatch.setattr(mcp_client, "StdioTransport", started)
    client = McpClient(_server(tmp_path), cwd=tmp_path, sandbox=place.spec)
    with pytest.raises(DomainError, match="취소"):
        client.__enter__()
    assert made and made[0].closed and made[0].process.poll() is not None
    assert place.released == 1 and place.free()


def test_the_client_sees_eof_when_the_server_closes_its_output(tmp_path, monkeypatch):
    """The supervisor lets its own copies of the pipes go (--detach-stdio): a server that closes
    stdout but lives on is seen at once, not after the whole deadline."""
    place = Place(tmp_path, monkeypatch)
    body = "import os, time\nos.close(1)\ntime.sleep(60)\n"
    client = McpClient(_server(tmp_path, body), cwd=tmp_path, sandbox=place.spec, timeout=30)
    started = time.monotonic()
    with pytest.raises(DomainError, match="종료"):
        client.__enter__()
    assert time.monotonic() - started < 10 and place.free()


def test_a_server_that_ignores_sigterm_is_still_ended(tmp_path, monkeypatch):
    place = Place(tmp_path, monkeypatch)
    body = "import signal\nsignal.signal(signal.SIGTERM, signal.SIG_IGN)\n" + ECHO
    with McpClient(_server(tmp_path, body), cwd=tmp_path, sandbox=place.spec) as client:
        client.tools()
        started = time.monotonic()
    assert time.monotonic() - started < 6 and client.process.poll() is not None and place.free()


HELPER = """import sys, time
from agent_dev.adapters import gate_sandbox, sandbox_cache_use
from agent_dev.adapters.stdio_transport import StdioTransport
held = sandbox_cache_use.hold_shared(sys.argv[1])
wrapped = gate_sandbox.Wrapped([sys.executable, sys.argv[2]], {"state": "isolated"}, held)
transport = StdioTransport(wrapped.argv, cwd=sys.argv[3], env={"PATH": "/usr/bin:/bin"},
                           deadline=time.monotonic() + 30, supervise=wrapped)
held.close()  # DevRoster lets its own go; the supervisor and the server keep theirs
print("ready", flush=True)
time.sleep(60)
"""


def test_a_server_left_by_a_killed_devroster_is_ended_and_lets_the_cache_go(tmp_path):
    lock = sandbox_cache_use.lock_path(tmp_path / "root", "k" * 16)
    program = tmp_path / "server.py"
    program.write_text("import time\ntime.sleep(60)\n", encoding="utf-8")
    helper = tmp_path / "helper.py"
    helper.write_text(HELPER, encoding="utf-8")
    env = {"PATH": "/usr/bin:/bin", "PYTHONPATH": str(Path(__file__).resolve().parents[1])}
    process = subprocess.Popen([sys.executable, str(helper), lock, str(program), str(tmp_path)], env=env,
                               stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)  # fmt: skip
    try:
        assert process.stdout is not None and process.stdout.readline().strip() == "ready", process.stderr.read()
        assert sandbox_cache_use.hold_exclusive(lock) is None  # the server holds it
        process.send_signal(signal.SIGKILL)  # DevRoster killed: nothing of it closes anything
        process.wait(timeout=5)

        def free():
            held = sandbox_cache_use.hold_exclusive(lock)
            if held is not None:
                held.close()
            return held is not None

        assert _until(free, 10), "the supervisor ends the server once its parent is gone"
    finally:
        if process.poll() is None:
            process.kill()
        process.wait(timeout=5)
        for pipe in (process.stdout, process.stderr):
            if pipe:
                pipe.close()


@pytest.mark.parametrize("supervised", [False, True])
def test_a_pipe_that_cannot_be_reclaimed_still_lets_the_other_go_and_the_process_be_reaped(
        tmp_path, monkeypatch, supervised):  # fmt: skip
    from agent_dev.adapters import stdio_transport

    calls = []

    def failing(fd):
        calls.append(fd)
        if len(calls) == 1:
            raise DomainError(stdio_transport.ErrorCode.CAPABILITY_UNAVAILABLE, "회수 실패")

    monkeypatch.setattr(stdio_transport, "cleanup_pipe", failing)
    supervise = gate_sandbox.Wrapped([], {"state": "isolated"}) if supervised else None
    program = tmp_path / "server.py"
    program.write_text("import time\ntime.sleep(60)\n", encoding="utf-8")
    transport = stdio_transport.StdioTransport([sys.executable, str(program)], cwd=tmp_path,
                                               env={"PATH": "/usr/bin:/bin"}, deadline=time.monotonic() + 30,
                                               supervise=supervise)  # fmt: skip
    with pytest.raises(DomainError, match="회수 실패"):
        transport.close()
    assert len(calls) == 2 and transport.process.returncode is not None  # both tried, reaped
    assert all(pipe.closed for pipe in (transport.process.stdin, transport.process.stdout, transport.process.stderr))


GUARD_HELPER = """import os, sys, time
from agent_dev.adapters import process_guard
parent, pid_file = sys.argv[1], sys.argv[2]
def broken():  # once the server runs (its pid written), letting the pipes go fails
    end = time.monotonic() + 10
    while not os.path.exists(pid_file) and time.monotonic() < end:
        time.sleep(0.02)
    time.sleep(0.1)
    raise OSError("dup2 실패")
process_guard._detach_stdio = broken
sys.argv = ["process_guard", "--parent", parent, "--detach-stdio", "--", sys.executable, "-c",
            "import os, time; open(%r, 'w').write(str(os.getpid())); time.sleep(60)" % pid_file]
try:
    process_guard.main()
except OSError:
    pass
"""


def test_a_supervisor_that_cannot_let_its_pipes_go_still_ends_the_server(tmp_path):
    helper, pid_file = tmp_path / "guard.py", tmp_path / "server.pid"
    helper.write_text(GUARD_HELPER, encoding="utf-8")
    env = {"PATH": "/usr/bin:/bin", "PYTHONPATH": str(Path(__file__).resolve().parents[1])}
    done = subprocess.run([sys.executable, str(helper), str(os.getpid()), str(pid_file)], env=env, timeout=30,
                          capture_output=True, text=True, check=False)  # fmt: skip
    assert pid_file.exists(), done.stderr
    server = int(pid_file.read_text(encoding="utf-8"))

    def gone():
        try:
            os.kill(server, 0)
        except ProcessLookupError:
            return True
        return False

    assert _until(gone, 5), "the supervisor ended the server's group before it exited"
