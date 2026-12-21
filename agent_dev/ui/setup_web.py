"""The project setup screen and its APIs, mounted by the Studio server (setup_server serves it alone)."""

import hmac
import json
import logging
import secrets
import sqlite3
from importlib.resources import files
from pathlib import Path
from urllib.parse import parse_qs, urlparse

from agent_dev.adapters import failure_log, gate_sandbox, sandbox_approval, sandbox_settings
from agent_dev.adapters.ai_providers import metadata
from agent_dev.adapters.model_catalog import codex_models
from agent_dev.adapters.presets import PRESETS
from agent_dev.adapters.project_setup import ProjectSetup
from agent_dev.adapters.skill_cli import listing as skill_listing
from agent_dev.domain.errors import DomainError, ErrorCode
from agent_dev.domain.project_roles import catalog as role_catalog
from agent_dev.ui.page_navigation import local_page_navigation
from agent_dev.ui.responses import send

ASSETS = {
    "/setup": ("setup.html", "text/html"),
    "/setup/": ("setup.html", "text/html"),
    "/setup.js": ("setup.js", "text/javascript"),
    "/setup.css": ("setup.css", "text/css"),
    "/settings": ("settings.html", "text/html"),
    "/settings/": ("settings.html", "text/html"),
    "/settings.js": ("settings.js", "text/javascript"),
    "/ai": ("ai.html", "text/html"),
    "/ai/": ("ai.html", "text/html"),
    "/ai.js": ("ai.js", "text/javascript"),
}


