"""The capture browser's relay on its own (T-194 D2, D4 step 2; plan 7.3 N1~N6).

A Python SOCKS5 client talks to the relay started by ``capture_relay_harness.cjs``: an echo
server stands for a registered service and a listener that only counts stands for anything else.
"""

from __future__ import annotations

import json
import os
import queue
import shutil
import socket
import subprocess
import threading
from pathlib import Path

import pytest

from agent_dev.adapters import preview_capture
from agent_dev.core import ui_ports

NODE = shutil.which("node")
HARNESS = Path(__file__).with_name("capture_relay_harness.cjs")
pytestmark = pytest.mark.skipif(not NODE, reason="node is not installed")


class Listener:
    """A loopback TCP server that counts connections; echoes what it gets when ``echo``."""

    def __init__(self, family=socket.AF_INET, host="127.0.0.1", echo=True):
        self.sock = socket.socket(family, socket.SOCK_STREAM)
        self.sock.bind((host, 0))
        self.sock.listen(16)
        self.port, self.count, self.echo = self.sock.getsockname()[1], 0, echo
        threading.Thread(target=self._accept, daemon=True).start()

    def _accept(self):
        while True:
            try:
                conn, _ = self.sock.accept()
            except OSError:
                return
            self.count += 1
            if self.echo:
                threading.Thread(target=self._serve, args=(conn,), daemon=True).start()
            else:
                conn.close()

    @staticmethod
    def _serve(conn):
        with conn:
            while data := conn.recv(4096):
                conn.sendall(data)

    def close(self):
        self.sock.close()


class Relay:
    """The harness process: options in, ports out, ``state()`` for what the relay recorded."""

    def __init__(self, **options):
        options.setdefault("refused", [])
        options.setdefault("block", list(ui_ports.TEST_BLOCK))
        options.setdefault("check_name", "c0ffee.localhost")
        options.setdefault("token", "t2token")
        self.process = subprocess.Popen([NODE, str(HARNESS)], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                        stderr=subprocess.DEVNULL, text=True, encoding="utf-8",
                                        env={"PATH": os.path.dirname(NODE or "/")})  # fmt: skip
        self.lines: queue.Queue = queue.Queue()
        threading.Thread(target=self._read, daemon=True).start()
        self.started = self._ask(json.dumps(options))
        self.port = self.started.get("port")

    def _read(self):
        for line in self.process.stdout:
            self.lines.put(line)

    def _ask(self, line):
        self.process.stdin.write(line + "\n")
        self.process.stdin.flush()
        return json.loads(self.lines.get(timeout=30))

    def state(self):
        return self._ask("state")

    def close(self):
        if self.process.poll() is None:
            self.process.stdin.close()
            try:
                self.process.wait(timeout=10)
            except subprocess.TimeoutExpired:
                self.process.kill()
                self.process.wait(timeout=5)


@pytest.fixture
def relays():
    made = []

    def start(**options):
        made.append(Relay(**options))
        return made[-1]

    yield start
    for relay in made:
        relay.close()


def exact(sock, size):
    data = b""
    while len(data) < size:
        chunk = sock.recv(size - len(data))
        if not chunk:
            break
        data += chunk
    return data


def greet(port, methods=b"\x00"):
    sock = socket.create_connection(("127.0.0.1", port), timeout=10)
    sock.sendall(b"\x05" + bytes([len(methods)]) + methods)
    return sock, exact(sock, 2)


def connect(port, host, target, atyp=3, command=1):
    """(socket, reply code) of one CONNECT (or another command) through the relay."""
    sock, answer = greet(port)
    assert answer == b"\x05\x00"
    if atyp == 1:
        address = socket.inet_aton(host)
    elif atyp == 4:
        address = socket.inet_pton(socket.AF_INET6, host)
    else:
        raw = host.encode("latin-1")
        address = bytes([len(raw)]) + raw
    sock.sendall(bytes([5, command, 0, atyp]) + address + target.to_bytes(2, "big"))
    reply = exact(sock, 10)
    return sock, reply[1] if len(reply) == 10 else None


