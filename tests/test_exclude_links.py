"""T-157 1-6: info/exclude is never written through a link, into a FIFO or a hard link a role left
there (the common git folder is written by roles that commit)."""

import os
import stat
import subprocess
import sys
import threading

import pytest

from agent_dev.adapters import ai_rules, dependency_links, safe_write, skill_store
from agent_dev.domain.errors import DomainError, ErrorCode

pytestmark = pytest.mark.skipif(sys.platform == "win32", reason="links and FIFOs")


def init(repo):
    env = {"PATH": os.environ.get("PATH", ""), "HOME": str(repo), "GIT_CONFIG_NOSYSTEM": "1"}
    subprocess.run(["git", "init", "-q", str(repo)], check=True, env=env)
    return repo / ".git"


def plant(common, outside, kind):
    """Put ``kind`` where info/exclude is; ``outside`` stands for a file of the user's own."""
    info = common / "info"
    exclude = info / "exclude"
    if kind == "info-link":
        elsewhere = outside.parent / "elsewhere"
        elsewhere.mkdir()
        os.replace(outside, elsewhere / "exclude")  # the user's file is now what info/exclude names
        for child in info.iterdir():
            child.unlink()
        info.rmdir()
        os.symlink(elsewhere, info, target_is_directory=True)
        return elsewhere / "exclude"
    exclude.unlink(missing_ok=True)
    if kind == "link":
        os.symlink(outside, exclude)
    elif kind == "hardlink":
        os.link(outside, exclude)
    elif kind == "fifo":
        os.mkfifo(exclude)
    return outside


@pytest.fixture(autouse=True)
def _release_fifos(tmp_path):
    """A FIFO a test left: opened for writing and closed, so a reader still waiting on it (git, if
    the code ever went back to opening it) gets end of file and exits instead of staying behind."""
    yield
    for path in tmp_path.rglob("*"):
        try:
            if stat.S_ISFIFO(os.lstat(path).st_mode):
                os.close(os.open(path, os.O_WRONLY | os.O_NONBLOCK))
        except OSError:  # nobody reading it
            pass


def timed(call, limit=15):
    """Run ``call`` in a thread: a write that waits on a FIFO fails the test instead of hanging it."""
    outcome = []

    def run():
        try:
            outcome.append(("ok", call()))
        except BaseException as error:  # noqa: BLE001 - handed to the test below
            outcome.append(("error", error))

    worker = threading.Thread(target=run, daemon=True)
    worker.start()
    worker.join(limit)
    assert outcome, "waited on what is at info/exclude"
    return outcome[0]


@pytest.mark.parametrize("kind", ["info-link", "link", "hardlink", "fifo"])
def test_hiding_a_dependency_link_never_writes_through_what_is_at_info_exclude(tmp_path, kind):
    repo = tmp_path / "repo"
    repo.mkdir()
    common = init(repo)
    outside = tmp_path / "zshrc"
    outside.write_text("사용자 설정\n", encoding="utf-8")
    victim = plant(common, outside, kind)
    state, value = timed(lambda: dependency_links.ensure_ignored(repo, common, "node_modules"))
    assert state == "error" and isinstance(value, DomainError) and "info/exclude" in str(value)
    assert value.code == ErrorCode.POLICY_VIOLATION
    if kind != "fifo":
        assert victim.read_text(encoding="utf-8") == "사용자 설정\n"  # refused: left exactly as it was


@pytest.mark.parametrize("kind", ["info-link", "link", "hardlink"])
def test_what_is_swapped_in_after_the_check_is_never_written_through(tmp_path, monkeypatch, kind):
    """T-157 2a review P3: the check before git passes, then the name is swapped: the append refuses."""
    repo = tmp_path / "repo"
    repo.mkdir()
    common = init(repo)
    outside = tmp_path / "zshrc"
    outside.write_text("사용자 설정\n", encoding="utf-8")
    victim = plant(common, outside, kind)
    monkeypatch.setattr(dependency_links, "_plain_exclude", lambda base, hard_links=False: True)
    with pytest.raises(DomainError, match="info/exclude") as caught:
        dependency_links.ensure_ignored(repo, common, "node_modules")
    assert caught.value.code == ErrorCode.POLICY_VIOLATION
    assert victim.read_text(encoding="utf-8") == "사용자 설정\n"


