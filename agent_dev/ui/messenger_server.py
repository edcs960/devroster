"""External messenger page: Slack settings, bot token, connection check and the listener."""

import sys
from pathlib import Path
from typing import ClassVar
from urllib.parse import urlsplit

from agent_dev.adapters import messenger
from agent_dev.domain.errors import DomainError, ErrorCode
from agent_dev.ui.local_web import LocalWeb


class MessengerWeb(LocalWeb):
    prefix = page = "messengers"
    get_routes: ClassVar = {"/api/messengers/bootstrap"}
    post_routes: ClassVar = {
        "/api/messengers/save",
        "/api/messengers/token",
        "/api/messengers/app-token",
        "/api/messengers/test",
        "/api/messengers/listener",
    }

    def __init__(self, root):
        super().__init__(root)
        self.listener = None

    def _listener(self):
        if self.listener is None:
            self.listener = messenger.MessengerListener(self.root)
        return self.listener

    def autostart(self):
        """The app starts the listener when the saved settings say so."""
        from agent_dev.adapters.workspace_trust import is_trusted

        settings = messenger.read_settings(self.root)
        if settings["enabled"] and messenger.token_saved():
            if not is_trusted(self.root):  # T-58: never with settings not trusted here
                self._listener()._error("설정 신뢰 전이라 슬랙 리스너를 시작하지 않았습니다.")
                print("설정 신뢰 전이라 슬랙 리스너를 시작하지 않았습니다.", file=sys.stderr, flush=True)
                return
            self._listener().start()

    def close(self):
        if self.listener is not None:
            self.listener.stop()

    def handle(self, handler):
        path = urlsplit(handler.path).path
        allowed = self.get_routes if handler.command == "GET" else self.post_routes
        if path.startswith("/api/") and path not in allowed:
            from agent_dev.ui.responses import send

            send(handler, {"error": "요청 경로를 확인해주세요."}, status=400)
            return
        super().handle(handler)

    def get(self, action, query):
        # The token is this computer's; channel, allowlists, commands and the listener belong to
        # this project. The page names the project those settings are saved in (T-24 U10).
        return dict(messenger.status(self.root, self.listener), project=self._project())

    def _project(self):
        from agent_dev.adapters.project_setup import ProjectSetup

        try:
            name = ProjectSetup(self.root).read()["name"]
        except (OSError, ValueError, KeyError, DomainError):
            name = ""
        return {"name": name or Path(self.root).name, "root": str(self.root)}

    def post(self, action, payload):
        if action == "save":
            before = messenger.read_settings(self.root)
            saved = messenger.save_settings(self.root, payload.get("settings"))
            if not saved["enabled"] and self.listener is not None:
                self.listener.stop()
            elif self.listener is not None and self.listener.running and any(
                before[key] != saved[key] for key in ("socket_mode", "channel_id")
            ):
                self.listener.stop()  # The Socket Mode connection is made when it starts.
                try:
                    self.listener.start()
                except DomainError as error:
                    if error.code != ErrorCode.APPROVAL_REQUIRED:
                        raise  # untrusted: stays stopped, the status says trust_required
        elif action == "token":
            if payload.get("delete") is True:
                messenger.delete_token()
            else:
                messenger.save_token(payload.get("value"))
        elif action == "app-token":
            if payload.get("delete") is True:
                messenger.delete_app_token()
            else:
                messenger.save_app_token(payload.get("value"))
        elif action == "test":
            return {"check": messenger.check(self.root), **messenger.status(self.root, self.listener)}
        else:
            operation = payload.get("action")
            if operation == "start":
                settings = messenger.read_settings(self.root)
                if not settings["enabled"]:
                    raise DomainError(ErrorCode.INVALID_INPUT, "설정에서 '사용'을 켜고 저장한 뒤 시작해주세요.")
                if not messenger.token_saved():
                    raise DomainError(ErrorCode.AUTH_REQUIRED, "슬랙 봇 토큰을 먼저 저장해주세요.")
                self._listener().start()
            elif operation == "stop":
                if self.listener is not None:
                    self.listener.stop()
            else:
                raise DomainError(ErrorCode.INVALID_INPUT, "시작 또는 중지를 선택해주세요.")
        return messenger.status(self.root, self.listener)
