"""/deliverables: the four delivery drafts of a handoff, the test report and the delivery ZIP (T-13).

GET routes only read (the ZIP included); generating, saving, confirming and cancelling are POSTs
with the page token. The drafts service is created on the first request that needs it, so opening
the app never creates a Studio DB or recovers jobs.
"""

from __future__ import annotations

import contextlib
import threading
from pathlib import Path
from typing import ClassVar
from urllib.parse import urlsplit

from agent_dev.adapters import delivery_package
from agent_dev.adapters.deliverable_drafts import (
    IMPORT_ID,
    DeliverableDrafts,
    public,
    redaction_values,
)
from agent_dev.adapters.state.sqlite.database import Database
from agent_dev.adapters.studio_store import open_read_only
from agent_dev.adapters.wording_changes import change_for_target
from agent_dev.adapters.workspace_locator import configuration_root, workspace_locations
from agent_dev.domain import deliverables as rules
from agent_dev.domain.content import redact
from agent_dev.domain.studio import StudioError
from agent_dev.ui.local_web import LocalWeb
from agent_dev.ui.responses import send

# Values the page sends back: ids DevRoster generated and content hashes. They stay as they are;
# everything else in a response is masked with today's registered values.
KEEP = {"id", "selected", "digest", "input_digest", "spec_digest", "preview_key"}


def _mask(value, secrets, key=None):
    if isinstance(value, dict):
        return {k: _mask(v, secrets, k) for k, v in value.items()}
    if isinstance(value, list):
        return [_mask(item, secrets) for item in value]
    if (
        key in KEEP
        and isinstance(value, str)
        and IMPORT_ID.fullmatch(value)
        and not any(secret and secret in value for secret in secrets)
    ):
        return value  # Masked like any other value when it holds a registered one (fail safe).
    return redact({key or "value": value}, secrets)[key or "value"]


