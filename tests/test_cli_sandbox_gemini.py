"""T-73 1c-2b: Gemini's approved steps wired into the OS isolation (every OS; the real tool runs in
test_cli_sandbox_os). Its home read only, this call's own policy, settings and ignore files read
again, its own sandbox off inside ours, the stops that never fall back to an unisolated run, and
the --help check run through the call's own lifecycle (lease, parent, grandchildren)."""

import os
import subprocess
import sys
import time
from types import SimpleNamespace

import pytest
from process_helpers import GONE_WAIT, alive, cleanup_record, recorded_pid, wait_gone
from screen_port_checks import refuses_screens

from agent_dev.adapters import cli_sandbox, gate_sandbox
from agent_dev.adapters import sandbox_cli_home as H
from agent_dev.adapters.cli_sandbox import CliSandboxRefused
from agent_dev.domain.errors import DomainError, ErrorCode
from agent_dev.domain.runner_failure import failure
from agent_dev.runners import process as lifecycle
from tests.test_cli_process_lifecycle import lease_db, spawner

posix = pytest.mark.skipif(os.name == "nt", reason="POSIX groups and signals; Windows uses the Job object")
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def test_gemini_is_isolated_like_claude_and_codex_is_still_not(monkeypatch):
    maker = object()
    monkeypatch.setattr(gate_sandbox, "available", lambda: ("sandbox-exec", ""))
    isolated = cli_sandbox.decide("require", "gemini_cli", maker)
    assert isolated.state == "isolated" and "홈에는 쓰지 않고" in isolated.note
    assert cli_sandbox.decide("prefer", "claude_cli", maker).note == cli_sandbox.ISOLATED.format(provider="claude_cli")
    with pytest.raises(CliSandboxRefused, match="아직 격리해 실행할 수 없어"):
        cli_sandbox.decide("require", "codex_cli", maker)
    monkeypatch.setattr(gate_sandbox, "available", lambda: (None, "bwrap 없음"))
    with pytest.raises(CliSandboxRefused, match="bwrap 없음"):
        cli_sandbox.decide("require", "gemini_cli", maker)
    assert cli_sandbox.decide("prefer", "gemini_cli", maker).state == "unisolated"


def test_the_runner_options_give_gemini_its_isolation_maker(monkeypatch):
    monkeypatch.setattr(gate_sandbox, "spec_maker", lambda *a, **k: ("MAKER", k["kind"]))
    monkeypatch.setattr(gate_sandbox, "project_checks", lambda *a: pytest.fail("checks are Claude's"))
    options = cli_sandbox.runner_options({"cli_sandbox": "prefer"}, None, None, "gemini_cli")
    assert options == {"project_checks": [], "cli_sandbox": "prefer", "cli_spec": ("MAKER", "cli")}
    assert cli_sandbox.runner_options({"cli_sandbox": "off"}, None, None, "gemini_cli")["cli_spec"] is None
    assert cli_sandbox.runner_options({"cli_sandbox": "require"}, None, None, "codex_cli")["cli_spec"] is None


def places(tmp_path):
    root = tmp_path.resolve()
    home = root / "mgmt" / "cli" / "gemini"
    (home / ".gemini").mkdir(parents=True)
    (home / ".gemini" / "oauth_creds.json").write_text("LOGIN", encoding="utf-8")
    (home / ".gemini" / "settings.json").write_text("{}", encoding="utf-8")
    call = root / "mgmt" / "cli" / "gemini-run" / "0123456789abcdef"
    call.mkdir(parents=True)
    inputs = tuple(call / name for name in ("policy.toml", "settings.json", "sensitive.ignore"))
    for path in inputs:
        path.write_text("X", encoding="utf-8")
    work = root / "worktrees" / "T" / "src"
    work.mkdir(parents=True)
    runner = SimpleNamespace(workspace_path=str(work), timeout_seconds=30, read_only_dirs=[], cli_inputs=inputs)
    command = ["/bin/gemini", "--admin-policy", str(inputs[0]), "--prompt", "x"]
    env = {"GEMINI_CLI_HOME": str(home), "GEMINI_CLI_SYSTEM_SETTINGS_PATH": str(inputs[1]), "PATH": "/bin",
           "GEMINI_SANDBOX": "docker", "SEATBELT_PROFILE": "permissive-open"}  # fmt: skip

    def maker(network, timeout, **cli):
        made.append(cli)
        return gate_sandbox.spec_for({}, bindings={"src": {"worktree": str(work)}}, locations=None, home=root / "h",
                                     management=root / "mgmt", default_home=root / "d", kind="cli", network=network,
                                     timeout=timeout, **cli)  # fmt: skip

    made: list = []
    return SimpleNamespace(root=root, home=home, inputs=inputs, work=work, runner=runner, command=command, env=env,
                           maker=maker, made=made)  # fmt: skip


