"""T-73 1b-2b: Claude's approved steps wired into the OS isolation (every OS; the real tool runs in
test_cli_sandbox_os). The decision before the CLI, the final isolation right before the process,
the order guard -> isolation -> CLI, and the stops that never fall back to an unisolated run."""

import os
import sys
from types import SimpleNamespace

import pytest
from screen_port_checks import refuses_screens

from agent_dev.adapters import cli_sandbox, gate_sandbox
from agent_dev.adapters import sandbox_cli_home as H
from agent_dev.adapters.cli_sandbox import CliSandboxRefused
from agent_dev.domain.errors import DomainError, ErrorCode
from agent_dev.domain.runner_failure import failure
from agent_dev.runners import process


def test_claude_is_isolated_where_the_tool_runs_and_never_quietly_otherwise(monkeypatch):
    maker = object()
    monkeypatch.setattr(gate_sandbox, "available", lambda: ("sandbox-exec", ""))
    assert cli_sandbox.decide("prefer", "claude_cli", maker).state == "isolated"
    assert cli_sandbox.decide("require", "claude_cli", maker).state == "isolated"
    assert cli_sandbox.decide("off", "claude_cli", maker).state == "off"
    monkeypatch.setattr(gate_sandbox, "available", lambda: (None, "bwrap 없음"))
    unisolated = cli_sandbox.decide("prefer", "claude_cli", maker)
    assert unisolated.state == "unisolated" and "bwrap 없음" in unisolated.note
    with pytest.raises(CliSandboxRefused) as refused:
        cli_sandbox.decide("require", "claude_cli", maker)
    assert "bwrap 없음" in str(refused.value) and refused.value.code == ErrorCode.POLICY_VIOLATION


def places(tmp_path):
    root = tmp_path.resolve()
    home = root / "mgmt" / "cli" / "claude"
    home.mkdir(parents=True)
    work = root / "worktrees" / "T" / "src"
    work.mkdir(parents=True)
    settings = root / "mgmt" / "cli" / "claude-settings" / "abc.json"
    settings.parent.mkdir()
    settings.write_text("{}", encoding="utf-8")
    skills = root / "skills"
    skills.mkdir()
    runner = SimpleNamespace(workspace_path=str(work), timeout_seconds=30, read_only_dirs=[skills, root / "gone"])
    return root, home, work, settings, runner


def test_the_final_isolation_narrows_the_home_and_reads_the_settings_again(tmp_path, monkeypatch):
    root, home, work, settings, runner = places(tmp_path)
    made, seen = [], []

    def maker(network, timeout, **cli):
        made.append((network, timeout, cli))
        return gate_sandbox.spec_for({}, bindings={"src": {"worktree": str(work)}}, locations=None, home=root / "h",
                                     management=root / "mgmt", default_home=root / "d", kind="cli", network=network,
                                     timeout=timeout, **cli)  # fmt: skip

    def wrap(command, spec, *, env, cwd):
        seen.append((spec, env, cwd))
        return gate_sandbox.Wrapped(["SANDBOX", *command], {"state": "isolated"})

    monkeypatch.setattr(gate_sandbox, "wrap", wrap)
    command = ["/bin/claude", "--print", "--settings", str(settings)]
    argv, env = cli_sandbox.wrapper(maker, runner)(command, {"CLAUDE_CONFIG_DIR": str(home), "PATH": "/bin"})
    assert argv == ["SANDBOX", *command] and env["DISABLE_AUTOUPDATER"] == "1"
    spec, wrapped_env, cwd = seen[0]
    assert spec.mode == "require" and spec.network and not spec.refused  # the CLI's mode, not verification's
    assert spec.app_own == H.session_folder(str(home), work) and os.path.isdir(spec.app_own)
    assert str(settings) in spec.readable and str(root / "skills") in spec.readable and cwd == str(work)
    assert made[0][2]["app_home"] == str(home) and wrapped_env["DISABLE_AUTOUPDATER"] == "1"
    refuses_screens(spec)  # T-182 D24


