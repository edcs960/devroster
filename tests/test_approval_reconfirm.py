"""T-201 PR②: what was confirmed is what is approved and frozen.

A basis that changed after the confirmation asks to confirm again, two approvals of one plan are
serialized, and a snapshot is made only from the profile version and hooks that were confirmed.
"""

import json
import re
import sys
import threading
import time
from types import SimpleNamespace

import pytest
from test_approval_isolation_line import (  # noqa: F401
    command,
    draft,
    hooks,
    plain,
    prepare,
    quick_preview,
    save,
    shown,
    with_commands,
)
from test_approval_prices import project  # noqa: F401  (pytest fixture)

from agent_dev.adapters import (
    agent_console,
    ai_hooks,
    approval_checks,
    approval_isolation,
    approval_prices,
    gate_sandbox,
    quick_fix,
)
from agent_dev.adapters.agent_console import AgentConsole
from agent_dev.adapters.command_line import dispatch, parser
from agent_dev.adapters.workflow_runtime import WorkflowRuntime
from agent_dev.domain.content import canonical, digest
from agent_dev.domain.errors import DomainError, ErrorCode


@pytest.fixture(autouse=True)
def isolating(monkeypatch):
    monkeypatch.setattr(gate_sandbox, "available", lambda **k: ("sandbox-exec", ""))


def test_a_fresh_snapshot_refuses_one_made_meanwhile(project):  # noqa: F811
    runtime = prepare(project)
    plain(runtime)
    runtime.store.approve("plan", "PLAN", 1, "user")
    first = runtime.store.create_snapshot("T", runtime.resolve_snapshot("T"))
    with pytest.raises(DomainError) as caught:
        runtime.store.create_snapshot("T", runtime.resolve_snapshot("T"), fresh=True)
    assert caught.value.code is ErrorCode.STALE_VERSION
    assert runtime.store.db.rows("SELECT snapshot_id FROM tasks WHERE id='T'")[0]["snapshot_id"] == first


def two_events(root):
    hooks(root, {
        "before_verify": [{"name": "pull", "run": [sys.executable, "-c", "pass"], "network": True}],
        "after_edit": [{"name": "fmt", "run": [sys.executable, "-c", "pass"], "network": True}],
    })  # fmt: skip


def test_a_pinned_snapshot_freezes_the_confirmed_profile_and_hooks(project):  # noqa: F811
    """F11: a profile saved and hooks approved after the confirmation are not what it freezes."""
    runtime = prepare(project)
    two_events(project)
    plain(runtime)
    found = approval_isolation.basis(runtime.store.db, project, plan_id="PLAN", read_only=False)
    pin = approval_isolation.pins(found)["T"]
    save(runtime, with_commands(command("late", network=True)))
    hooks(project, {"after_edit": [{"name": "swapped", "run": [sys.executable, "-c", "pass"]}]})
    runtime.store.approve("plan", "PLAN", 1, "user")
    resolved = runtime.resolve_snapshot("T", basis=pin)
    assert resolved["profile_version"] == pin["profile"][0]
    assert resolved["project_hooks"]["digest"] == found.bundle["digest"]
    assert "late" not in json.dumps(resolved["verification"])


def test_a_pin_whose_profile_row_changed_is_refused(project):  # noqa: F811
    runtime = prepare(project)
    plain(runtime)
    found = approval_isolation.basis(runtime.store.db, project, plan_id="PLAN", read_only=False)
    pin = dict(approval_isolation.pins(found)["T"])
    pin["profile"] = [pin["profile"][0], "other-digest"]
    runtime.store.approve("plan", "PLAN", 1, "user")
    with pytest.raises(DomainError, match="다시 눌러") as caught:
        runtime.resolve_snapshot("T", basis=pin)
    assert caught.value.code is ErrorCode.STALE_VERSION


def two_tasks(runtime):
    runtime.store.create_plan(
        "EXAMPLE", "PLAN", "D", 1,
        [{"id": t, "title": "Example task " + t, "system_name": "Example"} for t in ("T1", "T2")],
    )  # fmt: skip
    return "PLAN"


def web_token(root, plan_id="PLAN"):
    db = WorkflowRuntime(root).store.db
    return approval_isolation.basis(
        db, root, plan_id=plan_id, read_only=True, masks=approval_isolation.complete_masks(root)
    ).token


def web_approve(root, token, plan_id="PLAN"):
    args = parser().parse_args(["plan", "approve", plan_id, "--root", str(root)])
    args._confirmed_basis = token
    return dispatch(args)


