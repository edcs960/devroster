"""T-25 (D-20): a registered value the OS store cannot return is never silently left unmasked.

Work that sends content out or stores it refuses until the value is entered again; screens
and `devroster doctor` keep working and warn.
"""

import json
import subprocess
import sys

import pytest
from conftest import browser_timeout
from test_os_vault import Memory
from test_project_secrets_os_store import saved
from test_web_session import Served, good_cookie
from test_workflow_runtime import Runner, runtime, verified  # noqa: F401  (runtime is a fixture)

from agent_dev.adapters import check_server, os_vault, secrets
from agent_dev.adapters.credential_store import CredentialStore
from agent_dev.adapters.diagnostics import diagnose
from agent_dev.adapters.publishing import PublishAdapter
from agent_dev.domain.errors import DomainError, ErrorCode

SECRET = "postgresql://user:t25-fixture-value@db"
SHARED = "t25-shared-fixture-token-123456"


@pytest.fixture
def memory(monkeypatch, tmp_path):
    store = Memory()
    monkeypatch.setattr(os_vault, "vault", lambda *a, **k: store)
    monkeypatch.setattr(os_vault, "reader", lambda kind, *a: store if kind == "memory" else None)
    monkeypatch.setenv("DEVROSTER_HOME", str(tmp_path / "home"))
    os_vault.forget_cache()
    secrets._status_cache.clear()
    yield store
    os_vault.forget_cache()
    secrets._status_cache.clear()


def lock(memory):
    memory.locked = True
    os_vault.forget_cache()
    secrets._status_cache.clear()


def test_unreadable_project_and_shared_values_are_named_and_refused(tmp_path, memory):
    root = tmp_path / "project"
    saved(root, [{"key": "DATABASE_URL", "value": SECRET}])
    CredentialStore.save_shared("github-personal", "GITHUB_TOKEN", SHARED)
    assert secrets.unreadable_values(root) == []
    assert SECRET in secrets.strict_secrets(root) and SHARED in secrets.strict_secrets(root)
    lock(memory)
    assert secrets.unreadable_values(root) == ["DATABASE_URL", "shared:github-personal:GITHUB_TOKEN"]
    with pytest.raises(DomainError) as error:
        secrets.strict_secrets(root)
    assert error.value.code is ErrorCode.AUTH_REQUIRED
    assert "DATABASE_URL" in str(error.value) and "shared:github-personal:GITHUB_TOKEN" in str(error.value)
    assert SECRET not in str(error.value)
    # Screens keep the old behaviour (best effort) and only warn.
    assert SECRET not in secrets.registered_secrets(root)
    assert secrets.unreadable_status(root, wait=True) == ["DATABASE_URL", "shared:github-personal:GITHUB_TOKEN"]


def test_doctor_names_the_values_and_what_waits(tmp_path, memory):
    root = tmp_path / "project"
    saved(root, [{"key": "DATABASE_URL", "value": SECRET}])
    lock(memory)
    checks = {c["check"]: c for c in diagnose(root)["checks"]}
    assert checks["secret_masking"]["status"] == "warn"
    assert "DATABASE_URL" in checks["secret_masking"]["message"]


def test_app_status_carries_only_a_flag(tmp_path, memory):
    from agent_dev.ui.studio_server import make_server

    root = tmp_path / "project"
    saved(root, [{"key": "DATABASE_URL", "value": SECRET}])
    server = Served(make_server(root, 0))
    try:
        assert json.loads(server.get("/api/app/status", cookie=good_cookie(), tab=True)[2])["secrets_incomplete"] is False
        lock(memory)
        secrets.unreadable_status(root, wait=True)  # the background refresh, done here
        body = server.get("/api/app/status", cookie=good_cookie(), tab=True)[2]
        assert json.loads(body)["secrets_incomplete"] is True and "DATABASE_URL" not in body
    finally:
        server.close()


def make_unreadable(monkeypatch):
    monkeypatch.setattr(secrets, "redaction", lambda root, **_: ((), ["DATABASE_URL"]))


@pytest.fixture
def unreadable(monkeypatch):
    make_unreadable(monkeypatch)


def test_a_run_waits_and_no_ai_is_called(runtime, unreadable):  # noqa: F811
    runner = Runner()
    with pytest.raises(DomainError) as error:
        runtime.execute("T", "run-once", runner=runner)
    assert error.value.code is ErrorCode.AUTH_REQUIRED and runner.calls == 0


