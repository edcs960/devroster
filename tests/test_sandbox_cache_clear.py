"""T-111 stage 2: clearing the isolation cache never removes it under a command that uses it
(the use lock every isolated command holds), the CLI clears the very cache the commands use
(legacy layouts too), the project's temporary folder is made and cleared one at a time, and a
macOS copy is a real clone or a counted full copy (never a silent full copy counted as none)."""

import os
import subprocess
import sys
import time

import pytest

from agent_dev.adapters import gate_sandbox, sandbox_cache_use, sandbox_ipc
from agent_dev.adapters import sandbox_env as E

posix = pytest.mark.skipif(os.name == "nt", reason="POSIX locks; nothing runs isolated on Windows")
darwin = pytest.mark.skipif(sys.platform != "darwin", reason="clonefile is macOS's")


@posix
def test_a_command_s_hold_stops_a_clear_and_a_clear_stops_a_new_command(tmp_path):
    lock = sandbox_cache_use.lock_path(tmp_path / "root", "k")
    held = sandbox_cache_use.hold_shared(lock)
    other = sandbox_cache_use.hold_shared(lock)  # two commands at once
    assert sandbox_cache_use.hold_exclusive(lock) is None
    held.close()
    held.close()  # once only: never another descriptor closed by mistake
    assert sandbox_cache_use.hold_exclusive(lock) is None  # the other still runs
    other.close()
    clearing = sandbox_cache_use.hold_exclusive(lock)
    assert clearing is not None
    with pytest.raises(OSError, match="비우는 중"):
        sandbox_cache_use.hold_shared(lock, wait=0.2)
    clearing.close()
    sandbox_cache_use.hold_shared(lock, wait=0.2).close()


def _isolated(monkeypatch, tmp_path, during=None):
    monkeypatch.setattr(gate_sandbox, "available", lambda: ("sandbox-exec", ""))
    root = tmp_path / "root"
    # the worktree beside the cache root: one holding it is refused (T-198 PR③a, row C)
    spec = gate_sandbox.Spec(mode="prefer", cache=str(root / "k"), cache_root=str(root), writable=(str(tmp_path / "wt"),))

    def prepared(s, env):  # the cache and the temporary folder are prepared here
        if during:
            during()
        return s, {}, ""

    monkeypatch.setattr(gate_sandbox, "_with_cache", prepared)
    return spec, sandbox_cache_use.lock_path(str(root), "k")


@posix
def test_the_cache_is_held_from_before_its_preparation_until_the_command_is_released(tmp_path, monkeypatch):
    seen = []
    spec, lock = None, None
    spec, lock = _isolated(monkeypatch, tmp_path, during=lambda: seen.append(sandbox_cache_use.hold_exclusive(lock)))
    wrapped = gate_sandbox.wrap([sys.executable, "-c", "pass"], spec, env={}, cwd=tmp_path)
    assert seen == [None]  # a clear during the preparation is refused (it can no longer slip in between)
    assert wrapped.argv[0] == gate_sandbox.SANDBOX_EXEC and sandbox_cache_use.hold_exclusive(lock) is None
    wrapped.release()
    sandbox_cache_use.hold_exclusive(lock).close()
    read_only = gate_sandbox.Spec(mode="prefer", read_only=True, writable=(str(tmp_path),))
    assert gate_sandbox.wrap([sys.executable, "-c", "pass"], read_only, env={}, cwd=tmp_path).held is None


@posix
def test_a_wrap_that_fails_lets_the_cache_go(tmp_path, monkeypatch):
    def fail():
        raise gate_sandbox.SandboxUnavailable("준비 실패")

    spec, lock = _isolated(monkeypatch, tmp_path, during=fail)
    with pytest.raises(gate_sandbox.SandboxUnavailable):
        gate_sandbox.wrap([sys.executable, "-c", "pass"], spec, env={}, cwd=tmp_path)
    sandbox_cache_use.hold_exclusive(lock).close()


