"""T-24 U10: shared connections used from /integrations, locked reference targets, messenger scope."""

import json
import threading
import urllib.error
import urllib.request
from contextlib import contextmanager

import pytest
from conftest import browser_timeout
from test_reusable_workspace import workspace  # noqa: F401

from agent_dev.adapters.credential_store import CredentialStore
from agent_dev.adapters.design_references import DesignReferences
from agent_dev.adapters.shared_integrations import SharedIntegrations
from agent_dev.domain.content import digest

MARKER = "u10-hidden-marker"
DEFINITION = {
    "provider": "github",
    "name": "GitHub (team)",
    "scopes": ["repo-A", "repo-B"],
    "credential_ref": "GITHUB_TOKEN",
    "bound_arguments": {"owner": MARKER},
}


@contextmanager
def app_server(root):
    from agent_dev import app

    server = app.make_server(root, 0)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_port}"
    finally:
        server.shutdown()
        server.server_close()
        thread.join()


def call(base, path, payload=None, token="", header="X-Local-Token"):
    request = urllib.request.Request(
        base + path,
        data=None if payload is None else json.dumps(payload).encode(),
        headers={"Content-Type": "application/json", header: token},
        method="GET" if payload is None else "POST",
    )
    try:
        response = urllib.request.urlopen(request, timeout=10)
    except urllib.error.HTTPError as exc:
        response = exc
    with response:
        raw = response.read().decode("utf-8")
        return response.status, json.loads(raw), raw


@pytest.fixture
def shared(workspace, monkeypatch):  # noqa: F811
    monkeypatch.setattr("agent_dev.adapters.integrations.remote_address", lambda *a, **k: None)
    service = SharedIntegrations(workspace)
    service.register("team-github", DEFINITION, expected_version=0)
    service.register("team-github", dict(DEFINITION, scopes=["repo-A", "repo-B", "repo-C"]), expected_version=1)
    CredentialStore.save_shared("team-github", "GITHUB_TOKEN", "shared-token-" + MARKER)
    environment = {
        "format": 2,
        "values": {"PROJECT_TOKEN": "project-" + MARKER, "PLAIN_SETTING": "visible"},
        "vault": {},
        "settings": ["PLAIN_SETTING"],
    }
    (workspace / ".agent-dev/environment.json").write_text(json.dumps(environment), encoding="utf-8")
    return workspace


def test_shared_listing_shows_only_safe_fields_and_credential_names(shared):
    with app_server(shared) as base:
        status, data, raw = call(base, "/api/integrations/shared")
    assert status == 200
    assert MARKER not in raw  # no bound arguments, no secret values, no project values
    (row,) = data["connections"]
    assert row["connection_id"] == "team-github" and row["enabled"] and row["latest"] == 2
    assert [v["version"] for v in row["versions"]] == [1, 2]
    # The plan's allow-list, written out here so a wider VISIBLE_KEYS fails this test.
    allowed = {"provider", "name", "transport", "local", "scopes", "credential_ref", "operations", "version", "digest", "credential_saved"}
    for version in row["versions"]:
        assert set(version) <= allowed
        assert isinstance(version["operations"], list) and version["operations"]
        assert version["credential_ref"] == "GITHUB_TOKEN" and version["credential_saved"] is True
    assert row["versions"][0]["scopes"] == ["repo-A", "repo-B"]
    # A plain setting cannot back a credential, so it is not offered; values never appear.
    assert data["credential_keys"] == [{"name": "PROJECT_TOKEN", "readable": True}]
    assert data["local"] == {}


def test_no_excluded_field_reaches_the_listing(workspace, monkeypatch):  # noqa: F811
    import sys

    monkeypatch.setattr("agent_dev.adapters.integrations.remote_address", lambda *a, **k: None)
    service = SharedIntegrations(workspace)
    service.register(
        "remote-docs",
        {
            "provider": "custom",
            "name": "Remote docs",
            "transport": "http",
            "endpoint": "https://mcp.example.test/" + MARKER,
            "oauth_client_id": "client-" + MARKER,
            "scopes": ["docs"],
            "bound_arguments": {"space": MARKER},
            "operations": {"read": {"tool": "read", "capability": "docs.read", "fixed_arguments": {"x": MARKER}}},
        },
        expected_version=0,
    )
    service.register(
        "local-docs",
        {
            "provider": "custom",
            "name": "Local docs",
            "transport": "stdio",
            "command": [sys.executable, "-c", "pass  # " + MARKER],
            "environment_keys": ["U10_HIDDEN_MARKER"],
            "scopes": ["docs"],
            "operations": {"read": {"tool": "read", "capability": "docs.read"}},
        },
        expected_version=0,
    )
    stored = json.dumps(service.definitions())
    for value in ("https://mcp.example.test/", "client-", "fixed_arguments", "pass  #", "U10_HIDDEN_MARKER"):
        assert value in stored  # every excluded field really holds a marker
    with app_server(workspace) as base:
        status, data, raw = call(base, "/api/integrations/shared")
    assert status == 200 and len(data["connections"]) == 2
    assert MARKER not in raw and "U10_HIDDEN_MARKER" not in raw and "fixed_arguments" not in raw and "endpoint" not in raw and "command" not in raw


