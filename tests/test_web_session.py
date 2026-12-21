"""The local screens answer only a browser this app opened (audit S-03, S-05).

``conftest.py`` gives every ordinary test request the session cookie. The requests here
go through ``ANONYMOUS``, which sends only what the test says: another program on the
computer, or a browser with exactly the cookie given.
"""

import http.client
import json
import os
import re
import threading
import urllib.error
import urllib.parse
import urllib.request
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

import pytest
from conftest import browser_timeout
from launch_client import ADDRESS, key_of, redeem

from agent_dev.ui import screen_gate, session
from agent_dev.ui.local_server import LocalHTTPServer


class _Stranger(http.client.HTTPConnection):
    session_cookie = False  # conftest.py adds the cookie to every other local request.


class _StrangerHandler(urllib.request.HTTPHandler):
    def http_open(self, req):
        return self.do_open(_Stranger, req)


ANONYMOUS = urllib.request.build_opener(_StrangerHandler)


class Served:
    def __init__(self, instance):
        self.instance = instance
        self.port = instance.server_address[1]
        self.base = f"http://127.0.0.1:{self.port}"
        self.thread = threading.Thread(target=instance.serve_forever, daemon=True)
        self.thread.start()

    def get(self, path, *, cookie=None, method="GET", headers=None, tab=False, body=None):
        headers = dict(headers or {})
        if cookie:
            headers["Cookie"] = cookie
        if tab:  # T-182 D22: the key the start page gave this port's tab.
            headers[session.TAB_HEADER] = session.tab_for(self.port) if tab is True else tab
        if body is not None:
            headers["Content-Type"] = "application/json"
        data = json.dumps(body).encode("utf-8") if body is not None else b"" if method == "POST" else None
        request = urllib.request.Request(self.base + path, method=method, headers=headers, data=data)
        try:
            with ANONYMOUS.open(request, timeout=5) as response:
                return response.status, response.headers, response.read().decode("utf-8")
        except urllib.error.HTTPError as error:
            return error.code, error.headers, error.read().decode("utf-8")

    def close(self):
        self.instance.shutdown()
        studio = getattr(self.instance, "studio", None)
        if studio is not None:
            studio.close()
        self.instance.server_close()
        self.thread.join(timeout=5)


@pytest.fixture
def home(tmp_path, monkeypatch):
    monkeypatch.setenv("DEVROSTER_HOME", str(tmp_path / "home"))
    return tmp_path


@pytest.fixture
def served(home):
    from agent_dev.ui.studio_server import make_server

    server = Served(make_server(home / "project", 0))
    yield server
    server.close()


def good_cookie(port="any"):
    return f"{session.COOKIE_PREFIX}{port}={session.SECRET}"


def refused(result):
    status, _headers, body = result
    return status == 403 and json.loads(body).get("code") == "session_required"


DATA = [
    "/api/studio/bootstrap",
    "/api/agent/bootstrap",
    "/api/setup/bootstrap",
    "/api/setup/bootstrap?root=/",
    "/api/setup/folders?path=/",
    "/api/settings/effective?root=/",
]


@pytest.mark.parametrize("path", DATA)
def test_another_program_gets_no_tokens_or_folder_lists(served, path):
    status, headers, body = served.get(path)
    assert refused((status, headers, body))
    assert "token" not in body.lower()
    assert headers["Cache-Control"] == "no-store"
    assert refused(served.get(path, cookie=good_cookie()))  # D22: the cookie alone is not enough
    assert refused(served.get(path, tab=True))  # nor the key alone
    assert not refused(served.get(path, cookie=good_cookie(), tab=True))


def test_the_browser_the_app_opened_reads_its_data(served):
    status, _headers, body = served.get("/api/studio/bootstrap", cookie=good_cookie(), tab=True)
    assert status == 200 and isinstance(json.loads(body), dict)


def test_a_tab_key_of_another_port_or_a_wrong_one_is_refused(served):
    for key in (session.tab_for(served.port + 1), session.tab_for(served.port) + "x", "", "x" * 43, session.SECRET):
        assert refused(served.get("/api/studio/bootstrap", cookie=good_cookie(), tab=key or "-")), key