def http(sock, path):
    """(status, body) of one GET through an open tunnel (keep-alive)."""
    sock.sendall(f"GET {path} HTTP/1.1\r\nHost: x\r\n\r\n".encode())
    head = b""
    while b"\r\n\r\n" not in head:
        chunk = sock.recv(1)
        if not chunk:
            return None, b""
        head += chunk
    lines = head.decode("latin-1").split("\r\n")
    size = next(int(line.split(":")[1]) for line in lines if line.lower().startswith("content-length"))
    return int(lines[0].split()[1]), exact(sock, size)


@pytest.mark.parametrize("atyp", [1, 3])
def test_n1_a_registered_address_is_joined(relays, atyp):
    echo = Listener()
    try:
        relay = relays(allowed=[f"127.0.0.1:{echo.port}"])
        sock, code = connect(relay.port, "127.0.0.1", echo.port, atyp=atyp)
        with sock:
            assert code == 0
            sock.sendall(b"ping")
            assert exact(sock, 4) == b"ping"
    finally:
        echo.close()


@pytest.mark.parametrize("atyp", [1, 3])
def test_n2_a_port_outside_the_registered_set_is_refused(relays, atyp):
    echo, trap = Listener(), Listener(echo=False)
    try:
        relay = relays(allowed=[f"127.0.0.1:{echo.port}"])
        sock, code = connect(relay.port, "127.0.0.1", trap.port, atyp=atyp)
        sock.close()
        assert code == 2 and trap.count == 0
        assert f"127.0.0.1:{trap.port}" in relay.state()["refused"]  # D7: a loopback refusal is reported
    finally:
        echo.close()
        trap.close()


@pytest.mark.parametrize("atyp", [1, 3])
def test_n3_screen_ports_are_refused_even_when_registered(relays, atyp):
    trap = Listener(echo=False)
    try:
        relay = relays(allowed=[f"127.0.0.1:{trap.port}"], refused=[trap.port])
        sock, code = connect(relay.port, "127.0.0.1", trap.port, atyp=atyp)
        sock.close()
        assert code == 2 and trap.count == 0
        assert relay.port in ui_ports.TEST_BLOCK
        sock, code = connect(relay.port, "127.0.0.1", relay.port, atyp=atyp)  # the relay itself is a screen port
        sock.close()
        assert code == 2
    finally:
        trap.close()


def test_n3_the_host_hands_the_screen_range_and_the_asking_port():
    from_host = preview_capture.relay_ports(54321)
    assert from_host["block"] == list(ui_ports.TEST_BLOCK)
    assert set(from_host["refused"]) == {*ui_ports.reserved(), 54321}


def test_n3_a_busy_port_is_skipped_and_no_free_port_is_told(relays):
    busy = Listener(echo=False)
    try:
        relay = relays(allowed=[], block=[busy.port, *ui_ports.TEST_BLOCK])
        assert relay.port != busy.port and relay.port in ui_ports.TEST_BLOCK
        assert relays(allowed=[], block=[busy.port]).started == {"error": "no_port"}
    finally:
        busy.close()


def test_n4_localhost_reaches_a_server_on_the_ipv6_loopback(relays):
    try:
        six = Listener(family=socket.AF_INET6, host="::1")
    except OSError:
        pytest.skip("this computer has no ::1 loopback")
    try:
        relay = relays(allowed=[f"localhost:{six.port}"])
        sock, code = connect(relay.port, "localhost", six.port)
        with sock:
            assert code == 0
            sock.sendall(b"six")
            assert exact(sock, 3) == b"six"
    finally:
        six.close()


@pytest.mark.parametrize("host", ["x.localhost", "127.0.0.2", "0.0.0.0", "localhost.", "LOCALHOST", "::1", "[::1]",
                                  "::ffff:127.0.0.1", "127.0.0.1."])  # fmt: skip
def test_n4_only_the_exact_registered_name_is_joined(relays, host):
    echo = Listener()
    try:
        relay = relays(allowed=[f"127.0.0.1:{echo.port}", f"localhost:{echo.port}"])
        sock, code = connect(relay.port, host, echo.port)
        sock.close()
        assert code == 2 and echo.count == 0
    finally:
        echo.close()


def test_n4_an_ipv6_address_is_refused(relays):
    echo = Listener()
    try:
        relay = relays(allowed=[f"127.0.0.1:{echo.port}"])
        sock, code = connect(relay.port, "::1", echo.port, atyp=4)
        sock.close()
        assert code not in (0, None) and echo.count == 0
    finally:
        echo.close()


