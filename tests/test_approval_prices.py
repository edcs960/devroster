"""D-03 / T-15: an API model without a price is reported at run approval, never blocked."""

import json

import pytest
from test_project_journey import prepared, workspace  # noqa: F401  (pytest fixture)

from agent_dev.adapters import approval_prices, global_ai
from agent_dev.adapters.agent_console import AgentConsole
from agent_dev.adapters.command_line import dispatch, parser
from agent_dev.domain.usage_policy import (
    api_models,
    normalize_policy,
    price_warning,
    unpriced,
    with_auto_prices,
)

NOW = 1_800_000_000  # 2027-01-15
AUTO = [
    {"vendor": "openai", "model": "gpt-5", "valid_from": "1970-01-01",
     "input_per_million": 1.0, "cached_input_per_million": 0.1, "output_per_million": 8.0},
]  # fmt: skip


def runner(provider, model="", enabled=True, routing=None):
    return {"provider": provider, "enabled": enabled, "config": {"model": model, "routing": routing}}


def policy(currency="USD", book=(), exchange_rate=None):
    value = {"currency": currency, "price_book": list(book)}
    if exchange_rate:
        value["exchange_rate"] = exchange_rate
    return with_auto_prices(normalize_policy(value), AUTO)


def test_api_models_are_what_a_run_can_call():
    auto = {"mode": "auto", "profiles": {"simple": {"model": "a"}, "standard": {"model": "b"}, "complex": {"model": "b"}}}
    runners = [
        runner("exaone_api", "K-EXAONE"),
        runner("openai_api", routing=auto),
        runner("xai_api", "grok", enabled=False),
        runner("claude_cli", "opus"),
        runner("compatible_api"),
    ]
    workflow = {"document": {"nodes": [
        {"id": "dev", "kind": "role", "model": "node-any"},
        {"id": "qa", "kind": "role", "model": "node-exaone", "provider": "exaone_api"},
        {"id": "cli", "kind": "role", "model": "node-cli", "provider": "claude_cli"},
        {"id": "plain", "kind": "role", "model": "auto"},
        {"id": "gate", "kind": "verification", "model": "ignored"},
    ]}}  # fmt: skip
    assert api_models(runners, workflow) == [
        ("compatible_api", ""), ("compatible_api", "node-any"),
        ("exaone_api", "K-EXAONE"), ("exaone_api", "node-any"), ("exaone_api", "node-exaone"),
        ("openai_api", "a"), ("openai_api", "b"), ("openai_api", "node-any"),
    ]  # fmt: skip
    assert api_models([runner("claude_cli", "opus"), runner("codex_cli")]) == []
    assert api_models(None, None) == []


def test_unpriced_uses_the_same_lookup_as_the_cost():
    pairs = [("openai_api", "gpt-5"), ("exaone_api", "K-EXAONE"), ("compatible_api", ""), ("openai_api", "gpt-5")]
    assert unpriced(policy(), pairs, NOW) == [
        {"provider": "compatible_api", "model": ""},
        {"provider": "exaone_api", "model": "K-EXAONE"},
    ]
    owned = policy(book=[{"provider": "exaone_api", "model": "K-EXAONE", "valid_from": "2020-01-01",
                          "input_per_million": 1, "output_per_million": 2}])  # fmt: skip
    assert unpriced(owned, [("exaone_api", "K-EXAONE")], NOW) == []
    later = policy(book=[{"provider": "exaone_api", "model": "K-EXAONE", "valid_from": "2099-01-01",
                          "input_per_million": 1, "output_per_million": 2}])  # fmt: skip
    assert unpriced(later, [("exaone_api", "K-EXAONE")], NOW) == [{"provider": "exaone_api", "model": "K-EXAONE"}]
    # A KRW project without an exchange rate does not use the USD list.
    assert unpriced(policy("KRW"), [("openai_api", "gpt-5")], NOW) == [{"provider": "openai_api", "model": "gpt-5"}]
    assert unpriced(policy("KRW", exchange_rate=1400), [("openai_api", "gpt-5")], NOW) == []
    assert unpriced(None, [("openai_api", "gpt-5")], NOW) == [{"provider": "openai_api", "model": "gpt-5"}]