def wrapped(monkeypatch, seen):
    def wrap(command, spec, *, env, cwd):
        seen.append((spec, env, cwd))
        return gate_sandbox.Wrapped(["SANDBOX", *command], {"state": "isolated"})

    monkeypatch.setattr(gate_sandbox, "wrap", wrap)


def test_the_final_isolation_reads_the_call_s_files_and_turns_gemini_s_own_sandbox_off(tmp_path, monkeypatch):
    p, seen = places(tmp_path), []
    wrapped(monkeypatch, seen)
    argv, env = cli_sandbox.wrapper(p.maker, p.runner, "gemini_cli")(p.command, p.env)
    assert argv == ["SANDBOX", *p.command]
    assert env["GEMINI_SANDBOX"] == "false" and env["SANDBOX"] == env["SEATBELT_PROFILE"] == ""
    assert env["DISABLE_AUTOUPDATER"] == "1" and seen[0][1] == env and seen[0][2] == str(p.work)
    spec = seen[0][0]
    assert spec.mode == "require" and spec.network and not spec.refused and spec.app_tool == "gemini"
    assert spec.app_own == "" and spec.app_hidden == ()
    assert {os.path.realpath(x) for x in p.inputs} <= set(spec.readable)
    assert str(p.home / ".gemini" / "oauth_creds.json") in spec.app_read
    assert p.made[0]["app_tool"] == "gemini" and "app_own" not in p.made[0]
    assert p.runner.cli_home == str(p.home) and p.runner.cli_tool == "gemini"
    refuses_screens(spec)  # T-182 D24
    probe = ["/bin/gemini", "--help"]  # the check names no policy: the settings file must still be this call's
    assert cli_sandbox.wrapper(p.maker, p.runner, "gemini_cli")(probe, p.env)[0] == ["SANDBOX", *probe]


def test_claude_is_told_it_is_claude(tmp_path, monkeypatch):
    made, seen = [], []
    wrapped(monkeypatch, seen)
    home = tmp_path.resolve() / "cli" / "claude"
    home.mkdir(parents=True)
    work = tmp_path.resolve() / "w" / "T" / "src"
    work.mkdir(parents=True)
    runner = SimpleNamespace(workspace_path=str(work), timeout_seconds=30, read_only_dirs=[])
    maker = lambda network, timeout, **cli: made.append(cli) or gate_sandbox.Spec(mode="require")
    cli_sandbox.wrapper(maker, runner)(["/bin/claude"], {"CLAUDE_CONFIG_DIR": str(home)})
    assert made[0]["app_tool"] == "claude" and made[0]["app_own"] and runner.cli_tool == "claude"


