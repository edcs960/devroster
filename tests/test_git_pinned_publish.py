"""T-160 PR-3c-1b: the publish's own git (add, commit, push, the reads around them), gh, git-lfs and
the repository's hooks name the task worktree's own Git folders (git_store.Pin), never its
``.git`` file. A ``.git`` an isolated preview still running replaces after the publish's last
check then sends nothing elsewhere: the commit lands in the task branch, the push goes to the
task's remote, and another repository is left as it was. A git whose hooks run gets the Git
folder alone (Pin.for_hooks): the hooks' own git, in another repository too, is never pinned."""

import json
import os
import shutil
import subprocess
from pathlib import Path

import pytest
from test_repository_hooks import _approved, _fake_lfs, _trusted, runtime  # noqa: F401  (fixture)
from test_workflow_runtime import git

from agent_dev.adapters import git_store, publishing
from agent_dev.adapters.publishing import PublishAdapter, _lock_file, _unpushed_messages

pytestmark = pytest.mark.skipif(os.name == "nt", reason="the planted hooks and git-lfs are POSIX shell scripts")


def _other(tmp_path):
    """Another repository a replaced ``.git`` could name, with a remote of its own."""
    other = tmp_path / "other"
    other.mkdir()
    git(other, "init", "-q", "-b", "main")
    (other / "o.txt").write_text("o\n", encoding="utf-8")
    git(other, "add", "o.txt")
    git(other, "-c", "user.name=T", "-c", "user.email=t@example.test", "commit", "-q", "-m", "other")
    git(other, "remote", "add", "origin", str(tmp_path / "elsewhere.git"))
    return other


def _state(repository):
    folder = Path(repository) / ".git"
    objects = sorted(str(p.relative_to(folder)) for p in (folder / "objects").rglob("*") if p.is_file())
    return objects, git(repository, "for-each-ref", "--format=%(refname) %(objectname)"), (folder / "index").read_bytes()


def _replaced_at_publish(monkeypatch, worktree, other):
    """``publish_repository`` entered: an isolated preview writes ``.git`` over after every check."""
    real = publishing.publish_repository

    def replacing(**arguments):
        (Path(worktree) / ".git").write_text(f"gitdir: {Path(other) / '.git'}\n", encoding="utf-8")
        return real(**arguments)

    monkeypatch.setattr(publishing, "publish_repository", replacing)


def _recorded(monkeypatch):
    """Every git DevRoster starts: its argv, where it runs and its environment."""
    calls = []
    real = subprocess.Popen

    class Recording(real):  # type: ignore[misc, valid-type]
        def __init__(self, args, *rest, **options):
            calls.append((list(args), options.get("cwd"), dict(options.get("env") or {})))
            super().__init__(args, *rest, **options)

    monkeypatch.setattr(subprocess, "Popen", Recording)
    return calls


def _on_worktree(calls, worktree):
    """The git runs whose place (``-C`` or the working folder) is the task worktree."""
    found = []
    for argv, cwd, environment in calls:
        if not argv or os.path.basename(argv[0]) != "git":
            continue
        place = argv[argv.index("-C") + 1] if "-C" in argv else cwd
        if place is not None and Path(place).resolve() == Path(worktree).resolve():
            found.append((argv, environment))
    return found


