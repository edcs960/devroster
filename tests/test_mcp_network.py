"""T-125 3: a stdio connection's network. Stored only when allowed; allowing it asks for the launch
confirmation again (an earlier confirmation, from before T-114 too, never covers it); a binding
approved before the field existed stays valid; the catalog allows it for the servers that need it."""

import os
import sys

import pytest

from agent_dev.adapters import mcp_isolation, trust_approvals
from agent_dev.adapters.integration_catalog import NEEDS_NETWORK, catalog
from agent_dev.adapters.integrations import Integrations
from agent_dev.domain.content import digest
from agent_dev.domain.errors import DomainError
from agent_dev.domain.integration_binding import binding_digest


def _app(tmp_path, **extra):
    app = Integrations(tmp_path)
    app.configure(dict({"id": "local", "provider": "custom", "name": "로컬", "transport": "stdio",
                        "command": [sys.executable, "-c", "pass"], "scopes": ["docs"],
                        "operations": {"read": {"tool": "read", "capability": "docs.read"}}}, **extra))  # fmt: skip
    return app


def test_the_network_is_stored_only_when_allowed_and_must_be_true_or_false(tmp_path):
    assert _app(tmp_path / "a", network=True).show("local")["network"] is True
    assert "network" not in _app(tmp_path / "b", network=False).show("local")
    assert "network" not in _app(tmp_path / "c").show("local")  # a custom server: off
    with pytest.raises(DomainError, match="참/거짓"):
        _app(tmp_path / "d", network="yes")
    app = Integrations(tmp_path / "e")
    app.configure({"id": "docs", "provider": "context7", "scopes": ["react"], "network": True})
    assert "network" not in app.show("docs")  # a remote connection has no isolation to open


def test_the_catalog_allows_it_for_the_servers_that_need_it():
    rows = {row["id"]: row for row in catalog()}
    assert {key for key, row in rows.items() if row.get("network")} == set(NEEDS_NETWORK)
    assert {"playwright", "dbhub", "snyk", "chrome-devtools"} == set(NEEDS_NETWORK)
    assert not rows["serena"].get("network") and not rows["graphify"].get("network")


def test_a_catalog_server_that_needs_it_is_configured_with_it_unless_turned_off(tmp_path):
    app = Integrations(tmp_path)
    app.configure({"id": "db", "provider": "dbhub", "scopes": ["main"]})
    assert app.show("db")["network"] is True
    app.configure({"id": "db2", "provider": "dbhub", "scopes": ["main"], "network": False})
    assert "network" not in app.show("db2")


def test_allowing_the_network_asks_for_the_launch_confirmation_again(tmp_path):
    app = _app(tmp_path)
    launch = app.launch("local", fresh=True)
    app.approve_launch("local", launch["digest"])
    assert app.launch("local", fresh=True)["approved"]
    row = app.show("local")
    app.configure(dict({k: row[k] for k in ("id", "provider", "name", "transport", "command", "scopes", "operations")},
                       network=True), expected_version=row["version"])  # fmt: skip
    allowed = app.launch("local", fresh=True)
    assert not allowed["approved"] and allowed["digest"] != launch["digest"]
    assert os.name == "nt" or allowed["isolation"]["network"] is True


def test_a_confirmation_from_before_t114_never_covers_an_allowed_network(tmp_path):
    app = _app(tmp_path, network=True)
    executable = os.path.abspath(sys.executable)
    old = digest({"executable": executable, "command": [sys.executable, "-c", "pass"], "environment_keys": []})
    trust_approvals.approve_command(app.store.config, "local", old, "user")  # as stored before T-114
    launch = app.launch("local", fresh=True)
    assert not launch["legacy"] and not launch["approved"]


def test_a_binding_approved_before_the_field_existed_stays_valid():
    row = {"provider": "custom", "transport": "stdio", "command": ["srv"], "scopes": ["docs"]}
    assert binding_digest(row) == binding_digest(dict(row, network=False))
    assert binding_digest(row) != binding_digest(dict(row, network=True))


