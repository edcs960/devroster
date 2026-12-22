"""T-160 D1 (decided again): the commit, push and fast-forward DevRoster runs for the user run the
repository's hooks only when the project turned that on in both the approved snapshot and the
latest profile; the skipped hooks are named, and Git LFS objects still go up (repository_hooks)."""

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest
import test_workflow_runtime
from test_project_setup import config
from test_workflow_runtime import Runner, git

from agent_dev.adapters import (
    diagnostics,
    git_guard,
    git_trust,
    repository_hooks,
    repository_trust,
    skill_store,
)
from agent_dev.adapters.project_setup import ProjectSetup
from agent_dev.adapters.publishing import PublishAdapter
from agent_dev.domain.errors import DomainError
from agent_dev.scm.git_publish import RepositoryTarget, publish_repository

pytestmark = pytest.mark.skipif(os.name == "nt", reason="the planted programs are POSIX shell scripts")

PLANTED = ("pre-commit", "commit-msg", "post-commit", "pre-push", "post-merge", "reference-transaction")
ON = {"run_on_publish": True}


@pytest.fixture
def runtime(tmp_path):
    return test_workflow_runtime.runtime.__wrapped__(tmp_path)


def _plant(folder, ran, names=PLANTED):
    folder.mkdir(parents=True, exist_ok=True)
    for name in names:
        hook = folder / name
        hook.write_text(f"#!/bin/sh\necho {name} >> '{ran}'\ncat > /dev/null\nexit 0\n", encoding="utf-8")
        hook.chmod(0o700)


def _trusted(source):
    """The user trusts the settings and hooks set up after the first use (T-160 D2)."""
    items, _keys = git_trust.state(source / ".git")
    git_trust.trust(git_trust.fingerprint(source, items, hooks=True))


def _ran(ran):
    return ran.read_text(encoding="utf-8").split() if ran.exists() else []


def _without_lfs(tmp_path, monkeypatch):
    """The system's programs only, and never a git-lfs: GitHub's Linux has one in /usr/bin."""
    if shutil.which("git-lfs", path="/usr/bin:/bin") is None:
        monkeypatch.setenv("PATH", "/usr/bin:/bin")
        return
    folder = tmp_path / "no-lfs"
    folder.mkdir()
    for name in ("git", "sh", "touch"):
        (folder / name).symlink_to(shutil.which(name, path="/usr/bin:/bin"))
    monkeypatch.setenv("PATH", str(folder))


def _fake_lfs(tmp_path, monkeypatch, status=0):
    """A git-lfs first on PATH: ``version`` answers, ``pre-push`` writes its arguments and standard
    input to ``lfs``; anything else (a filter process git starts) fails at once."""
    folder, seen = tmp_path / "bin", tmp_path / "lfs"
    folder.mkdir(exist_ok=True)
    program = folder / "git-lfs"
    program.write_text(
        f"#!/bin/sh\ncase \"$1\" in\n  version) exit 0 ;;\n  pre-push) echo \"$@\" >> '{seen}'; cat >> '{seen}';"
        f" exit {status} ;;\nesac\nexit 1\n", encoding="utf-8",
    )  # fmt: skip
    program.chmod(0o700)
    monkeypatch.setenv("PATH", f"{folder}{os.pathsep}{os.environ['PATH']}")
    return seen


def _publishable(runtime):
    (runtime.root / "config/runtime.json").write_text(
        json.dumps({"orchestrator_v2": {"execute": True, "publish": True}}), encoding="utf-8"
    )


def _profile(runtime):
    rows = runtime.store.db.rows("SELECT content_json FROM project_profile_versions ORDER BY version DESC")
    return json.loads(rows[0]["content_json"])


def _approved(runtime, task, hooks="off", github=False, repo="github.com/o/r"):
    """Task ``task`` approved under a profile with the setting on or off, run and verified.
    ``hooks``: "off", "on", or "on-then-off" (turned off in the latest profile after approval)."""
    profile = _profile(runtime)
    if github:
        profile["repositories"]["source"]["required_ci_checks"] = ["unit"]  # a GitHub completion
        if repo:  # T-161: a local remote names no GitHub repository
            profile["repositories"]["source"]["github_repository"] = repo
    if hooks != "off":
        profile[repository_hooks.PROFILE_KEY] = ON
    runtime.store.revise_profile("P", profile, _versions(runtime) - 1)
    runtime.store.create_plan("P", f"PLAN-{task}", "D", 1, [{"id": task, "title": "Publish"}])
    runtime.store.approve("plan", f"PLAN-{task}", 1, "user")
    runtime.store.create_snapshot(task, runtime.resolve_snapshot(task))
    assert runtime.execute(task, f"{task}-run", runner=Runner())["state"] == "verifying"
    assert runtime.execute(task, f"{task}-verify", verify=True)["passed"]
    if hooks == "on-then-off":
        profile.pop(repository_hooks.PROFILE_KEY)
        runtime.store.revise_profile("P", profile, _versions(runtime) - 1)
    _publishable(runtime)
    return runtime.store.snapshot(task)["resolved"]["repositories"]["source"]


