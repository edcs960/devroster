"""T-63 stage 2: the review screen's safe-anything comparison — what this task's change brought."""

import json
import subprocess
import time
from pathlib import Path

import pytest

from agent_dev.adapters import review_scan, security_scan
from agent_dev.domain import scan_compare as C


def finding(path, line, rule="secret.github-token", severity="critical"):
    return {"rule": rule, "family": "secret", "severity": severity, "cwe": "", "path": path, "line": line}


def same(text):
    return lambda side, path, line: text.get((side, path, line), f"{side}:{path}:{line}")


# ---- V1–V3: the comparison itself ----------------------------------------------------------


def test_a_moved_line_is_existing_and_a_new_one_on_an_added_line_is_new():
    base = [finding("a.py", 3)]
    work = [finding("a.py", 5), finding("a.py", 9)]
    keys = same({("base", "a.py", 3): "K", ("work", "a.py", 5): "K"})
    items = C.compare(base, work, C.Changes(added={"a.py": {9}, "b.py": {1}}), keys)
    assert [(i["class"], i["line"]) for i in items] == [("신규", 9), ("기존", 5)]  # a token rule: the line is all
    far = C.compare(base, [finding("a.py", 5), finding("a.py", 30)], C.Changes(added={"a.py": {30}}),
                    same({("base", "a.py", 3): "K", ("work", "a.py", 5): "K"}))  # fmt: skip
    assert [(i["class"], i["line"]) for i in far] == [("신규", 30), ("기존", 5)]


def test_renames_are_followed_and_duplicates_are_paired_one_by_one():
    base = [finding("old.py", 1), finding("old.py", 20)]
    work = [finding("new.py", 1)]
    keys = same({("base", "old.py", 1): "K", ("base", "old.py", 20): "K", ("work", "new.py", 1): "K"})
    changes = C.Changes(renames={"old.py": "new.py"}, deleted={"old.py": {20}})
    items = C.compare(base, work, changes, keys)
    assert C.counts(items) == {"신규": 0, "해소": 1, "비교 확인 필요": 0, "기존": 1}


def test_a_finding_that_cannot_be_explained_is_never_guessed():
    base, work = [finding("a.py", 1)], [finding("a.py", 7)]
    items = C.compare(base, work, C.Changes(), same({}))  # no diff line explains either
    assert C.counts(items)["비교 확인 필요"] == 2
    untrusted = C.compare([finding("a.py", 1)], [finding("b.py", 2)],
                          C.Changes(added={"b.py": {2}}, deleted={"a.py": {1}}), same({}), trusted=False)  # fmt: skip
    assert C.counts(untrusted) == {"신규": 0, "해소": 0, "비교 확인 필요": 2, "기존": 0}


def test_the_diff_parser_reads_renames_new_deleted_and_lines():
    patch = (b"diff --git a/old.py b/new.py\nsimilarity index 90%\nrename from old.py\nrename to new.py\n"
             b"--- a/old.py\n+++ b/new.py\n@@ -2,0 +3,2 @@\n+x\n+y\n"
             b"diff --git a/gone.py b/gone.py\ndeleted file mode 100644\n--- a/gone.py\n+++ /dev/null\n@@ -1,3 +0,0 @@\n-a\n-b\n-c\n"
             b"diff --git a/born.py b/born.py\nnew file mode 100644\n--- /dev/null\n+++ b/born.py\n@@ -0,0 +1 @@\n+z\n")  # fmt: skip
    status = b"R090\0old.py\0new.py\0D\0gone.py\0A\0born.py\0"
    changes = C.parse_diff(patch, C.parse_name_status(status))
    assert changes.renames == {"old.py": "new.py"} and changes.added["new.py"] == {3, 4}
    assert changes.deleted_files == {"gone.py"} and changes.deleted["gone.py"] == {1, 2, 3}
    assert changes.new_files == {"born.py"} and "old.py" not in changes.deleted