def test_the_warning_names_the_models_and_says_approval_still_works():
    assert price_warning([]) == ""
    text = price_warning([{"provider": "exaone_api", "model": "K-EXAONE"}, {"provider": "compatible_api", "model": ""}])
    assert "exaone_api · K-EXAONE" in text and "compatible_api · 모델 미지정" in text
    assert "승인은 할 수 있지만" in text and "예산" in text


class Snapshots:
    def __init__(self, resolved):
        self.resolved = resolved

    def snapshot(self, task_id):
        if task_id not in self.resolved:
            from agent_dev.domain.errors import DomainError, ErrorCode

            raise DomainError(ErrorCode.APPROVAL_REQUIRED, "승인된 실행 조건(스냅샷)이 필요합니다. 작업을 다시 승인하세요.")
        return {"resolved": self.resolved[task_id]}


def test_approved_reads_the_frozen_snapshots(monkeypatch):
    monkeypatch.setattr(approval_prices.price_catalog, "rows", lambda: AUTO)
    repository = Snapshots({
        "T1": {"runners": [runner("exaone_api", "K-EXAONE")], "usage_policy": None},
        "T2": {"runners": [runner("openai_api", "gpt-5"), runner("exaone_api", "K-EXAONE")]},
    })  # fmt: skip
    check = approval_prices.approved(repository, ["T1", "T2", "missing"], clock=lambda: NOW)
    assert check == {"rows": [{"provider": "exaone_api", "model": "K-EXAONE"}], "problem": ""}


def test_an_effort_only_node_calls_the_runners_own_model():
    auto = {"mode": "auto", "profiles": {t: {"model": "routed"} for t in ("simple", "standard", "complex")}}
    runners = [runner("openai_api", "fixed-own", routing=auto)]
    assert api_models(runners) == [("openai_api", "routed")]
    effort = {"nodes": [{"id": "dev", "kind": "role", "effort": "high"}]}
    assert api_models(runners, effort) == [("openai_api", "fixed-own"), ("openai_api", "routed")]
    pinned_elsewhere = {"nodes": [{"id": "dev", "kind": "role", "effort": "high", "provider": "claude_cli"}]}
    assert api_models(runners, pinned_elsewhere) == [("openai_api", "routed")]
    auto_effort = {"nodes": [{"id": "dev", "kind": "role", "effort": "auto"}]}
    assert api_models(runners, auto_effort) == [("openai_api", "routed")]


def shared_store(monkeypatch):
    from agent_dev.adapters import cli_auth

    class Shared:
        def read(self):
            tools = {"claude_cli": {"enabled": True, "command": "claude", "model": ""},
                     "exaone_api": {"enabled": True, "model": "K-EXAONE", "credential_ref": "", "base_url": ""}}  # fmt: skip
            return {"revision": 1, "digest": "d", "values": {"tools": tools}}

        def auth(self):
            return {}

        def record_auth(self, value):
            raise AssertionError("a preview never saves login checks")

    monkeypatch.setattr(approval_prices, "GlobalAi", Shared)
    monkeypatch.setattr(cli_auth, "auth_probe", lambda *a: (_ for _ in ()).throw(AssertionError("no probe")))
    monkeypatch.setattr(global_ai, "credential_ready", lambda *a: False)
    monkeypatch.setattr(approval_prices.price_catalog, "rows", lambda: AUTO)


def test_preview_composes_shared_tools_without_probing_or_saving(monkeypatch):
    shared_store(monkeypatch)
    profile = {"ai_tools": {"selected": ["claude_cli", "exaone_api"]}, "runners": [runner("openai_api", "own")]}
    check = approval_prices.preview_profile(profile, {"workflow": {"nodes": [{"kind": "role", "model": "m2"}]}}, clock=lambda: NOW)
    assert check["rows"] == [{"provider": "exaone_api", "model": "K-EXAONE"}, {"provider": "exaone_api", "model": "m2"}]


