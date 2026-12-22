"""T-27 1/2 (D-21 A): each environment value is a secret or a plain setting."""

import json

import pytest
from conftest import browser_timeout
from test_os_vault import Memory

from agent_dev.adapters import environment, os_vault, secrets
from agent_dev.adapters.diagnostics import diagnose
from agent_dev.adapters.environment import environment_file, load_entries, stored_form
from agent_dev.adapters.project_setup import ProjectSetup
from agent_dev.domain.errors import DomainError, ErrorCode

SECRET = "db-password-t27-fixture"


@pytest.fixture
def memory(monkeypatch, tmp_path):
    store = Memory()
    monkeypatch.setattr(os_vault, "vault", lambda *a, **k: store)
    monkeypatch.setattr(os_vault, "reader", lambda kind, *a: store if kind == "memory" else None)
    monkeypatch.setenv("DEVROSTER_HOME", str(tmp_path / "home"))
    os_vault.forget_cache()
    secrets.forget_status()
    yield store
    os_vault.forget_cache()


def save(root, rows, classified=None):
    value = ProjectSetup(root).read()
    value["create_directories"] = True
    value["environment"] = rows
    if classified is not None:
        value["environment_classified"] = classified
    return ProjectSetup(root).save(value)


def test_old_files_are_unclassified_and_classification_round_trips(tmp_path, memory):
    root = tmp_path / "project"
    save(root, [{"key": "DB_PASSWORD", "value": SECRET}, {"key": "APP_ENV", "value": "dev"}])
    assert load_entries(root)["settings"] is None  # never classified: as before
    read = ProjectSetup(root).read()
    assert read["environment_classified"] is False and all("setting" not in row for row in read["environment"])
    save(
        root,
        [{"key": "DB_PASSWORD", "value": "••••••••", "setting": False}, {"key": "APP_ENV", "value": "••••••••", "setting": True}],
        classified=True,
    )
    assert load_entries(root)["settings"] == ["APP_ENV"]
    read = ProjectSetup(root).read()
    assert read["environment_classified"] is True
    assert {row["key"]: row["setting"] for row in read["environment"]} == {"DB_PASSWORD": False, "APP_ENV": True}
    # A save that does not say "classified" keeps the stored classification.
    rows = [{"key": row["key"], "value": row["value"]} for row in read["environment"]]
    save(root, rows)
    assert load_entries(root)["settings"] == ["APP_ENV"]


def test_settings_survive_without_os_store_and_old_readers_ignore_them(tmp_path):
    content, _created, _dropped = stored_form(
        {"values": {}, "vault": {}, "settings": None}, {"APP_ENV": "dev", "API_TOKEN": "t"}, settings=["APP_ENV"]
    )
    assert content["format"] == environment.FORMAT and content["settings"] == ["APP_ENV"]
    path = tmp_path / "environment.json"
    path.write_text(json.dumps(content), encoding="utf-8")
    loaded = load_entries(tmp_path, path)
    assert loaded["values"] == {"APP_ENV": "dev", "API_TOKEN": "t"} and loaded["settings"] == ["APP_ENV"]
    plain, _c, _d = stored_form({"values": {}, "vault": {}, "settings": None}, {"A_KEY": "v"})
    assert plain == {"A_KEY": "v"}  # never classified and no OS store: format 1 as before


@pytest.mark.parametrize(
    ("key", "value", "reason"),
    [
        ("API_TOKEN", "abc", "인증 값으로 쓰이는 이름"),
        ("DATABASE_URL", "postgres://user:pw@db/app", "계정 정보"),
        ("OPENAI_API_KEY", "sk-x", "인증 값으로 쓰이는 이름"),
    ],
)
def test_credentials_cannot_be_marked_as_settings(tmp_path, memory, key, value, reason):
    root = tmp_path / "project"
    with pytest.raises(DomainError) as error:
        save(root, [{"key": key, "value": value, "setting": True}], classified=True)
    assert reason in str(error.value)


def test_a_credential_reference_cannot_be_a_setting(tmp_path, memory):
    root = tmp_path / "project"
    value = ProjectSetup(root).read()
    value["create_directories"] = True
    runner = next(row for row in value["ai"]["runners"].values() if "credential_ref" in row)
    runner["credential_ref"] = "MY_SERVICE_HANDLE"
    value["environment"] = [{"key": "MY_SERVICE_HANDLE", "value": "x", "setting": True}]
    value["environment_classified"] = True
    with pytest.raises(DomainError) as error:
        ProjectSetup(root).save(value)
    assert "인증 값으로 쓰이는 이름" in str(error.value)


