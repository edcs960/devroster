"""T-91: browser launches in parallel test workers share a few slots (browser_session_preload.cjs)."""

import os
import shutil
import socket
import subprocess
from pathlib import Path

import pytest

FAKE = """
const state = {failNext: false};
module.exports = {chromium: {
  get failNext() { return state.failNext; }, set failNext(v) { state.failNext = v; },
  launch: async () => {
    if (state.failNext) { state.failNext = false; throw new Error('launch failed'); }
    return {close: async () => {}, newContext: async () => ({addCookies: async () => {}, newPage: async () => ({})})};
  },
}};
"""


def free_block(size=2):
    # A range of its own (12000-14999): real browser slots use 15000-18999 and worker_port()
    # 20000-31999, so no other test in a parallel run can take these numbers meanwhile (T-91).
    name = os.environ.get("PYTEST_XDIST_WORKER", "")
    index = int(name[2:]) if name.startswith("gw") and name[2:].isdigit() else 0
    start = 12000 + (index % 30) * 100
    for base in range(start, start + 100, 10):
        sockets = []
        try:
            for port in range(base, base + size):
                sock = socket.socket()
                sock.bind(("127.0.0.1", port))
                sockets.append(sock)
            return base
        except OSError:
            continue
        finally:
            for sock in sockets:
                sock.close()
    pytest.skip("no free port block for the slot check")


# A browser test that gets no session (a child environment without DEVROSTER_TEST_SESSION, T-182)
# waits for a slot all the same.
@pytest.mark.parametrize("session", ["test-session", None])
def test_slots_limit_concurrent_launches_and_free_on_close(tmp_path, session):
    if not shutil.which("node"):
        pytest.skip("node is not installed")
    (tmp_path / "fake-playwright.cjs").write_text(FAKE, encoding="utf-8")
    preload = Path(__file__).with_name("browser_session_preload.cjs")
    env = {
        "PATH": os.environ.get("PATH", ""),
        "DEVROSTER_TEST_BROWSER_SLOTS": "2",
        "DEVROSTER_TEST_BROWSER_SLOT_WAIT": "1",
        "DEVROSTER_TEST_BROWSER_SLOT_PORT": str(free_block()),
        "NODE_OPTIONS": f'--require "{preload.as_posix()}"',
    } | ({"DEVROSTER_TEST_SESSION": session} if session else {})
    result = subprocess.run(
        ["node", str(Path(__file__).with_name("browser_slots_check.cjs")), str(tmp_path)],
        capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=60, check=False, env=env,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert result.stdout.strip().endswith("ok")