def test_git_that_does_not_answer_in_time_stops_with_a_korean_reason(tmp_path, monkeypatch):
    repo = tmp_path / "repo"
    repo.mkdir()
    common = init(repo)

    def slow(*arguments, **keywords):
        raise subprocess.TimeoutExpired(arguments[0], keywords.get("timeout"))

    monkeypatch.setattr(dependency_links.subprocess, "run", slow)
    with pytest.raises(DomainError) as caught:
        dependency_links.ensure_ignored(repo, common, "node_modules")
    assert caught.value.code == ErrorCode.POLICY_VIOLATION and str(caught.value) == dependency_links.EXCLUDE_TIMEOUT


def test_hiding_a_dependency_link_adds_the_line_once(tmp_path):
    repo = tmp_path / "repo"
    repo.mkdir()
    common = init(repo)
    for _ in range(2):
        dependency_links.ensure_ignored(repo, common, "node_modules")
    text = (common / "info" / "exclude").read_text(encoding="utf-8")
    assert text.count("/node_modules\n") == 1


def sync(writer, repo):
    if writer == "rules":
        ai_rules._exclude_links(repo, {"component": {}})
    else:
        skill_store._write_exclude(repo, ["component"])


@pytest.mark.parametrize("writer", ["rules", "skills"])
def test_the_skill_blocks_replace_a_hard_link_keeping_its_rules_never_writing_through_it(tmp_path, writer):
    repo = tmp_path / "repo"
    repo.mkdir()
    common = init(repo)
    outside = tmp_path / "zshrc"
    outside.write_text("사용자 설정\n", encoding="utf-8")
    plant(common, outside, "hardlink")
    sync(writer, repo)
    assert outside.read_text(encoding="utf-8") == "사용자 설정\n" and os.stat(outside).st_nlink == 1
    text = (common / "info" / "exclude").read_text(encoding="utf-8")
    assert text.startswith("사용자 설정\n") and "component" in text


@pytest.mark.parametrize("kind", ["link", "fifo"])
@pytest.mark.parametrize("writer", ["rules", "skills"])
def test_the_skill_blocks_refuse_a_linked_or_special_info_exclude_keeping_its_rules(tmp_path, kind, writer):
    """T-157 2a review P2-1: a user's own exclude kept as a link (dotfiles) was replaced by a file
    holding only DevRoster's block, so the rules it held (*.secret) were gone."""
    repo = tmp_path / "repo"
    repo.mkdir()
    common = init(repo)
    outside = tmp_path / "dotfiles-exclude"
    outside.write_text("*.secret\n/build/\n", encoding="utf-8")
    plant(common, outside, kind)
    with pytest.raises(DomainError, match="info/exclude") as caught:
        sync(writer, repo)
    assert caught.value.code == ErrorCode.POLICY_VIOLATION
    assert outside.read_text(encoding="utf-8") == "*.secret\n/build/\n"
    exclude = common / "info" / "exclude"
    assert exclude.is_symlink() if kind == "link" else stat.S_ISFIFO(os.lstat(exclude).st_mode)


def test_the_skill_block_keeps_bytes_that_are_not_utf8(tmp_path):
    repo = tmp_path / "repo"
    repo.mkdir()
    common = init(repo)
    (common / "info" / "exclude").write_bytes(b"/caf\xe9/\n")
    skill_store._write_exclude(repo, ["component"])
    assert (common / "info" / "exclude").read_bytes().startswith(b"/caf\xe9/\n")


@pytest.mark.parametrize("writer", ["rules", "skills"])
def test_the_skill_blocks_refuse_an_info_folder_that_is_a_link(tmp_path, writer):
    repo = tmp_path / "repo"
    repo.mkdir()
    common = init(repo)
    outside = tmp_path / "zshrc"
    outside.write_text("사용자 설정\n", encoding="utf-8")
    victim = plant(common, outside, "info-link")
    with pytest.raises(DomainError, match="info/exclude"):
        sync(writer, repo)
    assert victim.read_text(encoding="utf-8") == "사용자 설정\n"


