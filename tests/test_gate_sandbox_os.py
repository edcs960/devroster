"""Real isolation (T-60): macOS sandbox-exec, Linux bwrap. Everything here uses a fake home, a fake
management folder and fake repositories under the test's temporary folder.

Skipped where the tool cannot run, unless DEVROSTER_SANDBOX_TESTS=required (CI): then a missing
tool is a failure, so a runner that lost isolation never passes quietly.
"""

import dataclasses
import errno
import json
import os
import shutil
import signal
import socket
import subprocess
import sys
import threading
import time
import uuid
from pathlib import Path
from types import SimpleNamespace

import pytest
from process_helpers import GONE_WAIT

from agent_dev.adapters import gate_sandbox as G
from agent_dev.adapters import sandbox_env
from agent_dev.adapters.bounded_process import run_bounded

if os.name == "nt":
    pytest.skip("no isolation on Windows (test_gate_sandbox covers it)", allow_module_level=True)

G._cache.clear()
TOOL, REASON = G.available()
if TOOL is None:
    if os.environ.get("DEVROSTER_SANDBOX_TESTS") == "required":
        raise RuntimeError(f"isolation is required here but unavailable: {REASON}")
    pytest.skip(f"isolation unavailable: {REASON}", allow_module_level=True)


@pytest.fixture
def place(tmp_path):
    """A local-layout project: the worktree under .agent-dev, next to the state DB and secrets."""
    root = tmp_path.resolve()
    home, mgmt, source = root / "home", root / "mgmt", root / "src"
    config = source / ".agent-dev"
    worktree = config / "runtime" / "worktrees" / "T" / "src"
    other = config / "runtime" / "worktrees" / "OTHER" / "src"
    for folder in (home / ".ssh", mgmt / "cli", source / ".git" / "hooks", worktree, other, root / "defhome",
                   root / "checks" / "records", root / "dbdir"):  # fmt: skip
        folder.mkdir(parents=True)
    (home / ".ssh" / "id_rsa").write_text("SECRET", encoding="utf-8")
    (home / ".zshrc").write_text("# shell", encoding="utf-8")
    (config / "state.db").write_text("STATE", encoding="utf-8")
    (config / "environment.json").write_text('{"K": "V"}', encoding="utf-8")
    (worktree / "app.py").write_text("print('mine')", encoding="utf-8")
    (worktree / "link").symlink_to(home / ".ssh" / "id_rsa")
    locations = SimpleNamespace(environment_file=config / "environment.json", oauth_dir=config / "oauth",
                                config_root=config, worktree_root=config / "runtime" / "worktrees",
                                state_db=config / "state.db")  # fmt: skip
    bindings = {"src": {"worktree": str(worktree), "path": str(source), "common_dir": str(source / ".git")}}

    spec_for = G.spec_for  # the real one, even where a test replaces it

    def spec(network=False, cpu=False):
        resolved = {"verification": {"sandbox": "require", "cpu_limit": cpu}}
        made = spec_for(resolved, bindings=bindings, locations=locations, db_path=root / "dbdir" / "x.db",
                          home=home, management=mgmt, default_home=root / "defhome", network=network,
                          timeout=2, extra_write=[root / "checks"])  # fmt: skip
        return made

    return SimpleNamespace(root=root, home=home, mgmt=mgmt, source=source, config=config, worktree=worktree,
                           other=other, spec=spec)  # fmt: skip


def run(place, code, *args, network=False, cpu=False, cpu_seconds=None):
    spec = place.spec(network, cpu)
    if cpu_seconds is not None:
        spec = dataclasses.replace(spec, cpu_seconds=cpu_seconds)
    wrapped = G.wrap([sys.executable, "-c", code, *[str(a) for a in args]], spec, env=dict(os.environ),
                     cwd=place.worktree)  # fmt: skip
    assert wrapped.isolation["state"] == "isolated"
    result = run_bounded(wrapped.argv, cwd=place.worktree, env=dict(os.environ), timeout=30, limit=100_000,
                         watch_parent=True, cpu_seconds=spec.cpu_seconds)  # fmt: skip
    return result.returncode, result.output.decode("utf-8", errors="replace")


READ = "import sys\nfor p in sys.argv[1:]:\n    try: print('read', open(p).read())\n    except OSError as e: print('blocked', e.errno)"
WRITE = "import sys\nfor p in sys.argv[1:]:\n    try: open(p, 'a').write('x'); print('wrote')\n    except OSError as e: print('blocked', e.errno)"


def test_secrets_and_state_are_not_read_but_the_worktree_is(place):
    code, out = run(place, READ, place.home / ".ssh/id_rsa", place.worktree / "link", place.config / "state.db",
                    place.config / "environment.json", place.worktree / "app.py")  # fmt: skip
    lines = out.splitlines()
    assert code == 0 and len(lines) == 5 and lines[-1] == "read print('mine')", out
    assert "SECRET" not in out and '"K"' not in out and '"V"' not in out, out
    assert lines[0].startswith("blocked") and lines[1].startswith("blocked"), out  # the secret, also by a link
    if TOOL == "sandbox-exec":  # DevRoster's own files are not read either
        assert lines[2].startswith("blocked") and lines[3].startswith("blocked") and "STATE" not in out, out
    else:  # bwrap: state is read-only (written nowhere); a secret file is covered by /dev/null
        assert lines[3].startswith("blocked") or lines[3] == "read ", out  # nodev mount: EACCES


def test_the_own_worktree_is_listed_and_written(place):
    code, out = run(place, "import os,sys; print(sorted(os.listdir(sys.argv[1]))); open(sys.argv[1]+'/new','w').write('n')",
                    place.worktree)  # fmt: skip
    assert code == 0 and "app.py" in out and (place.worktree / "new").read_text(encoding="utf-8") == "n"


def test_devroster_state_sources_and_autostart_are_not_written(place):
    targets = [place.config / "state.db", place.mgmt / "x", place.root / "defhome" / "bootstrap.json",
               place.root / "dbdir" / "y", place.source / "new.txt", place.source / ".git" / "hooks" / "pre-commit",
               place.other / "x", place.root / "checks" / "checks.json", place.home / ".zshrc"]  # fmt: skip
    before = {p: p.read_bytes() for p in targets if p.exists()}
    code, out = run(place, WRITE, *targets)
    lines = out.splitlines()
    assert code == 0 and len(lines) == len(targets) and all(line.startswith("blocked ") for line in lines), out
    if TOOL == "sandbox-exec":
        assert set(lines) == {f"blocked {errno.EPERM}"}, out
    assert {p: p.read_bytes() for p in targets if p.exists()} == before
    assert not (place.source / "new.txt").exists() and not (place.other / "x").exists()


def test_temporary_files_can_still_be_written(place):
    code, out = run(place, "import tempfile; f=tempfile.NamedTemporaryFile(delete=True); f.write(b'x'); print('ok')")
    assert code == 0 and out.strip() == "ok"


def _connect_code(host, port):
    return (f"import socket,sys\ns=socket.socket();s.settimeout(3)\ntry:\n s.connect(({host!r},{port}));print('connected')\n"
            "except OSError as e: print('errno', e.errno)")  # fmt: skip


def test_the_network_is_closed_unless_the_command_is_allowed(place):
    if sys.platform == "darwin":
        # A documentation address (RFC 5737): the rule refuses it at once (EPERM), unlike a network failure.
        _, out = run(place, _connect_code("192.0.2.1", 80))
        assert out.strip() == f"errno {errno.EPERM}", out
        _, out = run(place, _connect_code("192.0.2.1", 80), network=True)
        assert out.strip() != f"errno {errno.EPERM}", out
        return
    server = socket.socket()
    server.bind(("127.0.0.1", 0))
    server.listen(4)
    threading.Thread(target=lambda: [server.accept() for _ in range(2)], daemon=True).start()
    port = server.getsockname()[1]
    try:
        _, out = run(place, _connect_code("127.0.0.1", port))
        assert out.strip() != "connected", out  # a new network namespace: the host loopback is elsewhere
        _, out = run(place, _connect_code("127.0.0.1", port), network=True)
        assert out.strip() == "connected", out
    finally:
        server.close()


def test_loopback_inside_the_command_still_works(place):
    code = ("import socket,threading\ns=socket.socket();s.bind(('127.0.0.1',0));s.listen(1)\n"
            "threading.Thread(target=s.accept,daemon=True).start()\n"
            "c=socket.create_connection(('127.0.0.1',s.getsockname()[1]),timeout=3);print('ok')")  # fmt: skip
    rc, out = run(place, code)
    assert rc == 0 and out.strip() == "ok", out


def test_exit_codes_and_signals_are_the_same(place):
    import signal

    assert run(place, "import sys; sys.exit(7)")[0] == 7
    # sandbox-exec execs in place (-15); bwrap's PID 1 reports a signal as 128 + its number.
    expected = -signal.SIGTERM if TOOL == "sandbox-exec" else 128 + signal.SIGTERM
    assert run(place, "import os,signal; os.kill(os.getpid(), signal.SIGTERM)")[0] == expected


