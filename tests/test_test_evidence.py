"""Verdicts a delivery report may show, and the optional test level of verification commands."""

import json
import subprocess
import sys

import pytest

from agent_dev.adapters.project_setup import ProjectSetup
from agent_dev.adapters.workflow_runtime import WorkflowRuntime
from agent_dev.adapters.worktrees import skipped_gate_evidence
from agent_dev.domain import test_evidence as te
from agent_dev.domain.errors import DomainError


def row(gate, passed, code, text="", status=None):
    evidence = {"text": text, **({"status": status} if status else {})}
    return {"gate": gate, "passed": passed, "exit_code": code, "evidence": json.dumps(evidence)}


def test_a_gate_skipped_for_no_changes_is_not_a_passed_test():
    legacy = skipped_gate_evidence("frontend", {"base_commit": "0123456789abcdef"})
    assert te.gate_verdict(row("unit", True, None, legacy)) == te.SKIPPED_SCOPE  # rows from before the status
    assert te.gate_verdict(row("unit", True, None, "anything", status=te.SKIPPED_SCOPE)) == te.SKIPPED_SCOPE
    assert te.gate_verdict(row("unit", True, None, "Skipped: something else")) == "unknown"
    assert te.gate_verdict(row("unit", True, 0, "ok")) == "passed"
    assert te.gate_verdict(row("unit", False, 1, "boom")) == "failed"
    assert te.gate_verdict(row("unit", False, None, "Required gate missing.")) == "missing_required"
    assert te.gate_verdict({"gate": "unit", "passed": 1, "exit_code": 0, "evidence": "plain old text"}) == "passed"


def test_gate_verdicts_follow_the_approved_commands_and_keep_other_rows_apart():
    commands = [
        {"name": "unit", "level": "unit", "required": True},
        {"name": "e2e", "level": "system"},
        {"name": "lint", "level": "check", "required": False},
        {"name": "old"},  # approved before levels existed
    ]
    rows = [
        row("unit", True, 0),
        row("lint", False, 2),
        row("hook:format", True, 0),
        row("source_unchanged", False, None, "Verification changed executable source."),
    ]
    result = te.gate_verdicts(commands, rows)
    assert [(t["name"], t["level"], t["verdict"]) for t in result["tests"]] == [
        ("unit", "unit", "passed"),
        ("e2e", "system", "not_run"),
        ("lint", "check", "failed"),
        ("old", te.UNCLASSIFIED, "not_run"),
    ]
    assert [r["gate"] for r in result["hooks"]] == ["hook:format"]
    assert [r["gate"] for r in result["internal"]] == ["source_unchanged"]
    assert result["other"] == []
    assert te.LEVEL_LABELS[te.UNCLASSIFIED] == "미분류"


def test_only_a_re_evaluated_verified_link_is_proven():
    assert te.proven("verified")
    for state in ("mapped", "stale", "missing", "historical", "retired", "unchanged_reference", "source_unavailable", None):
        assert not te.proven(state)
    assert te.trace_verdict("stale") == "근거가 현재 코드·요구사항과 다름"
    assert te.trace_verdict("nonsense") == "판정할 수 없음"


def test_review_decisions_are_a_decision_history_not_acceptance_tests():
    history = te.decision_history(
        [{"kind": "screen", "decision": "rejected", "actor": "local-user", "created_at": 1.0, "evidence_digest": "d"}]
    )
    assert history == [
        {"kind": "실제 화면 검토", "decision": "수정 요청", "actor": "local-user", "at": 1.0, "evidence_digest": "d"}
    ]


def _project(tmp_path):
    root = tmp_path / "project"
    (root / "app").mkdir(parents=True)
    (root / "app/a.txt").write_text("a", encoding="utf-8")
    subprocess.run(["git", "init", "-q"], cwd=root, check=True)
    subprocess.run(["git", "add", "-A"], cwd=root, check=True)
    subprocess.run(
        ["git", "-c", "user.name=T", "-c", "user.email=t@example.test", "commit", "-qm", "base"], cwd=root, check=True
    )
    settings = ProjectSetup(root).read()
    settings["create_directories"] = True
    settings["modules"] = [{"id": "app", "path": "app", "preset": "generic", "allowed_paths": ["src"], "base_ref": "HEAD"}]
    settings["verification"] = [
        {"name": "unit", "module": "app", "command": [sys.executable, "-c", "print(1)"], "cwd": ".", "required": True, "timeout_seconds": 20}
    ]
    return root, settings