def counts(root):
    db = WorkflowRuntime(root).store.db
    return (
        db.rows("SELECT COUNT(*) AS n FROM approvals WHERE target_type='plan' AND target_id='PLAN'")[0]["n"],
        db.rows("SELECT COUNT(*) AS n FROM input_snapshots")[0]["n"],
        [(r["id"], r["state"], r["version"], r["snapshot_id"]) for r in db.rows("SELECT * FROM tasks ORDER BY id")],
    )


@pytest.mark.parametrize("case", ["profile", "draft-hooks"])
def test_a_change_before_the_worker_compares_is_refused(project, case):  # noqa: F811
    """F10: what was confirmed changed before the worker read it again."""
    runtime = prepare(project)
    two_events(project)
    if case == "profile":
        plain(runtime)
    else:
        draft(runtime, ["diff_check"])
    token = web_token(project)
    before = counts(project)
    if case == "profile":
        save(runtime, with_commands(command("late", network=True)))
    else:
        hooks(project, {"after_edit": [{"name": "swapped", "run": [sys.executable, "-c", "pass"]}]})
    with pytest.raises(DomainError, match="다시 눌러") as caught:
        web_approve(project, token)
    assert caught.value.code is ErrorCode.STALE_VERSION
    assert counts(project) == before and before[1] == 0


def test_a_change_after_the_worker_compares_reaches_no_snapshot(project, monkeypatch):  # noqa: F811
    """F11: a profile saved and hooks approved while the snapshots are made are not frozen."""
    runtime = prepare(project)
    two_events(project)
    two_tasks(runtime)
    token = web_token(project)
    pinned = approval_isolation.pins(approval_isolation.basis(runtime.store.db, project, plan_id="PLAN", read_only=True))
    original = WorkflowRuntime.resolve_snapshot
    changed = []

    def meanwhile(self, task_id, **kwargs):
        if not changed:
            changed.append(task_id)
            save(self, with_commands(command("late", network=True)))
            hooks(project, {"after_edit": [{"name": "swapped", "run": [sys.executable, "-c", "pass"]}]})
        return original(self, task_id, **kwargs)

    monkeypatch.setattr(WorkflowRuntime, "resolve_snapshot", meanwhile)
    result = web_approve(project, token)
    db = WorkflowRuntime(project).store.db
    for task_id, snapshot_id in result["snapshots"].items():
        resolved = json.loads(db.rows("SELECT resolved_json FROM input_snapshots WHERE id=?", (snapshot_id,))[0]["resolved_json"])
        assert resolved["profile_version"] == pinned[task_id]["profile"][0]
        assert resolved["project_hooks"]["digest"] == pinned[task_id]["hooks"]["digest"]
        assert "late" not in json.dumps(resolved["verification"])


def test_a_held_plan_lease_refuses_the_cli(project):  # noqa: F811
    """F12: the CLI waits its turn behind a web approval of the same plan."""
    runtime = prepare(project)
    plain(runtime)
    grant = runtime.safety.acquire("plan-approval:PLAN", "test", ttl=300)
    try:
        with pytest.raises(DomainError) as caught:
            dispatch(parser().parse_args(["plan", "approve", "PLAN", "--root", str(project)]))
        assert caught.value.code is ErrorCode.LEASE_CONFLICT
        assert counts(project)[0] == 0
    finally:
        runtime.safety.release(grant)


def test_a_snapshot_the_cli_made_first_refuses_the_web(project):  # noqa: F811
    runtime = prepare(project)
    plain(runtime)
    token = web_token(project)
    dispatch(parser().parse_args(["plan", "approve", "PLAN", "--root", str(project)]))
    made = counts(project)[1]
    with pytest.raises(DomainError) as caught:
        web_approve(project, token)
    assert caught.value.code is ErrorCode.STALE_VERSION
    assert counts(project)[1] == made == 1