def test_a_failing_check_becomes_a_note_never_an_error(monkeypatch):
    def broken(policy):
        raise ValueError("bad policy")

    monkeypatch.setattr(approval_prices.price_catalog, "resolve", broken)
    check = approval_prices.preview_profile({"runners": [runner("exaone_api", "K")]})
    assert check == {"rows": [], "problem": approval_prices.NOT_CHECKED}
    assert approval_prices.annotate({"plan_id": "P"}, check) == {"plan_id": "P", "price_warning": approval_prices.NOT_CHECKED}
    assert approval_prices.approved(Snapshots({"T": {"runners": []}}), ["T"])["problem"] == approval_prices.NOT_CHECKED
    assert approval_prices.annotate({"a": 1}, {"rows": [], "problem": ""}) == {"a": 1}


def test_plan_preview_uses_the_profile_the_handoff_pinned(workspace, monkeypatch):  # noqa: F811
    monkeypatch.setattr(approval_prices.price_catalog, "rows", lambda: AUTO)
    repo = workspace[1]

    def revise(change):
        row = repo.db.rows("SELECT content_json FROM project_profile_versions ORDER BY version DESC LIMIT 1")[0]
        version = repo.db.rows("SELECT version FROM projects WHERE id='P1'")[0]["version"]
        repo.revise_profile("P1", change(json.loads(row["content_json"])), version)

    revise(lambda p: dict(p, runners=[dict(runner("exaone_api", "K-EXAONE"), id="exaone", capabilities=["text.generate"])]))
    _first, result = prepared(workspace)  # The handoff pins the profile with the EXAONE runner.
    revise(lambda p: dict(p, runners=[dict(runner("openai_api", "gpt-5"), id="openai", capabilities=["text.generate"])]))
    check = approval_prices.preview_plan(repo.db, result["plan_id"], clock=lambda: NOW)
    assert check["rows"] == [{"provider": "exaone_api", "model": "K-EXAONE"}]


def test_console_preview_shows_the_warning_for_plan_approval(monkeypatch, workspace):  # noqa: F811
    _first, result = prepared(workspace)
    seen = []

    def fake(db, plan_id, clock=None):
        seen.append(plan_id)
        return {"rows": [{"provider": "exaone_api", "model": "K-EXAONE"}], "problem": ""}

    monkeypatch.setattr(approval_prices, "preview_plan", fake)
    console = AgentConsole(workspace[0])
    value = console.preview({"operation": "plan.approve", "fields": {"plan_id": result["plan_id"]}, "options": {}})
    assert seen == [result["plan_id"]]
    assert value["price_warnings"] == [{"provider": "exaone_api", "model": "K-EXAONE"}]
    assert "비용을 추정할 수 없는 종량제 AI 모델" in value["price_warning"]
    other = console.preview({"operation": "preset.list", "fields": {}, "options": {}})
    assert "price_warning" not in other
    monkeypatch.setattr(approval_prices, "preview_plan", lambda *a, **k: {"rows": [], "problem": ""})
    quiet = console.preview({"operation": "plan.approve", "fields": {"plan_id": result["plan_id"]}, "options": {}})
    assert "price_warning" not in quiet


@pytest.fixture
def project(tmp_path):
    from test_reusable_workspace import git

    from agent_dev.adapters.workspace import initialize

    root = tmp_path / "project"
    (root / "src").mkdir(parents=True)
    (root / "src/source.txt").write_text("baseline", encoding="utf-8")
    (root / ".gitignore").write_text("/.agent-dev/\n/output/\n", encoding="utf-8")
    git(root, "init", "-q")
    git(root, "config", "user.name", "Fixture")
    git(root, "config", "user.email", "fixture@example.test")
    git(root, "add", "--", "src/source.txt", ".gitignore")
    git(root, "commit", "-qm", "baseline")
    initialize(root, name="Example", project_id="EXAMPLE", paths=["src"])
    return root


