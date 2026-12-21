"""Running a task again puts back what an earlier attempt changed outside its role's scope."""

import json
import os
import stat
import subprocess
import sys
from pathlib import Path

import pytest
from test_budget_pause import runtime_with

from agent_dev.adapters import git_store
from agent_dev.adapters.role_execution import (
    capture,
    load_baseline,
    refused_changes,
    restore_paths,
    save_baseline,
)
from agent_dev.domain.contracts import PhaseResult
from agent_dev.domain.role_policy import policy

PASS = '```json\n{"handoff_status":"pass","summary":"done"}\n```'
POLICY = {"estimated_budget": 100.0, "price_book": []}
PHASES = [{"id": "developer", "capabilities": ["code.write"]}, {"id": "reviewer", "capabilities": ["code.read"]}]
GRAPH = {
    "schema_version": 1,
    "id": "dev-review",
    "name": "Develop and review",
    "nodes": [
        {"id": "developer", "kind": "role", "role_id": "developer"},
        {"id": "reviewer", "kind": "role", "role_id": "reviewer"},
        {"id": "verify", "kind": "verification", "gate_ids": ["unit"]},
    ],
    "edges": [{"from": "developer", "to": "reviewer"}, {"from": "reviewer", "to": "verify"}],
}
BOTH = pytest.mark.parametrize("graph", [None, GRAPH], ids=["phases", "workflow-graph"])


class Runner:
    """``writes``: {phase: [{file: text} per call]}; a call past the list writes nothing."""

    def __init__(self, writes, forget_baseline=False):
        self.writes, self.forget_baseline, self.calls = writes, forget_baseline, []

    def execute(self, request):
        self.calls.append(request.phase_id)
        root = Path(json.loads(request.context)["repositories"]["source"]["worktree"])
        if self.forget_baseline:
            for baseline in (root.parent / ".attempts").glob("*.json"):
                baseline.unlink()
        planned = self.writes.get(request.phase_id, [])
        turn = self.calls.count(request.phase_id) - 1
        for name, text in (planned[turn] if turn < len(planned) else {}).items():
            (root / name).write_text(text, encoding="utf-8")
        return PhaseResult(PASS, provider="codex_cli")


def worktree(runtime):
    return Path(runtime.store.snapshot("T")["resolved"]["repositories"]["source"]["worktree"])


def events(runtime, prefix="RefusedChanges"):
    rows = runtime.store.db.rows("SELECT kind,payload_json FROM events WHERE aggregate_id='T' ORDER BY version")
    return [(r["kind"], json.loads(r["payload_json"])) for r in rows if r["kind"].startswith(prefix)]


def copies(runtime, name):
    return [p.read_text(encoding="utf-8") for p in (worktree(runtime).parent / ".attempts").glob(f"*-refused/source/{name}")]


@BOTH
def test_resume_puts_the_out_of_scope_file_back_and_keeps_allowed_work(tmp_path, graph):
    runtime = runtime_with(tmp_path, POLICY, graph, PHASES)
    runner = Runner({"developer": [{"source.txt": "developer work", "package.json": "{}"}]})
    blocked = runtime.execute("T", "run-1", runner=runner)
    assert blocked["state"] == "blocked" and blocked["error"] == "POLICY_VIOLATION"
    assert "밖의 파일을 바꿨습니다: package.json." in blocked["reason"]
    assert "이어서 실행하면 위 변경을 작업 폴더의 .attempts에 복사해 두고 되돌린 뒤" in blocked["reason"]
    assert "작업 폴더에서 그 변경을 되돌린 뒤" not in blocked["reason"]  # Nothing for the user to undo.
    folder = worktree(runtime)
    # Until the user runs it again the change stays where it can be inspected.
    assert (folder / "package.json").is_file()
    assert [kind for kind, _ in events(runtime)] == ["RefusedChangesHeld"]

    resumed = runtime.execute("T", "run-2", runner=runner)
    assert resumed["state"] != "blocked"
    assert not (folder / "package.json").exists()
    assert copies(runtime, "package.json") == ["{}"]
    assert (folder / "source.txt").read_text(encoding="utf-8") == "developer work"
    kind, payload = events(runtime)[-1]
    assert kind == "RefusedChangesDiscarded" and payload["paths"] == {"source": ["package.json"]}
    assert payload["node_id"] == "developer" and Path(payload["backup"]).is_dir()
    assert runner.calls.count("developer") == 2  # The step ran again from the restored state.


