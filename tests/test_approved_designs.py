"""T-28 1/3: approved designs (D-26). Fake connections only; no external service is called."""

import base64
import copy
import http.server
import json
import socket
import threading
from types import SimpleNamespace

import pytest

from agent_dev.adapters import design_assets, mcp_client
from agent_dev.adapters.design_references import DesignReferences
from agent_dev.adapters.workflow_definitions import (
    DESIGN_FIELD,
    WorkflowDefinitions,
    design_metadata,
    trusted_metadata,
)
from agent_dev.adapters.workflow_runtime import PROFILE_KEYS, WorkflowRuntime
from agent_dev.domain.content import digest
from agent_dev.domain.design_reference import (
    extract_assets,
    screen_key,
    screen_links,
    sniff,
    stable,
)
from agent_dev.domain.errors import DomainError, ErrorCode
from agent_dev.domain.workflow_graph import normalize

PNG = b"\x89PNG\r\n\x1a\n" + b"\x00" * 64
FIGMA_HOST = "figma-alpha-api.s3.us-west-2.amazonaws.com"
SIGNED = f"https://{FIGMA_HOST}/images/abc?X-Amz-Signature=secret-signature&Expires=1"
NODES = {"name": "Design", "lastModified": "t1", "version": "1", "nodes": {"1:2": {"document": {"id": "1:2", "fills": ["#112233"]}}}}


# domain ------------------------------------------------------------------------------------


def test_extract_takes_urls_and_images_out_before_storage():
    safe, found = extract_assets("figma", "get_images", {"err": None, "images": {"1:2": SIGNED, "3:4": None}})
    assert "Signature" not in json.dumps(safe) and found == [{"kind": "screenshot", "url": SIGNED, "node": "1:2"}]
    assert safe["images"]["3:4"]["reason"] == "render_failed"
    block = {"type": "image", "data": base64.b64encode(PNG).decode(), "mimeType": "image/png"}
    text = json.dumps({"screenshot": {"downloadUrl": "https://x.googleusercontent.com/a?sig=1"}, "htmlCode": {"downloadUrl": "https://x/b?sig=2"}})
    safe, found = extract_assets("stitch", "get_screen", {"content": [block, {"type": "text", "text": text}]})
    stored = json.dumps(safe)
    assert "sig=" not in stored and PNG not in stored.encode() and [f["kind"] for f in found] == ["screenshot", "screenshot", "html"]
    assert found[0]["data"] == PNG
    # Any other signed query string is cut, never kept, also inside Markdown or prose.
    assert extract_assets("figma", "get_nodes", {"a": "https://h/x?token=1"})[0] == {"a": "https://h/x"}
    markdown = {"content": [{"type": "text", "text": f"![screen]({SIGNED}) and <img src=\"{SIGNED}\">"}]}
    stored = json.dumps(extract_assets("figma", "get_design_context", markdown)[0])
    assert "Signature" not in stored and "Expires" not in stored and f"https://{FIGMA_HOST}/images/abc" in stored
    for text in ("HTTPS://host/a?token=x", "see https://host/a(1)?token=x.", "(https://h/p?sig=1)"):
        assert "token=" not in json.dumps(extract_assets("x", "y", {"t": text})[0]) and "sig=" not in json.dumps(extract_assets("x", "y", {"t": text})[0])
    # Download URLs inside JSON text keep their signature in memory (or the download fails).
    signed = {"content": [{"type": "text", "text": json.dumps({"screenshot": {"downloadUrl": SIGNED}})}]}
    safe, found = extract_assets("stitch", "get_screen", signed)
    assert found[0]["url"] == SIGNED and "Signature" not in json.dumps(safe)


def test_stable_ignores_what_changes_without_the_design():
    other = dict(NODES, lastModified="t2", version="2")
    assert stable(NODES) == stable(other)
    text = lambda v: {"content": [{"type": "text", "text": json.dumps({"version": v, "layout": "grid"})}]}
    assert stable(text("1")) == stable(text("2"))
    assert stable(NODES) != stable(dict(NODES, nodes={"1:2": {"document": {"fills": ["#000000"]}}}))


