"""Loopback-only planning studio, standalone or mounted in the existing web server."""

import hmac
import json
import logging
import secrets
import sqlite3
import threading
from collections.abc import Callable
from http.server import BaseHTTPRequestHandler
from importlib.resources import files
from pathlib import Path
from urllib.parse import parse_qs, urlparse, urlsplit

from agent_dev.adapters import failure_log, honeytoken_checks
from agent_dev.adapters.ai_providers import metadata as provider_metadata
from agent_dev.adapters.studio_generation import StudioJobs
from agent_dev.adapters.studio_store import StudioStore
from agent_dev.application.studio import Studio
from agent_dev.domain.errors import DomainError
from agent_dev.domain.studio import DOCUMENTS, OPTIONAL_GROUPS, REQUIRED_DOCUMENTS, StudioError
from agent_dev.ui import launchd_routes
from agent_dev.ui.local_server import LocalHTTPServer
from agent_dev.ui.page_navigation import local_page_navigation
from agent_dev.ui.responses import send
from agent_dev.ui.session import OPEN_GETS, has_session, has_tab, proof
from agent_dev.ui.shared_assets import shared_asset_name
from agent_dev.ui.terminal_reopen import Reopener

ASSETS = {
    "/studio": ("studio.html", "text/html"),
    "/studio/": ("studio.html", "text/html"),
    "/studio.js": ("studio.js", "text/javascript"),
    "/studio.css": ("studio.css", "text/css"),
    "/mock.css": ("mock.css", "text/css"),
    "/mock_renderer.js": ("mock_renderer.js", "text/javascript"),
}
DASHBOARD_ASSETS = {  # the agent workroom's status part (the page itself redirects to /agent)
    "/dashboard.js": ("dashboard.js", "text/javascript"),
    "/dashboard.css": ("dashboard.css", "text/css"),
}


def start_path(root) -> str:
    """Setup until the project is saved, then the workroom (the launcher opens the same page)."""
    from agent_dev.adapters.project_setup import ProjectSetup

    try:
        configured = ProjectSetup(root).read()["revision"] > 0
    except Exception:  # noqa: BLE001 - an unreadable workspace still opens the setup screen
        configured = False
    return "/agent" if configured else "/setup"