def test_publish_waits_but_its_preview_works(runtime, monkeypatch):  # noqa: F811
    verified(runtime)
    (runtime.root / "config/runtime.json").write_text(
        json.dumps({"orchestrator_v2": {"execute": True, "publish": True}}), encoding="utf-8"
    )
    make_unreadable(monkeypatch)
    publishing = PublishAdapter(runtime, external=lambda arguments: pytest.fail("no GitHub call"))
    assert publishing.publish("T", "source", "dry", dry_run=True)["dry_run"] is True
    with pytest.raises(DomainError) as error:
        publishing.publish("T", "source", "real")
    assert error.value.code is ErrorCode.AUTH_REQUIRED


def test_drift_check_waits(runtime, monkeypatch):  # noqa: F811
    from agent_dev.adapters import drift_check

    verified(runtime)
    make_unreadable(monkeypatch)
    with pytest.raises(DomainError) as error:
        drift_check.start(runtime.root, runtime.store.db, "T", generator=lambda *a, **k: pytest.fail("no AI"))
    assert error.value.code is ErrorCode.AUTH_REQUIRED


def test_backup_waits(runtime, unreadable, tmp_path):  # noqa: F811
    from agent_dev.adapters.backup import create_bundle

    with pytest.raises(DomainError) as error:
        create_bundle(runtime.root, tmp_path / "bundle.zip")
    assert error.value.code is ErrorCode.AUTH_REQUIRED
    assert not (tmp_path / "bundle.zip").exists()


def test_slack_gets_a_fixed_notice_instead_of_the_content(tmp_path, monkeypatch):
    from agent_dev.adapters.messenger import UNREADABLE_NOTICE, MessengerListener

    class Slack:
        def __init__(self):
            self.sent = []

        def post(self, channel, text, thread_ts=None):
            self.sent.append(text)

    listener = MessengerListener.__new__(MessengerListener)
    listener.root = tmp_path
    slack = Slack()
    monkeypatch.setattr(secrets, "redaction", lambda root: (("visible-secret-123",), []))
    listener._post(slack, {"channel_id": "C"}, "result visible-secret-123", None)
    make_unreadable(monkeypatch)
    listener._post(slack, {"channel_id": "C"}, "result visible-secret-123", None)
    assert slack.sent == ["result ****", UNREADABLE_NOTICE]


def test_check_tool_output_masks_the_values_the_check_received(monkeypatch, tmp_path):
    monkeypatch.setenv("T25_API_TOKEN", "t25-check-received-value")
    check = {
        "name": "unit",
        "command": [sys.executable, "-c", "import os; print('token=' + os.environ['T25_API_TOKEN'])"],
        "cwd": str(tmp_path),
        "environment_keys": ["T25_API_TOKEN"],
    }
    output = check_server.run_check(check)
    assert "exit code: 0" in output and "t25-check-received-value" not in output


def test_studio_generation_waits_and_no_ai_is_called(tmp_path, unreadable):
    from importlib.resources import files

    from test_studio import BRIEF

    from agent_dev.adapters.studio_generation import StudioJobs
    from agent_dev.adapters.studio_store import StudioStore
    from agent_dev.adapters.workspace import initialize
    from agent_dev.application.studio import Studio

    initialize(tmp_path)
    studio = Studio(StudioStore(tmp_path / "studio"), files("agent_dev.ui").joinpath("assets"))
    data = studio.create("메모", BRIEF)
    jobs = StudioJobs(studio, lambda *a, **k: pytest.fail("no AI call"), config_root=tmp_path)
    with pytest.raises(DomainError) as error:
        jobs.start(data["project"]["id"], data["project"]["version"], "specs")
    assert error.value.code is ErrorCode.AUTH_REQUIRED
    assert studio.store.detail(data["project"]["id"])["jobs"] == []


def test_source_capture_waits(tmp_path, unreadable, monkeypatch):
    from agent_dev.adapters.source_jobs import SourceJobs
    from agent_dev.adapters.workspace import initialize

    initialize(tmp_path)
    (tmp_path / "src").mkdir()
    monkeypatch.setattr("agent_dev.adapters.source_jobs.shutil.which", lambda _: sys.executable)
    with pytest.raises(DomainError) as error:
        SourceJobs(tmp_path).start("source")
    assert error.value.code is ErrorCode.AUTH_REQUIRED


# --- findings of the independent review --------------------------------------------------


