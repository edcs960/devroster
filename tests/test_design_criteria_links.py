"""T-173 PR②: a directly written design's criteria (DC-01 ...) are frozen in new snapshots and
reach Test Automation, the coverage and the drift screen; Studio handoffs and older snapshots
keep exactly what they had."""

import json
from pathlib import Path
from typing import Any, cast

import pytest
from test_project_journey import workspace as journey_workspace
from test_reusable_workspace import workspace  # noqa: F401  (fixture)

from agent_dev.adapters import drift_check, secrets, studio_handoff, traceability, workspace_trust
from agent_dev.adapters.command_line import execute
from agent_dev.adapters.workflow_runtime import WorkflowRuntime
from agent_dev.domain import criteria_tests, design_criteria
from agent_dev.domain.errors import ErrorCode

DESIGN = "## Scope\nChange source\n## Acceptance\n- 첫 기준\n- 둘째 기준\n- 셋째 기준\n## Constraints\nOnly src"
SECRET = "t173-pr2-fixture-value-0123456789"


def plan(root, design=DESIGN, tasks=None, approve_design=True):
    runtime = WorkflowRuntime(root)
    runtime.store.design("EXAMPLE", "D", design)
    if approve_design:
        runtime.store.approve("design", "D", 1, "user")
    tasks = [{"id": "T", "title": "Task", "system_name": "Example"}] if tasks is None else tasks
    runtime.store.create_plan("EXAMPLE", "PLAN", "D", 1, tasks)
    return runtime


def approve(root, actor="user"):
    return execute(["plan", "approve", "PLAN", "--root", str(root), "--actor", actor, "--json"])[1:]


def snapshot_rows(runtime):
    return runtime.store.db.rows("SELECT id, resolved_json FROM input_snapshots ORDER BY rowid")


def test_a_direct_design_plan_freezes_its_criteria(workspace):  # noqa: F811
    runtime = plan(workspace)
    envelope, rejected = approve(workspace)
    assert not rejected, envelope
    resolved = runtime.store.snapshot("T")["resolved"]
    assert resolved["design_criteria"] == ["첫 기준", "둘째 기준", "셋째 기준"]  # IDs are their places
    assert "design_criteria_omitted" not in resolved


def test_an_empty_direct_plan_is_approved_while_values_are_unreadable(workspace, monkeypatch):  # noqa: F811
    plan(workspace, tasks=[])
    monkeypatch.setattr(secrets, "redaction", lambda root, **_: ((), ["DATABASE_URL"]))
    envelope, rejected = approve(workspace)
    assert not rejected, envelope
    assert envelope["result"]["snapshots"] == {}


def test_a_locked_value_refuses_before_anything_is_stored(workspace, monkeypatch):  # noqa: F811
    monkeypatch.setattr(secrets, "redaction", lambda root, **_: ((SECRET,), []))  # registered first
    runtime = plan(workspace, design=DESIGN.replace("- 셋째 기준", "- " + "가" * 990 + SECRET))
    monkeypatch.setattr(secrets, "redaction", lambda root, **_: ((), ["DATABASE_URL"]))
    envelope, rejected = approve(workspace)
    assert rejected and envelope["error"]["code"] == ErrorCode.AUTH_REQUIRED.value
    assert runtime.store.db.rows("SELECT * FROM approvals WHERE target_type='plan'") == []
    assert snapshot_rows(runtime) == [] and not list(workspace.glob("**/worktrees/T"))
    monkeypatch.setattr(secrets, "redaction", lambda root, **_: ((SECRET,), []))
    envelope, rejected = approve(workspace)
    assert not rejected, envelope
    (row,) = snapshot_rows(runtime)
    assert SECRET[:8] not in row["resolved_json"]
    assert len(json.loads(row["resolved_json"])["design_criteria"][2]) <= 1000


def refused_before_approval(workspace, runtime):  # noqa: F811
    envelope, rejected = approve(workspace)
    assert rejected and envelope["error"]["code"] == ErrorCode.POLICY_VIOLATION.value
    assert envelope["error"]["message"] == design_criteria.REFUSED
    assert runtime.store.db.rows("SELECT * FROM approvals WHERE target_type='plan'") == []
    assert snapshot_rows(runtime) == [] and not list(workspace.glob("**/worktrees/T"))


