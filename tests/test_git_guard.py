"""T-160: DevRoster's own git never runs the fsmonitor program or the hooks a repository names;
the commit, push and fast-forward it makes for the user run the repository's hooks only when the
project turned that on (git_guard, repository_hooks)."""

import os
import subprocess

import pytest
from test_workflow_runtime import git

from agent_dev.adapters import git_guard, publishing, role_execution, worktrees
from agent_dev.scm.git_publish import RepositoryTarget, publish_repository

pytestmark = pytest.mark.skipif(os.name == "nt", reason="the planted programs are POSIX shell scripts")

HOOKS = ("post-index-change", "post-checkout", "reference-transaction", "pre-commit", "post-commit", "pre-push",
         "post-merge")


@pytest.fixture
def repo(tmp_path, monkeypatch):
    """A repository whose hooks and fsmonitor program each write their name to ``ran``."""
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", os.devnull)
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    path, ran = tmp_path / "repo", tmp_path / "ran"
    path.mkdir()
    git(path, "init", "-q", "-b", "main")
    git(path, "config", "user.name", "T")
    git(path, "config", "user.email", "t@example.test")
    (path / "a.txt").write_text("a\n", encoding="utf-8")
    git(path, "add", "a.txt")
    git(path, "commit", "-q", "-m", "one")
    for name in HOOKS:
        hook = path / ".git" / "hooks" / name
        hook.write_text(f"#!/bin/sh\necho {name} >> '{ran}'\nexit 0\n", encoding="utf-8")
        hook.chmod(0o700)
    monitor = tmp_path / "monitor.sh"
    monitor.write_text(f"#!/bin/sh\necho fsmonitor >> '{ran}'\nexit 1\n", encoding="utf-8")
    monitor.chmod(0o700)
    git(path, "config", "core.fsmonitor", str(monitor))
    ran.write_text("", encoding="utf-8")  # what the setup itself ran is not counted
    return path, ran


def _ran(ran):
    return set(ran.read_text(encoding="utf-8").split())


def test_devroster_s_own_git_runs_nothing_the_repository_names(repo, tmp_path):
    path, ran = repo
    worktrees.git(path, "status", "--porcelain")
    worktrees.git(path, "worktree", "add", "-q", "-b", "task/T-1", str(tmp_path / "wt"), "HEAD")
    worktrees.git(path, "branch", "-q", "other")
    worktrees.git(path, "update-ref", "refs/heads/again", "HEAD")
    role_execution.worktree_tree({"worktree": str(path)})  # its own index: update-index, write-tree
    assert publishing._contains(path, "HEAD", "main")
    assert publishing._run_git(path, ["status", "--porcelain"]).returncode == 0
    assert _ran(ran) == set()


@pytest.mark.parametrize("hooks", [False, True])
def test_the_commit_made_for_the_user_runs_the_repository_hooks_only_when_turned_on(repo, hooks):
    path, ran = repo
    git(path, "branch", "task/T-1")  # switched to as it is (no fallback): a step DevRoster runs for itself
    ran.write_text("", encoding="utf-8")
    (path / "a.txt").write_text("b\n", encoding="utf-8")
    target = RepositoryTarget(name="app", path=path, remote="origin", default_branch="main", branch_prefix="task")
    result = publish_repository(target=target, task_id="T-1", commit=True, push=False, branch=None,
                                message="change", dry_run=False, include_paths=["a.txt"], hooks=hooks)  # fmt: skip
    assert result.committed
    found = _ran(ran)
    assert ({"pre-commit", "post-commit"} <= found) is hooks  # the user's checks only when turned on
    assert "post-checkout" not in found and "fsmonitor" not in found  # the branch switch is DevRoster's own


@pytest.mark.parametrize(("left_out", "seen"), [("core.fsmonitor=false", "fsmonitor"), ("core.hooksPath", "post-checkout")])
def test_each_guard_setting_is_what_stops_its_program(repo, tmp_path, monkeypatch, left_out, seen):
    path, ran = repo
    pairs = list(zip(git_guard.INTERNAL[::2], git_guard.INTERNAL[1::2], strict=True))
    monkeypatch.setattr(git_guard, "INTERNAL", tuple(x for p in pairs if not p[1].startswith(left_out) for x in p))
    monkeypatch.setattr(git_guard, "env", lambda base=None, **_: dict(os.environ))  # optional locks too
    worktrees.git(path, "status", "--porcelain")
    worktrees.git(path, "worktree", "add", "-q", "-b", "task/T-2", str(tmp_path / "wt2"), "HEAD")
    assert seen in _ran(ran)


