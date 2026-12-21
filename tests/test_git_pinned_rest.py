"""T-160 PR-3c-2b: the rest of what reads a task worktree names its own Git folders (git_store.Pin):
the skill check's changed-file list, putting files back after a refused change, the ignore check
before a structured edit, preparing a worktree that is already there, the security scan's base
files, the traceability screen's commit view and the held ignored-watch check. A ``.git`` an
isolated preview still running replaces after every check changes none of what they show or
write, and another repository is left as it was."""

import json
import os
import subprocess
from pathlib import Path

import pytest
from test_git_pinned import _USER, POSIX, _replace, _state, home, made  # noqa: F401  (fixtures)
from test_workflow_runtime import git

from agent_dev.adapters import (
    git_store,
    ignored_git,
    ignored_watch,
    review_scan,
    role_execution,
    skill_lock,
    traceability,
)
from agent_dev.adapters.ignored_common import IgnoredWalkTooLarge
from agent_dev.domain.errors import DomainError

KINDS = ["other-repository", "sibling", pytest.param("a-folder", marks=POSIX), "deleted"]


def _skill(folder, name, commit=True):
    target = Path(folder) / ".ai" / "skills" / name / "SKILL.md"
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(f"---\nname: {name}\ndescription: x\n---\n", encoding="utf-8")
    if commit:
        git(folder, "add", "-A")
        git(folder, *_USER, "commit", "-q", "-m", name)


def _files(binding):
    return skill_lock.SkillLock._files(None, {"repositories": {"a": binding}}, ["a"])["a"]  # type: ignore[arg-type]


@pytest.mark.parametrize("kind", KINDS)
def test_the_skill_check_lists_the_task_s_own_changes_after_git_is_replaced(made, kind):  # noqa: F811
    binding = made["bindings"]["a"]
    worktree = Path(binding["worktree"])
    _skill(worktree, "committed")
    _skill(worktree, "edited", commit=False)
    _skill(made["other"], "elsewhere")  # what the other repository's git would list
    expected = _files(binding)
    assert sorted(expected) == [".ai/skills/committed/SKILL.md", ".ai/skills/edited/SKILL.md"]
    before = _state(made["other"])
    _replace(made, kind)
    assert _files(binding) == expected
    assert _state(made["other"]) == before
    assert sorted(p.name for p in made["marks"].iterdir()) == []


@POSIX
def test_the_skill_check_reads_no_git_through_a_worktree_made_a_link(made, tmp_path):  # noqa: F811
    binding = made["bindings"]["a"]
    worktree = Path(binding["worktree"])
    worktree.rename(tmp_path / "moved")
    worktree.symlink_to(Path(made["bindings"]["b"]["worktree"]))
    assert _files(binding) == ["작업 폴더의 Git 폴더를 확인하지 못해 목록을 읽지 않았습니다"]


@pytest.mark.parametrize("kind", KINDS)
def test_a_refused_change_is_put_back_from_the_task_s_own_objects_after_git_is_replaced(made, kind, tmp_path):  # noqa: F811
    bindings = {"a": made["bindings"]["a"]}
    worktree = Path(bindings["a"]["worktree"])
    role_execution.save_baseline(bindings, "A-1", role_execution.capture(bindings))
    (worktree / "a.txt").write_text("refused\n", encoding="utf-8")
    (worktree / "new.txt").write_text("new\n", encoding="utf-8")
    before = _state(made["other"])
    _replace(made, kind)
    baseline = role_execution.load_baseline(bindings, "A-1")
    role_execution.restore_paths(bindings, baseline, {"a": ["a.txt", "new.txt"]}, tmp_path / "copies")
    assert (worktree / "a.txt").read_text(encoding="utf-8") == "a\n"
    assert not (worktree / "new.txt").exists()
    assert (tmp_path / "copies" / "a" / "a.txt").read_text(encoding="utf-8") == "refused\n"
    assert _state(made["other"]) == before
    assert sorted(p.name for p in made["marks"].iterdir()) == []


@pytest.mark.parametrize("kind", KINDS)
def test_the_ignore_check_before_a_structured_edit_reads_the_task_s_settings(made, kind):  # noqa: F811
    binding = made["bindings"]["a"]
    root, pinned = Path(binding["worktree"]).resolve(), git_store.pin(binding, "a")
    (made["common"] / "info").mkdir(exist_ok=True)
    (made["common"] / "info" / "exclude").write_text("*.log\n", encoding="utf-8")  # the repository's own
    expected = role_execution.ignored_paths(root, ["a.txt", "x.log"], pinned)
    assert expected == ["x.log"]
    _replace(made, kind)
    assert role_execution.ignored_paths(root, ["a.txt", "x.log"], pinned) == expected


