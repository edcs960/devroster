"""T-22 2/2: wording edits after a handoff reach development as a wording requirement change."""

import json
from importlib.resources import files

import pytest
from conftest import browser_timeout

from agent_dev.adapters import requirement_changes as rc
from agent_dev.adapters import studio_handoff as sh
from agent_dev.adapters import wording_changes as wc
from agent_dev.adapters.change_guard import guard_in_transaction
from agent_dev.adapters.deliverable_drafts import DeliverableDrafts
from agent_dev.adapters.state.sqlite.database import Database
from agent_dev.adapters.state.sqlite.store import WorkflowRepository
from agent_dev.adapters.studio_store import StudioStore
from agent_dev.adapters.workspace_locator import workspace_locations
from agent_dev.application.studio import Studio
from agent_dev.domain import deliverables, wording
from agent_dev.domain.content import digest
from agent_dev.domain.errors import DomainError
from agent_dev.domain.studio import StudioError
from tests.test_studio import BRIEF, mockup, seed, specifications

ITEMS = [{"old": "한눈에", "new": "한 번에"}]


def profile(root):
    return {
        "repositories": {
            "web": {"path": str(root / "web"), "allowed_paths": ["src/**"]},
            "api": {"path": str(root / "api"), "allowed_paths": ["src/**"]},
        },
        "verification": {
            "commands": [
                {"name": "web-unit", "repository": "web", "command": ["python", "-m", "pytest"]},
                {"name": "api-unit", "repository": "api", "command": ["python", "-m", "pytest"]},
            ]
        },
    }


@pytest.fixture
def handed(tmp_path):
    """A Studio project with every screen confirmed, handed off with a web and an api task."""
    studio = Studio(StudioStore(tmp_path), files("agent_dev.ui").joinpath("assets"))
    data = seed(studio)
    pid = data["project"]["id"]
    for screen in ("SCR-list", "SCR-form"):
        data = studio.approve_screen(pid, data["project"]["version"], 1, screen, "확정 메모")
    path = workspace_locations(tmp_path).state_db
    path.parent.mkdir(parents=True, exist_ok=True)
    db = Database(path)
    repo = WorkflowRepository(db)
    repo.register_project("P1", "팀 메모", profile(tmp_path))
    tasks = [
        {"id": "T-WEB", "title": "화면", "module_id": "web", "requirement_ids": ["REQ-001", "REQ-002"], "verification_gates": ["web-unit"]},
        {"id": "T-API", "title": "API", "module_id": "api", "requirement_ids": ["REQ-001"], "verification_gates": ["api-unit"]},
        {"id": "T-API2", "title": "검색 API", "module_id": "api", "requirement_ids": ["REQ-002"], "verification_gates": ["api-unit"]},
    ]
    prepared = sh.preview(db, tmp_path, {"project_id": "P1", "source_studio_id": pid, "tasks": tasks})
    result = sh.commit(db, tmp_path, dict(prepared["selection"], preview_digest=prepared["preview_digest"], request_id="IMPORT-1"))
    repo.approve("design", result["design_id"], 1, "user")
    repo.approve("plan", result["plan_id"], 1, "user")
    with db.transaction() as conn:
        conn.execute("UPDATE tasks SET state='completed' WHERE id IN ('T-WEB','T-API','T-API2')")
    return tmp_path, studio, pid, db, repo, result


def edit(studio, pid, items=ITEMS):
    version = studio.store.detail(pid)["project"]["version"]
    preview = studio.wording_preview(pid, version, items, lambda: True)
    return preview, studio.wording_apply(pid, version, items, preview["digest"], True, lambda: True)


def change(root, db, draft, actor="담당자"):
    payload = {k: draft[k] for k in ("kind", "project_id", "source_import_id", "new_studio_id", "reason", "handoff", "impact_decisions", "followup_mapping")}
    payload["actor"] = actor
    preview = rc.preview(db, root, payload)
    proposed = rc.propose(db, root, dict(payload, preview_digest=preview["preview_digest"], request_id="PROP-1"))
    return preview, proposed


# Domain ------------------------------------------------------------------------------