def test_screen_links_and_conflict_keys():
    links = screen_links([
        {"kind": "studio", "studio_project_id": "S1", "spec_revision": 2, "screen_id": "SCR-home"},
        {"kind": "name", "value": "  주문   목록 "},
        {"kind": "name", "value": "주문 목록"},
    ])
    assert len(links) == 2 and links[1]["value"] == "주문 목록"
    assert screen_key(links[0]) == ("studio", "S1", "SCR-home")
    assert screen_key({"kind": "name", "value": "Login"}) == screen_key({"kind": "name", "value": "login"})
    for bad in ([], [{"kind": "studio", "studio_project_id": "../x", "spec_revision": 1, "screen_id": "S"}], [{"kind": "name", "value": ""}], [{"kind": "url"}]):
        with pytest.raises(DomainError):
            screen_links(bad)


def test_only_real_images_and_utf8_html_are_kept(tmp_path):
    assert sniff(PNG) == "png" and sniff(b"\xff\xd8\xff\xe0") == "jpg" and sniff(b"RIFF0000WEBPVP8 ") == "webp"
    for data in (b"<svg xmlns='http://www.w3.org/2000/svg'><script>x()</script></svg>", b"GIF89a", b""):
        with pytest.raises(DomainError):
            design_assets.save(tmp_path, data, "screenshot")
    with pytest.raises(DomainError):
        design_assets.save(tmp_path, b"\xff\xfe", "html")
    saved = design_assets.save(tmp_path, b"<p>token secret-value</p>", "html", masks=("secret-value",))
    data, media = design_assets.read(tmp_path, saved["name"])
    assert media == "text/html" and b"secret-value" not in data
    image = design_assets.save(tmp_path, PNG, "screenshot")
    path = tmp_path / "design-assets" / image["name"]
    path.write_bytes(PNG + b"x")
    with pytest.raises(DomainError) as changed:
        design_assets.read(tmp_path, image["name"])
    assert changed.value.code == ErrorCode.POLICY_VIOLATION
    for name in ("../x.png", "a" * 64 + ".svg", "A" * 64 + ".png"):
        with pytest.raises(DomainError):
            design_assets.read(tmp_path, name)


# download ----------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "url",
    [
        f"http://{FIGMA_HOST}/a",
        "https://evil.example/a",
        f"https://user@{FIGMA_HOST}/a",
        f"https://{FIGMA_HOST}:8443/a",
        "https://other-bucket.s3.us-west-2.amazonaws.com/a",
        "https://x.googleusercontent.com/a",  # Stitch hosts stay closed until confirmed
    ],
)
def test_fetch_refuses_anything_but_exact_https_hosts(url, monkeypatch):
    monkeypatch.setattr(mcp_client, "request_bytes", lambda *a, **k: pytest.fail("no request"))
    provider = "stitch" if "google" in url else "figma"
    with pytest.raises(DomainError) as refused:
        design_assets.fetch(provider, url, "screenshot")
    assert refused.value.code == ErrorCode.POLICY_VIOLATION


def test_fetch_refuses_a_host_that_resolves_to_a_private_address(monkeypatch):
    monkeypatch.setattr(socket, "getaddrinfo", lambda *a, **k: [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("10.0.0.5", 443))])
    with pytest.raises(DomainError) as refused:
        design_assets.fetch("figma", SIGNED, "screenshot", timeout=5)
    assert refused.value.code == ErrorCode.POLICY_VIOLATION


@pytest.fixture
def local_server():
    class Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            if self.path == "/redirect":
                self.send_response(302)
                self.send_header("Location", "http://127.0.0.1:1/x")
                self.end_headers()
                return
            body = PNG * (100 if self.path == "/big" else 1)
            self.send_response(200)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *args):
            pass

    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{server.server_port}"
    server.shutdown()


