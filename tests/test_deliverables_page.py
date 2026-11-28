"""/deliverables over HTTP (T-13 4/5): reads, writes with the page token, the ZIP and the boundaries."""

import http.client
import io
import json
import sqlite3
import threading
import time
import zipfile
from urllib.parse import quote

import pytest
from test_deliverable_drafts import Fake, ready
from test_project_journey import workspace  # noqa: F401  (pytest fixture)

from agent_dev.adapters import deliverable_drafts
from agent_dev.domain import deliverables as rules
from agent_dev.domain.studio import StudioError
from agent_dev.ui.deliverables_server import DeliverablesWeb
from agent_dev.ui.local_web import LocalWeb, make_server

ANSWER = {"content": "## 개요\n이관 순서", "checks": ["원본 DB 접속 정보"]}


def unreadable_db_password(root):
    from agent_dev.adapters.secrets import SecretsUnreadable

    raise SecretsUnreadable(["DB_PASSWORD"])


class Anonymous(http.client.HTTPConnection):
    session_cookie = False  # conftest.py adds the session cookie to every other local request.


def request(server, method, path, payload=None, headers=None, connection=http.client.HTTPConnection):
    client = connection(*server.server_address, timeout=10)
    headers = dict(headers or {})
    body = None
    if payload is not None:
        body = json.dumps(payload).encode()
        headers.setdefault("Content-Type", "application/json")
    client.request(method, quote(path, safe="/?&=:,._-"), body, headers)
    response = client.getresponse()
    raw = response.read()
    kind = response.getheader("Content-Type", "")
    value = json.loads(raw) if kind.startswith("application/json") else raw
    result = response.status, value, dict(response.getheaders())
    client.close()
    return result


@pytest.fixture
def page(workspace):  # noqa: F811
    fake = Fake(ANSWER)
    drafts, import_id = ready(workspace, fake)
    drafts.close()
    web = DeliverablesWeb(workspace[0], generator=fake, ai_settings=False)
    server = make_server(web)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    status, boot, _headers = request(server, "GET", "/api/deliverables/bootstrap")
    assert status == 200
    yield server, web, fake, import_id, boot["token"]
    server.shutdown()
    server.server_close()
    web.close()
    thread.join(timeout=3)


def post(server, token, action, payload):
    return request(server, "POST", "/api/deliverables/" + action, payload, {"X-Local-Token": token})


def generate(server, token, import_id, name):
    status, preview, _ = post(server, token, "preview", {"import_id": import_id, "name": name})
    assert status == 200, preview
    status, started, _ = post(server, token, "start", {"import_id": import_id, "name": name, "preview_key": preview["preview_key"]})
    assert status == 200, started
    deadline = time.monotonic() + 10
    while time.monotonic() < deadline:
        rows = request(server, "GET", "/api/deliverables/status?import_id=" + import_id)[1]["drafts"]
        row = next(r for r in rows if r["name"] == name)
        if row["job"] and row["job"]["state"] not in {"queued", "running"}:
            return row
        time.sleep(0.05)
    raise AssertionError("job did not finish")


def test_bootstrap_lists_the_handoff_without_any_text(page):
    server, _web, _fake, import_id, _token = page
    status, boot, _ = request(server, "GET", "/api/deliverables/bootstrap?import_id=" + import_id)
    assert status == 200 and boot["selected"] == import_id and boot["token"]
    assert [row["name"] for row in boot["drafts"]] == list(rules.NAMES)
    assert {doc["state"] for doc in boot["package"]["documents"]} >= {"written", "skipped"}
    assert boot["imports"][0]["studio_title"]
    text = json.dumps(boot, ensure_ascii=False)
    assert "메모 목록 화면" not in text  # Spec document text never rides along.