class SetupWeb:
    def __init__(self, root):
        self.root = Path(root).expanduser().resolve()
        self.workspace_sessions = None
        self.token = secrets.token_urlsafe(32)
        self.assets = files("agent_dev.ui").joinpath("assets")
        from agent_dev.ui.feature_routes import FeatureRoutes
        self.features = FeatureRoutes(root)

    def close(self):
        from agent_dev.adapters import cli_login

        cli_login.shutdown(self.token)
        self.features.close()

    @staticmethod
    def matches(path):
        from agent_dev.ui.feature_routes import FeatureRoutes
        return (
            path in ASSETS
            or path.startswith(("/api/setup/", "/api/settings/"))
            or FeatureRoutes.matches(path)
        )

    def send(self, handler, data, kind="application/json", status=200):
        send(handler, data, kind, status)

    def handle(self, handler):
        from urllib.parse import urlsplit
        if self.features.matches(urlsplit(handler.path).path):
            return self.features.handle(handler)
        payload = None
        try:
            parsed = urlparse(handler.path)
            host = handler.headers.get("Host", "")
            port = handler.server.server_address[1]
            if (
                host not in {f"127.0.0.1:{port}", f"localhost:{port}"}
                or handler.headers.get("Origin", "http://" + host) != "http://" + host
                or (handler.headers.get("Sec-Fetch-Site", "") not in {"", "none", "same-origin"}
                    and not local_page_navigation(
                        handler, parsed.path, {"/setup", "/setup/", "/settings", "/settings/", "/ai", "/ai/"}
                    ))
            ):
                self.send(handler, {"error": "같은 로컬 주소에서 접근해주세요."}, status=403)
                return
            if handler.command == "GET":
                if parsed.path == "/favicon.ico":
                    self.send(handler, b"", "image/x-icon", status=204)
                    return
                if parsed.path in ASSETS:
                    name, kind = ASSETS[parsed.path]
                    self.send(handler, self.assets.joinpath(name).read_bytes(), kind)
                elif parsed.path == "/api/setup/bootstrap":
                    root = parse_qs(parsed.query).get("root", [str(self.root)])[0]
                    self.send(
                        handler,
                        {
                            "token": self.token,
                            "settings": ProjectSetup(Path(root)).read(),
                            "presets": PRESETS,
                            "model_catalog": {"codex_cli": codex_models()},
                            "providers": metadata(),
                            "role_catalog": role_catalog(),
                            "skill_catalog": skill_listing(),
                            "local_ports": sandbox_settings.screen_rules(),
                        },
                    )
                elif parsed.path == "/api/settings/ai":
                    from agent_dev.adapters import ai_tools_service

                    self.send(handler, dict(ai_tools_service.state(), token=self.token))
                elif parsed.path == PRICES:
                    from agent_dev.adapters import price_catalog

                    self.send(handler, price_catalog.status())
                elif parsed.path in SETTINGS_READS:
                    self.send(handler, settings_read(self, parsed))
                elif parsed.path == "/api/setup/projects":
                    from agent_dev.adapters.workspace_registry import project_list
                    self.send(handler, dict(project_list(self.root), token=self.token))
                elif parsed.path == "/api/setup/folders":
                    path = (
                        Path(parse_qs(parsed.query).get("path", [str(self.root)])[0])
                        .expanduser()
                        .resolve()
                    )
                    if not path.is_dir():
                        raise ValueError("not a folder")
                    children = sorted(
                        (
                            p
                            for p in path.iterdir()
                            if p.is_dir() and not p.name.startswith(".") and not p.is_symlink()
                        ),
                        key=lambda p: p.name.casefold(),
                    )
                    self.send(
                        handler,
                        {
                            "path": str(path),
                            "parent": str(path.parent),
                            "directories": [
                                {"name": p.name, "path": str(p)} for p in children[:200]
                            ],
                            "truncated": len(children) > 200,
                        },
                    )
                else:
                    self.send(handler, {"error": "페이지를 찾을 수 없습니다."}, status=404)
                return
            if handler.command != "POST" or not hmac.compare_digest(
                handler.headers.get("X-Setup-Token", ""), self.token
            ):
                self.send(handler, {"error": "화면을 새로고침한 뒤 다시 시도해주세요."}, status=403)
                return
            if handler.headers.get("Content-Type", "").split(";")[0].strip() != "application/json":
                self.send(handler, {"error": "JSON 요청이 필요합니다."}, status=415)
                return
            length = int(handler.headers.get("Content-Length", "0"))
            if not 0 < length <= 1_000_000:
                self.send(handler, {"error": "입력은 1MB 이하로 줄여주세요."}, status=413)
                return
            payload = json.loads(handler.rfile.read(length).decode("utf-8"))
            if parsed.path in AI_WRITES:
                self.send(handler, ai_write(parsed.path, payload, owner=self.token))
                return
            if parsed.path in SETTINGS_WRITES:
                self.send(handler, settings_write(self, parsed.path, payload))
                return
            if parsed.path in {PRICES, PRICES + "/refresh"}:
                from agent_dev.adapters import price_catalog

                # A refresh is the user's request to fetch the public price list now.
                self.send(
                    handler,
                    price_catalog.refresh()
                    if parsed.path.endswith("/refresh")
                    else price_catalog.configure(payload.get("auto_refresh")),
                )
                return
            if parsed.path in {"/api/setup/project-register", "/api/setup/project-open"}:
                from agent_dev.adapters.workspace_registry import (
                    project_list,
                    register_root,
                    root_path,
                )
                root = root_path(payload["root"])
                if parsed.path.endswith("project-register"):
                    ProjectSetup(root).read()
                    register_root(root)
                    result = project_list(self.root)
                else:
                    if self.workspace_sessions is None:
                        raise ValueError("현재 서버에서 작업 공간 전환을 지원하지 않습니다.")
                    result = self.workspace_sessions.open(str(root), self.root)
                self.send(handler, result)
                return
            service = ProjectSetup(Path(payload["root"]))
            if parsed.path == "/api/setup/save":
                first = service.current_profile()[2] is None
                result = service.save(
                    payload["settings"], check_auth=payload.get("check_auth") is True
                )
                from agent_dev.adapters.workspace_registry import register_root

                register_root(service.root)
                if first and payload["settings"].get("ai_tools") is None:
                    result = first_shared_ai(service.root, result)
            elif parsed.path == "/api/setup/skills/status":
                from agent_dev.adapters.skill_cli import status, suggestions

                result = {
                    "suggestions": suggestions(service.config, payload.get("modules")),
                    "status": status(service.config),
                }
            elif parsed.path == "/api/setup/skills/sync":
                from agent_dev.adapters.skill_cli import sync

                result = sync(service.config, replace_modified=payload.get("replace_modified") is True)
            elif parsed.path in {
                "/api/setup/rules",
                "/api/setup/rules/attach",
                "/api/setup/rules/remove",
                "/api/setup/rules/sync",
            }:
                from agent_dev.adapters import ai_rules

                # Rules live with the project's source (.ai/rules), not in the engine folder.
                action = parsed.path.rsplit("/", 1)[1]
                if action == "attach":
                    ai_rules.attach(
                        service.root, payload["name"], payload["content"], payload.get("replace") is True
                    )
                elif action == "remove":
                    ai_rules.remove(service.root, payload["name"])
                elif action == "sync":
                    synced = ai_rules.sync(service.root)
                    if not synced["ok"]:
                        raise DomainError(
                            ErrorCode.INVALID_INPUT,
                            "표시 영역이 깨진 파일은 쓰지 않았습니다: " + ", ".join(synced["stale"]),
                        )
                result = ai_rules.overview(service.root)
            elif parsed.path in {"/api/setup/trust", "/api/setup/trust/approve"}:
                from agent_dev.adapters import trust_review

                if parsed.path.endswith("approve"):
                    # Only what the user read: the digest of the list they saw (T-58).
                    result = trust_review.approve(service.config, payload.get("digest"), "local-user")
                else:
                    result = trust_review.review(service.config)
            elif parsed.path in {"/api/setup/hooks", "/api/setup/hooks/approve"}:
                from agent_dev.adapters import ai_hooks

                # Approval is kept with this user's engine settings, never in the repository.
                if parsed.path.endswith("approve"):
                    ai_hooks.approve(service.config, service.root, str(payload.get("digest", "")))
                profile = service.current_profile()[2] or {}
                verification = profile.get("verification")
                mode = verification.get("sandbox") if isinstance(verification, dict) else None
                result = dict(
                    ai_hooks.overview(service.root, service.config),
                    recent=ai_hooks.recent(service.config),
                    # T-199 S7: what an approved hook port means here (the project's mode on this computer)
                    isolation=sandbox_approval.hook_isolation(mode or gate_sandbox.DEFAULT_MODE),
                )
            elif parsed.path == "/api/setup/preset-gates":
                result = service.preset_gates(payload.get("modules"))
            elif parsed.path == "/api/setup/check":
                result = service.check(check_auth=payload.get("check_auth") is True)
            elif parsed.path == "/api/setup/preview":
                result = service.preview(payload["settings"], payload["task"], payload.get("phase_id", "developer"))
            elif parsed.path in {
                "/api/setup/cli-auth",
                "/api/setup/cli-login",
                "/api/setup/cli-login-status",
                "/api/setup/cli-login-cancel",
            }:
                result = cli_login_request(
                    service, parsed.path.rsplit("/", 1)[1], payload, owner=self.token
                )
            else:
                self.send(handler, {"error": "기능을 찾을 수 없습니다."}, status=404)
                return
            self.send(handler, result)
        except DomainError as exc:
            self.send(
                handler,
                {"error": str(exc)},
                status=409 if exc.code == ErrorCode.STALE_VERSION else 400,
            )
        except (ValueError, TypeError, KeyError, AttributeError, RecursionError):
            self.send(handler, {"error": "입력 형식과 폴더 경로를 확인해주세요."}, status=400)
        except (OSError, sqlite3.Error) as exc:
            failure_log.log(
                logging.getLogger(__name__), logging.ERROR, f"Storage error while handling {urlparse(handler.path).path}",
                exc, failure_log.registered(self.root), root=chosen_root(handler.path, payload),
            )
            self.send(
                handler,
                {"error": "설정을 읽거나 저장하지 못했습니다. 폴더 접근 권한을 확인해주세요."},
                status=503,
            )