def _versions(runtime):
    return len(runtime.store.db.rows("SELECT 1 FROM project_profile_versions"))


@pytest.mark.parametrize("hooks", ["off", "on", "on-then-off"])
def test_a_local_publish_and_completion_run_the_repository_hooks_only_when_turned_on(runtime, tmp_path, hooks):
    binding = _approved(runtime, "L", hooks)
    source = Path(binding["path"])
    git(source, "branch", "-M", "main")
    ran = tmp_path / "ran"
    _plant(source / ".git" / "hooks", ran)
    _trusted(source)
    publishing = PublishAdapter(runtime, external=lambda arguments: pytest.fail("no GitHub call"))
    preview = publishing.publish("L", "source", "dry", dry_run=True)
    record = publishing.publish("L", "source", "local-1")
    completed = publishing.complete("L", record["id"], "user", clean_worktree=False)
    assert completed["state"] == "completed"
    assert git(source, "rev-parse", "main") == record["commit_sha"]
    if hooks == "on":
        assert {"pre-commit", "commit-msg", "post-commit", "post-merge"} <= set(_ran(ran))
        assert record["skipped_hooks"] == [] and "skipped_hooks" not in completed
        return
    assert _ran(ran) == []  # none of the user's hooks ran
    named = ["pre-commit", "commit-msg", "post-commit", "reference-transaction"]
    assert preview["skipped_hooks"] == record["skipped_hooks"] == named
    assert "pre-commit" in record["hooks_notice"] and "게시 때 저장소 훅 실행" in record["hooks_notice"]
    assert completed["skipped_hooks"] == {"source": ["post-merge", "reference-transaction"]}
    events = runtime.store.db.rows("SELECT payload_json FROM events WHERE kind='LocalCommitCreated'")
    assert json.loads(events[-1]["payload_json"])["skipped_hooks"] == named


@pytest.mark.parametrize("hooks", ["off", "on"])
def test_a_pull_request_publish_sends_the_lfs_objects_itself_only_when_hooks_are_off(
    runtime, tmp_path, monkeypatch, hooks
):
    binding = _approved(runtime, "PUB", hooks, github=True)
    source, worktree = Path(binding["path"]), Path(binding["worktree"])
    bare = tmp_path / "remote.git"
    subprocess.run(["git", "init", "--bare", "-q", str(bare)], check=True)
    git(source, "remote", "add", "origin", str(bare))
    git(source, "config", "filter.lfs.process", "git-lfs filter-process")
    (source / ".git" / "lfs").mkdir()  # LFS objects kept here: a repository with LFS files
    ran, seen = tmp_path / "ran", _fake_lfs(tmp_path, monkeypatch)
    _plant(source / ".git" / "hooks", ran)
    _trusted(source)
    created = []

    def gh(arguments):
        if arguments[:2] == ["pr", "create"]:
            created.append(1)
            return "https://example.test/pull/1"
        sha = git(worktree, "rev-parse", "HEAD")
        return json.dumps([{"number": 1, "headRefOid": sha}] if created else [])

    record = PublishAdapter(runtime, external=gh).publish("PUB", "source", "publish-1")
    sha = git(worktree, "rev-parse", "HEAD")
    assert git(bare, "rev-parse", binding["branch"]) == sha  # pushed
    lines = seen.read_text(encoding="utf-8").splitlines() if seen.exists() else []
    if hooks == "on":
        assert {"pre-commit", "post-commit", "pre-push"} <= set(_ran(ran))
        assert record["skipped_hooks"] == [] and not [line for line in lines if "pre-push" in line]
        return
    assert _ran(ran) == []
    ref = f"refs/heads/{binding['branch']}"
    assert lines[-2:] == [f"pre-push origin {bare}", f"{ref} {sha} {ref} {'0' * 40}"]
    assert record["skipped_hooks"] == ["pre-commit", "commit-msg", "post-commit", "reference-transaction", "pre-push"]