def approve_plan(root, change):
    from agent_dev.adapters.workflow_runtime import WorkflowRuntime

    runtime = WorkflowRuntime(root)
    profile = json.loads((root / ".agent-dev/config/profile.json").read_text(encoding="utf-8"))
    profile.pop("workflow", None)
    profile["role_context"] = {k: v for k, v in profile["role_context"].items() if k in {"planner", "developer", "qa"}}
    profile["runners"][0]["authenticated"] = True
    profile["runners"].append(
        {"id": "exaone", "provider": "exaone_api", "enabled": True, "authenticated": True,
         "capabilities": ["text.generate"], "config": {"model": "K-EXAONE"}}
    )  # fmt: skip
    change(profile)
    version = runtime.store.db.rows("SELECT version FROM projects WHERE id='EXAMPLE'")[0]["version"]
    runtime.store.revise_profile("EXAMPLE", profile, version)
    runtime.store.design("EXAMPLE", "D", "## Scope\nChange source\n## Acceptance\nVerify diff\n## Constraints\nOnly src")
    runtime.store.approve("design", "D", 1, "user")
    runtime.store.create_plan("EXAMPLE", "PLAN", "D", 1, [{"id": "T", "title": "Example task", "system_name": "Example"}])
    return dispatch(parser().parse_args(["plan", "approve", "PLAN", "--root", str(root)]))


def test_plan_approval_goes_ahead_and_reports_unpriced_models(project):
    approved = approve_plan(project, lambda profile: None)
    assert approved["snapshots"]["T"]  # Approval went ahead.
    assert approved["price_warnings"] == [{"provider": "exaone_api", "model": "K-EXAONE"}]
    assert "승인은 할 수 있지만" in approved["price_warning"]


def test_a_broken_price_setting_never_fails_the_approval(project):
    # A profile saved through the CLI is not checked field by field; pricing it fails.
    approved = approve_plan(project, lambda profile: profile.update(usage_policy={"currency": "EUR"}))
    assert approved["snapshots"]["T"]
    assert approved["price_warning"] == approval_prices.NOT_CHECKED and "price_warnings" not in approved


def test_a_quick_run_is_checked_with_its_own_graph(monkeypatch):
    monkeypatch.setattr(approval_prices.price_catalog, "rows", lambda: AUTO)
    profile = {
        "runners": [runner("openai_api", "gpt-5")],
        "workflow": {"document": {"nodes": [{"id": "dev", "kind": "role", "model": "unlisted-model"}]}},
    }
    assert approval_prices.preview_profile(profile, clock=lambda: NOW)["rows"] == [
        {"provider": "openai_api", "model": "unlisted-model"}
    ]
    quick = {"workflow": {"document": {"nodes": [{"id": "developer", "kind": "role", "role_id": "developer"}]}}}
    assert approval_prices.preview_profile(profile, quick, clock=lambda: NOW)["rows"] == []


def test_console_quick_preview_checks_the_quick_graph_not_the_project_workflow(tmp_path, monkeypatch):
    from test_budget_pause import runtime_with

    monkeypatch.setattr(approval_prices.price_catalog, "rows", lambda: AUTO)
    runtime = runtime_with(tmp_path, None)
    row = runtime.store.db.rows("SELECT content_json FROM project_profile_versions ORDER BY version DESC LIMIT 1")[0]
    profile = json.loads(row["content_json"])
    profile["runners"] = [dict(runner("exaone_api", "K-EXAONE"), id="exaone", capabilities=["text.generate"])]
    profile["workflow"] = {"document": {"nodes": [{"id": "dev", "kind": "role", "role_id": "developer", "model": "project-only"}]}}
    version = runtime.store.db.rows("SELECT version FROM projects WHERE id='P'")[0]["version"]
    runtime.store.revise_profile("P", profile, version)
    console = AgentConsole(runtime.root)
    value = console.preview({"operation": "task.quick", "fields": {"module": "source", "title": "버튼 오류", "source": "반응 없음"}, "options": {}})
    assert value["price_warnings"] == [{"provider": "exaone_api", "model": "K-EXAONE"}]


