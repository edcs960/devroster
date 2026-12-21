"""Untrusted repositories never hand their content to Codex CLI (T-30 part 4, D-32)."""

import contextlib
import json
import sqlite3
from types import SimpleNamespace

import pytest
from conftest import browser_timeout
from test_project_setup import config
from test_reusable_workspace import approved, workspace  # noqa: F401 -- pytest fixture

from agent_dev.adapters import daily_spend, repository_trust
from agent_dev.adapters.project_setup import ProjectSetup
from agent_dev.adapters.repository_trust import (
    CODEX,
    RepositoryTrustRefused,
    TrustScope,
    effective_untrusted,
    latest_marked,
    trust_warning,
)
from agent_dev.adapters.runner_registry import CapabilityRunnerRegistry, RunnerCandidate
from agent_dev.domain.contracts import (
    PhaseRequest,
    PhaseResult,
    TaskRecord,
    TaskStatus,
    ToolConnection,
)
from agent_dev.domain.errors import DomainError, ErrorCode

MARK = {"untrusted": True}


def profile_db(path, *rows):
    """A run database with only the profile table: (project, version, profile) rows."""
    with sqlite3.connect(path) as db:
        db.execute(
            "CREATE TABLE project_profile_versions(project_id TEXT, version INTEGER, digest TEXT, content_json TEXT)"
        )
        for project, version, profile in rows:
            db.execute(
                "INSERT INTO project_profile_versions VALUES(?,?,?,?)",
                (project, version, "d", profile if isinstance(profile, str) else json.dumps(profile)),
            )
    return str(path)


def test_effective_mark_reads_the_latest_profile_and_fails_closed(tmp_path):
    db = profile_db(
        tmp_path / "state.db",
        ("P", 1, {"repository_trust": MARK}),
        ("P", 2, {}),  # turned off later
        ("Q", 1, {"repository_trust": MARK}),
        ("BAD", 1, "{not json"),
        ("ODD", 1, {"repository_trust": {"untrusted": "yes"}}),
        ("LIST", 1, "[]"),
        ("NULL", 1, "null"),
    )
    assert effective_untrusted(TrustScope(db, "LIST", False)) is True  # damaged: fail closed
    assert effective_untrusted(TrustScope(db, "NULL", False)) is True
    assert effective_untrusted(TrustScope(db, "P", False)) is False
    assert effective_untrusted(TrustScope(db, "P", True)) is True  # approved untrusted: kept
    assert effective_untrusted(TrustScope(db, "Q", False)) is True
    assert effective_untrusted(TrustScope(db, "NEVER", False)) is False  # never saved
    assert effective_untrusted(TrustScope(db, "BAD", False)) is True
    assert effective_untrusted(TrustScope(db, "ODD", False)) is True
    missing = str(tmp_path / "missing.db")
    assert effective_untrusted(TrustScope(missing, "P", False)) is True  # run database unreadable
    assert effective_untrusted(TrustScope(missing, "P", False, profile_optional=True)) is False
    empty = tmp_path / "empty.db"
    sqlite3.connect(empty).close()
    assert latest_marked(str(empty), "P") is True  # no table: unreadable
    assert effective_untrusted(None) is False
    assert repository_trust.allows("claude_cli", TrustScope(db, "Q", False))


def test_setting_round_trip_keeps_old_profiles_unchanged(tmp_path):
    root = tmp_path / "project"
    service = ProjectSetup(root)
    service.save(config(root))
    before = service.current_profile()[2]
    value = service.read()
    assert value["untrusted_repository"] is False
    assert "repository_trust" not in before
    value["untrusted_repository"] = True
    saved = service.save(value)
    assert service.current_profile()[2]["repository_trust"] == MARK
    assert saved["settings"]["untrusted_repository"] is True
    kept = service.read()
    kept.pop("untrusted_repository")
    service.save(kept)  # a save that does not mention it keeps it
    assert service.current_profile()[2]["repository_trust"] == MARK
    value = service.read()
    value["untrusted_repository"] = False
    service.save(value)
    after = service.current_profile()[2]
    assert "repository_trust" not in after
    for wrong in ("true", 1, None):
        value["untrusted_repository"] = wrong
        with pytest.raises(DomainError):
            service.save(value)