@BOTH
def test_read_only_role_edit_goes_back_to_the_earlier_roles_work(tmp_path, graph):
    runtime = runtime_with(tmp_path, POLICY, graph, PHASES)
    runner = Runner({"developer": [{"source.txt": "developer work"}], "reviewer": [{"source.txt": "reviewer edit"}]})
    blocked = runtime.execute("T", "run-1", runner=runner)
    assert blocked["state"] == "blocked"
    assert "파일을 직접 바꿀 수 없는 역할이 파일을 바꿨습니다: source.txt." in blocked["reason"]
    resumed = runtime.execute("T", "run-2", runner=runner)
    assert resumed["state"] != "blocked"
    # Not back to the commit: the developer's uncommitted work is where the reviewer started.
    assert (worktree(runtime) / "source.txt").read_text(encoding="utf-8") == "developer work"
    assert copies(runtime, "source.txt") == ["reviewer edit"]


@BOTH
def test_a_file_the_user_already_put_back_is_left_alone(tmp_path, graph):
    runtime = runtime_with(tmp_path, POLICY, graph, PHASES)
    runner = Runner({"developer": [{"package.json": "{}"}]})
    assert runtime.execute("T", "run-1", runner=runner)["state"] == "blocked"
    (worktree(runtime) / "package.json").unlink()
    assert runtime.execute("T", "run-2", runner=runner)["state"] != "blocked"
    assert [kind for kind, _ in events(runtime)] == ["RefusedChangesHeld", "RefusedChangesNone"]
    assert copies(runtime, "package.json") == []


@BOTH
def test_doing_it_again_stops_again_and_each_time_is_put_back_once(tmp_path, graph):
    runtime = runtime_with(tmp_path, POLICY, graph, PHASES)
    runner = Runner({"developer": [{"package.json": "first"}, {"package.json": "second"}]})
    assert runtime.execute("T", "run-1", runner=runner)["state"] == "blocked"
    again = runtime.execute("T", "run-2", runner=runner)
    assert again["state"] == "blocked" and "package.json" in again["reason"]
    assert (worktree(runtime) / "package.json").read_text(encoding="utf-8") == "second"
    assert runtime.execute("T", "run-3", runner=runner)["state"] != "blocked"
    assert not (worktree(runtime) / "package.json").exists()
    assert [kind for kind, _ in events(runtime)] == [
        "RefusedChangesHeld",
        "RefusedChangesDiscarded",
        "RefusedChangesHeld",
        "RefusedChangesDiscarded",
    ]
    assert sorted(copies(runtime, "package.json")) == ["first", "second"]


@BOTH
def test_without_a_baseline_the_task_stays_stopped_until_the_file_is_put_back(tmp_path, graph):
    runtime = runtime_with(tmp_path, POLICY, graph, PHASES)
    runner = Runner({"developer": [{"package.json": "{}"}]}, forget_baseline=True)
    blocked = runtime.execute("T", "run-1", runner=runner)
    # Nothing to restore from: the message asks the user, as before.
    assert "작업 폴더에서 그 변경을 되돌린 뒤 이어서 실행하세요." in blocked["reason"]
    assert ".attempts에 복사해 두고" not in blocked["reason"]
    still = runtime.execute("T", "run-2", runner=runner)
    assert still["state"] == "blocked" and still["error"] == "POLICY_VIOLATION"
    assert "작업 폴더에 남아 있습니다: package.json." in still["reason"]
    assert "직접 되돌린 뒤 이어서 실행하세요." in still["reason"]
    assert (worktree(runtime) / "package.json").is_file()
    assert runner.calls.count("developer") == 1  # The step did not start from the leftover.
    (worktree(runtime) / "package.json").unlink()
    assert runtime.execute("T", "run-3", runner=runner)["state"] != "blocked"