def test_the_cookie_alone_opens_a_page_but_no_data(served):
    """D22: a link or a reload still shows the page (no data in it); every other request needs the
    tab's key too, an address outside the table included."""
    for path in ("/studio", "/setup", "/agent", "/", "/favicon.ico"):
        assert served.get(path, cookie=good_cookie())[0] in {200, 204, 302}, path
    for path in ("/unknown", "/studio;x.css", "/x.js", "/api/tasks", "/api/integrations/connections"):
        status, _headers, _body = served.get(path, cookie=good_cookie())
        assert status == 403, path
    assert served.get("/unknown", cookie=good_cookie(), tab=True)[0] == 404


def test_quit_needs_the_session(served):
    stopped = threading.Event()
    served.instance.studio.quit = stopped.set
    assert refused(served.get("/api/app/quit", method="POST", headers={"X-DevRoster-Action": "quit"}))
    assert refused(served.get("/api/app/quit", method="POST", cookie=good_cookie(), headers={"X-DevRoster-Action": "quit"}))
    assert not stopped.is_set()


def test_writes_need_the_session_whatever_the_method(served):
    for method in ("POST", "PUT", "PATCH", "DELETE"):
        status, _headers, body = served.get("/api/setup/project", method=method)
        # The server has no PUT/PATCH/DELETE at all; what matters is that none reaches a route.
        assert status in {403, 501} and "token" not in body.lower()
    assert refused(served.get("/api/setup/project", method="POST"))


def test_a_wrong_cookie_is_no_session(served):
    path = "/api/studio/bootstrap"
    assert refused(served.get(path, cookie=f"{session.COOKIE_PREFIX}{served.port}=wrong"))
    assert refused(served.get(path, cookie=f"{session.COOKIE_PREFIX}{served.port}={session.SECRET}x"))
    assert refused(served.get(path, cookie=f"other={session.SECRET}"))
    assert refused(served.get(path, cookie="broken; ;=;"))
    assert refused(served.get(path, cookie=f"{session.COOKIE_PREFIX}{served.port}=\udcff".encode("utf-8", "replace").decode()))


def test_what_stays_open_without_a_session(served):
    # D17: what a second ``devroster app`` needs to find this one, nothing more.
    status, _headers, body = served.get("/api/app/status")
    assert status == 200 and json.loads(body) == {"can_quit": False}
    assert set(json.loads(served.get("/api/app/status", cookie=good_cookie())[2])) == {"can_quit"}
    full = json.loads(served.get("/api/app/status", cookie=good_cookie(), tab=True)[2])
    assert {"can_quit", "workspace_trusted", "secrets_incomplete", "restart_required"} <= set(full)
    status, headers, body = served.get("/ui-tokens.css")
    assert status == 200 and headers["Content-Type"].startswith("text/css")
    # The OAuth callback is protected by its own state value, not by the cookie.
    status, _headers, body = served.get("/api/integrations/callback?state=unknown&code=x")
    assert "session_required" not in body


def test_a_page_without_a_session_explains_what_to_do(served):
    for path in ("/", "/studio", "/setup", "/agent", "/settings", "/ai", "/unknown"):
        status, headers, body = served.get(path)
        assert status == 403, path
        assert headers["Content-Type"].startswith("text/html")
        assert "DevRoster 앱에서 다시 열어주세요" in body and "devroster app" in body
        assert "<script" not in body and "style=" not in body  # The pages' CSP allows neither.
        assert "default-src 'self'" in headers["Content-Security-Policy"]


