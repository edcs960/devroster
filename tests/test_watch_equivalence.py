"""T-128, T-156: ``worktree_tree`` gives the same tree as before.

The implementation before T-128 is kept here as the reference; random worktrees with what makes
it hard (deleted and replaced tracked files, links, folders, special names, modes, line-ending and
clean filters) must give the same tree id. Since T-156 Git never reads the worktree's paths:
the files are read here without following links and only missing blobs go to fast-import.
"""

import os
import random
import subprocess
import sys
import tempfile
from pathlib import Path

import pytest

from agent_dev.adapters import git_guard, git_store
from agent_dev.adapters import role_execution as R

pytestmark = pytest.mark.skipif(not __import__("shutil").which("git"), reason="git is needed")


def old_worktree_tree(binding):  # the implementation before T-128, verbatim but for the imports
    root = Path(binding["worktree"]).resolve()
    paths = [p for p in R._listed(root, git_store.pin(binding)) if (root / p).is_file() and not (root / p).is_symlink()]
    records = []
    for start in range(0, len(paths), 200):
        chunk = paths[start : start + 200]
        hashes = R._git(root, "hash-object", "-w", "--no-filters", "--", *chunk, env=git_guard.env(pin=git_store.pin(binding))).stdout.split()
        for relative, sha in zip(chunk, hashes, strict=True):
            mode = "100755" if (root / relative).stat().st_mode & 0o111 else "100644"
            records.append(f"{mode} {sha}\t{relative}\0")
    with tempfile.TemporaryDirectory(prefix="devroster-index-") as folder:
        env = dict(os.environ, GIT_INDEX_FILE=str(Path(folder) / "index"))
        subprocess.run(
            ["git", *git_guard.INTERNAL, "-C", str(root), "update-index", "-z", "--add", "--index-info"],
            input="".join(records).encode(errors="surrogateescape"),
            capture_output=True, check=True, timeout=120, env=env,
        )  # fmt: skip
        return R._git(root, "write-tree", env=env).stdout.strip()


def git(root, *args):
    env = {"PATH": os.environ.get("PATH", ""), "HOME": str(root.parent), "GIT_CONFIG_NOSYSTEM": "1",
           "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@example.invalid",
           "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@example.invalid"}  # fmt: skip
    return subprocess.run(["git", "-C", str(root), *args], check=True, capture_output=True, env=env)


NAMES = ["a.txt", "dir/b.py", "dir/sub/c.md", "-dash.txt", "sp ace.txt", "uni-é.txt", "uńi.txt",
         "deep/" * 6 + "leaf.txt", "x.crlf", "y.bin"]  # fmt: skip
POSIX_NAMES = ['"quoted.txt', "line\nbreak.txt", "ends\r", "tab\there.txt"]


def build(root: Path, seed: int) -> None:
    rng = random.Random(seed)
    root.mkdir(parents=True)
    git(root, "init", "-q")
    git(root, "config", "core.autocrlf", "true")
    (root / ".gitattributes").write_text("*.crlf text eol=crlf\n*.bin -text\n", encoding="utf-8")
    (root / ".gitignore").write_text("ignored/\n", encoding="utf-8")
    names = NAMES + (POSIX_NAMES if os.name != "nt" else [])
    for name in names:
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(bytes(rng.randrange(256) for _ in range(rng.randrange(0, 4000))) if name.endswith(".bin")
                         else ("line\r\n" * rng.randrange(1, 50)).encode())  # fmt: skip
        if os.name != "nt" and rng.random() < 0.4:
            path.chmod(0o755 if rng.random() < 0.5 else 0o600)
    (root / "ignored").mkdir()
    (root / "ignored" / "x").write_text("x", encoding="utf-8")
    git(root, "add", "-A")
    git(root, "commit", "-q", "-m", "base")
    # after the commit: deleted, replaced by a folder, untracked new, links (POSIX)
    (root / "a.txt").unlink()
    (root / "dir" / "b.py").unlink()
    (root / "dir" / "b.py").mkdir()
    (root / "new untracked.txt").write_text("n", encoding="utf-8")
    for index in range(rng.randrange(1, 300)):  # enough to cross chunk sizes when made small
        (root / "many" / f"f{index:04d}.txt").parent.mkdir(exist_ok=True)
        (root / "many" / f"f{index:04d}.txt").write_text(str(index), encoding="utf-8")
    if os.name != "nt":
        os.symlink("sp ace.txt", root / "link-in.txt")
        os.symlink("/etc/hosts", root / "link-out.txt")
        os.symlink("missing", root / "dangling.txt")