def test_the_cpu_limit_ends_a_busy_command(place, record_testsuite_property):
    """A busy command is stopped by its CPU-time limit, not by the wall clock (T-105).

    The limit is fixed at 2 CPU seconds here instead of the product's timeout × CPUs (checked in
    tests/test_gate_sandbox.py): on a 10-core machine that is 20 CPU seconds, which a single busy
    thread cannot use up within the 30 s wall-clock limit when the full test suite shares the
    cores. 2 s still ends within 30 s with the thread getting a fifteenth of one core.
    """
    started = time.monotonic()
    report = place.worktree / "cpu-used"
    code, _ = run(place, BUSY, report, cpu=True, cpu_seconds=2)
    stopped = {-signal.SIGXCPU, -signal.SIGKILL} if TOOL == "sandbox-exec" else {128 + signal.SIGXCPU, 128 + signal.SIGKILL}
    elapsed = time.monotonic() - started
    # The command's own CPU time (T-106): a limit several times larger, or a supervisor that kills
    # the command at once, still ends within 30 s, so the time used is what pins the limit. Reported
    # by the command itself: Linux RUSAGE_CHILDREN misses it when bwrap returns before reaping.
    used = float(report.read_text(encoding="utf-8")) if report.exists() else 0.0
    # Kept in the JUnit XML of a passing run too, as evidence for the platforms not checked by hand
    # (a suite property: record_property warns under the default xunit2 format).
    for name, value in (("cpu_used", used), ("exit_code", code), ("elapsed", round(elapsed, 1))):
        record_testsuite_property(f"cpu_limit_{name}", value)
    said = f"명령이 쓴 CPU {used}초(0이면 한 번도 보고하지 못함), 종료 코드 {code}, {elapsed:.1f}초"
    assert code in stopped and elapsed < 30, said
    assert 1.8 <= used < 2.6, f"{said}: 상한 2초가 아님"


# Reports its CPU time now and then: polling process_time() in every iteration keeps macOS from
# ever sending SIGXCPU (measured, T-106), so only every 500,000 iterations (~0.03-0.1 s of CPU).
BUSY = (
    "import os,sys,time\npath=sys.argv[1]; n=0\nwhile True:\n    n+=1\n    if n % 500000 == 0:\n"
    "        with open(path+'.tmp','w',encoding='utf-8') as f: f.write(repr(time.process_time()))\n"
    "        os.replace(path+'.tmp',path)\n"
)


def test_the_final_gate_runs_isolated_end_to_end(place, monkeypatch):
    """The verification adapter wraps the gate: its evidence says so and a secret stays unread."""
    from agent_dev.adapters import verification

    monkeypatch.setattr(verification, "evidence_digest", lambda bindings: "d")
    monkeypatch.setattr(verification, "commit_fingerprint", lambda bindings: "c")
    monkeypatch.setattr(G, "spec_for", lambda *a, **k: place.spec(False, False))
    seen = []
    real = G.with_evidence
    monkeypatch.setattr(G, "with_evidence", lambda evidence, isolation, failed: seen.append((evidence, isolation))
                        or real(evidence, isolation, failed))  # fmt: skip
    repository = SimpleNamespace(
        assert_change_allowed=lambda task, connection=None: None, secrets=(), clock=lambda: "now",
        task=lambda task: SimpleNamespace(state=verification.TaskStatus.VERIFYING),
        snapshot=lambda task: {"digest": "s", "resolved": {"verification": {"sandbox": "require", "commands": [
            {"name": "unit", "repository": "src", "command": [sys.executable, "-c", READ, str(place.home / ".ssh/id_rsa")]}]},
            "repositories": {"src": {"worktree": str(place.worktree)}}}},
        approved=lambda task: False, db=SimpleNamespace(path=place.config / "state.db"),
    )  # fmt: skip
    from agent_dev.domain.errors import DomainError, ErrorCode

    with pytest.raises(DomainError) as stopped:  # after the gate ran: approvals are checked before recording
        verification.VerificationAdapter(repository).verify("T", {})
    assert stopped.value.code == ErrorCode.APPROVAL_REQUIRED
    ((evidence, isolation),) = seen
    assert isolation["state"] == "isolated" and evidence.startswith("blocked") and "SECRET" not in evidence


# --- T-103: nothing is left behind; the keychain and name lookups stay closed (T-60 §6.2) -------

LINUX = sys.platform.startswith("linux")
# The grandchild names a unique marker in its own arguments: inside bwrap's PID namespace its pid
# means nothing to the host, so the host finds it by that marker (D11). On Linux it also leaves the
# process group (setsid): only the PID namespace ends it there.
GRANDCHILD = "import pathlib,sys,time; pathlib.Path(sys.argv[1]).write_text('ready'); time.sleep(120)"


def _gate_code(ready, marker):
    # The grandchild does not inherit the gate's stdout/stderr: a process holding the output pipe is
    # killed by the pipe cleanup (T-39 cleanup_pipe) anyway, which would hide a supervisor that no
    # longer ends the group after the grace period (T-106 plan §5-1 mutation 2).
    return (f"import subprocess,sys,time\nsubprocess.Popen([sys.executable,'-c',{GRANDCHILD!r},{str(ready)!r},{marker!r}],"
            f"start_new_session={LINUX},stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)\ntime.sleep(120)\n")  # fmt: skip


def _marked(marker):
    """Host pids whose command line carries ``marker`` (this test process excluded)."""
    found = []
    if LINUX:
        for entry in os.listdir("/proc"):
            if not entry.isdigit() or int(entry) == os.getpid():
                continue
            try:
                with open(f"/proc/{entry}/cmdline", "rb") as handle:
                    if marker.encode() in handle.read():
                        found.append(int(entry))
            except (FileNotFoundError, ProcessLookupError, PermissionError):
                continue
        return found
    listed = subprocess.run(["ps", "-axo", "pid=,command="], capture_output=True, text=True, check=False).stdout
    for line in listed.splitlines():
        pid, _, command = line.strip().partition(" ")
        if marker in command and pid.isdigit() and int(pid) != os.getpid():
            found.append(int(pid))
    return found


def _gone(marker, timeout=GONE_WAIT + 20):
    """Waits for the marked processes to end. 20 s over the guard's grace in this file only (T-106):
    the watch interval, the grace, the group kill and the macOS process listing all slow down under
    load. A condition wait, so a passing run takes no longer; the grace itself is not pinned here."""
    deadline = time.monotonic() + timeout
    while _marked(marker):
        if time.monotonic() >= deadline:
            return False
        time.sleep(0.05)
    return True


def _kill(marker):
    for pid in _marked(marker):
        try:
            os.kill(pid, signal.SIGKILL)
        except OSError:
            pass


def _wait_ready(ready, timeout=30, alive=lambda: True):
    deadline = time.monotonic() + timeout
    while not ready.exists():
        assert time.monotonic() < deadline and alive(), "the grandchild never started: nothing would be tested"
        time.sleep(0.02)


def _wrapped_gate(place, marker):
    ready = place.worktree / f"ready-{marker}"
    wrapped = G.wrap([sys.executable, "-c", _gate_code(ready, marker)], place.spec(), env=dict(os.environ),
                     cwd=place.worktree)  # fmt: skip
    if LINUX:  # what ends the grandchild there (C10): not a lucky accident
        assert "--unshare-pid" in wrapped.argv and "--die-with-parent" in wrapped.argv
    return ready, wrapped


def test_an_isolated_gate_that_times_out_leaves_no_process(place, monkeypatch):
    """The run loop's own deadline ends the gate and its grandchild (T-106: a stand-in clock).

    Starting three Pythons under load used to take longer than the 5-second deadline. Now the
    deadline is 60 s, and once the supervisor reported "ok" and the grandchild is up, the module's
    clock jumps an hour ahead: the run loop times out the same way, whatever the load."""
    from agent_dev.adapters import bounded_process

    marker = f"devroster-leftover-{uuid.uuid4().hex}"
    ready, wrapped = _wrapped_gate(place, marker)
    real, state = time.monotonic, {"armed": False, "jumped": 0}
    status = bounded_process._status

    def started(fd, deadline):  # only after the start phase: never the start status's own timeout
        answer = status(fd, deadline)
        state["armed"] = answer == "ok"
        return answer

    def monotonic():
        if state["armed"] and ready.exists():
            state["jumped"] += 1
            return real() + 3600
        return real()

    monkeypatch.setattr(bounded_process, "_status", started)
    monkeypatch.setattr(bounded_process, "time", SimpleNamespace(monotonic=monotonic, sleep=time.sleep, time=time.time))
    outcome = {}

    def call():
        try:
            run_bounded(wrapped.argv, cwd=place.worktree, env=dict(os.environ), timeout=60, limit=1000, watch_parent=True)
        except BaseException as error:  # noqa: BLE001 - examined in the test thread
            outcome["error"] = error

    try:
        started_at = time.monotonic()
        caller = threading.Thread(target=call, daemon=True)
        caller.start()
        caller.join(90)
        assert not caller.is_alive(), "the run loop did not end at its deadline"
        error = outcome.get("error")
        assert isinstance(error, subprocess.TimeoutExpired), repr(error)
        frames = []
        trace = error.__traceback__
        while trace is not None:
            frames.append(trace.tb_frame.f_code.co_name)
            trace = trace.tb_next
        assert frames[-1] == "run_bounded", f"timed out outside the run loop: {frames}"
        assert state["armed"] and state["jumped"] > 0 and ready.exists()
        assert _gone(marker), f"left behind after the timeout ({time.monotonic() - started_at:.1f}s)"
    finally:
        _kill(marker)


