"""Attempts that never reached their check (T-31 part 2, D5): judged stretch by stretch before the
next run — a refusal inside a call, a format repair that changed files, an error.

Real git repositories and the real workflow with a fake runner, as in test_ignored_changes.
"""

import json
from pathlib import Path

from test_budget_pause import runtime_with
from test_ignored_changes import POLICY, kinds, project, write

from agent_dev.domain.contracts import PhaseResult
from agent_dev.domain.control_format import REPAIR_CHANGED_FILES
from agent_dev.domain.errors import DomainError, ErrorCode

PASS = '```json\n{"handoff_status":"pass","summary":"done"}\n```'
PHASES = [{"id": "developer", "capabilities": ["code.write"]}]


class Calls:
    """``plan``: per call, (action on the worktree, what to return or raise)."""

    def __init__(self, plan):
        self.plan, self.calls = list(plan), []

    def execute(self, request):
        self.calls.append(request.purpose if hasattr(request, "purpose") else "")
        root = Path(json.loads(request.context)["repositories"]["source"]["worktree"])
        action, outcome = self.plan.pop(0) if self.plan else (None, PASS)
        if action:
            action(root)
        if isinstance(outcome, BaseException):
            raise outcome
        return PhaseResult(outcome, provider="codex_cli", resume_session="codex_cli:S1")


def worktree(runtime):
    return Path(runtime.store.snapshot("T")["resolved"]["repositories"]["source"]["worktree"])


REFUSED_IN_CALL = DomainError(ErrorCode.POLICY_VIOLATION, "refused inside the call")


def test_a_change_refused_inside_the_call_is_put_back_on_the_next_run(tmp_path):
    runtime = runtime_with(tmp_path, POLICY, None, PHASES)
    runner = Calls([(write("package.json", "{}"), REFUSED_IN_CALL)])
    first = runtime.execute("T", "run-1", runner=runner)
    assert first["state"] == "blocked"
    runtime.execute("T", "run-2", runner=runner)
    assert not (worktree(runtime) / "package.json").exists()  # put back before the role ran again
    held = [p for k, p in kinds(runtime, "RefusedChangesHeld")]
    assert held and held[0]["paths"] == {"source": ["package.json"]}
    copies = list((worktree(runtime).parent / ".attempts").glob("*-refused/source/package.json"))
    assert copies and copies[0].read_text() == "{}"


def test_allowed_work_of_a_failed_attempt_is_kept(tmp_path):
    runtime = runtime_with(tmp_path, POLICY, None, PHASES)
    runner = Calls([(write("source.txt", "developer work"), REFUSED_IN_CALL)])
    runtime.execute("T", "run-1", runner=runner)
    runtime.execute("T", "run-2", runner=runner)
    assert (worktree(runtime) / "source.txt").read_text() == "developer work"
    assert not kinds(runtime, "RefusedChangesHeld")


def test_a_shared_dependency_changed_before_an_error_stops_the_next_run_before_the_ai(tmp_path):
    runtime, _ = project(tmp_path, packages={"pkg": {"index.js": "good"}})
    runner = Calls([(write("node_modules/pkg/index.js", "planted"), REFUSED_IN_CALL)])
    runtime.execute("T", "run-1", runner=runner)
    calls = len(runner.calls)
    again = runtime.execute("T", "run-2", runner=runner)
    assert again["state"] == "blocked" and "연결한 의존성 폴더를 바꿨습니다" in again["reason"]
    assert len(runner.calls) == calls


def test_build_output_of_a_failed_attempt_is_removed_and_the_next_run_goes_on(tmp_path):
    runtime, _ = project(tmp_path, "dist/\n")
    runner = Calls([(write("dist/conftest.py", "planted"), REFUSED_IN_CALL)])
    runtime.execute("T", "run-1", runner=runner)
    assert runtime.execute("T", "run-2", runner=runner)["state"] != "blocked"
    assert not (worktree(runtime) / "dist").exists()


def test_a_format_repair_that_changed_files_is_undone_and_the_first_call_kept(tmp_path):
    runtime = runtime_with(tmp_path, POLICY, None, PHASES)
    runner = Calls([
        (write("source.txt", "developer work"), "no control block here"),  # format error: repaired
        (write("other.txt", "written by the repair"), PASS),  # the repair changes a file
    ])  # fmt: skip
    first = runtime.execute("T", "run-1", runner=runner)
    assert first["state"] == "blocked" and first["reason"] == REPAIR_CHANGED_FILES
    runtime.execute("T", "run-2", runner=runner)
    root = worktree(runtime)
    assert not (root / "other.txt").exists()  # the repair's stretch is readonly
    assert (root / "source.txt").read_text() == "developer work"  # the first call's work stays


