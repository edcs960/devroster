"""T-75: skills in three levels for new tasks; tasks approved before keep their prompts."""

import json
from pathlib import Path

pytest_plugins = ["test_workflow_runtime"]

from t75_skill_fixture import graph, hashes, write_skills
from test_workflow_dag import prepare

from agent_dev.adapters import skill_references
from agent_dev.adapters.ai_rules import PROJECT_SKILLS_RULE_V2

OLD = Path(__file__).with_name("fixtures") / "t75_old_snapshot"
NEW_KEYS = ("references", "reference_warnings", "has_scripts", "folder", "frozen_digest")


def as_before(runtime, monkeypatch):
    resolve = runtime.resolve_snapshot

    def old(task_id):
        value = resolve(task_id)
        value.pop("skill_loading")
        value.pop("skill_lock")  # T-113: newer than this fixture
        value["builtin_skills"]["items"].pop("evidence-check", None)
        for item in value["project_skills"]["items"].values():
            for key in NEW_KEYS:
                item.pop(key, None)
        return value

    monkeypatch.setattr(runtime, "resolve_snapshot", old)


def test_a_task_approved_before_keeps_its_skill_prompts_byte_for_byte(runtime, tmp_path, monkeypatch):
    write_skills(runtime.project_root)
    as_before(runtime, monkeypatch)
    prepare(runtime, graph())
    expected = json.loads((OLD / "hashes.json").read_text(encoding="utf-8"))
    assert hashes(runtime, tmp_path) == expected
    developer = json.loads(runtime.artifacts.context("DAG", "developer"))
    assert any("instructions_omitted" in s for s in developer["project_skills"])  # the fixture covers it


def test_a_new_task_lists_reference_files_of_an_approved_copy(runtime):
    write_skills(runtime.project_root)
    prepare(runtime, graph())
    resolved = runtime.store.snapshot("DAG")["resolved"]
    assert resolved["skill_loading"] == 1
    item = resolved["project_skills"]["items"]["api-style"]
    assert [r["path"] for r in item["references"]] == ["references/errors.txt", "references/naming.md"]
    assert item["has_scripts"] is True
    folder = Path(item["folder"])
    assert folder.is_relative_to(skill_references.cache())
    assert sorted(p.relative_to(folder).as_posix() for p in folder.rglob("*") if p.is_file()) == [
        "SKILL.md", "references/errors.txt", "references/naming.md"]  # never scripts/  # fmt: skip
    developer = json.loads(runtime.artifacts.context("DAG", "developer"))
    assert developer["project_skills_rule"] == PROJECT_SKILLS_RULE_V2
    entry = next(s for s in developer["project_skills"] if s["name"] == "api-style")
    assert entry["folder"] == item["folder"] and len(entry["references"]) == 2
    omitted = next(s for s in developer["project_skills"] if "instructions_omitted" in s)
    assert "folder의 SKILL.md" in omitted["instructions_omitted"]
    assert item["folder"] in skill_references.dirs(resolved)


def test_an_altered_copy_is_not_handed_out(runtime):
    write_skills(runtime.project_root)
    prepare(runtime, graph())
    resolved = runtime.store.snapshot("DAG")["resolved"]
    folder = Path(resolved["project_skills"]["items"]["api-style"]["folder"])
    target = folder / "references" / "naming.md"
    target.chmod(0o644)
    target.write_text("changed", encoding="utf-8")
    entry = next(s for s in json.loads(runtime.artifacts.context("DAG", "developer"))["project_skills"]
                 if s["name"] == "api-style")  # fmt: skip
    assert "folder" not in entry and entry["references_unavailable"] == skill_references.UNAVAILABLE
    assert str(folder) not in skill_references.dirs(resolved)


def test_a_session_sends_each_project_skill_once_with_its_body(runtime):
    write_skills(runtime.project_root)
    prepare(runtime, graph())
    value = json.loads(runtime.artifacts.session_context("DAG", "analysis", ["planner", "architect"]))
    assert set(value["project_skills"]) == {"api-style", "big-one", "big-two"}
    assert [n["project_skill_names"] for n in value["nodes"]] == [["big-one", "big-two"], ["api-style", "big-one", "big-two"]]
    bodies = sum(len(s.get("instructions", "").encode()) for s in value["project_skills"].values())
    assert bodies <= 48 * 1024


def test_a_session_with_unusable_copies_never_points_at_the_work_folder(runtime):
    import shutil

    write_skills(runtime.project_root)
    prepare(runtime, graph())
    project = skill_references.cache() / "project"
    for item in project.rglob("*"):
        item.chmod(0o700 if item.is_dir() else 0o600)
    shutil.rmtree(project)  # the cache was cleared after approval
    raw = runtime.artifacts.session_context("DAG", "analysis", ["planner", "architect"])
    value = json.loads(raw)
    omitted = [s for s in value["project_skills"].values() if "instructions_omitted" in s]
    assert omitted and all("path의" not in s["instructions_omitted"] for s in omitted)
    assert all("folder" not in s for s in value["project_skills"].values())
