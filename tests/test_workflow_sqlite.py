import json
import sqlite3
import subprocess
import time
from concurrent.futures import ThreadPoolExecutor

import pytest

from agent_dev.adapters.artifacts import FilesystemArtifacts
from agent_dev.adapters.harness import parse_harness
from agent_dev.adapters.phase_catalog import SnapshotPhaseCatalog
from agent_dev.adapters.state.sqlite.database import Database
from agent_dev.adapters.state.sqlite.safety import ExecutionSafety
from agent_dev.adapters.state.sqlite.store import WorkflowRepository
from agent_dev.adapters.verification import VerificationAdapter
from agent_dev.application.workflow import WorkflowCoordinator
from agent_dev.domain.contracts import PhaseResult
from agent_dev.domain.errors import DomainError, ErrorCode
from agent_dev.domain.status import TaskStatus
from agent_dev.domain.transitions import TransitionContext


@pytest.fixture
def repository(tmp_path):
    repo = WorkflowRepository(Database(tmp_path / "state.db"), secrets=("test-private-secret",))
    repo.register_project("p", "Project", {"token": "test-private-secret"})
    repo.design(
        "p",
        "design",
        "## Scope\nApproved design\n## Acceptance\nTests pass\n## Constraints\nApproved paths only",
    )
    repo.approve("design", "design", 1, "user")
    repo.create_plan("p", "plan", "design", 1, [{"id": "T1", "title": "Implement"}])
    repo.approve("plan", "plan", 1, "user")
    subprocess.run(["git", "init", "-q", str(tmp_path / "worktree")], check=True)
    subprocess.run(
        [
            "git",
            "-C",
            str(tmp_path / "worktree"),
            "-c",
            "user.name=Test",
            "-c",
            "user.email=test@example.test",
            "commit",
            "-q",
            "--allow-empty",
            "-m",
            "base",
        ],
        check=True,
    )
    repo.create_snapshot(
        "T1",
        {
            "design": "## Scope\nApproved design\n## Acceptance\nTests pass\n## Constraints\nApproved paths only",
            "repositories": {"source": {"worktree": str(tmp_path / "worktree")}},
            "phases": [{"id": "developer", "capabilities": ["code.write"]}],
            "verification": {"required_gates": ["unit"], "commands": []},
        },
    )
    return repo


def test_schema_snapshot_approval(repository):
    connection = repository.db.connect()
    assert connection.execute("PRAGMA foreign_keys").fetchone()[0] == 1
    assert connection.execute("PRAGMA journal_mode").fetchone()[0] == "wal"
    connection.close()
    assert "test-private-secret" not in repository.db.path.read_bytes().decode(errors="ignore")
    with pytest.raises(sqlite3.IntegrityError), repository.db.transaction() as connection:
        connection.execute("UPDATE input_snapshots SET resolved_json='{}'")
    repository.design("p", "design", "Revised design")
    assert not repository.approved("T1")
    safety = ExecutionSafety(repository)
    with safety.lease("task:T1") as lease, pytest.raises(DomainError) as error:
        repository.transition(
            "T1", TaskStatus.RUNNING, TransitionContext(expected_version=1), lease
        )
    assert error.value.code == ErrorCode.APPROVAL_REQUIRED


