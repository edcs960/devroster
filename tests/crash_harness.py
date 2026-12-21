"""Crash injection harness (T-54): a DevRoster step runs in a child Python process that stops at a
named point, and the test restarts the work in its own process.

The child (tests/crash_child.py) wraps one product function in its own process only — no product
hook. At the point it writes a marker and either ends with ``os._exit`` (no ``finally``, no
``atexit``, no daemon thread: the database and files are what a killed process leaves) or waits for
a wake file. The restart runs here, with the store and lease clocks moved past the lease TTL.

Rules (plan §3.1, §11.7, §12): the child gets an allow-listed environment, never the real one; the
environment dict is built inside the call and never kept in a variable a failure could print. No
real AI CLI, network or ``gh``: ``install_blocks`` guards the start points in both processes.
"""

from __future__ import annotations

import ipaddress
import json
import os
import socket
import sqlite3
import subprocess
import sys
import time
import traceback
from pathlib import Path

import pytest

CRASHED, UNEXPECTED, NEVER_WOKEN = 77, 78, 79
CHILD = Path(__file__).with_name("crash_child.py")
TTL = 301  # past the 300 s lease
WAIT = 60
PASS = '```json\n{"handoff_status":"pass","summary":"done"}\n```'
PASSED_ENV = ("SYSTEMROOT", "WINDIR", "COMSPEC", "PATHEXT", "LANG", "LC_ALL", "DEVROSTER_HOME", "DEVROSTER_VAULT")


def _child_env(tmp: Path) -> dict:
    """The allow list (D19): paths, locale, this test's DevRoster home and vault; home and temp
    folders inside the test folder. Not DEVROSTER_TEST_SESSION or any other variable."""
    import agent_dev

    repo = Path(agent_dev.__file__).resolve().parent.parent
    home, temp = tmp / "home", tmp / "tmp"
    home.mkdir(exist_ok=True)
    temp.mkdir(exist_ok=True)
    env = {name: os.environ[name] for name in PASSED_ENV if name in os.environ}
    env.update(PATH=os.environ.get("PATH", ""), HOME=str(home), USERPROFILE=str(home), TMPDIR=str(temp), TEMP=str(temp),
               TMP=str(temp), PYTHONPATH=os.pathsep.join([str(repo), str(repo / "tests")]),
               PYTHONDONTWRITEBYTECODE="1", PYTHONUTF8="1")  # fmt: skip
    env["DEVROSTER_TEST_ACCOUNT_HOME"] = str(tmp / "account-home")  # never the real launch-key folder (T-182 D29)
    env["DEVROSTER_TEST_LAUNCHD_WATCH"] = "off"  # never the real launchctl watch (T-197)
    return env


class Child:
    """One crashing DevRoster process. ``scenario`` (JSON) names the entry, the point, the action
    ("exit" or "pause") and the clock offset."""

    def __init__(self, tmp: Path, scenario: dict):
        self.dir = tmp / "crash"
        self.dir.mkdir(exist_ok=True)
        self.log = self.dir / "child.log"
        path = self.dir / "scenario.json"
        path.write_text(json.dumps(dict(scenario, crash_dir=str(self.dir))), encoding="utf-8")
        with self.log.open("wb") as out:
            self.process = subprocess.Popen([sys.executable, str(CHILD), str(path)], env=_child_env(tmp),
                                            stdin=subprocess.DEVNULL, stdout=out, stderr=subprocess.STDOUT)  # fmt: skip

    def tail(self) -> str:
        try:
            return self.log.read_text(encoding="utf-8", errors="replace")[-4000:]
        except OSError:
            return ""

    def _fail(self, why):
        pytest.fail(f"{why} (종료 코드 {self.process.poll()})\n{self.tail()}")

    def reached(self, point: str, timeout: float = WAIT) -> None:
        """Wait until the child is at ``point``; fail at once if it ended without getting there."""
        marker = self.dir / f"{point}.reached"
        deadline = time.monotonic() + timeout
        while not marker.exists():
            if self.process.poll() is not None and not marker.exists():
                self._unexpected()
                self._fail(f"지점 {point}에 닿지 않고 끝남")
            if time.monotonic() > deadline:
                self._fail(f"지점 {point}에 {timeout}초 안에 닿지 않음")
            time.sleep(0.02)

    def _unexpected(self):
        mark = self.dir / "unexpected"
        if mark.exists():
            self._fail("자식이 실제 AI·네트워크·외부 명령을 시작하려 함: " + mark.read_text(encoding="utf-8"))

    def crashed(self, point: str) -> None:
        """The child stopped itself at ``point`` (os._exit)."""
        self.reached(point)
        self.wait(CRASHED)

    def wait(self, code: int | None = None, timeout: float = WAIT) -> int:
        try:
            result = self.process.wait(timeout=timeout)
        except subprocess.TimeoutExpired:
            self._fail("자식이 끝나지 않음")
        self._unexpected()
        if code is not None and result != code:
            self._fail(f"종료 코드 {result} != {code}")
        return result

    def resume(self, point: str) -> None:
        (self.dir / f"{point}.resume").write_text("", encoding="utf-8")

    def close(self):
        if self.process.poll() is None:
            self.process.kill()
        self.process.wait(timeout=WAIT)

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()


