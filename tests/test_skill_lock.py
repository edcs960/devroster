"""T-113: the skills a task was approved with stay what it runs with."""

import json
import os
import shutil
import sys
from pathlib import Path

import pytest
from t75_skill_fixture import skill
from test_budget_pause import GRAPH, PRICE, Runner, git

from agent_dev.adapters import skill_lock, skill_references
from agent_dev.adapters.task_queries import TaskQueries
from agent_dev.adapters.workflow_runtime import WorkflowRuntime


def make(tmp_path, graph=None, skills=True, body="본문"):
    """A task approved with one project skill (with a reference file); the work folder is the
    ``source`` repository's worktree."""
    source = tmp_path / "source"
    source.mkdir()
    (source / "source.txt").write_text("base", encoding="utf-8")
    git(source, "init", "-q")
    git(source, "add", "-A")
    git(source, "-c", "user.name=T", "-c", "user.email=t@example.test", "commit", "-qm", "base")
    root = tmp_path / "app"
    (root / "config").mkdir(parents=True)
    (root / "config/runtime.json").write_text(json.dumps({"orchestrator_v2": {"execute": True}}), encoding="utf-8")
    if skills:
        skill(root, "style", "코드 스타일", "", body, references=[("naming.md", "# 이름\n복수형\n")])
    runtime = WorkflowRuntime(root)
    runtime.store.register_project("P", "Project", {
        "repositories": {"source": {"path": str(source), "allowed_paths": ["source.txt", ".ai/skills/**"]}},
        "phases": [{"id": "developer", "capabilities": ["code.write"]}, {"id": "developer2", "capabilities": ["code.write"]}],
        "verification": {"commands": [{"name": "unit", "repository": "source", "command": [sys.executable, "-c", "print(1)"]}],
                         "required_gates": ["unit"]},
        "usage_policy": {"price_book": PRICE},
        **({"workflow": {"document": graph}} if graph else {}),
    })  # fmt: skip
    runtime.store.design("P", "D", "## Scope\nS\n## Acceptance\nA\n## Constraints\nC")
    runtime.store.approve("design", "D", 1, "user")
    runtime.store.create_plan("P", "PLAN", "D", 1, [{"id": "T", "title": "Execution task"}])
    runtime.store.approve("plan", "PLAN", 1, "user")
    runtime.store.create_snapshot("T", runtime.resolve_snapshot("T"))
    return runtime


def worktree(runtime):
    return Path(runtime.store.snapshot("T")["resolved"]["repositories"]["source"]["worktree"])


class EditsSkills(Runner):
    """The first call writes into the work folder's .ai/skills (what a role could do)."""

    def execute(self, request):
        result = super().execute(request)
        if len(self.calls) == 1:
            target = Path(json.loads(request.context)["repositories"]["source"]["worktree"]) / ".ai/skills/new/SKILL.md"
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text("---\nname: new\ndescription: x\n---\n", encoding="utf-8")
        return result


def reasons(runtime):
    return [row["code"] for row in TaskQueries(runtime.root).explain("T")["reasons"]]


def test_approval_records_every_work_folder(tmp_path):
    runtime = make(tmp_path)
    lock = runtime.store.snapshot("T")["resolved"]["skill_lock"]
    assert lock["worktrees"] == {"source": skill_lock.ABSENT}  # the repository has no .ai/skills yet
    assert lock["source"] not in (None, skill_lock.ABSENT)


@pytest.mark.parametrize("graph", [None, GRAPH], ids=["phases", "workflow-graph"])
def test_a_step_that_edits_the_work_folder_skills_stops_the_next_call(tmp_path, graph):
    runtime = make(tmp_path, graph)
    runner = EditsSkills()
    first = runtime.execute("T", "run-1", runner=runner)
    assert first["state"] == "blocked" and len(runner.calls) == 1  # no second AI call
    assert "SKILLS_CHANGED" in reasons(runtime)
    check = [json.loads(r["payload_json"]) for r in runtime.store.db.rows(
        "SELECT payload_json FROM events WHERE aggregate_id='T' AND kind='SkillCheck'")][-1]  # fmt: skip
    assert check["files"]["source"] and ".ai/skills/new" in check["files"]["source"][0]
    resumed = runtime.execute("T", "run-2", runner=runner)  # the user saw it: continue (U2)
    assert resumed["state"] != "blocked" and len(runner.calls) > 1
    assert runtime.store.db.rows("SELECT 1 FROM events WHERE aggregate_id='T' AND kind='SkillCheckAccepted'")