@pytest.mark.parametrize("moment", ["before-create", "after-approve"])
def test_a_snapshot_slipped_in_is_never_taken(project, monkeypatch, moment):  # noqa: F811
    """F15: a snapshot another request made after the worker compared is refused, not used."""
    runtime = prepare(project)
    plain(runtime)
    token = web_token(project)
    repository = type(runtime.store)
    create, approve = repository.create_snapshot, repository.approve
    slipped = []

    def slip(store):
        if not slipped:
            slipped.append(create(store, "T", WorkflowRuntime(project).resolve_snapshot("T")))

    def creating(self, task_id, resolved, fresh=False):
        if moment == "before-create":
            slip(self)
        return create(self, task_id, resolved, fresh=fresh)

    def approving(self, *args, **kwargs):
        result = approve(self, *args, **kwargs)
        if moment == "after-approve" and args[0] == "plan":
            slip(self)
        return result

    resolve, pinned_calls = WorkflowRuntime.resolve_snapshot, []

    def resolving(self, task_id, **kwargs):
        if kwargs.get("basis") is not None:
            pinned_calls.append(task_id)
        return resolve(self, task_id, **kwargs)

    monkeypatch.setattr(repository, "create_snapshot", creating)
    monkeypatch.setattr(repository, "approve", approving)
    monkeypatch.setattr(WorkflowRuntime, "resolve_snapshot", resolving)
    with pytest.raises(DomainError, match="다시 눌러") as caught:
        web_approve(project, token)
    assert caught.value.code is ErrorCode.STALE_VERSION and slipped
    # Seen in the row: refused before a work folder is prepared for it.
    assert pinned_calls == ([] if moment == "after-approve" else ["T"])


def test_a_changed_pinned_profile_is_refused_before_the_approval(project):  # noqa: F811
    """F16: a draft whose pinned profile no longer matches is refused before anything is approved."""
    runtime = prepare(project)
    draft(runtime, ["diff_check"], pinned="not-the-digest")
    with pytest.raises(DomainError) as caught:
        web_approve(project, {"plan": None, "tasks": [], "hooks": None})
    assert caught.value.code is ErrorCode.POLICY_VIOLATION
    assert counts(project)[0] == 0


def test_a_half_made_plan_recovers_on_reconfirm(project, monkeypatch):  # noqa: F811
    runtime = prepare(project)
    two_tasks(runtime)
    original = WorkflowRuntime.resolve_snapshot
    calls = []

    def once(self, task_id, **kwargs):
        calls.append(task_id)
        if len(calls) == 2:
            raise DomainError(ErrorCode.INVALID_INPUT, "시험용 실패")
        return original(self, task_id, **kwargs)

    monkeypatch.setattr(WorkflowRuntime, "resolve_snapshot", once)
    with pytest.raises(DomainError, match="시험용 실패"):
        web_approve(project, web_token(project))
    first = {r[0]: r[3] for r in counts(project)[2]}
    result = web_approve(project, web_token(project))
    assert result["snapshots"]["T1"] == first["T1"] and result["snapshots"]["T2"] and not first["T2"]


def test_an_empty_plan_is_approved_from_the_web_without_reading_hooks(project):  # noqa: F811
    runtime = prepare(project)
    hooks(project, {"after_edit": [{"name": "fmt", "run": [sys.executable, "-c", "pass"]}]}, approve=False)
    runtime.store.create_plan("EXAMPLE", "PLAN", "D", 1, [])
    assert web_approve(project, web_token(project))["snapshots"] == {}


def test_the_cli_approval_is_unchanged(project):  # noqa: F811
    runtime = prepare(project)
    plain(runtime)
    result = dispatch(parser().parse_args(["plan", "approve", "PLAN", "--root", str(project)]))
    assert list(result["snapshots"]) == ["T"] and result["snapshots"]["T"]
    assert result.get("sandbox_note", "").startswith("검증 격리:")


def quick_token(root):
    store = WorkflowRuntime(root).store
    return quick_fix.confirm_basis(store, root, "source", "버튼 오류", "반응 없음")[2].token


def quick_rows(root):
    db = WorkflowRuntime(root).store.db
    return [
        db.rows(f"SELECT COUNT(*) AS n FROM {table} WHERE id LIKE 'QF-%'")[0]["n"]
        for table in ("design_documents", "task_plans", "tasks")
    ]


def test_a_quick_fix_changed_before_the_worker_creates_nothing(project, monkeypatch):  # noqa: F811
    """F10 (quick fix): the token reaches ``create`` through the worker's arguments."""
    runtime = prepare(project, with_commands(command("e2e", network=True)))
    token = quick_token(project)
    save(runtime, with_commands(mode="require"))
    monkeypatch.setattr("agent_dev.adapters.preparation.require_ai", lambda root: None)
    source = project / "fix.md"
    source.write_text("반응 없음", encoding="utf-8")
    args = parser().parse_args(["task", "quick", "--root", str(project), "--apply", "source", "버튼 오류", str(source)])
    args._confirmed_basis = token
    with pytest.raises(DomainError, match="다시 눌러") as caught:
        dispatch(args)
    assert caught.value.code is ErrorCode.STALE_VERSION
    assert quick_rows(project) == [0, 0, 0]