class StudioWeb:
    def __init__(self, root, generator=None):
        self.root = Path(root).expanduser().resolve()
        self.assets = files("agent_dev.ui").joinpath("assets")
        self.workspace_sessions = None
        self._studio = None
        self._jobs = None
        self._generator = generator
        self._initialization_lock = threading.RLock()
        from agent_dev.ui.setup_web import SetupWeb

        self.setup = SetupWeb(root)
        self.token = secrets.token_urlsafe(32)
        # Set by the desktop launcher: lets the screen stop the app (no terminal to Ctrl+C).
        self.quit: Callable[[], None] | None = None
        self.instance_secret = ""  # The app's record names it: a second start checks the proof (T-182 D21).
        # What the app's start said about an upgrade (app.upgrade_notices, T-182 D45): fixed at start.
        self.notices: tuple[str, ...] = ()
        from agent_dev.ui.code_stamp import code_stamp

        self.code_stamp = code_stamp()

    @property
    def studio(self) -> Studio:
        # Static GETs must work before a workspace or Studio database exists.
        with self._initialization_lock:
            if self._studio is None:
                self._studio = Studio(StudioStore(self.root), self.assets, screen=honeytoken_checks.studio_input)
            return self._studio

    @property
    def jobs(self) -> StudioJobs:
        with self._initialization_lock:
            if self._jobs is None:
                self._jobs = (
                    StudioJobs(self.studio, config_root=self.root)
                    if self._generator is None
                    else StudioJobs(self.studio, self._generator, config_root=self.root)
                )
            return self._jobs

    def close(self):
        if self.workspace_sessions is not None:
            self.workspace_sessions.close()
        if self._jobs is not None:
            self._jobs.close()
        self.setup.close()

    @staticmethod
    def matches(path):
        from agent_dev.ui.setup_web import SetupWeb

        return (
            shared_asset_name(path) is not None
            or path in ASSETS
            or path.startswith("/api/studio/")
            or SetupWeb.matches(path)
        )

    send = staticmethod(send)

    def _linked_designs(self, project_id, *, strict=False):
        """(links, basis, current spec, cache root) for a Studio project (T-28 3/4)."""
        from pathlib import Path

        from agent_dev.adapters.design_links import linked_designs
        from agent_dev.adapters.project_setup import ProjectSetup
        from agent_dev.adapters.workspace import configuration_root
        from agent_dev.adapters.workspace_locator import workspace_locations

        project, version, profile = ProjectSetup(self.root).current_profile()
        cache = workspace_locations(configuration_root(Path(self.root))).cache_root
        spec = self.studio.store.detail(project_id).get("spec")
        empty = {"designs": [], "conflicts": [], "ambiguous": [], "broken": []}
        result = (
            linked_designs(
                cache,
                profile or {},
                project_id,
                spec["payload"].get("screens", []),
                spec["revision"],
                strict=strict,
            )
            if spec
            else empty
        )
        basis = {"project_id": project, "profile_version": version}
        return result, basis, spec, cache

    def _zip_designs(self, project_id):
        """What the handoff ZIP carries: fixed fields and asset bytes, tied to one spec."""
        from agent_dev.adapters import design_assets
        from agent_dev.adapters.design_links import RECOVERY, evidence

        try:
            result, basis, spec, cache = self._linked_designs(project_id, strict=True)
        except DomainError as error:
            # Keep the recovery text (release one design, tidy the links, approve again).
            raise StudioError(str(error), 409) from None
        if not spec:
            return None
        files = {}
        try:
            for item in result["designs"]:
                for asset in item["assets"]:
                    files[asset["name"]] = design_assets.read(cache, asset["name"])[0]
        except DomainError:
            raise StudioError(RECOVERY, 409) from None  # changed or removed since it was checked
        return {
            "studio_id": project_id,
            "spec_revision": spec["revision"],
            "spec_digest": spec["digest"],
            "basis": basis,
            "items": evidence(result["designs"]),
            "files": files,
        }

    def handle(self, handler):
        path = urlparse(handler.path).path
        if path.startswith("/api/") and path not in OPEN_GETS and path not in launchd_routes.PATHS:
            from agent_dev.adapters.secrets import unreadable_status

            # D-20: only a request that passed the session check (every screen's API, including
            # those served by the setup and agent screens) may start the background keychain read
            # for the "cannot read" warning; /api/app/status only reads the cache.
            unreadable_status(self.root)
        if self.setup.matches(path):
            self.setup.handle(handler)
            return
        try:
            parsed = urlparse(handler.path)
            host = handler.headers.get("Host", "")
            port = handler.server.server_address[1]
            if host not in {f"127.0.0.1:{port}", f"localhost:{port}"}:
                raise StudioError("로컬 주소로 접속해주세요.", 403)
            origin = handler.headers.get("Origin")
            if origin and origin != "http://" + host:
                raise StudioError("다른 사이트에서 접근할 수 없습니다.", 403)
            if (handler.headers.get("Sec-Fetch-Site", "") not in {"", "none", "same-origin"}
                and not local_page_navigation(handler, parsed.path, {"/studio", "/studio/"})):
                raise StudioError("같은 사이트에서 접근해주세요.", 403)
            if handler.command == "GET":
                if parsed.path == "/favicon.ico":
                    self.send(handler, b"", "image/x-icon", status=204)
                    return
                if parsed.path in ASSETS:
                    name, kind = ASSETS[parsed.path]
                    self.send(handler, self.assets.joinpath(name).read_bytes(), kind)
                    return
                if parsed.path in {"/dashboard", "/dashboard/"}:
                    # Status and execution share the agent workroom in the app; the standalone
                    # `devroster dashboard` command still serves its own read-only page.
                    target = "/agent" + ("?" + parsed.query if parsed.query else "")
                    handler.send_response(302)
                    handler.send_header("Location", target)
                    handler.send_header("Content-Length", "0")
                    handler.send_header("Cache-Control", "no-store")
                    handler.end_headers()
                    return
                if parsed.path in DASHBOARD_ASSETS:
                    name, kind = DASHBOARD_ASSETS[parsed.path]
                    self.send(handler, self.assets.joinpath(name).read_bytes(), kind)
                    return
                if parsed.path == "/api/app/status" and not (has_session(handler) and has_tab(handler)):
                    # T-182 D17: open to anyone, so only what finding the running app needs is
                    # worked out; nothing else is read (the trust ledger is not even opened).
                    challenge = parse_qs(parsed.query).get("challenge", [""])[0][:200]
                    shown = {"proof": proof(self.instance_secret, challenge)} if challenge and self.instance_secret else {}
                    self.send(handler, {**shown, "can_quit": self.quit is not None})
                    return
                if parsed.path == "/api/app/status":
                    from agent_dev.adapters import workspace_trust
                    from agent_dev.adapters.secrets import (
                        environment_unclassified,
                        status_checking,
                        unreadable_status,
                    )
                    from agent_dev.ui.code_stamp import code_stamp

                    try:
                        trust = workspace_trust.status(self.root)
                    except (DomainError, OSError, ValueError):
                        trust = None
                    challenge = parse_qs(parsed.query).get("challenge", [""])[0][:200]
                    shown: dict[str, object] = (
                        {"proof": proof(self.instance_secret, challenge)} if challenge and self.instance_secret else {}
                    )
                    # Only when there is some (D45).
                    if self.notices:
                        shown["notices"] = list(self.notices)
                    self.send(
                        handler,
                        {
                            **shown,
                            "restart_required": code_stamp() != self.code_stamp,
                            "can_quit": self.quit is not None,
                            "workspace_trusted": bool(trust is None or trust["trusted"]),
                            # D-20: a registered value the OS store cannot return is not masked
                            # on screens. Only a flag here.
                            "secrets_incomplete": bool(unreadable_status(self.root, refresh=False)),
                            # A slow keychain may take tens of seconds: the page asks again while true.
                            "secrets_checking": status_checking(self.root),
                            "environment_unclassified": environment_unclassified(self.root),
                        },
                    )
                    return
                if parsed.path == launchd_routes.LIST:  # T-197: launchd override notices (asked every 30 s)
                    answer, status = launchd_routes.listing()
                    self.send(handler, answer, status=status)
                    return
                if parsed.path in {"/api/tasks", "/api/task", "/api/doctor"}:
                    from agent_dev.ui.dashboard_queries import read_view

                    self.send(handler, read_view(self.root, parsed))
                    return
                if not parsed.path.startswith("/api/studio/"):  # T-182 D22: only Studio's own routes.
                    raise StudioError("요청한 페이지를 찾을 수 없습니다.", 404)
                self.studio.recover_jobs()
                query = parse_qs(parsed.query)
                project_id = query.get("id", [""])[0]
                if parsed.path == "/api/studio/bootstrap":
                    from agent_dev.adapters.preparation import is_preparation
                    from agent_dev.adapters.project_setup import ai_defaults, ai_tool_notes
                    from agent_dev.adapters.studio_generation import design_direction

                    template = (
                        files("agent_dev.templates")
                        .joinpath("planning-brief.md")
                        .read_text(encoding="utf-8")
                    )
                    self.send(
                        handler,
                        {
                            "token": self.token,
                            "template": template,
                            "documents": DOCUMENTS,
                            "document_groups": {
                                "required": REQUIRED_DOCUMENTS,
                                "optional": [
                                    {"key": key, "label": label, "documents": names}
                                    for key, label, names in OPTIONAL_GROUPS
                                ],
                            },
                            "projects": self.studio.store.projects(),
                            "ai": ai_defaults(self.root),
                            "ai_notes": ai_tool_notes(self.root),
                            "preparation_mode": is_preparation(self.root),
                            # T-23 2/2: what a new or carried mock is drawn in.
                            "design_direction": design_direction(self.root),
                            "providers": provider_metadata(),
                        },
                    )
                elif parsed.path == "/api/studio/project":
                    revision = query.get("revision", [None])[0]
                    spec_revision = query.get("spec_revision", [None])[0]
                    from agent_dev.adapters.studio_handoff import handoff_targets

                    detail = self.studio.store.detail(
                        project_id,
                        int(revision) if revision else None,
                        int(spec_revision) if spec_revision else None,
                    )
                    # T-24 K15: where this Studio project was registered (read-only, no approval states).
                    targets = [{"project_id": p, "import_id": i} for p, i in handoff_targets(self.root, project_id)]
                    self.send(handler, dict(detail, handoff_targets=targets))
                elif parsed.path == "/api/studio/designs":
                    # T-28 3/4: approved designs linked to this project's current screens,
                    # from the workspace project's profile (named in "basis").
                    result, basis, spec, _cache = self._linked_designs(project_id)
                    asked = query.get("spec_revision", [""])[0]
                    current = spec["revision"] if spec else None
                    if asked and str(current) != asked:
                        raise StudioError("명세가 바뀌었습니다. 화면을 새로고침해주세요.", 409)
                    self.send(handler, dict(result, basis=basis, spec_revision=current))
                elif parsed.path == "/api/studio/design-asset":
                    # Only an asset of a design linked to this Studio project is served here.
                    from agent_dev.adapters import design_assets

                    name = query.get("name", [""])[0]
                    result, _basis, _spec, cache = self._linked_designs(project_id)
                    owned = {a["name"] for d in result["designs"] for a in d["assets"]}
                    if name not in owned:
                        raise StudioError("이 프로젝트 화면에 연결된 디자인 자료가 아닙니다.", 404)
                    data, media = design_assets.read(cache, name)
                    if media == "text/html":
                        self.send(handler, data, "text/plain", filename="design-" + name[:12] + ".html.txt")
                    else:
                        self.send(handler, data, media)
                elif parsed.path in {"/api/studio/specs.zip", "/api/studio/handoff.zip"}:
                    final = parsed.path.endswith("handoff.zip")
                    designs = self._zip_designs(project_id) if final else None
                    self.send(
                        handler,
                        self.studio.bundle(project_id, final, designs=designs),
                        "application/zip",
                        filename="development-handoff.zip" if final else "specifications.zip",
                    )
                else:
                    raise StudioError("요청한 페이지를 찾을 수 없습니다.", 404)
                return
            if handler.command != "POST":
                raise StudioError("지원하지 않는 요청 방식입니다.", 405)
            if parsed.path == "/api/app/quit":
                # Same-origin only (checked above) and a custom header a plain form cannot send.
                if self.quit is None:
                    raise StudioError("이 방식으로 실행한 DevRoster는 화면에서 종료할 수 없습니다.", 404)
                if handler.headers.get("X-DevRoster-Action") != "quit":
                    raise StudioError("화면을 새로고침한 뒤 다시 시도해주세요.", 403)
                self.send(handler, {"stopping": True})
                threading.Thread(target=self.quit, name="devroster-quit", daemon=True).start()
                return
            if parsed.path == launchd_routes.SEEN:  # same-origin (above), its own header and a small JSON body
                answer, status = launchd_routes.seen(handler)
                self.send(handler, answer, status=status)
                return
            if not parsed.path.startswith("/api/studio/"):  # T-182 D22: only Studio's own routes.
                raise StudioError("요청한 기능을 찾을 수 없습니다.", 404)
            if not hmac.compare_digest(handler.headers.get("X-Studio-Token", ""), self.token):
                raise StudioError("화면을 새로고침한 뒤 다시 시도해주세요.", 403)
            if handler.headers.get("Content-Type", "").split(";")[0].strip() != "application/json":
                raise StudioError("JSON 요청이 필요합니다.", 415)
            length = int(handler.headers.get("Content-Length", "0"))
            if not 0 < length <= 1_000_000:
                raise StudioError("입력 크기를 1MB 이하로 줄여주세요.", 413)
            payload = json.loads(handler.rfile.read(length).decode("utf-8"))
            if not isinstance(payload, dict):
                raise StudioError("입력 형식이 잘못되었습니다.")
            result = self.mutate(parsed.path.rsplit("/", 1)[-1], payload)
            self.send(handler, result)
        except DomainError as exc:
            from agent_dev.adapters.preparation import PreparationModeError

            if isinstance(exc, PreparationModeError):
                self.send(handler, {"error": str(exc), "code": exc.code.value}, status=403)
                return
            self.send(
                handler,
                {"error": "작업 정보를 불러오지 못했습니다. 개발 환경 진단을 확인해주세요."},
                status=400,
            )
        except StudioError as exc:
            self.send(handler, {"error": str(exc)}, status=exc.status)
        except (ValueError, KeyError, TypeError, RecursionError):
            self.send(handler, {"error": "입력 형식을 확인해주세요."}, status=400)
        except (OSError, sqlite3.Error) as exc:
            failure_log.log(logging.getLogger(__name__), logging.ERROR, f"Storage error while handling {urlparse(handler.path).path}", exc, root=self.root)
            self.send(
                handler,
                {"error": "저장소를 사용할 수 없습니다. 로컬 환경을 확인해주세요."},
                status=503,
            )

    def mutate(self, action, p):
        service = self.studio
        if action == "create":
            return service.create(p["title"], p["brief"])
        project, version = p["id"], p["version"]
        if type(version) is not int:
            raise StudioError("저장 버전이 필요합니다.")
        if action == "mock-carry":
            from agent_dev.adapters.studio_generation import design_direction

            # D-25 ②: a carried mock takes the project's design direction as it is now.
            return service.carry_mock(project, version, design_direction(self.root))
        if action == "mock-style":
            from agent_dev.adapters.studio_handoff import handed_off

            style = p.get("style") or None
            return service.mock_style(
                project, version, p["revision"], style, lambda: handed_off(self.root, project)
            )
        if action == "brief":
            return service.save_brief(project, version, p["brief"], p["title"])
        if action == "spec-save":
            return service.save_specs(project, version, p["payload"])
        if action == "spec-approve":
            result = service.approve_specs(project, version)
            from agent_dev.adapters.ai_hooks import studio_event

            studio_event(self.root, {"what": "spec_approved", "studio_project": project})
            return result
        if action == "generate":
            return self.jobs.start(
                project,
                version,
                p["kind"],
                p.get("provider"),
                p.get("model"),
                p.get("effort"),
                documents=p.get("documents"),
                note=p.get("note", ""),
                optional=p.get("optional_groups"),
            )
        if action == "cancel":
            return service.cancel_job(project, version, p["job_id"])
        if action == "review":
            return self.jobs.start_review(project, version, p.get("lenses"), p.get("reviewers"), p.get("depth"))
        if action == "finding":
            return service.process_finding(project, version, p["finding_id"], p["state"], p.get("note", ""))
        if action in {"wording-preview", "wording-apply"}:
            from agent_dev.adapters.studio_handoff import handed_off

            def done():
                return handed_off(self.root, project)

            if action == "wording-preview":
                return {"preview": service.wording_preview(project, version, p["pairs"], done)}
            result = service.wording_apply(
                project, version, p["pairs"], p["preview"], p.get("confirmed"), done
            )
            from urllib.parse import urlencode

            from agent_dev.adapters.studio_handoff import handoff_targets

            targets = handoff_targets(self.root, project)
            if targets:
                # T-22 2/2: each development project takes the edit as a wording requirement change.
                result = dict(
                    result,
                    wording_followup=[
                        {
                            "project_id": target,
                            "href": "/changes?" + urlencode({"project_id": target, "wording": project}),
                        }
                        for target, _import in targets
                    ],
                )
            from agent_dev.adapters.ai_hooks import studio_event

            studio_event(self.root, {"what": "wording_edited", "studio_project": project})
            return result
        revision = p["revision"]
        if action == "mock-save":
            return service.save_mock(project, version, revision, p.get("payload"))
        if action == "comment":
            return service.add_comment(
                project, version, revision, p["screen"], p["element"], p["body"], p.get("kind", "change")
            )
        if action == "comment-state":
            return service.process_comment(
                project, version, revision, p["comment_id"], p["state"], p.get("resolution", "")
            )
        if action == "comment-batch":
            return service.process_comments(
                project, version, revision, p["comment_ids"], p["state"], p.get("resolution", "")
            )
        if action == "comment-kind":
            return service.set_comment_kind(project, version, revision, p["comment_id"], p["kind"])
        if action == "screen-approve":
            result = service.approve_screen(
                project, version, revision, p["screen"], p.get("note", "")
            )
            from agent_dev.adapters.ai_hooks import studio_event

            studio_event(self.root, {"what": "screen_approved", "studio_project": project, "screen": p["screen"]})
            return result
        raise StudioError("요청한 기능을 찾을 수 없습니다.", 404)