def test_append_adds_to_a_plain_file_and_makes_a_missing_one(tmp_path):
    safe_write.append(tmp_path, "info/exclude", b"a\n")
    safe_write.append(tmp_path, "info/exclude", b"b\n")
    assert (tmp_path / "info" / "exclude").read_bytes() == b"a\nb\n"


@pytest.mark.parametrize("kind", ["info-link", "link", "hardlink", "fifo", "fifo-read"])
def test_append_itself_never_writes_through_what_is_at_the_name(tmp_path, kind):
    """T-157 2a review P2-2: what is swapped in after ensure_ignored's check meets append alone."""
    common = tmp_path / "common"
    (common / "info").mkdir(parents=True)
    (common / "info" / "exclude").write_text("", encoding="utf-8")
    outside = tmp_path / "zshrc"
    outside.write_text("사용자 설정\n", encoding="utf-8")
    victim = plant(common, outside, "fifo" if kind == "fifo-read" else kind)
    reader = None
    if kind == "fifo-read":  # someone reads it: the open would succeed, the kind check refuses
        reader = os.open(common / "info" / "exclude", os.O_RDONLY | os.O_NONBLOCK)
    try:
        state, value = timed(lambda: safe_write.append(common, "info/exclude", b"/node_modules\n"))
    finally:
        if reader is not None:
            os.close(reader)
    assert state == "error" and isinstance(value, OSError)
    if not kind.startswith("fifo"):
        assert victim.read_text(encoding="utf-8") == "사용자 설정\n"


def test_rules_sync_refused_at_info_exclude_makes_no_skill_link(tmp_path):
    """T-157 2a re-review P3: the links were made first and the exclude refused after, leaving
    links git shows (and a person could commit); now nothing is linked when it is refused."""
    from test_ai_rules import write_skill

    repo = tmp_path / "repo"
    repo.mkdir()
    common = init(repo)
    outside = tmp_path / "dotfiles-exclude"
    outside.write_text("*.secret\n", encoding="utf-8")
    plant(common, outside, "link")
    write_skill(repo, "component")
    with pytest.raises(DomainError, match="info/exclude"):
        ai_rules.sync(repo)
    for directory in ai_rules.SKILL_LINK_DIRS:
        assert not os.path.lexists(repo / directory / "component")
    assert outside.read_text(encoding="utf-8") == "*.secret\n"


@pytest.mark.parametrize("writer", ["rules", "skills"])
def test_info_exclude_swapped_for_a_link_after_the_check_keeps_its_rules(tmp_path, monkeypatch, writer):
    """T-157 2a re-review P3: the check passed, then the name became a link: the read found no
    regular file and the block alone was written over it, dropping the rules silently."""
    repo = tmp_path / "repo"
    repo.mkdir()
    common = init(repo)
    (common / "info" / "exclude").write_text("*.secret\n", encoding="utf-8")
    user_rules = tmp_path / "user-rules"
    user_rules.write_text("*.secret\n", encoding="utf-8")
    real_check = dependency_links._plain_exclude

    def check_then_swap(base, hard_links=False):
        answer = real_check(base, hard_links)
        exclude = common / "info" / "exclude"
        if not exclude.is_symlink():
            exclude.unlink()
            exclude.symlink_to(user_rules)
        return answer

    monkeypatch.setattr(dependency_links, "_plain_exclude", check_then_swap)
    with pytest.raises(DomainError, match="info/exclude"):
        sync(writer, repo)
    assert (common / "info" / "exclude").is_symlink() and user_rules.read_text(encoding="utf-8") == "*.secret\n"


def _git(repo, *arguments):
    env = {"PATH": os.environ.get("PATH", ""), "HOME": str(repo), "GIT_CONFIG_NOSYSTEM": "1",
           "GIT_AUTHOR_NAME": "T", "GIT_AUTHOR_EMAIL": "t@t", "GIT_COMMITTER_NAME": "T", "GIT_COMMITTER_EMAIL": "t@t"}  # fmt: skip
    return subprocess.run(["git", "-C", str(repo), *arguments], check=True, capture_output=True, env=env, text=True)


def _prepare(repo, tmp_path):
    from contextlib import contextmanager

    from agent_dev.adapters.worktrees import WorktreeManager

    class Safety:
        @contextmanager
        def lease(self, resource):
            yield

    return WorktreeManager(tmp_path / "worktrees", Safety()).prepare("T1", {"web": {"path": str(repo)}})


