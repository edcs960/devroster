"""T-201 PR①: the confirmation's isolation line is what the approval freezes.

The line before approving (operator console) and the line the CLI reports after approving read
the same approval inputs: a handoff draft's tasks and pinned profile, its scope, the approved
hooks, existing snapshots, and the definition a quick fix stores.
"""

import json
import sys

import pytest
from test_approval_prices import project  # noqa: F401  (pytest fixture)

from agent_dev.adapters import (
    ai_hooks,
    approval_isolation,
    approval_prices,
    gate_sandbox,
    quick_fix,
    sandbox_approval,
    workspace_trust,
)
from agent_dev.adapters.agent_console import AgentConsole
from agent_dev.adapters.command_line import dispatch, parser
from agent_dev.adapters.workflow_runtime import WorkflowRuntime
from agent_dev.domain.content import digest


@pytest.fixture(autouse=True)
def isolating(monkeypatch):
    monkeypatch.setattr(gate_sandbox, "available", lambda **k: ("sandbox-exec", ""))


def command(name, repository="source", **extra):
    return {"name": name, "repository": repository, "command": [sys.executable, "-c", "pass"], **extra}


def save(runtime, change):
    row = approval_isolation.profile_row(runtime.store.db, "EXAMPLE")
    profile = json.loads(row["content_json"])
    change(profile)
    version = runtime.store.db.rows("SELECT version FROM projects WHERE id='EXAMPLE'")[0]["version"]
    runtime.store.revise_profile("EXAMPLE", profile, version)


def prepare(root, change=lambda profile: None):
    """The fixture project's profile, as ``approve_plan`` in test_approval_prices makes it runnable."""
    runtime = WorkflowRuntime(root)
    profile = json.loads((root / ".agent-dev/config/profile.json").read_text(encoding="utf-8"))
    profile.pop("workflow", None)
    profile["role_context"] = {k: v for k, v in profile["role_context"].items() if k in {"planner", "developer", "qa"}}
    profile["runners"][0]["authenticated"] = True
    change(profile)
    version = runtime.store.db.rows("SELECT version FROM projects WHERE id='EXAMPLE'")[0]["version"]
    runtime.store.revise_profile("EXAMPLE", profile, version)
    runtime.store.design("EXAMPLE", "D", "## Scope\nChange source\n## Acceptance\nVerify diff\n## Constraints\nOnly src")
    runtime.store.approve("design", "D", 1, "user")
    return runtime


def with_commands(*rows, mode=None):
    def change(profile):
        verification = dict(profile["verification"], commands=profile["verification"]["commands"] + list(rows))
        if mode:
            verification["sandbox"] = mode
        profile["verification"] = verification

    return change


def draft(runtime, gates, pinned=None, module="source", tasks=None):
    """A Studio handoff draft: its tasks exist only in ``PlanDraftCreated`` until the approval.
    ``tasks``: (id, gates) in the order the draft lists them (default: one task T1 with ``gates``)."""
    row = approval_isolation.profile_row(runtime.store.db, "EXAMPLE")

    def scope(selected):
        return {"profile_version": row["version"], "profile_digest": pinned or row["digest"], "module_id": module,
                "allowed_paths": ["src"], "verification_gates": list(selected)}  # fmt: skip

    store = runtime.store
    listed = tasks or [("T1", gates)]
    pending = json.loads(store._json([
        {"id": task_id, "title": "Handoff task " + task_id, "system_name": "Example", "handoff_scope": scope(selected)}
        for task_id, selected in listed
    ]))  # fmt: skip
    with store.db.transaction() as connection:
        connection.execute(
            "INSERT INTO task_plans VALUES(?,?,?,?,?,?, 'approval_pending')", ("PLAN", "EXAMPLE", "D", 1, 1, digest(pending))
        )
        store._event(connection, "PLAN", "PlanDraftCreated", {"pending_tasks": pending, "profile_version": row["version"]})
    return "PLAN"


def plain(runtime):
    runtime.store.create_plan("EXAMPLE", "PLAN", "D", 1, [{"id": "T", "title": "Example task", "system_name": "Example"}])
    return "PLAN"


def shown(root, plan_id="PLAN"):
    value = AgentConsole(root).preview({"operation": "plan.approve", "fields": {"plan_id": plan_id}, "options": {}})
    lines = [note for note in value["notes"] if note.startswith("검증 격리:")]
    return (lines[0] if lines else ""), value.get("sandbox_warning", "")


def approved(root, plan_id="PLAN"):
    result = dispatch(parser().parse_args(["plan", "approve", plan_id, "--root", str(root)]))
    return result.get("sandbox_note", ""), result.get("sandbox_warning", "")