def test_masking_leaves_settings_out_once_classified(tmp_path, memory):
    root = tmp_path / "project"
    save(root, [{"key": "DB_PASSWORD", "value": SECRET}, {"key": "APP_ENV", "value": "development"}])
    assert "development" in secrets.registered_secrets(root)  # unclassified: everything, as before
    save(
        root,
        [{"key": "DB_PASSWORD", "value": "••••••••", "setting": False}, {"key": "APP_ENV", "value": "••••••••", "setting": True}],
        classified=True,
    )
    values = secrets.registered_secrets(root)
    assert SECRET in values and "development" not in values


def test_an_unreadable_setting_does_not_make_the_list_incomplete(tmp_path, memory):
    root = tmp_path / "project"
    save(
        root,
        [{"key": "DB_PASSWORD", "value": SECRET, "setting": False}, {"key": "APP_ENV", "value": "development", "setting": True}],
        classified=True,
    )
    entry = json.loads(environment_file(root).read_text(encoding="utf-8"))["vault"]["APP_ENV"]
    memory.items.pop(entry["token"])
    os_vault.forget_cache()
    assert secrets.unreadable_values(root) == []


def test_doctor_asks_to_classify_plain_looking_values(tmp_path, memory):
    root = tmp_path / "project"
    save(root, [{"key": "DB_PASSWORD", "value": SECRET}, {"key": "APP_PORT", "value": "8080"}])
    checks = {c["check"]: c for c in diagnose(root)["checks"]}
    assert checks["environment_classification"]["status"] == "warn"
    assert "APP_PORT" in checks["environment_classification"]["message"]
    assert "DB_PASSWORD" not in checks["environment_classification"]["message"]


def test_setup_screen_offers_classification_in_a_real_browser(tmp_path, memory):
    import os
    import shutil
    import subprocess
    import threading
    from pathlib import Path

    from agent_dev.ui.studio_server import make_server

    module = os.environ.get("AGENT_DEV_TEST_PLAYWRIGHT_MODULE")
    executable = os.environ.get("AGENT_DEV_TEST_BROWSER_EXECUTABLE")
    if not module or not executable or not shutil.which("node"):
        pytest.skip("Opt in to installed Playwright/browser; no installation.")
    root = tmp_path / "project"
    save(root, [{"key": "DB_PASSWORD", "value": SECRET}, {"key": "APP_PORT", "value": "8080"}])
    server = make_server(root, 0)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        result = subprocess.run(
            ["node", str(Path(__file__).with_name("env_classification_browser.cjs")), module, executable,
             f"http://127.0.0.1:{server.server_port}"],
            capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=browser_timeout(120), check=False,
        )  # fmt: skip
    finally:
        server.shutdown()
        server.server_close()
    assert result.returncode == 0, result.stdout + result.stderr


def test_keeping_a_value_deleted_elsewhere_is_a_conflict_not_a_missing_value(tmp_path, memory):
    root = tmp_path / "project"
    save(root, [{"key": "APP_PORT", "value": "8080"}])
    earlier = ProjectSetup(root).read()
    save(root, [])
    with pytest.raises(DomainError) as caught:
        ProjectSetup(root).save(earlier)
    assert caught.value.code == ErrorCode.STALE_VERSION
    current = ProjectSetup(root).read()
    current["environment"] = [{"key": "APP_PORT", "value": environment.MASK}]
    with pytest.raises(DomainError, match="실제 값을 입력"):
        ProjectSetup(root).save(current)