@POSIX
def test_preparing_a_worktree_already_there_asks_its_own_git_folders(made, monkeypatch):  # noqa: F811
    calls = []
    real = subprocess.Popen

    class Recording(real):  # type: ignore[misc, valid-type]
        def __init__(self, args, *rest, **options):
            calls.append((list(args), dict(options.get("env") or {})))
            super().__init__(args, *rest, **options)

    monkeypatch.setattr(subprocess, "Popen", Recording)
    pinned = git_store.pin(made["bindings"]["a"], "a")
    again = made["manager"].prepare("T-1", {"a": {"path": str(made["source"])}})["a"]
    assert again["worktree"] == made["bindings"]["a"]["worktree"]
    asked = [env for argv, env in calls if "--show-current" in argv]
    assert asked and all(env.get("GIT_DIR") == str(pinned.admin) for env in asked)


def test_a_binding_without_its_common_folder_finds_the_same_pin(made):  # noqa: F811
    """A binding recorded before prepare kept the common folder finds it from the source checkout,
    never from the worktree's ``.git``, which a role may have replaced."""
    binding = made["bindings"]["a"]
    older = {key: value for key, value in binding.items() if key != "common_dir"}
    expected = git_store.pin(binding, "a")
    assert git_store.pin(older, "a") == expected
    _replace(made, "other-repository")
    assert git_store.pin(older, "a") == expected
    source = git_store.pin({"worktree": str(made["source"])})  # a repository's own checkout
    assert source.admin == source.common and os.path.samefile(source.admin, made["common"])


@pytest.mark.parametrize("kind", ["other-repository", pytest.param("a-folder", marks=POSIX)])
def test_the_scan_stages_the_task_s_base_files_after_git_is_replaced(made, kind, monkeypatch):  # noqa: F811
    from agent_dev.adapters import scan_staging

    binding = made["bindings"]["a"]
    worktree, pinned = Path(binding["worktree"]), git_store.pin(binding, "a")
    (made["other"] / "a.txt").write_text("other\n", encoding="utf-8")
    git(made["other"], *_USER, "commit", "-q", "-am", "other")
    staged = []
    monkeypatch.setattr(scan_staging, "add", lambda _staged, path, data: staged.append((path, data)))

    def base():
        staged.clear()
        assert review_scan._stage_base(object(), worktree, binding["base_commit"], ["a.txt"], pinned)
        return list(staged)

    expected = base()
    assert expected == [("a.txt", b"a\n")]
    _replace(made, kind)
    assert base() == expected
    assert sorted(p.name for p in made["marks"].iterdir()) == []


class _Result:
    def __init__(self, row):
        self.row = row

    def fetchone(self):
        return self.row


class _Connection:
    def execute(self, sql, arguments=()):
        return _Result({"content": "design"} if "design_documents" in sql else {"id": "L"})

    def close(self):
        return None


class _Db:
    def connect(self):
        return _Connection()


# No "sibling" case: a sibling task shares the common Git folder, so the same full SHA shows the
# same text with or without the pin and could not tell them apart (T-184).
@pytest.mark.parametrize("kind", ["other-repository", pytest.param("a-folder", marks=POSIX)])
def test_the_traceability_commit_view_shows_the_task_s_commit(made, kind, monkeypatch):  # noqa: F811
    binding = made["bindings"]["a"]
    worktree = Path(binding["worktree"])
    (worktree / "a.txt").write_text("task\n", encoding="utf-8")
    git(worktree, *_USER, "commit", "-q", "-am", "task work")
    link = {"kind": "commit", "target_ref": git(worktree, "rev-parse", "HEAD")}  # read in the task's repository only
    monkeypatch.setattr(traceability, "_evaluate", lambda conn, db, row: dict(link))
    monkeypatch.setattr(traceability, "_context", lambda conn, found: ({"design_id": "D", "design_version": 1}, {}, None, {}, binding))
    monkeypatch.setattr(traceability, "_secrets", lambda db: ())
    expected = traceability.detail(_Db(), "L")["commit"]
    assert "task work" in expected
    before = _state(made["other"])
    _replace(made, kind)
    assert traceability.detail(_Db(), "L")["commit"] == expected
    assert _state(made["other"]) == before


@pytest.mark.parametrize("ref", ["HEAD", "HEAD~1", "--output=OUT", "-p", "a" * 39, "a" * 40 + "\n", "a" * 41])
def test_a_stored_commit_link_that_is_not_a_full_id_never_reaches_git(made, monkeypatch, tmp_path, ref):  # noqa: F811
    """T-184: a commit link stored before the check, edited in the database, or saved without a
    repository binding is checked again before ``git show``: never read as an option or a range."""
    binding = made["bindings"]["a"]
    out = tmp_path / "written-by-git"
    link = {"kind": "commit", "target_ref": ref.replace("OUT", str(out))}
    ran = []
    monkeypatch.setattr(traceability, "_evaluate", lambda conn, db, row: dict(link))
    monkeypatch.setattr(traceability, "_context", lambda conn, found: ({"design_id": "D", "design_version": 1}, {}, None, {}, binding))
    monkeypatch.setattr(traceability, "_secrets", lambda db: ())
    monkeypatch.setattr(traceability.subprocess, "run", lambda *a, **k: ran.append(a) or pytest.fail("git ran"))
    assert traceability.detail(_Db(), "L")["commit"] == "저장된 커밋 값이 전체 Git SHA가 아니라 보여 주지 않았습니다."
    assert ran == [] and not out.exists()
    for bound in (binding, None):  # saving one is refused with or without a repository binding
        with pytest.raises(DomainError, match="전체 Git SHA"):
            traceability._mapped_digest(dict(link), bound)


