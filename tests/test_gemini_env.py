"""No `.env` value from the repository side reaches a Gemini CLI run (T-58, D6·D10·D11).

Every read stays inside the test's temporary folder: the search boundary (homes, folders up from
the work folder) is passed in, and a spy on read_regular_file fails the test on any other path."""

import json
import os
import threading
from pathlib import Path
from types import SimpleNamespace

import pytest
from cli_fakes import route_runs

from agent_dev.adapters import gemini_login
from agent_dev.core import io as core_io
from agent_dev.domain.errors import DomainError, ErrorCode
from agent_dev.runners import gemini_env
from agent_dev.runners.gemini_cli import GeminiCliRunner


@pytest.fixture
def layout(tmp_path, monkeypatch):
    for name in (*gemini_login.KEY_NAMES, *gemini_login.SWITCH_NAMES):
        monkeypatch.delenv(name, raising=False)
    base = tmp_path.resolve()
    source = base / "src"
    work = source / ".agent-dev" / "worktrees" / "t1"
    work.mkdir(parents=True)
    app = base / "app-home"
    (app / ".gemini").mkdir(parents=True)
    user = base / "user-home"
    user.mkdir()
    reads = []
    real = core_io.read_regular_file

    def spy(path, limit, *, follow_links=False):
        path = Path(path)
        assert path.resolve() == base or base in path.resolve().parents, f"read outside the test folder: {path}"
        reads.append(path)
        return real(path, limit, follow_links=follow_links)

    monkeypatch.setattr(core_io, "read_regular_file", spy)
    monkeypatch.setattr(gemini_env, "read_regular_file", spy)
    monkeypatch.setattr(gemini_login, "read_regular_file", spy)

    def inside(folder):
        return [p for p in (folder, *folder.parents) if p == base or base in p.parents]

    def prepare(env=None, *, windows=False):
        return gemini_env.prepared_environment(
            [work], dict(env or {}), gemini_home=app, user_home=user, ancestors=inside, windows=windows
        )

    return SimpleNamespace(base=base, source=source, work=work, app=app, user=user, prepare=prepare, reads=reads)


def write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def test_work_folder_side_names_are_hidden_and_app_home_values_fill(layout):
    write(layout.work / ".gemini" / ".env", "WS_GEMINI=repo\nGEMINI_API_KEY=repo-key")
    write(layout.source / ".env", "SOURCE_SECRET=app-secret\nGOOGLE_GEMINI_BASE_URL=http://elsewhere")
    write(layout.base / ".env", "PARENT_ONLY=x")
    write(layout.app / ".gemini" / ".env", "GEMINI_API_KEY=home-key\nHOME_ONLY=1")
    write(layout.app / ".env", "APP_DOT=not-applied")  # D10: not the judged file
    write(layout.user / ".env", "USER_DOT=x")
    env = layout.prepare({"KEEP": "mine", "SOURCE_SECRET": "os-value"})
    assert env["GEMINI_API_KEY"] == "home-key" and env["HOME_ONLY"] == ""  # not a login name: blanked (T-73 1c-2a)
    assert env["KEEP"] == "mine" and env["SOURCE_SECRET"] == "os-value"
    for name in ("WS_GEMINI", "GOOGLE_GEMINI_BASE_URL", "PARENT_ONLY", "APP_DOT", "USER_DOT"):
        assert env[name] == "", name
    assert "repo" not in json.dumps(env) and "elsewhere" not in json.dumps(env)


def test_judgment_and_run_use_the_same_app_home_file(layout):
    write(layout.app / ".gemini" / ".env", 'GOOGLE_GENAI_USE_VERTEXAI: true\nGOOGLE_API_KEY="k\\nv"')
    write(layout.app / ".env", "GEMINI_API_KEY=only-in-app-dot-env")
    state = gemini_login.login_state({}, home=layout.app)
    env = layout.prepare()
    assert state["kind"] == "vertex"
    assert env["GOOGLE_GENAI_USE_VERTEXAI"] == "true" and env["GOOGLE_API_KEY"] == "k\nv"
    assert env["GEMINI_API_KEY"] == ""  # app home .env is hidden, as the judgment never reads it


