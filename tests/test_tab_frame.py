"""T-182 ③b: the frame for each screen tab's key (session.js, script integrity, the one list of
screen paths, tab_for). Nothing checks the key yet (PR④); these keep the frame whole."""

import base64
import hashlib
import hmac
import http.client
import http.server
import json
import os
import re
import shutil
import subprocess
import threading
from pathlib import Path

import pytest
from conftest import browser_timeout

from agent_dev.ui import session
from agent_dev.ui.local_web import LocalWeb
from agent_dev.ui.shared_assets import (
    ASSET_PATHS,
    NAVIGATION_ASSETS,
    PAGE_PATHS,
    SCREENS,
    with_integrity,
)

ASSETS = Path(session.__file__).with_name("assets")
PAGES = sorted(ASSETS.glob("*.html"))
SCRIPT = re.compile(r"<script\b[^>]*>", re.IGNORECASE)


@pytest.fixture
def home(tmp_path, monkeypatch):
    monkeypatch.setenv("DEVROSTER_HOME", str(tmp_path / "home"))
    return tmp_path


class Running:
    def __init__(self, instance):
        self.instance = instance
        self.port = instance.server_address[1]
        self.thread = threading.Thread(target=instance.serve_forever, daemon=True)
        self.thread.start()

    def get(self, path):
        # http.client does not follow redirects: a path answered by a redirect counts as served.
        connection = http.client.HTTPConnection("127.0.0.1", self.port, timeout=5)
        try:
            connection.request("GET", path)
            response = connection.getresponse()
            return response.status, response.getheader("Content-Type") or "", response.read()
        finally:
            connection.close()

    def close(self):
        self.instance.shutdown()
        studio = getattr(self.instance, "studio", None)
        if studio is not None:
            studio.close()
        self.instance.server_close()
        self.thread.join(timeout=5)


def _servers(root):
    from agent_dev.ui import dashboard, setup_server, studio_server

    yield "studio", studio_server.make_server(root / "a", 0)
    yield "setup", setup_server.make_server(root / "b", 0)
    yield "dashboard", dashboard.make_server(root / "c", 0)


def _candidates():
    names = {path.name for path in ASSETS.iterdir() if path.is_file()}
    # "/launch" is the session guard's own page (screen_gate.admit), answered before any server table.
    # Only the start script of this version's content hash is served (D22 개정 10).
    paths = {"/", "/favicon.ico", "/index.html", "/launch/", "/dashboard", "/dashboard/", "/launch-0123456789abcdef.js"}
    paths |= {"/" + name for name in names}
    paths |= {"/" + name.removesuffix(".html") for name in names if name.endswith(".html")}
    paths |= {"/" + name.removesuffix(".html") + "/" for name in names if name.endswith(".html")}
    return sorted(paths | PAGE_PATHS | set(ASSET_PATHS))


def test_the_servers_answer_exactly_the_listed_paths(home):
    """D22: PAGE_PATHS and ASSET_PATHS are what the screen servers answer outside /api/, no more
    and no less. A new screen or file goes into the list, or PR④'s session check would refuse it
    (or let an unlisted one through)."""
    served, bodies = set(), {}
    for name, instance in _servers(home):
        server = Running(instance)
        try:
            for path in _candidates():
                status, kind, body = server.get(path)
                if status < 400:
                    served.add(path)
                    if status == 200 and path in ASSET_PATHS:
                        bodies.setdefault(path, set()).add(body)
                if status == 200 and kind.startswith("text/html"):
                    _assert_pinned(body, f"{name} {path}")
        finally:
            server.close()
    assert served == PAGE_PATHS | set(ASSET_PATHS)
    for path, seen in bodies.items():  # integrity pins the file's bytes: each server sends them as they are
        assert seen == {(ASSETS / ASSET_PATHS[path]).read_bytes()}, path


def _assert_pinned(page, where):
    tags = SCRIPT.findall(page.decode("utf-8"))
    assert tags, where
    for tag in tags:
        source = re.search(r'src="([^"]+)"', tag)
        assert source, f"{where}: {tag}"  # no inline scripts (CSP), every script a listed file
        name = ASSET_PATHS.get(source.group(1))
        assert name, f"{where}: {tag}"
        digest = base64.b64encode(hashlib.sha256((ASSETS / name).read_bytes()).digest()).decode("ascii")
        assert f'integrity="sha256-{digest}"' in tag, f"{where}: {tag}"


def test_every_screen_loads_session_js_first():
    """D30: the tab key's sender runs before any screen script can fetch."""
    assert len(PAGES) == 18
    assert {page.stem for page in PAGES} == {*SCREENS, "dashboard"}
    for page in PAGES:
        tags = SCRIPT.findall(page.read_text(encoding="utf-8"))
        assert tags[0] == '<script src="/session.js" defer>', page.name
        assert sum("/session.js" in tag for tag in tags) == 1, page.name
        for tag in tags:
            assert re.search(r'src="([^"]+)"', tag).group(1) in ASSET_PATHS, f"{page.name}: {tag}"


def test_with_integrity_pins_only_listed_scripts():
    page = b'<script src="/session.js" defer></script><script src="/not-listed.js"></script>'
    pinned = with_integrity(page)
    digest = base64.b64encode(hashlib.sha256((ASSETS / "session.js").read_bytes()).digest())
    assert pinned == (
        b'<script src="/session.js" integrity="sha256-' + digest + b'" defer></script><script src="/not-listed.js"></script>'
    )


