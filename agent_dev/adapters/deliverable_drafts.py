"""AI drafts of four delivery documents per handoff, kept apart from the spec (T-13).

The drafts live in the Studio DB of the workspace (``deliverable_documents``) with their own
revisions and draft/confirmed state. Generating, saving or confirming one never writes a spec,
mock, approval, comment, the Studio ``jobs`` table or the Studio project version: a handoff's
source digest includes that version, so touching it would make trace evidence stale.

What a draft call reads is an explicit allowlist (``domain.deliverables``): the spec revision the
handoff was made from, and ids, names and key names from the development records. The input is
redacted with the registered secrets before it is hashed, shown or sent, and the output again
before it is stored.
"""

from __future__ import annotations

import contextlib
import json
import re
import threading
import time
from pathlib import Path

from agent_dev.adapters import repository_trust
from agent_dev.adapters import studio_generation as generation
from agent_dev.adapters.daily_spend import DailyCapReached, studio_gate
from agent_dev.adapters.environment import load_entries
from agent_dev.adapters.secrets import SecretsUnreadable, registered_secrets, require_readable
from agent_dev.adapters.state.sqlite.database import Database
from agent_dev.adapters.studio_store import StudioStore, live_jobs, open_read_only, read_revision
from agent_dev.adapters.wording_changes import change_for_target
from agent_dev.adapters.workspace_locator import configuration_root, workspace_locations
from agent_dev.domain import deliverables as rules
from agent_dev.domain import test_evidence as te
from agent_dev.domain import wording
from agent_dev.domain.content import digest, outbound_strings, redact
from agent_dev.domain.errors import DomainError
from agent_dev.domain.studio import StudioError, new_id, serialize

IMPORT_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,199}")
CONFLICT = "생성하는 동안 이 문서가 저장되어 생성 결과를 버렸습니다. 저장된 내용을 확인한 뒤 다시 생성해주세요."
CONFIRMED = "생성하는 동안 이 문서를 확정해서 생성을 멈췄습니다. 확정한 내용은 그대로입니다."
INTERRUPTED = "생성 세션이 중단되었습니다. 다시 생성해주세요."
UNREADABLE = (
    "OS 저장소에서 읽지 못한 환경변수 값이 있어 AI에 보낼 내용에서 비밀값을 가릴 수 없습니다. "
    "AI·환경 설정에서 해당 값을 다시 입력한 뒤 시도해주세요."
)


CHANGED = "미리 본 뒤 보낼 내용이나 모델이 바뀌었습니다. 다시 확인한 뒤 시작해주세요."
MASKED = "등록된 비밀값이나 키로 보이는 내용이 들어 있습니다. 가려진 내용으로 저장해 새 버전을 만든 뒤 확정해주세요."
PUBLIC_FIELDS = (
    "revision", "spec_revision", "spec_digest", "source", "provider", "model", "state",
    "confirmed_by", "confirmed_at", "digest", "created",
)  # fmt: skip


def redaction_values(root):
    """Every registered secret value, or 409 when the OS store cannot return one of them.

    A value that cannot be read is missing from the list, so it would not be masked.
    """
    try:
        # The list that was checked is always part of the answer (project and shared values),
        # so a later read can only add to it, never drop one.
        checked = require_readable(root)
    except SecretsUnreadable:
        raise StudioError(UNREADABLE, 409) from None
    return tuple(set(checked) | set(registered_secrets(root)))


def preview_key(input_digest, provider, model, effort):
    """One hash of what the user saw before starting: the exact input and the model it goes to.

    The page sends it back instead of the values, so a value shown masked still matches.
    """
    return digest({"input_digest": input_digest, "provider": provider, "model": model, "effort": effort})


def public(row):
    """A revision without its text: what lists and status responses may carry."""
    return {key: row[key] for key in PUBLIC_FIELDS} if row else None


def package_sources(root, imported, names):
    """The handoff's spec revision and the current revision of ``names``, in one read-only read.

    Nothing is created or changed: no Studio DB means the spec cannot be found (409), a Studio
    DB from before the drafts table reads as no drafts.
    """
    db = open_read_only(root)
    if db is None:
        raise StudioError("이 인계의 기획 버전을 이 작업 공간의 Studio에서 찾을 수 없습니다.", 409)
    with contextlib.closing(db):
        db.execute("BEGIN")
        spec = _spec_for(db, imported)
        has_table = db.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='deliverable_documents'"
        ).fetchone()
        drafts = {name: _current(db, imported, name) for name in names} if has_table else {}
        return spec, {name: row for name, row in drafts.items() if row}, time.time()