def test_a_quick_fix_change_after_the_compare_reaches_no_snapshot(project, monkeypatch):  # noqa: F811
    """F11 (quick fix): a profile saved and hooks approved after the compare are not frozen."""
    runtime = prepare(project, with_commands(command("e2e", network=True)))
    two_events(project)
    found = quick_fix.confirm_basis(runtime.store, project, "source", "버튼 오류", "반응 없음")[2]
    repository = type(runtime.store)
    design = repository.design
    changed = []

    def meanwhile(self, *args, **kwargs):
        if not changed:
            changed.append(True)
            save(runtime, with_commands(command("late", network=True)))
            hooks(project, {"after_edit": [{"name": "swapped", "run": [sys.executable, "-c", "pass"]}]})
        return design(self, *args, **kwargs)

    monkeypatch.setattr(repository, "design", meanwhile)
    created = quick_fix.create(runtime, "source", "버튼 오류", "반응 없음", "user", confirmed=found.token)
    db = runtime.store.db
    resolved = json.loads(
        db.rows("SELECT resolved_json FROM input_snapshots WHERE id=?", (created["snapshot"],))[0]["resolved_json"]
    )
    assert changed and resolved["profile_version"] == found.token["tasks"][0]["profile"][0]
    assert resolved["project_hooks"]["digest"] == found.bundle["digest"]
    assert "late" not in json.dumps(resolved["verification"])


def test_a_value_registered_after_the_quick_confirmation_refuses_it(project, monkeypatch):  # noqa: F811
    """F13: a gate named like a value registered after the confirmation is stored masked: confirm again."""
    value = "gate-like-a-value-3301"
    runtime = prepare(project, with_commands(command(value, network=True)))
    token = quick_token(project)
    monkeypatch.setenv("CUSTOM_TOKEN", value)
    with pytest.raises(DomainError, match="다시 눌러") as caught:
        quick_fix.create(runtime, "source", "버튼 오류", "반응 없음", "user", confirmed=token)
    assert caught.value.code is ErrorCode.STALE_VERSION
    assert quick_rows(project) == [0, 0, 0]


def test_a_value_registered_from_the_start_is_no_false_refusal(project, monkeypatch):  # noqa: F811
    value = "gate-like-a-value-3302"
    runtime = prepare(project, with_commands(command(value, network=True)))
    monkeypatch.setenv("CUSTOM_TOKEN", value)
    line, warning = quick_preview(project)
    created = quick_fix.create(runtime, "source", "버튼 오류", "반응 없음", "user", confirmed=quick_token(project))
    after = approval_prices.sandbox_approved(runtime.store, [created["task_id"]])
    assert (line, warning) == (after["note"], after["warning"]) and value not in line


# --- the console: the preview digest stands on the basis, ``start`` compares it (D3-1) ---

PLAN = {"operation": "plan.approve", "fields": {"plan_id": "PLAN"}, "options": {}}
QUICK = {"operation": "task.quick", "fields": {"module": "source", "title": "버튼 오류", "source": "반응 없음"}, "options": {}}


class FakeContext:
    """A spawn context whose processes only record what they were given: no child process."""

    def __init__(self):
        self.started = []

    def Process(self, target, args, daemon):
        context = self

        class Process:
            def start(self):
                context.started.append(args)

            def join(self, timeout=None):
                return None

            def is_alive(self):
                return False

        return Process()

    def Value(self, *args, **kwargs):
        return SimpleNamespace(value=0)


@pytest.fixture
def spawned(monkeypatch):
    context = FakeContext()
    monkeypatch.setattr(agent_console, "multiprocessing", SimpleNamespace(get_context=lambda kind: context))
    monkeypatch.setattr("agent_dev.adapters.preparation.require_ai", lambda root: None)
    return context


def checked(console, payload, request_id=None):
    value = dict(payload, preview_digest=console.preview(payload)["preview_digest"])
    return dict(value, request_id=request_id) if request_id else value


def jobs(root):
    return WorkflowRuntime(root).store.db.rows("SELECT key FROM commands WHERE key LIKE 'web:%'")


def stale(console, payload):
    with pytest.raises(DomainError, match="다시 눌러") as caught:
        console.start(payload)
    assert caught.value.code is ErrorCode.STALE_VERSION


def mode(profile):
    profile["verification"]["sandbox"] = "require"


def network(profile):
    profile["verification"]["commands"][-1]["network"] = False


