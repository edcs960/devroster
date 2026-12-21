"""Attempts that ended before their check, on the session and structured-role paths (T-96, T-31 F-1).

The same change must leave the worktree the same before the role runs again, whether the attempt
ended normally (checked at the end of the step), failed before its check, or was interrupted:
a session stretch is judged with the union of its members' policies, a lone run after a checked
session with its own node's policy, and a tech-writer's direct writes as read-only.

Real git repositories and the real workflow (WorkflowRuntime.execute) with a fake runner.
"""

import json
from itertools import pairwise
from pathlib import Path

import pytest

pytest_plugins = ["test_workflow_runtime"]

from test_unchecked_attempts import REFUSED_IN_CALL, Crash
from test_workflow_dag import prepare

from agent_dev.domain.contracts import PhaseResult
from agent_dev.domain.errors import DomainError, ErrorCode
from agent_dev.domain.session_output import END, START

PASS = {"handoff_status": "pass", "summary": "done"}


def mix():
    """planner (read-only) heads a session with developer (code): ``source.txt`` is allowed for
    the union, refused for the planner alone; ``package.json`` is refused for everyone."""
    nodes = [
        {"id": "planner", "kind": "role", "role_id": "planner", "session": "mix"},
        {"id": "developer", "kind": "role", "role_id": "developer", "session": "mix"},
    ]
    return {"schema_version": 1, "id": "mix", "name": "Mix", "nodes": nodes,
            "edges": [{"from": a["id"], "to": b["id"]} for a, b in pairwise(nodes)]}  # fmt: skip


def worktree(runtime):
    return Path(runtime.store.snapshot("DAG")["resolved"]["repositories"]["source"]["worktree"])


def write(path, text):
    def act(root):
        target = root / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text, encoding="utf-8")

    return act


class Scripted:
    """``plan``: per call, (action on the worktree, outcome). Outcome: ``"pass"`` (every section
    passes), ``"drop:<node>"`` (that section missing, no conversation to resume), ``"resume:<node>"``
    (missing, with a conversation: the session format repair follows) or an exception.
    Each call records what the worktree held when it started."""

    def __init__(self, runtime, plan):
        self.runtime, self.plan, self.calls, self.seen = runtime, list(plan), [], []

    def execute(self, request):
        root = worktree(self.runtime)  # a session format repair's context has no repositories
        self.calls.append((request.purpose, tuple(request.node_ids or (request.phase_id,))))
        self.seen.append({name: (root / name).read_text(encoding="utf-8") if (root / name).exists() else None
                          for name in ("source.txt", "package.json", "docs/guide.md")})  # fmt: skip
        action, outcome = self.plan.pop(0) if self.plan else (None, "pass")
        if action:
            action(root)
        if isinstance(outcome, BaseException):
            raise outcome
        if isinstance(outcome, dict):  # a structured proposal, then the control block
            proposal = "```json\n" + json.dumps(outcome) + "\n```\n\n"
            return PhaseResult(proposal + "```json\n" + json.dumps(PASS) + "\n```", "fake", {})
        missing, resume = None, ""
        if outcome.startswith(("drop:", "resume:")):
            kind, missing = outcome.split(":")
            resume = "fake:S1" if kind == "resume" else ""
        body = "```json\n" + json.dumps(PASS) + "\n```"
        if not request.node_ids:
            return PhaseResult(body, "fake", {}, resume_session=resume)
        sections = [f"{START.format(n)}\n{body}\n{END.format(n)}" for n in request.node_ids if n != missing]
        return PhaseResult("\n".join(sections), "fake", {}, resume_session=resume)


def ending(kind):
    return {
        "refused": REFUSED_IN_CALL,
        "transient": DomainError(ErrorCode.EXTERNAL_TRANSIENT, "timed out"),
        "capacity": DomainError(ErrorCode.CAPACITY_EXHAUSTED, "no capacity"),
        "error": RuntimeError("unexpected"),
        "crash": Crash(),
        "pass": "pass",
    }[kind]


def run(runtime, runner, label):
    try:
        return runtime.execute("DAG", label, runner=runner)
    except Crash:
        return {"state": "crashed"}


def again_until_called(runtime, runner, calls):
    """Run until the runner is called again (past a block or INTERRUPTED_CHANGES), at most 3 times."""
    results = []
    for n in range(3):
        results.append(runtime.execute("DAG", f"again-{n}", runner=runner))
        if len(runner.calls) > calls:
            break
    return results