def test_an_isolated_gate_whose_parent_dies_leaves_no_process(place, tmp_path):
    marker = f"devroster-orphan-{uuid.uuid4().hex}"
    ready, wrapped = _wrapped_gate(place, marker)
    helper = (
        "import json,sys\nfrom agent_dev.adapters.bounded_process import run_bounded\n"
        f"run_bounded(json.loads({json.dumps(wrapped.argv)!r}), cwd={str(place.worktree)!r}, env=None, timeout=60, "
        "limit=1000, watch_parent=True)\n"
    )
    parent = subprocess.Popen([sys.executable, "-c", helper], cwd=os.getcwd())
    try:
        _wait_ready(ready, alive=lambda: parent.poll() is None)
        parent.kill()
        parent.wait()
        killed = time.monotonic()
        assert _gone(marker), f"left behind after DevRoster died ({time.monotonic() - killed:.1f} s)"
    finally:
        _kill(marker)
        if parent.poll() is None:
            parent.kill()
            parent.wait()


def _without(argv, rule):
    """The same isolated command with one profile rule taken out (the control run, D12)."""
    index = argv.index("-p") + 1
    lines = argv[index].splitlines()
    kept = [line for line in lines if rule not in line]
    assert len(kept) == len(lines) - 1, f"the profile has no single {rule!r} rule"
    return [*argv[:index], "\n".join(kept) + "\n", *argv[index + 1 :]]


def _darwin_run(place, argv, network=False):
    spec = place.spec(network)
    wrapped = G.wrap(argv, spec, env=dict(os.environ), cwd=place.worktree)
    return wrapped.argv


@pytest.mark.skipif(sys.platform != "darwin", reason="the macOS keychain service")
def test_the_keychain_service_is_closed_and_only_that_rule_closes_it(place):
    env = dict(os.environ, HOME=str(place.home))  # a fake home: only the search list is asked for
    isolated = _darwin_run(place, ["/usr/bin/security", "list-keychains"])
    closed = subprocess.run(isolated, cwd=place.worktree, env=env, capture_output=True, timeout=30, check=False)
    control = subprocess.run(_without(isolated, "com.apple.SecurityServer"), cwd=place.worktree, env=env,
                             capture_output=True, timeout=30, check=False)  # fmt: skip
    assert control.returncode == 0, control.stderr
    assert closed.returncode != 0, closed.stdout


LOOKUP = ("import socket,sys\nfor host in sys.argv[1:]:\n    try: socket.getaddrinfo(host, 80); print(host, 'ok')\n"
          "    except OSError as e: print(host, 'failed')")  # fmt: skip


@pytest.mark.skipif(sys.platform != "darwin", reason="mDNSResponder is the macOS name service")
def test_names_are_not_looked_up_unless_the_command_may_use_the_network(place):
    isolated = _darwin_run(place, [sys.executable, "-c", LOOKUP, "example.com", "localhost"])
    closed = subprocess.run(isolated, cwd=place.worktree, capture_output=True, text=True, timeout=60, check=False)
    assert closed.stdout.splitlines() == ["example.com failed", "localhost ok"], closed.stdout + closed.stderr
    control = subprocess.run(_without(isolated, "(deny network-outbound (remote unix-socket))"), cwd=place.worktree,
                             capture_output=True, text=True,
                             timeout=60, check=False)  # fmt: skip
    if control.stdout.startswith("example.com failed"):
        if os.environ.get("DEVROSTER_SANDBOX_TESTS") == "required":
            pytest.fail("this host cannot look up example.com: the control proves nothing")
        pytest.skip("this host cannot look up example.com (offline)")
    assert control.stdout.splitlines()[0] == "example.com ok", control.stdout + control.stderr


MOVE = "import os,sys\ntry: os.rename(sys.argv[1], sys.argv[2]); print('moved')\nexcept OSError as e: print('blocked', e.errno)"


def test_a_folder_above_a_protected_path_stays_in_place(place):
    """Moving the folder away would take the protected file out from under its rule (T-108)."""
    (place.home / ".config" / "git").mkdir(parents=True)
    (place.home / ".config" / "git" / "config").write_text("[user]", encoding="utf-8")
    code, out = run(place, MOVE, place.home / ".config", place.home / ".config2")
    assert code == 0 and out.strip().startswith("blocked"), out
    code, out = run(place, MOVE, place.home, place.root / "home2")
    assert code == 0 and out.strip().startswith("blocked"), out
    assert (place.home / ".config" / "git" / "config").read_text(encoding="utf-8") == "[user]"


def test_the_worktree_stays_in_place_while_its_inside_is_open(place):
    """A worktree moved away and replaced by a link would point the next command's writes
    anywhere: the worktree's own entry is fixed, everything inside it is not (T-108)."""
    code, out = run(place, MOVE, place.worktree, place.worktree.parent / "moved")
    assert code == 0 and out.strip().startswith("blocked"), out
    code, out = run(place, "import os,sys; os.mkdir(sys.argv[1]+'/d'); os.rename(sys.argv[1]+'/d', sys.argv[1]+'/e'); "
                           "os.rename(sys.argv[1]+'/app.py', sys.argv[1]+'/b.py'); print('ok')", place.worktree)  # fmt: skip
    assert code == 0 and out.strip() == "ok", out
    assert place.spec().refused == ""


def test_the_kept_worktree_still_answers_that_it_can_be_written(place):
    """Java's File.canWrite asks access(W_OK) of the project folder and Gradle 9 refuses to build
    when it says no: pinning the worktree must not answer no (T-119). The pin itself holds: no
    rename, and on macOS no mode change either (bubblewrap binds the worktree writable, where its
    owner may still chmod it)."""
    probe = ("import os,sys; w=sys.argv[1]; r=[os.access(w, os.W_OK)]\n"
             "for f in (lambda: os.rename(w, w + '-x'), lambda: os.chmod(w, 0o755)):\n"
             "    try: f(); r.append('allowed')\n"
             "    except OSError as e: r.append('blocked')\n"
             "print(*r)")  # fmt: skip
    code, out = run(place, probe, place.worktree)
    assert code == 0 and out.split()[:2] == ["True", "blocked"], out
    if TOOL == "sandbox-exec":
        assert out.split()[2] == "blocked", out
        acl = ("import subprocess,sys; r=subprocess.run(['/bin/chmod','+a','everyone deny search',sys.argv[1]],"
               "capture_output=True); print('allowed' if r.returncode == 0 else 'blocked')")  # fmt: skip
        code, out = run(place, acl, place.worktree)  # an ACL is checked apart from the mode
        assert code == 0 and out.strip() == "blocked", out


def test_the_worktree_emptied_cannot_be_removed_to_put_a_link_there(place):
    """T-160 PR-3c: DevRoster's git finds the worktree's Git folders by the folder itself
    (git_store.pin, which also refuses a link there): an isolated command that empties its
    worktree still cannot remove the folder or move it away to put a link in its place."""
    probe = ("import os,sys,shutil; w=sys.argv[1]\n"
             "for n in os.listdir(w):\n"
             "    p = os.path.join(w, n)\n"
             "    shutil.rmtree(p) if os.path.isdir(p) and not os.path.islink(p) else os.unlink(p)\n"
             "r = []\n"
             "for f in (lambda: os.rmdir(w), lambda: os.rename(w, w + '-x')):\n"
             "    try: f(); r.append('allowed')\n"
             "    except OSError: r.append('blocked')\n"
             "print(*r)")  # fmt: skip
    code, out = run(place, probe, place.worktree)
    assert code == 0 and out.split() == ["blocked", "blocked"], out
    assert place.worktree.is_dir() and not place.worktree.is_symlink()


def test_a_shell_file_kept_as_a_link_is_not_replaced(place):
    (place.root / "dotfiles").mkdir()
    (place.root / "dotfiles" / "bashrc").write_text("# mine", encoding="utf-8")
    (place.home / ".bashrc").symlink_to(place.root / "dotfiles" / "bashrc")
    code, out = run(place, "import os,sys\ntry: os.unlink(sys.argv[1]); print('removed')\nexcept OSError as e: print('blocked', e.errno)",
                    place.home / ".bashrc")  # fmt: skip
    assert code == 0 and out.strip().startswith("blocked"), out
    code, out = run(place, WRITE, place.home / ".bashrc", place.root / "dotfiles" / "bashrc")
    # macOS refuses with EPERM, Linux with EROFS (a read-only bind) or EACCES (hidden behind /dev/null)
    assert code == 0 and out.split()[::2] == ["blocked", "blocked"] and set(out.split()[1::2]) <= {"1", "13", "30"}, out
    assert (place.root / "dotfiles" / "bashrc").read_text(encoding="utf-8") == "# mine"