def test_the_guard_environment_drops_the_shell_s_programs_and_ext():
    base = {"GIT_EXTERNAL_DIFF": "x", "GIT_PAGER": "y", "GIT_ALLOW_PROTOCOL": "ext:file:https", "KEEP": "1"}
    inside, outside = git_guard.env(base), git_guard.env(base, internal=False)
    for found in (inside, outside):
        assert "GIT_EXTERNAL_DIFF" not in found and "GIT_PAGER" not in found
        assert found["GIT_ALLOW_PROTOCOL"] == "file:https" and found["KEEP"] == "1"
    assert inside["GIT_OPTIONAL_LOCKS"] == "0" and inside["GIT_NO_REPLACE_OBJECTS"] == "1"
    assert "GIT_OPTIONAL_LOCKS" not in outside
    assert base["GIT_PAGER"] == "y"  # the caller's mapping is left as it was
    subprocess.run(["git", *git_guard.INTERNAL, "--version"], check=True, capture_output=True)  # every setting parses


def test_the_snapshot_s_object_reads_use_the_guard_environment(monkeypatch):
    monkeypatch.setenv("GIT_EXTERNAL_DIFF", "x")
    found = role_execution._object_env(None)
    assert "GIT_EXTERNAL_DIFF" not in found and found["GIT_OPTIONAL_LOCKS"] == "0"
    assert found["GIT_NO_LAZY_FETCH"] == "1" and found["GIT_NO_REPLACE_OBJECTS"] == "1"


def test_a_missing_object_is_never_fetched_through_a_promisor_remote_s_program(repo, tmp_path):
    """A role may make the repository a partial clone of a remote whose uploadpack it set: status
    or diff would then fetch a missing blob by running that program (measured)."""
    path, ran = repo
    program = tmp_path / "upload.sh"
    program.write_text(f"#!/bin/sh\necho uploadpack >> '{ran}'\nexec git-upload-pack \"$@\"\n", encoding="utf-8")
    program.chmod(0o700)
    for key, value in (("core.repositoryformatversion", "1"), ("extensions.partialClone", "p"),
                       ("remote.p.url", str(tmp_path)), ("remote.p.promisor", "true"),
                       ("remote.p.uploadpack", str(program))):  # fmt: skip
        git(path, "config", key, value)
    with pytest.raises(worktrees.DomainError):
        worktrees.git(path, "cat-file", "-p", "1" * 40)
    assert _ran(ran) == set()


def test_a_partial_clone_still_gets_its_files_when_a_task_folder_is_added(tmp_path, monkeypatch):
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", os.devnull)
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    origin, clone = tmp_path / "origin", tmp_path / "clone"
    origin.mkdir()
    git(origin, "init", "-q", "-b", "main")
    git(origin, "config", "uploadpack.allowFilter", "true")
    (origin / "a.txt").write_text("content\n", encoding="utf-8")
    git(origin, "add", "a.txt")
    git(origin, "-c", "user.name=T", "-c", "user.email=t@example.test", "commit", "-q", "-m", "one")
    subprocess.run(["git", "clone", "-q", "--no-checkout", "--filter=blob:none", f"file://{origin}", str(clone)],
                   check=True, capture_output=True)  # fmt: skip
    worktrees.git(clone, "worktree", "add", "-q", "-b", "task/T-1", str(tmp_path / "wt"), "HEAD", fetch_missing=True)
    assert (tmp_path / "wt" / "a.txt").read_text(encoding="utf-8") == "content\n"


def test_a_diff_program_the_repository_names_never_decides_a_worktree_is_unchanged(repo, tmp_path):
    path, ran = repo
    program = tmp_path / "differ.sh"
    program.write_text(f"#!/bin/sh\necho differ >> '{ran}'\nexit 0\n", encoding="utf-8")
    program.chmod(0o700)
    git(path, "config", "diff.external", str(program))
    git(path, "config", "diff.trustExitCode", "true")
    base = git(path, "rev-parse", "HEAD")
    (path / "a.txt").write_text("changed\n", encoding="utf-8")
    assert worktrees.changed_repositories({"app": {"worktree": str(path), "base_commit": base}}) == {"app"}
    assert _ran(ran) == set()


@pytest.mark.parametrize("hooks", [False, True])
def test_the_push_and_the_fast_forward_made_for_the_user_run_the_hooks_only_when_turned_on(repo, tmp_path, hooks):
    """With hooks off, DevRoster sends LFS objects itself (tests/test_repository_hooks.py)."""
    path, ran = repo
    bare = tmp_path / "pushed.git"
    subprocess.run(["git", "init", "--bare", "-q", str(bare)], check=True)
    git(path, "remote", "add", "origin", str(bare))
    target = RepositoryTarget(name="app", path=path, remote="origin", default_branch="main", branch_prefix="task")
    publish_repository(target=target, task_id="T-1", commit=False, push=True, branch=None, message=None,
                       dry_run=False, hooks=hooks)  # fmt: skip
    assert git(tmp_path / "pushed.git", "rev-parse", "task/T-1") == git(path, "rev-parse", "HEAD")
    assert ("pre-push" in _ran(ran)) is hooks
    ahead = git(path, "commit-tree", "HEAD^{tree}", "-p", "main", "-m", "ahead")
    git(path, "switch", "-q", "main")
    ran.write_text("", encoding="utf-8")
    assert publishing._run_git(path, ["merge", "--ff-only", ahead], on_behalf=True, hooks=hooks).returncode == 0
    assert git(path, "rev-parse", "main") == ahead
    assert ("post-merge" in _ran(ran)) is hooks
    assert "fsmonitor" not in _ran(ran)