def kinds(runtime, *names):
    rows = runtime.store.db.rows("SELECT kind,payload_json FROM events WHERE aggregate_id='DAG' ORDER BY version")
    return [(r["kind"], json.loads(r["payload_json"])) for r in rows if r["kind"] in names]


def baselines(runtime):
    return [p["baseline"] for _, p in kinds(runtime, "AttemptBaselineSaved")]


def resolved(runtime):
    return runtime.store.snapshot("DAG")["resolved"]


def both(*actions):
    def act(root):
        for action in actions:
            action(root)

    return act


def copies(runtime, pattern):
    return sorted(p.read_text(encoding="utf-8") for p in (worktree(runtime).parent / ".attempts").glob(pattern))


BEFORE_RERUN = {"source.txt": "S", "package.json": None, "docs/guide.md": None}


def union_allows_only_with_the_developer(runtime, tmp_path):
    """Without this the session tests could pass with the planner's own policy."""
    from agent_dev.domain.role_policy import allowed_path, session_policy

    policies = resolved(runtime)["role_policies"]
    union = session_policy([policies["planner"], policies["developer"]])
    assert allowed_path(tmp_path, "source.txt", union)
    assert not allowed_path(tmp_path, "source.txt", policies["planner"])
    assert not allowed_path(tmp_path, "package.json", union)


# --- sessions (S1-S6) --------------------------------------------------------------------------


@pytest.mark.parametrize("kind", ["pass", "refused", "transient", "capacity", "error"])
def test_a_session_ending_before_its_check_is_judged_like_its_check(runtime, tmp_path, kind):
    """S1: however the session call ends, the next run starts from the same worktree."""
    prepare(runtime, mix())
    union_allows_only_with_the_developer(runtime, tmp_path)
    runner = Scripted(runtime, [(both(write("source.txt", "S"), write("package.json", "{}")), ending(kind))])
    run(runtime, runner, "run-1")
    assert [b.endswith("-session") for b in baselines(runtime)] == [True]
    again_until_called(runtime, runner, 1)
    assert len(runner.seen) == 2 and runner.seen[1] == BEFORE_RERUN
    if kind != "pass":
        held = [p for _, p in kinds(runtime, "RefusedChangesHeld")]
        assert held and held[0]["baseline"].endswith("-session")
        assert held[0]["paths"] == {"source": ["package.json"]}
        assert copies(runtime, "*-session-refused/source/package.json") == ["{}"]


def test_an_interrupted_session_stops_then_puts_back_only_what_the_union_refuses(runtime, tmp_path):
    """S2: a session call that died: INTERRUPTED_CHANGES once, then only package.json goes back."""
    prepare(runtime, mix())
    union_allows_only_with_the_developer(runtime, tmp_path)
    runner = Scripted(runtime, [(both(write("source.txt", "S"), write("package.json", "{}")), Crash())])
    assert run(runtime, runner, "run-1") == {"state": "crashed"}
    results = again_until_called(runtime, runner, 1)
    assert "INTERRUPTED_CHANGES" in json.dumps(results[0], ensure_ascii=False)
    assert runner.seen[1] == BEFORE_RERUN
    assert copies(runtime, "*-interrupted/source/package.json") == ["{}"]


def test_a_failed_session_repair_is_judged_inside_the_session_stretch(runtime, tmp_path):
    """S3: the session format repair has no baseline of its own: its change is judged with the
    session's stretch."""
    prepare(runtime, mix())
    runner = Scripted(runtime, [
        (write("source.txt", "S"), "resume:developer"),  # a section missing, a conversation to resume
        (write("package.json", "{}"), REFUSED_IN_CALL),  # the repair writes and fails
    ])  # fmt: skip
    run(runtime, runner, "run-1")
    assert [c[0] for c in runner.calls] == ["session", "repair"]
    again_until_called(runtime, runner, 2)
    assert runner.seen[2] == BEFORE_RERUN


@pytest.mark.parametrize("kind", ["refused", "crash"])
def test_the_lone_run_after_a_checked_session_is_judged_alone(runtime, tmp_path, kind):
    """S4: the session passed its check, the head's section was missing, and its lone run in the
    same attempt failed: only the lone stretch is judged, with the planner's policy."""
    prepare(runtime, mix())
    union_allows_only_with_the_developer(runtime, tmp_path)
    runner = Scripted(runtime, [
        (write("source.txt", "S"), "drop:planner"),  # checked with the union; planner runs alone
        (write("package.json", "{}"), ending(kind)),
    ])  # fmt: skip
    run(runtime, runner, "run-1")
    saved = [p for _, p in kinds(runtime, "AttemptBaselineSaved")]
    assert [p["baseline"] for p in saved] == [saved[0]["attempt_id"] + "-session", saved[0]["attempt_id"]]
    assert saved[0]["attempt_id"] == saved[1]["attempt_id"]  # the same attempt
    checked = [p["baseline"] for _, p in kinds(runtime, "AttemptChangesChecked")]
    assert checked[:1] == [saved[0]["baseline"]]  # the session stretch was checked first
    again_until_called(runtime, runner, 2)
    assert runner.seen[2] == BEFORE_RERUN
    held = [p for _, p in kinds(runtime, "RefusedChangesHeld", "InterruptedChangesHeld")]
    assert held and all(p["paths"] == {"source": ["package.json"]} for p in held)


