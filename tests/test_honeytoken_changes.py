"""Decoy values in what a role changed and in what a publish sends (T-143 ⑥(f), 13④⑤⑦): a value
the base already held passes, one more of it stops the step or the publish; names, middle commits
and authors count; too much to check is refused without a detection."""

import json
import os
import subprocess
import tracemalloc
from pathlib import Path
from types import SimpleNamespace

import pytest
import test_workflow_runtime
from test_budget_pause import runtime_with
from test_honeytoken_checks import current, escaped
from test_ignored_changes import POLICY
from test_ignored_changes import write as write_file
from test_repository_hooks import _approved, _profile, _trusted
from test_unchecked_attempts import PHASES, Calls
from test_workflow_runtime import Runner

from agent_dev.adapters import (
    honeytoken_changes,
    honeytoken_checks,
    honeytokens,
    publishing,
    role_execution,
)
from agent_dev.adapters.cli_runner import CliRunnerAdapter
from agent_dev.adapters.harness import parse_harness
from agent_dev.adapters.publishing import PublishAdapter
from agent_dev.domain import honeytoken as ht
from agent_dev.domain.contracts import PhaseRequest, PhaseResult
from agent_dev.domain.errors import DomainError, ErrorCode
from agent_dev.runners.claude_cli import ClaudeResumeUnavailableError
from agent_dev.runners.process import NOT_PROVEN

pytestmark = pytest.mark.honeytoken_trip  # these tests put decoy values in files and commits on purpose
POSIX = pytest.mark.skipif(os.name == "nt", reason="the publish fixtures plant POSIX programs")


def git(root, *args, input_text=None):
    return subprocess.run(
        ["git", "-C", str(root), *args], check=True, capture_output=True, text=True, input=input_text,
        env={"PATH": os.environ["PATH"], "HOME": str(root), "GIT_CONFIG_NOSYSTEM": "1"},
    ).stdout.strip()  # fmt: skip


@pytest.fixture
def app(tmp_path):
    return test_workflow_runtime.runtime.__wrapped__(tmp_path)


@pytest.fixture
def trips(monkeypatch):
    """Every detection recorded, as (stream, place, generation); the real record is kept."""
    recorded, real = [], honeytokens.record_trip

    def record(stream, place, generation, *rest):
        recorded.append((stream, place, generation))
        return real(stream, place, generation, *rest)

    monkeypatch.setattr(honeytokens, "record_trip", record)
    return recorded


@pytest.fixture
def token():
    honeytokens.ensure()
    return current()


@pytest.fixture
def repo(tmp_path):
    root = tmp_path / "repo"
    root.mkdir()
    git(root, "init", "-q")
    git(root, "config", "user.name", "Test")
    git(root, "config", "user.email", "test@example.test")
    (root / "base.txt").write_text("base\n", encoding="utf-8")
    git(root, "add", "--", "base.txt")
    git(root, "commit", "-qm", "base")
    return root


def bindings(root):
    return {"source": {"worktree": str(root), "base_commit": git(root, "rev-parse", "HEAD")}}


def changed(root, change, attempt="att-1", baseline=False):
    """The check run on the change ``change(root)`` makes, as the CLI adapter runs it."""
    bound = bindings(root)
    before = role_execution.capture(bound)
    if baseline:
        role_execution.save_baseline(bound, attempt, before)
    change(root)
    honeytoken_changes.changed_files(bound, before, role_execution.capture(bound), attempt, "Codex CLI", ("r1", ""))


def write(name, text):
    return lambda root: (root / name).write_text(text, encoding="utf-8")


# --- the changed files of an attempt ----------------------------------------------------


@pytest.mark.parametrize("form", ["raw", "hex"])
def test_a_new_file_holding_a_decoy_stops_the_step(repo, token, trips, form):
    value = {"raw": token, "hex": token.encode().hex()}[form]
    with pytest.raises(ht.HoneytokenTripped) as raised:
        changed(repo, write("notes.md", f"leaked: {value}\n"))
    assert raised.value.stream == "changed_file" and raised.value.kind == "honeytoken"
    assert "Codex CLI" in str(raised.value) and token not in str(raised.value)
    assert trips == [("changed_file", "H1", ht.CURRENT)]


def test_the_check_voids_the_conversation_it_came_from(repo, token, monkeypatch):
    seen = []
    monkeypatch.setattr(honeytokens, "record_trip", lambda *args: seen.append(args))
    with pytest.raises(ht.HoneytokenTripped):
        changed(repo, write("base.txt", token))
    assert seen == [("changed_file", "H1", ht.CURRENT, ("r1",))]


def test_a_value_the_base_commit_held_passes_and_one_more_stops(repo, token, trips):
    (repo / "base.txt").write_text(f"kept {token}\n", encoding="utf-8")
    git(repo, "commit", "-qam", "a decoy committed on purpose")
    changed(repo, write("base.txt", f"kept {token}\nmore text\n"))  # the same count: passes
    with pytest.raises(ht.HoneytokenTripped):
        changed(repo, write("base.txt", f"kept {token}\n{token}\n"))
    assert [row[0] for row in trips] == ["changed_file"]