@pytest.mark.parametrize("seed", [1, 2, 3])
def test_the_tree_is_the_same_as_before(tmp_path, monkeypatch, seed):
    root = tmp_path / "w"
    build(root, seed)
    monkeypatch.setattr(R, "BLOB_CHUNK", 7)  # files read in many pieces
    binding = {"worktree": str(root)}
    assert R.worktree_tree(binding) == old_worktree_tree(binding)


def test_git_never_reads_the_worktree_paths_and_the_process_count_stays_small(tmp_path, monkeypatch):
    """T-156: no hash-object on the worktree's paths; a fixed number of git processes (listing,
    object format, batch check, fast-import, index, tree) whatever the number of files."""
    root = tmp_path / "w"
    build(root, 5)
    calls = []
    real_run = subprocess.run

    def counting(argv, *args, **kwargs):
        calls.append(argv)
        return real_run(argv, *args, **kwargs)

    monkeypatch.setattr(R.subprocess, "run", counting)
    R.worktree_tree({"worktree": str(root), "common_dir": str(root / ".git")})  # as prepare records it
    assert not [c for c in calls if "hash-object" in c], calls
    assert len(calls) <= 6 and any("fast-import" in c for c in calls), [c[5:6] for c in calls]


def outcome(implementation, binding):
    try:
        return ("ok", implementation(binding))
    except Exception as error:  # noqa: BLE001 — the kind and the text are what is compared
        return (type(error).__name__, str(error))


@pytest.mark.skipif(sys.platform == "win32", reason="chmod 000 does not hide a file on Windows")
@pytest.mark.parametrize("unreadable", [["sp ace.txt"], ['"quoted.txt', "sp ace.txt"], ["many/f0000.txt"]])
def test_an_unreadable_file_fails_as_before(tmp_path, unreadable):
    """A file that cannot be read fails the tree, as the old calls did (the error now comes from
    opening it here, not from git)."""
    if os.geteuid() == 0:
        pytest.skip("root reads anything")
    root = tmp_path / "w"
    build(root, 9)
    hidden = [root / name for name in unreadable]
    for path in hidden:
        path.chmod(0)
    binding = {"worktree": str(root)}
    try:
        new, old = outcome(R.worktree_tree, binding), outcome(old_worktree_tree, binding)
        assert new[0] != "ok" and old[0] != "ok", (new, old)
    finally:
        for path in hidden:
            path.chmod(0o644)


@pytest.mark.skipif(sys.platform == "win32", reason="symbolic links need extra rights on Windows")
def test_a_folder_swapped_for_a_link_after_the_listing_puts_nothing_outside_into_git(tmp_path, monkeypatch):
    """T-156: the listing names dir/b.txt; before it is read the folder becomes a link to a folder
    outside. Nothing of the outside file reaches the object store or the tree."""
    import hashlib
    import shutil

    root = tmp_path / "w"
    root.mkdir()
    git(root, "init", "-q")
    (root / "dir").mkdir()
    (root / "dir" / "b.txt").write_text("inside", encoding="utf-8")
    outside = tmp_path / "outside"
    outside.mkdir()
    secret = b"outside secret bytes"
    (outside / "b.txt").write_bytes(secret)
    listed = R._listed

    def list_then_swap(where, pinned):
        names = listed(where, pinned)
        shutil.rmtree(root / "dir")
        (root / "dir").symlink_to(outside, target_is_directory=True)
        return names

    monkeypatch.setattr(R, "_listed", list_then_swap)
    tree = R.worktree_tree({"worktree": str(root)})
    blob = hashlib.sha1(b"blob %d\0" % len(secret) + secret).hexdigest()
    assert subprocess.run(["git", "-C", str(root), "cat-file", "-e", blob], check=False, capture_output=True).returncode != 0
    listing = subprocess.run(["git", "-C", str(root), "ls-tree", "-r", tree], check=True, capture_output=True).stdout
    assert b"dir/b.txt" not in listing  # under a link: left out, as Git leaves it out