@pytest.mark.parametrize("writer", ["rules", "skills", "prepare"])
def test_a_commondir_naming_another_repository_is_refused(tmp_path, writer):
    """T-157 2d-1: a role that commits can write <git folder>/commondir; git then names another
    repository's folder as the common one, and its info/exclude would be written."""
    repo, other = tmp_path / "repo", tmp_path / "other"
    repo.mkdir()
    other.mkdir()
    common, elsewhere = init(repo), init(other)
    _git(repo, "commit", "-q", "--allow-empty", "-m", "init")
    exclude = elsewhere / "info" / "exclude"
    before = exclude.read_bytes()
    (common / "commondir").write_text(str(elsewhere) + "\n", encoding="utf-8")
    with pytest.raises(DomainError) as refused:
        _prepare(repo, tmp_path) if writer == "prepare" else sync(writer, repo)
    assert str(refused.value) == dependency_links.COMMONDIR_REFUSED
    assert exclude.read_bytes() == before
    assert not (tmp_path / "worktrees" / "T1").exists()


@pytest.mark.parametrize("writer", ["rules", "skills"])
@pytest.mark.parametrize("shape", ["linked-worktree", "submodule"])
def test_a_linked_worktree_and_a_submodule_still_hide_the_skill_links(tmp_path, writer, shape):
    repo = tmp_path / "repo"
    if shape == "linked-worktree":
        repo.mkdir()
        common = init(repo)
        _git(repo, "commit", "-q", "--allow-empty", "-m", "init")
        _git(repo, "worktree", "add", "-q", str(tmp_path / "linked"))
        where = tmp_path / "linked"
    else:  # a submodule's Git folder sits in the superproject's .git/modules
        common = tmp_path / "super" / ".git" / "modules" / "repo"
        common.parent.mkdir(parents=True)
        env = {"PATH": os.environ.get("PATH", ""), "HOME": str(tmp_path), "GIT_CONFIG_NOSYSTEM": "1"}
        subprocess.run(["git", "init", "-q", f"--separate-git-dir={common}", str(repo)], check=True, env=env)
        where = repo
    assert dependency_links.git_common(where)[0] == common.resolve()
    sync(writer, where)
    assert "component" in (common / "info" / "exclude").read_text(encoding="utf-8")


def _store(tmp_path, monkeypatch):
    source = tmp_path / "source" / "component"
    source.mkdir(parents=True)
    (source / "SKILL.md").write_text("---\nname: component\ndescription: d\n---\n", encoding="utf-8")
    store = skill_store.SkillStore(tmp_path / "cache", {"skills": {}, "sources": {}})
    ready = {"ready": {"component": source}, "failed": {}, "origin": {}, "codes": {}, "kinds": {}}
    monkeypatch.setattr(store, "ensure", lambda names: ready)
    return store


def test_skills_sync_refused_at_info_exclude_makes_no_copy_or_link(tmp_path, monkeypatch):
    """T-157 2d-9: skills sync made the copy and the link first and wrote info/exclude last, as
    rules sync did before 2c: refused there, they were left for git to show."""
    repo = tmp_path / "repo"
    repo.mkdir()
    common = init(repo)
    outside = tmp_path / "dotfiles-exclude"
    outside.write_text("*.secret\n", encoding="utf-8")
    plant(common, outside, "link")
    with pytest.raises(DomainError, match="info/exclude"):
        _store(tmp_path, monkeypatch).sync_repository(repo, ["component"])
    assert not os.path.lexists(repo / ".agents" / "skills" / "component")
    assert not os.path.lexists(repo / ".claude" / "skills" / "component")
    assert outside.read_text(encoding="utf-8") == "*.secret\n"