def test_a_copied_old_line_on_an_added_line_is_still_new():
    base = [finding("a.py", 1)]
    work = [finding("a.py", 1), finding("a.py", 40)]  # line 1 untouched, line 40 a pasted copy of it
    keys = same({("base", "a.py", 1): "K", ("work", "a.py", 1): "K", ("work", "a.py", 40): "K"})
    items = C.compare(base, work, C.Changes(added={"a.py": {40}}), keys)
    assert [(i["class"], i["line"]) for i in items] == [("신규", 40), ("기존", 1)]


def test_a_kept_first_line_with_added_lines_below_is_not_called_existing():
    base, work = [finding("k.pem", 1, "secret.private-key")], [finding("k.pem", 1, "secret.private-key")]
    keys = same({("base", "k.pem", 1): "K", ("work", "k.pem", 1): "K"})
    items = C.compare(base, work, C.Changes(added={"k.pem": {3}}, deleted={"k.pem": {3}}), keys)
    assert C.counts(items)["비교 확인 필요"] == 1 and C.counts(items)["기존"] == 0


def test_a_file_moved_without_a_seen_rename_is_one_unsure_finding_never_existing():
    for rule in ("secret.github-token", "secret.private-key"):  # another key shares the BEGIN line
        base, work = [finding("old/a.py", 2, rule)], [finding("new/a.py", 2, rule)]
        keys = same({("base", "old/a.py", 2): "K", ("work", "new/a.py", 2): "K"})
        changes = C.Changes(new_files={"new/a.py"}, deleted_files={"old/a.py"})
        assert C.counts(C.compare(base, work, changes, keys)) == {"신규": 0, "해소": 0, "비교 확인 필요": 1, "기존": 0}


def test_a_moved_line_and_a_change_next_to_a_kept_line_are_not_called_existing():
    base, work = [finding("a.py", 3, "secret.private-key")], [finding("a.py", 50, "secret.private-key")]
    keys = same({("base", "a.py", 3): "K", ("work", "a.py", 50): "K"})
    moved = C.compare(base, work, C.Changes(added={"a.py": {50}}, deleted={"a.py": {3}}), keys)
    assert C.counts(moved) == {"신규": 0, "해소": 0, "비교 확인 필요": 1, "기존": 0}  # a block moved: body unknown
    base, work = [finding("m.json", 20, "agent.mcp-plaintext-secret")], [finding("m.json", 20, "agent.mcp-plaintext-secret")]
    keys = same({("base", "m.json", 20): "K", ("work", "m.json", 20): "K"})
    for changes in (C.Changes(added={"m.json": {21}}, deleted={"m.json": {21}}),  # the value on the next line
                    C.Changes(added={"m.json": {15}}, deleted={"m.json": {15}}),  # an argument above
                    C.Changes(added={"m.json": {400}}, deleted={"m.json": {400}}),  # pushed far away by blank lines
                    C.Changes(deleted={"m.json": {25}})):  # a base line removed, nothing added  # fmt: skip
        assert C.counts(C.compare(base, work, changes, keys))["비교 확인 필요"] == 1
    other = C.Changes(added={"other.json": {21}})  # another file changed: this one is still existing
    assert C.counts(C.compare(base, work, other, keys))["기존"] == 1
    assert {"secret.private-key", "secret.hardcoded-password", "agent.mcp-plaintext-secret"}.isdisjoint(C.LINE_RULES)


def test_content_lines_that_look_like_headers_are_counted_as_content():
    patch = (b"diff --git a/a.py b/a.py\n--- a/a.py\n+++ b/a.py\n@@ -2,2 +2,3 @@\n"
             b"--- b/x\n-- y\n+++ a/z\n++ w\n+v\n@@ -10 +11 @@\n-m\n+k\n"
             b'diff --git "a/sp ace.py" "b/sp ace.py"\n--- "a/sp ace.py"\t\n+++ "b/sp ace.py"\t\n@@ -0,0 +1 @@\n+q\n'
             b'diff --git "a/\\303\\251.py" "b/\\303\\251.py"\n--- "a/\\303\\251.py"\n+++ "b/\\303\\251.py"\n@@ -1 +1 @@\n-o\n+n\n')  # fmt: skip
    changes = C.parse_diff(patch)
    assert changes.added == {"a.py": {2, 3, 4, 11}, "sp ace.py": {1}, "\u00e9.py": {1}}
    assert changes.deleted == {"a.py": {2, 3, 10}, "\u00e9.py": {1}}