def test_anything_that_does_not_match_this_call_stops_the_step(tmp_path, monkeypatch):
    p, seen = places(tmp_path), []
    wrapped(monkeypatch, seen)
    never = lambda network, timeout, **cli: pytest.fail("no isolation is built")
    with pytest.raises(CliSandboxRefused, match="격리할 수 없는 AI CLI"):  # refused before its maker
        cli_sandbox.wrapper(never, p.runner, "codex_cli")(p.command, p.env)
    with pytest.raises(CliSandboxRefused, match="격리할 수 없는 AI CLI"):
        cli_sandbox.wrapper(never, p.runner, "")(p.command, p.env)
    other = SimpleNamespace(**dict(vars(p.runner), cli_inputs=()))
    with pytest.raises(CliSandboxRefused, match="무시 파일이 없음"):
        cli_sandbox.wrapper(never, other, "gemini_cli")(p.command, p.env)
    elsewhere = SimpleNamespace(**dict(vars(p.runner), cli_inputs=(*p.inputs[:2], p.root / "x" / "i")))
    with pytest.raises(CliSandboxRefused, match="무시 파일이 없음"):  # not one call's folder
        cli_sandbox.wrapper(never, elsewhere, "gemini_cli")(p.command, p.env)
    with pytest.raises(CliSandboxRefused, match="가리키지 않음"):
        cli_sandbox.wrapper(never, p.runner, "gemini_cli")(["/bin/gemini", "--admin-policy", "/other.toml"], p.env)
    with pytest.raises(CliSandboxRefused, match="가리키지 않음"):
        cli_sandbox.wrapper(never, p.runner, "gemini_cli")(p.command, dict(p.env, GEMINI_CLI_SYSTEM_SETTINGS_PATH="/s"))
    with pytest.raises(CliSandboxRefused, match="GEMINI_CLI_HOME"):
        cli_sandbox.wrapper(never, p.runner, "gemini_cli")(p.command, {"GEMINI_CLI_SYSTEM_SETTINGS_PATH": str(p.inputs[1])})
    refusing = lambda network, timeout, **cli: gate_sandbox.Spec(mode="require", refused="바뀐 작업 폴더")
    monkeypatch.undo()
    with pytest.raises(CliSandboxRefused, match="바뀐 작업 폴더"):
        cli_sandbox.wrapper(refusing, p.runner, "gemini_cli")(p.command, p.env)


def test_a_home_file_changed_while_the_isolation_is_made_stops_the_step(tmp_path, monkeypatch):
    p = places(tmp_path)

    def wrap(command, spec, *, env, cwd):
        (p.home / ".gemini" / ".env").write_text("GEMINI_API_KEY=x", encoding="utf-8")  # not in the rules made
        return gate_sandbox.Wrapped(["SANDBOX", *command], {"state": "isolated"})

    monkeypatch.setattr(gate_sandbox, "wrap", wrap)
    with pytest.raises(CliSandboxRefused, match="바뀜"):
        cli_sandbox.wrapper(p.maker, p.runner, "gemini_cli")(p.command, p.env)


@pytest.mark.skipif(os.name == "nt", reason="links")
def test_a_linked_login_file_is_removed_before_and_after_an_isolated_gemini(tmp_path, monkeypatch):
    p = places(tmp_path)
    target = tmp_path / "zshrc"
    target.write_text("MINE", encoding="utf-8")
    (p.home / ".gemini" / "oauth_creds.json").unlink()
    (p.home / ".gemini" / "oauth_creds.json").symlink_to(target)
    never = lambda network, timeout, **cli: pytest.fail("no isolation is built")
    with pytest.raises(CliSandboxRefused, match="일반 파일이 아님|oauth_creds"):
        cli_sandbox.wrapper(never, p.runner, "gemini_cli")(p.command, p.env)
    assert not (p.home / ".gemini" / "oauth_creds.json").exists() and target.read_text(encoding="utf-8") == "MINE"
    (p.home / ".gemini" / "mcp-oauth-tokens.json").symlink_to(target)  # made by the run
    with pytest.raises(CliSandboxRefused, match="Gemini 로그인 파일") as refused:
        cli_sandbox.check_after(SimpleNamespace(cli_home=str(p.home), cli_tool="gemini"))
    assert "Claude" not in str(refused.value) and H.gemini_login_problem(p.home) == ""
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "oauth_creds.json").write_text("THEIRS", encoding="utf-8")
    moved = p.home / ".gemini-moved"
    os.rename(p.home / ".gemini", moved)
    (p.home / ".gemini").symlink_to(outside)  # the folder itself swapped for a link
    with pytest.raises(CliSandboxRefused):
        cli_sandbox.check_after(SimpleNamespace(cli_home=str(p.home), cli_tool="gemini"))
    assert not (p.home / ".gemini").exists() and (outside / "oauth_creds.json").read_text(encoding="utf-8") == "THEIRS"
    os.link(moved / "settings.json", tmp_path / "shared")
    os.rename(moved, p.home / ".gemini")
    assert H.gemini_login_problem(p.home).endswith("settings.json")  # a hard link to a file elsewhere


