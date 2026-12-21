"""T-157 1-10: how the baseline reads and writes Git objects, each guard held by a test of its own
(the object env, the padding of a file that shrank, the executable bit, replace refs)."""

import hashlib
import io
import json
import os
import subprocess
import sys
from collections import Counter
from types import SimpleNamespace

import pytest

from agent_dev.adapters import role_execution, safe_write
from agent_dev.adapters.role_execution import (
    capture,
    load_baseline,
    restore_paths,
    save_baseline,
    worktree_tree,
)

OBJECT_COMMANDS = ("cat-file", "fast-import", "rev-parse", "write-tree", "update-index", "ls-tree")
posix = pytest.mark.skipif(sys.platform == "win32", reason="POSIX permission bits")


def git(root, *arguments, home):
    env = {"PATH": os.environ.get("PATH", ""), "HOME": str(home), "GIT_CONFIG_NOSYSTEM": "1"}
    return subprocess.run(["git", "-C", str(root), *arguments], check=True, capture_output=True, env=env, text=True)


def repo(tmp_path, files):
    root = tmp_path / "repo"
    (root / "src").mkdir(parents=True)
    git(root, "init", "-q", home=tmp_path)
    for name, data in files.items():
        (root / name).write_bytes(data)
    git(root, "add", "-A", home=tmp_path)
    git(root, "-c", "user.name=T", "-c", "user.email=t@example.test", "commit", "-qm", "base", home=tmp_path)
    return root, {"frontend": {"worktree": str(root), "allowed_paths": ["src"]}}


def as_earlier_version(tmp_path):
    path = tmp_path / ".attempts" / "attempt-1.json"
    data = json.loads(path.read_text(encoding="utf-8"))
    data.pop("format"), data.pop("modes")  # what 0.5.0 wrote
    path.write_text(json.dumps(data), encoding="utf-8")


def test_every_object_read_skips_lazy_fetch_and_replace_refs(tmp_path, monkeypatch):
    """A partial clone would download a blob to say whether it exists, and a replace ref could make
    a missing object look present or hand back other bytes: every Git object read of the baseline,
    on both sides (saving and putting back, formats 2 and 1), runs with both turned off."""
    root, bindings = repo(tmp_path, {"src/a.txt": b"a\n"})
    (root / "src" / "new.txt").write_bytes(b"new\n")  # a blob the store lacks: fast-import runs
    calls = []
    real_run = role_execution.subprocess.run

    def spy(argv, *arguments, **keywords):
        calls.append((list(argv), keywords.get("env")))
        return real_run(argv, *arguments, **keywords)

    monkeypatch.setattr(role_execution.subprocess, "run", spy)
    save_baseline(bindings, "attempt-1", capture(bindings))
    (root / "src" / "a.txt").write_bytes(b"changed\n")
    restore_paths(bindings, load_baseline(bindings, "attempt-1"), {"frontend": ["src/a.txt"]}, tmp_path / "copies")
    as_earlier_version(tmp_path)
    (root / "src" / "a.txt").write_bytes(b"changed again\n")
    restore_paths(bindings, load_baseline(bindings, "attempt-1"), {"frontend": ["src/a.txt"]}, tmp_path / "copies2")
    monkeypatch.undo()
    reads = [(argv, env) for argv, env in calls if any(command in argv for command in OBJECT_COMMANDS)]
    assert {command for argv, _ in reads for command in OBJECT_COMMANDS if command in argv} == set(OBJECT_COMMANDS)
    for argv, env in reads:
        assert env and env.get("GIT_NO_LAZY_FETCH") == "1" and env.get("GIT_NO_REPLACE_OBJECTS") == "1", argv
    assert (root / "src" / "a.txt").read_bytes() == b"a\n"


def test_a_file_that_shrank_while_read_is_padded_to_its_opened_size():
    """The blob id is worked out from the size the file had when opened: a log cut short meanwhile
    is padded with zero bytes so the id and what fast-import is sent stay the same."""
    reader = SimpleNamespace(open_regular=lambda relative: (io.BytesIO(b"ab"), SimpleNamespace(st_size=5, st_mode=0o100644)))
    sha, executable = role_execution._blob(reader, "log.txt", "sha1")
    assert sha == hashlib.sha1(b"blob 5\0ab\0\0\0").hexdigest() and executable is False


