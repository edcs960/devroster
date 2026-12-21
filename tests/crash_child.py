"""Child side of the crash injection tests (T-54): python crash_child.py <scenario.json>.

Opens the test's workspace, wraps the scenario's one named point in this process only, and calls a
real entry point. At the point: marker file, then ``os._exit(77)`` ("exit") or wait for the wake
file ("pause"). Reaching the end without the point exits 0, which the test reports as a failure.
"""

import json
import os
import sys
import time
from pathlib import Path

scenario = json.loads(Path(sys.argv[1]).read_text(encoding="utf-8"))
crash = Path(scenario["crash_dir"])

import crash_harness as harness


def unexpected(what):
    (crash / "unexpected").write_text(what, encoding="utf-8")
    os._exit(harness.UNEXPECTED)


harness.install_blocks(setattr, unexpected, allow=scenario.get("allow_dir"))


def reach(point):
    (crash / f"{point}.reached").write_text("", encoding="utf-8")
    if scenario["action"] == "exit":
        os._exit(harness.CRASHED)
    wake, deadline = crash / f"{point}.resume", time.monotonic() + harness.WAIT
    while not wake.exists():
        if time.monotonic() > deadline:
            os._exit(harness.NEVER_WOKEN)
        time.sleep(0.02)


def targets():
    """Each named point: (owner, attribute, when, test(args, kwargs, result)). ``when`` is
    "before" or "after" the original call; "finally" also stops when the call raised."""
    from agent_dev.adapters import (
        guarded_verification,
        phase_catalog,
        role_execution,
        verification,
        worktrees,
    )
    from agent_dev.adapters.publishing import PublishAdapter
    from agent_dev.adapters.state.sqlite.safety import ExecutionSafety
    from agent_dev.adapters.state.sqlite.store import WorkflowRepository
    from agent_dev.application.workflow import WorkflowCoordinator
    from agent_dev.runners import process
    from agent_dev.scm import git_publish

    want = scenario.get("match", {})
    phase = want.get("phase")
    return {
        "runner": (harness.Runner, "wrote", "after", lambda a, k, r: phase in (None, a[1])),
        "finish_attempt": (WorkflowRepository, "finish_attempt", "after", lambda a, k, r: a[2] == want.get("state", "passed")),
        "begin_attempt": (WorkflowRepository, "begin_attempt", "before", lambda a, k, r: phase in (None, a[2])),
        "phase_started": (WorkflowRepository, "_event", "after", lambda a, k, r: a[3] == "PhaseStarted"),
        "coordinator": (WorkflowCoordinator, "execute", "after", lambda a, k, r: True),
        "aggregate_gates": (verification, "aggregate_gates", "after", lambda a, k, r: True),
        "transition_task": (verification, "transition_task", "before", lambda a, k, r: True),
        "run_gate": (guarded_verification, "run_gate", "after", lambda a, k, r: True),
        "record_events": (phase_catalog.SnapshotPhaseCatalog, "record_events", "after",
                          lambda a, k, r: any(e[0] == "RefusedChangesHeld" for e in a[2])),
        "restore_paths": (role_execution, "restore_paths", "after", lambda a, k, r: True),
        "run_cli": (process, "run_cli", "finally", lambda a, k, r: True),
        "link_dependencies": (worktrees, "link_dependencies", "before", lambda a, k, r: True),
        "run_git": (git_publish, "run_git", "after", lambda a, k, r: harness.git_subcommand(a[1]) == want.get("git")),
        "gh": (harness.FileGh, "__call__", "after", lambda a, k, r: a[1][:2] == ["pr", "create"]),
        "fast_forward": (PublishAdapter, "_merge_locally", "after", lambda a, k, r: True),
        "generator": (harness, "studio_generator", "before", lambda a, k, r: True),
        "verify_returned": (verification.VerificationAdapter, "verify", "after", lambda a, k, r: True),
        "drift_lease_taken": (ExecutionSafety, "acquire", "after", lambda a, k, r: str(a[1]).startswith("drift:")),
        "drift_before_lease": (ExecutionSafety, "acquire", "before", lambda a, k, r: str(a[1]).startswith("drift:")),
        "drift_generator": (harness, "drift_generator", "before", lambda a, k, r: True),
        "user_approval": (WorkflowRepository, "_event", "after", lambda a, k, r: a[3] == "UserApproval"),
        "foreign": (PublishAdapter, "_foreign", "before",
                    lambda a, k, r: bool(a[0].store.db.rows("SELECT 1 FROM events WHERE kind='LocalCommitCreated'"))),
    }  # fmt: skip


def wrap(point):
    owner, name, when, test = targets()[point]
    original, done = getattr(owner, name), []

    def wrapper(*args, **kwargs):
        if when == "before" and not done and test(args, kwargs, None):
            done.append(1)
            reach(point)
        if when == "finally":
            try:
                return original(*args, **kwargs)
            finally:
                if not done:
                    done.append(1)
                    reach(point)
        result = original(*args, **kwargs)
        if when == "after" and not done and test(args, kwargs, result):
            done.append(1)
            reach(point)
        return result

    setattr(owner, name, wrapper)


if scenario["entry"] == "env":  # the harness's own check: names only, never values
    (crash / "env-names").write_text("\n".join(sorted(os.environ)), encoding="utf-8")
    sys.exit(0)
if scenario.get("point") in targets():
    wrap(scenario["point"])
root = Path(scenario["root"])
entry = scenario["entry"]
if scenario.get("offset", 0) and entry not in ("execute", "verify", "publish", "complete", "clock", "snapshot"):
    raise SystemExit(f"entry {entry} builds its own runtime: its clock cannot be moved (offset must be 0)")