@BOTH
def test_when_putting_back_fails_the_task_stays_stopped_and_the_file_is_untouched(tmp_path, graph):
    runtime = runtime_with(tmp_path, POLICY, graph, PHASES)
    runner = Runner({"developer": [{"source.txt": "developer work"}], "reviewer": [{"source.txt": "reviewer edit"}]})
    assert runtime.execute("T", "run-1", runner=runner)["state"] == "blocked"
    for baseline in (worktree(runtime).parent / ".attempts").glob("*.json"):
        data = json.loads(baseline.read_text(encoding="utf-8"))
        data["trees"] = dict.fromkeys(data["trees"], "0" * 40)  # As if Git had pruned the tree.
        baseline.write_text(json.dumps(data), encoding="utf-8")
    still = runtime.execute("T", "run-2", runner=runner)
    assert still["state"] == "blocked" and "되돌리지 못했습니다: source.txt." in still["reason"]
    assert "되돌리는 중에 기준점의 Git 기록을 찾지 못했거나" in still["reason"]  # the cause is said (T-157)
    assert (worktree(runtime) / "source.txt").read_text(encoding="utf-8") == "reviewer edit"
    assert runner.calls.count("reviewer") == 1
    (worktree(runtime) / "source.txt").write_text("developer work", encoding="utf-8")
    assert runtime.execute("T", "run-3", runner=runner)["state"] != "blocked"


def git(root, *arguments):
    subprocess.run(["git", "-C", str(root), *arguments], check=True, capture_output=True)


def test_deleted_and_changed_tracked_files_are_restored_and_allowed_changes_kept(tmp_path):
    root = tmp_path / "frontend"
    (root / "src").mkdir(parents=True)
    (root / "src/app.js").write_text("app", encoding="utf-8")
    (root / "package.json").write_text("{}", encoding="utf-8")
    (root / "LICENSE").write_text("license", encoding="utf-8")
    git(root, "init", "-q")
    git(root, "add", "-A")
    git(root, "-c", "user.name=T", "-c", "user.email=t@example.test", "commit", "-qm", "base")
    # Uncommitted work of an earlier role is part of where this attempt starts.
    (root / "package.json").write_text('{"earlier": true}', encoding="utf-8")
    bindings = {"frontend": {"worktree": str(root), "allowed_paths": ["src"]}}
    before = capture(bindings)
    save_baseline(bindings, "attempt-1", before)

    (root / "src/app.js").write_text("allowed change", encoding="utf-8")
    (root / "package.json").write_text('{"refused": true}', encoding="utf-8")
    (root / "LICENSE").unlink()
    (root / "notes").mkdir()
    (root / "notes/new file.txt").write_text("new", encoding="utf-8")
    role_policy = policy("developer", project_paths=["src", "tests"])
    refused = refused_changes(bindings, before, role_policy, "frontend")
    assert refused == {"frontend": ["LICENSE", "notes/new file.txt", "package.json"]}

    backup = tmp_path / "copies"
    restore_paths(bindings, load_baseline(bindings, "attempt-1"), refused, backup)
    assert (root / "package.json").read_text(encoding="utf-8") == '{"earlier": true}'
    assert (root / "LICENSE").read_text(encoding="utf-8") == "license"
    assert not (root / "notes/new file.txt").exists()
    assert (root / "src/app.js").read_text(encoding="utf-8") == "allowed change"
    assert (backup / "frontend/package.json").read_text(encoding="utf-8") == '{"refused": true}'
    assert refused_changes(bindings, before, role_policy, "frontend") == {}


def test_every_change_in_another_module_is_refused(tmp_path):
    bindings = {}
    for name in ("frontend", "backend"):
        root = tmp_path / name
        (root / "src").mkdir(parents=True)
        (root / "src/keep.txt").write_text("base", encoding="utf-8")
        git(root, "init", "-q")
        bindings[name] = {"worktree": str(root), "allowed_paths": ["src"]}
    before = capture(bindings)
    for name in bindings:
        (tmp_path / name / "src/new.txt").write_text("new", encoding="utf-8")
    refused = refused_changes(bindings, before, policy("developer", project_paths=["src"]), "frontend")
    assert refused == {"backend": ["src/new.txt"]}  # Inside backend's paths, but not this step's module.