def test_generate_edit_confirm_and_download_over_http(page):
    server, _web, fake, import_id, token = page
    row = generate(server, token, import_id, rules.DATA_MIGRATION)
    assert row["job"]["state"] == "done" and row["current"]["revision"] == 1
    assert "content" not in row["current"]  # Status carries no text.
    assert len(fake.calls) == 1

    status, view, _ = request(server, "GET", f"/api/deliverables/draft?import_id={import_id}&name={rules.DATA_MIGRATION}")
    assert status == 200 and view["current"]["content"].startswith("## 개요") and view["masked"] is False
    status, saved, _ = post(server, token, "save", {
        "import_id": import_id, "name": rules.DATA_MIGRATION, "expected_revision": 1,
        "content": "## 개요\n고친 내용", "checks": [],
    })  # fmt: skip
    assert (status, saved) == (200, {"revision": 2})
    status, stale, _ = post(server, token, "save", {
        "import_id": import_id, "name": rules.DATA_MIGRATION, "expected_revision": 1, "content": "x", "checks": [],
    })  # fmt: skip
    assert status == 409 and "다른 변경" in stale["error"]
    view = request(server, "GET", f"/api/deliverables/draft?import_id={import_id}&name={rules.DATA_MIGRATION}")[1]
    status, _wrong, _ = post(server, token, "confirm", {"import_id": import_id, "name": rules.DATA_MIGRATION, "revision": 2, "digest": "0" * 64})
    assert status == 409
    status, _ok, _ = post(server, token, "confirm", {
        "import_id": import_id, "name": rules.DATA_MIGRATION, "revision": 2, "digest": view["current"]["digest"],
    })  # fmt: skip
    assert status == 200
    assert [r["state"] for r in request(server, "GET", f"/api/deliverables/draft?import_id={import_id}&name={rules.DATA_MIGRATION}")[1]["revisions"]] == ["confirmed", "draft"]

    items = f"report,spec:엔티티관계모형기술서,draft:{rules.DATA_MIGRATION}"
    status, data, headers = request(server, "GET", f"/api/deliverables/package.zip?import_id={import_id}&items={items}&html=0")
    assert status == 200 and headers["Content-Type"] == "application/zip"
    assert headers["Content-Disposition"].startswith('attachment; filename="deliverables-')
    assert import_id not in headers["Content-Disposition"]
    with zipfile.ZipFile(io.BytesIO(data)) as zipped:
        assert f"deliverables/{rules.DATA_MIGRATION}.md" in zipped.namelist()
        assert "고친 내용" in zipped.read(f"deliverables/{rules.DATA_MIGRATION}.md").decode()


def test_a_start_that_differs_from_the_preview_sends_nothing(page):
    server, _web, fake, import_id, token = page
    preview = post(server, token, "preview", {"import_id": import_id, "name": rules.USER_GUIDE})[1]
    changed = (
        deliverable_drafts.preview_key("0" * 64, preview["provider"], preview["model"], preview["effort"]),
        deliverable_drafts.preview_key(preview["input_digest"], preview["provider"], "other-model", preview["effort"]),
    )
    for key in changed:
        status, value, _ = post(server, token, "start", {"import_id": import_id, "name": rules.USER_GUIDE, "preview_key": key})
        assert status == 409 and "다시 확인" in value["error"]
    status, value, _ = post(server, token, "start", {"import_id": import_id, "name": rules.USER_GUIDE})
    assert status == 400
    assert fake.calls == []


def test_a_value_registered_after_saving_is_masked_and_blocks_confirming(page, monkeypatch):
    server, _web, _fake, import_id, token = page
    generate(server, token, import_id, rules.DATA_MIGRATION)
    monkeypatch.setattr(deliverable_drafts, "registered_secrets", lambda root: ("이관 순서",))
    view = request(server, "GET", f"/api/deliverables/draft?import_id={import_id}&name={rules.DATA_MIGRATION}")[1]
    assert view["masked"] is True and "이관 순서" not in view["current"]["content"]
    status, value, _ = post(server, token, "confirm", {
        "import_id": import_id, "name": rules.DATA_MIGRATION, "revision": 1, "digest": view["current"]["digest"],
    })  # fmt: skip
    assert status == 409 and "가려진 내용으로 저장" in value["error"]
    status, saved, _ = post(server, token, "save", {
        "import_id": import_id, "name": rules.DATA_MIGRATION, "expected_revision": 1,
        "content": view["current"]["content"], "checks": view["current"]["checks"],
    })  # fmt: skip
    assert status == 200
    view = request(server, "GET", f"/api/deliverables/draft?import_id={import_id}&name={rules.DATA_MIGRATION}")[1]
    assert view["masked"] is False
    assert post(server, token, "confirm", {
        "import_id": import_id, "name": rules.DATA_MIGRATION, "revision": saved["revision"], "digest": view["current"]["digest"],
    })[0] == 200  # fmt: skip


