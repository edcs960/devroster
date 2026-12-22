"""T-160 PR-3c-2a: the change review, its security scan, the traceability screen and the ignored
watch's Git fingerprint read a task worktree through its own Git folders (git_store.Pin), never its
``.git`` file. A ``.git`` an isolated preview still running replaces after the review's check then
changes nothing they show, runs no filter another repository's settings name, and writes nothing
there."""

import os
import shutil
from pathlib import Path
from types import SimpleNamespace

import pytest
from test_git_pinned import _USER, POSIX, _replace, _state, home, made, write_dotgit  # noqa: F401  (fixtures)
from test_workflow_runtime import git

from agent_dev.adapters import development_review, git_store, ignored_git, review_scan, traceability
from agent_dev.adapters.development_review import ReviewContext
from agent_dev.domain.errors import DomainError


def _context(binding, replace_after=None):
    """The real ReviewContext.binding (own_worktree, then validate) on one module ``a``; with
    ``replace_after`` the ``.git`` file is replaced right after that check, before any git runs."""
    context = ReviewContext.__new__(ReviewContext)
    context.task_id, context.secrets, context.pins = "T-1", (), {}
    context.bindings, context.resolved = {"a": binding}, {"allowed_paths": ["a.txt", "src", "pyproject.toml"]}
    if replace_after is not None:
        real = context.binding

        def checked_then_replaced(module):
            found = real(module)
            replace_after()
            return found

        context.binding = checked_then_replaced  # type: ignore[method-assign]
    return context


def _shown(made, replace=None):  # noqa: F811
    """The review's file list and its test-weakening warnings, each from a review whose check
    passed on the task's ``.git`` (put back first) and whose git ran after ``replace``."""
    shown = []
    for read in (lambda c: development_review.collect(c, include_patches=True), development_review.weakening_signals):
        _put_back(made)
        shown.append(read(_context(made["bindings"]["a"], replace)))
    return shown


def _moved_on(made):  # noqa: F811
    """The other repository and the sibling task each have a commit of their own: git that read
    them would show another history, not the task's."""
    (made["other"] / "a.txt").write_text("other\n", encoding="utf-8")
    git(made["other"], *_USER, "commit", "-q", "-am", "other")
    sibling = Path(made["bindings"]["b"]["worktree"])
    (sibling / "a.txt").write_text("sibling\n", encoding="utf-8")
    git(sibling, *_USER, "commit", "-q", "-am", "sibling")


def _put_back(made):  # noqa: F811
    dotgit = Path(made["bindings"]["a"]["worktree"]) / ".git"
    if dotgit.is_dir() and not dotgit.is_symlink():
        shutil.rmtree(dotgit)
    elif dotgit.exists() or dotgit.is_symlink():
        dotgit.unlink()
    dotgit.write_text(f"gitdir: {made['common'] / 'worktrees' / 'a'}\n", encoding="utf-8")


def _changed(made):  # noqa: F811
    worktree = Path(made["bindings"]["a"]["worktree"])
    (worktree / "a.txt").write_text("changed\n", encoding="utf-8")
    os.utime(worktree / "a.txt", (1, 1))  # read again, through any filter named for it
    (worktree / "src").mkdir()
    (worktree / "src" / "new.txt").write_text("new\n", encoding="utf-8")
    return worktree


@pytest.mark.parametrize("kind", ["other-repository", "sibling", pytest.param("a-folder", marks=POSIX), "deleted"])
def test_the_review_shows_the_task_s_changes_after_git_is_replaced(made, kind):  # noqa: F811
    _changed(made)
    _moved_on(made)
    expected = _shown(made)
    before, sibling = _state(made["other"]), git(made["source"], "rev-parse", "task/T-1/b")
    shown = _shown(made, lambda: _replace(made, kind))
    assert shown == expected and shown[0]["modules"][0]["files"]
    with pytest.raises(DomainError):  # a review started after the change refuses it, as before
        _context(made["bindings"]["a"]).binding("a")
    assert _state(made["other"]) == before
    assert git(made["source"], "rev-parse", "task/T-1/b") == sibling
    assert sorted(p.name for p in made["marks"].iterdir()) == []  # no filter of the role's ran


