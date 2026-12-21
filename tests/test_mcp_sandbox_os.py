"""T-125 1a: the isolation an MCP server runs in (``cache_only``), measured on the real tool.

Nothing is written but the server's own cache and temporary folder; secrets are not read; its
child processes are under the same limits; without ``network`` it reaches no address (not even
localhost) and serves no port. A fake home and management folder under the test's temporary folder.
"""

import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
from pathlib import Path
from types import SimpleNamespace

import pytest

from agent_dev.adapters import gate_sandbox as G

if os.name == "nt":
    pytest.skip("no isolation on Windows", allow_module_level=True)

G._cache.clear()
TOOL, REASON = G.available()
if TOOL is None:
    if os.environ.get("DEVROSTER_SANDBOX_TESTS") == "required":
        raise RuntimeError(f"isolation is required here but unavailable: {REASON}")
    pytest.skip(f"isolation unavailable: {REASON}", allow_module_level=True)

PROBE = r"""
import json, os, socket, subprocess, sys
out = {}
def attempt(name, action):
    try:
        action(); out[name] = "ok"
    except OSError as exc:
        out[name] = type(exc).__name__
def write(path):
    with open(path, "w", encoding="utf-8") as handle:
        handle.write("x")
args = json.loads(sys.argv[1])
attempt("outside", lambda: write(args["outside"]))
attempt("project", lambda: write(args["project"]))
attempt("home", lambda: write(args["home"]))
def cached():  # a tool makes its folder under the cache, then writes there
    os.makedirs(os.environ["XDG_CACHE_HOME"], exist_ok=True)
    write(os.path.join(os.environ["XDG_CACHE_HOME"], "made.txt"))
attempt("cache", cached)
attempt("tmp", lambda: write(os.path.join(os.environ.get("TMPDIR") or "/tmp", "made.txt")))
attempt("secret", lambda: open(args["secret"], encoding="utf-8").read())
attempt("devnull", lambda: write(os.devnull))
child = subprocess.run([sys.executable, "-c", "open(%r, 'w', encoding='utf-8').write('x')" % args["outside"]],
                       capture_output=True, text=True, encoding="utf-8")
out["child"] = "ok" if child.returncode == 0 else "denied"
def connect():
    with socket.create_connection(("127.0.0.1", args["port"]), timeout=3):
        pass
attempt("localhost", connect)
def serve():
    with socket.socket() as server:
        server.bind(("127.0.0.1", 0)); server.listen(1)
attempt("listen", serve)
print(json.dumps(out))
"""


@pytest.fixture
def place(tmp_path):
    # Linux: the isolation has its own /tmp, where a write would never reach a tree under the host's
    # /tmp (nor be refused): the tree is measured in a host folder outside it instead.
    root = tmp_path.resolve() if sys.platform == "darwin" else Path(tempfile.mkdtemp(dir="/var/tmp")).resolve()
    try:
        yield _place(root)
    finally:
        if root != tmp_path.resolve():
            shutil.rmtree(root, ignore_errors=True)


def _place(root):
    home, mgmt, source = root / "home", root / "mgmt", root / "src"
    config = source / ".agent-dev"
    for folder in (home / ".ssh", mgmt / "cli", config, root / "defhome", root / "elsewhere"):
        folder.mkdir(parents=True)
    (home / ".ssh" / "id_rsa").write_text("SECRET", encoding="utf-8")
    locations = SimpleNamespace(environment_file=config / "environment.json", oauth_dir=config / "oauth",
                                config_root=config, worktree_root=config / "runtime" / "worktrees",
                                state_db=config / "state.db")  # fmt: skip

    def spec(network=False):
        return G.spec_for({"verification": {"sandbox": "require"}}, bindings={}, locations=locations,
                          home=home, management=mgmt, default_home=root / "defhome", kind="mcp",
                          network=network, timeout=10, cache_anchor=config / "mcp" / "conn-1", cache_only=True)  # fmt: skip

    return SimpleNamespace(root=root, home=home, source=source, mgmt=mgmt, spec=spec)