def test_concurrent_lease_fencing_and_recovery(repository):
    safety = ExecutionSafety(repository)

    def acquire(holder):
        try:
            return safety.acquire("task:T1", holder)
        except DomainError:
            return None

    with ThreadPoolExecutor(2) as pool:
        grants = list(pool.map(acquire, ["one", "two"]))
    assert sum(g is not None for g in grants) == 1
    old = next(g for g in grants if g)
    repository.transition(
        "T1",
        TaskStatus.RUNNING,
        TransitionContext(
            expected_version=1,
            dependencies_completed=True,
            preflight_passed=True,
            lease_acquired=True,
        ),
        old,
    )
    first = repository.begin_attempt("T1", "developer", "phase-key", old)
    safety.release(old)
    new = safety.acquire("task:T1", "new")
    assert new["token"] > old["token"]
    with pytest.raises(DomainError):
        repository.finish_attempt(first["id"], "passed", old)
    second = repository.begin_attempt("T1", "developer", "phase-key", new)
    assert second["attempt_no"] == 2
    assert (
        repository.db.rows("SELECT state FROM phase_attempts WHERE id=?", (first["id"],))[0][
            "state"
        ]
        == "interrupted"
    )
    repository.finish_attempt(second["id"], "passed", new)
    assert repository.begin_attempt("T1", "developer", "phase-key", new)["id"] == second["id"]


def test_command_outbox_and_versions(repository):
    safety = ExecutionSafety(repository)
    calls = []
    for _ in range(2):
        assert safety.command("k", {"x": 1}, lambda: calls.append(1) or {"ok": True}) == {
            "ok": True
        }
    assert calls == [1]
    with pytest.raises(DomainError):
        safety.command("k", {"x": 2}, lambda: None)
    deliveries = []
    assert safety.deliver(lambda key, value: deliveries.append(key))["delivered"] > 0
    assert safety.deliver(lambda key, value: deliveries.append(key))["delivered"] == 0
    assert len(deliveries) == len(set(deliveries))
    assert repository.db.rows("SELECT COUNT(*) AS n FROM events")[0]["n"] == len(deliveries)
    with safety.lease("task:T1") as lease, pytest.raises(DomainError) as error:
        repository.transition(
            "T1", TaskStatus.RUNNING, TransitionContext(expected_version=0), lease
        )
    assert error.value.code == ErrorCode.STALE_VERSION


class FakeRunner:
    def __init__(self, outputs):
        self.outputs, self.calls = iter(outputs), 0

    def execute(self, request):
        self.calls += 1
        result = next(self.outputs)
        if isinstance(result, Exception):
            raise result
        return PhaseResult(result)


PASS = '```json\n{"handoff_status":"pass"}\n```'


def coordinator(repository, tmp_path, outputs):
    runner = FakeRunner(outputs)
    return WorkflowCoordinator(
        repository,
        runner,
        FilesystemArtifacts(repository, tmp_path / "output"),
        SnapshotPhaseCatalog(repository, tmp_path),
        parse_harness,
    ), runner


def test_complete_phases_resume_and_required_verification(repository, tmp_path):
    flow, runner = coordinator(repository, tmp_path, [PASS])
    safety = ExecutionSafety(repository)
    with safety.lease("task:T1") as lease:
        assert flow.execute("T1", lease)["state"] == "verifying"
        assert flow.execute("T1", lease)["state"] == "verifying"
        assert runner.calls == 1
        result = VerificationAdapter(repository).verify("T1", lease)
        assert result["passed"] is False
        assert result["state"] == "blocked"
    artifact = repository.db.rows("SELECT * FROM artifacts WHERE kind='phase_output'")[0]
    assert artifact["trust"] == "untrusted"
    assert artifact["attempt_id"]


@pytest.mark.parametrize(
    "output",
    ["", '```json\n{"handoff_status":"pass"}\n```\n```json\n{"handoff_status":"pass"}\n```'],
)
def test_bad_output_preserved_and_blocked(repository, tmp_path, output):
    flow, _ = coordinator(repository, tmp_path, [output])
    with ExecutionSafety(repository).lease("task:T1") as lease:
        assert flow.execute("T1", lease)["state"] == "blocked"
    assert len(repository.db.rows("SELECT * FROM artifacts WHERE kind='phase_output'")) == 1


