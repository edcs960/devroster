"""A portable, loopback-only, read-only workflow dashboard."""

import json
import sqlite3
from http.server import BaseHTTPRequestHandler
from importlib.resources import files
from pathlib import Path
from typing import cast
from urllib.parse import urlsplit

from agent_dev.adapters.workspace import configuration_root
from agent_dev.domain.errors import DomainError, ErrorCode
from agent_dev.ui import launchd_routes
from agent_dev.ui.dashboard_queries import read_view
from agent_dev.ui.local_server import LocalHTTPServer
from agent_dev.ui.responses import CSP
from agent_dev.ui.shared_assets import with_integrity
from agent_dev.ui.terminal_reopen import Reopener

# Its own page and assets; every other screen comes through the setup routes it mounts.
ASSETS = {
    "/": ("dashboard.html", "text/html"),
    "/dashboard": ("dashboard.html", "text/html"),
    "/dashboard.js": ("dashboard.js", "text/javascript"),
    "/dashboard.css": ("dashboard.css", "text/css"),
}


def make_server(root: Path, port=8766):
    if not isinstance(port, int) or not 0 <= port <= 65535:
        raise DomainError(ErrorCode.INVALID_INPUT, "대시보드 포트가 올바르지 않습니다. 0~65535 사이의 숫자를 넣으세요.")
    root = configuration_root(root)
    from agent_dev.ui.studio_server import StudioWeb

    setup = StudioWeb(root)

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, format, *args):
            pass

        def local_request(self):
            port = cast(tuple[str, int], self.server.server_address)[1]
            allowed = {f"127.0.0.1:{port}", f"localhost:{port}"}
            host = self.headers.get("Host", "")
            origin = self.headers.get("Origin")
            return (
                host in allowed
                and (not origin or origin == f"http://{host}")
                and self.headers.get("Sec-Fetch-Site", "same-origin") in {"none", "same-origin"}
            )

        def response(self, status, payload, content_type="application/json; charset=utf-8"):
            body = (
                payload
                if isinstance(payload, bytes)
                else json.dumps(payload, ensure_ascii=False).encode()
            )
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Referrer-Policy", "no-referrer")
            self.send_header("Content-Security-Policy", CSP)
            self.send_header("Cross-Origin-Opener-Policy", "same-origin")  # T-182 D20 ②
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self):
            if not self.local_request():
                return self.response(403, {"error": "같은 컴퓨터의 같은 주소에서 연 화면만 요청할 수 있습니다. 대시보드 주소를 직접 여세요."})
            parsed = urlsplit(self.path)
            from agent_dev.adapters.secrets import (
                environment_unclassified,
                status_checking,
                unreadable_status,
            )
            from agent_dev.ui.session import OPEN_GETS

            if parsed.path == "/api/app/status":
                # D-20 warning only: answered without a session, so it reads the cache and never
                # the keychain (the other fields belong to the app server).
                return self.response(
                    200,
                    {
                        "secrets_incomplete": bool(unreadable_status(root, refresh=False)),
                        "secrets_checking": status_checking(root),
                        "environment_unclassified": environment_unclassified(root),
                    },
                )
            if parsed.path in launchd_routes.PATHS:  # the app's notices: not served here (the page stops asking)
                return self.response(404, json.dumps({"error": "요청한 페이지를 찾을 수 없습니다."}, ensure_ascii=False).encode("utf-8"), "application/json")
            if parsed.path.startswith("/api/") and parsed.path not in OPEN_GETS:
                unreadable_status(root)  # a session-checked request: refresh in the background
            if setup.matches(parsed.path):
                return setup.handle(self)
            if parsed.path == "/favicon.ico":
                return self.response(204, b"", "image/x-icon")
            if parsed.path in ASSETS:
                name, content_type = ASSETS[parsed.path]
                body = files("agent_dev.ui").joinpath("assets", name).read_bytes()
                body = with_integrity(body) if content_type == "text/html" else body
                return self.response(200, body, content_type + "; charset=utf-8")
            try:
                if parsed.path not in {"/api/tasks", "/api/task", "/api/doctor"}:
                    return self.response(404, {"error": "없는 화면입니다. 대시보드 첫 화면에서 다시 고르세요."})
                return self.response(200, read_view(root, parsed))
            except (DomainError, OSError, ValueError, TypeError, KeyError, sqlite3.Error):
                return self.response(
                    400,
                    {
                        "error": "작업 정보를 불러오지 못했습니다. 작업을 다시 선택하거나 환경 진단을 확인하세요."
                    },
                )

        def do_POST(self):
            if self.command == "POST" and setup.matches(urlsplit(self.path).path):
                return setup.handle(self)
            self.response(405, {"error": "대시보드는 읽기 전용입니다. 바꾸려면 승인된 CLI 명령을 쓰세요."})

        do_PUT = do_POST
        do_DELETE = do_POST
        do_PATCH = do_POST

    return LocalHTTPServer(("127.0.0.1", port), Handler)


def serve(root, port=8766):
    server = make_server(root, port)

    # The page only answers a browser that came through a one-time address (printed to a terminal only).
    reopen = Reopener("Agent Dev dashboard", f"http://127.0.0.1:{server.server_address[1]}", "/dashboard")
    try:
        reopen.start()
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        reopen.close()
        server.server_close()
    return {"stopped": True}