def profile_gate(root):
    return ProjectSetup(root).current_profile()[2]["verification"]["commands"][0]


def test_level_is_stored_only_when_set_and_unknown_levels_are_refused(tmp_path):
    root, settings = _project(tmp_path)
    ProjectSetup(root).save(settings)
    plain = profile_gate(root)
    assert "level" not in plain
    again = ProjectSetup(root).read()
    again["verification"][0]["level"] = ""  # what the screen sends for 미분류
    ProjectSetup(root).save(again)
    assert profile_gate(root) == plain
    assert "level" not in ProjectSetup(root).read()["verification"][0]
    leveled = ProjectSetup(root).read()
    leveled["verification"][0]["level"] = "integration"
    ProjectSetup(root).save(leveled)
    assert profile_gate(root)["level"] == "integration"
    assert ProjectSetup(root).read()["verification"][0]["level"] == "integration"
    wrong = ProjectSetup(root).read()
    wrong["verification"][0]["level"] = "acceptance"
    with pytest.raises(DomainError, match="시험 단계"):
        ProjectSetup(root).save(wrong)


def test_a_level_added_later_does_not_reach_an_approved_snapshot(tmp_path):
    root, settings = _project(tmp_path)
    service = ProjectSetup(root)
    service.save(settings)
    runtime = WorkflowRuntime(root)
    project = service.read()["project_id"]
    runtime.store.design(project, "D", "## Scope\nFixture\n## Acceptance\nRuns\n## Constraints\nNone")
    runtime.store.approve("design", "D", 1, "user")
    runtime.store.create_plan(project, "P", "D", 1, [{"id": "T", "title": "Fixture"}])
    runtime.store.approve("plan", "P", 1, "user")
    runtime.store.create_snapshot("T", runtime.resolve_snapshot("T"))
    leveled = service.read()
    leveled["verification"][0]["level"] = "unit"
    service.save(leveled)
    commands = runtime.store.snapshot("T")["resolved"]["verification"]["commands"]
    assert te.level_of(commands[0]) == te.UNCLASSIFIED


@pytest.mark.parametrize("level", [[], {}, 3, "acceptance", None])
def test_a_malformed_level_reads_as_unclassified_and_is_named(level):
    command = {"name": "unit", "level": level}
    assert te.level_of(command) == te.UNCLASSIFIED
    assert te.invalid_levels([command]) == ["unit"]
    assert te.gate_verdicts([command], [])["tests"][0]["level"] == te.UNCLASSIFIED
    assert te.invalid_levels([{"name": "ok", "level": "unit"}, {"name": "none"}]) == []


def test_a_profile_from_the_cli_with_a_malformed_level_cannot_be_frozen(tmp_path):
    root, settings = _project(tmp_path)
    service = ProjectSetup(root)
    service.save(settings)
    runtime = WorkflowRuntime(root)
    project = service.read()["project_id"]
    profile = service.current_profile()[2]
    profile["verification"]["commands"][0]["level"] = ["unit"]  # what an unchecked CLI profile could hold
    version = runtime.store.db.rows("SELECT version FROM projects WHERE id=?", (project,))[0]["version"]
    runtime.store.revise_profile(project, profile, version)
    runtime.store.design(project, "D", "## Scope\nFixture\n## Acceptance\nRuns\n## Constraints\nNone")
    runtime.store.approve("design", "D", 1, "user")
    runtime.store.create_plan(project, "P", "D", 1, [{"id": "T", "title": "Fixture"}])
    runtime.store.approve("plan", "P", 1, "user")
    with pytest.raises(DomainError, match="시험 단계"):
        runtime.resolve_snapshot("T")