@pytest.mark.parametrize("writer", ["rules", "skills"])
def test_a_skill_copy_that_cannot_be_removed_stays_hidden(tmp_path, monkeypatch, writer):
    """T-157 2d-9: the block was written for the new names first, then the old copies removed; a
    copy that could not be removed (a file in it open on Windows) was left for git to show."""
    import json
    import shutil

    from test_ai_rules import write_skill

    repo = tmp_path / "repo"
    repo.mkdir()
    common = init(repo)
    if writer == "rules":
        old = repo / ".claude" / "skills" / "old"
        old.mkdir(parents=True)
        (old / ai_rules.SKILL_COPY_MARKER).write_text("{}", encoding="utf-8")
        write_skill(repo, "component")

        def busy(path, *args, **kwargs):
            raise PermissionError(13, "in use")

        monkeypatch.setattr(shutil, "rmtree", busy)
        run, line = (lambda: ai_rules.sync(repo)), "/.claude/skills/old"
    else:
        old = repo / ".agents" / "skills" / "old"
        old.mkdir(parents=True)
        (old / skill_store.MARKER).write_text(json.dumps({"managed_by": "devroster"}), encoding="utf-8")
        store = _store(tmp_path, monkeypatch)

        def busy(folder):
            raise PermissionError(13, "in use")

        monkeypatch.setattr(skill_store, "_remove", busy)
        run = lambda: store.sync_repository(repo, ["component"], replace_modified=True)
        line = "/.agents/skills/old/"
    with pytest.raises(OSError):
        run()
    assert old.is_dir() and line in (common / "info" / "exclude").read_text(encoding="utf-8").splitlines()


def test_a_removed_skill_leaves_the_block_once_its_links_are_gone(tmp_path):
    import shutil

    from test_ai_rules import write_skill

    repo = tmp_path / "repo"
    repo.mkdir()
    common = init(repo)
    write_skill(repo, "component")
    write_skill(repo, "old")
    ai_rules.sync(repo)
    shutil.rmtree(repo / ".ai" / "skills" / "old")
    ai_rules.sync(repo)
    lines = (common / "info" / "exclude").read_text(encoding="utf-8").splitlines()
    assert "/.claude/skills/component" in lines and not any(line.endswith("/old") for line in lines)
    assert not os.path.lexists(repo / ".claude" / "skills" / "old")


def _linked_pair(tmp_path):
    """Repository ``repo`` with a linked worktree ``linked`` (what a project path may be), and
    ``other``, a repository of its own with a linked worktree of the same name."""
    repo, other = tmp_path / "repo", tmp_path / "other"
    for root in (repo, other):
        root.mkdir()
        init(root)
        _git(root, "commit", "-q", "--allow-empty", "-m", "init")
        _git(root, "worktree", "add", "-q", str(tmp_path / f"{root.name}-wt" / "linked"))
    return repo, other, tmp_path / "repo-wt" / "linked"


@pytest.mark.parametrize("writer", ["rules", "skills", "prepare"])
@pytest.mark.parametrize("swap", ["commondir", "admin-link", "worktrees-link"])
def test_a_linked_worktree_made_to_reach_another_repository_is_refused(tmp_path, writer, swap):
    """T-157 2d review: in a linked worktree the role can rewrite its admin folder's commondir, or
    make that folder (or the worktrees folder above it) a link into another repository; git reports
    the real paths, so the folders agree with each other and only the .git file's name tells."""
    repo, other, linked = _linked_pair(tmp_path)
    admin = repo / ".git" / "worktrees" / "linked"
    if swap == "commondir":
        (admin / "commondir").write_text(str(other / ".git") + "\n", encoding="utf-8")
    elif swap == "admin-link":
        import shutil

        shutil.rmtree(admin)
        os.symlink(other / ".git", admin, target_is_directory=True)
    else:
        os.replace(repo / ".git" / "worktrees", tmp_path / "set-aside")
        os.symlink(other / ".git" / "worktrees", repo / ".git" / "worktrees", target_is_directory=True)
    exclude = other / ".git" / "info" / "exclude"
    before = exclude.read_bytes()
    with pytest.raises(DomainError) as refused:
        _prepare(linked, tmp_path) if writer == "prepare" else sync(writer, linked)
    assert str(refused.value) == dependency_links.COMMONDIR_REFUSED
    assert exclude.read_bytes() == before
    assert not (tmp_path / "worktrees" / "T1").exists()