def ports(profile):
    profile["verification"]["commands"][-1]["network"] = False
    profile["verification"]["commands"][-1]["local_ports"] = [5432]


def limits(profile):
    profile["execution_limits"] = dict(profile.get("execution_limits") or {}, max_attempts=7)


@pytest.mark.parametrize("change", [mode, network, ports, limits, "hooks"], ids=["mode", "network", "ports", "unrelated", "hooks"])
def test_a_change_after_the_preview_needs_a_reconfirm(project, spawned, change):  # noqa: F811
    """F7: any profile save or hook approval after the preview asks to confirm again (D3, 사용자 위임)."""
    runtime = prepare(project, with_commands(command("e2e", network=True)))
    two_events(project)
    plain(runtime)
    console = AgentConsole(project)
    payload = checked(console, PLAN)
    if change == "hooks":
        hooks(project, {"after_edit": [{"name": "fmt", "run": [sys.executable, "-c", "pass"], "network": True}]})
    else:
        save(runtime, change)
    stale(console, payload)
    assert jobs(project) == [] and spawned.started == []


@pytest.mark.parametrize("case", ["command", "cwd", "hook-run"])
def test_the_same_name_with_other_contents_needs_a_reconfirm(project, spawned, case):  # noqa: F811
    """F8: the same names with other contents are another basis."""
    runtime = prepare(project, with_commands(command("e2e", network=True)))
    two_events(project)
    plain(runtime)
    console = AgentConsole(project)
    payload = checked(console, PLAN)
    if case == "hook-run":
        hooks(project, {
            "before_verify": [{"name": "pull", "run": [sys.executable, "-c", "pass;"], "network": True}],
            "after_edit": [{"name": "fmt", "run": [sys.executable, "-c", "pass"], "network": True}],
        })  # fmt: skip
    else:

        def other(profile):
            row = profile["verification"]["commands"][-1]
            if case == "command":
                row["command"] = [sys.executable, "-c", "pass;"]
            else:
                row["cwd"] = "src"

        save(runtime, other)
    stale(console, payload)
    assert jobs(project) == []


def test_a_quick_fix_and_an_old_tab_need_a_reconfirm(project, spawned):  # noqa: F811
    """F9: a quick fix after a profile save, and a tab that still sends the plain digest."""
    runtime = prepare(project, with_commands(command("e2e", network=True)))
    plain(runtime)
    console = AgentConsole(project)
    quick = checked(console, QUICK)
    save(runtime, mode)
    stale(console, quick)
    for payload in (PLAN, QUICK):
        stale(console, dict(payload, preview_digest=digest(payload)))
    assert jobs(project) == []


@pytest.mark.parametrize("payload", [PLAN, QUICK], ids=["plan", "quick"])
def test_the_line_and_the_digest_come_from_one_basis(project, spawned, monkeypatch, payload):  # noqa: F811
    """F14: a profile saved right after the basis was read: the line and the digest are both the old
    one, so ``start`` asks to confirm again."""
    runtime = prepare(project, with_commands(command("e2e", network=True)))
    plain(runtime)
    original = approval_isolation.basis
    seen = []

    def then_saved(*args, **kwargs):
        found = original(*args, **kwargs)
        if not seen:
            seen.append(found)
            save(runtime, mode)
        return found

    monkeypatch.setattr(approval_isolation, "basis", then_saved)
    console = AgentConsole(project)
    preview = console.preview(payload)
    (line,) = [n for n in preview["notes"] if n.startswith("검증 격리:")]
    assert not line.startswith("검증 격리: 필수")
    assert preview["preview_digest"] == digest(dict(payload, basis=seen[0].token))
    stale(console, dict(payload, preview_digest=preview["preview_digest"]))


def test_a_resend_is_answered_without_reading_a_basis(project, spawned, monkeypatch):  # noqa: F811
    runtime = prepare(project)
    plain(runtime)
    record = {"id": "same-1", "operation": "plan.approve", "task_id": "", "state": "succeeded", "created_at": 1.0, "owner": "x"}
    with runtime.store.db.transaction() as connection:
        connection.execute(
            "INSERT INTO commands VALUES(?,?,?,?,?)", ("web:same-1", digest(PLAN), "succeeded", canonical(record), 1.0)
        )
    save(runtime, lambda profile: profile["repositories"].pop("source"))
    calls = []
    monkeypatch.setattr(approval_isolation, "basis", lambda *a, **k: calls.append(1))
    console = AgentConsole(project)
    assert console.start(dict(PLAN, request_id="same-1", preview_digest="anything"))["id"] == "same-1"
    with pytest.raises(DomainError, match="같은 요청 ID"):
        console.start(dict(QUICK, request_id="same-1", preview_digest="anything"))
    assert calls == []