def test_unclassified_environment_offers_every_name(shared):
    (shared / ".agent-dev/environment.json").write_text(json.dumps({"A_KEY": "a", "B_KEY": "b"}), encoding="utf-8")
    with app_server(shared) as base:
        _, data, _ = call(base, "/api/integrations/shared")
    assert [key["name"] for key in data["credential_keys"]] == ["A_KEY", "B_KEY"]


def test_bind_from_integrations_pins_version_and_follows_bind_rules(shared, tmp_path):
    other = tmp_path / "elsewhere"
    other.mkdir()
    with app_server(shared) as base:
        _, boot, _ = call(base, "/api/integrations/bootstrap")
        token = boot["token"]
        _, data, _ = call(base, "/api/integrations/shared")
        operation = data["connections"][0]["versions"][0]["operations"][0]
        payload = {
            "local_id": "github",
            "connection_id": "team-github",
            "version": 1,
            "scopes": ["repo-A"],
            "operations": [operation],
            "expected_version": 0,
            "credential_ref": "PROJECT_TOKEN",
            "root": str(other),  # ignored: the server binds its own workspace only
        }
        assert call(base, "/api/integrations/shared-bind", payload)[0] == 403
        assert call(base, "/api/integrations/shared-bind", payload, "wrong")[0] == 403
        # Only what the shared definition allows, never a plain setting as the credential.
        for bad in ({"scopes": ["repo-Z"]}, {"operations": ["not-a-tool"]}, {"credential_ref": "PLAIN_SETTING"}):
            status, refused, _ = call(base, "/api/integrations/shared-bind", dict(payload, **bad), token)
            assert status == 400, (bad, refused)
        status, row, _ = call(base, "/api/integrations/shared-bind", payload, token)
        assert status == 200, row
        assert row["shared"]["version"] == 1 and row["scopes"] == ["repo-A"]
        # The same project row cannot be replaced from an older view of it.
        status, _, _ = call(base, "/api/integrations/shared-bind", dict(payload, version=2), token)
        assert status == 409
        _, data, _ = call(base, "/api/integrations/shared")
        local = data["local"]["github"]
        assert local["shared"] == {"connection_id": "team-github", "version": 1}
        status, row, _ = call(
            base, "/api/integrations/shared-bind", dict(payload, version=2, expected_version=local["version"]), token
        )
        assert status == 200 and row["shared"]["version"] == 2
        _, boot, _ = call(base, "/api/integrations/bootstrap")
        (card,) = [r for r in boot["connections"] if r["id"] == "github"]
        assert card["shared_state"] is None
        # Disabling the shared connection blocks the card at once and refuses new bindings,
        # while its versions stay listed.
        definitions = SharedIntegrations(shared).definitions()
        SharedIntegrations(shared).disable("team-github", definitions[0]["state_revision"])
        _, boot, _ = call(base, "/api/integrations/bootstrap")
        (card,) = [r for r in boot["connections"] if r["id"] == "github"]
        assert card["shared_state"] == "SHARED_CONNECTION_DISABLED"
        _, data, _ = call(base, "/api/integrations/shared")
        assert data["connections"][0]["enabled"] is False and len(data["connections"][0]["versions"]) == 2
        status, _, _ = call(
            base, "/api/integrations/shared-bind", dict(payload, local_id="github2", expected_version=0), token
        )
        assert status == 400
    assert not (other / ".agent-dev").exists()


def test_new_shared_version_keeps_the_rest_of_the_definition(shared):
    # /settings registers a new version from the whole current definition plus edited fields.
    service = SharedIntegrations(shared)
    current = next(r for r in service.definitions() if r["connection_id"] == "team-github")
    edited = dict(current["definition"], scopes=["repo-A"], credential_ref="OTHER_TOKEN")
    with app_server(shared) as base:
        _, settings, _ = call(base, "/api/settings/global")
        status, row, _ = call(
            base,
            "/api/settings/connections",
            {"connection_id": "team-github", "config": edited, "expected_version": current["version"]},
            settings["token"],
            header="X-Setup-Token",
        )
    assert status == 200, row
    assert row["version"] == 3
    for key, value in current["definition"].items():
        if key not in {"scopes", "credential_ref"}:
            assert row["definition"][key] == value, key
    assert row["definition"]["bound_arguments"] == {"owner": MARKER}


class FakeReader:
    def __init__(self, root):
        self.root = root

    def show(self, key):
        return {"provider": "stitch"}

    def call(self, connection_id, operation, arguments, *, scope):
        return {"content": {"html": "<p>screen</p>"}, "digest": digest("source"), "fetched_at": 0, "truncated": False}