@posix
def test_a_command_starting_during_a_clear_waits_and_is_said_busy(tmp_path, monkeypatch):
    spec, lock = _isolated(monkeypatch, tmp_path)
    monkeypatch.setattr(sandbox_cache_use, "WAIT", 0.2)
    monkeypatch.setattr(sandbox_cache_use.hold_shared, "__defaults__", (0.2, None))
    clearing = sandbox_cache_use.hold_exclusive(lock)
    try:
        with pytest.raises(gate_sandbox.SandboxUnavailable, match="비우는 중"):
            gate_sandbox.wrap([sys.executable, "-c", "pass"], spec, env={}, cwd=tmp_path)
    finally:
        clearing.close()


def test_an_isolated_cli_call_lets_the_cache_go_however_it_ends(tmp_path, monkeypatch):
    from types import SimpleNamespace

    from agent_dev.runners import process

    released = []
    hold = SimpleNamespace(release=lambda: released.append(1))
    runner = SimpleNamespace(process_env={}, workspace_path=str(tmp_path), timeout_seconds=5, _keep_usage=None,
                             cli_wrap=lambda command, env: (runner.__dict__.update(cli_held=hold) or (list(command), env)))  # fmt: skip
    monkeypatch.setattr(process, "run_cli", lambda *a, **k: (_ for _ in ()).throw(OSError("failed")))
    with pytest.raises(OSError):
        process.launch(runner, [sys.executable, "-c", "0"], kind="gemini_cli", task_id="T", phase="p", input_text="",
                       env={"PATH": os.environ.get("PATH", "")})  # fmt: skip
    assert released == [1] and runner.cli_held is None


@posix
def test_the_cli_clear_is_refused_while_a_command_holds_the_cache(tmp_path, monkeypatch):
    from types import SimpleNamespace

    from agent_dev.adapters import worktrees
    from agent_dev.domain.errors import DomainError

    cache = tmp_path / "root" / "k"
    E.prepare(str(cache), tmp_path / "home", platform="linux", environ={})
    made = gate_sandbox.Spec(cache=str(cache), cache_root=str(cache.parent))
    monkeypatch.setattr(gate_sandbox, "spec_maker", lambda *a, **k: lambda n, t: made)
    idle = SimpleNamespace(db=SimpleNamespace(rows=lambda *a: []))
    held = sandbox_cache_use.hold_shared(sandbox_cache_use.lock_path(cache.parent, "k"))
    try:
        with pytest.raises(DomainError, match="실행 중이라 비우지 않았습니다"):
            worktrees.clear_sandbox_cache(idle, tmp_path, apply=True)  # a preview or a late hook: no task runs
        assert cache.is_dir()
    finally:
        held.close()
    assert worktrees.clear_sandbox_cache(idle, tmp_path, apply=True)["applied"] is True and not cache.exists()
    monkeypatch.setattr(gate_sandbox, "spec_maker", lambda *a, **k: lambda n, t: gate_sandbox.Spec())
    with pytest.raises(DomainError, match="위치를 알 수 없어"):  # never a quiet "nothing there"
        worktrees.clear_sandbox_cache(idle, tmp_path, apply=True)


def test_the_cli_clears_the_cache_its_commands_use_in_a_legacy_layout(tmp_path, monkeypatch):
    """A legacy layout's project folder resolves to the engine folder's settings: the CLI asked with
    the project folder clears the cache the commands (WorkflowRuntime.root) use."""
    from agent_dev.adapters import command_line
    from agent_dev.adapters.workspace_locator import settings_root
    from agent_dev.core import paths

    root = tmp_path / "legacy"
    engine = root / "engine"
    (engine / "config").mkdir(parents=True)
    (engine / "config" / "runtime.json").write_text('{"system_name": "Legacy"}', encoding="utf-8")
    monkeypatch.setattr(paths, "AGENT_DEV_ROOT", engine)
    monkeypatch.setattr(paths, "PROJECT_ROOT", root)
    assert settings_root(root) == engine
    expected = gate_sandbox.spec_maker(None, engine, {}, {})(False, 0).cache
    # the project folder too (a preview's context): one key, the engine folder's (review of 67ba43d)
    assert expected and expected == gate_sandbox.spec_maker(None, root, {}, {})(False, 0).cache
    _args, envelope, rejected = command_line.execute(["worktree", "cache-clear", "--root", str(root), "--json"])
    assert not rejected, envelope
    assert envelope["result"]["cache"] == expected
    E.prepare(expected, tmp_path / "home", platform="linux", environ={})  # what a command made there
    _args, envelope, rejected = command_line.execute(["worktree", "cache-clear", "--apply", "--root", str(root), "--json"])
    assert not rejected and envelope["result"]["applied"] is True and not os.path.exists(expected), envelope