def workspace_facts(root, import_id):
    """The handoff row and the facts DevRoster adds from the development records, in one read.

    Delivered = tasks of the handoff's plan in state ``completed``. Gates and repositories come
    from those tasks' approved snapshots (what actually ran), not from today's settings.
    """
    if not isinstance(import_id, str) or not IMPORT_ID.fullmatch(import_id):
        raise StudioError("인계 ID를 확인해주세요.")
    path = workspace_locations(root).state_db
    if not path.is_file():
        raise StudioError("이 작업 공간에 개발 기록이 없습니다.", 404)
    db = Database(path, read_only=True)
    with contextlib.closing(db.connect()) as conn:
        conn.execute("BEGIN")
        row = conn.execute("SELECT * FROM handoff_imports WHERE id=?", (import_id,)).fetchone()
        if row is None:
            raise StudioError("인계를 찾을 수 없습니다.", 404)
        imported = dict(row)
        tasks, gates, repositories = [], {}, set()
        for task in conn.execute(
            "SELECT title,snapshot_id FROM tasks WHERE plan_id=? AND state='completed' ORDER BY rowid",
            (imported.get("plan_id"),),
        ).fetchall():
            tasks.append(task["title"])
            snapshot = (
                conn.execute("SELECT resolved_json FROM input_snapshots WHERE id=?", (task["snapshot_id"],)).fetchone()
                if task["snapshot_id"]
                else None
            )
            resolved = json.loads(snapshot["resolved_json"]) if snapshot else {}
            repositories.update(str(k) for k in (resolved.get("repositories") or {}))
            for command in (resolved.get("verification") or {}).get("commands") or []:
                # The whole tuple: the same name may run elsewhere or at another level.
                key = (
                    str(command.get("name", "")),
                    str(command.get("repository", "")),
                    te.level_of(command),
                    command.get("required", True) is not False,
                )
                gates[key] = gates.get(key, 0) + 1
    try:
        entries = load_entries(root)
        environment_keys = sorted(set(entries["values"]) | set(entries["vault"]))
    except (DomainError, OSError, ValueError):
        environment_keys = []  # Key names only; an unreadable file adds none.
    return imported, {
        "tasks": tasks,
        "gates": [
            {"name": n, "repository": r, "level": lv, "required": q, "tasks": c}
            for (n, r, lv, q), c in sorted(gates.items())
        ],
        "repositories": sorted(repositories),
        "environment_keys": environment_keys,
    }


def _spec_for(db, imported):
    """The spec revision the handoff was made from (by digest, not the project's current one)."""
    found = db.execute(
        "SELECT revision FROM specs WHERE project_id=? AND digest=? ORDER BY revision DESC LIMIT 1",
        (imported["source_studio_id"], imported["spec_digest"]),
    ).fetchone()
    if found is None:
        raise StudioError("이 인계의 기획 버전을 이 작업 공간의 Studio에서 찾을 수 없습니다.", 409)
    return read_revision(db, "specs", imported["source_studio_id"], found[0])


def _tables(db):
    if db is None:
        return set()
    return {r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}


def _current(db, imported, name):
    row = db.execute(
        "SELECT * FROM deliverable_documents WHERE project_id=? AND import_id=? AND name=? ORDER BY revision DESC LIMIT 1",
        (imported["source_studio_id"], imported["id"], name),
    ).fetchone()
    return dict(row, checks=json.loads(row["checks"])) if row else None


def _event(db, project_id, kind, payload):
    # No version bump: drafts are not part of the spec the handoff digest covers.
    db.execute(
        "INSERT INTO events(project_id,kind,payload,created) VALUES(?,?,?,?)",
        (project_id, kind, serialize(payload), time.time()),
    )


