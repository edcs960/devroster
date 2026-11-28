"""Project environment values and OAuth tokens kept in the OS credential store (T-12, D-13)."""

import json
import time

import pytest
from test_os_vault import Memory

from agent_dev.adapters import environment, os_vault
from agent_dev.adapters.diagnostics import diagnose
from agent_dev.adapters.environment import MASK, environment_file, read_environment
from agent_dev.adapters.integration_oauth import IntegrationOAuth
from agent_dev.adapters.project_setup import ProjectSetup
from agent_dev.adapters.secrets import registered_secrets
from agent_dev.domain.errors import DomainError, ErrorCode

SECRET = "postgresql://user:fixture-비밀-value@db"


@pytest.fixture
def memory(monkeypatch):
    store = Memory()
    monkeypatch.setattr(os_vault, "vault", lambda *a, **k: store)
    monkeypatch.setattr(os_vault, "reader", lambda kind, *a: store if kind == "memory" else None)
    os_vault.forget_cache()
    yield store
    os_vault.forget_cache()


def saved(root, rows):
    value = ProjectSetup(root).read()
    value["create_directories"] = True
    value["environment"] = rows
    return ProjectSetup(root).save(value)


def stored(root):
    return json.loads(environment_file(root).read_text(encoding="utf-8"))


def test_each_value_goes_to_the_os_store_and_the_file_keeps_only_where(tmp_path, memory):
    root = tmp_path / "project"
    saved(root, [{"key": "DATABASE_URL", "value": SECRET}, {"key": "APP_MODE", "value": "dev"}])
    content = stored(root)
    assert content["format"] == 2 and content["values"] == {}
    assert set(content["vault"]) == {"DATABASE_URL", "APP_MODE"}  # one item per value (D-13)
    assert SECRET not in environment_file(root).read_text(encoding="utf-8")
    assert read_environment(root) == {"DATABASE_URL": SECRET, "APP_MODE": "dev"}
    assert SECRET in registered_secrets(root)
    assert sorted(memory.labels) == ["DevRoster/env/APP_MODE", "DevRoster/env/DATABASE_URL"]


def test_keeping_a_masked_value_reuses_its_item_and_a_new_value_replaces_it(tmp_path, memory):
    root = tmp_path / "project"
    saved(root, [{"key": "DATABASE_URL", "value": SECRET}])
    first = stored(root)["vault"]["DATABASE_URL"]
    saved(root, [{"key": "DATABASE_URL", "value": MASK}])
    assert stored(root)["vault"]["DATABASE_URL"] == first and len(memory.items) == 1
    saved(root, [{"key": "DATABASE_URL", "value": "new-value-123456"}])
    assert read_environment(root) == {"DATABASE_URL": "new-value-123456"}
    assert len(memory.items) == 1, "the replaced value's item is forgotten"
    saved(root, [])
    assert read_environment(root) == {} and memory.items == {}


def test_an_unreadable_value_still_opens_the_screen_and_can_be_kept_or_reentered(tmp_path, memory):
    root = tmp_path / "project"
    saved(root, [{"key": "DATABASE_URL", "value": SECRET}])
    memory.locked = True
    os_vault.forget_cache()
    screen = ProjectSetup(root).read()  # Reading the screen never needs the value.
    assert screen["environment"] == [{"key": "DATABASE_URL", "value": MASK}]
    with pytest.raises(DomainError) as error:
        read_environment(root)
    assert error.value.code is ErrorCode.AUTH_REQUIRED and "DATABASE_URL" in str(error.value)
    assert read_environment(root, strict=False) == {}
    assert environment.unreadable_keys(root) == ["DATABASE_URL"]
    assert SECRET not in registered_secrets(root)  # redaction skips it instead of failing
    saved(root, [{"key": "DATABASE_URL", "value": MASK}])  # kept as stored, not revealed
    assert "DATABASE_URL" in stored(root)["vault"]
    saved(root, [{"key": "DATABASE_URL", "value": "typed-again-value"}])
    memory.locked = False
    os_vault.forget_cache()
    assert read_environment(root) == {"DATABASE_URL": "typed-again-value"}


def test_a_failed_save_puts_the_old_file_bytes_back_and_forgets_new_items(tmp_path, memory, monkeypatch):
    root = tmp_path / "project"
    saved(root, [{"key": "DATABASE_URL", "value": SECRET}])
    before = environment_file(root).read_bytes()
    items = dict(memory.items)
    from agent_dev.adapters import project_setup

    def failing(path, value):
        if path == environment_file(root):
            raise OSError("synthetic write failure")
        return original(path, value)

    original = project_setup.atomic_json
    monkeypatch.setattr(project_setup, "atomic_json", failing)
    with pytest.raises(OSError):
        saved(root, [{"key": "DATABASE_URL", "value": "replacement-value"}])
    assert environment_file(root).read_bytes() == before
    assert memory.items == items, "the item made for the failed save is gone, the old one stays"
    assert read_environment(root) == {"DATABASE_URL": SECRET}