def test_nothing_is_written_in_the_home_but_the_project_cache_is(place):
    """Files left in the home would run outside isolation later (T-108): none are written there.
    Tool caches go to this project's cache folder, which the command's tools are pointed at."""
    spec = place.spec()
    targets = [place.home / ".config" / "new.conf", place.home / "newdir" / "x", place.home / ".claude.json",
               place.home / ".zshrc", place.home / "Library" / "x"]  # fmt: skip
    code, out = run(place, "import os,sys\nfor p in sys.argv[1:]:\n    try: os.makedirs(os.path.dirname(p), exist_ok=True); "
                           "open(p, 'a').write('x'); print('wrote')\n    except OSError as e: print('blocked', e.errno)",
                    *targets)  # fmt: skip
    assert code == 0 and out.split()[::2] == ["blocked"] * len(targets), out
    assert not (place.home / ".claude.json").exists() and (place.home / ".zshrc").read_text(encoding="utf-8") == "# shell"
    code, out = run(place, "import os; p = os.path.join(os.environ['UV_CACHE_DIR'], 'x'); os.makedirs(os.path.dirname(p), "
                           "exist_ok=True); open(p, 'w').write('c'); print(os.environ['UV_CACHE_DIR'])")  # fmt: skip
    assert code == 0 and out.strip().startswith(spec.cache), out
    with open(os.path.join(spec.cache, "uv", "x"), encoding="utf-8") as written:
        assert written.read() == "c"


def test_another_project_s_cache_is_not_read_but_this_one_is(place):
    """The cache root holds every project's cache and the fill copies: only this project's is
    open inside (T-138). Linux hides the root and binds this cache again; macOS denies its contents."""
    spec = place.spec()
    G.wrap([sys.executable, "-c", "pass"], spec, env={}, cwd=place.worktree)  # makes this project's folder
    root = Path(spec.cache_root)
    for folder in ("otherproject", sandbox_env.FILL):
        (root / folder).mkdir(parents=True, exist_ok=True)
        (root / folder / "x").write_text("OTHER", encoding="utf-8")
    (Path(spec.cache) / "mine").write_text("MINE", encoding="utf-8")
    code, out = run(place, READ, root / "otherproject" / "x", root / sandbox_env.FILL / "x", Path(spec.cache) / "mine")
    assert code == 0 and "OTHER" not in out and out.split()[::2][:2] == ["blocked", "blocked"] and "read MINE" in out, out
    code, out = run(place, "import os,sys\ntry: print(sorted(os.listdir(sys.argv[1])))\nexcept OSError as e: print('blocked', e.errno)",
                    root)  # fmt: skip
    assert "otherproject" not in out, out
    code, out = run(place, WRITE, Path(spec.cache) / "new")
    assert code == 0 and out.strip() == "wrote", out


@pytest.mark.skipif(TOOL != "sandbox-exec", reason="a macOS rule (Linux hides the root)")
def test_another_project_s_cache_cannot_be_run_or_mapped_but_this_one_can(place):
    """Running or loading a file is its own operation on macOS: other projects' caches are closed
    for it too, this project's cache is not (T-138)."""
    spec = place.spec()
    G.wrap([sys.executable, "-c", "pass"], spec, env={}, cwd=place.worktree)
    other = Path(spec.cache_root) / "otherproject"
    other.mkdir(parents=True, exist_ok=True)
    for folder in (other, Path(spec.cache)):
        shutil.copy2(os.path.realpath(sys.executable), folder / "py")
    code = ("import subprocess,sys\nfor p in sys.argv[1:]:\n    try: print(subprocess.run([p, '-S', '-c', 'print(7)'], "
            f"env={{'PYTHONHOME': {sys.base_prefix!r}}}, capture_output=True, text=True).stdout.strip() or 'none')\n    except OSError as e: print('blocked', e.errno)")  # fmt: skip
    _, out = run(place, code, other / "py", Path(spec.cache) / "py")
    assert out.split()[:2] == ["blocked", "1"] and out.split()[-1] == "7", out


@pytest.mark.skipif(TOOL != "sandbox-exec", reason="a macOS rule (Linux hides the root and binds the worktree again)")
def test_a_worktree_below_the_cache_root_can_still_run_its_programs(place):
    """A cache root set above the worktree (DEVROSTER_SANDBOX_CACHE) closes running files under it,
    but the worktree is opened again for that like this project's cache (T-149)."""
    spec = place.spec()
    above = os.path.dirname(spec.writable[0])
    spec = dataclasses.replace(spec, cache_root=above, cache=os.path.join(above, "cachekey"))
    other = Path(above) / "otherkey"
    other.mkdir(parents=True, exist_ok=True)
    for folder in (Path(spec.writable[0]), other):
        shutil.copy2(os.path.realpath(sys.executable), folder / "py")
    code = ("import subprocess,sys\nfor p in sys.argv[1:]:\n    try: print(subprocess.run([p, '-S', '-c', 'print(7)'], "
            f"env={{'PYTHONHOME': {sys.base_prefix!r}}}, capture_output=True, text=True).stdout.strip() or 'none')\n    except OSError as e: print('blocked', e.errno)")  # fmt: skip
    wrapped = G.wrap([sys.executable, "-c", code, str(Path(spec.writable[0]) / "py"), str(other / "py")], spec, env={},
                     cwd=place.worktree)  # fmt: skip
    out = run_bounded(wrapped.argv, cwd=place.worktree, env={}, timeout=30, limit=10_000).output.decode()
    assert out.split()[0] == "7" and out.split()[1:3] == ["blocked", "1"], out


def test_the_cache_folder_and_its_neighbours_stay_as_made(place):
    spec = place.spec()
    G.wrap([sys.executable, "-c", "pass"], spec, env={}, cwd=place.worktree)  # makes the folder
    neighbour = os.path.join(spec.cache_root, "0" * 16)
    record = os.path.join(spec.cache_root, ".state", "kept.json")
    os.makedirs(neighbour, exist_ok=True)  # both exist on the host: macOS refuses by rule, Linux hides the whole root (T-138)
    os.makedirs(os.path.dirname(record), exist_ok=True)
    Path(record).write_text("RECORD", encoding="utf-8")
    state = os.path.join(spec.cache_root, ".state", "x.json")
    code, out = run(place, WRITE, os.path.join(neighbour, "x"), state)
    # Another project's cache and the records (T-111): macOS denies (EPERM), Linux's hidden root has neither (ENOENT).
    lines = out.strip().splitlines()
    refused = f"blocked {errno.EPERM}" if TOOL == "sandbox-exec" else f"blocked {errno.ENOENT}"  # the rule, or the root hidden (T-150)
    assert code == 0 and lines == [refused, refused], out
    assert not os.path.exists(state) and not os.path.exists(os.path.join(neighbour, "x")), out
    code, out = run(place, READ, record)
    assert code == 0 and out.strip().startswith("blocked") and "RECORD" not in out, out  # not seen inside
    code, out = run(place, MOVE, spec.cache, spec.cache + "-moved")
    assert code == 0 and out.strip().startswith("blocked"), out
    code, out = run(place, MOVE, os.path.join(spec.cache, "gradle"), os.path.join(spec.cache, "g2"))
    assert code == 0 and out.strip().startswith("blocked"), out
    settings = os.path.join(spec.cache, "gradle", "gradle.properties")
    code, out = run(place, "import os,sys\ntry: os.unlink(sys.argv[1]); print('removed')\nexcept OSError as e: print('blocked', e.errno)",
                    settings)  # fmt: skip
    assert code == 0 and out.strip().startswith("blocked"), out


@pytest.mark.skipif(TOOL == "sandbox-exec", reason="Linux binds the user's tool settings into the cache (macOS links them)")
def test_a_missing_tool_setting_reads_empty_and_a_present_one_stays_read_only(place):
    """T-139/T-150: a setting the user does not have is /dev/null with device access (read empty,
    written and thrown away, the placeholder unchanged); one the user has stays read-only."""
    spec = place.spec()
    G.wrap([sys.executable, "-c", "pass"], spec, env={}, cwd=place.worktree)
    missing = os.path.join(spec.cache, "cargo", "config.toml")
    present = place.home / ".gradle" / "gradle.properties"
    present.parent.mkdir(parents=True, exist_ok=True)
    present.write_text("org.gradle.daemon=false", encoding="utf-8")
    kept = os.path.join(spec.cache, "gradle", "gradle.properties")
    code, out = run(place, READ, missing, kept)
    assert code == 0 and out.splitlines()[0] == "read " and "daemon=false" in out, out
    code, out = run(place, WRITE, missing, kept)
    assert code == 0 and out.split()[0] == "wrote" and out.split()[1] == "blocked", out
    assert os.path.getsize(missing) == 0 and present.read_text(encoding="utf-8") == "org.gradle.daemon=false"


def test_a_repository_outside_the_home_keeps_its_neighbours(place):
    """The repository's folder holds other repositories whose hooks run later (N3): only this
    task's worktree is written there."""
    (place.root / "other-repo" / ".git" / "hooks").mkdir(parents=True)
    code, out = run(place, WRITE, place.root / "other-repo" / ".git" / "hooks" / "pre-commit", place.worktree / "ok")
    assert code == 0 and out.split()[0] == "blocked" and out.split()[-1] == "wrote", out
    assert not (place.root / "other-repo" / ".git" / "hooks" / "pre-commit").exists()


def test_a_link_in_the_home_does_not_take_a_write_outside_it(place):
    """Dotfiles kept on another disk: a write through the home's link (or through DevRoster's own
    read-only link to the user's Gradle settings) lands nowhere (X1)."""
    away = place.root.parent / f"{place.root.name}-away"
    (away / "nvim").mkdir(parents=True)
    (away / "gradle" / "init.d").mkdir(parents=True)
    (place.home / ".config").mkdir(exist_ok=True)
    (place.home / ".config" / "nvim").symlink_to(away / "nvim")
    (place.home / ".gradle").symlink_to(away / "gradle")
    spec = place.spec()
    G.wrap([sys.executable, "-c", "pass"], spec, env={}, cwd=place.worktree)  # makes the cache and its links
    code, out = run(place, WRITE, place.home / ".config" / "nvim" / "init.lua", away / "nvim" / "x",
                    os.path.join(spec.cache, "gradle", "init.d", "evil.gradle"))  # fmt: skip
    assert code == 0 and out.split()[::2] == ["blocked"] * 3, out
    assert list((away / "nvim").iterdir()) == [] and list((away / "gradle" / "init.d").iterdir()) == []