# --- T-103: the isolation line on the approval screen -----------------------------------------

from agent_dev.adapters import approval_isolation, gate_sandbox, sandbox_approval
from agent_dev.domain.errors import DomainError


def _isolation(workspace, mode, network_name="e2e", extra=()):  # noqa: F811
    repo = workspace[1]
    row = repo.db.rows("SELECT content_json FROM project_profile_versions ORDER BY version DESC LIMIT 1")[0]
    version = repo.db.rows("SELECT version FROM projects WHERE id='P1'")[0]["version"]
    profile = json.loads(row["content_json"])
    verification = dict(profile.get("verification") or {}, sandbox=mode)
    commands = [dict(c) for c in verification.get("commands") or []]
    # T-201: commands of the handoff's module, so the approval freezes them (a command without
    # a repository is outside a handoff's scope and was only ever an over-count).
    commands.append({"name": network_name, "command": ["python", "-c", "pass"], "network": True, "repository": "backend"})
    verification["commands"] = commands + [dict({"repository": "backend"}, **row) for row in extra]
    repo.revise_profile("P1", dict(profile, verification=verification), version)


@pytest.mark.parametrize(
    ("mode", "tool", "warned"),
    [("require", None, True), ("prefer", None, False), ("prefer", "sandbox-exec", False), ("off", None, True)],
)
def test_console_plan_preview_says_what_isolation_this_computer_gives(monkeypatch, workspace, mode, tool, warned):  # noqa: F811
    monkeypatch.setattr(gate_sandbox, "available", lambda **k: (tool, "" if tool else "시험용 이유"))
    _isolation(workspace, mode)
    _first, result = prepared(workspace)
    console = AgentConsole(workspace[0])
    value = console.preview({"operation": "plan.approve", "fields": {"plan_id": result["plan_id"]}, "options": {}})
    line = [note for note in value["notes"] if note.startswith("검증 격리:")]
    assert len(line) == 1 and "네트워크 허용 명령: e2e" in line[0]
    assert ("sandbox_warning" in value) is warned
    if mode == "require":
        assert "'필수'" in value["sandbox_warning"] and "시험용 이유" in value["sandbox_warning"]
    if mode == "prefer" and not tool:
        assert "격리 없이 실행됩니다(시험용 이유)" in line[0]
    other = console.preview({"operation": "preset.list", "fields": {}, "options": {}})
    assert "sandbox_warning" not in other and not any(n.startswith("검증 격리:") for n in other.get("notes", []))


def test_console_plan_preview_names_the_approved_local_ports(monkeypatch, workspace):  # noqa: F811
    """T-199: the ports a command may reach are seen where the task is approved (risky ones warned)."""
    monkeypatch.setattr(gate_sandbox, "available", lambda **k: ("sandbox-exec", ""))
    _isolation(workspace, "prefer", extra=[{"name": "db", "command": ["python", "-c", "pass"], "local_ports": [5432, 5037]}])
    _first, result = prepared(workspace)
    value = AgentConsole(workspace[0]).preview({"operation": "plan.approve", "fields": {"plan_id": result["plan_id"]}, "options": {}})
    (line,) = [note for note in value["notes"] if note.startswith("검증 격리:")]
    assert "로컬 포트 허용 명령: db(5037·5432)(macOS, 격리 밖 서버에 접속" in line
    assert "5037: adb" in value["sandbox_warning"]