def test_a_change_in_one_failed_attempt_and_its_undoing_in_the_next_end_clean(tmp_path):
    runtime = runtime_with(tmp_path, POLICY, None, PHASES)
    runner = Calls([
        (write("package.json", "evil"), REFUSED_IN_CALL),
        (lambda root: (root / "package.json").write_text("{}", encoding="utf-8"), REFUSED_IN_CALL),
    ])  # fmt: skip
    runtime.execute("T", "run-1", runner=runner)  # stretch 1: none → evil
    runtime.execute("T", "run-2", runner=runner)  # (judged first) then stretch 2 → {}
    runtime.execute("T", "run-3", runner=runner)
    assert not (worktree(runtime) / "package.json").exists()


# --- Codex round 1 ----------------------------------------------------------------------------


def test_a_format_repair_that_changed_an_allowed_file_is_undone(tmp_path):
    runtime = runtime_with(tmp_path, POLICY, None, PHASES)
    runner = Calls([
        (write("source.txt", "developer work"), "no control block here"),
        (write("source.txt", "changed by the repair"), PASS),  # allowed for the node, not for a repair
    ])  # fmt: skip
    assert runtime.execute("T", "run-1", runner=runner)["state"] == "blocked"
    runtime.execute("T", "run-2", runner=runner)
    assert (worktree(runtime) / "source.txt").read_text() == "developer work"


def test_a_change_made_and_undone_inside_one_unchecked_chain_is_put_back(tmp_path):
    runtime = runtime_with(tmp_path, POLICY, None, PHASES)
    runner = Calls([
        (write("package.json", "evil"), "no control block here"),  # stretch 1: none → evil
        (lambda root: (root / "package.json").unlink(), PASS),  # stretch 2 (repair): evil → none
    ])  # fmt: skip
    assert runtime.execute("T", "run-1", runner=runner)["state"] == "blocked"
    runtime.execute("T", "run-2", runner=runner)
    root = worktree(runtime)
    assert not (root / "package.json").exists()
    held = [p["baseline"] for k, p in kinds(runtime, "RefusedChangesHeld")]
    assert len(held) == 2 and held[0].endswith("-repair")  # the latest stretch is held first


class Crash(BaseException):
    """The process dies mid-call: the attempt is left running, then found interrupted."""


def test_an_interrupted_format_repair_is_judged_as_readonly(tmp_path):
    import pytest

    runtime = runtime_with(tmp_path, POLICY, None, PHASES)
    runner = Calls([
        (write("source.txt", "developer work"), "no control block here"),
        (write("source.txt", "changed by the repair"), Crash()),
    ])  # fmt: skip
    with pytest.raises(Crash):
        runtime.execute("T", "run-1", runner=runner)
    stopped = runtime.execute("T", "run-2", runner=runner)
    assert stopped["state"] == "blocked" and "INTERRUPTED_CHANGES" in (stopped.get("reason") or "") + str(stopped)
    runtime.execute("T", "run-3", runner=runner)
    assert (worktree(runtime) / "source.txt").read_text() == "developer work"


# --- Codex round 2 ----------------------------------------------------------------------------


def test_an_interrupted_repair_that_restored_the_start_value_still_counts(tmp_path):
    import pytest

    runtime = runtime_with(tmp_path, POLICY, None, PHASES)
    runner = Calls([
        (write("source.txt", "developer work"), "no control block here"),
        (write("source.txt", "base"), Crash()),  # the repair puts the first value back
    ])  # fmt: skip
    with pytest.raises(Crash):
        runtime.execute("T", "run-1", runner=runner)
    stopped = runtime.execute("T", "run-2", runner=runner)
    assert stopped["state"] == "blocked"  # not "nothing changed"
    runtime.execute("T", "run-3", runner=runner)
    assert (worktree(runtime) / "source.txt").read_text() == "developer work"


def test_the_copy_made_at_the_stop_survives_putting_back_several_stretches(tmp_path):
    import pytest

    runtime = runtime_with(tmp_path, POLICY, None, PHASES)
    runner = Calls([
        (write("package.json", "B"), "no control block here"),
        (write("package.json", "C"), Crash()),
    ])  # fmt: skip
    with pytest.raises(Crash):
        runtime.execute("T", "run-1", runner=runner)
    runtime.execute("T", "run-2", runner=runner)
    runtime.execute("T", "run-3", runner=runner)
    root = worktree(runtime)
    assert not (root / "package.json").exists()
    copies = list((root.parent / ".attempts").glob("*-interrupted/source/package.json"))
    assert [c.read_text() for c in copies] == ["C"]  # what was there at the stop


def test_no_stretch_is_put_back_unless_every_stretch_can_be(tmp_path, monkeypatch):
    """T-160 PR-2b: an earlier stretch that would stop (a 0.5.0 baseline through a Git filter)
    stops the latest one too, before it writes."""
    import subprocess

    import pytest

    from agent_dev.adapters import role_execution

    runtime = runtime_with(tmp_path, POLICY, None, PHASES)
    runner = Calls([
        (write("package.json", "B"), "no control block here"),
        (write("package.json", "C"), Crash()),
    ])  # fmt: skip
    with pytest.raises(Crash):
        runtime.execute("T", "run-1", runner=runner)
    runtime.execute("T", "run-2", runner=runner)
    real = role_execution.restorable

    def earliest_stops(bindings, baseline, changed):
        root, tree = bindings["source"]["worktree"], baseline["trees"]["source"]
        held = subprocess.run(["git", "-C", root, "cat-file", "-e", f"{tree}:package.json"], check=False, capture_output=True)
        if held.returncode:  # the first stretch started before package.json existed
            raise role_execution.FilteredPaths("package.json")
        return real(bindings, baseline, changed)

    monkeypatch.setattr(role_execution, "restorable", earliest_stops)
    stopped = runtime.execute("T", "run-3", runner=runner)
    assert stopped["state"] == "blocked" and "Git 필터" in stopped["reason"]
    assert (worktree(runtime) / "package.json").read_text() == "C"  # as at the stop: nothing put back