def test_field_changes_and_affected_requirements():
    old_spec, old_mock = specifications(), mockup()
    result = wording.plan(old_spec, old_mock, wording.pairs([{"old": "한눈에", "new": "한 번에"}, {"old": "검색한다", "new": "찾는다"}]), BRIEF)
    new_spec = result["spec"] or old_spec
    wording.check_spec_shape(old_spec, new_spec)
    wording.check_mock_shape(old_mock, result["mock"])
    changes = wording.field_changes(old_spec, new_spec, old_mock, result["mock"])
    kinds = {(c["where"], c["id"], c["field"]) for c in changes}
    assert ("element", "list-heading", "text") in kinds
    assert ("requirement", "REQ-002", "description") in kinds
    assert all("before" not in c for c in changes if c["where"] == "document")
    assert wording.affected(new_spec, changes) == {"REQ-002": "requirement"}


def test_element_counts_for_its_own_requirements_too():
    spec = specifications()
    changes = [{"where": "element", "id": "register", "field": "label", "screen": "SCR-list", "requirement_ids": ["REQ-001"]}]
    assert wording.affected(spec, changes) == {"REQ-002": "screen", "REQ-001": "screen"}
    assert wording.affected(spec, [{"where": "document", "id": "정책정의서", "field": ""}]) == {}


def test_document_helper_matches_the_spec_document_rules():
    content = "# 안내\n\n메모를 저장합니다.\n\n```\n메모\n```\n"
    text, count, samples, skipped = wording.document("안내", content, wording.pairs([{"old": "메모", "new": "노트"}]))
    assert text == "# 안내\n\n노트를 저장합니다.\n\n```\n메모\n```\n" and count == 1 and skipped == 1 and samples
    assert wording.document("안내", content, wording.pairs([{"old": "없음", "new": "x"}]))[1] == 0


# Studio ------------------------------------------------------------------------------


def test_handed_off_project_can_edit_wording(handed):
    _root, studio, pid, *_ = handed
    preview, after = edit(studio, pid)
    assert preview["handed_off"] is True
    assert after["mock"]["revision"] == 2


def test_handed_off_edit_must_reach_a_requirement(handed):
    _root, studio, pid, *_ = handed
    version = studio.store.detail(pid)["project"]["version"]
    # Only documents carry this word.
    with pytest.raises(StudioError) as error:
        studio.wording_preview(pid, version, [{"old": "필수 입력과", "new": "필수 입력 및"}], lambda: True)
    assert "일반 흐름" in str(error.value)
    # Before a handoff the same edit is fine.
    assert studio.wording_preview(pid, version, [{"old": "필수 입력과", "new": "필수 입력 및"}], lambda: False)


def test_preview_digest_depends_on_the_handoff_state(handed):
    _root, studio, pid, *_ = handed
    version = studio.store.detail(pid)["project"]["version"]
    before = studio.wording_preview(pid, version, ITEMS, lambda: False)
    with pytest.raises(StudioError) as error:
        studio.wording_apply(pid, version, ITEMS, before["digest"], True, lambda: True)
    assert error.value.status == 409


def test_handoff_target_reads_the_latest_import(handed):
    root, _studio, pid, _db, _repo, result = handed
    assert sh.handoff_target(root, pid) == ("P1", result["import_id"])
    assert sh.handed_off(root, pid) is True


# Development side --------------------------------------------------------------------


def test_draft_makes_one_followup_per_module_for_every_linked_task(handed):
    root, studio, pid, db, _repo, result = handed
    edit(studio, pid)
    draft = rc.wording_draft(db, root, {"project_id": "P1"})
    assert draft["kind"] == "wording" and draft["source_import_id"] == result["import_id"]
    assert draft["reason"] == "문구 수정: ‘한눈에’→‘한 번에’"
    assert {d["task_id"] for d in draft["impact_decisions"]} == {"T-WEB", "T-API2"}
    assert {(t["module_id"], tuple(t["requirement_ids"])) for t in draft["handoff"]["tasks"]} == {
        ("web", ("REQ-002",)),
        ("api", ("REQ-002",)),
    }
    assert [a["id"] for a in draft["summary"]["affected"]] == ["REQ-002"]


