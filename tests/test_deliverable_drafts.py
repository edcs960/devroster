"""AI drafts of four delivery documents, kept apart from the spec (T-13). No real AI is called."""

import json
import sqlite3
import time

import pytest
from test_delivery_report import run_with_level
from test_project_journey import prepared, workspace  # noqa: F401  (pytest fixture)

from agent_dev.adapters import deliverable_drafts, studio_handoff, traceability
from agent_dev.adapters.deliverable_drafts import CONFLICT, DeliverableDrafts, workspace_facts
from agent_dev.adapters.environment import environment_file
from agent_dev.adapters.studio_generation import prompt_for
from agent_dev.adapters.studio_store import StudioStore
from agent_dev.domain import deliverables as rules
from agent_dev.domain.content import digest
from agent_dev.domain.studio import StudioError

DOCUMENTS = {
    "엔티티관계모형기술서": "메모(id, 제목)",
    "데이터베이스설계서": "memo 테이블",
    "인터페이스설계서": "POST /memos",
    "테스트시나리오": "빈 제목 저장 시 오류",  # saved under the earlier name of 시험시나리오
    "비기능요구사항정의서": "응답 1초",
    "요구사항추적표": "REQ-001 → SCR-001",
    "사용자인터페이스설계서": "메모 목록 화면",
    "유스케이스명세서": "메모 저장",
    "권한정의서": "로그인 사용자만",
    "아키텍처설계서": "웹·API·DB",
    "코드공통코드정의서": "작성하지 않음",
}


def unreadable_db_password(root):
    from agent_dev.adapters.secrets import SecretsUnreadable

    raise SecretsUnreadable(["DB_PASSWORD"])


def with_documents(root, documents=DOCUMENTS, skipped=("코드공통코드정의서",)):
    """Give the fixture's approved spec real documents (digest and approval follow)."""
    store = StudioStore(root)
    with store.transaction() as db:
        row = db.execute("SELECT payload FROM specs WHERE project_id='STUDIO-001' AND revision=1").fetchone()
        payload = dict(json.loads(row[0]), documents=dict(documents), skipped_documents=list(skipped))
        spec_digest = digest(payload)
        db.execute(
            "UPDATE specs SET payload=?,digest=? WHERE project_id='STUDIO-001' AND revision=1",
            (json.dumps(payload, sort_keys=True), spec_digest),
        )
        mock = db.execute("SELECT digest FROM mocks WHERE project_id='STUDIO-001' AND revision=1").fetchone()[0]
        db.execute(
            "UPDATE approvals SET digest=? WHERE project_id='STUDIO-001'",
            (digest({"mock": mock, "spec": spec_digest, "screen": "SCR-001"}),),
        )
    return store


class Fake:
    def __init__(self, *answers):
        self.answers, self.calls = list(answers), []

    def __call__(self, kind, data, provider, model, folder, grant):
        self.calls.append((kind, data))
        grant["usage_sink"](provider, model, {"input_tokens": 10, "output_tokens": 5})
        answer = self.answers.pop(0) if len(self.answers) > 1 else self.answers[0]
        if isinstance(answer, BaseException):
            raise answer
        return answer() if callable(answer) else answer


def ready(workspace, generator, complete=True, documents=DOCUMENTS):  # noqa: F811
    root = workspace[0]
    with_documents(root, documents)
    first, result = prepared(workspace)
    _run_id, task_id = run_with_level(workspace, first, "integration")
    if complete:
        with workspace[1].db.transaction() as conn:
            conn.execute("UPDATE tasks SET state='completed' WHERE id=?", (task_id,))
    return DeliverableDrafts(root, generator, ai_settings=False), result["import_id"]


def wait(drafts, job_id, timeout=10):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        with drafts.store.transaction() as db:
            job = db.execute("SELECT state,message FROM deliverable_jobs WHERE id=?", (job_id,)).fetchone()
        if job["state"] not in {"queued", "running"}:
            return dict(job)
        time.sleep(0.02)
    raise AssertionError("job did not finish")


def project_version(root):
    with StudioStore(root).transaction() as db:
        return db.execute("SELECT version FROM projects WHERE id='STUDIO-001'").fetchone()[0]