def test_a_case_only_rename_is_put_back_without_losing_the_file(tmp_path):
    """On case-insensitive file systems (Windows, macOS) "config.txt" is the same file as
    "Config.txt": the new name is removed before the old one is restored, never after."""
    root = tmp_path / "repo"
    (root / "src").mkdir(parents=True)
    (root / "Config.txt").write_text("original", encoding="utf-8")
    git(root, "init", "-q")
    git(root, "add", "-A")
    git(root, "-c", "user.name=T", "-c", "user.email=t@example.test", "commit", "-qm", "base")
    bindings = {"frontend": {"worktree": str(root), "allowed_paths": ["src"]}}
    save_baseline(bindings, "attempt-1", capture(bindings))
    (root / "Config.txt").unlink()
    (root / "config.txt").write_text("renamed", encoding="utf-8")

    restore_paths(bindings, load_baseline(bindings, "attempt-1"), {"frontend": ["Config.txt", "config.txt"]}, tmp_path / "copies")
    names = sorted(p.name for p in root.iterdir() if p.name.lower() == "config.txt")
    assert names == ["Config.txt"]
    assert (root / "Config.txt").read_text(encoding="utf-8") == "original"


def _repo_with(tmp_path, files, *config):
    root = tmp_path / "repo"
    (root / "src").mkdir(parents=True)
    git(root, "init", "-q")
    for key, value in config:
        git(root, "config", key, value)
    for name, data in files.items():
        (root / name).write_bytes(data)
    git(root, "add", "-A")
    git(root, "-c", "user.name=T", "-c", "user.email=t@example.test", "commit", "-qm", "base")
    return root, {"frontend": {"worktree": str(root), "allowed_paths": ["src"]}}


def test_put_back_keeps_the_original_line_endings_under_autocrlf(tmp_path):
    """With core.autocrlf=true, git restore would write CRLF where the file had LF (Windows default)."""
    root, bindings = _repo_with(tmp_path, {"notes.txt": b"one\ntwo\n"}, ("core.autocrlf", "true"))
    (root / "notes.txt").write_bytes(b"one\ntwo\n")  # what the earlier role left on disk
    save_baseline(bindings, "attempt-1", capture(bindings))
    (root / "notes.txt").write_bytes(b"changed\r\n")
    restore_paths(bindings, load_baseline(bindings, "attempt-1"), {"frontend": ["notes.txt"]}, tmp_path / "copies")
    assert (root / "notes.txt").read_bytes() == b"one\ntwo\n"


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX permission bits")
def test_put_back_keeps_the_original_permission_bits(tmp_path):
    root, bindings = _repo_with(tmp_path, {"secret.cfg": b"key=1\n"})
    (root / "secret.cfg").chmod(0o600)
    save_baseline(bindings, "attempt-1", capture(bindings))
    (root / "secret.cfg").write_bytes(b"key=2\n")
    (root / "secret.cfg").chmod(0o644)
    restore_paths(bindings, load_baseline(bindings, "attempt-1"), {"frontend": ["secret.cfg"]}, tmp_path / "copies")
    assert (root / "secret.cfg").read_bytes() == b"key=1\n"
    assert stat.S_IMODE((root / "secret.cfg").stat().st_mode) == 0o600


def test_a_baseline_saved_by_an_earlier_version_is_still_put_back(tmp_path):
    root, bindings = _repo_with(tmp_path, {"LICENSE": b"license\n"})
    save_baseline(bindings, "attempt-1", capture(bindings))
    path = tmp_path / ".attempts" / "attempt-1.json"
    data = json.loads(path.read_text(encoding="utf-8"))
    data.pop("format"), data.pop("modes")  # what 0.5.0 wrote
    path.write_text(json.dumps(data), encoding="utf-8")
    (root / "LICENSE").write_bytes(b"changed\n")
    restore_paths(bindings, load_baseline(bindings, "attempt-1"), {"frontend": ["LICENSE"]}, tmp_path / "copies")
    assert (root / "LICENSE").read_bytes() == b"license\n"


