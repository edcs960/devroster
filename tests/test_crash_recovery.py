"""Crash injection (T-54): a step is stopped mid-way in a real child process — no product hook —
and restarted here. Leases and fencing recover the work after the lease TTL without redoing what
finished, and a stalled process that wakes up cannot overwrite the restart.

Stage 1: the harness and the scenarios the current code passes. Stage 2 adds the product fixes
for the restart blockers with their own tests.
"""

import json
import sqlite3
import time

import pytest
from crash_harness import (  # noqa: F401 - no_way_out is an autouse fixture
    TTL,
    Child,
    Runner,
    calls,
    kinds,
    live_leases,
    no_way_out,
    restarted,
    state,
)
from test_budget_pause import runtime_with
from test_interrupted_changes import GRAPH, PHASES, POLICY

from agent_dev.domain.errors import DomainError, ErrorCode

pytest_plugins = ["pytester"]
GRAPHS = pytest.mark.parametrize("graph", [None, GRAPH], ids=["phases", "workflow-graph"])


def worktree(runtime, task="T"):
    from pathlib import Path

    return Path(runtime.store.snapshot(task)["resolved"]["repositories"]["source"]["worktree"])


def scenario(runtime, point, **keys):
    return {"root": str(runtime.root), "entry": "execute", "point": point, "action": "exit", **keys}


def attempts(runtime, task="T"):
    return [(r["phase_id"], r["state"], r["lease_token"]) for r in runtime.store.db.rows(
        "SELECT phase_id,state,lease_token FROM phase_attempts WHERE task_id=? ORDER BY rowid", (task,))]  # fmt: skip


def second_task(runtime):
    """Another task of the same project on the same source repository."""
    runtime.store.create_plan("P", "PLAN-2", "D", 1, [{"id": "T2", "title": "Other task"}])
    runtime.store.approve("plan", "PLAN-2", 1, "user")
    runtime.store.create_snapshot("T2", runtime.resolve_snapshot("T2"))


# -- the harness itself -----------------------------------------------------------------------------


def test_a_point_never_reached_fails_the_test(tmp_path):
    runtime = runtime_with(tmp_path, POLICY, None, PHASES)
    with Child(tmp_path, scenario(runtime, "runner", match={"phase": "nobody"})) as child:
        with pytest.raises(pytest.fail.Exception, match="닿지 않고 끝남"):
            child.reached("runner")
        assert child.process.returncode == 0


def test_the_child_gets_the_allow_list_only(tmp_path, monkeypatch):
    monkeypatch.setenv("DEVROSTER_TEST_SESSION", "not-for-children")
    monkeypatch.setenv("SOME_TOKEN", "x")
    monkeypatch.setenv("DEVROSTER_TEST_TAB_ROOT", "not-for-children")
    with Child(tmp_path, {"root": str(tmp_path), "entry": "env"}) as child:
        child.wait(0)
    names = set((child.dir / "env-names").read_text(encoding="utf-8").split())
    assert not names & {"DEVROSTER_TEST_SESSION", "DEVROSTER_TEST_TAB_ROOT", "SOME_TOKEN", "NODE_OPTIONS"}
    assert {"PATH", "HOME", "TMPDIR", "PYTHONPATH", "DEVROSTER_HOME"} <= names
    from crash_harness import PASSED_ENV

    given = {"PATH", "HOME", "USERPROFILE", "TMPDIR", "TEMP", "TMP", "PYTHONPATH", "PYTHONDONTWRITEBYTECODE", "PYTHONUTF8",
             "DEVROSTER_TEST_ACCOUNT_HOME", "DEVROSTER_TEST_LAUNCHD_WATCH", *PASSED_ENV}  # fmt: skip
    assert {name for name in names if not name.startswith("__CF")} <= given  # macOS adds __CF_USER_TEXT_ENCODING


def test_the_child_clock_moves_by_the_offset_and_waits_for_the_wake_file(tmp_path):
    runtime = runtime_with(tmp_path, POLICY, None, PHASES)
    with Child(tmp_path, {"root": str(runtime.root), "entry": "clock", "offset": 500, "point": "clocked", "action": "pause"}) as child:
        child.reached("clocked")
        assert child.process.poll() is None  # waiting
        child.resume("clocked")
        child.wait(0)
    assert 499 < float((child.dir / "clock").read_text(encoding="utf-8")) < 520


INNER = '''
import threading
from crash_harness import no_way_out  # noqa: F401

def test_inner():
    from agent_dev.runners import process

    def call():
        try:
            process.launch(None, ["claude"], kind="x", task_id="T", phase="p", input_text=None)
        except Exception:
            pass

    thread = threading.Thread(target=call) if {call} else None
    if thread:
        thread.start()
        thread.join()
'''


@pytest.mark.parametrize("call", [True, False])
def test_a_blocked_call_in_a_thread_still_fails_at_teardown(pytester, call):
    """D22: recorded, then the fixture's teardown fails the test (an error, not a failure)."""
    pytester.makepyfile(test_inner=INNER.format(call=call))
    result = pytester.runpytest_inprocess("-p", "no:xdist", "-p", "no:cov", "-p", "no:cacheprovider")
    result.assert_outcomes(passed=1, errors=1 if call else 0)
    if call:
        assert "AI CLI 시작: claude" in result.stdout.str()


def test_network_outside_loopback_is_refused_and_recorded(no_way_out):  # noqa: F811
    import socket

    server = socket.socket()
    server.bind(("127.0.0.1", 0))
    server.listen(1)
    with socket.create_connection(("localhost", server.getsockname()[1]), timeout=5):
        pass  # loopback by name works
    server.close()
    client = socket.socket()
    with pytest.raises(ConnectionRefusedError):
        client.connect(("192.0.2.1", 9))
    client.close()
    assert no_way_out and no_way_out[0].startswith("네트워크 연결: 192.0.2.1")
    no_way_out.clear()


@pytest.mark.parametrize(("args", "expected"), [
    (["--literal-pathspecs", "add", "--", "a.txt"], "add"), (["commit", "-m", "x"], "commit"),
    (["push", "-u", "origin", "task/T"], "push"), (["switch", "task/T"], "switch"),
    (["-c", "core.fsmonitor=false", "commit", "-m", "x"], "commit"), (["-C", "/repo", "--no-pager", "add", "."], "add"),
])  # fmt: skip
def test_the_git_point_names_the_subcommand(args, expected):
    """§11.7-2 (D18): options before the subcommand are skipped, -c/-C with their value."""
    from crash_harness import git_subcommand

    assert git_subcommand(args) == expected


# -- A: a step stops mid-way -------------------------------------------------------------------------