def test_a_change_after_the_stop_is_not_accepted_by_the_resume(tmp_path):
    runtime = make(tmp_path)
    runner = EditsSkills()
    runtime.execute("T", "run-1", runner=runner)
    (worktree(runtime) / ".ai/skills/new/SKILL.md").write_text("changed again", encoding="utf-8")
    again = runtime.execute("T", "run-2", runner=runner)
    assert again["state"] == "blocked" and len(runner.calls) == 1  # saw something else: stop again
    third = runtime.execute("T", "run-3", runner=runner)
    assert third["state"] != "blocked"


def test_editing_the_project_skills_after_approval_only_notes_it(tmp_path):
    runtime = make(tmp_path)
    (runtime.project_root / ".ai/skills/style/SKILL.md").write_text("---\nname: style\ndescription: 새\n---\n", encoding="utf-8")
    runner = Runner()
    assert runtime.execute("T", "run-1", runner=runner)["state"] != "blocked"
    notes = runtime.store.db.rows("SELECT 1 FROM events WHERE aggregate_id='T' AND kind='SkillSourceChanged'")
    assert len(notes) == 1  # once per new content (U1)


def clear(path):
    for item in [path, *path.rglob("*")]:
        if not item.is_symlink():
            item.chmod(0o700 if item.is_dir() else 0o600)
    shutil.rmtree(path)


def test_a_cleared_copy_is_rebuilt_without_stopping(tmp_path):
    runtime = make(tmp_path)
    clear(skill_references.cache() / "project")
    assert runtime.execute("T", "run-1", runner=Runner())["state"] != "blocked"
    item = runtime.store.snapshot("T")["resolved"]["project_skills"]["items"]["style"]
    assert skill_references.usable(item, skill_references.cache())


def test_a_copy_that_cannot_be_rebuilt_stops_and_a_resume_goes_on_without_it(tmp_path):
    runtime = make(tmp_path)
    clear(skill_references.cache() / "project")
    (runtime.project_root / ".ai/skills/style/references/naming.md").write_text("다른 내용", encoding="utf-8")
    runner = Runner()
    first = runtime.execute("T", "run-1", runner=runner)
    assert first["state"] == "blocked" and runner.calls == [] and "SKILL_UNAVAILABLE" in reasons(runtime)
    assert runtime.execute("T", "run-2", runner=runner)["state"] != "blocked"
    context = json.loads(runtime.artifacts.context("T", "developer"))
    assert all(s["name"] != "style" for s in context.get("project_skills", []))  # continued without it (U3)


def test_a_rebuild_never_writes_a_value_registered_after_approval(tmp_path, monkeypatch):
    runtime = make(tmp_path)
    clear(skill_references.cache() / "project")
    monkeypatch.setattr(runtime.store, "secrets", ("복수형",))
    runner = Runner()
    assert runtime.execute("T", "run-1", runner=runner)["state"] == "blocked" and runner.calls == []
    project = skill_references.cache() / "project"
    assert not project.exists() or not [p for p in project.rglob("naming.md")]  # nothing written, not even staged


def test_a_copy_approved_before_a_key_format_was_known_stops_then_goes_on_without_it(tmp_path, monkeypatch):
    """T-133: a skill approved by an older version whose body holds a key in a format masked
    now is not handed to the AI CLI; the run stops before any call and a resume goes on
    without that skill."""
    from agent_dev.domain import content

    with monkeypatch.context() as patch:
        patch.setattr(content, "_SECRET_TEXT", content._STORED_TEXT)  # as an earlier version masked
        runtime = make(tmp_path, body="키 " + "AKIA" + "QWERTYUIOPASDFGH")
    item = runtime.store.snapshot("T")["resolved"]["project_skills"]["items"]["style"]
    assert not skill_references.usable(item, skill_references.cache())
    runner = Runner()
    assert runtime.execute("T", "run-1", runner=runner)["state"] == "blocked" and runner.calls == []
    assert "SKILL_UNAVAILABLE" in reasons(runtime)
    assert runtime.execute("T", "run-2", runner=runner)["state"] != "blocked"
    context = json.loads(runtime.artifacts.context("T", "developer"))
    assert all(s["name"] != "style" for s in context.get("project_skills", []))