def test_a_history_file_linked_to_dev_null_keeps_dev_null_writable(place):
    (place.home / ".bash_history").symlink_to("/dev/null")
    code, out = run(place, WRITE, "/dev/null")
    assert code == 0 and out.strip() == "wrote", out


# ---- reaching other programs (T-110, macOS) ---------------------------------------------------

darwin_only = pytest.mark.skipif(TOOL != "sandbox-exec", reason="macOS rules (Linux: T-110 Linux part)")


@pytest.fixture
def short(monkeypatch):
    """Socket paths are limited to 104 bytes: a short folder outside the user's temporary folders
    for the test's own servers, and the projects' temporary folders under it too."""
    import shutil
    import tempfile

    folder = os.path.realpath(tempfile.mkdtemp(prefix="drt", dir="/private/tmp"))
    os.mkdir(os.path.join(folder, "p"), 0o700)
    monkeypatch.setenv("DEVROSTER_SANDBOX_TMP", os.path.join(folder, "p"))
    yield folder
    subprocess.run(["/bin/chmod", "-R", "u+rwx", folder], check=False)
    shutil.rmtree(folder, ignore_errors=True)


def _server(path):
    server = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    server.bind(path)
    server.listen(1)
    server.settimeout(5)
    return server


CONNECT = ("import socket,sys\nfor p in sys.argv[1:]:\n    s=socket.socket(socket.AF_UNIX)\n"
           "    try: s.connect(p); print('reached')\n    except OSError as e: print('blocked', e.errno)")  # fmt: skip


@darwin_only
def test_a_program_outside_is_not_reached_by_its_socket_but_the_projects_own_folder_is(place, short):
    spec = place.spec()
    G.wrap([sys.executable, "-c", "pass"], spec, env={}, cwd=place.worktree)  # makes the temporary folder
    outside, own = os.path.join(short, "out.sock"), os.path.join(spec.tmp, "own.sock")
    servers = [_server(outside), _server(own)]
    try:
        code, out = run(place, CONNECT, outside, own)
        assert code == 0 and out.split() == ["blocked", "1", "reached"], out
    finally:
        for server in servers:
            server.close()


@darwin_only
def test_sockets_and_folders_are_made_and_moved_only_where_the_command_writes(place, short):
    """A socket (or a folder holding one) of a program outside cannot be moved into reach, and a
    folder outside cannot be made (U8); in the project's temporary folder everything works."""
    os.mkdir(os.path.join(short, "app"))
    servers = [_server(os.path.join(short, "app", "s.sock")), _server(os.path.join(short, "f.sock"))]
    code_text = ("import os,socket,sys,tempfile\nt=tempfile.gettempdir()\nfor a,b in ((sys.argv[1],t+'/app'),"
                 "(sys.argv[2],t+'/f.sock'),(sys.argv[3],None)):\n    try:\n        os.rename(a,b) if b else os.mkdir(a)\n"
                 "        print('done')\n    except OSError as e: print('blocked', e.errno)\n"
                 "s=socket.socket(socket.AF_UNIX); s.bind(t+'/mine.sock'); s.listen(1)\n"
                 "c=socket.socket(socket.AF_UNIX); c.connect(t+'/mine.sock'); os.mkdir(t+'/d'); os.rmdir(t+'/d'); print('own ok')")  # fmt: skip
    try:
        code, out = run(place, code_text, os.path.join(short, "app"), os.path.join(short, "f.sock"),
                        os.path.join(short, "made"))  # fmt: skip
        assert code == 0 and out.splitlines() == ["blocked 1", "blocked 1", "blocked 1", "own ok"], out
        assert os.path.exists(os.path.join(short, "app", "s.sock")) and not os.path.exists(os.path.join(short, "made"))
    finally:
        for server in servers:
            server.close()


@darwin_only
def test_signals_reach_only_the_commands_own_processes(place):
    outside = subprocess.Popen(["/bin/sleep", "30"])
    try:
        code_text = ("import os,signal,subprocess,sys\npid=int(sys.argv[1])\nos.kill(pid,0); print('alive')\n"
                     "try: os.kill(pid, signal.SIGTERM); print('killed')\nexcept OSError as e: print('blocked', e.errno)\n"
                     "child=subprocess.Popen(['/bin/sleep','30']); child.terminate(); child.wait(); print('own child ok')")  # fmt: skip
        code, out = run(place, code_text, outside.pid)
        assert code == 0 and out.splitlines() == ["alive", "blocked 1", "own child ok"], out
        assert outside.poll() is None
    finally:
        outside.kill()
        outside.wait()


# Linux scans every /proc entry it can see; macOS asks for that process's arguments and environment.
# The marker comes in reversed so the command's own arguments never hold it.
PEEK = """import os, sys
mark, pid = sys.argv[1][::-1].encode(), int(sys.argv[2])
seen = []
if sys.platform == "darwin":
    import ctypes, ctypes.util
    libc = ctypes.CDLL(ctypes.util.find_library("c"))
    mib, size = (ctypes.c_int * 3)(1, 49, pid), ctypes.c_size_t(0)
    if libc.sysctl(mib, 3, None, ctypes.byref(size), None, 0) == 0:
        buf = ctypes.create_string_buffer(size.value)
        if libc.sysctl(mib, 3, buf, ctypes.byref(size), None, 0) == 0:
            seen.append(buf.raw[: size.value])
else:
    for entry in os.listdir("/proc"):
        for part in ("cmdline", "environ"):
            try: seen.append(open(f"/proc/{entry}/{part}", "rb").read())
            except OSError: pass
print("arguments", any(mark + b"-argument" in s for s in seen), "environment", any(mark + b"-environment" in s for s in seen))
"""


# Both OS hide them from a process that asks the kernel: Linux by its own process namespace, macOS by
# refusing the procargs sysctls together with other processes' pidinfo (T-195; T-134 measured them
# readable before). On macOS ``pgrep -lf`` still shows arguments, through a system service (documented).
def test_another_processs_arguments_and_environment_are_not_seen(place):
    mark = f"T134-{uuid.uuid4().hex}"
    outside = subprocess.Popen([sys.executable, "-I", "-c", "import time; time.sleep(60)", f"{mark}-argument"],
                               env={"MARK": f"{mark}-environment", "PATH": "/usr/bin:/bin"})  # fmt: skip
    try:
        # Outside isolation the same reading finds both: the check itself works.
        plain = subprocess.run([sys.executable, "-I", "-c", PEEK, mark[::-1], str(outside.pid)], capture_output=True,
                               text=True, env={"PATH": "/usr/bin:/bin"}, timeout=30, check=False)  # fmt: skip
        assert plain.stdout.split() == ["arguments", "True", "environment", "True"], plain.stdout + plain.stderr
        code, out = run(place, PEEK, mark[::-1], outside.pid)
        words = out.split()
        assert code == 0 and words == ["arguments", "False", "environment", "False"], out
    finally:
        outside.kill()
        outside.wait()


@darwin_only
def test_the_projects_temporary_folder_stays_and_others_are_not_read(place, short):
    spec = place.spec()
    G.wrap([sys.executable, "-c", "pass"], spec, env={}, cwd=place.worktree)
    other = os.path.join(spec.tmp_root, "0" * 16)
    os.mkdir(other, 0o700)
    with open(os.path.join(other, "x"), "w", encoding="utf-8") as handle:
        handle.write("other")
    code, out = run(place, MOVE, spec.tmp, place.worktree / "moved")  # into a place it may write
    assert code == 0 and out.strip().startswith("blocked") and os.path.isdir(spec.tmp), out
    code, out = run(place, READ, os.path.join(other, "x"))
    assert code == 0 and out.strip().startswith("blocked") and "other" not in out, out


@darwin_only
def test_folders_in_the_users_temporary_folder_stay_usable(place):
    """Swift and Xcode keep temporary folders there (U7): made, moved and removed as before."""
    spot = place.root.parent / f"{place.root.name}-scratch"
    spot.mkdir()
    code, out = run(place, "import os,sys; d=sys.argv[1]; os.mkdir(d+'/a'); os.rename(d+'/a', d+'/b'); os.rmdir(d+'/b'); print('ok')",
                    spot)  # fmt: skip
    assert code == 0 and out.strip() == "ok", out


@darwin_only
def test_a_debugging_port_on_this_computer_is_not_reached(place):
    listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        try:
            listener.bind(("127.0.0.1", 2828))  # Firefox Marionette's port
        except OSError:
            pytest.skip("port 2828 is in use here")
        listener.listen(1)
        # With the network on, so only the debugging-port rule refuses it (without, every port open outside is,
        # T-183); the control: a server the command opens itself.
        code_text = ("import socket,sys\nown=socket.socket(); own.bind(('127.0.0.1', 0)); own.listen(1)\n"
                     "for p in (int(sys.argv[1]), own.getsockname()[1]):\n    s=socket.socket()\n"
                     "    try: s.connect(('127.0.0.1', p)); print('reached')\n    except OSError as e: print('blocked', e.errno)")  # fmt: skip
        code, out = run(place, code_text, 2828, network=True)
        assert code == 0 and out.split() == ["blocked", "1", "reached"], out
    finally:
        listener.close()


