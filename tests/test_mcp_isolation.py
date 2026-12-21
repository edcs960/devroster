"""T-125 2b: every shared stdio connection runs isolated by default; a container or Windows runs
as before and says why; what an attempt ran with is kept on the check result and the read events,
failures included; the confirmation's preview has no side effect."""

import os
import sys
import typing
from types import SimpleNamespace

import pytest
from screen_port_checks import refuses_screens

from agent_dev.adapters import gate_sandbox, mcp_isolation
from agent_dev.adapters.integrations import Integrations
from agent_dev.domain import launch_policy
from agent_dev.domain.errors import DomainError, ErrorCode


def test_a_container_is_told_by_its_program_never_by_its_arguments():
    assert launch_policy.is_container(["docker", "mcp", "gateway", "run"])
    assert launch_policy.is_container(["/usr/local/bin/srv"], "/opt/podman/bin/podman")
    assert not launch_policy.is_container(["node", "server.js", "--image", "docker"])
    assert not launch_policy.is_container([])


def test_isolation_is_required_only_when_the_project_requires_it():
    assert mcp_isolation.mode({"verification": {"sandbox": "require"}}) == "require"
    for profile in (None, {}, {"verification": {"sandbox": "off"}}, {"verification": "bad"}):
        assert mcp_isolation.mode(profile) == "prefer"  # off never turns an MCP server's isolation off


def _locations(tmp_path):
    config = tmp_path / "src" / ".agent-dev"
    config.mkdir(parents=True, exist_ok=True)
    return SimpleNamespace(environment_file=config / "environment.json", oauth_dir=config / "oauth",
                           config_root=config, worktree_root=config / "runtime" / "worktrees",
                           state_db=config / "state.db")  # fmt: skip


@pytest.mark.skipif(os.name == "nt", reason="Windows runs it as before")
def test_a_connection_gets_its_own_cache_only_spec_and_making_it_writes_nothing(tmp_path, monkeypatch):
    monkeypatch.setenv("DEVROSTER_SANDBOX_CACHE", str(tmp_path / "cache-root"))
    row = {"id": "local", "command": [sys.executable, "server.py"]}
    spec, fixed = mcp_isolation.decide(row, sys.executable, locations=_locations(tmp_path), profile=None, timeout=30)
    assert fixed is None and spec.kind == "mcp" and spec.cache_only and spec.mode == "prefer"
    assert spec.cache_record and not spec.network
    assert not os.path.exists(spec.cache) and not os.path.exists(spec.cache_record)
    other, _ = mcp_isolation.decide(dict(row, id="other"), sys.executable, locations=_locations(tmp_path),
                                    profile={"verification": {"sandbox": "require"}}, timeout=30)  # fmt: skip
    assert other.cache != spec.cache and other.mode == "require"
    online, _ = mcp_isolation.decide(dict(row, network=True), sys.executable, locations=_locations(tmp_path),
                                     profile=None, timeout=30)  # fmt: skip
    assert online.network
    for made in (spec, online):  # T-182 D24
        refuses_screens(made)


def test_a_container_or_an_unsettled_workspace_runs_as_before_and_says_why(tmp_path):
    spec, fixed = mcp_isolation.decide({"id": "c", "command": ["docker", "mcp", "gateway", "run"]}, "",
                                       locations=_locations(tmp_path), profile=None, timeout=30)  # fmt: skip
    assert spec is None and fixed["state"] == "unavailable" and "컨테이너" in fixed["reason"]
    if os.name == "nt":
        return
    spec, fixed = mcp_isolation.decide({"id": "x", "command": ["srv"]}, "", locations=None, profile=None, timeout=30)
    assert spec is None and fixed["reason"] == mcp_isolation.UNSETTLED
    with pytest.raises(gate_sandbox.SandboxUnavailable):  # required: nothing runs
        mcp_isolation.decide({"id": "x", "command": ["srv"]}, "", locations=None,
                             profile={"verification": {"sandbox": "require"}}, timeout=30)  # fmt: skip


def test_the_preview_probes_nothing(monkeypatch):
    monkeypatch.setattr(gate_sandbox, "available", lambda: pytest.fail("no probe for a preview"))
    monkeypatch.setattr(gate_sandbox, "spec_for", lambda *a, **k: pytest.fail("no spec for a preview"))
    assert mcp_isolation.preview({"command": ["docker", "run"]}, "", None)["state"] == "container"
    shown = mcp_isolation.preview({"command": ["srv"]}, "", {"verification": {"sandbox": "require"}})
    assert shown == ({"state": "none", "reason": mcp_isolation.WINDOWS} if os.name == "nt"
                     else {"state": "planned", "mode": "require", "network": False})  # fmt: skip