def test_a_launch_key_starts_a_session_once(served):
    address = session.launch_url(served.base, "/studio?tab=plan")
    key = key_of(address)
    # D36 ①: the start page never uses the key. It is the same fixed page every time: no cookie, no
    # forward, only the start script with its integrity.
    status, headers, body = served.get(address[len(served.base) :].partition("#")[0])
    assert status == 200 and headers.get("Set-Cookie") is None
    assert re.search(r'<script src="/launch-[0-9a-f]{16}\.js" integrity="sha256-[A-Za-z0-9+/=]+" defer></script>', body)
    assert "refresh" not in body and key not in body and session.SECRET not in body
    assert headers["Cross-Origin-Opener-Policy"] == "noopener-allow-popups"  # D51: cut from this origin too
    assert headers["Referrer-Policy"] == "no-referrer" and headers["Cache-Control"] == "no-store"
    assert "frame-ancestors 'none'" in headers["Content-Security-Policy"]
    assert session.pending(key)
    # D36 ②③: the start script's POST uses it, once.
    status, headers, answer = redeem(address)
    assert status == 200
    name, _, rest = headers["Set-Cookie"].partition("=")
    value, *attributes = [part.strip() for part in rest.split(";")]
    assert name == session.cookie_name(served.port) and value == session.SECRET
    assert {"Path=/", "HttpOnly", "SameSite=Strict"} <= set(attributes)
    assert "Secure" not in attributes  # Plain http on 127.0.0.1.
    assert headers["Clear-Site-Data"] == '"cache"' and headers["Cross-Origin-Opener-Policy"] == "same-origin"
    assert answer == {"tab": session.tab_for(served.port), "next": "/studio?tab=plan"}
    assert served.get("/api/studio/bootstrap", cookie=f"{name}={value}", tab=answer["tab"])[0] == 200
    assert refused(served.get("/api/studio/bootstrap", cookie=f"{name}={value}"))
    # The same address again (browser history, a copied link) gives nothing.
    status, headers, answer = redeem(address)
    assert status == 403 and headers.get("Set-Cookie") is None and answer["code"] == "launch_refused"
    assert "tab" not in answer


def test_the_start_page_is_the_same_with_or_without_a_session(served):
    plain = served.get("/launch?n=0&next=%2Fagent")
    with_session = served.get("/launch?n=0&next=%2Fagent", cookie=good_cookie(served.port))
    assert plain[0] == with_session[0] == 200 and plain[2] == with_session[2]
    assert with_session[1].get("Set-Cookie") is None and "/agent" not in with_session[2]


@pytest.mark.parametrize("dest", ["iframe", "frame", "embed", "object", "fencedframe", "IFRAME"])
def test_the_start_page_is_never_shown_in_a_frame(served, dest):
    status, _headers, body = served.get("/launch?n=0", headers={"Sec-Fetch-Dest": dest})
    assert status == 403 and "/launch-" not in body
    assert served.get("/launch?n=0", headers={"Sec-Fetch-Dest": "document"})[0] == 200


@pytest.mark.parametrize(
    "target",
    ["//evil.test/", "https://evil.test/", "/\\evil.test", "javascript:alert(1)", "/a b", '/"><meta', "", "studio"],
)
def test_launch_never_forwards_outside_this_server(served, target):
    assert session.safe_next(target) == "/"
    address = f"{served.base}/launch?" + urllib.parse.urlencode({"n": "0", "next": target}) + "#k=" + session.mint(served.port)
    status, _headers, answer = redeem(address)
    assert status == 200 and answer["next"] == "/"


def test_launch_through_another_host_name_is_refused(served):
    address = session.launch_url(served.base, "/studio")
    status, headers, _answer = redeem(address, headers={"Host": f"evil.test:{served.port}", "Origin": f"http://evil.test:{served.port}"})
    assert status == 403 and headers.get("Set-Cookie") is None
    assert served.get("/launch?n=0", headers={"Host": f"evil.test:{served.port}"})[0] == 403
    assert redeem(address)[0] == 200  # Not used up by the refused request.


@pytest.mark.parametrize(
    "headers",
    [
        {"Origin": None},
        {"Origin": "null"},
        {"Origin": "http://localhost:1"},
        {"Sec-Fetch-Site": None},
        {"Sec-Fetch-Site": "same-site"},
        {"Sec-Fetch-Site": "cross-site"},
        {"Sec-Fetch-Site": "none"},
        {"Sec-Fetch-Dest": None},
        {"Sec-Fetch-Dest": "document"},
        {"Sec-Fetch-Dest": "iframe"},
    ],
)
def test_a_redeem_without_what_a_page_of_this_origin_sends_keeps_the_key(served, headers):
    """D36 ③⑨: only a fetch of a page of this origin uses the key; anything else is told why in
    Korean and leaves the key for the real start page."""
    address = session.launch_url(served.base, "/setup")
    status, answer_headers, answer = redeem(address, headers=headers)
    assert status == 403 and answer_headers.get("Set-Cookie") is None
    assert answer["code"] == "launch_metadata" and "최신 Chrome" in answer["error"]
    assert session.pending(key_of(address))
    assert redeem(address)[0] == 200