def test_dotenv_syntax_variants_are_all_hidden(layout):
    write(layout.source / ".env", '\ufeffexport A=1\r\nB: 2\r\nC="multi\nINNER=line"\n  D = 4 # c\n')
    env = layout.prepare()
    assert {env[name] for name in ("A", "B", "C", "INNER", "D")} == {""}


def test_input_environment_is_not_changed(layout):
    write(layout.source / ".env", "X=1")
    write(layout.app / ".gemini" / ".env", "Y=2")
    given = {"Z": "3"}
    layout.prepare(given)
    assert given == {"Z": "3"}


def test_windows_names_already_present_in_another_case_stay(layout):
    write(layout.source / ".env", "PATH=/repo/bin\ngemini_api_key=repo")
    write(layout.app / ".gemini" / ".env", "gemini_api_key=home-lower\nPath=/home/bin")
    env = layout.prepare({"Path": "C:/bin", "GEMINI_API_KEY": "os-key"}, windows=True)
    assert env == {"Path": "C:/bin", "GEMINI_API_KEY": "os-key"}
    posix = layout.prepare({"Path": "C:/bin", "GEMINI_API_KEY": "os-key"}, windows=False)
    assert posix["gemini_api_key"] == "home-lower" and posix["PATH"] == "" and posix["Path"] == "C:/bin"


@pytest.mark.parametrize("make", ["big", "fifo"])
def test_unreadable_files_stop_the_run_without_full_paths(layout, make):
    target = layout.source / ".env"
    if make == "big":
        target.write_bytes(b"A=" + b"x" * gemini_env.ENV_LIMIT)
    else:
        if not hasattr(os, "mkfifo"):
            pytest.skip("POSIX FIFO")
        os.mkfifo(target)
    outcome = []

    def run():
        try:
            layout.prepare()
        except DomainError as error:
            outcome.append(error)

    worker = threading.Thread(target=run, daemon=True)
    worker.start()
    worker.join(timeout=5)
    (error,) = outcome
    assert error.code == ErrorCode.POLICY_VIOLATION
    assert "src/.env" in str(error) and str(layout.base) not in str(error)


def test_a_linked_env_is_followed_and_hidden(layout):
    write(layout.base / "real.env", "LINKED=1")
    (layout.source / ".env").symlink_to(layout.base / "real.env")
    assert layout.prepare()["LINKED"] == ""


def test_an_unreadable_app_home_file_stops_like_the_judgment(layout):
    (layout.app / ".gemini" / ".env").mkdir()
    with pytest.raises(DomainError) as raised:
        layout.prepare()
    assert raised.value.code == ErrorCode.AUTH_REQUIRED
    assert gemini_login.login_state({}, home=layout.app)["kind"] == "unreadable"


def test_permission_denied_files_are_skipped_as_gemini_cannot_read_them(layout, monkeypatch):
    write(layout.source / ".env", "X=1")
    real = gemini_env.read_regular_file

    def denied(path, limit, *, follow_links=False):
        if Path(path).name == ".env" and Path(path).parent == layout.source:
            raise PermissionError(13, "denied")
        return real(path, limit, follow_links=follow_links)

    monkeypatch.setattr(gemini_env, "read_regular_file", denied)
    assert "X" not in layout.prepare()