@GRAPHS
def test_a_killed_code_role_resumes_after_the_lease(tmp_path, graph):
    """A1: within the TTL the same request and another task on the repository are refused; after
    it the old attempt is fenced, the partial work kept, and the step runs again once."""
    runtime = runtime_with(tmp_path, POLICY, graph, PHASES)
    second_task(runtime)
    writes = {"developer": {"source.txt": "half done"}}
    with Child(tmp_path, scenario(runtime, "runner", match={"phase": "developer"}, writes=writes)) as child:
        child.crashed("runner")
    before = state(runtime)
    leases = runtime.store.db.rows("SELECT * FROM leases ORDER BY resource")
    early = restarted(runtime.root, 0)
    with pytest.raises(DomainError) as same:
        early.execute("T", "run-1", runner=Runner(child.dir))
    assert same.value.code == ErrorCode.LEASE_CONFLICT
    assert state(early) == before and [dict(r) for r in early.store.db.rows("SELECT * FROM leases ORDER BY resource")] == [dict(r) for r in leases]
    with pytest.raises(DomainError) as other:
        early.execute("T2", "run-other", runner=Runner(child.dir))
    assert other.value.code == ErrorCode.LEASE_CONFLICT  # the repository lease
    assert ("run-other", "interrupted") in state(early)["commands"]
    assert calls(child.dir) == ["developer"]
    later = restarted(runtime.root)
    assert later.execute("T", "run-1", runner=Runner(child.dir))["state"] == "verifying"
    rows = attempts(later)
    assert rows[0][:2] == ("developer", "interrupted") and rows[1][:2] == ("developer", "passed") and rows[1][2] > rows[0][2]
    interrupted = [json.loads(r["payload_json"]) for r in later.store.db.rows(
        "SELECT payload_json FROM events WHERE aggregate_id='T' AND kind='PhaseInterrupted'")]  # fmt: skip
    assert [p["reason"] for p in interrupted] == ["fenced_recovery"]
    assert (worktree(later) / "source.txt").read_text(encoding="utf-8") == "half done"
    assert "InterruptedChangesKept" in kinds(later)
    assert ("run-1", "completed") in state(later)["commands"]
    assert calls(child.dir) == ["developer", "developer", "reviewer"] and live_leases(later) == []


@pytest.mark.parametrize(("graph", "point", "match"), [(None, "begin_attempt", {"phase": "reviewer"}),
                                                       (GRAPH, "finish_attempt", {"state": "passed"})],
                         ids=["phases-before-next-step", "workflow-graph-after-pass"])  # fmt: skip
def test_a_finished_step_is_not_run_again(tmp_path, graph, point, match):
    """A3: stopped after the developer passed (before the next step / before its node record):
    the restart goes on from there and never calls the runner for it again."""
    runtime = runtime_with(tmp_path, POLICY, graph, PHASES)
    with Child(tmp_path, scenario(runtime, point, match=match)) as child:
        child.crashed(point)
    later = restarted(runtime.root)
    assert later.execute("T", "run-1", runner=Runner(child.dir))["state"] == "verifying"
    assert calls(child.dir) == ["developer", "reviewer"]


def test_a_kill_inside_the_attempt_transaction_leaves_nothing(tmp_path):
    """A4: killed inside begin_attempt's transaction: no attempt, no PhaseStarted, no lock left."""
    runtime = runtime_with(tmp_path, POLICY, None, PHASES)
    with Child(tmp_path, scenario(runtime, "phase_started", action="pause")) as child:
        child.reached("phase_started")
        child.process.kill()
        child.process.wait(timeout=30)
    assert attempts(runtime) == [] and "PhaseStarted" not in kinds(runtime)
    deadline = time.monotonic() + 5  # Windows may release the file lock a moment later
    while True:
        try:
            connection = sqlite3.connect(runtime.store.db.path, timeout=0)
            connection.execute("BEGIN IMMEDIATE")
            connection.rollback()
            connection.close()
            break
        except sqlite3.OperationalError:
            connection.close()
            if time.monotonic() > deadline:
                raise
            time.sleep(0.05)
    assert restarted(runtime.root).execute("T", "run-1", runner=Runner(child.dir))["state"] == "verifying"


def test_a_stalled_runner_that_wakes_up_changes_nothing(tmp_path):
    """A5: the restart takes over a stalled process; woken, the old process fails at its first
    fenced write, and the task, attempts, nodes, commands and records stay as the restart left them."""
    runtime = runtime_with(tmp_path, POLICY, None, PHASES)
    with Child(tmp_path, scenario(runtime, "runner", action="pause", heartbeat=False, match={"phase": "developer"})) as child:
        child.reached("runner")
        later = restarted(runtime.root)
        assert later.execute("T", "run-1", runner=Runner(child.dir))["state"] == "verifying"
        kept = state(later)
        last = later.store.db.rows("SELECT MAX(version) AS v FROM events WHERE aggregate_id='T'")[0]["v"]
        child.resume("runner")
        assert child.wait() != 0
    assert state(later) == kept
    assert ("run-1", "completed") in kept["commands"]  # the old process's error path could not mark it
    old = later.store.db.rows("SELECT id FROM phase_attempts WHERE task_id='T' AND state='interrupted'")
    assert len(old) == 1
    late = later.store.db.rows("SELECT kind,payload_json FROM events WHERE aggregate_id='T' AND version>?", (last,))
    assert_late_notes_only(late, old[0]["id"], "developer")


def assert_late_notes_only(late, attempt_id, phase_id):
    """What a woken old process may still add: unfenced usage/blocked notes and the per-call
    usage record of its own step only (what it really spent stays on its own attempt)."""
    for row in late:
        payload = json.loads(row["payload_json"])
        assert row["kind"] in ("RunnerUsage", "ExecutionBlocked", "AICallUsage"), row["kind"]
        if row["kind"] != "AICallUsage":
            assert payload["phase_id"] == phase_id
        if row["kind"] != "ExecutionBlocked":
            assert payload["attempt_id"] == attempt_id, sorted(payload)


def test_a_stop_after_the_steps_but_before_the_command_record(tmp_path):
    """A11: the task is already verifying, its command still running: a retry with the same or a
    new request returns without calling the runner."""
    runtime = runtime_with(tmp_path, POLICY, None, PHASES)
    with Child(tmp_path, scenario(runtime, "coordinator")) as child:
        child.crashed("coordinator")
    assert ("run-1", "running") in state(runtime)["commands"]
    later = restarted(runtime.root)
    assert later.execute("T", "run-1", runner=Runner(child.dir))["state"] == "verifying"
    assert later.execute("T", "run-2", runner=Runner(child.dir))["state"] == "verifying"
    assert calls(child.dir) == ["developer", "reviewer"]


def test_a_read_role_killed_after_editing_stops_and_resume_undoes_it(tmp_path):
    """A2: the real-process version of test_interrupted_changes: the read role's leftover edit stops
    the task with INTERRUPTED_CHANGES and a copy; resuming puts the file back, the developer's work stays."""
    from agent_dev.adapters.task_queries import TaskQueries

    runtime = runtime_with(tmp_path, POLICY, GRAPH, PHASES)
    writes = {"developer": {"source.txt": "developer work"}, "reviewer": {"source.txt": "reviewer edited this"}}
    with Child(tmp_path, scenario(runtime, "runner", match={"phase": "reviewer"}, writes=writes)) as child:
        child.crashed("runner")
    later = restarted(runtime.root)
    assert later.execute("T", "run-1", runner=Runner(child.dir))["state"] == "blocked"
    assert "INTERRUPTED_CHANGES" in [r["code"] for r in TaskQueries(later.root).explain("T")["reasons"]]
    folder = worktree(later)
    copies = list((folder.parent / ".attempts").glob("*-interrupted/source/source.txt"))
    assert [c.read_text(encoding="utf-8") for c in copies] == ["reviewer edited this"]
    checked = [json.loads(r["payload_json"]) for r in later.store.db.rows(
        "SELECT payload_json FROM events WHERE aggregate_id='T' AND kind='AttemptChangesChecked'")]  # fmt: skip
    assert any(p.get("source") == "recovery" for p in checked) and "AttemptBaselineSaved" in kinds(later)
    assert later.execute("T", "run-2", runner=Runner(child.dir))["state"] != "blocked"
    assert (folder / "source.txt").read_text(encoding="utf-8") == "developer work"
    assert "InterruptedChangesDiscarded" in kinds(later)


# -- B: verification ----------------------------------------------------------------------------------


def counting_gate(tmp_path):
    """A passing gate that appends one line per run (how many times it ran, across processes)."""
    import sys

    from process_helpers import outside_repos

    log = outside_repos(tmp_path) / "gate-runs.log"
    return log, [sys.executable, "-c", f"import pathlib; p=pathlib.Path({str(log)!r}); p.open('a').write('run\\n')"]