@pytest.mark.parametrize("kind", ["other-repository", pytest.param("a-folder", marks=POSIX)])
def test_the_scan_s_reads_follow_the_pin(made, kind):  # noqa: F811
    binding = made["bindings"]["a"]
    worktree = _changed(made)
    pinned = git_store.pin(binding, "a")
    base, allowed = binding["base_commit"], ["a.txt", "src"]
    expected = (
        review_scan._work_files(worktree, allowed, pinned),
        review_scan._changes(worktree, base, allowed, pinned)[1],
        review_scan._git(worktree, ["ls-tree", "-r", "-z", base, "--", *allowed], 10_000, pinned),
    )
    changes = review_scan._changes(worktree, base, allowed, pinned)[0]
    before = _state(made["other"])
    _replace(made, kind)
    assert (
        review_scan._work_files(worktree, allowed, pinned),
        review_scan._changes(worktree, base, allowed, pinned)[1],
        review_scan._git(worktree, ["ls-tree", "-r", "-z", base, "--", *allowed], 10_000, pinned),
    ) == expected
    assert review_scan._changes(worktree, base, allowed, pinned)[0].touched() == changes.touched()
    assert _state(made["other"]) == before
    assert sorted(p.name for p in made["marks"].iterdir()) == []


def test_the_scan_started_with_a_review_carries_its_pin(made, monkeypatch):  # noqa: F811
    seen = []
    monkeypatch.setattr(development_review, "collect", lambda context: {"modules": []})
    # This module's name only: on Windows subprocess (git) starts threads of its own.
    monkeypatch.setattr(review_scan, "threading", SimpleNamespace(Thread=lambda target, args, **_: seen.append(args) or _Started()))
    context = _context(made["bindings"]["a"])
    review_scan.start(context, str(made["source"].parent / "W"))
    modules = seen[0][3]
    assert modules["a"][4] == git_store.pin(made["bindings"]["a"], "a")


class _Started:
    def start(self):
        return None


@pytest.mark.parametrize("kind", ["other-repository", pytest.param("a-folder", marks=POSIX)])
def test_the_traceability_screen_reads_the_task_s_folders(made, kind):  # noqa: F811
    binding = made["bindings"]["a"]
    worktree = _changed(made)
    head = git(worktree, "rev-parse", "HEAD")
    expected = traceability._worktree_diff(str(worktree), "a.txt", traceability._pin(binding))
    assert "+changed" in expected
    before = _state(made["other"])
    _replace(made, kind)
    pinned = traceability._pin(binding)
    assert traceability._worktree_diff(str(worktree), "a.txt", pinned) == expected
    link = {"kind": "commit", "target_ref": head}
    assert traceability._mapped_digest(link, binding) == head  # the task's HEAD, not the other's
    assert _state(made["other"]) == before
    assert sorted(p.name for p in made["marks"].iterdir()) == []


def test_traceability_pins_only_a_worktree_still_there(made, tmp_path):  # noqa: F811
    binding = made["bindings"]["a"]
    assert traceability._pin(binding) == git_store.pin(binding)
    assert traceability._pin({"path": str(made["source"])}) is None  # a source checkout finds its own
    assert traceability._pin(dict(binding, worktree=str(tmp_path / "removed"))) is None


