"""T-160 PR-3c: every git DevRoster runs on a task worktree names the worktree's own Git folders
(git_store.Pin: GIT_DIR, GIT_COMMON_DIR, GIT_WORK_TREE), found in the repository's common folder,
which no isolated role writes. A ``.git`` file an isolated preview or check replaces after every
check, a sibling task's admin folder or a worktree made a link is then never followed."""

import os
import shutil
import subprocess
import unicodedata
from pathlib import Path

import pytest
from test_filters_off import _Safety, _Store
from test_workflow_runtime import git

from agent_dev.adapters import git_guard, git_store, role_execution, worktrees
from agent_dev.adapters.publishing import PublishAdapter
from agent_dev.domain.errors import DomainError

POSIX = pytest.mark.skipif(os.name == "nt", reason="a POSIX shell script filter, or a link a Windows user may not make")

_USER = ("-c", "user.name=T", "-c", "user.email=t@example.test")


@pytest.fixture
def home(tmp_path, monkeypatch):
    folder = tmp_path / "home"
    folder.mkdir()
    monkeypatch.setenv("DEVROSTER_HOME", str(folder))
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", os.devnull)
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    return folder


def _repository(path):
    path.mkdir(parents=True)
    git(path, "init", "-q", "-b", "main")
    (path / "a.txt").write_bytes(b"a\n")  # no CRLF on Windows: a test compares the committed bytes
    git(path, "add", "a.txt")
    git(path, *_USER, "commit", "-q", "-m", "base")
    return path


@pytest.fixture
def made(tmp_path, home):
    """Two task worktrees ``a`` and ``b`` of one repository, unchanged since their base, and
    another repository a replaced ``.git`` could name."""
    source, other = _repository(tmp_path / "repo"), _repository(tmp_path / "other")
    manager = worktrees.WorktreeManager(tmp_path / "wt", _Safety())
    bindings = manager.prepare("T-1", {"a": {"path": str(source)}, "b": {"path": str(source)}})
    marks = tmp_path / "marks"
    marks.mkdir()
    script = tmp_path / "filter.sh"
    script.write_text(f'#!/bin/sh\ntouch "{marks}/$1"\ncat\n', encoding="utf-8")
    script.chmod(0o700)
    return {"source": source, "other": other, "manager": manager, "bindings": bindings, "marks": marks,
            "script": script, "common": source / ".git"}  # fmt: skip


def _state(repository):
    """What a git could write in a repository: its objects, refs and index."""
    folder = Path(repository) / ".git"
    objects = sorted(str(p.relative_to(folder)) for p in (folder / "objects").rglob("*") if p.is_file())
    refs = git(repository, "for-each-ref", "--format=%(refname) %(objectname)")
    index = (folder / "index").read_bytes() if (folder / "index").exists() else b""
    return objects, refs, index


def test_the_pin_names_the_worktree_s_own_admin_folder(made):
    pinned = git_store.pin(made["bindings"]["a"], "a")
    assert pinned.admin == made["common"] / "worktrees" / "a" and pinned.common == made["common"]
    assert pinned.variables() == {"GIT_DIR": str(pinned.admin), "GIT_COMMON_DIR": str(made["common"]),
                                  "GIT_WORK_TREE": made["bindings"]["a"]["worktree"]}  # fmt: skip
    # A git whose hooks run gets GIT_DIR alone: the hooks' own gits would take the other two to
    # every repository they open (measured).
    assert pinned.for_hooks().variables() == {"GIT_DIR": str(pinned.admin)}


def test_admin_folders_of_one_name_and_relative_links_are_found(made, tmp_path):
    again = made["manager"].prepare("T-2", {"a": {"path": str(made["source"])}})["a"]
    assert git_store.pin(again).admin.name != "a"  # Git named it a1: found, never guessed
    relative = tmp_path / "relative"
    added = subprocess.run(["git", "-C", str(made["source"]), "-c", "worktree.useRelativePaths=true", "worktree", "add", "-q",
                            "-b", "rel", str(relative)], capture_output=True, check=False)  # fmt: skip
    if added.returncode:
        pytest.skip("this Git has no worktree.useRelativePaths")
    binding = {"worktree": str(relative.resolve()), "common_dir": str(made["common"])}
    assert not os.path.isabs((git_store.pin(binding).admin / "gitdir").read_text(encoding="utf-8").strip())
    assert git_store.pin(binding).admin.parent == made["common"] / "worktrees"


def test_a_folder_name_git_writes_in_another_unicode_form_is_found(made):
    """macOS Git records the folder in NFC (core.precomposeunicode) while the path DevRoster made
    may be NFD: compared as a file, never as text."""
    task = unicodedata.normalize("NFD", "작업-1")
    binding = made["manager"].prepare(task, {"a": {"path": str(made["source"])}})["a"]
    assert git_store.pin(binding).admin.parent == made["common"] / "worktrees"
    assert worktrees.changed_repositories({"a": binding}) == set()


