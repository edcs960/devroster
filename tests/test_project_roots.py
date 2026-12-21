"""Home, management and login folders never become a project or a module (T-30 part 3)."""

import json
import os
import shutil
import subprocess
import threading
from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace

import pytest
from conftest import browser_timeout
from test_project_setup import config, request
from test_reusable_workspace import approved, workspace  # noqa: F401 -- pytest fixture

from agent_dev.adapters import project_roots
from agent_dev.adapters.command_line import execute
from agent_dev.adapters.project_roots import protected_root_problem
from agent_dev.adapters.project_setup import ProjectSetup
from agent_dev.adapters.registry_state import state_file
from agent_dev.adapters.source_explorer import SourceExplorer
from agent_dev.adapters.workflow_runtime import WorkflowRuntime
from agent_dev.adapters.workspace import initialize
from agent_dev.adapters.workspace_registry import project_list, register_root, roots
from agent_dev.core.io import atomic_json
from agent_dev.domain.errors import DomainError, ErrorCode
from agent_dev.ui.setup_server import make_server
from agent_dev.ui.workspace_sessions import WorkspaceSessions


@pytest.fixture
def home(tmp_path, monkeypatch):
    folder = tmp_path / "home"
    folder.mkdir()
    monkeypatch.setenv("HOME", str(folder))
    monkeypatch.setenv("USERPROFILE", str(folder))
    monkeypatch.setenv("DEVROSTER_HOME", str(tmp_path / "app" / "devroster"))
    return folder


def become_home(monkeypatch, folder):
    """A project saved before T-30 part 3 that now sits on the home folder."""
    monkeypatch.setenv("HOME", str(folder))
    monkeypatch.setenv("USERPROFILE", str(folder))


def test_protected_folders(home, tmp_path):
    assert protected_root_problem(home) == project_roots.HOME
    assert protected_root_problem(tmp_path) == project_roots.HOME  # a parent of the home folder
    assert protected_root_problem(home.anchor) == project_roots.HOME
    assert protected_root_problem("~") == project_roots.HOME
    managed = tmp_path / "app" / "devroster"
    for folder in (managed, managed / "cli" / "claude", tmp_path / "app"):
        assert protected_root_problem(folder) == project_roots.MANAGED, folder
    for folder in (home / ".ssh", home / ".ssh" / "keys", home / ".config", home / ".claude"):
        assert protected_root_problem(folder) == project_roots.SECRET, folder
    for folder in (home / "project", home / ".sshx", home / ".config-backup", home / "work" / ".ssh-notes"):
        assert protected_root_problem(folder) is None, folder


def test_symbolic_link_to_home_is_refused(home, tmp_path):
    link = tmp_path / "link"
    try:
        link.symlink_to(home, target_is_directory=True)
    except OSError:
        pytest.skip("symbolic links are not available")
    assert protected_root_problem(link) == project_roots.HOME
    assert protected_root_problem(link / "project") is None


def test_register_initialize_and_save_refuse_the_home_folder(home):
    with pytest.raises(DomainError, match="홈 폴더"):
        register_root(home)
    assert str(home) not in roots()
    with pytest.raises(DomainError) as refused:
        initialize(home)
    assert refused.value.code == ErrorCode.INVALID_INPUT
    assert not (home / ".agent-dev").exists()
    service = ProjectSetup(home)
    shown = service.read()
    assert shown["root_problem"] == project_roots.HOME  # shown under the folder field
    with pytest.raises(DomainError, match="홈 폴더"):
        service.save(config(home))
    assert service.read()["revision"] == 0


def test_normal_project_round_trips_and_registers(home):
    root = home / "project"
    service = ProjectSetup(root)
    service.save(config(root))
    value = service.read()
    assert value["root_problem"] == ""
    service.save(value)  # the derived value is accepted back and not stored
    assert service.read()["revision"] == 2
    assert "root_problem" not in json.dumps(service.current_profile()[2])
    register_root(root)
    assert str(service.root) in roots()


def test_module_may_not_point_at_a_login_or_home_folder(home):
    root = home / "project"
    for path in (str(home / ".ssh"), str(home), ".."):
        value = config(root)
        value["modules"] = [
            {"id": "app", "path": path, "preset": "generic", "allowed_paths": ["src"], "base_ref": "HEAD"}
        ]
        with pytest.raises(DomainError):
            ProjectSetup(root).save(value)
    assert ProjectSetup(root).read()["revision"] == 0


