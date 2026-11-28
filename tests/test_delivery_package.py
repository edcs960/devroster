"""The delivery ZIP of one handoff (T-13 4/5): chosen files, draft marking, baseline, masking."""

import hashlib
import html
import io
import json
import zipfile

import pytest
from test_deliverable_drafts import DOCUMENTS, Fake, ready, wait
from test_project_journey import workspace  # noqa: F401  (pytest fixture)

from agent_dev.adapters import deliverable_drafts, delivery_package, delivery_report
from agent_dev.adapters.studio_store import open_read_only
from agent_dev.domain import deliverables as rules
from agent_dev.domain.studio import StudioError

ANSWER = {"content": "## 개요\n이관 순서", "checks": ["원본 DB 접속 정보"]}


def unreadable_db_password(root):
    from agent_dev.adapters.secrets import SecretsUnreadable

    raise SecretsUnreadable(["DB_PASSWORD"])


def unzip(data):
    with zipfile.ZipFile(io.BytesIO(data)) as zipped:
        return {name: zipped.read(name) for name in zipped.namelist()}


def drafted(workspace, confirm=()):  # noqa: F811
    drafts, import_id = ready(workspace, Fake(ANSWER))
    for name in (rules.DATA_MIGRATION, rules.TEST_PLAN):
        assert wait(drafts, drafts.start(import_id, name))["state"] == "done"
    for name in confirm:
        current = drafts.view(import_id, name)["current"]
        drafts.confirm(import_id, name, current["revision"], current["digest"])
    return drafts, import_id


def test_only_chosen_files_with_drafts_marked_and_hashes_of_the_bytes(workspace):  # noqa: F811
    drafts, import_id = drafted(workspace, confirm=(rules.TEST_PLAN,))
    items = f"report,spec:엔티티관계모형기술서,spec:코드공통코드정의서,draft:{rules.DATA_MIGRATION},draft:{rules.TEST_PLAN}"
    data, filename = delivery_package.build(workspace[0], import_id, items)
    assert filename.startswith("deliverables-") and filename.endswith(".zip") and import_id not in filename
    files = unzip(data)
    assert sorted(files) == sorted(
        [
            "index.md", "manifest.json",
            "reports/시험실행수용기준근거결과서.md", "reports/시험실행수용기준근거결과서.html",
            "documents/엔티티관계모형기술서.md", "documents/엔티티관계모형기술서.html",
            "documents/코드공통코드정의서.md", "documents/코드공통코드정의서.html",
            f"deliverables/{rules.DATA_MIGRATION}.md", f"deliverables/{rules.DATA_MIGRATION}.html",
            f"deliverables/{rules.TEST_PLAN}.md", f"deliverables/{rules.TEST_PLAN}.html",
        ]
    )  # fmt: skip
    draft_md = files[f"deliverables/{rules.DATA_MIGRATION}.md"].decode()
    assert "> 초안 — 확정하지 않은 문서입니다 (r1" in draft_md
    assert "## 확인 필요\n\n- 원본 DB 접속 정보" in draft_md
    assert '<p class="draft">초안 — 확정하지 않은 문서입니다</p>' in files[f"deliverables/{rules.DATA_MIGRATION}.html"].decode()
    confirmed = files[f"deliverables/{rules.TEST_PLAN}.md"].decode()
    assert "> 확정 r1 · 확정: local-user" in confirmed and "초안" not in confirmed.split("\n")[2]
    assert "## 검증 명령과 시험 단계" in confirmed  # The code-written gate table travels with it.
    assert 'class="draft"' not in files[f"deliverables/{rules.TEST_PLAN}.html"].decode()
    assert "작성하지 않음 자리 문서" in files["documents/코드공통코드정의서.md"].decode()

    manifest = json.loads(files["manifest.json"])
    listed = {entry["path"]: entry for entry in manifest["files"]}
    assert set(listed) == set(files) - {"index.md", "manifest.json"}
    for path, entry in listed.items():
        assert entry["sha256"] == hashlib.sha256(files[path]).hexdigest()
    current = drafts.view(import_id, rules.DATA_MIGRATION)["current"]
    assert listed[f"deliverables/{rules.DATA_MIGRATION}.md"]["source_digest"] == current["digest"]
    assert listed[f"deliverables/{rules.DATA_MIGRATION}.md"]["state"] == "초안"
    assert listed[f"deliverables/{rules.TEST_PLAN}.md"]["state"] == "확정"
    assert listed["documents/코드공통코드정의서.md"]["state"] == "작성하지 않음"
    baseline = manifest["baseline"]
    assert baseline["import_id"] == import_id and baseline["spec_revision"] == 1
    assert baseline["profiles"] == [{"version": 1, "digest": baseline["profiles"][0]["digest"]}]
    assert len(manifest["sources"]) == 2
    index = files["index.md"].decode()
    assert "**초안**" in index and "한 시점의 기록은 아닙니다" in index


