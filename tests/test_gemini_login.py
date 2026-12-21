"""Gemini CLI login kind from local files only (T-76): the table, its edges, and the places
that use it (runner messages, per-runner keys, AI tools screen, diagnosis, Studio)."""

import json
import os
import socket
import subprocess
from pathlib import Path

import pytest
from cli_fakes import route_runs
from conftest import browser_timeout

from agent_dev.adapters import gemini_login
from agent_dev.adapters.gemini_login import MESSAGES, login_state

SECRET = "fixture-secret-value-123456"
_REAL = (subprocess.run, subprocess.Popen, socket.socket)  # before the autouse fixture blocks them
NAMES = (*gemini_login.KEY_NAMES, *gemini_login.SWITCH_NAMES, "GEMINI_CLI_HOME")


@pytest.fixture(autouse=True)
def _no_ambient_login(monkeypatch):
    """The developer's own keys or a process/socket must never decide a result here."""
    for name in NAMES:
        monkeypatch.delenv(name, raising=False)

    def refuse(*args, **kwargs):
        raise AssertionError("login_state started a process or opened a socket")

    monkeypatch.setattr(subprocess, "run", refuse)
    monkeypatch.setattr(subprocess, "Popen", refuse)
    monkeypatch.setattr(socket, "socket", refuse)


def home(tmp_path, settings=None, env_file=None, creds=False):
    folder = tmp_path / "gemini-home" / ".gemini"
    folder.mkdir(parents=True, exist_ok=True)
    if settings is not None:
        (folder / "settings.json").write_text(
            settings if isinstance(settings, str) else json.dumps(settings), encoding="utf-8"
        )
    if env_file is not None:
        (folder / ".env").write_text(env_file, encoding="utf-8")
    if creds:
        (folder / "oauth_creds.json").write_text("{}", encoding="utf-8")
    return folder.parent


def auth(selected=None, **extra):
    value = {"security": {"auth": dict({"selectedType": selected} if selected else {}, **extra)}}
    return value


def kind(tmp_path, environment=None, **files):
    state = login_state(environment or {}, home=home(tmp_path, **files))
    assert SECRET not in json.dumps(state, ensure_ascii=False)
    return state


@pytest.mark.parametrize(
    ("files", "environment", "expected"),
    [
        ({"settings": auth("gemini-api-key")}, {"GEMINI_API_KEY": SECRET}, "api_key"),
        ({"settings": auth("gemini-api-key")}, {}, "api_key_unverified"),
        ({"settings": auth("gemini-api-key"), "env_file": f"GEMINI_API_KEY={SECRET}\n"}, {}, "api_key"),
        ({"settings": auth("vertex-ai")}, {"GOOGLE_CLOUD_PROJECT": "p", "GOOGLE_CLOUD_LOCATION": "us"}, "vertex"),
        ({"settings": auth("vertex-ai")}, {"GOOGLE_API_KEY": SECRET}, "vertex"),
        ({"settings": auth("vertex-ai")}, {"GOOGLE_CLOUD_PROJECT": "p"}, "vertex_incomplete"),
        ({"settings": auth("oauth-personal"), "creds": True}, {"GOOGLE_CLOUD_PROJECT": "p"}, "google_org"),
        ({"settings": auth("oauth-personal"), "creds": True}, {"GOOGLE_CLOUD_PROJECT_ID": "p"}, "google_org"),
        ({"settings": auth("oauth-personal"), "creds": True}, {}, "google_personal"),
        ({"settings": auth("oauth-personal")}, {"GOOGLE_APPLICATION_CREDENTIALS": "/x.json"}, "google_personal"),
        ({"settings": auth("oauth-personal")}, {"GEMINI_FORCE_ENCRYPTED_FILE_STORAGE": "true"}, "google_personal"),
        ({"settings": auth("oauth-personal")}, {}, "google_missing"),
        ({"settings": {"selectedAuthType": "oauth-personal"}, "creds": True}, {}, "google_personal"),  # old v1 key
        ({"settings": auth("compute-default-credentials")}, {}, "adc"),
        ({"settings": auth("cloud-shell")}, {}, "adc"),
        ({"settings": auth("gateway")}, {}, "gateway"),
        ({"settings": auth("gemini-api-key", useExternal=True)}, {}, "external"),
        ({"settings": auth("gemini-api-key", enforcedType="vertex-ai")}, {"GEMINI_API_KEY": SECRET}, "enforced_mismatch"),
        ({"settings": auth("vertex-ai", enforcedType="vertex-ai")}, {"GOOGLE_API_KEY": SECRET}, "vertex"),
        ({"settings": auth(enforcedType="gemini-api-key")}, {}, "enforced_mismatch"),
        # useExternal does not choose a type: the CLI still stops with "no auth configured".
        ({"settings": auth(useExternal=True)}, {}, "none"),
        ({}, {}, "none"),
        ({"settings": "{broken"}, {}, "unreadable"),
        ({"settings": "[]"}, {}, "unreadable"),
        ({"settings": "x" * (gemini_login.SETTINGS_LIMIT + 1)}, {}, "unreadable"),
    ],
)
def test_login_kind_table(tmp_path, files, environment, expected):
    state = kind(tmp_path, environment, **files)
    assert state["kind"] == expected
    assert state["ready"] is MESSAGES[expected][0] and state["message"] == gemini_login.text_of(expected)