def test_codex_only_project_is_warned_on_save(tmp_path):
    root = tmp_path / "project"
    value = config(root)
    for provider, row in value["ai"]["runners"].items():
        row["enabled"] = provider == CODEX
    value["ai"]["provider"] = CODEX
    value["untrusted_repository"] = True
    saved = ProjectSetup(root).save(value)
    assert repository_trust.CODEX_ONLY in saved["warnings"]


def test_profile_shape_and_per_task_override_are_refused():
    repository_trust.check_shape(None)
    repository_trust.check_shape(MARK)
    for wrong in ({"untrusted": False}, {"untrusted": "true"}, {"untrusted": True, "x": 1}, [True]):
        with pytest.raises(DomainError):
            repository_trust.check_shape(wrong)
    repository_trust.check_profile({})
    with pytest.raises(DomainError):
        repository_trust.check_profile({"repository_trust": None})  # present but null
    for override in ({"repository_trust": MARK}, {"repository_trust": None}):
        with pytest.raises(DomainError) as refused:
            repository_trust.check_snapshot_inputs({}, override)
        assert refused.value.code == ErrorCode.POLICY_VIOLATION


def test_cli_profile_with_a_malformed_mark_is_refused(tmp_path):
    from agent_dev.adapters.command_line import execute
    from agent_dev.adapters.workspace import initialize

    root = tmp_path / "project"
    initialize(root)
    profile = tmp_path / "profile.json"
    profile.write_text(json.dumps({"repository_trust": {"untrusted": "yes"}}), encoding="utf-8")
    _args, envelope, rejected = execute(["project", "register", "P2", str(profile), "--root", str(root)])
    assert rejected and "신뢰하지 않는 저장소" in json.dumps(envelope, ensure_ascii=False)


class Runner:
    def __init__(self, provider, calls):
        self.provider, self.calls = provider, calls

    def execute(self, request):
        self.calls.append(self.provider)
        return PhaseResult("CROSS_CHECK_RESULT: PASS", self.provider, {}, {})


def registry(providers, calls, gate):
    candidates = [
        RunnerCandidate(
            ToolConnection(p, "P", frozenset({"code.read", "code.write", "text.generate"}), True, True, True),
            Runner(p, calls),
        )
        for p in providers
    ]
    built = CapabilityRunnerRegistry(candidates, SimpleNamespace(available=lambda _id: True))
    built.provider_gate = gate
    return built


def request(node=None):
    task = TaskRecord("T", "P", TaskStatus.RUNNING, 1, {"id": "T"}, None, None)
    context = json.dumps({"node_config": node or {}})
    return PhaseRequest(task, "developer", "A1", "d", 1, frozenset({"code.write"}), context)


def test_registry_asks_the_gate_before_every_call():
    state = {"untrusted": False}
    calls = []
    gate = lambda provider: provider != CODEX or not state["untrusted"]
    runners = registry([CODEX, "claude_cli"], calls, gate)
    runners.execute(request())
    assert calls == [CODEX]
    state["untrusted"] = True  # turned on after approval: the next step skips Codex
    runners.execute(request())
    assert calls == [CODEX, "claude_cli"]
    with pytest.raises(RepositoryTrustRefused) as refused:
        runners.execute(request({"provider": CODEX}))  # a node fixed to Codex
    assert refused.value.code == ErrorCode.POLICY_VIOLATION and "Codex CLI" in str(refused.value)
    only = registry([CODEX], calls, gate)
    with pytest.raises(RepositoryTrustRefused):
        only.execute(request())
    review = registry(["claude_cli", CODEX], calls, gate)
    outcome = review.cross_check(request(), PhaseResult("out", "claude_cli", {}, {}))
    assert outcome["state"] == "skipped"  # the only other family was Codex
    assert calls == [CODEX, "claude_cli"]


