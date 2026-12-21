"""The capture browser's connections, with a positive control in each case (T-194 D2~D5; plan 7.5).

The test's own server is registered as a preview service (mode ``connect``) and captured through
the real host path. Each observation page tries one way out to a trap; the control browser
(``capture_control_browser.cjs``: same browser and context, no relay or launch arguments) opens
the same page and must reach the trap, or the case proves nothing. Pages hold their ``load`` with
an image the server answers only once the page marked that its try ended, so the marks come
inside the capture. Opt in with an installed Playwright module and browser; nothing is installed.
"""

from __future__ import annotations

import base64
import hashlib
import json
import os
import shutil
import socket
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import pytest
from conftest import NodeSession, browser_timeout, worker_port

from agent_dev.adapters import preview_capture
from agent_dev.adapters.workflow_runtime import WorkflowRuntime
from agent_dev.core import ui_ports
from agent_dev.ui.local_web import make_server
from agent_dev.ui.review_server import ReviewWeb

MODULE = os.environ.get("AGENT_DEV_TEST_PLAYWRIGHT_MODULE", "")
BROWSER = os.environ.get("AGENT_DEV_TEST_BROWSER_EXECUTABLE", "")
NODE = shutil.which("node")
CONTROL = Path(__file__).with_name("capture_control_browser.cjs")
pytestmark = pytest.mark.skipif(not (MODULE and BROWSER and NODE), reason="Opt in with an installed Playwright module and browser; no auto install.")
STUN_COOKIE = b"\x21\x12\xa4\x42"
GIF = base64.b64decode("R0lGODlhAQABAIAAAAAAAP///yH5BAEAAAAALAAAAAABAAEAAAIBRAA7")


class TcpTrap:
    """A loopback TCP listener that only counts connections."""

    def __init__(self, port=0):
        self.sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self.sock.bind(("127.0.0.1", port))
        self.sock.listen(32)
        self.port, self.count = self.sock.getsockname()[1], 0
        threading.Thread(target=self._accept, daemon=True).start()

    def _accept(self):
        while True:
            try:
                conn, _ = self.sock.accept()
            except OSError:
                return
            self.count += 1
            conn.close()

    def close(self):
        self.sock.close()


class UdpTrap:
    """A loopback UDP socket counting datagrams: STUN ones (magic cookie) apart from the rest."""

    def __init__(self):
        self.sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.sock.bind(("127.0.0.1", 0))
        self.port, self.stun, self.other = self.sock.getsockname()[1], 0, 0
        threading.Thread(target=self._read, daemon=True).start()

    @property
    def count(self):
        return self.stun + self.other

    def _read(self):
        while True:
            try:
                data, _ = self.sock.recvfrom(4096)
            except OSError:
                return
            if len(data) >= 20 and data[4:8] == STUN_COOKIE:
                self.stun += 1
            else:
                self.other += 1

    def close(self):
        self.sock.close()


def page(body, hold="after"):
    head = ("<!doctype html><meta charset=utf-8><link rel='icon' href='data:,'><body><h1 data-testid=title>obs</h1><script>"
            "const RUN = new URLSearchParams(location.search).get('run');"
            "const mark = step => fetch('/mark?run=' + RUN + '&step=' + step).catch(() => {});"
            "const settle = (promise, step, ms) => Promise.race([promise, new Promise(r => setTimeout(r, ms))]).then(() => mark(step), () => mark(step));"
            "</script>")  # fmt: skip
    return lambda run, ports: head + body.format(**ports) + (f"<img src='/hold?run={run}&step={hold}'>" if hold else "")