@pytest.mark.parametrize("command", [2, 3])  # BIND, UDP ASSOCIATE
def test_n5_only_connect_is_served(relays, command):
    echo = Listener()
    try:
        relay = relays(allowed=[f"127.0.0.1:{echo.port}"])
        sock, code = connect(relay.port, "127.0.0.1", echo.port, command=command)
        sock.close()
        assert code == 7 and echo.count == 0
    finally:
        echo.close()


def test_n5_only_no_authentication_is_accepted(relays):
    relay = relays(allowed=[])
    sock, answer = greet(relay.port, methods=b"\x02")
    sock.close()
    assert answer == b"\x05\xff"
    sock, answer = greet(relay.port, methods=b"\x02\x00")
    sock.close()
    assert answer == b"\x05\x00"


def test_n5_a_cut_greeting_ends_the_connection(relays):
    relay = relays(allowed=[])
    with socket.create_connection(("127.0.0.1", relay.port), timeout=10) as sock:
        sock.sendall(b"\x05")
        sock.shutdown(socket.SHUT_WR)
        assert sock.recv(10) == b""


def test_n5_connections_over_the_cap_are_closed(relays):
    relay = relays(allowed=[])
    held = []
    try:
        for _ in range(64):
            sock, answer = greet(relay.port)
            held.append(sock)
            assert answer == b"\x05\x00"
        with socket.create_connection(("127.0.0.1", relay.port), timeout=10) as extra:
            extra.sendall(b"\x05\x01\x00")
            try:
                assert extra.recv(2) == b""
            except ConnectionResetError:
                pass
    finally:
        for sock in held:
            sock.close()


def test_n6_the_check_name_is_answered_by_the_relay_once_per_path(relays):
    echo = Listener()
    try:
        relay = relays(allowed=[f"127.0.0.1:{echo.port}"], check_name="c0ffee.localhost", token="t2token")
        sock, code = connect(relay.port, "c0ffee.localhost", 80)  # an early CONNECT left unused is not counted
        sock.close()
        assert code == 0
        sock, code = connect(relay.port, "c0ffee.localhost", 80)
        with sock:
            assert code == 0
            status, body = http(sock, "/")
            assert status == 200 and b"<p id=k>t2token</p>" in body
            assert http(sock, "/favicon.ico")[0] == 404  # not counted
            assert http(sock, "/")[0] == 404  # each path once
            assert relay.state()["done"] is None
            assert http(sock, "/done?k=t2token&sc=true&wt=true")[0] == 204
            assert http(sock, "/")[0] is None  # after both: closed
        assert relay.state()["done"] == {"k": "t2token", "sc": "true", "wt": "true"}
        sock, code = connect(relay.port, "c0ffee.localhost", 80)
        sock.close()
        assert code == 2
        sock, code = connect(relay.port, "beef.localhost", 80)  # another token
        sock.close()
        assert code == 2 and echo.count == 0
        state = relay.state()
        assert "beef.localhost:80" in state["refused"]
        assert not any("c0ffee" in target for target in state["refused"])  # the check name stays in memory
    finally:
        echo.close()


def test_n4_only_host_name_characters_are_reported(relays):
    relay = relays(allowed=[])
    for host in ("127.0.0.1\u00ff<b>", "127.0.0.1 x"):
        sock, code = connect(relay.port, host, 80)
        sock.close()
        assert code == 2
    assert relay.state()["refused"] == []


def test_n6_the_check_page_names_the_udp_socket(relays):
    relay = relays(allowed=[])
    sock, code = connect(relay.port, "c0ffee.localhost", 80)
    with sock:
        assert code == 0
        status, body = http(sock, "/")
    assert status == 200 and f"<p id=u>{relay.started['udp']}</p>".encode() in body
    assert relay.started["udp"] in ui_ports.TEST_BLOCK
    probe = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    probe.sendto(b"x", ("127.0.0.1", relay.started["udp"]))
    probe.close()
    for _ in range(50):
        if relay.state()["datagrams"]:
            break
    assert relay.state()["datagrams"] == 1
