"""T-160 PR-3a: a role's worktree is all it writes, its ``.git`` file and repositories of its own
inside it included. No git DevRoster runs there starts a git in a submodule folder (which would
follow that repository's settings, filters included), nothing nested goes out with a publish, and
no git follows a ``.git`` the role pointed elsewhere (git_store)."""

import json
import os
import shutil
from pathlib import Path

import pytest
import test_repository_hooks
import test_workflow_runtime
from test_filters_off import ENTRIES, READS, _git_reads, _read, _Safety, _Store
from test_repository_hooks import _approved
from test_workflow_runtime import git

from agent_dev.adapters import (
    development_review,
    git_store,
    review_scan,
    role_execution,
    traceability,
    worktrees,
)
from agent_dev.adapters.publishing import PublishAdapter
from agent_dev.domain.errors import DomainError
from agent_dev.scm import git_publish

pytestmark = pytest.mark.skipif(os.name == "nt", reason="the planted filter is a POSIX shell script")

_USER = ("-c", "user.name=T", "-c", "user.email=t@example.test")


def _commit(path, *names, message="more"):
    git(path, "add", *names)
    git(path, *_USER, "commit", "-q", "-m", message)


def _marks(repo):
    return sorted(p.name for p in repo["marks"].iterdir())


@pytest.fixture
def home(tmp_path, monkeypatch):
    folder = tmp_path / "home"
    folder.mkdir()
    monkeypatch.setenv("DEVROSTER_HOME", str(folder))
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", os.devnull)
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    return folder


@pytest.fixture
def repo(tmp_path, home):
    """A repository whose base records a submodule ``sub`` (never populated by DevRoster), a task
    worktree, and there what a role can make: ``sub`` a repository of its own whose settings name a
    filter for its file, touched so git reads it again."""
    path, task, marks, other = tmp_path / "repo", tmp_path / "task", tmp_path / "marks", tmp_path / "subrepo"
    marks.mkdir()
    for folder in (path, other):
        folder.mkdir()
        git(folder, "init", "-q", "-b", "main")
        (folder / "a.txt").write_text("a\n", encoding="utf-8")
        _commit(folder, "a.txt")
    sha = git(other, "rev-parse", "HEAD")
    git(path, "update-index", "--add", "--cacheinfo", f"160000,{sha},sub")
    git(path, *_USER, "commit", "-q", "-m", "submodule")
    git(path, "worktree", "add", "-q", "-b", "task/T-1", str(task))
    script = tmp_path / "filter.sh"
    script.write_text(f'#!/bin/sh\ntouch "{marks}/$1"\ncat\n', encoding="utf-8")
    script.chmod(0o700)
    sub = task / "sub"
    git(task, "clone", "-q", str(other), str(sub))  # the role's own repository at the submodule path
    git(sub, "config", "filter.mark.clean", f"{script} clean")
    (sub / ".git" / "info").mkdir(exist_ok=True)
    (sub / ".git" / "info" / "attributes").write_text("a.txt filter=mark\n", encoding="utf-8")
    os.utime(sub / "a.txt", (1, 1))
    return {"path": path, "task": task, "marks": marks, "base": git(path, "rev-parse", "HEAD"), "sub": sub}


def test_a_plain_git_runs_the_filter_of_the_submodule_the_role_made(repo):
    git(repo["task"], "status", "--porcelain")
    assert _marks(repo) == ["clean"]  # what every read below would run without the guard


PUBLISH_READS = ["dirty-paths", "status", "diff-stat", "scan-sub", "traceability-detail-sub"]


@pytest.mark.parametrize("entry", ENTRIES + PUBLISH_READS)
def test_no_read_of_a_work_tree_starts_a_git_in_a_submodule_there(repo, entry):
    if entry == "scan-sub":  # a module whose allowed paths hold the submodule
        review_scan._changes(repo["task"], repo["base"], ["sub"])
    elif entry == "traceability-detail-sub":
        traceability._worktree_diff(str(repo["task"]), "sub")
    elif entry in PUBLISH_READS:
        {"dirty-paths": git_publish.git_dirty_paths, "status": git_publish.git_status,
         "diff-stat": git_publish.git_diff_stat}[entry](repo["task"])  # fmt: skip
    else:
        _read(repo, entry)
    assert _marks(repo) == []


def test_gitmodules_asking_for_the_submodule_to_be_read_is_overridden(repo):
    (repo["task"] / ".gitmodules").write_text('[submodule "sub"]\n\tpath = sub\n\turl = x\n\tignore = none\n', encoding="utf-8")
    git_publish.git_dirty_paths(repo["task"])
    _read(repo, "review-entries")
    assert _marks(repo) == []