def test_markdown_only_and_the_pinned_profile_after_settings_change(workspace):  # noqa: F811
    _drafts, import_id = drafted(workspace)
    root, repo = workspace[0], workspace[1]
    pinned = delivery_report.build(root, import_id)["meta"]["profiles"]
    version = repo.db.rows("SELECT version FROM projects WHERE id='P1'")[0]["version"]
    assert repo.revise_profile("P1", {"repositories": {}, "verification": {"commands": []}}, version) == 2
    data, _name = delivery_package.build(root, import_id, "report", with_html=False)
    files = unzip(data)
    assert sorted(files) == ["index.md", "manifest.json", "reports/시험실행수용기준근거결과서.md"]
    assert json.loads(files["manifest.json"])["baseline"]["profiles"] == pinned


def strings(value):
    if isinstance(value, dict):
        for k, v in value.items():
            yield str(k)
            yield from strings(v)
    elif isinstance(value, list):
        for item in value:
            yield from strings(item)
    else:
        yield str(value)


def test_registered_values_are_masked_in_every_file_and_every_encoding(workspace, monkeypatch):  # noqa: F811
    hostile = 'p&<"word|x'
    documents = dict(DOCUMENTS, 사용자인터페이스설계서="화면 " + hostile)
    drafts, import_id = ready(workspace, Fake({"content": "## 개요\n이관 순서 " + hostile, "checks": [hostile]}), documents=documents)
    assert wait(drafts, drafts.start(import_id, rules.DATA_MIGRATION))["state"] == "done"
    values = ("메모 목록 화면", "이관 순서", "STUDIO-001", hostile)
    monkeypatch.setattr(deliverable_drafts, "registered_secrets", lambda root: values)
    monkeypatch.setattr(delivery_report, "registered_secrets", lambda root: values)
    items = f"report,spec:사용자인터페이스설계서,draft:{rules.DATA_MIGRATION}"
    data, filename = delivery_package.build(workspace[0], import_id, items)
    files = unzip(data)
    for name, raw in files.items():
        text = raw.decode()
        readings = [text, html.unescape(text), text.replace("\\|", "|").replace("\\", "\\")]
        if name.endswith(".json"):
            readings += list(strings(json.loads(text)))
        for reading in readings:
            for value in values:
                assert value not in reading, (name, value)
    assert all(value not in filename for value in values)


def test_nothing_is_written_while_a_registered_value_cannot_be_read(workspace, monkeypatch):  # noqa: F811
    _drafts, import_id = drafted(workspace)
    monkeypatch.setattr(deliverable_drafts, "require_readable", unreadable_db_password)
    with pytest.raises(StudioError, match="OS 저장소") as error:
        delivery_package.build(workspace[0], import_id, "report")
    assert error.value.status == 409


def test_items_come_from_the_catalogues_only(workspace):  # noqa: F811
    _drafts, import_id = drafted(workspace)
    for items in ("", ",", "spec:../../etc/passwd", "draft:없는문서", "report,../x", "spec:", "everything", None):
        with pytest.raises(StudioError):
            delivery_package.build(workspace[0], import_id, items)
    with pytest.raises(StudioError, match="초안이 아직 없는") as error:
        delivery_package.build(workspace[0], import_id, f"draft:{rules.USER_GUIDE}")
    assert error.value.status == 409
    assert delivery_package.items_of("report, report ,spec:시험시나리오") == ["report", "spec:시험시나리오"]


def test_reading_the_studio_side_creates_nothing(tmp_path):
    root = tmp_path / "empty"
    root.mkdir()
    assert open_read_only(root) is None
    with pytest.raises(StudioError, match="Studio에서 찾을 수 없습니다"):
        deliverable_drafts.package_sources(root, {"id": "I", "source_studio_id": "S", "spec_digest": "d"}, [])
    assert list(root.iterdir()) == []


def test_a_studio_db_from_before_the_drafts_table_reads_as_no_drafts(workspace):  # noqa: F811
    _drafts, import_id = drafted(workspace)
    from agent_dev.adapters.studio_store import StudioStore

    store = StudioStore(workspace[0])
    with store.transaction() as db:
        db.execute("DROP TABLE deliverable_documents")
    report = delivery_report.build(workspace[0], import_id)
    imported = {"id": import_id, "source_studio_id": report["meta"]["studio_project"], "spec_digest": report["meta"]["spec_digest"]}
    spec, drafts, _read = deliverable_drafts.package_sources(workspace[0], imported, list(rules.NAMES))
    assert spec["revision"] == 1 and drafts == {}


def test_describe_lists_documents_without_text(workspace):  # noqa: F811
    _drafts, import_id = drafted(workspace)
    info = delivery_package.describe(workspace[0], import_id)
    states = {doc["name"]: doc["state"] for doc in info["documents"]}
    assert states["코드공통코드정의서"] == "skipped" and states["엔티티관계모형기술서"] == "written"
    assert "content" not in json.dumps(info) and info["spec_revision"] == 1
    assert info["report"]["requirements"] >= 1
