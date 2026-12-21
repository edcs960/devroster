"""Structured edits whose content holds Markdown code fences (found in a Claude run)."""

import json

import pytest

from agent_dev.adapters.phase_catalog import SnapshotPhaseCatalog, json_blocks

DOC = '# Usage\n\n```python\ngreet(" Ada ")  # "Hello, Ada!"\n```\n'
EDITS = json.dumps({"edits": [{"path": "docs/usage.md", "content": DOC}]}, ensure_ascii=False)
CONTROL = '{"handoff_status":"pass","summary":"docs updated"}'
OUTPUT = f"## 작업 요약\n- docs\n\n```json\n{EDITS}\n```\n\n```json\n{CONTROL}\n```\n"


def test_json_blocks_keep_code_fences_inside_strings():
    blocks = json_blocks(OUTPUT)
    assert blocks[0]["edits"][0]["content"] == DOC
    assert blocks[1]["handoff_status"] == "pass"


def test_unreadable_edits_fail_instead_of_passing(runtime, tmp_path):
    from test_workflow_dag import prepare

    from agent_dev.domain.errors import DomainError, ErrorCode

    prepare(
        runtime,
        {
            "schema_version": 1,
            "id": "docs",
            "name": "Docs",
            "nodes": [{"id": "tech-writer", "kind": "role", "role_id": "tech-writer"}],
            "edges": [],
        },
    )
    broken = '```json\n{"edits": [{"path": "docs/usage.md", "content": "unterminated}\n```\n'
    with pytest.raises(DomainError, match="구조화 편집을 해석하지 못했습니다") as refused:
        SnapshotPhaseCatalog(runtime.store, runtime.root).apply_role_result(
            "DAG", "tech-writer", broken
        )
    assert refused.value.code == ErrorCode.INVALID_INPUT



def test_an_empty_proposal_is_read_as_no_change(runtime):
    """Test Automation answered `{"edits":[]}` in a real verify session and was failed."""
    from test_workflow_dag import prepare

    prepare(
        runtime,
        {
            "schema_version": 1,
            "id": "docs",
            "name": "Docs",
            "nodes": [{"id": "tech-writer", "kind": "role", "role_id": "tech-writer"}],
            "edges": [],
        },
    )
    output = '# 결과\n- 변경 제안 없음\n\n```json\n{"edits":[]}\n```\n\n```json\n' + CONTROL + "\n```\n"
    assert (
        SnapshotPhaseCatalog(runtime.store, runtime.root).apply_role_result(
            "DAG", "tech-writer", output
        )
        is None
    )



def test_structured_role_without_paths_reports_instead_of_blocking(runtime):
    """A new project without document paths made Tech Writer block the task."""
    from test_workflow_dag import prepare

    prepare(
        runtime,
        {
            "schema_version": 1,
            "id": "docs",
            "name": "Docs",
            "nodes": [{"id": "tech-writer", "kind": "role", "role_id": "tech-writer"}],
            "edges": [],
        },
    )
    context = json.loads(runtime.artifacts.context("DAG", "tech-writer"))
    assert "document_paths" in context["structured_scope"]
    assert '{"edits": []}' in context["structured_scope"]


pytest_plugins = ["test_workflow_runtime"]


@pytest.mark.parametrize(
    ("role", "key"), [("tech-writer", "document_paths"), ("test-automation", "test_paths")]
)
def test_missing_structured_paths_explain_what_to_configure(runtime, role, key):
    from test_workflow_dag import prepare

    from agent_dev.domain.errors import DomainError

    prepare(
        runtime,
        {
            "schema_version": 1,
            "id": "paths",
            "name": "Paths",
            "nodes": [{"id": role, "kind": "role", "role_id": role}],
            "edges": [],
        },
    )
    assert not runtime.store.snapshot("DAG")["resolved"].get(key)
    edits = json.dumps({"edits": [{"path": "docs/usage.md", "content": "x"}]})
    with pytest.raises(DomainError, match=key):
        SnapshotPhaseCatalog(runtime.store, runtime.root).apply_role_result(
            "DAG", role, f"```json\n{edits}\n```\n"
        )


def test_handoff_notes_never_land_in_the_project():
    """A Tech Writer proposal wrote docs/<TASK>/latest-checkpoint.md in an earlier run."""
    from agent_dev.adapters.phase_catalog import handoff_note

    assert handoff_note("docs/T-1/latest-checkpoint.md")
    assert handoff_note("docs/checkpoints/20261024-checkpoint.md")
    assert not handoff_note("docs/사용자가이드.md")
    assert not handoff_note("README.md")