def test_the_first_save_of_values_asks_to_classify_in_a_real_browser(tmp_path, memory):
    import os
    import shutil
    import subprocess
    import threading
    from pathlib import Path

    from agent_dev.ui.studio_server import make_server

    module = os.environ.get("AGENT_DEV_TEST_PLAYWRIGHT_MODULE")
    executable = os.environ.get("AGENT_DEV_TEST_BROWSER_EXECUTABLE")
    if not module or not executable or not shutil.which("node"):
        pytest.skip("Opt in to installed Playwright/browser; no installation.")
    never, saved, old = tmp_path / "never", tmp_path / "saved", tmp_path / "old"
    never.mkdir()
    save(saved, [])
    save(old, [{"key": "APP_HOST", "value": "example.test"}, {"key": "APP_PORT", "value": "8080"},
               {"key": "BLANK_ADDRESS", "value": ""}, {"key": "CACHE_ADDRESS", "value": "cache-zero"},
               {"key": "CLEARED_ADDRESS", "value": "cleared-zero"}, {"key": "GONE_ADDRESS", "value": "gone-zero"}])  # fmt: skip
    servers = [make_server(root, 0) for root in (never, saved, old)]
    for server in servers:
        threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        result = subprocess.run(
            ["node", str(Path(__file__).with_name("env_first_save_browser.cjs")), module, executable,
             *(f"http://127.0.0.1:{server.server_port}" for server in servers)],
            capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=browser_timeout(120), check=False,
        )  # fmt: skip
    finally:
        for server in servers:
            server.shutdown()
            server.server_close()
    assert result.returncode == 0, result.stdout + result.stderr
    assert environment.read_environment(old) == {
        "APP_HOST": "example.test", "APP_PORT": "8080", "BLANK_ADDRESS": "filled-there",
        "CACHE_ADDRESS": "cache-two", "CLEARED_ADDRESS": "", "NEW_ADDRESS": "new-one",
    }  # fmt: skip


# --- the terminal setup (T-212) -----------------------------------------------------------


def terminal(root, monkeypatch, answers, values):
    """Runs the wizard; ``answers`` by a part of the question, in order, Enter for the rest."""
    from agent_dev.adapters import setup_cli

    asked = []

    def reply(prompt):
        asked.append(prompt)
        for part, replies in answers.items():
            if part in prompt and replies:
                return replies.pop(0)
        return "n" if "로그인 상태" in prompt else ""

    monkeypatch.setattr(setup_cli.sys.stdin, "isatty", lambda: True, raising=False)
    monkeypatch.setattr("builtins.input", reply)
    monkeypatch.setattr(setup_cli.getpass, "getpass", lambda prompt: values.pop(0))
    setup_cli.wizard(root)
    return [prompt for prompt in asked if "일반 설정으로 둘" in prompt]


def test_the_terminal_classifies_the_first_values(tmp_path, memory, monkeypatch, capsys):
    root = tmp_path / "project"
    save(root, [])
    asked = terminal(root, monkeypatch, {
        "환경변수 이름": ["APP_PORT", "DB_PASSWORD", "CACHE_ADDRESS"],
        "일반 설정으로 둘": ["APP_PROT", "DB_PASSWORD", "APP_PORT"],
    }, ["8080", SECRET, "cache-one"])  # fmt: skip
    assert len(asked) == 3  # a name not entered and a name of a credential are asked again
    assert load_entries(root)["settings"] == ["APP_PORT"]
    said = capsys.readouterr().out
    assert "APP_PROT" in said and "DB_PASSWORD" in said and SECRET not in said


def test_names_without_a_value_are_not_first_values(tmp_path, memory, monkeypatch):
    """Names copied by --from --copy hold no value: nothing to protect, and the first one is asked about."""
    root = tmp_path / "project"
    save(root, [{"key": "CACHE_ADDRESS", "value": ""}])
    assert load_entries(root)["vault"] == {} and memory.items == {}
    assert [row["value"] for row in ProjectSetup(root).read()["environment"]] == [""]
    asked = terminal(root, monkeypatch, {"환경변수 이름": ["CACHE_ADDRESS"]}, ["cache-one"])
    assert len(asked) == 1 and load_entries(root)["settings"] == []


def test_the_terminal_leaves_a_stored_project_as_it_was(tmp_path, memory, monkeypatch):
    root = tmp_path / "project"
    save(root, [{"key": "APP_PORT", "value": "8080"}])
    assert terminal(root, monkeypatch, {"환경변수 이름": ["CACHE_ADDRESS"]}, ["cache-one"]) == []
    assert load_entries(root)["settings"] is None


# --- Codex review -------------------------------------------------------------------------


def classified(root):
    save(root, [{"key": "APP_HOST", "value": "example.test", "setting": True}], classified=True)
    assert load_entries(root)["settings"] == ["APP_HOST"]


def test_an_older_client_cannot_put_credentials_into_a_setting(tmp_path, memory):
    root = tmp_path / "project"
    classified(root)
    with pytest.raises(DomainError) as error:
        save(root, [{"key": "APP_HOST", "value": "https://user:password@example.test"}])  # no flags
    assert "계정 정보" in str(error.value)


@pytest.mark.parametrize("url", ["https://ghp_fixture@github.com/org/repo", "postgres://:password@db/app"])
def test_any_url_userinfo_is_refused(tmp_path, memory, url):
    with pytest.raises(DomainError):
        save(tmp_path / "project", [{"key": "REPO_HOST", "value": url, "setting": True}], classified=True)