def test_console_names_are_masked_and_a_failing_check_never_blocks_the_preview(monkeypatch, workspace):  # noqa: F811
    monkeypatch.setattr(gate_sandbox, "available", lambda **k: (None, "시험용 이유"))
    _isolation(workspace, "require", network_name="deploy-sandbox-secret-31")
    _first, result = prepared(workspace)
    console = AgentConsole(workspace[0])
    console.secrets = ("deploy-sandbox-secret-31",)
    value = console.preview({"operation": "plan.approve", "fields": {"plan_id": result["plan_id"]}, "options": {}})
    assert "deploy-sandbox-secret-31" not in json.dumps(value, ensure_ascii=False)
    monkeypatch.setattr(gate_sandbox, "available", lambda **k: (_ for _ in ()).throw(OSError("probe broke")))
    quiet = console.preview({"operation": "plan.approve", "fields": {"plan_id": result["plan_id"]}, "options": {}})
    # T-201 G9: the three items stay; only this computer's part is unknown, and nothing is asserted.
    (line,) = [n for n in quiet["notes"] if n.startswith("검증 격리:")]
    assert "이 컴퓨터: 확인하지 못함" in line and "네트워크 허용 명령:" in line
    assert quiet["sandbox_warning"] == sandbox_approval.REQUIRED_UNKNOWN and "probe broke" not in json.dumps(quiet)


@pytest.mark.parametrize("override", [{"verification": {"sandbox": "off"}}, {"verification": {"sandbox": "loose"}}])
def test_an_override_that_touches_isolation_is_refused_before_any_line(workspace, override):  # noqa: F811
    """The approval refuses it; the confirmation says so instead of previewing a forged mode (T-201)."""
    quick = {"project_id": "P1", "definition": {"config_override": override}}
    with pytest.raises(DomainError):
        approval_isolation.basis(workspace[1].db, workspace[0], quick=quick, read_only=True)


def test_console_quick_preview_has_the_isolation_line(tmp_path, monkeypatch):
    from test_budget_pause import runtime_with

    monkeypatch.setattr(gate_sandbox, "available", lambda **k: (None, "시험용 이유"))
    runtime = runtime_with(tmp_path, None)
    row = runtime.store.db.rows("SELECT content_json FROM project_profile_versions ORDER BY version DESC LIMIT 1")[0]
    profile = json.loads(row["content_json"])
    profile["verification"] = dict(profile.get("verification") or {}, sandbox="require")
    version = runtime.store.db.rows("SELECT version FROM projects WHERE id='P'")[0]["version"]
    runtime.store.revise_profile("P", profile, version)
    value = AgentConsole(runtime.root).preview(
        {"operation": "task.quick", "fields": {"module": "source", "title": "버튼 오류", "source": "반응 없음"}, "options": {}}
    )
    assert "'필수'" in value["sandbox_warning"]
    assert any(note.startswith("검증 격리: 필수 · 이 컴퓨터: 격리 실행을 쓸 수 없습니다") for note in value["notes"])



def test_console_preview_shows_today_s_spend_against_the_daily_cap(monkeypatch, workspace):  # noqa: F811
    """T-116: a line about the daily cap on checks that lead to AI calls, from the current settings."""
    from agent_dev.adapters import agent_console

    _first, result = prepared(workspace)
    console = AgentConsole(workspace[0])
    ask = {"operation": "plan.approve", "fields": {"plan_id": result["plan_id"]}, "options": {}}
    views = iter([{"state": "set", "cap": 10.0, "spent": 3.2, "currency": "USD", "reached": False, "unknown_calls": 1},
                  {"state": "set", "cap": 10.0, "spent": 10.4, "currency": "USD", "reached": True},
                  {"state": "none"}])  # fmt: skip
    monkeypatch.setattr(agent_console, "today_view", lambda root: next(views))
    first = console.preview(ask)
    assert "하루 상한 $10.00, 오늘 종량제 $3.20" in first["cost_guard"] and "비용 모름 1회 제외" in first["cost_guard"]
    assert "현재 설정을 따릅니다" in first["cost_guard"] and first["cost_guard_warn"] is False
    reached = console.preview(ask)
    assert reached["cost_guard_warn"] is True and "이미 닿았습니다" in reached["cost_guard"]
    assert reached["preview_digest"] == first["preview_digest"]  # the approval does not depend on it
    assert console.preview(ask)["cost_guard"].startswith("하루 상한 없음")
    assert "cost_guard" not in console.preview({"operation": "preset.list", "fields": {}, "options": {}})

    def broken(root):
        raise ValueError("bad")

    monkeypatch.setattr(agent_console, "today_view", broken)
    shaky = console.preview(ask)
    assert shaky["cost_guard_warn"] is True and "확인하지 못했습니다" in shaky["cost_guard"]


