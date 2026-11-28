"""`<cli> --help` checks cached per executable, arguments, cwd and environment (T-36).

Fake CLIs are small shell scripts that count their runs in a file; these are unit tests of
runners.common.cli_help, not of a product path (only Gemini's preflight uses it, with no cwd).
"""

import os
import subprocess
import threading
from pathlib import Path
from types import SimpleNamespace

import pytest

from agent_dev.domain.errors import DomainError, ErrorCode
from agent_dev.runners import common
from agent_dev.runners.common import HELP_CACHE_SIZE, clear_cli_help_cache, cli_help

posix_only = pytest.mark.skipif(os.name == "nt", reason="shell-script fake CLIs")


def fake_cli(path: Path, counter: Path, output="--admin-policy", code=0, delay=0.0):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        "#!/bin/sh\n"
        f'echo run >> "{counter}"\n'
        + (f"sleep {delay}\n" if delay else "")
        + f'echo "{output} $0 $PWD"\n'
        f"exit {code}\n",
        encoding="utf-8",
    )
    path.chmod(0o755)
    return path


def runs(counter: Path) -> int:
    return len(counter.read_text(encoding="utf-8").splitlines()) if counter.exists() else 0


@pytest.fixture
def env(tmp_path):
    return {"PATH": str(tmp_path / "bin") + os.pathsep + "/usr/bin:/bin"}


@posix_only
def test_one_run_per_executable_until_it_changes(tmp_path, env):
    counter = tmp_path / "count"
    cli = fake_cli(tmp_path / "bin" / "cli", counter)
    first = cli_help("cli", ["--help"], env=env)
    assert cli_help("cli", ["--help"], env=env) == first and first.returncode == 0 and runs(counter) == 1
    cli_help("cli", ["exec", "--help"], env=env)  # other arguments: their own check
    assert runs(counter) == 2
    fake_cli(cli, counter, output="--admin-policy --new-option")  # content (size) changed
    assert "--new-option" in cli_help("cli", ["--help"], env=env).stdout and runs(counter) == 3
    status = cli.stat()
    os.utime(cli, ns=(status.st_atime_ns, status.st_mtime_ns + 1_000_000))  # same size, new time
    cli_help("cli", ["--help"], env=env)
    assert runs(counter) == 4


@posix_only
def test_symlinked_versions_are_separate_keys(tmp_path, env):
    counter = tmp_path / "count"
    old = fake_cli(tmp_path / "versions" / "1" / "cli", counter, output="old")
    new = fake_cli(tmp_path / "versions" / "2" / "cli", counter, output="new")
    link = tmp_path / "bin" / "cli"
    link.parent.mkdir()
    link.symlink_to(old)
    assert "old" in cli_help("cli", ["--help"], env=env).stdout
    link.unlink()
    link.symlink_to(new)
    assert "new" in cli_help("cli", ["--help"], env=env).stdout and runs(counter) == 2


@posix_only
def test_launcher_that_stays_put_is_checked_again_after_ten_minutes(tmp_path, env, monkeypatch):
    counter = tmp_path / "count"
    target = fake_cli(tmp_path / "pkg" / "binary", counter, output="v1")
    launcher = tmp_path / "bin" / "cli"
    launcher.parent.mkdir()
    launcher.write_text(f'#!/bin/sh\nexec "{target}" "$@"\n', encoding="utf-8")
    launcher.chmod(0o755)
    now = [1000.0]
    monkeypatch.setattr(common, "_clock", lambda: now[0])
    assert "v1" in cli_help("cli", ["--help"], env=env).stdout
    fake_cli(target, counter, output="v2")  # only the binary behind the launcher changed
    assert "v1" in cli_help("cli", ["--help"], env=env).stdout and runs(counter) == 1
    now[0] += common.HELP_CACHE_SECONDS + 1
    assert "v2" in cli_help("cli", ["--help"], env=env).stdout and runs(counter) == 2