@pytest.mark.skipif(sys.platform == "win32", reason="symbolic links need extra rights on Windows")
def test_put_back_never_writes_through_a_folder_replaced_by_a_link(tmp_path):
    root, bindings = _repo_with(tmp_path, {"src/app.js": b"app\n"})
    save_baseline(bindings, "attempt-1", capture(bindings))
    outside = tmp_path / "outside"
    outside.mkdir()
    import shutil

    shutil.rmtree(root / "src")
    (root / "src").symlink_to(outside, target_is_directory=True)
    with pytest.raises(OSError):
        restore_paths(bindings, load_baseline(bindings, "attempt-1"), {"frontend": ["src/app.js"]}, tmp_path / "copies")
    assert not (outside / "app.js").exists()


@pytest.mark.skipif(sys.platform == "win32", reason="symbolic links need extra rights on Windows")
def test_a_new_path_under_a_folder_swapped_for_a_link_is_neither_copied_nor_deleted(tmp_path):
    """T-154: the new file's folder became a link to a folder outside; the backup copy and the
    removal both refuse to go through it."""
    import shutil

    root, bindings = _repo_with(tmp_path, {"src/app.js": b"app\n"})
    save_baseline(bindings, "attempt-1", capture(bindings))
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "new.txt").write_bytes(b"outside file")
    shutil.rmtree(root / "src")
    (root / "src").symlink_to(outside, target_is_directory=True)
    with pytest.raises(OSError):
        restore_paths(bindings, load_baseline(bindings, "attempt-1"), {"frontend": ["src/new.txt"]}, tmp_path / "copies")
    assert (outside / "new.txt").read_bytes() == b"outside file"
    assert not (tmp_path / "copies" / "frontend" / "src" / "new.txt").exists()


@pytest.mark.skipif(sys.platform == "win32", reason="symbolic links need extra rights on Windows")
def test_a_folder_swapped_between_the_backup_and_the_removal_is_not_gone_through(tmp_path, monkeypatch):
    """T-154: Git is asked which paths are new after the backup; a folder swapped for a link in
    that time is never gone through by the removal."""
    import shutil

    from agent_dev.adapters import role_execution

    root, bindings = _repo_with(tmp_path, {"src/app.js": b"app\n"})
    save_baseline(bindings, "attempt-1", capture(bindings))
    (root / "src" / "new.txt").write_bytes(b"new")
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "new.txt").write_bytes(b"outside file")
    asked = role_execution._git

    swapped = []

    def ask_then_swap(where, *arguments, **keywords):
        if arguments[:2] == ("cat-file", "-e") and ":" in arguments[2] and not (root / "src").is_symlink():
            shutil.rmtree(root / "src")
            (root / "src").symlink_to(outside, target_is_directory=True)
            swapped.append(arguments[2])
        return asked(where, *arguments, **keywords)

    monkeypatch.setattr(role_execution, "_git", ask_then_swap)
    with pytest.raises(OSError):
        restore_paths(bindings, load_baseline(bindings, "attempt-1"), {"frontend": ["src/new.txt"]}, tmp_path / "copies")
    assert swapped and (outside / "new.txt").read_bytes() == b"outside file"


@pytest.mark.skipif(sys.platform == "win32", reason="symbolic links need extra rights on Windows")
def test_put_back_alone_never_writes_through_a_folder_swapped_after_the_backup(tmp_path, monkeypatch):
    """T-156 (T-154 review): the backup has run; Git is asked for the blob to put back and in that
    time the folder becomes a link outside. The put-back itself refuses to go through it."""
    import shutil

    from agent_dev.adapters import role_execution

    root, bindings = _repo_with(tmp_path, {"src/app.js": b"app\n"})
    save_baseline(bindings, "attempt-1", capture(bindings))
    (root / "src" / "app.js").write_bytes(b"changed\n")
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "app.js").write_bytes(b"outside file")
    asked = role_execution._git
    swapped = []

    def ask_then_swap(where, *arguments, **keywords):
        if arguments[:1] == ("rev-parse",) and not swapped:
            shutil.rmtree(root / "src")
            (root / "src").symlink_to(outside, target_is_directory=True)
            swapped.append(arguments)
        return asked(where, *arguments, **keywords)

    monkeypatch.setattr(role_execution, "_git", ask_then_swap)
    with pytest.raises(OSError):
        restore_paths(bindings, load_baseline(bindings, "attempt-1"), {"frontend": ["src/app.js"]}, tmp_path / "copies")
    assert swapped and (outside / "app.js").read_bytes() == b"outside file"


