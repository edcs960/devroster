"""The request side of the browser session: what every screen server checks before its handler.

``session`` makes and keeps the keys, addresses and terminal lines; this module answers requests
with them (T-182 D50: kept apart so ``session`` stays under the module size limit and the two
import one way only).

- ``guarded`` wraps a handler class so that every request passes ``admit`` first.
  ``LocalHTTPServer`` applies it, which covers every server of the product.
- ``GET /launch?n=<random>&next=<page>#k=<one-time key>`` is one fixed page that never uses a key
  (T-182 D36 ①). It loads only the start script (``shared_assets.LAUNCH_SCRIPT``), which checks the
  tab is a fresh top-level one, clears old service workers of this origin, and sends the key from
  the address fragment to ``POST /launch/redeem``. The answer sets the session cookie and gives the
  tab key, which the script keeps in that tab's ``sessionStorage`` before it moves on (D34·D37·D39).
- T-182 D22: the check goes by method and the exact path against the one table of screen
  addresses (``shared_assets``). Open to anyone: a listed static file (``ASSET_PATHS``, no data),
  the two launch routes and the GETs the server declares (``public_routes``). The session cookie
  alone: a page address (``PAGE_PATHS``), so a link or a reload still shows the page. Everything
  else (every API call, every other GET, every other method) needs the cookie and this tab's key
  (``session.has_tab``), which only a tab the start page opened holds.
"""

from __future__ import annotations

import functools
import html
import json
from urllib.parse import urlsplit

from agent_dev.ui import session
from agent_dev.ui.responses import CSP
from agent_dev.ui.shared_assets import ASSET_PATHS, LAUNCH_SCRIPT, PAGE_PATHS, with_integrity

REDEEM = "/launch/redeem"
REDEEM_BYTES = 4096  # A key (43 characters), a page address up to 2000 characters and the checks fit.
FRAMED = frozenset({"iframe", "frame", "embed", "object", "fencedframe"})
HEADERS = (
    ("Cache-Control", "no-store"),
    ("X-Content-Type-Options", "nosniff"),
    ("Referrer-Policy", "no-referrer"),
    ("Content-Security-Policy", CSP),
)
# T-182 D20 ②: a window this server answers keeps no handle to or from a window of another origin.
COOP = "same-origin"
# T-182 D51: the start page is cut from every other window, of this origin too. A page of this origin
# that opened an empty tab and kept its handle (the user then pastes the start address there) loses
# the handle when the start page loads, before the key is read (browsers without this value: 6절 한계).
START_COOP = "noopener-allow-popups"

NOT_OPENED = (
    "DevRoster를 열지 못했습니다. 브라우저에서 이 주소의 사이트 데이터를 지운 뒤 앱에서 다시 여세요. "
    "터미널에 출력된 주소는 Cmd(macOS)·Ctrl(Windows·Linux)을 누른 채 클릭해 여세요."
)
NO_METADATA = (
    "이 브라우저는 DevRoster를 여는 데 필요한 보안 정보를 보내지 않습니다. "
    "최신 Chrome·Edge·Firefox·Safari로 열어 주세요."
)
USED = "이 주소는 이미 쓰였거나 만료되었습니다. 앱에서 다시 열어 주세요."
BUSY = (
    "지금은 열 주소를 확인하지 못해 열지 못했습니다(다른 DevRoster가 주소를 만드는 중일 수 있습니다). "
    "이 주소는 아직 쓰이지 않았으니 잠시 뒤 같은 주소(터미널에 출력된 주소나 열기 파일)를 다시 여세요. "
    "계속 열리지 않으면 앱에서 다시 여세요."
)
_WHY = (
    "이 화면은 DevRoster 앱이 직접 연 브라우저에서만 사용할 수 있습니다. "
    "앱을 다시 시작했거나, 주소를 직접 입력했거나, 다른 브라우저에서 열면 이 안내가 나옵니다."
)
_REOPEN = (
    "DevRoster 앱을 한 번 더 실행하거나 터미널에서 <code>devroster app</code>을 다시 실행하면 "
    "이미 실행 중인 화면이 이 브라우저의 새 탭에 열립니다."
)
_BY_HAND = (
    "앱을 띄운 터미널에 Enter 안내가 있으면 그 터미널에서 Enter를 누르면 시작 화면을 열 주소를 새로 출력합니다"
    "(다른 프로젝트 화면이면 시작 화면에서 그 프로젝트를 다시 여세요). "
    "그런 터미널이 없으면 터미널에서 <code>devroster app --no-browser</code>를 실행하면 가장 최근에 띄운 앱(없으면 새로 띄운 앱)의 열 주소를 출력합니다. "
    "<code>studio</code>·<code>setup --web</code>·<code>dashboard</code>로 띄운 화면이면 그 서버를 띄운 터미널에서 Enter를 누르면 새 주소를 출력합니다(백그라운드로 띄웠거나 입력을 파일·파이프로 돌렸으면 서버를 다시 시작하세요). "
    "출력된 열기 파일 경로나 주소는 Cmd(macOS)·Ctrl(Windows·Linux)을 누른 채 클릭해 열며, 한 번만, 10분 안에 쓸 수 있습니다."
)


def send(handler, status: int, body: bytes, kind: str, extra=(), coop: str = COOP) -> None:
    handler.send_response(status)
    handler.send_header("Content-Type", kind + "; charset=utf-8")
    handler.send_header("Content-Length", str(len(body)))
    for name, value in (*HEADERS, ("Cross-Origin-Opener-Policy", coop), *extra):
        handler.send_header(name, value)
    handler.end_headers()
    handler.wfile.write(body)