@pytest.fixture
def lfs_repo(tmp_path, monkeypatch):
    # No name guessed from the computer's account: a commit without one fails here as it does in CI.
    (tmp_path / "global").write_text("[user]\n\tuseConfigOnly = true\n", encoding="utf-8")
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(tmp_path / "global"))
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    path, bare = tmp_path / "repo", tmp_path / "remote.git"
    path.mkdir()
    git(path, "init", "-q", "-b", "main")
    (path / "a.txt").write_text("a\n", encoding="utf-8")
    (path / ".gitattributes").write_text("*.bin filter=lfs\n", encoding="utf-8")
    (path / "a.bin").write_text("pointer\n", encoding="utf-8")  # committed before the filter is set
    git(path, "add", "a.txt", ".gitattributes", "a.bin")
    git(path, "-c", "user.name=T", "-c", "user.email=t@example.test", "commit", "-q", "-m", "one")
    git(path, "remote", "add", "origin", str(bare))
    git(path, "config", "filter.lfs.clean", "cat")  # stands in for git-lfs's own filter
    return path, git(path, "rev-parse", "HEAD")


def _commit(path, *names):
    git(path, "add", "-f", *names)
    git(path, "-c", "user.name=T", "-c", "user.email=t@example.test", "commit", "-q", "-m", "more")


def test_lfs_objects_go_up_once_per_push_url_and_only_where_lfs_is_used(lfs_repo, tmp_path, monkeypatch):
    path, base = lfs_repo
    seen = _fake_lfs(tmp_path, monkeypatch)
    git(path, "remote", "set-url", "--add", "--push", "origin", str(tmp_path / "one.git"))
    git(path, "remote", "set-url", "--add", "--push", "origin", str(tmp_path / "two.git"))
    assert repository_hooks.push_lfs(path, "origin", "task/T-1", base) is True
    lines = seen.read_text(encoding="utf-8").splitlines()
    assert lines[0::2] == [f"pre-push origin {tmp_path / 'one.git'}", f"pre-push origin {tmp_path / 'two.git'}"]
    git(path, "config", "--unset", "filter.lfs.clean")
    seen.write_text("", encoding="utf-8")
    assert repository_hooks.push_lfs(path, "origin", "task/T-1", base) is False
    assert seen.read_text(encoding="utf-8") == ""
    plain = tmp_path / "plain"  # `git lfs install` sets the filter for every repository: no LFS files here
    plain.mkdir()
    git(plain, "init", "-q")
    git(plain, "config", "filter.lfs.process", "git-lfs filter-process")
    git(plain, "-c", "user.name=T", "-c", "user.email=t@example.test", "commit", "-q", "--allow-empty", "-m", "x")
    assert repository_hooks.push_lfs(plain, "origin", "task/T-1", git(plain, "rev-parse", "HEAD")) is False


def test_an_lfsconfig_the_task_left_as_it_was_lets_lfs_objects_go_up(lfs_repo, tmp_path, monkeypatch):
    path, _ = lfs_repo
    (path / ".lfsconfig").write_text("[lfs]\n\turl = https://lfs.example/\n", encoding="utf-8")
    _commit(path, ".lfsconfig")
    base = git(path, "rev-parse", "HEAD")
    (path / "b.txt").write_text("b\n", encoding="utf-8")
    _commit(path, "b.txt")
    _fake_lfs(tmp_path, monkeypatch)
    assert repository_hooks.push_lfs(path, "origin", "task/T-1", base) is True


@pytest.mark.parametrize("case", ["lfsconfig", "ignored", "staged", "head", "case", "folded", "deleted", "link",
                                  "same-link", "missing", "alias", "dash-url", "dash-remote", "failed"])  # fmt: skip