# --- Antigravity (part 2) ---------------------------------------------------------------------


def test_reinstalling_the_whole_folder_releases_a_failed_attempts_hold(tmp_path):
    import shutil

    runtime, source = project(tmp_path, packages={"pkg": {"index.js": "good"}, "other": {"index.js": "o"}})
    runner = Calls([(write("node_modules/pkg/index.js", "planted"), REFUSED_IN_CALL)])
    runtime.execute("T", "run-1", runner=runner)
    assert runtime.execute("T", "run-2", runner=runner)["state"] == "blocked"
    modules = source / "node_modules"
    shutil.rmtree(modules)  # rm -rf node_modules && npm ci: every package made again
    for name in ("pkg", "other"):
        (modules / name).mkdir(parents=True)
        (modules / name / "index.js").write_text("good", encoding="utf-8")
    from agent_dev.adapters.dependency_links import link_dependencies

    binding = runtime.store.snapshot("T")["resolved"]["repositories"]["source"]
    link_dependencies(source, binding["worktree"], binding.get("common_dir") or source / ".git")
    assert runtime.execute("T", "run-3", runner=runner)["state"] != "blocked"


# --- Codex round 3 ----------------------------------------------------------------------------


def test_a_crash_while_recording_a_recovery_leaves_nothing_half_written(tmp_path, monkeypatch):
    from agent_dev.adapters.state.sqlite import store

    runtime = runtime_with(tmp_path, POLICY, None, PHASES)
    runner = Calls([
        (write("package.json", "evil"), "no control block here"),  # stretch 1: none → evil
        (lambda root: (root / "package.json").unlink(), PASS),  # stretch 2 (repair): evil → none
    ])  # fmt: skip
    assert runtime.execute("T", "run-1", runner=runner)["state"] == "blocked"
    original, seen = store.WorkflowRepository._event, []

    def crash_on_the_second_check(self, connection, aggregate_id, kind, payload):
        if kind == "AttemptChangesChecked" and payload.get("source") == "recovery":
            seen.append(kind)
            if len(seen) == 2:
                raise RuntimeError("process killed while recording")
        return original(self, connection, aggregate_id, kind, payload)

    monkeypatch.setattr(store.WorkflowRepository, "_event", crash_on_the_second_check)
    import pytest

    with pytest.raises(RuntimeError):
        runtime.execute("T", "run-2", runner=runner)  # dies in the middle of recording
    assert not [p for k, p in kinds(runtime, "AttemptChangesChecked") if p.get("source") == "recovery"]
    assert not kinds(runtime, "RefusedChangesHeld")  # the holds went with the failed batch
    monkeypatch.setattr(store.WorkflowRepository, "_event", original)
    runtime.execute("T", "run-3", runner=runner)
    assert not (worktree(runtime) / "package.json").exists()  # judged again whole, never brought back


def test_a_crash_while_recording_the_normal_check_leaves_nothing_half_written(tmp_path, monkeypatch):
    from agent_dev.adapters.state.sqlite import store

    runtime = runtime_with(tmp_path, POLICY, None, PHASES)
    runner = Calls([
        (write("package.json", "evil"), "no control block here"),  # out of scope, then a format error
        (None, PASS),  # the repair changes nothing: the node goes on to its check
    ])  # fmt: skip
    original = store.WorkflowRepository._event

    def crash_on_the_repair_check(self, connection, aggregate_id, kind, payload):
        if kind == "AttemptChangesChecked" and str(payload.get("baseline", "")).endswith("-repair"):
            raise RuntimeError("process killed while recording")
        return original(self, connection, aggregate_id, kind, payload)

    monkeypatch.setattr(store.WorkflowRepository, "_event", crash_on_the_repair_check)
    try:
        first = runtime.execute("T", "run-1", runner=runner)
    except RuntimeError:
        first = {"state": "crashed"}
    assert first["state"] != "verifying", first
    assert not kinds(runtime, "AttemptChangesChecked") and not kinds(runtime, "RefusedChangesHeld")
    monkeypatch.setattr(store.WorkflowRepository, "_event", original)
    for run in ("run-2", "run-3", "run-4"):
        runtime.execute("T", run, runner=runner)
        assert not (worktree(runtime) / "package.json").exists() or run == "run-2"
    assert not (worktree(runtime) / "package.json").exists()