def test_cli_project_register_refuses_a_repository_on_the_home_folder(home, tmp_path):
    root = home / "project"
    initialize(root)
    profile = tmp_path / "profile.json"
    profile.write_text(json.dumps({"repositories": {"app": {"path": ".."}}}), encoding="utf-8")
    for action in ("register", "profile"):
        _args, envelope, rejected = execute(
            ["project", action, "p1", str(profile), "--root", str(root)]
        )
        assert rejected
        assert "홈 폴더" in json.dumps(envelope, ensure_ascii=False)


def test_already_registered_home_is_listed_with_the_reason_and_not_opened(home):
    root = home / "project"
    ProjectSetup(root).save(config(root))
    atomic_json(state_file(), {"version": 1, "roots": [str(home), str(ProjectSetup(root).root)]})
    rows = {row["root"]: row for row in project_list(root)["projects"]}
    assert rows[str(home)]["available"] is False
    assert rows[str(home)]["error"] == project_roots.HOME
    assert rows[str(ProjectSetup(root).root)]["available"] is True
    started = []
    sessions = WorkspaceSessions(lambda *args, **kwargs: started.append(args))
    with pytest.raises(DomainError, match="홈 폴더"):
        sessions.open(str(home), str(root))
    assert started == []  # refused before any server starts


@contextmanager
def running(root):
    server = make_server(root, port=0)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield server, f"http://127.0.0.1:{server.server_port}"
    finally:
        server.shutdown()
        server.studio.close()
        server.server_close()
        thread.join(timeout=5)


def test_first_screen_on_the_home_folder_can_open_a_real_project(home):
    project = home / "project"
    ProjectSetup(project).save(config(project))
    with running(home) as (_server, base):
        status, body = request(base, "/api/setup/projects")
        assert status == 200
        listing = json.loads(body)
        token = listing["token"]
        boot = json.loads(request(base, "/api/setup/bootstrap")[1])
        assert boot["settings"]["root_problem"] == project_roots.HOME
        status, body = request(base, "/api/setup/project-register", {"root": str(home)}, token)
        assert status == 400 and "홈 폴더" in body.decode("utf-8")
        assert request(base, "/api/setup/project-register", {"root": str(project)}, token)[0] == 200
        status, body = request(base, "/api/setup/project-open", {"root": str(project)}, token)
        assert status == 200, body
    assert str(home) not in roots()  # the protected first screen is not remembered


def test_source_explorer_and_runs_refuse_a_project_that_became_protected(home, monkeypatch):
    root = home / "project"
    (root / "src").mkdir(parents=True)
    ProjectSetup(root).save(config(root))  # the default "source" module on "."
    explorer = SourceExplorer(root)
    module = explorer.modules()["modules"][0]["id"]
    explorer.listing(module)  # readable while the folder is an ordinary project
    become_home(monkeypatch, root)
    with pytest.raises(DomainError) as refused:
        explorer.listing(module)
    assert refused.value.code == ErrorCode.POLICY_VIOLATION
    runtime = WorkflowRuntime.__new__(WorkflowRuntime)
    runtime.project_root = root
    runtime.store = SimpleNamespace(
        task=lambda task_id: {"id": task_id},
        snapshot=lambda task_id: {"resolved": {"repositories": {"source": {"path": "."}}}},
    )
    with pytest.raises(DomainError) as refused:
        runtime.runners("t1")
    assert refused.value.code == ErrorCode.POLICY_VIOLATION
    assert "홈 폴더" in str(refused.value)
    # A home project that binds only a safe subfolder still does not run.
    runtime.store.snapshot = lambda task_id: {"resolved": {"repositories": {"source": {"path": "src"}}}}
    with pytest.raises(DomainError, match="홈 폴더"):
        runtime.runners("t1")


def test_messages_are_korean():
    for message in (project_roots.HOME, project_roots.MANAGED, project_roots.SECRET):
        assert any("가" <= ch <= "힣" for ch in message)