def test_no_admin_folder_or_two_naming_the_worktree_is_refused(made, monkeypatch):
    binding = made["bindings"]["a"]
    admin = git_store.pin(binding).admin
    shutil.copytree(admin, admin.parent / "copy")  # a second folder naming it back
    monkeypatch.setattr(git_store, "_FOUND", {})  # a new process: the one found before is not kept
    with pytest.raises(DomainError, match="하나로 찾지 못해"):
        git_store.pin(binding)
    shutil.rmtree(admin.parent / "copy")
    shutil.rmtree(admin)
    with pytest.raises(DomainError, match="하나로 찾지 못해"):
        git_store.pin(binding)


@POSIX
def test_a_worktree_made_a_link_is_refused_and_the_one_it_leads_to_kept(made):
    """T-160 §12.3: a sibling's ``.git`` copied into ``a``, then the sibling's folder made a link to
    ``a``. Git would read ``a`` for ``b`` and remove its files (measured): neither goes on."""
    a, b = Path(made["bindings"]["a"]["worktree"]), Path(made["bindings"]["b"]["worktree"])
    (a / ".git").write_bytes((b / ".git").read_bytes())  # names b's admin folder
    shutil.rmtree(b)
    b.symlink_to(a, target_is_directory=True)
    with pytest.raises(DomainError, match="링크이거나"):
        git_store.pin(made["bindings"]["b"], "b")
    assert git_store.pin(made["bindings"]["a"]).admin.name == "a"  # its own, whatever its .git says
    with pytest.raises(DomainError, match="git worktree repair"):
        git_store.own_worktree(made["bindings"]["a"], "a")  # the replaced file is shown
    for name in ("b", "a"):
        assert made["manager"].release(made["bindings"][name]).startswith("kept")
    plan = worktrees.cleanup_plan(_Store(made["bindings"]["b"]))["worktrees"]
    assert [row["action"] for row in plan] == ["keep"]
    assert (a / "a.txt").read_text(encoding="utf-8") == "a\n" and b.is_symlink()
    assert git(made["source"], "for-each-ref", "--format=%(refname:short)", "refs/heads/task/").split() == ["task/T-1/a", "task/T-1/b"]


def write_dotgit(worktree, text):
    """Another ``.git`` file in place of the one there: Git for Windows makes it hidden, and Windows
    refuses to open a hidden file for writing anew."""
    (worktree / ".git").unlink()
    (worktree / ".git").write_text(text, encoding="utf-8")


def _replace(made, kind):
    """What an isolated preview still running may write over ``a/.git`` after every check."""
    dotgit = Path(made["bindings"]["a"]["worktree"]) / ".git"
    if kind == "other-repository":
        write_dotgit(dotgit.parent, f"gitdir: {made['other'] / '.git'}\n")
    elif kind == "sibling":
        write_dotgit(dotgit.parent, f"gitdir: {made['common'] / 'worktrees' / 'b'}\n")
    elif kind == "a-folder":  # a repository of the role's own, whose settings name a filter for a.txt
        dotgit.unlink()
        git(dotgit.parent, "init", "-q", "-b", "task/T-1/a")
        git(dotgit.parent, "config", "filter.mark.clean", f"{made['script']} clean")
        (dotgit / "info").mkdir(exist_ok=True)
        (dotgit / "info" / "attributes").write_text("a.txt filter=mark\n", encoding="utf-8")
    elif kind == "deleted":
        dotgit.unlink()
    else:
        raise AssertionError(kind)


def _reads(bindings):
    binding = bindings["a"]
    return (
        worktrees.changed_repositories(bindings),
        worktrees.commit_fingerprint(bindings),
        worktrees.foreign_commits(binding, "T-1", own=frozenset())["count"],
        worktrees.evidence_digest(bindings),
    )


@pytest.mark.parametrize("kind", ["other-repository", "sibling", pytest.param("a-folder", marks=POSIX), "deleted"])
def test_no_git_follows_a_git_file_replaced_after_every_check(made, kind):
    bindings = {"a": made["bindings"]["a"]}
    worktree = Path(bindings["a"]["worktree"])
    (worktree / "a.txt").write_text("changed\n", encoding="utf-8")
    os.utime(worktree / "a.txt", (1, 1))  # read again, through any filter named for it
    expected = _reads(bindings)
    tree = role_execution.worktree_tree(bindings["a"])
    before = _state(made["other"])
    sibling = git(made["source"], "rev-parse", "task/T-1/b")
    _replace(made, kind)
    assert _reads(bindings) == expected
    assert role_execution.worktree_tree(bindings["a"]) == tree  # its objects in this repository
    assert git(made["source"], "cat-file", "-t", tree) == "tree"
    assert _state(made["other"]) == before
    assert git(made["source"], "rev-parse", "task/T-1/b") == sibling
    assert sorted(p.name for p in made["marks"].iterdir()) == []  # no filter of the role's ran