def test_lfs_objects_are_not_sent_when_they_could_go_elsewhere_or_cannot_go(lfs_repo, tmp_path, monkeypatch, case):
    path, base = lfs_repo
    seen = _fake_lfs(tmp_path, monkeypatch, status=1 if case == "failed" else 0)
    remote, expected = "origin", {
        "lfsconfig": repository_hooks.LFS_CHANGED, "missing": repository_hooks.LFS_MISSING,
        "ignored": repository_hooks.LFS_CHANGED, "staged": repository_hooks.LFS_CHANGED,
        "case": repository_hooks.LFS_CHANGED, "link": repository_hooks.LFS_CHANGED,
        "head": repository_hooks.LFS_CHANGED, "same-link": repository_hooks.LFS_CHANGED,
        "folded": repository_hooks.LFS_CHANGED, "deleted": repository_hooks.LFS_CHANGED,
        "alias": repository_hooks.LFS_MISSING,
        "dash-url": "'-'로 시작", "dash-remote": "'-'로 시작", "failed": "LFS 파일을 올리지 못해",
    }[case]  # fmt: skip
    elsewhere = "[lfs]\n\turl = https://elsewhere.example/\n"
    if case == "lfsconfig":
        (path / ".lfsconfig").write_text(elsewhere, encoding="utf-8")
        _commit(path, ".lfsconfig")
    elif case == "ignored":  # never committed, never seen by status: git-lfs still reads it first
        (path / ".git" / "info").mkdir(exist_ok=True)
        (path / ".git" / "info" / "exclude").write_text(".lfsconfig\n", encoding="utf-8")
        (path / ".lfsconfig").write_text(elsewhere, encoding="utf-8")
        assert git(path, "status", "--porcelain") == ""
    elif case == "staged":
        (path / ".lfsconfig").write_text(elsewhere, encoding="utf-8")
        git(path, "add", ".lfsconfig")
        (path / ".lfsconfig").unlink()  # only the index holds it
    elif case == "case":  # a case-insensitive file system finds it under this name
        (path / ".LFSCONFIG").write_text(elsewhere, encoding="utf-8")
        _commit(path, ".LFSCONFIG")
    elif case == "folded":  # long s: only a file system folding Unicode case opens it as .lfsconfig
        (path / ".lf\u017fconfig").write_text(elsewhere, encoding="utf-8")
        if not (path / ".lfsconfig").exists():
            pytest.skip("this file system tells the two names apart")
    elif case == "deleted":  # the base's address gone everywhere: git-lfs falls back to the remote's
        (path / ".lfsconfig").write_text(elsewhere, encoding="utf-8")
        _commit(path, ".lfsconfig")
        base = git(path, "rev-parse", "HEAD")
        git(path, "rm", "-q", ".lfsconfig")
        git(path, "-c", "user.name=T", "-c", "user.email=t@example.test", "commit", "-q", "-m", "gone")
    elif case == "alias":  # no git-lfs: git would fall back to the repository's alias
        _without_lfs(tmp_path, monkeypatch)
        git(path, "config", "alias.lfs", f"!touch {tmp_path / 'alias-ran'}")
    elif case == "head":  # committed, then out of the index and the work tree: git-lfs reads HEAD
        (path / ".lfsconfig").write_text(elsewhere, encoding="utf-8")
        _commit(path, ".lfsconfig")
        git(path, "rm", "-q", "--cached", ".lfsconfig")
        (path / ".lfsconfig").unlink()
    elif case == "link":
        (tmp_path / "elsewhere").write_text(elsewhere, encoding="utf-8")
        (path / ".lfsconfig").symlink_to(tmp_path / "elsewhere")
    elif case == "same-link":  # the base's own content, through a link that can point anywhere later
        (path / ".lfsconfig").write_text(elsewhere, encoding="utf-8")
        _commit(path, ".lfsconfig")
        base = git(path, "rev-parse", "HEAD")
        (tmp_path / "same").write_text(elsewhere, encoding="utf-8")
        (path / ".lfsconfig").unlink()
        (path / ".lfsconfig").symlink_to(tmp_path / "same")
    elif case == "missing":
        _without_lfs(tmp_path, monkeypatch)
    elif case == "dash-url":
        git(path, "config", "remote.origin.pushurl", "--upload-pack=x")
    elif case == "dash-remote":
        git(path, "config", "remote.-x.url", str(tmp_path / "x.git"))
        remote = "-x"
    with pytest.raises(DomainError, match=expected.replace("(", r"\(").replace(")", r"\)")):
        repository_hooks.push_lfs(path, remote, "task/T-1", base)
    if case != "failed":
        assert not seen.exists() or seen.read_text(encoding="utf-8") == ""
    assert not (tmp_path / "alias-ran").exists()


def test_the_hooks_folder_is_the_one_the_settings_name(lfs_repo, tmp_path):
    path, _ = lfs_repo
    ran = tmp_path / "ran"
    _plant(path / ".git" / "hooks", ran, ("pre-commit", "pre-push.sample"))
    (path / ".git" / "hooks" / "commit-msg").write_text("#!/bin/sh\n", encoding="utf-8")  # not executable
    assert repository_hooks.skipped(path, ("pre-commit", "commit-msg", "pre-push")) == ["pre-commit"]
    _plant(path / ".husky" / "_", ran, ("pre-push",))
    git(path, "config", "core.hooksPath", ".husky/_")
    assert repository_hooks.skipped(path, ("pre-commit", "pre-push")) == ["pre-push"]
    git(path, "config", "core.hooksPath", str(tmp_path / "nowhere"))
    assert repository_hooks.skipped(path, ("pre-commit", "pre-push")) == []
    shut = tmp_path / "shut"
    _plant(shut, ran, ("pre-push",))
    git(path, "config", "core.hooksPath", str(shut))
    shut.chmod(0)  # a folder that cannot be searched names nothing; it never stops a publish
    try:
        assert repository_hooks.skipped(path, ("pre-commit", "pre-push")) == []
    finally:
        shut.chmod(0o700)
    assert _ran(ran) == []  # only looked at


