"""T-157: what the review screen and the drift check read from a worktree never comes through a
folder swapped for a link after the private-path check, and a FIFO put there never hangs them."""

import os
import shutil
import subprocess
import sys
import threading

import pytest

from agent_dev.adapters import development_review as R
from agent_dev.adapters import drift_check

pytestmark = pytest.mark.skipif(sys.platform == "win32", reason="symbolic links and FIFOs are POSIX")

SECRET = "OUTSIDE-SECRET-t157"


def git(root, *args):
    return subprocess.run(["git", "-C", str(root), *args], check=True, capture_output=True, text=True).stdout.strip()


class Context:
    secrets = ()

    def __init__(self, root, base):
        self.root, self.base = root, base
        self.bindings = {"m": {}}
        self.pins = {"m": None}  # a plain checkout: git finds its Git folder itself

    def binding(self, module):
        return self.root, {"base_commit": self.base}, ["src"]

    def public(self, text):
        return text


@pytest.fixture
def repo(tmp_path):
    root = (tmp_path / "w").resolve()
    (root / "src").mkdir(parents=True)
    git(root, "init", "-q")
    (root / "src" / "pyproject.toml").write_text("[tool.inside]\nx = 1\n", encoding="utf-8")
    git(root, "add", "-A")
    git(root, "-c", "user.name=T", "-c", "user.email=t@example.test", "commit", "-qm", "base")
    base = git(root, "rev-parse", "HEAD")
    (root / "src" / "pyproject.toml").write_text("[tool.inside]\nx = 2\n", encoding="utf-8")
    (root / "src" / "new.txt").write_text("inside\n", encoding="utf-8")
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "new.txt").write_text(SECRET + "\n", encoding="utf-8")
    (outside / "pyproject.toml").write_text(f"[{SECRET}]\nx = 3\n", encoding="utf-8")
    return root, base, outside


def swap_for_link(root, outside):
    shutil.move(str(root / "src"), str(root.parent / "src-aside"))
    (root / "src").symlink_to(outside, target_is_directory=True)


def test_a_folder_swapped_after_the_private_check_puts_nothing_outside_into_the_drift_diff(repo, monkeypatch):
    root, base, outside = repo
    checked, real = [], R._private

    def private_then_swap(where, path):
        answer = real(where, path)
        if path == "src/new.txt" and not checked:
            checked.append(path)
            swap_for_link(root, outside)
        return answer

    monkeypatch.setattr(R, "_private", private_then_swap)
    diff, files, truncated = drift_check.diff_text(Context(root, base))
    assert checked  # the swap happened between the check and the read
    assert SECRET not in diff
    assert "src/new.txt" in files and truncated  # not read: the review is marked incomplete


def test_reading_the_final_state_never_goes_through_a_folder_link(repo):
    """weakening_signals reads the untracked file (_final_patch) and the new pyproject.toml
    (_sections) after its own check; a link there by then is not gone through."""
    root, base, outside = repo
    swap_for_link(root, outside)
    patch, incomplete, _read = R._final_patch(root, base, "U", "src/new.txt", None, 10_000)
    assert SECRET.encode() not in patch and incomplete
    sections, _used, whole = R._sections(root, base, "M", "src/pyproject.toml", None, 10_000)
    assert SECRET not in sections.values() and not whole
    assert ("old", 1) in sections  # the committed side is still read from Git


def test_a_fifo_put_after_the_listing_never_hangs_the_review(repo, monkeypatch):
    root, base, _outside = repo
    fifo = root / "src" / "new.txt"
    real = R._private

    def private_then_fifo(where, path):
        answer = real(where, path)
        if path == "src/new.txt" and not fifo.is_fifo():
            fifo.unlink()
            os.mkfifo(fifo)
        return answer

    monkeypatch.setattr(R, "_private", private_then_fifo)
    result = {}
    worker = threading.Thread(target=lambda: result.update(R.collect(Context(root, base))), daemon=True)
    worker.start()
    worker.join(10)
    try:
        assert not worker.is_alive(), "the review waited on a FIFO"
    finally:
        if worker.is_alive():  # let a hung read go
            os.close(os.open(fifo, os.O_WRONLY | os.O_NONBLOCK))
            worker.join(5)
    entry = [f for m in result["modules"] for f in m["files"] if f["path"] == "src/new.txt"]
    assert entry and entry[0]["truncated"] and not result["complete"]


def test_a_regular_untracked_file_still_shows_as_added(repo):
    root, base, _outside = repo
    diff, _files, truncated = drift_check.diff_text(Context(root, base))
    assert "+inside" in diff and not truncated
    assert R._final_patch(root, base, "U", "src/new.txt", None, 10_000)[0].endswith(b"+inside\n")


def test_the_security_scan_reads_no_file_through_a_folder_swapped_after_its_check(repo, monkeypatch):
    from agent_dev.adapters import review_scan

    root, _base, outside = repo
    checked, real = [], review_scan._through_link

    def check_then_swap(where, name):
        answer = real(where, name)
        if name == "src/new.txt" and not checked:
            checked.append(name)
            swap_for_link(root, outside)
        return answer

    monkeypatch.setattr(review_scan, "_through_link", check_then_swap)
    data, reason = review_scan._read_work(root, "src/new.txt")
    assert checked and data is None and reason == "링크"


def test_the_reason_is_named_without_following_a_folder_swapped_after_the_open(repo, monkeypatch):
    """T-157 review P3-4: naming why a file was skipped must not follow a folder link either."""
    from agent_dev.adapters import review_scan, safe_write

    root, _base, outside = repo

    def none_then_swap(base, name):
        swap_for_link(root, outside)  # the open said "not a regular file", then the folder is swapped

    monkeypatch.setattr(safe_write, "open_regular", none_then_swap)
    data, reason = review_scan._read_work(root, "src/new.txt")
    assert data is None and reason == "링크"


@pytest.mark.parametrize("kind", ["fifo", "link", "gone", "large", "regular"])
def test_the_security_scan_names_why_a_work_file_was_not_read_as_before(repo, monkeypatch, kind):
    from agent_dev.adapters import review_scan, scan_staging

    root, _base, outside = repo
    target = root / "src" / "new.txt"
    expected = {"fifo": "일반 파일 아님", "link": "링크", "gone": "", "large": "큰 파일", "regular": ""}[kind]
    if kind == "fifo":
        target.unlink()
        os.mkfifo(target)
    elif kind == "link":
        target.unlink()
        target.symlink_to(outside / "new.txt")
    elif kind == "gone":
        target.unlink()
    elif kind == "large":
        monkeypatch.setattr(scan_staging, "FILE_LIMIT", 3)
    data, reason = review_scan._read_work(root, "src/new.txt")
    assert reason == expected
    assert (data == b"inside\n") if kind == "regular" else data is None


def test_a_fifo_in_place_of_the_pytest_report_is_never_waited_on(tmp_path):
    from agent_dev.adapters import pytest_attestation

    report = tmp_path / "report.json"
    os.mkfifo(report)
    result = []
    worker = threading.Thread(target=lambda: result.append(pytest_attestation._read(report, "n", 0, tmp_path, [])),
                              daemon=True)  # fmt: skip
    worker.start()
    worker.join(10)
    try:
        assert not worker.is_alive(), "the attestation waited on a FIFO"
    finally:
        if worker.is_alive():
            os.close(os.open(report, os.O_WRONLY | os.O_NONBLOCK))
            worker.join(5)
    assert result == [None]