def test_reference_targets_are_locked_and_conflicts_are_409(workspace):  # noqa: F811
    reference = DesignReferences(workspace, integrations=FakeReader(workspace)).inspect(
        "stitch", {"project_id": "p1", "screen_id": "s1"}
    )
    with app_server(workspace) as base:
        _, boot, _ = call(base, "/api/design-references/bootstrap")
        token = boot["token"]
        profile = boot["profile"]
        assert profile["project_id"] == "EXAMPLE" and type(profile["project_version"]) is int
        assert profile["design_references"] == []
        _, studio, _ = call(base, "/api/studio/bootstrap")
        _, item, _ = call(
            base, "/api/studio/create", {"title": "Plan", "brief": "Brief"}, studio["token"], header="X-Studio-Token"
        )
        project_id = item["project"]["id"]
        status, target, _ = call(base, "/api/design-references/attach-target?project_id=" + project_id)
        assert status == 200 and target["references"] == [] and target["title"] == "Plan"
        assert call(base, "/api/design-references/attach-target?project_id=STUDIO-missing")[0] == 404
        payload = {"project_id": project_id, "version": target["version"], "ids": [reference["id"]]}
        status, _, _ = call(base, "/api/design-references/attach", payload, token)
        assert status == 200
        status, after, _ = call(base, "/api/design-references/attach-target?project_id=" + project_id)
        assert after["references"] == [reference["id"]] and after["version"] > target["version"]
        # The version the page showed is now old: the attach is a conflict, not an input error.
        status, refused, _ = call(base, "/api/design-references/attach", payload, token)
        assert status == 409, refused
        status, _, _ = call(
            base,
            "/api/design-references/apply-profile",
            {"ids": [reference["id"]], "expected_version": profile["project_version"]},
            token,
        )
        assert status == 200
        _, boot, _ = call(base, "/api/design-references/bootstrap")
        assert boot["profile"]["design_references"] == [reference["id"]]
        assert boot["profile"]["project_version"] > profile["project_version"]
        status, _, _ = call(
            base,
            "/api/design-references/apply-profile",
            {"ids": [], "expected_version": profile["project_version"]},
            token,
        )
        assert status == 409


def test_messenger_page_names_the_project_its_settings_belong_to(workspace):  # noqa: F811
    with app_server(workspace) as base:
        status, boot, _ = call(base, "/api/messengers/bootstrap")
    assert status == 200
    assert boot["project"]["name"] == "Example" and boot["project"]["root"] == str(workspace)
    assert "enabled" in boot["settings"]  # no new settings key (D-28 F)


def test_stdio_shared_binding_waits_for_launch_confirmation(workspace):  # noqa: F811
    import sys

    from agent_dev.adapters.integrations import Integrations

    started = []

    class Client:
        def __init__(self, *args, **kwargs):
            started.append(args)

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

        def tools(self):
            return []

    service = SharedIntegrations(workspace)
    service.register(
        "local-docs",
        {
            "provider": "custom",
            "name": "Local docs",
            "transport": "stdio",
            "command": [sys.executable, "-c", "pass"],
            "scopes": ["docs"],
            "operations": {"read": {"tool": "read", "capability": "docs.read"}},
        },
        expected_version=0,
    )
    with app_server(workspace) as base:
        _, boot, _ = call(base, "/api/integrations/bootstrap")
        payload = {
            "local_id": "docs",
            "connection_id": "local-docs",
            "version": 1,
            "scopes": ["docs"],
            "operations": ["read"],
            "expected_version": 0,
        }
        status, row, _ = call(base, "/api/integrations/shared-bind", payload, boot["token"])
        assert status == 200, row
        _, boot, _ = call(base, "/api/integrations/bootstrap")
        (card,) = [r for r in boot["connections"] if r["id"] == "docs"]
        assert card["launch_approved"] is False  # the page shows "실행 확인" first
    app = Integrations(workspace, client_factory=Client)
    assert app.check("docs")["state"] == "approval_required" and started == []


def test_connections_references_browser(shared):
    import os
    import shutil
    import subprocess
    from pathlib import Path

    module = os.environ.get("AGENT_DEV_TEST_PLAYWRIGHT_MODULE")
    executable = os.environ.get("AGENT_DEV_TEST_BROWSER_EXECUTABLE")
    if not module or not executable or not shutil.which("node"):
        pytest.skip("Opt in with installed Playwright and browser; no installation.")
    DesignReferences(shared, integrations=FakeReader(shared)).inspect("stitch", {"project_id": "p1", "screen_id": "s1"})
    with app_server(shared) as base:
        result = subprocess.run(
            ["node", str(Path(__file__).with_name("connections_references_browser.cjs")), base, module, executable],
            capture_output=True,
            check=False,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=browser_timeout(),
        )
    assert result.returncode == 0, result.stdout + result.stderr
    assert result.stdout.strip().endswith("ok")