@posix
def test_the_temporary_folder_is_made_and_cleared_one_at_a_time(tmp_path, monkeypatch):
    from agent_dev.core.io import locked

    root, folder, state = tmp_path / "drs", tmp_path / "drs" / "k", tmp_path / "c" / ".state" / "k.tmp.json"
    assert sandbox_ipc.prepare_tmp(str(root), str(folder), state) == "" and state.is_file()
    assert not list(state.parent.glob("*.draft"))  # written whole, then put in place
    monkeypatch.setattr(sandbox_ipc, "TMP_LOCK_WAIT", 0.2)
    with locked(state, timeout=5):  # another start or a clear holds it
        assert "다른 실행이 준비하는 중" in sandbox_ipc.prepare_tmp(str(root), str(folder), state)
        with pytest.raises(TimeoutError):
            sandbox_ipc.clear_tmp(str(folder), state)
    sandbox_ipc.clear_tmp(str(folder), state)
    assert not folder.exists() and not state.exists()


@darwin
def test_a_macos_copy_is_a_clone_or_a_counted_full_copy(tmp_path, monkeypatch):
    source = tmp_path / "uv"
    (source / "deep").mkdir(parents=True)
    (source / "deep" / "f").write_bytes(b"x" * 4096)
    (source / "link").symlink_to("deep/f")
    (tmp_path / "a").mkdir()
    assert E._copy(source, tmp_path / "a" / "copy", "darwin", E.TOTAL_LIMIT) == ("복제", 0)
    copied = tmp_path / "a" / "copy"
    assert (copied / "deep" / "f").read_bytes() == b"x" * 4096 and os.readlink(copied / "link") == "deep/f"
    monkeypatch.setattr(E, "_clone", lambda s, t: False)  # a file system that cannot clone
    (tmp_path / "b").mkdir()
    method, used = E._copy(source, tmp_path / "b" / "copy", "darwin", E.TOTAL_LIMIT)
    assert method == "복사" and used >= 4096  # counted against the limits
    (tmp_path / "c").mkdir()
    with pytest.raises(OSError, match="3GiB"):
        E._copy(source, tmp_path / "c" / "copy", "darwin", 100)


@posix
def test_the_supervisor_holds_the_cache_whatever_the_command_does_to_its_own_hold(tmp_path):
    """2nd review: DevRoster's own hold goes when DevRoster dies; its supervisor keeps a copy until
    the command group is gone. Review of 67ba43d: the command gets a hold of its own (another open),
    so unlocking every descriptor it has never lets the others' go."""
    import threading

    from agent_dev.adapters.bounded_process import run_bounded

    lock = sandbox_cache_use.lock_path(tmp_path / "root", "k")
    hold = sandbox_cache_use.hold_shared(lock)
    probe = tmp_path / "probe"
    code = ("import fcntl,os,pathlib,time\nfor fd in range(3, 64):\n    try: fcntl.flock(fd, fcntl.LOCK_UN)\n"
            f"    except OSError: pass\npathlib.Path({str(probe)!r}).write_text('x')\ntime.sleep(1.5)")  # fmt: skip
    states = []

    def clear_meanwhile():
        deadline = time.monotonic() + 20
        while not probe.exists() and time.monotonic() < deadline:
            time.sleep(0.02)
        hold.close()  # DevRoster's own copy gone (as when it dies)
        states.append(sandbox_cache_use.hold_exclusive(lock))

    thread = threading.Thread(target=clear_meanwhile)
    thread.start()
    run_bounded([sys.executable, "-c", code], cwd=tmp_path, env={"PATH": os.environ.get("PATH", "")},
                timeout=30, limit=10_000, watch_parent=True, keep=hold)  # fmt: skip
    thread.join()
    assert states == [None]  # the supervisor's hold survived the command's unlocking
    sandbox_cache_use.hold_exclusive(lock).close()  # gone with the command