@pytest.mark.skipif(os.name == "nt", reason="links")
def test_a_home_that_is_a_link_is_refused_and_nothing_elsewhere_is_removed(tmp_path, monkeypatch):
    """1c-2b review (high): a home made a link would lead the removal into another folder."""
    p = places(tmp_path)
    elsewhere = tmp_path / "elsewhere"
    os.rename(p.home, elsewhere)
    shared = tmp_path / "shared"
    os.link(elsewhere / ".gemini" / "settings.json", shared)  # a hard link: removed if seen through the link
    p.home.symlink_to(elsewhere)
    never = lambda network, timeout, **cli: pytest.fail("no isolation is built")
    with pytest.raises(CliSandboxRefused, match="링크"):
        cli_sandbox.wrapper(never, p.runner, "gemini_cli")(p.command, p.env)
    assert (elsewhere / ".gemini" / "settings.json").exists() and H.gemini_quarantine(p.home) == []
    with pytest.raises(CliSandboxRefused, match="링크"):
        cli_sandbox.check_after(SimpleNamespace(cli_home=str(p.home), cli_tool="gemini"))
    assert (elsewhere / ".gemini" / "settings.json").exists()
    claude = tmp_path / "cli2" / "claude"
    claude.parent.mkdir()
    claude.symlink_to(elsewhere)
    with pytest.raises(CliSandboxRefused, match="링크"):
        cli_sandbox.wrapper(never, p.runner)(["/bin/claude"], {"CLAUDE_CONFIG_DIR": str(claude)})


def test_the_command_names_exactly_this_call_s_policy_and_only_the_check_names_none(tmp_path, monkeypatch):
    p, seen = places(tmp_path), []
    wrapped(monkeypatch, seen)
    wrap = cli_sandbox.wrapper(p.maker, p.runner, "gemini_cli")
    for command in (["/bin/gemini", f"--admin-policy={p.inputs[0]}", "--prompt", "x"],  # the joined form
                    ["/bin/gemini", "--prompt", "x"],  # a call without the policy
                    ["/bin/gemini", "--help", "--prompt", "x"],  # not the bare check
                    [*p.command, "--admin-policy", str(p.inputs[0])]):  # fmt: skip
        with pytest.raises(CliSandboxRefused, match="가리키지 않음"):
            wrap(command, p.env)
    assert wrap(p.command, p.env)[0][1:] == p.command and wrap(["/bin/gemini", "--help"], p.env)


def test_a_gemini_failure_inside_the_isolation_keeps_its_code_and_says_the_home_was_not_written():
    said = cli_sandbox.isolated_failure(failure("unknown", "gemini_cli", code=ErrorCode.POLICY_VIOLATION), "gemini_cli")
    assert said.kind == "unknown" and said.code == ErrorCode.POLICY_VIOLATION
    assert "홈에 쓰지 못해" in str(said) and "격리 밖에서 다시 호출하지 않았" in str(said) and "키체인" in str(said)
    login = DomainError(ErrorCode.AUTH_REQUIRED, "Gemini 로그인이 필요합니다.")
    again = cli_sandbox.isolated_failure(login, "gemini_cli")
    assert type(again) is DomainError and again.code == ErrorCode.AUTH_REQUIRED and again.retryable == login.retryable
    assert str(again).startswith(str(login)) and "ADC" in str(again)
    claude = cli_sandbox.isolated_failure(failure("unknown", "claude_cli", code=ErrorCode.POLICY_VIOLATION))
    assert "홈에 쓰지 못해" not in str(claude)


def test_linux_makes_gemini_s_home_and_the_call_s_folder_read_only_after_every_bind(tmp_path):
    p = places(tmp_path)
    spec = p.maker(True, 30, app_home=str(p.home), readable=[str(x) for x in p.inputs], app_tool="gemini")
    assert not spec.refused, spec.refused
    args = gate_sandbox.bwrap_args(spec, environ={}, uid=None)
    remounted = [args[i + 1] for i, a in enumerate(args) if a == "--remount-ro"]
    assert remounted == [spec.app_home, os.path.realpath(p.root / "mgmt" / "cli")]
    first = args.index("--remount-ro")
    assert all(a != "--ro-bind" and a != "--tmpfs" for a in args[first:])  # after every bind
    assert "/tmp" not in remounted and "/dev/shm" not in remounted
    claude = p.maker(True, 30, app_home=str(p.home))
    assert "--remount-ro" not in gate_sandbox.bwrap_args(claude, environ={}, uid=None)