def test_a_task_folder_gets_a_partial_clone_s_files():
    import inspect

    assert "fetch_missing=True" in inspect.getsource(worktrees.WorktreeManager.prepare)


def test_the_rest_of_devroster_s_own_git_runs_nothing_the_repository_names(repo):
    """Change review, security scan copy, ignored-file watch, dependency links and the other reads."""
    from agent_dev.adapters import (
        dependency_links,
        development_review,
        ignored_watch,
        project_setup,
        review_scan,
        skill_cli,
        wiki_knowledge,
    )

    path, ran = repo
    (path / "a.txt").write_text("changed\n", encoding="utf-8")
    development_review._bounded(path, ["diff", "--name-only"], 1 << 20)
    review_scan._git(path, ["status", "--porcelain"], 1 << 20)
    ignored_watch._listed_ignored(path, {"worktree": str(path)})
    common = dependency_links.git_common(path)[0]
    dependency_links.ensure_ignored(path, common, "node_modules")
    project_setup.git_root(path)
    skill_cli.install_root(path)
    wiki_knowledge._git(path, "status", "--porcelain")
    assert _ran(ran) == set()


def test_a_textconv_program_never_runs_when_a_worktree_is_compared(repo, tmp_path):
    path, ran = repo
    program = tmp_path / "conv.sh"
    program.write_text(f"#!/bin/sh\necho textconv >> '{ran}'\ncat \"$1\"\n", encoding="utf-8")
    program.chmod(0o700)
    git(path, "config", "diff.x.textconv", str(program))
    (path / ".git" / "info" / "attributes").write_text("* diff=x\n", encoding="utf-8")
    base = git(path, "rev-parse", "HEAD")
    (path / "a.txt").write_text("changed\n", encoding="utf-8")
    assert worktrees.changed_repositories({"app": {"worktree": str(path), "base_commit": base}}) == {"app"}
    assert _ran(ran) == set()


def test_gh_reads_the_guard_settings_after_the_shell_s_own():
    found = git_guard.gh_env({"GIT_CONFIG_COUNT": "1", "GIT_CONFIG_KEY_0": "a.b", "GIT_CONFIG_VALUE_0": "c", "GIT_PAGER": "x"})
    settings = git_guard.INTERNAL[1::2]
    assert found["GIT_CONFIG_COUNT"] == str(1 + len(settings)) and found["GIT_CONFIG_KEY_0"] == "a.b"
    pairs = [f"{found[f'GIT_CONFIG_KEY_{i}']}={found[f'GIT_CONFIG_VALUE_{i}']}" for i in range(1, 1 + len(settings))]
    assert pairs == list(settings) and "GIT_PAGER" not in found
    assert git_guard.gh_env({"GIT_CONFIG_COUNT": "x"})["GIT_CONFIG_KEY_0"] == "core.fsmonitor"


def test_a_git_that_gh_runs_takes_the_guard_settings(repo):
    """What gh hands its own git: the hooks a role planted never run."""
    path, ran = repo
    subprocess.run(["git", "-C", str(path), "update-ref", "refs/heads/gh-made", "HEAD"], check=True,
                   env=git_guard.gh_env(), capture_output=True)  # fmt: skip
    subprocess.run(["git", "-C", str(path), "status", "--porcelain"], check=True, env=git_guard.gh_env(),
                   capture_output=True)  # fmt: skip
    assert _ran(ran) == set()


def test_gh_s_git_takes_the_guard_settings_over_the_shell_s_parameters(repo, tmp_path):
    """git reads GIT_CONFIG_PARAMETERS after the GIT_CONFIG_COUNT entries: a value the shell put
    there would win unless the guard settings come after it too."""
    path, ran = repo
    monitor = git(path, "config", "core.fsmonitor")
    shell = {**os.environ, "GIT_CONFIG_PARAMETERS": f"'core.fsmonitor'='{monitor}'", "GIT_CONFIG_COUNT": "\u00b2"}
    subprocess.run(["git", "-C", str(path), "status", "--porcelain"], check=True, env=git_guard.gh_env(shell),
                   capture_output=True)  # fmt: skip
    assert _ran(ran) == set()
    assert git_guard._quoted("it's") == "'it'\\''s'"
