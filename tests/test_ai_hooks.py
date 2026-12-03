"""Project hooks (.ai/hooks): validation, approval, and the moments DevRoster runs them."""

import json
import os
import sys

import pytest
from test_reusable_workspace import Runner, approved, workspace  # noqa: F401 - fixture

from agent_dev.adapters import ai_hooks
from agent_dev.domain.errors import DomainError, ErrorCode


def write_hooks(root, value):
    path = root / ".ai/hooks/hooks.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value, ensure_ascii=False), encoding="utf-8")


def py(code):
    # -X utf8: the hook prints Korean; a Windows console code page (cp1252) cannot write it.
    return [sys.executable, "-X", "utf8", "-c", code]


def approve(root):
    config = ai_hooks._config(root)
    return ai_hooks.approve(config, root, ai_hooks.read_hooks(root)["digest"])


@pytest.mark.parametrize(
    "value",
    [
        {"after_commit": [{"run": ["true"]}]},
        {"after_edit": [{"run": "npm run lint"}]},
        {"after_edit": [{"run": []}]},
        {"after_edit": [{"run": ["x"], "timeout": 0}]},
        {"after_edit": [{"run": ["x"], "timeout": 601}]},
        {"after_edit": [{"run": ["echo", "ghp_" + "a" * 30]}]},
        {"after_edit": [{"run": ["x"]}] * 11},
        ["not", "an", "object"],
    ],
    ids=["unknown-event", "shell-string", "empty", "timeout-0", "timeout-601", "secret", "too-many", "list"],
)
def test_invalid_hooks_are_refused(tmp_path, value):
    write_hooks(tmp_path, value)
    with pytest.raises(DomainError):
        ai_hooks.read_hooks(tmp_path)


def test_links_inside_hooks_are_refused(tmp_path):
    write_hooks(tmp_path, {"after_edit": [{"run": ["x"]}]})
    (tmp_path / "outside.sh").write_text("echo", encoding="utf-8")
    os.symlink(tmp_path / "outside.sh", tmp_path / ".ai/hooks/run.sh")
    with pytest.raises(DomainError):
        ai_hooks.read_hooks(tmp_path)


def test_no_hooks_file_means_no_hooks(tmp_path):
    assert ai_hooks.read_hooks(tmp_path) == {"events": {}, "digest": ""}


def test_approval_never_lands_in_a_plain_repository(tmp_path):
    write_hooks(tmp_path, {"after_edit": [{"run": ["x"]}]})
    with pytest.raises(DomainError):
        ai_hooks.approve(tmp_path, tmp_path, ai_hooks.read_hooks(tmp_path)["digest"])
    assert not (tmp_path / ai_hooks.APPROVAL_FILE).exists()


def test_tasks_need_the_exact_hooks_approved(workspace):  # noqa: F811
    write_hooks(workspace, {"before_verify": [{"run": py("print('ok')")}]})
    with pytest.raises(DomainError) as error:
        approved(workspace)
    assert error.value.code == ErrorCode.APPROVAL_REQUIRED
    stale = ai_hooks.read_hooks(workspace)["digest"]
    (workspace / ".ai/hooks/prepare.sh").write_text("echo changed", encoding="utf-8")
    with pytest.raises(DomainError) as error:
        ai_hooks.approve(ai_hooks._config(workspace), workspace, stale)
    assert error.value.code == ErrorCode.STALE_VERSION  # Reviewed content changed meanwhile.
    approve(workspace)
    from agent_dev.adapters.workflow_runtime import WorkflowRuntime

    runtime = WorkflowRuntime(workspace)  # Design and plan were approved before the refusal.
    runtime.store.create_snapshot("T", runtime.resolve_snapshot("T"))
    assert "before_verify" in runtime.store.snapshot("T")["resolved"]["project_hooks"]["events"]


def approved_here(root, hooks):
    """A workspace made here with ``hooks`` approved: (bundle as an approved task holds it, config)."""
    from agent_dev.adapters.workspace import initialize

    initialize(root)
    write_hooks(root, hooks)
    approve(root)
    return dict(ai_hooks.read_hooks(root), root=str(root.resolve())), ai_hooks._config(root)


def test_hooks_changed_after_approval_do_not_run(tmp_path):
    bundle, config = approved_here(tmp_path, {"after_edit": [{"run": py("print('ran')")}]})
    assert ai_hooks.run("after_edit", bundle, tmp_path, tmp_path, {}, config_root=config)[0]["ok"]
    write_hooks(tmp_path, {"after_edit": [{"run": py("print('changed')")}]})
    result = ai_hooks.run("after_edit", bundle, tmp_path, tmp_path, {}, config_root=config)
    assert not result[0]["ok"] and "바뀌어" in result[0]["output"]