@posix
def test_a_stopped_supervisor_ended_by_force_keeps_the_cache_held_and_never_hangs(tmp_path):
    """3rd review: the service runs in its own session; a supervisor killed by force may leave it
    running, so the cache stays held. Its exit on its own (cleanup done) lets the cache go."""
    import signal
    import threading

    record = tmp_path / "service.pid"
    code = ("import pathlib,subprocess,sys,time\n"
            "s=subprocess.Popen([sys.executable,'-c','import time; time.sleep(60)'],start_new_session=True)\n"
            f"pathlib.Path({str(record)!r}).write_text(str(s.pid)); time.sleep(60)")  # fmt: skip
    guard = subprocess.Popen([sys.executable, "-c", code])
    released, done = threading.Event(), []
    watch = threading.Thread(target=lambda: done.append(sandbox_cache_use.release_when_gone(guard, released.set, 0.05)))
    watch.start()
    deadline = time.monotonic() + 20
    while not record.exists() and time.monotonic() < deadline:
        time.sleep(0.02)
    service = int(record.read_text())
    try:
        os.kill(guard.pid, signal.SIGSTOP)
        time.sleep(0.2)
        guard.kill()
        guard.wait(timeout=5)  # never held up by the watch
        watch.join(5)
        assert done == [False] and not released.is_set()  # its service may still run: kept
    finally:
        os.kill(service, signal.SIGKILL)
    clean = subprocess.Popen([sys.executable, "-c", "pass"])
    assert sandbox_cache_use.release_when_gone(clean, released.set, 0.05) is True and released.is_set()


def test_a_cli_wrapper_stopped_after_it_took_the_cache_lets_it_go(tmp_path):
    from types import SimpleNamespace

    from agent_dev.runners import process

    released = []
    hold = SimpleNamespace(release=lambda: released.append(1), fds=())

    def wrap(command, env):
        runner.cli_held = hold
        raise KeyboardInterrupt  # stopped right after the lock was taken

    runner = SimpleNamespace(process_env={}, workspace_path=str(tmp_path), timeout_seconds=5, _keep_usage=None, cli_wrap=wrap)
    with pytest.raises(KeyboardInterrupt):
        process.launch(runner, [sys.executable, "-c", "0"], kind="gemini_cli", task_id="T", phase="p", input_text="",
                       env={"PATH": os.environ.get("PATH", "")})  # fmt: skip
    assert released == [1] and runner.cli_held is None


@posix
def test_a_command_left_running_by_a_killed_supervisor_still_holds_the_cache(tmp_path):
    """4th review: a supervisor stopped and then killed by force leaves the command (its own session)
    running; the copy handed on to the command keeps a clear refused until it is gone."""
    import signal

    from agent_dev.adapters import process_guard

    lock = sandbox_cache_use.lock_path(tmp_path / "root", "k")
    hold = sandbox_cache_use.hold_shared(lock)
    record = tmp_path / "command.pid"
    code = f"import os,pathlib,time; pathlib.Path({str(record)!r}).write_text(str(os.getpid())); time.sleep(60)"
    guard = subprocess.Popen([sys.executable, process_guard.__file__, "--parent", str(os.getpid()),
                              *sandbox_cache_use.guard_args(hold), "--", sys.executable, "-c", code],
                             pass_fds=(hold.fd,))  # fmt: skip
    deadline = time.monotonic() + 20
    while not record.exists() and time.monotonic() < deadline:
        time.sleep(0.02)
    command = int(record.read_text())
    try:
        os.kill(guard.pid, signal.SIGSTOP)
        guard.kill()
        guard.wait(timeout=5)
        hold.close()  # DevRoster let go too (the synchronous paths do after a forced end)
        assert sandbox_cache_use.hold_exclusive(lock) is None  # the command left running still holds it
    finally:
        os.kill(command, signal.SIGKILL)
    deadline = time.monotonic() + 10
    while (clearing := sandbox_cache_use.hold_exclusive(lock)) is None:
        assert time.monotonic() < deadline
        time.sleep(0.05)
    clearing.close()