def test_launch_rejects_keys_nobody_issued(served):
    address = session.launch_url(served.base, "/setup")
    for key in ("", "x", "a" * 500, session.SECRET, session.tab_for(served.port)):
        status, headers, answer = redeem(address, key=key)
        assert status == 403 and headers.get("Set-Cookie") is None and "tab" not in answer
    for body in (b"", b"{", b"[]", b'{"key": 1}', b"\xff", b'{"key": "' + b"a" * 2000 + b'"}'):
        status, headers, _answer = redeem(address, body=body)
        assert status in {400, 403} and headers.get("Set-Cookie") is None
    assert redeem(address)[0] == 200
    # The page itself needs no key and shows its own text; it never uses one either way.
    status, _headers, body = served.get("/launch")
    assert status == 200 and "DevRoster를 열지 못했습니다" in body
    assert served.get("/launch?" + "&".join(f"k{i}=1" for i in range(20)))[0] == 200


def test_a_launch_address_from_the_terminal_works_in_a_browser(served):
    address = session.launch_url(served.base, "/setup")
    assert address.startswith(served.base) and ADDRESS.search(address[len(served.base) :])
    assert "next=%2Fsetup#" in address and address.count("#") == 1
    assert session.launch_url(served.base, "/setup").split("#")[0] != address.split("#")[0]  # D37 ②: a fresh n
    status, headers, answer = redeem(address)
    assert status == 200 and headers["Set-Cookie"].startswith(session.cookie_name(served.port) + "=")
    assert answer["next"] == "/setup"


def test_every_screen_answer_cuts_window_handles_to_other_origins(served):
    """D20 ②: a page of another origin (another port) that opens a screen keeps no handle to it."""
    for path, cookie in (("/setup", good_cookie()), ("/api/studio/bootstrap", good_cookie()), ("/setup", None), ("/ui-base.css", None)):
        _status, headers, _body = served.get(path, cookie=cookie, tab=bool(cookie))
        assert headers["Cross-Origin-Opener-Policy"] == "same-origin", path


def test_a_server_for_another_project_needs_its_own_tab_key(served, home):
    """Cookies are not separated by port: the cookie one server set reaches the others. The tab key
    is (D16·D22): a tab of the first server cannot use the second one's data."""
    from agent_dev.ui.studio_server import make_server

    other = Served(make_server(home / "second", 0))
    try:
        assert refused(other.get("/api/studio/bootstrap", cookie=good_cookie(served.port)))
        assert refused(other.get("/api/studio/bootstrap", cookie=good_cookie(served.port), tab=session.tab_for(served.port)))
        assert refused(other.get("/api/studio/bootstrap"))
        # 5.4: what that port itself hands out at its start page opens its data.
        status, headers, answer = redeem(session.launch_url(other.base, "/studio"))
        cookie = headers["Set-Cookie"].split(";")[0]
        assert status == 200 and cookie.startswith(session.cookie_name(other.port) + "=")
        assert other.get("/api/studio/bootstrap", cookie=cookie, tab=answer["tab"])[0] == 200
        assert refused(served.get("/api/studio/bootstrap", cookie=cookie, tab=answer["tab"]))
    finally:
        other.close()


class _Web:
    page = "page"

    @staticmethod
    def handle(handler):
        handler.send_response(200)
        handler.send_header("Content-Length", "2")
        handler.end_headers()
        handler.wfile.write(b"ok")


def _servers(root):
    from agent_dev.ui import dashboard, local_web, setup_server, studio_server

    yield "studio", studio_server.make_server(root / "a", 0)
    yield "setup", setup_server.make_server(root / "b", 0)
    yield "dashboard", dashboard.make_server(root / "c", 0)
    yield "local_web", local_web.make_server(_Web(), 0)