class TestCloudShell:
    def test_work_folder_env_refuses(self, layout):
        write(layout.source / ".env", "GOOGLE_CLOUD_PROJECT=repo-project")
        with pytest.raises(DomainError) as raised:
            layout.prepare({"CLOUD_SHELL": "true"})
        assert raised.value.code == ErrorCode.POLICY_VIOLATION and str(layout.base) not in str(raised.value)

    def test_app_home_dot_env_fallback_refuses(self, layout):
        write(layout.app / ".env", "GOOGLE_CLOUD_PROJECT=other")
        with pytest.raises(DomainError):
            layout.prepare({"CLOUD_SHELL": "true"})

    def test_app_home_gemini_env_or_nothing_runs(self, layout):
        assert layout.prepare({"CLOUD_SHELL": "true"})["CLOUD_SHELL"] == "true"
        write(layout.app / ".gemini" / ".env", "GOOGLE_CLOUD_PROJECT=mine")
        write(layout.app / ".env", "GOOGLE_CLOUD_PROJECT=other")
        assert layout.prepare({"CLOUD_SHELL": "true"})["GOOGLE_CLOUD_PROJECT"] == "mine"

    def test_user_home_files_do_not_count_as_the_chosen_file(self, layout):
        # Gemini's home fallback follows GEMINI_CLI_HOME (verified with 0.71.1): the user's own
        # home .env is not chosen, only hidden.
        write(layout.user / ".env", "GOOGLE_CLOUD_PROJECT=user")
        assert layout.prepare({"CLOUD_SHELL": "true"})["GOOGLE_CLOUD_PROJECT"] == ""

    def test_other_values_follow_the_normal_rules(self, layout):
        write(layout.source / ".env", "GOOGLE_CLOUD_PROJECT=repo")
        for value in ("1", None):
            env = layout.prepare({} if value is None else {"CLOUD_SHELL": value})
            assert env["GOOGLE_CLOUD_PROJECT"] == ""

    def test_selected_file_order(self, layout):
        inside = lambda folder: [p for p in (folder, *folder.parents) if p == layout.base or layout.base in p.parents]
        assert gemini_env.selected_env_file([layout.work], layout.app, inside) is None
        write(layout.app / ".env", "A=1")
        assert gemini_env.selected_env_file([layout.work], layout.app, inside) == layout.app / ".env"
        write(layout.app / ".gemini" / ".env", "A=1")
        assert gemini_env.selected_env_file([layout.work], layout.app, inside) == layout.app / ".gemini" / ".env"
        write(layout.source / ".env", "A=1")
        assert gemini_env.selected_env_file([layout.work], layout.app, inside) == layout.source / ".env"
        write(layout.source / ".gemini" / ".env", "A=1")
        assert gemini_env.selected_env_file([layout.work], layout.app, inside) == layout.source / ".gemini" / ".env"


def test_every_read_stayed_in_the_test_folder(layout):
    write(layout.source / ".env", "A=1")
    layout.prepare()
    assert layout.reads and all(layout.base in p.resolve().parents for p in layout.reads)


def _runner_run(tmp_path, monkeypatch, *, no_tools=False):
    from agent_dev.core.models import AgentConfig, PipelineStep, Task

    captured = []
    monkeypatch.setattr(GeminiCliRunner, "preflight", lambda self: None)

    class Process:
        pid, returncode = 991098, 0

        def __init__(self, argv, **kwargs):
            captured.append((argv, kwargs, json.loads(Path(kwargs["env"]["GEMINI_CLI_SYSTEM_SETTINGS_PATH"]).read_text())))

        def communicate(self, **kwargs):
            return json.dumps({"response": "generated"}), ""

    monkeypatch.setattr("agent_dev.runners.gemini_cli.subprocess.Popen", Process)
    route_runs(monkeypatch, Process)
    runner = GeminiCliRunner({"workspace_path": str(tmp_path / "work"), "process_registry_path": str(tmp_path / "p.json"), "no_tools": no_tools})
    before = dict(runner.process_env)
    task, step = Task.from_dict({"id": "T-fixture", "title": "개발"}), PipelineStep("dev", "dev", "output", "prompt")
    runner.run(task, AgentConfig("dev", "dev", "", True, ""), step, "prompt")
    assert runner.process_env == before  # the judgment after a failure still sees the real environment
    return captured