if entry == "studio":  # a Studio workspace: the generation runs in the job's thread
    from importlib.resources import files

    from agent_dev.adapters.studio_generation import StudioJobs
    from agent_dev.adapters.studio_store import StudioStore
    from agent_dev.application.studio import Studio

    studio = Studio(StudioStore(root), files("agent_dev.ui").joinpath("assets"))
    StudioJobs(studio, harness.studio_generator).start(scenario["project"], scenario["version"], "specs")
    time.sleep(2 * harness.WAIT)  # longer than the test's wait: a lost point fails as "not reached"
    sys.exit(0)
if entry == "drift":  # a drift check on a handed-off task; the reviewer is the harness fake
    from agent_dev.adapters import drift_check
    from agent_dev.adapters.workflow_runtime import WorkflowRuntime

    drift_check.reviewer = lambda config_root, developer, trust=None: ("claude_cli", "m", {})
    from agent_dev.adapters.state.sqlite.safety import ExecutionSafety

    store = WorkflowRuntime(root).store
    if not scenario.get("heartbeat", True):
        ExecutionSafety.heartbeat = lambda *a, **k: None
    drift_check.start(root, store.db, scenario["task"], generator=lambda *a: harness.drift_generator(*a), wait=True)
    sys.exit(0)
runtime = harness.restarted(root, scenario.get("offset", 0))
if not scenario.get("heartbeat", True):  # a stalled process: its leases are no longer renewed
    runtime.safety.heartbeat = lambda *a, **k: None
runner = harness.Runner(crash, scenario.get("writes"))
task, request = scenario.get("task", "T"), scenario.get("request", "run-1")
if entry == "execute":
    runtime.execute(task, request, runner=None if scenario.get("real_runners") else runner)
elif entry == "verify":
    runtime.execute(task, request, verify=True)
elif entry in ("publish", "complete"):
    from agent_dev.adapters.publishing import PublishAdapter

    worktree = Path(runtime.store.snapshot(task)["resolved"]["repositories"]["source"]["worktree"])
    gh = harness.FileGh(crash / "gh.json", worktree) if scenario.get("github") else harness.no_gh
    adapter = PublishAdapter(runtime, external=gh)
    if entry == "publish":
        adapter.publish(task, "source", request)
    else:
        adapter.complete(task, scenario["publish_id"], "user")
elif entry == "clock":
    (crash / "clock").write_text(str(runtime.store.clock() - time.time()), encoding="utf-8")
    if scenario.get("point"):
        reach(scenario["point"])
elif entry == "snapshot":
    runtime.store.create_snapshot(task, runtime.resolve_snapshot(task))
elif entry == "ready-run":  # T-172: the point is the loop's injected memory check or the n-th runner call
    from agent_dev.adapters import ready_run_loop
    from agent_dev.domain.contracts import PhaseResult

    seen = {"ready_memory": 0, "ready_runner": 0, "ready_drift_before": 0, "ready_drift_after": 0, "ready_drift_usage": 0}

    def counted(point):
        seen[point] += 1
        if scenario.get("point") == point and seen[point] == scenario.get("at", 2):
            reach(point)

    if scenario.get("drift"):  # the test process patches the same way (test_ready_runs.drifted)
        import agent_dev.adapters.studio_generation as generation
        from agent_dev.adapters import drift_check, ready_run_spend
        from agent_dev.adapters.state.sqlite.store import WorkflowRepository

        def reviewer(kind, data, provider, model, workdir, grant):
            with (crash / "drift-calls.log").open("a", encoding="utf-8") as log:
                log.write(provider + "\n")
            grant["usage_sink"](provider, model or "reviewer-model", {"input_tokens": 5, "output_tokens": 5})
            if scenario.get("drift_fails"):
                raise OSError("reviewer")
            return {"findings": []}

        drift_check.requirements = lambda db, task_id: [scenario["drift"]]
        drift_check.reviewer = lambda config_root, developer, trust=None: ("claude_cli", "", {})
        generation.cli_generate = reviewer
        ready_run_spend.drift_candidates = lambda root: [{"provider": "claude_cli", "model": ""}]
        after_verification, event = drift_check.after_verification, WorkflowRepository.event

        def checked(*args, **kwargs):
            counted("ready_drift_before")
            result = after_verification(*args, **kwargs)
            counted("ready_drift_after")
            return result

        def recorded(self, aggregate_id, kind, payload):
            if kind == "AICallUsage" and isinstance(payload, dict) and payload.get("purpose") == "drift":
                counted("ready_drift_usage")
            return event(self, aggregate_id, kind, payload)

        drift_check.after_verification = checked
        WorkflowRepository.event = recorded

    def memory():
        counted("ready_memory")
        return {"state": "ok", "free_percent": 50, "pressure": "normal"}

    class Priced(harness.Runner):
        def execute(self, request):
            super().execute(request)
            return PhaseResult(harness.PASS, provider="codex_cli", usage={"input_tokens": 600_000, "output_tokens": 400_000},
                               selection={"model": "gpt-x", "effort": "medium", "reason": "test"})  # fmt: skip

        def wrote(self, phase_id):
            counted("ready_runner")

    ready_run_loop.run(runtime, scenario["plan"], scenario["digest"], scenario["limit"], actor="t", request_id=request,
                       runner=Priced(crash, scenario.get("writes")), memory=memory, clock=runtime.store.clock)  # fmt: skip
else:
    raise SystemExit(f"unknown entry {entry}")
sys.exit(0)