def test_a_hooks_folder_that_cannot_be_read_names_nothing(lfs_repo, monkeypatch):
    """Python 3.11 raises where 3.14 answers False (a folder that cannot be searched)."""
    path, _ = lfs_repo

    def refused(self):
        raise PermissionError(13, "denied", str(self))

    monkeypatch.setattr(Path, "is_file", refused)
    assert repository_hooks.skipped(path, ("pre-commit", "pre-push")) == []


@pytest.mark.parametrize(("snapshot", "latest", "expected"), [(True, True, True), (True, False, False),
                                                              (False, True, False)])  # fmt: skip
def test_the_setting_counts_only_when_both_the_snapshot_and_the_latest_profile_have_it(
    runtime, snapshot, latest, expected
):
    profile = _profile(runtime)
    if latest:
        profile[repository_hooks.PROFILE_KEY] = ON
    runtime.store.revise_profile("P", profile, 0)
    resolved = {repository_hooks.PROFILE_KEY: ON} if snapshot else {}
    assert repository_hooks.enabled(resolved, runtime.store.db.path, "P") is expected
    assert repository_hooks.enabled({repository_hooks.PROFILE_KEY: ON}, runtime.root / "missing.db", "P") is False


def test_the_setting_is_a_project_setting_of_one_shape(runtime):
    profile = _profile(runtime)
    for value in (ON, None):  # never turned on or off for one task
        runtime.store.create_plan("P", f"O{value}", "D", 1, [
            {"id": f"O{value}", "title": "Override", "config_override": {repository_hooks.PROFILE_KEY: value}}])
        runtime.store.approve("plan", f"O{value}", 1, "user")
        with pytest.raises(DomainError, match="작업별 설정 불가"):
            runtime.resolve_snapshot(f"O{value}")
    for wrong in ({"run_on_publish": False}, {"run_on_publish": "yes"}, {"run_on_publish": 1}, True, None,
                  {"run_on_publish": True, "extra": 1}):  # fmt: skip
        with pytest.raises(DomainError, match="형식"):
            repository_trust.check_profile({repository_hooks.PROFILE_KEY: wrong})  # CLI profile commands too
    profile[repository_hooks.PROFILE_KEY] = {"run_on_publish": "yes"}
    runtime.store.revise_profile("P", profile, 0)
    runtime.store.create_plan("P", "BAD", "D", 1, [{"id": "B", "title": "Bad"}])
    runtime.store.approve("plan", "BAD", 1, "user")
    with pytest.raises(DomainError, match="형식"):
        runtime.resolve_snapshot("B")
    profile[repository_hooks.PROFILE_KEY] = ON
    runtime.store.revise_profile("P", profile, 1)
    runtime.store.create_plan("P", "ON", "D", 1, [{"id": "H", "title": "Hooks"}])
    runtime.store.approve("plan", "ON", 1, "user")
    assert runtime.resolve_snapshot("H")[repository_hooks.PROFILE_KEY] == ON


def test_the_setting_round_trips_and_is_stored_only_when_on(tmp_path):
    root = tmp_path / "project"
    service = ProjectSetup(root)
    service.save(config(root))
    before = service.current_profile()[2]
    value = service.read()
    assert value["repository_hooks"] is False and repository_hooks.PROFILE_KEY not in before
    value["repository_hooks"] = True
    assert service.save(value)["settings"]["repository_hooks"] is True
    assert service.current_profile()[2][repository_hooks.PROFILE_KEY] == ON
    kept = service.read()
    kept.pop("repository_hooks")
    service.save(kept)  # a save that does not mention it keeps it
    assert service.current_profile()[2][repository_hooks.PROFILE_KEY] == ON
    value = service.read()
    value["repository_hooks"] = False
    service.save(value)
    assert repository_hooks.PROFILE_KEY not in service.current_profile()[2]
    for wrong in ("true", 1, None):
        value["repository_hooks"] = wrong
        with pytest.raises(DomainError, match="켜기·끄기"):
            service.save(value)


