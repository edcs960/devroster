"""macOS, real sandbox-exec: a command without the network reaches the local TCP ports it was approved,
and nothing else; no run of the task serves one of them (T-199)."""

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
    pytest.skip("macOS rules (Linux: the approved ports are not used)", allow_module_level=True)
G._cache.clear()
if G.available()[0] != "sandbox-exec":
    pytest.skip("sandbox-exec unavailable here", allow_module_level=True)

PROBE = """
import json, socket, sys
allowed, other = int(sys.argv[1]), int(sys.argv[2])
found = {}
def reach(host, port, family=socket.AF_INET):
    s = socket.socket(family)
    s.settimeout(3)
    try:
        s.connect((host, port))
        return "ok"
    except OSError as e:
        return e.errno if e.errno is not None else type(e).__name__
    finally:
        s.close()
found["v4"] = reach("127.0.0.1", allowed)
found["v6"] = reach("::1", allowed, socket.AF_INET6)
found["name"] = reach("localhost", allowed, socket.getaddrinfo("localhost", allowed, type=socket.SOCK_STREAM)[0][0])
found["other"] = reach("127.0.0.1", other)
found["remote"] = reach("192.0.2.1", allowed)
taken = socket.socket(); taken.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
try:
    taken.bind(("127.0.0.1", allowed)); found["bind"] = "ok"
except OSError as e:
    found["bind"] = e.errno
own = socket.socket()
try:
    own.bind(("127.0.0.1", 0)); own.listen(1); found["own"] = reach("127.0.0.1", own.getsockname()[1])
except OSError as e:
    found["own"] = e.errno
u = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
try:
    u.sendto(b"x", ("127.0.0.1", allowed)); found["udp"] = "ok"
except OSError as e:
    found["udp"] = e.errno
print(json.dumps(found))
"""
SERVE = """
import json, socket, sys
allowed = int(sys.argv[1])
found = {}
taken = socket.socket(); taken.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
try:
    taken.bind(("127.0.0.1", allowed)); found["bind"] = "ok"
except OSError as e:
    found["bind"] = e.errno
s = socket.socket(); s.settimeout(3)
try:
    s.connect(("127.0.0.1", allowed)); found["reach"] = "ok"
except OSError as e:
    found["reach"] = e.errno
print(json.dumps(found))
"""


def folders(tmp_path):
    root = tmp_path.resolve()
    worktree = root / "wt" / "T" / "src"
    for folder in (worktree, root / "home", root / "mgmt", root / "defhome", root / "src" / ".git"):
        folder.mkdir(parents=True, exist_ok=True)
    bindings = {"source": {"worktree": str(worktree), "path": str(root / "src"), "common_dir": str(root / "src" / ".git")}}
    return root, worktree, bindings


def spec_of(tmp_path, port, *, network=False, kind="gate", through_json=False):
    root, worktree, bindings = folders(tmp_path)
    snapshot = {"local_ports_version": 1, "verification": {"sandbox": "prefer", "cpu_limit": True,
                "commands": [{"name": "db", "command": ["x"], "local_ports": [port]}]}}  # fmt: skip
    spec = G.spec_for(snapshot, bindings=bindings, home=root / "home", management=root / "mgmt", default_home=root / "defhome",
                      network=network, timeout=30, kind=kind, **({} if network else {"local_ports": (port,)}))  # fmt: skip
    if through_json:  # as the check server gets it
        records = root / "checks"
        records.mkdir(exist_ok=True)
        spec = G.Spec.from_json(json.loads(json.dumps(G.with_write_blocked(spec.to_json(), records))))
    return root, worktree, spec


def run(spec, root, worktree, code, *args):
    env = {"PATH": os.environ.get("PATH", ""), "HOME": str(root / "home")}
    wrapped = G.wrap([sys.executable, "-I", "-c", code, *map(str, args)], spec, env=env, cwd=worktree)
    try:
        result = subprocess.run(wrapped.argv, check=False, capture_output=True, text=True, encoding="utf-8",
                                timeout=60, env=env, cwd=worktree, pass_fds=wrapped.fds)  # fmt: skip
    finally:
        wrapped.release()
    assert result.returncode == 0, result.stderr
    return wrapped.isolation, json.loads(result.stdout.strip().splitlines()[-1])


def below_ephemeral(sock, host):
    """Bind to a free port an approval may name (below macOS's automatic range, review 5)."""
    for port in range(30000 + os.getpid() % 9000, 49152, 97):
        try:
            sock.bind((host, port))
            return
        except OSError:
            continue
    pytest.skip("no free port below the automatic range")