def test_a_run_masks_with_the_list_that_passed_the_check(runtime, monkeypatch):  # noqa: F811
    monkeypatch.setattr(secrets, "redaction", lambda root: (("late-registered-value-123",), []))
    runtime.execute("T", "run-once", runner=Runner())
    assert "late-registered-value-123" in runtime.store.secrets


def test_app_status_never_reads_the_os_store_itself(tmp_path, monkeypatch):
    import time

    from agent_dev.ui.studio_server import make_server

    secrets.forget_status()
    reads = []

    def slow(root, **paths):
        if not paths:  # the server's own start-up masking, not the warning refresh
            return (), []
        reads.append(paths)
        time.sleep(2)
        return (), ["DATABASE_URL"]

    monkeypatch.setattr(secrets, "redaction", slow)
    server = Served(make_server(tmp_path / "project", 0))
    try:
        started = time.monotonic()
        body = json.loads(server.get("/api/app/status")[2])
        assert time.monotonic() - started < 1.5 and body == {"can_quit": False}  # T-182 D17: no flag without the session
        body = json.loads(server.get("/api/app/status", cookie=good_cookie(), tab=True)[2])
        assert time.monotonic() - started < 1.5 and body["secrets_incomplete"] is False  # the cache only
        time.sleep(0.3)
        assert reads == [], "the status never starts the warning's keychain read"
        secrets.unreadable_status(tmp_path / "project")  # what a request with a session starts
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline and not json.loads(server.get("/api/app/status", cookie=good_cookie(), tab=True)[2])["secrets_incomplete"]:
            time.sleep(0.1)
        assert json.loads(server.get("/api/app/status", cookie=good_cookie(), tab=True)[2])["secrets_incomplete"] is True
        assert set(reads[0]) == {"env_file", "shared_dir"}  # paths resolved on the caller's thread
    finally:
        server.close()
        secrets.forget_status()


def test_a_value_entered_during_a_slow_refresh_clears_the_warning(tmp_path, monkeypatch):
    import threading

    secrets.forget_status()
    release = threading.Event()

    def slow(root, **paths):
        release.wait(5)
        return (), ["DATABASE_URL"]

    monkeypatch.setattr(secrets, "redaction", slow)
    root = tmp_path / "project"
    assert secrets.unreadable_status(root) == []  # refresh started in the background
    secrets.forget_status()  # the value was entered again meanwhile
    release.set()
    import time

    time.sleep(0.3)
    monkeypatch.setattr(secrets, "redaction", lambda root, **paths: ((), []))
    assert secrets.unreadable_status(root, refresh=False) == []  # the stale answer was dropped
    assert secrets.unreadable_status(root, wait=True) == []


def test_discord_masks_values_with_newlines_and_quotes_before_encoding(monkeypatch):
    from agent_dev.adapters.notifications import DiscordOutboxSender

    key = '-----BEGIN KEY-----\nabc"def\n-----END KEY-----'
    sent = []

    class Response:
        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def read(self, _n):
            return b"{}"

    monkeypatch.setattr("urllib.request.urlopen", lambda request, timeout: sent.append(json.loads(request.data)["content"]) or Response())
    DiscordOutboxSender("123", resolver=lambda ref: "bot-token", masks=(key,))(
        "0" * 15, {"aggregate_id": "T", "kind": "Event", "payload": {"note": key}}
    )
    assert "abc" not in sent[0] and "****" in sent[0]


def test_publish_hooks_do_not_run_while_a_value_is_unreadable(runtime, monkeypatch):  # noqa: F811
    verified(runtime)
    (runtime.root / "config/runtime.json").write_text(
        json.dumps({"orchestrator_v2": {"execute": True, "publish": True}}), encoding="utf-8"
    )
    ran = []
    monkeypatch.setattr(runtime, "task_hooks", lambda *a, **k: ran.append(a) or [])
    make_unreadable(monkeypatch)
    with pytest.raises(secrets.SecretsUnreadable):
        PublishAdapter(runtime, external=lambda arguments: pytest.fail("no GitHub call")).publish("T", "source", "real")
    assert ran == []


def test_a_shared_value_covered_by_a_set_environment_variable_is_not_unreadable(tmp_path, memory, monkeypatch):
    from agent_dev.adapters import credential_store

    root = tmp_path / "project"
    CredentialStore.save_shared("github-personal", "GITHUB_TOKEN", SHARED)
    path = credential_store._shared_path("github-personal")
    row = json.loads(path.read_text(encoding="utf-8"))
    row["env"] = {"GITHUB_TOKEN": "T25_GITHUB_TOKEN"}
    path.write_text(json.dumps(row), encoding="utf-8")
    lock(memory)
    assert secrets.unreadable_values(root) == ["shared:github-personal:GITHUB_TOKEN"]
    monkeypatch.setenv("T25_GITHUB_TOKEN", "from-the-environment-123")
    assert secrets.unreadable_values(root) == []


