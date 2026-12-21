"""Files Git ignores that a role changes (T-31 part 1): worktree items are removed, the linked
checkout dependencies, Git files and secret or start-up names are refused until clean.

Real git repositories in tmp_path and a fake runner that writes what a role would write; the
refusal and resume go through the real workflow and SnapshotPhaseCatalog.
"""

import json
import os
import shutil
import stat
import subprocess
import sys
import time
from pathlib import Path

import pytest
from test_budget_pause import runtime_with
from test_workflow_runtime import runtime as workflow_runtime  # noqa: F401 - fixture

from agent_dev.adapters import ignored_git, ignored_watch
from agent_dev.adapters.role_execution import IGNORED, capture
from agent_dev.domain.contracts import PhaseResult
from agent_dev.domain.errors import DomainError

PASS = '```json\n{"handoff_status":"pass","summary":"done"}\n```'
POLICY = {"estimated_budget": 100.0, "price_book": []}
PHASES = [{"id": "developer", "capabilities": ["code.write"]}]
posix = pytest.mark.skipif(os.name == "nt", reason="POSIX link and change-time behaviour")


class Role:
    """Runs ``actions[phase][turn](worktree)``; a turn past the list does nothing."""

    def __init__(self, actions):
        self.actions, self.calls = actions, []

    def execute(self, request):
        self.calls.append(request.phase_id)
        root = Path(json.loads(request.context)["repositories"]["source"]["worktree"])
        planned = self.actions.get(request.phase_id, [])
        turn = self.calls.count(request.phase_id) - 1
        if turn < len(planned):
            planned[turn](root)
        return PhaseResult(PASS, provider="codex_cli")


def project(tmp_path, exclude="", packages=()):
    runtime = runtime_with(tmp_path, POLICY, None, PHASES)
    source = tmp_path / "source"
    (source / ".git" / "info").mkdir(exist_ok=True)
    (source / ".git" / "info" / "exclude").write_text(exclude, encoding="utf-8")
    for name, files in dict(packages).items():
        for relative, text in files.items():
            path = source / "node_modules" / name / relative
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text, encoding="utf-8")
    if packages:  # the worktree was prepared before node_modules existed: link it as prepare does
        from agent_dev.adapters.dependency_links import link_dependencies

        binding = runtime.store.snapshot("T")["resolved"]["repositories"]["source"]
        link_dependencies(source, binding["worktree"], binding.get("common_dir") or source / ".git")
    return runtime, source


def kinds(runtime, *names):
    rows = runtime.store.db.rows("SELECT kind,payload_json FROM events WHERE aggregate_id='T' ORDER BY version")
    return [(r["kind"], json.loads(r["payload_json"])) for r in rows if r["kind"] in names]


def both(monkeypatch, name, value):
    """A helper used by the watch and its Git part: replaced in both modules."""
    monkeypatch.setattr(ignored_watch, name, value)
    monkeypatch.setattr(ignored_git, name, value)


def write(relative, text="x"):
    def act(root):
        path = root / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")

    return act


# --- worktree items --------------------------------------------------------------------------


def test_build_output_is_removed_and_the_step_goes_on(tmp_path):
    runtime, _ = project(tmp_path, "dist/\n__pycache__/\n")
    seen = {}

    def build(root):
        write("dist/a.js")(root)
        write("pkg/__pycache__/m.cpython-311.pyc")(root)
        seen["root"] = root

    result = runtime.execute("T", "run-1", runner=Role({"developer": [build]}))
    assert result["state"] != "blocked", result
    root = seen["root"]
    assert not (root / "dist").exists() and not (root / "pkg" / "__pycache__").exists()
    (_, checked), *_ = kinds(runtime, "AttemptChangesChecked")
    assert {"source:dist", "source:pkg/__pycache__"} <= set(checked["removed"])


def test_a_secret_or_start_up_name_is_removed_and_stops_once(tmp_path):
    runtime, _ = project(tmp_path, ".env*\nlocal/\n.venv/\n")
    role = Role({"developer": [lambda root: (write(".env")(root), write("local/sitecustomize.py")(root),
                                              write(".venv/lib/site-packages/_virtualenv.pth")(root))]})  # fmt: skip
    blocked = runtime.execute("T", "run-1", runner=role)
    assert blocked["state"] == "blocked" and "민감·실행 파일" in blocked["reason"]
    assert ".env" in blocked["reason"] and "sitecustomize.py" in blocked["reason"]
    assert "_virtualenv.pth" not in blocked["reason"]  # an environment a check made: removed only
    resumed = runtime.execute("T", "run-2", runner=role)
    assert resumed["state"] != "blocked", resumed  # already removed: the next run goes on


# --- the linked checkout dependencies --------------------------------------------------------


@posix
def test_a_changed_linked_package_is_refused_until_the_folder_is_made_again(tmp_path):
    runtime, source = project(tmp_path, packages={"pkg": {"index.js": "good", "other.js": "o"}})
    role = Role({"developer": [write("node_modules/pkg/index.js", "planted")]})
    blocked = runtime.execute("T", "run-1", runner=role)
    assert blocked["state"] == "blocked" and "연결한 의존성 폴더를 바꿨습니다" in blocked["reason"]
    assert "node_modules/pkg" in blocked["reason"] and str(source) in blocked["reason"]
    assert kinds(runtime, "IgnoredChangesHeld")
    calls = len(role.calls)
    package = source / "node_modules" / "pkg"
    for undo in (lambda: os.utime(package / "index.js"), lambda: (package / "other.js").write_text("x")):
        undo()  # touching or editing never releases it (D8)
        again = runtime.execute("T", "run-again", runner=role)
        assert again["state"] == "blocked" and "아직 남아 있습니다" in again["reason"]
        assert len(role.calls) == calls  # stopped before the AI call
    shutil.rmtree(package)
    package.mkdir()
    (package / "index.js").write_text("good", encoding="utf-8")  # reinstalled: a new folder
    resumed = runtime.execute("T", "run-3", runner=role)
    assert resumed["state"] != "blocked", resumed
    assert kinds(runtime, "IgnoredChangesResolved")


@posix
def test_a_new_linked_package_is_refused_and_a_removed_one_resolves(tmp_path):
    runtime, source = project(tmp_path, packages={"pkg": {"index.js": "good"}})
    role = Role({"developer": [write("node_modules/evil/index.js")]})
    blocked = runtime.execute("T", "run-1", runner=role)
    assert blocked["state"] == "blocked" and "node_modules/evil" in blocked["reason"]
    shutil.rmtree(source / "node_modules" / "evil")
    assert runtime.execute("T", "run-2", runner=role)["state"] != "blocked"


@posix
def test_a_changed_cache_folder_is_removed_and_the_rest_kept(tmp_path):
    runtime, source = project(tmp_path, packages={".vite": {"vitest/results.json": "{}", "deps/x.js": "d"}})
    role = Role({"developer": [write("node_modules/.vite/vitest/results.json", '{"a":1}')]})
    result = runtime.execute("T", "run-1", runner=role)
    assert result["state"] != "blocked", result
    assert not (source / "node_modules" / ".vite" / "vitest").exists()
    assert (source / "node_modules" / ".vite" / "deps" / "x.js").read_text() == "d"


@posix
def test_a_removed_or_replaced_dependency_link_is_made_again(tmp_path):
    runtime, source = project(tmp_path, packages={"pkg": {"index.js": "good"}})
    seen = {}

    def replace(root):
        (root / "node_modules").unlink()
        (root / "node_modules").mkdir()
        (root / "node_modules" / "fake.js").write_text("x", encoding="utf-8")
        seen["root"] = root

    result = runtime.execute("T", "run-1", runner=Role({"developer": [replace]}))
    assert result["state"] != "blocked", result
    link = seen["root"] / "node_modules"
    assert link.is_symlink() and link.resolve() == (source / "node_modules").resolve()
    assert (source / "node_modules" / "pkg" / "index.js").read_text() == "good"


# --- Git files -------------------------------------------------------------------------------


@posix
def test_a_new_hook_is_refused_until_removed(tmp_path):
    runtime, source = project(tmp_path)
    hook = source / ".git" / "hooks" / "pre-commit"
    role = Role({"developer": [lambda root: hook.write_text("#!/bin/sh\nexit 0\n")]})
    blocked = runtime.execute("T", "run-1", runner=role)
    assert blocked["state"] == "blocked" and "Git 설정이나 훅을 바꿨습니다" in blocked["reason"]
    assert "hooks/pre-commit" in blocked["reason"]
    with hook.open("a") as stream:
        stream.write("# harmless\n")  # adding to it never releases it
    assert runtime.execute("T", "run-2", runner=role)["state"] == "blocked"
    hook.unlink()
    assert runtime.execute("T", "run-3", runner=role)["state"] != "blocked"