def test_anything_that_cannot_be_built_stops_the_step(tmp_path, monkeypatch):
    root, home, _work, _settings, runner = places(tmp_path)
    env = {"CLAUDE_CONFIG_DIR": str(home)}
    runner.workspace_path = str(root / "worktrees" / "A" / "1-r")
    os.makedirs(runner.workspace_path)
    (root / "worktrees" / "A-1" / "r").mkdir(parents=True)  # its sessions would share the folder
    maker = lambda network, timeout, **cli: gate_sandbox.Spec(mode="require", refused="바뀐 작업 폴더")
    wrap = cli_sandbox.wrapper(maker, runner)
    with pytest.raises(CliSandboxRefused, match="세션 폴더 이름이 같음"):
        wrap(["/bin/claude"], env)
    (root / "worktrees" / "A-1" / "r").rmdir()
    with pytest.raises(CliSandboxRefused, match="바뀐 작업 폴더"):  # a refused spec runs nothing
        wrap(["/bin/claude"], env)
    with pytest.raises(CliSandboxRefused, match="CLAUDE_CONFIG_DIR"):
        wrap(["/bin/claude"], {})
    monkeypatch.setattr(H, "session_folder", lambda home, cwd: "")
    with pytest.raises(CliSandboxRefused, match="경로가 길어"):
        wrap(["/bin/claude"], env)


def test_the_guard_stays_outside_the_isolation(tmp_path, monkeypatch):
    seen = []
    monkeypatch.setattr(process, "run_cli", lambda command, **kwargs: seen.append(command) or SimpleNamespace(stats={}))
    runner = SimpleNamespace(process_env={}, workspace_path=str(tmp_path), timeout_seconds=5, _keep_usage=None,
                             lease_config={"db": "d", "resource": "r", "holder": "h", "token": 1},
                             cli_wrap=lambda command, env: (["SANDBOX", "-p", "P", *command], dict(env, W="1")))  # fmt: skip
    process.launch(runner, [sys.executable, "-c", "0"], kind="claude_cli", task_id="T", phase="p",
                   input_text="", env={"PATH": os.environ.get("PATH", "")})  # fmt: skip
    command = seen[0]
    assert command[:3] == [sys.executable, "-E", "-s"] and command[3].endswith("process_guard.py")  # T-137
    assert command[command.index("--") + 1 :][:3] == ["SANDBOX", "-p", "P"]
    runner.cli_wrap, runner.lease_config = None, None
    process.launch(runner, [sys.executable, "-c", "0"], kind="claude_cli", task_id="T", phase="p",
                   input_text="", env={"PATH": os.environ.get("PATH", "")})  # fmt: skip
    assert seen[1] == [os.path.realpath(sys.executable), "-c", "0"] or seen[1][1:] == ["-c", "0"]  # off: as before


def test_a_failure_inside_the_isolation_keeps_its_kind_and_says_what_to_do():
    original = failure("login", "claude_cli", code=ErrorCode.AUTH_REQUIRED)
    said = cli_sandbox.isolated_failure(original)
    assert said.kind == "login" and said.code == ErrorCode.AUTH_REQUIRED and str(said).startswith(str(original))
    assert "격리 밖에서 다시 호출하지 않았" in str(said) and "off" in str(said)
    assert isinstance(said, DomainError)


def test_an_isolated_call_leaves_an_event_even_when_it_fails():
    from agent_dev.adapters.runner_registry import CapabilityRunnerRegistry

    events = []
    repository = SimpleNamespace(event=lambda *args: events.append(args))
    runner = SimpleNamespace(isolation=cli_sandbox.Decision("isolated", "x"), isolation_note="")
    registry = CapabilityRunnerRegistry([], SimpleNamespace(repository=repository))
    candidate = SimpleNamespace(runner=runner, connection=SimpleNamespace(connection_id="c"))
    request = SimpleNamespace(task=SimpleNamespace(task_id="T"), phase_id="developer")
    registry._note_isolation(candidate, request, "phase")
    assert events == [("T", "CliSandboxIsolated", {"provider": "c", "purpose": "phase", "node": "developer"})]