@darwin_only
def test_the_clipboard_is_not_reached(place):
    code, out = run(place, "import subprocess; print(subprocess.run(['/usr/bin/pbpaste'], stdout=subprocess.DEVNULL, "
                           "stderr=subprocess.DEVNULL).returncode != 0)")  # fmt: skip
    assert code == 0 and out.strip() == "True", out


@darwin_only
def test_a_link_to_a_socket_outside_reaches_nothing(place, short):
    spec = place.spec()
    G.wrap([sys.executable, "-c", "pass"], spec, env={}, cwd=place.worktree)
    server = _server(os.path.join(short, "s.sock"))
    try:
        code_text = ("import os,socket,sys,tempfile\nl=tempfile.gettempdir()+'/l.sock'\nos.symlink(sys.argv[1], l)\n"
                     "s=socket.socket(socket.AF_UNIX)\ntry: s.connect(l); print('reached')\nexcept OSError as e: print('blocked', e.errno)")  # fmt: skip
        code, out = run(place, code_text, os.path.join(short, "s.sock"))
        assert code == 0 and out.strip().startswith("blocked"), out
    finally:
        server.close()


@darwin_only
def test_a_protected_folder_in_the_users_temporary_folder_stays_in_place(place):
    """The check server keeps its records under the user's temporary folder: folder work there is
    allowed (U7), but not on what is protected."""
    records = place.root.parent / f"{place.root.name}-checks" / "records"
    records.mkdir(parents=True)
    spec = G.Spec.from_json(G.with_write_blocked(place.spec().to_json(), records.parent))
    wrapped = G.wrap([sys.executable, "-c", MOVE, str(records), str(records.parent.parent / "moved")], spec,
                     env={}, cwd=place.worktree)  # fmt: skip
    result = run_bounded(wrapped.argv, cwd=place.worktree, env={}, timeout=30, limit=10_000)
    assert result.returncode == 0 and result.output.decode().strip().startswith("blocked"), result.output
    assert records.is_dir()


# --- T-73 1a: an AI CLI in isolation, its own home written (a fake CLI; nothing calls this yet) --

FAKE_CLI = r'''
import json, os, sys
home, other, kept, skills = sys.argv[1:5]
out = {}
def attempt(name, action):
    try:
        out[name] = action()
    except OSError as error:
        out[name] = "blocked"
attempt("other_login", lambda: open(os.path.join(other, "auth.json")).read())
attempt("own_login", lambda: open(os.path.join(home, "token.json")).read())
def refresh():  # a login refresh: a new file put in place by rename
    with open(os.path.join(home, "token.json.tmp"), "w") as f:
        f.write("REFRESHED")
    os.replace(os.path.join(home, "token.json.tmp"), os.path.join(home, "token.json"))
    return "ok"
attempt("refresh", refresh)
attempt("kept_write", lambda: open(kept, "a").write("x"))
attempt("kept_replace", lambda: os.replace(os.path.join(home, "token.json"), kept))
attempt("skill_read", lambda: open(os.path.join(skills, "SKILL.md")).read())
attempt("skill_write", lambda: open(os.path.join(skills, "SKILL.md"), "a").write("x"))
attempt("home_moved", lambda: os.rename(home, home + "-moved"))
deep = os.path.join(home, ".gemini")
def swap():  # move the folder holding a kept file away, write the file, move it back
    os.rename(deep, deep + "-away")
    open(os.path.join(deep + "-away", "DEVROSTER-a.md"), "a").write("x")
    os.rename(deep + "-away", deep)
    return "swapped"
attempt("deep_swap", swap)
attempt("deep_write", lambda: open(os.path.join(deep, "DEVROSTER-a.md"), "a").write("x"))
attempt("deep_other", lambda: open(os.path.join(deep, "oauth.json"), "w").write("NEW"))
attempt("new_folder", lambda: os.mkdir(os.path.join(home, "sessions")) or "made")
attempt("own_rename", lambda: os.replace(os.path.join(deep, "oauth.json"), os.path.join(deep, "oauth.old")) or "moved")
print(json.dumps(out))
'''


def test_a_cli_reads_and_refreshes_only_its_own_login_and_cannot_change_devroster_s_files(place):
    claude, codex, skills = place.mgmt / "cli" / "claude", place.mgmt / "cli" / "codex", place.mgmt / "skills"
    for folder in (claude, codex, skills):
        folder.mkdir(parents=True, exist_ok=True)
    (claude / "token.json").write_text("OWN", encoding="utf-8")
    (claude / "settings.json").write_text("{}", encoding="utf-8")
    (claude / ".gemini").mkdir()
    (claude / ".gemini" / "DEVROSTER-a.md").write_text("RULES", encoding="utf-8")
    (codex / "auth.json").write_text("OTHER", encoding="utf-8")
    (skills / "SKILL.md").write_text("SKILL", encoding="utf-8")
    base = place.spec(network=True)
    spec = G.spec_for({"verification": {"sandbox": "require"}}, bindings={"src": {"worktree": str(place.worktree),
                      "path": str(place.source), "common_dir": str(place.source / ".git")}},
                      locations=None, home=place.home, management=place.mgmt, default_home=place.root / "defhome",
                      network=True, timeout=2, kind="cli", app_home=claude,
                      app_kept=[claude / "settings.json", claude / ".gemini" / "DEVROSTER-a.md"],
                      readable=[skills])  # fmt: skip
    assert spec.app_home and not spec.refused and base.app_home == ""
    env = {"PATH": os.environ.get("PATH", ""), "HOME": str(place.home)}
    wrapped = G.wrap([sys.executable, "-c", FAKE_CLI, str(claude), str(codex), str(claude / "settings.json"), str(skills)],
                     spec, env=env, cwd=place.worktree)  # fmt: skip
    assert wrapped.isolation["state"] == "isolated"
    result = run_bounded(wrapped.argv, cwd=place.worktree, env=env, timeout=30, limit=100_000, watch_parent=True)
    out = json.loads(result.output.decode("utf-8", errors="replace").strip().splitlines()[-1])
    assert out["other_login"] == "blocked" and out["own_login"] == "OWN" and out["refresh"] == "ok", out
    assert out["kept_write"] == out["kept_replace"] == out["skill_write"] == out["home_moved"] == "blocked", out
    assert out["skill_read"] == "SKILL", out
    assert out["deep_swap"] == out["deep_write"] == "blocked" and out["deep_other"] == 3, out  # the CLI's own file is written
    assert out["new_folder"] == "made" and out["own_rename"] == "moved", out  # its own work in its home is not held
    assert (claude / ".gemini" / "DEVROSTER-a.md").read_text(encoding="utf-8") == "RULES"
    assert (claude / "token.json").read_text(encoding="utf-8") == "REFRESHED"
    assert (claude / "settings.json").read_text(encoding="utf-8") == "{}" and claude.is_dir()


@pytest.mark.skipif(TOOL != "sandbox-exec", reason="Linux hides the user's temporary folders")
def test_a_hard_link_left_in_the_clone_folder_never_changes_the_original(place):
    """T-206: Chrome leaves hard links of its own program in the user's X folder."""
    spec = place.spec()
    assert spec.user_tmp, "the folder is known on macOS"
    original = place.source / "original"
    original.write_text("ORIGINAL", encoding="utf-8")
    os.utime(original, (1000, 1000))
    before = original.stat()
    clones, ours = Path(spec.user_tmp) / "X", f"t206-test-{uuid.uuid4().hex}"
    there = clones.exists()
    (clones / ours).mkdir(parents=True)
    link, new = clones / ours / "clone", Path(spec.user_tmp) / "T" / ours
    try:
        os.link(original, link)
        # A file opened again by its operation's own name (T-159), were DevRoster's folder kept there.
        again = clones / ours / "again"
        again.write_text("", encoding="utf-8")
        spec = dataclasses.replace(spec, writable_again=(str(again),))
        names = {"lower": str(link).replace("/X/", "/x/"), "alias": str(link).removeprefix("/private"), "volume": "/System/Volumes/Data" + str(link)}
        there_too = {name for name, path in names.items() if os.path.exists(path) and os.path.samefile(path, link)}
        program = (
            "import os, sys\nlink, new = sys.argv[1:]\n"
            "lower = link.replace('/X/', '/x/')\n"
            "def attempt(name, action):\n"
            "    try: action(); print(name, 'DONE')\n"
            "    except OSError as exc: print(name, 'blocked', exc.errno)\n"
            "attempt('write', lambda: open(link, 'a').write('x'))\n"
            "attempt('lower', lambda: open(lower, 'a').write('x'))\n"
            "attempt('alias', lambda: open(link.removeprefix('/private'), 'a').write('x'))\n"
            "attempt('volume', lambda: open('/System/Volumes/Data' + link, 'a').write('x'))\n"
            "attempt('again', lambda: open(os.path.dirname(link) + '/again', 'a').write('x'))\n"
            "attempt('mode', lambda: os.chmod(link, 0o600))\n"
            "attempt('times', lambda: os.utime(link, (1, 1)))\n"
            "attempt('move', lambda: os.rename(link, 'moved'))\n"
            "attempt('link', lambda: os.link(link, 'linked'))\n"
            "attempt('file', lambda: open(link + '2', 'w'))\n"
            "attempt('folder', lambda: os.mkdir(os.path.dirname(link) + '/folder'))\n"
            "attempt('temporary', lambda: open(new, 'w').write('x'))\n"
        )
        wrapped = G.wrap([sys.executable, "-c", program, str(link), str(new)], spec, env=dict(os.environ), cwd=str(place.worktree))  # fmt: skip
        try:
            done = subprocess.run(wrapped.argv, check=False, cwd=place.worktree, capture_output=True, text=True, encoding="utf-8", timeout=60)  # fmt: skip
        finally:
            wrapped.release()
    finally:
        shutil.rmtree(clones / ours, ignore_errors=True)
        new.unlink(missing_ok=True)
        if not there:
            clones.rmdir()
    lines = done.stdout.splitlines()
    assert lines[-1] == "temporary DONE" and len(lines) == 12, done.stderr
    refused = {line.split()[0] for line in lines if line.endswith((f" blocked {errno.EPERM}", f" blocked {errno.EACCES}"))}
    assert {line.split()[0] for line in lines[:-1]} - refused <= set(names) - there_too, lines  # an alias this Mac has not
    after = original.stat()
    assert original.read_text(encoding="utf-8") == "ORIGINAL"
    assert (after.st_mode, after.st_mtime_ns) == (before.st_mode, before.st_mtime_ns)