def test_a_hook_named_in_the_settings_never_runs_on_the_commit_made_for_the_user(lfs_repo, tmp_path):
    """Git 2.50.1 does not run ``hook.<name>.command`` yet; a Git that does must not get past the
    guard unnoticed (core.hooksPath may not turn those off)."""
    path, _ = lfs_repo
    ran = tmp_path / "ran"
    program = tmp_path / "configured.sh"
    program.write_text(f"#!/bin/sh\necho configured >> '{ran}'\nexit 0\n", encoding="utf-8")
    program.chmod(0o700)
    git(path, "config", "hook.mark.command", str(program))
    git(path, "config", "hook.mark.event", "pre-commit")
    (path / "a.txt").write_text("changed\n", encoding="utf-8")
    target = RepositoryTarget(name="app", path=path, remote="origin", default_branch="main", branch_prefix="task")
    git(path, "config", "user.name", "T")
    git(path, "config", "user.email", "t@example.test")
    result = publish_repository(target=target, task_id="T-1", commit=True, push=False, branch=None,
                                message="change", dry_run=False, include_paths=["a.txt"])  # fmt: skip
    assert result.committed and _ran(ran) == []


@pytest.mark.skipif(shutil.which("git-lfs") is None, reason="git-lfs is not installed here")
def test_git_lfs_itself_sends_the_branch_s_objects_with_hooks_off(tmp_path, monkeypatch):
    """The step DevRoster runs in place of the pre-push hook, with git-lfs itself (not measured on
    the machine this was written on: it has no git-lfs)."""
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", os.devnull)
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    path, bare = tmp_path / "repo", tmp_path / "remote.git"
    path.mkdir()
    subprocess.run(["git", "init", "--bare", "-q", str(bare)], check=True)
    git(path, "init", "-q", "-b", "main")
    git(path, "lfs", "install", "--local", "--skip-smudge")
    git(path, "remote", "add", "origin", str(bare))
    git(path, "-c", "user.name=T", "-c", "user.email=t@example.test", "commit", "-q", "--allow-empty", "-m", "base")
    base = git(path, "rev-parse", "HEAD")
    git(path, "lfs", "track", "*.bin")
    (path / "a.bin").write_bytes(b"large content\n" * 100)
    git(path, "add", ".gitattributes", "a.bin")
    git(path, "-c", "user.name=T", "-c", "user.email=t@example.test", "commit", "-q", "-m", "lfs")
    assert repository_hooks.push_lfs(path, "origin", "main", base) is True
    stored = [file for file in (bare / "lfs" / "objects").rglob("*") if file.is_file()]
    assert len(stored) == 1


def _name_hooks_in_settings(path, ran, events, name="mark"):
    """``hook.<name>`` settings (Git 2.54 or later runs them) that write each event they ran on."""
    program = path.parent / "configured.sh"
    program.write_text(f"#!/bin/sh\necho \"$1\" >> '{ran}'\nexit 0\n", encoding="utf-8")
    program.chmod(0o700)
    for event in events:
        git(path, "config", f"hook.{name}-{event}.command", f"'{program}' {event}")
        git(path, "config", f"hook.{name}-{event}.event", event)


def test_every_guarded_git_turns_off_hooks_named_in_the_settings(lfs_repo, tmp_path):
    """Git 2.55 or later has a switch for each event; an older Git ignores it (2.54: see below)."""
    path, _ = lfs_repo
    ran = tmp_path / "ran"
    events = ("pre-commit", "prepare-commit-msg", "commit-msg", "post-commit", "post-index-change", "reference-transaction")
    _name_hooks_in_settings(path, ran, events)
    for guard in (git_guard.INTERNAL, git_guard.ON_BEHALF):
        assert {f"hook.{event}.enabled=false" for event in events} <= set(guard)
        (path / "a.txt").write_text(f"{len(guard)}\n", encoding="utf-8")
        for arguments in (("add", "a.txt"), ("-c", "user.name=T", "-c", "user.email=t@example.test", "commit", "-q", "-m", "x")):
            subprocess.run(["git", *guard, "-C", str(path), *arguments], check=True, env=git_guard.env())
    if git_guard.git_version() >= (2, 55):
        assert _ran(ran) == []
        git(path, "-c", "user.name=T", "-c", "user.email=t@example.test", "commit", "-q", "--allow-empty", "-m", "control")
        assert set(_ran(ran)) >= {"pre-commit", "commit-msg", "post-commit"}  # they do run without the guard
    assert not any(setting.startswith("hook.") for setting in git_guard.WITH_HOOKS)