def test_cli_adapter_gate_stops_the_call_before_any_process():
    from agent_dev.adapters.cli_runner import CliRunnerAdapter

    adapter = CliRunnerAdapter.__new__(CliRunnerAdapter)
    adapter.provider = CODEX
    ran = []
    adapter.runner = SimpleNamespace(run=lambda *a: ran.append(a))
    adapter.trust_gate = lambda provider: repository_trust.refuse_codex(provider, TrustScope("", "", True))
    with pytest.raises(RepositoryTrustRefused):
        adapter._call(None, None, None, "prompt", SimpleNamespace(phase_id="x"))
    assert ran == []


def test_studio_generation_refuses_codex_and_needs_a_scope(tmp_path, monkeypatch):
    from agent_dev.adapters import studio_generation

    made = []
    monkeypatch.setattr(studio_generation, "CliRunnerAdapter", lambda *a, **k: made.append(a))
    grant = {"db": str(tmp_path / "s.db"), "holder": "J", "resource": "studio:J", "token": 1}
    with pytest.raises(RepositoryTrustRefused):
        studio_generation.cli_generate("specs", {"brief": "b"}, CODEX, "", tmp_path, grant)  # no scope key
    with pytest.raises(RepositoryTrustRefused):
        studio_generation.cli_generate(
            "specs", {"brief": "b"}, CODEX, "", tmp_path, dict(grant, trust_scope=TrustScope("", "", True))
        )
    assert made == []
    message = studio_generation.failure_message(RepositoryTrustRefused(), False)
    assert message == repository_trust.REFUSED


def test_studio_choices_skip_codex(tmp_path):
    untrusted = TrustScope("", "", True)
    ai = {"provider": CODEX, "runners": {CODEX: {"enabled": True}, "claude_cli": {"enabled": True}}}
    assert repository_trust.trusted_provider(ai, None, untrusted) == "claude_cli"
    assert repository_trust.trusted_provider(ai, CODEX, untrusted) is None
    assert repository_trust.trusted_provider(ai, None, None) == CODEX
    codex_only = {"provider": CODEX, "runners": {CODEX: {"enabled": True}}}
    assert repository_trust.trusted_provider(codex_only, None, untrusted) is None
    team = [(CODEX, "openai"), ("claude_cli", "anthropic")]
    assert repository_trust.trusted_team(team, None, untrusted) == [("claude_cli", "anthropic")]
    assert repository_trust.trusted_team(team, [CODEX], untrusted) is None
    from agent_dev.adapters.project_setup import ProjectSetup as Setup

    assert repository_trust.studio_trust_scope(None, Setup) is None
    unreadable = repository_trust.studio_trust_scope(tmp_path, lambda _root: 1 / 0)
    assert unreadable is not None and unreadable.snapshot_untrusted


def test_studio_scope_follows_the_saved_project(tmp_path):
    root = tmp_path / "project"
    service = ProjectSetup(root)
    scope = repository_trust.studio_trust_scope(root, ProjectSetup)
    assert scope is not None and effective_untrusted(scope) is False  # nothing saved yet
    value = config(root)
    value["untrusted_repository"] = True
    service.save(value)
    assert effective_untrusted(repository_trust.studio_trust_scope(root, ProjectSetup)) is True


def test_drift_reviewer_never_picks_codex(tmp_path, monkeypatch):
    from agent_dev.adapters import drift_check

    ai = {"provider": CODEX, "runners": {CODEX: {"enabled": True}, "claude_cli": {"enabled": True}}}
    monkeypatch.setattr("agent_dev.adapters.project_setup.ai_defaults", lambda _root: ai)
    monkeypatch.setattr("agent_dev.adapters.studio_generation.runner_config", lambda *a: {"model": "m"})
    untrusted = TrustScope("", "", True)
    provider, _model, _config = drift_check.reviewer(tmp_path, "claude_cli", untrusted)
    assert provider == "claude_cli"  # the same family, because the other one is Codex
    ai["runners"] = {CODEX: {"enabled": True}}
    with pytest.raises(RepositoryTrustRefused):
        drift_check.reviewer(tmp_path, "claude_cli", untrusted)