@posix
def test_a_hold_interrupted_while_it_waits_closes_its_descriptor(tmp_path, monkeypatch):
    lock = sandbox_cache_use.lock_path(tmp_path / "root", "k")
    clearing = sandbox_cache_use.hold_exclusive(lock)
    closed, real = [], os.close
    monkeypatch.setattr(sandbox_cache_use.os, "close", lambda fd: closed.append(fd) or real(fd))
    monkeypatch.setattr(sandbox_cache_use.time, "sleep", lambda s: (_ for _ in ()).throw(KeyboardInterrupt()))
    try:
        with pytest.raises(KeyboardInterrupt):
            sandbox_cache_use.hold_shared(lock)
        assert len(closed) == 1
    finally:
        clearing.close()


def test_the_caches_locks_are_hidden_inside_the_isolation(tmp_path):
    bindings = {"src": {"worktree": str(tmp_path / "wt" / "T" / "src"), "path": str(tmp_path / "src")}}
    spec = gate_sandbox.spec_for({}, bindings=bindings, home=tmp_path / "home", management=tmp_path / "m",
                                 default_home=tmp_path / "d", user_tmp="", environ={"DEVROSTER_SANDBOX_CACHE": str(tmp_path / "c")})  # fmt: skip
    assert spec.cache_root and {os.path.join(spec.cache_root, d) for d in (E.LOCKS, E.STATE)} <= set(spec.protected_read)


def test_every_isolated_run_path_gives_the_supervisor_the_hold_and_lets_it_go():
    """Review of 67ba43d: the wiring of each caller (cheap guard against a lost release or copy)."""
    from pathlib import Path

    root = Path(gate_sandbox.__file__).parent
    for name in ("verification.py", "check_server.py", "ai_hooks.py", "phase_catalog.py"):
        text = (root / name).read_text(encoding="utf-8")
        assert "keep=wrapped.held" in text and "launchd_watch.watched(wrapped," in text, name
    watch = (root / "launchd_watch.py").read_text(encoding="utf-8")
    assert "finally:\n        try:\n            wrapped.release()\n        finally:\n            watch_run.end()" in watch
    preview = (root / "preview_host.py").read_text(encoding="utf-8")
    assert "guard_args(held)" in preview and "pass_fds=held.fds" in preview and "launchd_watch.end_when_gone" in preview
    assert "release_when_gone(process, release, every)" in watch
    launch = (root.parent / "runners" / "process.py").read_text(encoding="utf-8")
    assert 'guard_args(getattr(runner, "cli_held", None))' in launch and "cache.release()" in launch


# ---- MCP servers' caches (T-125 1b) ----------------------------------------------------------


def _key(name):
    return E.cache_key(f"/anchor/{name}")