# ---- V4–V6: a real git repository, a fake scanner ------------------------------------------


def git(root, *args):
    return subprocess.run(["git", "-C", str(root), *args], check=True, capture_output=True, text=True).stdout.strip()


@pytest.fixture
def repo(tmp_path):
    root = tmp_path / "repo"
    root.mkdir()
    git(root, "init", "-q")
    git(root, "config", "user.name", "T")
    git(root, "config", "user.email", "t@example.test")
    (root / "src").mkdir()
    (root / "src/old.py").write_text("A = 1\nTOKEN_OLD\n", encoding="utf-8")
    (root / "src/keep.py").write_text("x\n" * 15 + "TOKEN_KEEP\n", encoding="utf-8")
    git(root, "add", "-A")
    git(root, "commit", "-qm", "base")
    base = git(root, "rev-parse", "HEAD")
    (root / "src/keep.py").write_text("moved down\n" + "x\n" * 15 + "TOKEN_KEEP\n", encoding="utf-8")  # other line
    (root / "src/old.py").write_text("A = 1\n", encoding="utf-8")  # the old finding removed
    git(root, "commit", "-qam", "work")
    (root / "src/new.py").write_text("TOKEN_NEW\n", encoding="utf-8")  # untracked
    return root, {"base_commit": base, "worktree": str(root)}


def fake_scanner(monkeypatch, seen=None):
    """Findings for every line holding TOKEN_ in the staged copy, like a scanner would."""

    def run(staged, home, **kwargs):
        if seen is not None:
            seen.append(sorted(staged.mapping))
        findings = []
        for copy, shown in staged.mapping.items():
            for number, line in enumerate((staged.root / copy).read_bytes().split(b"\n"), 1):
                if b"TOKEN_" in line:
                    findings.append(finding(shown, number))
        return {"state": "완료", "findings": findings, "files": len(staged.mapping), "reason": "", "excluded": {},
                "note": security_scan.NOTE, "isolated": True, "tool": "safe-anything 1.1.0"}  # fmt: skip

    monkeypatch.setattr(security_scan, "run", run)


def test_a_module_scan_classifies_new_kept_and_resolved_findings(repo, monkeypatch):
    root, binding = repo
    fake_scanner(monkeypatch)
    head_before, status_before = git(root, "rev-parse", "HEAD"), git(root, "status", "--porcelain")
    stages = {"src/keep.py": {"committed"}, "src/old.py": {"committed"}, "src/new.py": {"untracked"}}
    result = review_scan.scan_module(root, binding, ["src"], stages)
    classes = {(i["class"], i["path"], i["stage"]) for i in result["items"]}
    assert result["state"] == "완료"
    assert classes == {("기존", "src/keep.py", "커밋됨·미병합"), ("해소", "src/old.py", "커밋됨·미병합"),
                       ("신규", "src/new.py", "미커밋")}  # fmt: skip
    assert git(root, "rev-parse", "HEAD") == head_before and git(root, "status", "--porcelain") == status_before
    dumped = json.dumps(result, ensure_ascii=False)
    assert "TOKEN_" not in dumped and "moved down" not in dumped  # no line text leaves


def test_an_untrusted_comparison_says_so(repo, monkeypatch):
    root, binding = repo
    fake_scanner(monkeypatch)
    (root / "src/.gitignore").write_text("*.log\n", encoding="utf-8")  # what is scanned changed shape
    result = review_scan.scan_module(root, binding, ["src"], {})
    assert result["state"] == "비교 확인 필요" and result["counts"]["신규"] == 0 and result["counts"]["해소"] == 0
    assert review_scan.scan_module(root, {"worktree": str(root)}, ["src"], {})["state"] == "비교 확인 필요"


def test_a_scan_that_breaks_is_a_failure_on_the_screen(repo, monkeypatch):
    root, binding = repo
    monkeypatch.setattr(security_scan, "run", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("odd")))
    assert review_scan.scan_module(root, binding, ["src"], {})["state"] == "실패"


