"""T-160 PR-3b: an entry of a source repository's shared Git folder DevRoster's git writes (config,
packed-refs, refs, logs, objects, worktrees, reftable) made a link or junction stops every place
that git writes there: prepare, the baseline of a role, a publish, a local merge, a release and a
cleanup. Git would follow the link into another repository (measured: ``worktree remove`` deleted
that repository's working folder). Trusting the Git settings does not lift it."""

import ast
import contextlib
import os
import shutil
from pathlib import Path

import pytest
from test_filters_off import _Safety
from test_repository_hooks import _approved, runtime  # noqa: F401  (fixture)
from test_workflow_runtime import git

from agent_dev.adapters import git_shape, git_store, git_trust, role_execution, worktrees
from agent_dev.adapters.publishing import PublishAdapter
from agent_dev.domain.errors import DomainError

POSIX = pytest.mark.skipif(os.name == "nt", reason="a symbolic link a Windows user may not make")
_USER = ("-c", "user.name=T", "-c", "user.email=t@example.test")


@pytest.fixture
def home(tmp_path, monkeypatch):
    folder = tmp_path / "home"
    folder.mkdir()
    monkeypatch.setenv("DEVROSTER_HOME", str(folder))
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", os.devnull)
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    return folder


def _repository(path, *init):
    path.mkdir(parents=True)
    git(path, "init", "-q", "-b", "main", *init)
    (path / "a.txt").write_text("a\n", encoding="utf-8")
    git(path, "add", "a.txt")
    git(path, *_USER, "commit", "-q", "-m", "base")
    return path


@pytest.fixture
def pair(tmp_path, home):
    return _repository(tmp_path / "repo"), _repository(tmp_path / "other")


def _everything(repository):
    """Every file under another repository's Git folder and its working folder, with its bytes."""
    found = {}
    for path in sorted(Path(repository).rglob("*")):
        if path.is_file() and not path.is_symlink():
            found[str(path.relative_to(repository))] = path.read_bytes()
    return found, git(repository, "for-each-ref", "--format=%(refname) %(objectname)")


def _linked(common, entry, other):
    """``common/entry`` moved into the other repository's Git folder and made a link to it there."""
    here, there = Path(common) / entry, Path(other) / ".git" / f"moved-{entry.replace('/', '-')}"
    if here.exists():
        shutil.move(str(here), str(there))
    else:
        there.mkdir(parents=True)
    here.parent.mkdir(parents=True, exist_ok=True)
    here.symlink_to(there, target_is_directory=there.is_dir())
    return there


def _refused(common, match, **options):
    with pytest.raises(DomainError) as raised:
        git_shape.require(common, **options)
    assert not isinstance(raised.value, git_trust.GitSettingsChanged)  # never lifted by trusting
    assert match in str(raised.value)
    return str(raised.value)


# --- what is judged --------------------------------------------------------------------------


@POSIX
@pytest.mark.parametrize(
    "entry",
    ["config", "packed-refs", "refs", "logs", "objects", "worktrees", "reftable", "logs/refs",
     "objects/pack", "refs/heads", "refs/remotes", "logs/refs/heads", "objects/info"],
)  # fmt: skip
def test_a_link_at_an_entry_git_writes_is_refused(pair, entry):
    source, other = pair
    git(source, "pack-refs", "--all")
    _linked(source / ".git", entry, other)
    message = _refused(source / ".git", entry, name="source")
    assert "source" in message and "alternates" in message


@POSIX
@pytest.mark.parametrize(
    "entry",
    ["refs/heads/task", "refs/heads/task/T-1", "refs/remotes/cache", "logs/refs/remotes/cache",
     "logs/refs/heads/task", "reftable/x"],
)  # fmt: skip
def test_a_link_anywhere_under_refs_and_logs_is_refused(pair, entry):
    """The ref a write lands on follows a remote's fetch mapping or a symbolic ref: all of refs and
    logs/refs is walked, not only the ref DevRoster names."""
    source, other = pair
    (source / ".git" / "reftable").mkdir(exist_ok=True)
    _linked(source / ".git", entry, other)
    _refused(source / ".git", entry)


@POSIX
def test_an_object_folder_link_is_refused(pair):
    source, other = pair
    blob = git(source, "rev-parse", "HEAD:a.txt")
    _linked(source / ".git", f"objects/{blob[:2]}", other)
    _refused(source / ".git", f"objects/{blob[:2]}")