@pytest.mark.parametrize("ends", ["\n", "\r\n"])
def test_a_value_written_over_other_line_ends_or_indents_never_reaches_the_snapshot(workspace, monkeypatch, ends):  # noqa: F811
    # Stored before the value was registered; the item's second line is indented under it.
    monkeypatch.setattr(secrets, "redaction", lambda root, **_: ((), []))
    head, tail = "t173-pr2-split-head-0123", "t173-pr2-split-tail-4567"
    design = DESIGN.replace("- 셋째 기준", f"- 셋째 {head}{ends}   {tail}")
    runtime = plan(workspace, design=design)
    value = f"{head}{ends}{tail}"
    monkeypatch.setattr(secrets, "redaction", lambda root, **_: ((value,), []))
    # T-192: the design would leave the value in the snapshot's design: refused before the approval.
    refused_before_approval(workspace, runtime)
    criteria = design_criteria.extract(design, (value,))  # each criterion is still masked again
    written = json.dumps(criteria, ensure_ascii=False)
    assert head not in written and tail not in written and criteria[2]["text"].startswith("셋째 ")


def test_a_value_joined_once_a_comment_is_read_out_is_masked_in_the_snapshot(workspace, monkeypatch):  # noqa: F811
    # Each criterion is masked again before the cut: dropping the comment joins the two halves,
    # and a value cut through would leave a piece the stored snapshot's own masking cannot find.
    monkeypatch.setattr(secrets, "redaction", lambda root, **_: ((), []))
    head, tail = "t173-pr2-cmt-head", "t173-pr2-cmt-tail"
    pad = "가" * (1000 - len("셋째 ") - len(head) - 5)  # the cut falls inside the joined value
    design = DESIGN.replace("- 셋째 기준", f"- 셋째 {pad}{head}<!-- 메모 -->{tail} 끝")
    runtime = plan(workspace, design=design)
    monkeypatch.setattr(secrets, "redaction", lambda root, **_: ((head + tail,), []))
    refused_before_approval(workspace, runtime)  # T-192
    assert design_criteria.extract(design, (head + tail,))[2]["text"] == f"셋째 {pad}**** 끝"
    masked = design_criteria.masked(design, (head + tail,))  # what design refine stores
    assert head not in masked and tail not in masked and f"{pad}****" in masked


def test_short_values_never_merge_two_criterion_ids(workspace, monkeypatch):  # noqa: F811
    monkeypatch.setattr(secrets, "redaction", lambda root, **_: (("01", "02"), []))
    runtime = plan(workspace)
    assert not approve(workspace)[1]
    runtime.store.event("T", "CriteriaTestsNamed", {"node_id": "test", "criteria_tests": {"DC-****": "tests/a.py::t"}})
    result = traceability.design_criteria(runtime.store.db, "T")
    assert [c["id"] for c in result["criteria"]] == ["DC-01", "DC-02", "DC-03"]
    assert result["coverage"] == {"total": 3, "named": 0, "unnamed": ["DC-01", "DC-02", "DC-03"]}


def test_approving_again_keeps_existing_snapshots_and_makes_only_missing_ones(workspace, monkeypatch):  # noqa: F811
    runtime = plan(workspace, tasks=[{"id": "T", "title": "One", "system_name": "Example"},
                                     {"id": "U", "title": "Two", "system_name": "Example"}])  # fmt: skip
    runtime.store.approve("plan", "PLAN", 1, "user")
    first = runtime.store.create_snapshot("T", runtime.resolve_snapshot("T"))
    before = snapshot_rows(runtime)
    calls = []
    original = WorkflowRuntime.resolve_snapshot
    monkeypatch.setattr(WorkflowRuntime, "resolve_snapshot", lambda self, task_id, **k: calls.append(task_id) or original(self, task_id, **k))
    envelope, rejected = approve(workspace, actor="another")
    assert not rejected, envelope
    assert calls == ["U"] and envelope["result"]["snapshots"]["T"] == first
    assert snapshot_rows(runtime)[0] == before[0]  # the old JSON and digest are untouched
    # All bound now: a second approver while values are locked still succeeds, nothing is resolved.
    calls.clear()
    monkeypatch.setattr(secrets, "redaction", lambda root, **_: ((), ["DATABASE_URL"]))
    assert not approve(workspace, actor="third")[1] and calls == []


def test_an_untrusted_folder_is_refused_before_the_approval_even_with_snapshots(workspace, monkeypatch):  # noqa: F811
    runtime = plan(workspace)
    assert not approve(workspace)[1]
    monkeypatch.setattr(workspace_trust, "status", lambda root: {"trusted": False})
    envelope, rejected = approve(workspace, actor="another")
    assert rejected and envelope["error"]["code"] == ErrorCode.APPROVAL_REQUIRED.value
    assert [r["actor"] for r in runtime.store.db.rows("SELECT actor FROM approvals WHERE target_type='plan'")] == ["user"]