@pytest.mark.skipif(sys.platform == "win32", reason="symbolic links need extra rights on Windows")
def test_the_check_after_put_back_never_reads_through_a_link(tmp_path, monkeypatch):
    """T-156 (T-154 review): the put-back file is swapped for a link to an outside file with the
    same bytes; the check refuses it instead of reading the outside file and agreeing."""
    from agent_dev.adapters import role_execution, safe_write

    root, bindings = _repo_with(tmp_path, {"src/app.js": b"app\n"})
    save_baseline(bindings, "attempt-1", capture(bindings))
    (root / "src" / "app.js").write_bytes(b"changed\n")
    twin = tmp_path / "twin.js"
    twin.write_bytes(b"app\n")
    written = safe_write.write

    def write_then_link(base, relative, data, mode=None):
        written(base, relative, data, mode)
        (base / relative).unlink()
        (base / relative).symlink_to(twin)

    monkeypatch.setattr(role_execution.safe_write, "write", write_then_link)
    with pytest.raises(OSError, match="differs"):
        restore_paths(bindings, load_baseline(bindings, "attempt-1"), {"frontend": ["src/app.js"]}, tmp_path / "copies")


@pytest.mark.skipif(sys.platform == "win32", reason="the executable bit is POSIX")
def test_put_back_without_recorded_modes_keeps_the_executable_bit(tmp_path):
    from agent_dev.adapters import role_execution

    root, _bindings = _repo_with(tmp_path, {"src/run.sh": b"#!/bin/sh\n"})
    git(root, "update-index", "--chmod=+x", "src/run.sh")
    git(root, "-c", "user.name=T", "-c", "user.email=t@example.test", "commit", "-qm", "x")
    tree = subprocess.run(["git", "-C", str(root), "rev-parse", "HEAD^{tree}"], check=True, capture_output=True, text=True).stdout.strip()
    (root / "src" / "run.sh").write_bytes(b"changed\n")
    (root / "src" / "run.sh").chmod(0o644)
    role_execution._put_back(root, tree, "src/run.sh", None, git_store.pin({"worktree": str(root)}))
    assert (root / "src" / "run.sh").read_bytes() == b"#!/bin/sh\n"
    assert (root / "src" / "run.sh").stat().st_mode & 0o111


@pytest.mark.skipif(sys.platform == "win32", reason="symbolic links need extra rights on Windows")
def test_capture_never_reads_through_a_folder_swapped_after_its_check(tmp_path, monkeypatch):
    """T-156: capture checks each path is no link inside the worktree, then reads it; a folder
    swapped for a link outside in between is refused instead of read."""
    import pathlib
    import shutil

    root, bindings = _repo_with(tmp_path, {"src/app.js": b"app\n"})
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "app.js").write_bytes(b"outside file")
    target = root.resolve() / "src" / "app.js"
    resolve = pathlib.Path.resolve
    swapped = []

    def resolve_then_swap(self, *arguments, **keywords):
        result = resolve(self, *arguments, **keywords)
        if self == target and not swapped:
            shutil.rmtree(root / "src")
            (root / "src").symlink_to(outside, target_is_directory=True)
            swapped.append(self)
        return result

    monkeypatch.setattr(pathlib.Path, "resolve", resolve_then_swap)
    from agent_dev.domain.errors import DomainError

    with pytest.raises(DomainError, match="링크"):
        capture(bindings)
    assert swapped



def test_each_reason_a_put_back_stops_is_said_as_what_it_is():
    """T-157 1-8a: a pruned baseline, a missing permission or a full disk was said to be a link."""
    import errno

    from agent_dev.adapters import role_execution, safe_write

    said = {
        "link": role_execution.unrestored_reason(safe_write.LinkInPath("x")),
        "differs": role_execution.unrestored_reason(role_execution.PutBackDiffers("x")),
        "git": role_execution.unrestored_reason(subprocess.CalledProcessError(128, ["git"])),
        "key": role_execution.unrestored_reason(KeyError("frontend")),
        "timeout": role_execution.unrestored_reason(subprocess.TimeoutExpired(["git"], 30)),
        "permission": role_execution.unrestored_reason(PermissionError(errno.EACCES, "x")),
        "disk": role_execution.unrestored_reason(OSError(errno.ENOSPC, "x")),
    }
    assert "링크" in said["link"] and all("링크" not in text for kind, text in said.items() if kind != "link")
    assert "내용이 달라" in said["differs"] and "Git 기록" in said["git"] and "Git 기록" in said["key"]
    assert "권한" in said["permission"] and "쓰지 못해" in said["disk"] and "제때 답하지" in said["timeout"]
    assert len(set(said.values())) == 6  # git and key are the same cause