def test_raw_request_reads_bytes_and_refuses_redirects_and_oversize(local_server):
    assert mcp_client.request_bytes(local_server + "/ok", local=True, max_bytes=1000) == PNG
    for path in ("/redirect", "/big"):
        with pytest.raises(DomainError):
            mcp_client.request_bytes(local_server + path, local=True, max_bytes=1000)


# approval ----------------------------------------------------------------------------------


class FakeIntegrations:
    def __init__(self, root, provider="figma", transport="api"):
        self.root, self.project = root, "P"
        self.store = SimpleNamespace(config=root)
        operations = {
            ("figma", "api"): ("get_file", "get_nodes", "get_images"),
            ("figma", "http"): ("get_metadata", "get_design_context", "get_screenshot"),
            ("stitch", "http"): ("get_project", "get_screen"),
        }[(provider, transport)]
        self.row = {"id": "design", "provider": provider, "transport": transport, "enabled": True, "state": "ready", "operations": {name: {} for name in operations}}
        self.responses = {
            "get_file": {"name": "Design"},
            "get_nodes": copy.deepcopy(NODES),
            "get_images": {"err": None, "images": {"1:2": SIGNED}},
            "get_metadata": {"content": [{"type": "text", "text": "<frame/>"}]},
            "get_design_context": {"content": [{"type": "text", "text": "layout"}]},
            "get_screenshot": {"content": [{"type": "image", "data": base64.b64encode(PNG).decode(), "mimeType": "image/png"}]},
            "get_project": {"name": "projects/p1"},
            "get_screen": {"content": [{"type": "text", "text": json.dumps({"screenshot": {"downloadUrl": "https://x.googleusercontent.com/s?sig=1"}, "width": 390})}]},
        }
        self.calls = []

    def show(self, key):
        if key != "design":
            raise DomainError(ErrorCode.INVALID_INPUT, "없는 연결")
        return self.row

    def call(self, connection_id, operation, arguments, *, scope, extract=None, limit=None):
        self.calls.append((operation, arguments, limit))
        content, found = copy.deepcopy(self.responses[operation]), []
        if extract:
            content, found = extract(content)
        bundle = {"content": content, "digest": digest(content), "fetched_at": 0, "truncated": False}
        if extract:
            bundle["extracted"] = found
        return bundle


@pytest.fixture
def setup(tmp_path, monkeypatch):
    runtime = WorkflowRuntime(tmp_path / "workflow")
    runtime.store.register_project("P", "Project", {"repositories": {"app": {"path": "."}}, "phases": [{"id": "developer"}]})

    def definitions(_config):
        return WorkflowDefinitions(runtime=runtime)

    downloads = []

    def fake_remote(url, **kwargs):
        downloads.append((url, kwargs))
        assert kwargs["max_bytes"] == 5 * 1024 * 1024
        return PNG

    monkeypatch.setattr(mcp_client, "request_bytes", fake_remote)
    monkeypatch.setattr("agent_dev.adapters.secrets.require_readable", lambda root: ())

    def make(provider="figma", transport="api", locator="https://www.figma.com/design/AbC123/X?node-id=1-2"):
        fake = FakeIntegrations(tmp_path / "workspace", provider, transport)
        service = DesignReferences(fake.root, integrations=fake)
        reference = service.inspect("design", locator)
        return service, fake, reference

    return SimpleNamespace(make=make, definitions=definitions, runtime=runtime, downloads=downloads)


def version(setup):
    return setup.runtime.store.db.rows("SELECT version FROM projects WHERE id='P'")[0]["version"]