def test_integration_reads_refuse_before_calling_the_server_and_keep_its_state(tmp_path, monkeypatch):
    from test_shared_integrations import FakeClient, app, bind_both, projects

    a, b, _ = projects.__wrapped__(tmp_path, monkeypatch)
    bind_both(a, b)
    before = app(a).show("github")["state"]
    calls = len(FakeClient.calls)
    make_unreadable(monkeypatch)
    with pytest.raises(secrets.SecretsUnreadable):
        app(a).call("github", "get_me", {}, scope="repo-A")
    with pytest.raises(secrets.SecretsUnreadable):
        app(a).check("github", operation="get_me", scope="repo-A")
    assert len(FakeClient.calls) == calls  # nothing was requested from the server
    assert app(a).show("github")["state"] == before


def test_quick_fix_refuses_before_creating_a_task(tmp_path, monkeypatch):
    from agent_dev.adapters import command_line

    monkeypatch.setattr(secrets, "redaction", lambda root, **_: ((), ["DATABASE_URL"]))
    monkeypatch.setattr("agent_dev.adapters.preparation.require_ai", lambda root: None)
    source = tmp_path / "fix.md"
    source.write_text("오타 수정", encoding="utf-8")
    from agent_dev.adapters.workspace import initialize

    initialize(tmp_path)
    args = command_line.parser().parse_args(
        ["task", "quick", "--root", str(tmp_path), "--apply", "source", "t", str(source)]
    )
    with pytest.raises(secrets.SecretsUnreadable):
        command_line.dispatch(args)  # quick_fix.create reads the list before it stores anything (T-173)
    from agent_dev.adapters.workflow_runtime import WorkflowRuntime

    store = WorkflowRuntime(tmp_path).store
    assert store.db.rows("SELECT id FROM design_documents WHERE id LIKE 'QF-%'") == []
    assert store.db.rows("SELECT id FROM tasks") == []


def test_discord_notifications_are_masked_again_or_not_sent(monkeypatch):
    from agent_dev.adapters.notifications import DiscordOutboxSender

    sent = []

    class Response:
        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def read(self, _n):
            return b"{}"

    def urlopen(request, timeout):
        sent.append(json.loads(request.data)["content"])
        return Response()

    monkeypatch.setattr("urllib.request.urlopen", urlopen)
    sender = DiscordOutboxSender("123", resolver=lambda ref: "bot-token", masks=("leaked-value-123",))
    sender("0" * 15, {"aggregate_id": "T", "kind": "TaskCreated", "payload": {"title": "leaked-value-123"}})
    assert "leaked-value-123" not in sent[0] and "****" in sent[0]


# --- findings of the Codex review --------------------------------------------------------


def test_the_cli_live_log_uses_the_runs_checked_list(tmp_path):
    from agent_dev.adapters import cli_runner

    adapter = cli_runner.CliRunnerAdapter("claude_cli", {"log_secrets": ("run-checked-value-123",)}, tmp_path)
    assert adapter.log_secrets == ("run-checked-value-123",)
    assert "log_secrets" not in getattr(adapter.runner, "config", {})


def test_shared_reads_stay_in_the_directory_given(tmp_path, memory, monkeypatch):
    from agent_dev.adapters import credential_store

    CredentialStore.save_shared("github-personal", "GITHUB_TOKEN", SHARED)
    pinned = credential_store.shared_directory()
    monkeypatch.setenv("DEVROSTER_HOME", str(tmp_path / "elsewhere"))
    values, missing = CredentialStore.shared_state(pinned)
    assert SHARED in values and missing == []
    assert CredentialStore.shared_state() == ((), [])  # the other home holds nothing


# --- final Codex round -------------------------------------------------------------------


def test_figma_api_check_is_refused_before_any_request(tmp_path, monkeypatch):
    from agent_dev.adapters.integrations import Integrations

    app = Integrations(tmp_path)
    app.configure({"id": "design", "provider": "figma", "scopes": ["AbC"], "transport": "api"})
    before = app.show("design")["state"]
    calls = []
    monkeypatch.setattr(app, "_figma", lambda *a, **k: calls.append(a) or {})
    make_unreadable(monkeypatch)
    with pytest.raises(secrets.SecretsUnreadable):
        app.check("design", scope="AbC")
    assert calls == [] and app.show("design")["state"] == before