def test_a_full_commit_id_is_passed_after_the_end_of_options(made, monkeypatch):  # noqa: F811
    binding = made["bindings"]["a"]
    head = git(Path(binding["worktree"]), "rev-parse", "HEAD")
    monkeypatch.setattr(traceability, "_evaluate", lambda conn, db, row: {"kind": "commit", "target_ref": head})
    monkeypatch.setattr(traceability, "_context", lambda conn, found: ({"design_id": "D", "design_version": 1}, {}, None, {}, binding))
    monkeypatch.setattr(traceability, "_secrets", lambda db: ())
    seen = []
    real = traceability.subprocess.run
    monkeypatch.setattr(traceability.subprocess, "run", lambda argv, **k: seen.append(list(argv)) or real(argv, **k))
    assert head in traceability.detail(_Db(), "L")["commit"]
    (argv,) = [a for a in seen if "show" in a]
    assert argv[-2:] == ["--end-of-options", head + "^{commit}"]


@pytest.mark.parametrize("target", ["blob", "missing"])
def test_a_full_id_that_is_not_a_commit_here_shows_a_notice(made, monkeypatch, target):  # noqa: F811
    """T-184: a blob or tree id would show content past the path checks, and an unknown id made
    the view fail; both show a notice instead."""
    binding = made["bindings"]["a"]
    worktree = Path(binding["worktree"])
    (worktree / "a.txt").write_text("blob body\n", encoding="utf-8")
    git(worktree, *_USER, "commit", "-q", "-am", "with a blob")
    ref = git(worktree, "rev-parse", "HEAD:a.txt") if target == "blob" else "1" * 40
    monkeypatch.setattr(traceability, "_evaluate", lambda conn, db, row: {"kind": "commit", "target_ref": ref})
    monkeypatch.setattr(traceability, "_context", lambda conn, found: ({"design_id": "D", "design_version": 1}, {}, None, {}, binding))
    monkeypatch.setattr(traceability, "_secrets", lambda db: ())
    assert traceability.detail(_Db(), "L")["commit"] == "저장소에서 이 커밋을 찾을 수 없어 보여 주지 않았습니다."


@pytest.mark.parametrize("kind", ["fake-admin", "other-repository", "sibling", "deleted"])
def test_a_held_git_item_is_judged_on_the_task_s_own_settings_after_git_is_replaced(made, kind):  # noqa: F811
    """A held refusal waits for the user to put Git items back: a ``.git`` pointed elsewhere
    afterwards (a folder of the role's own, another repository, a sibling task) or removed is
    itself the item still changed, and the settings there are never read as the repository's."""
    binding = made["bindings"]["a"]
    worktree = Path(binding["worktree"])
    items = ignored_git.git_state(worktree.resolve(), git_store.pin(binding, "a"))["items"]
    held = {"a": {"git": dict(items)}}
    assert ignored_watch.still_held({"a": binding}, held) == {}
    git(made["other"], "config", "core.abbrev", "12")  # settings of its own a read of it would find
    if kind == "fake-admin":
        fake = worktree / "fake-admin"
        fake.mkdir()
        (fake / "commondir").write_text(f"{fake}\n", encoding="utf-8")
        (fake / "config").write_text("[core]\n\tfsmonitor = /bin/sh\n", encoding="utf-8")
        (fake / "config.worktree").write_text("[core]\n\tfsmonitor = /bin/sh\n", encoding="utf-8")
        (worktree / ".git").write_text(f"gitdir: {fake}\n", encoding="utf-8")
    else:
        _replace(made, kind)
    if kind == "deleted":  # no Git folder named: refused as unreadable, as before the pin
        with pytest.raises(IgnoredWalkTooLarge):
            ignored_watch.still_held({"a": binding}, held)
        return
    left = ignored_watch.still_held({"a": binding}, held)
    assert left["a"]["git"] == [".git"], json.dumps(left)


@POSIX  # a file name with "*" cannot be made on Windows
def test_a_linked_file_named_like_a_glob_shows_only_its_own_diff(tmp_path):
    """T-184: the linked path reaches ``git diff`` as a file name, not a glob, so a file literally
    named ``tests/*`` never shows the change of another file such as ``tests/.env``."""
    root = tmp_path / "repo"
    (root / "tests").mkdir(parents=True)
    (root / "tests" / "*").write_text("star\n", encoding="utf-8")
    (root / "tests" / ".env").write_text("TOKEN=before\n", encoding="utf-8")
    git(root, "init", "-q")
    git(root, "add", ".")
    git(root, *_USER, "commit", "-qm", "start")
    (root / "tests" / ".env").write_text("TOKEN=after\n", encoding="utf-8")
    assert traceability._worktree_diff(str(root), "tests/*") == ""
    (root / "tests" / "*").write_text("star changed\n", encoding="utf-8")
    shown = traceability._worktree_diff(str(root), "tests/*")
    assert "star changed" in shown and "TOKEN" not in shown