def test_unfinished_tasks_pull_their_other_requirements_in(handed):
    root, studio, pid, db, _repo, _result = handed
    with db.transaction() as conn:
        conn.execute("UPDATE tasks SET state='ready' WHERE id='T-WEB'")
    edit(studio, pid)
    draft = rc.wording_draft(db, root, {"project_id": "P1"})
    affected = {a["id"]: a["reason"] for a in draft["summary"]["affected"]}
    assert affected == {"REQ-002": "screen", "REQ-001": "unfinished:T-WEB"}
    web = next(t for t in draft["handoff"]["tasks"] if t["module_id"] == "web")
    assert web["requirement_ids"] == ["REQ-001", "REQ-002"] and "이어서 구현" in web["title"]
    assert {d["task_id"] for d in draft["impact_decisions"]} == {"T-WEB", "T-API", "T-API2"}


def test_wording_change_applies_as_a_new_import_with_the_wording_note(handed):
    root, studio, pid, db, repo, _result = handed
    edit(studio, pid)
    draft = rc.wording_draft(db, root, {"project_id": "P1"})
    preview, proposed = change(root, db, draft)
    assert preview["delta"] == {"REQ-001": "unchanged", "REQ-002": "changed"}
    assert preview["wording"]["pairs"] == ITEMS
    applied = rc.apply(db, root, {"project_id": "P1", "change_id": proposed["change_id"], "expected_version": 0, "request_id": "APPLY-1"})
    content = db.rows("SELECT content FROM design_documents WHERE id=?", (applied["design_id"],))[0]["content"]
    assert "### Wording change (Studio)" in content and "한 번에" in content
    with db.transaction() as conn:
        assert guard_in_transaction(conn, "T-WEB")["blocked"]
        assert guard_in_transaction(conn, "T-API2")["blocked"]
        assert not guard_in_transaction(conn, "T-API")["blocked"]
    repo.approve("design", applied["design_id"], 1, "user")
    repo.approve("plan", applied["plan_id"], 1, "user")
    detail = rc.detail(db, proposed["change_id"])
    assert {i["followup_task_id"] for i in detail["impacts"]} == {t["id"] for t in draft["handoff"]["tasks"]}


def test_normal_change_does_not_accept_a_wording_record(handed):
    root, studio, pid, db, _repo, _result = handed
    edit(studio, pid)
    draft = rc.wording_draft(db, root, {"project_id": "P1"})
    payload = {k: draft[k] for k in ("project_id", "source_import_id", "new_studio_id", "reason", "handoff")}
    payload["actor"] = "담당자"
    for bad in ({"kind": "other"}, {"kind": "wording", "wording": {"pairs": []}}):
        with pytest.raises(DomainError):
            rc.preview(db, root, dict(payload, **bad))
    # Without kind it stays a normal change: the screen-only edit changes no requirement.
    assert set(rc.preview(db, root, payload)["delta"].values()) == {"unchanged"}


def test_non_wording_revisions_are_refused(handed):
    root, studio, pid, db, _repo, _result = handed
    edit(studio, pid)
    data = studio.store.detail(pid)
    payload = json.loads(json.dumps(data["mock"]["payload"]))
    payload["screens"][0]["layout"] = "list"
    data = studio.save_mock(pid, data["project"]["version"], data["mock"]["revision"], payload)
    for screen in ("SCR-list", "SCR-form"):
        data = studio.approve_screen(pid, data["project"]["version"], data["mock"]["revision"], screen)
    with pytest.raises(DomainError) as error:
        rc.wording_draft(db, root, {"project_id": "P1"})
    assert "일반 요구사항 변경" in str(error.value)


def test_an_edit_and_its_undo_leave_nothing_to_carry(handed):
    root, studio, pid, db, _repo, _result = handed
    edit(studio, pid)
    edit(studio, pid, [{"old": "한 번에", "new": "한눈에"}])
    with pytest.raises(DomainError) as error:
        rc.wording_draft(db, root, {"project_id": "P1"})
    assert str(error.value).endswith(wc.NOTHING) or wc.NOTHING in str(error.value)


def test_unapproved_source_plan_is_refused(tmp_path):
    studio = Studio(StudioStore(tmp_path), files("agent_dev.ui").joinpath("assets"))
    data = seed(studio)
    pid = data["project"]["id"]
    for screen in ("SCR-list", "SCR-form"):
        data = studio.approve_screen(pid, data["project"]["version"], 1, screen)
    db = Database(tmp_path / "state.db")
    WorkflowRepository(db).register_project("P1", "팀 메모", profile(tmp_path))
    prepared = sh.preview(db, tmp_path, {"project_id": "P1", "source_studio_id": pid})
    sh.commit(db, tmp_path, dict(prepared["selection"], preview_digest=prepared["preview_digest"], request_id="I-1"))
    edit(studio, pid)
    with pytest.raises(DomainError) as error:
        rc.wording_draft(db, tmp_path, {"project_id": "P1"})
    assert "계획을 먼저 승인" in str(error.value)