def test_a_hard_linked_reflog_is_refused_and_the_other_file_named(pair):
    """A reflog is written in place: the other name would grow with it (measured)."""
    source, other = pair
    victim = other / "victim.log"
    victim.write_text("x\n", encoding="utf-8")
    log = source / ".git" / "logs" / "refs" / "heads" / "main"
    log.unlink()
    os.link(victim, log)
    _refused(source / ".git", "하드 링크 logs/refs/heads/main")


@POSIX
@pytest.mark.parametrize("entry", ["hooks", "info", "lfs", "modules"])
def test_entries_devroster_s_git_does_not_write_pass(pair, entry):
    source, other = pair
    _linked(source / ".git", entry, other)
    git_shape.require(source / ".git")
    assert git_shape.odd(source / ".git") == []


def test_plain_and_shared_layouts_pass(tmp_path, home):
    plain = _repository(tmp_path / "plain")
    git(plain, "pack-refs", "--all")
    separate = tmp_path / "separate"
    separate.mkdir()
    git(separate, "init", "-q", "-b", "main", f"--separate-git-dir={tmp_path / 'separate.git'}")
    shared = tmp_path / "shared"
    git(tmp_path, "clone", "-q", "--shared", str(plain), str(shared))
    git(plain, "-c", "worktree.useRelativePaths=true", "worktree", "add", "-q", "-b", "r", str(tmp_path / "rel"))
    for common in (plain / ".git", tmp_path / "separate.git", shared / ".git"):
        git_shape.require(common)
        assert git_shape.odd(common) == []


@POSIX
def test_a_person_s_own_git_folder_link_passes(tmp_path, home):
    """.git itself a link the person made: the real folder is walked from, nothing inside is one."""
    source = _repository(tmp_path / "repo")
    moved = tmp_path / "elsewhere.git"
    shutil.move(str(source / ".git"), str(moved))
    (source / ".git").symlink_to(moved, target_is_directory=True)
    git_shape.require(source / ".git", root=source)


def test_a_reftable_repository_passes(tmp_path, home):
    try:
        source = _repository(tmp_path / "repo", "--ref-format=reftable")
    except Exception:  # noqa: BLE001  (Git before 2.45)
        pytest.skip("this Git has no reftable")
    git(source, "worktree", "add", "-q", "-b", "w", str(tmp_path / "wt"))
    git_shape.require(source / ".git", root=source)
    assert git_shape.checkout(tmp_path / "wt", source / ".git", "w") == tmp_path / "wt"


def test_folder_names_spelled_another_way_pass(tmp_path, home):
    """Judged by walking with lstat: a decomposed Korean name or another letter case of one folder
    is the same folder (macOS)."""
    source = _repository(tmp_path / "한글저장소")
    git_shape.require(source / ".git", root=source)
    upper = Path(str(source / ".git").upper())
    if not upper.exists():
        pytest.skip("a case-sensitive file system")
    git_shape.require(upper, root=source)


def test_too_many_entries_are_refused_with_what_to_do(pair, monkeypatch):
    source, _other = pair
    monkeypatch.setattr(git_shape, "WALK_LIMIT", 2)
    for name in ("x", "y", "z"):
        git(source, "branch", name)
    _refused(source / ".git", "git pack-refs --all")


def test_another_git_folder_in_place_of_the_recorded_one_is_refused(pair):
    source, other = pair
    with pytest.raises(DomainError, match="아니어서"):
        git_shape.require(other / ".git", root=source)


@pytest.mark.skipif(os.name != "nt", reason="a Windows junction")
@pytest.mark.parametrize("entry", ["refs/heads", "objects/pack", "worktrees"])
def test_a_junction_is_refused(pair, entry):
    import _winapi

    source, other = pair
    here = source / ".git" / entry
    there = other / ".git" / f"moved-{entry.replace('/', '-')}"
    if here.exists():
        shutil.move(str(here), str(there))
    else:
        there.mkdir()
    _winapi.CreateJunction(str(there), str(here))
    _refused(source / ".git", entry)


# --- the checkout a local merge moves --------------------------------------------------------