def verifying(tmp_path, graph=None, gate=None):
    runtime = runtime_with(tmp_path, POLICY, graph, PHASES, gate)
    if graph is None:
        assert runtime.execute("T", "run-1", runner=Runner(tmp_path / "crash"))["state"] == "verifying"
    return runtime


def runs(log):
    return len(log.read_text(encoding="utf-8").split()) if log.exists() else 0


@pytest.mark.parametrize("point", ["aggregate_gates", "transition_task"], ids=["after-gates", "inside-transaction"])
def test_a_verification_killed_before_its_record_runs_again(tmp_path, point):
    """B1a/B1b: killed after the gates ran (before the transaction) or inside the transaction before
    the state change: no verification record at all; the restart verifies once and passes."""
    (tmp_path / "crash").mkdir()
    log, gate = counting_gate(tmp_path)
    runtime = verifying(tmp_path, gate=gate)
    with Child(tmp_path, {"root": str(runtime.root), "entry": "verify", "request": "verify-1", "point": point, "action": "exit"}) as child:
        child.crashed(point)
    db = runtime.store.db
    assert db.rows("SELECT state FROM tasks WHERE id='T'")[0]["state"] == "verifying"
    for table in ("verification_runs", "verification_results"):
        assert db.rows(f"SELECT COUNT(*) AS n FROM {table}")[0]["n"] == 0
    assert "VerificationFinished" not in kinds(runtime)
    assert db.rows("SELECT COUNT(*) AS n FROM artifacts WHERE kind='verification'")[0]["n"] == 0
    later = restarted(runtime.root)
    assert later.execute("T", "verify-1", verify=True)["passed"]
    assert later.store.db.rows("SELECT state FROM tasks WHERE id='T'")[0]["state"] == "pr_ready"
    assert later.store.db.rows("SELECT COUNT(*) AS n FROM verification_runs")[0]["n"] == 1
    assert later.store.db.rows("SELECT COUNT(*) AS n FROM verification_results")[0]["n"] >= 1
    assert later.store.db.rows("SELECT COUNT(*) AS n FROM artifacts WHERE kind='verification'")[0]["n"] >= 1
    assert runs(log) == 2  # the gates run again on purpose: nothing of the first run was kept


def test_a_workflow_verification_node_killed_after_its_gate_runs_again(tmp_path):
    """B2: the node is left running; the restart runs it again and goes on."""
    (tmp_path / "crash").mkdir()
    log, gate = counting_gate(tmp_path)
    runtime = runtime_with(tmp_path, POLICY, GRAPH, PHASES, gate)
    with Child(tmp_path, scenario(runtime, "run_gate")) as child:
        child.crashed("run_gate")
    assert runtime.store.node_runs("T")["verify"]["state"] == "running"
    later = restarted(runtime.root)
    assert later.execute("T", "run-1", runner=Runner(child.dir))["state"] == "verifying"
    assert later.store.node_runs("T")["verify"]["state"] == "passed" and runs(log) == 2


def hanging_gate(tmp_path):
    """First run: records itself and a grandchild, then waits 30 s; later runs pass at once."""
    import sys

    from process_helpers import identity_source, outside_repos

    outside = outside_repos(tmp_path)
    flag, gate, grand = outside / "gate-ran", outside / "gate.json", outside / "grand.json"
    child = identity_source(grand) + "; import time; time.sleep(30)"
    script = (f"import pathlib,subprocess,sys,time\nif pathlib.Path({str(flag)!r}).exists(): sys.exit(0)\n"
              f"pathlib.Path({str(flag)!r}).write_text('')\nexec({identity_source(gate)!r})\n"
              f"subprocess.Popen([sys.executable,'-c',{child!r}])\ntime.sleep(30)\n")  # fmt: skip
    return (gate, grand), [sys.executable, "-c", script]


@pytest.mark.parametrize("graph", [None, GRAPH], ids=["final-verification", "workflow-verification-node"])
def test_a_gate_ends_with_the_process_that_ran_it(tmp_path, graph):
    """B4: the DevRoster process running a gate is killed: the gate and its child go too (T-39
    supervisor / Windows job), and the restart verifies normally."""
    from process_helpers import cleanup_record, namespaced, recorded_pid, wait_gone, wait_unmarked

    (tmp_path / "crash").mkdir()
    records, gate = hanging_gate(tmp_path)
    runtime = verifying(tmp_path, graph, gate)
    entry = {"entry": "verify", "request": "verify-1"} if graph is None else {"entry": "execute"}
    try:
        with Child(tmp_path, {"root": str(runtime.root), "action": "exit", **entry}) as child:
            deadline = time.monotonic() + 60
            while not all(record.exists() for record in records):
                assert child.process.poll() is None and time.monotonic() < deadline, child.tail()
                time.sleep(0.02)
            child.process.kill()
            child.process.wait(timeout=30)
        if namespaced():  # the pids the gate recorded are its namespace's: look for its command line
            assert wait_unmarked(str(tmp_path))
        else:
            assert wait_gone([recorded_pid(record) for record in records])
        later = restarted(runtime.root)
        if graph is None:
            assert later.execute("T", "verify-1", verify=True)["passed"]
            assert later.store.db.rows("SELECT COUNT(*) AS n FROM verification_runs")[0]["n"] == 1
        else:
            assert later.execute("T", "run-1", runner=Runner(child.dir))["state"] == "verifying"
    finally:
        for record in records:
            cleanup_record(record)


# -- A6: every write API refuses a grant that was taken over (in this process) ------------------------


def taken_over(tmp_path):
    """An old process's grant and running attempt, and the restart's newer grant on the task."""
    from agent_dev.domain.status import TaskStatus
    from agent_dev.domain.transitions import TransitionContext

    runtime = runtime_with(tmp_path, POLICY, None, PHASES)
    old = runtime.safety.acquire("task:T", "old-process")
    version = runtime.store.task("T").version
    runtime.store.transition("T", TaskStatus.RUNNING, TransitionContext(expected_version=version, preflight_passed=True,
                                                                         lease_acquired=True), old)  # fmt: skip
    attempt = runtime.store.begin_attempt("T", "developer", "key-1", old)
    new = restarted(runtime.root).safety.acquire("task:T", "restart")
    assert new["token"] > old["token"]
    return runtime, old, attempt, new


def _transition(runtime, old, _attempt):
    from agent_dev.domain.status import TaskStatus
    from agent_dev.domain.transitions import TransitionContext

    context = TransitionContext(expected_version=runtime.store.task("T").version, phases_passed=True, lease_acquired=True)
    runtime.store.transition("T", TaskStatus.VERIFYING, context, old)


WRITES = {
    "finish_attempt": lambda r, old, a: r.store.finish_attempt(a["id"], "passed", old, {"output": "late"}),
    "record_node": lambda r, old, a: r.store.record_node("T", "developer", 0, "passed", "digest", {"late": True}, old),
    "transition": _transition,
    "begin_attempt": lambda r, old, a: r.store.begin_attempt("T", "reviewer", "key-2", old),
    "artifact": lambda r, old, a: r.artifacts.write("T", "developer", a["id"], "late output"),
}


@pytest.mark.parametrize("write", list(WRITES))
def test_a_taken_over_grant_cannot_write(tmp_path, write):
    """A6: each write the woken process could still attempt is refused with LEASE_CONFLICT and
    changes nothing (A5 reaches only the first one)."""
    runtime, old, attempt, _new = taken_over(tmp_path)
    before, events = state(runtime), kinds(runtime)
    with pytest.raises(DomainError) as refused:
        WRITES[write](runtime, old, attempt)
    assert refused.value.code == ErrorCode.LEASE_CONFLICT
    assert state(runtime) == before and kinds(runtime) == events