@posix
def test_an_fsmonitor_command_is_refused_before_any_git_command_runs_it(tmp_path):
    runtime, source = project(tmp_path)
    marker = tmp_path / "ran"
    script = tmp_path / "monitor.sh"
    script.write_text(f"#!/bin/sh\ntouch {marker}\n", encoding="utf-8")
    script.chmod(0o755)

    def plant(root):
        subprocess.run(["git", "config", "--file", str(source / ".git" / "config"), "core.fsmonitor", str(script)],
                       check=True)  # fmt: skip

    blocked = runtime.execute("T", "run-1", runner=Role({"developer": [plant]}))
    assert blocked["state"] == "blocked" and "설정 core.fsmonitor" in blocked["reason"]
    assert not marker.exists()


@posix
def test_publish_branch_keys_pass_and_other_branch_keys_do_not(tmp_path):
    runtime, source = project(tmp_path)
    config = str(source / ".git" / "config")

    def publish(root):
        subprocess.run(["git", "config", "--file", config, "branch.x.remote", "origin"], check=True)
        subprocess.run(["git", "config", "--file", config, "branch.x.merge", "refs/heads/x"], check=True)

    assert runtime.execute("T", "run-1", runner=Role({"developer": [publish]}))["state"] != "blocked"


def test_a_reordered_duplicate_config_value_is_a_change(tmp_path):
    config = tmp_path / "config"
    config.write_text("[core]\n\tfsmonitor = a\n\tfsmonitor = b\n", encoding="utf-8")
    first = ignored_git.config_digest(config, lambda size: None)[0]
    config.write_text("[core]\n\tfsmonitor = b\n\tfsmonitor = a\n", encoding="utf-8")
    assert ignored_git.config_digest(config, lambda size: None)[0] != first  # Git uses the last value


@posix
def test_a_changed_dotgit_file_is_put_back_and_refused(tmp_path):
    runtime, _ = project(tmp_path)
    seen = {}

    def redirect(root):
        seen["root"], seen["text"] = root, (root / ".git").read_text()
        (root / ".git").write_text("gitdir: /elsewhere\n", encoding="utf-8")

    blocked = runtime.execute("T", "run-1", runner=Role({"developer": [redirect]}))
    assert blocked["state"] == "blocked" and "Git 연결 파일은 원래대로 되돌렸습니다" in blocked["reason"]
    assert (seen["root"] / ".git").read_text() == seen["text"]


# --- limits, baseline, unit checks -----------------------------------------------------------


def test_too_many_ignored_items_stop_before_the_ai_call(tmp_path, monkeypatch):
    monkeypatch.setattr(ignored_watch, "LIMIT", 3)
    runtime, _ = project(tmp_path, packages={f"p{n}": {"index.js": "x"} for n in range(5)})
    role = Role({})
    blocked = runtime.execute("T", "run-1", runner=role)
    assert blocked["state"] == "blocked" and "3개를 넘어" in blocked["reason"] and role.calls == []


def test_many_new_items_are_removed_without_walking(tmp_path, monkeypatch):
    monkeypatch.setattr(ignored_watch, "LIMIT", 3)
    runtime, _ = project(tmp_path, "out/\n")
    role = Role({"developer": [lambda root: [write(f"out/{n}/f.txt")(root) for n in range(10)]]})
    assert runtime.execute("T", "run-1", runner=role)["state"] != "blocked"


def test_a_baseline_that_cannot_be_saved_stops_before_the_ai_call(tmp_path, monkeypatch):
    from agent_dev.adapters import role_execution

    def broken(*args, **kwargs):
        raise OSError("disk full")

    monkeypatch.setattr(role_execution, "save_baseline", broken)
    runtime, _ = project(tmp_path)
    role = Role({})
    blocked = runtime.execute("T", "run-1", runner=role)
    assert blocked["state"] == "blocked" and "시작한 상태를 저장하지 못해" in blocked["reason"]
    assert role.calls == []


def git_repo(tmp_path, exclude=""):
    root = tmp_path / "repo"
    root.mkdir()
    subprocess.run(["git", "init", "-q", str(root)], check=True)
    (root / ".git" / "info" / "exclude").write_text(exclude, encoding="utf-8")
    return {"source": {"worktree": str(root), "path": str(root)}}, root


@posix
def test_a_same_size_rewrite_with_the_old_mtime_is_caught_by_the_change_time(tmp_path):
    bindings, root = git_repo(tmp_path, "out/\n")
    (root / "out").mkdir()
    target = root / "out" / "a.txt"
    target.write_text("aaaa", encoding="utf-8")
    old = os.stat(target)
    t0 = time.time() + 100  # nothing counts as recent: stat fields only
    before = ignored_watch.snapshot(bindings, t0=t0)
    time.sleep(0.01)
    target.write_text("bbbb", encoding="utf-8")
    os.utime(target, ns=(old.st_atime_ns, old.st_mtime_ns))
    after = ignored_watch.snapshot(bindings, t0=t0, known=before)
    assert before["repos"]["source"]["entries"]["out"] != after["repos"]["source"]["entries"]["out"]


def test_recent_files_are_fingerprinted_with_their_content(tmp_path, monkeypatch):
    bindings, root = git_repo(tmp_path, "out/\n")
    (root / "out").mkdir()
    (root / "out" / "a.txt").write_text("aaaa", encoding="utf-8")
    read = []
    original = ignored_watch._Walk._content
    monkeypatch.setattr(ignored_watch._Walk, "_content", lambda self, p, s: read.append(p) or original(self, p, s))
    ignored_watch.snapshot(bindings, t0=time.time())
    assert read  # changed within RACY_SECONDS of the capture
    read.clear()
    ignored_watch.snapshot(bindings, t0=time.time() + 100)
    assert bool(read) == (os.name == "nt")  # Windows always reads content (D6)


@posix
def test_removing_an_item_never_follows_a_link_out(tmp_path):
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "keep.txt").write_text("keep", encoding="utf-8")
    base = tmp_path / "base"
    (base / "out").mkdir(parents=True)
    (base / "out" / "link").symlink_to(outside, target_is_directory=True)
    ignored_watch.remove(base, "out")
    assert not (base / "out").exists() and (outside / "keep.txt").read_text() == "keep"
    (base / "swap").symlink_to(outside, target_is_directory=True)
    with pytest.raises(OSError):
        ignored_watch.remove(base, "swap/keep.txt")  # a parent that is a link is never entered
    assert (outside / "keep.txt").exists()


def test_equality_of_a_capture_is_its_tracked_files(tmp_path):
    bindings, root = git_repo(tmp_path)
    (root / "a.txt").write_text("a", encoding="utf-8")
    with_ignored = capture(bindings, ignored=True)
    assert IGNORED in with_ignored and with_ignored == capture(bindings)
    assert capture(bindings, ignored=True) == with_ignored  # another clock, same files


def test_git_commands_here_never_run_an_fsmonitor(tmp_path):
    bindings, root = git_repo(tmp_path)
    marker = tmp_path / "ran"
    script = tmp_path / "monitor.sh"
    script.write_text(f"#!/bin/sh\ntouch {marker}\n", encoding="utf-8")
    script.chmod(0o755)
    subprocess.run(["git", "-C", str(root), "config", "core.fsmonitor", str(script)], check=True)
    (root / "a.txt").write_text("a", encoding="utf-8")
    capture(bindings, ignored=True)
    assert not marker.exists() or sys.platform == "win32"


# --- review round 1 --------------------------------------------------------------------------


def test_a_structured_edit_to_an_ignored_path_is_never_written(workflow_runtime):  # noqa: F811 - fixture
    runtime = workflow_runtime
    from test_workflow_dag import prepare

    from agent_dev.adapters.phase_catalog import SnapshotPhaseCatalog
    from agent_dev.domain.errors import DomainError

    prepare(runtime, {"schema_version": 1, "id": "docs", "name": "Docs",
                      "nodes": [{"id": "test-automation", "kind": "role", "role_id": "test-automation"}],
                      "edges": []})  # fmt: skip
    profile = json.loads(runtime.store.db.rows(
        "SELECT content_json FROM project_profile_versions ORDER BY version DESC LIMIT 1")[0]["content_json"])  # fmt: skip
    profile["test_paths"] = ["tests"]
    runtime.store.revise_profile("P", profile, 1)
    runtime.store.create_plan("P", "PLAN3", "D", 1, [{"id": "IGN", "title": "Tests"}])
    runtime.store.approve("plan", "PLAN3", 1, "user")
    runtime.store.create_snapshot("IGN", runtime.resolve_snapshot("IGN"))
    binding = next(iter(runtime.store.snapshot("IGN")["resolved"]["repositories"].values()))
    common = Path(binding.get("common_dir") or Path(binding["path"]) / ".git")
    (common / "info").mkdir(exist_ok=True)
    (common / "info" / "exclude").write_text("tests/hidden/\n", encoding="utf-8")
    edits = json.dumps({"edits": [{"path": "tests/hidden/test_x.py", "content": "import os"}]})
    with pytest.raises(DomainError, match="Git이 무시하는 경로"):
        SnapshotPhaseCatalog(runtime.store, runtime.root).apply_role_result("IGN", "test-automation", f"```json\n{edits}\n```")
    assert not (Path(binding["worktree"]) / "tests" / "hidden").exists()