def test_a_file_that_shrank_before_it_is_sent_is_stored_padded(tmp_path, monkeypatch):
    root, bindings = repo(tmp_path, {"src/a.txt": b"a\n"})
    (root / "src" / "log.txt").write_bytes(b"abcde")
    real_open = safe_write.Reader.open_regular

    def shrunk(self, relative):
        found = real_open(self, relative)
        if relative == "src/log.txt" and found is not None:
            stream, info = found
            stream.close()
            return io.BytesIO(b"ab"), info  # opened at 5 bytes, 2 left by the time it is read
        return found

    monkeypatch.setattr(safe_write.Reader, "open_regular", shrunk)
    tree = worktree_tree(bindings["frontend"])
    monkeypatch.undo()
    stored = git(root, "cat-file", "-p", f"{tree}:src/log.txt", home=tmp_path).stdout
    assert stored == "ab\0\0\0"


@posix
@pytest.mark.parametrize("mode", [0o610, 0o601], ids=["group-x", "other-x"])
def test_any_executable_bit_marks_the_file_executable(tmp_path, mode):
    """Git stores 100755 when any x bit is set, not only the owner's."""
    root, bindings = repo(tmp_path, {"src/a.txt": b"a\n"})
    (root / "src" / "run.sh").write_bytes(b"#!/bin/sh\n")
    os.chmod(root / "src" / "run.sh", mode)
    assert capture(bindings)["frontend"]["src/run.sh"][1] is True
    tree = worktree_tree(bindings["frontend"])
    assert git(root, "ls-tree", tree, "--", "src/run.sh", home=tmp_path).stdout.split()[0] == "100755"


@pytest.mark.parametrize("earlier", [False, True], ids=["format-2", "format-1"])
def test_replace_refs_never_change_what_is_put_back(tmp_path, earlier):
    """A role that commits can add refs/replace/<id>: the baseline tree made to look like a blob (a
    pruned baseline, every path deleted) or a file's blob made to give other bytes."""
    root, bindings = repo(tmp_path, {"src/app.js": b"app\n"})
    save_baseline(bindings, "attempt-1", capture(bindings))
    if earlier:
        as_earlier_version(tmp_path)
    baseline = load_baseline(bindings, "attempt-1")
    tree = baseline["trees"]["frontend"]
    blob = git(root, "rev-parse", f"{tree}:src/app.js", home=tmp_path).stdout.strip()
    other = subprocess.run(
        ["git", "-C", str(root), "hash-object", "-w", "--stdin"], input="planted\n", capture_output=True,
        text=True, check=True, env={"PATH": os.environ.get("PATH", ""), "HOME": str(tmp_path)},
    ).stdout.strip()  # fmt: skip
    git(root, "update-ref", f"refs/replace/{blob}", other, home=tmp_path)
    git(root, "update-ref", f"refs/replace/{tree}", other, home=tmp_path)
    (root / "src" / "app.js").write_bytes(b"changed\n")
    restore_paths(bindings, baseline, {"frontend": ["src/app.js"]}, tmp_path / "copies")
    assert (root / "src" / "app.js").read_bytes() == b"app\n"


@posix
def test_a_replace_ref_never_changes_the_mode_an_earlier_baseline_puts_back(tmp_path):
    """Format 1 reads the file's mode with ls-tree: a replace ref swapping the baseline tree for
    one that marks the file 100755 must not make the put-back file executable."""
    root, bindings = repo(tmp_path, {"src/app.js": b"app\n"})
    save_baseline(bindings, "attempt-1", capture(bindings))
    as_earlier_version(tmp_path)
    baseline = load_baseline(bindings, "attempt-1")
    tree = baseline["trees"]["frontend"]
    blob = git(root, "rev-parse", f"{tree}:src/app.js", home=tmp_path).stdout.strip()
    env = {"PATH": os.environ.get("PATH", ""), "HOME": str(tmp_path)}

    def mktree(text):
        return subprocess.run(
            ["git", "-C", str(root), "mktree"], input=text, capture_output=True, text=True, check=True, env=env,
        ).stdout.strip()  # fmt: skip

    source = mktree(f"100755 blob {blob}\tapp.js\n")
    git(root, "update-ref", f"refs/replace/{tree}", mktree(f"040000 tree {source}\tsrc\n"), home=tmp_path)
    (root / "src" / "app.js").write_bytes(b"changed\n")
    restore_paths(bindings, baseline, {"frontend": ["src/app.js"]}, tmp_path / "copies")
    assert (root / "src" / "app.js").read_bytes() == b"app\n" and not os.stat(root / "src" / "app.js").st_mode & 0o111