def test_backup_and_restore_still_work_for_data_stored_before_a_key_format_was_known(tmp_path, monkeypatch):
    """T-133: rows an earlier version stored hold keys in formats it did not mask; backing up
    that workspace and restoring a bundle made before the upgrade are not refused for it."""
    from agent_dev.adapters import backup
    from agent_dev.domain import content

    with monkeypatch.context() as patch:
        patch.setattr(content, "_SECRET_TEXT", content._STORED_TEXT)
        make(tmp_path, body="키 " + "AKIA" + "QWERTYUIOPASDFGH")
        backup.create_bundle(tmp_path / "app", tmp_path / "before.zip")
    backup.create_bundle(tmp_path / "app", tmp_path / "after.zip")
    backup.restore_bundle(tmp_path / "before.zip", tmp_path / "restored")
    assert (tmp_path / "restored").is_dir()


def test_backup_checks_still_refuse_the_earlier_formats_but_not_the_newer_ones():
    """T-153: the backup check keeps exactly the formats masked before T-133."""
    from agent_dev.adapters import backup
    from agent_dev.domain import content

    assert content._EARLIER_FORMATS == (r"sk-[A-Za-z0-9_-]{12,}", r"gh[pousr]_[A-Za-z0-9_]{12,}")
    assert backup.changed_secret("token sk-" + "proj-ABCDEFGHIJKLMNOP", ())
    assert backup.changed_secret(json.dumps({"k": "ghp_" + "ABCDEFGHIJKLMNOPQRST"}), ())
    assert not backup.changed_secret("key " + "AKIA" + "QWERTYUIOPASDFGH", ())
    assert backup.changed_secret("registered-value-123", ("registered-value-123",))


def test_old_snapshots_are_never_checked(tmp_path, monkeypatch):
    runtime = make(tmp_path)
    resolved = runtime.store.snapshot("T")["resolved"]
    resolved.pop("skill_lock")
    monkeypatch.setattr(runtime.store, "snapshot", lambda task_id: {"resolved": resolved, "digest": "x"})
    (worktree(runtime) / ".ai/skills/x").mkdir(parents=True)
    assert runtime.store.skill_lock.check("T") == (False, None)


@pytest.mark.skipif(os.name == "nt", reason="symbolic links need privileges on Windows")
def test_fingerprint_sees_links_and_refuses_oversized_folders(tmp_path):
    folder = tmp_path / "skills"
    folder.mkdir()
    (folder / "a.md").write_text("a", encoding="utf-8")
    first = skill_lock.fingerprint(folder)
    (folder / "link").symlink_to(tmp_path)
    assert skill_lock.fingerprint(folder) not in (first, None)
    (folder / "big.bin").write_bytes(b"x" * (skill_lock.MAX_BYTES + 1))
    assert skill_lock.fingerprint(folder) is None
    assert skill_lock.fingerprint(tmp_path / "missing") == skill_lock.ABSENT


def test_an_altered_catalog_cache_is_not_granted(tmp_path):
    folder = tmp_path / "cache" / "abc" / "alpha"
    folder.mkdir(parents=True)
    (folder / "SKILL.md").write_text("x", encoding="utf-8")
    from agent_dev.adapters.skill_store import tree_digest

    item = {"path": str(folder), "tree_digest": tree_digest(folder)}
    resolved = {"approved_skills": {"items": {"alpha": item}}}
    assert skill_references.dirs(resolved) == [str(folder)]
    (folder / "SKILL.md").write_text("tampered", encoding="utf-8")
    assert skill_references.dirs(resolved) == []


def test_every_adapter_call_checks_the_lock_repairs_included(tmp_path):
    from types import SimpleNamespace

    from agent_dev.adapters.cli_runner import CliRunnerAdapter
    from agent_dev.domain.errors import DomainError

    calls = []

    def gate():
        calls.append(1)
        raise DomainError(skill_lock.ErrorCode.POLICY_VIOLATION, skill_lock.CHANGED)

    adapter = CliRunnerAdapter("claude_cli", {"skill_gate": gate}, tmp_path)
    started = []
    adapter.runner.run = lambda *a: started.append(a) or ""
    request = SimpleNamespace(purpose="repair", attempt_id="a", phase_id="developer", task=SimpleNamespace(definition={}))
    with pytest.raises(DomainError, match="SKILLS_CHANGED"):
        adapter._call({}, {}, {}, "{}", request)
    assert calls and started == []