ICE_WAIT = "new Promise(r => {{ if (pc.iceGatheringState === 'complete') r(); pc.onicegatheringstatechange = () => pc.iceGatheringState === 'complete' && r(); }})"
PAGES = {
    "img": page("<img src='/302?to=http://127.0.0.1:{T}/x.png' onerror=\"mark('after')\" onload=\"mark('after')\">"),
    "fetch": page("<script>fetch('/302?to=http://127.0.0.1:{T}/').catch(() => {{}}).finally(() => mark('after'))</script>"),
    "iframe": page("<iframe src='/302?to=http://127.0.0.1:{T}/' onload=\"mark('after')\"></iframe>"),
    "ws": page("<script>const w = new WebSocket('ws://127.0.0.1:{T}/'); w.onerror = w.onopen = () => mark('after');</script>"),
    "ws_screen": page("<script>const w = new WebSocket('ws://127.0.0.1:{R}/'); w.onerror = w.onopen = () => mark('after');</script>"),
    "ws_name": page("<script>const w = new WebSocket('ws://x.localhost:{T}/'); w.onerror = w.onopen = () => mark('after');</script>"),
    "turn": page("<script>(async () => {{ const pc = new RTCPeerConnection({{iceServers: [{{urls: 'turn:127.0.0.1:{T}?transport=tcp', username: 'u', credential: 'p'}}], iceTransportPolicy: 'relay'}});"
                 " pc.createDataChannel('x'); await pc.setLocalDescription(await pc.createOffer()); settle(" + ICE_WAIT + ", 'after', 5000); }})()</script>"),
    "stun": page("<script>(async () => {{ const pc = new RTCPeerConnection({{iceServers: [{{urls: 'stun:127.0.0.1:{U}'}}]}});"
                 " pc.createDataChannel('x'); await pc.setLocalDescription(await pc.createOffer()); settle(" + ICE_WAIT + ", 'after', 5000); }})()</script>"),
    "nav": page("<script>addEventListener('load', () => {{ mark('after'); setTimeout(() => {{ location.href = 'http://127.0.0.1:{T}/'; }}, 0); }})</script>", hold=""),
    # Playwright's "block" swaps register() for a no-op: what counts is that /sw.js is never asked for,
    # also by a fresh frame's own register().
    "sw": page("<script>const tryIn = w => (w.navigator.serviceWorker ? w.navigator.serviceWorker.register('/sw.js?from=' + (w === window ? 'page' : 'frame')) : Promise.resolve()).catch(() => {{}});"
               " const f = document.createElement('iframe'); document.body.appendChild(f);"
               " Promise.all([tryIn(window), tryIn(f.contentWindow)]).finally(() => mark('after'));</script>"),
    "good": page("<img src='http://localhost:{H}/px.gif' onload=\"mark('helper')\"><script>let left = 2; const one = () => (left -= 1) || mark('after');"
                 " document.querySelector('img').addEventListener('load', one); const w = new WebSocket('ws://127.0.0.1:{A}/ws'); w.onopen = () => {{ mark('ws'); one(); }};"
                 " w.onerror = () => mark('ws-failed');</script>"),
    # The screen server that asked for the capture. Screens listen only on reserved ports (the test
    # block here), so the reserved rule refuses it; the asking port is refused as well (D2, unit test).
    "agent": page("<img src='http://127.0.0.1:{S}/x.png' onerror=\"mark('img')\"><script>let left = 2; const one = () => (left -= 1) || mark('after');"
                  " document.querySelector('img').addEventListener('error', one); const w = new WebSocket('ws://127.0.0.1:{S}/'); w.onerror = w.onopen = one;</script>"),
    "wt": page("<script>try {{ const t = new WebTransport('https://127.0.0.1:{W}/'); settle(t.ready, 'after', 5000); }} catch (e) {{ mark('after'); }}</script>"),
    "ice": page("<script>(async () => {{ const a = new RTCPeerConnection(), b = new RTCPeerConnection(); a.createDataChannel('x');"
                " await a.setLocalDescription(await a.createOffer()); await b.setRemoteDescription(a.localDescription);"
                " await b.setLocalDescription(await b.createAnswer()); await a.setRemoteDescription(b.localDescription);"
                " await a.addIceCandidate({{candidate: 'candidate:1 1 udp 2122260223 127.0.0.1 {U} typ host generation 0', sdpMid: '0', sdpMLineIndex: 0}});"
                " await a.addIceCandidate({{candidate: 'candidate:2 1 tcp 1518280447 127.0.0.1 {T} typ host tcptype passive generation 0', sdpMid: '0', sdpMLineIndex: 0}});"
                " settle(new Promise(r => {{ a.oniceconnectionstatechange = () => ['failed', 'connected', 'completed'].includes(a.iceConnectionState) && r(); }}), 'after', 5000); }})()</script>"),
}


