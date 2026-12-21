"""Studio-owned SQLite state. Canonical execution state and user documents stay separate."""

import contextlib
import json
import sqlite3
import time
from pathlib import Path

from agent_dev.adapters import honeytoken_checks
from agent_dev.domain.honeytoken import STUDIO_SAVE
from agent_dev.domain.studio import StudioError, current_names, serialize

SCHEMA = """
CREATE TABLE IF NOT EXISTS projects(
 id TEXT PRIMARY KEY,title TEXT NOT NULL,brief TEXT NOT NULL,version INTEGER NOT NULL DEFAULT 1,
 spec_revision INTEGER NOT NULL DEFAULT 0,mock_revision INTEGER NOT NULL DEFAULT 0,created REAL NOT NULL);
CREATE TABLE IF NOT EXISTS specs(
 project_id TEXT REFERENCES projects(id),revision INTEGER,payload TEXT NOT NULL,source TEXT NOT NULL,
 digest TEXT NOT NULL,approved INTEGER NOT NULL DEFAULT 0,created REAL NOT NULL,
 PRIMARY KEY(project_id,revision));
CREATE TABLE IF NOT EXISTS mocks(
 project_id TEXT REFERENCES projects(id),revision INTEGER,spec_revision INTEGER NOT NULL,
 payload TEXT NOT NULL,digest TEXT NOT NULL,created REAL NOT NULL,PRIMARY KEY(project_id,revision),
 FOREIGN KEY(project_id,spec_revision) REFERENCES specs(project_id,revision));
CREATE TABLE IF NOT EXISTS comments(
 id TEXT PRIMARY KEY,project_id TEXT NOT NULL,mock_revision INTEGER NOT NULL,screen_id TEXT NOT NULL,
 element_id TEXT NOT NULL,body TEXT NOT NULL,state TEXT NOT NULL CHECK(state IN('open','resolved')),
 resolution TEXT NOT NULL DEFAULT '',orphaned INTEGER NOT NULL DEFAULT 0,origin_id TEXT,
 created REAL NOT NULL,FOREIGN KEY(project_id,mock_revision) REFERENCES mocks(project_id,revision));
CREATE INDEX IF NOT EXISTS comment_anchor ON comments(project_id,mock_revision,screen_id);
CREATE TABLE IF NOT EXISTS comment_kinds(
 comment_id TEXT PRIMARY KEY REFERENCES comments(id),kind TEXT NOT NULL CHECK(kind IN('change','note')));
CREATE TABLE IF NOT EXISTS approvals(
 project_id TEXT NOT NULL,mock_revision INTEGER NOT NULL,screen_id TEXT NOT NULL,digest TEXT NOT NULL,
 note TEXT NOT NULL,created REAL NOT NULL,PRIMARY KEY(project_id,mock_revision,screen_id),
 FOREIGN KEY(project_id,mock_revision) REFERENCES mocks(project_id,revision));
CREATE TABLE IF NOT EXISTS jobs(
 id TEXT PRIMARY KEY,project_id TEXT REFERENCES projects(id),kind TEXT NOT NULL,
 state TEXT NOT NULL CHECK(state IN('queued','running','done','failed')),version INTEGER NOT NULL,
 message TEXT NOT NULL DEFAULT '',created REAL NOT NULL);
CREATE UNIQUE INDEX IF NOT EXISTS one_live_job ON jobs(project_id) WHERE state IN('queued','running');
CREATE TABLE IF NOT EXISTS leases(resource TEXT PRIMARY KEY,holder TEXT,token INTEGER,expires_at REAL);
CREATE TABLE IF NOT EXISTS events(
 id INTEGER PRIMARY KEY,project_id TEXT REFERENCES projects(id),kind TEXT,payload TEXT,created REAL);
CREATE TABLE IF NOT EXISTS reviews(
 id TEXT PRIMARY KEY,project_id TEXT NOT NULL REFERENCES projects(id),spec_revision INTEGER NOT NULL,
 lenses TEXT NOT NULL,reviewers TEXT NOT NULL,calls INTEGER NOT NULL,failed INTEGER NOT NULL,created REAL NOT NULL);
CREATE TABLE IF NOT EXISTS findings(
 id TEXT PRIMARY KEY,review_id TEXT NOT NULL REFERENCES reviews(id),project_id TEXT NOT NULL REFERENCES projects(id),
 spec_revision INTEGER NOT NULL,lens TEXT NOT NULL,severity TEXT NOT NULL CHECK(severity IN('high','medium','low')),
 anchor_kind TEXT NOT NULL,anchor_id TEXT NOT NULL,title TEXT NOT NULL,detail TEXT NOT NULL,suggestion TEXT NOT NULL,
 reviewers TEXT NOT NULL,agreement INTEGER NOT NULL,
 state TEXT NOT NULL CHECK(state IN('open','accepted','rebutted','resolved')),note TEXT NOT NULL DEFAULT '',
 created REAL NOT NULL);
CREATE INDEX IF NOT EXISTS finding_project ON findings(project_id,state);
CREATE TABLE IF NOT EXISTS deliverable_documents(
 project_id TEXT NOT NULL REFERENCES projects(id),import_id TEXT NOT NULL,name TEXT NOT NULL,revision INTEGER NOT NULL,
 spec_revision INTEGER NOT NULL,spec_digest TEXT NOT NULL,input_digest TEXT NOT NULL,content TEXT NOT NULL,
 checks TEXT NOT NULL,source TEXT NOT NULL CHECK(source IN('ai','user')),provider TEXT NOT NULL,model TEXT NOT NULL,
 state TEXT NOT NULL CHECK(state IN('draft','confirmed')),confirmed_by TEXT NOT NULL DEFAULT '',confirmed_at REAL,
 digest TEXT NOT NULL,created REAL NOT NULL,PRIMARY KEY(project_id,import_id,name,revision));
CREATE TABLE IF NOT EXISTS deliverable_jobs(
 id TEXT PRIMARY KEY,project_id TEXT NOT NULL REFERENCES projects(id),import_id TEXT NOT NULL,name TEXT NOT NULL,
 state TEXT NOT NULL CHECK(state IN('queued','running','done','failed')),baseline INTEGER NOT NULL,
 provider TEXT NOT NULL,model TEXT NOT NULL,message TEXT NOT NULL DEFAULT '',created REAL NOT NULL);
CREATE UNIQUE INDEX IF NOT EXISTS one_live_deliverable_job ON deliverable_jobs(project_id,import_id,name)
 WHERE state IN('queued','running');
"""
# Delivery drafts (T-13) are not part of the spec: their jobs never use the ``jobs`` table or bump
# the project version, because a handoff's source digest includes that version.