def test_a_resend_that_raced_its_first_gets_the_record(project, spawned, monkeypatch):  # noqa: F811
    """§11 P2-3: the first request was recorded while this one read its basis: the record, not 409."""
    runtime = prepare(project)
    plain(runtime)
    console = AgentConsole(project)
    payload = checked(console, PLAN, request_id="raced-1")
    original = approval_isolation.basis
    record = {"id": "raced-1", "operation": "plan.approve", "task_id": "", "state": "queued", "created_at": 1.0, "owner": "x"}

    def raced(*args, **kwargs):
        with runtime.store.db.transaction() as connection:
            connection.execute(
                "INSERT INTO commands VALUES(?,?,?,?,?)", ("web:raced-1", digest(PLAN), "queued", canonical(record), 1.0)
            )
        save(runtime, mode)
        return original(*args, **kwargs)

    monkeypatch.setattr(approval_isolation, "basis", raced)
    assert console.start(payload)["id"] == "raced-1" and spawned.started == []


def test_an_unreadable_basis_refuses_and_records_nothing(project, spawned, monkeypatch):  # noqa: F811
    runtime = prepare(project)
    two_events(project)
    plain(runtime)
    console = AgentConsole(project)
    payload = checked(console, PLAN)

    def broken(root):
        raise OSError("raw reason text")

    monkeypatch.setattr(ai_hooks, "read_hooks", broken)
    with pytest.raises(DomainError) as caught:
        console.start(payload)
    assert "raw reason" not in str(caught.value) and str(caught.value) in approval_isolation.SHOWN
    assert jobs(project) == []


def test_unapproved_hooks_refuse_with_their_text(project, spawned):  # noqa: F811
    runtime = prepare(project)
    plain(runtime)
    hooks(project, {"after_edit": [{"name": "fmt", "run": [sys.executable, "-c", "pass"]}]}, approve=False)
    console = AgentConsole(project)
    with pytest.raises(DomainError, match=re.escape(ai_hooks.UNAPPROVED)):
        console.start(checked(console, PLAN))
    assert jobs(project) == []


def test_another_refusal_shows_a_fixed_text(project, spawned, monkeypatch):  # noqa: F811
    """사용자 위임(§15): a refusal not in ``SHOWN`` is said with a fixed text when starting."""
    runtime = prepare(project)
    plain(runtime)
    console = AgentConsole(project)
    payload = checked(console, PLAN)

    def refused(*args, **kwargs):
        raise DomainError(ErrorCode.INVALID_INPUT, "user text lib-value-1234")

    monkeypatch.setattr(approval_isolation, "basis", refused)
    with pytest.raises(DomainError) as caught:
        console.start(payload)
    assert str(caught.value) == approval_prices.START_REFUSED and caught.value.code is ErrorCode.INVALID_INPUT


def test_the_server_hands_the_confirmed_basis_to_the_worker(project, spawned):  # noqa: F811
    runtime = prepare(project)
    plain(runtime)
    console = AgentConsole(project)
    console.start(checked(console, PLAN))
    (args,) = spawned.started
    assert args[3]._confirmed_basis == web_token(project)


def test_other_operations_keep_the_plain_digest(project):  # noqa: F811
    prepare(project)
    console = AgentConsole(project)
    payload = {"operation": "preset.list", "fields": {}, "options": {}}
    assert console.preview(payload)["preview_digest"] == digest(payload)


def test_a_missing_plan_is_refused_by_the_approval_not_as_stale(project, spawned):  # noqa: F811
    prepare(project)
    console = AgentConsole(project)
    payload = {"operation": "plan.approve", "fields": {"plan_id": "NOPE"}, "options": {}}
    console.start(checked(console, payload))
    (args,) = spawned.started
    assert args[3]._confirmed_basis["plan"] is None


def test_after_a_reconfirm_the_same_request_id_is_accepted(project, spawned):  # noqa: F811
    runtime = prepare(project)
    plain(runtime)
    console = AgentConsole(project)
    payload = checked(console, PLAN, request_id="again-1")
    save(runtime, mode)
    stale(console, payload)
    assert console.start(checked(console, PLAN, request_id="again-1"))["id"] == "again-1"