def test_errors_keep_their_status(page, monkeypatch):
    server, _web, _fake, import_id, token = page
    assert request(server, "GET", "/api/deliverables/bootstrap?import_id=missing")[0] == 404
    assert request(server, "GET", "/api/deliverables/status?import_id=missing")[0] == 404
    assert request(server, "GET", "/api/deliverables/status?import_id=../x")[0] == 400
    assert request(server, "GET", f"/api/deliverables/draft?import_id={import_id}&name=other")[0] == 400
    assert post(server, token, "cancel", {"import_id": import_id, "job_id": "DLV-none"})[0] == 404
    assert request(server, "GET", f"/api/deliverables/package.zip?import_id={import_id}&items=spec:../x")[0] == 400
    assert request(server, "GET", "/api/deliverables/other")[0] == 400
    assert post(server, token, "other", {"import_id": import_id})[0] == 400
    assert post(server, "wrong", "save", {"import_id": import_id})[0] == 403
    monkeypatch.setattr(deliverable_drafts, "require_readable", unreadable_db_password)
    status, value, _ = request(server, "GET", f"/api/deliverables/package.zip?import_id={import_id}&items=report")
    assert status == 409 and "OS 저장소" in value["error"]


def test_session_and_origin_boundaries(page):
    server, _web, _fake, import_id, _token = page
    port = server.server_address[1]
    zip_path = f"/api/deliverables/package.zip?import_id={import_id}&items=report"
    for path in ("/deliverables", "/api/deliverables/bootstrap", zip_path):
        assert request(server, "GET", path, connection=Anonymous)[0] in {401, 403}
        assert request(server, "GET", path, headers={"Cookie": "devroster_session_x=wrong"}, connection=Anonymous)[0] in {401, 403}
    navigate = {"Sec-Fetch-Mode": "navigate", "Sec-Fetch-Dest": "document"}
    assert request(server, "GET", zip_path, headers=dict(navigate, **{"Sec-Fetch-Site": "cross-site"}))[0] == 403
    assert request(server, "GET", zip_path, headers=dict(navigate, **{"Sec-Fetch-Site": "same-site"}))[0] == 403
    assert request(server, "GET", zip_path, headers={"Origin": "http://evil.test"})[0] == 403
    assert request(server, "GET", zip_path, headers={"Host": f"evil.test:{port}"})[0] in {400, 403}
    assert request(server, "GET", "/deliverables", headers=dict(navigate, **{"Sec-Fetch-Site": "same-site"}))[0] == 200


def test_a_workspace_without_records_opens_empty_and_creates_nothing(tmp_path):
    root = tmp_path / "fresh"
    root.mkdir()
    web = DeliverablesWeb(root, generator=Fake(ANSWER), ai_settings=False)
    server = make_server(web)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        status, boot, _ = request(server, "GET", "/api/deliverables/bootstrap")
        assert status == 200 and boot["imports"] == [] and boot["selected"] is None
        for path in ("/deliverables", "/deliverables.js", "/deliverables.css"):
            assert request(server, "GET", path)[0] == 200
    finally:
        server.shutdown()
        server.server_close()
        web.close()
        thread.join(timeout=3)
    assert list(root.iterdir()) == []


class _Probe(LocalWeb):
    prefix = page = "probe"

    def get(self, action, query):
        if action == "zip":
            return b"PK", "application/zip", "probe.zip"
        if action == "png":
            return b"\x89PNG", "image/png"
        raise StudioError("없음", 409)


class _StudioProbe(_Probe):
    keep_studio_status = True


@pytest.mark.parametrize(("web", "expected"), [(_Probe, 400), (_StudioProbe, 409)])
def test_studio_status_is_kept_only_where_a_page_asks_for_it(tmp_path, web, expected):
    instance = web(tmp_path)
    server = make_server(instance)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        assert request(server, "GET", "/api/probe/missing")[0] == expected
        _status, _data, headers = request(server, "GET", "/api/probe/zip")
        assert headers["Content-Disposition"] == 'attachment; filename="probe.zip"'
        _status, _data, headers = request(server, "GET", "/api/probe/png")
        assert headers["Content-Type"].startswith("image/png") and "Content-Disposition" not in headers
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=3)