def test_daily_cap_line_uses_the_usage_screen_amounts():
    from agent_dev.domain.daily_cap import guard_line, money

    assert money(13000, "KRW") == "₩13,000" and money(0.0123, "USD") == "$0.0123" and money(12.5, "USD") == "$12.50"
    assert money(0, "USD") == "$0.00" and money(1000.5, "KRW") == "₩1,001"  # as /usage (usage.js) shows them
    assert money(1.125, "USD") == "$1.13" and money(0.1, "USD") == "$0.10" and money(1234.567, "USD") == "$1,234.57"
    named = guard_line({"state": "set", "cap": 5, "spent": 1, "currency": "USD", "reached": False, "project_id": "Q"})
    assert "기준 프로젝트 Q" in named["text"]  # several projects: the smallest cap's project is named
    line = guard_line({"state": "set", "cap": 13000, "spent": 4200, "currency": "KRW", "reached": False,
                       "unconverted_calls": 2, "unreadable_tasks": 1})  # fmt: skip
    assert "₩13,000" in line["text"] and "환산 못 한 통화 2회, 읽지 못한 작업 1개 제외" in line["text"]
    assert guard_line({"state": "unreadable"})["warn"] and guard_line(None)["warn"]


def test_skill_edits_not_committed_are_named_before_approval(tmp_path, monkeypatch, workspace):  # noqa: F811
    """T-117: the approval copies the project's skills as they are, the branch starts from the commit."""
    import os
    import subprocess

    repo = tmp_path / "repo"
    (repo / ".ai" / "skills" / "a").mkdir(parents=True)
    env = {"PATH": os.environ.get("PATH", ""), "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1"}
    run = lambda *a: subprocess.run(["git", *a], cwd=repo, env=env, check=True, capture_output=True)
    run("init", "-q")
    (repo / ".ai" / "skills" / "a" / "SKILL.md").write_text("v1", encoding="utf-8")
    run("add", "-A")
    run("-c", "user.name=t", "-c", "user.email=t@localhost", "commit", "-qm", "init")
    marker = tmp_path / "fsmonitor-ran"
    hook = tmp_path / "monitor.sh"
    hook.write_text(f"#!/bin/sh\ntouch {marker}\n", encoding="utf-8")
    hook.chmod(0o755)
    run("config", "core.fsmonitor", str(hook))  # a repository's own command: never run by DevRoster
    assert approval_prices.skills_preview(repo) == ""  # nothing pending
    (repo / ".ai" / "skills" / "a" / "SKILL.md").write_text("v2", encoding="utf-8")
    (repo / ".ai" / "skills" / "b").mkdir()
    (repo / ".ai" / "skills" / "b" / "SKILL.md").write_text("new", encoding="utf-8")
    line = approval_prices.skills_preview(repo)
    assert "커밋하지 않은 스킬 수정 2개" in line and "브랜치" in line
    assert not marker.exists()
    assert approval_prices.skills_preview(tmp_path / "none") == ""
    _first, result = prepared(workspace)
    console = AgentConsole(workspace[0])
    seen = []
    monkeypatch.setattr(approval_prices, "skills_preview", lambda root: seen.append(root) or "SKILL-NOTE")
    value = console.preview({"operation": "plan.approve", "fields": {"plan_id": result["plan_id"]}, "options": {}})
    assert "SKILL-NOTE" in value["notes"] and seen == [console.workspace]  # where the copies come from