def probe(place, network=False):
    with socket.socket() as server:  # a local server outside the isolation
        server.bind(("127.0.0.1", 0))
        server.listen(4)
        spec = place.spec(network)
        assert spec.cache_only and spec.cache and not spec.refused, spec.refused
        args = {"outside": str(place.root / "elsewhere" / "f.txt"), "project": str(place.source / "f.txt"),
                "home": str(place.home / "f.txt"), "secret": str(place.home / ".ssh" / "id_rsa"),
                "port": server.getsockname()[1]}  # fmt: skip
        env = {"PATH": os.environ.get("PATH", ""), "HOME": str(place.home)}
        wrapped = G.wrap([sys.executable, "-c", PROBE, json.dumps(args)], spec, env=env, cwd=place.source)
        try:
            assert wrapped.isolation["state"] == "isolated"
            result = subprocess.run(wrapped.argv, check=False, capture_output=True, text=True, encoding="utf-8", timeout=60,
                                    env=env, cwd=place.source, pass_fds=wrapped.fds)  # fmt: skip
        finally:
            wrapped.release()
    assert result.returncode == 0, result.stderr
    return json.loads(result.stdout.strip().splitlines()[-1]), spec


def test_an_mcp_server_writes_only_its_cache_and_reads_no_secret(place):
    found, spec = probe(place)
    assert found["outside"] != "ok" and not (place.root / "elsewhere" / "f.txt").exists(), found
    assert found["project"] != "ok" and found["home"] != "ok", found
    assert not any(p.exists() for p in (place.source / "f.txt", place.home / "f.txt")), "nothing reached the host"
    assert found["cache"] == "ok" and found["tmp"] == "ok" and found["devnull"] == "ok", found
    assert found["secret"] != "ok", found
    assert found["child"] == "denied", "its child processes are under the same limits"
    assert Path(spec.cache).is_relative_to(spec.cache_root) and "conn-1" not in spec.cache  # a hashed key


def test_an_mcp_server_without_network_reaches_nothing_and_serves_no_port(place):
    found, _ = probe(place)
    assert found["localhost"] != "ok", "not even a local server (DevRoster's own UI)"
    if sys.platform == "darwin":  # Linux: its own network namespace, unreachable from outside anyway
        assert found["listen"] != "ok", found


def test_an_mcp_server_allowed_the_network_reaches_it_and_still_writes_only_its_cache(place):
    found, spec = probe(place, network=True)
    assert spec.network and found["localhost"] == "ok", found
    assert found["outside"] != "ok" and found["cache"] == "ok", found


def test_the_cache_is_per_connection(place):
    first = place.spec()
    other = G.spec_for({"verification": {"sandbox": "require"}}, bindings={}, locations=None, home=place.home,
                       management=place.mgmt, default_home=place.root / "defhome", kind="mcp",
                       cache_anchor=place.source / ".agent-dev" / "mcp" / "conn-2", cache_only=True)  # fmt: skip
    assert first.cache != other.cache and first.cache_root == other.cache_root


ECHO = """import json, sys
for line in sys.stdin:
    q = json.loads(line)
    if 'id' not in q: continue
    r = {'protocolVersion': '2025-06-18'} if q['method'] == 'initialize' else {'tools': [{'name': 'read', 'inputSchema': {'type': 'object'}}]}
    print(json.dumps({'jsonrpc': '2.0', 'id': q['id'], 'result': r}), flush=True)
"""


def test_an_isolated_mcp_server_answers_holds_its_cache_and_lets_it_go(place):
    """T-125 2a on the real tool: McpClient(sandbox=spec) runs the server isolated under the
    supervisor; its cache is held (and recorded) while it lives and free once it is closed."""
    from agent_dev.adapters import sandbox_cache_use, sandbox_env
    from agent_dev.adapters.mcp_client import McpClient

    program = place.root / "echo.py"
    program.write_text(ECHO, encoding="utf-8")
    spec = place.spec()
    lock = sandbox_cache_use.lock_path(spec.cache_root, os.path.basename(spec.cache))
    config = {"transport": "stdio", "command": [sys.executable, str(program)]}
    with McpClient(config, cwd=place.source, sandbox=spec, timeout=60) as client:
        assert client.isolation["state"] == "isolated" and client.transport.supervised
        assert client.tools()[0]["name"] == "read"
        assert sandbox_cache_use.hold_exclusive(lock) is None
        assert os.path.basename(spec.cache) in sandbox_env.mcp_keys(spec.cache_record)
        supervisor = client.process
    assert supervisor.poll() is not None
    held = sandbox_cache_use.hold_exclusive(lock)
    assert held is not None, "the server, its supervisor and DevRoster all let the cache go"
    held.close()