# Deliverables and completion ---------------------------------------------------------


def draft_row(studio, imported, name, content, state="confirmed"):
    value = {"content": content, "checks": ["확인할 것"]}
    with studio.store.transaction() as db:
        db.execute(
            "INSERT INTO deliverable_documents(project_id,import_id,name,revision,spec_revision,spec_digest,"
            "input_digest,content,checks,source,provider,model,state,digest,created) VALUES(?,?,?,1,1,'d','i',?,?,'ai','p','m',?,?,0)",
            (imported["source_studio_id"], imported["id"], name, content, json.dumps(value["checks"]), state, digest(value)),
        )


def applied(handed):
    root, studio, pid, db, _repo, _result = handed
    edit(studio, pid)
    draft = rc.wording_draft(db, root, {"project_id": "P1"})
    _preview, proposed = change(root, db, draft)
    done = rc.apply(db, root, {"project_id": "P1", "change_id": proposed["change_id"], "expected_version": 0, "request_id": "APPLY-1"})
    return proposed["change_id"], done


def test_carry_applies_the_same_wording_to_earlier_drafts(handed):
    root, studio, _pid, db, repo, result = handed
    old = db.rows("SELECT * FROM handoff_imports WHERE id=?", (result["import_id"],))[0]
    gate = deliverables.gate_table([{"name": "old-unit", "repository": "web", "level": "unit", "required": True, "tasks": 1}])
    draft_row(studio, old, deliverables.USER_GUIDE, "# 사용 안내\n\n목록에서 할 일을 한눈에 봅니다.\n")
    draft_row(studio, old, deliverables.TEST_PLAN, gate + "## 범위\n\n한눈에 확인합니다.\n")
    draft_row(studio, old, deliverables.DATA_MIGRATION, "# 데이터\n\n한눈에 테이블\n")
    _change_id, done = applied(handed)
    drafts = DeliverableDrafts(root, ai_settings=False)
    # The test plan waits until the new plan's tasks are done (its table lists them).
    waiting = {i["name"]: i for i in drafts.carry_preview(done["target_import_id"])["items"]}
    assert waiting[deliverables.TEST_PLAN]["state"] == "waiting" and "승인" in waiting[deliverables.TEST_PLAN]["note"]
    repo.approve("design", done["design_id"], 1, "user")
    repo.approve("plan", done["plan_id"], 1, "user")
    waiting = {i["name"]: i for i in drafts.carry_preview(done["target_import_id"])["items"]}
    assert "작업 2개" in waiting[deliverables.TEST_PLAN]["note"]
    with db.transaction() as conn:
        conn.execute("UPDATE tasks SET state='completed' WHERE plan_id=?", (done["plan_id"],))
    preview = drafts.carry_preview(done["target_import_id"])
    items = {i["name"]: i for i in preview["items"]}
    assert items[deliverables.USER_GUIDE]["state"] == "carry" and items[deliverables.USER_GUIDE]["count"] == 1
    assert items[deliverables.DATA_MIGRATION]["count"] == 0 and "그대로" in items[deliverables.DATA_MIGRATION]["note"]
    assert items[deliverables.OPERATOR_GUIDE]["state"] == "none"
    assert drafts.carry_apply(done["target_import_id"], preview["digest"]) == [
        deliverables.DATA_MIGRATION, deliverables.TEST_PLAN, deliverables.USER_GUIDE
    ]
    new = db.rows("SELECT * FROM handoff_imports WHERE id=?", (done["target_import_id"],))[0]
    view = {n: drafts.view(new["id"], n)["current"] for n in (deliverables.USER_GUIDE, deliverables.TEST_PLAN, deliverables.DATA_MIGRATION)}
    assert "한 번에 봅니다" in view[deliverables.USER_GUIDE]["content"]
    assert view[deliverables.USER_GUIDE]["state"] == "draft" and view[deliverables.USER_GUIDE]["provider"] == "wording"
    test_plan = view[deliverables.TEST_PLAN]["content"]
    # The code-built table is written again from the new import's records, never by the pairs.
    assert test_plan.startswith(deliverables.gate_table([])) and "old-unit" not in test_plan
    assert "한 번에 확인합니다" in test_plan
    assert view[deliverables.DATA_MIGRATION]["content"] == "# 데이터\n\n한눈에 테이블\n"
    # Done once: everything now exists for the new import.
    again = drafts.carry_preview(new["id"])
    assert {i["state"] for i in again["items"]} <= {"exists", "none"}
    with pytest.raises(StudioError):
        drafts.carry_apply(new["id"], again["digest"])
    with pytest.raises(StudioError):
        drafts.carry_apply(new["id"], preview["digest"])