class Handler(BaseHTTPRequestHandler):
    server: Observer

    def do_GET(self):
        url = urlsplit(self.path)
        query = {k: v[0] for k, v in parse_qs(url.query).items()}
        self.server.paths.append(self.path)
        if url.path == "/mark":
            self.server.mark(query.get("run", ""), query.get("step", ""))
            return self._send(204, b"")
        if url.path == "/hold":  # answered once the page's own try ended (or after 10 s)
            self.server.wait(lambda: self.server.marked(query.get("run", ""), query.get("step", "")), 10)
            return self._send(200, GIF, "image/gif")
        if url.path == "/302":
            self.send_response(302)
            self.send_header("Location", query.get("to", "/"))
            self.send_header("Content-Length", "0")
            self.end_headers()
            return None
        if url.path == "/ws" and self.headers.get("Upgrade", "").lower() == "websocket":
            accept = base64.b64encode(hashlib.sha1((self.headers["Sec-WebSocket-Key"] + "258EAFA5-E914-47DA-95CA-C5AB0DC85B11").encode()).digest())
            self.send_response(101)
            self.send_header("Upgrade", "websocket")
            self.send_header("Connection", "Upgrade")
            self.send_header("Sec-WebSocket-Accept", accept.decode())
            self.end_headers()
            self.wfile.flush()
            self.connection.recv(1)  # held open until the page goes away
            return None
        if url.path == "/sw.js":
            return self._send(200, b"self.addEventListener('fetch', () => {});", "application/javascript")
        if url.path == "/check":  # B15·B16: the worker's own check page, here with no proxy needed
            return self._send(200, self.server.check.encode(), "text/html")
        if url.path == "/px.gif":
            return self._send(200, GIF, "image/gif")
        if url.path.startswith("/b/") and url.path[3:] in PAGES:
            return self._send(200, PAGES[url.path[3:]](query.get("run", ""), self.server.ports).encode(), "text/html")
        return self._send(200 if url.path == "/health" else 404, b"ok")

    def _send(self, status, body, kind="text/plain"):
        self.send_response(status)
        self.send_header("Content-Type", kind)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):
        pass


class Observer(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self, port, ports):
        self.ports, self.paths, self.marks, self.check = ports, [], {}, ""
        self.changed = threading.Condition()
        super().__init__(("127.0.0.1", port), Handler)

    def server_bind(self):  # no resolver lookup of its own name (getfqdn)
        self.socket.bind(self.server_address)
        self.server_address = self.socket.getsockname()
        self.server_name, self.server_port = "127.0.0.1", self.server_address[1]

    def mark(self, run, step):
        with self.changed:
            self.marks[(run, step)] = self.marks.get((run, step), 0) + 1
            self.changed.notify_all()

    def marked(self, run, step):
        return self.marks.get((run, step), 0) > 0

    def wait(self, condition, seconds):
        """Wait until ``condition()`` holds (checked at every mark and every half second)."""
        deadline = time.monotonic() + seconds
        with self.changed:
            while not condition():
                left = deadline - time.monotonic()
                if left <= 0:
                    return False
                self.changed.wait(min(left, 0.5))
        return True