def servers():
    """An outside dual-stack server (approved, like Postgres listening on '*') and a 127.0.0.1 one (not approved)."""
    allowed = socket.socket(socket.AF_INET6)
    allowed.setsockopt(socket.IPPROTO_IPV6, socket.IPV6_V6ONLY, 0)
    below_ephemeral(allowed, "::")
    allowed.listen(8)
    other = socket.socket()
    other.bind(("127.0.0.1", 0))
    other.listen(8)
    return allowed, other


@pytest.mark.parametrize("through_json", [False, True])
def test_the_approved_port_is_reached_and_nothing_else(tmp_path, through_json):
    allowed, other = servers()
    udp = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)  # the same number held by UDP outside: TCP alone is opened
    try:
        port = allowed.getsockname()[1]
        try:
            udp.bind(("127.0.0.1", port))
        except OSError:
            pytest.skip("the UDP number next to the server is taken")
        root, worktree, spec = spec_of(tmp_path, port, through_json=through_json)
        isolation, found = run(spec, root, worktree, PROBE, port, other.getsockname()[1])
    finally:
        allowed.close()
        other.close()
        udp.close()
    assert isolation["local"] == "outside_blocked" and isolation["local_ports"] == [port]
    assert f"허용한 로컬 포트 {port} 제외)]" in G.evidence_line(isolation)
    assert found == {"v4": "ok", "v6": "ok", "name": "ok", "other": errno.EPERM, "remote": errno.EPERM,
                     "bind": errno.EPERM, "own": "ok", "udp": errno.EPERM}, found  # fmt: skip


def test_without_a_trusted_list_the_approved_port_is_still_reached(tmp_path, monkeypatch):
    monkeypatch.setattr(L, "outside_ports", lambda: None)
    allowed, other = servers()
    try:
        port = allowed.getsockname()[1]
        root, worktree, spec = spec_of(tmp_path, port)
        isolation, found = run(spec, root, worktree, PROBE, port, other.getsockname()[1])
    finally:
        allowed.close()
        other.close()
    assert isolation["local"] == "all_blocked"
    assert found["v4"] == "ok" and found["other"] == errno.EPERM and found["bind"] == errno.EPERM
    assert found["own"] == errno.EPERM  # its own servers stay refused, as before


@pytest.mark.parametrize("kind", ["preview", "cli"])
def test_a_run_with_the_network_never_serves_an_approved_port(tmp_path, kind):
    allowed, _ = servers()
    _.close()
    try:
        port = allowed.getsockname()[1]
        root, worktree, spec = spec_of(tmp_path, port, network=True, kind=kind)
        assert spec.bind_refused == (port,)
        _, found = run(spec, root, worktree, SERVE, port)
    finally:
        allowed.close()
    assert found == {"bind": errno.EPERM, "reach": "ok"}, found


def test_many_refused_ports_still_start(tmp_path):
    """S4: the refusals are one rule however many (no limit); 300 of them still make a working profile."""
    allowed, other = servers()
    try:
        port = allowed.getsockname()[1]
        root, worktree, spec = spec_of(tmp_path, port)
        many = tuple(sorted({port, *range(20000, 20299)}))
        spec = G.Spec.from_json({**spec.to_json(), "bind_refused": list(many)})
        assert spec.bind_refused == many
        _, found = run(spec, root, worktree, PROBE, port, other.getsockname()[1])
    finally:
        allowed.close()
        other.close()
    assert found["v4"] == "ok" and found["bind"] == errno.EPERM


TAKE = """
import json, socket, sys
wanted, got = int(sys.argv[1]), set()
held = []
for _ in range(200):
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    held.append(s)
    got.add(s.getsockname()[1])
print(json.dumps({"took": wanted in got, "lowest": min(got)}))
"""


def test_binding_port_zero_never_hands_out_an_approved_port(tmp_path):
    """Review 5: with the approved server down, a run binding port 0 again and again gets only ports from
    macOS's automatic range, which an approval may not name, so never the approved one."""
    probe = socket.socket()
    below_ephemeral(probe, "127.0.0.1")
    port = probe.getsockname()[1]
    probe.close()  # the server is down
    root, worktree, spec = spec_of(tmp_path, port, network=True, kind="cli")
    assert spec.bind_refused == (port,)
    _, found = run(spec, root, worktree, TAKE, port)
    assert found["took"] is False and found["lowest"] >= 49152, found