def test_without_an_os_store_the_file_keeps_the_format_every_version_reads(tmp_path):
    root = tmp_path / "project"
    saved(root, [{"key": "DATABASE_URL", "value": SECRET}])  # tests run with DEVROSTER_VAULT=file
    assert stored(root) == {"DATABASE_URL": SECRET}


def test_a_value_the_store_refuses_stays_in_the_file(tmp_path, memory):
    root = tmp_path / "project"
    memory.refuse = True
    saved(root, [{"key": "DATABASE_URL", "value": SECRET}])
    assert stored(root) == {"DATABASE_URL": SECRET}
    memory.refuse = False
    report = environment.protect_existing(root)
    assert report == {"moved": 1, "left": 0}
    assert stored(root)["vault"] and read_environment(root) == {"DATABASE_URL": SECRET}


def test_doctor_counts_and_moves_project_values_and_tokens(tmp_path, memory):
    root = tmp_path / "project"
    memory.refuse = True
    saved(root, [{"key": "DATABASE_URL", "value": SECRET}])
    oauth = IntegrationOAuth(root)
    oauth.path("conn").parent.mkdir(parents=True, exist_ok=True)
    oauth.path("conn").write_text(
        json.dumps({"access_token": "oauth-fixture-token", "expires_at": time.time() + 600, "resource": "https://x.invalid"}),
        encoding="utf-8",
    )
    memory.refuse = False
    check = {c["check"]: c for c in diagnose(root)["checks"]}["project_credential_storage"]
    assert check["status"] == "warn" and "2개" in check["message"]
    check = {c["check"]: c for c in diagnose(root, protect_credentials=True)["checks"]}["project_credential_storage"]
    assert check["status"] == "pass" and "2개를 OS 보안 저장소로 옮겼습니다" in check["message"]
    assert "oauth-fixture-token" not in oauth.path("conn").read_text(encoding="utf-8")
    assert oauth.token("conn", "https://x.invalid") == "oauth-fixture-token"
    memory.locked = True
    os_vault.forget_cache()
    assert oauth.token("conn", "https://x.invalid") == ""  # read as not signed in
    check = {c["check"]: c for c in diagnose(root)["checks"]}["project_credential_storage"]
    assert check["status"] == "warn" and "읽지 못한" in check["message"]


def test_a_new_oauth_token_goes_to_the_os_store_and_replaces_the_old_item(tmp_path, memory, monkeypatch):
    from urllib.parse import parse_qs, urlsplit

    tokens = iter(["first-oauth-token", "second-oauth-token"])

    def request(url, **kwargs):
        if "oauth-protected-resource" in url:
            return 200, {}, {"resource": "https://resource.example/mcp", "authorization_servers": ["https://auth.example"]}
        if "oauth-authorization-server" in url:
            return 200, {}, {
                "issuer": "https://auth.example", "code_challenge_methods_supported": ["S256"],
                "authorization_endpoint": "https://auth.example/authorize", "token_endpoint": "https://auth.example/token",
            }  # fmt: skip
        return 200, {}, {"token_type": "Bearer", "access_token": next(tokens), "expires_in": 3600}

    monkeypatch.setattr("agent_dev.adapters.integration_oauth.request_remote", request)
    oauth = IntegrationOAuth(tmp_path)
    row = {"id": "docs", "endpoint": "https://resource.example/mcp", "oauth_client_id": "client", "version": 1}
    for expected in ("first-oauth-token", "second-oauth-token"):
        auth = oauth.start(row, "http://127.0.0.1:8768/api/integrations/callback")
        oauth.complete(parse_qs(urlsplit(auth["authorization_url"]).query)["state"][0], "code")
        assert expected not in oauth.path("docs").read_text(encoding="utf-8")
        assert oauth.token("docs") == expected
    assert list(memory.items.values()) == ["second-oauth-token"]


def test_a_run_only_needs_the_values_it_uses(tmp_path, memory):
    from agent_dev.adapters.environment import process_environment

    root = tmp_path / "project"
    saved(root, [{"key": "DATABASE_URL", "value": SECRET}, {"key": "OTHER_TOKEN", "value": "other-value-123"}])
    memory.items.pop(json.loads(environment_file(root).read_text(encoding="utf-8"))["vault"]["OTHER_TOKEN"]["token"])
    os_vault.forget_cache()
    assert process_environment(root, ["DATABASE_URL"])["DATABASE_URL"] == SECRET
    with pytest.raises(DomainError) as error:
        process_environment(root, ["OTHER_TOKEN"])
    assert error.value.code is ErrorCode.AUTH_REQUIRED and "OTHER_TOKEN" in str(error.value)