@pytest.mark.parametrize(
    ("environment", "expected"),
    [
        # Gemini CLI's environment order when settings choose nothing: GCA > VERTEXAI > BASE_URL > KEY > ADC.
        ({"GOOGLE_GENAI_USE_GCA": "true", "GOOGLE_GENAI_USE_VERTEXAI": "true", "GEMINI_API_KEY": SECRET}, "google_missing"),
        ({"GOOGLE_GENAI_USE_VERTEXAI": "true", "GOOGLE_GEMINI_BASE_URL": "https://x", "GOOGLE_API_KEY": SECRET}, "vertex"),
        ({"GOOGLE_GEMINI_BASE_URL": "https://x", "GEMINI_API_KEY": SECRET}, "gateway"),
        ({"GEMINI_API_KEY": SECRET, "GEMINI_CLI_USE_COMPUTE_ADC": "true"}, "api_key"),
        ({"GEMINI_CLI_USE_COMPUTE_ADC": "true"}, "adc"),
        ({"CLOUD_SHELL": "true"}, "adc"),
        # switches count only when exactly "true"; an empty key is no key
        ({"GOOGLE_GENAI_USE_GCA": "false", "GOOGLE_GENAI_USE_VERTEXAI": "TRUE"}, "none"),
        ({"GEMINI_API_KEY": ""}, "none"),
    ],
)
def test_environment_order_without_settings(tmp_path, environment, expected):
    assert kind(tmp_path, environment)["kind"] == expected


@pytest.mark.parametrize(
    ("text", "environment", "expected"),
    [
        ("\ufeffGEMINI_API_KEY=" + SECRET + "\n", {}, "api_key"),  # BOM from a Windows editor
        ('GOOGLE_GENAI_USE_VERTEXAI="true" # work account\nGOOGLE_API_KEY=' + SECRET + "\n", {}, "vertex"),
        ("GEMINI_API_KEY=\n", {}, "none"),
        ("GEMINI_API_KEY=   \n", {}, "none"),  # unquoted values are trimmed, as dotenv does
        ("GOOGLE_GENAI_USE_VERTEXAI=true#note\nGOOGLE_API_KEY=" + SECRET + "\n", {}, "vertex"),  # "#" without a space
    ],
)
def test_env_file_values(tmp_path, text, environment, expected):
    assert kind(tmp_path, environment, env_file=text)["kind"] == expected


def test_settings_with_comments_are_read_like_the_cli(tmp_path):
    text = '{\n  // chosen on purpose\n  "security": {"auth": {/* key */ "selectedType": "gemini-api-key"}},\n  "note": "a // b /* c */"\n}'
    assert kind(tmp_path, {"GEMINI_API_KEY": SECRET}, settings=text)["kind"] == "api_key"


@pytest.mark.parametrize("quoted", ["`{}`", '"{}"', "'{}'", "{} # note"])
def test_app_home_secrets_are_the_values_dotenv_reads(tmp_path, quoted):
    root = home(tmp_path, env_file="GEMINI_API_KEY=" + quoted.format(SECRET) + "\n")
    assert gemini_login.app_home_secrets(root) == {SECRET}