def test_each_draft_reads_only_its_listed_documents_and_facts(workspace):  # noqa: F811
    drafts, import_id = ready(workspace, Fake({"content": "x"}))
    environment_file(workspace[0]).parent.mkdir(parents=True, exist_ok=True)
    environment_file(workspace[0]).write_text(json.dumps({"DB_PASSWORD": "pw-value-1234"}), encoding="utf-8")
    plan = drafts.preview(import_id, rules.TEST_PLAN)
    sent = plan["input"]
    assert set(sent["documents"]) == {"시험시나리오", "비기능요구사항정의서", "요구사항추적표"}  # renamed name read
    assert sent["gates"] == [
        {"name": "acceptance", "repository": "backend", "level": "integration", "required": True, "tasks": 1}
    ]
    assert "environment_keys" not in sent and "tasks" not in sent and "screens" not in sent
    operator = drafts.preview(import_id, rules.OPERATOR_GUIDE)["input"]
    assert operator["environment_keys"] == ["DB_PASSWORD"] and operator["repositories"] == ["backend"]
    migration = drafts.preview(import_id, rules.DATA_MIGRATION)["input"]
    assert migration["not_available"] == ["코드공통코드정의서"]  # a stand-in is never sent as a document
    guide = drafts.preview(import_id, rules.USER_GUIDE)["input"]
    assert guide["screens"] == [{"id": "SCR-001", "title": "메모 목록", "purpose": "목록"}]
    assert guide["tasks"] and all(isinstance(t, str) for t in guide["tasks"])
    everything = json.dumps([sent, operator, migration, guide], ensure_ascii=False)
    for absent in ("pw-value-1234", "A brief", "pytest", str(workspace[2]), "elements", "tone"):
        assert absent not in everything
    assert plan["provider"] == "codex_cli" and plan["input_characters"] > 0


def test_tasks_not_completed_add_no_titles_or_gates(workspace):  # noqa: F811
    _drafts, import_id = ready(workspace, Fake({"content": "x"}), complete=False)
    _imported, facts = workspace_facts(workspace[0], import_id)
    assert facts["tasks"] == [] and facts["gates"] == [] and facts["repositories"] == []


def test_registered_secrets_are_removed_from_the_input_and_the_answer(workspace, monkeypatch):  # noqa: F811
    monkeypatch.setattr(deliverable_drafts, "registered_secrets", lambda root: ("memo 테이블", "LEAKED-42"))
    fake = Fake({"content": "## 이관\n값 LEAKED-42", "checks": ["LEAKED-42 확인"]})
    drafts, import_id = ready(workspace, fake)
    job = drafts.start(import_id, rules.DATA_MIGRATION)
    assert wait(drafts, job)["state"] == "done"
    sent = json.dumps(fake.calls[0][1], ensure_ascii=False)
    assert "memo 테이블" not in sent
    stored = drafts.revisions(import_id, rules.DATA_MIGRATION)[0]
    assert "LEAKED-42" not in stored["content"] + json.dumps(stored["checks"], ensure_ascii=False)


def test_the_prompt_has_no_project_rules_or_design_references(workspace):  # noqa: F811
    fake = Fake({"content": "## 계획"})
    drafts, import_id = ready(workspace, fake)
    wait(drafts, drafts.start(import_id, rules.TEST_PLAN))
    kind, data = fake.calls[0]
    assert kind == "deliverable"
    assert set(data) == {"deliverable", "language", "title", "requirements", "documents", "not_available", "gates"}
    text = prompt_for(kind, data)
    assert "PROJECT RULES" not in text and "design_references" not in text and "[확인 필요]" in text