def test_a_taken_over_grant_cannot_record_a_verification(tmp_path):
    """A6 (verification): the gates may run, the record is refused, nothing is stored."""
    from agent_dev.adapters.verification import VerificationAdapter

    (tmp_path / "crash").mkdir()
    runtime = verifying(tmp_path)
    old = runtime.safety.acquire("task:T", "old-process")
    restarted(runtime.root).safety.acquire("task:T", "restart")
    before = state(runtime)
    with pytest.raises(DomainError) as refused:
        VerificationAdapter(runtime.store, runtime.artifacts, runtime.root).verify("T", old)
    assert refused.value.code == ErrorCode.LEASE_CONFLICT
    assert state(runtime) == before and before["verification"] == 0


def test_an_interrupted_attempt_cannot_write_its_output(tmp_path):
    """A6b: once the restart fenced the old attempt, its output is refused as having no owner."""
    runtime, _old, attempt, new = taken_over(tmp_path)
    later = restarted(runtime.root)
    later.store.recover_attempts("T", new)
    with pytest.raises(DomainError) as refused:
        runtime.artifacts.write("T", "developer", attempt["id"], "late output")
    assert refused.value.code == ErrorCode.POLICY_VIOLATION and "실행 중 시도만" in str(refused.value)


# -- C: publishing -------------------------------------------------------------------------------------


def publish_ready(tmp_path, github=False):
    """A verified (pr_ready) task with an implemented change, publishing on; GitHub completion
    uses a local bare remote and named CI checks."""
    from pathlib import Path

    from crash_harness import git

    (tmp_path / "crash").mkdir(exist_ok=True)
    runtime = runtime_with(tmp_path, POLICY, None, PHASES)
    task = "T"
    if github:
        row = runtime.store.db.rows("SELECT content_json FROM project_profile_versions ORDER BY version DESC LIMIT 1")[0]
        profile = json.loads(row["content_json"])
        profile["repositories"]["source"]["required_ci_checks"] = ["unit"]
        profile["repositories"]["source"]["github_repository"] = "github.com/o/r"  # T-161: a local remote
        runtime.store.revise_profile("P", profile, 0)
        runtime.store.create_plan("P", "PUBLISH", "D", 1, [{"id": "PUB", "title": "Publish"}])
        runtime.store.approve("plan", "PUBLISH", 1, "user")
        runtime.store.create_snapshot("PUB", runtime.resolve_snapshot("PUB"))
        task = "PUB"
    binding = runtime.store.snapshot(task)["resolved"]["repositories"]["source"]
    source = Path(binding["path"])
    git(source, "branch", "-M", "main")
    git(source, "config", "user.name", "Test")
    git(source, "config", "user.email", "test@example.test")
    if github:
        bare = tmp_path / "remote.git"
        git(tmp_path, "init", "--bare", "-q", str(bare))
        git(source, "remote", "add", "origin", str(bare))
        from test_workflow_runtime import trust_git_settings

        trust_git_settings(source)
    for remote in git(source, "remote", "-v").stdout.split("\n"):  # D22: local remotes only
        assert not remote or str(tmp_path) in remote, remote
    writes = {"developer": {"source.txt": "implemented"}}
    assert runtime.execute(task, "run-1", runner=Runner(tmp_path / "crash", writes))["state"] == "verifying"
    assert runtime.execute(task, "verify-1", verify=True)["passed"]
    (runtime.root / "config/runtime.json").write_text(json.dumps({"orchestrator_v2": {"execute": True, "publish": True}}), encoding="utf-8")
    return runtime, task, binding


def commits_since_base(binding, ref="HEAD"):
    from pathlib import Path

    from crash_harness import git

    return int(git(Path(binding["worktree"]), "rev-list", "--count", f"{binding['base_commit']}..{ref}").stdout)


def adapter(runtime, tmp_path, binding, github=False):
    from pathlib import Path

    from crash_harness import FileGh, no_gh

    from agent_dev.adapters.publishing import PublishAdapter

    return PublishAdapter(runtime, external=FileGh(tmp_path / "crash" / "gh.json", Path(binding["worktree"])) if github else no_gh)


def records(runtime, task):
    return runtime.store.db.rows("SELECT * FROM publish_records WHERE task_id=?", (task,))


@pytest.mark.parametrize(("point", "match"), [("run_git", {"git": "commit"}), ("run_git", {"git": "add"}), ("foreign", {})],
                         ids=["after-commit", "between-add-and-commit", "after-record"])  # fmt: skip
def test_a_local_publish_killed_mid_way_makes_one_commit_and_one_record(tmp_path, point, match):
    """C1/C2/C8: stopped after the commit, between add and commit, or after the record: the
    republish (same and new request) ends with one commit, one record, the worktree clean."""
    from pathlib import Path

    from crash_harness import git

    runtime, task, binding = publish_ready(tmp_path)
    with Child(tmp_path, {"root": str(runtime.root), "entry": "publish", "request": "publish-1", "point": point, "match": match,
                          "action": "exit"}) as child:  # fmt: skip
        child.crashed(point)
    later = restarted(runtime.root)
    first = adapter(later, tmp_path, binding).publish(task, "source", "publish-1")
    again = adapter(later, tmp_path, binding).publish(task, "source", "publish-2")
    assert first["id"] == again["id"] and len(records(later, task)) == 1
    assert commits_since_base(binding) == 1 and first["commit_sha"] == git(Path(binding["worktree"]), "rev-parse", "HEAD").stdout.strip()
    assert kinds(later, task).count("LocalCommitCreated") == 1
    assert git(Path(binding["worktree"]), "status", "--porcelain").stdout.strip() == ""
    # T-103: DevRoster's own commit is never reported as someone else's, even across the crash.
    assert first["foreign_commits"]["count"] == 0 and again["foreign_commits"]["count"] == 0


@pytest.mark.parametrize(("point", "match"), [("run_git", {"git": "push"}), ("gh", {})], ids=["after-push", "after-pr-create"])
def test_a_github_publish_killed_mid_way_makes_one_pull_request(tmp_path, point, match):
    """C3/C4: stopped after the push or right after the PR was created: the republish finds it —
    one PR, one record, the remote branch at the recorded commit."""
    from crash_harness import FileGh, git

    runtime, task, binding = publish_ready(tmp_path, github=True)
    with Child(tmp_path, {"root": str(runtime.root), "entry": "publish", "task": task, "request": "publish-1", "github": True,
                          "point": point, "match": match, "action": "exit"}) as child:  # fmt: skip
        child.crashed(point)
    later = restarted(runtime.root)
    record = adapter(later, tmp_path, binding, github=True).publish(task, "source", "publish-1")
    assert FileGh(tmp_path / "crash" / "gh.json", binding["worktree"]).created() == 1
    assert len(records(later, task)) == 1 and str(record["pr_number"]) == "1"
    remote = git(tmp_path / "remote.git", "rev-parse", binding["branch"]).stdout.strip()
    assert remote == record["commit_sha"]
    assert record["foreign_commits"]["count"] == 0  # T-103


@pytest.mark.parametrize("point", ["fast_forward", "user_approval"], ids=["after-fast-forward", "after-user-review"])
def test_a_local_completion_killed_mid_way_completes_once(tmp_path, point):
    """C5: stopped right after the fast-forward or after the user-review step: completing again
    ends completed, the default branch holding the task commit exactly once."""
    from pathlib import Path

    from crash_harness import git

    runtime, task, binding = publish_ready(tmp_path)
    record = adapter(runtime, tmp_path, binding).publish(task, "source", "publish-1")
    with Child(tmp_path, {"root": str(runtime.root), "entry": "complete", "publish_id": record["id"], "point": point,
                          "action": "exit"}) as child:  # fmt: skip
        child.crashed(point)
    later = restarted(runtime.root)
    assert adapter(later, tmp_path, binding).complete(task, record["id"], "user", clean_worktree=False)["state"] == "completed"
    source = Path(binding["path"])
    assert git(source, "rev-list", "--count", f"{binding['base_commit']}..main").stdout.strip() == "1"
    assert git(source, "rev-parse", "main").stdout.strip() == record["commit_sha"]