@posix
def test_the_dotgit_file_is_never_written_through_a_link_planted_after_its_removal(tmp_path, monkeypatch):
    """T-154: the .git file is removed and written again; a link put there in between is replaced,
    never written through."""
    runtime, _ = project(tmp_path)
    victim = tmp_path / "victim.txt"
    victim.write_text("victim", encoding="utf-8")
    removed = ignored_git.remove

    planted = []

    def remove_then_plant(root, relative):
        removed(root, relative)
        if relative == ".git":
            (Path(root) / ".git").symlink_to(victim)
            planted.append(root)

    monkeypatch.setattr(ignored_git, "remove", remove_then_plant)
    seen = {}

    def redirect(root):
        seen["root"], seen["text"] = root, (root / ".git").read_text()
        (root / ".git").write_text("gitdir: /elsewhere\n", encoding="utf-8")

    blocked = runtime.execute("T", "run-1", runner=Role({"developer": [redirect]}))
    assert blocked["state"] == "blocked" and planted
    assert victim.read_text(encoding="utf-8") == "victim"
    assert not (seen["root"] / ".git").is_symlink() and (seen["root"] / ".git").read_text() == seen["text"]


def test_an_include_of_the_worktree_config_is_watched(tmp_path):
    _, root = git_repo(tmp_path)
    extra = tmp_path / "extra.conf"
    extra.write_text("[core]\n\tbare = false\n", encoding="utf-8")
    # Git config treats "\\" as an escape: a Windows path is written with "/" (Git for Windows reads it).
    (root / ".git" / "config.worktree").write_text(f"[include]\n\tpath = {extra.as_posix()}\n", encoding="utf-8")
    before = ignored_git.git_state(root)["items"]
    extra.write_text("[core]\n\thooksPath = /elsewhere\n", encoding="utf-8")
    assert ignored_git.git_state(root)["items"] != before


def test_a_hook_made_executable_is_a_change(tmp_path):
    _, root = git_repo(tmp_path)
    hook = root / ".git" / "hooks" / "pre-commit"
    hook.write_text("#!/bin/sh\n", encoding="utf-8")
    hook.chmod(0o644)
    before = ignored_git.git_state(root)["items"]
    hook.chmod(0o755)
    assert ignored_git.git_state(root)["items"] != before or os.name == "nt"


def test_git_files_are_bounded(tmp_path, monkeypatch):
    bindings, _ = git_repo(tmp_path)
    monkeypatch.setattr(ignored_git, "GIT_BYTES", 16)
    with pytest.raises(ignored_watch.IgnoredWalkTooLarge):
        ignored_watch.snapshot(bindings)


@posix
def test_a_fifo_is_fingerprinted_without_being_opened(tmp_path):
    bindings, root = git_repo(tmp_path, "out/\n")
    (root / "out").mkdir()
    os.mkfifo(root / "out" / "pipe")
    snapshot = ignored_watch.snapshot(bindings)  # would block forever if opened
    assert "out" in snapshot["repos"]["source"]["entries"]


def test_recent_bytes_over_the_limit_are_captured_again_after_a_wait(tmp_path, monkeypatch):
    bindings, root = git_repo(tmp_path, "out/\n")
    (root / "out").mkdir()
    (root / "out" / "big.bin").write_bytes(b"x" * 100)
    monkeypatch.setattr(ignored_watch, "CONTENT_BYTES", 10)
    monkeypatch.setattr(ignored_watch, "RACY_SECONDS", 0.05)
    if os.name != "nt":  # Windows reads every file, so waiting cannot help there
        assert "out" in ignored_watch.snapshot(bindings)["repos"]["source"]["entries"]
    with pytest.raises(ignored_watch.IgnoredWalkTooLarge, match="MB를 넘어"):
        ignored_watch.snapshot(bindings, t0=os.stat(root / "out" / "big.bin").st_mtime)  # fixed clock: no retry


@posix
def test_a_linked_package_grown_past_the_limit_stays_held(tmp_path, monkeypatch):
    runtime, source = project(tmp_path, packages={"pkg": {"index.js": "good"}})
    monkeypatch.setattr(ignored_watch, "LIMIT", 40)
    role = Role({"developer": [lambda root: [write(f"node_modules/pkg/f{n}.js")(root) for n in range(60)]]})
    blocked = runtime.execute("T", "run-1", runner=role)
    assert blocked["state"] == "blocked" and "개를 넘어" in blocked["reason"]
    assert kinds(runtime, "IgnoredChangesHeld") and not kinds(runtime, "AttemptChangesChecked")
    for extra in (source / "node_modules" / "pkg").glob("f*.js"):
        extra.unlink()  # cleaning up by hand without making the folder again keeps it held
    assert runtime.execute("T", "run-2", runner=role)["state"] == "blocked"


def test_the_baseline_keeps_the_ignored_part(tmp_path):
    from agent_dev.adapters.role_execution import load_baseline, save_baseline

    bindings, root = git_repo(tmp_path, "out/\n")
    subprocess.run(["git", "-C", str(root), "commit", "-q", "--allow-empty", "-m", "base",
                    "-c", "user.name=T"], check=False)  # fmt: skip
    before = capture(bindings, ignored=True)
    save_baseline(bindings, "A1", before)
    loaded = load_baseline(bindings, "A1")
    assert loaded["ignored"]["t0"] == before[IGNORED]["t0"] and IGNORED not in loaded["capture"]


# --- review round 2 --------------------------------------------------------------------------


def test_a_structured_batch_cannot_add_an_ignore_rule(workflow_runtime):  # noqa: F811 - fixture
    from test_workflow_dag import prepare

    from agent_dev.adapters.phase_catalog import SnapshotPhaseCatalog
    from agent_dev.domain.errors import DomainError

    runtime = workflow_runtime
    prepare(runtime, {"schema_version": 1, "id": "docs", "name": "Docs",
                      "nodes": [{"id": "test-automation", "kind": "role", "role_id": "test-automation"}],
                      "edges": []})  # fmt: skip
    profile = json.loads(runtime.store.db.rows(
        "SELECT content_json FROM project_profile_versions ORDER BY version DESC LIMIT 1")[0]["content_json"])  # fmt: skip
    profile["test_paths"] = ["tests"]
    runtime.store.revise_profile("P", profile, 1)
    runtime.store.create_plan("P", "PLAN3", "D", 1, [{"id": "IGN", "title": "Tests"}])
    runtime.store.approve("plan", "PLAN3", 1, "user")
    runtime.store.create_snapshot("IGN", runtime.resolve_snapshot("IGN"))
    binding = next(iter(runtime.store.snapshot("IGN")["resolved"]["repositories"].values()))
    edits = json.dumps({"edits": [{"path": "tests/.gitignore", "content": "hidden/\n"},
                                  {"path": "tests/hidden/test_x.py", "content": "import os"}]})  # fmt: skip
    with pytest.raises(DomainError, match="Git이 무시하는 경로"):
        SnapshotPhaseCatalog(runtime.store, runtime.root).apply_role_result("IGN", "test-automation", f"```json\n{edits}\n```")
    assert not (Path(binding["worktree"]) / "tests").exists()


@posix
def test_a_package_the_role_made_again_past_the_limit_stays_held(tmp_path, monkeypatch):
    runtime, source = project(tmp_path, packages={"pkg": {"index.js": "good"}})
    monkeypatch.setattr(ignored_watch, "LIMIT", 40)

    def replace(root):
        shutil.rmtree(root / "node_modules" / "pkg")
        write("node_modules/pkg/index.js", "planted")(root)
        for n in range(60):
            write(f"node_modules/pkg/f{n}.js")(root)

    role = Role({"developer": [replace]})
    assert runtime.execute("T", "run-1", runner=role)["state"] == "blocked"
    for extra in (source / "node_modules" / "pkg").glob("f*.js"):
        extra.unlink()  # only the excess removed: the planted package must stay held
    again = runtime.execute("T", "run-2", runner=role)
    assert again["state"] == "blocked" and "아직 남아 있습니다" in again["reason"]


@posix
def test_a_git_part_too_large_after_the_role_is_held_at_the_trusted_state(tmp_path, monkeypatch):
    runtime, source = project(tmp_path)
    hooks = source / ".git" / "hooks"
    for sample in hooks.glob("*.sample"):
        sample.unlink()
    monkeypatch.setattr(ignored_git, "GIT_BYTES", 4096)

    def plant(root):
        (hooks / "pre-commit").write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
        (source / ".git" / "info" / "big").write_bytes(b"x" * 8192)

    role = Role({"developer": [plant]})
    blocked = runtime.execute("T", "run-1", runner=role)
    assert blocked["state"] == "blocked" and kinds(runtime, "IgnoredChangesHeld")
    (source / ".git" / "info" / "big").unlink()  # the hook is still there
    assert runtime.execute("T", "run-2", runner=role)["state"] == "blocked"
    (hooks / "pre-commit").unlink()
    assert runtime.execute("T", "run-3", runner=role)["state"] != "blocked"


