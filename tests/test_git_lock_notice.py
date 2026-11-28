"""A Git lock file left by a git that died with DevRoster (T-54 stage 2, plan §3.2-4, C6/C7):
publishing and local completion stop with a notice naming the lock file, never delete it, and
work again once the user removed it. Other git failures keep their own errors."""

from pathlib import Path

import pytest
from crash_harness import git, no_way_out  # noqa: F401 - no_way_out is an autouse fixture
from test_crash_recovery import adapter, commits_since_base, publish_ready, records

from agent_dev.domain.errors import DomainError, ErrorCode


def git_dir(folder):
    return Path(git(folder, "rev-parse", "--absolute-git-dir").stdout.strip())


def test_a_left_lock_in_the_worktree_stops_publishing_with_its_path(tmp_path):
    """C6: git in the task worktree finds index.lock: a POLICY_VIOLATION naming that file, no
    commit and no record; the file stays; removed, the publish goes through."""
    runtime, task, binding = publish_ready(tmp_path)
    lock = git_dir(binding["worktree"]) / "index.lock"
    lock.write_text("", encoding="utf-8")
    with pytest.raises(DomainError) as refused:
        adapter(runtime, tmp_path, binding).publish(task, "source", "publish-1")
    assert refused.value.code == ErrorCode.POLICY_VIOLATION
    message = str(refused.value)
    assert "Git 잠금 파일" in message and str(lock) in message and "다시 게시" in message
    assert lock.exists() and records(runtime, task) == [] and commits_since_base(binding) == 0
    lock.unlink()
    record = adapter(runtime, tmp_path, binding).publish(task, "source", "publish-2")
    assert len(records(runtime, task)) == 1 and commits_since_base(binding) == 1 and record["commit_sha"]


def test_other_git_failures_while_publishing_keep_their_error(tmp_path, monkeypatch):
    """Only the lock is translated: any other git failure is raised as before."""
    from agent_dev.adapters import publishing

    runtime, task, binding = publish_ready(tmp_path)

    def failing(**kwargs):
        raise RuntimeError("fatal: some other git problem")

    monkeypatch.setattr(publishing, "publish_repository", failing)
    with pytest.raises(RuntimeError, match="some other git problem"):
        adapter(runtime, tmp_path, binding).publish(task, "source", "publish-1")


def test_a_left_lock_in_the_default_branch_checkout_stops_completion(tmp_path):
    """C7: the lock is in the source repository's Git folder (where the default branch is checked
    out): the notice names that file — not the worktree's — and nothing changes until it is gone."""
    runtime, task, binding = publish_ready(tmp_path)
    record = adapter(runtime, tmp_path, binding).publish(task, "source", "publish-1")
    source = Path(binding["path"])
    main_before = git(source, "rev-parse", "main").stdout.strip()
    lock = git_dir(source) / "index.lock"
    lock.write_text("", encoding="utf-8")
    with pytest.raises(DomainError) as refused:
        adapter(runtime, tmp_path, binding).complete(task, record["id"], "user", clean_worktree=False)
    assert refused.value.code == ErrorCode.POLICY_VIOLATION
    message = str(refused.value)
    assert str(lock) in message and "다시 완료" in message and str(git_dir(binding["worktree"])) not in message
    assert lock.exists() and git(source, "rev-parse", "main").stdout.strip() == main_before
    assert runtime.store.task(task).state.value == "pr_ready"
    lock.unlink()
    assert adapter(runtime, tmp_path, binding).complete(task, record["id"], "user", clean_worktree=False)["state"] == "completed"
    assert git(source, "rev-parse", "main").stdout.strip() == record["commit_sha"]


def test_a_default_branch_ahead_keeps_the_old_completion_error(tmp_path):
    """A failure that is not a lock (the default branch moved on) reads as before."""
    runtime, task, binding = publish_ready(tmp_path)
    record = adapter(runtime, tmp_path, binding).publish(task, "source", "publish-1")
    source = Path(binding["path"])
    git(source, "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-q", "--allow-empty", "-m", "moved on")
    with pytest.raises(DomainError) as refused:
        adapter(runtime, tmp_path, binding).complete(task, record["id"], "user", clean_worktree=False)
    assert "Git 잠금 파일" not in str(refused.value)
