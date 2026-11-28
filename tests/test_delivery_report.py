"""The 시험 실행·수용 기준 근거 결과서 assembled from records (T-13, no AI)."""

import json

import pytest
from test_project_journey import prepared, workspace  # noqa: F401  (pytest fixture)

from agent_dev.adapters import delivery_report, traceability
from agent_dev.adapters.artifacts import FilesystemArtifacts
from agent_dev.adapters.state.sqlite.safety import ExecutionSafety
from agent_dev.adapters.verification import VerificationAdapter
from agent_dev.domain.errors import DomainError

CLOCK = lambda: 1_800_000_000.0


def run_with_level(workspace, first, level="unit"):  # noqa: F811
    """Like test_project_journey.actual_run, with a test level set before the snapshot is frozen."""
    root, repo, source, _target = workspace
    task_id = first["selection"]["tasks"][0]["id"]
    design = repo.db.rows("SELECT content FROM design_documents")[0]["content"]
    profile = json.loads(repo.db.rows("SELECT content_json FROM project_profile_versions")[0]["content_json"])
    profile["repositories"]["backend"]["worktree"] = str(source)
    profile["verification"]["commands"][0]["level"] = level
    repo.create_snapshot(task_id, dict(profile, design=design))
    with repo.db.transaction() as conn:
        conn.execute("UPDATE tasks SET state='verifying' WHERE id=?", (task_id,))
    with ExecutionSafety(repo).lease("task:" + task_id) as lease:
        result = VerificationAdapter(repo, FilesystemArtifacts(repo, root / "output")).verify(task_id, lease)
    assert result["passed"]
    return result["run_id"], task_id


def link(workspace, result, run_id, task_id):  # noqa: F811
    _root, repo, _source, target = workspace
    return traceability.create_link(
        repo.db,
        {
            "import_id": result["import_id"], "requirement_id": "REQ-001", "kind": "test", "target_ref": target,
            "task_id": task_id, "module_id": "backend", "criteria_ids": ["REQ-001:AC-01"],
            "verification_run_id": run_id, "request_id": "LINK-1", "expected_version": 0,
        },
    )  # fmt: skip


def test_a_verified_link_proves_only_its_criterion_and_levels_come_from_the_snapshot(workspace):  # noqa: F811
    first, result = prepared(workspace)
    run_id, task_id = run_with_level(workspace, first)
    assert link(workspace, result, run_id, task_id)["state"] == "verified"
    root = workspace[0]
    report = delivery_report.build(root, result["import_id"], clock=CLOCK)
    criteria = {c["id"]: c for r in report["requirements"] for c in r["criteria"]}
    assert criteria["REQ-001:AC-01"]["proven"] and criteria["REQ-001:AC-01"]["label"] == "테스트 실행으로 확인됨"
    assert [c["state"] for i, c in criteria.items() if i != "REQ-001:AC-01"] == ["missing"] * (len(criteria) - 1)
    assert report["summary"]["proven"] == 1 and report["summary"]["criteria"] == len(criteria)
    assert report["summary"]["levels"] == {"unit": {"passed": 1}}
    task = next(t for t in report["tasks"] if t["id"] == task_id)
    assert task["gates"]["tests"][0]["verdict"] == "passed" and task["gates"]["tests"][0]["level"] == "unit"
    assert delivery_report.build(root, result["import_id"], clock=CLOCK) == report  # same records, same report


def test_a_later_skipped_run_is_not_shown_as_passed(workspace):  # noqa: F811
    first, result = prepared(workspace)
    _run_id, task_id = run_with_level(workspace, first)
    repo = workspace[1]
    with repo.db.transaction() as conn:  # a later run where the gate was skipped for no changes
        conn.execute("INSERT INTO verification_runs VALUES('RUN-SKIP',?,'passed','x',?)", (task_id, 1.0))
        conn.execute(
            "INSERT INTO verification_results VALUES('RES-SKIP','RUN-SKIP','acceptance',1,1,NULL,?)",
            (json.dumps({"text": "skipped", "status": "skipped_scope"}),),
        )
        conn.execute(
            "INSERT INTO verification_results VALUES('RES-MISS','RUN-SKIP','unit',0,1,NULL,?)",
            (json.dumps({"text": "Required gate missing."}),),
        )
    report = delivery_report.build(workspace[0], result["import_id"], clock=CLOCK)
    task = next(t for t in report["tasks"] if t["id"] == task_id)
    assert task["run"]["id"] == "RUN-SKIP"  # last stored run (insertion order), though its time is older
    assert task["gates"]["tests"][0]["verdict"] == "skipped_scope"
    assert [r["gate"] for r in task["gates"]["other"]] == ["unit"]
    assert report["summary"]["levels"] == {"unit": {"skipped_scope": 1}}
    markdown = delivery_report.render_markdown(report)
    assert "변경이 없어 실행하지 않음" in markdown and "필수 검증 결과 없음" in markdown