class StudioHTTPServer(LocalHTTPServer):
    studio: StudioWeb
    public_routes = OPEN_GETS  # T-182 D17·D18: a second ``devroster app`` finds this one; OAuth returns.


def make_server(root, port=8767, generator=None):
    web = StudioWeb(root, generator)

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            if urlsplit(self.path).path == "/":  # the gate's reading of the address (D22)
                # Same entry as the app launcher: setup until the project is saved.
                self.send_response(302)
                self.send_header("Location", start_path(web.root))
                self.end_headers()
                return
            web.handle(self)

        def do_POST(self):
            web.handle(self)

        def log_message(self, format, *args):
            pass

    try:
        server = StudioHTTPServer(("127.0.0.1", port), Handler)
    except BaseException:
        web.close()
        raise
    server.studio = web
    from agent_dev.ui.workspace_sessions import WorkspaceSessions
    WorkspaceSessions(make_server).bind(server, owner=True)
    return server


def serve(root, port=8767):
    server = make_server(root, port)
    # The page only answers a browser that came through a one-time address (printed to a terminal only).
    reopen = Reopener("기획·화면 검토 Studio", f"http://127.0.0.1:{server.server_port}", "/studio")
    try:
        reopen.start()
        print("종료: Ctrl+C")
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        reopen.close()
        server.studio.close()
        server.server_close()