def test_approve_freezes_structure_and_screenshot_without_signed_urls(setup):
    service, fake, reference = setup.make()
    screens = [{"kind": "name", "value": "주문 목록"}]
    result = service.approve(reference["id"], screens, "메모", version(setup), setup.definitions)
    record = service.approval(result["approval"]["id"])
    assert [c[0] for c in fake.calls[1:]] == ["get_nodes", "get_images"] and fake.calls[1][2] == 300_000
    assert setup.downloads[0][0] == SIGNED
    assert record["trust"] == "untrusted_data" and record["screens"] == screens and record["warnings"] == []
    assert [a["media_type"] for a in record["assets"]] == ["image/png"] and record["assets"][0]["source_host"] == FIGMA_HOST
    stored = (service.approvals / (record["id"] + ".json")).read_text(encoding="utf-8")
    assert "Signature" not in stored and "secret-signature" not in stored
    assert design_assets.read(service.cache, record["assets"][0]["name"])[0] == PNG
    profile = WorkflowDefinitions(runtime=setup.runtime)._profile("P")
    assert profile["approved_designs"] == [record["id"]] and "approved_designs" in PROFILE_KEYS
    listed = service.approved(setup.definitions)
    assert listed["approved"][0]["id"] == record["id"] and listed["project_version"] == version(setup)
    assert result["project_version"] == version(setup) and listed["profile_version"] == result["profile_version"]
    assert "structure" not in listed["approved"][0]  # summaries only; detail is read separately
    # The record cannot change silently.
    path = service.approvals / (record["id"] + ".json")
    path.write_text(stored.replace("메모", "변경"), encoding="utf-8")
    with pytest.raises(DomainError) as changed:
        service.approval(record["id"])
    assert changed.value.code == ErrorCode.POLICY_VIOLATION


def test_mcp_screenshot_and_stitch_without_known_host(setup):
    service, _fake, reference = setup.make(transport="http")
    record = service.approval(service.approve(reference["id"], [{"kind": "name", "value": "홈"}], "", version(setup), setup.definitions)["approval"]["id"])
    assert set(record["structure"]) == {"get_design_context", "get_screenshot"}  # granted reads only
    assert record["assets"][0]["bytes"] == len(PNG) and setup.downloads == []
    service, _fake, reference = setup.make("stitch", "http", {"project_id": "p1", "screen_id": "s1"})
    record = service.approval(service.approve(reference["id"], [{"kind": "name", "value": "설정"}], "", version(setup), setup.definitions)["approval"]["id"])
    assert record["assets"] == [] and "허용하지 않은 주소" in record["warnings"][0]["message"]
    assert "sig=" not in json.dumps(record)


def test_approval_needs_a_frame_or_screen(setup):
    service, _fake, reference = setup.make(locator="https://www.figma.com/design/AbC123/X")
    with pytest.raises(DomainError, match="node-id"):
        service.approve(reference["id"], [{"kind": "name", "value": "홈"}], "", version(setup), setup.definitions)
    service, _fake, reference = setup.make("stitch", "http", {"project_id": "p1", "screen_id": ""})
    with pytest.raises(DomainError, match="화면 ID"):
        service.approve(reference["id"], [{"kind": "name", "value": "홈"}], "", version(setup), setup.definitions)


def test_screen_conflicts_versions_and_release(setup):
    service, _fake, reference = setup.make()
    first = service.approve(reference["id"], [{"kind": "name", "value": "Home"}], "", version(setup), setup.definitions)
    with pytest.raises(DomainError, match="이미 다른 확정 디자인"):
        service.approve(reference["id"], [{"kind": "name", "value": "home"}], "", version(setup), setup.definitions)
    with pytest.raises(DomainError) as stale:
        service.approve(reference["id"], [{"kind": "name", "value": "Other"}], "", version(setup) - 1, setup.definitions)
    assert stale.value.code == ErrorCode.STALE_VERSION
    key = first["approval"]["id"]
    service.unapprove(key, version(setup), setup.definitions)
    assert WorkflowDefinitions(runtime=setup.runtime)._profile("P")["approved_designs"] == []
    assert service.approval(key)["id"] == key  # the record stays as evidence
    with pytest.raises(DomainError):
        service.unapprove(key, version(setup), setup.definitions)
    # Released screens can be approved again.
    service.approve(reference["id"], [{"kind": "name", "value": "Home"}], "", version(setup), setup.definitions)