# -- the restart side ------------------------------------------------------------------------------


def shift(runtime, offset: float):
    """Move the clocks the store and the leases share (one copy each, safety.py:15)."""
    clock = (lambda: time.time() + offset) if offset else time.time
    runtime.store.clock = clock
    runtime.safety.clock = clock
    return runtime


def restarted(root: Path, offset: float = TTL):
    """A new runtime on the same workspace, as after a process restart ``offset`` seconds later."""
    from agent_dev.adapters.workflow_runtime import WorkflowRuntime

    return shift(WorkflowRuntime(root), offset)


def expire(db_path, resource: str) -> None:
    """End one lease by the real clock (for code that reads time.time() itself)."""
    with sqlite3.connect(db_path) as connection:
        changed = connection.execute("UPDATE leases SET expires_at=? WHERE resource=?", (time.time() - 1, resource)).rowcount
    connection.close()
    assert changed == 1, resource


def live_leases(runtime) -> list[str]:
    now = runtime.safety.clock()
    return sorted(row["resource"] for row in runtime.store.db.rows("SELECT resource,expires_at FROM leases") if row["expires_at"] > now)


def state(runtime, task_id="T") -> dict:
    """What a late writer must not change: task, attempts, nodes, commands, records."""
    db = runtime.store.db
    task = db.rows("SELECT state,version FROM tasks WHERE id=?", (task_id,))[0]
    return {
        "task": (task["state"], task["version"]),
        "attempts": [(r["phase_id"], r["state"], r["lease_token"]) for r in db.rows(
            "SELECT phase_id,state,lease_token FROM phase_attempts WHERE task_id=? ORDER BY rowid", (task_id,))],
        "nodes": sorted((r["node_id"], r["generation"], r["state"]) for r in db.rows(
            "SELECT node_id,generation,state FROM workflow_node_runs WHERE task_id=?", (task_id,))),
        "commands": sorted((r["key"], r["state"]) for r in db.rows("SELECT key,state FROM commands")),
        "verification": len(db.rows("SELECT 1 FROM verification_runs WHERE task_id=?", (task_id,))),
        "publish": len(db.rows("SELECT 1 FROM publish_records WHERE task_id=?", (task_id,))),
        "artifacts": len(db.rows("SELECT 1 FROM artifacts WHERE task_id=?", (task_id,))),
    }  # fmt: skip


def kinds(runtime, task_id="T") -> list[str]:
    return [r["kind"] for r in runtime.store.db.rows("SELECT kind FROM events WHERE aggregate_id=? ORDER BY version", (task_id,))]


# -- the fake role runner, shared by the child and the restart --------------------------------------


class Runner:
    """Appends each call to runner-calls.log (both processes count), writes the scenario's files
    for a phase, then passes. ``wrote`` is the "runner" crash point (after the files)."""

    def __init__(self, crash_dir, writes=None):
        self.calls_file = Path(crash_dir) / "runner-calls.log"
        self.writes = writes or {}

    def execute(self, request):
        from agent_dev.domain.contracts import PhaseResult

        with self.calls_file.open("a", encoding="utf-8") as calls:
            calls.write(request.phase_id + "\n")
        root = Path(json.loads(request.context)["repositories"]["source"]["worktree"])
        for relative, text in self.writes.get(request.phase_id, {}).items():
            (root / relative).parent.mkdir(parents=True, exist_ok=True)
            (root / relative).write_text(text, encoding="utf-8")
        self.wrote(request.phase_id)
        return PhaseResult(PASS, provider="codex_cli")

    def wrote(self, phase_id):
        """Nothing; the child wraps it to stop after the files are written."""


def calls(crash_dir) -> list[str]:
    path = Path(crash_dir) / "runner-calls.log"
    return path.read_text(encoding="utf-8").split() if path.exists() else []


# -- no real AI, network or gh (D22) ---------------------------------------------------------------


def _loopback(address) -> bool:
    host = address[0] if isinstance(address, tuple) else address
    try:
        candidates = [ipaddress.ip_address(host)]
    except ValueError:
        try:
            candidates = [ipaddress.ip_address(info[4][0]) for info in socket.getaddrinfo(host, None)]
        except OSError:
            return False
    for ip in candidates:
        mapped = getattr(ip, "ipv4_mapped", None)
        if not (mapped or ip).is_loopback:
            return False
    return bool(candidates)