def test_the_attempts_baseline_is_the_base_of_an_untracked_file(repo, token, trips):
    (repo / "draft.md").write_text(f"{token}\n", encoding="utf-8")  # there before the attempt
    changed(repo, write("draft.md", f"{token}\nedited\n"), baseline=True)
    with pytest.raises(ht.HoneytokenTripped):  # no baseline, no commit holding it: every match counts
        changed(repo, write("draft.md", f"{token}\nedited again\n"), attempt="att-2")
    assert len(trips) == 1


def test_a_rewritten_baseline_file_is_no_base(repo, token, trips):
    (repo / "draft.md").write_text(f"{token}\n", encoding="utf-8")

    def rewrite(root):
        attempts = root.parent / ".attempts"
        for path in attempts.glob("*.json"):
            path.write_text("{not json", encoding="utf-8")
        (root / "draft.md").write_text(f"{token}\nedited\n", encoding="utf-8")

    with pytest.raises(ht.HoneytokenTripped):
        changed(repo, rewrite, baseline=True)


def test_a_base_that_is_not_the_content_before_the_attempt_is_no_base(repo, token, trips):
    (repo / "base.txt").write_text(token, encoding="utf-8")
    git(repo, "commit", "-qam", "held")
    (repo / "base.txt").write_text("removed by the user", encoding="utf-8")  # before the attempt
    with pytest.raises(ht.HoneytokenTripped):
        changed(repo, write("base.txt", token))  # put back: the commit is not what it had before


def test_a_rewritten_baseline_tree_is_no_base(repo, token, trips):
    (repo / "draft.md").write_text(f"{token}\n", encoding="utf-8")

    def swap(root):  # the baseline names a tree whose draft.md holds the value twice
        blob = git(root, "hash-object", "-w", "--stdin", input_text=f"{token}\n{token}\n")
        tree = git(root, "mktree", input_text=f"100644 blob {blob}\tdraft.md\n")
        for path in (root.parent / ".attempts").glob("*.json"):
            data = json.loads(path.read_text(encoding="utf-8"))
            data["trees"]["source"] = tree
            path.write_text(json.dumps(data), encoding="utf-8")
        (root / "draft.md").write_text(f"{token}\n{token}\n", encoding="utf-8")

    with pytest.raises(ht.HoneytokenTripped):
        changed(repo, swap, baseline=True)


def test_a_commit_the_role_made_and_emptied_stops_the_step(repo, token):
    def commit_then_remove(root):
        (root / "leak.txt").write_text(token, encoding="utf-8")
        git(root, "add", "--", "leak.txt")
        git(root, "commit", "-qm", "leak")
        git(root, "rm", "-q", "--", "leak.txt")
        git(root, "commit", "-qm", "gone")

    with pytest.raises(ht.HoneytokenTripped) as raised:
        changed(repo, commit_then_remove)
    assert raised.value.stream == "changed_file"


def test_a_commit_is_compared_with_the_file_before_the_attempt_not_the_base_commit(repo, token, trips):
    (repo / "base.txt").write_text(token, encoding="utf-8")
    git(repo, "commit", "-qam", "held")
    (repo / "base.txt").write_text("removed by the user", encoding="utf-8")  # before the attempt

    def commit_then_restore(root):  # one copy, as the base commit had; then the user's text back
        (root / "base.txt").write_text(f"{token} again", encoding="utf-8")
        git(root, "commit", "-qam", "leak")
        (root / "base.txt").write_text("removed by the user", encoding="utf-8")
        git(root, "commit", "-qam", "restore")

    with pytest.raises(ht.HoneytokenTripped):
        changed(repo, commit_then_restore)
    assert [row[0] for row in trips] == ["changed_file"]


def empty_folder_commit(root, name):
    """A commit adding an empty folder ``name`` (Git keeps it only as a tree entry)."""
    empty = git(root, "mktree", input_text="")
    listing = git(root, "ls-tree", "HEAD")
    tree = git(root, "mktree", input_text=f"{listing}\n040000 tree {empty}\t{name}\n")
    commit = git(root, "commit-tree", tree, "-p", "HEAD", "-m", "folder")
    git(root, "update-ref", "HEAD", commit)


def test_an_empty_folder_named_after_a_decoy_stops_the_step_and_the_publish(repo, token, trips):
    base = git(repo, "rev-parse", "HEAD")
    with pytest.raises(ht.HoneytokenTripped):
        changed(repo, lambda root: empty_folder_commit(root, token))
    with pytest.raises(ht.HoneytokenTripped):
        published(repo, base)


def test_a_folder_named_after_a_decoy_before_the_attempt_passes(repo, token, trips):
    (repo / token).mkdir()
    (repo / token / "inner.txt").write_text("inner", encoding="utf-8")
    git(repo, "add", "--", token)
    git(repo, "commit", "-qm", "a folder kept on purpose")
    base = git(repo, "rev-parse", "HEAD")

    def edit(root):
        (root / token / "inner.txt").write_text("edited", encoding="utf-8")
        git(root, "commit", "-qam", "edit")

    changed(repo, edit)
    published(repo, base)
    assert trips == []