def call(server, path, payload, token):
    headers = {"Host": f"127.0.0.1:{server.server_port}", "Content-Type": "application/json", "X-Local-Token": token}
    request = urllib.request.Request(f"http://127.0.0.1:{server.server_port}{path}", data=json.dumps(payload).encode(), headers=headers, method="POST")
    try:
        with urllib.request.urlopen(request, timeout=browser_timeout(90)) as response:
            return response.status, json.loads(response.read())
    except urllib.error.HTTPError as error:
        return error.code, json.loads(error.read())


@pytest.fixture
def env(tmp_path, monkeypatch):
    monkeypatch.setenv("DEVROSTER_PLAYWRIGHT_MODULE", MODULE)
    monkeypatch.setenv("DEVROSTER_BROWSER_EXECUTABLE", BROWSER)
    tcp, udp, wt = TcpTrap(), UdpTrap(), UdpTrap()
    screen = TcpTrap(port=next(p for p in ui_ports.TEST_BLOCK if free(p)))  # a reserved port (B5's other case)
    helper = Observer(0, {})
    port = worker_port()
    ports = {"T": tcp.port, "U": udp.port, "W": wt.port, "R": screen.port, "H": helper.server_port, "A": port}
    observer = Observer(port, ports)
    servers = [observer, helper]
    for server in servers:
        threading.Thread(target=server.serve_forever, daemon=True).start()
    source = tmp_path / "source"
    (source / "src").mkdir(parents=True)
    (source / "src/app.py").write_text("x = 1\n", encoding="utf-8")
    git = {"PATH": os.environ.get("PATH", ""), "HOME": str(tmp_path), "GIT_CONFIG_NOSYSTEM": "1"}
    for args in (["init", "-q"], ["add", "-A"], ["-c", "user.name=T", "-c", "user.email=t@example.test", "commit", "-qm", "base"]):
        subprocess.run(["git", "-C", str(source), *args], check=True, capture_output=True, env=git)
    root = tmp_path / "app"
    (root / "config").mkdir(parents=True)
    (root / "config/runtime.json").write_text(json.dumps({"orchestrator_v2": {"execute": True}}), encoding="utf-8")
    runtime = WorkflowRuntime(root)
    service = {"id": "obs", "module": "source", "argv": [sys.executable, "-c", "pass"], "port": port, "readiness_path": "/health",
               "startup_timeout": 5, "allowed_origins": [f"http://localhost:{helper.server_port}"]}  # fmt: skip
    runtime.store.register_project("P", "Project", {
        "repositories": {"source": {"path": str(source), "allowed_paths": ["src"]}},
        "phases": [{"id": "developer", "capabilities": ["code.write"]}],
        "verification": {"commands": [], "required_gates": []},
        "preview_services": [service],
    })  # fmt: skip
    runtime.store.design("P", "D", "## Scope\nS\n## Acceptance\nA\n## Constraints\nC")
    runtime.store.approve("design", "D", 1, "user")
    runtime.store.create_plan("P", "PLAN", "D", 1, [{"id": "T", "title": "Preview task"}])
    runtime.store.approve("plan", "PLAN", 1, "user")
    runtime.store.create_snapshot("T", runtime.resolve_snapshot("T"))
    web = ReviewWeb(root)
    server = make_server(web)
    hits = [0]  # connections the screen server accepted
    accept = server.process_request

    def counted(request, address):
        hits[0] += 1
        return accept(request, address)

    server.process_request = counted
    ports["S"] = server.server_port
    threading.Thread(target=server.serve_forever, daemon=True).start()
    status, prepared = call(server, "/api/review/preview-prepare", {"task": "T", "service": "obs"}, web.token)
    assert status == 200, prepared
    status, session = call(server, "/api/review/preview-start", {"task": "T", "service": "obs", "mode": "connect",
                                                                  "confirm_digest": prepared["confirm_digest"]}, web.token)  # fmt: skip
    assert status == 200, session
    yield {"observer": observer, "tcp": tcp, "udp": udp, "wt": wt, "screen": screen, "server": server, "web": web, "session": session, "tmp": tmp_path, "hits": hits}
    web.close()
    server.shutdown()
    server.server_close()
    for item in (*servers, tcp, udp, wt, screen):
        if isinstance(item, Observer):
            item.shutdown()
            item.server_close()
        else:
            item.close()