def test_a_generated_draft_is_stored_apart_and_leaves_the_handoff_evidence_alone(workspace):  # noqa: F811
    fake = Fake({"content": "## 시험 전략\n단계별로 시험한다.", "checks": ["시험 일정"]})
    drafts, import_id = ready(workspace, fake)
    root = workspace[0]
    version = project_version(root)
    before = traceability.evaluated_import(workspace[1].db, import_id)
    job = drafts.start(import_id, rules.TEST_PLAN)
    assert wait(drafts, job)["state"] == "done"
    current = {row["name"]: row for row in drafts.status(import_id)}[rules.TEST_PLAN]["current"]
    assert (current["revision"], current["state"], current["source"]) == (1, "draft", "ai")
    assert current["content"].startswith("## 검증 명령과 시험 단계")  # written by code, not the model
    assert "| acceptance | backend | 통합 시험 | 예 | 1 |" in current["content"]
    assert current["checks"] == ["시험 일정"] and current["spec_revision"] == 1
    assert project_version(root) == version  # the handoff source digest includes this version
    assert traceability.evaluated_import(workspace[1].db, import_id) == before
    with StudioStore(root).transaction() as db:
        assert db.execute("SELECT COUNT(*) FROM jobs").fetchone()[0] == 0
        assert db.execute("SELECT COUNT(*) FROM specs").fetchone()[0] == 1
        kinds = [r[0] for r in db.execute("SELECT kind FROM events WHERE kind LIKE 'deliverable.%' ORDER BY id")]
        usage = db.execute("SELECT COUNT(*) FROM events WHERE kind='job.usage'").fetchone()[0]
    assert kinds == ["deliverable.queued", "deliverable.completed"] and usage == 1
    assert "deliverable.queued" not in [e["kind"] for e in StudioStore(root).detail("STUDIO-001")["events"]]


def test_a_live_draft_job_does_not_block_reading_the_handoff_source(workspace):  # noqa: F811
    gate = []

    def slow():
        while not gate:
            time.sleep(0.01)
        return {"content": "## 안내"}

    drafts, import_id = ready(workspace, Fake(slow))
    imported = workspace[1].db.rows("SELECT * FROM handoff_imports WHERE id=?", (import_id,))[0]
    job = drafts.start(import_id, rules.USER_GUIDE)
    try:
        path = studio_handoff._studio_db_path(studio_handoff.studio_root_for(workspace[1].db))
        studio = studio_handoff._open(path)
        studio.execute("BEGIN")
        assert studio_handoff._read_bundle(studio, "STUDIO-001")["bundle_digest"] == imported["bundle_digest"]
        studio.close()
        with pytest.raises(StudioError, match="이미 생성"):
            drafts.start(import_id, rules.USER_GUIDE)
    finally:
        gate.append(1)
    assert wait(drafts, job)["state"] == "done"


def test_a_wrong_answer_is_retried_once_then_the_job_fails(workspace):  # noqa: F811
    fake = Fake({"content": ""}, {"content": "## 됨", "extra": 1})
    drafts, import_id = ready(workspace, fake)
    job = wait(drafts, drafts.start(import_id, rules.USER_GUIDE))
    assert job["state"] == "failed" and "형식" in job["message"] and len(fake.calls) == 2
    assert drafts.revisions(import_id, rules.USER_GUIDE) == []
    retried = Fake({"content": 3}, {"content": "## 됨"})
    drafts.generator = retried
    assert wait(drafts, drafts.start(import_id, rules.USER_GUIDE))["state"] == "done"


def test_a_save_during_generation_wins_and_the_generated_text_is_dropped(workspace):  # noqa: F811
    gate = []

    def slow():
        while not gate:
            time.sleep(0.01)
        return {"content": "## 새 초안"}

    drafts, import_id = ready(workspace, Fake({"content": "## 첫 초안"}))
    wait(drafts, drafts.start(import_id, rules.OPERATOR_GUIDE))
    drafts.generator = Fake(slow)
    job = drafts.start(import_id, rules.OPERATOR_GUIDE)
    assert drafts.save(import_id, rules.OPERATOR_GUIDE, 1, "## 내가 고친 초안") == 2
    gate.append(1)
    finished = wait(drafts, job)
    assert finished == {"state": "failed", "message": CONFLICT}
    contents = [r["content"] for r in drafts.revisions(import_id, rules.OPERATOR_GUIDE)]
    assert contents == ["## 내가 고친 초안\n", "## 첫 초안\n"]
    with StudioStore(workspace[0]).transaction() as db:
        lease = db.execute("SELECT expires_at FROM leases WHERE resource=?", ("deliverable:" + job,)).fetchone()
    assert lease[0] == 0


def test_cancel_drops_the_result(workspace):  # noqa: F811
    gate = []

    def slow():
        while not gate:
            time.sleep(0.01)
        return {"content": "## 늦은 초안"}

    drafts, import_id = ready(workspace, Fake(slow))
    job = drafts.start(import_id, rules.USER_GUIDE)
    drafts.cancel(import_id, job)
    gate.append(1)
    assert wait(drafts, job)["state"] == "failed"
    time.sleep(0.1)
    assert drafts.revisions(import_id, rules.USER_GUIDE) == []