# The automatic price list of API models (adapters/price_catalog.py): status, setting, refresh.
PRICES = "/api/setup/prices"
SETTINGS_READS = {"/api/settings/global", "/api/settings/effective", "/api/settings/projects"}
SETTINGS_WRITES = {
    "/api/settings/global",
    "/api/settings/apply-global",
    "/api/settings/apply-global/preview",  # computes only; behind the token like every POST
    "/api/settings/connections",
    "/api/settings/connections/disable",
    "/api/settings/connections/bind",
    "/api/settings/storage/plan",
    "/api/settings/storage/apply",
    "/api/settings/storage/recover",
    "/api/settings/worktrees",
}


AI_WRITES = {
    "/api/settings/ai",
    "/api/settings/ai/auth-check",
    "/api/settings/ai/login",
    "/api/settings/ai/login-status",
    "/api/settings/ai/login-cancel",
    "/api/settings/ai/key",
    "/api/settings/ai/import",
}


def chosen_root(path, payload):
    """The project a request names (``?root=`` or the JSON ``root``), for masking its values in
    the log; None when it names none."""
    if isinstance(payload, dict) and isinstance(payload.get("root"), str):
        return payload["root"] or None
    return parse_qs(urlparse(path).query).get("root", [""])[0] or None


def first_shared_ai(root, result):
    """The first project on this computer makes its AI tools the shared ones.

    Login, models and keys live in the AI tools menu for every project; without a shared
    revision a new project kept its own copy and the menu showed none (first-use review).
    """
    from agent_dev.adapters import ai_tools_service
    from agent_dev.adapters.global_ai import GlobalAi
    from agent_dev.adapters.project_setup import ProjectSetup

    if GlobalAi().read()["revision"]:
        return result
    from agent_dev.adapters.workspace_trust import is_trusted

    if not is_trusted(root):  # a cloned folder's tools never become everyone's unreviewed (T-58)
        return dict(result, shared_ai={"skipped": "trust_required"})
    report = ai_tools_service.import_project(root, apply=True)
    return dict(result, settings=ProjectSetup(root).read(), shared_ai=report)