@POSIX
def test_the_ignored_watch_reads_the_worktree_s_own_settings_whatever_git_names(made):  # noqa: F811
    """A role points ``.git`` at a Git folder of its own inside the worktree, with settings of its
    own: the fingerprint changes on the ``.git`` item, and the settings read stay the real ones."""
    binding = made["bindings"]["a"]
    worktree = Path(binding["worktree"])
    pinned = git_store.pin(binding, "a")
    before = ignored_git.git_state(worktree.resolve(), pinned)
    fake = worktree / "fake-admin"
    fake.mkdir()
    (fake / "commondir").write_text(f"{fake}\n", encoding="utf-8")
    (fake / "config").write_text("[core]\n\tfsmonitor = /bin/sh\n", encoding="utf-8")
    (fake / "config.worktree").write_text("[core]\n\tfsmonitor = /bin/sh\n", encoding="utf-8")
    write_dotgit(worktree, f"gitdir: {fake}\n")
    after = ignored_git.git_state(worktree.resolve(), pinned)
    assert os.path.samefile(after["common"], made["common"]) and os.path.samefile(before["common"], made["common"])
    changed = {k for k in before["items"].keys() | after["items"].keys() if before["items"].get(k) != after["items"].get(k)}
    assert changed == {".git"}  # the role's settings are never what is read
    assert ignored_git.git_dirs(worktree.resolve()) == (fake, fake)  # unpinned, the .git's would be read


def _based(made):  # noqa: F811
    """Task ``a`` after a commit with tests (its base for these checks), then one test taken out
    and a new test file left untracked: a weakening warning and changed tests to find."""
    worktree = Path(made["bindings"]["a"]["worktree"])
    (worktree / "src").mkdir(exist_ok=True)
    tests = worktree / "src" / "test_old.py"
    tests.write_text("def test_one():\n    assert 1\n\n\ndef test_two():\n    assert 2\n", encoding="utf-8")
    (worktree / "src" / "test_kept.py").write_text("def test_kept():\n    assert 3\n", encoding="utf-8")  # unchanged
    config = worktree / "pyproject.toml"  # its sections are read from the base for a changed line
    config.write_text('[tool.pytest.ini_options]\naddopts = "-q"\n', encoding="utf-8")
    git(worktree, "add", "src/test_old.py", "src/test_kept.py", "pyproject.toml")
    git(worktree, *_USER, "commit", "-q", "-m", "tests")
    binding = dict(made["bindings"]["a"], base_commit=git(worktree, "rev-parse", "HEAD"))
    tests.write_text("def test_one():\n    assert 1\n", encoding="utf-8")
    os.utime(tests, (1, 1))
    config.write_text('[tool.pytest.ini_options]\naddopts = "-q --deselect src/test_old.py"\n', encoding="utf-8")
    (worktree / "src" / "test_new.py").write_text("def test_new():\n    pass\n", encoding="utf-8")
    return binding


@pytest.mark.parametrize("kind", ["other-repository", pytest.param("a-folder", marks=POSIX)])
def test_the_weakening_warning_reads_the_task_s_final_state(made, kind):  # noqa: F811
    binding = _based(made)
    expected = development_review.weakening_signals(_context(binding))
    assert expected["items"]  # a test taken out is found
    _moved_on(made)
    assert development_review.weakening_signals(_context(binding, lambda: _replace(made, kind))) == expected
    assert sorted(p.name for p in made["marks"].iterdir()) == []


class _Rows:
    def __init__(self, resolved):
        self.resolved = resolved

    def rows(self, sql, arguments):
        return [{"resolved_json": __import__("json").dumps(self.resolved)}]


@pytest.mark.parametrize("kind", ["other-repository", pytest.param("a-folder", marks=POSIX)])
def test_the_tests_a_task_changed_are_read_from_its_folders(made, kind):  # noqa: F811
    binding = _based(made)
    db = _Rows({"repositories": {"a": binding}, "test_paths": ["src/test_*.py"]})
    definition = {"handoff_scope": {"module_id": "a"}, "requirement_ids": ["R1"]}
    expected = traceability._changed_tests(db, {"snapshot_id": "S"}, definition)
    assert sorted(expected.values()) == ["src/test_new.py", "src/test_old.py"]
    _moved_on(made)
    _replace(made, kind)
    assert traceability._changed_tests(db, {"snapshot_id": "S"}, definition) == expected