def test_save_and_confirm_make_revisions_without_touching_the_spec(workspace):  # noqa: F811
    drafts, import_id = ready(workspace, Fake({"content": "## 초안"}))
    root = workspace[0]
    with pytest.raises(StudioError, match="먼저 초안"):
        drafts.save(import_id, rules.USER_GUIDE, 0, "## 직접")
    wait(drafts, drafts.start(import_id, rules.USER_GUIDE))
    version = project_version(root)
    revision = drafts.save(import_id, rules.USER_GUIDE, 1, "## 고침", ["담당자"])
    current = drafts.revisions(import_id, rules.USER_GUIDE)[0]
    assert (revision, current["source"], current["state"], current["checks"]) == (2, "user", "draft", ["담당자"])
    first = drafts.revisions(import_id, rules.USER_GUIDE)[1]
    assert current["input_digest"] == first["input_digest"]  # an edit keeps the input it came from
    with pytest.raises(StudioError, match="다른 변경"):
        drafts.save(import_id, rules.USER_GUIDE, 1, "## 오래된 화면에서 저장")
    with pytest.raises(StudioError, match="다시 확정"):
        drafts.confirm(import_id, rules.USER_GUIDE, 2, "wrong-digest")
    drafts.confirm(import_id, rules.USER_GUIDE, 2, current["digest"])
    confirmed = drafts.revisions(import_id, rules.USER_GUIDE)[0]
    assert confirmed["state"] == "confirmed" and confirmed["confirmed_by"] == "local-user"
    with pytest.raises(StudioError, match="이미 확정"):
        drafts.confirm(import_id, rules.USER_GUIDE, 2, current["digest"])
    assert drafts.save(import_id, rules.USER_GUIDE, 2, "## 확정 뒤 고침") == 3
    assert drafts.revisions(import_id, rules.USER_GUIDE)[0]["state"] == "draft"
    assert project_version(root) == version
    with StudioStore(root).transaction() as db:
        assert db.execute("SELECT approved FROM specs WHERE project_id='STUDIO-001'").fetchone()[0] == 1


def test_a_changed_input_marks_the_draft_and_the_spec_is_found_by_the_handoff_digest(workspace):  # noqa: F811
    drafts, import_id = ready(workspace, Fake({"content": "## 안내"}))
    wait(drafts, drafts.start(import_id, rules.USER_GUIDE))
    store = StudioStore(workspace[0])
    with store.transaction() as db:  # the planner keeps working: a newer spec revision
        payload = json.loads(db.execute("SELECT payload FROM specs WHERE revision=1").fetchone()[0])
        payload["requirements"][0]["title"] = "바뀐 제목"
        store.insert_revision(db, "specs", "STUDIO-001", payload, "")
    status = {row["name"]: row for row in drafts.status(import_id)}
    assert status[rules.USER_GUIDE]["input_changed"] is False  # still the handoff's revision 1
    assert drafts.preview(import_id, rules.USER_GUIDE)["spec_revision"] == 1
    with workspace[1].db.transaction() as conn:
        conn.execute("UPDATE tasks SET title='새 작업 이름' WHERE state='completed'")
    assert {row["name"]: row for row in drafts.status(import_id)}[rules.USER_GUIDE]["input_changed"] is True
    with store.transaction() as db:
        db.execute("UPDATE specs SET digest='other' WHERE revision=1")
    with pytest.raises(StudioError, match="기획 버전"):
        drafts.preview(import_id, rules.USER_GUIDE)


def test_same_named_gates_that_differ_are_kept_apart(workspace):  # noqa: F811
    _drafts, import_id = ready(workspace, Fake({"content": "x"}))
    repo = workspace[1]
    other = repo.db.rows("SELECT id FROM tasks WHERE state!='completed' ORDER BY rowid")[0]["id"]
    design = repo.db.rows("SELECT content FROM design_documents")[0]["content"]
    profile = json.loads(repo.db.rows("SELECT content_json FROM project_profile_versions")[0]["content_json"])
    profile["verification"]["commands"][0].update(level="system", required=False)
    repo.create_snapshot(other, dict(profile, design=design))  # snapshots are immutable once made
    with repo.db.transaction() as conn:
        conn.execute("UPDATE tasks SET state='completed' WHERE id=?", (other,))
    _imported, facts = workspace_facts(workspace[0], import_id)
    assert [(g["level"], g["required"]) for g in facts["gates"]] == [("integration", True), ("system", False)]