def test_only_test_automation_names_the_tests_behind_the_criteria(runtime):
    """A writer's map after Test Automation's replaced it, and traceability showed the wrong test."""
    from test_workflow_dag import prepare

    prepare(
        runtime,
        {
            "schema_version": 1,
            "id": "docs",
            "name": "Docs",
            "nodes": [
                {"id": "test", "kind": "role", "role_id": "test-automation"},
                {"id": "tech-writer", "kind": "role", "role_id": "tech-writer"},
            ],
            "edges": [{"from": "test", "to": "tech-writer"}],
        },
    )
    catalog = SnapshotPhaseCatalog(runtime.store, runtime.root)
    with runtime.store.db.transaction() as sql:
        sql.execute("UPDATE tasks SET state='running' WHERE id='DAG'")
    generation = runtime.store.generation("DAG")
    with runtime.safety.lease("task:DAG") as lease:
        for node, criterion in (("test", "DC-01"), ("tech-writer", "DC-02")):
            proposal = json.dumps({"edits": [], "criteria_tests": {criterion: "tests/a.py::t"}})
            output = f"```json\n{proposal}\n```\n\n```json\n{CONTROL}\n```\n"
            catalog.apply_role_result("DAG", node, output, lease=lease, generation=generation)
        padded = json.dumps({"edits": [], "criteria_tests": {"DC-01": " tests/b.py::t" + " " * 300}})
        catalog.apply_role_result("DAG", "test", f"```json\n{padded}\n```\n", lease=lease, generation=generation)
    named = [
        json.loads(row["payload_json"])
        for row in runtime.store.db.rows(
            "SELECT payload_json FROM events WHERE aggregate_id='DAG' AND kind='CriteriaTestsNamed'"
        )
    ]
    assert named == [
        {"node_id": "test", "criteria_tests": {"DC-01": "tests/a.py::t"}},
        {"node_id": "test", "criteria_tests": {"DC-01": "tests/b.py::t"}},  # ends trimmed, not cut
    ]


def test_a_refused_test_proposal_names_no_tests_behind_the_criteria(runtime):
    """A proposal refused for lack of test paths still counted its criterion as covered."""
    from test_workflow_dag import prepare

    from agent_dev.domain.errors import DomainError

    prepare(
        runtime,
        {
            "schema_version": 1,
            "id": "tests",
            "name": "Tests",
            "nodes": [{"id": "test", "kind": "role", "role_id": "test-automation"}],
            "edges": [],
        },
    )
    proposal = json.dumps(
        {"edits": [{"path": "tests/test_dc.py", "content": "x"}], "criteria_tests": {"DC-01": "tests/test_dc.py::t"}}
    )
    with pytest.raises(DomainError, match="test_paths"):
        SnapshotPhaseCatalog(runtime.store, runtime.root).apply_role_result("DAG", "test", f"```json\n{proposal}\n```\n")
    assert not runtime.store.db.rows("SELECT 1 FROM events WHERE aggregate_id='DAG' AND kind='CriteriaTestsNamed'")


@pytest.mark.parametrize(
    "named",
    [{"DC-01": None}, {"DC-01": " "}, {"DC-01": 3}, {"DC-01": " ::test_approval"}, {"DC-01": "tests/checkpoints/test_new.py::t"},
     {"DC-01": "tests/" + "a/" * 150 + "test_x.py::t"}],
)
def test_a_test_that_is_no_name_or_a_handoff_note_is_not_recorded(runtime, named):
    """null was stored as "None", and a mapping to an edit DevRoster drops was counted as a test."""
    from test_workflow_dag import prepare

    prepare(
        runtime,
        {
            "schema_version": 1,
            "id": "tests",
            "name": "Tests",
            "nodes": [{"id": "test", "kind": "role", "role_id": "test-automation"}],
            "edges": [],
        },
    )
    edits = [{"path": "tests/checkpoints/test_new.py", "content": "x"}]
    proposal = json.dumps({"edits": edits, "criteria_tests": named})
    SnapshotPhaseCatalog(runtime.store, runtime.root).apply_role_result("DAG", "test", f"```json\n{proposal}\n```\n")
    assert not runtime.store.db.rows("SELECT 1 FROM events WHERE aggregate_id='DAG' AND kind='CriteriaTestsNamed'")


def test_a_run_that_lost_the_task_names_no_tests_behind_the_criteria(runtime):
    """An earlier run answered late with its own map and replaced the current run's."""
    from test_workflow_dag import prepare

    from agent_dev.domain.errors import DomainError

    prepare(
        runtime,
        {
            "schema_version": 1,
            "id": "tests",
            "name": "Tests",
            "nodes": [{"id": "test", "kind": "role", "role_id": "test-automation"}],
            "edges": [],
        },
    )
    with runtime.store.db.transaction() as sql:
        sql.execute("UPDATE tasks SET state='running' WHERE id='DAG'")
    generation = runtime.store.generation("DAG")
    proposal = json.dumps({"edits": [], "criteria_tests": {"DC-02": "tests/a.py::t"}})
    catalog = SnapshotPhaseCatalog(runtime.store, runtime.root)
    with runtime.safety.lease("task:DAG") as lease:
        pass  # released: a later run may hold the task now
    for late in ({"lease": lease, "generation": generation}, {"lease": None, "generation": None}):
        with pytest.raises(DomainError):
            catalog.apply_role_result("DAG", "test", f"```json\n{proposal}\n```\n", **late)
    with runtime.safety.lease("task:DAG") as current, pytest.raises(DomainError):
        catalog.apply_role_result("DAG", "test", f"```json\n{proposal}\n```\n", lease=current, generation=generation - 1)
    assert not runtime.store.db.rows("SELECT 1 FROM events WHERE aggregate_id='DAG' AND kind='CriteriaTestsNamed'")