@pytest.mark.skipif(os.name == "nt", reason="Windows runs it as before")
def test_an_allowed_connection_runs_with_the_network(tmp_path, monkeypatch):
    monkeypatch.setenv("DEVROSTER_SANDBOX_CACHE", str(tmp_path / "cache-root"))
    app = _app(tmp_path, network=True)
    locations = mcp_isolation.locations_of(app.store.config)
    spec, _ = mcp_isolation.decide(app.show("local"), sys.executable, locations=locations, profile=None, timeout=30)
    assert spec.network and mcp_isolation.preview(app.show("local"), sys.executable, None)["network"] is True


def _shared(tmp_path):
    from agent_dev.adapters.shared_integrations import SharedIntegrations
    from agent_dev.adapters.workspace import initialize

    root = tmp_path / "proj"
    initialize(root, name="Alpha", project_id="ALPHA")
    return root, SharedIntegrations(root)


def test_a_shared_definition_that_turned_it_off_is_bound_without_it(tmp_path):
    """Codex review of 30427e4: rebuilding a stored definition never applies the catalog default."""
    from agent_dev.adapters.integration_catalog import provider

    root, shared = _shared(tmp_path)
    operation = next(iter(provider("dbhub")["operations"]))
    shared.register("db-off", {"provider": "dbhub", "scopes": ["main"], "network": False}, expected_version=0)
    shared.register("db-on", {"provider": "dbhub", "scopes": ["main"]}, expected_version=0)  # a new one: allowed
    shared.bind("", "off", "db-off", 1, ["main"], [operation], expected_version=0)
    shared.bind("", "on", "db-on", 1, ["main"], [operation], expected_version=0)
    rows = {row["id"]: row for row in Integrations(root).list()}
    assert "network" not in rows["off"] and rows["on"]["network"] is True
    shared.register("db-on", {"provider": "dbhub", "scopes": ["main"]}, expected_version=1)  # says nothing: kept
    assert next(d for d in shared.definitions() if d["connection_id"] == "db-on")["definition"]["network"] is True


def test_export_and_import_keep_the_network_on_or_off(tmp_path):
    source = Integrations(tmp_path / "a")
    source.configure({"id": "local", "provider": "custom", "name": "로컬", "transport": "stdio",
                      "command": [sys.executable, "-c", "pass"], "scopes": ["docs"], "network": True})  # fmt: skip
    source.configure({"id": "db", "provider": "dbhub", "scopes": ["main"], "network": False})
    copied = Integrations(tmp_path / "b")
    copied.import_document(source.export())
    rows = {row["id"]: row for row in copied.list()}
    assert rows["local"]["network"] is True and "network" not in rows["db"]


def test_an_edit_that_does_not_say_keeps_what_was_allowed(tmp_path):
    app = _app(tmp_path, network=True)
    row = app.show("local")
    edited = {k: row[k] for k in ("id", "provider", "name", "transport", "command", "scopes", "operations")}
    assert app.configure(edited, expected_version=row["version"])["network"] is True


def test_the_editor_offers_the_network_and_sends_it(tmp_path):
    """T-125 4: the connection editor's checkbox (labelled, explained) is filled from the row or the
    catalog and sent with the configuration; the connection ID pattern is a valid v-flag pattern."""
    import re
    from pathlib import Path

    assets = Path(__file__).resolve().parents[1] / "agent_dev" / "ui" / "assets"
    html = (assets / "integrations.html").read_text(encoding="utf-8")
    script = (assets / "integrations.js").read_text(encoding="utf-8")
    assert 'id="network" aria-describedby="network-help"' in html and 'id="network-help"' in html
    assert "$('network').checked=row?row.network===true:item.network===true;" in script
    assert "network:$('network').checked" in script
    assert "fact('격리',isolationText(launch.isolation))" in script
    for pattern in re.findall(r'pattern="([^"]*)"', html):
        assert "_-]" not in pattern, pattern  # an unescaped - in a class is invalid with the v flag