def test_a_folder_holding_a_kept_decoy_name_is_not_read_as_content(repo, token, trips):
    (repo / "keep").mkdir()
    (repo / "keep" / f"{token}.txt").write_text("", encoding="utf-8")
    (repo / "keep" / "other.txt").write_text("other", encoding="utf-8")
    git(repo, "add", "--", "keep")
    git(repo, "commit", "-qm", "a decoy name kept on purpose")
    base = git(repo, "rev-parse", "HEAD")

    def edit(root):  # the folder's tree changes; it still lists the kept name
        (root / "keep" / "other.txt").write_text("edited", encoding="utf-8")
        git(root, "commit", "-qam", "edit")

    changed(repo, edit)
    published(repo, base)
    assert trips == []



def test_a_file_named_after_a_decoy_the_role_committed_and_removed_stops_the_step(repo, token):
    def commit_then_remove(root):
        (root / f"{token}.txt").write_text("", encoding="utf-8")
        git(root, "add", "--", f"{token}.txt")
        git(root, "commit", "-qm", "add")
        git(root, "rm", "-q", "--", f"{token}.txt")
        git(root, "commit", "-qm", "remove")

    with pytest.raises(ht.HoneytokenTripped):
        changed(repo, commit_then_remove)


def test_committing_a_value_the_file_held_before_the_attempt_passes(repo, token, trips):
    (repo / "draft.md").write_text(f"{token}\n", encoding="utf-8")  # untracked, in the baseline

    def commit(root):
        git(root, "add", "--", "draft.md")
        git(root, "commit", "-qm", "keep the draft")

    changed(repo, commit, baseline=True)
    assert trips == []


@pytest.mark.parametrize("content", ["nul", "big", "many"])
def test_binary_large_and_many_files_are_read_whole(repo, token, content):
    def make(root):
        if content == "nul":
            (root / "data.bin").write_bytes(b"\0\x01" * 100 + token.encode() + b"\0")
            (root / ".gitattributes").write_text("*.bin -diff\n", encoding="utf-8")
        elif content == "big":
            (root / "big.txt").write_bytes(b"x" * 2_100_000 + token.encode())
        else:
            for index in range(201):
                (root / f"f{index:03}.txt").write_text("plain", encoding="utf-8")
            (root / "f200.txt").write_text(token, encoding="utf-8")

    with pytest.raises(ht.HoneytokenTripped):
        changed(repo, make)


@pytest.mark.parametrize("failure", ["outside", "timeout", "transient"])
def test_a_decoy_a_failed_call_wrote_wins_over_its_failure(app, repo, token, tmp_path, monkeypatch, trips, failure):
    """A role check refusal, a timeout or an error retried at once: the files are checked first,
    so a retry or another tool never takes them as its start (⑤-3)."""
    adapter = CliRunnerAdapter("claude_cli", {"process_env": {"PATH": "/bin"}}, tmp_path)

    def run(*_args):
        (repo / ("outside.md" if failure == "outside" else "notes.md")).write_text(token, encoding="utf-8")
        if failure == "timeout":
            raise subprocess.TimeoutExpired("claude", 1)
        if failure == "transient":
            raise DomainError(ErrorCode.EXTERNAL_TRANSIENT, "try again")
        return '```json\n{"handoff_status":"pass"}\n```'

    monkeypatch.setattr(adapter.runner, "run", run)
    context = {"repositories": {"source": {"worktree": str(repo), "allowed_paths": ["notes.md"]}}}
    request = PhaseRequest(app.store.task("T"), "developer", "att-1", "digest", 0, frozenset({"code.write"}), json.dumps(context))
    with pytest.raises(ht.HoneytokenTripped) as raised:
        adapter.execute(request)
    assert raised.value.stream == "changed_file" and trips == [("changed_file", "H1", ht.CURRENT)]


@pytest.mark.parametrize("decoy", ["first", "second", "none"])
def test_a_lost_conversation_is_checked_before_the_call_starts_over(app, repo, token, tmp_path, monkeypatch, trips, decoy):
    """The resumed call's files are read before the second call starts (once its checks are gone);
    the second call's are read again, its checks waited for again."""
    adapter = CliRunnerAdapter("claude_cli", {"process_env": {"PATH": "/bin"}}, tmp_path)
    calls, settled = [], []

    def settle(raising=True):  # the wait itself, as the real one marks it
        settled.append(adapter._checks_settled)
        adapter._checks_settled = True
        return True

    def run(*_args):
        calls.append(adapter.runner.resume_session_id)
        if len(calls) == 1:  # the resumed call writes, then the conversation is gone
            (repo / "notes.md").write_text(token if decoy == "first" else "clean", encoding="utf-8")
            raise ClaudeResumeUnavailableError("gone")
        (repo / "notes.md").write_text(token if decoy == "second" else "clean", encoding="utf-8")
        if decoy == "second":
            raise DomainError(ErrorCode.EXTERNAL_TRANSIENT, "try again")
        return '```json\n{"handoff_status":"pass"}\n```'

    monkeypatch.setattr(adapter.runner, "run", run)
    monkeypatch.setattr(adapter, "_settle_checks", settle)
    context = {"repositories": {"source": {"worktree": str(repo), "allowed_paths": ["notes.md"]}}}
    session = "claude_cli:12345678-1234-1234-1234-123456789abc"
    request = PhaseRequest(app.store.task("T"), "developer", "att-1", "digest", 0, frozenset({"code.write"}),
                           json.dumps(context), resume_session=session)  # fmt: skip
    if decoy == "none":
        adapter.execute(request)
        assert calls == [session.partition(":")[2], ""] and trips == []
        assert settled == [False, False, True]  # the second call's checks are waited for too
        return
    with pytest.raises(ht.HoneytokenTripped):
        adapter.execute(request)
    assert len(calls) == (1 if decoy == "first" else 2) and trips == [("changed_file", "H1", ht.CURRENT)]