def test_concurrent_approvals_cannot_both_take_a_screen(setup):
    service, _fake, reference = setup.make()
    expected = version(setup)
    results = []

    def run():
        try:
            results.append(service.approve(reference["id"], [{"kind": "name", "value": "Home"}], "", expected, setup.definitions))
        except DomainError as error:
            results.append(error)

    threads = [threading.Thread(target=run) for _ in range(2)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert sum(isinstance(r, dict) for r in results) == 1
    assert len(WorkflowDefinitions(runtime=setup.runtime)._profile("P")["approved_designs"]) == 1


def test_check_uses_the_approval_reads_and_the_full_content(setup):
    service, fake, reference = setup.make()
    fake.responses["get_nodes"]["nodes"]["1:2"]["document"]["padding"] = "x" * 400_000
    key = service.approve(reference["id"], [{"kind": "name", "value": "홈"}], "", version(setup), setup.definitions)["approval"]["id"]
    # A change past the delivered size is still a change (hashed before any cut).
    fake.responses["get_nodes"]["nodes"]["1:2"]["document"]["padding"] = "x" * 399_999 + "y"
    assert service.check(key)["state"] == "changed"
    # The connection losing a read the approval used cannot look like "same".
    fake.responses["get_nodes"]["nodes"]["1:2"]["document"]["padding"] = "x" * 400_000
    del fake.row["operations"]["get_nodes"]
    assert service.check(key)["state"] == "unknown"


def test_check_reports_same_changed_and_unknown(setup):
    service, fake, reference = setup.make()
    key = service.approve(reference["id"], [{"kind": "name", "value": "홈"}], "", version(setup), setup.definitions)["approval"]["id"]
    fake.responses["get_nodes"]["lastModified"] = "later"  # not a design change
    fake.responses["get_images"]["images"]["1:2"] = SIGNED.replace("secret", "other")
    assert service.check(key)["state"] == "same"
    assert "get_images" not in [c[0] for c in fake.calls[-1:]]
    fake.responses["get_nodes"]["nodes"]["1:2"]["document"]["fills"] = ["#000000"]
    assert service.check(key)["state"] == "changed"
    fake.row["state"] = "auth_required"
    result = service.check(key)
    assert result["state"] == "unknown" and result["message"]


def test_snapshot_freezes_records_and_refuses_changed_assets(setup):
    from agent_dev.adapters.snapshot_tools import approved_records

    service, fake, reference = setup.make()
    key = service.approve(reference["id"], [{"kind": "name", "value": "홈"}], "", version(setup), setup.definitions)["approval"]["id"]
    frozen = approved_records(fake.root, [key])
    assert frozen[0]["id"] == key and frozen[0]["assets"] == [service.approval(key)["assets"][0]["name"]]
    asset = service.cache / "design-assets" / frozen[0]["assets"][0]
    asset.write_bytes(PNG + b"changed")
    with pytest.raises(DomainError):
        approved_records(fake.root, [key])
    with pytest.raises(DomainError):
        approved_records(fake.root, ["not-an-id"])


def test_integrations_call_extracts_before_cache_and_event(tmp_path, monkeypatch):
    from agent_dev.adapters.integrations import Integrations

    app = Integrations(tmp_path)
    app.configure({"id": "design", "provider": "figma", "scopes": ["AbC"], "transport": "api"})
    row = app.show("design")
    row.update(enabled=True, state="ready")
    monkeypatch.setattr(app, "show", lambda key: row)
    monkeypatch.setattr(app, "_figma", lambda *a, **k: {"err": None, "images": {"1:2": SIGNED}})
    monkeypatch.setattr(app, "_credentials", lambda row: "")
    monkeypatch.setattr("agent_dev.adapters.secrets.require_readable", lambda root: ())
    bundle = app.call("design", "get_images", {"ids": ["1:2"]}, scope="AbC", extract=lambda c: extract_assets("figma", "get_images", c), limit=300_000)
    assert bundle["extracted"][0]["url"] == SIGNED
    cached = list((app.store.locations.cache_root / "integration-artifacts").rglob("*.json"))
    assert cached and all("secret-signature" not in p.read_text(encoding="utf-8") for p in cached)
    events = app.store.database().rows("SELECT payload_json FROM events WHERE kind='IntegrationRead'")
    assert events and all("secret-signature" not in e["payload_json"] for e in events)
    with pytest.raises(DomainError):
        app.call("design", "get_images", {"ids": ["1:2"]}, scope="AbC", limit=300_001)


# workflow condition --------------------------------------------------------------------------


def graph_with(field, equals):
    return {
        "schema_version": 1,
        "id": "branch",
        "name": "Branch",
        "nodes": [
            {"id": "start", "kind": "condition", "field": field, "equals": equals},
            {"id": "ui", "kind": "role", "role_id": "designer"},
            {"id": "api", "kind": "role", "role_id": "architect"},
            {"id": "merge", "kind": "merge"},
            {"id": "verify", "kind": "verification", "gate_ids": ["unit"]},
        ],
        "edges": [
            {"from": "start", "to": "ui", "when": True},
            {"from": "start", "to": "api", "when": False},
            {"from": "ui", "to": "merge"},
            {"from": "api", "to": "merge"},
            {"from": "merge", "to": "verify"},
        ],
    }


def test_design_condition_is_accepted_and_computed_by_the_server():
    normalize(graph_with(DESIGN_FIELD, "yes"))
    with pytest.raises(DomainError):
        normalize(graph_with(DESIGN_FIELD, "maybe"))
    graph = graph_with(DESIGN_FIELD, "yes")
    assert DESIGN_FIELD not in trusted_metadata({DESIGN_FIELD: "yes"})
    assert design_metadata(graph, {DESIGN_FIELD: "yes"}, {})[DESIGN_FIELD] == "no"
    assert design_metadata(graph, {}, {"approved_designs": ["a" * 64]})[DESIGN_FIELD] == "yes"
    assert design_metadata(graph, {}, {"design_references": ["b" * 64]})[DESIGN_FIELD] == "yes"
    # Graphs that do not test it keep their metadata (and snapshot digest) unchanged.
    plain = graph_with("workstream", "frontend")
    assert design_metadata(plain, {"workstream": "frontend"}, {"approved_designs": ["a" * 64]}) == {"workstream": "frontend"}



def test_condition_routes_on_the_computed_value():
    from agent_dev.domain.workflow_graph import condition

    node = {"field": DESIGN_FIELD, "equals": "yes"}
    graph = graph_with(DESIGN_FIELD, "yes")
    assert condition(node, design_metadata(graph, {}, {"approved_designs": ["a" * 64]}))
    assert not condition(node, design_metadata(graph, {DESIGN_FIELD: "yes"}, {}))


# backup ------------------------------------------------------------------------------------

from conftest import browser_timeout
from test_integrated_backup import artifacts, workspace  # noqa: F401


def approval_in(workspace):  # noqa: F811
    """An approval made from the integration read that ``artifacts`` registers."""
    integration_path, _reference = artifacts(workspace)
    integration = json.loads(integration_path.read_text(encoding="utf-8"))
    cache = workspace / ".agent-dev"
    asset = design_assets.save(cache, PNG, "screenshot")
    record = {
        "reference_id": "r" * 64,
        "connection_id": integration["connection_id"],
        "provider": "figma",
        "locator": {"file_key": "file", "node_id": "1:2"},
        "screens": [{"kind": "name", "value": "홈"}],
        "note": "",
        "source_digest": integration["digest"],
        "content_digest": digest({}),
        "structure": {"get_metadata": {"digest": integration["digest"], "content": integration["content"], "truncated": False, "structure": True}},
        "assets": [asset],
        "warnings": [],
        "approved_at": 1.0,
        "trust": "untrusted_data",
        "policy": "확정 디자인",
    }
    record["id"] = digest(record)
    path = cache / "design-approvals" / (record["id"] + ".json")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(record, ensure_ascii=False), encoding="utf-8")
    return path, cache / "design-assets" / asset["name"]