@posix
def test_an_mcp_server_s_cache_key_is_recorded_once_it_holds_its_cache(tmp_path, monkeypatch):
    from types import SimpleNamespace

    monkeypatch.setattr(gate_sandbox, "available", lambda: ("sandbox-exec", ""))
    monkeypatch.setattr(gate_sandbox, "_with_cache", lambda s, env: (s, {}, ""))
    config = tmp_path / "src" / ".agent-dev"
    config.mkdir(parents=True)
    locations = SimpleNamespace(environment_file=config / "environment.json", oauth_dir=config / "oauth",
                                config_root=config, worktree_root=config / "runtime" / "worktrees",
                                state_db=config / "state.db")  # fmt: skip
    environ = {E.CACHE_OVERRIDE: str(tmp_path / "root")}
    common = {"bindings": {}, "home": tmp_path / "home", "management": tmp_path / "mgmt",
              "default_home": tmp_path / "defhome", "environ": environ}  # fmt: skip
    server = gate_sandbox.spec_for({"verification": {"sandbox": "prefer"}}, locations=locations, kind="mcp",
                                   cache_anchor=E.mcp_anchor(config, "conn-1"), cache_only=True,
                                   **common)  # fmt: skip
    workspace = gate_sandbox.spec_for({"verification": {"sandbox": "prefer"}}, locations=locations, **common)
    record = E.mcp_record(workspace.cache_root, os.path.basename(workspace.cache))
    assert server.cache_record == record and workspace.cache_record == ""  # a verification command records nothing
    assert not os.path.exists(record)  # making the spec writes nothing (a confirmation screen)
    wrapped = gate_sandbox.wrap([sys.executable, "-c", "pass"], server, env={}, cwd=tmp_path)
    try:
        assert E.mcp_keys(record) == [os.path.basename(server.cache)]
    finally:
        wrapped.release()
    unknown = gate_sandbox.spec_for({"verification": {"sandbox": "prefer"}}, kind="mcp", cache_only=True,
                                    cache_anchor=tmp_path / "x", **common)  # fmt: skip
    assert unknown.cache_record == ""  # no workspace: nothing a clear could find it under


@posix
def test_the_record_reads_back_only_well_formed_keys(tmp_path):
    record = E.mcp_record(tmp_path, _key("workspace"))
    assert E.mcp_record(tmp_path, "../x") == "" and E.mcp_record("", _key("w")) == ""
    os.makedirs(os.path.dirname(record))
    with open(record, "w", encoding="utf-8") as handle:
        handle.write(f'["../../home", "k", 7, "{_key("a")}"]')
    assert E.mcp_keys(record) == [_key("a")]
    for damaged in ("{not json", '{"a": 1}'):  # never taken as empty: a write would drop the others' keys
        with open(record, "w", encoding="utf-8") as handle:
            handle.write(damaged)
        with pytest.raises(OSError, match="읽지 못했습니다"):
            E.mcp_keys(record)
        with pytest.raises(OSError, match="읽지 못했습니다"):
            E.note_mcp(record, _key("c"))
        with open(record, encoding="utf-8") as handle:
            assert handle.read() == damaged  # left as it was
    os.remove(record)
    with pytest.raises(OSError, match="형식"):
        E.note_mcp(record, "../x")
    E.note_mcp(record, _key("b"))
    E.note_mcp(record, _key("b"))
    assert E.mcp_keys(record) == [_key("b")]
    assert not [p for p in os.listdir(os.path.dirname(record)) if p.endswith(".draft")]


@posix
def test_a_record_that_cannot_be_written_lets_the_hold_go(tmp_path):
    lock = sandbox_cache_use.lock_path(tmp_path / "root", _key("a"))

    def fail():
        raise OSError("기록 실패")

    with pytest.raises(OSError, match="기록 실패"):
        sandbox_cache_use.hold_shared(lock, then=fail)
    sandbox_cache_use.hold_exclusive(lock).close()  # nothing left holding it