def test_another_project_s_sessions_in_the_same_folder_stop_the_step(tmp_path, monkeypatch):
    """``my app`` and ``my-app`` worktrees of two projects name one session folder."""
    import json

    root, home, work, _settings, runner = places(tmp_path)
    own = H.session_folder(str(home), work)
    os.makedirs(own)
    with open(os.path.join(own, "a.jsonl"), "w", encoding="utf-8") as handle:
        handle.write(json.dumps({"type": "user", "cwd": str(work)}) + "\n")
    assert H.foreign_session(own, work) == ""
    with open(os.path.join(own, "b.jsonl"), "w", encoding="utf-8") as handle:
        handle.write(json.dumps({"type": "user", "cwd": str(root / "other project" / "src")}) + "\n")
    assert H.foreign_session(own, work).endswith("b.jsonl")
    maker = lambda network, timeout, **cli: pytest.fail("no isolation is built")
    with pytest.raises(CliSandboxRefused, match="다른 작업 폴더의 대화 기록"):
        cli_sandbox.wrapper(maker, runner)(["/bin/claude"], {"CLAUDE_CONFIG_DIR": str(home)})


@pytest.mark.skipif(os.name == "nt", reason="links")
def test_a_login_file_turned_into_a_link_is_removed_and_stops_the_step(tmp_path):
    home = tmp_path / "claude"
    (home / "backups").mkdir(parents=True)
    (home / ".credentials.json").write_text("LOGIN", encoding="utf-8")
    target = tmp_path / "zshrc"
    target.write_text("MINE", encoding="utf-8")
    assert H.login_problem(home) == ""
    (home / ".claude.json").symlink_to(target)
    work = tmp_path / "work.txt"
    work.write_text("W", encoding="utf-8")
    os.link(work, home / "backups" / ".claude.json.backup.1")  # a hard link to a worktree file
    runner = SimpleNamespace(cli_home=str(home))
    with pytest.raises(CliSandboxRefused, match="링크"):
        cli_sandbox.check_after(runner)
    assert H.login_problem(home) == "" and not (home / ".claude.json").exists()
    assert target.read_text(encoding="utf-8") == "MINE" and work.read_text(encoding="utf-8") == "W"  # targets untouched
    assert (home / ".credentials.json").read_text(encoding="utf-8") == "LOGIN"
    cli_sandbox.check_after(SimpleNamespace())  # not isolated: nothing to check


def test_a_session_folder_is_claimed_by_one_working_folder(tmp_path):
    home = tmp_path / "cli" / "claude"
    home.mkdir(parents=True)
    own = str(home / "projects" / "-x")
    assert H.claim_session(home, own, tmp_path / "a") == "" and H.claim_session(home, own, tmp_path / "a") == ""
    assert "이름이 같음" in H.claim_session(home, own, tmp_path / "b")
    assert (tmp_path / "cli" / "claude-session-owners" / "-x").read_text(encoding="utf-8") == os.path.realpath(tmp_path / "a")


def test_the_failure_wording_names_the_keychain_only_for_a_login_failure():
    login = cli_sandbox.isolated_failure(failure("login", "claude_cli", code=ErrorCode.AUTH_REQUIRED))
    other = cli_sandbox.isolated_failure(failure("unknown", "claude_cli", code=ErrorCode.POLICY_VIOLATION))
    assert "키체인" in str(login) and "키체인" not in str(other) and "격리 밖에서 다시 호출하지 않았" in str(other)


def test_a_refused_isolation_is_recorded_as_refused_not_as_a_run():
    from agent_dev.adapters.runner_registry import CapabilityRunnerRegistry

    events = []
    registry = CapabilityRunnerRegistry([], SimpleNamespace(repository=SimpleNamespace(event=lambda *a: events.append(a))))
    runner = SimpleNamespace(isolation=cli_sandbox.Decision("refused", "x"), isolation_note="")
    registry._note_isolation(SimpleNamespace(runner=runner, connection=SimpleNamespace(connection_id="c")),
                             SimpleNamespace(task=SimpleNamespace(task_id="T"), phase_id="p"), "phase")  # fmt: skip
    assert events[0][1] == "CliSandboxRefused"