def test_capacity_resume_creates_attempt(repository, tmp_path):
    flow, runner = coordinator(
        repository, tmp_path, [DomainError(ErrorCode.CAPACITY_EXHAUSTED, "quota"), PASS]
    )
    safety = ExecutionSafety(repository)
    with safety.lease("task:T1") as lease:
        assert flow.execute("T1", lease)["state"] == "waiting_for_capacity"
    with safety.lease("task:T1") as lease:
        assert flow.execute("T1", lease)["state"] == "verifying"
    assert runner.calls == 2
    assert [
        r["state"] for r in repository.db.rows("SELECT * FROM phase_attempts ORDER BY attempt_no")
    ] == ["waiting_for_capacity", "passed"]


def test_bounded_reentry(repository, tmp_path):
    issue = '```json\n{"handoff_status":"issue","issue_type":"bug","root_cause":"bad result","reentry_step_id":"developer"}\n```'
    flow, runner = coordinator(repository, tmp_path, [issue, issue])
    with ExecutionSafety(repository).lease("task:T1") as lease:
        assert flow.execute("T1", lease)["reason"] == "REENTRY_EXHAUSTED"
    assert runner.calls == 2
    assert repository.db.rows("SELECT * FROM findings")[0]["retries"] == 1
    # T-170: the spent budget is tied to its finding and reported.
    from agent_dev.adapters import blocked_report

    got = blocked_report.load(repository.db, "T1")
    assert got["cause"] == "reentry_spent" and got["target"] == "developer" and got["rows_total"] == 2


def test_a_lost_lease_in_a_linear_reentry_is_not_a_spent_budget(repository, tmp_path, monkeypatch):
    issue = '```json\n{"handoff_status":"issue","issue_type":"bug","root_cause":"x","reentry_step_id":"developer"}\n```'
    flow, _ = coordinator(repository, tmp_path, [issue, issue])
    monkeypatch.setattr(repository, "reenter", lambda *a, **k: (_ for _ in ()).throw(DomainError(ErrorCode.LEASE_CONFLICT, "lost")))
    with ExecutionSafety(repository).lease("task:T1") as lease:
        assert flow.execute("T1", lease)["reason"] == "REENTRY_EXHAUSTED"  # the outcome is unchanged
    kinds = [r["kind"] for r in repository.db.rows("SELECT kind FROM events WHERE aggregate_id='T1'")]
    assert "ExecutionBlocked" not in kinds and "ExecutionBlockLinked" not in kinds


def issue(issue_type="implementation", root_cause="bad result", target="developer"):
    decision = {"handoff_status": "issue", "issue_type": issue_type, "root_cause": root_cause, "reentry_step_id": target}
    return "```json\n" + json.dumps(decision, ensure_ascii=False) + "\n```"


def findings(repository):
    return repository.db.rows("SELECT * FROM findings ORDER BY rowid")


def test_a_rephrased_root_cause_does_not_reset_the_linear_retry_budget(repository, tmp_path):
    flow, runner = coordinator(repository, tmp_path, [issue(root_cause="원인 A"), issue(root_cause="다른 표현 B"), PASS])
    with ExecutionSafety(repository).lease("task:T1") as lease:
        assert flow.execute("T1", lease)["reason"] == "REENTRY_EXHAUSTED"
    assert runner.calls == 2 and len(findings(repository)) == 1 and findings(repository)[0]["retries"] == 1


def test_a_new_word_for_the_issue_type_does_not_reset_it_either(repository, tmp_path):
    flow, runner = coordinator(repository, tmp_path, [issue("bug"), issue("Bug Fix"), PASS])  # both: other
    with ExecutionSafety(repository).lease("task:T1") as lease:
        assert flow.execute("T1", lease)["reason"] == "REENTRY_EXHAUSTED"
    assert runner.calls == 2


def test_another_kind_of_issue_has_its_own_budget(repository, tmp_path):
    flow, runner = coordinator(repository, tmp_path, [issue("implementation"), issue("design"), PASS])
    with ExecutionSafety(repository).lease("task:T1") as lease:
        assert flow.execute("T1", lease)["state"] == "verifying"
    assert runner.calls == 3 and len(findings(repository)) == 2