def test_a_task_without_a_snapshot_has_no_invented_commands(workspace):  # noqa: F811
    _first, result = prepared(workspace)
    report = delivery_report.build(workspace[0], result["import_id"], clock=CLOCK)
    assert report["tasks"] and all(task["gates"] is None for task in report["tasks"])
    assert report["summary"]["levels"] == {}
    assert "승인 스냅샷이 없어" in delivery_report.render_markdown(report)


def test_review_decisions_are_history_and_html_escapes_everything(workspace):  # noqa: F811
    first, result = prepared(workspace)
    _run_id, task_id = run_with_level(workspace, first)
    repo = workspace[1]
    with repo.db.transaction() as conn:
        conn.execute(
            "INSERT INTO review_decisions(id,task_id,evidence_digest,kind,actor,decision,note,created_at) "
            "VALUES('RD1',?,'d','screen','<script>alert(1)</script>','approved','',1.0)",
            (task_id,),
        )
    report = delivery_report.build(workspace[0], result["import_id"], clock=CLOCK)
    task = next(t for t in report["tasks"] if t["id"] == task_id)
    assert task["decisions"][0]["kind"] == "실제 화면 검토" and task["decisions"][0]["decision"] == "승인"
    page = delivery_report.render_html(report)
    assert "<script>" not in page and "&lt;script&gt;" in page
    assert "검토 결정 이력(인수시험 결과가 아님)" in page
    assert "인수시험 기록" in page  # the limits are always printed


def test_registered_secret_values_never_reach_the_report(workspace, monkeypatch):  # noqa: F811
    first, result = prepared(workspace)
    run_with_level(workspace, first)
    monkeypatch.setattr(delivery_report, "registered_secrets", lambda root: ("acceptance",))
    report = delivery_report.build(workspace[0], result["import_id"], clock=CLOCK)
    text = delivery_report.render_markdown(report) + delivery_report.render_html(report)
    assert "acceptance" not in json.dumps(report, ensure_ascii=False) and "acceptance" not in text


def test_an_unknown_import_or_workspace_fails_without_creating_anything(tmp_path, workspace):  # noqa: F811
    with pytest.raises(DomainError, match="인계"):
        delivery_report.build(workspace[0], "NO-SUCH-IMPORT", clock=CLOCK)
    empty = tmp_path / "empty"
    empty.mkdir()
    with pytest.raises(DomainError, match="개발 기록"):
        delivery_report.build(empty, "ANY", clock=CLOCK)
    assert list(empty.iterdir()) == []




@pytest.mark.parametrize("secret", ["unit", "passed", "verified"])
def test_a_secret_equal_to_a_verdict_code_still_renders(workspace, monkeypatch, secret):  # noqa: F811
    first, result = prepared(workspace)
    run_with_level(workspace, first)
    monkeypatch.setattr(delivery_report, "registered_secrets", lambda root: (secret,))
    report = delivery_report.build(workspace[0], result["import_id"], clock=CLOCK)
    assert "단위 시험" in delivery_report.render_markdown(report)
    assert "실행·통과" in delivery_report.render_html(report)


def test_markdown_shows_requirement_text_as_text_not_markup(workspace):  # noqa: F811
    first, _result = prepared(workspace)
    run_with_level(workspace, first)
    report = delivery_report.assemble(
        {
            "import": {"id": "I", "project_id": "P", "source_studio_id": "S", "spec_digest": "d", "mock_digest": "m"},
            "requirements": [{"id": "REQ-9", "content": {"title": "제목\n\n## 실행으로 입증된 수용 기준: 999", "acceptance": ['<img src="https://x.invalid/a.png">']}}],
            "links": [],
            "extra": [],
        },
        CLOCK(),
        "test",
    )
    markdown = delivery_report.render_markdown(report)
    assert "\n## 실행으로 입증된 수용 기준" not in markdown and "\\#\\# 실행으로" in markdown
    assert "<img" not in markdown and "&lt;img" in markdown