def test_a_taken_over_grant_cannot_record_a_publish(tmp_path, monkeypatch):
    """A6 (publish record): the lease is taken over between the commit and the record: the record
    is refused, nothing is recorded; the commit and the interrupted command row remain (C1's path)."""
    from agent_dev.adapters import publishing

    runtime, task, binding = publish_ready(tmp_path)
    original = publishing.publish_repository

    def taken_over(**kwargs):
        result = original(**kwargs)
        restarted(runtime.root).safety.acquire(f"task:{task}", "restart")
        return result

    monkeypatch.setattr(publishing, "publish_repository", taken_over)
    with pytest.raises(DomainError) as refused:
        adapter(runtime, tmp_path, binding).publish(task, "source", "publish-1")
    assert refused.value.code == ErrorCode.LEASE_CONFLICT
    assert records(runtime, task) == [] and "LocalCommitCreated" not in kinds(runtime, task)
    assert commits_since_base(binding) == 1 and ("publish-1", "interrupted") in state(runtime)["commands"]


# -- D: Studio · E: worktree setup -------------------------------------------------------------------


def test_a_studio_job_killed_mid_generation_fails_once_its_lease_ends(tmp_path):
    """D1: the generating process ends: while its lease lives the job stays running; after it,
    the next start marks the job failed (interrupted) and the project takes a new job."""
    from importlib.resources import files

    from crash_harness import expire, studio_generator
    from test_studio import BRIEF, wait_done

    from agent_dev.adapters.studio_generation import StudioJobs
    from agent_dev.adapters.studio_store import StudioStore
    from agent_dev.application.studio import Studio

    def open_studio():
        return Studio(StudioStore(tmp_path / "studio"), files("agent_dev.ui").joinpath("assets"))

    item = open_studio().create("메모", BRIEF)
    project = item["project"]["id"]
    with Child(tmp_path, {"root": str(tmp_path / "studio"), "entry": "studio", "project": project,
                          "version": item["project"]["version"], "point": "generator", "action": "exit"}) as child:  # fmt: skip
        child.crashed("generator")
    studio = open_studio()
    StudioJobs(studio, studio_generator).close()
    job = studio.store.detail(project)["jobs"][0]
    assert job["state"] == "running"  # the lease (45 s, real clock) still lives
    expire(studio.store.path, "studio:" + job["id"])
    jobs = StudioJobs(studio, studio_generator)
    try:
        detail = studio.store.detail(project)
        assert detail["jobs"][0]["state"] == "failed" and "중단" in detail["jobs"][0]["message"]
        assert "job.interrupted" in [event["kind"] for event in detail["events"]]
        jobs.start(project, detail["project"]["version"], "specs")
        assert wait_done(studio, project)["jobs"][0]["state"] == "done"
    finally:
        jobs.close()


def test_a_snapshot_killed_after_the_worktree_was_added_reuses_it(tmp_path):
    """E3: stopped between `git worktree add` and the dependency links: the restart's snapshot
    reuses the same worktree, makes one snapshot, based on the source HEAD."""
    from pathlib import Path

    from crash_harness import git

    runtime = runtime_with(tmp_path, POLICY, None, PHASES)
    runtime.store.create_plan("P", "PLAN-2", "D", 1, [{"id": "T2", "title": "Other task"}])
    runtime.store.approve("plan", "PLAN-2", 1, "user")
    with Child(tmp_path, {"root": str(runtime.root), "entry": "snapshot", "task": "T2", "point": "link_dependencies",
                          "action": "exit"}) as child:  # fmt: skip
        child.crashed("link_dependencies")
    later = restarted(runtime.root)
    later.store.create_snapshot("T2", later.resolve_snapshot("T2"))
    binding = later.store.snapshot("T2")["resolved"]["repositories"]["source"]
    assert len(later.store.db.rows("SELECT 1 FROM input_snapshots WHERE task_id='T2'")) == 1
    assert binding["base_commit"] == git(Path(binding["path"]), "rev-parse", "HEAD").stdout.strip()
    worktrees = [line for line in git(Path(binding["path"]), "worktree", "list", "--porcelain").stdout.splitlines() if line.startswith("worktree ")]
    assert sum(Path(line.split(" ", 1)[1]).resolve() == Path(binding["worktree"]).resolve() for line in worktrees) == 1


# -- A1c/A1d: the real runner path (CliRunnerAdapter -> launch -> lease supervisor -> CLI) -----------

HANGING_CLI = """#!{python}
import pathlib, subprocess, sys, time
if sys.argv[1:] == ["--help"]:  # the runner's option check (T-104): answer, never hang
    print("Usage: claude [options]")
    sys.exit(0)
sys.stdin.read()
exec({cli!r})
subprocess.Popen([sys.executable, "-c", {grand!r} + "; import time; time.sleep(60)"])
time.sleep(60)
"""
posix = pytest.mark.skipif(__import__("os").name == "nt", reason="POSIX: the fake CLI is a shebang script (D16)")


def real_runner_task(tmp_path):
    """Task T2 whose approved profile has a Claude CLI runner pointing at a fake CLI that records
    itself and a grandchild, then hangs."""
    import sys

    from process_helpers import identity_source

    runtime = runtime_with(tmp_path, POLICY, None, PHASES)
    folder = tmp_path / "bin"
    folder.mkdir()
    records = (tmp_path / "cli.json", tmp_path / "grand.json")
    fake = folder / "claude"
    fake.write_text(HANGING_CLI.format(python=sys.executable, cli=identity_source(records[0]), grand=identity_source(records[1])),
                    encoding="utf-8")  # fmt: skip
    fake.chmod(0o755)
    row = runtime.store.db.rows("SELECT content_json FROM project_profile_versions ORDER BY version DESC LIMIT 1")[0]
    profile = json.loads(row["content_json"])
    profile["runners"] = [{"id": "claude", "provider": "claude_cli", "enabled": True, "authenticated": True,
                           "capabilities": ["code.read", "code.write"], "config": {"command": str(fake)}}]  # fmt: skip
    runtime.store.revise_profile("P", profile, 0)
    runtime.store.create_plan("P", "PLAN-2", "D", 1, [{"id": "T2", "title": "Other task"}])
    runtime.store.approve("plan", "PLAN-2", 1, "user")
    runtime.store.create_snapshot("T2", runtime.resolve_snapshot("T2"))
    return runtime, folder, records


def started(child, records, runtime):
    """Wait for the fake CLI and its grandchild; return their PIDs and the supervisor's (read from
    the registry now: a normal end removes the entry)."""
    from process_helpers import recorded_pid

    from agent_dev.storage.process_registry import ProcessRegistry

    deadline = time.monotonic() + 60
    while not all(record.exists() for record in records):
        assert child.process.poll() is None and time.monotonic() < deadline, child.tail()
        time.sleep(0.02)
    registry = ProcessRegistry(runtime.store.db.path.parent / "data/process_registry.json")
    # A re-executed framework Python (macOS venv) is still known by its start identity (T-95).
    supervisors = registry.active()
    assert len(supervisors) == 1 and supervisors[0]["confirmed"] is True, supervisors
    return [supervisors[0]["pid"], *(recorded_pid(record) for record in records)], registry