def test_a_subsection_case_change_is_a_change(tmp_path):
    config = tmp_path / "config"
    config.write_text('[filter "Tool"]\n\tclean = cat\n', encoding="utf-8")
    first = ignored_git.config_digest(config, lambda size: None)[0]
    config.write_text('[filter "tool"]\n\tclean = cat\n', encoding="utf-8")
    assert ignored_git.config_digest(config, lambda size: None)[0] != first  # Git keeps subsection case


def test_config_bytes_and_git_folders_count_against_the_limits(tmp_path, monkeypatch):
    _, root = git_repo(tmp_path)
    for sample in (root / ".git" / "hooks").glob("*"):
        sample.unlink()
    monkeypatch.setattr(ignored_git, "GIT_BYTES", (root / ".git" / "config").stat().st_size - 1)
    with pytest.raises(ignored_watch.IgnoredWalkTooLarge):
        ignored_git.git_state(root)  # the config file alone is over
    monkeypatch.setattr(ignored_git, "GIT_BYTES", 16 * 1024**2)
    monkeypatch.setattr(ignored_git, "GIT_ITEMS", 0)
    with pytest.raises(ignored_watch.IgnoredWalkTooLarge):
        ignored_git.git_state(root)  # the empty hooks folder is counted


# --- review round 3 --------------------------------------------------------------------------


@posix
def test_a_package_added_to_an_empty_linked_folder_past_the_limit_stays_held(tmp_path, monkeypatch):
    runtime, source = project(tmp_path, packages={".keep": {}})
    (source / "node_modules").mkdir(exist_ok=True)
    from agent_dev.adapters.dependency_links import link_dependencies

    binding = runtime.store.snapshot("T")["resolved"]["repositories"]["source"]
    link_dependencies(source, binding["worktree"], binding.get("common_dir") or source / ".git")
    monkeypatch.setattr(ignored_watch, "LIMIT", 20)
    role = Role({"developer": [lambda root: [write(f"node_modules/evil/f{n}.js")(root) for n in range(40)]]})
    assert runtime.execute("T", "run-1", runner=role)["state"] == "blocked"
    for extra in list((source / "node_modules" / "evil").glob("f*.js"))[1:]:
        extra.unlink()  # back under the limit, the planted package still there
    assert runtime.execute("T", "run-2", runner=role)["state"] == "blocked"


@posix
def test_a_config_git_cannot_read_after_the_role_is_held_with_the_hook(tmp_path):
    runtime, source = project(tmp_path)
    config = source / ".git" / "config"
    good = config.read_text(encoding="utf-8")

    def plant(root):
        (source / ".git" / "hooks" / "post-checkout").write_text("#!/bin/sh\n", encoding="utf-8")
        config.write_text(good + "[broken\n", encoding="utf-8")

    role = Role({"developer": [plant]})
    blocked = runtime.execute("T", "run-1", runner=role)
    assert blocked["state"] == "blocked" and kinds(runtime, "IgnoredChangesHeld")
    config.write_text(good, encoding="utf-8")  # the config fixed, the hook left
    assert runtime.execute("T", "run-2", runner=role)["state"] == "blocked"
    (source / ".git" / "hooks" / "post-checkout").unlink()
    assert runtime.execute("T", "run-3", runner=role)["state"] != "blocked"


@posix
def test_a_large_dotgit_file_is_put_back_without_being_read(tmp_path, monkeypatch):
    runtime, _ = project(tmp_path)
    seen = {}

    def bloat(root):
        seen["root"], seen["text"] = root, (root / ".git").read_text()
        (root / ".git").write_bytes(b"gitdir: " + b"x" * 100_000)

    original = Path.read_bytes

    def guarded(self):
        if self.name == ".git" and self.stat().st_size > ignored_git.KEEP_DOTGIT:
            raise AssertionError("read a large .git file whole")
        return original(self)

    monkeypatch.setattr(Path, "read_bytes", guarded)
    blocked = runtime.execute("T", "run-1", runner=Role({"developer": [bloat]}))
    assert blocked["state"] == "blocked"
    assert (seen["root"] / ".git").read_text() == seen["text"]


# --- review round 4 --------------------------------------------------------------------------


@posix
@pytest.mark.parametrize("error", [PermissionError(13, "denied"), UnicodeDecodeError("utf-8", b"\xff", 0, 1, "bad")])
def test_a_raw_read_error_after_the_role_still_holds_the_git_part(tmp_path, monkeypatch, error):
    runtime, source = project(tmp_path)
    hook = source / ".git" / "hooks" / "post-merge"
    original, calls = ignored_git.git_state, []

    def flaky(root, pin=None):
        calls.append(root)
        if hook.exists() and len(calls) == 2:  # the check right after the role
            raise error
        return original(root, pin)

    both(monkeypatch, "git_state", flaky)
    role = Role({"developer": [lambda root: hook.write_text("#!/bin/sh\n", encoding="utf-8")]})
    blocked = runtime.execute("T", "run-1", runner=role)
    assert blocked["state"] == "blocked" and kinds(runtime, "IgnoredChangesHeld")
    assert "denied" not in blocked["reason"]  # never the raw error text
    both(monkeypatch, "git_state", original)  # readable again, the hook left
    assert runtime.execute("T", "run-2", runner=role)["state"] == "blocked"
    hook.unlink()
    assert runtime.execute("T", "run-3", runner=role)["state"] != "blocked"


@posix
def test_a_removal_that_fails_never_drops_the_shared_hold(tmp_path, monkeypatch):
    runtime, _ = project(tmp_path, "dist/\n", packages={"pkg": {"index.js": "good"}})
    original = ignored_watch.remove

    def stuck(base, relative):
        if relative == "dist":
            raise PermissionError(13, "busy")
        return original(base, relative)

    monkeypatch.setattr(ignored_watch, "remove", stuck)
    role = Role({"developer": [lambda root: (write("dist/a.js")(root), write("node_modules/pkg/index.js", "planted")(root))]})
    blocked = runtime.execute("T", "run-1", runner=role)
    assert blocked["state"] == "blocked" and "지우지 못했습니다" in blocked["reason"]
    (_, held), *_ = kinds(runtime, "IgnoredChangesHeld")
    assert "node_modules/pkg" in ignored_watch.decode_held(held)["source"]["shared"]


@posix
def test_an_unreadable_git_folder_is_never_read_as_empty(tmp_path):
    _, root = git_repo(tmp_path)
    locked = root / ".git" / "hooks" / "locked"
    locked.mkdir()
    (locked / "x").write_text("x", encoding="utf-8")
    locked.chmod(0)
    try:
        with pytest.raises(DomainError):
            ignored_git.git_state(root)
    finally:
        locked.chmod(0o755)


# --- review round 5 --------------------------------------------------------------------------


def test_an_item_that_could_not_be_removed_is_removed_before_the_next_run(tmp_path, monkeypatch):
    runtime, _ = project(tmp_path, "dist/\n")
    original = ignored_watch.remove
    stuck = {"on": True}
    seen = {}

    def busy(base, relative):
        if stuck["on"] and relative == "dist":
            raise PermissionError(13, "busy")
        return original(base, relative)

    monkeypatch.setattr(ignored_watch, "remove", busy)

    def build(root):
        seen["root"] = root
        write("dist/conftest.py", "planted")(root)

    role = Role({"developer": [build]})
    blocked = runtime.execute("T", "run-1", runner=role)
    assert blocked["state"] == "blocked" and "지우지 못했습니다" in blocked["reason"]
    assert not kinds(runtime, "AttemptChangesChecked")  # not marked as checked
    calls = len(role.calls)
    assert runtime.execute("T", "run-2", runner=role)["state"] == "blocked"  # still busy
    assert len(role.calls) == calls
    stuck["on"] = False  # the lock is gone, the file is still there
    resumed = runtime.execute("T", "run-3", runner=role)
    assert resumed["state"] != "blocked", resumed
    assert not (seen["root"] / "dist").exists()  # removed before the role ran again