def test_a_vault_key_is_listed_without_reading_its_value(workspace, monkeypatch):  # noqa: F811
    _drafts, import_id = ready(workspace, Fake({"content": "x"}))
    entry = {"kind": "keychain", "token": "t"}
    monkeypatch.setattr(deliverable_drafts, "load_entries", lambda root: {"values": {"A": "1"}, "vault": {"B_TOKEN": entry}})
    _imported, facts = workspace_facts(workspace[0], import_id)
    assert facts["environment_keys"] == ["A", "B_TOKEN"]


def test_an_old_studio_db_gets_the_new_tables(tmp_path):
    root = tmp_path / "project"
    root.mkdir()
    store = StudioStore(root)
    with sqlite3.connect(store.path) as db:
        db.execute("DROP TABLE deliverable_documents")
        db.execute("DROP TABLE deliverable_jobs")
    StudioStore(root)
    with sqlite3.connect(store.path) as db:
        names = {r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        assert {"deliverable_documents", "deliverable_jobs"} <= names
        assert db.execute("PRAGMA user_version").fetchone()[0] == 1


def test_unknown_names_and_imports_are_refused(workspace):  # noqa: F811
    drafts, import_id = ready(workspace, Fake({"content": "x"}))
    with pytest.raises(StudioError, match="종류"):
        drafts.preview(import_id, "계약서")
    with pytest.raises(StudioError, match="인계"):
        drafts.preview("NO-SUCH", rules.USER_GUIDE)
    with pytest.raises(StudioError, match="인계 ID"):
        drafts.preview("../x", rules.USER_GUIDE)


def test_nothing_is_sent_while_a_registered_value_cannot_be_read(workspace, monkeypatch):  # noqa: F811
    fake = Fake({"content": "x"})
    drafts, import_id = ready(workspace, fake)
    monkeypatch.setattr(deliverable_drafts, "require_readable", unreadable_db_password)
    with pytest.raises(StudioError, match="OS 저장소"):
        drafts.preview(import_id, rules.DATA_MIGRATION)
    with pytest.raises(StudioError, match="OS 저장소"):
        drafts.start(import_id, rules.DATA_MIGRATION)
    assert fake.calls == []
    status = drafts.status(import_id)  # saved drafts stay visible; only freshness is unknown
    assert [row["input_changed"] for row in status] == [None] * 4
    assert all("OS 저장소" in row["input_problem"] for row in status)


def slow_answer(gate, content):
    def answer():
        while not gate:
            time.sleep(0.01)
        return {"content": content}

    return answer


def test_confirming_during_a_generation_stops_it(workspace):  # noqa: F811
    drafts, import_id = ready(workspace, Fake({"content": "## 첫 초안"}))
    wait(drafts, drafts.start(import_id, rules.TEST_PLAN))
    first = drafts.revisions(import_id, rules.TEST_PLAN)[0]
    gate = []
    drafts.generator = Fake(slow_answer(gate, "## 늦은 초안"))
    job = drafts.start(import_id, rules.TEST_PLAN)
    drafts.confirm(import_id, rules.TEST_PLAN, 1, first["digest"])
    gate.append(1)
    assert wait(drafts, job) == {"state": "failed", "message": deliverable_drafts.CONFIRMED}
    time.sleep(0.1)
    assert [(r["revision"], r["state"]) for r in drafts.revisions(import_id, rules.TEST_PLAN)] == [(1, "confirmed")]


def test_a_job_whose_session_ended_is_failed_and_frees_its_slot(workspace):  # noqa: F811
    gate = []
    drafts, import_id = ready(workspace, Fake(slow_answer(gate, "## 초안")))
    job = drafts.start(import_id, rules.USER_GUIDE)
    with drafts.store.transaction() as db:
        db.execute("UPDATE leases SET expires_at=0 WHERE resource=?", ("deliverable:" + job,))
    gate.append(1)
    assert wait(drafts, job) == {"state": "failed", "message": deliverable_drafts.INTERRUPTED}
    assert drafts.revisions(import_id, rules.USER_GUIDE) == []
    with drafts.store.transaction() as db:
        assert db.execute("SELECT COUNT(*) FROM deliverable_jobs WHERE state IN('queued','running')").fetchone()[0] == 0
    drafts.generator = Fake({"content": "## 다시"})
    assert wait(drafts, drafts.start(import_id, rules.USER_GUIDE))["state"] == "done"


def test_the_input_is_masked_again_right_before_it_is_sent(workspace, monkeypatch):  # noqa: F811
    # T-27 2/2: the boundary list also finds values the input-time list missed (escaped forms).
    monkeypatch.setattr(deliverable_drafts, "registered_secrets", lambda root: ())
    monkeypatch.setattr("agent_dev.adapters.secrets.boundary", lambda *a, **k: ("memo 테이블",))
    fake = Fake({"content": "## 이관\n내용", "checks": ["확인"]})
    drafts, import_id = ready(workspace, fake)
    job = drafts.start(import_id, rules.DATA_MIGRATION)
    assert wait(drafts, job)["state"] == "done"
    assert "memo 테이블" not in json.dumps(fake.calls[0][1], ensure_ascii=False)


def test_a_json_credential_registered_with_its_own_part_never_reaches_the_model(workspace, monkeypatch):  # noqa: F811
    credential = json.dumps({"client_id": "fixture-client-123", "client_secret": "fixture-auth-456789"})
    monkeypatch.setattr(deliverable_drafts, "registered_secrets", lambda root: ("fixture-client-123", credential))
    monkeypatch.setattr(deliverable_drafts, "require_readable", lambda root: ("fixture-client-123", credential))
    monkeypatch.setattr(rules, "ai_input", lambda *a: {"documents": [json.dumps({"note": credential})]})
    fake = Fake({"content": "## 이관\n내용", "checks": ["확인"]})
    drafts, import_id = ready(workspace, fake)
    job = drafts.start(import_id, rules.DATA_MIGRATION)
    assert wait(drafts, job)["state"] == "done"
    assert "fixture-auth-456789" not in json.dumps(fake.calls[0][1], ensure_ascii=False)


def test_a_value_registered_before_the_retry_is_masked_in_it(workspace, monkeypatch):  # noqa: F811
    # T-27 2/2: the boundary list is read again before every request.
    monkeypatch.setattr(deliverable_drafts, "registered_secrets", lambda root: ())
    lists = iter([(), ("memo 테이블",)])
    monkeypatch.setattr("agent_dev.adapters.secrets.boundary", lambda *a, **k: next(lists))
    fake = Fake({"content": "", "checks": []}, {"content": "## 이관\n내용", "checks": ["확인"]})
    drafts, import_id = ready(workspace, fake)
    job = drafts.start(import_id, rules.DATA_MIGRATION)
    assert wait(drafts, job)["state"] == "done"
    assert "memo 테이블" in json.dumps(fake.calls[0][1], ensure_ascii=False)
    assert "memo 테이블" not in json.dumps(fake.calls[1][1], ensure_ascii=False)


def test_the_daily_cap_refuses_a_draft_before_any_call(workspace, monkeypatch):  # noqa: F811
    from agent_dev.adapters.daily_spend import REACHED, DailyCapReached

    fake = Fake({"content": "## 됨"})
    drafts, import_id = ready(workspace, fake)
    checks = []

    def gate(_root):
        def check():
            checks.append(1)
            if len(checks) > limit[0]:
                raise DailyCapReached()

        return check

    limit = [0]
    monkeypatch.setattr(deliverable_drafts, "studio_gate", gate)
    with pytest.raises(StudioError) as refused:
        drafts.start(import_id, rules.USER_GUIDE)  # reached already: nothing is queued (T-72)
    assert refused.value.status == 409 and fake.calls == []
    checks.clear()
    limit[0] = 1  # reached while the job waited: the job fails before its call
    job = wait(drafts, drafts.start(import_id, rules.USER_GUIDE))
    assert job["state"] == "failed" and job["message"] == REACHED and fake.calls == []