@POSIX
@pytest.mark.parametrize("entry", ["index", "HEAD", "logs", "logs/HEAD", "refs", "reftable"])
def test_a_linked_checkout_with_a_link_in_its_git_folder_is_refused(pair, tmp_path, entry):
    source, other = pair
    checkout = tmp_path / "user"
    git(source, "worktree", "add", "-q", "-b", "user", str(checkout))
    admin = source / ".git" / "worktrees" / "user"
    target = other / ".git" / f"for-{entry.replace('/', '-')}"
    here = admin / entry
    if here.exists():
        shutil.move(str(here), str(target))
    else:
        target.mkdir()
    here.parent.mkdir(parents=True, exist_ok=True)
    here.symlink_to(target, target_is_directory=target.is_dir())
    # HEAD moved away: git cannot read the checkout at all, refused all the same
    with pytest.raises(DomainError, match="병합하지 않았습니다|읽지 못해"):
        git_shape.checkout(checkout, source / ".git", "user")


def test_a_checkout_of_another_repository_is_refused(pair):
    source, other = pair
    with pytest.raises(DomainError, match=r"\.git"):
        git_shape.checkout(other, source / ".git", "main")


def test_a_checkout_with_a_hard_linked_reflog_is_refused(pair):
    source, other = pair
    victim = other / "victim.log"
    victim.write_text("x\n", encoding="utf-8")
    (source / ".git" / "logs" / "HEAD").unlink()
    os.link(victim, source / ".git" / "logs" / "HEAD")
    with pytest.raises(DomainError, match="하드 링크 logs/HEAD"):
        git_shape.checkout(source, source / ".git", "main")


# --- the task worktree's own admin folder (pin) ----------------------------------------------


@POSIX
@pytest.mark.parametrize("kind", ["symbolic", "hard"])
@pytest.mark.parametrize("entry", ["COMMIT_EDITMSG", "logs/HEAD"])
def test_an_admin_file_a_commit_writes_in_place_linked_loses_the_pin(pair, tmp_path, kind, entry):
    source, other = pair
    binding = worktrees.WorktreeManager(tmp_path / "wt", _Safety()).prepare("T-1", {"a": {"path": str(source)}})["a"]
    git_store._FOUND.clear()
    admin = source / ".git" / "worktrees" / "a"
    victim = other / "victim"
    victim.write_text("x\n", encoding="utf-8")
    here = admin / entry
    here.parent.mkdir(parents=True, exist_ok=True)
    if here.exists():
        here.unlink()
    if kind == "symbolic":
        here.symlink_to(victim)
    else:
        os.link(victim, here)
    with pytest.raises(DomainError, match="관리 폴더를 하나로 찾지 못해"):
        git_store.pin(binding, "a")
    assert victim.read_text(encoding="utf-8") == "x\n"


# --- every place DevRoster's git writes ------------------------------------------------------


@POSIX
@pytest.mark.parametrize("entry", ["refs/heads", "logs/refs/heads", "worktrees", "objects/pack", "config"])
def test_prepare_is_refused_and_the_other_repository_is_left_as_it_was(pair, tmp_path, entry):
    source, other = pair
    _linked(source / ".git", entry, other)
    before = _everything(other)
    with pytest.raises(DomainError, match="링크"):
        worktrees.WorktreeManager(tmp_path / "wt", _Safety()).prepare("T-1", {"a": {"path": str(source)}})
    assert _everything(other) == before and not (tmp_path / "wt" / "T-1" / "a").exists()


@POSIX
def test_trusting_the_settings_does_not_lift_the_refusal(pair, tmp_path):
    """A config link changes the D2 fingerprint too: trusting what is there now still stops prepare,
    with the link named, not a settings change."""
    source, other = pair
    git_trust.require(source, source / ".git")  # first use recorded
    _linked(source / ".git", "config", other)
    git(source, "config", "worktree.useRelativePaths", "true")
    items, _keys = git_trust.state(source / ".git")
    git_trust.trust(git_trust.fingerprint(source, items, hooks=True))
    with pytest.raises(DomainError) as raised:
        worktrees.WorktreeManager(tmp_path / "wt", _Safety()).prepare("T-1", {"a": {"path": str(source)}})
    assert not isinstance(raised.value, git_trust.GitSettingsChanged) and "config" in str(raised.value)


@POSIX
def test_release_and_cleanup_keep_a_worktree_whose_repository_holds_a_link(pair, tmp_path):
    """Measured: with ``worktrees`` a link, ``worktree remove`` deletes the other repository's own
    working folder of that name."""
    source, other = pair
    manager = worktrees.WorktreeManager(tmp_path / "wt", _Safety())
    binding = manager.prepare("T-1", {"a": {"path": str(source)}})["a"]
    git(other, "worktree", "add", "-q", "-b", "o", str(tmp_path / "other-wt"))
    _linked(source / ".git", "refs/heads/task", other)
    before = _everything(other)
    assert manager.release(binding) == "kept: git refused to remove it"
    assert Path(binding["worktree"]).is_dir() and _everything(other) == before
    assert (tmp_path / "other-wt").is_dir()