def test_every_server_of_the_product_is_guarded(home):
    for name, instance in _servers(home):
        server = Served(instance)
        try:
            assert isinstance(instance, LocalHTTPServer), name
            assert refused(server.get("/api/tasks")), name
            assert refused(server.get("/api/anything", method="POST")), name
            assert server.get("/page")[0] == 403, name
            assert refused(server.get("/api/tasks", cookie=good_cookie())), name
            # D17: only the app, Studio and setup servers say anything without the session.
            opened = name in {"studio", "setup"}
            assert (server.get("/api/app/status")[0] == 200) is opened, name
            assert (not refused(server.get("/api/integrations/callback?state=x&code=y"))) is opened, name
        finally:
            server.close()


def test_no_server_is_built_around_the_guard():
    """Every HTTP server in the product is a LocalHTTPServer, which applies the guard."""
    package = Path(session.__file__).resolve().parents[1]
    builders = []
    for path in package.rglob("*.py"):
        text = path.read_text(encoding="utf-8")
        if re.search(r"\b(?:Threading)?HTTPServer\(|\bTCPServer\(|socketserver\.\w+Server\(", text):
            builders.append(path.relative_to(package).as_posix())
    assert builders == []
    assert issubclass(LocalHTTPServer, HTTPServer)


def test_the_guard_keeps_the_handler_and_covers_every_method():
    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            pass

        def do_POST(self):
            pass

        do_PUT = do_POST

    guarded = screen_gate.guarded(Handler)
    assert issubclass(guarded, Handler) and guarded.__name__ == "Handler"
    for name in ("do_GET", "do_POST", "do_PUT"):
        assert getattr(guarded, name) is not getattr(Handler, name)


def test_a_static_looking_page_address_is_still_a_page(served):
    # ``urlparse`` (used by the routes) cuts ";..." off the path, so this is /studio.
    assert served.get("/studio;x.css")[0] == 403
    assert served.get("/studio;x.css", cookie=good_cookie())[0] == 403  # not a page address of the table
    assert served.get("/studio;x.css", cookie=good_cookie(), tab=True)[0] == 200
    assert served.get("//[")[0] == 403  # Not an address at all.


def test_a_real_browser_follows_the_private_file_into_a_session(home, monkeypatch):
    import shutil
    import subprocess

    from agent_dev.ui.studio_server import make_server

    module = os.environ.get("AGENT_DEV_TEST_PLAYWRIGHT_MODULE")
    executable = os.environ.get("AGENT_DEV_TEST_BROWSER_EXECUTABLE")
    if not shutil.which("node") or not module or not executable:
        pytest.skip("Opt in with an installed Playwright module and browser executable; no auto install.")
    if not Path(module).exists() or not Path(executable).is_file():
        pytest.skip("Configured optional browser or Playwright module is unavailable.")
    monkeypatch.setattr(session, "_wsl", lambda: False)
    opened = []
    first, second = Served(make_server(home / "one", 0)), Served(make_server(home / "two", 0))
    try:
        session.open_in_browser(first.base, "/setup", opener=lambda target: opened.append(target) or True)
        start = home / "start.html"  # a local page that opens the file in a new tab, as the OS would
        start.write_text("<!doctype html><title>start</title>", encoding="utf-8")
        # This browser must earn its cookie: no test cookie from the preload file.
        environment = {
            key: value for key, value in os.environ.items()
            if key in {"PATH", "HOME", "TMPDIR", "LANG", "NODE_OPTIONS"} or key.startswith("DEVROSTER_TEST_BROWSER_SLOT")
        }  # the preload file stays (browser slots); without DEVROSTER_TEST_SESSION it gives no cookie or key
        result = subprocess.run(
            ["node", str(Path(__file__).with_name("web_session_browser.js")), first.base, opened[0], second.base, module, executable, start.as_uri(), session.launch_url(second.base, "/setup")],
            check=False,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=browser_timeout(90),  # the preload's slot wait is in it
            env=environment,
        )
        assert result.returncode == 0, result.stderr
    finally:
        first.close()
        second.close()