@posix
def test_a_killed_process_leaves_no_cli_behind(tmp_path):
    """A1c: the DevRoster process is killed while its CLI runs: the supervisor ends the CLI and its
    child, the registry has no live entry, and the restart finishes the task."""
    from process_helpers import cleanup_record, wait_gone

    runtime, folder, records = real_runner_task(tmp_path)
    try:
        with Child(tmp_path, {"root": str(runtime.root), "entry": "execute", "task": "T2", "real_runners": True,
                              "allow_dir": str(folder), "action": "exit"}) as child:  # fmt: skip
            pids, registry = started(child, records, runtime)
            child.process.kill()
            child.process.wait(timeout=30)
        assert wait_gone(pids)
        assert registry.active() == []
        later = restarted(runtime.root)
        assert later.execute("T2", "run-1", runner=Runner(child.dir))["state"] == "verifying"
    finally:
        for record in records:
            cleanup_record(record)


@posix
def test_a_stalled_process_loses_its_cli_when_the_lease_is_taken(tmp_path):
    """A1d: the restart takes the task lease from a stalled (living) process: the supervisor ends
    the old CLI and its child at once; woken later, the old process changes nothing."""
    from process_helpers import cleanup_record, wait_gone

    runtime, folder, records = real_runner_task(tmp_path)
    try:
        with Child(tmp_path, {"root": str(runtime.root), "entry": "execute", "task": "T2", "real_runners": True,
                              "allow_dir": str(folder), "point": "run_cli", "action": "pause"}) as child:  # fmt: skip
            pids, registry = started(child, records, runtime)
            later = restarted(runtime.root)
            assert later.execute("T2", "run-1", runner=Runner(child.dir))["state"] == "verifying"
            assert wait_gone(pids)
            child.reached("run_cli")
            assert child.process.poll() is None  # alive, waiting after its CLI call ended
            assert registry.active() == [] and pids[0] not in [e["pid"] for e in registry.read().get("processes", [])]
            kept = state(later, "T2")
            last = later.store.db.rows("SELECT MAX(version) AS v FROM events WHERE aggregate_id='T2'")[0]["v"]
            child.resume("run_cli")
            assert child.wait() != 0
        assert state(later, "T2") == kept
        old = later.store.db.rows("SELECT id FROM phase_attempts WHERE task_id='T2' AND state='interrupted'")
        assert len(old) == 1
        late = later.store.db.rows("SELECT kind,payload_json FROM events WHERE aggregate_id='T2' AND version>?", (last,))
        assert_late_notes_only(late, old[0]["id"], "developer")
    finally:
        for record in records:
            cleanup_record(record)


# -- T-31 recovery chains under a real kill (A2b, A7, A8, A10) -----------------------------------------

REFUSED = {"developer": {"source.txt": "allowed work", "package.json": '{"name": "outside the scope"}'}}


def test_a_kill_right_after_the_refusal_record_puts_the_refused_file_back(tmp_path):
    """A7: the refusal (RefusedChangesHeld) is committed, then the process dies with the attempt
    running: the restart does not stop for interrupted changes, puts the refused file back (it was
    new: removed), keeps a copy and the allowed work, and runs the role again."""
    runtime = runtime_with(tmp_path, POLICY, None, PHASES)
    with Child(tmp_path, scenario(runtime, "record_events", writes=REFUSED)) as child:
        child.crashed("record_events")
    later = restarted(runtime.root)
    result = later.execute("T", "run-1", runner=Runner(child.dir))
    assert result["state"] != "blocked" and result.get("reason") != "INTERRUPTED_CHANGES", result
    events = kinds(later)
    assert "InterruptedChangesHeld" not in events and events.count("RefusedChangesDiscarded") == 1
    folder = worktree(later)
    assert not (folder / "package.json").exists()
    assert (folder / "source.txt").read_text(encoding="utf-8") == "allowed work"
    copies = list((folder.parent / ".attempts").glob("*-refused/source/package.json"))
    assert [c.read_text(encoding="utf-8") for c in copies] == ['{"name": "outside the scope"}']
    assert calls(child.dir).count("developer") == 2


def test_a_kill_while_putting_a_refused_file_back_keeps_the_first_copy(tmp_path):
    """A8: the next run dies right after restoring the refused file: the restart finds it already
    back (RefusedChangesNone), and the copy still holds the refused content."""
    runtime = runtime_with(tmp_path, POLICY, None, PHASES)
    (tmp_path / "crash").mkdir()
    runtime.execute("T", "run-1", runner=Runner(tmp_path / "crash", REFUSED))
    assert "RefusedChangesHeld" in kinds(runtime)
    with Child(tmp_path, scenario(runtime, "restore_paths", request="run-2")) as child:
        child.crashed("restore_paths")
    later = restarted(runtime.root)
    result = later.execute("T", "run-2", runner=Runner(child.dir))
    assert result["state"] != "blocked", result
    events = kinds(later)
    assert events.count("RefusedChangesNone") == 1 and events.count("RefusedChangesDiscarded") == 0
    folder = worktree(later)
    copies = list((folder.parent / ".attempts").glob("*-refused/source/package.json"))
    assert [c.read_text(encoding="utf-8") for c in copies] == ['{"name": "outside the scope"}']
    assert not (folder / "package.json").exists()


def test_a_kill_while_undoing_interrupted_changes_finishes_on_restart(tmp_path):
    """A2b: after A2 stopped the task, the resuming run dies right after it put the read role's
    edit back: the restart does not stop again and closes with InterruptedChangesNone."""
    runtime = runtime_with(tmp_path, POLICY, GRAPH, PHASES)
    writes = {"developer": {"source.txt": "developer work"}, "reviewer": {"source.txt": "reviewer edited this"}}
    with Child(tmp_path, scenario(runtime, "runner", match={"phase": "reviewer"}, writes=writes)) as first:
        first.crashed("runner")
    stopped = restarted(runtime.root)
    assert stopped.execute("T", "run-1", runner=Runner(first.dir))["state"] == "blocked"
    assert "RefusedChangesHeld" not in kinds(stopped)  # so the first restore_paths is the undo
    (first.dir / "restore_paths.reached").unlink(missing_ok=True)
    with Child(tmp_path, scenario(runtime, "restore_paths", request="run-2", offset=TTL)) as child:
        child.crashed("restore_paths")
    later = restarted(runtime.root, 2 * TTL)
    assert later.execute("T", "run-2", runner=Runner(child.dir))["state"] != "blocked"
    folder = worktree(later)
    assert (folder / "source.txt").read_text(encoding="utf-8") == "developer work"
    events = kinds(later)
    assert events.count("InterruptedChangesNone") == 1 and events.count("InterruptedChangesDiscarded") == 0
    assert list((folder.parent / ".attempts").glob("*-interrupted/replaced/*"))
    copies = list((folder.parent / ".attempts").glob("*-interrupted/source/source.txt"))
    assert [c.read_text(encoding="utf-8") for c in copies] == ["reviewer edited this"]  # not overwritten