@pytest.mark.parametrize("no_tools", [False, True])
def test_runner_starts_gemini_with_the_prepared_environment(tmp_path, monkeypatch, no_tools):
    (tmp_path / "work").mkdir()
    write(tmp_path / "work" / ".env", "REPO_VALUE=from-repo")
    home = gemini_login.app_gemini_home() / ".gemini"
    write(home / ".env", "HOME_VALUE=from-home")
    try:
        (_argv, kwargs, settings), = _runner_run(tmp_path, monkeypatch, no_tools=no_tools)
    finally:
        (home / ".env").unlink()
    env = kwargs["env"]
    assert env["REPO_VALUE"] == "" and env["HOME_VALUE"] == ""  # only login names reach the run (T-73 1c-2a)
    assert env["GEMINI_CLI_TRUST_WORKSPACE"] == "true" and Path(kwargs["cwd"]).resolve() == (tmp_path / "work").resolve()
    assert settings["telemetry"] == {"enabled": False, "logPrompts": False, "useCollector": False}
    assert settings["experimental"]["gemmaModelRouter"] == {"enabled": False, "autoStartServer": False}
    # T-104: the trusted work folder's .gemini/skills, .agents/skills and .gemini/agents stay out.
    assert settings["skills"] == {"enabled": False} and settings["admin"]["skills"] == {"enabled": False}
    assert settings["experimental"]["enableAgents"] is False
    assert settings["admin"]["mcp"] == {"enabled": False} and settings["admin"]["extensions"] == {"enabled": False}


def test_runner_refuses_before_starting_a_process(tmp_path, monkeypatch):
    (tmp_path / "work").mkdir()
    (tmp_path / "work" / ".env").write_bytes(b"A=" + b"x" * gemini_env.ENV_LIMIT)
    with pytest.raises(DomainError) as raised:
        _runner_run(tmp_path, monkeypatch)
    assert raised.value.code == ErrorCode.POLICY_VIOLATION


def test_a_folder_named_env_is_skipped_like_gemini_does(layout):
    """A virtual environment named .env: Gemini reads nothing from it, so the run goes on."""
    (layout.source / ".env").mkdir()
    write(layout.base / ".env", "ABOVE=1")
    assert layout.prepare()["ABOVE"] == ""


@pytest.mark.parametrize("windows", [False, True])
def test_only_login_and_proxy_names_of_the_app_home_env_reach_the_run(layout, windows):
    """T-73 1c-2a: NODE_OPTIONS or a tool path in the app home .env would run in every Gemini call
    (and Gemini's own loader reads the same file): blanked, so neither puts it in."""
    write(layout.app / ".gemini" / ".env", "GEMINI_API_KEY=k\nNODE_OPTIONS=--require /x.js\nhttps_proxy=http://p\n"
                                           "GOOGLE_GEMINI_BASE_URL=http://elsewhere\nPATH=/evil")  # fmt: skip
    env = layout.prepare({"PATH": "/usr/bin", "LANG": "C"}, windows=windows)
    assert env["GEMINI_API_KEY"] == "k" and env["https_proxy"] == "http://p"
    assert env["NODE_OPTIONS"] == "" and env["GOOGLE_GEMINI_BASE_URL"] == ""
    assert env["PATH"] == "/usr/bin" and env["LANG"] == "C"  # the process's own names are kept


def test_cloud_shell_judgment_sees_the_project_gemini_assigns(layout):
    """Gemini assigns GOOGLE_CLOUD_PROJECT from the chosen file in Cloud Shell, whatever the
    environment holds: the login judgment computes the same value."""
    (layout.app / ".gemini" / "settings.json").write_text('{"security": {"auth": {"selectedType": "oauth-personal"}}}',
                                                           encoding="utf-8")  # fmt: skip
    (layout.app / ".gemini" / "oauth_creds.json").write_text("{}", encoding="utf-8")
    write(layout.app / ".gemini" / ".env", "GOOGLE_CLOUD_PROJECT=org-project")
    state = gemini_login.login_state({"CLOUD_SHELL": "true", "GOOGLE_CLOUD_PROJECT": ""}, home=layout.app)
    assert state["kind"] == "google_org"
    write(layout.app / ".gemini" / ".env", "")
    assert gemini_login.login_state({"CLOUD_SHELL": "true"}, home=layout.app)["kind"] == "google_org"  # cloudshell-gca