def test_setup_screen_shows_the_reason_under_the_folder_field(home, tmp_path):
    module = os.environ.get("AGENT_DEV_TEST_PLAYWRIGHT_MODULE")
    executable = os.environ.get("AGENT_DEV_TEST_BROWSER_EXECUTABLE")
    if not module or not executable or not shutil.which("node"):
        pytest.skip("Opt in to installed Playwright/browser; no installation.")
    shots = tmp_path / "shots"
    shots.mkdir()
    with running(home) as (_server, base):
        result = subprocess.run(
            ["node", str(Path(__file__).with_name("project_roots_browser.cjs")), module, executable,
             base, str(shots), str(home / "project")],
            capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=browser_timeout(240), check=False,
        )  # fmt: skip
    assert result.returncode == 0, result.stdout + result.stderr


def test_other_save_paths_refuse_once_the_project_is_protected(home, monkeypatch):
    from agent_dev.adapters import ai_tools_service

    root = home / "project"
    service = ProjectSetup(root)
    service.save(config(root))
    revision = service.read()["profile_version"]
    become_home(monkeypatch, root)
    with pytest.raises(DomainError, match="홈 폴더"):
        service.save(service.read())
    with pytest.raises(DomainError, match="홈 폴더"):
        ai_tools_service.import_project(root, apply=True)
    assert ProjectSetup(root).read()["profile_version"] == revision
    assert ai_tools_service.GlobalAi().read()["revision"] == 0  # refused before anything is written


def test_cli_init_and_app_root_refuse_the_home_folder(home):
    from agent_dev.app import remember_start

    _args, envelope, rejected = execute(["init", "--root", str(home)])
    assert rejected and "홈 폴더" in json.dumps(envelope, ensure_ascii=False)
    assert not (home / ".agent-dev").exists()
    remember_start(home, home)  # `devroster app --root ~` opens but is not remembered
    assert str(home) not in roots()
    project = home / "project"
    project.mkdir()
    remember_start(project, project)
    assert str(ProjectSetup(project).root) in roots()


def test_external_configuration_folder_registers_by_its_source(home):
    from agent_dev.adapters import storage_registry
    from agent_dev.core.cli_home import app_home

    source = home / "project"
    configuration = app_home() / "projects" / "project"
    source.mkdir()
    configuration.mkdir(parents=True)
    storage_registry.register(source, configuration, source / ".agent-dev")
    assert protected_root_problem(configuration) == project_roots.MANAGED
    register_root(configuration)  # the source folder decides, not the managed configuration folder
    assert str(source.resolve()) in roots()


def test_case_variant_of_the_home_folder_is_refused(home):
    variant = home.parent / home.name.upper()
    if not variant.exists():
        pytest.skip("case-sensitive file system")
    assert protected_root_problem(variant) == project_roots.HOME
    assert protected_root_problem(variant / ".SSH") == project_roots.SECRET  # missing: compared by text
    (home / ".ssh").mkdir()
    assert protected_root_problem(variant / ".SSH" / "keys") == project_roots.SECRET


def test_links_into_protected_folders_are_refused(home, tmp_path):
    from agent_dev.core.cli_home import app_home

    (home / ".ssh" / "keys").mkdir(parents=True)
    (app_home() / "cli").mkdir(parents=True)
    links = tmp_path / "links"
    links.mkdir()
    try:
        (links / "keys").symlink_to(home / ".ssh" / "keys", target_is_directory=True)
        (links / "cli").symlink_to(app_home() / "cli", target_is_directory=True)
        (links / "project").symlink_to(home / "project", target_is_directory=True)
    except OSError:
        pytest.skip("symbolic links are not available")
    (home / "project").mkdir()
    assert protected_root_problem(links / "keys") == project_roots.SECRET
    assert protected_root_problem(links / "cli") == project_roots.MANAGED
    if os.name == "nt":
        # Windows drops ".." from the text before the file system sees it (ntpath.realpath too):
        # <links>/project/.. is <links> for every tool, never the home.
        assert protected_root_problem(links / "project" / "..") == protected_root_problem(links)
    else:
        # POSIX follows the link first: <home>/project/.. is the home.
        assert protected_root_problem(links / "project" / "..") == project_roots.HOME
    assert protected_root_problem(links / "project") is None


def test_home_reached_through_a_link_protects_its_real_parents(tmp_path, monkeypatch):
    real = tmp_path / "volume" / "users" / "me"
    real.mkdir(parents=True)
    link = tmp_path / "me"
    try:
        link.symlink_to(real, target_is_directory=True)
    except OSError:
        pytest.skip("symbolic links are not available")
    become_home(monkeypatch, link)
    monkeypatch.setenv("DEVROSTER_HOME", str(tmp_path / "app"))
    assert protected_root_problem(tmp_path / "volume" / "users") == project_roots.HOME
    assert protected_root_problem(real / "work") is None