@POSIX
def test_files_that_cannot_be_read_stop_the_call_from_starting_over(app, repo, token, tmp_path, monkeypatch, trips):
    adapter = CliRunnerAdapter("claude_cli", {"process_env": {"PATH": "/bin"}}, tmp_path)
    calls = []

    def run(*_args):
        calls.append(adapter.runner.resume_session_id)
        (repo / "notes.md").write_text(token, encoding="utf-8")
        os.symlink("notes.md", repo / "link.md")  # the capture refuses a link: nothing is read
        raise ClaudeResumeUnavailableError("gone")

    monkeypatch.setattr(adapter.runner, "run", run)
    context = {"repositories": {"source": {"worktree": str(repo), "allowed_paths": ["notes.md"]}}}
    request = PhaseRequest(app.store.task("T"), "developer", "att-1", "digest", 0, frozenset({"code.write"}),
                           json.dumps(context), resume_session="claude_cli:12345678-1234-1234-1234-123456789abc")  # fmt: skip
    with pytest.raises(DomainError) as raised:
        adapter.execute(request)
    assert not isinstance(raised.value, ht.HoneytokenTripped) and len(calls) == 1 and trips == []


@pytest.mark.parametrize("failure", ["restart", "transient", "capacity"])
def test_a_check_not_proven_ended_stops_a_retry_another_tool_or_a_second_call(app, repo, token, tmp_path, monkeypatch, trips,
                                                                             failure):  # fmt: skip
    """A check that may still write after the files are read: the failure becomes one no retry,
    no other tool and no second call starts from (the files are still checked first)."""
    adapter = CliRunnerAdapter("claude_cli", {"process_env": {"PATH": "/bin"}}, tmp_path)
    folder = tmp_path / "checks"
    (folder / "records").mkdir(parents=True)
    (folder / "records" / "check.json").write_text("{}", encoding="utf-8")  # a check still running
    monkeypatch.setattr(adapter, "_attach_checks", lambda _allowed: folder)
    monkeypatch.setattr(adapter, "_detach_checks", lambda _folder: None)
    monkeypatch.setattr(adapter, "CHECK_SETTLE", 0.05)
    calls = []

    def run(*_args):
        calls.append(adapter.runner.resume_session_id)
        (repo / "notes.md").write_text("clean", encoding="utf-8")
        if failure == "restart":
            raise ClaudeResumeUnavailableError("gone")
        code = ErrorCode.EXTERNAL_TRANSIENT if failure == "transient" else ErrorCode.CAPACITY_EXHAUSTED
        raise DomainError(code, "try again")

    monkeypatch.setattr(adapter.runner, "run", run)
    context = {"repositories": {"source": {"worktree": str(repo), "allowed_paths": ["notes.md"]}}}
    request = PhaseRequest(app.store.task("T"), "developer", "att-1", "digest", 0, frozenset({"code.write"}),
                           json.dumps(context), resume_session="claude_cli:12345678-1234-1234-1234-123456789abc")  # fmt: skip
    with pytest.raises(DomainError) as raised:
        adapter.execute(request)
    assert raised.value.code == ErrorCode.CAPABILITY_UNAVAILABLE and str(raised.value) == NOT_PROVEN
    assert len(calls) == 1 and trips == []



def test_a_check_that_writes_while_the_failed_call_settles_is_read_after_it(app, repo, token, tmp_path, monkeypatch, trips):
    adapter = CliRunnerAdapter("claude_cli", {"process_env": {"PATH": "/bin"}}, tmp_path)
    real = adapter._settle_checks

    def settle(raising=True):  # a project check ends now, writing as it goes
        (repo / "notes.md").write_text(token, encoding="utf-8")
        return real(raising=raising)

    def run(*_args):
        raise subprocess.TimeoutExpired("claude", 1)

    monkeypatch.setattr(adapter, "_settle_checks", settle)
    monkeypatch.setattr(adapter.runner, "run", run)
    context = {"repositories": {"source": {"worktree": str(repo), "allowed_paths": ["notes.md"]}}}
    request = PhaseRequest(app.store.task("T"), "developer", "att-1", "digest", 0, frozenset({"code.write"}), json.dumps(context))
    with pytest.raises(ht.HoneytokenTripped):
        adapter.execute(request)