def hooks(root, value, approve=True):
    path = root / ".ai/hooks/hooks.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value, ensure_ascii=False), encoding="utf-8")
    if approve:
        ai_hooks.approve(ai_hooks._config(root), root, ai_hooks.read_hooks(root)["digest"])


def test_a_handoff_draft_shows_the_line_its_approval_will_freeze(project, monkeypatch):  # noqa: F811
    """F1: before T-201 a draft had no task rows, so the confirmation had no line at all."""
    monkeypatch.setattr(gate_sandbox, "available", lambda **k: (None, "시험용 이유"))
    runtime = prepare(project, with_commands(command("e2e", network=True), mode="require"))
    draft(runtime, ["diff_check", "e2e"])
    line, warning = shown(project)
    assert line.startswith("검증 격리: 필수") and "네트워크 허용 명령: e2e" in line
    assert "'필수'" in warning


def _two_events(root):
    # Written in reverse name order: the approved snapshot stores event names sorted.
    hooks(root, {
        "before_verify": [{"name": "db", "run": [sys.executable, "-c", "pass"], "local_ports": [5432]},
                          {"name": "pull", "run": [sys.executable, "-c", "pass"], "network": True}],
        "after_edit": [{"name": "fmt", "run": [sys.executable, "-c", "pass"], "network": True}],
    })  # fmt: skip


@pytest.mark.parametrize(
    "case",
    ["draft", "scope", "hooks", "no-verification"],
)
def test_the_line_before_approving_is_the_line_after(project, case):  # noqa: F811
    """F2: ① a draft ② commands outside the handoff's scope ③ hooks of two events ④ a profile
    without verification (its snapshot freezes 'off') with an approved hook."""
    if case == "scope":
        def change(profile):
            profile["repositories"]["docs"] = {"path": ".", "allowed_paths": ["docs"]}
            with_commands(command("e2e", network=True), command("lint", network=True),
                          command("loose", repository=None, network=True), command("remote", repository="docs", network=True))(profile)  # fmt: skip

        runtime = prepare(project, change)
        draft(runtime, ["diff_check", "e2e", "remote"])  # "remote" is selected but belongs to another module
    elif case == "no-verification":
        runtime = prepare(project, lambda profile: profile.pop("verification"))
        _two_events(project)
        plain(runtime)
    else:
        runtime = prepare(project, with_commands(command("e2e", network=True)))
        if case == "hooks":
            _two_events(project)
        draft(runtime, ["diff_check", "e2e"])
    before = shown(project)
    after = approved(project)
    assert before == after and before[0]
    if case == "scope":
        assert "lint" not in before[0] and "loose" not in before[0] and "remote" not in before[0]
    if case == "hooks":
        assert "네트워크 허용 명령: e2e, 훅 fmt, 훅 pull" in before[0] and "훅 db(5432)" in before[0]
    if case == "no-verification":
        assert before[0].startswith("검증 격리: 끔") and before[1] == sandbox_approval.APPROVAL_OFF


def test_an_approved_task_keeps_the_line_of_its_snapshot(project):  # noqa: F811
    """F3: after the snapshot, a newer profile is not what this task runs with."""
    runtime = prepare(project)
    plain(runtime)
    frozen = approved(project)
    save(runtime, with_commands(command("e2e", network=True)))
    assert shown(project) == frozen and "e2e" not in frozen[0]


def quick_preview(root):
    value = AgentConsole(root).preview(
        {"operation": "task.quick", "fields": {"module": "source", "title": "버튼 오류", "source": "반응 없음"}, "options": {}}
    )
    lines = [note for note in value["notes"] if note.startswith("검증 격리:")]
    return (lines[0] if lines else ""), value.get("sandbox_warning", "")


def test_a_quick_fix_line_is_the_line_of_its_task(project):  # noqa: F811
    """F4: only the module's commands, as the quick task's snapshot freezes them."""
    runtime = prepare(project, with_commands(command("e2e", network=True), command("loose", repository=None, network=True)))
    before = quick_preview(project)
    created = quick_fix.create(runtime, "source", "버튼 오류", "반응 없음", "user")
    after = approval_prices.sandbox_approved(runtime.store, [created["task_id"]])
    assert before == (after["note"], after["warning"])
    assert "e2e" in before[0] and "loose" not in before[0]