def test_approval_warning_names_the_steps_that_cannot_run():
    graph = {"nodes": [
        {"id": "dev", "kind": "role", "role_id": "developer"},
        {"id": "qa", "kind": "role", "role_id": "qa", "provider": CODEX},
    ]}  # fmt: skip
    readers = [{"provider": "claude_cli", "enabled": True, "capabilities": ["code.read"]}]
    item = {"repository_trust": MARK, "workflow_graph": graph, "runners": readers}
    text = trust_warning([(item, False)])
    assert text.startswith(repository_trust.WARNING) and "dev, qa" in text and repository_trust.RECHECKED in text
    writers = [{"provider": "claude_cli", "enabled": True, "capabilities": ["code.read", "code.write"]}]
    text = trust_warning([(dict(item, runners=writers), False)])
    assert "qa" in text and "dev" not in text.split(repository_trust.WARNING)[1]
    assert trust_warning([({"workflow_graph": graph, "runners": readers}, False)]) == ""
    assert trust_warning([({"workflow_graph": graph, "runners": writers}, True)])  # latest mark
    # Two projects in one plan: only the untrusted one's steps are listed.
    other = {"workflow_graph": {"nodes": [{"id": "trusted-step", "kind": "role", "role_id": "developer"}]}, "runners": []}
    text = trust_warning([(item, False), (other, False)])
    assert "trusted-step" not in text


def test_approved_task_follows_the_latest_mark(workspace):  # noqa: F811
    runtime = approved(workspace)
    service = ProjectSetup(workspace)
    built = runtime.runners("T")
    assert built.provider_gate(CODEX) is True
    value = service.read()
    value["untrusted_repository"] = True
    service.save(value)
    assert built.provider_gate(CODEX) is False  # decided again right before the call
    assert built.provider_gate("claude_cli") is True
    from agent_dev.adapters.cli_runner import CliRunnerAdapter

    gated = [c.runner for c in built.candidates if isinstance(c.runner, CliRunnerAdapter)]
    assert gated and all(r.trust_gate is not None for r in gated)
    warning = repository_trust.approved_warning(runtime.store, ["T"])
    assert warning.startswith(repository_trust.WARNING)


def test_approval_with_the_mark_freezes_it(workspace):  # noqa: F811
    service = ProjectSetup(workspace)
    value = service.read()
    value["untrusted_repository"] = True
    service.save(value)
    runtime = approved(workspace)
    assert runtime.store.snapshot("T")["resolved"]["repository_trust"] == MARK
    value = service.read()
    value["untrusted_repository"] = False
    service.save(value)
    assert runtime.runners("T").provider_gate(CODEX) is False  # approved untrusted: kept


def test_setup_checkbox_saves_in_a_real_browser(tmp_path, monkeypatch):
    import os
    import shutil
    import subprocess
    import threading
    from pathlib import Path

    from agent_dev.ui.setup_server import make_server

    module = os.environ.get("AGENT_DEV_TEST_PLAYWRIGHT_MODULE")
    executable = os.environ.get("AGENT_DEV_TEST_BROWSER_EXECUTABLE")
    if not module or not executable or not shutil.which("node"):
        pytest.skip("Opt in to installed Playwright/browser; no installation.")
    root = tmp_path / "project"
    ProjectSetup(root).save(config(root))
    shots = tmp_path / "shots"
    shots.mkdir()
    server = make_server(root, port=0)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        result = subprocess.run(
            ["node", str(Path(__file__).with_name("untrusted_repository_browser.cjs")), module, executable,
             f"http://127.0.0.1:{server.server_port}", str(shots)],
            capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=browser_timeout(240), check=False,
        )  # fmt: skip
    finally:
        server.shutdown()
        server.studio.close()
        server.server_close()
        thread.join(timeout=5)
    assert result.returncode == 0, result.stdout + result.stderr
    assert ProjectSetup(root).current_profile()[2]["repository_trust"] == MARK
    assert ProjectSetup(root).current_profile()[2]["repository_hooks"] == {"run_on_publish": True}  # T-160 D1