@POSIX
def test_the_baseline_of_a_role_is_not_saved_into_a_linked_object_folder(pair, tmp_path):
    source, other = pair
    binding = worktrees.WorktreeManager(tmp_path / "wt", _Safety()).prepare("T-1", {"a": {"path": str(source)}})["a"]
    _linked(source / ".git", "objects/pack", other)
    before = _everything(other)
    with pytest.raises(DomainError, match="objects/pack"):
        role_execution.save_baseline({"a": binding}, "attempt-1", {})
    assert _everything(other) == before


@POSIX
def test_a_publish_and_a_local_merge_are_refused(runtime, tmp_path):  # noqa: F811
    binding = _approved(runtime, "L")
    source = Path(binding["path"])
    git(source, "branch", "-M", "main")
    other = _repository(tmp_path / "other")
    adapter = PublishAdapter(runtime, external=lambda arguments: pytest.fail("no GitHub call"))
    log = Path(binding["common_dir"]) / "logs" / binding["branch"].join(("refs/heads/", ""))
    (other / "victim").write_text("x\n", encoding="utf-8")
    if log.exists():
        log.unlink()
    log.parent.mkdir(parents=True, exist_ok=True)
    os.link(other / "victim", log)
    with pytest.raises(DomainError, match="하드 링크 logs/refs/heads/task"):
        adapter.publish("L", "source", "local-1")
    log.unlink()
    record = adapter.publish("L", "source", "local-2")
    # The main checkout's index a link: the fast-forward would write the other repository's.
    there = _linked(Path(binding["common_dir"]), "index", other)
    before = there.read_bytes()
    with pytest.raises(DomainError, match="병합하지 않았습니다"):
        adapter.complete("L", record["id"], "user", clean_worktree=False)
    assert there.read_bytes() == before and git(source, "rev-parse", "main") != record["commit_sha"]


@POSIX
def test_a_symbolic_ref_into_a_linked_folder_stops_the_local_merge(runtime, tmp_path):  # noqa: F811
    """refs/heads/main a symbolic ref to refs/heads/mirror/main, refs/heads/mirror a link: the
    update-ref would move the other repository's branch."""
    binding = _approved(runtime, "S")
    source, common = Path(binding["path"]), Path(binding["common_dir"])
    git(source, "branch", "-M", "main")
    adapter = PublishAdapter(runtime, external=lambda arguments: pytest.fail("no GitHub call"))
    record = adapter.publish("S", "source", "local-1")
    other = _repository(tmp_path / "other")
    git(source, "switch", "-q", "--detach")
    git(source, "update-ref", "refs/heads/mirror/main", "main")
    git(source, "symbolic-ref", "refs/heads/main", "refs/heads/mirror/main")
    _linked(common, "refs/heads/mirror", other)
    before = _everything(other)
    with pytest.raises(DomainError, match="refs/heads/mirror"):
        adapter.complete("S", record["id"], "user", clean_worktree=False)
    assert _everything(other) == before


def test_git_shape_starts_no_process():
    tree = ast.parse(Path(git_shape.__file__).read_text(encoding="utf-8"))
    names = {alias.name for node in ast.walk(tree) if isinstance(node, ast.Import | ast.ImportFrom) for alias in node.names}
    assert not names & {"subprocess", "git_guard", "bounded_process", "run_bounded"}


# --- found in verification: a worktree's own refs, unreadable folders, the paths end to end ---


@POSIX
@pytest.mark.parametrize("entry", ["refs/worktree/cache", "refs/bisect", "logs/refs/worktree", "refs", "logs"])
def test_a_link_among_a_worktree_s_own_refs_is_refused(pair, tmp_path, entry):
    """refs/worktree, refs/bisect and refs/rewritten live in the worktree's admin folder: a fetch
    mapping ``+refs/heads/*:refs/worktree/cache/*`` writes there."""
    source, other = pair
    git(source, "worktree", "add", "-q", "-b", "w", str(tmp_path / "w"))
    _linked(source / ".git", f"worktrees/w/{entry}", other)
    _refused(source / ".git", f"worktrees/w/{entry}")
    with pytest.raises(DomainError):
        git_shape.checkout(tmp_path / "w", source / ".git", "w")