def test_the_open_status_reads_nothing_but_what_finding_the_app_needs(served, monkeypatch):
    """D17: the status anyone may ask for never opens the trust ledger (reading it records a
    fingerprint when the ledger is empty); a screen of this tab gets the full status."""
    from agent_dev.adapters import workspace_trust

    read = []
    monkeypatch.setattr(workspace_trust, "status", lambda root: read.append(root) or {"trusted": True})
    served.instance.studio.instance_secret = "s" * 32
    for cookie in (None, good_cookie()):
        status, _headers, body = served.get("/api/app/status?challenge=abc", cookie=cookie)
        assert status == 200 and json.loads(body) == {"proof": session.proof("s" * 32, "abc"), "can_quit": False}
    assert read == []
    assert served.get("/api/app/status", cookie=good_cookie(), tab=True)[0] == 200
    assert len(read) == 1


def test_studio_takes_writes_only_on_its_own_routes(served):
    """D22: a POST outside /api/studio/ never reaches a Studio action, whatever its last segment."""
    token = json.loads(served.get("/api/studio/bootstrap", cookie=good_cookie(), tab=True)[2])["token"]
    for path in ("/x/create", "/studio/create", "/api/other/create"):
        status, _headers, body = served.get(
            path, method="POST", cookie=good_cookie(), tab=True,
            headers={"X-Studio-Token": token, "Content-Type": "application/json"},
        )
        assert status == 404, (path, body)


def test_a_standalone_screen_server_takes_only_its_own_api(home):
    """D22: the standalone server hands every path to the screen, which answers only its own API."""
    from agent_dev.ui import local_web

    class Probe(local_web.LocalWeb):
        prefix = page = "probe"

        def get(self, action, query):
            return {"got": action}

        def post(self, action, payload):
            return {"posted": action}

    web = Probe(home)
    server = Served(local_web.make_server(web, 0))
    try:
        assert json.loads(server.get("/api/probe/x", cookie=good_cookie(), tab=True)[2]) == {"got": "x"}
        for path in ("/api/other/x", "/other/x", "/api/probex/x"):
            assert server.get(path, cookie=good_cookie(), tab=True)[0] == 404, path
            status, _headers, _body = server.get(
                path, method="POST", cookie=good_cookie(), tab=True,
                headers={"X-Local-Token": web.token, "Content-Type": "application/json"},
            )
            assert status == 404, path
        assert refused(server.get("/api/probe/x", cookie=good_cookie()))
        assert server.get("/api/app/status")[0] == 403  # D17: no open status here
    finally:
        server.close()


def _token(served, path):
    status, _headers, body = served.get(path, cookie=good_cookie(), tab=True)
    assert status == 200, path
    return json.loads(body)["token"]


def test_a_screen_write_with_its_token_still_needs_the_tab_key(served, home):
    """5.4: a request a screen sends (its token, a body that succeeds) is refused on the cookie alone,
    before any handler reads it; the very same request with this tab's key does its work."""
    setup = json.loads(served.get("/api/setup/bootstrap", cookie=good_cookie(), tab=True)[2])
    writes = (
        ("/api/setup/save", {"X-Setup-Token": setup["token"]}, {"root": str(home / "project"), "settings": setup["settings"]}),
        ("/api/agent/preview", {"X-Local-Token": _token(served, "/api/agent/bootstrap")}, {"operation": "preset.list", "fields": {}, "options": {}}),
        ("/api/studio/create", {"X-Studio-Token": _token(served, "/api/studio/bootstrap")}, {"title": "제목", "brief": "기획"}),
    )
    for path, headers, body in writes:
        assert refused(served.get(path, method="POST", cookie=good_cookie(), headers=headers, body=body)), path
        assert served.get(path, method="POST", cookie=good_cookie(), tab=True, headers=headers, body=body)[0] == 200, path
    # What the keyed requests changed, and only they: one Studio project, a saved setup (saving the
    # same version again is a conflict).
    projects = json.loads(served.get("/api/studio/bootstrap", cookie=good_cookie(), tab=True)[2])["projects"]
    assert [project["title"] for project in projects] == ["제목"]
    assert served.get("/api/setup/save", method="POST", cookie=good_cookie(), tab=True, headers=writes[0][1], body=writes[0][2])[0] == 409


ELEMENTS = (  # what images and downloads fetch since D19 (references.js, studio.js, review.js, deliverables.js)
    "/api/design-references/asset?name=a.png",
    "/api/studio/design-asset?id=x&name=a.png",
    "/api/review/design-image?task=x&approval=y&name=a.png",
    "/api/review/preview-screenshot?task=x&capture=y",
    "/api/deliverables/package.zip?import_id=x&items=a&html=0",
)
BOOTSTRAPS = ("/api/studio/bootstrap", "/api/agent/bootstrap", "/api/setup/bootstrap", "/api/integrations/bootstrap")