@pytest.mark.skipif(sys.platform == "win32", reason="symbolic links and FIFOs are POSIX here")
def test_odd_entries_give_the_same_tree_as_before(tmp_path):
    """T-156 plan review: a listed path under a folder replaced by a file, a FIFO and a replace
    ref for a blob the store lacks all give the old tree (the replace ref does not hide it)."""
    root = tmp_path / "w"
    build(root, 11)
    shutil = __import__("shutil")
    shutil.rmtree(root / "deep")
    (root / "deep").write_text("now a file", encoding="utf-8")  # deep/deep/... was listed
    os.mkfifo(root / "pipe")  # untracked and listed: never opened (it would block), left out
    (root / "fresh.txt").write_text("fresh content", encoding="utf-8")
    fresh = git(root, "hash-object", "fresh.txt").stdout.decode().strip()
    git(root, "update-ref", f"refs/replace/{fresh}", git(root, "rev-parse", "HEAD:sp ace.txt").stdout.decode().strip())
    binding = {"worktree": str(root)}
    assert R.worktree_tree(binding) == old_worktree_tree(binding)


def test_a_sha256_repository_gives_the_same_tree(tmp_path):
    root = tmp_path / "w"
    root.mkdir()
    git(root, "init", "-q", "--object-format=sha256")
    (root / "a.txt").write_text("a", encoding="utf-8")
    (root / "b.bin").write_bytes(bytes(range(256)) * 50)
    binding = {"worktree": str(root)}
    assert len(R.worktree_tree(binding)) == 64 and R.worktree_tree(binding) == old_worktree_tree(binding)


def test_a_file_changed_after_its_id_was_worked_out_still_gives_a_valid_tree(tmp_path, monkeypatch):
    """T-156 plan review: the bytes stored are the ones sent; the tree names that blob."""
    root = tmp_path / "w"
    root.mkdir()
    git(root, "init", "-q")
    (root / "a.txt").write_text("first", encoding="utf-8")
    (root / "b.txt").write_text("first", encoding="utf-8")  # same content: one blob for both
    blob = R._blob

    def hash_then_change(reader, relative, algorithm):
        found = blob(reader, relative, algorithm)
        if relative == "b.txt":
            (root / "a.txt").write_text("other", encoding="utf-8")  # same size, other bytes
        return found

    monkeypatch.setattr(R, "_blob", hash_then_change)
    tree = R.worktree_tree({"worktree": str(root)})
    shown = {line.split("\t")[1]: line.split()[2] for line in
             git(root, "ls-tree", tree).stdout.decode().splitlines()}  # fmt: skip
    assert git(root, "cat-file", "-p", shown["a.txt"]).stdout == b"other"
    assert git(root, "cat-file", "-p", shown["b.txt"]).stdout == b"first"


def test_a_file_still_being_written_never_stops_the_tree(tmp_path, monkeypatch):
    """T-156 review F1: a log appended to while it is read is cut at its opened size."""
    root = tmp_path / "w"
    root.mkdir()
    git(root, "init", "-q")
    log = root / "app.log"
    log.write_bytes(b"x" * 5000)
    monkeypatch.setattr(R, "BLOB_CHUNK", 1000)

    class Growing:
        def __init__(self, stream):
            self.stream = stream

        def read(self, size=-1):
            with open(log, "ab") as more:
                more.write(b"y" * 100)  # appended on every read, as a busy log
            return self.stream.read(size)

        def __enter__(self):
            return self

        def __exit__(self, *exception):
            self.stream.close()

    class Appending(R.safe_write.Reader):
        def open_regular(self, relative):
            found = super().open_regular(relative)
            return None if found is None else (Growing(found[0]), found[1])

    monkeypatch.setattr(R.safe_write, "Reader", Appending)
    tree = R.worktree_tree({"worktree": str(root)})
    blob = git(root, "ls-tree", tree, "app.log").stdout.decode().split()[2]
    assert int(git(root, "cat-file", "-s", blob).stdout) >= 5000  # stored, cut at an opened size