def page(title: str, lines: list[str], script: str = "") -> bytes:
    body = "".join(f"<p>{line}</p>" for line in lines)
    head = f'<script src="{script}" defer></script>' if script else ""
    return with_integrity(
        (
            '<!doctype html><html lang="ko"><head><meta charset="utf-8">'
            '<meta name="viewport" content="width=device-width, initial-scale=1">'
            f"<title>DevRoster</title>{head}"
            '<link rel="stylesheet" href="/ui-tokens.css"><link rel="stylesheet" href="/ui-base.css">'
            f'</head><body><main><h1>{html.escape(title)}</h1><div id="launch-message">{body}</div>'
            "</main></body></html>\n"
        ).encode()
    )


def _json(handler, status: int, payload: dict, extra=()) -> None:
    send(handler, status, json.dumps(payload, ensure_ascii=False).encode("utf-8"), "application/json", extra)


def _no_session(handler) -> None:
    send(handler, 403, page("DevRoster 앱에서 다시 열어주세요", [_WHY, _REOPEN, _BY_HAND]), "text/html")


def _own_host(handler) -> str | None:
    port = handler.server.server_address[1]
    host = handler.headers.get("Host", "")
    return host if host in {f"127.0.0.1:{port}", f"localhost:{port}"} else None


def _launch(handler) -> None:
    """The fixed start page (D36 ①). Never a key, a cookie or a forward: the start script does it."""
    if _own_host(handler) is None:
        return _no_session(handler)
    if handler.headers.get("Sec-Fetch-Dest", "").lower() in FRAMED:  # D20 ①: never inside a frame.
        return _no_session(handler)
    body = page("DevRoster를 여는 중입니다", [html.escape(NOT_OPENED)], LAUNCH_SCRIPT)
    send(handler, 200, body, "text/html", coop=START_COOP)


def _redeem(handler) -> None:
    """Use the key the start script sends, once (D36 ②③⑨). Refused when the request does not come
    from a page of this origin; the key then stays usable."""
    host = _own_host(handler)
    if host is None:
        return _json(handler, 403, {"error": USED, "code": "launch_refused"})
    headers = handler.headers
    if (
        headers.get("Origin") != f"http://{host}"
        or headers.get("Sec-Fetch-Site") != "same-origin"
        or headers.get("Sec-Fetch-Dest") != "empty"
    ):
        return _json(handler, 403, {"error": NO_METADATA, "code": "launch_metadata"})
    try:
        length = int(headers.get("Content-Length") or "0")
    except ValueError:
        length = -1
    if not 0 < length <= REDEEM_BYTES:
        return _json(handler, 400, {"error": USED, "code": "launch_refused"})
    try:
        asked = json.loads(handler.rfile.read(length).decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        asked = None
    if not isinstance(asked, dict):
        asked = {}
    key = asked.get("key")
    port = handler.server.server_address[1]
    used = session.redeem(key, port) if isinstance(key, str) else False
    if used is None:  # the printed-key lock was not had in time (T-182 ④d): the key is kept
        return _json(handler, 503, {"error": BUSY, "code": "launch_busy"})
    if not used:
        return _json(handler, 403, {"error": USED, "code": "launch_refused"})
    cookie = f"{session.cookie_name(port)}={session.SECRET}; Path=/; Max-Age={session.COOKIE_SECONDS}; HttpOnly; SameSite=Strict"
    _json(
        handler,
        200,
        {"tab": session.tab_for(port), "next": session.safe_next(asked.get("next", "/"))},
        (("Set-Cookie", cookie), ("Clear-Site-Data", '"cache"')),
    )


def admit(handler) -> bool:
    """Whether the wrapped handler may serve this request. Answers it here when not."""
    try:
        path = urlsplit(handler.path).path
    except ValueError:  # Not an address any route would serve.
        path = "/api/"
    get = handler.command == "GET"
    if get and path == "/launch":
        _launch(handler)
        return False
    if handler.command == "POST" and path == REDEEM:
        _redeem(handler)
        return False
    # Exact paths only: "/page;x.css" (path parameters, which ``urlparse`` drops) is not a listed file.
    if get and (path in ASSET_PATHS or path in getattr(handler.server, "public_routes", ())):
        return True
    if get and path.startswith("/launch-") and path.endswith(".js"):
        # D22: a start script of another content (an old tab, a guess) is simply not here, for anyone.
        _json(handler, 404, {"error": "요청한 파일을 찾을 수 없습니다."})
        return False
    if session.has_session(handler) and (get and path in PAGE_PATHS or session.has_tab(handler)):
        return True
    if get and not path.startswith("/api/"):
        _no_session(handler)
        return False
    _json(handler, 403, {"error": "DevRoster 앱에서 화면을 다시 열어주세요.", "code": "session_required"})
    return False


def _checked(method):
    @functools.wraps(method)
    def run(self, *args, **kwargs):
        if admit(self):
            return method(self, *args, **kwargs)
        return None

    return run


def guarded(handler_class):
    """The same handler class, with every request method behind ``admit``."""
    methods = {
        name: _checked(getattr(handler_class, name))
        for name in dir(handler_class)
        if name.startswith("do_") and callable(getattr(handler_class, name))
    }
    return type(handler_class.__name__, (handler_class,), methods)