def test_the_environment_devroster_started_in_names_no_repository(made, monkeypatch):
    """A hook or another tool's shell may have set them: no internal git takes them."""
    before = _state(made["other"])
    monkeypatch.setenv("GIT_DIR", str(made["other"] / ".git"))
    monkeypatch.setenv("GIT_WORK_TREE", str(made["other"]))
    monkeypatch.setenv("GIT_INDEX_FILE", str(made["other"] / ".git" / "index"))
    monkeypatch.setenv("GIT_OBJECT_DIRECTORY", str(made["other"] / ".git" / "objects"))
    monkeypatch.setenv("GIT_CONFIG", os.devnull)
    for key in ("GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE", "GIT_OBJECT_DIRECTORY", "GIT_CONFIG"):
        assert key not in git_guard.env()
    bindings = {"a": made["bindings"]["a"]}
    (Path(bindings["a"]["worktree"]) / "new.txt").write_text("x\n", encoding="utf-8")
    assert worktrees.changed_repositories(bindings) == {"a"}
    role_execution.worktree_tree(bindings["a"])
    assert _state(made["other"]) == before


@POSIX
def test_every_git_on_a_worktree_names_its_own_folders(made, monkeypatch):
    """Each git DevRoster ran with ``-C`` inside a task worktree had the pin; a git of the
    repository itself (worktree remove, branch -D) had none, so no pin leaks to it."""
    calls = []
    real = subprocess.Popen

    class Recording(real):  # type: ignore[misc, valid-type]
        def __init__(self, args, *rest, **options):
            calls.append((list(args), dict(options.get("env") or {})))
            super().__init__(args, *rest, **options)

    (made["source"] / "node_modules").mkdir()  # linked into a new worktree, hidden from git there
    monkeypatch.setattr(subprocess, "Popen", Recording)
    bindings = dict(made["bindings"], c=made["manager"].prepare("T-2", {"c": {"path": str(made["source"])}})["c"])
    pins = {name: git_store.pin(binding, name) for name, binding in bindings.items()}
    role_execution.capture(bindings, ignored=True)
    role_execution.save_baseline(bindings, "A-1", role_execution.capture(bindings))
    _reads(bindings)
    worktrees.cleanup_plan(_Store(bindings["b"]))
    assert made["manager"].release(bindings["b"]) == "removed"
    worktrees_dir = Path(bindings["a"]["worktree"]).parent.parent
    seen = 0
    for argv, environment in calls:
        if not argv or os.path.basename(argv[0]) != "git" or "-C" not in argv:
            continue
        place = Path(argv[argv.index("-C") + 1]).resolve()
        if place.is_relative_to(worktrees_dir.resolve()) or not place.exists() and str(place).startswith(str(worktrees_dir)):
            name = place.relative_to(worktrees_dir.resolve()).parts[1]
            assert environment.get("GIT_DIR") == str(pins[name].admin), argv
            assert environment.get("GIT_COMMON_DIR") == str(made["common"]), argv
            seen += 1
        elif place == made["source"].resolve():
            assert "GIT_DIR" not in environment, argv
    assert seen > 10


def test_validate_still_refuses_a_replaced_git_file(made):
    """Callers whose own git still follows ``.git`` (a review, a publish) run only after
    ``validate``: it refuses a file naming another repository, as it did when it compared the
    common folder Git reported."""
    binding = made["bindings"]["a"]
    assert worktrees.WorktreeManager.validate(binding)
    _replace(made, "other-repository")
    with pytest.raises(DomainError, match="git worktree repair"):
        worktrees.WorktreeManager.validate(binding)


@pytest.mark.parametrize("cached", [False, True], ids=["first", "cached"])
@pytest.mark.parametrize("where", ["scandir", "stat"])
def test_an_unreadable_common_folder_is_refused_as_not_found(made, monkeypatch, where, cached):
    """Its listing or a folder's status denied (no permission): first found, or the one found
    before checked again."""
    def denied(*_args, **_options):
        raise PermissionError(13, "denied")

    if cached:
        git_store.pin(made["bindings"]["a"])
    else:
        monkeypatch.setattr(git_store, "_FOUND", {})
    if where == "scandir":
        monkeypatch.setattr(git_store.os, "scandir", denied)
        monkeypatch.setattr(git_store, "_FOUND", {})  # listed again
    else:
        real = Path.is_dir

        def is_dir(path, *args, **options):
            if made["common"] in (path, *path.parents) and path != made["common"]:
                denied()
            return real(path, *args, **options)

        monkeypatch.setattr(git_store.Path, "is_dir", is_dir)
    bindings = {"a": made["bindings"]["a"]}
    with pytest.raises(DomainError, match="하나로 찾지 못해"):
        git_store.pin(bindings["a"])
    assert worktrees.changed_repositories(bindings) == {"a"}  # unknown counts as changed
    assert made["manager"].release(bindings["a"]).startswith("kept")
    assert worktrees.foreign_commits(bindings["a"], "T-1", own=frozenset())["count"] is None


def test_a_removed_worktree_reads_as_not_passed_in_a_local_completion(made):
    binding = dict(made["bindings"]["a"], default_branch="main")
    record = {"commit_sha": binding["base_commit"]}
    assert PublishAdapter._local_state(None, binding, record) == (True, True)
    assert made["manager"].release(binding) == "removed"
    assert PublishAdapter._local_state(None, binding, record) == (False, True)