def test_integration_credentials_and_settings_exclude_each_other(tmp_path, memory, monkeypatch):
    from agent_dev.adapters.integrations import Integrations

    monkeypatch.setattr("agent_dev.adapters.integrations.remote_address", lambda *a, **k: None)
    root = tmp_path / "project"
    save(root, [{"key": "DOC_HANDLE", "value": "abc"}])
    app = Integrations(root)
    app.configure({"id": "docs", "provider": "figma", "scopes": ["AbC"], "transport": "api", "credential_ref": "DOC_HANDLE"})
    with pytest.raises(DomainError) as error:
        save(root, [{"key": "DOC_HANDLE", "value": "••••••••", "setting": True}], classified=True)
    assert "인증 값으로 쓰이는 이름" in str(error.value)
    save(root, [{"key": "DOC_HANDLE", "value": "••••••••", "setting": False}, {"key": "OTHER_ENV", "value": "x", "setting": True}], classified=True)
    with pytest.raises(DomainError) as error:
        app.configure({"id": "docs2", "provider": "figma", "scopes": ["AbC"], "transport": "api", "credential_ref": "OTHER_ENV"})
    assert "연결 인증에 쓸 수 없습니다" in str(error.value)


def test_flags_without_the_confirmation_do_not_classify(tmp_path, memory):
    root = tmp_path / "project"
    save(root, [{"key": "APP_ENV", "value": "dev", "setting": True}], classified=False)
    assert load_entries(root)["settings"] is None


@pytest.mark.parametrize(
    "url", ["https://user:my password@example.test", "https://user:pa\tss@example.test", "//user:password@example.test"]
)
def test_url_userinfo_with_spaces_or_without_scheme_is_refused(tmp_path, memory, url):
    with pytest.raises(DomainError):
        save(tmp_path / "project", [{"key": "SERVICE_HOST", "value": url, "setting": True}], classified=True)


def test_kept_preview_service_refs_count_as_credentials(tmp_path, memory, monkeypatch):
    from agent_dev.adapters import project_setup

    root = tmp_path / "project"
    save(root, [{"key": "DOC_HANDLE", "value": "abc"}])
    monkeypatch.setattr(
        project_setup.ProjectSetup, "current_profile",
        lambda self: (None, None, {"preview_services": [{"env_refs": ["DOC_HANDLE"]}]}),
    )  # fmt: skip
    keys = project_setup.credential_keys({}, None, {"preview_services": [{"env_refs": ["DOC_HANDLE"]}]})
    assert "DOC_HANDLE" in keys


def test_shared_binding_refs_and_settings_exclude_each_other(tmp_path, memory, monkeypatch):
    from test_shared_integrations import DEFINITION

    from agent_dev.adapters.credential_store import CredentialStore
    from agent_dev.adapters.shared_integrations import SharedIntegrations
    from agent_dev.adapters.workspace import initialize

    monkeypatch.setattr("agent_dev.adapters.integrations.remote_address", lambda *a, **k: None)
    root = tmp_path / "project"
    initialize(root, name="Alpha", project_id="ALPHA")
    save(root, [{"key": "DOCS_HANDLE", "value": "x", "setting": True}], classified=True)
    shared = SharedIntegrations(root)
    shared.register("github-personal", DEFINITION, expected_version=0)
    CredentialStore.save_shared("github-personal", "GITHUB_TOKEN", "shared-token-123")
    with pytest.raises(DomainError) as error:
        shared.bind("", "github", "github-personal", 1, ["repo-A"], ["get_me"], expected_version=0, credential_ref="DOCS_HANDLE")
    assert "연결 인증에 쓸 수 없습니다" in str(error.value)


def test_a_save_raced_by_a_connection_is_rechecked_under_the_lock(tmp_path, memory, monkeypatch):
    from agent_dev.adapters import project_setup
    from agent_dev.adapters.integrations import Integrations

    monkeypatch.setattr("agent_dev.adapters.integrations.remote_address", lambda *a, **k: None)
    root = tmp_path / "project"
    save(root, [{"key": "DOC_HANDLE", "value": "abc"}])
    Integrations(root).configure(
        {"id": "docs", "provider": "figma", "scopes": ["AbC"], "transport": "api", "credential_ref": "DOC_HANDLE"}
    )
    # As if the connection was saved after prepare() checked (the race): skip that first check.
    monkeypatch.setattr(project_setup, "validate_settings", lambda marked, *a, **k: marked)
    with pytest.raises(DomainError) as error:
        save(root, [{"key": "DOC_HANDLE", "value": "••••••••", "setting": True}], classified=True)
    assert "연결 인증에 쓰이고 있어" in str(error.value)
    assert load_entries(root)["settings"] is None