def test_registry_refuses_a_retry_after_the_mark_is_turned_on():
    state = {"untrusted": False}
    calls = []

    class Flaky(Runner):
        def execute(self, request):
            calls.append(self.provider)
            state["untrusted"] = True  # turned on while the step was running
            raise DomainError(ErrorCode.EXTERNAL_TRANSIENT, "temporary")

    candidate = RunnerCandidate(
        ToolConnection(CODEX, "P", frozenset({"code.read", "code.write"}), True, True, True), Flaky(CODEX, calls)
    )
    built = CapabilityRunnerRegistry([candidate], SimpleNamespace(available=lambda _id: True))
    built.provider_gate = lambda provider: provider != CODEX or not state["untrusted"]
    with pytest.raises(RepositoryTrustRefused):
        built.execute(request())
    assert calls == [CODEX]  # no second Codex call


def handoff_db(path, plan_snapshots):
    # closing(): "with connect()" ends the transaction but leaves the file open (Windows cannot delete it).
    with contextlib.closing(sqlite3.connect(path)) as db, db:
        db.execute("CREATE TABLE tasks(id TEXT, plan_id TEXT)")
        db.execute("CREATE TABLE input_snapshots(id TEXT, task_id TEXT, resolved_json TEXT)")
        for index, (plan, resolved) in enumerate(plan_snapshots):
            db.execute("INSERT INTO tasks VALUES(?,?)", (f"T{index}", plan))
            db.execute("INSERT INTO input_snapshots VALUES(?,?,?)", (f"S{index}", f"T{index}", resolved))


def test_deliverable_scope_reads_the_execution_project_and_the_handoff_snapshots(tmp_path, monkeypatch):
    from agent_dev.adapters import workspace_locator

    state = tmp_path / "state.db"
    monkeypatch.setattr(
        workspace_locator, "workspace_locations", lambda _root: SimpleNamespace(state_db=state)
    )
    handoff_db(state, [("PLAN", json.dumps({})), ("PLAN", json.dumps({"repository_trust": MARK})), ("OTHER", "{}")])
    imported = {"project_id": "EXEC", "source_studio_id": "STUDIO-1", "plan_id": "PLAN"}
    scope = repository_trust.handoff_trust_scope(tmp_path, imported)
    assert scope.project_id == "EXEC" and scope.snapshot_untrusted is True  # not the Studio id
    clean = repository_trust.handoff_trust_scope(tmp_path, dict(imported, plan_id="OTHER"))
    assert clean.snapshot_untrusted is False
    state.unlink()
    handoff_db(state, [("PLAN", "[]")])
    assert repository_trust.handoff_trust_scope(tmp_path, imported).snapshot_untrusted is True  # damaged


class PlanDB:
    """The two reads plan_items makes, over a run database whose latest profile is off."""

    def __init__(self, path, pinned):
        self.path, self.pinned = path, pinned

    def rows(self, sql, params=()):
        if "FROM tasks" in sql:
            scope = {"profile_version": 1, "profile_digest": "pinned"}
            definition = {"config_override": {"repository_trust": None}, "handoff_scope": scope}
            return [{"project_id": "P", "definition_json": json.dumps(definition)}]
        return [{"content_json": json.dumps(self.pinned), "digest": "pinned"}]