def test_backup_carries_approvals_and_assets(workspace, tmp_path):  # noqa: F811
    from agent_dev.adapters import backup

    record, asset = approval_in(workspace)
    archive = tmp_path / "bundle.zip"
    backup.create_bundle(workspace, archive)
    names = [e["path"] for e in backup.inspect_bundle(archive)["manifest"]["artifacts"]]
    assert ".agent-dev/design-approvals/" + record.name in names and ".agent-dev/design-assets/" + asset.name in names
    destination = tmp_path / "restored"
    backup.restore_bundle(archive, destination)
    for path in (record, asset):
        assert (destination / path.relative_to(workspace)).read_bytes() == path.read_bytes()


@pytest.mark.parametrize("fault", ["record", "asset", "missing", "orphan_skipped", "provenance", "oversize", "profile"])
def test_backup_refuses_changed_approvals(workspace, tmp_path, fault):  # noqa: F811
    from agent_dev.adapters import backup

    record, asset = approval_in(workspace)
    if fault == "record":
        record.write_text(record.read_text(encoding="utf-8").replace("홈", "다른"), encoding="utf-8")
    elif fault == "asset":
        asset.write_bytes(PNG + b"x")
    elif fault == "missing":
        asset.unlink()
    elif fault == "oversize":
        asset.write_bytes(PNG + b"\x00" * (5 * 1024 * 1024))
    elif fault == "profile":
        # The project still uses an approval whose record is gone.
        from agent_dev.adapters.state.sqlite.database import Database

        with Database(workspace / ".agent-dev/state.db").transaction() as sql:
            project, profile_version, content = sql.execute(
                "SELECT project_id, version, content_json FROM project_profile_versions ORDER BY version DESC LIMIT 1"
            ).fetchone()
            value = json.loads(content)
            value["approved_designs"] = ["f" * 64]
            from agent_dev.domain.content import canonical

            sql.execute("INSERT INTO project_profile_versions VALUES(?,?,?,?)", (project, profile_version + 1, digest(value), canonical(value)))
    elif fault == "provenance":
        value = json.loads(record.read_text(encoding="utf-8"))
        value["structure"]["get_metadata"]["content"] = {"title": "다름"}
        value["id"] = digest({k: v for k, v in value.items() if k != "id"})
        record.unlink()
        (record.parent / (value["id"] + ".json")).write_text(json.dumps(value), encoding="utf-8")
    else:
        # An asset no approval refers to is left out of the backup, not refused.
        design_assets.save(workspace / ".agent-dev", PNG + b"orphan", "screenshot")
        backup.create_bundle(workspace, tmp_path / "ok.zip")
        names = [e["path"] for e in backup.inspect_bundle(tmp_path / "ok.zip")["manifest"]["artifacts"]]
        assert sum("/design-assets/" in n for n in names) == 1
        return
    expected = {"record": "해시나 출처 기록이 다릅니다", "asset": r"이름\(해시\)과 다릅니다", "missing": "승인된 디자인 파일이 없습니다", "provenance": "원본 출처 기록", "oversize": "크기 한도", "profile": "프로젝트가 쓰는 승인된 디자인이 없습니다"}[fault]
    with pytest.raises(DomainError, match=expected) as refused:
        backup.create_bundle(workspace, tmp_path / "bad.zip")
    assert refused.value.code == ErrorCode.POLICY_VIOLATION