def test_a_first_classification_waits_for_a_first_connection_on_a_new_project(tmp_path, memory, monkeypatch):
    import threading

    from agent_dev.adapters.integrations import Integrations
    from agent_dev.adapters.workspace_locator import locate

    monkeypatch.setattr("agent_dev.adapters.integrations.remote_address", lambda *a, **k: None)
    root = tmp_path / "project"
    root.mkdir()
    assert not locate(root).managed_root.exists()
    checked = environment.refuse_settings_as_credentials
    outcome = {}

    def first_save():
        try:
            save(root, [{"key": "DOC_HANDLE", "value": "abc", "setting": True}], classified=True)
            outcome["saved"] = True
        except DomainError as error:
            outcome["error"] = str(error)

    racer = threading.Thread(target=first_save)

    def check_then_race(*args):
        checked(*args)  # the connection passed its check: nothing is classified yet
        racer.start()
        racer.join(1.0)
        outcome["waited"] = racer.is_alive()

    monkeypatch.setattr(environment, "refuse_settings_as_credentials", check_then_race)
    Integrations(root).configure(
        {"id": "docs", "provider": "figma", "scopes": ["AbC"], "transport": "api", "credential_ref": "DOC_HANDLE"}
    )
    racer.join(30)
    assert outcome["waited"] is True
    assert "saved" not in outcome and "연결 인증에 쓰이고 있어" in outcome["error"]
    assert load_entries(root)["settings"] is None


def test_a_value_the_run_uses_as_a_credential_is_always_masked(monkeypatch, tmp_path):
    from agent_dev.adapters import environment as env_module
    from agent_dev.adapters.workflow_runtime import WorkflowRuntime

    calls = {}

    class Store:
        secrets = ()

        def task(self, task_id):
            return None

        def snapshot(self, task_id):
            return {"resolved": {"runners": [{"provider": "claude_cli", "config": {"credential_ref": "DOC_HANDLE"}}],
                                 "environment_keys": ["DOC_HANDLE"], "repositories": {}}}  # fmt: skip

    monkeypatch.setattr(env_module, "process_environment", lambda root, keys: {"DOC_HANDLE": "credential-value-123"})
    runtime = WorkflowRuntime.__new__(WorkflowRuntime)
    runtime.root, runtime.store = None, Store()
    runtime.project_root = tmp_path  # set by __init__ for a real runtime (checked before runners, T-30)
    with pytest.raises(StopIteration):  # stops later (no repository); the mask list is updated first
        runtime.runners("T")
    calls["secrets"] = runtime.store.secrets
    assert "credential-value-123" in calls["secrets"]


def shared_ai_key(name):
    from agent_dev.adapters.ai_providers import PROVIDERS, defaults
    from agent_dev.adapters.global_ai import GlobalAi

    values = {p: defaults(p) for p in PROVIDERS}
    values["openai_api"] = dict(values["openai_api"], credential_ref=name)
    current = GlobalAi().read()["revision"]
    GlobalAi().save({"tools": values, "order": list(PROVIDERS)}, current)


def test_a_shared_ai_tool_key_name_cannot_be_a_setting(tmp_path, memory):
    root = tmp_path / "project"
    save(root, [{"key": "DOC_HANDLE", "value": "credential-value-123"}])
    shared_ai_key("DOC_HANDLE")
    with pytest.raises(DomainError) as error:
        save(root, [{"key": "DOC_HANDLE", "value": "••••••••", "setting": True}], classified=True)
    assert "인증 값으로 쓰이는 이름" in str(error.value)


def test_a_setting_later_used_as_a_credential_is_masked_again(tmp_path, memory):
    root = tmp_path / "project"
    save(root, [{"key": "DOC_HANDLE", "value": "credential-value-123", "setting": True}], classified=True)
    assert "credential-value-123" not in secrets.registered_secrets(root)
    shared_ai_key("DOC_HANDLE")  # the shared AI screen does not know the project's classification
    assert "credential-value-123" in secrets.registered_secrets(root)