def ai_write(path, payload, owner=None):
    """AI tools screen; key values are accepted but never returned."""
    from agent_dev.adapters import ai_tools_service as service
    from agent_dev.adapters.global_ai import GlobalAi

    if path == "/api/settings/ai":
        return service.save(payload["values"], payload["expected_revision"])
    if path == "/api/settings/ai/auth-check":
        return {"auth": service.check_auth(), "gemini_login": service.gemini_login_state()}
    if path == "/api/settings/ai/key":
        keys = service.set_key(payload["name"], payload.get("value"), delete=payload.get("delete") is True)
        return {
            "keys": keys,
            "key_sources": service.key_sources(),
            "auth": GlobalAi().auth(),
            "gemini_login": service.gemini_login_state(),
        }
    if path == "/api/settings/ai/import":
        return service.import_project(Path(payload["root"]), apply=payload.get("apply") is True)
    operation = {"login": "start", "login-status": "status", "login-cancel": "cancel"}[
        path.rsplit("/", 1)[1]
    ]
    return service.login(operation, payload, owner=owner)


def settings_target(web, requested):
    """The project a shared-settings apply may act on: this workspace or a registered project.

    One procedure for the project list, effective values, preview and apply: an absolute path,
    resolved, that is the current workspace or in the registry; the configuration location is
    chosen by the server (the remembered one for other projects), and the source folder that
    service resolves must be the requested one.
    """
    from agent_dev.adapters.workspace_registry import configuration_for, roots

    current = ProjectSetup(web.root)
    if requested in (None, ""):
        return current
    if not isinstance(requested, str) or not Path(requested).is_absolute():
        raise DomainError(ErrorCode.INVALID_INPUT, "반영할 프로젝트 경로가 올바르지 않습니다.")
    path = Path(requested).expanduser().resolve()
    if path == Path(current.root).resolve():
        return current
    if str(path) not in {str(Path(root).expanduser().resolve()) for root in roots()}:
        raise DomainError(ErrorCode.INVALID_INPUT, "등록되지 않은 프로젝트입니다. 프로젝트 설정에서 먼저 등록해주세요.")
    if not path.is_dir():
        raise DomainError(ErrorCode.INVALID_INPUT, "프로젝트 폴더가 없거나 이동되었습니다.")
    service = ProjectSetup(configuration_for(str(path)))
    if Path(service.root).resolve() != path:
        raise DomainError(ErrorCode.INVALID_INPUT, "프로젝트 설정 위치가 이 폴더와 맞지 않습니다.")
    return service