def test_restore_refuses_tampered_or_extra_assets(workspace, tmp_path):  # noqa: F811
    from test_integrated_backup import rewrite

    from agent_dev.adapters import backup

    _record, asset = approval_in(workspace)
    archive = tmp_path / "bundle.zip"
    backup.create_bundle(workspace, archive)
    name = ".agent-dev/design-assets/" + asset.name

    def tamper(manifest, files):
        files[name] = PNG + b"x"
        for entry in manifest["entries"]:
            if entry["path"] == name:
                import hashlib

                entry.update(size=len(files[name]), sha256=hashlib.sha256(files[name]).hexdigest())
        manifest["artifacts"] = [e for e in manifest["entries"] if e["path"].startswith(tuple(p for p in (".agent-dev/design-references/", ".agent-dev/integration-artifacts/", ".agent-dev/design-approvals/", ".agent-dev/design-assets/")))]

    with pytest.raises(DomainError, match=r"이름\(해시\)과 다릅니다"):
        backup.restore_bundle(rewrite(archive, tmp_path / "tampered.zip", tamper), tmp_path / "out1")
    extra = design_assets.save(tmp_path / "x", PNG + b"extra", "screenshot")
    extra_name = ".agent-dev/design-assets/" + extra["name"]

    def add_extra(manifest, files):
        import hashlib

        files[extra_name] = PNG + b"extra"
        entry = dict(next(e for e in manifest["entries"] if e["path"] == name), path=extra_name, size=len(files[extra_name]), sha256=hashlib.sha256(files[extra_name]).hexdigest())
        manifest["entries"].append(entry)
        manifest["artifacts"].append(entry)

    with pytest.raises(DomainError, match="어떤 승인도 가리키지 않는"):
        backup.restore_bundle(rewrite(archive, tmp_path / "extra.zip", add_extra), tmp_path / "out2")