def test_a_quick_fix_line_comes_from_the_profile_its_scope_pins(project, monkeypatch):  # noqa: F811
    """F5: a profile saved right after the scope was pinned is not in the line (it was before)."""
    runtime = prepare(project, with_commands(command("e2e")))
    original = quick_fix.preview

    def network_on(profile):
        for row in profile["verification"]["commands"]:
            row["network"] = row["network"] if "network" in row else row["name"] == "e2e"

    def then_saved(*args, **kwargs):
        plan = original(*args, **kwargs)
        save(runtime, network_on)  # the same gate, now with the network
        return plan

    monkeypatch.setattr(quick_fix, "preview", then_saved)
    line, _warning = quick_preview(project)
    assert line.startswith("검증 격리:") and "네트워크 허용" not in line


@pytest.mark.parametrize("mode", ["prefer", "require"])
def test_a_failing_availability_check_keeps_the_three_items(project, monkeypatch, mode):  # noqa: F811
    """F6: the mode, the network and the ports stay; nothing is asserted about this computer."""
    monkeypatch.setattr(gate_sandbox, "available", lambda **k: (_ for _ in ()).throw(OSError("probe broke")))
    runtime = prepare(project, with_commands(command("e2e", network=True), command("db", local_ports=[5432]), mode=mode))
    plain(runtime)
    line, warning = shown(project)
    label = sandbox_approval.MODE_LABELS[mode]
    assert line.startswith(f"검증 격리: {label} · 이 컴퓨터: 확인하지 못함")
    assert "네트워크 허용 명령: e2e" in line and f"db(5432)({sandbox_approval.PORTS_UNKNOWN})" in line
    assert "격리 없음" not in line and "쓸 수 없습니다" not in warning and "probe broke" not in line + warning
    assert (warning == sandbox_approval.REQUIRED_UNKNOWN) is (mode == "require")


def test_a_draft_line_stays_when_the_latest_profile_changes(project):  # noqa: F811
    runtime = prepare(project)
    draft(runtime, ["diff_check"])
    before = shown(project)
    save(runtime, with_commands(command("e2e", network=True), mode="off"))
    assert shown(project) == before and before[0]


def test_a_new_task_with_unapproved_hooks_says_so_instead_of_a_line(project):  # noqa: F811
    runtime = prepare(project)
    plain(runtime)
    hooks(project, {"after_edit": [{"name": "fmt", "run": [sys.executable, "-c", "pass"]}]}, approve=False)
    assert shown(project) == ("", ai_hooks.UNAPPROVED)


def test_a_plan_of_approved_tasks_reads_no_current_hooks(project):  # noqa: F811
    runtime = prepare(project)
    plain(runtime)
    frozen = approved(project)
    hooks(project, {"after_edit": [{"name": "fmt", "run": [sys.executable, "-c", "pass"], "network": True}]}, approve=False)
    assert shown(project) == frozen


def test_the_confirmation_never_updates_the_trust_ledger(project, monkeypatch):  # noqa: F811
    runtime = prepare(project)
    _two_events(project)
    plain(runtime)

    def refused(*args, **kwargs):
        raise AssertionError("is_trusted")

    monkeypatch.setattr(workspace_trust, "is_trusted", refused)
    found = approval_isolation.basis(runtime.store.db, project, plan_id="PLAN", read_only=True)
    assert found.bundle["digest"] == ai_hooks.read_hooks(project)["digest"] and found.token["hooks"]


def test_a_changed_pinned_profile_is_said_not_skipped(project):  # noqa: F811
    """A handoff whose pinned version no longer has the pinned digest: the approval refuses it."""
    runtime = prepare(project)
    draft(runtime, ["diff_check"], pinned="0" * 64)
    assert shown(project) == ("", approval_isolation.HANDOFF_CHANGED)


def test_hooks_are_read_from_the_settings_folder_the_runtime_uses(project):  # noqa: F811
    """A console given the source folder reads the same hooks as the approval."""
    runtime = prepare(project)
    _two_events(project)
    plain(runtime)
    from_source = approval_isolation.basis(runtime.store.db, project, plan_id="PLAN", read_only=True)
    from_settings = approval_isolation.basis(runtime.store.db, runtime.root, plan_id="PLAN", read_only=True)
    assert from_source.token == from_settings.token and from_source.bundle == from_settings.bundle


def test_tasks_listed_out_of_id_order_give_the_same_line(project):  # noqa: F811
    """The confirmation and the CLI report both name commands in task ID order."""
    runtime = prepare(project, with_commands(command("e2e", network=True), command("lint", network=True)))
    draft(runtime, None, tasks=[("T2", ["e2e"]), ("T1", ["lint"])])
    before = shown(project)
    assert before == approved(project) and "네트워크 허용 명령: lint, e2e" in before[0]