def test_a_put_back_that_reads_back_different_raises_its_own_kind(tmp_path, monkeypatch):
    from agent_dev.adapters import role_execution, safe_write

    root, bindings = _repo_with(tmp_path, {"src/app.js": b"app\n"})
    save_baseline(bindings, "attempt-1", capture(bindings))
    (root / "src" / "app.js").write_bytes(b"changed\n")
    monkeypatch.setattr(safe_write, "read_regular", lambda *_a: b"not what was there\n")
    with pytest.raises(role_execution.PutBackDiffers):
        restore_paths(bindings, load_baseline(bindings, "attempt-1"), {"frontend": ["src/app.js"]}, tmp_path / "copies")


def _as_earlier_version(tmp_path):
    path = tmp_path / ".attempts" / "attempt-1.json"
    data = json.loads(path.read_text(encoding="utf-8"))
    data.pop("format"), data.pop("modes")  # what 0.5.0 wrote
    path.write_text(json.dumps(data), encoding="utf-8")


@pytest.mark.skipif(sys.platform == "win32", reason="symbolic links need extra rights on Windows")
def test_an_earlier_version_baseline_never_writes_through_a_folder_swapped_for_a_link(tmp_path, monkeypatch):
    """T-157 1-7: 0.5.0's baselines were put back by git restore, writing in the worktree itself;
    the folder is swapped while the bytes are read, so git's own link check came too early."""
    import shutil

    from agent_dev.adapters import role_execution

    root, bindings = _repo_with(tmp_path, {"src/app.js": b"app\n"})
    save_baseline(bindings, "attempt-1", capture(bindings))
    _as_earlier_version(tmp_path)
    (root / "src" / "app.js").write_bytes(b"changed\n")
    outside = tmp_path / "outside"
    outside.mkdir()
    real_run, swapped, commands = role_execution.subprocess.run, [], []

    def run(command, *args, **kwargs):
        commands.append(list(command))
        if not swapped and ("restore" in command or "--filters" in command or "blob" in command):
            swapped.append(1)  # swapped right before the bytes are read (or git writes them)
            shutil.rmtree(root / "src")
            (root / "src").symlink_to(outside, target_is_directory=True)
        return real_run(command, *args, **kwargs)

    monkeypatch.setattr(role_execution.subprocess, "run", run)
    try:
        restore_paths(bindings, load_baseline(bindings, "attempt-1"), {"frontend": ["src/app.js"]}, tmp_path / "copies")
    except OSError:
        pass
    monkeypatch.undo()
    assert swapped and not (outside / "app.js").exists()
    assert not [c for c in commands if "restore" in c]  # git never writes in the worktree itself


def test_an_earlier_version_baseline_is_put_back_as_git_restore_would_under_autocrlf(tmp_path):
    root, bindings = _repo_with(tmp_path, {"notes.txt": b"one\ntwo\n"}, ("core.autocrlf", "true"))
    save_baseline(bindings, "attempt-1", capture(bindings))
    _as_earlier_version(tmp_path)
    (root / "notes.txt").write_bytes(b"changed\n")
    restore_paths(bindings, load_baseline(bindings, "attempt-1"), {"frontend": ["notes.txt"]}, tmp_path / "copies")
    ours = (root / "notes.txt").read_bytes()
    (root / "notes.txt").write_bytes(b"changed\n")
    env = {"PATH": os.environ.get("PATH", ""), "HOME": str(tmp_path), "GIT_CONFIG_NOSYSTEM": "1"}
    subprocess.run(["git", "-C", str(root), "restore", "--worktree", "--", "notes.txt"], check=True, env=env)
    assert ours == (root / "notes.txt").read_bytes() == b"one\r\ntwo\r\n"
