"""T-160 PR-2b: a read DevRoster makes of a work tree a role wrote (status, a diff against it, a
worktree removal) runs no filter command the repository's settings name; a 0.5.0 baseline stops
before putting a filtered path back (D3). The publish keeps the filters (git_guard.filters_off)."""

import contextlib
import json
import os
from pathlib import Path

import pytest
from test_workflow_runtime import git

from agent_dev.adapters import (
    development_review,
    git_guard,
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


def _commit(path, *names):
    git(path, "add", *names)
    git(path, "-c", "user.name=T", "-c", "user.email=t@example.test", "commit", "-q", "-m", "more")


@pytest.fixture
def repo(tmp_path, monkeypatch):
    """A repository whose shared settings name a filter for a.txt (info/attributes, never
    committed), a linked task worktree made before it, and a file touched in both: same content, a
    new time, so git reads it again."""
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", os.devnull)
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    path, task, marks = tmp_path / "repo", tmp_path / "task", tmp_path / "marks"
    path.mkdir()
    marks.mkdir()
    git(path, "init", "-q", "-b", "main")
    (path / "a.txt").write_text("a\n", encoding="utf-8")
    _commit(path, "a.txt")
    git(path, "worktree", "add", "-q", "-b", "task/T-1", str(task))
    script = tmp_path / "filter.sh"
    script.write_text(f'#!/bin/sh\ntouch "{marks}/$1"\ncat\n', encoding="utf-8")
    script.chmod(0o700)
    (path / ".git" / "info").mkdir(exist_ok=True)
    (path / ".git" / "info" / "attributes").write_text("a.txt filter=mark\n", encoding="utf-8")
    for kind in ("clean", "smudge"):
        git(path, "config", f"filter.mark.{kind}", f"{script} {kind}")
    git(path, "config", "filter.mark.required", "true")  # a missing command would be an error
    for folder in (path, task):
        os.utime(folder / "a.txt", (1, 1))
    return {"path": path, "task": task, "marks": marks, "script": script, "base": git(path, "rev-parse", "HEAD")}


def _marks(repo):
    return sorted(p.name for p in repo["marks"].iterdir())


def _binding(repo):
    return {"path": str(repo["path"]), "worktree": str(repo["task"]), "branch": "task/T-1",
            "base_commit": repo["base"], "common_dir": str(repo["path"] / ".git"), "default_branch": "main"}  # fmt: skip


class _Safety:
    def lease(self, _name):
        return contextlib.nullcontext()


class _Store:
    """cleanup_plan's view: one finished task bound to the task worktree."""

    def __init__(self, binding):
        self.binding = binding
        self.db = self

    def rows(self, query, _parameters):
        return [{"id": "T-1", "state": "DONE"}] if "FROM tasks" in query else []

    def snapshot(self, _task_id):
        return {"resolved": {"repositories": {"r": self.binding}}}


class _Db:
    def __init__(self, resolved):
        self.resolved = resolved

    def rows(self, _query, _parameters):
        return [{"resolved_json": json.dumps(self.resolved)}]


def _read(repo, entry):
    """Each read of a work tree, as DevRoster makes it."""
    binding, task, base = _binding(repo), repo["task"], repo["base"]
    if entry == "changed":
        return worktrees.changed_repositories({"r": binding})
    if entry == "release":
        return worktrees.WorktreeManager(repo["path"].parent, _Safety()).release(binding)
    if entry == "cleanup":
        return worktrees.cleanup_plan(_Store(binding))
    if entry == "local-state":
        return PublishAdapter._local_state(None, binding, {"commit_sha": base})
    if entry == "traceability":
        resolved = {"repositories": {"r": binding}, "test_paths": ["*.txt"]}
        return traceability._changed_tests(_Db(resolved), {"snapshot_id": "s"},
                                           {"handoff_scope": {"module_id": "r"}, "requirement_ids": ["R-1"]})  # fmt: skip
    if entry == "review-entries":
        return list(development_review._entries(task, binding))
    if entry == "review-final":
        return list(development_review._final_entries(task, base))
    if entry == "review-patch":
        return development_review._final_patch(task, base, "M", "a.txt", None, 4096)
    if entry == "scan":
        return review_scan._changes(task, base, ["a.txt"])
    if entry == "traceability-detail":
        return traceability._worktree_diff(str(task), "a.txt")
    raise AssertionError(entry)


ENTRIES = ["changed", "release", "cleanup", "local-state", "traceability", "traceability-detail", "review-entries",
           "review-final", "review-patch", "scan"]  # fmt: skip


def test_the_planted_filter_runs_for_a_plain_git(repo):
    git(repo["task"], "status", "--porcelain")
    assert _marks(repo) == ["clean"]  # what every read below would run without the guard


@pytest.mark.parametrize("entry", ENTRIES)
def test_no_read_of_a_work_tree_runs_a_filter_the_settings_name(repo, entry):
    _read(repo, entry)
    assert _marks(repo) == []


def test_the_unchanged_task_worktree_still_reads_as_unchanged(repo):
    assert worktrees.changed_repositories({"r": _binding(repo)}) == set()
    assert worktrees.WorktreeManager(repo["path"].parent, _Safety()).release(_binding(repo)) == "removed"
    assert not repo["task"].exists()
    assert _marks(repo) == []


def test_a_process_filter_and_a_driver_named_with_dots_and_equals_are_off_too(repo):
    path, script = repo["path"], repo["script"]
    (path / ".git" / "info" / "attributes").write_text("* filter=a=b.c\n", encoding="utf-8")
    git(path, "config", "filter.a=b.c.process", f"{script} process")
    git(path, "config", "filter.a=b.c.clean", f"{script} odd")
    git(path, "config", "filter.a=b.c.required", "true")
    assert worktrees.changed_repositories({"r": _binding(repo)}) == set()
    assert _marks(repo) == []


@pytest.mark.parametrize("driver", [b"", b"\xff", b"q\"z"])
def test_a_driver_named_with_nothing_or_bytes_that_are_not_utf_8_is_off_too(repo, driver):
    """No pattern of git's lists these (it matches no empty name and no invalid UTF-8)."""
    path, script = repo["path"], repo["script"]
    quoted = driver.replace(b"\\", b"\\\\").replace(b'"', b'\\"')
    with (path / ".git" / "config").open("ab") as config:
        config.write(b'[filter "' + quoted + b'"]\n\tclean = ' + str(script).encode() + b" odd\n")
    (path / ".git" / "info" / "attributes").write_bytes(b"a.txt filter=" + driver + b"\n")
    os.utime(repo["task"] / "a.txt", (2, 2))
    git(repo["task"], "status", "--porcelain")
    assert _marks(repo) == ["odd"]  # it is a driver git runs
    (repo["marks"] / "odd").unlink()
    os.utime(repo["task"] / "a.txt", (3, 3))
    assert worktrees.changed_repositories({"r": _binding(repo)}) == set()
    assert PublishAdapter._local_state(None, _binding(repo), {"commit_sha": repo["base"]})[0] is True
    assert _marks(repo) == []


def test_a_filter_the_shell_names_is_off_too(repo, monkeypatch):
    script = repo["script"]  # process too: an emptied process alone would hide a clean left on
    monkeypatch.setenv("GIT_CONFIG_PARAMETERS", f"'filter.mark.clean'='{script} shell' 'filter.mark.process'='{script} p'")
    monkeypatch.setenv("GIT_CONFIG_COUNT", "1")
    monkeypatch.setenv("GIT_CONFIG_KEY_0", "filter.mark.smudge")
    monkeypatch.setenv("GIT_CONFIG_VALUE_0", f"{repo['script']} count")
    assert worktrees.changed_repositories({"r": _binding(repo)}) == set()
    assert PublishAdapter._local_state(None, _binding(repo), {"commit_sha": repo["base"]})[0] is True
    assert _marks(repo) == []


def test_settings_that_cannot_be_read_stop_the_read_before_any_filter(repo):
    config = repo["path"] / ".git" / "config"
    config.write_text(config.read_text(encoding="utf-8") + "\n[broken\n", encoding="utf-8")
    with pytest.raises(DomainError, match="Git 필터를 끌 수 없습니다"):
        git_guard.filters_off(repo["task"])
    assert worktrees.changed_repositories({"r": _binding(repo)}) == {"r"}  # unknown counts as changed
    assert _marks(repo) == []


def test_a_driver_only_one_worktree_names_is_found_there(repo):
    """extensions.worktreeConfig: the task worktree's own settings file, in the shared Git folder."""
    path, task = repo["path"], repo["task"]
    git(path, "config", "extensions.worktreeConfig", "true")
    git(path, "config", "--unset", "filter.mark.clean")
    git(task, "config", "--worktree", "filter.mark.clean", f"{repo['script']} clean")
    assert worktrees.WorktreeManager(path.parent, _Safety()).release(_binding(repo)) == "removed"
    assert _marks(repo) == []


def test_the_publish_keeps_the_filters(repo):
    task = repo["task"]
    (task / "a.txt").write_text("a2\n", encoding="utf-8")
    git_publish._git_run(["-C", str(task), "add", "a.txt"], on_behalf=True)
    assert _marks(repo) == ["clean"]  # what LFS needs to store a pointer, not the file


@pytest.fixture
def baseline(repo):
    """A 0.5.0 baseline (no format) of the task worktree, after which a role changed a.txt."""
    task = repo["task"]
    (task / "b.txt").write_text("b\r\nc\r\n", encoding="utf-8", newline="")
    (task / ".gitattributes").write_text("b.txt -filter eol=crlf\n", encoding="utf-8")
    _commit(task, "b.txt", ".gitattributes")
    tree = git(task, "rev-parse", "HEAD^{tree}")
    for name in ("a.txt", "b.txt"):
        (task / name).write_text("changed\n", encoding="utf-8")
    for mark in repo["marks"].iterdir():
        mark.unlink()
    return {"trees": {"r": tree}}


def test_a_0_5_0_baseline_stops_before_putting_a_filtered_path_back(repo, baseline, tmp_path):
    bindings = {"r": {"worktree": str(repo["task"])}}
    with pytest.raises(role_execution.FilteredPaths) as stopped:
        role_execution.restore_paths(bindings, baseline, {"r": ["b.txt", "a.txt"]}, tmp_path / "backup")
    assert "a.txt" in role_execution.unrestored_why(stopped.value)
    assert "Git 필터" in role_execution.unrestored_why(stopped.value)
    assert (repo["task"] / "a.txt").read_text(encoding="utf-8") == "changed\n"  # nothing written
    assert (repo["task"] / "b.txt").read_text(encoding="utf-8") == "changed\n"
    assert not (tmp_path / "backup").exists()
    assert _marks(repo) == []


def test_a_0_5_0_baseline_puts_an_unfiltered_path_back_with_its_line_endings(repo, baseline, tmp_path):
    bindings = {"r": {"worktree": str(repo["task"])}}
    role_execution.restore_paths(bindings, baseline, {"r": ["b.txt"]}, tmp_path / "backup")
    assert (repo["task"] / "b.txt").read_bytes() == b"b\r\nc\r\n"
    assert (tmp_path / "backup" / "r" / "b.txt").read_text(encoding="utf-8") == "changed\n"
    assert _marks(repo) == []


def test_nothing_is_written_in_any_repository_when_a_later_one_stops(repo, baseline, tmp_path):
    task = str(repo["task"])
    bindings, changed = {"a": {"worktree": task}, "b": {"worktree": task}}, {"a": ["b.txt"], "b": ["a.txt"]}
    with pytest.raises(role_execution.FilteredPaths):
        role_execution.restore_paths(bindings, {"trees": {"a": baseline["trees"]["r"], "b": baseline["trees"]["r"]}},
                                     changed, tmp_path / "backup")  # fmt: skip
    assert (repo["task"] / "b.txt").read_text(encoding="utf-8") == "changed\n"
    assert not (tmp_path / "backup").exists()


def test_a_new_path_a_filter_covers_is_still_removed(repo, baseline, tmp_path):
    """Only paths the baseline holds are put back through anything; a new one is only deleted."""
    (repo["task"] / "new.txt").write_text("new\n", encoding="utf-8")
    bindings = {"r": {"worktree": str(repo["task"])}}
    role_execution.restore_paths(bindings, baseline, {"r": ["new.txt"]}, tmp_path / "backup")
    assert not (repo["task"] / "new.txt").exists()


def test_a_filtered_put_back_runs_no_filter_either(repo, baseline):
    """Behind restore_paths' stop: the put-back itself empties the drivers."""
    through = git_guard.filters_off(repo["task"])
    pinned = git_store.pin({"worktree": repo["task"]})
    role_execution._put_back(Path(repo["task"]), baseline["trees"]["r"], "a.txt", None, pinned, filters=through)
    assert (repo["task"] / "a.txt").read_text(encoding="utf-8") == "a\n"
    assert _marks(repo) == []


def test_a_filter_the_role_took_out_of_the_work_tree_attributes_still_stops_it(repo, tmp_path):
    """The baseline's attributes decide (as the put-back reads them), never the role's edit."""
    task = repo["task"]
    (task / "c.txt").write_text("c\n", encoding="utf-8")
    (task / ".gitattributes").write_text("c.txt filter=mark\n", encoding="utf-8")
    _commit(task, "c.txt", ".gitattributes")
    tree = git(task, "rev-parse", "HEAD^{tree}")
    (task / ".gitattributes").write_text("", encoding="utf-8")
    (task / "c.txt").write_text("changed\n", encoding="utf-8")
    with pytest.raises(role_execution.FilteredPaths, match="c.txt"):
        role_execution.restore_paths({"r": {"worktree": str(task)}}, {"trees": {"r": tree}}, {"r": ["c.txt"]},
                                     tmp_path / "backup")  # fmt: skip
    assert (task / "c.txt").read_text(encoding="utf-8") == "changed\n"


# Every git DevRoster runs that may read a work tree, and why no filter its settings name runs
# there: the place (file::function) whose code empties them, or None with the reason it may.
_DR, _RS, _WT = "agent_dev/adapters/development_review.py", "agent_dev/adapters/review_scan.py", "agent_dev/adapters/worktrees.py"
_PUB, _SCM = "agent_dev/adapters/publishing.py", "agent_dev/scm/git_publish.py"
READS = {
    f"{_DR}::_entries": (3, f"{_DR}::_bounded"), f"{_DR}::_final_entries": (1, f"{_DR}::_bounded"),
    f"{_DR}::_final_patch": (1, f"{_DR}::_bounded"), f"{_DR}::_patch": (1, f"{_DR}::_bounded"),
    f"{_RS}::_changes": (2, f"{_RS}::_git"),
    "agent_dev/adapters/traceability.py::_changed_tests": (1, "agent_dev/adapters/traceability.py::_changed_tests"),
    "agent_dev/adapters/traceability.py::_worktree_diff": (1, "agent_dev/adapters/traceability.py::_worktree_diff"),
    f"{_WT}::WorktreeManager.release": (1, f"{_WT}::WorktreeManager.release"),
    f"{_WT}::changed_repositories": (1, f"{_WT}::changed_repositories"),
    f"{_WT}::cleanup_plan": (1, f"{_WT}::cleanup_plan"),
    f"{_PUB}::PublishAdapter._local_state": (1, f"{_PUB}::PublishAdapter._local_state"),
    "agent_dev/adapters/git_store.py::nested": (1, "agent_dev/adapters/git_store.py::nested"),
    f"{_WT}::_unchanged_now": (1, f"{_WT}::_unchanged_now"),
    f"{_SCM}::_refuse_staged_submodules": (1, None),  # the index against HEAD: no work tree file is read
    # trees and the index only: no work tree file is read
    "agent_dev/adapters/skill_lock.py::skill_changes": (1, None), f"{_PUB}::PublishAdapter.publish": (1, None),
    "agent_dev/adapters/role_execution.py::worktree_tree": (1, None),  # update-index into its own index
    f"{_WT}::checkout_of": (1, None),  # worktree list
    # the repository's own git: --force reads no work tree file (no status), Git checks .git points back
    f"{_WT}::remove_worktree": (1, None),
    # the role's own verification command, run in its isolation
    "agent_dev/adapters/presets.py::<module>": (1, None), "agent_dev/adapters/project_setup.py::ProjectSetup.initial_profile": (1, None),
    # filters kept on purpose (LFS stores pointers): prepare, publish, the user's checkout (D2, PR-2c)
    f"{_WT}::WorktreeManager.prepare": (1, None), f"{_PUB}::PublishAdapter._merge_locally": (2, None),
    f"{_SCM}::git_diff_stat": (2, None), f"{_SCM}::git_dirty_paths": (1, None), f"{_SCM}::git_status": (1, None),
    f"{_SCM}::publish_repository": (1, None),
}  # fmt: skip
_HELPERS = {"git", "_git", "_bounded", "git_output", "_git_run", "run_git"}
_WORK_TREE = {"diff", "status", "worktree", "merge", "add", "checkout", "stash", "restore", "read-tree", "update-index",
              "commit"}  # fmt: skip


def _git_reads():
    """{place: count} of git commands (or their argument lists) that name a command reading a work tree."""
    import ast
    from collections import Counter

    def constant(node):
        return node.value if isinstance(node, ast.Constant) and isinstance(node.value, str) else None

    found, sources = Counter(), {}
    for file in sorted((Path(__file__).resolve().parents[1] / "agent_dev").rglob("*.py")):
        relative = file.relative_to(Path(__file__).resolve().parents[1]).as_posix()
        text = file.read_text(encoding="utf-8")

        def visit(node, where, relative=relative, text=text):
            for child in ast.iter_child_nodes(node):
                inner = where
                if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                    inner = [*where, child.name]
                    sources[f"{relative}::{'.'.join(inner)}"] = ast.get_source_segment(text, child) or ""
                place = f"{relative}::{'.'.join(inner) or '<module>'}"
                if isinstance(child, ast.List):
                    values = [constant(e) for e in child.elts]
                    if values and ((values[0] == "git" and _WORK_TREE & set(values)) or (values[0] in _WORK_TREE and len(values) > 1)):
                        found[place] += 1
                if isinstance(child, ast.Call):
                    name = child.func.id if isinstance(child.func, ast.Name) else getattr(child.func, "attr", "")
                    if name in _HELPERS and any(constant(a) in _WORK_TREE for a in child.args[:2]):
                        found[place] += 1
                visit(child, inner, relative, text)

        visit(ast.parse(text), [])
    return found, sources


def test_every_git_that_may_read_a_work_tree_is_known_and_runs_no_filter_unless_trusted():
    found, sources = _git_reads()
    assert dict(found) == {place: count for place, (count, _) in READS.items()}, "classify the new git in READS"
    for place, (_, guard) in READS.items():
        if guard:
            assert "filters_off(" in sources[guard] or "work_tree=" in sources[guard], place