def test_a_handoff_module_the_profile_lost_is_refused_before_the_approval(project):  # noqa: F811
    runtime = prepare(project)
    draft(runtime, ["diff_check"], module="gone")
    assert shown(project) == ("", approval_isolation.MODULE_GONE)


def test_a_hook_file_the_approval_cannot_read_gets_a_fixed_text(project):  # noqa: F811
    """A hook error may quote what the file holds (an event name); the confirmation never does."""
    runtime = prepare(project)
    plain(runtime)
    hooks(project, {"name-like-a-value-7731": [{"run": [sys.executable, "-c", "pass"]}]}, approve=False)
    line, warning = shown(project)
    assert (line, warning) == ("", approval_isolation.HOOKS_UNREADABLE) and "7731" not in warning


def test_the_basis_holds_the_hook_events_it_shows(project, monkeypatch):  # noqa: F811
    """Events read from one content and a folder digest of another never make the same basis."""
    runtime = prepare(project)
    _two_events(project)
    plain(runtime)
    stable = approval_isolation.basis(runtime.store.db, project, plan_id="PLAN", read_only=True)
    original = ai_hooks.read_hooks

    def mixed(root):
        value = original(root)
        return dict(value, events={"after_edit": [{"name": "fmt", "run": [sys.executable, "-c", "pass"], "timeout": 120}]})

    monkeypatch.setattr(ai_hooks, "read_hooks", mixed)
    torn = approval_isolation.basis(runtime.store.db, project, plan_id="PLAN", read_only=True)
    assert torn.bundle["digest"] == stable.bundle["digest"] and torn.token != stable.token


def test_names_read_now_are_masked_with_the_values_registered_now(project, monkeypatch):  # noqa: F811
    """Hook and gate names are read at the confirmation; a value registered after the screen
    opened is masked there too, and a quick fix shows the gates as its task stores them."""
    value = "name-like-a-value-7731"
    runtime = prepare(project, with_commands(command(value, network=True)))
    hooks(project, {"after_edit": [{"name": value + "-hook", "run": [sys.executable, "-c", "pass"], "network": True}]})
    plain(runtime)
    console = AgentConsole(project)
    monkeypatch.setenv("CUSTOM_TOKEN", value)
    plan = console.preview({"operation": "plan.approve", "fields": {"plan_id": "PLAN"}, "options": {}})
    quick = console.preview(
        {"operation": "task.quick", "fields": {"module": "source", "title": "버튼 오류", "source": "반응 없음"}, "options": {}}
    )
    assert value not in json.dumps(plan, ensure_ascii=False) and value not in json.dumps(quick, ensure_ascii=False)
    assert any(n.startswith("검증 격리:") for n in plan["notes"]) and "diff_check" in quick["quick_fix"]["verification_gates"]


def test_an_override_the_snapshot_refuses_gets_no_line(project):  # noqa: F811
    """A CLI plan whose task overrides keys a profile cannot hold (e.g. project_hooks)."""
    runtime = prepare(project)
    runtime.store.create_plan("EXAMPLE", "PLAN", "D", 1, [
        {"id": "T", "title": "Example task", "system_name": "Example",
         "config_override": {"project_hooks": {"events": {"after_edit": [{"name": "x", "run": ["x"], "network": True}]}}}},
    ])  # fmt: skip
    assert shown(project) == ("", approval_isolation.REFUSED)  # a fixed text: the key list is user text


def test_a_test_level_the_snapshot_refuses_gets_no_line(project):  # noqa: F811
    """A CLI profile with a level a report cannot read: the approval refuses it, so no line."""
    runtime = prepare(project, with_commands(command("e2e", network=True, level="smoke")))
    plain(runtime)
    assert shown(project) == ("", approval_isolation.REFUSED)


def test_without_the_complete_mask_list_there_is_no_line(project, monkeypatch):  # noqa: F811
    runtime = prepare(project, with_commands(command("e2e", network=True)))
    plain(runtime)

    def unreadable(root):
        raise approval_isolation.DomainError(approval_isolation.ErrorCode.CAPABILITY_UNAVAILABLE, "읽지 못함")

    monkeypatch.setattr(approval_isolation, "complete_masks", unreadable)
    assert shown(project) == ("", approval_isolation.UNREADABLE)