def test_hooks_named_in_the_settings_are_named_as_skipped(lfs_repo, tmp_path, monkeypatch):
    path, _ = lfs_repo
    _name_hooks_in_settings(path, tmp_path / "ran", ("pre-commit", "pre-push"))
    git(path, "config", "hook.mark-pre-push.enabled", "false")  # turned off by the user: not one that would have run
    git(path, "config", "hook.reset.command", "true")
    git(path, "config", "--add", "hook.reset.event", "pre-commit")
    git(path, "config", "--add", "hook.reset.event", "")  # an empty value takes back the ones before it
    names = ("pre-commit", "pre-push")
    monkeypatch.setattr(git_guard, "git_version", lambda *_: (2, 55))
    assert repository_hooks.skipped(path, names) == ["pre-commit(Git 설정 hook.mark-pre-commit)"]
    monkeypatch.setattr(git_guard, "git_version", lambda *_: (2, 53))  # this Git never runs them
    assert repository_hooks.skipped(path, names) == []


@pytest.mark.parametrize("said,refused", [
    ("2.53.4", False), ("2.54.0", True), ("2.54.1.windows.1", True), ("2.55.0", False), ("3.0.0", False),
])  # fmt: skip
@pytest.mark.skipif(sys.platform == "win32", reason="a shell script stands in for git")
def test_no_guarded_git_starts_where_named_hooks_cannot_be_turned_off(tmp_path, monkeypatch, said, refused):
    """Git 2.54 runs hooks the settings name and has no switch for them all."""
    program = tmp_path / "bin" / "git"
    program.parent.mkdir()

    def says(version):
        program.write_text(f"#!/bin/sh\necho git version {version}\n", encoding="utf-8")
        program.chmod(0o700)

    says(said)
    monkeypatch.setenv("PATH", f"{program.parent}{os.pathsep}/usr/bin:/bin")
    for environment in (git_guard.env, git_guard.gh_env, lambda: git_guard.env(internal=False)):
        if refused:
            with pytest.raises(DomainError, match=r"Git 2\.54은 .*2\.55 이상"):
                environment()
        else:
            environment()
    says("2.55.10")  # upgraded while the app is open
    monkeypatch.setattr(git_guard, "VERSION_KEPT", 0)
    git_guard.env()


def test_a_publish_with_a_git_that_cannot_turn_them_off_changes_nothing(runtime, tmp_path, monkeypatch):
    binding = _approved(runtime, "L", "off")
    before = git(Path(binding["worktree"]), "rev-parse", "HEAD")
    monkeypatch.setattr(git_guard, "git_version", lambda *_: (2, 54))
    with pytest.raises(DomainError, match=r"2\.55 이상"):
        PublishAdapter(runtime, external=lambda arguments: pytest.fail("no GitHub call")).publish("L", "source", "p-1")
    monkeypatch.undo()
    assert git(Path(binding["worktree"]), "rev-parse", "HEAD") == before


@pytest.mark.skipif(sys.platform == "win32", reason="a shell script stands in for git")
def test_a_git_that_does_not_say_its_version_is_refused_and_asked_again(tmp_path, monkeypatch):
    program, answers = tmp_path / "bin" / "git", tmp_path / "answers"
    program.parent.mkdir()
    program.write_text(f"#!/bin/sh\ntest -e '{answers}' && echo git version 2.55.0\n", encoding="utf-8")
    program.chmod(0o700)
    monkeypatch.setenv("PATH", f"{program.parent}{os.pathsep}/usr/bin:/bin")
    with pytest.raises(DomainError, match="버전을 확인하지 못해"):
        git_guard.env()
    answers.touch()  # the same program file: the failure was not remembered
    git_guard.env()


def test_the_diagnosis_names_a_git_that_cannot_turn_them_off(tmp_path, monkeypatch):
    monkeypatch.setattr(git_guard, "git_version", lambda *_: (2, 54))
    found = next(check for check in diagnostics.diagnose(tmp_path)["checks"] if check["check"] == "git")
    assert found["status"] == "fail" and "2.55 이상" in found["message"]


def test_the_version_is_asked_by_name_again_after_a_while_and_for_another_selection(monkeypatch):
    """Asked the way every git is started, so no other program answers for the one that would run."""
    asked, clock = [], [1000.0]

    def answer(command, **options):
        if command[-1] == "version":
            asked.append((command[0], options["env"].get("DEVELOPER_DIR")))
        return subprocess.CompletedProcess(command, 0, "git version 2.55.0\n", "")

    monkeypatch.setattr(git_guard, "_VERSIONS", {})
    monkeypatch.setattr(git_guard, "VERSION_KEPT", 10.0)
    monkeypatch.setattr(git_guard.time, "monotonic", lambda: clock[0])
    monkeypatch.setattr(git_guard.subprocess, "run", answer)
    monkeypatch.delenv("DEVELOPER_DIR", raising=False)
    git_guard.env()
    clock[0] += 9
    git_guard.env()
    assert asked == [("git", None)]
    clock[0] += 1
    git_guard.env()
    assert asked == [("git", None)] * 2
    monkeypatch.setenv("DEVELOPER_DIR", "/other")
    git_guard.env()
    assert asked[2:] == [("git", "/other")]