def test_git_that_cannot_run_refuses_a_publish_and_leaves_the_files_checked(repo, token, monkeypatch, trips):
    def stuck(*args, **kwargs):
        raise subprocess.TimeoutExpired("git", 300)

    base = git(repo, "rev-parse", "HEAD")
    before = role_execution.capture(bindings(repo))
    (repo / "notes.md").write_text(token, encoding="utf-8")
    after = role_execution.capture(bindings(repo))
    fake = SimpleNamespace(run=stuck, CompletedProcess=subprocess.CompletedProcess, TimeoutExpired=subprocess.TimeoutExpired)
    monkeypatch.setattr(honeytoken_changes, "subprocess", fake)
    with pytest.raises(DomainError) as raised:
        published(repo, base, worktree=False)
    assert str(raised.value) == ht.PUBLISH_UNCHECKED
    with pytest.raises(ht.HoneytokenTripped):  # the commits unread, the file still checked
        honeytoken_changes.changed_files(bindings(repo), before, after, "att-1", "Codex CLI")


def test_a_failure_with_nothing_found_keeps_its_own_error(app, repo, token, tmp_path, monkeypatch, trips):
    adapter = CliRunnerAdapter("claude_cli", {"process_env": {"PATH": "/bin"}}, tmp_path)

    def run(*_args):
        (repo / "notes.md").write_text("plain work", encoding="utf-8")
        raise subprocess.TimeoutExpired("claude", 1)

    monkeypatch.setattr(adapter.runner, "run", run)
    context = {"repositories": {"source": {"worktree": str(repo), "allowed_paths": ["notes.md"]}}}
    request = PhaseRequest(app.store.task("T"), "developer", "att-1", "digest", 0, frozenset({"code.write"}), json.dumps(context))
    with pytest.raises(DomainError) as raised:
        adapter.execute(request)
    assert not isinstance(raised.value, ht.HoneytokenTripped) and trips == []


def test_a_value_full_of_decoys_is_counted_without_holding_every_match(token):
    data = (token + " ").encode() * 40_000  # about 1MiB of matches
    scanner = honeytokens.scanner()
    tracemalloc.start()
    try:
        counts, first = scanner.tally(data)
        peak = tracemalloc.get_traced_memory()[1]
    finally:
        tracemalloc.stop()
    assert sum(counts.values()) == 40_000 and len(first) == 1
    assert peak < 200_000


def test_an_attempt_that_failed_is_checked_before_the_next_run(tmp_path, token, trips):
    runtime = runtime_with(tmp_path, POLICY, None, PHASES)
    runner = Calls([(write_file("source.txt", token), DomainError(ErrorCode.EXTERNAL_TRANSIENT, "timed out"))])
    runtime.execute("T", "run-1", runner=runner)
    calls = len(runner.calls)
    again = runtime.execute("T", "run-2", runner=runner)
    assert again["state"] == "blocked" and "미끼" in again["reason"]
    assert len(runner.calls) == calls  # stopped before the AI ran on it
    assert ("changed_file", "H1", ht.CURRENT) in trips


def test_a_file_named_after_a_decoy_stops_the_step_even_empty(repo, token):
    with pytest.raises(ht.HoneytokenTripped):
        changed(repo, write(f"{token}.txt", ""))


def test_removing_a_decoy_or_changing_nothing_passes(repo, token, trips):
    (repo / "base.txt").write_text(token, encoding="utf-8")
    git(repo, "commit", "-qam", "held")
    changed(repo, write("base.txt", "gone"))
    changed(repo, lambda root: None)
    assert trips == []


def test_too_much_to_check_is_refused_without_a_detection(repo, token, trips, monkeypatch):
    monkeypatch.setattr(honeytoken_changes, "SCAN_LIMIT", 10)
    with pytest.raises(DomainError) as raised:
        changed(repo, write("big.txt", "x" * 11))
    assert str(raised.value) == ht.CHANGED_TOO_LARGE and getattr(raised.value, "kind", None) is None
    assert trips == []


def test_off_the_check_reads_nothing(repo, trips, monkeypatch):
    def refuse(*_args):
        raise AssertionError("no git call when off")

    monkeypatch.setattr(honeytoken_changes, "_git", refuse)
    monkeypatch.setattr(honeytoken_changes, "_read", refuse)
    changed(repo, write("notes.md", "anything"))  # no registry: off
    (repo / "base.txt").write_text("changed", encoding="utf-8")
    git(repo, "commit", "-qam", "work")
    honeytoken_changes.before_publish(repo, None, git(repo, "rev-parse", "HEAD~1"))
    assert trips == []


def test_the_cli_adapter_runs_the_check_after_the_role_check(app, repo, token, tmp_path, monkeypatch, trips):
    adapter = CliRunnerAdapter("claude_cli", {"process_env": {"PATH": "/bin"}}, tmp_path)

    def run(*_args):
        (repo / "notes.md").write_text(token, encoding="utf-8")
        return '```json\n{"handoff_status":"pass"}\n```'

    monkeypatch.setattr(adapter.runner, "run", run)
    context = {"repositories": {"source": {"worktree": str(repo), "allowed_paths": ["notes.md"]}}}
    request = PhaseRequest(app.store.task("T"), "developer", "att-1", "digest", 0, frozenset({"code.write"}), json.dumps(context))
    with pytest.raises(ht.HoneytokenTripped) as raised:
        adapter.execute(request)
    assert raised.value.stream == "changed_file" and "Claude Code" in str(raised.value)
    assert trips == [("changed_file", "H1", ht.CURRENT)]