def test_preview_keeps_the_stored_mark_under_an_override(tmp_path):
    from agent_dev.adapters import approval_prices

    path = profile_db(tmp_path / "state.db", ("P", 1, {"repository_trust": MARK}), ("P", 2, {}))  # latest: off
    db = PlanDB(path, {"repository_trust": MARK})  # the handoff pins version 1 (on)
    assert approval_prices.trust_preview(db, "PLAN").startswith(repository_trust.WARNING)
    text = approval_prices.trust_preview(
        SimpleNamespace(path=path), profile={"repository_trust": MARK}, override={"repository_trust": None},
        project_id="P",
    )  # fmt: skip
    assert text.startswith(repository_trust.WARNING)
    assert approval_prices.trust_preview(PlanDB(path, {}), "PLAN") == ""  # nothing marked anywhere


def test_studio_reads_the_scope_again_for_each_call(tmp_path):
    from agent_dev.adapters.studio_generation import StudioJobs

    root = tmp_path / "project"
    jobs = StudioJobs.__new__(StudioJobs)  # only the scope lookup is exercised here
    jobs.config_root = root
    assert effective_untrusted(jobs._trust()) is False
    value = config(root)
    value["untrusted_repository"] = True
    ProjectSetup(root).save(value)  # saved after the job object (and a queued job) existed
    assert effective_untrusted(jobs._trust()) is True


def studio_project(root, *, untrusted=False):
    value = config(root)
    for provider, row in value["ai"]["runners"].items():
        row["enabled"] = provider in {CODEX, "claude_cli"}
    value["ai"]["provider"] = CODEX
    value["untrusted_repository"] = untrusted
    ProjectSetup(root).save(value)


def studio_jobs(root, generation):
    from importlib.resources import files

    from agent_dev.adapters.studio_generation import StudioJobs
    from agent_dev.adapters.studio_store import StudioStore
    from agent_dev.adapters.workspace import configuration_root
    from agent_dev.application.studio import Studio

    studio = Studio(StudioStore(configuration_root(root)), files("agent_dev.ui").joinpath("assets"))
    return studio, StudioJobs(studio, generation, config_root=configuration_root(root))


def test_studio_generation_through_the_job_queue(tmp_path, monkeypatch):
    import threading

    from test_studio import BRIEF, WAIT_LIMIT, specifications, wait_done

    from agent_dev.adapters import workspace_trust

    monkeypatch.setattr(workspace_trust, "require", lambda *a, **k: None)
    monkeypatch.setattr("agent_dev.adapters.preparation.require_ai", lambda *a, **k: None)
    root = tmp_path / "project"
    studio_project(root, untrusted=True)
    called, release = [], threading.Event()

    def generation(kind, data, provider, model, folder, grant):
        assert release.wait(WAIT_LIMIT)
        repository_trust.refuse_codex(provider, grant["trust_scope"])  # what cli_generate decides
        called.append(provider)
        return specifications()

    studio, jobs = studio_jobs(root, generation)
    try:
        item = studio.create("Untrusted", BRIEF)
        jobs.start(item["project"]["id"], item["project"]["version"], "specs")
        release.set()
        wait_done(studio, item["project"]["id"])
        assert called and set(called) == {"claude_cli"}  # the default Codex was skipped
    finally:
        jobs.close()
    # Marked after queueing: the queued Codex job is refused with the reason, as is.
    other = tmp_path / "other"
    studio_project(other)
    called.clear()
    release.clear()
    studio, jobs = studio_jobs(other, generation)
    try:
        item = studio.create("Later", BRIEF)
        jobs.start(item["project"]["id"], item["project"]["version"], "specs")
        value = ProjectSetup(other).read()
        value["untrusted_repository"] = True
        ProjectSetup(other).save(value)
        release.set()
        done = wait_done(studio, item["project"]["id"])
        assert done["jobs"][0]["state"] == "failed" and done["jobs"][0]["message"] == repository_trust.REFUSED
        assert called == []
    finally:
        jobs.close()


def test_unregistered_studio_folder_keeps_codex(tmp_path):
    from agent_dev.adapters.project_setup import ProjectSetup as Setup

    folder = tmp_path / "plain"
    folder.mkdir()
    scope = repository_trust.studio_trust_scope(folder, Setup)  # no database yet
    assert scope is not None and repository_trust.allows(CODEX, scope)