def settings_projects(web):
    """Registered projects with whether the latest shared settings still need applying."""
    from agent_dev.adapters.workspace_registry import project_list

    listing = project_list(web.root)
    rows = []
    for row in listing["projects"]:
        row: dict[str, object] = {**row, "pending_global": False, "applied_global_revision": None, "profile_version": None}
        if row.get("available"):
            try:
                effective = settings_target(web, row["root"]).effective()
                row.update(
                    pending_global=effective["pending_global"],
                    applied_global_revision=(effective["applied"] or {}).get("global_revision"),
                    profile_version=effective["profile_version"],
                )
            except (OSError, ValueError, KeyError, RuntimeError, DomainError, sqlite3.Error) as exc:
                row.update(available=False, error=failure_log.public_text(
                    exc, subject="프로젝트 설정을 읽지 못했습니다", what="settings project row",
                    root=str(row.get("configuration_root") or row["root"])))
        rows.append(row)
    return {"active_root": listing["active_root"], "projects": rows}


def settings_read(web, parsed):
    """Shared settings, connection definitions and locations; never credential values."""
    from agent_dev.adapters.global_settings import GlobalSettings
    from agent_dev.adapters.shared_integrations import SharedIntegrations
    from agent_dev.adapters.workspace_locator import location_report

    if parsed.path == "/api/settings/projects":
        return settings_projects(web)
    if parsed.path == "/api/settings/effective":
        service = settings_target(web, parse_qs(parsed.query).get("root", [""])[0])
        return dict(service.effective(), root=str(service.root), location=location_report(Path(service.root)))
    return {
        "token": web.token,
        "settings": GlobalSettings().read(),
        "connections": SharedIntegrations().definitions(),
        "location": location_report(web.root),
    }