@posix_only
def test_cwd_environment_and_invoked_path_are_part_of_the_key(tmp_path, env):
    counter = tmp_path / "count"
    cli = fake_cli(tmp_path / "bin" / "cli", counter)
    one, two = tmp_path / "one", tmp_path / "two"
    one.mkdir(), two.mkdir()
    cli_help("cli", ["--help"], env=env, cwd=one)
    cli_help("cli", ["--help"], env=env, cwd=two)
    cli_help("cli", ["--help"], env=dict(env, MISE_ENV="other"), cwd=two)
    assert runs(counter) == 3
    alias = tmp_path / "alias" / "cli"
    alias.parent.mkdir()
    alias.symlink_to(cli)  # same file, another $0
    cli_help(str(alias), ["--help"], env=env, cwd=two)
    assert runs(counter) == 4


@posix_only
def test_relative_and_empty_path_entries_count_from_the_help_cwd(tmp_path, monkeypatch):
    parent, work = tmp_path / "parent", tmp_path / "work"
    fake_cli(parent / "bin" / "cli", tmp_path / "parent-count", output="parent")
    fake_cli(work / "bin" / "cli", tmp_path / "work-count", output="work")
    monkeypatch.chdir(parent)
    assert "work" in cli_help("cli", ["--help"], env={"PATH": "bin"}, cwd=work).stdout
    fake_cli(work / "tool", tmp_path / "work-count", output="empty-entry")
    assert "empty-entry" in cli_help("tool", ["--help"], env={"PATH": ":/usr/bin:/bin"}, cwd=work).stdout


def test_windows_selection_matches_windows_command(tmp_path, monkeypatch):
    """With nt the file is found like windows_command (parent PATH, PATHEXT), not with env."""
    parent_bin, env_bin = tmp_path / "parent-bin", tmp_path / "env-bin"
    parent_bin.mkdir(), env_bin.mkdir()
    (parent_bin / "cli.cmd").write_text("@echo off\n", encoding="utf-8")
    (env_bin / "cli.cmd").write_text("@echo off\n", encoding="utf-8")
    monkeypatch.setenv("PATH", str(parent_bin))
    monkeypatch.setenv("PATHEXT", ".EXE;.CMD")
    started = []
    monkeypatch.setattr(common, "_run_help", lambda line, *a: started.append(line) or common.HelpResult(0, "ok", ""))
    cli_help("cli", ["--help"], env={"PATH": str(env_bin)}, nt=True)
    cli_help("cli", ["--help"], env={"PATH": str(env_bin)}, nt=True)
    assert len(started) == 1 and str(parent_bin / "cli.cmd") in started[0]
    key = next(iter(common._help_results))
    assert key[0] == os.path.normcase(str(parent_bin / "cli.cmd"))


def test_windows_relative_command_comes_from_the_parent_cwd(tmp_path, monkeypatch):
    """`./bin/cli` with nt: the parent cwd's file (windows_command's default), not the work dir's."""
    parent, work = tmp_path / "parent", tmp_path / "work"
    for folder in (parent, work):
        (folder / "bin").mkdir(parents=True)
        (folder / "bin" / "cli.cmd").write_text("@echo off\n", encoding="utf-8")
    monkeypatch.chdir(parent)
    monkeypatch.setenv("PATHEXT", ".EXE;.CMD")
    started = []
    monkeypatch.setattr(common, "_run_help", lambda line, *a: started.append(line) or common.HelpResult(0, "ok", ""))
    cli_help("./bin/cli", ["--help"], env={"PATH": ""}, cwd=work, nt=True)
    assert str(parent / "bin" / "cli.cmd") in started[0]
    assert next(iter(common._help_results))[0] == os.path.normcase(str(parent / "bin" / "cli.cmd"))


@posix_only
def test_only_success_is_stored_and_errors_propagate(tmp_path, env, monkeypatch):
    counter = tmp_path / "count"
    cli = fake_cli(tmp_path / "bin" / "cli", counter, code=1)
    assert cli_help("cli", ["--help"], env=env).returncode == 1
    assert cli_help("cli", ["--help"], env=env).returncode == 1 and runs(counter) == 2
    monkeypatch.setattr(common, "_run_help", lambda *a: (_ for _ in ()).throw(OSError("cannot start")))
    with pytest.raises(OSError):
        cli_help("cli", ["--help"], env=env)
    monkeypatch.undo()
    fake_cli(cli, counter, delay=2)
    with pytest.raises(subprocess.TimeoutExpired):
        cli_help("cli", ["--help"], env=env, timeout=0.3)
    assert not common._help_results and not common._help_inflight
    fake_cli(cli, counter)
    cli_help("cli", ["--help"], env=env)
    before = runs(counter)
    cli_help("cli", ["--help"], env=env)
    assert runs(counter) == before