def test_studio_hands_gemini_its_project_login_settings(tmp_path, monkeypatch):
    from agent_dev.adapters import environment, studio_generation

    monkeypatch.setattr(studio_generation, "uses_shared_ai", lambda root: False)
    project = {"GOOGLE_GENAI_USE_VERTEXAI": "true", "GOOGLE_CLOUD_PROJECT": "p", "GOOGLE_CLOUD_LOCATION": "us", "OTHER_TOKEN": SECRET}
    monkeypatch.setattr(environment, "read_environment", lambda root, strict=False: dict.fromkeys(project, ""))
    monkeypatch.setattr(environment, "process_environment", lambda root, keys: {k: project[k] for k in keys})
    env = studio_generation.runner_config(tmp_path, None, "gemini_cli")["process_env"]
    assert {k: env.get(k) for k in ("GOOGLE_GENAI_USE_VERTEXAI", "GOOGLE_CLOUD_PROJECT", "GOOGLE_CLOUD_LOCATION")} == {
        "GOOGLE_GENAI_USE_VERTEXAI": "true", "GOOGLE_CLOUD_PROJECT": "p", "GOOGLE_CLOUD_LOCATION": "us"}
    assert "OTHER_TOKEN" not in env
    codex = studio_generation.runner_config(tmp_path, None, "codex_cli")["process_env"]
    assert "GOOGLE_CLOUD_PROJECT" not in codex


def test_env_file_size_limit(tmp_path):
    big = "GEMINI_API_KEY=" + "x" * (gemini_login.SETTINGS_LIMIT + 1) + "\n"
    assert kind(tmp_path, {}, env_file=big)["kind"] == "unreadable"


def test_whitespace_key_selects_the_api_key_type_but_is_not_ready(tmp_path):
    # The CLI treats "  " as set (JavaScript truthiness) and then fails; DevRoster says why.
    assert kind(tmp_path, {"GEMINI_API_KEY": "  "})["kind"] == "api_key_unverified"


def test_settings_choice_wins_over_a_key_in_the_environment(tmp_path):
    state = kind(tmp_path, {"GEMINI_API_KEY": SECRET}, settings=auth("oauth-personal"), creds=True)
    assert state["kind"] == "google_personal" and state["notes"] == [gemini_login.KEY_IGNORED]


def test_env_file_fills_only_names_the_environment_lacks(tmp_path):
    files = {"settings": auth("gemini-api-key"), "env_file": f'export GEMINI_API_KEY="{SECRET}"\n# comment\n'}
    assert kind(tmp_path, {}, **files)["kind"] == "api_key"
    # present but empty in the environment: the CLI keeps the empty value, the .env is not used
    assert kind(tmp_path, {"GEMINI_API_KEY": ""}, **files)["kind"] == "api_key_unverified"
    env_only = {"env_file": "GOOGLE_GENAI_USE_VERTEXAI=true\nGOOGLE_API_KEY=" + SECRET + "\n"}
    assert kind(tmp_path / "other", {}, **env_only)["kind"] == "vertex"


@pytest.mark.skipif(os.name == "nt", reason="symbolic links need privileges on Windows")
def test_links_are_not_followed(tmp_path):
    outside = tmp_path / "outside.json"
    outside.write_text(json.dumps(auth("gemini-api-key")), encoding="utf-8")
    root = home(tmp_path)
    (root / ".gemini" / "settings.json").symlink_to(outside)
    assert login_state({"GEMINI_API_KEY": SECRET}, home=root)["kind"] == "unreadable"
    (root / ".gemini" / "settings.json").unlink()
    (root / ".gemini" / ".env").symlink_to(outside)
    assert login_state({"GEMINI_API_KEY": SECRET}, home=root)["kind"] == "unreadable"
    (root / ".gemini" / ".env").unlink()
    (root / ".gemini" / "settings.json").write_text(json.dumps(auth("oauth-personal")), encoding="utf-8")
    creds = tmp_path / "creds.json"
    creds.write_text("{}", encoding="utf-8")
    (root / ".gemini" / "oauth_creds.json").symlink_to(creds)
    assert login_state({}, home=root)["kind"] == "google_missing"