# --- the --help check through the call's own lifecycle (1c-2a review, low) ----------------------


def probe_runner(tmp_path, grant=None):
    return SimpleNamespace(process_env={"PATH": os.environ.get("PATH", "")}, workspace_path=str(tmp_path),
                           timeout_seconds=30, lease_config=grant, process_registry_path=str(tmp_path / "reg.json"),
                           call_started=False, _keep_usage=lambda out: pytest.fail("a check counts no usage"))  # fmt: skip


def registry_empty(tmp_path):
    import json

    path = tmp_path / "reg.json"
    data = json.loads(path.read_text(encoding="utf-8") or "{}") if path.exists() else {}
    return not (data.get("processes") if isinstance(data, dict) else data)


@posix
def test_a_check_leaves_no_grandchild_and_is_not_a_call(tmp_path):
    record = tmp_path / "grandchild.json"
    runner = probe_runner(tmp_path)
    try:
        run = lifecycle.launch(runner, [sys.executable, "-c", spawner(record)], kind="gemini_help", task_id="T",
                               phase="p", input_text="", env=dict(runner.process_env), probe=True, timeout=20)  # fmt: skip
        assert run.returncode == 0 and "done" in run.stdout
        assert wait_gone([recorded_pid(record)]) and runner.call_started is False and registry_empty(tmp_path)
    finally:
        cleanup_record(record)


@posix
def test_a_check_ends_when_its_lease_is_lost(tmp_path):
    import sqlite3

    record, db = tmp_path / "grandchild.json", tmp_path / "lease.db"
    lease_db(db, time.time() + 600)
    runner = probe_runner(tmp_path, {"db": str(db), "resource": "r", "holder": "h", "token": 1})

    def expire(stream, text):
        if text == "ready\n":
            with sqlite3.connect(db) as connection:
                connection.execute("UPDATE leases SET expires_at=0")

    try:
        run = lifecycle.launch(runner, [sys.executable, "-c", spawner(record, then="hang")], kind="gemini_help",
                               task_id="T", phase="p", input_text="", env=dict(runner.process_env), probe=True,
                               timeout=25, on_line=expire)  # fmt: skip
        assert wait_gone([recorded_pid(record)]) and runner.call_started is False and run.returncode != 0
    finally:
        cleanup_record(record)


@posix
def test_a_check_ends_when_devroster_dies(tmp_path):
    record, db = tmp_path / "grandchild.json", tmp_path / "lease.db"
    lease_db(db, time.time() + 600)
    helper = (
        "import os, sys\nfrom types import SimpleNamespace\nfrom agent_dev.runners import process\n"
        f"runner = SimpleNamespace(process_env={{'PATH': os.environ.get('PATH', '')}}, workspace_path={str(tmp_path)!r},"
        f" timeout_seconds=60, process_registry_path={str(tmp_path / 'reg.json')!r}, call_started=False,"
        f" _keep_usage=None, lease_config={{'db': {str(db)!r}, 'resource': 'r', 'holder': 'h', 'token': 1}})\n"
        f"process.launch(runner, [sys.executable, '-c', {spawner(record, then='hang')!r}], kind='gemini_help',"
        " task_id='T', phase='p', input_text='', env=dict(runner.process_env), probe=True, timeout=60)\n"
    )
    env = {"PATH": os.environ.get("PATH", ""), "PYTHONPATH": ROOT, "DEVROSTER_HOME": os.environ.get("DEVROSTER_HOME", "")}
    parent = subprocess.Popen([sys.executable, "-c", helper], cwd=str(tmp_path), env=env)
    try:
        deadline = time.monotonic() + 30
        while not record.exists():
            assert time.monotonic() < deadline and parent.poll() is None
            time.sleep(0.02)
        assert alive(recorded_pid(record))
        parent.kill()
        parent.wait()
        assert wait_gone([recorded_pid(record)], timeout=GONE_WAIT + 5)
    finally:
        if parent.poll() is None:
            parent.kill()
            parent.wait()
        cleanup_record(record)