def test_korean_folder_created_on_save_is_allowed(home):
    root = home / "작업" / "새 프로젝트"
    assert not root.exists()
    ProjectSetup(root).save(config(root))  # create_directories=True makes the folder
    assert root.is_dir()
    register_root(root)
    assert str(ProjectSetup(root).root) in roots()


def test_approval_verification_and_handed_runner_refuse_a_protected_project(
    home, workspace, monkeypatch  # noqa: F811
):
    import subprocess

    runtime = approved(workspace)
    become_home(monkeypatch, workspace)
    started = []
    original = subprocess.Popen

    def counting(*args, **kwargs):
        started.append(args[0] if args else kwargs.get("args"))
        return original(*args, **kwargs)

    monkeypatch.setattr(subprocess, "Popen", counting)
    for call in (
        lambda: runtime.resolve_snapshot("T"),
        lambda: runtime.execute("T", "verify-1", verify=True),
        lambda: runtime.execute("T", "run-1", runner=object()),
    ):
        with pytest.raises(DomainError) as refused:
            call()
        assert refused.value.code == ErrorCode.POLICY_VIOLATION, refused.value
        assert "홈 폴더" in str(refused.value)
    assert started == []  # no git worktree, verification command or AI tool started


def test_external_configuration_folder_opens_and_is_remembered(home):
    from agent_dev.adapters import storage_registry
    from agent_dev.app import remember_start
    from agent_dev.core.cli_home import app_home

    source = home / "external"
    configuration = app_home() / "projects" / "external"
    configuration.mkdir(parents=True)
    ProjectSetup(source).save(config(source))
    storage_registry.register(source, configuration, source / ".agent-dev")
    remember_start(configuration, configuration)
    assert str(ProjectSetup(source).root) in roots()
    current = home / "current"
    ProjectSetup(current).save(config(current))
    sessions = WorkspaceSessions(lambda *args, **kwargs: (_ for _ in ()).throw(RuntimeError("started")))
    with pytest.raises(RuntimeError, match="started"):  # passed every check and tried to start
        sessions.open(str(configuration), str(current))


def test_long_lived_explorer_sees_a_later_protection(home, monkeypatch):
    root = home / "project"
    (root / "src").mkdir(parents=True)
    ProjectSetup(root).save(config(root))
    explorer = SourceExplorer(root)
    module = explorer.modules()["modules"][0]["id"]
    explorer.listing(module)
    become_home(monkeypatch, root)
    with pytest.raises(DomainError):
        explorer.listing(module)  # the same instance (servers keep one) checks again


def test_cli_project_profile_from_the_configuration_folder(home, tmp_path):
    root = home / "work" / "app"
    initialize(root)
    profile = tmp_path / "profile.json"
    # Given the configuration folder (.agent-dev) as --root, "../.." still resolves from the source.
    profile.write_text(json.dumps({"repositories": {"app": {"path": "../.."}}}), encoding="utf-8")
    _args, envelope, rejected = execute(
        ["project", "register", "p2", str(profile), "--root", str(root / ".agent-dev")]
    )
    assert rejected and "홈 폴더" in json.dumps(envelope, ensure_ascii=False)
    profile.write_text(json.dumps({"repositories": ["not", "a", "mapping"]}), encoding="utf-8")
    _args, envelope, rejected = execute(["project", "register", "p3", str(profile), "--root", str(root)])
    assert "AttributeError" not in json.dumps(envelope, ensure_ascii=False)


def test_real_parents_of_a_linked_login_folder_are_refused(home, tmp_path):
    real = tmp_path / "data" / "auth" / "ssh"
    real.mkdir(parents=True)
    try:
        (home / ".ssh").symlink_to(real, target_is_directory=True)
    except OSError:
        pytest.skip("symbolic links are not available")
    (tmp_path / "data" / "other").mkdir()
    assert protected_root_problem(real) == project_roots.SECRET
    assert protected_root_problem(tmp_path / "data" / "auth") == project_roots.SECRET  # holds the keys
    assert protected_root_problem(tmp_path / "data") == project_roots.SECRET
    assert protected_root_problem(tmp_path / "data" / "other") is None


