"""T-160: Git that DevRoster runs outside every isolation never runs a command a repository's
settings name. A role may have written the shared Git folder (its remotes among them)."""

import os
import subprocess

import pytest
from test_workflow_runtime import git

from agent_dev.adapters.publishing import _unpushed_messages
from agent_dev.domain.errors import DomainError

posix_program = pytest.mark.skipif(os.name == "nt", reason="the marking program is a POSIX shell script")


def _git_version():
    words = subprocess.run(["git", "--version"], capture_output=True, text=True, check=True).stdout.split()
    return tuple(int(part) for part in words[2].split(".")[:2] if part.isdigit())


lazy_fetch_off = pytest.mark.skipif(_git_version() < (2, 44), reason="GIT_NO_LAZY_FETCH needs Git 2.44 or later")


@pytest.fixture
def repo(tmp_path, monkeypatch):
    """A repository with one commit, its pushes going to a bare repository, and a program that
    leaves a mark when anything runs it. Only this test's Git settings are read."""
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", os.devnull)
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    repo, bare = tmp_path / "repo", tmp_path / "pushed.git"
    repo.mkdir()
    git(repo, "init", "-q")
    git(repo, "config", "user.name", "T")
    git(repo, "config", "user.email", "t@example.test")
    git(repo, "commit", "-q", "--allow-empty", "-m", "new work")
    subprocess.run(["git", "init", "--bare", "-q", str(bare)], check=True)
    git(repo, "remote", "add", "origin", str(bare))
    mark, program = tmp_path / "ran", tmp_path / "program.sh"
    program.write_text(f"#!/bin/sh\ntouch '{mark}'\nexec git-upload-pack \"$@\"\n", encoding="utf-8")  # run only where it is a program
    program.chmod(0o700)
    return repo, bare, program, mark


def test_a_push_url_written_as_an_option_never_runs_a_program(repo):
    path, _bare, program, mark = repo
    git(path, "config", "remote.origin.pushurl", f"--upload-pack={program} x")  # as a role may write it
    with pytest.raises(DomainError, match=r"'-'로 시작해 확인하지 않았습니다\(원격 origin\)"):
        _unpushed_messages(path, "origin")
    assert not mark.exists()


@posix_program
def test_a_push_url_naming_another_remote_never_runs_its_upload_program(repo):
    path, bare, program, mark = repo
    git(path, "remote", "add", "evil", str(bare))
    git(path, "config", "remote.evil.uploadpack", str(program))
    git(path, "remote", "set-url", "--push", "origin", "evil")
    assert "new work" in _unpushed_messages(path, "origin")  # still read: every commit of HEAD counts
    assert not mark.exists()


@posix_program
def test_an_ext_push_url_never_runs_even_where_the_repository_or_the_shell_allows_it(repo, monkeypatch):
    path, _bare, program, mark = repo
    git(path, "config", "protocol.ext.allow", "always")
    monkeypatch.setenv("GIT_ALLOW_PROTOCOL", "ext:file")
    git(path, "remote", "set-url", "--push", "origin", f"ext::{program} %S")
    assert "new work" in _unpushed_messages(path, "origin")  # unreadable: every commit counts
    assert not mark.exists()


def test_an_ordinary_push_url_is_still_read(repo):
    path, _bare, _program, mark = repo
    git(path, "push", "-q", "origin", "HEAD:refs/heads/main")
    assert _unpushed_messages(path, "origin").strip() == ""
    assert not mark.exists()


def test_a_protocol_list_the_shell_narrowed_stays_narrow(repo, monkeypatch):
    path, _bare, _program, _mark = repo
    git(path, "push", "-q", "origin", "HEAD:refs/heads/main")
    monkeypatch.setenv("GIT_ALLOW_PROTOCOL", "https:ext")  # file not allowed: the pushed tip is not read
    assert "new work" in _unpushed_messages(path, "origin")
    monkeypatch.setenv("GIT_ALLOW_PROTOCOL", "file:ext")
    assert _unpushed_messages(path, "origin").strip() == ""


@posix_program
@lazy_fetch_off
def test_a_missing_tip_is_never_fetched_through_a_promisor_remote_s_upload_program(repo, tmp_path):
    """A tip the target has and this repository lacks: never fetched lazily (a role may have made
    the repository a partial clone of a remote whose uploadpack it set)."""
    path, bare, program, mark = repo
    other = tmp_path / "other"
    subprocess.run(["git", "clone", "-q", str(bare), str(other)], check=True, capture_output=True)
    git(path, "push", "-q", "origin", "HEAD:refs/heads/main")
    git(other, "pull", "-q", "origin", "main")
    git(other, "-c", "user.name=T", "-c", "user.email=t@example.test", "commit", "-q", "--allow-empty", "-m", "elsewhere")
    git(other, "push", "-q", "origin", "HEAD:refs/heads/main")
    for key, value in (("core.repositoryformatversion", "1"), ("extensions.partialClone", "evil"),
                       ("remote.evil.url", str(bare)), ("remote.evil.promisor", "true"),
                       ("remote.evil.uploadpack", str(program))):  # fmt: skip
        git(path, "config", key, value)
    assert "new work" in _unpushed_messages(path, "origin")  # the unknown tip: every commit counts
    assert not mark.exists()


@posix_program
def test_a_signature_is_never_checked_by_a_program_the_repository_names(repo):
    path, _bare, program, mark = repo
    tree, parent = git(path, "rev-parse", "HEAD^{tree}").strip(), git(path, "rev-parse", "HEAD").strip()
    body = (f"tree {tree}\nparent {parent}\nauthor T <t@example.test> 0 +0000\ncommitter T <t@example.test> 0 +0000\n"
            "gpgsig -----BEGIN PGP SIGNATURE-----\n \n abc\n -----END PGP SIGNATURE-----\n\nsigned work\n")  # fmt: skip
    made = subprocess.run(["git", "-C", str(path), "hash-object", "-t", "commit", "-w", "--stdin"], input=body,
                          capture_output=True, text=True, check=True).stdout.strip()  # fmt: skip
    git(path, "update-ref", "HEAD", made)
    git(path, "config", "log.showSignature", "true")
    git(path, "config", "gpg.program", str(program))
    assert "signed work" in _unpushed_messages(path, "origin")
    assert not mark.exists()


def test_a_replace_ref_never_swaps_the_messages_read(repo):
    """A role may attach a clean message to a commit through refs/replace; push still sends the original."""
    path, _bare, _program, _mark = repo
    clean = git(path, "commit-tree", "HEAD^{tree}", "-m", "clean message").strip()
    git(path, "replace", "HEAD", clean)
    messages = _unpushed_messages(path, "origin")
    assert "new work" in messages and "clean message" not in messages