def test_git_that_does_not_name_the_repository_in_time_stops_before_any_link(tmp_path, monkeypatch):
    """T-157 2d review: a time-out was taken for "not a repository" and the links were made with
    nothing hiding them."""
    from test_ai_rules import write_skill

    repo = tmp_path / "repo"
    repo.mkdir()
    init(repo)
    write_skill(repo, "component")
    real_run = dependency_links.subprocess.run

    def slow(argv, *arguments, **keywords):
        if "rev-parse" in argv:
            raise subprocess.TimeoutExpired(argv, 30)
        return real_run(argv, *arguments, **keywords)

    monkeypatch.setattr(dependency_links.subprocess, "run", slow)
    with pytest.raises(DomainError) as refused:
        ai_rules.sync(repo)
    assert str(refused.value) == dependency_links.GIT_SLOW
    for directory in ai_rules.SKILL_LINK_DIRS:
        assert not os.path.lexists(repo / directory / "component")


def test_a_folder_name_with_a_line_break_never_becomes_an_exclude_line(tmp_path, monkeypatch):
    import json

    repo = tmp_path / "repo"
    repo.mkdir()
    common = init(repo)
    odd = repo / ".agents" / "skills" / "x\n*"
    odd.mkdir(parents=True)
    (odd / skill_store.MARKER).write_text(json.dumps({"managed_by": "devroster"}), encoding="utf-8")
    store = _store(tmp_path, monkeypatch)

    def busy(folder):
        raise PermissionError(13, "in use")

    monkeypatch.setattr(skill_store, "_remove", busy)
    with pytest.raises(OSError):
        store.sync_repository(repo, ["component"], replace_modified=True)
    assert "*" not in (common / "info" / "exclude").read_text(encoding="utf-8").splitlines()


def _case_insensitive(folder):
    probe = folder / "CaseProbe"
    probe.write_text("", encoding="utf-8")
    return (folder / "caseprobe").exists()


def test_a_repository_named_in_other_letter_case_is_still_its_own(tmp_path):
    """T-157 2d re-review P2: git spells the folders as they are on disk; a root given in other
    letter case (a case-insensitive file system) was taken for another repository's."""
    if not _case_insensitive(tmp_path):
        pytest.skip("the file system tells letter case apart")
    repo = tmp_path / "Repo"
    repo.mkdir()
    common = init(repo)
    found = dependency_links.git_common(tmp_path / "repo")
    assert found is not None and os.path.samefile(found[0], common)
    sync("rules", tmp_path / "repo")
    assert "component" in (common / "info" / "exclude").read_text(encoding="utf-8")


def test_a_git_folder_reached_through_the_persons_own_link_is_accepted(tmp_path):
    """A person may keep .git elsewhere and link it (roles never write the checkout's .git)."""
    repo = tmp_path / "repo"
    repo.mkdir()
    init(repo)
    os.replace(repo / ".git", tmp_path / "kept.git")
    os.symlink(tmp_path / "kept.git", repo / ".git", target_is_directory=True)
    sync("skills", repo)
    assert "component" in (tmp_path / "kept.git" / "info" / "exclude").read_text(encoding="utf-8")


def test_a_repository_git_cannot_read_says_so(tmp_path):
    repo = tmp_path / "repo"
    (repo / ".git").mkdir(parents=True)  # an empty Git folder: git finds no repository here
    with pytest.raises(DomainError) as refused:
        sync("rules", repo)
    assert str(refused.value) == dependency_links.GIT_UNREADABLE


def test_a_link_name_with_a_line_break_never_becomes_an_exclude_line(tmp_path, monkeypatch):
    from pathlib import Path

    from test_ai_rules import write_skill

    repo = tmp_path / "repo"
    repo.mkdir()
    common = init(repo)
    write_skill(repo, "component")
    odd = repo / ".claude" / "skills" / "x\n*"
    odd.parent.mkdir(parents=True)
    os.symlink("../../.ai/skills/x\n*", odd)
    real_unlink = Path.unlink

    def busy(self, *args, **kwargs):
        if "\n" in self.name:
            raise PermissionError(13, "in use")
        return real_unlink(self, *args, **kwargs)

    monkeypatch.setattr(Path, "unlink", busy)
    with pytest.raises(OSError):
        ai_rules.sync(repo)
    monkeypatch.undo()
    assert "*" not in (common / "info" / "exclude").read_text(encoding="utf-8").splitlines()