@posix
def test_a_clear_removes_every_mcp_cache_of_the_workspace_or_none(tmp_path, monkeypatch):
    from types import SimpleNamespace

    from agent_dev.adapters import worktrees
    from agent_dev.domain.errors import DomainError

    root = tmp_path / "root"
    main, one, two = (root / _key(n) for n in ("workspace", "one", "two"))
    for folder in (main, one, two):
        E.prepare(str(folder), tmp_path / "home", platform="linux", environ={})
    record = E.mcp_record(root, main.name)
    for folder in (one, two):
        E.note_mcp(record, folder.name)
    made = gate_sandbox.Spec(cache=str(main), cache_root=str(root))
    monkeypatch.setattr(gate_sandbox, "spec_maker", lambda *a, **k: lambda n, t: made)
    idle = SimpleNamespace(db=SimpleNamespace(rows=lambda *a: []))
    shown = worktrees.clear_sandbox_cache(idle, tmp_path)
    assert shown["mcp_caches"] == 2 and shown["exists"] and not shown["applied"]
    held = sandbox_cache_use.hold_shared(sandbox_cache_use.lock_path(root, two.name))  # a server runs
    try:
        with pytest.raises(DomainError, match="MCP 서버"):
            worktrees.clear_sandbox_cache(idle, tmp_path, apply=True)
        assert main.is_dir() and one.is_dir() and two.is_dir()  # none removed
        sandbox_cache_use.hold_exclusive(sandbox_cache_use.lock_path(root, one.name)).close()  # all let go
    finally:
        held.close()
    assert worktrees.clear_sandbox_cache(idle, tmp_path, apply=True)["applied"] is True
    assert not main.exists() and not one.exists() and not two.exists()
    assert E.mcp_keys(record) == []
    E.prepare(str(one), tmp_path / "home", platform="linux", environ={})  # only a server's cache left
    E.note_mcp(record, one.name)
    assert worktrees.clear_sandbox_cache(idle, tmp_path, apply=True)["applied"] is True and not one.exists()


@posix
def test_a_server_that_waited_for_a_clear_records_its_cache_again(tmp_path):
    root, key = tmp_path / "root", _key("one")
    record = E.mcp_record(root, _key("workspace"))
    E.note_mcp(record, key)
    lock = sandbox_cache_use.lock_path(root, key)
    clearing = sandbox_cache_use.hold_exclusive(lock)
    E.forget_mcp(record, [key])  # the clear forgets it while it still holds it
    clearing.close()
    held = sandbox_cache_use.hold_shared(lock, wait=1, then=lambda: E.note_mcp(record, key))
    held.close()
    assert E.mcp_keys(record) == [key]


@posix
def test_a_clear_reads_the_keys_and_takes_their_caches_under_the_record_s_lock(tmp_path, monkeypatch):
    """A server records its key under the record's lock once it holds its cache (Codex review of
    51734a0): while a clear reads the keys and takes the caches, none records itself unseen."""
    from types import SimpleNamespace

    from agent_dev.adapters import worktrees
    from agent_dev.domain.errors import DomainError

    root = tmp_path / "root"
    main, one = root / _key("workspace"), root / _key("one")
    for folder in (main, one):
        E.prepare(str(folder), tmp_path / "home", platform="linux", environ={})
    record = E.mcp_record(root, main.name)
    E.note_mcp(record, one.name)
    made = gate_sandbox.Spec(cache=str(main), cache_root=str(root))
    monkeypatch.setattr(gate_sandbox, "spec_maker", lambda *a, **k: lambda n, t: made)
    idle = SimpleNamespace(db=SimpleNamespace(rows=lambda *a: []))
    monkeypatch.setattr(E, "RECORD_WAIT", 0.2)
    seen = []
    real = sandbox_cache_use.hold_exclusive

    def taking(lock):  # while the clear takes the caches, a server cannot record its key
        try:
            E.note_mcp(record, _key("late"))
        except TimeoutError:
            seen.append("waited")
        return real(lock)

    monkeypatch.setattr(sandbox_cache_use, "hold_exclusive", taking)
    assert worktrees.clear_sandbox_cache(idle, tmp_path, apply=True)["applied"] is True
    assert seen and set(seen) == {"waited"} and not one.exists() and E.mcp_keys(record) == []
    monkeypatch.setattr(sandbox_cache_use, "hold_exclusive", real)
    E.prepare(str(main), tmp_path / "home", platform="linux", environ={})
    with open(record, "w", encoding="utf-8") as handle:
        handle.write("{not json")
    with pytest.raises(DomainError, match="읽지 못했습니다"):  # an unreadable record: nothing removed
        worktrees.clear_sandbox_cache(idle, tmp_path, apply=True)
    assert main.is_dir()