def test_an_untrusted_folder_without_snapshots_stores_no_approval(workspace, monkeypatch):  # noqa: F811
    runtime = plan(workspace)
    monkeypatch.setattr(workspace_trust, "status", lambda root: {"trusted": False})
    assert approve(workspace)[1]
    assert runtime.store.db.rows("SELECT * FROM approvals WHERE target_type='plan'") == []


@pytest.fixture
def journey(tmp_path):
    return cast(Any, journey_workspace).__wrapped__(tmp_path)


def handoff(journey):
    root, repo, _source, _target = journey
    profile = json.loads(repo.db.rows("SELECT content_json FROM project_profile_versions")[0]["content_json"])
    profile["phases"] = [{"id": "developer", "capabilities": ["code.write"]}]
    repo.revise_profile("P1", profile, 0)
    first = studio_handoff.preview(repo.db, root, {"project_id": "P1", "source_studio_id": "STUDIO-001"})
    result = studio_handoff.commit(
        repo.db, root, dict(first["selection"], preview_digest=first["preview_digest"], request_id="IMPORT-1")
    )
    repo.approve("design", result["design_id"], 1, "user")
    return root, repo, result


def test_the_first_cli_approval_of_a_handoff_binds_every_task_it_makes(journey, monkeypatch):
    root, repo, result = handoff(journey)
    assert repo.db.rows("SELECT id FROM tasks WHERE plan_id=?", (result["plan_id"],)) == []  # a draft
    monkeypatch.setattr(secrets, "redaction", lambda root, **_: ((), ["DATABASE_URL"]))  # no new check
    _args, envelope, rejected = execute(["plan", "approve", result["plan_id"], "--root", str(root), "--json"])
    assert not rejected, envelope
    tasks = repo.db.rows("SELECT id, snapshot_id FROM tasks WHERE plan_id=?", (result["plan_id"],))
    assert tasks and all(t["snapshot_id"] for t in tasks)
    assert set(envelope["result"]["snapshots"]) == {t["id"] for t in tasks}
    for task in tasks:
        resolved = WorkflowRuntime(root).store.snapshot(task["id"])["resolved"]
        assert "design_criteria" not in resolved  # Studio criteria stay REQ-…:AC-…
        assert all(":" in c["id"] for c in WorkflowRuntime(root).artifacts.acceptance_criteria(task["id"], resolved))


def automation_context(runtime, task_id, change=None):
    """The Test Automation prompt data for ``task_id`` as a ``tests`` structured role; ``change``
    edits the snapshot as read (snapshots are immutable in the database)."""
    artifacts = runtime.artifacts
    snapshot = runtime.store.snapshot(task_id)
    resolved = snapshot["resolved"]
    if change:
        change(resolved)
    resolved.setdefault("role_policies", {})["test"] = {"structured_kind": "tests", "role_id": "test-automation"}
    resolved["test_paths"] = ["tests"]
    original = runtime.store.snapshot
    runtime.store.snapshot = lambda tid: snapshot if tid == task_id else original(tid)
    try:
        return json.loads(artifacts.context(task_id, "test"))
    finally:
        runtime.store.snapshot = original


def test_test_automation_gets_dc_criteria_and_older_snapshots_stay_the_same(workspace):  # noqa: F811
    runtime = plan(workspace)
    assert not approve(workspace)[1]
    context = automation_context(runtime, "T")
    assert [c["id"] for c in context["acceptance_criteria"]] == ["DC-01", "DC-02", "DC-03"]
    assert '"criteria_tests": {"DC-01": "tests/파일.py::테스트이름"}' in context["criteria_tests_rule"]
    assert "REQ-001:AC-01 예시가 아니라 acceptance_criteria의 ID(DC-01 …)를 그대로" in context["criteria_tests_rule"]
    assert "acceptance_criteria_omitted" not in context
    # A snapshot made before T-173 has no key: no criteria, no rule.
    context = automation_context(runtime, "T", lambda resolved: resolved.pop("design_criteria"))
    assert "acceptance_criteria" not in context and "criteria_tests_rule" not in context