@pytest.mark.skipif(os.name == "nt", reason="symbolic links need privileges on Windows")
def test_freeze_refuses_a_linked_project_folder_before_creating_anything(tmp_path):
    from agent_dev.domain.errors import DomainError

    cache, outside = tmp_path / "cache", tmp_path / "outside"
    cache.mkdir()
    outside.mkdir()
    (cache / "project").symlink_to(outside)
    folder = skill(tmp_path / "p", "s", "d", "", "body")
    with pytest.raises(DomainError, match="캐시 밖"):
        skill_references.freeze(cache, folder, "s", (folder / "SKILL.md").read_text(encoding="utf-8"), [])
    assert list(outside.iterdir()) == []


def test_concurrent_freezes_of_one_copy_all_succeed(tmp_path):
    import threading

    folder = skill(tmp_path / "p", "s", "d", "", "body", references=[("a.md", "a")])
    from agent_dev.adapters import ai_rules

    item = ai_rules.read_skills(tmp_path / "p")["items"]["s"]
    results, errors = [], []

    def run():
        try:
            results.append(skill_references.freeze(tmp_path / "cache", folder, "s", item["text"], item["references"]))
        except Exception as exc:  # noqa: BLE001 -- collected and asserted below
            errors.append(exc)

    threads = [threading.Thread(target=run) for _ in range(4)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert errors == [] and len({r["folder"] for r in results}) == 1


def test_read_skills_refuses_a_huge_folder_before_reading_it(tmp_path, monkeypatch):
    from agent_dev.adapters import ai_rules, skill_store
    from agent_dev.domain.errors import DomainError

    folder = skill(tmp_path, "s", "d", "", "body")
    (folder / "huge.bin").write_bytes(b"x" * (ai_rules.MAX_SKILL_FOLDER_BYTES + 1))
    monkeypatch.setattr(ai_rules, "tree_digest", lambda *a, **k: pytest.fail("read before the size check"), raising=False)
    monkeypatch.setattr(skill_store, "tree_digest", lambda *a, **k: pytest.fail("read before the size check"))
    with pytest.raises(DomainError, match="1MiB"):
        ai_rules.read_skills(tmp_path)


def test_an_unreadable_work_folder_always_stops(tmp_path, monkeypatch):
    runtime = make(tmp_path)
    monkeypatch.setattr(skill_lock, "fingerprint", lambda folder: None)  # over the limits now
    assert runtime.store.skill_lock.check("T")[0] == skill_lock.CHANGED
    summary = runtime.store.skill_lock.check("T")[1]
    runtime.store.skill_lock.accept("T", summary)
    assert runtime.store.skill_lock.check("T")[0] == skill_lock.CHANGED  # never accepted for good


@pytest.mark.skipif(os.name == "nt", reason="POSIX permissions")
def test_a_sub_folder_that_cannot_be_listed_makes_the_fingerprint_unknown(tmp_path):
    folder = tmp_path / "skills"
    (folder / "locked").mkdir(parents=True)
    (folder / "locked" / "a.md").write_text("a", encoding="utf-8")
    (folder / "locked").chmod(0o000)
    try:
        assert skill_lock.fingerprint(folder) is None
    finally:
        (folder / "locked").chmod(0o700)


def test_a_rebuild_reads_the_masks_of_the_current_call(tmp_path):
    runtime = make(tmp_path)
    clear(skill_references.cache() / "project")
    with pytest.raises(skill_lock.DomainError, match="SKILL_UNAVAILABLE"):
        skill_lock.stop_if_needed(runtime.store, "T", lambda: ("복수형",))  # registered mid-run
    project = skill_references.cache() / "project"
    assert not project.exists() or not list(project.rglob("naming.md"))


def test_skills_continued_without_are_not_granted_again(tmp_path):
    from agent_dev.adapters.skill_store import tree_digest

    folder = tmp_path / "cache" / "abc" / "alpha"
    folder.mkdir(parents=True)
    (folder / "SKILL.md").write_text("x", encoding="utf-8")
    resolved = {"approved_skills": {"items": {"alpha": {"path": str(folder), "tree_digest": tree_digest(folder)}}}}
    assert skill_references.dirs(resolved, (), {"project:alpha"}) == [str(folder)]  # another skill
    assert skill_references.dirs(resolved, (), {"catalog:alpha"}) == []


def test_an_optional_review_never_swallows_a_skill_stop():
    import inspect

    from agent_dev.adapters import runner_registry

    assert '"SKILLS_CHANGED", "SKILL_UNAVAILABLE"' in inspect.getsource(runner_registry)


@pytest.mark.skipif(os.name == "nt", reason="POSIX permissions")
def test_an_unreachable_parent_is_unknown_not_absent(tmp_path):
    parent = tmp_path / ".ai"
    (parent / "skills").mkdir(parents=True)
    parent.chmod(0o000)
    try:
        assert skill_lock.fingerprint(parent / "skills") is None
    finally:
        parent.chmod(0o700)


def test_the_grant_list_is_made_after_a_rebuild(tmp_path):
    runtime = make(tmp_path)
    clear(skill_references.cache() / "project")
    resolved = runtime.store.snapshot("T")["resolved"]
    granted = runtime.store.skill_lock.granted(resolved, "T", lambda: ())
    assert resolved["project_skills"]["items"]["style"]["folder"] in granted


def test_a_session_with_dropped_skills_is_not_resumed(tmp_path):
    runtime = make(tmp_path)
    runtime.store.event("T", "SkillsDropped", {"names": ["style"]})
    rows = runtime.store.db.rows("SELECT MAX(version) AS v FROM events WHERE aggregate_id='T' AND kind='SkillsDropped'")
    assert rows[0]["v"]  # resume_session compares role results against this version


def test_link_names_with_spaces_never_collide(tmp_path):
    if os.name == "nt":
        pytest.skip("symbolic links need privileges on Windows")
    one, two = tmp_path / "one", tmp_path / "two"
    one.mkdir()
    two.mkdir()
    (one / ".a b").symlink_to("c")
    (two / ".a").symlink_to("b c")
    assert skill_lock.fingerprint(one) != skill_lock.fingerprint(two)


class CommitsSkills(Runner):
    """The first call writes into the work folder's .ai/skills and commits it (a role or hook could)."""

    def execute(self, request):
        result = super().execute(request)
        if len(self.calls) == 1:
            folder = Path(json.loads(request.context)["repositories"]["source"]["worktree"])
            target = folder / ".ai/skills/새 스킬/SKILL.md"
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text("---\nname: new\ndescription: x\n---\n", encoding="utf-8")
            git(folder, "add", "-A")
            git(folder, "-c", "user.name=t", "-c", "user.email=t@localhost", "commit", "-qm", "skill")
        return result


def test_a_committed_skill_change_is_listed_not_an_empty_list(tmp_path):
    """T-117: the reason names the changed files even when the change was already committed."""
    runtime = make(tmp_path)
    runtime.execute("T", "run-1", runner=CommitsSkills())
    assert "SKILLS_CHANGED" in reasons(runtime)
    check = [json.loads(r["payload_json"]) for r in runtime.store.db.rows(
        "SELECT payload_json FROM events WHERE aggregate_id='T' AND kind='SkillCheck'")][-1]  # fmt: skip
    assert check["files"]["source"] == [".ai/skills/새 스킬/SKILL.md"], check["files"]


def test_a_path_too_long_for_the_system_gets_its_own_advice():
    import errno

    from agent_dev.adapters.skill_references import _copy_failed

    long_path = "/x" * 200
    message = str(_copy_failed(OSError(errno.ENAMETOOLONG, "File name too long", long_path)))
    assert "너무 길어(400자)" in message and "DEVROSTER_HOME" in message and "File name" not in message
    other = str(_copy_failed(OSError(errno.EACCES, "Permission denied", "/m/skills")))
    assert "스킬 사본을 만들지 못했습니다" in other and "너무 길어" not in other
    windows = OSError(errno.ENOENT, "path", "C:\\" + "a" * 250)
    windows.winerror = 3  # "path not found" on a path past MAX_PATH
    assert "너무 길거나" in str(_copy_failed(windows)) and "너무 길어(" not in str(_copy_failed(windows))  # not certain


def test_a_skill_s_allowed_tools_is_not_read_anywhere():
    """T-117 / ADR 0013: a skill's ``allowed-tools`` never widens a role; it is not read at all yet.
    Reading it later must only narrow (role policy ∩ skill), and this test is the reminder."""
    root = Path(__file__).resolve().parents[1] / "agent_dev"
    readers = [p for p in root.rglob("*.py") if "allowed-tools" in p.read_text(encoding="utf-8")
               or "allowed_tools" in p.read_text(encoding="utf-8")]  # fmt: skip
    assert readers == [], readers