@posix
def test_a_planted_git_setting_never_runs_on_restart(tmp_path):
    """A10: the role writes core.fsmonitor into the shared Git config and dies: the restart stops
    for it (IgnoredChangesHeld) before any git command could run the planted program."""
    from pathlib import Path

    from agent_dev.adapters.task_queries import TaskQueries

    runtime = runtime_with(tmp_path, POLICY, None, PHASES)
    source = Path(runtime.store.snapshot("T")["resolved"]["repositories"]["source"]["path"])
    marker, script = tmp_path / "fsmonitor-ran", tmp_path / "fsmonitor.sh"
    script.write_text(f"#!/bin/sh\ntouch {marker}\n", encoding="utf-8")
    script.chmod(0o755)
    config = source / ".git" / "config"
    planted = config.read_text(encoding="utf-8") + f"[core]\n\tfsmonitor = {script}\n"
    with Child(tmp_path, scenario(runtime, "runner", match={"phase": "developer"},
                                  writes={"developer": {str(config): planted}})) as child:  # fmt: skip
        child.crashed("runner")
    later = restarted(runtime.root)
    assert later.execute("T", "run-1", runner=Runner(child.dir))["state"] == "blocked"
    assert not marker.exists()  # checked before the test's own git calls
    assert kinds(later).count("IgnoredChangesHeld") == 1
    reasons = " ".join(r.get("message", "") + r.get("detail", "") for r in TaskQueries(later.root).explain("T")["reasons"])
    assert "Git 설정이나 훅" in reasons or "Git 설정이나 훅" in json.dumps(later.store.db.rows(
        "SELECT payload_json FROM events WHERE aggregate_id='T' AND kind='IgnoredChangesHeld'")[0]["payload_json"], ensure_ascii=False)  # fmt: skip


# -- E: operations after a crash (stage 2) ---------------------------------------------------------


def backup_and_upgrade_allowed(runtime):
    import sqlite3

    from agent_dev.adapters import backup, upgrades

    connection = sqlite3.connect(runtime.store.db.path)
    try:
        for check in (lambda: backup._quiescent(connection, "canonical"), lambda: upgrades.idle(connection)):
            try:
                check()
            except DomainError:
                return False
        return True
    finally:
        connection.close()


def test_a_crash_no_longer_blocks_backup_once_the_work_is_finished(tmp_path):
    """E1: a killed run leaves its command row running. Resumed with a new request and verified,
    the task is pr_ready; once the old command lease ended, backup and upgrade go ahead (while it
    lived, and while the task was still verifying, they waited)."""
    from crash_harness import expire

    runtime = runtime_with(tmp_path, POLICY, None, PHASES)
    with Child(tmp_path, scenario(runtime, "runner", match={"phase": "developer"})) as child:
        child.crashed("runner")
    later = restarted(runtime.root)
    assert later.execute("T", "run-2", runner=Runner(child.dir))["state"] == "verifying"
    assert not backup_and_upgrade_allowed(later)  # the task is still verifying (not the command row)
    assert later.execute("T", "verify-1", verify=True)["passed"]
    assert ("run-1", "running") in state(later)["commands"]
    assert not backup_and_upgrade_allowed(later)  # the old command lease still lives (real clock)
    expire(later.store.db.path, "command:run-1")
    assert backup_and_upgrade_allowed(later)


def test_a_crashed_run_reads_as_stopped_once_its_lease_ends(tmp_path):
    """E2: right after the kill the task waits on the live lease; after it, explain says the run
    stopped and how to go on; resumed, the notice is gone."""
    from agent_dev.adapters import execution_view
    from agent_dev.adapters.task_queries import TaskQueries

    runtime = runtime_with(tmp_path, POLICY, None, PHASES)
    with Child(tmp_path, scenario(runtime, "runner", match={"phase": "developer"})) as child:
        child.crashed("runner")
    expires = runtime.store.db.rows("SELECT expires_at FROM leases WHERE resource='task:T'")[0]["expires_at"]
    codes = [r["code"] for r in TaskQueries(runtime.root).explain("T", now=expires - 1)["reasons"]]
    assert "EXECUTION_STOPPED" not in codes
    view = execution_view.view(runtime.root, "T", now=expires + 1)
    assert view["wait"]["lease_expires_at"] is None
    assert any(row.get("code") == "EXECUTION_STOPPED" for row in view["next_actions"])
    assert restarted(runtime.root).execute("T", "run-1", runner=Runner(child.dir))["state"] == "verifying"
    assert "EXECUTION_STOPPED" not in [r["code"] for r in TaskQueries(runtime.root).explain("T")["reasons"]]


# -- T-172: a ready run stopped mid-way and carried on with the same request (plan 6.4) ----------------


def ready_scenario(runtime, point, at=2, drift=False, **keys):
    from test_ready_runs import REQUIREMENT

    from agent_dev.adapters import ready_run_view

    view = ready_run_view.preview(runtime, "PLAN")
    return {"root": str(runtime.root), "entry": "ready-run", "point": point, "at": at, "action": "exit", "plan": "PLAN",
            "digest": view["digest"], "limit": view["run_limit"]["amount"], "request": "R1",
            "writes": {phase: {"source.txt": "changed"} for phase in ("d1", "developer")},
            **({"drift": REQUIREMENT} if drift else {}), **keys}  # fmt: skip


def drift_here(monkeypatch, child_dir):
    """The child's drift fakes in this process, counting into the same file."""
    from test_ready_runs import REQUIREMENT

    import agent_dev.adapters.studio_generation as generation
    from agent_dev.adapters import drift_check, ready_run_spend

    def reviewer(kind, data, provider, model, workdir, grant):
        with (child_dir / "drift-calls.log").open("a", encoding="utf-8") as log:
            log.write(provider + "\n")
        grant["usage_sink"](provider, model or "reviewer-model", {"input_tokens": 5, "output_tokens": 5})
        return {"findings": []}

    monkeypatch.setattr(drift_check, "requirements", lambda db, task_id: [REQUIREMENT])
    monkeypatch.setattr(drift_check, "reviewer", lambda config_root, developer, trust=None: ("claude_cli", "", {}))
    monkeypatch.setattr(generation, "cli_generate", reviewer)
    monkeypatch.setattr(ready_run_spend, "drift_candidates", lambda root: [{"provider": "claude_cli", "model": ""}])


def drift_calls(child_dir) -> int:
    path = child_dir / "drift-calls.log"
    return len(path.read_text(encoding="utf-8").split()) if path.exists() else 0


def carry_on(runtime, child_dir, offset):
    from crash_harness import PASS
    from test_ready_runs import OK

    from agent_dev.adapters import ready_run_loop, ready_run_view
    from agent_dev.domain.contracts import PhaseResult

    class Priced(Runner):
        def execute(self, request):
            super().execute(request)
            return PhaseResult(PASS, provider="codex_cli", usage={"input_tokens": 600_000, "output_tokens": 400_000},
                               selection={"model": "gpt-x", "effort": "medium", "reason": "test"})  # fmt: skip

    if not offset:  # the drift check keeps the real clock: end the dead child's leases by it instead
        with sqlite3.connect(runtime.store.db.path) as connection:
            connection.execute("UPDATE leases SET expires_at=? WHERE expires_at>?", (time.time() - 1, time.time() - 1))
        connection.close()
    again = restarted(runtime.root, offset)
    clock = again.store.clock
    moved = []

    def wait(seconds):  # the restart's waits move its clocks instead of sleeping
        moved.append(seconds)
        now = clock() + seconds
        again.store.clock = again.safety.clock = lambda: now + (time.time() - started)
        return False

    started = time.time()
    view = ready_run_view.preview(again, "PLAN")
    digest = json.loads(again.store.db.rows("SELECT payload_json FROM events WHERE kind='ReadyRunStarted'")[0]["payload_json"])["digest"]
    with pytest.raises(DomainError) as other:
        ready_run_loop.run(again, "PLAN", "another", None, actor="t", request_id="R1", runner=Priced(child_dir))
    assert other.value.code == ErrorCode.STALE_VERSION
    writes = {phase: {"source.txt": "changed"} for phase in ("d1", "developer")}
    result = ready_run_loop.run(again, "PLAN", digest, None, actor="t", request_id="R1", runner=Priced(child_dir, writes),
                                memory=lambda: OK, clock=lambda: again.store.clock(), wait=wait)  # fmt: skip
    return again, view, result, moved