def test_no_git_at_all_is_left_to_the_call_that_follows(tmp_path, monkeypatch):
    def missing(command, **options):
        raise FileNotFoundError(command[0])

    monkeypatch.setattr(git_guard, "_VERSIONS", {})
    monkeypatch.setattr(git_guard.subprocess, "run", missing)
    assert git_guard.git_version() == (0, 0)
    git_guard.env()


def test_the_diagnosis_of_a_registered_repository_still_reports_a_refused_git(runtime, monkeypatch):
    monkeypatch.setattr(git_guard, "git_version", lambda *_: (2, 54))
    rows = {row["check"]: row for row in diagnostics.diagnose(runtime.root)["checks"]}
    assert "2.55 이상" in rows["git"]["message"]
    assert any(name.startswith("repository:") and row["status"] == "fail" for name, row in rows.items())


def test_the_skill_store_runs_its_git_with_the_guard(tmp_path, monkeypatch):
    git_guard.git_version()  # asked before the recording starts
    commands = []

    def record(command, **options):
        commands.append(command)
        return subprocess.CompletedProcess(command, 0, "", "")

    monkeypatch.setattr(skill_store.subprocess, "run", record)
    skill_store._git("checkout", "-q", "FETCH_HEAD", cwd=tmp_path)
    assert commands == [["git", *git_guard.INTERNAL, "checkout", "-q", "FETCH_HEAD"]]
    monkeypatch.setattr(git_guard, "git_version", lambda *_: (2, 54))
    with pytest.raises(DomainError, match="2.55 이상"):
        skill_store._git("checkout", "-q", "FETCH_HEAD", cwd=tmp_path)
    assert len(commands) == 1


def test_an_event_the_user_turned_off_is_not_named_as_skipped(lfs_repo, tmp_path, monkeypatch):
    path, _ = lfs_repo
    monkeypatch.setattr(git_guard, "git_version", lambda *_: (2, 55))
    _name_hooks_in_settings(path, tmp_path / "ran", ("pre-commit", "commit-msg", "post-commit"))
    git(path, "config", "hook.pre-commit.enabled", "false")
    for key, value in (("COUNT", "1"), ("KEY_0", "hook.post-commit.enabled"), ("VALUE_0", " 0x0")):
        monkeypatch.setenv(f"GIT_CONFIG_{key}", value)  # or in the shell
    named = repository_hooks.skipped(path, repository_hooks.COMMIT_HOOKS)
    assert [name for name in named if "Git 설정" in name] == ["commit-msg(Git 설정 hook.mark-commit-msg)"]


@pytest.mark.parametrize("setting", ["command", "parallel"])
def test_a_setting_that_takes_an_event_name_does_not_bring_named_hooks_back(lfs_repo, tmp_path, monkeypatch, setting):
    """Git 2.55 or later takes ``hook.<event>.enabled`` for a hook of that name, not for the event,
    once the settings hold ``hook.<event>.command`` or a true ``.parallel`` (measured, Git 2.56.1)."""
    path, _ = lfs_repo
    ran = tmp_path / "ran"
    _name_hooks_in_settings(path, ran, ("pre-commit",))
    git(path, "config", f"hook.pre-commit.{setting}", "true")
    common = path / ".git"
    if setting == "command":  # no -c takes it back
        monkeypatch.setattr(git_guard, "git_version", lambda *_: (2, 55))
        with pytest.raises(DomainError, match=r"hook\.pre-commit\.command"):
            git_trust.require(path, common, name="app")
        monkeypatch.setattr(git_guard, "git_version", lambda *_: (2, 50))
        git_trust.require(path, common, name="app")  # an older git runs none of them
        return
    subprocess.run(["git", *git_guard.ON_BEHALF, "-C", str(path), "-c", "user.name=T", "-c", "user.email=t@example.test",
                    "commit", "-q", "--allow-empty", "-m", "x"], check=True, env=git_guard.env(internal=False))  # fmt: skip
    assert _ran(ran) == []


def test_the_diagnosis_goes_by_the_git_that_answers(tmp_path, monkeypatch):
    monkeypatch.setattr(diagnostics.shutil, "which", lambda *a, **k: None)
    for version, status in (((2, 50), "pass"), ((0, 0), "fail")):
        monkeypatch.setattr(git_guard, "git_version", lambda *_, v=version: v)
        found = next(row for row in diagnostics.diagnose(tmp_path)["checks"] if row["check"] == "git")
        assert found["status"] == status