def test_a_summary_keeps_only_the_isolation_facts_and_a_fixed_reason():
    kept = mcp_isolation.summary({"state": "isolated", "tool": "bubblewrap", "network": False, "argv": ["x"],
                                  "cache": "/home/u/.cache", "notes": ["/home/u/tmp 안"]})  # fmt: skip
    assert kept == {"state": "isolated", "tool": "bubblewrap", "network": False}
    refused = mcp_isolation.summary({"state": "refused", "reason": "/home/u/.cache/x: 링크입니다"})
    assert refused == {"state": "refused", "reason": mcp_isolation.REASONS["refused"]}  # never the path
    container = mcp_isolation.summary({"state": "unavailable", "reason": mcp_isolation.CONTAINER})
    assert container["reason"] == mcp_isolation.CONTAINER and mcp_isolation.summary(None) is None


def test_a_legacy_layout_s_mcp_cache_is_recorded_where_a_clear_looks(tmp_path, monkeypatch):
    """Entered by the project folder or the engine folder: the same workspace key as
    worktrees.clear_sandbox_cache (Codex review of 7ad3313)."""
    from agent_dev.adapters import sandbox_env
    from agent_dev.core import paths

    root = tmp_path / "legacy"
    engine = root / "engine"
    (engine / "config").mkdir(parents=True)
    (engine / "config" / "runtime.json").write_text('{"system_name": "Legacy"}', encoding="utf-8")
    monkeypatch.setattr(paths, "AGENT_DEV_ROOT", engine)
    monkeypatch.setattr(paths, "PROJECT_ROOT", root)
    cleared = gate_sandbox.spec_maker(None, root, {}, {})(False, 0).cache
    for entry in (root, engine):
        locations = mcp_isolation.locations_of(entry)
        assert os.path.basename(cleared) == sandbox_env.cache_key(locations.config_root)


class FakeMcp:
    seen: typing.ClassVar[list] = []
    fail: typing.ClassVar[bool] = False

    def __init__(self, config, **options):
        FakeMcp.seen.append(options)
        sandbox = options.get("sandbox")
        self.isolation = options.get("isolation") or ({"state": "isolated", "tool": "test", "network": False}
                                                      if sandbox is not None else None)  # fmt: skip

    def __enter__(self):
        if FakeMcp.fail:
            raise DomainError(ErrorCode.EXTERNAL_TRANSIENT, "MCP 프로세스가 종료되었습니다.")
        return self

    def __exit__(self, *exc):
        return False

    def tools(self):
        return [{"name": "read", "inputSchema": {"type": "object"}}]

    def call(self, name, arguments):
        if FakeMcp.fail:
            raise DomainError(ErrorCode.EXTERNAL_TRANSIENT, "읽기 실패")
        return {"content": [{"type": "text", "text": "자료"}]}


def _approved(tmp_path, command):
    FakeMcp.seen, FakeMcp.fail = [], False
    app = Integrations(tmp_path, client_factory=FakeMcp)
    app.configure({"id": "local", "provider": "custom", "name": "로컬", "transport": "stdio", "command": command,
                   "scopes": ["docs"], "operations": {"read": {"tool": "read", "capability": "docs.read"}}})  # fmt: skip
    launch = app.launch("local")
    app.approve_launch("local", launch["digest"])
    return app, launch


@pytest.mark.skipif(os.name == "nt", reason="Windows runs it as before")
def test_a_check_keeps_this_attempt_s_isolation_success_or_failure(tmp_path):
    app, launch = _approved(tmp_path, [sys.executable, "-c", "pass"])
    assert launch["isolation"]["state"] == "planned"  # shown in the confirmation, not in the digest
    row = app.check("local")
    assert FakeMcp.seen[-1]["sandbox"].cache_only and FakeMcp.seen[-1]["isolation"] is None
    assert row["isolation"] == {"state": "isolated", "tool": "test", "network": False}
    FakeMcp.fail = True
    row = app.check("local")
    assert row["state"] == "error" and row["isolation"]["state"] == "isolated"  # this attempt's, not the last success's


def test_a_container_connection_runs_unisolated_and_the_result_says_so(tmp_path, monkeypatch):
    from agent_dev.adapters import launch_identity

    monkeypatch.setattr(launch_identity, "measure", lambda root, command, fresh=False: {
        "executable": "/usr/local/bin/docker", "real_path": "/usr/local/bin/docker", "content": "a" * 64,
        "scripts": [], "problem": ""})  # fmt: skip
    app, launch = _approved(tmp_path, ["docker", "mcp", "gateway", "run"])
    assert launch["isolation"]["state"] == "container"
    row = app.check("local")
    assert FakeMcp.seen[-1]["sandbox"] is None and row["isolation"]["state"] == "unavailable"
    assert "컨테이너" in row["isolation"]["reason"]