def test_cli_plan_approval_reports_the_warning(workspace):  # noqa: F811
    from agent_dev.adapters.command_line import execute
    from agent_dev.adapters.workflow_runtime import WorkflowRuntime

    service = ProjectSetup(workspace)
    value = service.read()
    value["untrusted_repository"] = True
    service.save(value)
    runtime = WorkflowRuntime(workspace)
    runtime.store.design("EXAMPLE", "D", "## Scope\nChange\n## Acceptance\nDiff\n## Constraints\nOnly src")
    runtime.store.approve("design", "D", 1, "user")
    runtime.store.create_plan("EXAMPLE", "PLAN", "D", 1, [{"id": "T", "title": "Task", "system_name": "Example"}])
    _args, envelope, rejected = execute(["plan", "approve", "PLAN", "--root", str(workspace), "--json"])
    assert not rejected, envelope
    assert envelope["result"]["trust_warning"].startswith(repository_trust.WARNING)
    assert runtime.store.snapshot("T")["resolved"]["repository_trust"] == MARK



def test_cli_plan_approval_reports_the_isolation_and_still_approves(workspace, monkeypatch):  # noqa: F811
    """T-103: a required isolation this computer cannot give is reported, never refused (D8)."""
    from agent_dev.adapters import gate_sandbox
    from agent_dev.adapters.command_line import execute
    from agent_dev.adapters.workflow_runtime import WorkflowRuntime

    monkeypatch.setattr(gate_sandbox, "available", lambda **k: (None, "시험용 이유"))
    service = ProjectSetup(workspace)
    value = service.read()
    value["verification_sandbox"] = "require"
    service.save(value)
    runtime = WorkflowRuntime(workspace)
    runtime.store.design("EXAMPLE", "D", "## Scope\nChange\n## Acceptance\nDiff\n## Constraints\nOnly src")
    runtime.store.approve("design", "D", 1, "user")
    runtime.store.create_plan("EXAMPLE", "PLAN", "D", 1, [{"id": "T", "title": "Task", "system_name": "Example"}])
    _args, envelope, rejected = execute(["plan", "approve", "PLAN", "--root", str(workspace), "--json"])
    assert not rejected, envelope.get("error")
    assert "'필수'" in envelope["result"]["sandbox_warning"] and "시험용 이유" in envelope["result"]["sandbox_warning"]
    assert envelope["result"]["sandbox_note"].startswith("검증 격리: 필수 · 이 컴퓨터: 격리 실행을 쓸 수 없습니다")
    assert runtime.store.snapshot("T")["resolved"]["verification"]["sandbox"] == "require"

def test_a_present_null_mark_counts_as_marked(tmp_path):
    db = profile_db(tmp_path / "state.db", ("P", 1, {"repository_trust": None}))
    assert repository_trust.marked({"repository_trust": None}) is True
    assert effective_untrusted(TrustScope(db, "P", False)) is True


def test_a_mark_turned_on_during_a_retry_moves_to_the_next_tool():
    state = {"untrusted": False}
    calls = []

    class Flaky(Runner):
        def execute(self, request):
            calls.append(self.provider)
            state["untrusted"] = True
            raise DomainError(ErrorCode.EXTERNAL_TRANSIENT, "temporary")

    caps = frozenset({"code.read", "code.write"})
    built = CapabilityRunnerRegistry(
        [
            RunnerCandidate(ToolConnection(CODEX, "P", caps, True, True, True), Flaky(CODEX, calls)),
            RunnerCandidate(ToolConnection("claude", "P", caps, True, True, True), Runner("claude_cli", calls)),
        ],
        SimpleNamespace(available=lambda _id: True),
    )
    built.provider_gate = lambda provider: provider != CODEX or not state["untrusted"]
    assert built.execute(request()).provider == "claude_cli"
    assert calls == [CODEX, "claude_cli"]