def test_carry_is_only_for_wording_imports(handed):
    root, _studio, _pid, _db, _repo, result = handed
    with pytest.raises(StudioError):
        DeliverableDrafts(root, ai_settings=False).carry_preview(result["import_id"])


def test_completion_lists_what_is_left(handed):
    root, studio, _pid, db, repo, result = handed
    old = db.rows("SELECT * FROM handoff_imports WHERE id=?", (result["import_id"],))[0]
    draft_row(studio, old, deliverables.USER_GUIDE, "# 사용 안내\n\n한눈에 봅니다.\n")
    change_id, done = applied(handed)
    completion = rc.detail(db, change_id, workspace_root=root)["completion"]
    states = {i["key"]: i["done"] for i in completion["items"]}
    assert states == {"design": False, "plan": False, "revalidated": False, "drift": False, "deliverables": False}
    repo.approve("design", done["design_id"], 1, "user")
    repo.approve("plan", done["plan_id"], 1, "user")
    drafts = DeliverableDrafts(root, ai_settings=False)
    drafts.carry_apply(done["target_import_id"], drafts.carry_preview(done["target_import_id"])["digest"])
    current = drafts.view(done["target_import_id"], deliverables.USER_GUIDE)["current"]
    drafts.confirm(done["target_import_id"], deliverables.USER_GUIDE, current["revision"], current["digest"])
    completion = rc.detail(db, change_id, workspace_root=root)["completion"]
    states = {i["key"]: i["done"] for i in completion["items"]}
    # Drift is off in this profile (satisfied); criteria still need the follow-ups' tests.
    assert states == {"design": True, "plan": True, "revalidated": False, "drift": True, "deliverables": True}
    assert not completion["done"]
    # A normal change carries no completion record.
    assert "completion" not in rc.detail(db, change_id, workspace_root=root)["selection"]


# HTTP ------------------------------------------------------------------------------


def serve(web):
    import threading

    from agent_dev.ui.local_web import make_server

    server = make_server(web)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    return server, thread


def call(server, token, path, payload=None):
    import http.client

    client = http.client.HTTPConnection("127.0.0.1", server.server_port)
    try:
        headers = {"Content-Type": "application/json", "X-Local-Token": token}
        client.request("POST" if payload is not None else "GET", path, body=json.dumps(payload) if payload is not None else None, headers=headers)
        response = client.getresponse()
        return response.status, json.loads(response.read())
    finally:
        client.close()


def test_http_wording_draft_and_carry_routes(handed):
    from agent_dev.ui.changes_server import ChangesWeb
    from agent_dev.ui.deliverables_server import DeliverablesWeb

    root, studio, pid, db, _repo, result = handed
    old = db.rows("SELECT * FROM handoff_imports WHERE id=?", (result["import_id"],))[0]
    draft_row(studio, old, deliverables.USER_GUIDE, "# 사용 안내\n\n한눈에 봅니다.\n")
    edit(studio, pid)
    web = ChangesWeb(root)
    server, thread = serve(web)
    try:
        status, draft = call(server, web.token, "/api/changes/wording-draft?project_id=P1&studio_id=" + pid)
        assert status == 200, draft
        payload = {k: draft[k] for k in ("kind", "project_id", "source_import_id", "new_studio_id", "reason", "handoff", "impact_decisions", "followup_mapping")}
        payload["actor"] = "담당자"
        status, preview = call(server, web.token, "/api/changes/preview", payload)
        assert status == 200, preview
        status, proposed = call(server, web.token, "/api/changes/propose", dict(preview["selection"], preview_digest=preview["preview_digest"], request_id="P-HTTP"))
        assert status == 200, proposed
        status, applied = call(server, web.token, "/api/changes/apply", {"change_id": proposed["change_id"], "expected_version": 0, "request_id": "A-HTTP"})
        assert status == 200, applied
        status, detail = call(server, web.token, f"/api/changes/detail?project_id=P1&change_id={proposed['change_id']}")
        assert status == 200 and detail["completion"]["items"][0]["key"] == "design"
    finally:
        server.shutdown()
        server.server_close()
        thread.join(5)
        web.close()
    pages = DeliverablesWeb(root, ai_settings=False)
    server, thread = serve(pages)
    try:
        status, boot = call(server, pages.token, "/api/deliverables/bootstrap?import_id=" + applied["target_import_id"])
        assert status == 200 and boot["wording_carry"] is True
        status, preview = call(server, pages.token, "/api/deliverables/carry-preview", {"import_id": applied["target_import_id"]})
        assert status == 200 and "value" not in preview["items"][0]
        status, done = call(server, pages.token, "/api/deliverables/carry-apply", {"import_id": applied["target_import_id"], "digest": preview["digest"]})
        assert status == 200 and done == {"carried": [deliverables.USER_GUIDE]}
        status, boot = call(server, pages.token, "/api/deliverables/bootstrap?import_id=" + result["import_id"])
        assert status == 200 and boot["wording_carry"] is False
    finally:
        server.shutdown()
        server.server_close()
        thread.join(5)
        pages.close()