def test_missing_executable_runs_without_the_cache(tmp_path, monkeypatch):
    started = []
    monkeypatch.setattr(common, "_run_help", lambda line, *a: started.append(line) or common.HelpResult(0, "", ""))
    cli_help("no-such-cli-anywhere", ["--help"], env={"PATH": str(tmp_path)})
    cli_help("no-such-cli-anywhere", ["--help"], env={"PATH": str(tmp_path)})
    assert len(started) == 2 and not common._help_results


class Gate:
    """_run_help stand-in: counts runs per executable and blocks chosen ones until released.
    ``waiting`` is set once another caller waits on a running check (cli_help's Event)."""

    def __init__(self, monkeypatch, code=0, error=None):
        self.code, self.error, self.started, self.release, self.runs = code, error, threading.Event(), {}, []
        self.waiting = threading.Event()
        monkeypatch.setattr(common, "_run_help", self)
        gate = self

        class Event(threading.Event):
            def wait(self, timeout=None):
                gate.waiting.set()
                return super().wait(timeout)

        monkeypatch.setattr(common, "threading", SimpleNamespace(Event=Event, Lock=threading.Lock))

    def __call__(self, line, env, cwd, timeout):
        name = Path(line[0]).name
        self.runs.append(name)
        self.started.set()
        if name in self.release:
            assert self.release[name].wait(10)
        if self.error is not None and len(self.runs) == 1:
            raise self.error
        return common.HelpResult(self.code, name, "")


@posix_only
def test_concurrent_calls_for_one_key_run_once_and_other_keys_do_not_wait(tmp_path, env, monkeypatch):
    fake_cli(tmp_path / "bin" / "cli", tmp_path / "count")
    fake_cli(tmp_path / "bin" / "quick", tmp_path / "count")
    gate = Gate(monkeypatch)
    gate.release["cli"] = threading.Event()
    barrier, results = threading.Barrier(8), []

    def call():
        barrier.wait()
        results.append(cli_help("cli", ["--help"], env=env))

    threads = [threading.Thread(target=call) for _ in range(8)]
    for thread in threads:
        thread.start()
    assert gate.started.wait(5)
    assert cli_help("quick", ["--help"], env=env).stdout == "quick"  # not behind the held key
    gate.release["cli"].set()
    for thread in threads:
        thread.join(10)
    assert gate.runs.count("cli") == 1 and len(results) == 8 and len(set(results)) == 1
    assert not common._help_inflight


@posix_only
@pytest.mark.parametrize("failure", ["exit code", "exception"])
def test_waiters_run_the_check_again_when_the_first_one_fails(tmp_path, env, monkeypatch, failure):
    fake_cli(tmp_path / "bin" / "cli", tmp_path / "count")
    gate = Gate(monkeypatch, code=1, error=OSError("gone") if failure == "exception" else None)
    gate.release["cli"] = threading.Event()
    results, errors = [], []

    def call():
        try:
            results.append(cli_help("cli", ["--help"], env=env))
        except OSError as error:
            errors.append(error)

    first = threading.Thread(target=call)
    first.start()
    assert gate.started.wait(5)
    second = threading.Thread(target=call)
    second.start()
    assert gate.waiting.wait(5)  # the second call waits on the running check
    gate.release["cli"].set()
    first.join(10), second.join(10)
    assert gate.runs == ["cli", "cli"]
    assert (len(errors), len(results)) == ((1, 1) if failure == "exception" else (0, 2))
    assert all(r.returncode == 1 for r in results)
    assert not common._help_inflight and not common._help_results


@posix_only
def test_store_is_bounded_and_clear_drops_running_checks(tmp_path, env, monkeypatch):
    for index in range(HELP_CACHE_SIZE + 1):
        fake_cli(tmp_path / "bin" / f"cli{index}", tmp_path / "count")
    fake_cli(tmp_path / "bin" / "slow", tmp_path / "count")
    gate = Gate(monkeypatch)
    for index in range(HELP_CACHE_SIZE + 1):
        cli_help(f"cli{index}", ["--help"], env=env)
    assert len(common._help_results) == HELP_CACHE_SIZE and not common._help_inflight
    clear_cli_help_cache()
    gate.started.clear()
    gate.release["slow"] = threading.Event()
    thread = threading.Thread(target=lambda: cli_help("slow", ["--help"], env=env))
    thread.start()
    assert gate.started.wait(5)
    clear_cli_help_cache()  # started before the clear: its result is not kept
    gate.release["slow"].set()
    thread.join(10)
    assert not common._help_results and not common._help_inflight