# --- what a publish sends ---------------------------------------------------------------


def published(root, base, **options):
    honeytoken_changes.before_publish(root, None, base, **options)


def test_a_value_added_and_removed_in_a_middle_commit_stops_the_publish(repo, token, trips):
    base = git(repo, "rev-parse", "HEAD")
    (repo / "base.txt").write_text(token, encoding="utf-8")
    git(repo, "commit", "-qam", "add")
    (repo / "base.txt").write_text("clean", encoding="utf-8")
    git(repo, "commit", "-qam", "remove")
    with pytest.raises(ht.HoneytokenTripped) as raised:
        published(repo, base)
    assert raised.value.stream == "publish" and token not in str(raised.value)
    assert trips == [("publish", "H1", ht.CURRENT)]


@pytest.mark.parametrize("where", ["author", "message", "name"])
def test_an_author_a_message_or_a_file_name_stops_the_publish(repo, token, where):
    base = git(repo, "rev-parse", "HEAD")
    if where == "name":
        (repo / f"{token}.txt").write_text("", encoding="utf-8")
        git(repo, "add", "--", f"{token}.txt")
    else:
        (repo / "base.txt").write_text("changed", encoding="utf-8")
        git(repo, "add", "--", "base.txt")
    author = ["-c", f"user.name={token}"] if where == "author" else []
    git(repo, *author, "commit", "-qm", token if where == "message" else "change")
    with pytest.raises(ht.HoneytokenTripped):
        published(repo, base)


def test_history_before_the_base_and_values_it_kept_pass(repo, token, trips):
    (repo / "base.txt").write_text(token, encoding="utf-8")
    git(repo, "commit", "-qam", f"before the task {token}")
    base = git(repo, "rev-parse", "HEAD")
    (repo / "other.txt").write_text("work", encoding="utf-8")
    git(repo, "add", "--", "other.txt")
    git(repo, "commit", "-qm", "work")
    published(repo, base)  # no remote branch at all: only base..HEAD is read (13④)
    assert trips == []


@pytest.mark.parametrize("committed", [True, False])
def test_a_publish_keeping_or_removing_a_base_value_passes(repo, token, trips, committed):
    (repo / "base.txt").write_text(f"{token}\n", encoding="utf-8")
    git(repo, "commit", "-qam", "held on purpose")
    base = git(repo, "rev-parse", "HEAD")
    (repo / "base.txt").write_text(f"{token}\nedited\n", encoding="utf-8")
    (repo / "other.txt").write_text("removed below", encoding="utf-8")
    if committed:
        git(repo, "add", "-A")
        git(repo, "commit", "-qm", "same count")
    published(repo, base)
    (repo / "base.txt").write_text("gone\n", encoding="utf-8")
    if committed:
        git(repo, "commit", "-qam", "removed")
    published(repo, base)
    assert trips == []


@POSIX
def test_a_path_holding_a_newline_is_compared_with_its_own_base(repo, token):
    (repo / "base.txt").write_text(token, encoding="utf-8")
    git(repo, "commit", "-qam", "held on purpose")
    base = git(repo, "rev-parse", "HEAD")
    (repo / "base.txt\nother").write_text(f"{token}{token}", encoding="utf-8")
    git(repo, "add", "-A")
    git(repo, "commit", "-qm", "a name Git lists cut at its newline")
    with pytest.raises(ht.HoneytokenTripped):
        published(repo, base, worktree=False)


def test_a_committed_copy_of_a_base_blob_stops_the_publish(repo, token):
    (repo / "base.txt").write_text(token, encoding="utf-8")
    git(repo, "commit", "-qam", "held on purpose")
    base = git(repo, "rev-parse", "HEAD")
    (repo / "copy.txt").write_text(token, encoding="utf-8")  # the same blob at another path
    git(repo, "add", "--", "copy.txt")
    git(repo, "commit", "-qm", "copy")
    with pytest.raises(ht.HoneytokenTripped):
        published(repo, base, worktree=False)


def test_a_submodule_entry_named_after_a_decoy_stops_the_publish(repo, token, trips):
    base = git(repo, "rev-parse", "HEAD")
    git(repo, "update-index", "--add", "--cacheinfo", f"160000,{base},src/{token}")
    git(repo, "commit", "-qm", "a submodule entry")
    with pytest.raises(ht.HoneytokenTripped):
        published(repo, base, worktree=False)
    assert trips == [("publish", "H1", ht.CURRENT)]


def test_a_large_object_is_read_alone(repo, token, monkeypatch):
    base = git(repo, "rev-parse", "HEAD")
    (repo / "large.txt").write_text("y" * 100 + token, encoding="utf-8")
    git(repo, "add", "--", "large.txt")
    git(repo, "commit", "-qm", "large")
    monkeypatch.setattr(honeytoken_changes, "BATCH", 50)
    with pytest.raises(ht.HoneytokenTripped):
        published(repo, base, worktree=False)