@POSIX
def test_an_admin_folder_made_a_link_is_refused(pair, tmp_path):
    """git worktree prune or remove would delete under it in another repository."""
    source, other = pair
    git(source, "worktree", "add", "-q", "-b", "w", str(tmp_path / "own_refs_w"))
    _linked(source / ".git", "worktrees/own_refs_w", other)
    _refused(source / ".git", "worktrees/own_refs_w")


@POSIX
@pytest.mark.skipif(hasattr(os, "geteuid") and os.geteuid() == 0, reason="root lists every folder")
@pytest.mark.parametrize("folder", ["refs/heads", "objects", "logs/refs"])
def test_a_folder_that_cannot_be_listed_is_refused(pair, folder):
    """Write and search but no read (0300): git still reaches a ref it knows below a link hidden
    there."""
    source, _other = pair
    path = source / ".git" / folder
    path.chmod(0o300)
    try:
        _refused(source / ".git", f"확인하지 못함 {folder}")
    finally:
        path.chmod(0o755)


@POSIX
def test_a_pull_request_publish_through_a_fetch_mapping_into_a_link_is_refused(runtime, tmp_path, monkeypatch):  # noqa: F811
    """push -u updates the tracking ref the remote's fetch mapping names, not refs/remotes/origin."""
    from test_repository_hooks import _trusted

    from agent_dev.adapters import publishing

    binding = _approved(runtime, "PUB", "off", github=True)
    source = Path(binding["path"])
    other = _repository(tmp_path / "other")
    bare = tmp_path / "remote.git"
    bare.mkdir()
    git(bare, "init", "--bare", "-q")
    git(source, "remote", "add", "origin", str(bare))
    git(source, "config", "--replace-all", "remote.origin.fetch", "+refs/heads/*:refs/remotes/cache/*")
    _trusted(source)
    (source / ".git" / "refs" / "remotes" / "cache").mkdir(parents=True)
    _linked(source / ".git", "refs/remotes/cache", other)
    monkeypatch.setattr(publishing, "ProcessOperation", lambda *a, **k: pytest.fail("no gh call"))
    before = _everything(other)
    with pytest.raises(DomainError) as raised:
        PublishAdapter(runtime).publish("PUB", "source", "publish-1")
    assert not isinstance(raised.value, git_trust.GitSettingsChanged) and "refs/remotes/cache" in str(raised.value)
    assert _everything(other) == before
    assert git(bare, "for-each-ref") == ""  # nothing pushed


@POSIX
def test_trusting_the_settings_does_not_lift_a_publish_refusal(runtime, tmp_path):  # noqa: F811
    from test_repository_hooks import _trusted

    binding = _approved(runtime, "TR")
    source = Path(binding["path"])
    other = _repository(tmp_path / "other")
    _linked(source / ".git", "config", other)
    _trusted(source)  # the user trusts what is there now
    adapter = PublishAdapter(runtime, external=lambda arguments: pytest.fail("no GitHub call"))
    for dry_run in (True, False):
        with pytest.raises(DomainError) as raised:
            adapter.publish("TR", "source", f"t-{dry_run}", dry_run=dry_run)
        assert not isinstance(raised.value, git_trust.GitSettingsChanged) and "config" in str(raised.value)


@POSIX
def test_release_keeps_the_worktree_when_worktrees_is_a_link_and_the_other_folder_lives(pair, tmp_path):
    """Measured (M6): with ``worktrees`` a link, ``worktree remove --force`` deleted the other
    repository's working folder of that name."""
    source, other = pair
    manager = worktrees.WorktreeManager(tmp_path / "wt", _Safety())
    binding = manager.prepare("T-1", {"a": {"path": str(source)}})["a"]
    git(other, "worktree", "add", "-q", "-b", "o", str(tmp_path / "other-wt"))
    for name in os.listdir(source / ".git" / "worktrees"):  # ours sit beside the other's
        shutil.move(str(source / ".git" / "worktrees" / name), str(other / ".git" / "worktrees" / name))
    shutil.rmtree(source / ".git" / "worktrees")
    (source / ".git" / "worktrees").symlink_to(other / ".git" / "worktrees", target_is_directory=True)
    git_store._FOUND.clear()
    assert manager.release(binding).startswith("kept")
    assert Path(binding["worktree"]).is_dir() and (tmp_path / "other-wt").is_dir()
    assert "o" in git(other, "branch", "--list", "o")