# ---- Gemini preflight keeps its verdicts ---------------------------------------------------


def _gemini(tmp_path, monkeypatch, result):
    from agent_dev.runners import gemini_cli

    calls = []

    def run(*args, **kwargs):
        calls.append(args)
        if isinstance(result, BaseException):
            raise result
        return result

    monkeypatch.setattr(common, "subprocess", SimpleNamespace(run=run, TimeoutExpired=subprocess.TimeoutExpired))
    # a real file so the result can be cached
    cli = fake_cli(tmp_path / "bin" / ("gemini.cmd" if os.name == "nt" else "gemini"), tmp_path / "count")
    runner = gemini_cli.GeminiCliRunner({"workspace_path": str(tmp_path), "command": str(cli), "process_env": {"PATH": "/bin", "GEMINI_API_KEY": "fixture-key"}})
    return runner, calls


def test_gemini_preflight_checks_help_once_and_policy_every_time(tmp_path, monkeypatch):
    from agent_dev.runners import gemini_cli

    runner, calls = _gemini(tmp_path, monkeypatch, SimpleNamespace(returncode=0, stdout="--admin-policy", stderr=""))
    policies = tmp_path / "central"
    monkeypatch.setattr(gemini_cli, "central_policy_dirs", lambda: [str(tmp_path / "other"), str(policies)])
    for _ in range(3):
        runner.preflight()
    assert len(calls) == 1
    policies.mkdir()
    (policies / "org.toml").write_text("", encoding="utf-8")
    with pytest.raises(DomainError) as raised:
        runner.preflight()
    assert raised.value.code == ErrorCode.POLICY_VIOLATION and len(calls) == 1


def test_windows_central_policy_is_looked_for_in_both_places():
    """Gemini CLI 0.71.1 uses the fixed C:\\ProgramData on Windows; the variable may differ (T-100)."""
    from agent_dev.runners.gemini_cli import central_policy_dirs

    fixed = r"C:\ProgramData\gemini-cli\policies"
    assert central_policy_dirs(nt=True, environ={"ProgramData": "D:\\PD"}) == [fixed, r"D:\PD\gemini-cli\policies"]
    for same in ({}, {"ProgramData": "C:\\ProgramData"}, {"PROGRAMDATA": "c:/programdata/"}):
        assert central_policy_dirs(nt=True, environ=same) == [fixed], same
    assert len(central_policy_dirs(nt=False)) == 1


def test_a_central_policy_in_either_place_refuses(tmp_path, monkeypatch):
    from agent_dev.runners import gemini_cli

    runner, _ = _gemini(tmp_path, monkeypatch, SimpleNamespace(returncode=0, stdout="--admin-policy", stderr=""))
    first, second = tmp_path / "fixed", tmp_path / "variable"
    monkeypatch.setattr(gemini_cli, "central_policy_dirs", lambda: [str(first), str(second)])
    runner.preflight()
    second.mkdir()
    (second / "org.toml").write_text("", encoding="utf-8")
    with pytest.raises(DomainError) as raised:
        runner.preflight()
    assert raised.value.code == ErrorCode.POLICY_VIOLATION


@pytest.mark.parametrize(
    "result",
    [
        SimpleNamespace(returncode=1, stdout="--admin-policy", stderr=""),
        SimpleNamespace(returncode=0, stdout="older", stderr=""),
        SimpleNamespace(returncode=0, stdout="", stderr="--admin-policy"),
        OSError("missing"),
        subprocess.TimeoutExpired("gemini", 10),
    ],
)
def test_gemini_preflight_fails_closed(tmp_path, monkeypatch, result):
    runner, _ = _gemini(tmp_path, monkeypatch, result)
    with pytest.raises(DomainError) as raised:
        runner.preflight()
    assert raised.value.code == ErrorCode.CAPABILITY_UNAVAILABLE