def settings_write(web, path, payload):
    """Each route calls the P3/P4/P6 service; no settings logic lives in the web layer."""
    from agent_dev.adapters import storage_migration
    from agent_dev.adapters.global_settings import GlobalSettings
    from agent_dev.adapters.shared_integrations import SharedIntegrations
    from agent_dev.adapters.workspace import configuration_root
    from agent_dev.adapters.workspace_locator import workspace_locations

    if path == "/api/settings/global":
        return GlobalSettings().save(payload["values"], payload["expected_revision"])
    if path == "/api/settings/apply-global/preview":
        return settings_target(web, payload["root"]).apply_global_preview(
            payload["global_revision"],
            payload["expected_revision"],
            overrides=payload.get("overrides"),
            templates=payload.get("templates") is True,
        )
    if path == "/api/settings/apply-global":
        digest_value = payload.get("preview_digest")
        if digest_value is not None and not isinstance(digest_value, str):
            raise DomainError(ErrorCode.INVALID_INPUT, "미리보기 정보가 올바르지 않습니다.")
        result = settings_target(web, payload["root"]).apply_global(
            payload["global_revision"],
            payload["expected_revision"],
            overrides=payload.get("overrides"),
            templates=payload.get("templates") is True,
            preview_digest=digest_value,
        )
        return {k: result[k] for k in ("profile_version", "global_revision", "warnings")}
    if path == "/api/settings/storage/plan":
        scope = payload["scope"]
        source = (
            Path(payload["source"]) if scope == "workspace" else storage_migration.management_root()
        )
        return storage_migration.plan_move(source, Path(payload["destination"]), scope)
    if path == "/api/settings/storage/apply":
        return storage_migration.apply_move(
            payload["plan_id"], payload["expected_registry_revision"]
        )
    if path == "/api/settings/storage/recover":
        return storage_migration.recover_move(payload["migration_id"], payload["action"])
    if path == "/api/settings/worktrees":
        return worktree_cleanup(Path(payload["root"]), payload.get("apply") is True, payload.get("worktrees"))
    if path == "/api/settings/connections/bind":
        root = Path(payload["root"])
        shared = SharedIntegrations(root)
        return shared.bind(
            workspace_locations(configuration_root(root)).workspace_id,
            payload["local_id"],
            payload["connection_id"],
            payload["version"],
            payload["scopes"],
            payload["operations"],
            payload["expected_version"],
            credential_ref=payload.get("credential_ref", ""),
        )
    shared = SharedIntegrations()
    if path == "/api/settings/connections/disable":
        return shared.disable(payload["connection_id"], payload["expected_revision"])
    return shared.register(
        payload["connection_id"], payload["config"], payload.get("expected_version", 0)
    )


def worktree_cleanup(root, apply, selected):
    """Finished tasks' worktree folders: preview, or remove the ones the preview showed."""
    from agent_dev.adapters.workflow_runtime import WorkflowRuntime
    from agent_dev.adapters.workspace_locator import workspace_locations
    from agent_dev.adapters.worktrees import cleanup

    db = workspace_locations(root).state_db
    if not db.is_file():
        return {"worktrees": [], "removable": 0, "bytes": 0, "applied": False}
    if apply and not (isinstance(selected, list) and all(isinstance(p, str) for p in selected)):
        raise ValueError("worktrees must list the previewed folders")
    runtime = WorkflowRuntime(root, db)
    return cleanup(runtime.store, runtime.safety, apply=apply, only=selected if apply else None)


def cli_login_request(service, operation, payload, owner=None):
    """App-private CLI login: commands come from the saved runner settings only."""
    from agent_dev.adapters import cli_auth, cli_login, workspace_trust

    runners = service.read()["ai"]["runners"]
    folder = getattr(service, "config", getattr(service, "root", None))
    if operation in {"cli-auth", "cli-login"} and folder is not None and not workspace_trust.is_trusted(folder):
        # The commands come from settings that arrived with the folder: never run them unreviewed.
        if operation == "cli-auth":
            return {"trust_required": True, **dict.fromkeys(cli_login.LOGIN_ARGS)}
        workspace_trust.require(folder, "CLI 로그인")
    owner_scope = (
        (owner, str(service.root.resolve())) if owner is not None and hasattr(service, "root") else owner
    )

    def command(provider):
        return str(runners.get(provider, {}).get("command") or provider.removesuffix("_cli"))

    if operation == "cli-auth":
        return {p: cli_auth.auth_probe(p, command(p)) for p in cli_login.LOGIN_ARGS}
    if operation == "cli-login":
        provider = str(payload.get("provider", ""))
        return cli_login.start(
            provider, command(provider) if provider in cli_login.LOGIN_ARGS else "", owner=owner_scope
        )
    job = (cli_login.cancel if operation == "cli-login-cancel" else cli_login.status)(
        payload.get("job_id"), owner=owner_scope
    )
    if job["done"]:
        job["logged_in"] = cli_login.auth_result(job["job_id"], cli_auth.auth_probe, owner=owner_scope)
    return job