def test_a_ready_run_killed_between_tasks_carries_on_from_the_next(tmp_path):
    """32: killed at the second task's memory check; past the loop's lease it shows interrupted, and
    the same request runs the rest without calling the runner for the first task again."""
    from test_ready_runs import plan_runtime

    runtime = plan_runtime(tmp_path)
    with Child(tmp_path, ready_scenario(runtime, "ready_memory")) as child:
        child.crashed("ready_memory")
    assert len(calls(child.dir)) == 1
    _again, view, result, _moved = carry_on(runtime, child.dir, TTL)
    assert view["running"]["state"] == "interrupted"
    assert result["stop"] == "DONE" and [row["state"] for row in result["rows"]] == ["pr_ready"] * 3, result
    assert len(calls(child.dir)) == 3


def test_a_ready_run_killed_in_a_runner_carries_on_inside_the_task(tmp_path):
    """33: killed inside the second task's runner; the same request carries the task on."""
    from test_ready_runs import plan_runtime

    runtime = plan_runtime(tmp_path)
    with Child(tmp_path, ready_scenario(runtime, "ready_runner")) as child:
        child.crashed("ready_runner")
    again, _view, result, _moved = carry_on(runtime, child.dir, TTL)
    assert result["stop"] == "DONE" and [row["state"] for row in result["rows"]] == ["pr_ready"] * 3, result
    assert "interrupted" in [state for _phase, state, _token in attempts(again, "B")]


def test_a_ready_run_restarted_while_its_task_lease_lives_waits_for_it(tmp_path):
    """33, new test 1: restarted after the loop's lease ran out but before the task's did; the loop
    waits for the task's lease (⑨) and the task is carried on, not recorded busy."""
    from test_ready_runs import plan_runtime

    from agent_dev.adapters.ready_run_loop import LOOP_TTL

    runtime = plan_runtime(tmp_path)
    with Child(tmp_path, ready_scenario(runtime, "ready_runner")) as child:
        child.crashed("ready_runner")
    _again, _view, result, moved = carry_on(runtime, child.dir, LOOP_TTL + 1)
    assert moved, "the loop never waited for the task's lease"
    assert [row["state"] for row in result["rows"]] == ["pr_ready"] * 3, result


def drift_runtime(tmp_path, monkeypatch, tasks=("A", "B")):
    from test_ready_runs import plan_runtime

    runtime = plan_runtime(tmp_path, tasks=tasks, extra={"drift": {"gate": "advise"}})
    drift_here(monkeypatch, tmp_path / "crash")
    (tmp_path / "crash").mkdir(exist_ok=True)
    return runtime


def test_a_ready_run_killed_after_verification_checks_drift_only(tmp_path, monkeypatch):
    """34-1: killed with the verification stored and no drift check yet; the same request does
    not verify again and checks drift once."""
    runtime = drift_runtime(tmp_path, monkeypatch, tasks=("A",))
    with Child(tmp_path, ready_scenario(runtime, "ready_drift_before", at=1, drift=True)) as child:
        child.crashed("ready_drift_before")
    assert drift_calls(child.dir) == 0
    again, _view, result, _moved = carry_on(runtime, child.dir, 0)
    assert result["stop"] == "DONE" and result["rows"][0]["state"] == "pr_ready", result
    assert drift_calls(child.dir) == 1 and len(calls(child.dir)) == 1
    assert len(again.store.db.rows("SELECT 1 FROM verification_runs WHERE task_id='A'")) == 1


def test_a_ready_run_killed_after_the_drift_check_never_checks_again(tmp_path, monkeypatch):
    """34-2: killed after the drift check and its usage were stored, before TaskFinished."""
    runtime = drift_runtime(tmp_path, monkeypatch)
    with Child(tmp_path, ready_scenario(runtime, "ready_drift_after", at=1, drift=True)) as child:
        child.crashed("ready_drift_after")
    _again, _view, result, _moved = carry_on(runtime, child.dir, 0)
    assert result["stop"] == "DONE" and [row["state"] for row in result["rows"]] == ["pr_ready", "pr_ready"], result
    assert drift_calls(child.dir) == 2 and len(calls(child.dir)) == 2  # A's once (in the child), B's once


def test_a_ready_run_killed_before_the_drift_usage_stops_on_it(tmp_path, monkeypatch):
    """34-4, 34-6: killed with DriftChecked stored and its usage not; a new request (of this plan
    or another) is refused, the same request classifies the task without sending and stops with
    USAGE_UNRECORDED."""
    from agent_dev.adapters import ready_run_view


    runtime = drift_runtime(tmp_path, monkeypatch)
    with Child(tmp_path, ready_scenario(runtime, "ready_drift_usage", at=1, drift=True)) as child:
        child.crashed("ready_drift_usage")
    _again, view, result, _moved = carry_on(runtime, child.dir, 0)
    assert view["refusal"]["code"] == "PRICE_UNKNOWN"  # a new request is refused
    other = restarted(runtime.root, 0)  # 34-6: and so is another plan's, A not among its targets
    other.store.create_plan("P", "PLAN-2", "D", 1, [{"id": "X", "title": "Other"}])
    other.store.approve("plan", "PLAN-2", 1, "user")
    other.store.create_snapshot("X", other.resolve_snapshot("X"))
    refused = ready_run_view.preview(other, "PLAN-2")["refusal"]
    assert refused["code"] == "PRICE_UNKNOWN" and "A" in refused["message"]
    assert result["stop"] == "USAGE_UNRECORDED", result
    assert [row["state"] for row in result["rows"]] == ["pr_ready", "not_started"]
    assert drift_calls(child.dir) == 1 and len(calls(child.dir)) == 1


def test_a_ready_run_never_carries_on_a_task_a_person_left_blocked(tmp_path):
    """35: killed in the second task's runner; a person resumes it and it stops on the daily cap.
    The same request then classifies it as blocked: no runner call, no approval of anything."""
    from test_daily_cap import set_cap
    from test_ready_runs import plan_runtime

    runtime = plan_runtime(tmp_path)
    with Child(tmp_path, ready_scenario(runtime, "ready_runner")) as child:
        child.crashed("ready_runner")
    person = restarted(runtime.root, TTL)
    set_cap(person, 0.5)  # A already spent 1.0 today
    assert person.execute("B", "by-hand", runner=Runner(child.dir))["state"] == "blocked"
    set_cap(person, 50.0)
    before = len(calls(child.dir))
    _again, _view, result, _moved = carry_on(runtime, child.dir, TTL)
    assert result["rows"][1]["state"] == "blocked" and result["rows"][1]["code"] == "DAILY_CAP", result
    assert result["stop"] == "DAILY_CAP" and len(calls(child.dir)) == before
    assert person.store.db.rows("SELECT 1 FROM events WHERE kind='BudgetPauseApproved'") == []


def test_a_ready_run_killed_after_a_failed_drift_check_never_checks_again(tmp_path, monkeypatch):
    """34-3: the drift check failed (its usage stored) and the process died before TaskFinished;
    the same request does not call the reviewer again."""
    runtime = drift_runtime(tmp_path, monkeypatch)
    with Child(tmp_path, ready_scenario(runtime, "ready_drift_after", at=1, drift=True, drift_fails=True)) as child:
        child.crashed("ready_drift_after")
    from agent_dev.adapters import drift_check

    assert drift_check.status(restarted(runtime.root, 0).store.db, "A")["gate"]["state"] == "failed"
    _again, _view, result, _moved = carry_on(runtime, child.dir, 0)
    assert result["stop"] == "DONE" and result["rows"][0]["state"] == "pr_ready", result
    assert drift_calls(child.dir) == 2  # A's failed one in the child, B's in the restart; A's never again