def test_without_a_task_db_a_confirmed_operation_is_refused_plainly(tmp_path, spawned):
    console = AgentConsole(tmp_path)
    with pytest.raises(DomainError) as caught:
        console.start(dict(PLAN, preview_digest="x"))
    assert str(caught.value) == approval_isolation.NO_PROFILE


def test_a_name_masked_after_the_confirmation_needs_a_reconfirm(project, monkeypatch):  # noqa: F811
    """Review 1 P2: a value registered after the confirmation masks a command name the snapshot
    would store: the stored inputs changed, so the confirmation is stale."""
    runtime = prepare(project, with_commands(command("alpha-cmd-1", network=True), command("beta-cmd-2", network=True)))
    plain(runtime)
    token = web_token(project)
    monkeypatch.setenv("CUSTOM_TOKEN", "alpha-cmd-1")
    with pytest.raises(DomainError, match="다시 눌러") as caught:
        web_approve(project, token)
    assert caught.value.code is ErrorCode.STALE_VERSION and counts(project)[0] == 0


def test_no_other_approval_reaches_a_quick_plan_before_its_snapshot(project, monkeypatch):  # noqa: F811
    """Review 1 P1: once the quick plan is stored, another approval of it waits for the quick fix's snapshot."""
    runtime = prepare(project, with_commands(command("e2e", network=True)))
    found = quick_fix.confirm_basis(runtime.store, project, "source", "버튼 오류", "반응 없음")[2]
    repository = type(runtime.store)
    approve, other = repository.approve, []

    def meanwhile(self, kind, target, *args, **kwargs):
        result = approve(self, kind, target, *args, **kwargs)
        if kind == "plan" and not other:
            other.append("tried")
            try:
                dispatch(parser().parse_args(["plan", "approve", target, "--root", str(project)]))
                other.append("approved")
            except DomainError as error:
                other.append(error.code)
        return result

    monkeypatch.setattr(repository, "approve", meanwhile)
    created = quick_fix.create(runtime, "source", "버튼 오류", "반응 없음", "user", confirmed=found.token)
    assert other == ["tried", ErrorCode.LEASE_CONFLICT]
    db = runtime.store.db
    resolved = json.loads(
        db.rows("SELECT resolved_json FROM input_snapshots WHERE id=?", (created["snapshot"],))[0]["resolved_json"]
    )
    assert resolved["profile_version"] == found.token["tasks"][0]["profile"][0]


def test_a_value_only_another_module_holds_is_no_reconfirm(project, monkeypatch):  # noqa: F811
    """Review 2 P2: a value in a module the quick snapshot leaves out does not change what it stores."""

    def two_modules(profile):
        profile["repositories"]["aux"] = dict(profile["repositories"]["source"], allowed_paths=["aux-only-path-77"])
        with_commands(command("e2e", network=True))(profile)

    runtime = prepare(project, two_modules)
    token = quick_token(project)
    monkeypatch.setenv("CUSTOM_TOKEN", "aux-only-path-77")
    created = quick_fix.create(runtime, "source", "버튼 오류", "반응 없음", "user", confirmed=token)
    assert created["snapshot"]


def test_the_design_check_and_the_snapshots_share_one_list(project, monkeypatch):  # noqa: F811
    """Review 2 P2: a value registered between the design check and the compare never leaves an
    approval without its snapshots."""
    value = "design-only-value-55"
    runtime = prepare(project)
    runtime.store.design("EXAMPLE", "D2", f"## Scope\nChange source {value}\n## Acceptance\nVerify diff\n## Constraints\nOnly src")
    runtime.store.approve("design", "D2", 1, "user")
    runtime.store.create_plan("EXAMPLE", "PLAN", "D2", 1, [{"id": "T", "title": "Example task", "system_name": "Example"}])
    token = web_token(project)
    checked_masks = approval_checks.snapshot_masks

    def then_registered(*args, **kwargs):
        result = checked_masks(*args, **kwargs)
        monkeypatch.setenv("CUSTOM_TOKEN", value)
        return result

    monkeypatch.setattr(approval_checks, "snapshot_masks", then_registered)
    try:
        result = web_approve(project, token)
    except DomainError:
        assert counts(project)[0] == 0  # refused before the approval
    else:
        assert result["snapshots"]["T"]