def test_a_round_trip_across_session_and_lone_run_returns_to_the_session_result(runtime):
    """S5: the lone run puts source.txt back to its first value and fails: its stretch starts
    from the session's result, which comes back."""
    prepare(runtime, mix())
    runner = Scripted(runtime, [
        (write("source.txt", "S"), "drop:planner"),
        (write("source.txt", "base"), REFUSED_IN_CALL),
    ])  # fmt: skip
    run(runtime, runner, "run-1")
    again_until_called(runtime, runner, 2)
    assert runner.seen[2]["source.txt"] == "S"


def test_a_shared_dependency_changed_in_a_failed_session_stops_before_the_ai(runtime, tmp_path):
    """S6: a linked node_modules package changed by a failed session call stops the next run
    before any AI call."""
    from agent_dev.adapters.dependency_links import link_dependencies

    prepare(runtime, mix())
    source = tmp_path / "source"
    (source / "node_modules" / "pkg").mkdir(parents=True)
    (source / "node_modules" / "pkg" / "index.js").write_text("good", encoding="utf-8")
    binding = resolved(runtime)["repositories"]["source"]
    link_dependencies(source, binding["worktree"], binding.get("common_dir") or source / ".git")
    assert (worktree(runtime) / "node_modules" / "pkg" / "index.js").read_text(encoding="utf-8") == "good"
    runner = Scripted(runtime, [(write("node_modules/pkg/index.js", "planted"), REFUSED_IN_CALL)])
    run(runtime, runner, "run-1")
    again = runtime.execute("DAG", "run-2", runner=runner)
    assert again["state"] == "blocked" and "연결한 의존성 폴더를 바꿨습니다" in again["reason"]
    assert len(runner.calls) == 1
    held = [p for _, p in kinds(runtime, "IgnoredChangesHeld")]
    assert held and held[0]["baseline"].endswith("-session")


# --- tech-writer (S7-S9) -----------------------------------------------------------------------


def docs_profile(runtime, graph):
    """prepare() with docs/guide.md inside the project, the repository and the document paths."""
    row = runtime.store.db.rows("SELECT content_json FROM project_profile_versions ORDER BY version DESC LIMIT 1")[0]
    profile = json.loads(row["content_json"])
    paths = ["source.txt", "docs/guide.md"]
    profile["workflow"] = {"document": graph}
    profile["allowed_paths"] = paths
    profile["repositories"]["source"]["allowed_paths"] = paths
    profile["document_paths"] = ["docs"]
    runtime.store.revise_profile("P", profile, 0)
    runtime.store.create_plan("P", "PLAN2", "D", 1, [{"id": "DAG", "title": "Implement"}])
    runtime.store.approve("plan", "PLAN2", 1, "user")
    runtime.store.create_snapshot("DAG", runtime.resolve_snapshot("DAG"))


def writer_allowed_only_as_structured(runtime, tmp_path):
    """Without this the tech-writer tests could pass because docs/guide.md was out of scope."""
    from agent_dev.domain.role_policy import allowed_path

    writer = resolved(runtime)["role_policies"]["tech-writer"]
    assert writer["mode"] == "structured" and allowed_path(tmp_path, "docs/guide.md", writer)
    assert not allowed_path(tmp_path, "docs/guide.md", dict(writer, mode="readonly"))


def writer(session=None):
    node = {"id": "tech-writer", "kind": "role", "role_id": "tech-writer"}
    if session:
        node["session"] = session
    return {"schema_version": 1, "id": "docs", "name": "Docs", "nodes": [node], "edges": []}