def _binding(repo):
    return {"path": str(repo["path"]), "worktree": str(repo["task"]), "branch": "task/T-1",
            "base_commit": repo["base"], "common_dir": str(repo["path"] / ".git"), "default_branch": "main"}  # fmt: skip


def _pin(repo):
    return git_store.pin(_binding(repo))


def test_a_populated_submodule_keeps_the_worktree_and_counts_as_changed(repo):
    binding = _binding(repo)
    assert git_store.populated(_pin(repo)) == ["sub"]
    assert worktrees.WorktreeManager(repo["path"].parent, _Safety()).release(binding).startswith("kept: a submodule")
    rows = worktrees.cleanup_plan(_Store(binding))["worktrees"]
    assert [(r["action"], r["reason"]) for r in rows] == [("keep", git_store.KEEP)]
    assert worktrees.changed_repositories({"r": binding}) == {"r"}
    assert PublishAdapter._local_state(None, binding, {"commit_sha": repo["base"]})[0] is False
    assert repo["task"].is_dir() and _marks(repo) == []


def test_an_empty_submodule_folder_reads_as_before(repo):
    binding = _binding(repo)
    shutil.rmtree(repo["sub"])
    (repo["task"] / "sub").mkdir()
    assert git_store.populated(_pin(repo)) == [] and git_store.nested(_pin(repo), repo["base"]) == []
    assert worktrees.changed_repositories({"r": binding}) == set()
    assert worktrees.WorktreeManager(repo["path"].parent, _Safety()).release(binding) == "removed"


def _nested(repo, change):
    task = repo["task"]
    shutil.rmtree(repo["sub"])
    (task / "sub").mkdir()
    if change == "untracked":
        inner = task / "src" / "x"
        inner.mkdir(parents=True)
        git(inner, "init", "-q", "-b", "main")
        (inner / "y.txt").write_text("y\n", encoding="utf-8")
        _commit(inner, "y.txt")
        return "src/x"
    if change == "moved":
        sha = git(repo["path"], "rev-parse", "HEAD")  # any other commit
        git(task, "update-index", "--cacheinfo", f"160000,{sha},sub")
        git(task, *_USER, "commit", "-q", "-m", "move")
        return "sub"
    if change == "added":
        git(task, "update-index", "--add", "--cacheinfo", f"160000,{repo['base']},lib/new")
        return "lib/new"
    if change == "removed":
        git(task, "rm", "-q", "--cached", "sub")
        return "sub"
    if change in ("gitmodules", "gitmodules-committed"):
        (task / ".gitmodules").write_text('[submodule "sub"]\n\tpath = sub\n\turl = https://example.test/x\n', encoding="utf-8")
        if change == "gitmodules-committed":
            _commit(task, ".gitmodules")
        return ".gitmodules"
    raise AssertionError(change)


@pytest.mark.parametrize("change", ["untracked", "moved", "added", "removed", "gitmodules", "gitmodules-committed"])
def test_what_a_publish_must_not_carry_is_found(repo, change):
    path = _nested(repo, change)
    assert git_store.nested(_pin(repo), repo["base"]) == [path]
    with pytest.raises(DomainError, match="게시하지 않았습니다") as raised:
        git_store.refuse_nested(_binding(repo), "source")
    assert path in str(raised.value)


def test_the_populated_submodule_is_refused_too(repo):
    assert git_store.nested(_pin(repo), repo["base"]) == ["sub"]


# The worktree's own .git, both ways.


def _other_task(repo):
    other = repo["path"].parent / "task2"
    git(repo["path"], "worktree", "add", "-q", "-b", "task/T-2", str(other))
    return other


def _replace_link(repo, kind):
    """What a gate, hook or preview may write in place of the worktree's ``.git`` file."""
    task = repo["task"]
    dotgit = task / ".git"
    if kind == "other-repository":
        target = repo["path"].parent / "elsewhere"
        target.mkdir()
        git(target, "init", "-q", "-b", "main")
        dotgit.write_text(f"gitdir: {target / '.git'}\n", encoding="utf-8")
        return target / ".git"
    if kind == "fake-admin":
        real = Path(dotgit.read_text(encoding="utf-8").split(":", 1)[1].strip())
        fake = task / "admin"
        fake.mkdir()
        for name in ("HEAD", "commondir", "index"):
            (fake / name).write_bytes((real / name).read_bytes())
        (fake / "commondir").write_text(f"{repo['path'] / '.git'}\n", encoding="utf-8")
        (fake / "gitdir").write_text(f"{dotgit}\n", encoding="utf-8")
        dotgit.write_text(f"gitdir: {fake}\n", encoding="utf-8")
        return None
    if kind == "another-task":
        other = _other_task(repo)
        dotgit.write_text((other / ".git").read_text(encoding="utf-8"), encoding="utf-8")
        return None
    if kind == "hard-link":  # another worktree's own .git, the same file under a second name
        other = _other_task(repo)
        dotgit.unlink()
        os.link(other / ".git", dotgit)
        return None
    if kind == "linked-sibling":  # a copy of another task's .git, whose own .git now links to it
        other = _other_task(repo)
        dotgit.write_text((other / ".git").read_text(encoding="utf-8"), encoding="utf-8")
        (other / ".git").unlink()
        os.symlink(dotgit, other / ".git")
        return None
    if kind == "a-folder":
        dotgit.unlink()
        git(task, "init", "-q", "-b", "task/T-1")  # a .git folder of its own
        return task / ".git"
    raise AssertionError(kind)


