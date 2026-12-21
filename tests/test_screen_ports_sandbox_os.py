"""T-182 D1·D24 on the real macOS isolation: DevRoster's screen ports are refused by any address.

A dual-stack listener outside the isolation on a screen port (the test block) and one on a port outside the
range. From inside, every address form of the screen port fails with the isolation's EPERM (not
ECONNREFUSED: that would be no listener, not the rule); the same forms reach the other port wherever the
profile reaches local servers at all. A screen port free outside is not opened inside either. The listeners
are opened after the Spec was made. A fake home and management folder under the test's temporary folder.
Linux: a command without network has its own network namespace; one with network has no port rule (T-140).
"""

import errno
import json
import os
import socket
import subprocess
import sys
from types import SimpleNamespace

import pytest

from agent_dev.adapters import gate_sandbox as G
from agent_dev.core import ui_ports

if sys.platform != "darwin":
    pytest.skip("the port rules are macOS isolation rules (Linux: T-140)", allow_module_level=True)

G._cache.clear()
TOOL, REASON = G.available()
if TOOL is None:
    if os.environ.get("DEVROSTER_SANDBOX_TESTS") == "required":
        raise RuntimeError(f"isolation is required here but unavailable: {REASON}")
    pytest.skip(f"isolation unavailable: {REASON}", allow_module_level=True)

PROBE = r"""
import errno, json, socket, sys
args = json.loads(sys.argv[1])
def name(exc):
    return errno.errorcode.get(exc.errno, str(exc.errno))
def connect(host, port):
    family = socket.AF_INET6 if ":" in host else socket.AF_INET
    try:
        if host == "localhost":
            socket.create_connection((host, port), timeout=3).close()
        else:
            with socket.socket(family) as s:
                s.settimeout(3); s.connect((host, port))
        return "ok"
    except OSError as exc:
        return name(exc)
def bind(host, port):
    family = socket.AF_INET6 if ":" in host else socket.AF_INET
    try:
        with socket.socket(family) as s:
            s.bind((host, port)); s.listen(1)
        return "ok"
    except OSError as exc:
        return name(exc)
out = {"screen": {h: connect(h, args["screen"]) for h in args["hosts"]},
       "other": {h: connect(h, args["other"]) for h in args["hosts"]},
       "bind": {h: bind(h, args["free"]) for h in ("127.0.0.1", "0.0.0.0", "::1")}}
print(json.dumps(out))
"""
HOSTS = ("127.0.0.1", "0.0.0.0", "localhost", "::1", "::ffff:127.0.0.1")


@pytest.fixture
def place(tmp_path):
    root = tmp_path.resolve()
    home, mgmt, source = root / "home", root / "mgmt", root / "src"
    config = source / ".agent-dev"
    worktree = config / "runtime" / "worktrees" / "T" / "src"
    for folder in (home, mgmt / "cli", source / ".git", worktree, root / "defhome"):
        folder.mkdir(parents=True)
    locations = SimpleNamespace(environment_file=config / "environment.json", oauth_dir=config / "oauth",
                                config_root=config, worktree_root=config / "runtime" / "worktrees",
                                state_db=config / "state.db")  # fmt: skip
    bindings = {"src": {"worktree": str(worktree), "path": str(source), "common_dir": str(source / ".git")}}

    def spec(kind, network):
        mcp = {"cache_anchor": config / "mcp" / "conn-1", "cache_only": True} if kind == "mcp" else {}
        made = G.spec_for({"verification": {"sandbox": "require"}}, bindings={} if mcp else bindings, locations=locations,
                          home=home, management=mgmt, default_home=root / "defhome", kind=kind, network=network,
                          timeout=10, **mcp)  # fmt: skip
        assert made.mode == "require" and not made.refused, made.refused
        return made

    return SimpleNamespace(root=root, home=home, worktree=worktree, spec=spec)


def listener(port):
    """A dual-stack listener (IPv4 too), or an IPv4 one where this computer has no IPv6 (then ::1 is left out)."""
    try:
        server = socket.socket(socket.AF_INET6)
        server.setsockopt(socket.IPPROTO_IPV6, socket.IPV6_V6ONLY, 0)
        server.bind(("::", port))
        dual = True
    except OSError:
        server.close()
        server = socket.socket(socket.AF_INET)
        server.bind(("127.0.0.1", port))
        dual = False
    server.listen(16)
    return server, dual


def measure(place, kind, network, *, through_json=False):
    spec = place.spec(kind, network)
    if through_json:  # the confirm command: the app's Spec read back by the check server
        spec = G.Spec.from_json(json.loads(json.dumps(spec.to_json())))
    screen_server, dual = listener(ui_ports.pick(lambda p: listener(p)[0].close()))
    other_server, _ = listener(0)
    try:
        screen, other = screen_server.getsockname()[1], other_server.getsockname()[1]
        assert screen in ui_ports.TEST_BLOCK and screen in spec.ui_ports and not ui_ports.allowed(other)
        with socket.socket() as probe:  # a screen port free outside, given back before the command runs
            free = ui_ports.pick(lambda p: probe.bind(("127.0.0.1", p)))
        hosts = HOSTS if dual else tuple(h for h in HOSTS if ":" not in h)
        args = {"screen": screen, "other": other, "free": free, "hosts": hosts}
        env = {"PATH": os.environ.get("PATH", ""), "HOME": str(place.home)}
        wrapped = G.wrap([sys.executable, "-I", "-c", PROBE, json.dumps(args)], spec, env=env, cwd=place.worktree)
        try:
            assert wrapped.isolation["state"] == "isolated"
            result = subprocess.run(wrapped.argv, check=False, capture_output=True, text=True, encoding="utf-8",
                                    timeout=60, env=env, cwd=place.worktree, pass_fds=wrapped.fds)  # fmt: skip
        finally:
            wrapped.release()
    finally:
        screen_server.close()
        other_server.close()
    assert result.returncode == 0, result.stderr
    found = json.loads(result.stdout.strip().splitlines()[-1])
    if not dual:
        print("no dual-stack listener here: ::1 and ::ffff:127.0.0.1 left out")
    return found


EPERM = errno.errorcode[errno.EPERM]
# (kind, network, through JSON, reaches local servers at all): the MCP server without network reaches nothing,
# nor a command without network a server listening before it started (T-183)
CASES = [("gate", False, True, False), ("gate", True, True, True), ("gate", False, False, False),
         ("preview", True, False, True), ("mcp", False, False, False), ("mcp", True, False, True)]  # fmt: skip


@pytest.mark.parametrize(("kind", "network", "through_json", "reaches"), CASES)
def test_a_screen_port_is_refused_by_every_address_and_another_port_is_not(place, kind, network, through_json, reaches):
    found = measure(place, kind, network, through_json=through_json)
    assert set(found["screen"].values()) == {EPERM}, found  # refused by the rule, not for want of a listener
    if reaches:  # the control: same forms, a port outside the range
        mapped = found["other"].pop("::ffff:127.0.0.1", None)
        assert set(found["other"].values()) == {"ok"}, found
        # Without network only "localhost:*" is allowed, and the IPv4-mapped form is not part of it (measured):
        # refused anyway, as every other address is.
        assert mapped in (("ok", None) if network else (EPERM, None)), mapped
    else:  # refused by a rule, not for want of a listener
        assert set(found["other"].values()) == {EPERM}, found
    assert set(found["bind"].values()) == {EPERM}, found  # nor taken first from inside