def test_skill_changes_never_runs_a_repository_s_filter(tmp_path):
    """T-117: status/diff against the work folder would run a clean filter set by the repository."""
    import os
    import subprocess

    from agent_dev.adapters.skill_lock import skill_changes

    repo = tmp_path / "repo"
    (repo / ".ai" / "skills" / "a").mkdir(parents=True)
    env = {"PATH": os.environ.get("PATH", ""), "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1"}
    run = lambda *a: subprocess.run(["git", *a], cwd=repo, env=env, check=True, capture_output=True)
    run("init", "-q")
    (repo / ".gitattributes").write_text(".ai/skills/** filter=probe\n", encoding="utf-8")
    (repo / ".ai" / "skills" / "a" / "SKILL.md").write_text("v1", encoding="utf-8")
    (repo / ".ai" / "skills" / "a" / "old.md").write_text("old", encoding="utf-8")
    run("add", "-A")
    run("-c", "user.name=t", "-c", "user.email=t@localhost", "commit", "-qm", "init")
    marker = tmp_path / "filter-ran"
    probe = tmp_path / "probe.sh"
    probe.write_text(f"#!/bin/sh\ntouch {marker}\ncat\n", encoding="utf-8")
    probe.chmod(0o755)
    run("config", "filter.probe.clean", str(probe))
    run("config", "core.fsmonitor", str(probe))
    assert skill_changes(repo) == []
    (repo / ".ai" / "skills" / "a" / "SKILL.md").write_text("v2", encoding="utf-8")
    (repo / ".ai" / "skills" / "a" / "old.md").unlink()
    (repo / ".ai" / "skills" / "b 한글").mkdir()
    (repo / ".ai" / "skills" / "b 한글" / "SKILL.md").write_text("new", encoding="utf-8")
    assert sorted(skill_changes(repo)) == [".ai/skills/a/SKILL.md", ".ai/skills/a/old.md", ".ai/skills/b 한글/SKILL.md"]
    assert not marker.exists()  # neither the clean filter nor fsmonitor ran
    assert skill_changes(tmp_path / "not-a-repo") is None


@pytest.mark.skipif(not hasattr(__import__("os"), "mkfifo"), reason="POSIX FIFO")
def test_skill_changes_never_blocks_on_a_pipe_and_never_fetches(tmp_path, monkeypatch):
    import os
    import subprocess

    from agent_dev.adapters import skill_lock

    repo = tmp_path / "repo"
    (repo / ".ai" / "skills" / "a").mkdir(parents=True)
    env = {"PATH": os.environ.get("PATH", ""), "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1"}
    run = lambda *a: subprocess.run(["git", *a], cwd=repo, env=env, check=True, capture_output=True)
    run("init", "-q")
    (repo / ".ai" / "skills" / "a" / "SKILL.md").write_text("v1", encoding="utf-8")
    run("add", "-A")
    run("-c", "user.name=t", "-c", "user.email=t@localhost", "commit", "-qm", "init")
    (repo / ".ai" / "skills" / "a" / "SKILL.md").unlink()
    os.mkfifo(repo / ".ai" / "skills" / "a" / "SKILL.md")  # a pipe where a skill file was
    assert skill_lock.skill_changes(repo) == [".ai/skills/a/SKILL.md"]  # listed, never read
    seen = []
    real = subprocess.run

    def spy(*args, **kwargs):
        seen.append(kwargs.get("env") or {})
        return real(*args, **kwargs)

    monkeypatch.setattr(skill_lock.subprocess, "run", spy)
    skill_lock.skill_changes(repo)
    assert seen and all(e.get("GIT_NO_LAZY_FETCH") == "1" and e.get("GIT_ALLOW_PROTOCOL") == "" for e in seen)
    monkeypatch.setattr(skill_lock, "LIST_FILES", 0)
    assert skill_lock.skill_changes(repo) is None  # too many to read in time: cannot tell