def test_settings_are_masked_when_credential_uses_cannot_be_read(tmp_path, memory, monkeypatch):
    from agent_dev.adapters import credential_refs

    root = tmp_path / "project"
    save(root, [{"key": "APP_ENV", "value": "development", "setting": True}], classified=True)
    assert "development" not in secrets.registered_secrets(root)
    monkeypatch.setattr(credential_refs, "in_use", lambda root: None)
    assert "development" in secrets.registered_secrets(root)


def stored_row(root, sql, parameters):
    import sqlite3

    from agent_dev.adapters.workspace_locator import workspace_locations

    connection = sqlite3.connect(workspace_locations(root).state_db)
    with connection:
        connection.execute(sql, parameters)
    connection.close()


def test_a_cli_profile_runner_reference_is_masked_even_as_a_setting(tmp_path, memory):
    root = tmp_path / "project"
    save(root, [{"key": "DOC_HANDLE", "value": "credential-value-123", "setting": True}], classified=True)
    assert "credential-value-123" not in secrets.registered_secrets(root)
    _project, version, profile = ProjectSetup(root).current_profile()
    profile = dict(profile, runners=[{"provider": "openai_api", "config": {"credential_ref": "DOC_HANDLE"}}])
    stored_row(
        root,
        "INSERT INTO project_profile_versions(project_id,version,digest,content_json) "
        "VALUES(?,?,?,?)",
        (_project, version + 1, "d", json.dumps(profile)),
    )
    assert "credential-value-123" in secrets.registered_secrets(root)


def test_a_reference_kept_only_in_an_approved_snapshot_is_masked(tmp_path, memory):
    root = tmp_path / "project"
    save(root, [{"key": "DOC_HANDLE", "value": "credential-value-123", "setting": True}], classified=True)
    resolved = {"preview_services": [{"env_refs": ["DOC_HANDLE"]}], "runners": []}
    stored_row(
        root,
        "INSERT INTO input_snapshots(id,task_id,digest,resolved_json,created_at) VALUES('S',NULL,'d',?,0)",
        (json.dumps(resolved),),
    )
    assert "credential-value-123" in secrets.registered_secrets(root)


def test_a_running_studio_job_keeps_masking_the_credential_it_resolved(tmp_path, monkeypatch):
    from agent_dev.adapters import studio_generation
    from agent_dev.adapters.studio_store import StudioStore
    from agent_dev.domain import usage_record as record

    store = StudioStore(tmp_path / "studio")
    with store.transaction() as db:
        db.execute("INSERT INTO projects(id,title,brief,created) VALUES('S','t','b',0)")
    jobs = studio_generation.StudioJobs.__new__(studio_generation.StudioJobs)
    jobs.studio, jobs.config_root = type("Studio", (), {"store": store})(), tmp_path
    # The shared AI tool was pointed at another name after the job resolved DOC_HANDLE, so the
    # current mask list no longer has the value the job still sends.
    monkeypatch.setattr(studio_generation, "masking_values", lambda root: ())
    config = {"credential_ref": "DOC_HANDLE", "process_env": {"DOC_HANDLE": "credential-value-123", "PATH": "/bin"}}
    detail = record.detail(record.call("openai_api", "usage", [], session="credential-value-123"))
    jobs._record_usage("J", "S", "specs", [("openai_api", "m", {"input_tokens": 1}, detail)], 1.0, None, config)
    with store.transaction() as db:
        stored = db.execute("SELECT payload FROM events WHERE kind='job.usage'").fetchone()[0]
    assert "credential-value-123" not in stored
    assert studio_generation.credential_values(config) == {"credential-value-123"}


def test_pinned_credentials_are_masked_even_when_the_current_list_cannot_be_read(tmp_path):
    from agent_dev.adapters.studio_generation import record_usage
    from agent_dev.adapters.studio_store import StudioStore

    store = StudioStore(tmp_path / "studio")
    with store.transaction() as db:
        db.execute("INSERT INTO projects(id,title,brief,created) VALUES('S','t','b',0)")
    config = {"credential_ref": "DOC_HANDLE", "process_env": {"DOC_HANDLE": "credential-value-123"}}
    # The deliverable drafts and Studio jobs both record through here with the job's config.
    record_usage(store, "J", "S", "deliverable:x", [("openai_api", "credential-value-123", {"input_tokens": 1})],
                 1.0, None, None, config)  # fmt: skip
    with store.transaction() as db:
        stored = db.execute("SELECT payload FROM events WHERE kind='job.usage'").fetchone()[0]
    assert "credential-value-123" not in stored
