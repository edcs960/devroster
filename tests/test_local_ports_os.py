"""macOS, real sandbox-exec: a command without the network does not reach or take over a local server
that was listening before it started, and still reaches its own (T-183)."""

import errno
import json
import os
import socket
import subprocess
import sys

import pytest

from agent_dev.adapters import gate_sandbox as G
from agent_dev.adapters import local_listeners as L

if sys.platform != "darwin":
    pytest.skip("macOS rules (Linux: a command without the network has its own network namespace)", allow_module_level=True)
G._cache.clear()
if G.available()[0] != "sandbox-exec":
    pytest.skip("sandbox-exec unavailable here", allow_module_level=True)

PROBE = """
import json, socket, sys
tcp_out, udp_out = int(sys.argv[1]), int(sys.argv[2])
found = {}
def reach(port):
    s = socket.socket()
    try:
        s.connect(("127.0.0.1", port))
        return "ok"
    except OSError as e:
        return e.errno
    finally:
        s.close()
found["outside"] = reach(tcp_out)
own = socket.socket()
try:
    own.bind(("127.0.0.1", 0)); found["own_bind"] = "ok"
except OSError as e:
    found["own_bind"] = e.errno
try:
    own.listen(1); found["own_listen"] = "ok"
except OSError as e:
    found["own_listen"] = e.errno
found["own"] = reach(own.getsockname()[1]) if found["own_listen"] == "ok" else "unbound"
cross = socket.socket()
try:
    cross.bind(("127.0.0.1", udp_out)); cross.listen(1); found["cross"] = reach(udp_out)
except OSError as e:
    found["cross"] = e.errno
u = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
try:
    u.sendto(b"x", ("127.0.0.1", udp_out)); found["udp"] = "ok"
except OSError as e:
    found["udp"] = e.errno
mine = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
try:
    mine.bind(("127.0.0.1", 0)); found["own_udp_bind"] = "ok"
except OSError as e:
    found["own_udp_bind"] = e.errno
try:
    if found["own_udp_bind"] != "ok":
        raise LookupError
    u.sendto(b"y", mine.getsockname()); mine.settimeout(5); found["own_udp"] = mine.recv(8).decode()
except LookupError:
    found["own_udp"] = "unbound"
except OSError as e:
    found["own_udp"] = e.errno
back = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
try:
    back.bind(("127.0.0.1", tcp_out)); found["cross_udp"] = "ok"
except OSError as e:
    found["cross_udp"] = e.errno
taken = socket.socket(); taken.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
try:
    taken.bind(("127.0.0.1", tcp_out)); found["bind"] = "ok"
except OSError as e:
    found["bind"] = e.errno
print(json.dumps(found))
"""


def udp_with_free_tcp_number():
    """An outside UDP socket on a number no TCP socket here holds: the command opens a TCP server there."""
    for _ in range(20):
        udp = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        udp.bind(("127.0.0.1", 0))
        with socket.socket() as check:
            try:
                check.bind(("127.0.0.1", udp.getsockname()[1]))
                return udp
            except OSError:
                udp.close()
    pytest.skip("no free TCP number next to a UDP one")


def measure(tmp_path, through_json=False):
    root = tmp_path.resolve()
    worktree = root / "wt" / "T" / "src"
    for folder in (worktree, root / "home", root / "mgmt", root / "defhome", root / "src" / ".git"):
        folder.mkdir(parents=True, exist_ok=True)
    bindings = {"source": {"worktree": str(worktree), "path": str(root / "src"), "common_dir": str(root / "src" / ".git")}}
    spec = G.spec_for({"verification": {"sandbox": "prefer", "cpu_limit": True}}, bindings=bindings, home=root / "home",
                      management=root / "mgmt", default_home=root / "defhome", network=False, timeout=30)  # fmt: skip
    if through_json:  # as the check server gets it: written to its settings, the folder held, read back
        records = root / "checks"
        records.mkdir()
        spec = G.Spec.from_json(json.loads(json.dumps(G.with_write_blocked(spec.to_json(), records))))
    for _ in range(5):
        server = socket.socket()
        server.bind(("", 0))  # a wildcard listener: the one a 127.0.0.1 bind with SO_REUSEADDR could take traffic from
        server.listen(4)
        udp = udp_with_free_tcp_number()
        try:
            env = {"PATH": os.environ.get("PATH", ""), "HOME": str(root / "home")}
            tcp_out, udp_out = server.getsockname()[1], udp.getsockname()[1]
            wrapped = G.wrap([sys.executable, "-I", "-c", PROBE, str(tcp_out), str(udp_out)], spec, env=env, cwd=worktree)
            try:
                profile = wrapped.argv[wrapped.argv.index("-p") + 1]
                if f'(remote tcp "*:{udp_out}")' in profile or f'(remote udp "*:{tcp_out}")' in profile:
                    continue  # the other kind holds the same number in the list read (a probe, another program): again
                result = subprocess.run(wrapped.argv, check=False, capture_output=True, text=True, encoding="utf-8",
                                        timeout=60, env=env, cwd=worktree, pass_fds=wrapped.fds)  # fmt: skip
            finally:
                wrapped.release()
        finally:
            server.close()
            udp.close()
        assert result.returncode == 0, result.stderr
        return wrapped.isolation, json.loads(result.stdout.strip().splitlines()[-1])
    pytest.skip("the test's numbers kept meeting the other kind's")


@pytest.mark.parametrize("through_json", [False, True])
def test_a_server_listening_before_is_refused_and_the_commands_own_is_reached(tmp_path, through_json):
    isolation, found = measure(tmp_path, through_json)
    assert isolation["local"] == "outside_blocked"
    assert found == {"outside": errno.EPERM, "own_bind": "ok", "own_listen": "ok", "own": "ok", "cross": "ok", "udp": errno.EPERM,
                     "own_udp_bind": "ok", "own_udp": "y", "cross_udp": "ok", "bind": errno.EPERM}, found  # fmt: skip


def test_without_a_trusted_list_no_local_server_is_reached(tmp_path, monkeypatch):
    monkeypatch.setattr(L, "outside_ports", lambda: None)
    isolation, found = measure(tmp_path)
    assert isolation["local"] == "all_blocked"
    # nothing reached, nothing bound (own servers, port 0 included), no port taken over
    # listen() without a bind still takes a random port (measured): no chosen port, so none taken over, and not reached
    assert found == {"outside": errno.EPERM, "own_bind": errno.EPERM, "own_listen": "ok", "own": errno.EPERM, "cross": errno.EPERM,
                     "udp": errno.EPERM, "own_udp_bind": errno.EPERM, "own_udp": "unbound", "cross_udp": errno.EPERM,
                     "bind": errno.EPERM}, found  # fmt: skip