def _events(app, kind):
    import json

    db = app.store.database()
    return [json.loads(r["payload_json"]) for r in db.rows("SELECT payload_json FROM events WHERE kind=?", (kind,))]


@pytest.mark.skipif(os.name == "nt", reason="Windows runs it as before")
def test_reads_record_the_isolation_in_their_events_and_failures_too(tmp_path, monkeypatch):
    from agent_dev.adapters import secrets

    monkeypatch.setattr(secrets, "require_readable", lambda config: ())
    app, _ = _approved(tmp_path, [sys.executable, "-c", "pass"])
    assert app.check("local", operation="read", arguments={}, scope="docs")["state"] == "ready"
    read = _events(app, "IntegrationRead")[-1]
    assert read["isolation"]["state"] == "isolated" and "content" not in read
    FakeMcp.fail = True
    with pytest.raises(DomainError):
        app.call("local", "read", {}, scope="docs")
    failed = _events(app, "IntegrationReadFailed")[-1]
    assert failed["isolation"]["state"] == "isolated" and failed["code"] == ErrorCode.EXTERNAL_TRANSIENT.value


@pytest.mark.skipif(os.name == "nt", reason="Windows runs it as before")
def test_a_required_isolation_that_cannot_be_settled_is_recorded_as_refused(tmp_path, monkeypatch):
    app, _ = _approved(tmp_path, [sys.executable, "-c", "pass"])
    monkeypatch.setattr(app, "_profile", lambda: {"verification": {"sandbox": "require"}})
    monkeypatch.setattr(mcp_isolation, "locations_of", lambda config: None)
    row = app.check("local")
    assert row["state"] == "error" and row["isolation"]["state"] == "refused" and FakeMcp.seen == []


@pytest.mark.skipif(os.name == "nt", reason="Windows runs it as before")
def test_a_check_s_read_records_its_own_attempt_and_a_check_that_starts_nothing_clears_it(tmp_path, monkeypatch):
    from agent_dev.adapters import secrets

    monkeypatch.setattr(secrets, "require_readable", lambda config: ())
    app, _ = _approved(tmp_path, [sys.executable, "-c", "pass"])
    real = FakeMcp.__init__

    def second_refused(self, config, **options):
        real(self, config, **options)
        if len(FakeMcp.seen) == 2:  # the read's own start is refused
            self.isolation, self.refuse = {"state": "refused", "reason": "/x/y: 바뀜"}, True

    def enter(self):
        if getattr(self, "refuse", False):
            raise gate_sandbox.SandboxUnavailable("바뀜")
        return self

    monkeypatch.setattr(FakeMcp, "__init__", second_refused)
    monkeypatch.setattr(FakeMcp, "__enter__", enter)
    row = app.check("local", operation="read", arguments={}, scope="docs")
    assert row["state"] == "error" and row["isolation"] == {"state": "refused", "reason": mcp_isolation.REASONS["refused"]}
    monkeypatch.setattr(FakeMcp, "__init__", real)
    assert app.check("local")["isolation"]["state"] == "isolated"
    row = app.show("local")
    row["enabled"] = False
    app.store.save(row, row["version"])
    assert "isolation" not in app.check("local")  # nothing started: no earlier attempt's isolation


@pytest.mark.skipif(os.name == "nt", reason="Windows runs it as before")
def test_a_read_refused_before_its_client_exists_records_the_refusal_not_the_list_s(tmp_path, monkeypatch):
    """Codex review of c3b686d: the list started isolated, the read's required isolation is refused
    before any client exists; the result and the failure event say refused."""
    from agent_dev.adapters import secrets

    monkeypatch.setattr(secrets, "require_readable", lambda config: ())
    app, _ = _approved(tmp_path, [sys.executable, "-c", "pass"])
    monkeypatch.setattr(app, "_profile", lambda: {"verification": {"sandbox": "require"}})
    real, calls = mcp_isolation.locations_of, []

    def second_unsettled(config):
        calls.append(config)
        return real(config) if len(calls) == 1 else None

    monkeypatch.setattr(mcp_isolation, "locations_of", second_unsettled)
    row = app.check("local", operation="read", arguments={}, scope="docs")
    assert len(FakeMcp.seen) == 1 and row["state"] == "error"
    assert row["isolation"]["state"] == "refused"
    assert _events(app, "IntegrationReadFailed")[-1]["isolation"]["state"] == "refused"