def test_the_linear_key_names_the_phase_that_raised_the_issue(repository, tmp_path):
    from agent_dev.domain.findings import retry_fingerprint

    repository.create_plan("p", "plan2", "design", 1, [{"id": "T2", "title": "Two phases"}])
    repository.approve("plan", "plan2", 1, "user")
    repository.create_snapshot("T2", {
        "design": "## Scope\nApproved design\n## Acceptance\nTests pass\n## Constraints\nApproved paths only",
        "repositories": {"source": {"worktree": str(tmp_path / "worktree")}},
        "phases": [{"id": "developer", "capabilities": ["code.write"]}, {"id": "qa", "capabilities": []}],
        "verification": {"required_gates": ["unit"], "commands": []},
    })  # fmt: skip
    flow, _runner = coordinator(repository, tmp_path, [PASS, issue(), PASS, PASS])
    with ExecutionSafety(repository).lease("task:T2") as lease:
        assert flow.execute("T2", lease)["state"] == "verifying"
    event = repository.db.rows("SELECT payload_json FROM events WHERE aggregate_id='T2' AND kind='FindingDetected'")
    assert len(event) == 1
    assert json.loads(event[0]["payload_json"])["fingerprint"] == retry_fingerprint("T2", "qa", "developer", "implementation")


def test_an_after_edit_hook_failing_with_other_output_still_uses_one_budget(repository, tmp_path):
    runs = iter(range(10))

    def hooks(task_id, event, context):
        return [{"ok": False, "name": "lint", "exit_code": 1, "output": f"line {next(runs)}: error at 12:0{next(runs)}"}]

    runner = FakeRunner([PASS, PASS, PASS])
    flow = WorkflowCoordinator(repository, runner, FilesystemArtifacts(repository, tmp_path / "output"),
                               SnapshotPhaseCatalog(repository, tmp_path), parse_harness, hooks=hooks)  # fmt: skip
    with ExecutionSafety(repository).lease("task:T1") as lease:
        assert flow.execute("T1", lease)["reason"] == "REENTRY_EXHAUSTED"
    assert runner.calls == 2


def test_every_phase_context_lists_the_issue_types(repository, tmp_path):
    from agent_dev.domain.findings import ISSUE_TYPES

    context = json.loads(FilesystemArtifacts(repository, tmp_path / "output").context("T1", "developer"))
    assert all(value in context["issue_type_rule"] for value in ISSUE_TYPES)


def test_a_linear_hook_failing_the_same_way_gets_one_note_then_stops(repository, tmp_path):
    """T-45 on the linear path: the same after_edit failure with nothing changed in between."""
    repository.create_plan("p", "plan3", "design", 1, [{"id": "T3", "title": "Hooked"}])
    repository.approve("plan", "plan3", 1, "user")
    repository.create_snapshot("T3", {
        "design": "## Scope\nApproved design\n## Acceptance\nTests pass\n## Constraints\nApproved paths only",
        "repositories": {"source": {"worktree": str(tmp_path / "worktree")}},
        "phases": [{"id": "developer", "capabilities": ["code.write"]}],
        "verification": {"required_gates": ["unit"], "commands": []},
        "execution_limits": {"max_reentries": 3},
    })  # fmt: skip
    seen = []

    def hooks(task_id, event, context):
        return [{"ok": False, "name": "lint", "exit_code": 1, "output": f"E501 line too long at {time.time()}"}]

    class Recording(FakeRunner):
        def execute(self, request):
            seen.append("repeat_failure_note" in json.loads(request.context))
            return super().execute(request)

    runner = Recording([PASS] * 5)
    flow = WorkflowCoordinator(repository, runner, FilesystemArtifacts(repository, tmp_path / "output"),
                               SnapshotPhaseCatalog(repository, tmp_path), parse_harness, hooks=hooks)  # fmt: skip
    with ExecutionSafety(repository).lease("task:T3") as lease:
        result = flow.execute("T3", lease)
    assert result["state"] == "blocked" and result["reason"] == "UNCHANGED_RETRY"
    assert seen == [False, False, True]  # the note goes with the third try only
    blocked = repository.db.rows("SELECT payload_json FROM events WHERE aggregate_id='T3' AND kind='ExecutionBlocked'")
    assert json.loads(blocked[-1]["payload_json"])["reason"] == "UNCHANGED_RETRY"
    from agent_dev.adapters import blocked_report  # T-170

    assert json.loads(blocked[-1]["payload_json"])["cause"] == "repeat_stop"
    got = blocked_report.load(repository.db, "T3")
    assert got["target"] == "developer" and [r["verdict"] for r in got["rows"]] == ["retry", "note", "stop"]
    assert {r["files_scope"] for r in got["rows"]} == {"unknown"}  # a linear run records no role result