# HTTP --------------------------------------------------------------------------------------


def test_http_approved_list_asset_headers_and_token(workspace):  # noqa: F811
    import http.client

    from agent_dev.ui.studio_server import make_server

    server = make_server(workspace, port=0, generator=lambda *a: {})
    threading.Thread(target=server.serve_forever, daemon=True).start()

    def get(path, headers=None, method="GET", body=None):
        conn = http.client.HTTPConnection("127.0.0.1", server.server_port, timeout=10)
        try:
            conn.request(method, path, body, {"Content-Type": "application/json", **(headers or {})})
            response = conn.getresponse()
            return response.status, dict(response.getheaders()), response.read()
        finally:
            conn.close()

    try:
        status, _headers, body = get("/api/design-references/approved")
        listed = json.loads(body)
        assert status == 200 and listed["approved"] == [] and type(listed["project_version"]) is int
        cache = DesignReferences(workspace).cache
        image = design_assets.save(cache, PNG, "screenshot")
        html = design_assets.save(cache, b"<script>alert(1)</script>", "html")
        status, headers, body = get("/api/design-references/asset?name=" + image["name"])
        assert status == 200 and body == PNG and headers["Content-Type"] == "image/png"
        assert headers["X-Content-Type-Options"] == "nosniff" and "default-src 'self'" in headers["Content-Security-Policy"]
        assert "Content-Disposition" not in headers  # shown inline (the existing response contract)
        status, headers, body = get("/api/design-references/asset?name=" + html["name"])
        assert status == 200 and headers["Content-Type"].startswith("text/plain") and headers["Content-Disposition"].startswith("attachment;")
        for name in ("../../state.db", "a" * 64 + ".svg", ""):
            assert get("/api/design-references/asset?name=" + name)[0] == 400
        payload = json.dumps({"id": "x", "screens": [], "expected_version": 1})
        assert get("/api/design-references/approve", method="POST", body=payload)[0] == 403
    finally:
        server.shutdown()
        server.studio.close()


def test_approved_designs_in_a_real_browser(workspace):  # noqa: F811
    import os
    import shutil
    import subprocess
    from pathlib import Path

    from agent_dev.ui.studio_server import make_server

    module = os.environ.get("AGENT_DEV_TEST_PLAYWRIGHT_MODULE")
    executable = os.environ.get("AGENT_DEV_TEST_BROWSER_EXECUTABLE")
    if not module or not executable or not shutil.which("node"):
        pytest.skip("Opt in to installed Playwright/browser; no installation.")
    server = make_server(workspace, port=0, generator=lambda *a: {})
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        result = subprocess.run(
            ["node", str(Path(__file__).with_name("approved_designs_browser.cjs")), module, executable,
             f"http://127.0.0.1:{server.server_port}"],
            capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=browser_timeout(180), check=False,
        )  # fmt: skip
    finally:
        server.shutdown()
        server.studio.close()
    assert result.returncode == 0, result.stdout + result.stderr