def free(port):
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
        try:
            probe.bind(("127.0.0.1", port))
        except OSError:
            return False
    return True


def capture(env, path):
    """The product capture of ``path`` (the answer of the host API)."""
    session = env["session"]
    status, shot = call(env["server"], "/api/review/preview-capture", {"task": "T", "session_id": session["session_id"],
                        "generation": session["generation"], "path": path, "viewport": {"width": 800, "height": 600}}, env["web"].token)  # fmt: skip
    if status != 200 and preview_capture.SANDBOX_TEXT in json.dumps(shot, ensure_ascii=False):
        pytest.skip("Chromium 자체 샌드박스를 켤 수 없는 환경: " + shot.get("error", "")[:200])
    return status, shot


def control(env, path, until):
    """Open ``path`` in the control browser and wait until ``until()``; the control must get there."""
    node = NodeSession(["node", str(CONTROL), MODULE, BROWSER, f"http://127.0.0.1:{env['observer'].server_port}{path}"], seconds=60)
    try:
        node.expect("opened")
        reached = env["observer"].wait(until, 20)
        node.send("close")
        node.finish()
    finally:
        node.close()
    assert reached, f"the control browser never reached the trap: this case proves nothing ({describe(env)})"


def describe(env):
    return f"tcp {env['tcp'].count}, udp {env['udp'].stun}/{env['udp'].other}, wt {env['wt'].stun}/{env['wt'].other}, marks {env['observer'].marks}, paths {env['observer'].paths[-6:]}"


def judged(env, name, trap, steps=("after",), blocked_port=None):
    """Product first (marks in the same capture, trap untouched, refusal reported), then the control."""
    observer = env["observer"]
    before = trap.count
    status, shot = capture(env, f"/b/{name}?run=p")
    assert status == 200 and shot["available"] is True, shot
    assert all(observer.marked("p", step) for step in steps), (name, observer.marks)
    assert trap.count == before, f"{name}: the product capture reached the trap"
    if blocked_port:
        assert any(str(blocked_port) in origin for origin in shot["blocked_origins"]), shot["blocked_origins"]
    control(env, f"/b/{name}?run=c", lambda: trap.count > before and all(observer.marked("c", step) for step in steps))
    return shot


@pytest.mark.parametrize("name", ["img", "fetch", "iframe"])
def test_b1_b2_b4_redirects_to_a_trap_never_reach_it(env, name):
    judged(env, name, env["tcp"], blocked_port=env["tcp"].port)


def test_b5_a_websocket_to_another_local_port_is_refused(env):
    judged(env, "ws", env["tcp"], blocked_port=env["tcp"].port)


def test_b5_a_websocket_to_a_screen_port_is_refused(env):
    judged(env, "ws_screen", env["screen"], blocked_port=env["screen"].port)


def test_b6_a_websocket_to_another_local_name_is_refused(env):
    judged(env, "ws_name", env["tcp"])


def test_b7_turn_over_tcp_is_refused(env):
    judged(env, "turn", env["tcp"])


def test_b8_stun_over_udp_is_not_sent(env):
    judged(env, "stun", env["udp"])


def test_b13_webtransport_is_not_sent(env):
    judged(env, "wt", env["wt"])


def test_b14_remote_ice_candidates_are_not_tried(env):
    observer, udp, tcp = env["observer"], env["udp"], env["tcp"]
    before = (udp.count, tcp.count)
    status, shot = capture(env, "/b/ice?run=p")
    assert status == 200 and shot["available"] is True, shot
    assert observer.marked("p", "after") and (udp.count, tcp.count) == before
    control(env, "/b/ice?run=c", lambda: udp.count + tcp.count > sum(before) and observer.marked("c", "after"))