def test_only_the_app_home_is_read(tmp_path, monkeypatch):
    """GEMINI_CLI_HOME or HOME pointing at a personal Google login never counts."""
    personal = home(tmp_path / "personal", settings=auth("oauth-personal"), creds=True)
    monkeypatch.setenv("GEMINI_CLI_HOME", str(personal))
    monkeypatch.setenv("HOME", str(personal))
    monkeypatch.setenv("USERPROFILE", str(personal))
    state = login_state({"GEMINI_CLI_HOME": str(personal)})
    assert state["kind"] == "none" and state["home"] == str(gemini_login.app_gemini_home() / ".gemini")


# ---- the runner: early failure and failure wording ------------------------------------------


def _runner(tmp_path, monkeypatch, environment, returncode=1, stdout="", stderr=""):
    from types import SimpleNamespace

    from agent_dev.runners import common, gemini_cli

    monkeypatch.setattr(common, "cli_help", None)
    monkeypatch.setattr(
        gemini_cli, "cli_help", lambda *a, **k: SimpleNamespace(returncode=0, stdout="--admin-policy", stderr="")
    )
    started = []

    class Process:
        pid = 991077

        def __init__(self, argv, **kwargs):
            started.append(argv)
            self.returncode = returncode

        def communicate(self, **kwargs):
            return stdout, stderr

    monkeypatch.setattr(gemini_cli, "subprocess", SimpleNamespace(Popen=Process, PIPE=-1, DEVNULL=-3, TimeoutExpired=subprocess.TimeoutExpired))
    route_runs(monkeypatch, Process)
    runner = gemini_cli.GeminiCliRunner(
        {"workspace_path": str(tmp_path), "process_registry_path": str(tmp_path / "p.json"), "process_env": dict(environment, PATH="/bin")}
    )
    return runner, started


def _run(runner):
    from agent_dev.core.models import AgentConfig, PipelineStep, Task

    step = PipelineStep("dev", "dev", "output", "prompt")
    return runner.run(Task.from_dict({"id": "T", "title": "작업"}), AgentConfig("dev", "dev", "", True, ""), step, "prompt")


def _app_home_settings(value):
    folder = gemini_login.app_gemini_home() / ".gemini"
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "settings.json").write_text(value if isinstance(value, str) else json.dumps(value), encoding="utf-8")
    return folder


@pytest.mark.parametrize(
    ("setup", "environment", "expected"),
    [
        (None, {}, "none"),
        (auth("oauth-personal"), {}, "google_missing"),
        (auth("vertex-ai"), {}, "vertex_incomplete"),
        (auth("gemini-api-key", enforcedType="vertex-ai"), {"GEMINI_API_KEY": SECRET}, "enforced_mismatch"),
        (auth("gateway"), {}, "gateway"),
        ("{broken", {}, "unreadable"),
    ],
)
def test_preflight_stops_before_the_process(tmp_path, monkeypatch, setup, environment, expected):
    from agent_dev.domain.errors import DomainError, ErrorCode

    if setup is not None:
        _app_home_settings(setup)
    runner, started = _runner(tmp_path, monkeypatch, environment)
    with pytest.raises(DomainError) as raised:
        _run(runner)
    assert raised.value.code == ErrorCode.AUTH_REQUIRED and str(raised.value) == gemini_login.text_of(expected)
    assert not started


@pytest.mark.parametrize(
    ("setup", "environment", "returncode", "expected"),
    [
        (auth("oauth-personal"), {}, 1, gemini_login.text_of("google_personal")),
        (auth("gemini-api-key"), {}, 1, gemini_login.text_of("api_key_unverified")),
        (auth("gemini-api-key"), {"GEMINI_API_KEY": SECRET}, 41, gemini_login.AUTH_FAILED),
    ],
)
def test_failed_run_names_the_login_problem(tmp_path, monkeypatch, setup, environment, returncode, expected):
    from agent_dev.domain.errors import DomainError, ErrorCode

    folder = _app_home_settings(setup)
    (folder / "oauth_creds.json").write_text("{}", encoding="utf-8")
    runner, started = _runner(tmp_path, monkeypatch, environment, returncode=returncode)
    with pytest.raises(DomainError) as raised:
        _run(runner)
    assert started and raised.value.code == ErrorCode.AUTH_REQUIRED and str(raised.value) == expected