@pytest.mark.skipif(os.name == "nt", reason="links")
def test_every_linked_entry_is_removed_and_a_lock_folder_is_left_alone(tmp_path):
    home = tmp_path / "claude"
    home.mkdir()
    (home / ".claude.json.lock" / "sub").mkdir(parents=True)  # a lock folder: not a problem, never removed
    (home / ".claude.json.lock" / "sub" / "f").write_text("x", encoding="utf-8")
    outside = tmp_path / "outside"
    outside.mkdir()
    (home / ".credentials.json").symlink_to(outside / "c")
    (home / "backups").symlink_to(outside)  # the backups folder itself made a link
    os.mkfifo(home / ".claude.json")
    assert H.login_problem(home)
    removed = H.quarantine(home)
    assert len(removed) == 3 and H.login_problem(home) == "" and (home / ".claude.json.lock" / "sub" / "f").exists()
    assert outside.is_dir()


@pytest.mark.skipif(os.name == "nt", reason="links")
def test_a_backups_folder_swapped_for_a_link_just_before_it_is_opened_is_never_entered(tmp_path, monkeypatch):
    """T-157 2a review P3: the swap lands between the home's listing and the open of backups."""
    home = tmp_path / "claude"
    (home / "backups").mkdir(parents=True)
    user = tmp_path / "user-home"
    user.mkdir()
    (user / ".claude.json").write_text("로그인\n", encoding="utf-8")
    os.link(user / ".claude.json", user / "keep")  # the user's own hard link: "bad" in a backups folder
    real_open, swapped = os.open, []

    def open_after_swap(path, flags, *args, **kwargs):
        if path == "backups" and kwargs.get("dir_fd") is not None and not swapped:
            swapped.append(path)
            os.rename(home / "backups", home / "backups-moved")
            os.symlink(user, home / "backups", target_is_directory=True)
        return real_open(path, flags, *args, **kwargs)

    monkeypatch.setattr(os, "open", open_after_swap)
    removed = H.quarantine(home)
    monkeypatch.undo()
    assert swapped and removed == []
    assert (user / ".claude.json").read_text(encoding="utf-8") == "로그인\n" and (user / "keep").exists()


@pytest.mark.skipif(os.name == "nt", reason="links")
def test_a_backups_folder_swapped_for_a_link_mid_quarantine_removes_nothing_elsewhere(tmp_path, monkeypatch):
    """T-157 1-4: the removal of a bad backup goes through the folder it looked in, never through a
    backups folder a leftover process swapped for a link to the user's home meanwhile."""
    home = tmp_path / "claude"
    (home / "backups").mkdir(parents=True)
    (tmp_path / "shared").write_text("x", encoding="utf-8")
    os.link(tmp_path / "shared", home / "backups" / ".claude.json")  # a hard link: bad, to be removed
    user = tmp_path / "user-home"
    user.mkdir()
    (user / ".claude.json").write_text("로그인\n", encoding="utf-8")
    real_stat, real_lstat, swapped = os.stat, os.lstat, []

    def swap_once(path):
        if not swapped and os.path.basename(path) == ".claude.json":
            swapped.append(path)
            os.rename(home / "backups", home / "backups-moved")
            os.symlink(user, home / "backups", target_is_directory=True)

    def stat(path, *args, **kwargs):
        result = real_stat(path, *args, **kwargs)
        if kwargs.get("dir_fd") is not None:
            swap_once(path)
        return result

    def lstat(path, *args, **kwargs):
        result = real_lstat(path, *args, **kwargs)
        if "backups" in str(path):
            swap_once(str(path))
        return result

    monkeypatch.setattr(os, "stat", stat)
    monkeypatch.setattr(os, "lstat", lstat)
    H.quarantine(home)
    monkeypatch.undo()
    assert swapped and (user / ".claude.json").read_text(encoding="utf-8") == "로그인\n"