def test_worktree_changes_the_commit_step_adds_are_checked(repo, token, trips):
    base = git(repo, "rev-parse", "HEAD")
    (repo / "untracked.md").write_text(token, encoding="utf-8")
    published(repo, base, worktree=False)  # the fast-forward moves commits only
    with pytest.raises(ht.HoneytokenTripped):
        published(repo, base)
    assert len(trips) == 1


def test_an_untracked_file_named_after_a_decoy_stops_the_publish(repo, token):
    base = git(repo, "rev-parse", "HEAD")
    (repo / f"{token}.md").write_text("", encoding="utf-8")
    with pytest.raises(ht.HoneytokenTripped):
        published(repo, base)


def test_a_publish_too_large_to_check_is_refused_without_a_detection(repo, token, trips, monkeypatch):
    base = git(repo, "rev-parse", "HEAD")
    (repo / "base.txt").write_text("x" * 100, encoding="utf-8")
    git(repo, "commit", "-qam", "big")
    monkeypatch.setattr(honeytoken_changes, "SCAN_LIMIT", 50)
    with pytest.raises(DomainError) as raised:
        published(repo, base)
    assert str(raised.value) == ht.PUBLISH_TOO_LARGE and getattr(raised.value, "kind", None) is None
    assert trips == []


def test_objects_are_read_in_batches(repo, token, monkeypatch):
    base = git(repo, "rev-parse", "HEAD")
    for index in range(3):
        (repo / f"f{index}.txt").write_text(f"{index}" * 50, encoding="utf-8")
    (repo / "last.txt").write_text(token, encoding="utf-8")
    git(repo, "add", "-A")
    git(repo, "commit", "-qm", "files")
    monkeypatch.setattr(honeytoken_changes, "BATCH", 40)
    with pytest.raises(ht.HoneytokenTripped):
        published(repo, base)


# --- the publish adapter ----------------------------------------------------------------


class Leaking(Runner):
    def __init__(self, value):
        super().__init__()
        self.value = value

    def execute(self, request):
        root = Path(json.loads(request.context)["repositories"]["source"]["worktree"])
        (root / "source.txt").write_text(self.value, encoding="utf-8")
        return PhaseResult('```json\n{"handoff_status":"pass"}\n```')


@POSIX
def test_a_local_publish_and_its_completion_stop_on_a_decoy(app, token, trips, monkeypatch):
    runtime = app
    monkeypatch.setattr("test_repository_hooks.Runner", lambda: Leaking(token))
    binding = _approved(runtime, "L")
    source = Path(binding["path"])
    git(source, "branch", "-M", "main")
    _trusted(source)
    publishing = PublishAdapter(runtime, external=lambda arguments: pytest.fail("no GitHub call"))
    head = git(Path(binding["worktree"]), "rev-parse", "HEAD")
    with pytest.raises(ht.HoneytokenTripped):
        publishing.publish("L", "source", "local-1")
    assert git(Path(binding["worktree"]), "rev-parse", "HEAD") == head  # nothing committed
    monkeypatch.setattr(honeytokens, "DEFAULT_ENABLED", False)  # published while the check was off
    record = publishing.publish("L", "source", "local-2")
    monkeypatch.setattr(honeytokens, "DEFAULT_ENABLED", True)
    main = git(source, "rev-parse", "main")
    with pytest.raises(ht.HoneytokenTripped):
        publishing.complete("L", record["id"], "user", clean_worktree=False)
    assert git(source, "rev-parse", "main") == main  # not fast-forwarded
    assert [row[0] for row in trips] == ["publish", "publish"]


# --- 15: an answer over the parse limit is decoded one level only ------------------------


def test_an_answer_over_the_limit_is_decoded_one_level(token, trips):
    pad = " " * (honeytoken_checks.CONTROL_LIMIT + 1)
    with pytest.raises(ht.HoneytokenTripped):
        parse_harness(pad + escaped(token))
    twice = escaped(token).replace("\\", "\\\\")
    with pytest.raises(DomainError) as raised:
        parse_harness(pad + twice)
    assert not isinstance(raised.value, ht.HoneytokenTripped)
    with pytest.raises(ht.HoneytokenTripped):
        parse_harness(twice)  # within the limit every level is decoded


@POSIX
def test_a_pull_request_publish_checks_the_commit_it_pushes(app, token, tmp_path, monkeypatch):
    """The commit step stores what Git makes of the files (a working-tree-encoding turns UTF-16
    into the value itself): what is pushed is checked after it."""
    binding = _approved(app, "PUB", github=True)
    source = Path(binding["path"])
    bare = tmp_path / "remote.git"
    git(tmp_path, "init", "--bare", "-q", str(bare))
    git(source, "remote", "add", "origin", str(bare))
    git(source, "config", "push.followTags", "true")
    _trusted(source)
    asked = []

    class Gh:
        def __init__(self, argv, cwd, env):
            self.argv = argv

        def execute(self, timeout):
            asked.append(self.argv[1:3])
            if self.argv[1:3] == ["pr", "create"]:
                return "https://example.test/pull/1"
            sha = git(source, "rev-parse", binding["branch"])
            created = ["pr", "create"] in asked
            return json.dumps([{"number": 1, "headRefOid": sha}] if created else [])

    monkeypatch.setattr(publishing, "ProcessOperation", Gh)
    seen, real = [], publishing.before_publish

    def check(repository, pin, base, **options):
        seen.append((options.get("worktree", True), options.get("heads")))
        if options.get("worktree") is False:  # a tag on the commit about to go up is never sent
            git(source, "-c", "user.name=T", "-c", "user.email=t@example.test", "tag", "-a", "v1", "-m",
                token, binding["branch"])  # fmt: skip
        return real(repository, pin, base, **options)

    monkeypatch.setattr(publishing, "before_publish", check)
    PublishAdapter(app).publish("PUB", "source", "publish-1")
    branch = f"refs/heads/{binding['branch']}"
    assert seen == [(True, ("HEAD", branch)), (False, (branch,))]
    assert git(bare, "for-each-ref", "refs/tags") == ""