def test_other_failures_keep_the_generic_message_and_limits_come_first(tmp_path, monkeypatch):
    from agent_dev.runners.common import CliRunFailed, GeminiUsageLimitError

    # Not a login failure: the runner hands the exit to the adapter to classify (T-33).
    runner, _ = _runner(tmp_path, monkeypatch, {"GEMINI_API_KEY": SECRET})
    with pytest.raises(CliRunFailed) as raised:
        _run(runner)
    assert raised.value.returncode != 0 and SECRET not in str(raised.value)
    folder = _app_home_settings(auth("oauth-personal"))
    (folder / "oauth_creds.json").write_text("{}", encoding="utf-8")
    runner, _ = _runner(tmp_path, monkeypatch, {}, stderr="Quota exceeded for quota metric")
    with pytest.raises(GeminiUsageLimitError):
        _run(runner)


def test_old_cli_is_reported_before_the_login(tmp_path, monkeypatch):
    from types import SimpleNamespace

    from agent_dev.domain.errors import DomainError, ErrorCode
    from agent_dev.runners import gemini_cli

    runner, _ = _runner(tmp_path, monkeypatch, {})
    monkeypatch.setattr(gemini_cli, "cli_help", lambda *a, **k: SimpleNamespace(returncode=0, stdout="old", stderr=""))
    with pytest.raises(DomainError) as raised:
        runner.preflight()
    assert raised.value.code == ErrorCode.CAPABILITY_UNAVAILABLE


# ---- the AI tools screen, Studio and diagnosis ---------------------------------------------


def test_saving_the_key_counts_at_once_and_the_screen_shows_the_kind(tmp_path, monkeypatch):
    from agent_dev.adapters import ai_tools_service, cli_auth

    real = cli_auth.auth_probe
    monkeypatch.setattr(cli_auth, "auth_probe", lambda p, c: real(p, c) if p == "gemini_cli" else False)
    from agent_dev.adapters.global_ai import GlobalAi
    from agent_dev.ui.setup_web import ai_write

    GlobalAi().record_auth({"gemini_cli": False})
    result = ai_write("/api/settings/ai/key", {"name": "GEMINI_API_KEY", "value": SECRET})
    assert result["auth"]["gemini_cli"]["authenticated"] is True and result["gemini_login"]["kind"] == "api_key"
    assert SECRET not in json.dumps(result, ensure_ascii=False)
    assert ai_tools_service.state()["gemini_login"]["kind"] == "api_key"
    result = ai_write("/api/settings/ai/key", {"name": "GEMINI_API_KEY", "delete": True})
    assert result["auth"]["gemini_cli"]["authenticated"] is False and result["gemini_login"]["kind"] == "none"
    check = ai_write("/api/settings/ai/auth-check", {})
    assert check["gemini_login"]["kind"] == "none"


def test_studio_shows_the_gemini_login_message_only(tmp_path):
    from agent_dev.adapters.studio_generation import failure_message
    from agent_dev.domain.errors import DomainError, ErrorCode

    personal = gemini_login.text_of("google_personal")
    assert failure_message(DomainError(ErrorCode.AUTH_REQUIRED, personal), True) == personal
    generic = failure_message(DomainError(ErrorCode.AUTH_REQUIRED, "Runner requires authentication."), True)
    assert "Runner" not in generic and generic.startswith("AI 생성에 실패했습니다")


@pytest.mark.parametrize("shared", [True, False])
def test_studio_fills_the_shared_key_for_the_called_tool_only(tmp_path, monkeypatch, shared):
    from agent_dev.adapters import ai_tools_service, studio_generation

    monkeypatch.setattr(studio_generation, "uses_shared_ai", lambda root: shared)
    ai_tools_service.set_key("GEMINI_API_KEY", SECRET)
    ai_tools_service.set_key("OPENAI_API_KEY", SECRET + "-openai")
    gemini = studio_generation.runner_config(tmp_path, None, "gemini_cli")["process_env"]
    openai = studio_generation.runner_config(tmp_path, None, "openai_api", model="gpt-fixture")["process_env"]
    codex = studio_generation.runner_config(tmp_path, None, "codex_cli")["process_env"]
    assert (gemini.get("GEMINI_API_KEY") == SECRET) is shared and "OPENAI_API_KEY" not in gemini
    assert (openai.get("OPENAI_API_KEY") == SECRET + "-openai") is shared and "GEMINI_API_KEY" not in openai
    assert "GEMINI_API_KEY" not in codex and "OPENAI_API_KEY" not in codex