class Context:
    task_id = "T"

    def __init__(self, root, binding):
        self.bindings = {"source": binding}
        self.pins = {"source": None}  # a plain checkout: git finds its Git folder itself
        self._root, self._binding = Path(root), binding

    def binding(self, module):
        return self._root, self._binding, ["src"]


def wait(workspace, task, timeout=30):
    deadline = time.monotonic() + timeout
    while review_scan.status(workspace, task)["state"] == "running":
        assert time.monotonic() < deadline
        time.sleep(0.05)
    return review_scan.status(workspace, task)


def test_the_background_scan_is_reused_for_the_same_content_and_redone_after_a_change(repo, monkeypatch, tmp_path):
    from agent_dev.adapters import development_review

    root, binding = repo
    seen = []
    fake_scanner(monkeypatch, seen)
    monkeypatch.setattr(development_review, "collect", lambda context: {"modules": []})
    workspace = str(tmp_path / "W")
    assert review_scan.status(workspace, "T") == {"state": "idle"}
    review_scan.start(Context(root, binding), workspace)
    first = wait(workspace, "T")
    assert first["modules"]["source"]["state"] == "완료" and len(seen) == 2  # the base and the work copy
    review_scan.start(Context(root, binding), workspace)
    wait(workspace, "T")
    assert len(seen) == 2  # the same content: the stored result
    (root / "src/new.py").write_text("TOKEN_NEW\nTOKEN_MORE\n", encoding="utf-8")
    review_scan.start(Context(root, binding), workspace)
    again = wait(workspace, "T")
    assert len(seen) == 4 and again["modules"]["source"]["counts"]["신규"] == 2


def test_the_review_server_serves_the_scan(monkeypatch):
    from agent_dev.ui.review_server import ReviewWeb

    assert "/api/review/security-scan" in ReviewWeb.get_routes and "/api/review/security-scan-start" in ReviewWeb.post_routes


@pytest.mark.skipif(not hasattr(__import__("os"), "mkfifo"), reason="no FIFO here")
def test_the_work_key_never_asks_a_project_scanner_and_reads_no_fifo(repo, monkeypatch):
    import os

    root, binding = repo
    asked = []
    monkeypatch.setattr(security_scan, "current_tool", lambda forbidden=(): asked.append(tuple(forbidden)) or "t")
    (root / "src/keep.py").unlink()
    os.mkfifo(root / "src/keep.py")  # a tracked file turned into a FIFO: listed, never opened (it would block)
    (root / "outside").mkdir()
    (root / "outside/big").write_bytes(b"x")
    (root / "src/link").symlink_to(root / "outside", target_is_directory=True)
    key = review_scan._work_key(root, binding["base_commit"], ["src", "tests"], {})  # tests: not in base or work
    assert key and asked and any(Path(p) == root for p in asked[0])


def test_a_scope_path_missing_from_the_base_and_an_uncommitted_move(repo, monkeypatch):
    root, binding = repo
    fake_scanner(monkeypatch)
    (root / "lib").mkdir()
    (root / "src/keep.py").rename(root / "lib/keep.py")  # moved, not committed: still the same finding
    result = review_scan.scan_module(root, binding, ["src", "lib"], {})
    classes = {(i["class"], i["path"]) for i in result["items"]}
    assert result["state"] == "완료", result
    assert ("비교 확인 필요", "lib/keep.py") in classes  # one finding, neither new nor resolved
    assert not any(p.endswith("keep.py") and c in ("신규", "해소") for c, p in classes)


def test_a_failed_work_side_is_shown_as_a_failure_and_not_stored(repo, monkeypatch, tmp_path):
    from agent_dev.adapters import development_review

    root, binding = repo
    calls = []

    def run(staged, home, **kwargs):
        calls.append(1)
        if len(calls) % 2 == 0:
            return security_scan.failed_result("odd")
        return {"state": "완료", "findings": [], "files": 0, "reason": "", "excluded": {}, "note": security_scan.NOTE,
                "isolated": True, "tool": "safe-anything 1.1.0"}  # fmt: skip

    monkeypatch.setattr(security_scan, "run", run)
    monkeypatch.setattr(security_scan, "current_tool", lambda forbidden=(): "safe-anything 1.1.0")
    monkeypatch.setattr(development_review, "collect", lambda context: {"modules": []})
    workspace = str(tmp_path / "W")
    review_scan.start(Context(root, binding), workspace)
    assert wait(workspace, "T")["modules"]["source"]["state"] == "실패"
    key = review_scan._work_key(root, binding["base_commit"], ["src"], {})
    assert security_scan.latest(workspace, "review", f"{workspace}:T:source", key) is None  # never stored
    review_scan.start(Context(root, binding), workspace)
    wait(workspace, "T")
    assert len(calls) == 4  # scanned again: a failure is never reused