class DeliverablesWeb(LocalWeb):
    prefix = page = "deliverables"
    keep_studio_status = True
    get_routes: ClassVar = {
        "/api/deliverables/bootstrap",
        "/api/deliverables/status",
        "/api/deliverables/draft",
        "/api/deliverables/package.zip",
    }
    post_routes: ClassVar = {
        "/api/deliverables/preview",
        "/api/deliverables/start",
        "/api/deliverables/cancel",
        "/api/deliverables/save",
        "/api/deliverables/confirm",
        "/api/deliverables/carry-preview",
        "/api/deliverables/carry-apply",
    }

    def __init__(self, root, generator=None, ai_settings=True):
        super().__init__(root)
        self._config = configuration_root(Path(root))
        self._generator, self._ai_settings = generator, ai_settings
        self._drafts: DeliverableDrafts | None = None
        self._lock = threading.Lock()

    def drafts(self) -> DeliverableDrafts:
        with self._lock:
            if self._drafts is None:
                if self._generator is None:
                    self._drafts = DeliverableDrafts(self._config, ai_settings=self._ai_settings)
                else:
                    self._drafts = DeliverableDrafts(self._config, self._generator, self._ai_settings)
            return self._drafts

    def close(self):
        with self._lock:
            drafts, self._drafts = self._drafts, None
        if drafts is not None:
            drafts.close()

    def handle(self, handler):
        path = urlsplit(handler.path).path
        allowed = self.get_routes if handler.command == "GET" else self.post_routes
        if path.startswith("/api/") and path not in allowed:
            send(handler, {"error": "요청 경로를 확인해주세요."}, status=400)
            return
        super().handle(handler)

    # Reading ---------------------------------------------------------------

    def _imports(self):
        path = workspace_locations(self._config).state_db
        if not path.is_file():
            return []
        db = Database(path, read_only=True)
        tables = {r["name"] for r in db.rows("SELECT name FROM sqlite_master WHERE type='table'")}
        if "handoff_imports" not in tables:
            return []
        rows = db.rows(
            "SELECT h.id,h.project_id,p.name AS project_name,h.source_studio_id,h.plan_id,h.created_at "
            "FROM handoff_imports h JOIN projects p ON p.id=h.project_id ORDER BY h.created_at DESC,h.rowid DESC"
        )
        titles = {}
        studio = open_read_only(self._config)
        if studio is not None:
            with contextlib.closing(studio):
                titles = {r["id"]: r["title"] for r in studio.execute("SELECT id,title FROM projects")}
        return [
            {
                "id": r["id"],
                "project_name": r["project_name"],
                "studio_title": titles.get(r["source_studio_id"], "") or r["source_studio_id"],
                "created_at": r["created_at"],
            }
            for r in rows
        ]

    @staticmethod
    def _import_id(value):
        if not isinstance(value, str) or not IMPORT_ID.fullmatch(value):
            raise StudioError("인계를 선택해주세요.")
        return value

    def _status(self, import_id):
        return [
            {
                "name": row["name"],
                "current": public(row["current"]),
                "input_changed": row["input_changed"],
                "input_problem": row["input_problem"],
                "job": row["job"],
            }
            for row in self.drafts().status(import_id)
        ]

    def get(self, action, query):
        result = self._get(action, query)
        if isinstance(result, tuple):
            return result  # The ZIP masks every file itself.
        # 409 when a registered value cannot be read: the list to mask with would be incomplete.
        return _mask(result, redaction_values(self._config))

    def _get(self, action, query):
        if action == "bootstrap":
            imports = self._imports()
            if not imports:
                return {"imports": [], "selected": None, "names": list(rules.NAMES)}
            import_id = query.get("import_id") or imports[0]["id"]
            if import_id not in {i["id"] for i in imports}:
                raise StudioError("인계를 찾을 수 없습니다.", 404)
            return {
                "imports": imports,
                "selected": import_id,
                "names": list(rules.NAMES),
                "drafts": self._status(import_id),
                "package": delivery_package.describe(self._config, import_id),
                # T-22 2/2: an import made by a wording change can carry the earlier drafts.
                "wording_carry": change_for_target(self._config, import_id) is not None,
            }
        if action == "status":
            return {"drafts": self._status(self._import_id(query.get("import_id")))}
        if action == "draft":
            return self.drafts().view(self._import_id(query.get("import_id")), query.get("name"))
        if action == "package.zip":
            data, filename = delivery_package.build(
                self._config,
                self._import_id(query.get("import_id")),
                query.get("items", ""),
                with_html=query.get("html", "1") == "1",
            )
            return data, "application/zip", filename
        raise StudioError("조회 기능을 찾을 수 없습니다.", 404)

    # Writing ---------------------------------------------------------------

    def post(self, action, payload):
        import_id = self._import_id(payload.get("import_id"))
        name = payload.get("name")
        if action == "preview":
            return _mask(self.drafts().preview(import_id, name), redaction_values(self._config))
        if action == "start":
            expected = payload.get("preview_key")
            if not isinstance(expected, str) or not expected:
                raise StudioError("보낼 내용을 먼저 확인해주세요.")
            return {"job_id": self.drafts().start(import_id, name, expected=expected)}
        if action == "cancel":
            job_id = payload.get("job_id")
            if not isinstance(job_id, str):
                raise StudioError("생성 작업을 확인해주세요.")
            self.drafts().cancel(import_id, job_id)
            return {"cancelled": True}
        if action == "save":
            checks = payload.get("checks", [])
            if not isinstance(checks, list):
                raise StudioError("확인 필요 항목 형식을 확인해주세요.")
            revision = self.drafts().save(
                import_id, name, payload.get("expected_revision"), payload.get("content"), checks
            )
            return {"revision": revision}
        if action == "carry-preview":
            return _mask(self.drafts().carry_preview(import_id), redaction_values(self._config))
        if action == "carry-apply":
            key = payload.get("digest")
            if not isinstance(key, str) or not key:
                raise StudioError("이어받을 내용을 먼저 확인해주세요.")
            return {"carried": self.drafts().carry_apply(import_id, key)}
        if action == "confirm":
            revision, content_digest = payload.get("revision"), payload.get("digest")
            if type(revision) is not int or not isinstance(content_digest, str):
                raise StudioError("확정할 버전을 확인해주세요.")
            self.drafts().confirm(import_id, name, revision, content_digest)
            return {"confirmed": revision}
        raise StudioError("실행 기능을 찾을 수 없습니다.", 404)