def test_gemini_line_in_project_check_uses_the_kind(tmp_path):
    from agent_dev.adapters.gemini_login import status_of

    assert [status_of(k) for k in ("api_key", "google_personal", "none", "gateway")] == ["pass", "warn", "fail", "fail"]



@pytest.mark.parametrize(
    ("setup", "environment", "status", "policy_row", "enabled"),
    [
        (auth("gemini-api-key"), {"GEMINI_API_KEY": SECRET}, "pass", True, True),  # ready, profile not yet
        (auth("gemini-api-key"), {}, "warn", False, True),  # api_key_unverified: one row, no duplicate
        (auth("oauth-personal"), {}, "fail", False, True),
        (auth("oauth-personal"), {}, "warn", False, False),  # switched off: never a failure
    ],
)
def test_diagnosis_judges_gemini_from_files(tmp_path, monkeypatch, setup, environment, status, policy_row, enabled):
    from test_reusable_workspace import git

    from agent_dev.adapters.diagnostics import diagnose
    from agent_dev.adapters.workflow_runtime import WorkflowRuntime
    from agent_dev.adapters.workspace import initialize

    monkeypatch.setattr(subprocess, "run", _REAL[0])
    monkeypatch.setattr(subprocess, "Popen", _REAL[1])
    monkeypatch.setattr(socket, "socket", _REAL[2])
    for name, value in environment.items():
        monkeypatch.setenv(name, value)
    root = tmp_path / "project"
    (root / "src").mkdir(parents=True)
    (root / "src/a.txt").write_text("a", encoding="utf-8")
    git(root, "init", "-q")
    initialize(root, name="Example", project_id="EXAMPLE", paths=["src"])
    runtime = WorkflowRuntime(root)
    profile = json.loads((root / ".agent-dev/config/profile.json").read_text(encoding="utf-8"))
    gemini = dict(profile["runners"][0], id="gemini", provider="gemini_cli", authenticated=False, enabled=enabled)
    gemini["config"] = {"command": "gemini"}
    profile["runners"] = [gemini]
    version = runtime.store.db.rows("SELECT version FROM projects WHERE id='EXAMPLE'")[0]["version"]
    runtime.store.revise_profile("EXAMPLE", profile, version)
    _app_home_settings(setup)

    def only_git(command, **kwargs):  # the Gemini judgment itself starts nothing
        assert command[0] == "git", command
        return _REAL[0](command, **kwargs)

    monkeypatch.setattr(subprocess, "run", only_git)
    rows = {row["check"]: row for row in diagnose(root)["checks"]}
    assert rows["auth:gemini"]["status"] == status
    if enabled:
        assert rows["auth:gemini"]["fix"] == gemini_login.MESSAGES[{"pass": "api_key", "warn": "api_key_unverified", "fail": "google_missing"}[status]][3]
    assert ("runner_policy:gemini" in rows) is (policy_row or not enabled)


def test_ai_screen_shows_the_login_kind_in_a_real_browser(tmp_path, monkeypatch):
    import shutil
    import threading

    module = os.environ.get("AGENT_DEV_TEST_PLAYWRIGHT_MODULE")
    executable = os.environ.get("AGENT_DEV_TEST_BROWSER_EXECUTABLE")
    if not module or not executable or not shutil.which("node"):
        pytest.skip("Opt in to installed Playwright/browser; no installation.")
    from test_reusable_workspace import workspace as reusable

    from agent_dev.ui.studio_server import make_server

    monkeypatch.setattr(subprocess, "run", _REAL[0])
    monkeypatch.setattr(subprocess, "Popen", _REAL[1])
    monkeypatch.setattr(socket, "socket", _REAL[2])
    root = reusable.__wrapped__(tmp_path)  # pyright: ignore[reportAttributeAccessIssue]
    server = make_server(root, port=0)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        result = subprocess.run(
            ["node", str(Path(__file__).with_name("gemini_login_browser.cjs")), module, executable,
             f"http://127.0.0.1:{server.server_port}"],
            capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=browser_timeout(180), check=False,
        )  # fmt: skip
        assert result.returncode == 0, result.stdout + result.stderr
        assert result.stdout.strip().endswith("ok")
    finally:
        server.shutdown()
        server.studio.close()
        server.server_close()
        thread.join(timeout=5)