LINKS = ["other-repository", "fake-admin", "another-task", "hard-link", "linked-sibling", "a-folder"]


def test_the_worktree_s_own_link_passes(repo):
    git_store.own_worktree(_binding(repo), "source")
    main = dict(_binding(repo), worktree=str(repo["path"]))  # the repository's own checkout
    git_store.own_worktree(main, "source")


@pytest.mark.parametrize("kind", LINKS)
def test_a_replaced_git_link_is_refused_before_any_git_follows_it(repo, kind):
    target = _replace_link(repo, kind)
    objects = sorted(p.name for p in (target / "objects").rglob("*")) if target else None
    bindings = {"source": _binding(repo)}
    with pytest.raises(DomainError, match="git worktree repair"):
        git_store.own_worktree(bindings["source"], "source")
    with pytest.raises(DomainError, match="git worktree repair"):
        role_execution.save_baseline(bindings, "A-1", {"source": {}})
    with pytest.raises(DomainError, match="git worktree repair"):
        role_execution.capture(bindings, ignored=True)
    assert worktrees.WorktreeManager(repo["path"].parent, _Safety()).release(bindings["source"]).startswith("kept")
    (row,) = worktrees.cleanup_plan(_Store(bindings["source"]))["worktrees"]
    assert row["action"] == "keep"
    if kind == "fake-admin":  # same branch and Git folder: only the link check stops it, with its own guidance
        assert "git worktree repair" in row["reason"]
    if target:  # the baseline wrote nothing there
        assert sorted(p.name for p in (target / "objects").rglob("*")) == objects


@pytest.fixture
def runtime(tmp_path, home):
    return test_workflow_runtime.runtime.__wrapped__(tmp_path)


class _NestingRunner(test_workflow_runtime.Runner):
    """A role that also makes a repository of its own: its files never show in the role's scope check."""

    def execute(self, request):
        result = super().execute(request)
        inner = Path(json.loads(request.context)["repositories"]["source"]["worktree"]) / "src" / "x"
        inner.mkdir(parents=True)
        git(inner, "init", "-q", "-b", "main")
        return result


def test_the_publish_refuses_a_nested_repository(runtime, monkeypatch):
    monkeypatch.setattr(test_repository_hooks, "Runner", _NestingRunner)
    _approved(runtime, "N")
    publishing = PublishAdapter(runtime, external=lambda arguments: pytest.fail("no GitHub call"))
    for request in ("dry", "local-1"):
        with pytest.raises(DomainError, match="다른 Git 저장소가 있어 게시하지 않았습니다.*src/x"):
            publishing.publish("N", "source", request, dry_run=request == "dry")


def test_the_publish_refuses_a_replaced_link(runtime):
    binding = _approved(runtime, "L")
    publishing = PublishAdapter(runtime, external=lambda arguments: pytest.fail("no GitHub call"))
    dotgit = Path(binding["worktree"]) / ".git"
    real = dotgit.read_text(encoding="utf-8")
    other = _other_task({"path": Path(binding["path"])})
    dotgit.write_text((other / ".git").read_text(encoding="utf-8"), encoding="utf-8")
    for request in ("dry", "local-1"):
        with pytest.raises(DomainError, match="git worktree repair"):
            publishing.publish("L", "source", request, dry_run=request == "dry")
    dotgit.write_text(real, encoding="utf-8")
    assert publishing.publish("L", "source", "dry", dry_run=True)["dry_run"]