@pytest.mark.skipif(sys.platform == "win32", reason="chmod does not hide a folder on Windows")
@pytest.mark.parametrize("mode", [0, 0o111, 0o311, 0o600])
def test_a_folder_that_cannot_be_listed_or_entered_reads_as_before(tmp_path, mode):
    """T-156 review F3 / P2-3: a folder that cannot be searched hides what is in it, as
    Path.is_file said before; one that may be searched but not listed (x without r) is read as
    git reads it, so a change made in it is seen."""
    if os.geteuid() == 0:
        pytest.skip("root enters anything")
    root = tmp_path / "w"
    build(root, 13)
    for link in [p for p in root.rglob("*") if p.is_symlink()]:
        link.unlink()  # capture refuses any link; this test is about folder permissions
    folder = root / "dir" / "sub"
    inside = sorted(p.relative_to(root).as_posix() for p in folder.rglob("*") if p.is_file())
    assert inside
    binding = {"worktree": str(root)}
    searchable = bool(mode & 0o100)
    if searchable:
        expected = None  # read as before
    else:  # left out: the tree of the same folder without those files (Path.is_file raised
        aside = tmp_path / "aside"  # here before Python 3.14, so it cannot be the reference)
        folder.rename(aside)
        expected = old_worktree_tree(binding)
        aside.rename(folder)
    folder.chmod(mode)
    try:
        assert R.worktree_tree(binding) == (expected or old_worktree_tree(binding))
        before = R.capture({"w": binding})["w"]
        modes = R._modes(binding)
        folder.chmod(0o755)
        (root / inside[0]).write_bytes(b"changed by a role")
        folder.chmod(mode)
        after = R.capture({"w": binding})["w"]
    finally:
        folder.chmod(0o755)
    assert all((before[p] is not None) == searchable for p in inside)
    assert all((p in modes) == searchable for p in inside)
    assert (before[inside[0]] != after[inside[0]]) == searchable


@pytest.mark.skipif(sys.platform == "win32", reason="symbolic links need extra rights on Windows")
@pytest.mark.parametrize("swap", ["file", "folder"])
def test_nothing_outside_is_stored_when_swapped_after_the_store_was_checked(tmp_path, monkeypatch, swap):
    """T-156 review P2-1: the second read (the bytes fast-import stores) never follows a link put
    there after the hashes were taken and the object store checked."""
    import hashlib
    import shutil

    root = tmp_path / "w"
    root.mkdir()
    git(root, "init", "-q")
    (root / "dir").mkdir()
    (root / "dir" / "b.txt").write_bytes(b"inside!")
    outside = tmp_path / "outside"
    outside.mkdir()
    secret = b"secret!"  # the same size as the inside file
    (outside / "b.txt").write_bytes(secret)
    real_run = subprocess.run
    swapped = []

    def run_then_swap(argv, *args, **kwargs):
        done = real_run(argv, *args, **kwargs)
        if "--batch-check" in argv and not swapped:
            if swap == "file":
                (root / "dir" / "b.txt").unlink()
                (root / "dir" / "b.txt").symlink_to(outside / "b.txt")
            else:
                shutil.rmtree(root / "dir")
                (root / "dir").symlink_to(outside, target_is_directory=True)
            swapped.append(argv)
        return done

    monkeypatch.setattr(R.subprocess, "run", run_then_swap)
    tree = R.worktree_tree({"worktree": str(root)})
    monkeypatch.setattr(R.subprocess, "run", real_run)
    blob = hashlib.sha1(b"blob %d\0" % len(secret) + secret).hexdigest()
    assert swapped
    assert subprocess.run(["git", "-C", str(root), "cat-file", "-e", blob], check=False, capture_output=True).returncode != 0
    listing = git(root, "ls-tree", "-r", tree).stdout
    assert b"dir/b.txt" not in listing  # gone or under a link by the time it was stored: left out