def test_a_value_registered_after_the_snapshot_withholds_the_criteria_texts(workspace, monkeypatch):  # noqa: F811
    # A text cut at the limit may hold a piece of the value that masking it whole cannot find.
    value = "t173-pr2-later-" + "x" * 20
    pad = "가" * (1000 - len("셋째 ") - 10)
    runtime = plan(workspace, design=DESIGN.replace("- 셋째 기준", f"- 셋째 {pad}{value}"))
    assert not approve(workspace)[1]
    assert value[:10] in runtime.store.snapshot("T")["resolved"]["design_criteria"][2]  # frozen before
    monkeypatch.setattr(runtime.store, "secrets", (*runtime.store.secrets, value))
    context = automation_context(runtime, "T")
    assert [c["id"] for c in context["acceptance_criteria"]] == ["DC-01", "DC-02", "DC-03"]
    assert {c["text"] for c in context["acceptance_criteria"]} == {design_criteria.WITHHELD}
    assert value[:10] not in json.dumps(context["acceptance_criteria"], ensure_ascii=False)


def test_a_value_registered_before_sending_withholds_the_texts_in_both_runners(workspace, tmp_path, monkeypatch):  # noqa: F811
    from types import SimpleNamespace

    from test_multi_ai import api_config

    from agent_dev.adapters.api_runner import ApiRunnerAdapter
    from agent_dev.adapters.cli_runner import CliRunnerAdapter

    runtime = plan(workspace)
    assert not approve(workspace)[1]
    value = "t173-pr2-sent-later-0123"
    context = automation_context(runtime, "T")  # built before the value was registered
    context["approved_design"] += "\n" + value
    context["acceptance_criteria"][0]["text"] = "첫 기준 " + value[:10]  # a piece cut at the limit
    raw = json.dumps(context, ensure_ascii=False)
    assert design_criteria.withheld_in(raw, ()) == raw  # nothing to withhold: the same bytes
    studio = json.dumps(dict(context, acceptance_criteria=[{"id": "REQ-001:AC-01", "text": "그대로"}]), ensure_ascii=False)
    assert design_criteria.withheld_in(studio, (value,)) == studio  # handoff criteria are not DC
    reads = []
    reader = lambda: reads.append(1) or (value,)
    sent = json.loads(CliRunnerAdapter("codex_cli", {"mask_secrets": reader}, tmp_path)._outbound(raw))
    assert len(reads) == 1  # one list for what is withheld and what is masked
    assert {c["text"] for c in sent["acceptance_criteria"]} == {design_criteria.WITHHELD}
    assert [c["id"] for c in sent["acceptance_criteria"]] == ["DC-01", "DC-02", "DC-03"]
    assert value[:10] not in json.dumps(sent, ensure_ascii=False)
    seen = []

    def stop(prompt, *args, **kwargs):
        seen.append(prompt)  # what would be sent, after the last masking
        raise RuntimeError("stop")

    reads.clear()
    adapter = ApiRunnerAdapter("compatible_api", dict(api_config("compatible_api", "http://127.0.0.1:9"), mask_secrets=reader))
    monkeypatch.setattr(adapter, "generate", stop)
    monkeypatch.setattr(adapter, "design_images", lambda context: None)  # no approved design assets here
    with pytest.raises(RuntimeError):
        adapter.execute(SimpleNamespace(capabilities=frozenset({"text.generate"}), context=raw, task=SimpleNamespace(definition={}), phase_id="test", timeout_seconds=1))
    assert design_criteria.WITHHELD in str(seen[0]) and value[:10] not in str(seen[0]) and len(reads) == 1
    # A value registered while the skills' reference files are read in is in the list read after.
    from agent_dev.adapters import api_runner

    registered: list[str] = []
    reading = lambda context, cache: registered.append(value) or context
    monkeypatch.setattr(api_runner.skill_references, "inline_for_api", reading)
    adapter = ApiRunnerAdapter("compatible_api", dict(api_config("compatible_api", "http://127.0.0.1:9"), mask_secrets=lambda: tuple(registered)))
    monkeypatch.setattr(adapter, "generate", stop)
    monkeypatch.setattr(adapter, "design_images", lambda context: None)
    seen.clear()
    with pytest.raises(RuntimeError):
        adapter.execute(SimpleNamespace(capabilities=frozenset({"text.generate"}), context=raw, task=SimpleNamespace(definition={}), phase_id="test", timeout_seconds=1))
    assert registered and design_criteria.WITHHELD in str(seen[0]) and value not in str(seen[0]) and value[:10] not in str(seen[0])