def test_a_linear_hook_failing_the_same_way_after_real_changes_stops_as_repeated(repository, tmp_path):
    repository.create_plan("p", "plan4", "design", 1, [{"id": "T4", "title": "Hooked"}])
    repository.approve("plan", "plan4", 1, "user")
    repository.create_snapshot("T4", {
        "design": "## Scope\nApproved design\n## Acceptance\nTests pass\n## Constraints\nApproved paths only",
        "repositories": {"source": {"worktree": str(tmp_path / "worktree")}},
        "phases": [{"id": "developer", "capabilities": ["code.write"]}],
        "verification": {"required_gates": ["unit"], "commands": []},
        "execution_limits": {"max_reentries": 3},
    })  # fmt: skip
    writes = iter(range(10))

    def hooks(task_id, event, context):
        (tmp_path / "worktree" / f"edit{next(writes)}.txt").write_text("x", encoding="utf-8")  # the step changed files
        return [{"ok": False, "name": "lint", "exit_code": 1, "output": "E501 line too long"}]

    flow = WorkflowCoordinator(repository, FakeRunner([PASS] * 5), FilesystemArtifacts(repository, tmp_path / "output"),
                               SnapshotPhaseCatalog(repository, tmp_path), parse_harness, hooks=hooks)  # fmt: skip
    with ExecutionSafety(repository).lease("task:T4") as lease:
        assert flow.execute("T4", lease)["reason"] == "REPEATED_FAILURE"


def test_a_passing_hook_in_between_ends_the_streak(repository, tmp_path):
    """T-45: the same lint failure with passes between is not "in a row"."""
    repository.create_plan("p", "plan5", "design", 1, [{"id": "T5", "title": "Two steps"}])
    repository.approve("plan", "plan5", 1, "user")
    repository.create_snapshot("T5", {
        "design": "## Scope\nApproved design\n## Acceptance\nTests pass\n## Constraints\nApproved paths only",
        "repositories": {"source": {"worktree": str(tmp_path / "worktree")}},
        "phases": [{"id": "developer", "capabilities": ["code.write"]}, {"id": "qa", "capabilities": []}],
        "verification": {"required_gates": ["unit"], "commands": []},
        "execution_limits": {"max_reentries": 5},
    })  # fmt: skip
    runs = iter(range(1, 20))

    def hooks(task_id, event, context):
        return [{"ok": next(runs) % 2 == 0, "name": "lint", "exit_code": 1, "output": "E501 line too long"}]

    outputs = [PASS, PASS, issue(target="developer"), PASS, PASS, issue(target="developer"), PASS, PASS, PASS]
    flow = WorkflowCoordinator(repository, FakeRunner(outputs), FilesystemArtifacts(repository, tmp_path / "output"),
                               SnapshotPhaseCatalog(repository, tmp_path), parse_harness, hooks=hooks)  # fmt: skip
    with ExecutionSafety(repository).lease("task:T5") as lease:
        assert flow.execute("T5", lease)["state"] == "verifying"