def install_blocks(setter, record, allow=None):
    """Guard every way out: AI CLI start (runners.process.launch), Studio/drift generation, HTTP AI
    runners, external tool operations and non-loopback sockets. ``record(what)`` is called instead;
    the parent records and fails at teardown, the child exits 78. ``allow`` is the one folder whose
    fake CLIs may start (A1c, A1d)."""
    from agent_dev.adapters import api_runner, external_tools, studio_generation
    from agent_dev.runners import process

    original_launch = process.launch

    def launch(runner, command, **kwargs):
        if allow and Path(str(command[0])).resolve().is_relative_to(Path(allow).resolve()):
            return original_launch(runner, command, **kwargs)
        record("AI CLI 시작: " + Path(str(command[0])).name)
        raise RuntimeError("blocked AI CLI start")

    def blocked(what):
        def guard(*args, **kwargs):
            record(what)
            raise RuntimeError("blocked " + what)

        return guard

    setter(process, "launch", launch)
    setter(studio_generation, "cli_generate", blocked("Studio·드리프트 생성 호출"))
    setter(api_runner.ApiRunnerAdapter, "_send", blocked("HTTP AI 호출"))
    setter(external_tools.ProcessOperation, "execute", blocked("외부 명령(gh 등)"))
    setter(external_tools.JsonReadOperation, "execute", blocked("외부 HTTP 읽기"))
    connect, connect_ex = socket.socket.connect, socket.socket.connect_ex

    def checked(original):
        def guard(sock, address):
            if sock.family != getattr(socket, "AF_UNIX", None) and not _loopback(address):
                record("네트워크 연결: " + str(address[0] if isinstance(address, tuple) else address))
                raise ConnectionRefusedError("blocked network")
            return original(sock, address)

        return guard

    setter(socket.socket, "connect", checked(connect))
    setter(socket.socket, "connect_ex", checked(connect_ex))


def where() -> str:
    """The last frames of the caller, for a blocked call's record (never argument values)."""
    return " <- ".join(f"{Path(f.filename).name}:{f.lineno}" for f in traceback.extract_stack()[-6:-2])


def git(path, *args):
    """Git for the test itself: a minimal environment, never a planted fsmonitor (A10)."""
    env = {"PATH": os.environ.get("PATH", ""), "HOME": str(Path(path)), "GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": os.devnull}
    if os.name == "nt":
        env["SYSTEMROOT"] = os.environ.get("SYSTEMROOT", "C:\\Windows")
    return subprocess.run(["git", "-c", "core.fsmonitor=false", *args], cwd=path, check=True, capture_output=True,
                          text=True, encoding="utf-8", errors="replace", env=env)  # fmt: skip


@pytest.fixture(autouse=True)
def no_way_out(monkeypatch):
    """D22: a blocked call is recorded (whatever thread made it, whatever caught its error) and
    fails the test at teardown."""
    blocked = []
    install_blocks(monkeypatch.setattr, lambda what: blocked.append(what + " @ " + where()))
    yield blocked
    assert not blocked, "실제 AI·네트워크·외부 명령 시작 시도: " + "; ".join(blocked)


# -- publishing --------------------------------------------------------------------------------------

VALUE_OPTIONS = {"-c", "-C"}


def git_subcommand(args) -> str:
    """The git subcommand of a call's arguments: leading options skipped, -c/-C with their value."""
    items, index = list(args), 0
    while index < len(items):
        if items[index] in VALUE_OPTIONS:
            index += 2
        elif str(items[index]).startswith("-"):
            index += 1
        else:
            return str(items[index])
    return ""


class FileGh:
    """A fake gh whose pull requests live in a JSON file (the child and the restart see the same)."""

    def __init__(self, state_file, worktree):
        self.state_file, self.worktree = Path(state_file), Path(worktree)

    def created(self) -> int:
        return json.loads(self.state_file.read_text(encoding="utf-8"))["created"] if self.state_file.exists() else 0

    def __call__(self, arguments):
        head = git(self.worktree, "rev-parse", "HEAD").stdout.strip()
        if arguments[:2] == ["pr", "create"]:
            self.state_file.write_text(json.dumps({"created": self.created() + 1}), encoding="utf-8")
            return "https://example.test/pull/1"
        if arguments[:2] == ["pr", "list"]:
            return json.dumps([{"number": 1, "headRefOid": head}] if self.created() else [])
        return json.dumps({"headRefOid": head, "state": "MERGED", "statusCheckRollup": [{"name": "unit", "conclusion": "SUCCESS"}]})


def no_gh(arguments):
    raise AssertionError("local completion never calls GitHub")


def studio_generator(kind, data, provider, model, folder, grant):
    """Studio generation for crash tests (the child stops before it; the restart never calls it)."""
    from test_studio import fixture_generator

    return fixture_generator(kind, data)


def drift_generator(kind, data, provider, model, folder, grant):
    """The drift reviewer for crash tests: logs each call, reports usage, finds nothing."""
    calls = Path(os.environ.get("TMPDIR", folder)).parent / "crash" / "drift-calls.log"
    with calls.open("a", encoding="utf-8") as log:
        log.write("call\n")
    grant["usage_sink"](provider, model or "reviewer-model", {"input_tokens": 3, "output_tokens": 1})
    return {"findings": []}