def test_only_the_criteria_devroster_gave_are_withheld_on_sending():
    value = "t173-pr2-scope-0123"
    own = {"id": "DC-01", "text": "작업 정의에 적은 글"}
    context = {
        "approved_design": "설계 " + value,
        "task": {"acceptance_criteria": [own]},  # the task's own definition: left as written
        "nodes": [{"acceptance_criteria": [{"id": "DC-01", "text": "조각"}]}, {"phase_id": "other"}],
    }
    sent = json.loads(design_criteria.withheld_in(json.dumps(context, ensure_ascii=False), (value,)))
    assert sent["task"]["acceptance_criteria"] == [own]
    assert sent["nodes"][0]["acceptance_criteria"] == [{"id": "DC-01", "text": design_criteria.WITHHELD}]


def test_an_old_design_over_the_limit_keeps_the_first_hundred_and_says_so(workspace, monkeypatch):  # noqa: F811
    from agent_dev.adapters.state.sqlite import store as store_module
    from agent_dev.application.design import SufficiencyResult

    class Old:
        def assess(self, content):
            return SufficiencyResult(True, (), "")

    many = DESIGN.replace("- 첫 기준\n- 둘째 기준\n- 셋째 기준", "\n".join(f"- 기준 {n}" for n in range(101)))
    with monkeypatch.context() as patch:
        patch.setattr(store_module, "DesignAssessment", Old)  # approved before the limit
        runtime = plan(workspace, design=many)
    assert not approve(workspace)[1]
    resolved = runtime.store.snapshot("T")["resolved"]
    assert len(resolved["design_criteria"]) == 100 and resolved["design_criteria_omitted"] == 1
    context = automation_context(runtime, "T")
    assert context["acceptance_criteria_omitted"] == "수용 기준 101개 중 앞 100개만 넣었습니다. 나머지 1개는 설계 원문을 보세요."
    result = traceability.design_criteria(runtime.store.db, "T")
    assert result["coverage"]["total"] == 100 and result["coverage"]["omitted"] == result["omitted"] == 1


def test_named_dc_tests_are_counted_but_never_become_requirement_links(workspace, monkeypatch):  # noqa: F811
    runtime = plan(workspace)
    assert not approve(workspace)[1]
    runtime.store.event("T", "CriteriaTestsNamed", {"node_id": "test", "criteria_tests": {"DC-01": "tests/a.py::t"}})
    result = traceability.design_criteria(runtime.store.db, "T")
    assert result["coverage"] == {"total": 3, "named": 1, "unnamed": ["DC-02", "DC-03"]}  # no omitted: none left out
    assert result["criteria"][0]["test"] == "tests/a.py::t"
    assert traceability.link_criteria_tests(runtime.store.db, "T", "run") == 0
    assert runtime.store.db.rows("SELECT * FROM requirement_links") == []
    assert criteria_tests.grouped({"DC-01": "tests/a.py::t"}, ["DC-01", ""]) == {}
    monkeypatch.setattr(drift_check, "_resolved", lambda db, task_id: {"drift": {"gate": "block"}})
    status = drift_check.status(runtime.store.db, "T")
    assert status["criteria"]["total"] == 3 and status["criteria"]["named"] == 1
    assert status["gate"]["state"] == "not_applicable" and not status["gate"]["blocks"]  # no DC gate


def test_a_decoy_value_in_the_design_withholds_the_texts_in_both_runners(workspace, tmp_path, monkeypatch):  # noqa: F811
    """A decoy value the run's last scanner finds in the design masks it whole there, but a piece
    of it cut at the limit is no decoy: the criteria texts are withheld and the decoy itself is
    left for that scanner to see (its detection is kept)."""
    from types import SimpleNamespace

    from test_multi_ai import api_config

    from agent_dev.adapters import honeytokens
    from agent_dev.adapters.api_runner import ApiRunnerAdapter
    from agent_dev.adapters.cli_runner import CliRunnerAdapter

    runtime = plan(workspace)
    assert not approve(workspace)[1]
    decoy = "t173-decoy-value-0123456"
    monkeypatch.setattr(honeytokens, "mask_values", lambda: (decoy,))
    monkeypatch.setattr(honeytokens, "snapshot", lambda: ((decoy,), None))  # the API call's one read (T-193)
    context = automation_context(runtime, "T")
    context["approved_design"] += "\n" + decoy
    context["acceptance_criteria"][0]["text"] = "첫 기준 " + decoy[:10]
    raw = json.dumps(context, ensure_ascii=False)
    sent = json.loads(CliRunnerAdapter("codex_cli", {"mask_secrets": ()}, tmp_path)._outbound(raw))
    assert {c["text"] for c in sent["acceptance_criteria"]} == {design_criteria.WITHHELD}
    assert decoy in sent["approved_design"]  # unmasked here: the last scanner masks and records it
    seen = []

    def stop(prompt, *args, **kwargs):
        seen.append(prompt)
        raise RuntimeError("stop")

    adapter = ApiRunnerAdapter("compatible_api", dict(api_config("compatible_api", "http://127.0.0.1:9"), mask_secrets=()))
    monkeypatch.setattr(adapter, "generate", stop)
    monkeypatch.setattr(adapter, "design_images", lambda context: None)
    with pytest.raises(RuntimeError):
        adapter.execute(SimpleNamespace(capabilities=frozenset({"text.generate"}), context=raw, task=SimpleNamespace(definition={}), phase_id="test", timeout_seconds=1))
    assert design_criteria.WITHHELD in str(seen[0]) and "첫 기준 " + decoy[:10] not in str(seen[0])