@pytest.mark.parametrize("path", ELEMENTS + BOOTSTRAPS)
def test_images_downloads_and_screen_data_need_the_tab_key(served, path):
    assert refused(served.get(path, cookie=good_cookie())), path
    assert not refused(served.get(path, cookie=good_cookie(), tab=True)), path


def test_a_root_address_with_a_query_is_the_start_redirect_not_studio_work(served, monkeypatch):
    """Codex P2: "/?x" is the page address "/" for the gate, so the handler must read it the same way;
    nothing a page address reaches may change the work queue."""
    recovered = []
    monkeypatch.setattr(served.instance.studio.studio, "recover_jobs", lambda: recovered.append(1))
    for path in ("/?x=1", "/?", "/favicon.ico?x"):
        status, _headers, _body = served.get(path, cookie=good_cookie())
        assert status in {200, 204, 302}, path
    assert served.get("/studio/x", cookie=good_cookie(), tab=True)[0] == 404
    assert recovered == []
    assert served.get("/api/studio/bootstrap", cookie=good_cookie(), tab=True)[0] == 200 and recovered


RETURN = {"Sec-Fetch-Site": "cross-site", "Sec-Fetch-Mode": "navigate", "Sec-Fetch-Dest": "document"}  # the provider's redirect


@pytest.mark.parametrize("server_name", ["studio", "setup"])
def test_the_oauth_return_works_without_a_session_once(home, monkeypatch, server_name):
    """D18: the screen starts sign-in with its session; the provider's redirect comes back as a
    cross-site top-level navigation without the cookie or a tab key, and its one-time state is what
    guards it. A forged or a used state is refused."""
    from urllib.parse import parse_qs, urlencode, urlsplit

    from agent_dev.ui import setup_server, studio_server

    def remote(url, **_kwargs):
        if "oauth-protected-resource" in url:
            return 200, {}, {"resource": "https://resource.example/mcp", "authorization_servers": ["https://auth.example"]}
        if "oauth-authorization-server" in url:
            return 200, {}, {"issuer": "https://auth.example", "code_challenge_methods_supported": ["S256"], "authorization_endpoint": "https://auth.example/authorize", "token_endpoint": "https://auth.example/token"}
        return 200, {}, {"token_type": "Bearer", "access_token": "fixture-token", "expires_in": 3600}

    monkeypatch.setattr("agent_dev.adapters.integrations.remote_address", lambda *a, **k: None)
    monkeypatch.setattr("agent_dev.adapters.integration_oauth.request_remote", remote)
    build = {"studio": studio_server.make_server, "setup": setup_server.make_server}[server_name]
    server = Served(build(home / server_name, 0))
    try:
        keyed = {"cookie": good_cookie(), "tab": True}
        headers = {"X-Local-Token": _token(server, "/api/integrations/bootstrap")}
        config = {
            "id": "docs", "provider": "custom", "name": "Docs", "transport": "http",
            "endpoint": "https://resource.example/mcp", "oauth_client_id": "client", "scopes": ["docs"],
            "operations": {"read": {"tool": "read", "capability": "docs.read"}},
        }  # fmt: skip
        status, _headers, body = server.get("/api/integrations/configure", method="POST", headers=headers, body={"config": config}, **keyed)
        assert status == 200, body
        callback = "/api/integrations/callback"
        status, _headers, body = server.get("/api/integrations/auth", method="POST", headers=headers, body={"id": "docs", "redirect_uri": server.base + callback}, **keyed)
        assert status == 200, body
        state = parse_qs(urlsplit(json.loads(body)["authorization_url"]).query)["state"][0]
        forged = server.get(callback + "?state=forged&code=c", headers=RETURN)
        assert forged[0] == 400 and not refused(forged)  # reached the state check
        returned = callback + "?" + urlencode({"state": state, "code": "c"})
        assert server.get(returned, headers=RETURN)[0] == 200
        assert server.get(returned, headers=RETURN)[0] == 400  # used once
    finally:
        server.close()