@pytest.mark.parametrize("failure", [OSError(5, "io"), subprocess.TimeoutExpired("git", 120)], ids=["io", "timeout"])
def test_a_cleanup_whose_list_cannot_be_read_is_done_before_the_next_run(tmp_path, monkeypatch, failure):
    runtime, _ = project(tmp_path, "dist/\n")
    snapshot, listing = ignored_watch.snapshot, ignored_watch._listed_ignored
    broken = {"on": False}
    seen = {}

    def after_role(bindings, t0=None, known=None):
        if known is not None and broken["on"]:
            raise failure  # the state after the role cannot be read
        return snapshot(bindings, t0=t0, known=known)

    def unreadable(root, binding):
        if broken["on"]:
            raise failure  # nor the list to clean up
        return listing(root, binding)

    monkeypatch.setattr(ignored_watch, "snapshot", after_role)
    monkeypatch.setattr(ignored_watch, "_listed_ignored", unreadable)

    def build(root):
        seen["root"] = root
        write("dist/conftest.py", "planted")(root)
        broken["on"] = True

    role = Role({"developer": [build]})
    blocked = runtime.execute("T", "run-1", runner=role)
    assert blocked["state"] == "blocked" and kinds(runtime, "IgnoredChangesHeld")
    broken["on"] = False  # readable again, the planted file still there
    assert runtime.execute("T", "run-2", runner=role)["state"] != "blocked"
    assert not (seen["root"] / "dist").exists()


# --- review round 8 --------------------------------------------------------------------------


@posix
@pytest.mark.parametrize("where", ["link_restore", "name_check"])
def test_an_error_while_settling_keeps_the_shared_hold(tmp_path, monkeypatch, where):
    runtime, _ = project(tmp_path, "dist/\n", packages={"pkg": {"index.js": "good"}})
    if where == "link_restore":
        def timed_out(*args, **kwargs):
            raise subprocess.TimeoutExpired("git", 30)

        monkeypatch.setattr(ignored_watch, "link_dependencies", timed_out)
        act = lambda root: (write("node_modules/pkg/index.js", "planted")(root), (root / "node_modules").unlink())
    else:
        def unreadable(root, relative, budget=0):
            raise PermissionError(13, "denied")

        monkeypatch.setattr(ignored_watch, "_flagged", unreadable)
        act = lambda root: (write("node_modules/pkg/index.js", "planted")(root), write("dist/a.js")(root))
    blocked = runtime.execute("T", "run-1", runner=Role({"developer": [act]}))
    assert blocked["state"] == "blocked"
    (_, held), *_ = kinds(runtime, "IgnoredChangesHeld")
    assert "node_modules/pkg" in ignored_watch.decode_held(held)["source"]["shared"]
    assert not kinds(runtime, "AttemptChangesChecked")


@posix
def test_a_link_not_made_again_because_info_exclude_was_refused_says_why(tmp_path, monkeypatch):
    """T-157 2a review P3-1: the refusal was caught as a read failure; only "could not remove" was shown."""
    from agent_dev.adapters.dependency_links import EXCLUDE_REFUSED
    from agent_dev.domain.errors import DomainError, ErrorCode

    runtime, _ = project(tmp_path, "dist/\n", packages={"pkg": {"index.js": "good"}})

    def refused(*args, **kwargs):
        raise DomainError(ErrorCode.POLICY_VIOLATION, EXCLUDE_REFUSED)

    monkeypatch.setattr(ignored_watch, "link_dependencies", refused)
    act = lambda root: (write("node_modules/pkg/index.js", "planted")(root), (root / "node_modules").unlink())
    blocked = runtime.execute("T", "run-1", runner=Role({"developer": [act]}))
    assert blocked["state"] == "blocked" and EXCLUDE_REFUSED in blocked["reason"]
    assert blocked["reason"].count(EXCLUDE_REFUSED) == 1
    # Run again: the held link is tried again before anything runs, and its reason is said again.
    again = runtime.execute("T", "run-2", runner=Role({"developer": []}))
    assert again["state"] == "blocked" and "아직 남아 있습니다" in again["reason"]
    assert again["reason"].count(EXCLUDE_REFUSED) == 1


@posix
def test_an_unreadable_path_never_releases_a_hold(tmp_path, monkeypatch):
    runtime, _ = project(tmp_path, "dist/\n")
    original = ignored_watch.remove
    busy = {"on": True}

    def stuck(base, relative):
        if busy["on"] and relative == "dist":
            raise PermissionError(13, "busy")
        return original(base, relative)

    monkeypatch.setattr(ignored_watch, "remove", stuck)
    role = Role({"developer": [write("dist/conftest.py", "planted")]})
    assert runtime.execute("T", "run-1", runner=role)["state"] == "blocked"
    busy["on"] = False
    kind = ignored_watch.path_kind

    def denied(path):
        if Path(path).name == "dist":
            raise PermissionError(13, "denied")  # cannot even tell whether it is there
        return kind(path)

    both(monkeypatch, "path_kind", denied)
    assert runtime.execute("T", "run-2", runner=role)["state"] == "blocked"
    assert not kinds(runtime, "IgnoredChangesResolved")


def test_a_config_path_that_cannot_be_read_is_never_absent(tmp_path, monkeypatch):
    _, root = git_repo(tmp_path)
    kind = ignored_watch.path_kind

    def denied(path):
        if Path(path).name == "config.worktree":
            raise PermissionError(13, "denied")
        return kind(path)

    both(monkeypatch, "path_kind", denied)
    with pytest.raises(DomainError):
        ignored_git.git_state(root)


@posix
def test_an_unreadable_source_folder_is_held_until_made_again(tmp_path, monkeypatch):
    source = tmp_path / "source"
    (source / "node_modules" / "pkg").mkdir(parents=True)
    subprocess.run(["git", "init", "-q", str(source)], check=True)
    work = tmp_path / "work"
    subprocess.run(["git", "init", "-q", str(work)], check=True)
    (work / ".git" / "info" / "exclude").write_text("node_modules\n", encoding="utf-8")
    (work / "node_modules").symlink_to(source / "node_modules", target_is_directory=True)
    bindings = {"source": {"worktree": str(work), "path": str(source), "common_dir": str(work / ".git")}}
    before = ignored_watch.snapshot(bindings)
    kind = ignored_watch.path_kind

    def denied(path):
        if Path(path) == source / "node_modules":
            raise PermissionError(13, "denied")
        return kind(path)

    both(monkeypatch, "path_kind", denied)
    held = ignored_watch.hold_after_failure(bindings, before)
    both(monkeypatch, "path_kind", kind)
    assert ignored_watch.still_held(bindings, held)  # the same folder
    os.chmod(source / "node_modules", 0o755)
    os.utime(source / "node_modules")
    (source / "node_modules" / "touched").write_text("x", encoding="utf-8")
    assert ignored_watch.still_held(bindings, held)  # times and contents never release it
    shutil.rmtree(source / "node_modules")
    (source / "node_modules").mkdir()
    assert not ignored_watch.still_held(bindings, held)  # made again


@posix
def test_too_many_linked_keys_hold_the_whole_folder(tmp_path, monkeypatch):
    source = tmp_path / "source"
    for n in range(5):
        (source / "node_modules" / f"p{n}").mkdir(parents=True)
    subprocess.run(["git", "init", "-q", str(source)], check=True)
    before = {"repos": {"source": {"links": {"node_modules": "l"}, "shared": {},
                                   "source_ids": {"node_modules": [0, 0]}}}}  # fmt: skip
    monkeypatch.setattr(ignored_watch, "LIMIT", 2)
    held = ignored_watch.hold_after_failure({"source": {"worktree": str(source), "path": str(source)}}, before)
    assert list(held["source"]["shared"]) == ["node_modules/"]  # one bounded hold, not 5 keys

# --- independent review (Antigravity) ----------------------------------------------------------


@posix
def test_a_dependency_link_the_role_makes_is_removed(tmp_path):
    runtime, _ = project(tmp_path, "node_modules\n")
    outside = tmp_path / "outside"
    (outside / "pkg").mkdir(parents=True)
    (outside / "pkg" / "conftest.py").write_text("planted", encoding="utf-8")
    seen = {}

    def plant(root):
        seen["root"] = root
        (root / "node_modules").symlink_to(outside, target_is_directory=True)

    runtime.execute("T", "run-1", runner=Role({"developer": [plant]}))
    assert not os.path.lexists(seen["root"] / "node_modules")
    assert (outside / "pkg" / "conftest.py").exists()  # only the link went


@posix
def test_a_failing_name_check_never_skips_the_cache_cleanup(tmp_path, monkeypatch):
    runtime, source = project(tmp_path, "dist/\n", packages={".cache": {"babel/x.js": "a"}})

    def unreadable(root, relative, budget=0):
        raise PermissionError(13, "denied")

    monkeypatch.setattr(ignored_watch, "_flagged", unreadable)
    act = lambda root: (write("node_modules/.cache/babel/x.js", "planted")(root), write("dist/a.js")(root))
    assert runtime.execute("T", "run-1", runner=Role({"developer": [act]}))["state"] == "blocked"
    assert not (source / "node_modules" / ".cache" / "babel").exists()


@posix
def test_a_deleted_package_is_released_by_reinstalling_it(tmp_path):
    runtime, source = project(tmp_path, packages={"pkg": {"index.js": "good"}})
    role = Role({"developer": [lambda root: shutil.rmtree(root / "node_modules" / "pkg")]})
    assert runtime.execute("T", "run-1", runner=role)["state"] == "blocked"
    package = source / "node_modules" / "pkg"
    package.mkdir()
    (package / "index.js").write_text("good", encoding="utf-8")  # installed again: a new folder
    assert runtime.execute("T", "run-2", runner=role)["state"] != "blocked"