def test_session_js_is_served_by_every_screen_server(home):
    assert "/session.js" in NAVIGATION_ASSETS and LocalWeb.matches("/session.js")
    for name, instance in _servers(home):
        server = Running(instance)
        try:
            status, kind, body = server.get("/session.js")
            assert (status, kind.split(";")[0]) == (200, "text/javascript"), name
            assert body == (ASSETS / "session.js").read_bytes(), name
        finally:
            server.close()


def test_tab_for_is_a_per_port_hmac_of_a_fresh_root():
    expected = hmac.new(session.TAB_ROOT, b"devroster-tab:8765", hashlib.sha256).digest()
    assert session.tab_for(8765) == base64.urlsafe_b64encode(expected).rstrip(b"=").decode("ascii")
    assert session.tab_for(8765) != session.tab_for(8766)
    assert re.fullmatch(r"[A-Za-z0-9_-]{43}", session.tab_for(1))
    assert len(session.TAB_ROOT) == 32


# Same-origin pages never open in a tab of their own with noopener: such a tab gets no copy of
# sessionStorage and so no tab key (D30). Only these open another site.
EXTERNAL_TABS = {
    ("integrations.js", "window.open(result.authorization_url,'_blank','noopener')"),  # the provider's sign-in
    ("integrations.html", '<a id="official" target="_blank" rel="noopener"'),  # official guide (https only, set by script)
    ("messengers.html", '<a href="https://api.slack.com/apps" target="_blank" rel="noopener"'),
    # Another project's server: another port, so another origin. The unnamed tab loses its opener
    # and goes to that server's one-time start address, which gives it its own tab key (D36 ⑥).
    ("setup.js", "window.open('','_blank')"),
}
NEW_TAB = re.compile(r"\b(?:window|globalThis|self|top|parent)\.open\(|noopener|noreferrer|_blank")
BARE_OPEN = re.compile(r"(?<![\w$.])open\(")  # the global open(), unless the file has its own `function open(`


def test_no_same_origin_page_opens_without_its_session_storage():
    found = set()
    for path in sorted(ASSETS.glob("*")):
        if path.suffix not in {".html", ".js"}:
            continue
        text = path.read_text(encoding="utf-8")
        matches = list(NEW_TAB.finditer(text))
        if "function open(" not in text:
            matches += [m for m in BARE_OPEN.finditer(text) if not text[: m.start()].endswith("function ")]
        for match in matches:
            known = [snippet for name, snippet in EXTERNAL_TABS if name == path.name and snippet in text]
            inside = any(text.find(snippet) <= match.start() < text.find(snippet) + len(snippet) for snippet in known)
            assert inside, f"{path.name}: {match.group(0)}"
            found |= {(path.name, snippet) for snippet in known if text.find(snippet) <= match.start()}
    assert found == EXTERNAL_TABS


def test_the_official_guide_link_is_another_site_only():
    """integrations.html's new-tab link takes its address from the catalog: always https elsewhere."""
    from agent_dev.adapters.integration_catalog import catalog

    script = (ASSETS / "integrations.js").read_text(encoding="utf-8")
    assert re.findall(r"\$\('official'\)\.href=([^;]+);", script) == ["item.documentation"]
    assert all(row["documentation"].startswith("https://") for row in catalog())


def test_the_tab_key_in_a_real_browser(home):
    module = os.environ.get("AGENT_DEV_TEST_PLAYWRIGHT_MODULE")
    executable = os.environ.get("AGENT_DEV_TEST_BROWSER_EXECUTABLE")
    if not module or not executable or not shutil.which("node"):
        pytest.skip("Opt in to installed Playwright/browser; no installation.")
    from agent_dev.ui.studio_server import make_server

    server = Running(make_server(home / "project", 0))
    try:
        result = subprocess.run(
            ["node", str(Path(__file__).with_name("tab_frame_browser.cjs")), module, executable,
             f"http://127.0.0.1:{server.port}", session.tab_for(server.port)],
            capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=browser_timeout(120), check=False,
        )  # fmt: skip
        assert result.returncode == 0, result.stdout + result.stderr
        assert result.stdout.strip().endswith("ok")
    finally:
        server.close()


class _Echo(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        body = json.dumps({"cookie": self.headers.get("Cookie"), "tab": self.headers.get(session.TAB_HEADER)}).encode()
        self.send_response(200)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):
        pass


class _NoTab(http.client.HTTPConnection):
    session_tab = False


class _Anonymous(http.client.HTTPConnection):
    session_cookie = False


def test_tests_send_the_tab_key_of_the_port_they_call():
    """D12 (가): every non-anonymous local request a test sends carries tab_for(port), also with its
    own cookie; ``session_tab = False`` leaves out only the key, ``session_cookie = False`` both."""
    echo = http.server.HTTPServer(("127.0.0.1", 0), _Echo)
    threading.Thread(target=echo.serve_forever, daemon=True).start()
    port = echo.server_address[1]

    def seen(kind=http.client.HTTPConnection, headers=None):
        connection = kind("127.0.0.1", port, timeout=5)
        try:
            connection.request("GET", "/", headers=headers or {})
            return json.loads(connection.getresponse().read())
        finally:
            connection.close()

    try:
        own = {"cookie": f"{session.COOKIE_PREFIX}test={session.SECRET}", "tab": session.tab_for(port)}
        assert seen() == own
        assert seen(headers={"Cookie": "mine=1"}) == {"cookie": "mine=1", "tab": session.tab_for(port)}
        assert seen(headers={session.TAB_HEADER: "given"})["tab"] == "given"
        assert seen(_NoTab) == {"cookie": own["cookie"], "tab": None}
        assert seen(_Anonymous) == {"cookie": None, "tab": None}
    finally:
        echo.shutdown()
        echo.server_close()