class Utf16(Runner):
    def __init__(self, value):
        super().__init__()
        self.value = value

    def execute(self, request):
        root = Path(json.loads(request.context)["repositories"]["source"]["worktree"])
        (root / "source.txt").write_bytes(f"key {self.value}\n".encode("utf-16"))
        return PhaseResult('```json\n{"handoff_status":"pass"}\n```')


@POSIX
def test_a_value_git_stores_only_at_the_commit_is_never_pushed(app, token, tmp_path, monkeypatch, trips):
    """UTF-16 in the worktree passes the check before the commit; Git stores the value itself."""
    source = Path(_profile(app)["repositories"]["source"]["path"])
    (source / ".gitattributes").write_text("source.txt working-tree-encoding=UTF-16\n", encoding="utf-8")
    git(source, "add", "--", ".gitattributes")
    git(source, "-c", "user.name=T", "-c", "user.email=t@example.test", "commit", "-qm", "attributes")
    monkeypatch.setattr("test_repository_hooks.Runner", lambda: Utf16(token))
    _approved(app, "PUB", github=True)
    bare = tmp_path / "remote.git"
    git(tmp_path, "init", "--bare", "-q", str(bare))
    git(source, "remote", "add", "origin", str(bare))
    _trusted(source)

    class Gh:
        def __init__(self, argv, cwd, env):
            self.argv = argv

        def execute(self, timeout):
            return "https://example.test/pull/1" if self.argv[1:3] == ["pr", "create"] else "[]"

    monkeypatch.setattr(publishing, "ProcessOperation", Gh)
    with pytest.raises(ht.HoneytokenTripped):
        PublishAdapter(app).publish("PUB", "source", "publish-1")
    assert git(bare, "for-each-ref") == ""  # nothing pushed
    assert ("publish", "H1", ht.CURRENT) in trips


def test_an_object_git_lacks_refuses_the_publish(repo, token, monkeypatch):
    base = git(repo, "rev-parse", "HEAD")
    (repo / "base.txt").write_text("changed", encoding="utf-8")
    git(repo, "commit", "-qam", "work")
    real = honeytoken_changes._git

    def lacking(root, pin, arguments, data=b""):
        done = real(root, pin, arguments, data)
        if arguments == ["cat-file", "--batch-check"]:
            first = data.decode().split()[-1]
            done.stdout = b"".join(
                line + b"\n" if not line.startswith(first.encode()) else f"{first} missing\n".encode()
                for line in done.stdout.splitlines()
            )  # fmt: skip
        return done

    monkeypatch.setattr(honeytoken_changes, "_git", lacking)
    with pytest.raises(DomainError) as raised:
        published(repo, base)
    assert str(raised.value) == ht.PUBLISH_UNCHECKED


@pytest.mark.parametrize("failing", ["ls-tree", "cat-file"])
def test_a_base_git_cannot_read_refuses_the_publish_without_a_detection(repo, token, monkeypatch, trips, failing):
    (repo / "base.txt").write_text(f"{token}\n", encoding="utf-8")
    git(repo, "commit", "-qam", "held on purpose")
    base = git(repo, "rev-parse", "HEAD")
    (repo / "base.txt").write_text(f"{token}\nedited\n", encoding="utf-8")
    git(repo, "commit", "-qam", "same count")
    real = honeytoken_changes._git

    def unreadable(root, pin, arguments, data=b""):
        if failing in " ".join(arguments) and (failing == "ls-tree" or arguments[1] == "blob"):
            return subprocess.CompletedProcess(arguments, 128, b"", b"")
        return real(root, pin, arguments, data)

    monkeypatch.setattr(honeytoken_changes, "_git", unreadable)
    with pytest.raises(DomainError) as raised:
        published(repo, base)
    assert str(raised.value) == ht.PUBLISH_UNCHECKED and trips == []


def test_a_name_the_base_held_as_a_folder_passes(repo, token, trips):
    (repo / token).mkdir()
    (repo / token / "inner.txt").write_text("inner", encoding="utf-8")
    git(repo, "add", "--", token)
    git(repo, "commit", "-qm", "folder")
    base = git(repo, "rev-parse", "HEAD")
    git(repo, "rm", "-rq", "--", token)
    (repo / token).write_text("now a file", encoding="utf-8")
    git(repo, "add", "--", token)
    git(repo, "commit", "-qm", "swap")
    published(repo, base)
    assert trips == []