def test_a_moved_submodule_is_named_never_diffed_by_a_git_there(repo, monkeypatch):
    """The user's diff.submodule=diff would start a git in the role's repository for the patch,
    which follows its diff.external (measured); every guarded git keeps it to a name."""
    sub = repo["sub"]
    git(sub, "config", "--unset", "filter.mark.clean")  # only the diff program marks here
    (sub / "b.txt").write_text("b\n", encoding="utf-8")
    _commit(sub, "b.txt")  # the submodule now at another commit than the base records
    external = repo["path"].parent / "external.sh"
    external.write_text(f'#!/bin/sh\ntouch "{repo["marks"]}/external"\n', encoding="utf-8")
    external.chmod(0o700)
    git(sub, "config", "diff.external", str(external))
    for key, value in {"GIT_CONFIG_COUNT": "1", "GIT_CONFIG_KEY_0": "diff.submodule", "GIT_CONFIG_VALUE_0": "diff"}.items():
        monkeypatch.setenv(key, value)  # as in the user's own settings
    git(repo["task"], "diff", repo["base"], "--", "sub")
    assert _marks(repo) == ["external"]  # what the reads below would run without the guard
    (repo["marks"] / "external").unlink()
    review_scan._changes(repo["task"], repo["base"], ["sub"])
    traceability._worktree_diff(str(repo["task"]), "sub")
    development_review._final_patch(repo["task"], repo["base"], "M", "sub", None, 4096)
    assert _marks(repo) == []


def test_a_worktree_linked_with_relative_paths_is_its_own(repo):
    task = repo["path"].parent / "relative"
    git(repo["path"], "-c", "worktree.useRelativePaths=true", "worktree", "add", "-q", "-b", "task/T-3", str(task))
    git_store.own_worktree(dict(_binding(repo), worktree=str(task), branch="task/T-3"), "source")


# Every read of a work tree that runs status or a diff against it carries the option (or goes
# through a helper that adds it): a new one must too.
_NO_OPTION = {  # trees and the index only, or no status or diff at all
    "agent_dev/adapters/skill_lock.py::skill_changes", "agent_dev/adapters/publishing.py::PublishAdapter.publish",
    "agent_dev/adapters/role_execution.py::worktree_tree", "agent_dev/adapters/worktrees.py::checkout_of",
    "agent_dev/adapters/presets.py::<module>", "agent_dev/adapters/project_setup.py::ProjectSetup.initial_profile",
    "agent_dev/adapters/worktrees.py::WorktreeManager.prepare", "agent_dev/adapters/worktrees.py::remove_worktree",
    "agent_dev/scm/git_publish.py::publish_repository",
}  # fmt: skip


def test_every_status_and_diff_of_a_work_tree_skips_submodules():
    _, sources = _git_reads()
    for place, (_, guard) in READS.items():
        if place in _NO_OPTION:
            continue
        code = sources[place] + (sources[guard] if guard else "")
        assert "NO_SUBMODULES" in code or "work_tree=" in code, place


def test_a_repository_made_after_the_publish_s_check_is_not_committed(repo):
    """The add stages what is there by then (a preview still running may make one): checked again
    before the commit, unstaged, refused."""
    shutil.rmtree(repo["sub"])
    (repo["task"] / "sub").mkdir()
    inner = repo["task"] / "x"
    inner.mkdir()
    git(inner, "init", "-q", "-b", "main")
    (inner / "y.txt").write_text("y\n", encoding="utf-8")
    _commit(inner, "y.txt")
    (repo["task"] / "a.txt").write_text("changed\n", encoding="utf-8")
    head = git(repo["task"], "rev-parse", "HEAD")
    target = git_publish.RepositoryTarget("source", repo["task"], "origin", "main", "task", ("a.txt", "x"))
    with pytest.raises(DomainError, match="커밋하지 않았습니다.*x"):
        git_publish.publish_repository(target=target, task_id="T-1", commit=True, push=False, branch="task/T-1",
                                       message="m", dry_run=False)  # fmt: skip
    assert git(repo["task"], "rev-parse", "HEAD") == head
    assert "160000" not in git(repo["task"], "ls-files", "--stage", "--", "x")


@pytest.mark.parametrize("change", ["uncommitted", "populated"])
def test_the_removal_checks_for_work_again_right_before_it(repo, monkeypatch, change):
    """The removal no longer refuses uncommitted work or a populated submodule itself (--force):
    either made after the preview keeps the worktree."""
    shutil.rmtree(repo["sub"])
    (repo["task"] / "sub").mkdir()
    binding = _binding(repo)
    store = _Store(binding)
    row = {"task_id": "T-1", "repository": "r", "worktree": str(repo["task"]), "action": "remove"}
    monkeypatch.setattr(worktrees, "cleanup_plan", lambda *_args: {"worktrees": [dict(row)], "removable": 1, "bytes": 0})
    if change == "uncommitted":  # after the preview
        kept = repo["task"] / "new.txt"
        kept.write_text("work\n", encoding="utf-8")
    else:
        git(repo["task"] / "sub", "init", "-q")
        kept = repo["task"] / "sub" / "data"
        kept.write_text("work\n", encoding="utf-8")
    (result,) = worktrees.cleanup(store, _Safety(), apply=True)["worktrees"]
    assert result["result"].startswith("kept") and kept.is_file()