def test_a_required_cross_check_names_the_reason():
    calls = []
    gate = lambda provider: provider != CODEX
    review = registry(["claude_cli", CODEX], calls, gate)
    with pytest.raises(RepositoryTrustRefused):
        review.cross_check(request(), PhaseResult("out", "claude_cli", {}, {}), required=True)
    assert review.cross_check(request(), PhaseResult("out", "claude_cli", {}, {}))["reason"] == "UNTRUSTED_REPOSITORY"
    assert calls == []


def test_the_warning_reads_every_workflow_form():
    readers = [{"provider": "claude_cli", "enabled": True, "capabilities": ["code.read"]}]
    graph = {"nodes": [{"id": "dev", "kind": "role", "role_id": "developer"}]}
    forms = [
        {"workflow_graph": graph},
        {"workflow": {"document": graph}},
        {"workflow": graph},  # a selected workflow stored without the wrapper
        {"phases": ["developer"]},  # the legacy linear phases
    ]
    for form in forms:
        text = trust_warning([(dict(form, repository_trust=MARK, runners=readers), False)])
        assert "이대로 승인하면" in text, form


def test_turning_the_mark_on_and_off_leaves_the_profile_digest_as_before(tmp_path):
    from agent_dev.adapters.global_settings import GlobalSettings

    root = tmp_path / "project"
    service = ProjectSetup(root)
    service.save(config(root))

    def latest():
        with sqlite3.connect(service.db_path) as db:
            return db.execute(
                "SELECT digest,content_json FROM project_profile_versions ORDER BY version DESC LIMIT 1"
            ).fetchone()

    before = latest()
    value = service.read()
    value["untrusted_repository"] = True
    service.save(value)
    assert latest()[0] != before[0]
    value = service.read()
    value["untrusted_repository"] = False
    service.save(value)
    assert latest()[0] == before[0] and json.loads(latest()[1]) == json.loads(before[1])
    value = service.read()
    value["untrusted_repository"] = True
    service.save(value)
    shared = GlobalSettings().save({"limits": {"max_attempts": 7}}, expected_revision=0)
    service.apply_global(shared["revision"], expected_revision=service.read()["revision"])
    assert service.read()["untrusted_repository"] is True  # kept by the shared settings apply


def test_the_warning_reads_legacy_phase_ids_like_the_approval():
    readers = [{"provider": "claude_cli", "enabled": True, "capabilities": ["code.read"]}]
    phases = [{"id": "01-implement", "agent_id": "developer", "capabilities": ["code.write"]}]
    text = trust_warning([({"repository_trust": MARK, "phases": phases, "runners": readers}, False)])
    assert "이대로 승인하면" in text and "01-implement" in text


def test_a_damaged_run_database_after_queueing_fails_the_job_with_the_reason(tmp_path, monkeypatch):
    import threading

    from test_studio import BRIEF, WAIT_LIMIT, specifications, wait_done

    from agent_dev.adapters import workspace_trust

    monkeypatch.setattr(workspace_trust, "require", lambda *a, **k: None)
    monkeypatch.setattr("agent_dev.adapters.preparation.require_ai", lambda *a, **k: None)
    root = tmp_path / "project"
    studio_project(root)
    release = threading.Event()

    def generation(kind, data, provider, model, folder, grant):
        assert release.wait(WAIT_LIMIT)
        repository_trust.refuse_codex(provider, grant["trust_scope"])
        return specifications()

    studio, jobs = studio_jobs(root, generation)
    try:
        item = studio.create("Damaged", BRIEF)
        jobs.start(item["project"]["id"], item["project"]["version"], "specs")
        ProjectSetup(root).db_path.write_bytes(b"not a database")  # damaged after queueing
        release.set()
        done = wait_done(studio, item["project"]["id"])
        # Either check refuses with its own reason; the daily cap check (T-72) runs first and
        # cannot read a damaged DB either, so it never lets the call through.
        assert done["jobs"][0]["state"] == "failed"
        assert done["jobs"][0]["message"] in {repository_trust.REFUSED, daily_spend.DB_UNREADABLE}
    finally:
        jobs.close()