def test_a_quick_plan_is_held_from_its_creation(project, monkeypatch):  # noqa: F811
    """Review 2 P3: the lease is held from before the plan is stored, not only after its approval."""
    runtime = prepare(project)
    repository = type(runtime.store)
    create_plan, other = repository.create_plan, []

    def then_approved(self, project_id, plan_id, *args, **kwargs):
        result = create_plan(self, project_id, plan_id, *args, **kwargs)
        try:
            dispatch(parser().parse_args(["plan", "approve", plan_id, "--root", str(project)]))
        except DomainError as error:
            other.append(error.code)
        return result

    monkeypatch.setattr(repository, "create_plan", then_approved)
    quick_fix.create(runtime, "source", "버튼 오류", "반응 없음", "user", confirmed=quick_token(project))
    assert other == [ErrorCode.LEASE_CONFLICT]


def test_a_quick_snapshot_made_meanwhile_is_not_taken(project, monkeypatch):  # noqa: F811
    """Review 2 P3: ``fresh``: a snapshot that exists when the quick fix stores its own is refused."""
    runtime = prepare(project)
    repository, resolve = type(runtime.store), WorkflowRuntime.resolve_snapshot
    create, slipped = repository.create_snapshot, []

    def slip(self, task_id, **kwargs):
        resolved = resolve(self, task_id, **kwargs)
        slipped.append(create(self.store, task_id, resolved))
        return resolved

    monkeypatch.setattr(WorkflowRuntime, "resolve_snapshot", slip)
    with pytest.raises(DomainError) as caught:
        quick_fix.create(runtime, "source", "버튼 오류", "반응 없음", "user")
    assert caught.value.code is ErrorCode.STALE_VERSION and slipped


def test_a_value_registered_after_the_compare_is_not_a_second_list(project, monkeypatch):  # noqa: F811
    """Review 3 P2: the design check of a web approval uses the list the compare used."""
    value = "design-only-value-56"
    runtime = prepare(project)
    runtime.store.design("EXAMPLE", "D2", f"## Scope\nChange source {value}\n## Acceptance\nVerify diff\n## Constraints\nOnly src")
    runtime.store.approve("design", "D2", 1, "user")
    runtime.store.create_plan("EXAMPLE", "PLAN", "D2", 1, [{"id": "T", "title": "Example task", "system_name": "Example"}])
    token = web_token(project)
    compared = approval_isolation.confirmed

    def then_registered(*args, **kwargs):
        result = compared(*args, **kwargs)
        monkeypatch.setenv("CUSTOM_TOKEN", value)
        return result

    monkeypatch.setattr(approval_isolation, "confirmed", then_registered)
    assert web_approve(project, token)["snapshots"]["T"]


class Waited:
    """The console lock, telling when another thread starts to wait on it."""

    def __init__(self, lock):
        self.lock, self.waiting = lock, threading.Event()

    def __enter__(self):
        if threading.current_thread() is not threading.main_thread():
            self.waiting.set()
        self.lock.acquire()
        return self

    def __exit__(self, *exc):
        self.lock.release()


def test_a_resend_waits_for_its_first_to_be_started(project, spawned):  # noqa: F811
    """Review 3 P2: a resend read while its first request is being started is not said interrupted."""
    runtime = prepare(project)
    plain(runtime)
    console = AgentConsole(project)
    console.lock = waited = Waited(console.lock)
    answers = []
    job = {"id": "both-1", "operation": "plan.approve", "task_id": "", "state": "queued",
           "created_at": time.time(), "owner": console.owner}  # fmt: skip

    def resend():
        answers.append(console.start(dict(PLAN, request_id="both-1", preview_digest="anything")))

    with console.lock:  # the first request, between its queued row and its lease
        with runtime.store.db.transaction() as connection:
            connection.execute(
                "INSERT INTO commands VALUES(?,?,?,?,?)", ("web:both-1", digest(PLAN), "queued", canonical(job), job["created_at"])
            )
        second = threading.Thread(target=resend)
        second.start()
        while second.is_alive() and not waited.waiting.wait(0.01):
            pass  # until the resend waits on this lock, or answers without waiting
        runtime.safety.acquire("agent-web:web:both-1", console.owner, ttl=60)
    second.join(timeout=10)
    assert waited.waiting.is_set() and answers and answers[0]["state"] == "queued"


def test_a_missing_plan_ends_with_the_approval_error(project, spawned):  # noqa: F811
    """Review 3 P3: the worker's own refusal, with the args the server handed it."""
    prepare(project)
    console = AgentConsole(project)
    payload = {"operation": "plan.approve", "fields": {"plan_id": "NOPE"}, "options": {}}
    console.start(checked(console, payload))
    (args,) = spawned.started
    with pytest.raises(DomainError, match="없는 계획입니다") as caught:
        dispatch(args[3])
    assert caught.value.code is ErrorCode.INVALID_INPUT