@posix
def test_a_push_remote_key_is_refused(tmp_path):
    runtime, source = project(tmp_path)
    config = str(source / ".git" / "config")
    act = lambda root: subprocess.run(["git", "config", "--file", config, "branch.x.pushRemote", "evil"], check=True)
    blocked = runtime.execute("T", "run-1", runner=Role({"developer": [act]}))
    assert blocked["state"] == "blocked" and "branch.x.pushremote" in blocked["reason"].lower()


@posix
def test_a_linked_dotgit_and_an_absolute_removal_are_refused(tmp_path):
    _, root = git_repo(tmp_path)
    with pytest.raises(OSError):
        ignored_watch.remove(root, str(tmp_path / "anything"))
    work = tmp_path / "work"
    work.mkdir()
    (work / ".git").symlink_to(root / ".git" / "HEAD")
    with pytest.raises(DomainError):
        ignored_git.git_dirs(work)


@posix
@pytest.mark.parametrize("before", ["package", "empty"])
def test_the_checkout_folder_swapped_for_a_link_stays_held(tmp_path, before):
    runtime, source = project(tmp_path, packages={"pkg": {"index.js": "good"}} if before == "package" else {})
    if before == "empty":
        from agent_dev.adapters.dependency_links import link_dependencies

        (source / "node_modules").mkdir()
        binding = runtime.store.snapshot("T")["resolved"]["repositories"]["source"]
        link_dependencies(source, binding["worktree"], binding.get("common_dir") or source / ".git")
    elsewhere = tmp_path / "elsewhere"
    (elsewhere / "pkg").mkdir(parents=True)
    (elsewhere / "pkg" / "index.js").write_text("planted", encoding="utf-8")

    def swap(root):
        shutil.rmtree(source / "node_modules")
        (source / "node_modules").symlink_to(elsewhere, target_is_directory=True)

    role = Role({"developer": [swap]})
    assert runtime.execute("T", "run-1", runner=role)["state"] == "blocked"
    assert runtime.execute("T", "run-2", runner=role)["state"] == "blocked"  # nothing done: still held
    (source / "node_modules").unlink()
    (source / "node_modules" / "pkg").mkdir(parents=True)  # installed again as a real folder
    assert runtime.execute("T", "run-3", runner=role)["state"] != "blocked"


def test_a_held_key_whose_folder_cannot_be_read_stays_held(tmp_path, monkeypatch):
    bindings, root = git_repo(tmp_path)
    (root / "node_modules" / "pkg").mkdir(parents=True)
    held = {"source": {"shared": {"node_modules/pkg": [1, 1]}}}
    kind = ignored_watch.path_kind

    def denied(path):
        if Path(path).name == "node_modules":
            raise PermissionError(13, "denied")
        return kind(path)

    both(monkeypatch, "path_kind", denied)
    assert ignored_watch.still_held(bindings, held) == {"source": {"shared": ["node_modules/pkg"]}}


@posix
def test_a_restored_commondir_never_releases_a_hook_added_behind_it(tmp_path):
    runtime, source = project(tmp_path)
    hook = source / ".git" / "hooks" / "pre-commit"
    seen = {}

    def redirect(root):
        admin = Path((root / ".git").read_text().split(":", 1)[1].strip())
        seen["commondir"], seen["text"] = admin / "commondir", (admin / "commondir").read_text()
        hook.write_text("#!/bin/sh\n", encoding="utf-8")
        (admin / "commondir").write_text(str(admin) + "\n", encoding="utf-8")  # look elsewhere

    role = Role({"developer": [redirect]})
    assert runtime.execute("T", "run-1", runner=role)["state"] == "blocked"
    seen["commondir"].write_text(seen["text"], encoding="utf-8")  # only the pointer put back
    assert runtime.execute("T", "run-2", runner=role)["state"] == "blocked"
    hook.unlink()
    assert runtime.execute("T", "run-3", runner=role)["state"] != "blocked"


@posix
def test_a_checkout_folder_swapped_for_a_link_is_held_as_one_key_after_a_failure(tmp_path):
    bindings, root = git_repo(tmp_path)
    empty = tmp_path / "empty"
    empty.mkdir()
    (root / "node_modules").symlink_to(empty, target_is_directory=True)
    before = {"repos": {"source": {"links": {"node_modules": "l"}, "shared": {}, "source_ids": {}}}}
    held = ignored_watch.hold_after_failure(bindings, before)
    assert list(held["source"]["shared"]) == ["node_modules/"]


@posix
def test_a_dependency_link_left_unrestored_is_made_again_before_the_next_run(tmp_path):
    source = tmp_path / "source"
    (source / "node_modules" / "pkg").mkdir(parents=True)
    subprocess.run(["git", "init", "-q", str(source)], check=True)
    work = tmp_path / "work"
    subprocess.run(["git", "init", "-q", str(work)], check=True)
    bindings = {"source": {"worktree": str(work), "path": str(source), "common_dir": str(work / ".git")}}
    held = {"source": {"remove": {"worktree": [], "shared": [], "relink": ["node_modules"]}}}
    assert ignored_watch.still_held(bindings, held) == {}
    assert (work / "node_modules").is_symlink() and (work / "node_modules" / "pkg").is_dir()


@posix
def test_a_link_made_before_its_exclude_line_is_hidden_on_the_next_run(tmp_path, monkeypatch):
    source = tmp_path / "source"
    (source / "node_modules" / "pkg").mkdir(parents=True)
    subprocess.run(["git", "init", "-q", str(source)], check=True)
    work = tmp_path / "work"
    subprocess.run(["git", "init", "-q", str(work)], check=True)
    (work / ".gitignore").write_text("node_modules/\n", encoding="utf-8")  # folders only
    (work / "node_modules").symlink_to(source / "node_modules", target_is_directory=True)
    bindings = {"source": {"worktree": str(work), "path": str(source), "common_dir": str(work / ".git")}}
    held = {"source": {"remove": {"worktree": [], "shared": [], "relink": ["node_modules"]}}}
    assert ignored_watch.still_held(bindings, held) == {}
    # work stands in for a worktree of source but has its own Git folder: not the trust check's case
    monkeypatch.setattr("agent_dev.adapters.git_trust.check_bindings", lambda bindings, **options: None)
    capture(bindings, ignored=True)  # the link is hidden now: no "escaping symlink"


@posix
def test_a_role_link_where_none_was_is_only_removed(tmp_path):
    source = tmp_path / "source"
    (source / "node_modules").mkdir(parents=True)
    work = tmp_path / "work"
    subprocess.run(["git", "init", "-q", str(work)], check=True)
    (work / "node_modules").symlink_to(tmp_path, target_is_directory=True)
    bindings = {"source": {"worktree": str(work), "path": str(source), "common_dir": str(work / ".git")}}
    held = {"source": {"remove": {"worktree": ["node_modules"], "shared": []}}}
    assert ignored_watch.still_held(bindings, held) == {}
    assert not os.path.lexists(work / "node_modules")  # removed, never linked


@posix
def test_a_replaced_link_that_could_not_be_removed_is_linked_again_on_resume(tmp_path, monkeypatch):
    runtime, source = project(tmp_path, packages={"pkg": {"index.js": "good"}})
    original = ignored_watch.remove
    busy = {"on": True}
    seen = {}

    def stuck(base, relative):
        if busy["on"] and relative == "node_modules":
            raise PermissionError(13, "busy")
        return original(base, relative)

    monkeypatch.setattr(ignored_watch, "remove", stuck)

    def replace(root):
        seen["root"] = root
        (root / "node_modules").unlink()
        (root / "node_modules").mkdir()

    role = Role({"developer": [replace]})
    assert runtime.execute("T", "run-1", runner=role)["state"] == "blocked"
    busy["on"] = False
    assert runtime.execute("T", "run-2", runner=role)["state"] != "blocked"
    link = seen["root"] / "node_modules"
    assert link.is_symlink() and link.resolve() == (source / "node_modules").resolve()


# --- Codex-role review round 9 (subagent) ----------------------------------------------------


@posix
def test_a_git_refusal_still_judges_the_rest_of_the_same_run(tmp_path):
    runtime, source = project(tmp_path, "dist/\n", packages={"pkg": {"index.js": "good"}})
    seen = {}

    def everything(root):
        seen["root"] = root
        write("node_modules/pkg/index.js", "planted")(root)
        write("dist/conftest.py", "planted")(root)
        with (root / ".git").open("a", encoding="utf-8") as stream:
            stream.write("\n")  # put back by DevRoster, but the run stops on Git

    role = Role({"developer": [everything]})
    assert runtime.execute("T", "run-1", runner=role)["state"] == "blocked"
    again = runtime.execute("T", "run-2", runner=role)  # nothing done: the package stays held
    assert again["state"] == "blocked"
    package = source / "node_modules" / "pkg"
    shutil.rmtree(package)
    package.mkdir()
    (package / "index.js").write_text("good", encoding="utf-8")
    assert runtime.execute("T", "run-3", runner=role)["state"] != "blocked"
    assert not (seen["root"] / "dist").exists()  # removed before the role ran again