@posix  # the Reader opens folders only where it can open them by descriptor
def test_each_folder_is_opened_once_when_files_and_subfolders_alternate(tmp_path, monkeypatch):
    """T-157 1-12: in name order a/b.txt, a/b/c, a/c.txt reopened a after each subfolder (capture
    +46%, modes x2.2 on 10,000 files); files are read grouped by their folder."""
    root, bindings = repo(tmp_path, {"src/a.txt": b"a\n"})
    count = 4
    for n in range(count):
        folder = root / "src" / f"m{n}"
        (folder / "b").mkdir(parents=True)
        for name in ("b.txt", "b/c.txt", "c.txt"):  # contents of their own: each blob is sent
            (folder / name).write_text(f"{n} {name}", encoding="utf-8")
    parents = {f"src/m{n}" for n in range(count)} | {f"src/m{n}/b" for n in range(count)}
    opened = []
    real_folder = safe_write._folder

    def counted(base, parts, create):
        opened.append("/".join(parts))
        return real_folder(base, parts, create)

    monkeypatch.setattr(safe_write, "_folder", counted)
    for read in (lambda: capture(bindings), lambda: worktree_tree(bindings["frontend"]), lambda: role_execution._modes(bindings["frontend"])):
        opened.clear()
        read()
        reads = Counter(p for p in opened if p.startswith("src/m"))  # src/a.txt is in the store already
        # Once per folder in each pass over the files (the tree reads twice: ids, then the missing blobs).
        assert set(reads) == parents and len(set(reads.values())) == 1, reads


def test_the_baseline_index_is_kept_in_the_cli_folder_not_the_temporary_one(tmp_path, monkeypatch):
    """T-157 2c: a Codex role may write the temporary folder (another task's too): an index changed
    between update-index and write-tree would change the baseline tree. It lives in DevRoster's
    CLI folder, which no isolated run reaches, and is removed afterwards."""
    from agent_dev.core.cli_home import app_home

    root, bindings = repo(tmp_path, {"src/a.txt": b"a\n"})
    (root / "src" / "new.txt").write_bytes(b"new\n")
    seen = []
    real_run = role_execution.subprocess.run

    def spy(argv, *arguments, **keywords):
        index = (keywords.get("env") or {}).get("GIT_INDEX_FILE")
        if index:
            seen.append(index)
        return real_run(argv, *arguments, **keywords)

    monkeypatch.setattr(role_execution.subprocess, "run", spy)
    worktree_tree(bindings["frontend"])
    monkeypatch.undo()
    base = app_home() / "cli" / "git-index"
    assert seen and all(os.path.commonpath([index, base]) == str(base) for index in seen)
    assert not any(os.path.exists(index) for index in seen)


def _git_version():
    found = subprocess.run(["git", "--version"], capture_output=True, text=True, check=True).stdout
    return tuple(int(part) for part in found.split()[2].split(".")[:2])


@pytest.mark.skipif(_git_version() < (2, 42), reason="GIT_ATTR_SOURCE is ignored by this Git")
def test_an_earlier_baseline_is_put_back_with_its_own_attributes(tmp_path):
    """T-157 2d-2: a 0.5.0 baseline is put back through Git's filters; a .gitattributes the role
    added would pick them (CRLF here, or a filter driver) for the file it changed."""
    root, bindings = repo(tmp_path, {"src/app.txt": b"one\ntwo\n"})
    save_baseline(bindings, "attempt-1", capture(bindings))
    as_earlier_version(tmp_path)
    (root / "src" / ".gitattributes").write_bytes(b"*.txt text eol=crlf\n")
    (root / "src" / "app.txt").write_bytes(b"changed\n")
    restore_paths(bindings, load_baseline(bindings, "attempt-1"), {"frontend": ["src/app.txt"]}, tmp_path / "copies")
    assert (root / "src" / "app.txt").read_bytes() == b"one\ntwo\n"


@pytest.mark.skipif(_git_version() < (2, 42), reason="GIT_ATTR_SOURCE is ignored by this Git")
def test_an_earlier_baseline_keeps_the_attributes_it_had_when_the_role_removed_them(tmp_path):
    root, bindings = repo(tmp_path, {"src/.gitattributes": b"*.txt text eol=crlf\n", "src/app.txt": b"one\ntwo\n"})
    save_baseline(bindings, "attempt-1", capture(bindings))
    as_earlier_version(tmp_path)
    (root / "src" / ".gitattributes").unlink()
    (root / "src" / "app.txt").write_bytes(b"changed\n")
    restore_paths(bindings, load_baseline(bindings, "attempt-1"), {"frontend": ["src/app.txt"]}, tmp_path / "copies")
    assert (root / "src" / "app.txt").read_bytes() == b"one\r\ntwo\r\n"  # as git restore made it then