def test_screen_requests_served_by_the_setup_server_start_the_warning_refresh(tmp_path, monkeypatch):
    from agent_dev.ui import studio_server

    started = []
    monkeypatch.setattr(secrets, "unreadable_status", lambda root, **k: started.append(k) or [])
    web = studio_server.StudioWeb(tmp_path / "project")

    class Handler:
        path = "/api/setup/bootstrap"

    monkeypatch.setattr(web.setup, "matches", lambda path: True)
    monkeypatch.setattr(web.setup, "handle", lambda handler: None)
    web.handle(Handler())
    Handler.path = "/api/app/status"
    web.handle(Handler())
    assert started == [{}]  # the screen API started it; the open status answer did not


def test_the_warning_banner_appears_without_reloading(monkeypatch):
    import os
    import shutil
    from pathlib import Path


    module = os.environ.get("AGENT_DEV_TEST_PLAYWRIGHT_MODULE")
    executable = os.environ.get("AGENT_DEV_TEST_BROWSER_EXECUTABLE")
    if not module or not executable or not shutil.which("node"):
        pytest.skip("Opt in to installed Playwright/browser; no installation.")
    # A slow keychain: the first three answers (0 s, 3 s, 12 s) are "not known yet, still
    # checking"; the check finishes later and only the 5-second re-checks pick it up.
    answers = iter([[], [], []])

    def status(root, wait=False, refresh=True):
        return next(answers, ["DATABASE_URL"]) if not refresh else []

    checking = iter([True, True, True])
    monkeypatch.setattr(secrets, "unreadable_status", status)
    monkeypatch.setattr(secrets, "status_checking", lambda root: next(checking, False))
    import tempfile
    import threading

    from test_studio import fixture_generator

    from agent_dev.ui.studio_server import make_server

    with tempfile.TemporaryDirectory() as folder:
        server = make_server(Path(folder), 0, fixture_generator)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            result = subprocess.run(
                ["node", str(Path(__file__).with_name("secrets_notice_browser.cjs")), module, executable,
                 f"http://127.0.0.1:{server.server_port}"],
                capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=browser_timeout(120), check=False,
            )  # fmt: skip
        finally:
            server.shutdown()
            server.server_close()
    assert result.returncode == 0, result.stdout + result.stderr


def test_an_older_check_never_clears_a_newer_checks_mark(tmp_path, monkeypatch):
    import threading
    import time

    secrets.forget_status()
    gates = [threading.Event(), threading.Event()]
    calls = []

    def slow(root, **paths):
        gate = gates[len(calls)]
        calls.append(1)
        gate.wait(5)
        return (), ["DATABASE_URL"]

    monkeypatch.setattr(secrets, "redaction", slow)
    root = tmp_path / "project"
    secrets.unreadable_status(root)  # check A
    time.sleep(0.1)
    secrets.forget_status()  # a value entered again
    secrets.unreadable_status(root)  # check B
    time.sleep(0.1)
    gates[0].set()  # A finishes first
    time.sleep(0.2)
    assert secrets.status_checking(root) is True  # B still running
    gates[1].set()
    deadline = time.monotonic() + 3
    while time.monotonic() < deadline and secrets.status_checking(root):
        time.sleep(0.05)
    assert secrets.status_checking(root) is False
    assert secrets.unreadable_status(root, refresh=False) == ["DATABASE_URL"]
    secrets.forget_status()


def test_the_dashboard_answers_the_warning_flag_from_the_cache(tmp_path, monkeypatch):
    from agent_dev.ui import dashboard

    calls = []
    monkeypatch.setattr(secrets, "unreadable_status", lambda root, **k: calls.append(k) or ["DATABASE_URL"])
    monkeypatch.setattr(secrets, "status_checking", lambda root: False)
    server = Served(dashboard.make_server(tmp_path / "project", 0))
    try:
        assert server.get("/api/app/status")[0] == 403  # T-182 D17: the dashboard has no open status
        body = json.loads(server.get("/api/app/status", cookie=good_cookie(), tab=True)[2])
        assert body == {"secrets_incomplete": True, "secrets_checking": False, "environment_unclassified": False}
        assert calls == [{"refresh": False}]  # the status reads the cache only
    finally:
        server.close()