@POSIX
def test_cleanup_shows_the_link_and_checks_again_under_the_lock(tmp_path, monkeypatch):
    from test_worktree_cleanup import merged, only

    held, binding = merged(tmp_path)
    source = Path(binding["path"])
    other = _repository(tmp_path / "other")
    real = worktrees.cleanup_plan

    def then_linked(store, task_id=""):
        plan = real(store, task_id)  # the preview saw a plain Git folder
        _linked(source / ".git", "packed-refs" if (source / ".git" / "packed-refs").exists() else "refs/heads/task", other)
        return plan

    monkeypatch.setattr(worktrees, "cleanup_plan", then_linked)
    done = worktrees.cleanup(held.store, held.safety, apply=True)
    assert only(done)["result"] == "kept: git refused to remove it" and Path(binding["worktree"]).is_dir()
    monkeypatch.setattr(worktrees, "cleanup_plan", real)
    row = only(worktrees.cleanup_plan(held.store))
    assert row["action"] == "keep" and "링크" in row["reason"]


# --- the ignored-file watch shows a link a role made (PR-3b-2) -------------------------------


@POSIX
def test_a_link_a_role_makes_is_refused_by_the_watch_and_released_when_put_back(pair, tmp_path):
    from agent_dev.adapters import ignored_git, ignored_watch

    source, other = pair
    binding = worktrees.WorktreeManager(tmp_path / "wt", _Safety()).prepare("T-1", {"a": {"path": str(source)}})["a"]
    root = Path(binding["worktree"]).resolve()
    before = {"repos": {"a": {"git": ignored_git.git_state(root, git_store.pin(binding, "a"))}}}
    there = _linked(source / ".git", "refs/heads", other)  # the role, without an isolation
    with pytest.raises(ignored_watch.IgnoredChangesRefused) as raised:
        ignored_git.check_git({"a": binding}, before)
    assert "링크 refs/heads" in str(raised.value)
    held = raised.value.held
    assert ignored_watch.still_held({"a": binding}, held)["a"]["git"] == ["링크 refs/heads"]
    (source / ".git" / "refs" / "heads").unlink()
    shutil.move(str(there), str(source / ".git" / "refs" / "heads"))
    assert ignored_watch.still_held({"a": binding}, held) == {}


@POSIX
def test_a_link_s_new_target_is_a_change_even_under_a_name_with_spaces(pair, tmp_path):
    """An admin folder takes its worktree folder's name, spaces included: the label still names
    the link and its digest follows where it points."""
    from agent_dev.adapters import ignored_git

    source, other = pair
    git(source, "worktree", "add", "-q", "-b", "w", str(tmp_path / "review copy"))
    _linked(source / ".git", "worktrees/review copy/refs/worktree", other)
    label = "링크 worktrees/review copy/refs/worktree"
    first = ignored_git.git_state(source.resolve())["items"][label]
    link = source / ".git" / "worktrees" / "review copy" / "refs" / "worktree"
    elsewhere = other / ".git" / "elsewhere"
    elsewhere.mkdir()
    link.unlink()
    link.symlink_to(elsewhere, target_is_directory=True)
    assert ignored_git.git_state(source.resolve())["items"][label] != first


def test_a_git_folder_without_links_adds_no_label(tmp_path, home):
    """Fingerprints and held refusals stored before stay as they were: a repository without links
    adds no label, whatever its layout (the only new part of git_state is ``_links``)."""
    from agent_dev.adapters import ignored_git

    plain = _repository(tmp_path / "plain")
    git(plain, "pack-refs", "--all")
    shared = tmp_path / "shared"
    git(tmp_path, "clone", "-q", "--shared", str(plain), str(shared))
    separate = tmp_path / "separate"
    separate.mkdir()
    git(separate, "init", "-q", "-b", "main", f"--separate-git-dir={tmp_path / 'separate.git'}")
    roots = [plain, shared, separate]
    for repository in (plain, shared):
        git(repository, "worktree", "add", "-q", "-b", "w", str(tmp_path / f"{repository.name} w"))
        git(repository, "-c", "worktree.useRelativePaths=true", "worktree", "add", "-q", "-b", "r", str(tmp_path / f"{repository.name}-r"))
        roots += [tmp_path / f"{repository.name} w", tmp_path / f"{repository.name}-r"]
    with contextlib.suppress(Exception):  # Git before 2.45 has no reftable
        roots.append(_repository(tmp_path / "reftable", "--ref-format=reftable"))
    for root in roots:
        state = ignored_git.git_state(root.resolve())
        assert ignored_git._links(Path(state["common"])) == {}, root
        assert not [label for label in state["items"] if label.startswith(("링크 ", "하드 링크 ", "확인하지 못함 "))]