class DeliverableDrafts:
    """Drafts of one workspace. ``ai_settings=False`` skips project AI settings (tests)."""

    def __init__(self, root, generator=generation.cli_generate, ai_settings=True):
        self.root = configuration_root(Path(root))
        self.generator, self.ai_settings = generator, ai_settings
        self.owned: set[str] = set()
        self.lock = threading.Lock()
        self._store: StudioStore | None = None

    @property
    def store(self) -> StudioStore:
        """The writable Studio store, opened (and its schema applied) on the first write only.

        Reading (status, view, revisions, preview) uses a read-only connection, so opening the
        page never creates, migrates or recovers anything.
        """
        with self.lock:
            if self._store is None:
                self._store = StudioStore(self.root)
                created = True
            else:
                created = False
        if created:
            self.recover()
        return self._store

    @contextlib.contextmanager
    def _reading(self):
        """A read-only Studio connection in one read transaction (None when there is no Studio DB)."""
        db = open_read_only(self.root)
        if db is None:
            yield None
            return
        with contextlib.closing(db):
            db.execute("BEGIN")
            yield db

    # Input -----------------------------------------------------------------

    def _input(self, db, import_id, name):
        rules.require_name(name)
        imported, facts = workspace_facts(self.root, import_id)
        if db is None:
            raise StudioError("이 인계의 기획 버전을 이 작업 공간의 Studio에서 찾을 수 없습니다.", 409)
        project = db.execute("SELECT title FROM projects WHERE id=?", (imported["source_studio_id"],)).fetchone()
        if project is None:
            raise StudioError("프로젝트를 찾을 수 없습니다.", 404)
        spec = _spec_for(db, imported)
        language = None
        if self.ai_settings:
            language = generation.project_guidance(self.root, "specs").get("language")
        value = rules.ai_input(name, project["title"], spec["payload"], facts, language)
        # A value the OS store cannot return would be missing here and reach the model as is.
        secrets = redaction_values(self.root)
        # Masked on the original first, every spelling found at once (T-27 2/2): masking a part of
        # a registered value first (e.g. a client id inside a JSON credential) would hide the
        # whole value from any later search.
        value = redact(outbound_strings(value, secrets), secrets)
        return imported, spec, redact(outbound_strings(facts, secrets), secrets), value, digest(value)

    def _runner(self, provider=None, model=None, effort=None, import_id=None):
        from agent_dev.domain.model_routing import select_model

        ai = None
        if self.ai_settings:
            from agent_dev.adapters import workspace_trust
            from agent_dev.adapters.preparation import require_ai
            from agent_dev.adapters.project_setup import ai_defaults

            workspace_trust.require(self.root, "AI 생성")
            require_ai(self.root)
            ai = ai_defaults(self.root)
        # D-32: an untrusted execution project skips Codex (a chosen Codex is refused).
        trust = repository_trust.handoff_trust_scope(self.root, workspace_facts(self.root, import_id)[0])
        provider = repository_trust.trusted_provider(ai, provider, trust) or generation.raise_studio(
            repository_trust.REFUSED, 409
        )
        config = generation.runner_config(self.root if self.ai_settings else None, ai, provider, model, effort)
        selection = select_model(config, {"title": "Studio deliverable", "scope": []}, "studio-deliverable")
        selection["provider"] = provider
        config.update(model=selection["model"], effort=selection["effort"], routing={"mode": "fixed"})
        return provider, selection, config

    # Reading ---------------------------------------------------------------

    def status(self, import_id):
        """Per draft: the current revision (or None), its last job, and whether its input changed.

        Read-only. Saved drafts are always listed. A job whose session ended is shown as
        interrupted (the next write records it). When today's input cannot be built (a value the
        OS store cannot return, the handoff's spec missing), ``input_changed`` is None with the reason.
        """
        imported, _facts = workspace_facts(self.root, import_id)
        rows = []
        with self._reading() as db:
            tables = _tables(db)
            for name in rules.NAMES:
                current = _current(db, imported, name) if "deliverable_documents" in tables else None
                job = None
                if db is not None and "deliverable_jobs" in tables:
                    found = db.execute(
                        "SELECT j.id,j.state,j.message,j.provider,j.model,j.created,l.expires_at FROM deliverable_jobs j "
                        "LEFT JOIN leases l ON l.resource='deliverable:'||j.id "
                        "WHERE j.project_id=? AND j.import_id=? AND j.name=? ORDER BY j.created DESC,j.rowid DESC LIMIT 1",
                        (imported["source_studio_id"], import_id, name),
                    ).fetchone()
                    if found:
                        job = dict(found)
                        expires = job.pop("expires_at")
                        if job["state"] in {"queued", "running"} and (expires is None or expires < time.time()):
                            job.update(state="failed", message=INTERRUPTED)
                changed, reason = None, ""
                try:
                    today = self._input(db, import_id, name)[4]
                    changed = bool(current) and current["input_digest"] != today
                except StudioError as exc:
                    reason = str(exc)
                rows.append(
                    {"name": name, "current": current, "input_changed": changed, "input_problem": reason, "job": job}
                )
        return rows

    def revisions(self, import_id, name):
        rules.require_name(name)
        imported, _facts = workspace_facts(self.root, import_id)
        with self._reading() as db:
            if db is None or "deliverable_documents" not in _tables(db):
                return []
            return [
                dict(r, checks=json.loads(r["checks"]))
                for r in db.execute(
                    "SELECT * FROM deliverable_documents WHERE project_id=? AND import_id=? AND name=? ORDER BY revision DESC",
                    (imported["source_studio_id"], import_id, name),
                )
            ]

    def view(self, import_id, name):
        """The current revision to read or edit, masked with today's registered values.

        ``masked`` says the stored text holds a value registered after it was saved; such a
        revision cannot be confirmed until the masked text is saved as a new revision.
        """
        rules.require_name(name)
        secrets = redaction_values(self.root)
        imported, _facts = workspace_facts(self.root, import_id)
        with self._reading() as db:
            if db is None or "deliverable_documents" not in _tables(db):
                return {"name": name, "current": None, "revisions": []}
            current = _current(db, imported, name)
            history = [
                public(dict(r))
                for r in db.execute(
                    "SELECT * FROM deliverable_documents WHERE project_id=? AND import_id=? AND name=? ORDER BY revision DESC",
                    (imported["source_studio_id"], import_id, name),
                )
            ]
        if current is None:
            return {"name": name, "current": None, "revisions": []}
        stored = {"content": current["content"], "checks": current["checks"]}
        shown = redact(stored, secrets)
        return {
            "name": name,
            "current": {**{key: current[key] for key in PUBLIC_FIELDS}, "content": shown["content"], "checks": shown["checks"]},
            "masked": shown != stored,
            "revisions": history,
        }

    def preview(self, import_id, name, provider=None, model=None, effort=None):
        """What a generation would send and to which model, without calling it."""
        provider, selection, _config = self._runner(provider, model, effort, import_id)
        with self._reading() as db:
            _imported, spec, _facts, value, input_digest = self._input(db, import_id, name)
            estimate = self._estimate(db) if db is not None else None
        return {
            "name": name,
            "provider": provider,
            "model": selection["model"],
            "effort": selection["effort"],
            "spec_revision": spec["revision"],
            "input": value,
            "input_characters": len(serialize(value)),
            "input_digest": input_digest,
            "preview_key": preview_key(input_digest, provider, selection["model"], selection["effort"]),
            "estimate_seconds": estimate,
        }

    @staticmethod
    def _estimate(db, recent=5):
        started, durations = {}, []
        for kind, payload, created in db.execute(
            "SELECT kind,payload,created FROM events WHERE kind IN('deliverable.queued','deliverable.completed') ORDER BY id"
        ):
            job = json.loads(payload or "{}").get("id")
            if kind == "deliverable.queued":
                started[job] = created
            elif job in started:
                durations.append(created - started.pop(job))
        latest = sorted(durations[-recent:])
        return round(latest[len(latest) // 2]) if latest else None

    # Writing ---------------------------------------------------------------

    def save(self, import_id, name, expected_revision, content, checks=()):
        """A user edit: a new draft revision of the current one."""
        rules.require_name(name)
        value = rules.checked(content, list(checks))
        imported, _facts = workspace_facts(self.root, import_id)
        value = redact(value, redaction_values(self.root))
        with self.store.transaction() as db:
            self.store.project(db, imported["source_studio_id"], idle=False)
            current = _current(db, imported, name)
            if current is None:
                raise StudioError("먼저 초안을 만들어주세요.", 409)
            if type(expected_revision) is not int or current["revision"] != expected_revision:
                raise StudioError("다른 변경이 저장되었습니다. 새로 불러온 뒤 다시 시도해주세요.", 409)
            revision = self._insert(db, imported, name, current, value, "user", "", "", current["input_digest"])
            _event(db, imported["source_studio_id"], "deliverable.saved", {"import": import_id, "name": name, "revision": revision})
        return revision

    def confirm(self, import_id, name, revision, content_digest, actor="local-user"):
        """Mark the current revision confirmed (the one the user read: same revision and digest)."""
        rules.require_name(name)
        imported, _facts = workspace_facts(self.root, import_id)
        with self.store.transaction() as db:
            self.store.project(db, imported["source_studio_id"], idle=False)
            current = _current(db, imported, name)
            if current is None or current["revision"] != revision or current["digest"] != content_digest:
                raise StudioError("다른 변경이 저장되었습니다. 새로 불러온 뒤 다시 확정해주세요.", 409)
            if current["state"] == "confirmed":
                raise StudioError("이미 확정한 버전입니다.", 409)
            stored = {"content": current["content"], "checks": current["checks"]}
            if redact(stored, redaction_values(self.root)) != stored:
                raise StudioError(MASKED, 409)
            db.execute(
                "UPDATE deliverable_documents SET state='confirmed',confirmed_by=?,confirmed_at=? "
                "WHERE project_id=? AND import_id=? AND name=? AND revision=?",
                (str(actor)[:100], time.time(), imported["source_studio_id"], import_id, name, revision),
            )
            # A generation queued before this would otherwise put an unconfirmed draft on top.
            for job in db.execute(
                "SELECT id FROM deliverable_jobs WHERE project_id=? AND import_id=? AND name=? AND state IN('queued','running')",
                (imported["source_studio_id"], import_id, name),
            ).fetchall():
                self._finish(db, job["id"], "failed", CONFIRMED)
            _event(db, imported["source_studio_id"], "deliverable.confirmed", {"import": import_id, "name": name, "revision": revision})

    def _insert(self, db, imported, name, base, value, source, provider, model, input_digest, spec=None):
        revision = (base["revision"] if base else 0) + 1
        spec = spec or base
        db.execute(
            "INSERT INTO deliverable_documents(project_id,import_id,name,revision,spec_revision,spec_digest,"
            "input_digest,content,checks,source,provider,model,state,digest,created) "
            "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,'draft',?,?)",
            (
                imported["source_studio_id"], imported["id"], name, revision,
                spec["spec_revision"], spec["spec_digest"], input_digest,
                value["content"], serialize(value["checks"]), source, provider, str(model)[:200],
                digest(value), time.time(),
            ),
        )  # fmt: skip
        return revision

    # Wording carry (T-22 2/2) -----------------------------------------------

    def _carry_plan(self, db, import_id):
        """What carrying the previous import's drafts with the change's wording would write.

        Only for an import made by an applied wording change. Per document: the nearest earlier
        import that has it, and the text after the same find→replace steps under the spec
        document rules. Nothing is written.
        """
        record = change_for_target(self.root, import_id)
        if record is None:
            raise StudioError("문구 수정으로 만든 인계에서만 이전 납품 문서를 이어받을 수 있습니다.", 409)
        imported, facts = workspace_facts(self.root, import_id)
        if db is None:
            raise StudioError("이 인계의 기획 버전을 이 작업 공간의 Studio에서 찾을 수 없습니다.", 409)
        tables = _tables(db)
        gates = rules.gate_table(facts.get("gates", []))
        waiting = _plan_waiting(self.root, imported)
        spec = _spec_for(db, imported)
        secrets = redaction_values(self.root)
        items = []
        for name in rules.NAMES:
            item = {"name": name, "state": "none", "source_import": None, "source_revision": None, "source_digest": None,
                    "count": 0, "samples": [], "note": ""}  # fmt: skip
            if "deliverable_documents" in tables and _current(db, imported, name):
                item.update(state="exists", note="이 인계에 이미 문서가 있습니다.")
            elif "deliverable_jobs" in tables and db.execute(
                "SELECT 1 FROM deliverable_jobs WHERE project_id=? AND import_id=? AND name=? AND state IN('queued','running')",
                (imported["source_studio_id"], import_id, name),
            ).fetchone():
                item.update(state="busy", note="이 문서를 만드는 중입니다.")
            elif "deliverable_documents" in tables:
                found = next(
                    ((earlier, row) for earlier, row in ((e, _current(db, e, name)) for e in record["earlier"]) if row),
                    None,
                )
                if found is None:
                    item["note"] = "이전 인계에 이 문서가 없습니다."
                elif name == rules.TEST_PLAN and waiting:
                    # Its gate table lists the verification of completed tasks: carried now it
                    # would be confirmed with an incomplete table.
                    item.update(state="waiting", note=waiting)
                else:
                    earlier, source = found
                    # Every wording step since the import the draft was written for, in order.
                    content, count, samples, note, ok = _carried(
                        name, source["content"], earlier["steps"], record["known_ids"], gates
                    )
                    item.update(
                        source_import=source["import_id"], source_revision=source["revision"],
                        source_digest=source["digest"], count=count, samples=samples, note=note,
                    )  # fmt: skip
                    if ok:
                        item.update(state="carry", value=redact({"content": content, "checks": source["checks"]}, secrets))
                    else:
                        item["state"] = "refused"
            items.append(item)
        key = digest(
            {
                "import": import_id,
                "spec": [spec["revision"], spec["digest"]],
                "items": [{k: i.get(k) for k in ("name", "state", "source_import", "source_revision", "source_digest", "value")} for i in items],
            }
        )
        return imported, spec, items, key

    def carry_preview(self, import_id):
        """Read-only preview of ``carry_apply``; ``digest`` binds the apply to what was shown."""
        with self._reading() as db:
            _imported, _spec, items, key = self._carry_plan(db, import_id)
        return {"items": [{k: v for k, v in i.items() if k != "value"} for i in items], "digest": key}

    def carry_apply(self, import_id, preview_digest):
        """Write the previewed carries as draft revisions (confirmed later as usual). No AI."""
        with self.store.transaction() as db:
            imported, spec, items, key = self._carry_plan(db, import_id)
            if key != preview_digest:
                raise StudioError("미리보기 이후 문서나 인계가 바뀌었습니다. 다시 미리보기 해주세요.", 409)
            self.store.project(db, imported["source_studio_id"], idle=False)
            written = []
            for item in items:
                if item["state"] != "carry":
                    continue
                today = self._input(db, import_id, item["name"])[4]
                self._insert(
                    db, imported, item["name"], None, item["value"], "user", "wording", "", today,
                    spec={"spec_revision": spec["revision"], "spec_digest": spec["digest"]},
                )  # fmt: skip
                written.append(item["name"])
            if not written:
                raise StudioError("이어받을 문서가 없습니다.", 409)
            _event(db, imported["source_studio_id"], "deliverable.carried", {"import": import_id, "names": written})
        return written

    # Generation ------------------------------------------------------------

    def start(self, import_id, name, provider=None, model=None, effort=None, expected=None):
        """Queue one draft generation. The current revision now is the baseline it must still match.

        ``expected`` is the ``preview_key`` the user saw; when today's input or model gives
        another key, nothing is queued and nothing is sent.
        """
        provider, selection, config = self._runner(provider, model, effort, import_id)
        policy = generation.price_policy(self.root) if self.ai_settings else None
        if self.root:
            try:
                studio_gate(self.root)()  # nothing is queued once today's cap is reached (T-72)
            except DailyCapReached as exc:
                raise StudioError(str(exc), 409) from None
        self.recover()  # A job whose session ended no longer holds a slot.
        job_id = new_id("DLV-")
        with self.store.transaction() as db:
            imported, spec, facts, value, input_digest = self._input(db, import_id, name)
            project_id = imported["source_studio_id"]
            if expected is not None and expected != preview_key(
                input_digest, provider, selection["model"], selection["effort"]
            ):
                raise StudioError(CHANGED, 409)
            if live_jobs(db) >= 2:
                raise StudioError("다른 생성 작업이 진행 중입니다. 잠시 후 다시 시도해주세요.", 409)
            if db.execute(
                "SELECT 1 FROM deliverable_jobs WHERE project_id=? AND import_id=? AND name=? AND state IN('queued','running')",
                (project_id, import_id, name),
            ).fetchone():
                raise StudioError("이 문서를 이미 생성하고 있습니다.", 409)
            current = _current(db, imported, name)
            db.execute(
                "INSERT INTO deliverable_jobs VALUES(?,?,?,?,'queued',?,?,?,'',?)",
                (job_id, project_id, import_id, name, current["revision"] if current else 0, provider, selection["model"], time.time()),
            )
            db.execute("INSERT INTO leases VALUES(?,?,1,?)", ("deliverable:" + job_id, job_id, time.time() + 45))
            _event(db, project_id, "deliverable.queued", {"id": job_id, "import": import_id, "name": name, "selection": selection})
        with self.lock:
            self.owned.add(job_id)
        data = {
            "imported": imported,
            "name": name,
            "input": value,
            "input_digest": input_digest,
            "facts": facts,
            "spec": {"spec_revision": spec["revision"], "spec_digest": spec["digest"]},
        }
        threading.Thread(
            target=self._run, args=(job_id, data, provider, selection["model"], config, policy), daemon=True
        ).start()
        return job_id

    def cancel(self, import_id, job_id):
        imported, _facts = workspace_facts(self.root, import_id)
        with self.store.transaction() as db:
            changed = db.execute(
                "UPDATE deliverable_jobs SET state='failed',message=? WHERE id=? AND import_id=? AND state IN('queued','running')",
                ("사용자가 생성을 중단했습니다.", job_id, import_id),
            ).rowcount
            if not changed:
                raise StudioError("실행 중인 생성 작업을 찾을 수 없습니다.", 404)
            db.execute("UPDATE leases SET expires_at=0 WHERE resource=?", ("deliverable:" + job_id,))
            _event(db, imported["source_studio_id"], "deliverable.cancelled", {"id": job_id})

    def recover(self):
        """Jobs whose session ended (lease expired) are failed, like Studio jobs."""
        with self.store.transaction() as db:
            for job in db.execute(
                "SELECT j.* FROM deliverable_jobs j LEFT JOIN leases l ON l.resource='deliverable:'||j.id "
                "WHERE j.state IN('queued','running') AND (l.expires_at IS NULL OR l.expires_at<?)",
                (time.time(),),
            ).fetchall():
                db.execute(
                    "UPDATE deliverable_jobs SET state='failed',message=? WHERE id=?",
                    (INTERRUPTED, job["id"]),
                )
                _event(db, job["project_id"], "deliverable.interrupted", {"id": job["id"]})

    def close(self):
        with self.lock:
            jobs = list(self.owned)
            opened = self._store is not None
        if not opened:
            return  # Nothing was written, so no job of this instance holds a lease.
        with self.store.transaction() as db:
            for job_id in jobs:
                db.execute("UPDATE leases SET expires_at=0 WHERE resource=?", ("deliverable:" + job_id,))
        self.recover()

    def _heartbeat(self, job_id, stop):
        while not stop.wait(10):
            with self.store.transaction() as db:
                db.execute(
                    "UPDATE leases SET expires_at=? WHERE resource=? AND EXISTS("
                    "SELECT 1 FROM deliverable_jobs WHERE id=? AND state IN('queued','running'))",
                    (time.time() + 45, "deliverable:" + job_id, job_id),
                )

    def _finish(self, db, job_id, state, message):
        db.execute("UPDATE deliverable_jobs SET state=?,message=? WHERE id=?", (state, message, job_id))
        db.execute("UPDATE leases SET expires_at=0 WHERE resource=?", ("deliverable:" + job_id,))

    def _run(self, job_id, data, provider, model, config, policy):
        imported, name = data["imported"], data["name"]
        project_id = imported["source_studio_id"]
        stop = threading.Event()
        threading.Thread(target=self._heartbeat, args=(job_id, stop), daemon=True).start()
        try:
            with self.store.transaction() as db:
                if not db.execute(
                    "UPDATE deliverable_jobs SET state='running' WHERE id=? AND state='queued'", (job_id,)
                ).rowcount:
                    return
            workspace = self.store.directory / "jobs" / job_id
            workspace.mkdir(parents=True, mode=0o700)
            workspace.chmod(0o700)
            grant = {
                "db": str(self.store.path),
                "resource": "deliverable:" + job_id,
                "holder": job_id,
                "token": 1,
                "runner_config": config,
                # D-32: decided again right before each request (the execution project's mark)
                "trust_scope": repository_trust.handoff_trust_scope(self.root, imported),
            }
            # T-27 2/2: the input was masked when it was built; masked again right before it is sent
            # with the boundary list, which also finds values written in their JSON-escaped form.
            # Read again before every request: a value registered after the first answer is masked
            # in the retry; what was masked before stays masked.
            first: tuple = ()
            output = None
            for _attempt in range(2):  # One retry on an answer of the wrong shape, like spec documents.
                if self.root:
                    from agent_dev.adapters.secrets import boundary

                    first = tuple({*first, *boundary(self.root, generation.credential_values(config))})
                sent = outbound_strings(data["input"], first)
                started, reports = time.monotonic(), []

                def report(used_provider, used_model, usage, reports=reports, *, detail=None, failed=False):
                    reports.append((used_provider, used_model, usage, detail, failed))

                try:
                    if self.root:
                        studio_gate(self.root)()  # today's cap reached: DailyCapReached, no call (T-72)
                    answer = self.generator(
                        "deliverable", sent, provider, model, workspace, dict(grant, usage_sink=report)
                    )
                    output = rules.validate_output(answer)
                    break
                except StudioError:
                    continue
                finally:
                    generation.record_usage(
                        self.store, job_id, project_id, "deliverable:" + name, reports,
                        time.monotonic() - started, policy, generation.masking_values(self.root), config,
                    )  # fmt: skip
            if output is None:
                raise StudioError("납품 문서 초안 형식이 잘못되었습니다.")
            output = rules.compose(name, output, data["facts"])
            output = redact(output, (*registered_secrets(self.root), *generation.credential_values(config)))
            output = rules.checked(output["content"], output["checks"])
            with self.store.transaction() as db:
                job = db.execute("SELECT * FROM deliverable_jobs WHERE id=?", (job_id,)).fetchone()
                lease = db.execute(
                    "SELECT expires_at FROM leases WHERE resource=?", ("deliverable:" + job_id,)
                ).fetchone()
                if job["state"] != "running":
                    return  # Cancelled or stopped by a confirmation: the text is dropped.
                if not lease or lease[0] <= time.time():
                    self._finish(db, job_id, "failed", INTERRUPTED)
                    _event(db, project_id, "deliverable.interrupted", {"id": job_id})
                    return
                current = _current(db, imported, name)
                if (current["revision"] if current else 0) != job["baseline"]:
                    self._finish(db, job_id, "failed", CONFLICT)
                    _event(db, project_id, "deliverable.failed", {"id": job_id, "message": CONFLICT, "cause": "conflict"})
                    return
                base = dict(data["spec"], revision=current["revision"] if current else 0)
                revision = self._insert(db, imported, name, base, output, "ai", provider, model, data["input_digest"])
                self._finish(db, job_id, "done", "초안을 만들었습니다. 내용을 검토한 뒤 확정해주세요.")
                _event(db, project_id, "deliverable.completed", {"id": job_id, "name": name, "revision": revision})
        except Exception as exc:  # noqa: BLE001 -- The public status never includes raw provider output.
            message = generation.failure_message(exc, generation.uses_shared_ai(self.root if self.ai_settings else None))
            with self.store.transaction() as db:
                changed = db.execute(
                    "UPDATE deliverable_jobs SET state='failed',message=? WHERE id=? AND state IN('queued','running')",
                    (message, job_id),
                ).rowcount
                db.execute("UPDATE leases SET expires_at=0 WHERE resource=?", ("deliverable:" + job_id,))
                if changed:
                    _event(db, project_id, "deliverable.failed", {"id": job_id, "message": message, "cause": type(exc).__name__})
        finally:
            stop.set()
            with self.lock:
                self.owned.discard(job_id)


GATE_HEADING, _, GATE_LEAD, _, GATE_EMPTY = rules.gate_table([]).split("\n")[:5]
_GATE_LINE = re.compile(rf"^{re.escape(GATE_HEADING)}[ \t]*\r?$", re.MULTILINE)


def _plan_waiting(root, imported):
    """Why the import's plan is not finished yet ("" when every task is completed or cancelled)."""
    db = Database(workspace_locations(root).state_db, read_only=True)
    with contextlib.closing(db.connect()) as conn:
        plan = conn.execute("SELECT state FROM task_plans WHERE id=?", (imported.get("plan_id"),)).fetchone()
        if plan is None or plan["state"] != "approved":
            return "새 계획을 승인하고 작업이 모두 끝난 뒤 이어받을 수 있습니다."
        open_tasks = conn.execute(
            "SELECT COUNT(*) FROM tasks WHERE plan_id=? AND state NOT IN('completed','cancelled')",
            (imported.get("plan_id"),),
        ).fetchone()[0]
    return f"새 계획의 작업 {open_tasks}개가 끝난 뒤 이어받을 수 있습니다." if open_tasks else ""


def _gate_block(content):
    """``(start, end)`` of the code-built gate block in a test plan, ``(start, None)`` when the
    heading is there but no block is in the shape ``gate_table`` writes, or None.

    The heading must be a whole line outside code fences; the first heading followed by the
    exact block wins.
    """
    first = None
    for match in _GATE_LINE.finditer(content):
        start = match.start()
        if sum(1 for line in content[:start].split("\n") if line.startswith(("```", "~~~"))) % 2:
            continue  # inside a fence
        first = start if first is None else first
        lines = content[start:].split("\n")
        if len(lines) < 5 or lines[0] != GATE_HEADING or lines[1:4] != ["", GATE_LEAD, ""]:
            continue
        index = 4
        if lines[index] == GATE_EMPTY:
            index += 1
        else:
            while index < len(lines) and lines[index].startswith("|"):
                index += 1
            if index == 4:
                continue
        if index < len(lines) and lines[index] == "":
            index += 1
        return start, start + len("\n".join(lines[:index])) + (1 if index < len(lines) else 0)
    return None if first is None else (first, None)


def _carried(name, content, steps, ids, gates):
    """``(text, count, samples, note, ok)`` of one draft after the wording steps.

    The data-migration draft is built from the API·DB·code documents a wording edit never
    changes, so it is copied as is. In the test plan only the code-built gate block is written
    again from the new import's records (``gates``), wherever it sits; text around it gets the
    wording like the rest. A gate section in another shape is kept as it was. A document the
    rules refuse is not carried (``ok`` False) and the reason is in ``note``.
    """
    if name == rules.DATA_MIGRATION:
        return content, 0, [], "API·DB·코드 값 문서로 만든 문서라 그대로 옮깁니다. 확인한 뒤 확정해주세요.", True
    parts, kept, rebuilt = [content], None, False
    block = _gate_block(content) if name == rules.TEST_PLAN else None
    if block is not None:
        start, end = block
        if end is None:
            end = content.find("\n## ", start + len(GATE_HEADING))
            end = len(content) if end < 0 else end + 1
            kept = content[start:end]
        else:
            rebuilt = True
        parts = [content[:start], None, content[end:]]
    total, samples, out = 0, [], []
    try:
        for part in parts:
            if part is None:
                out.append(gates if rebuilt else kept)
                continue
            for step in steps:
                part, count, more, _skipped = wording.document(name, part, wording.pairs(step["pairs"]), ids)
                total += count
                samples += more
            out.append(part)
    except StudioError as error:
        return content, 0, [], f"이어받지 않습니다: {error} 새로 생성하거나 직접 고쳐주세요.", False
    note = "" if total else "바뀌는 곳이 없어 그대로 옮깁니다."
    if rebuilt:
        note = (note + " 검증 명령 표는 이 인계의 개발 기록으로 다시 작성했습니다.").strip()
    elif kept is not None:
        note = (note + " 검증 명령 절의 형식이 달라 그 절은 그대로 옮겼습니다. 확인해주세요.").strip()
    return "".join(out), total, samples[:20], note, True