@pytest.mark.parametrize("hooks", ["off", "on"])
def test_a_local_publish_commits_in_its_own_git_folder_after_git_is_replaced(runtime, tmp_path, monkeypatch, hooks):  # noqa: F811
    binding = _approved(runtime, "L", hooks)
    source, worktree, other = Path(binding["path"]), Path(binding["worktree"]), _other(tmp_path)
    pinned = git_store.pin(binding, "source")
    seen = tmp_path / "seen"
    hook = source / ".git" / "hooks" / "pre-commit"
    hook.parent.mkdir(parents=True, exist_ok=True)
    hook.write_text(
        f"#!/bin/sh\necho \"dir=$GIT_DIR common=$GIT_COMMON_DIR tree=$GIT_WORK_TREE\" >> '{seen}'\nexit 0\n",
        encoding="utf-8",
    )
    hook.chmod(0o700)
    _trusted(source)
    before = _state(other)
    _replaced_at_publish(monkeypatch, worktree, other)
    calls = _recorded(monkeypatch)
    record = PublishAdapter(runtime, external=lambda arguments: pytest.fail("no GitHub call")).publish("L", "source", "l-1")
    assert git(source, "rev-parse", binding["branch"]) == record["commit_sha"]  # the task branch got it
    assert git(source, "log", "-1", "--format=%s", binding["branch"]) != "base"
    assert _state(other) == before
    runs = _on_worktree(calls, worktree)
    assert len(runs) > 8
    alone = []
    for argv, environment in runs:
        assert environment.get("GIT_DIR") == str(pinned.admin), argv
        if "GIT_COMMON_DIR" in environment:
            assert environment["GIT_COMMON_DIR"] == str(pinned.common), argv
            assert environment["GIT_WORK_TREE"] == str(pinned.worktree), argv
        else:  # only the add and commit whose hooks run get the Git folder alone
            assert "GIT_WORK_TREE" not in environment, argv
            alone.append(next(word for word in ("add", "commit") if word in argv))
    if hooks == "on":  # the hook saw the Git folder alone, as a git a person starts there would
        assert alone == ["add", "commit"]
        assert seen.read_text(encoding="utf-8").split() == [f"dir={pinned.admin}", "common=", "tree="]
    else:
        assert alone == [] and not seen.exists()


def test_a_pull_request_publish_pushes_and_asks_gh_through_its_own_git_folders(runtime, tmp_path, monkeypatch):  # noqa: F811
    binding = _approved(runtime, "PUB", "off", github=True)
    source, worktree, other = Path(binding["path"]), Path(binding["worktree"]), _other(tmp_path)
    pinned = git_store.pin(binding, "source")
    bare = tmp_path / "remote.git"
    subprocess.run(["git", "init", "--bare", "-q", str(bare)], check=True)
    git(source, "remote", "add", "origin", str(bare))
    git(source, "config", "filter.lfs.process", "git-lfs filter-process")
    (source / ".git" / "lfs").mkdir()  # a repository with LFS files
    lfs = _fake_lfs(tmp_path, monkeypatch)
    _trusted(source)
    before = _state(other)
    asked = []

    class Gh:
        def __init__(self, argv, cwd, env):
            asked.append((argv, env))
            self.argv = argv

        def execute(self, timeout):
            if self.argv[1:3] == ["pr", "create"]:
                return "https://example.test/pull/1"
            created = any(argv[1:3] == ["pr", "create"] for argv, _ in asked)
            sha = git(source, "rev-parse", binding["branch"])
            if self.argv[1:3] == ["pr", "view"]:
                return json.dumps({"headRefOid": sha, "state": "OPEN", "statusCheckRollup": []})
            return json.dumps([{"number": 1, "headRefOid": sha}] if created else [])

    monkeypatch.setattr(publishing, "ProcessOperation", Gh)
    _replaced_at_publish(monkeypatch, worktree, other)
    calls = _recorded(monkeypatch)
    PublishAdapter(runtime).publish("PUB", "source", "publish-1")
    sha = git(source, "rev-parse", binding["branch"])
    assert git(bare, "rev-parse", binding["branch"]) == sha  # pushed to the task's remote
    assert not (tmp_path / "elsewhere.git").exists()
    assert _state(other) == before
    ref = f"refs/heads/{binding['branch']}"
    assert lfs.read_text(encoding="utf-8").splitlines()[-2:] == [f"pre-push origin {bare}", f"{ref} {sha} {ref} {'0' * 40}"]
    assert [argv[1:3] for argv, _ in asked] == [["pr", "list"], ["pr", "create"], ["pr", "list"]]
    for argv, environment in asked:  # gh runs git in the worktree: it finds the pinned folders
        assert environment["GIT_DIR"] == str(pinned.admin) and environment["GIT_WORK_TREE"] == str(worktree), argv
    runs = _on_worktree(calls, worktree)
    assert any("push" in argv for argv, _ in runs) and any("lfs" in argv for argv, _ in runs)
    for argv, environment in runs:
        assert environment.get("GIT_DIR") == str(pinned.admin), argv
        assert environment.get("GIT_COMMON_DIR") == str(pinned.common), argv
    # The review's gh asks through the pin while the worktree is there, and without one after.
    asked.clear()
    PublishAdapter(runtime).review("PUB")
    assert asked and all(env["GIT_DIR"] == str(pinned.admin) for _, env in asked)
    asked.clear()
    shutil.rmtree(worktree)  # cleaned up: the review asks gh where nothing is left to pin
    PublishAdapter(runtime).review("PUB")
    assert asked and all("GIT_DIR" not in env for _, env in asked)