def live_jobs(db):
    """AI generations running now in this Studio DB (spec, mock, review and delivery drafts)."""
    return sum(
        db.execute(f"SELECT COUNT(*) FROM {table} WHERE state IN('queued','running')").fetchone()[0]
        for table in ("jobs", "deliverable_jobs")
    )


def job_estimates(db, recent=5):
    """Median seconds of the latest completed generations per kind, for the progress bar.

    AI tools report no progress, so the screen compares elapsed time with past runs.
    """
    queued, durations = {}, {}
    for kind, payload, created in db.execute(
        "SELECT kind,payload,created FROM events WHERE kind IN('job.queued','job.completed') ORDER BY id"
    ):
        data = json.loads(payload or "{}")
        if kind == "job.queued":
            queued[data.get("id")] = (data.get("kind"), created)
        elif data.get("id") in queued:
            job_kind, started = queued.pop(data["id"])
            durations.setdefault(job_kind, []).append(created - started)
    estimates = {}
    for kind, values in durations.items():
        latest = sorted(values[-recent:])
        estimates[kind] = round(latest[len(latest) // 2])
    return estimates


def handoff_readiness(db, project_id, project, findings):
    """Source conditions for the screen (key, label, ok, detail)."""
    return [{key: item[key] for key in ("key", "label", "ok", "detail")} for item in handoff_conditions(db, project_id, project, findings)]


def handoff_conditions(db, project_id, project, findings):
    """Source conditions for a handoff of the current revisions (domain rule, raw rows as the
    registration reads them). Never raises for an unready project: each condition says why."""
    from agent_dev.domain.handoff_readiness import conditions

    def row(table, revision):
        found = db.execute(f"SELECT * FROM {table} WHERE project_id=? AND revision=?", (project_id, revision)).fetchone()
        return dict(found) if found else None

    spec = row("specs", project["spec_revision"]) if project.get("spec_revision") else None
    mock = row("mocks", project["mock_revision"]) if project.get("mock_revision") else None
    return conditions(
            project=project,
            latest_spec=db.execute("SELECT MAX(revision) FROM specs WHERE project_id=?", (project_id,)).fetchone()[0],
            latest_mock=db.execute("SELECT MAX(revision) FROM mocks WHERE project_id=?", (project_id,)).fetchone()[0],
            spec=spec, mock=mock,
            approvals=[dict(a) for a in db.execute("SELECT * FROM approvals WHERE project_id=? AND mock_revision=?", (project_id, project["mock_revision"]))] if mock else [],
            comments=comment_rows(db, project_id, project["mock_revision"]) if mock else [],
            running=bool(db.execute("SELECT 1 FROM jobs WHERE project_id=? AND state IN ('queued','running')", (project_id,)).fetchone()),
            findings=findings,
        )  # fmt: skip


def read_revision(db, table, project_id, revision):
    """One spec or mock revision, hash-checked; specs read with today's document names."""
    if table not in {"specs", "mocks"}:
        raise StudioError("잘못된 버전 종류입니다.")
    row = db.execute(
        f"SELECT * FROM {table} WHERE project_id=? AND revision=?", (project_id, revision)
    ).fetchone()
    if not row:
        raise StudioError("검토할 버전을 찾을 수 없습니다.", 404)
    item = dict(row)
    item["payload"] = json.loads(item["payload"])
    from agent_dev.domain.content import digest

    if digest(item["payload"]) != item["digest"]:
        raise StudioError(
            "저장된 검토 자료의 해시가 일치하지 않습니다. 백업과 저장소를 확인해주세요.", 409
        )
    if table == "specs":
        # Specs saved under earlier document names are read with today's names. The row and
        # its digest stay as saved: approvals and handoffs are bound to that digest.
        item["payload"] = current_names(item["payload"])
    return item


def open_read_only(root):
    """A read-only connection to the workspace's Studio DB, or None when there is none.

    Unlike ``StudioStore`` it never creates folders, changes permissions or runs the schema.
    """
    from agent_dev.adapters.workspace_locator import workspace_locations

    path = workspace_locations(Path(root).expanduser().resolve()).studio_db
    if path.is_symlink() or not path.is_file():
        return None
    db = sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, timeout=10)
    db.row_factory = sqlite3.Row
    if db.execute("PRAGMA user_version").fetchone()[0] != 1:
        db.close()
        raise StudioError("지원하지 않는 Studio DB 버전입니다.")
    db.execute("PRAGMA query_only=ON")
    return db


COMMENT_KINDS = ("change", "note")
# A comment without a kind row is a change request (every comment before T-17, D-05).
OPEN_CHANGE = (
    "state='open' AND NOT EXISTS(SELECT 1 FROM comment_kinds k WHERE k.comment_id=comments.id AND k.kind='note')"
)


def has_comment_kinds(db):
    """False for a Studio DB the current schema never ran on (read-only openers)."""
    return bool(db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='comment_kinds'").fetchone())


def open_change_filter(db):
    """SQL condition for comments that block approval and handoff: open change requests."""
    return OPEN_CHANGE if has_comment_kinds(db) else "state='open'"


def comment_rows(db, project_id, revision):
    """Comments of a mock revision, each with its ``kind`` ('change' when none was recorded)."""
    if has_comment_kinds(db):
        sql = (
            "SELECT c.*,COALESCE(k.kind,'change') AS kind FROM comments c "
            "LEFT JOIN comment_kinds k ON k.comment_id=c.id "
            "WHERE c.project_id=? AND c.mock_revision=? ORDER BY c.created,c.id"
        )
    else:
        sql = "SELECT *,'change' AS kind FROM comments WHERE project_id=? AND mock_revision=? ORDER BY created,id"
    return [dict(row) for row in db.execute(sql, (project_id, revision))]


class StudioStore:
    def __init__(self, root):
        from agent_dev.adapters.workspace_locator import workspace_locations

        root = Path(root).expanduser().resolve()
        locations = workspace_locations(root)
        self.directory = locations.studio_db.parent
        if self.directory.is_symlink():
            raise StudioError("Studio 상태 폴더에 심볼릭 링크를 사용할 수 없습니다.")
        self.directory.mkdir(parents=True, exist_ok=True)
        self.directory.chmod(0o700)
        if not self.directory.resolve().is_relative_to(locations.config_root):
            raise StudioError("Studio 상태 폴더가 프로젝트 밖에 있습니다.")
        self.path = locations.studio_db
        if self.path.is_symlink():
            raise StudioError("Studio DB에 심볼릭 링크를 사용할 수 없습니다.")
        with contextlib.closing(self.connect()) as db:
            db.execute("PRAGMA journal_mode=WAL")
            if db.execute("PRAGMA user_version").fetchone()[0] not in {0, 1}:
                raise StudioError("지원하지 않는 Studio DB 버전입니다.")
            db.executescript(SCHEMA)
            db.execute("PRAGMA user_version=1")
        self.path.chmod(0o600)

    def connect(self):
        db = sqlite3.connect(self.path, timeout=10)
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA foreign_keys=ON")
        return db

    @contextlib.contextmanager
    def snapshot(self):
        """A read-only WAL snapshot that takes no write lock (for long reads)."""
        db = self.connect()
        try:
            db.execute("BEGIN")
            yield db
        finally:
            db.rollback()
            db.close()

    @contextlib.contextmanager
    def transaction(self):
        db = self.connect()
        try:
            db.execute("BEGIN IMMEDIATE")
            yield db
            db.commit()
        except BaseException:
            db.rollback()
            raise
        finally:
            db.close()

    def project(self, db, project_id, expected=None, idle=True):
        project = db.execute("SELECT * FROM projects WHERE id=?", (project_id,)).fetchone()
        if not project:
            raise StudioError("프로젝트를 찾을 수 없습니다.", 404)
        if expected is not None and (type(expected) is not int or project["version"] != expected):
            raise StudioError("다른 변경이 저장되었습니다. 새로 불러온 뒤 다시 시도해주세요.", 409)
        if (
            idle
            and db.execute(
                "SELECT 1 FROM jobs WHERE project_id=? AND state IN('queued','running')",
                (project_id,),
            ).fetchone()
        ):
            raise StudioError("AI 생성 중입니다. 완료 후 변경해주세요.", 409)
        return dict(project)

    def comment_rows(self, db, project_id, revision):
        return comment_rows(db, project_id, revision)

    def open_change_filter(self, db):
        return open_change_filter(db)

    def bump(self, db, project_id, kind, payload):
        db.execute("UPDATE projects SET version=version+1 WHERE id=?", (project_id,))
        db.execute(
            "INSERT INTO events(project_id,kind,payload,created) VALUES(?,?,?,?)",
            (project_id, kind, serialize(payload), time.time()),
        )

    def revision(self, db, table, project_id, revision):
        return read_revision(db, table, project_id, revision)

    def handoff_conditions(self, db, project_id, project, findings):
        return handoff_conditions(db, project_id, project, findings)

    def insert_revision(self, db, table, project_id, payload, source):
        from agent_dev.domain.content import digest

        if table not in {"specs", "mocks"}:
            raise StudioError("잘못된 버전 종류입니다.")
        # Every spec and mock revision, written by a person or generated (a decoy value spelled
        # with escapes in an AI answer is decoded here): never stored with a decoy (T-143 D20).
        if honeytoken_checks.studio_input(payload):
            raise StudioError(STUDIO_SAVE, 409)
        number = db.execute(
            f"SELECT COALESCE(MAX(revision),0)+1 FROM {table} WHERE project_id=?", (project_id,)
        ).fetchone()[0]
        if table == "specs":
            db.execute(
                "INSERT INTO specs VALUES(?,?,?,?,?,0,?)",
                (project_id, number, serialize(payload), source, digest(payload), time.time()),
            )
            db.execute(
                "UPDATE projects SET spec_revision=?,mock_revision=0 WHERE id=?",
                (number, project_id),
            )
        elif table == "mocks":
            db.execute(
                "INSERT INTO mocks VALUES(?,?,?,?,?,?)",
                (project_id, number, source, serialize(payload), digest(payload), time.time()),
            )
            db.execute("UPDATE projects SET mock_revision=? WHERE id=?", (number, project_id))
        else:
            raise StudioError("잘못된 버전 종류입니다.")
        return number

    def detail(self, project_id, mock_revision=None, spec_revision=None):
        with contextlib.closing(self.connect()) as db:
            # Keep project revisions, job state and history in one WAL read snapshot.
            db.execute("BEGIN")
            project = self.project(db, project_id, idle=False)
            if spec_revision is not None and mock_revision is not None:
                raise StudioError("명세서와 목업 버전을 동시에 선택할 수 없습니다.")
            spec = (
                self.revision(db, "specs", project_id, project["spec_revision"])
                if project["spec_revision"]
                else None
            )
            revision = mock_revision if mock_revision is not None else project["mock_revision"]
            mock = self.revision(db, "mocks", project_id, revision) if revision else None
            if mock_revision is not None and mock:
                spec = self.revision(db, "specs", project_id, mock["spec_revision"])
            if spec_revision is not None:
                spec = self.revision(db, "specs", project_id, spec_revision)
                if mock and mock["spec_revision"] != spec_revision:
                    mock, revision = None, 0
            readonly = bool(
                (spec and spec["revision"] != project["spec_revision"])
                or (mock and mock["revision"] != project["mock_revision"])
            )
            comments = comment_rows(db, project_id, revision)
            approvals = [
                dict(row)
                for row in db.execute(
                    "SELECT * FROM approvals WHERE project_id=? AND mock_revision=?",
                    (project_id, revision),
                )
            ]
            jobs = [
                dict(row)
                for row in db.execute(
                    "SELECT * FROM jobs WHERE project_id=? ORDER BY created DESC LIMIT 5",
                    (project_id,),
                )
            ]
            estimates = job_estimates(db)
            spec_versions = [
                dict(row)
                for row in db.execute(
                    "SELECT revision,approved,created FROM specs WHERE project_id=? ORDER BY revision DESC",
                    (project_id,),
                )
            ]
            versions = [
                dict(row)
                for row in db.execute(
                    "SELECT revision,spec_revision,created FROM mocks WHERE project_id=? ORDER BY revision DESC",
                    (project_id,),
                )
            ]
            findings = [
                dict(row, reviewers=json.loads(row["reviewers"]))
                for row in db.execute(
                    "SELECT * FROM findings WHERE project_id=? ORDER BY "
                    "CASE state WHEN 'open' THEN 0 ELSE 1 END,"
                    "CASE severity WHEN 'high' THEN 0 WHEN 'medium' THEN 1 ELSE 2 END,agreement DESC,created",
                    (project_id,),
                )
            ]
            reviews = [
                dict(row, lenses=json.loads(row["lenses"]), reviewers=json.loads(row["reviewers"]))
                for row in db.execute(
                    "SELECT * FROM reviews WHERE project_id=? ORDER BY created DESC LIMIT 5", (project_id,)
                )
            ]
            # T-24 K15: handoff readiness of the current revisions, from this same snapshot.
            readiness = handoff_readiness(db, project_id, project, findings)
            events = [
                dict(row)
                for row in db.execute(
                    # Usage rows feed the usage dashboard, delivery drafts their own page.
                    "SELECT kind,payload,created FROM events WHERE project_id=? AND kind!='job.usage' "
                    "AND kind NOT LIKE 'deliverable.%' "
                    "ORDER BY id DESC LIMIT 30",
                    (project_id,),
                )
            ]
        return {
            "project": project,
            "readonly": readonly,
            "spec": spec,
            "mock": mock,
            "comments": comments,
            "approvals": approvals,
            "jobs": jobs,
            "job_estimates": estimates,
            "spec_versions": spec_versions,
            "mock_versions": versions,
            "events": events,
            "findings": findings,
            "reviews": reviews,
            "handoff_readiness": readiness,
        }

    def projects(self):
        with contextlib.closing(self.connect()) as db:
            return [
                dict(row)
                for row in db.execute(
                    "SELECT id,title,version,created FROM projects ORDER BY created DESC LIMIT 200"
                )
            ]