def test_the_background_scan_runs_on_the_pin_it_was_given(made, monkeypatch, tmp_path):  # noqa: F811
    binding, pinned, used = made["bindings"]["a"], git_store.pin(made["bindings"]["a"], "a"), []
    monkeypatch.setattr(review_scan, "scan_module", lambda *arguments: used.append(("scan", arguments[4])) or {"state": "실패"})
    real = review_scan._work_key
    monkeypatch.setattr(review_scan, "_work_key", lambda *arguments: used.append(("key", arguments[4])) or real(*arguments))
    review_scan._run("W:T-1", "token", str(tmp_path / "W"), {"a": (Path(binding["worktree"]), binding, ["a.txt"], {}, pinned)})
    assert used and all(pin == pinned for _, pin in used) and {kind for kind, _ in used} == {"scan", "key"}


@POSIX
def test_the_ignored_watch_s_first_fingerprint_is_the_task_s_own(made):  # noqa: F811
    from agent_dev.adapters import ignored_watch

    binding = made["bindings"]["a"]
    expected = ignored_watch._snapshot_once({"a": binding}, 0, None)["repos"]["a"]["git"]
    worktree = Path(binding["worktree"])
    fake = worktree / "fake-admin"
    fake.mkdir()
    (fake / "commondir").write_text(f"{fake}\n", encoding="utf-8")
    write_dotgit(worktree, f"gitdir: {fake}\n")
    found = ignored_watch._snapshot_once({"a": binding}, 0, None)["repos"]["a"]["git"]
    assert os.path.samefile(found["common"], made["common"]) and os.path.samefile(expected["common"], made["common"])


@POSIX
def test_a_worktree_made_a_link_is_refused_before_any_git_file_is_put_back(made, tmp_path, monkeypatch):  # noqa: F811
    """The watch puts a changed .git back before anything else: a worktree replaced by a link to
    another folder is refused first, and that folder's .git is neither removed nor written."""
    binding = made["bindings"]["a"]
    worktree = Path(binding["worktree"])
    before = {"repos": {"a": {"git": ignored_git.git_state(worktree.resolve(), git_store.pin(binding, "a"))}}}
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    (elsewhere / ".git").write_text("gitdir: /nowhere\n", encoding="utf-8")
    worktree.rename(tmp_path / "moved")
    worktree.symlink_to(elsewhere)
    touched = []
    monkeypatch.setattr(ignored_git, "remove", lambda *arguments: touched.append(arguments))
    monkeypatch.setattr(ignored_git.safe_write, "write", lambda *arguments: touched.append(arguments))
    with pytest.raises(DomainError):
        ignored_git.check_git({"a": binding}, before)
    assert touched == [] and (elsewhere / ".git").read_text(encoding="utf-8") == "gitdir: /nowhere\n"


def test_a_fingerprint_stored_before_the_pin_still_matches_with_a_relative_include(made):  # noqa: F811
    """A held or interrupted run saved by the version before the pin keeps its labels: a relative
    include names the same file under the same label, so nothing unchanged reads as changed, and
    a change to the included file is still found."""
    binding = made["bindings"]["a"]
    root, pinned = Path(binding["worktree"]).resolve(), git_store.pin(binding, "a")
    (made["common"] / "extra.conf").write_text("[core]\n\tabbrev = 12\n", encoding="utf-8")
    git(made["source"], "config", "include.path", "extra.conf")
    stored = ignored_git.git_state(root)  # as the version before the pin recorded it
    assert any(label.startswith("include:") for label in stored["items"])
    assert ignored_git.git_state(root, pinned)["items"] == stored["items"]
    (made["common"] / "extra.conf").write_text("[core]\n\tabbrev = 13\n", encoding="utf-8")
    assert ignored_git.git_state(root, pinned)["items"] != stored["items"]
