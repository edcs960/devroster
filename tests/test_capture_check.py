"""The capture worker's check before the real address, with a fake Playwright (T-194 D3~D5;
plan 7.4 N7~N11). Only ``node`` is needed.

The fake browser lives inside the module root and reaches the check page the way a browser would:
through the relay named by the ``--proxy-server`` argument. A mode decides how it misbehaves.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
from pathlib import Path

import pytest
from conftest import browser_timeout

from agent_dev.adapters import preview_capture as PC
from agent_dev.core import ui_ports

NODE = shutil.which("node")
WORKER = Path(PC.__file__).with_name("preview_worker.cjs")
pytestmark = pytest.mark.skipif(not NODE, reason="node is not installed")

FAKE = r"""
const fs = require('node:fs');
const net = require('node:net');
const dgram = require('node:dgram');
const vm = require('node:vm');
const MODE = %(mode)s;
const MARK = %(mark)s;
const record = (key, value) => {
  const now = fs.existsSync(MARK) ? JSON.parse(fs.readFileSync(MARK, 'utf8')) : {};
  now[key] = value;
  fs.writeFileSync(MARK, JSON.stringify(now));
};
// One GET through a SOCKS5 tunnel to name:80, as a browser using the relay would.
const socksGet = (port, name, path) => new Promise((resolve, reject) => {
  const sock = net.connect(port, '127.0.0.1');
  let buf = Buffer.alloc(0), stage = 0;
  sock.on('error', reject);
  sock.on('close', () => resolve(null));
  sock.on('connect', () => sock.write(Buffer.from([5, 1, 0])));
  sock.on('data', data => {
    buf = Buffer.concat([buf, data]);
    if (stage === 0 && buf.length >= 2) {
      buf = buf.subarray(2); stage = 1;
      const n = Buffer.from(name);
      sock.write(Buffer.concat([Buffer.from([5, 1, 0, 3, n.length]), n, Buffer.from([0, 80])]));
    }
    if (stage === 1 && buf.length >= 10) {
      if (buf[1] !== 0) { sock.destroy(); return; }
      buf = buf.subarray(10); stage = 2;
      sock.write(`GET ${path} HTTP/1.1\r\nHost: ${name}\r\n\r\n`);
    }
    if (stage === 2) {
      const end = buf.indexOf('\r\n\r\n');
      if (end < 0) return;
      const size = Number((/content-length: (\d+)/i.exec(buf.subarray(0, end).toString()) || [0, 0])[1]);
      if (buf.length < end + 4 + size) return;
      stage = 3;
      resolve(buf.subarray(end + 4, end + 4 + size).toString());
      sock.end();
    }
  });
});
const sendUdp = port => new Promise(resolve => {
  const sock = dgram.createSocket('udp4');
  sock.send(Buffer.from('x'), port, '127.0.0.1', () => { sock.close(); setTimeout(resolve, 50); });
});
// The check page's own script with no WebRTC and a WebTransport that throws (N11): the end mark
// still goes out.
const runScript = async (body, send) => {
  const script = body.slice(body.indexOf('<script>') + 8, body.indexOf('</script>'));
  const fetched = [];
  vm.runInNewContext(script, {
    window: {isSecureContext: true}, setTimeout,
    WebTransport: function () { throw new Error('none here'); },
    fetch: url => { fetched.push(url); return Promise.resolve(); },
  });
  for (let i = 0; i < 100 && !fetched.length; i += 1) await new Promise(resolve => setTimeout(resolve, 10));
  record('script_fetch', fetched);
  if (fetched.length) await send(fetched[0]);
};
module.exports = {chromium: {launch: async options => {
  record('launch', options);
  const port = Number(/socks5:\/\/127\.0\.0\.1:(\d+)/.exec(options.args.find(a => a.startsWith('--proxy-server')))[1]);
  let body = '', url = '', late = 0;
  const gotos = [];
  const page = {
    on: () => {},
    goto: async target => {
      gotos.push(target);
      record('gotos', gotos);
      url = target;
      const host = new URL(target).hostname;
      if (!host.endsWith('.localhost')) {
        if (MODE === 'leave_origin') url = 'http://127.0.0.1:9/elsewhere';
        return;
      }
      if (MODE === 'no_proxy') throw new Error('page.goto: net::ERR_NAME_NOT_RESOLVED at ' + target);
      body = await socksGet(port, host, '/');
      const token = /<p id=k>(\w+)<\/p>/.exec(body)[1];
      const udp = Number(/const U = (\d+);/.exec(body)[1]);
      record('udp', udp);
      const send = path => socksGet(port, host, path);
      if (MODE === 'udp_before') await sendUdp(udp);
      if (MODE === 'udp_late') late = udp;
      if (MODE === 'run_script') return runScript(body, send);
      if (MODE === 'bad_body') body = '<p id=k>other</p>';
      if (MODE === 'no_done') return;
      const k = MODE === 'bad_k' ? 'other' : token;
      await send(`/done?k=${k}&sc=${MODE === 'sc_false' ? 'false' : 'true'}&wt=${MODE === 'wt_false' ? 'false' : 'true'}`);
    },
    textContent: async () => ((/<p id=k>(\w+)<\/p>/.exec(body) || [])[1] || ''),
    url: () => url,
    waitForTimeout: async () => {},
    evaluate: async () => [],
    screenshot: async ({path}) => {
      if (late) await sendUdp(late);
      if (MODE === 'leave_during_shot') url = 'http://127.0.0.1:9/elsewhere';
      fs.writeFileSync(path, 'png');
    },
  };
  return {close: async () => {}, newContext: async () => ({route: async () => {}, on: () => {}, newPage: async () => page})};
}}};
"""


def capture(tmp_path, mode):
    """(worker answer, what the fake recorded, screenshot left) for one capture in ``mode``."""
    pw = tmp_path / "node_modules" / "playwright"
    pw.mkdir(parents=True)
    mark = tmp_path / "mark.json"
    (pw / "index.js").write_text(FAKE % {"mode": json.dumps(mode), "mark": json.dumps(str(mark))}, encoding="utf-8")
    shot = tmp_path / "s.png"
    request = {"module": str(pw), "module_root": str(tmp_path / "node_modules"), "executable": "/x",
               "origin": "http://127.0.0.1:1", "url": "http://127.0.0.1:1/", "allowed_origins": [],
               "viewport": {"width": 400, "height": 400}, "screenshot": str(shot), "timeout_ms": 1000,
               "max_elements": 1, "relay": PC.relay_ports(0)}  # fmt: skip
    result = subprocess.run([NODE, str(WORKER)], input=json.dumps(request), capture_output=True, text=True, encoding="utf-8",
                            env={"PATH": os.path.dirname(NODE or "/")}, timeout=browser_timeout(40), check=False)  # fmt: skip
    seen = json.loads(mark.read_text(encoding="utf-8")) if mark.is_file() else {}
    return json.loads(result.stdout.strip().splitlines()[-1]), seen, shot.is_file()


def real_gotos(seen):
    return [url for url in seen.get("gotos", []) if ".localhost" not in url]


def test_n7_n10_the_check_passes_and_the_real_address_opens(tmp_path):
    out, seen, shot = capture(tmp_path, "ok")
    assert out.get("code") is None and out["final_url"] == "http://127.0.0.1:1/" and shot
    assert real_gotos(seen) == ["http://127.0.0.1:1/"]
    check = seen["gotos"][0]
    assert check.startswith("http://") and check.endswith(".localhost/")
    assert seen["udp"] in ui_ports.TEST_BLOCK
    assert out["relay_refused"] == [] and out["blocked"] == []


@pytest.mark.parametrize("mode", ["no_proxy", "bad_body", "bad_k", "no_done"])
def test_n7_no_proof_of_the_relay_stops_before_the_real_address(tmp_path, mode):
    out, seen, shot = capture(tmp_path, mode)
    assert out["code"] == "proxy_unused" and real_gotos(seen) == [] and not shot


def test_n8_the_launch_arguments_are_fixed(tmp_path):
    _out, seen, _shot = capture(tmp_path, "ok")
    options = seen["launch"]
    assert "proxy" not in options and options["chromiumSandbox"] is True
    port = options["args"][0].rsplit(":", 1)[1]
    assert int(port) in ui_ports.TEST_BLOCK
    assert options["args"] == [
        f"--proxy-server=socks5://127.0.0.1:{port}",
        "--proxy-bypass-list=<-loopback>",
        "--host-resolver-rules=MAP * ~NOTFOUND , EXCLUDE 127.0.0.1",
        "--webrtc-ip-handling-policy=disable_non_proxied_udp",
        "--force-webrtc-ip-handling-policy=disable_non_proxied_udp",
        "--disable-quic",
    ]


@pytest.mark.parametrize("mode", ["leave_origin", "leave_during_shot"])
def test_n9_a_page_that_left_the_registered_origin_is_not_kept(tmp_path, mode):
    out, _seen, shot = capture(tmp_path, mode)
    assert out["code"] == "left_origin" and not shot


def test_n10_udp_outside_the_relay_before_the_end_mark_stops_the_capture(tmp_path):
    out, seen, shot = capture(tmp_path, "udp_before")
    assert out["code"] == "webrtc_unguarded" and real_gotos(seen) == [] and not shot


def test_n10_a_late_datagram_throws_the_result_away(tmp_path):
    out, seen, shot = capture(tmp_path, "udp_late")
    assert out["code"] == "webrtc_unguarded" and real_gotos(seen) == ["http://127.0.0.1:1/"] and not shot


@pytest.mark.parametrize("mode", ["sc_false", "wt_false"])
def test_n11_a_check_that_could_not_run_stops_the_capture(tmp_path, mode):
    out, seen, shot = capture(tmp_path, mode)
    assert out["code"] == "udp_check_unavailable" and real_gotos(seen) == [] and not shot


def test_n11_the_check_script_sends_its_end_mark_when_every_try_throws(tmp_path):
    out, seen, _shot = capture(tmp_path, "run_script")
    assert len(seen["script_fetch"]) == 1 and seen["script_fetch"][0].endswith("&sc=true&wt=false")
    assert out["code"] == "udp_check_unavailable" and real_gotos(seen) == []