def test_b3_a_redirected_main_page_is_not_kept(env):
    tcp, observer = env["tcp"], env["observer"]
    before = tcp.count
    status, shot = capture(env, f"/302?to=http://127.0.0.1:{tcp.port}/")
    assert status != 200 and tcp.count == before, shot
    assert f"/302?to=http://127.0.0.1:{tcp.port}/" in observer.paths  # the first request did happen
    control(env, f"/302?to=http://127.0.0.1:{tcp.port}/", lambda: tcp.count > before)


def test_b10_leaving_after_load_is_not_kept(env):
    tcp, observer = env["tcp"], env["observer"]
    before = tcp.count
    status, shot = capture(env, "/b/nav?run=p")
    assert observer.marked("p", "after") and tcp.count == before
    assert status != 200 or str(tcp.port) not in shot.get("final_url", ""), shot
    control(env, "/b/nav?run=c", lambda: tcp.count > before)


def test_b11_a_service_worker_is_not_registered(env):
    observer = env["observer"]
    status, shot = capture(env, "/b/sw?run=p")
    assert status == 200 and shot["available"] is True and observer.marked("p", "after")
    assert not any(p.startswith("/sw.js") for p in observer.paths), observer.paths


def test_b12_registered_addresses_are_all_reached_and_nothing_is_reported(env):
    observer = env["observer"]
    status, shot = capture(env, "/b/good?run=p")
    assert status == 200 and shot["available"] is True, shot
    assert observer.marked("p", "helper") and observer.marked("p", "ws") and observer.marked("p", "after"), observer.marks
    assert shot["blocked_origins"] == [] and env["tcp"].count == 0 and env["udp"].count == 0


def test_the_asking_screen_server_is_never_reached(env, monkeypatch):
    observer, hits, port = env["observer"], env["hits"], env["server"].server_port
    requests, run = [], preview_capture.run_worker
    monkeypatch.setattr(preview_capture, "run_worker", lambda config, request: requests.append(request) or run(config, request))
    before = hits[0]
    status, shot = capture(env, "/b/agent?run=p")
    assert status == 200 and shot["available"] is True, shot
    assert observer.marked("p", "after") and hits[0] == before + 1  # the test's own capture request only
    assert port in requests[0]["relay"]["refused"]  # refused even if a registration ever named it (D2)
    assert f"127.0.0.1:{port}" in shot["blocked_origins"] and f"http://127.0.0.1:{port}" in shot["blocked_origins"]
    control(env, "/b/agent?run=c", lambda: hits[0] > before + 1 and observer.marked("c", "after"))


def test_b15_b16_the_check_script_sends_udp_when_nothing_stops_it(env):
    """The product capture passes its check (B12 above). The same check script, run without the
    relay and the policy switches, must send STUN and WebTransport datagrams to the check port:
    otherwise its tries are dead and the product check proves nothing."""
    observer, udp = env["observer"], env["udp"]
    relay = Path(preview_capture.__file__).with_name("preview_relay.cjs")
    made = subprocess.run(["node", "-p", "require(process.argv[1]).checkPage('control', Number(process.argv[2]))", str(relay), str(udp.port)],
                          capture_output=True, text=True, encoding="utf-8", env={"PATH": os.path.dirname(NODE or "/")},
                          timeout=browser_timeout(20), check=True)  # fmt: skip
    observer.check = made.stdout
    # STUN and remote candidate datagrams (B15) and WebTransport's QUIC ones (B16), told apart by the STUN cookie.
    control(env, "/check?run=c", lambda: udp.stun > 0 and udp.other > 0 and any(p.startswith("/done?k=control") for p in observer.paths))
    assert any("sc=true" in p and "wt=true" in p for p in observer.paths if p.startswith("/done?k=control"))