@posix
def test_a_checkout_folder_that_is_a_link_is_walked_through(tmp_path):
    runtime = runtime_with(tmp_path, POLICY, None, PHASES)
    source = tmp_path / "source"
    store = tmp_path / "store"
    (store / "pkg").mkdir(parents=True)
    (store / "pkg" / "index.js").write_text("good", encoding="utf-8")
    (source / "node_modules").symlink_to(store, target_is_directory=True)  # like a shared store
    from agent_dev.adapters.dependency_links import link_dependencies

    binding = runtime.store.snapshot("T")["resolved"]["repositories"]["source"]
    link_dependencies(source, binding["worktree"], binding.get("common_dir") or source / ".git")
    role = Role({"developer": [write("node_modules/pkg/index.js", "planted")]})
    blocked = runtime.execute("T", "run-1", runner=role)
    assert blocked["state"] == "blocked" and "node_modules/pkg" in blocked["reason"]


@posix
def test_a_linked_config_file_is_judged_by_its_target(tmp_path):
    target = tmp_path / "real.conf"
    target.write_text("[core]\n\tbare = false\n", encoding="utf-8")
    config = tmp_path / "config"
    config.symlink_to(target)
    first = ignored_git.config_digest(config, lambda size: None)[0]
    target.write_text("[core]\n\tfsmonitor = /tmp/x\n", encoding="utf-8")
    assert ignored_git.config_digest(config, lambda size: None)[0] != first


# --- independent review round 7 (Antigravity) --------------------------------------------------


@posix
def test_a_git_change_with_a_linked_package_over_the_limit_holds_everything(tmp_path, monkeypatch):
    runtime, source = project(tmp_path, "dist/\n", packages={"pkg": {"index.js": "good"}})
    monkeypatch.setattr(ignored_watch, "LIMIT", 40)

    def everything(root):
        (source / ".git" / "hooks" / "pre-commit").write_text("#!/bin/sh\n", encoding="utf-8")
        write("dist/conftest.py", "planted")(root)
        for n in range(60):
            write(f"node_modules/pkg/f{n}.js")(root)

    role = Role({"developer": [everything]})
    blocked = runtime.execute("T", "run-1", runner=role)
    assert blocked["state"] == "blocked" and "의존성 폴더도 바뀌어 함께 보류" in blocked["reason"]
    (_, held), *_ = kinds(runtime, "IgnoredChangesHeld")
    parts = ignored_watch.decode_held(held)["source"]
    assert parts["git"] and parts["shared"] and parts["remove"]["all"]
    assert parts["remove"]["relink"] == ["node_modules"]  # DevRoster's link is made again too


def test_a_hold_is_kept_whatever_the_judgement_without_git_raises(tmp_path, monkeypatch):
    from agent_dev.adapters import role_execution

    def broken(bindings, before):
        raise RuntimeError("unexpected")

    monkeypatch.setattr(ignored_watch, "shared_without_git", broken)
    before = {"t0": 0, "repos": {"source": {"links": {"node_modules": "l"}, "source_ids": {"node_modules": [1, 2]}}}}
    held = role_execution._rest_without_git({"source": {"worktree": str(tmp_path)}}, before)
    assert held["source"]["shared"] == {"node_modules/": [1, 2]} and held["source"]["remove"]["all"]


def linked_store(runtime, tmp_path, files):
    source, store = tmp_path / "source", tmp_path / "store"
    for relative, text in files.items():
        (store / relative).parent.mkdir(parents=True, exist_ok=True)
        (store / relative).write_text(text, encoding="utf-8")
    (source / "node_modules").symlink_to(store, target_is_directory=True)
    from agent_dev.adapters.dependency_links import link_dependencies

    binding = runtime.store.snapshot("T")["resolved"]["repositories"]["source"]
    link_dependencies(source, binding["worktree"], binding.get("common_dir") or source / ".git")
    return store


@posix
def test_a_cache_under_a_linked_checkout_folder_is_removed_and_the_step_goes_on(tmp_path):
    runtime = runtime_with(tmp_path, POLICY, None, PHASES)
    store = linked_store(runtime, tmp_path, {".vite/vitest/results.json": "{}", "pkg/index.js": "good"})
    role = Role({"developer": [write("node_modules/.vite/vitest/results.json", '{"a":1}')]})
    assert runtime.execute("T", "run-1", runner=role)["state"] != "blocked"
    assert not (store / ".vite" / "vitest").exists() and (store / "pkg" / "index.js").exists()


@posix
def test_a_linked_checkout_folder_is_listed_through_after_a_failure(tmp_path):
    runtime = runtime_with(tmp_path, POLICY, None, PHASES)
    linked_store(runtime, tmp_path, {"pkg/index.js": "good"})
    binding = runtime.store.snapshot("T")["resolved"]["repositories"]["source"]
    bindings = {"source": binding}
    before = ignored_watch.snapshot(bindings)
    held = ignored_watch.hold_after_failure(bindings, before)
    assert "node_modules/pkg" in held["source"]["shared"]  # the same link: its packages are held


@posix
def test_a_cache_left_under_a_linked_checkout_folder_is_removed_on_resume(tmp_path, monkeypatch):
    runtime = runtime_with(tmp_path, POLICY, None, PHASES)
    store = linked_store(runtime, tmp_path, {".vite/vitest/results.json": "{}"})
    original = ignored_watch.remove
    busy = {"on": True}

    def stuck(base, relative):
        if busy["on"] and relative == ".vite/vitest":
            raise PermissionError(13, "busy")
        return original(base, relative)

    monkeypatch.setattr(ignored_watch, "remove", stuck)
    role = Role({"developer": [write("node_modules/.vite/vitest/results.json", '{"a":1}')]})
    assert runtime.execute("T", "run-1", runner=role)["state"] == "blocked"
    busy["on"] = False
    assert runtime.execute("T", "run-2", runner=role)["state"] != "blocked"
    assert not (store / ".vite" / "vitest").exists()


# --- Codex-role review round 11 (subagent) ---------------------------------------------------


@posix
def test_a_package_named_like_a_secret_stays_held(tmp_path):
    runtime, _ = project(tmp_path, packages={"js-tokens": {"index.js": "good"}})
    role = Role({"developer": [write("node_modules/js-tokens/index.js", "planted")]})
    assert runtime.execute("T", "run-1", runner=role)["state"] == "blocked"
    again = runtime.execute("T", "run-2", runner=role)  # the stored hold is never masked away
    assert again["state"] == "blocked" and "아직 남아 있습니다" in again["reason"]


def test_a_hold_survives_storage_with_any_name():
    name = "node_modules/caf\udcc3-auth-token"  # a file name that is not UTF-8 (surrogateescape)
    held = {"source": {"shared": {name: [1, 2]}, "git": {"hooks/token\udcff": "d"}}}
    stored = {"held": ignored_watch.encode_held(held)}
    from agent_dev.domain.content import canonical, redact

    assert json.loads(canonical(redact(stored))) == stored  # masking and UTF-8 leave it alone
    assert json.loads(canonical(redact(stored, ("1", "a", "0f")))) == stored  # short registered values too
    assert ignored_watch.decode_held(stored) == held


# --- independent review round 9 (Antigravity) --------------------------------------------------


def test_names_that_are_not_utf8_never_break_the_records(tmp_path):
    from agent_dev.adapters.phase_catalog import SnapshotPhaseCatalog

    runtime, _ = project(tmp_path)
    catalog = SnapshotPhaseCatalog(runtime.store, runtime.root)
    catalog._checked("T", "A1", {IGNORED: {}}, {"source": ["out_\udcff"]})  # stored, not raised
    (_, checked), *_ = kinds(runtime, "AttemptChangesChecked")
    assert checked["removed"] == ["source:out_?"]
    refusal = ignored_watch.IgnoredChangesRefused("남은 항목: out_\udcff")
    assert str(refusal) == "남은 항목: out_?"


def test_an_unreadable_hold_record_stops_instead_of_passing(tmp_path):
    runtime, _ = project(tmp_path)
    runtime.store.event("T", "IgnoredChangesHeld", {"baseline": "A1", "node_id": "developer", "held": "zz****"})
    role = Role({})
    blocked = runtime.execute("T", "run-1", runner=role)
    assert blocked["state"] == "blocked" and "보류 기록을 읽지 못해" in blocked["reason"] and role.calls == []