def test_the_quick_scope_shown_is_masked_with_the_values_now(project, monkeypatch):  # noqa: F811
    """The paths and gates a quick fix shows are those its task stores (masked with the list now)."""
    value = "lib-value-4421"

    def change(profile):
        profile["repositories"]["source"]["allowed_paths"] = ["src", value]
        with_commands(command("gate-8822", network=True))(profile)

    prepare(project, change)
    console = AgentConsole(project)
    monkeypatch.setenv("CUSTOM_TOKEN", value)
    quick = console.preview(
        {"operation": "task.quick", "fields": {"module": "source", "title": "버튼 오류", "source": "반응 없음"}, "options": {}}
    )
    assert value not in json.dumps(quick["quick_fix"]["allowed_paths"]) and "src" in quick["quick_fix"]["allowed_paths"]
    assert not any(value in note for note in quick["notes"])


def test_a_draft_its_approval_would_refuse_gets_no_line(project, monkeypatch):  # noqa: F811
    """A gate name registered as a value after the draft: the approval's digest check fails, so no line."""
    value = "gate-like-a-value-5511"
    runtime = prepare(project, with_commands(command(value, network=True)))
    draft(runtime, ["diff_check", value])
    monkeypatch.setenv("CUSTOM_TOKEN", value)
    assert shown(project) == ("", approval_isolation.DRAFT_CHANGED)


def test_names_masked_alike_are_counted_as_the_snapshot_stores_them(project, monkeypatch):  # noqa: F811
    first, second = "first-value-6611", "second-value-6612"
    runtime = prepare(project, with_commands(command(first, network=True), command(second, network=True)))
    plain(runtime)
    monkeypatch.setenv("CUSTOM_TOKEN", first)
    monkeypatch.setenv("OTHER_TOKEN", second)
    before = shown(project)
    assert before == approved(project) and first not in before[0] and second not in before[0]


def test_without_the_list_a_quick_scope_is_not_shown(project, monkeypatch):  # noqa: F811
    value = "lib-value-8821"

    def change(profile):
        profile["repositories"]["source"]["allowed_paths"] = ["src", value]
        with_commands(command("gate-8822", network=True))(profile)

    prepare(project, change)
    console = AgentConsole(project)
    monkeypatch.setenv("CUSTOM_TOKEN", value)

    def unreadable(root):
        raise approval_isolation.DomainError(approval_isolation.ErrorCode.CAPABILITY_UNAVAILABLE, "읽지 못함")

    monkeypatch.setattr(approval_isolation, "complete_masks", unreadable)
    quick = console.preview(
        {"operation": "task.quick", "fields": {"module": "source", "title": "버튼 오류", "source": "반응 없음"}, "options": {}}
    )
    assert quick["quick_fix"]["allowed_paths"] == [quick_fix.HIDDEN] and not any(value in note for note in quick["notes"])
    assert quick["sandbox_warning"] == approval_isolation.UNREADABLE
    assert quick["quick_fix"]["verification_gates"] == [quick_fix.HIDDEN]
    assert any(n.startswith("흐름: ") and n.endswith("(" + quick_fix.HIDDEN + ")") for n in quick["notes"])
    assert "수정 허용 경로: " + quick_fix.HIDDEN in quick["notes"]
    assert not any("gate-8822" in note for note in quick["notes"])


def test_an_empty_list_read_now_is_used_as_it_is(project, monkeypatch):  # noqa: F811
    """A value removed after the screen opened is no longer masked: the line is what the approval freezes."""
    value = "gate-value-9931"
    runtime = prepare(project, with_commands(command(value, network=True)))
    monkeypatch.setenv("CUSTOM_TOKEN", value)
    console = AgentConsole(project)
    monkeypatch.delenv("CUSTOM_TOKEN")
    monkeypatch.setattr(approval_isolation, "complete_masks", lambda root: ())
    quick = console.preview(
        {"operation": "task.quick", "fields": {"module": "source", "title": "버튼 오류", "source": "반응 없음"}, "options": {}}
    )
    (line,) = [n for n in quick["notes"] if n.startswith("검증 격리:")]
    # Counted as the approval freezes it (the screen's older list may still mask the name it shows).
    assert "네트워크 허용 명령: " in line and runtime


def test_a_quick_basis_holds_its_views_in_the_stored_form(project):  # noqa: F811
    """PR① review 5 P3: the masks given to ``confirm_basis`` reach its basis too."""
    value = "hook-like-a-value-4471"
    runtime = prepare(project)
    hooks(project, {"after_edit": [{"name": value, "run": [sys.executable, "-c", "pass"], "network": True}]})
    _, _, found = quick_fix.confirm_basis(runtime.store, project, "source", "버튼 오류", "반응 없음", masks=(value,))
    assert value not in json.dumps(found.views, ensure_ascii=False)