def test_registered_secrets_in_wording_are_masked_not_refused(handed, monkeypatch):
    root, studio, pid, db, _repo, _result = handed
    edit(studio, pid)
    # A value registered after the Studio edit (Studio refuses secrets in new input).
    monkeypatch.setattr("agent_dev.adapters.secrets.registered_secrets", lambda *_: ("한 번에",))
    draft = rc.wording_draft(db, root, {"project_id": "P1"})
    assert "한 번에" not in json.dumps(draft, ensure_ascii=False)
    preview, _proposed = change(root, db, draft)
    assert "한 번에" not in json.dumps(preview, ensure_ascii=False)


def test_screens_in_a_browser(handed):
    import os
    import shutil
    import subprocess
    from pathlib import Path

    from agent_dev.ui.changes_server import ChangesWeb
    from agent_dev.ui.deliverables_server import DeliverablesWeb
    from agent_dev.ui.studio_server import make_server as studio_server

    module = os.environ.get("AGENT_DEV_TEST_PLAYWRIGHT_MODULE")
    executable = os.environ.get("AGENT_DEV_TEST_BROWSER_EXECUTABLE")
    if not module or not executable or not shutil.which("node"):
        pytest.skip("Opt in to installed Playwright/browser; no installation.")
    import threading

    root, studio, pid, db, _repo, result = handed
    old = db.rows("SELECT * FROM handoff_imports WHERE id=?", (result["import_id"],))[0]
    draft_row(studio, old, deliverables.USER_GUIDE, "# 사용 안내\n\n한눈에 봅니다.\n")
    studio_http = studio_server(root, 0)
    studio_thread = threading.Thread(target=studio_http.serve_forever, daemon=True)
    studio_thread.start()
    changes, pages = ChangesWeb(root), DeliverablesWeb(root, ai_settings=False)
    (changes_http, changes_thread), (pages_http, pages_thread) = serve(changes), serve(pages)
    try:
        url = "http://127.0.0.1:{}".format
        outcome = subprocess.run(
            ["node", str(Path(__file__).with_name("wording_after_handoff_browser.cjs")), module, executable,
             url(studio_http.server_port), url(changes_http.server_port), url(pages_http.server_port), pid],
            capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=browser_timeout(180), check=False,
        )  # fmt: skip
        assert outcome.returncode == 0, outcome.stdout + outcome.stderr
    finally:
        for server, thread in ((studio_http, studio_thread), (changes_http, changes_thread), (pages_http, pages_thread)):
            server.shutdown()
            server.server_close()
            thread.join(5)
        studio_http.studio.close()
        changes.close()
        pages.close()


# Verification round 1 (fresh-session review) ------------------------------------------


