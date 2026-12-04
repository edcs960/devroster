"""Real isolation (T-60): macOS sandbox-exec, Linux bwrap. Everything here uses a fake home, a fake
management folder and fake repositories under the test's temporary folder.

Skipped where the tool cannot run, unless DEVROSTER_SANDBOX_TESTS=required (CI): then a missing
tool is a failure, so a runner that lost isolation never passes quietly.
"""

import dataclasses
import errno
import json
import os
import signal
import socket
import subprocess
import sys
import threading
import time
import uuid
from types import SimpleNamespace

import pytest
from process_helpers import GONE_WAIT

from agent_dev.adapters import gate_sandbox as G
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


def test_the_cpu_limit_ends_a_busy_command(place):
    """A busy command is stopped by its CPU-time limit, not by the wall clock (T-105).

    The limit is fixed at 2 CPU seconds here instead of the product's timeout × CPUs (checked in
    tests/test_gate_sandbox.py): on a 10-core machine that is 20 CPU seconds, which a single busy
    thread cannot use up within the 30 s wall-clock limit when the full test suite shares the
    cores. 2 s still ends within 30 s with the thread getting a fifteenth of one core.
    """
    started = time.monotonic()
    code, _ = run(place, "while True: pass", cpu=True, cpu_seconds=2)
    stopped = {-signal.SIGXCPU, -signal.SIGKILL} if TOOL == "sandbox-exec" else {128 + signal.SIGXCPU, 128 + signal.SIGKILL}
    assert code in stopped and time.monotonic() - started < 30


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
    return (f"import subprocess,sys,time\nsubprocess.Popen([sys.executable,'-c',{GRANDCHILD!r},{str(ready)!r},{marker!r}],"
            f"start_new_session={LINUX})\ntime.sleep(120)\n")  # fmt: skip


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


def _gone(marker, timeout=GONE_WAIT):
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


def test_an_isolated_gate_that_times_out_leaves_no_process(place):
    marker = f"devroster-leftover-{uuid.uuid4().hex}"
    ready, wrapped = _wrapped_gate(place, marker)
    try:
        started = time.monotonic()
        with pytest.raises(subprocess.TimeoutExpired):
            run_bounded(wrapped.argv, cwd=place.worktree, env=dict(os.environ), timeout=5, limit=1000, watch_parent=True)
        assert ready.exists(), "the grandchild never started before the deadline"
        assert _gone(marker), f"left behind after the timeout ({time.monotonic() - started:.1f}s)"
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
        assert _gone(marker), "left behind after DevRoster died"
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


def test_a_shell_file_kept_as_a_link_is_not_replaced(place):
    (place.root / "dotfiles").mkdir()
    (place.root / "dotfiles" / "bashrc").write_text("# mine", encoding="utf-8")
    (place.home / ".bashrc").symlink_to(place.root / "dotfiles" / "bashrc")
    code, out = run(place, "import os,sys\ntry: os.unlink(sys.argv[1]); print('removed')\nexcept OSError as e: print('blocked', e.errno)",
                    place.home / ".bashrc")  # fmt: skip
    assert code == 0 and out.strip().startswith("blocked"), out
    code, out = run(place, WRITE, place.home / ".bashrc", place.root / "dotfiles" / "bashrc")
    # macOS refuses with EPERM, Linux with EROFS (the link's folder is a read-only bind)
    assert code == 0 and out.split()[::2] == ["blocked", "blocked"] and set(out.split()[1::2]) <= {"1", "30"}, out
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


def test_the_cache_folder_and_its_neighbours_stay_as_made(place):
    spec = place.spec()
    G.wrap([sys.executable, "-c", "pass"], spec, env={}, cwd=place.worktree)  # makes the folder
    neighbour = os.path.join(spec.cache_root, "0" * 16)
    code, out = run(place, WRITE, os.path.join(neighbour, "x"), os.path.join(spec.cache_root, ".state", "x.json"))
    assert code == 0 and out.split()[::2] == ["blocked", "blocked"], out
    code, out = run(place, MOVE, spec.cache, spec.cache + "-moved")
    assert code == 0 and out.strip().startswith("blocked"), out
    code, out = run(place, MOVE, os.path.join(spec.cache, "gradle"), os.path.join(spec.cache, "g2"))
    assert code == 0 and out.strip().startswith("blocked"), out
    settings = os.path.join(spec.cache, "gradle", "gradle.properties")
    code, out = run(place, "import os,sys\ntry: os.unlink(sys.argv[1]); print('removed')\nexcept OSError as e: print('blocked', e.errno)",
                    settings)  # fmt: skip
    assert code == 0 and out.strip().startswith("blocked"), out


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
    listeners = []
    try:
        for port in (2828, 0):  # Firefox Marionette's port, and any other one as the control
            listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            try:
                listener.bind(("127.0.0.1", port))
            except OSError:
                pytest.skip("port 2828 is in use here")
            listener.listen(1)
            listeners.append(listener)
        ports = [str(listener.getsockname()[1]) for listener in listeners]
        code_text = ("import socket,sys\nfor p in sys.argv[1:]:\n    s=socket.socket()\n"
                     "    try: s.connect(('127.0.0.1', int(p))); print('reached')\n    except OSError as e: print('blocked', e.errno)")  # fmt: skip
        code, out = run(place, code_text, *ports)
        assert code == 0 and out.split() == ["blocked", "1", "reached"], out
    finally:
        for listener in listeners:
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