@pytest.mark.parametrize("kind", ["pass", "refused", "crash"])
def test_a_tech_writer_direct_write_is_put_back_however_the_attempt_ends(runtime, tmp_path, kind):
    """S7: a structured role writing a document itself is judged read-only, checked or not."""
    docs_profile(runtime, writer())
    writer_allowed_only_as_structured(runtime, tmp_path)
    runner = Scripted(runtime, [(write("docs/guide.md", "direct"), ending(kind))])
    run(runtime, runner, "run-1")
    assert stored_policy(runtime, baselines(runtime)[0])["mode"] == "readonly"
    again_until_called(runtime, runner, 1)
    assert runner.seen[1]["docs/guide.md"] is None


def stored_policy(runtime, key):
    from agent_dev.adapters.role_execution import load_baseline

    return load_baseline(resolved(runtime)["repositories"], key)["policy"]


@pytest.mark.parametrize("where", ["session", "lone run"])
def test_a_tech_writer_alone_in_its_docs_session(runtime, tmp_path, where):
    """S8: the default roster runs the tech-writer as a one-member session ``docs``: a session
    without code members is read-only, and so is the writer's lone run."""
    docs_profile(runtime, writer(session="docs"))
    writer_allowed_only_as_structured(runtime, tmp_path)
    if where == "session":
        plan = [(write("docs/guide.md", "direct"), REFUSED_IN_CALL)]
    else:
        plan = [(None, "drop:tech-writer"), (write("docs/guide.md", "direct"), REFUSED_IN_CALL)]
    runner = Scripted(runtime, plan)
    run(runtime, runner, "run-1")
    assert all(stored_policy(runtime, key)["mode"] == "readonly" for key in baselines(runtime))
    again_until_called(runtime, runner, len(plan))
    assert runner.seen[len(plan)]["docs/guide.md"] is None


def test_structured_edits_applied_after_the_check_survive_a_later_failure(runtime, tmp_path):
    """S9: the tech-writer's proposal was applied after its check; the developer then fails with
    a change out of scope: only that change goes back."""
    nodes = [
        {"id": "tech-writer", "kind": "role", "role_id": "tech-writer"},
        {"id": "developer", "kind": "role", "role_id": "developer"},
    ]
    docs_profile(runtime, {"schema_version": 1, "id": "w", "name": "W", "nodes": nodes,
                           "edges": [{"from": "tech-writer", "to": "developer"}]})  # fmt: skip
    writer_allowed_only_as_structured(runtime, tmp_path)
    edits = {"edits": [{"path": "docs/guide.md", "content": "proposed"}]}
    runner = Scripted(runtime, [(None, edits), (write("package.json", "{}"), REFUSED_IN_CALL)])
    run(runtime, runner, "run-1")
    assert kinds(runtime, "StructuredRoleEditsApplied")
    assert (worktree(runtime) / "docs/guide.md").read_text(encoding="utf-8") == "proposed"
    again_until_called(runtime, runner, 2)
    assert runner.seen[2]["docs/guide.md"] == "proposed" and runner.seen[2]["package.json"] is None


@pytest.mark.skipif(__import__("os").name == "nt", reason="symbolic links need extra rights on Windows")
def test_a_structured_edit_never_writes_through_a_folder_swapped_after_the_check(runtime, tmp_path, monkeypatch):
    """T-154: between the path check and the write, something else writing in the worktree swaps
    the edit's folder for a link to a folder outside; the write refuses to go through it."""
    import shutil

    from agent_dev.domain import role_policy

    docs_profile(runtime, {"schema_version": 1, "id": "w", "name": "W",
                           "nodes": [{"id": "tech-writer", "kind": "role", "role_id": "tech-writer"}], "edges": []})  # fmt: skip
    writer_allowed_only_as_structured(runtime, tmp_path)
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "guide.md").write_text("outside", encoding="utf-8")
    checked = role_policy.validate_changes
    swapped = []

    def check_then_swap(root, paths, *arguments, **keywords):
        result = checked(root, paths, *arguments, **keywords)
        if keywords.get("proposed") and not swapped:
            docs = Path(root) / "docs"
            if docs.is_dir() and not docs.is_symlink():
                shutil.rmtree(docs)
            docs.symlink_to(outside, target_is_directory=True)
            swapped.append(docs)
        return result

    monkeypatch.setattr(role_policy, "validate_changes", check_then_swap)
    runner = Scripted(runtime, [(None, {"edits": [{"path": "docs/guide.md", "content": "proposed"}]})])
    result = runtime.execute("DAG", "run-1", runner=runner)
    assert result["state"] == "blocked" and "폴더가 링크로 바뀌어" in result["reason"]
    assert swapped and (outside / "guide.md").read_text(encoding="utf-8") == "outside"
    assert not kinds(runtime, "StructuredRoleEditsApplied")