def test_every_read_response_is_masked_but_keeps_the_ids_the_page_sends_back(page, monkeypatch):
    server, _web, _fake, import_id, token = page
    generate(server, token, import_id, rules.DATA_MIGRATION)
    values = ("Project", "STUDIO-001", "이관 순서", "원본 DB 접속 정보")
    monkeypatch.setattr(deliverable_drafts, "registered_secrets", lambda root: values)
    for path in (
        "/api/deliverables/bootstrap?import_id=" + import_id,
        "/api/deliverables/status?import_id=" + import_id,
        f"/api/deliverables/draft?import_id={import_id}&name={rules.DATA_MIGRATION}",
    ):
        status, value, _ = request(server, "GET", path)
        assert status == 200
        text = json.dumps(value, ensure_ascii=False)
        assert all(v not in text for v in values), (path, text)
    boot = request(server, "GET", "/api/deliverables/bootstrap?import_id=" + import_id)[1]
    assert boot["selected"] == import_id and boot["imports"][0]["id"] == import_id
    preview = post(server, token, "preview", {"import_id": import_id, "name": rules.DATA_MIGRATION})[1]
    assert all(v not in json.dumps(preview, ensure_ascii=False) for v in values)
    monkeypatch.setattr(deliverable_drafts, "require_readable", unreadable_db_password)
    assert request(server, "GET", "/api/deliverables/bootstrap?import_id=" + import_id)[0] == 409


def test_reading_never_writes_the_studio_db(workspace):  # noqa: F811
    fake = Fake(ANSWER)
    drafts, import_id = ready(workspace, fake)
    job = drafts.start(import_id, rules.USER_GUIDE)
    from test_deliverable_drafts import wait as wait_job

    wait_job(drafts, job)
    with drafts.store.transaction() as db:  # A job whose session ended, not yet recorded.
        db.execute("UPDATE deliverable_jobs SET state='running' WHERE id=?", (job,))
        db.execute("UPDATE leases SET expires_at=1 WHERE resource=?", ("deliverable:" + job,))
    path = drafts.store.path

    def snapshot():
        with sqlite3.connect(path) as db:
            rows = [
                db.execute(f"SELECT * FROM {table} ORDER BY rowid").fetchall()
                for table in ("sqlite_master", "deliverable_jobs", "deliverable_documents", "leases", "events")
            ]
        return rows, path.stat().st_mode, path.parent.stat().st_mode

    before = snapshot()
    web = DeliverablesWeb(workspace[0], generator=fake, ai_settings=False)
    server = make_server(web)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        boot = request(server, "GET", "/api/deliverables/bootstrap?import_id=" + import_id)[1]
        row = next(r for r in boot["drafts"] if r["name"] == rules.USER_GUIDE)
        assert row["job"]["state"] == "failed" and "중단" in row["job"]["message"]
        request(server, "GET", "/api/deliverables/status?import_id=" + import_id)
        request(server, "GET", f"/api/deliverables/draft?import_id={import_id}&name={rules.USER_GUIDE}")
        request(server, "GET", f"/api/deliverables/package.zip?import_id={import_id}&items=report")
        post(server, boot["token"], "preview", {"import_id": import_id, "name": rules.USER_GUIDE})
        assert snapshot() == before
    finally:
        server.shutdown()
        server.server_close()
        web.close()
        thread.join(timeout=3)
    assert snapshot() == before


def test_a_masked_tool_name_still_starts_and_ids_holding_a_value_are_masked(page, monkeypatch):
    server, _web, _fake, import_id, token = page
    preview = post(server, token, "preview", {"import_id": import_id, "name": rules.USER_GUIDE})[1]
    shown = preview["provider"]
    assert shown
    monkeypatch.setattr(deliverable_drafts, "registered_secrets", lambda root: (shown, import_id[:8]))
    preview = post(server, token, "preview", {"import_id": import_id, "name": rules.USER_GUIDE})[1]
    assert preview["provider"] == "****" and shown not in json.dumps(preview)
    status, _started, _ = post(server, token, "start", {"import_id": import_id, "name": rules.USER_GUIDE, "preview_key": preview["preview_key"]})
    assert status == 200
    boot = request(server, "GET", "/api/deliverables/bootstrap?import_id=" + import_id)[1]
    assert import_id[:8] not in json.dumps(boot)  # An id holding a registered value is masked too.