def test_a_second_start_while_running_does_not_start_another(repo, monkeypatch, tmp_path):
    import threading

    from agent_dev.adapters import development_review

    root, binding = repo
    gate, calls = threading.Event(), []

    def run(staged, home, **kwargs):
        calls.append(1)
        gate.wait(10)
        return {"state": "완료", "findings": [], "files": 0, "reason": "", "excluded": {}, "note": security_scan.NOTE,
                "isolated": True, "tool": "safe-anything 1.1.0"}  # fmt: skip

    monkeypatch.setattr(security_scan, "run", run)
    monkeypatch.setattr(security_scan, "current_tool", lambda forbidden=(): "safe-anything 1.1.0")
    monkeypatch.setattr(development_review, "collect", lambda context: {"modules": []})
    workspace = str(tmp_path / "W")
    assert review_scan.start(Context(root, binding), workspace) == {"state": "running"}
    assert review_scan.start(Context(root, binding), workspace) == {"state": "running"}
    gate.set()
    wait(workspace, "T")
    assert len(calls) == 2  # one base and one work scan: the second start joined the first


def test_a_broken_collect_leaves_no_running_job(monkeypatch, tmp_path):
    from agent_dev.adapters import development_review

    monkeypatch.setattr(development_review, "collect", lambda context: (_ for _ in ()).throw(RuntimeError("x")))
    workspace = str(tmp_path / "W")
    with pytest.raises(RuntimeError):
        review_scan.start(Context(tmp_path, {}), workspace)
    assert review_scan.status(workspace, "T") == {"state": "idle"}


def test_the_scan_never_rewrites_the_index_and_reads_base_blobs_in_batches(repo, monkeypatch):
    import os

    from agent_dev.adapters import scan_staging

    root, binding = repo
    seen = []
    fake_scanner(monkeypatch, seen)
    keep = root / "src/keep.py"
    time.sleep(1.1)  # past git's racy window, so a stat change alone would make git refresh the index
    os.utime(keep, (time.time() - 1000, time.time() - 1000))  # stat changed, content not
    index = (root / ".git/index").read_bytes()
    monkeypatch.setattr(review_scan, "BATCH", 1)
    real, shown = review_scan._git, []
    monkeypatch.setattr(review_scan, "_git", lambda root, args, limit, pin=None: (shown.append(args) if args[0] == "show" else None)
                        or real(root, args, limit, pin))  # fmt: skip
    monkeypatch.setattr(scan_staging, "FILE_LIMIT", 20)  # old.py (6 bytes at HEAD) fits, keep.py does not
    head = dict(binding, base_commit=git(root, "rev-parse", "HEAD"))  # keep.py same as the base: git would refresh
    result = review_scan.scan_module(root, head, ["src"], {})
    assert (root / ".git/index").read_bytes() == index
    assert "orig/src/old.py" in seen[0] and "orig/src/keep.py" not in seen[0]  # sized out before reading
    assert len(shown) == 1  # only old.py was read from git: keep.py was skipped by its listed size
    assert result["state"] in ("완료", "비교 확인 필요")


def test_an_older_job_never_overwrites_a_newer_one(tmp_path):
    workspace = str(tmp_path / "W")
    review_scan._jobs[f"{workspace}:T"] = {"state": "running", "result": None, "started": time.time(), "token": "new"}
    review_scan._run(f"{workspace}:T", "old", workspace, {})
    assert review_scan.status(workspace, "T") == {"state": "running", "modules": {}}
    review_scan._jobs.pop(f"{workspace}:T")