def test_a_legacy_project_folder_is_checked_as_its_engine_folder_before_approval(workspace, tmp_path, monkeypatch):  # noqa: F811
    """A legacy layout's project folder resolves to the engine's settings: the trust and the
    secret list read before the approval are that folder's, as the snapshot's are."""
    from agent_dev.adapters import workflow_runtime, workspace_trust

    source = tmp_path / "legacy-source"
    source.mkdir()
    real, status = workflow_runtime.settings_root, workspace_trust.status
    monkeypatch.setattr(workflow_runtime, "settings_root", lambda root: workspace if Path(root) == source else real(root))
    # The project folder's own ledger has no entry: only the engine folder's settings are trusted.
    monkeypatch.setattr(workspace_trust, "status", lambda root: {"trusted": False} if Path(root) == source else status(root))
    runtime = plan(workspace)
    db = str(runtime.locations.state_db)  # a legacy project folder holds the canonical DB itself
    envelope, rejected = execute(["plan", "approve", "PLAN", "--root", str(source), "--db", db, "--actor", "user", "--json"])[1:]
    assert not rejected, envelope
    assert runtime.store.snapshot("T")["resolved"]["design_criteria"] == ["첫 기준", "둘째 기준", "셋째 기준"]


def test_a_value_written_with_json_escapes_is_masked_and_withheld_where_the_design_breaks_the_line():
    """A value like a key with \\n escapes is masked in the sent JSON where the design has a line
    break; a criterion cut at the limit kept the first piece of it."""
    value = "t173-fixture-head\\nt173-fixture-tail"  # a backslash and n, as an .env file keeps it
    design = "## 범위\nx\n## 수용 기준\n- " + "가" * 990 + "t173-fixture-head\nt173-fixture-tail\n## 제약\ny"
    # Registered before the snapshot: the criterion keeps no piece of it.
    cut = design_criteria.extract(design_criteria.masked(design, (value,)), (value,))
    assert "t173-fixtu" not in cut[0]["text"]
    # Registered after it: the stored text (cut before) is withheld, from the snapshot and the prompt.
    stored = design_criteria.extract(design)
    assert "t173-fixtu" in stored[0]["text"]
    resolved = {"design": design, "design_criteria": [c["text"] for c in stored]}
    assert design_criteria.frozen(resolved, (value,))[0]["text"] == design_criteria.WITHHELD
    context = json.dumps({"approved_design": design, "acceptance_criteria": stored}, ensure_ascii=False)
    sent = json.loads(design_criteria.withheld_in(context, (value,)))
    assert sent["acceptance_criteria"][0]["text"] == design_criteria.WITHHELD


@pytest.mark.parametrize("value", ["a\\/b 하나\\n- 둘", "\\ud800", "x\\u0041y"])
def test_only_the_text_a_sent_prompt_writes_as_the_value_is_masked_in_the_criteria(value):
    """"\\/" is never written in a sent prompt (two criteria were merged into one), and a lone
    surrogate failed the masking."""
    design = "## 범위\nx\n## 수용 기준\n- a/b 하나\n- 둘 셋\n- 넷\n## 제약\ny"
    found = design_criteria.extract(design_criteria.masked(design, (value,)), (value,))
    assert [c["text"] for c in found] == ["a/b 하나", "둘 셋", "넷"]
    assert design_criteria.as_sent((value,)) == (value,)