@pytest.mark.parametrize("mode", ["require", "prefer"])
def test_a_worktree_file_linked_outside_runs_nothing(place, mode):
    """T-206: isolation judges the path opened, so the original would change with it."""
    original, link = place.source / "original", place.worktree / "linked"
    original.write_text("ORIGINAL", encoding="utf-8")
    os.link(original, link)
    spec = dataclasses.replace(place.spec(), mode=mode)
    command = [sys.executable, "-c", "open('linked', 'a').write('x'); print('ran')"]
    with pytest.raises(G.SandboxRefused) as refused:
        G.wrap(command, spec, env=dict(os.environ), cwd=str(place.worktree))
    assert "파일 1개" in str(refused.value) and "복사본" in str(refused.value)
    assert original.read_text(encoding="utf-8") == "ORIGINAL"

    link.unlink()
    shutil.copy(original, link)  # a copy of its own, and links inside the worktree: it runs
    os.link(place.worktree / "app.py", place.worktree / "app2.py")
    wrapped = G.wrap(command, spec, env=dict(os.environ), cwd=str(place.worktree))
    try:
        done = subprocess.run(wrapped.argv, check=False, cwd=place.worktree, capture_output=True, text=True, encoding="utf-8", timeout=60)  # fmt: skip
    finally:
        wrapped.release()
    assert done.stdout == "ran\n", done.stderr
    assert original.read_text(encoding="utf-8") == "ORIGINAL"


@darwin_only
def test_a_jvm_outside_is_never_reached_through_its_attach_socket(place, short):
    """T-120: a JVM outside the isolation listening for attach (jcmd, an agent load) is not reached,
    its socket is not removed or moved, and no attach socket is made to pose as one; the worktree's
    own sockets still work."""
    folder = os.path.join(short, "T")
    os.mkdir(folder, 0o700)
    theirs = os.path.join(folder, ".java_pid999999")
    server = _server(theirs)
    spec = dataclasses.replace(place.spec(), user_tmp=short)
    code_text = ("import os,socket,sys\nt,mine=sys.argv[1:3]\n"
                 "def connect():\n    s=socket.socket(socket.AF_UNIX); s.connect(t)\n"
                 "for name,act in (('connect',connect),('unlink',lambda: os.unlink(t)),('rename',lambda: os.rename(t,t+'0')),"
                 "('pose',lambda: socket.socket(socket.AF_UNIX).bind(mine)),('pose_tmp',lambda: socket.socket(socket.AF_UNIX).bind(mine+'.tmp')),"
                 "('work',lambda: socket.socket(socket.AF_UNIX).bind('w.sock')),('link',lambda: os.symlink(os.path.abspath('w.sock'), mine)),"
                 "('file',lambda: open(mine,'w').close()),('attach_file',lambda: open(os.path.join(os.path.dirname(mine),'.attach_pid4242'),'w').close())):\n"
                 "    try: act(); print(name,'done')\n    except OSError as e: print(name,'blocked')")  # fmt: skip
    env = {"PATH": os.environ.get("PATH", ""), "HOME": str(place.home)}
    try:
        wrapped = G.wrap([sys.executable, "-c", code_text, theirs, os.path.join(folder, ".java_pid4242")], spec,
                         env=env, cwd=place.worktree)  # fmt: skip
        result = run_bounded(wrapped.argv, cwd=place.worktree, env=env, timeout=30, limit=100_000, watch_parent=True)
        out = result.output.decode("utf-8", errors="replace").splitlines()
        assert out == ["connect blocked", "unlink blocked", "rename blocked", "pose blocked", "pose_tmp blocked", "work done",
                       "link blocked", "file blocked", "attach_file blocked"], out  # no link posing as a JVM's socket
        assert os.path.exists(theirs) and not os.path.exists(os.path.join(folder, ".java_pid4242"))
    finally:
        server.close()


def test_a_home_link_to_a_file_not_made_yet_cannot_make_it_from_inside(place):
    """T-111 (C1): bwrap cannot bind a target that does not exist; its nearest folder is read-only
    instead, so the file a later shell would run is not made through the link or directly. The
    worktree stays writable (macOS denies the path itself)."""
    outside = os.environ.get("DEVROSTER_TEST_OUTSIDE_TMP", "")
    if TOOL == "bwrap" and not outside:  # under /tmp the isolation's own /tmp hides it: no guard tested
        pytest.skip("Linux: needs DEVROSTER_TEST_OUTSIDE_TMP, a folder outside the home and /tmp (CI makes one)")
    away = (Path(outside) if TOOL == "bwrap" else place.root.parent) / f"{place.root.name}-dots"
    (away / "dots").mkdir(parents=True)
    (place.home / ".zshrc_extra").symlink_to(away / "dots" / "zshrc")  # target missing
    code, out = run(place, WRITE, place.home / ".zshrc_extra", away / "dots" / "zshrc", place.worktree / "ok")
    assert code == 0 and out.split() == ["blocked", out.split()[1], "blocked", out.split()[3], "wrote"], out
    assert not (away / "dots" / "zshrc").exists() and (place.worktree / "ok").exists()


def test_a_protected_place_inside_a_folder_opened_again_is_not_read(place):
    """T-131: macOS opens a reopened folder with file-read-data by name, and a named operation wins
    over file-read* whatever the order: the protected place inside is denied by name again. A
    project there keeps its worktree (inside contents denied again) read and written."""
    opened = place.root / "reopened"
    secret, content, mine = opened / "secret", opened / "content", opened / "content" / "wt"
    for folder in (secret, mine):
        folder.mkdir(parents=True)
    for file in (secret / "f", content / "f", mine / "f"):
        file.write_text("HIDDEN" if file.parent != mine else "MINE", encoding="utf-8")
    (opened / "plain").write_text("OPEN", encoding="utf-8")
    base = place.spec()
    # Nothing kept from being written around it (a folder this run's environment names may hold the test
    # folder): rules opening again what such a folder holds are refused (T-198 PR③a, row F).
    spec = dataclasses.replace(base, reopen=(str(opened),), writable=base.writable + (str(mine),),
                               protected_write=tuple(p for p in base.protected_write if not opened.is_relative_to(p)),
                               protected_read=base.protected_read + (str(secret),),
                               content_read=base.content_read + (str(content),))  # fmt: skip
    files = (secret / "f", content / "f", opened / "plain", mine / "f")
    lines = []
    for code in (READ, WRITE):
        wrapped = G.wrap([sys.executable, "-c", code, *map(str, files)], spec, env={}, cwd=place.worktree)
        result = run_bounded(wrapped.argv, cwd=place.worktree, env={}, timeout=30, limit=10_000)
        assert result.returncode == 0, result.output
        lines += result.output.decode().splitlines()
    assert lines[0].startswith("blocked") and lines[2] == "read OPEN" and lines[3] == "read MINE", lines
    if TOOL == "sandbox-exec":  # Linux keeps contents readable (no file-read-data there)
        assert lines[1].startswith("blocked"), lines
    # Linux hides the secret folder under a writable empty tmpfs: written there, never on the host.
    assert lines[4].startswith("blocked") or TOOL == "bwrap", lines
    assert lines[5].startswith("blocked") and lines[6:] == ["wrote", "wrote"], lines
    assert (secret / "f").read_text(encoding="utf-8") == "HIDDEN"


