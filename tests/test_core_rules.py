"""T-68: shorter shared rules, built-in role skills, and old snapshots kept byte for byte."""

import hashlib
import json
import re
from itertools import pairwise
from pathlib import Path

pytest_plugins = ["test_workflow_runtime"]

from test_workflow_dag import prepare

from agent_dev.adapters.artifacts import WIKI_CHECK_RULE
from agent_dev.domain import session_output

OLD = Path(__file__).with_name("fixtures") / "t68_old_snapshot"
NODES = ("planner", "architect", "designer", "developer", "reviewer")


def graph(nodes=None):
    nodes = nodes or [
        {"id": "planner", "kind": "role", "role_id": "planner", "session": "analysis"},
        {"id": "architect", "kind": "role", "role_id": "architect", "session": "analysis"},
        {"id": "designer", "kind": "role", "role_id": "designer"},
        {"id": "developer", "kind": "role", "role_id": "developer"},
        {"id": "reviewer", "kind": "role", "role_id": "reviewer"},
    ]
    return {"schema_version": 1, "id": "base", "name": "Base", "nodes": nodes,
            "edges": [{"from": a["id"], "to": b["id"]} for a, b in pairwise(nodes)]}  # fmt: skip


def normalized(text, tmp_path):
    text = text.replace(str(tmp_path), "<TMP>")
    return re.sub(r'("(?:snapshot_digest|base_commit)": ")[0-9a-f]{40,64}"', r'\1<V>"', text)


def contexts(runtime):
    out = {node: runtime.artifacts.context("DAG", node) for node in NODES}
    out["session:analysis"] = runtime.artifacts.session_context("DAG", "analysis", ["planner", "architect"])
    return out


def test_a_task_approved_before_keeps_its_prompts_byte_for_byte(runtime, tmp_path, monkeypatch):
    """The fixture holds what 8337cf5 sent for this workflow; an old snapshot has its full
    operating_rules and no builtin_skills, and must render exactly the same (R9)."""
    resolve = runtime.resolve_snapshot

    def as_before(task_id):
        value = resolve(task_id)
        value.pop("builtin_skills")
        value.pop("skill_loading")  # T-75: also newer than this fixture
        value.pop("skill_lock")  # T-113
        value["operating_rules"] = (OLD / "operating_rules.md").read_text(encoding="utf-8")
        return value

    monkeypatch.setattr(runtime, "resolve_snapshot", as_before)
    prepare(runtime, graph())
    expected = json.loads((OLD / "hashes.json").read_text(encoding="utf-8"))
    got = {k: hashlib.sha256(normalized(v, tmp_path).encode()).hexdigest() for k, v in contexts(runtime).items()}
    assert got == expected
    resumed = session_output.resumed_context(runtime.artifacts.context("DAG", "developer"))
    assert "builtin_skills" not in resumed and "wiki_check_rule" not in resumed


def test_a_new_task_gets_the_short_rules_and_its_roles_skills(runtime):
    prepare(runtime, graph())
    resolved = runtime.store.snapshot("DAG")["resolved"]
    assert set(resolved["builtin_skills"]["items"]) == {"context-gathering", "design-reference", "evidence-check"}
    names = {n: [s["name"] for s in json.loads(runtime.artifacts.context("DAG", n)).get("builtin_skills", [])]
             for n in NODES}  # fmt: skip
    assert names == {
        "planner": ["design-reference", "evidence-check"],
        "architect": ["context-gathering", "evidence-check"],
        "designer": ["design-reference"],
        "developer": ["context-gathering", "design-reference"],
        "reviewer": ["design-reference"],
    }
    value = json.loads(runtime.artifacts.context("DAG", "developer"))
    assert len(value["operating_rules"]) < 4000 and "미실행(실행 환경 제한)" in value["operating_rules"]
    assert value["builtin_skills"][0]["instructions"].startswith("---\nname: context-gathering")
    assert "builtin_skills_rule" in value
    assert "handoff-checkpoint" not in value["operating_rules"]  # interactive template left out (K1)


def test_role_skills_follow_the_approved_role_not_the_node_id(runtime):
    prepare(runtime, graph([
        {"id": "designer", "kind": "role", "role_id": "architect"},
        {"id": "writer", "kind": "role", "role_id": "tech-writer"},
    ]))  # fmt: skip
    designer = json.loads(runtime.artifacts.context("DAG", "designer"))
    assert [s["name"] for s in designer["builtin_skills"]] == ["context-gathering", "evidence-check"]
    assert "builtin_skills" not in json.loads(runtime.artifacts.context("DAG", "writer"))


def test_a_session_lists_each_role_skill_once(runtime):
    prepare(runtime, graph())
    raw = runtime.artifacts.session_context("DAG", "analysis", ["planner", "architect"])
    value = json.loads(raw)
    assert sorted(value["builtin_skills"]) == ["context-gathering", "design-reference", "evidence-check"]
    assert [n["builtin_skill_names"] for n in value["nodes"]] == [
        ["design-reference", "evidence-check"], ["context-gathering", "evidence-check"]]
    assert raw.count("name: design-reference") == 1
    resumed = json.loads(session_output.resumed_context(raw))
    assert "builtin_skills" not in resumed and "builtin_skills_rule" not in resumed


def test_the_recurrence_check_comes_only_with_wiki_items(runtime):
    root = runtime.project_root
    (root / "lesson.md").write_text("## Resolution\n- Resolved: true\n", encoding="utf-8")
    runtime.wiki.propose("P", [{"item_id": "L01", "page": "lessons", "title": "L01", "check": "DEV-CHECK",
                                "roles": ["developer"], "sources": ["lesson.md"]}])  # fmt: skip
    runtime.wiki.approve("P", "L01", 1, "u")
    prepare(runtime, graph())
    assert json.loads(runtime.artifacts.context("DAG", "developer"))["wiki_check_rule"] == WIKI_CHECK_RULE
    reviewer = json.loads(runtime.artifacts.context("DAG", "reviewer"))
    assert "wiki_check_rule" not in reviewer
    # The reviewer still checks earlier roles' tables (R7): it stays in the shared rules.
    assert "Reviewer는 앞 역할 산출물의 재발 방지 점검 표" in reviewer["operating_rules"]
    session = json.loads(runtime.artifacts.session_context("DAG", "analysis", ["planner", "architect"]))
    assert "wiki_check_rule" not in session  # no wiki items for these roles