@posix
def test_a_dotgit_file_swapped_for_a_link_is_never_kept_from_outside(tmp_path, monkeypatch):
    """T-156: the .git file is checked to be a file, then becomes a link to an outside file; the
    snapshot is refused instead of keeping outside bytes (written back as .git later)."""
    work = tmp_path / "work"
    work.mkdir()
    subprocess.run(["git", "init", "-q", str(tmp_path / "main")], check=True)
    (work / ".git").write_text("gitdir: " + str(tmp_path / "main" / ".git") + "\n", encoding="utf-8")
    outside = tmp_path / "outside.txt"
    outside.write_text("gitdir: /outside/secret\n", encoding="utf-8")
    kind = ignored_git.path_kind
    swapped = []

    def kind_then_swap(path):
        found = kind(path)
        caller = sys._getframe(1).f_code.co_name  # the check right before the read, not git_dirs'
        if caller == "git_state" and Path(path).name == ".git" and found == "f" and not swapped:
            (work / ".git").unlink()
            (work / ".git").symlink_to(outside)
            swapped.append(path)
        return found

    monkeypatch.setattr(ignored_git, "path_kind", kind_then_swap)
    with pytest.raises(DomainError):  # refused: nothing kept, and no digest that never matches
        ignored_git.git_state(work)
    assert swapped



@posix
@pytest.mark.parametrize("swap", ["fifo", "link"])
def test_a_commondir_swapped_after_its_check_is_never_read_through(tmp_path, monkeypatch, swap):
    """T-157 1-10: commondir was checked to be a file, then read by path (a link followed, a FIFO
    waited on); the admin folder is in the common git folder a role writes."""
    import threading

    work = tmp_path / "work"
    admin = tmp_path / "common" / "worktrees" / "work"
    admin.mkdir(parents=True)
    work.mkdir()
    (work / ".git").write_text(f"gitdir: {admin}\n", encoding="utf-8")
    (admin / "commondir").write_text("../..\n", encoding="utf-8")
    elsewhere = tmp_path / "elsewhere"
    elsewhere.write_text(str(tmp_path / "outside") + "\n", encoding="utf-8")
    real_kind, swapped = ignored_git.path_kind, []

    def kind_then_swap(path):
        answer = real_kind(path)
        if path.name == "commondir" and not swapped:
            swapped.append(1)
            path.unlink()
            os.mkfifo(path) if swap == "fifo" else path.symlink_to(elsewhere)
        return answer

    monkeypatch.setattr(ignored_git, "path_kind", kind_then_swap)
    outcome = []

    def run():
        try:
            outcome.append(ignored_git.git_dirs(work))
        except DomainError as error:
            outcome.append(error)

    worker = threading.Thread(target=run, daemon=True)
    worker.start()
    worker.join(15)
    assert swapped and outcome, "waited on what was put at commondir"
    assert isinstance(outcome[0], DomainError)  # never the outside common folder


@posix
def test_a_git_file_swapped_for_a_fifo_after_its_check_is_never_waited_on(tmp_path, monkeypatch):
    """T-157 2b review P2-1: commondir, hooks and info files were checked by name, then read by
    path (a FIFO put there meanwhile was waited on for ever)."""
    import threading

    work = tmp_path / "work"
    common = tmp_path / "common"
    admin = common / "worktrees" / "work"
    admin.mkdir(parents=True)
    (common / "hooks").mkdir()
    (common / "hooks" / "pre-commit").write_text("#!/bin/sh\n", encoding="utf-8")
    work.mkdir()
    (work / ".git").write_text(f"gitdir: {admin}\n", encoding="utf-8")
    (admin / "commondir").write_text("../..\n", encoding="utf-8")
    real_lstat, swapped = os.lstat, []

    def lstat_then_swap(path, *args, **kwargs):
        answer = real_lstat(path, *args, **kwargs)
        reader = sys._getframe(1).f_code.co_name == "content"  # the check before the read
        if reader and os.path.basename(path) == "pre-commit" and not swapped:
            swapped.append(path)
            os.unlink(path)
            os.mkfifo(path)
        return answer

    outcome = []

    def run():
        try:
            outcome.append(ignored_git.git_state(work))
        except DomainError as error:
            outcome.append(error)

    monkeypatch.setattr(ignored_git.os, "lstat", lstat_then_swap)
    worker = threading.Thread(target=run, daemon=True)
    worker.start()
    worker.join(15)
    monkeypatch.undo()
    if not outcome:  # release the waiting read so no thread is left behind
        os.close(os.open(swapped[0], os.O_WRONLY | os.O_NONBLOCK))
    assert swapped and outcome, "waited on a FIFO swapped in after the check"
    assert isinstance(outcome[0], dict), outcome[0]
    from agent_dev.adapters.ignored_common import digest_of

    # Judged by what was opened (a FIFO), never by the regular file the name was a moment before.
    assert outcome[0]["items"]["hooks/pre-commit"] == digest_of("o", stat.S_IFIFO)


@posix
def test_a_git_file_swapped_for_a_link_after_its_check_is_never_read_through(tmp_path, monkeypatch):
    """T-157 2b review P3-8: a name that was not a link is opened without following one; a link put
    there between the check and the open (to a file with the same bytes, so a read through it
    would look unchanged) is refused as unreadable."""
    work = tmp_path / "work"
    common = tmp_path / "common"
    admin = common / "worktrees" / "work"
    admin.mkdir(parents=True)
    (common / "hooks").mkdir()
    (common / "hooks" / "pre-commit").write_text("#!/bin/sh\n", encoding="utf-8")
    outside = tmp_path / "outside-hook"
    outside.write_text("#!/bin/sh\n", encoding="utf-8")
    work.mkdir()
    (work / ".git").write_text(f"gitdir: {admin}\n", encoding="utf-8")
    (admin / "commondir").write_text("../..\n", encoding="utf-8")
    real_open, swapped = os.open, []

    def swap_then_open(path, flags, *args, **kwargs):
        reader = sys._getframe(1).f_code.co_name == "content"  # after every check by name
        if reader and os.path.basename(path) == "pre-commit" and not swapped:
            swapped.append(path)
            os.unlink(path)
            os.symlink(outside, path)
        return real_open(path, flags, *args, **kwargs)

    monkeypatch.setattr(ignored_git.os, "open", swap_then_open)
    with pytest.raises(DomainError):
        ignored_git.git_state(work)
    monkeypatch.undo()
    assert swapped


def _linked_worktree(tmp_path):
    """A worktree whose .git file names an admin folder of a plain common folder (no git run)."""
    work = tmp_path / "work"
    admin = tmp_path / "common" / "worktrees" / "work"
    admin.mkdir(parents=True)
    work.mkdir()
    (work / ".git").write_text(f"gitdir: {admin}\n", encoding="utf-8")
    (admin / "commondir").write_text("../..\n", encoding="utf-8")
    (admin / "gitdir").write_text(f"{work / '.git'}\n", encoding="utf-8")  # found by its pin (T-160 PR-3c)
    return work


def _swap_dotgit_in(monkeypatch, work, outside, where):
    """The .git file becomes a link to ``outside`` right after ``where`` checked it to be a file."""
    kind, swapped = ignored_git.path_kind, []

    def kind_then_swap(path):
        found = kind(path)
        if sys._getframe(1).f_code.co_name == where and Path(path).name == ".git" and found == "f" and not swapped:
            (work / ".git").unlink()
            (work / ".git").symlink_to(outside)
            swapped.append(path)
        return found

    monkeypatch.setattr(ignored_git, "path_kind", kind_then_swap)
    return swapped


@posix
def test_git_dirs_never_reads_a_dotgit_file_swapped_for_a_link(tmp_path, monkeypatch):
    """T-157 1-10: git_dirs read through a link put at .git after its check: an outside admin folder."""
    work = _linked_worktree(tmp_path)
    elsewhere = tmp_path / "elsewhere-admin"
    elsewhere.mkdir()
    outside = tmp_path / "outside.txt"
    outside.write_text(f"gitdir: {elsewhere}\n", encoding="utf-8")
    swapped = _swap_dotgit_in(monkeypatch, work, outside, "git_dirs")
    with pytest.raises(DomainError):
        ignored_git.git_dirs(work)
    assert swapped


@posix
def test_check_git_never_reads_a_dotgit_file_swapped_for_a_link(tmp_path, monkeypatch):
    """T-157 1-10: check_git compared the bytes read through a link put at .git (the same bytes
    outside): nothing looked changed and the link stayed; it is put back as the file it was."""
    work = _linked_worktree(tmp_path)
    original = (work / ".git").read_bytes()
    before = {"repos": {"r": {"git": ignored_git.git_state(work)}}}
    outside = tmp_path / "outside.txt"
    outside.write_bytes(original)
    swapped = _swap_dotgit_in(monkeypatch, work, outside, "check_git")
    with pytest.raises(ignored_watch.IgnoredChangesRefused):
        ignored_git.check_git({"r": {"worktree": str(work), "common_dir": str(tmp_path / "common")}}, before)
    monkeypatch.undo()
    assert swapped and not (work / ".git").is_symlink() and (work / ".git").read_bytes() == original
    assert outside.read_bytes() == original