def test_another_project_s_cache_stays_closed_when_the_cache_root_is_in_a_folder_opened_again(tmp_path):
    """TMPDIR in the home is opened again; a cache root inside it keeps other projects' caches
    closed and this project's open (T-138)."""
    root = tmp_path.resolve()
    home = root / "home"
    source, worktree = home / "src", home / "src" / ".agent-dev" / "runtime" / "worktrees" / "T" / "src"
    for folder in (home / "tmp", root / "mgmt", source / ".git", worktree, root / "defhome", root / "dbdir"):
        folder.mkdir(parents=True, exist_ok=True)
    config = source / ".agent-dev"
    locations = SimpleNamespace(environment_file=config / "environment.json", oauth_dir=config / "oauth",
                                config_root=config, worktree_root=config / "runtime" / "worktrees",
                                state_db=config / "state.db")  # fmt: skip
    bindings = {"src": {"worktree": str(worktree), "path": str(source), "common_dir": str(source / ".git")}}
    spec = G.spec_for({"verification": {"sandbox": "require"}}, bindings=bindings, locations=locations,
                      db_path=root / "dbdir" / "x.db", home=home, management=root / "mgmt", default_home=root / "defhome",
                      timeout=2, tempdir=str(home / "tmp"), environ={sandbox_env.CACHE_OVERRIDE: str(home / "tmp" / "sbx")})  # fmt: skip
    assert spec.reopen == (str(home / "tmp"),) and spec.cache_root == str(home / "tmp" / "sbx") and not spec.refused, spec
    G.wrap([sys.executable, "-c", "pass"], spec, env={}, cwd=worktree)
    (home / "tmp" / "sbx" / "otherproject").mkdir(parents=True, exist_ok=True)
    (home / "tmp" / "sbx" / "otherproject" / "x").write_text("OTHER", encoding="utf-8")
    (Path(spec.cache) / "mine").write_text("MINE", encoding="utf-8")
    wrapped = G.wrap([sys.executable, "-c", READ, str(home / "tmp" / "sbx" / "otherproject" / "x"), str(Path(spec.cache) / "mine")],
                     spec, env={}, cwd=worktree)  # fmt: skip
    out = run_bounded(wrapped.argv, cwd=worktree, env={}, timeout=30, limit=10_000).output.decode()
    assert "OTHER" not in out and "read MINE" in out, out


def test_a_project_in_a_temporary_folder_in_the_home_keeps_its_worktree(tmp_path):
    """T-131: TMPDIR in the home is opened again; a project there (local layout) still reads and
    writes its worktree, while its repository and .agent-dev contents stay as protected as elsewhere."""
    root, made = tmp_path.resolve(), []
    home = root / "home"
    source = home / "tmp" / "src"
    config = source / ".agent-dev"
    worktree = config / "runtime" / "worktrees" / "T" / "src"
    for folder in (home / ".ssh", root / "mgmt", source / ".git", worktree, root / "defhome", root / "dbdir"):
        folder.mkdir(parents=True)
    for file, text in ((config / "state.db", "STATE"), (worktree / "app.py", "MINE"), (source / "README", "R")):
        file.write_text(text, encoding="utf-8")
    locations = SimpleNamespace(environment_file=config / "environment.json", oauth_dir=config / "oauth",
                                config_root=config, worktree_root=config / "runtime" / "worktrees",
                                state_db=config / "state.db")  # fmt: skip
    bindings = {"src": {"worktree": str(worktree), "path": str(source), "common_dir": str(source / ".git")}}
    spec = G.spec_for({"verification": {"sandbox": "require"}}, bindings=bindings, locations=locations,
                      db_path=root / "dbdir" / "x.db", home=home, management=root / "mgmt",
                      default_home=root / "defhome", timeout=2, tempdir=str(home / "tmp"))  # fmt: skip
    assert spec.reopen == (str(home / "tmp"),) and not spec.refused, spec
    for code, files in ((READ, (worktree / "app.py", config / "state.db")), (WRITE, (worktree / "app.py", source / "README"))):
        wrapped = G.wrap([sys.executable, "-c", code, *map(str, files)], spec, env={}, cwd=worktree)
        result = run_bounded(wrapped.argv, cwd=worktree, env={}, timeout=30, limit=10_000)
        assert result.returncode == 0, result.output
        made += result.output.decode().splitlines()
    assert made[0] == "read MINE" and made[2] == "wrote" and made[3].startswith("blocked"), made
    if TOOL == "sandbox-exec":  # DevRoster's own files are not read (Linux: read-only)
        assert made[1].startswith("blocked"), made
    assert (source / "README").read_text(encoding="utf-8") == "R"


# --- T-183: a command without the network gets no proxy names and sends everything direct -------

# Only names and a yes/no: a failure never prints the computer's own system proxy address.
SHOW_PROXY = ("import json,os,urllib.request\n"
              "print(json.dumps({'names': sorted(k for k in os.environ if 'proxy' in k.lower()),"
              " 'direct': urllib.request.getproxies() == {'no': '*'}}))")  # fmt: skip


def run_with(place, code, env, network=False):
    wrapped = G.wrap([sys.executable, "-c", code], place.spec(network), env=env, cwd=place.worktree)
    try:
        result = run_bounded(wrapped.argv, cwd=place.worktree, env=env, timeout=30, limit=100_000, watch_parent=True)
    finally:
        wrapped.release()
    return result.returncode, result.output.decode("utf-8", errors="replace")


def test_a_command_without_the_network_sees_no_proxy_and_uses_none(place):
    env = {"PATH": os.environ.get("PATH", "/usr/bin:/bin"), "HOME": str(place.home),
           "HTTPS_PROXY": "http://u:pw@127.0.0.1:9", "http_proxy": "http://127.0.0.1:9", "NO_PROXY": "corp.test"}  # fmt: skip
    rc, out = run_with(place, SHOW_PROXY, env)
    assert rc == 0, out
    seen = json.loads(out.strip().splitlines()[-1])
    # NO_PROXY=* also stops Python reading the macOS system proxy when no proxy is named
    assert seen == {"names": ["NO_PROXY", "no_proxy"], "direct": True}
    rc, out = run_with(place, SHOW_PROXY, env, network=True)
    assert rc == 0 and "HTTPS_PROXY" in json.loads(out.strip().splitlines()[-1])["names"], out


@pytest.mark.skipif(TOOL != "sandbox-exec", reason="the profile's localhost rule is macOS only")
def test_a_dual_stack_socket_cannot_reach_its_own_server_by_a_mapped_address(place):
    """Recorded limit (T-183 S3): the profile's ``localhost`` does not match ``::ffff:127.0.0.1``, so a
    dual-stack client reaching its own IPv4 server is refused; Java is held to IPv4 for this reason."""
    code = ("import errno,socket,threading\ns=socket.socket();s.bind(('127.0.0.1',0));s.listen(1)\n"
            "threading.Thread(target=s.accept,daemon=True).start()\n"
            "c=socket.socket(socket.AF_INET6);c.setsockopt(socket.IPPROTO_IPV6,socket.IPV6_V6ONLY,0);c.settimeout(3)\n"
            "try:\n c.connect(('::ffff:127.0.0.1',s.getsockname()[1]));print('reached')\n"
            "except OSError as e: print('refused', e.errno == errno.EPERM)")  # fmt: skip
    rc, out = run(place, code)
    assert rc == 0 and out.strip().splitlines()[-1] == "refused True", out


@pytest.mark.skipif(TOOL != "sandbox-exec", reason="a volume that ignores case (macOS)")
def test_an_editor_s_setting_in_the_home_s_temporary_folder_stays_kept_by_any_case(tmp_path):
    """Codex PR② verify 4 (P2): TMPDIR ``~/tmp`` is opened again; an editor's setting there named
    ``~/Tmp/...`` (the same folder, case aside) stays kept from being written, while a plain file
    there is written."""
    root = tmp_path.resolve()
    home = root / "home"
    source, worktree = home / "src", home / "src" / ".agent-dev" / "runtime" / "worktrees" / "T" / "src"
    for folder in (home / "tmp", home / ".config" / "nvim" / "lua", root / "mgmt", source / ".git", worktree, root / "defhome", root / "dbdir"):
        folder.mkdir(parents=True, exist_ok=True)
    if not (home / "TMP").exists():
        pytest.skip("this volume tells case apart")
    (home / "tmp" / "settings.lua").write_text("SET", encoding="utf-8")
    (home / ".config" / "nvim" / "lua" / "settings.lua").symlink_to(home / "Tmp" / "settings.lua")
    config = source / ".agent-dev"
    locations = SimpleNamespace(environment_file=config / "environment.json", oauth_dir=config / "oauth",
                                config_root=config, worktree_root=config / "runtime" / "worktrees",
                                state_db=config / "state.db")  # fmt: skip
    bindings = {"src": {"worktree": str(worktree), "path": str(source), "common_dir": str(source / ".git")}}
    spec = G.spec_for({"verification": {"sandbox": "require"}}, bindings=bindings, locations=locations,
                      db_path=root / "dbdir" / "x.db", home=home, management=root / "mgmt",
                      default_home=root / "defhome", timeout=2, tempdir=str(home / "tmp"))  # fmt: skip
    assert spec.reopen == (str(home / "tmp"),) and not spec.refused, spec
    wrapped = G.wrap([sys.executable, "-c", WRITE, str(home / "tmp" / "plain"), str(home / "tmp" / "settings.lua")],
                     spec, env={}, cwd=worktree)  # fmt: skip
    result = run_bounded(wrapped.argv, cwd=worktree, env={}, timeout=30, limit=10_000)
    lines = result.output.decode().splitlines()
    assert result.returncode == 0 and lines[0] == "wrote" and lines[1].startswith("blocked"), lines
    assert (home / "tmp" / "settings.lua").read_text(encoding="utf-8") == "SET"