def test_the_reads_before_a_push_follow_the_pin_not_a_replaced_git(runtime, tmp_path):  # noqa: F811
    binding = _approved(runtime, "R", "off", github=True)
    source, worktree, other = Path(binding["path"]), Path(binding["worktree"]), _other(tmp_path)
    pinned = git_store.pin(binding, "source")
    bare = tmp_path / "remote.git"
    subprocess.run(["git", "init", "--bare", "-q", str(bare)], check=True)
    git(source, "remote", "add", "origin", str(bare))
    git(source, "push", "-q", str(bare), f"{binding['base_commit']}:refs/heads/main")  # the target has the base
    # The replaced .git names another remote, and its settings send the task's remote elsewhere.
    git(other, "config", f"url.{tmp_path / 'elsewhere.git'}.insteadOf", str(bare))
    (worktree / ".git").write_text(f"gitdir: {other / '.git'}\n", encoding="utf-8")
    assert _unpushed_messages(worktree, "origin", pinned).strip() == ""  # read from the task's remote
    assert _lock_file(worktree, "fatal: Unable to create '.../index.lock': File exists.", pinned) == pinned.admin / "index.lock"


def test_a_pull_request_publish_with_hooks_hands_them_the_git_folder_alone(runtime, tmp_path, monkeypatch):  # noqa: F811
    """The repository's pre-push hook runs with the task's Git folder alone, as a push a person
    starts there would give it; a git it runs in another repository (its own work) writes there,
    never in the task's folders, and the push still goes to the task's remote."""
    binding = _approved(runtime, "HK", "on", github=True)
    source, worktree, other = Path(binding["path"]), Path(binding["worktree"]), _other(tmp_path)
    pinned = git_store.pin(binding, "source")
    bare = tmp_path / "remote.git"
    subprocess.run(["git", "init", "--bare", "-q", str(bare)], check=True)
    git(source, "remote", "add", "origin", str(bare))
    seen = tmp_path / "seen"
    hook = source / ".git" / "hooks" / "pre-push"
    hook.parent.mkdir(parents=True, exist_ok=True)
    hook.write_text(
        f"#!/bin/sh\necho \"dir=$GIT_DIR common=$GIT_COMMON_DIR tree=$GIT_WORK_TREE\" >> '{seen}'\ncat > /dev/null\n"
        f"unset GIT_DIR\ngit -C '{other}' -c user.name=H -c user.email=h@example.test commit -q --allow-empty -m hook\n",
        encoding="utf-8",
    )
    hook.chmod(0o700)
    _trusted(source)

    created = []

    class Gh:
        def __init__(self, argv, cwd, env):
            self.argv = argv

        def execute(self, timeout):
            if self.argv[1:3] == ["pr", "create"]:
                created.append(True)
                return "https://example.test/pull/1"
            return json.dumps([{"number": 1, "headRefOid": git(source, "rev-parse", binding["branch"])}] if created else [])

    monkeypatch.setattr(publishing, "ProcessOperation", Gh)
    _replaced_at_publish(monkeypatch, worktree, other)
    tip = git(other, "rev-parse", "HEAD")
    PublishAdapter(runtime).publish("HK", "source", "publish-1")
    sha = git(source, "rev-parse", binding["branch"])
    assert git(bare, "rev-parse", binding["branch"]) == sha
    assert seen.read_text(encoding="utf-8").split() == [f"dir={pinned.admin}", "common=", "tree="]
    assert git(other, "log", "-1", "--format=%s") == "hook" and git(other, "rev-parse", "HEAD~1") == tip
    assert git(source, "log", "-1", "--format=%s", binding["branch"]) != "hook"