def test_hook_gets_context_but_no_secrets(tmp_path, monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", "sk-test-not-for-hooks-123456")
    bundle, config = approved_here(tmp_path, {"after_edit": [{"run": py(
        "import os; print(os.environ.get('DEVROSTER_EVENT'), os.environ.get('DEVROSTER_PHASE'), "
        "os.environ.get('OPENAI_API_KEY'))"
    )}]})
    output = ai_hooks.run("after_edit", bundle, tmp_path, tmp_path, {"phase": "developer"}, config_root=config)[0]["output"]
    assert output.split() == ["after_edit", "developer", "None"]


def test_failing_after_edit_sends_the_code_phase_back(workspace):  # noqa: F811
    write_hooks(workspace, {"after_edit": [{"name": "lint", "run": py("import sys; print('lint 실패'); sys.exit(3)")}]})
    approve(workspace)
    runtime = approved(workspace)
    result = runtime.execute("T", "run", runner=Runner())
    assert result["state"] != "verifying"
    runs = [json.loads(r["payload_json"]) for r in runtime.store.db.rows(
        "SELECT payload_json FROM events WHERE aggregate_id='T' AND kind='HookRun'"
    )]
    assert runs and runs[0]["event"] == "after_edit" and runs[0]["results"][0]["exit_code"] == 3
    assert "lint 실패" in runs[0]["results"][0]["output"]


def test_passing_after_edit_lets_the_task_continue(workspace):  # noqa: F811
    write_hooks(workspace, {"after_edit": [{"run": py("print('lint ok')")}]})
    approve(workspace)
    runtime = approved(workspace)
    assert runtime.execute("T", "run", runner=Runner())["state"] == "verifying"


def test_failing_before_verify_fails_verification(workspace):  # noqa: F811
    write_hooks(workspace, {"before_verify": [{"name": "db", "run": py("import sys; sys.exit(1)")}]})
    approve(workspace)
    runtime = approved(workspace)
    runtime.execute("T", "run", runner=Runner())
    runtime.execute("T", "verify", verify=True)
    rows = runtime.store.db.rows(
        "SELECT r.gate, r.passed FROM verification_results r JOIN verification_runs v ON v.id=r.run_id WHERE v.task_id='T'"
    )
    assert {"gate": "hook:db", "passed": 0} in [dict(r) for r in rows]
    assert runtime.store.task("T").state.value != "pr_ready"


def test_record_only_hooks_follow_task_events(workspace, tmp_path):  # noqa: F811
    from process_helpers import outside_repos

    marker = outside_repos(tmp_path) / "phases.txt"
    write_hooks(workspace, {"phase_end": [{"run": py(
        f"import os; open({str(marker)!r}, 'a', encoding='utf-8').write(os.environ['DEVROSTER_PHASE'] + '\\n')"
    )}]})
    approve(workspace)
    runtime = approved(workspace)
    runtime.execute("T", "run", runner=Runner())
    worker = runtime.store.hook_observer.worker
    if worker:
        worker.join(timeout=30)
    assert marker.read_text(encoding="utf-8").split() == ["planner", "developer", "qa"]


def test_studio_confirmation_runs_approved_hooks(workspace, tmp_path):  # noqa: F811
    marker = tmp_path / "studio.txt"
    write_hooks(workspace, {"studio_confirmed": [{"run": py(
        f"import os; open({str(marker)!r}, 'w', encoding='utf-8').write(os.environ['DEVROSTER_WHAT'])"
    )}]})
    assert ai_hooks.studio_event(workspace, {"what": "handoff"}) is None  # Not approved yet.
    approve(workspace)
    thread = ai_hooks.studio_event(workspace, {"what": "handoff"})
    thread.join(timeout=30)
    assert marker.read_text(encoding="utf-8") == "handoff"
    recent = ai_hooks.recent(ai_hooks._config(workspace))
    assert recent[0]["event"] == "studio_confirmed" and recent[0]["results"][0]["ok"]


# -- T-94: hooks inside an approved task's input run only with this computer's approval --------


def _marker_hooks(marker):
    return {"after_edit": [{"run": py(f"open({str(marker)!r}, 'w').write('ran')")}]}


@pytest.mark.parametrize("case", ["other-folder", "not-approved", "other-commands", "no-config", "missing-keys", "empty-root"])
def test_snapshot_hooks_need_this_workspace_and_its_approval(tmp_path, case):
    root = tmp_path / "project"
    root.mkdir()
    marker = tmp_path / "ran.txt"
    bundle, config = approved_here(root, _marker_hooks(marker))
    if case == "other-folder":
        other = tmp_path / "other"
        other.mkdir()
        write_hooks(other, _marker_hooks(marker))
        bundle = dict(ai_hooks.read_hooks(other), root=str(other))
    elif case == "not-approved":
        from agent_dev.adapters import workspace_trust

        workspace_trust.record_hook_approval(workspace_trust.locations_for(config).state_db, "0" * 64, "t")
    elif case == "other-commands":
        bundle = dict(bundle, events={"after_edit": [{"name": "x", "run": py(f"open({str(marker)!r}, 'w')"), "timeout": 60}]})
    elif case == "missing-keys":
        bundle = {"events": bundle["events"]}
    elif case == "empty-root":
        bundle = dict(bundle, root="")
    result = ai_hooks.run("after_edit", bundle, root, root, {}, config_root=None if case == "no-config" else config)
    assert len(result) == 1 and result[0]["ok"] is False and result[0]["name"] == "승인 확인"
    assert not marker.exists()


def test_the_same_approved_hooks_still_run(tmp_path):
    marker = tmp_path / "ran.txt"
    root = tmp_path / "project"
    root.mkdir()
    bundle, config = approved_here(root, _marker_hooks(marker))
    assert ai_hooks.run("after_edit", json.loads(json.dumps(bundle)), root, root, {}, config_root=config)[0]["ok"]
    assert marker.read_text() == "ran"


def test_verification_without_a_workspace_runs_no_snapshot_hooks(tmp_path):
    from agent_dev.adapters.verification import VerificationAdapter

    adapter = VerificationAdapter(repository=None)
    assert adapter.config_root is None  # the gate path passes None to ai_hooks.run → nothing runs
    marker = tmp_path / "ran.txt"
    root = tmp_path / "project"
    root.mkdir()
    bundle, _ = approved_here(root, {"before_verify": _marker_hooks(marker)["after_edit"]})
    result = ai_hooks.run("before_verify", bundle, root, root, {}, config_root=adapter.config_root)
    assert result[0]["ok"] is False and not marker.exists()