def test_existing_folders_are_compared_by_identity_only(home, tmp_path):
    folder = tmp_path / "Work"
    folder.mkdir()
    assert all(key[0] == "id" for key in project_roots._keys(folder))  # never by case-folded text
    assert all(key[0] == "text" for key in project_roots._keys(tmp_path / "missing"))


def test_a_protected_module_is_refused_before_git_runs(home, monkeypatch):
    from agent_dev.adapters import project_setup

    started = []
    monkeypatch.setattr(project_setup, "git_root", lambda path: started.append(path) or path)
    root = home / "project"
    for path in (str(home), str(home / ".ssh")):
        (home / ".ssh").mkdir(exist_ok=True)
        value = config(root)
        value["modules"] = [dict(value["modules"][0], path=path)]
        with pytest.raises(DomainError):
            ProjectSetup(root).save(value)
    assert started == []


def test_shared_ai_import_checks_modules_before_writing(home, monkeypatch):
    from agent_dev.adapters import ai_tools_service

    root = home / "project"
    (root / "sub").mkdir(parents=True)
    value = config(root)
    value["modules"] = [dict(value["modules"][0]), dict(value["modules"][0], id="sub", path="sub")]
    ProjectSetup(root).save(value)
    monkeypatch.setattr("agent_dev.adapters.cli_auth.auth_probe", lambda *a: pytest.fail("probed"))
    login = home / ".config" / "gh"
    login.parent.mkdir(parents=True)
    try:
        login.symlink_to(root / "sub", target_is_directory=True)  # the module became a login folder
    except OSError:
        pytest.skip("symbolic links are not available")
    with pytest.raises(DomainError, match="로그인 정보"):
        ai_tools_service.import_project(root, apply=True)
    assert ai_tools_service.GlobalAi().read()["revision"] == 0


def test_setup_from_file_and_shared_settings_refuse_a_protected_project(home, monkeypatch, tmp_path):
    from agent_dev.adapters.global_settings import GlobalSettings

    root = home / "project"
    service = ProjectSetup(root)
    service.save(config(root))
    saved = service.read()
    shared = GlobalSettings().save({"limits": {"max_attempts": 7}}, expected_revision=0)
    source = tmp_path / "settings.json"
    source.write_text(json.dumps(saved), encoding="utf-8")
    become_home(monkeypatch, root)
    _args, envelope, rejected = execute(["setup", "--from", str(source), "--root", str(root)])
    assert rejected and "홈 폴더" in json.dumps(envelope, ensure_ascii=False)
    with pytest.raises(DomainError, match="홈 폴더"):
        service.apply_global(shared["revision"], expected_revision=saved["revision"])
    assert service.read()["revision"] == saved["revision"]


def test_cli_profile_from_an_external_configuration_folder(home, tmp_path):
    from agent_dev.adapters import storage_registry
    from agent_dev.core.cli_home import app_home

    source = home / "work" / "external"
    configuration = app_home() / "projects" / "external"
    configuration.mkdir(parents=True)
    source.mkdir(parents=True)
    storage_registry.register(source, configuration, source / ".agent-dev")
    ProjectSetup(source).save(config(source))  # the database lives in the external folder
    profile = tmp_path / "profile.json"
    profile.write_text(json.dumps({"repositories": {"app": {"path": "../.."}}}), encoding="utf-8")
    _args, envelope, rejected = execute(["project", "register", "P9", str(profile), "--root", str(configuration)])
    assert rejected and "홈 폴더" in json.dumps(envelope, ensure_ascii=False)  # resolved from the source


def test_shared_ai_import_checks_the_git_repository_before_writing(home, monkeypatch):
    from agent_dev.adapters import ai_tools_service, project_setup

    root = home / "work" / "project"
    ProjectSetup(root).save(config(root))
    # The home folder turned out to be one Git repository holding the project (dotfiles).
    monkeypatch.setattr(project_setup, "git_root", lambda path: home)
    monkeypatch.setattr("agent_dev.adapters.cli_auth.auth_probe", lambda *a: pytest.fail("probed"))
    with pytest.raises(DomainError, match="홈 폴더"):
        ai_tools_service.import_project(root, apply=True)
    assert ai_tools_service.GlobalAi().read()["revision"] == 0