def second_change(root, studio, pid, db, repo, first, items, request):
    repo.approve("design", first["design_id"], 1, "user")
    repo.approve("plan", first["plan_id"], 1, "user")
    with db.transaction() as conn:
        conn.execute("UPDATE tasks SET state='completed' WHERE plan_id=?", (first["plan_id"],))
    edit(studio, pid, items)
    draft = rc.wording_draft(db, root, {"project_id": "P1"})
    payload = {k: draft[k] for k in ("kind", "project_id", "source_import_id", "new_studio_id", "reason", "handoff", "impact_decisions", "followup_mapping")}
    payload["actor"] = "담당자"
    preview = rc.preview(db, root, payload)
    proposed = rc.propose(db, root, dict(payload, preview_digest=preview["preview_digest"], request_id="PROP-" + request))
    return rc.apply(db, root, {"project_id": "P1", "change_id": proposed["change_id"], "expected_version": 0, "request_id": "APPLY-" + request})


def test_carry_applies_every_wording_step_since_the_draft_was_written(handed):
    root, studio, pid, db, repo, result = handed
    old = db.rows("SELECT * FROM handoff_imports WHERE id=?", (result["import_id"],))[0]
    draft_row(studio, old, deliverables.USER_GUIDE, "# 사용 안내\n\n할 일을 한눈에 보고 메모를 등록한다.\n")
    _change_id, first = applied(handed)
    second = second_change(root, studio, pid, db, repo, first, [{"old": "새 메모", "new": "새 노트"}], "2")
    drafts = DeliverableDrafts(root, ai_settings=False)
    preview = drafts.carry_preview(second["target_import_id"])
    drafts.carry_apply(second["target_import_id"], preview["digest"])
    content = drafts.view(second["target_import_id"], deliverables.USER_GUIDE)["current"]["content"]
    assert "한 번에 보고" in content  # the first change's pair is not lost


def test_a_normal_change_ends_the_carry_walk(handed):
    root, studio, pid, db, repo, _result = handed
    _change_id, first = applied(handed)
    repo.approve("design", first["design_id"], 1, "user")
    repo.approve("plan", first["plan_id"], 1, "user")
    # A layout change is not wording: it goes through a normal requirement change.
    data = studio.store.detail(pid)
    payload = json.loads(json.dumps(data["mock"]["payload"]))
    payload["screens"][0]["layout"] = "list"
    data = studio.save_mock(pid, data["project"]["version"], data["mock"]["revision"], payload)
    for screen in ("SCR-list", "SCR-form"):
        data = studio.approve_screen(pid, data["project"]["version"], data["mock"]["revision"], screen)
    params = {"project_id": "P1", "source_import_id": first["target_import_id"], "reason": "배치", "actor": "담당자"}
    preview = rc.preview(db, root, params)
    proposed = rc.propose(db, root, dict(preview["selection"], preview_digest=preview["preview_digest"], request_id="PROP-N"))
    normal = rc.apply(db, root, {"project_id": "P1", "change_id": proposed["change_id"], "expected_version": 0, "request_id": "APPLY-N"})
    third = second_change(root, studio, pid, db, repo, normal, [{"old": "새 메모", "new": "새 노트"}], "3")
    record = wc.change_for_target(root, third["target_import_id"])
    assert [e["id"] for e in record["earlier"]] == [normal["target_import_id"]]


def test_gate_section_is_found_anywhere_and_refused_documents_are_not_carried():
    from agent_dev.adapters.deliverable_drafts import _carried

    steps = [{"pairs": [{"old": "한눈에", "new": "한 번에"}]}]
    gate = deliverables.gate_table([{"name": "unit", "repository": "web", "level": "unit", "required": True, "tasks": 1}])
    # Only the code-built block is rebuilt; what the user wrote after it gets the wording.
    content = "# 계획\n\n한눈에 본다.\n\n" + gate + "사용자 설명 한눈에\n\n## 끝\n\n한눈에.\n"
    text, count, _samples, note, ok = _carried(deliverables.TEST_PLAN, content, steps, [], "NEW TABLE\n\n")
    assert ok and count == 3 and "| unit |" not in text and "NEW TABLE\n\n사용자 설명 한 번에" in text and "## 끝\n\n한 번에." in text
    assert "다시 작성" in note
    # A gate section in another shape is kept as it was.
    odd = "# 계획\n\n" + gate.replace("표입니다", "한눈에 표입니다") + "## 끝\n\n한눈에.\n"
    text, _count, _samples, note, ok = _carried(deliverables.TEST_PLAN, odd, steps, [], "NEW TABLE\n\n")
    assert ok and "NEW TABLE" not in text and "한눈에 표입니다" in text and "형식이 달라" in note
    refused = "# 안내\n\n한눈에 REQ-001\n"
    text, _count, _samples, note, ok = _carried(deliverables.USER_GUIDE, refused, [{"pairs": [{"old": "에 REQ", "new": "에 req"}]}], ["REQ-001"], "")
    assert not ok and text == refused and "이어받지 않습니다" in note


def test_secrets_registered_after_a_proposal_are_masked_on_read(handed, monkeypatch):
    root, studio, pid, db, _repo, _result = handed
    edit(studio, pid)
    draft = rc.wording_draft(db, root, {"project_id": "P1"})
    _preview, proposed = change(root, db, draft)
    monkeypatch.setattr("agent_dev.adapters.secrets.registered_secrets", lambda *_: ("한 번에",))
    for value in (
        rc.detail(db, proposed["change_id"], workspace_root=root),
        rc.query(db, {"project_id": "P1"}),
        rc.bootstrap(db, {"project_id": "P1"}, root),
    ):
        assert "한 번에" not in json.dumps(value, ensure_ascii=False)


def test_wording_changes_cannot_exclude_linked_tasks_or_add_other_work(handed):
    root, studio, pid, db, _repo, _result = handed
    edit(studio, pid)
    draft = rc.wording_draft(db, root, {"project_id": "P1"})
    payload = {k: draft[k] for k in ("kind", "project_id", "source_import_id", "new_studio_id", "reason", "handoff", "followup_mapping")}
    payload["actor"] = "담당자"
    excluded = [dict(d, disposition="excluded", exclusion_reason="안 함") for d in draft["impact_decisions"]]
    with pytest.raises(DomainError, match="제외할 수 없습니다"):
        rc.preview(db, root, dict(payload, impact_decisions=excluded))
    wider = json.loads(json.dumps(payload["handoff"]))
    wider["tasks"][0]["requirement_ids"] = ["REQ-001", "REQ-002"]
    with pytest.raises(DomainError, match="다시 증명할 요구사항만"):
        rc.preview(db, root, dict(payload, handoff=wider, impact_decisions=draft["impact_decisions"], unchanged_followup_reason="함께"))


def test_completion_is_judged_on_the_new_import_for_requirements_without_old_tasks(handed):
    root, _studio, _pid, db, repo, result = handed
    with db.transaction() as conn:
        conn.execute("DELETE FROM requirement_links WHERE import_id=? AND requirement_id='REQ-002' AND task_id IS NOT NULL", (result["import_id"],))
    change_id, done = applied(handed)
    repo.approve("design", done["design_id"], 1, "user")
    repo.approve("plan", done["plan_id"], 1, "user")
    completion = rc.detail(db, change_id, workspace_root=root)["completion"]
    states = {i["key"]: (i["done"], i["detail"]) for i in completion["items"]}
    # The requirement had no old task, yet it must be proven by the new import's tests.
    assert states["revalidated"] == (False, "REQ-002")
    assert states["drift"][0] is True and completion["followups"]


def test_gate_block_is_a_whole_line_outside_fences():
    from agent_dev.adapters.deliverable_drafts import _carried

    steps = [{"pairs": [{"old": "한눈에", "new": "한 번에"}]}]
    gate = deliverables.gate_table([{"name": "old-unit", "repository": "web", "level": "unit", "required": True, "tasks": 1}])
    heading = gate.split("\n", 1)[0]
    content = heading + "별 메모\n\n한눈에 메모.\n\n```\n" + gate + "```\n\n" + gate + "## 끝\n\n한눈에.\n"
    text, _count, _samples, note, ok = _carried(deliverables.TEST_PLAN, content, steps, [], "NEW TABLE\n\n")
    assert ok and "다시 작성" in note
    assert text.startswith(heading + "별 메모\n\n한 번에 메모.")  # a look-alike heading is ordinary text
    assert text.count("old-unit") == 1  # the copy inside the fence is left alone, the real block rebuilt
    assert "```\n\nNEW TABLE\n\n## 끝\n\n한 번에." in text


def test_test_plan_without_an_earlier_draft_is_not_waiting(handed):
    root, _studio, _pid, _db, _repo, _result = handed
    _change_id, done = applied(handed)
    items = {i["name"]: i for i in DeliverableDrafts(root, ai_settings=False).carry_preview(done["target_import_id"])["items"]}
    assert items[deliverables.TEST_PLAN]["state"] == "none"
