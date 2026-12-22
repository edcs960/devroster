import base64
import contextlib
import http.client
import os
import queue
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

import pytest

from agent_dev.adapters import git_guard, preview_capture
from agent_dev.core import user_places
from agent_dev.domain.errors import DomainError
from agent_dev.ui import session

PRELOAD = Path(__file__).with_name("browser_session_preload.cjs")
LOCAL = {"127.0.0.1", "localhost"}

# Tests call the local screens the way a browser the app opened does: the screens answer
# only requests that carry the session cookie (``agent_dev.ui.session``). Every request a
# test sends to this computer through ``http.client`` (``urllib`` included) gets the cookie
# unless it sets a ``Cookie`` header itself. A test that checks the refusal uses a
# connection class with ``session_cookie = False`` (see ``test_web_session.py``).
# Each request also carries the screen tab's key for its port (``session.tab_for``, T-182 D25)
# unless it sets ``X-DevRoster-Tab`` itself; ``session_tab = False`` leaves out only that key.
_putrequest = http.client.HTTPConnection.putrequest
_putheader = http.client.HTTPConnection.putheader
_endheaders = http.client.HTTPConnection.endheaders


def _request(self, *args, **kwargs):
    self._has_cookie = False
    self._has_tab = False
    return _putrequest(self, *args, **kwargs)


def _header(self, header, *values):
    name = header.decode("ascii", "replace") if isinstance(header, bytes) else header
    if name.lower() == "cookie":
        self._has_cookie = True
    elif name.lower() == session.TAB_HEADER.lower():
        self._has_tab = True
    return _putheader(self, header, *values)


def _end(self, *args, **kwargs):
    if self.host in LOCAL and getattr(self, "session_cookie", True) and not getattr(self, "_has_cookie", True):
        _putheader(self, "Cookie", f"{session.COOKIE_PREFIX}test={session.SECRET}")
    # The tab key goes with every non-anonymous request, also one that sets its own cookie.
    named = getattr(self, "session_cookie", True) and getattr(self, "session_tab", True)
    if self.host in LOCAL and named and not getattr(self, "_has_tab", True):
        _putheader(self, session.TAB_HEADER, session.tab_for(self.port))
    return _endheaders(self, *args, **kwargs)


http.client.HTTPConnection.putrequest = _request
http.client.HTTPConnection.putheader = _header
http.client.HTTPConnection.endheaders = _end


@pytest.fixture(autouse=True)
def _gemini_env_boundary(monkeypatch, tmp_path_factory):
    """A Gemini run hides the names of `.env` files from its work folder up to the root and in the
    homes (runners.gemini_env). Tests look only inside the pytest temporary folder and a fake home,
    never at the developer's real folders."""
    from agent_dev.runners import gemini_env

    base = tmp_path_factory.getbasetemp().resolve()
    home = tmp_path_factory.mktemp("user-home")

    def inside(folder):
        return [path for path in (folder, *folder.parents) if path == base or base in path.parents]

    monkeypatch.setattr(gemini_env, "search_boundary", lambda: (home, inside))


def pytest_configure(config):
    # The git version is asked once for a PATH: here, so a test that counts or fakes the programs it
    # starts sees the same ones alone, after other tests and on a slow computer.
    git_guard.VERSION_KEPT = float("inf")
    with contextlib.suppress(DomainError):
        git_guard.git_version()
    config.addinivalue_line("markers", "skill_probe: run the CLIs' real skill-off checks (T-104)")
    config.addinivalue_line("markers", "scanner: look for safe-anything where a test put one (T-63)")
    config.addinivalue_line("markers", "honeytoken_trip: a test that means to make a decoy value match (T-143)")
    config.addinivalue_line("markers", "honeytoken_state: a test of the decoy check's own default or first state (T-143)")
    # Screen servers of this worker pick from their own 25 ports of 19000~19999 (T-182 D2): never
    # a real app's 11760~11799, never another worker's, apart from every other test port range.
    from agent_dev.core import ui_ports

    name = os.environ.get("PYTEST_XDIST_WORKER", "")
    index = int(name[2:]) if name.startswith("gw") and name[2:].isdigit() else 0
    start = 19000 + 25 * (index % 40)
    ui_ports.TEST_BLOCK = tuple(range(start, start + 25))
    # Short temporary roots a killed run left in /private/tmp (macOS, T-194): this user's, a day old.
    if sys.platform == "darwin":
        for entry in Path("/private/tmp").glob("drt-*"):
            try:
                info = entry.lstat()
            except OSError:
                continue
            if entry.is_dir() and not entry.is_symlink() and info.st_uid == os.getuid() and info.st_mtime < time.time() - 86400:
                shutil.rmtree(entry, ignore_errors=True)


@pytest.fixture(autouse=True)
def _skill_folder_boundary(request, monkeypatch, tmp_path_factory):
    """A Codex run finds every skill folder and asks the very Codex to prove it turns them off, and
    a Claude run asks whether it knows --disable-slash-commands (T-104). Tests with fake CLIs skip
    those help checks and read a fake home, never the developer's own ~/.agents/skills; tests
    marked ``skill_probe`` keep the real checks."""
    from agent_dev.runners import claude_cli, codex_skills

    if request.node.get_closest_marker("skill_probe") is None:
        monkeypatch.setattr(claude_cli.ClaudeCliRunner, "_no_skills", lambda self: [])
        home = tmp_path_factory.mktemp("codex-skill-home")
        monkeypatch.setattr(codex_skills, "home_folder", lambda env: home)
        monkeypatch.setattr(codex_skills, "ensure_supported", lambda command, env: None)
        monkeypatch.setattr(codex_skills, "ignore_rules_args", lambda command, env, *, resume: [])


@pytest.fixture(autouse=True)
def _no_installed_scanner(request, monkeypatch):
    """A safe-anything installed on this computer never runs in a test (results would depend on the
    machine); tests marked ``scanner`` find the fake one they put on PATH (T-63)."""
    if request.node.get_closest_marker("scanner") is None:
        from agent_dev.adapters import security_scan

        monkeypatch.setattr(security_scan, "_candidates", lambda: iter(()))


def _launch_state(folder: Path):
    """The folder itself (a file written and removed again changes its time) and what is in it."""
    try:
        own = folder.stat()
        return (own.st_ino, own.st_mtime_ns), sorted((entry.name, entry.stat().st_mtime_ns) for entry in folder.iterdir())
    except FileNotFoundError:
        return None


@pytest.fixture(autouse=True, scope="session")
def _launchd_watch_off():
    """No test runs the real ``launchctl`` watch (T-197): this process, the app and screen servers
    it starts inherit the switch; a test that watches deletes it and installs its own monitor."""
    os.environ["DEVROSTER_TEST_LAUNCHD_WATCH"] = "off"
    yield


@pytest.fixture(autouse=True, scope="session")
def _real_launch_folder_untouched():
    """No test writes to the account's real launch-key folder (T-182 D29): read, never changed."""
    real = user_places.launch_root(environ={name: value for name, value in os.environ.items() if name != user_places.TEST_HOME})
    before = _launch_state(real)
    yield
    assert _launch_state(real) == before, f"a test changed the real launch-key folder {real}"


@pytest.fixture(scope="session")
def _short_tmp_root():
    """One short folder in /private/tmp per test process (macOS), removed when the process ends:
    never by a test's own teardown, where a test may have replaced rmtree or scandir."""
    if sys.platform != "darwin":
        yield ""
        return
    root = tempfile.mkdtemp(prefix="drt-", dir="/private/tmp")
    yield root
    shutil.rmtree(root, ignore_errors=True)


@pytest.fixture(autouse=True)
def _isolated_app_home(tmp_path_factory, _short_tmp_root):
    """Keep CLI app homes out of the real user profile and undo env changes."""
    saved = dict(os.environ)
    # The developer's own credentials (API keys, tokens) never reach a test: a failing assertion
    # can print a whole set of masked values, and a run must not depend on them anyway.
    from agent_dev.domain.env_secret_names import secret_name

    for name in [name for name in os.environ if secret_name(name)]:  # the old and the wider rule (T-186)
        del os.environ[name]
    os.environ["DEVROSTER_HOME"] = str(tmp_path_factory.mktemp("devroster-home"))
    # Tests never write to the real keychain; a test of the OS store passes its own.
    os.environ["DEVROSTER_VAULT"] = "file"
    # Launch keys and running-app records live in the account's home, whatever HOME says (T-182):
    # tests, and the processes they start, use a temporary account home instead.
    os.environ[user_places.TEST_HOME] = str(tmp_path_factory.mktemp("account-home"))
    # Isolated commands keep tool caches per project (T-108): never in the real user cache.
    os.environ["DEVROSTER_SANDBOX_CACHE"] = str(tmp_path_factory.mktemp("sandbox-cache"))
    os.environ["DEVROSTER_SANDBOX_FILL"] = "off"  # and never filled from the developer's own caches
    # Each project's own temporary folder (macOS only, T-110): not the real /private/tmp/drs-<uid>,
    # yet short enough for the capture's browser sockets (T-194 D10) and covered by the isolation
    # like the real one, so the capture's own folders pass the same verdict there.
    short = tempfile.mkdtemp(dir=_short_tmp_root) if _short_tmp_root else ""  # one per test, 0700
    if short:
        os.environ["DEVROSTER_SANDBOX_TMP"] = short
    # The capture worker (T-194 D8/D10): its folders never in the real user cache, and only the
    # browser slot preload of the test variables.
    preview_capture.PROFILE_PARENT = (os.path.join(short, "capture") if short
                                      else "" if sys.platform.startswith("linux") else str(tmp_path_factory.mktemp("capture")))
    preview_capture.WORKER_TIMEOUT = browser_timeout(60)  # the worker waits for a browser slot too
    # Browser tests start their own Chromium through node; see the preload file.
    os.environ["DEVROSTER_TEST_SESSION"] = session.SECRET
    # The same tab keys a browser test's own pages get (session.tab_for, computed in the preload).
    os.environ["DEVROSTER_TEST_TAB_ROOT"] = base64.urlsafe_b64encode(session.TAB_ROOT).decode("ascii")
    # pytest-xdist workers of one run share a few browser slots (see browser_session_preload.cjs).
    run = os.environ.get("PYTEST_XDIST_TESTRUNUID")
    if run:
        import zlib

        # The count can be overridden; the shared port block always comes from this run's id
        # (15000-18999, below worker_port's range and the OS ephemeral ranges).
        os.environ.setdefault("DEVROSTER_TEST_BROWSER_SLOTS", "3")
        os.environ["DEVROSTER_TEST_BROWSER_SLOT_PORT"] = str(15000 + zlib.crc32(run.encode()) % 400 * 10)
    os.environ["NODE_OPTIONS"] = " ".join(
        part for part in (saved.get("NODE_OPTIONS", ""), f'--require "{PRELOAD.as_posix()}"') if part
    )
    preview_capture.TEST_ENV = {name: os.environ[name] for name in os.environ
                                if name == "NODE_OPTIONS" or name.startswith("DEVROSTER_TEST_BROWSER_SLOT")}
    # `<cli> --help` results are cached per process (runners.common.cli_help).
    from agent_dev.runners.common import clear_cli_help_cache

    clear_cli_help_cache()
    yield
    os.environ.clear()
    os.environ.update(saved)
    preview_capture.PROFILE_PARENT, preview_capture.TEST_ENV, preview_capture.WORKER_TIMEOUT = "", {}, 60


# Line tracing (coverage on Python 3.11, a debugger) makes pure-Python loops several times
# slower; Python 3.12+ coverage uses sys.monitoring and costs almost nothing. Timing tests
# guard against quadratic slowdowns, so they keep their budget and only widen it while a
# trace function is installed (measured: about 4.5x on 3.11 for the wording analysis).
TRACED_FACTOR = 6


def traced_factor() -> int:
    return TRACED_FACTOR if sys.gettrace() is not None and sys.version_info < (3, 12) else 1


# GitHub sets CI. Its shared machines are a few times slower than the one the budgets were measured on.
HOSTED_FACTOR = 4


@pytest.fixture
def time_budget():
    """``time_budget(seconds)``: the limit for a timing assertion in this run."""
    hosted = HOSTED_FACTOR if os.environ.get("CI") else 1
    return lambda seconds: seconds * traced_factor() * hosted


def browser_timeout(seconds=120) -> int:
    """Process timeout for a node browser test: its own ``seconds`` after the longest wait for a
    shared browser slot (browser_session_preload.cjs), so a test that waited for a slot fails with
    the preload's own message instead of the process being cut off first (T-124)."""
    return int(os.environ.get("DEVROSTER_TEST_BROWSER_SLOT_WAIT") or 240) + seconds


class NodeSession:
    """A node browser script driven line by line, all within one deadline counted from its start
    (T-106): the wait for a browser slot happens inside the first line, so it counts too.

    Two reader threads keep stdout and stderr flowing (no full pipe, also on Windows). stderr is
    shown only once the process ended or was killed: reading it from a live process would block.
    """

    def __init__(self, argv, seconds=120):
        self.deadline = time.monotonic() + browser_timeout(seconds)
        self.process = subprocess.Popen(argv, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                        text=True, encoding="utf-8", errors="replace")  # fmt: skip
        self.lines, self.errors = queue.Queue(), []
        self.readers = [threading.Thread(target=self._read, args=(self.process.stdout, self.lines.put), daemon=True),
                        threading.Thread(target=self._read, args=(self.process.stderr, self.errors.append), daemon=True)]  # fmt: skip
        for reader in self.readers:
            reader.start()

    @staticmethod
    def _read(stream, keep):
        for line in stream:
            keep(line)
        keep(None)  # end of the stream

    def _left(self):
        return max(0.0, self.deadline - time.monotonic())

    def _fail(self, message):
        if self.process.poll() is None:
            self.process.kill()
        self.process.wait(timeout=5)
        self.readers[1].join(timeout=5)
        pytest.fail(f"{message}\n{''.join(e for e in self.errors if e)[-4000:]}")

    def expect(self, step):
        """Wait for the line ``step`` from the script within the deadline."""
        try:
            line = self.lines.get(timeout=self._left())
        except queue.Empty:
            self._fail(f"node가 '{step}'를 기한 안에 내지 않음")
        if line is None:
            self._fail(f"node가 '{step}'를 내기 전에 끝남")
        if line.strip() != step:
            self._fail(f"node가 '{step}' 대신 {line.strip()!r}를 냄")

    def send(self, line):
        self.process.stdin.write(line + "\n")
        self.process.stdin.flush()

    def finish(self):
        """Close stdin (the script's reader ends), wait within the deadline: (code, stdout, stderr)."""
        self.process.stdin.close()
        try:
            self.process.wait(timeout=self._left())
        except subprocess.TimeoutExpired:
            self._fail("node가 기한 안에 끝나지 않음")
        for reader in self.readers:
            reader.join(timeout=self._left())
        if any(reader.is_alive() for reader in self.readers):
            # node ended but a pipe stays open (a leftover child holds it): the output is not whole.
            self._fail("node는 끝났지만 출력이 기한 안에 닫히지 않음")
        rest = []
        while not self.lines.empty():
            rest.append(self.lines.get_nowait())
        return self.process.returncode, "".join(r for r in rest if r), "".join(e for e in self.errors if e)

    def close(self):
        if self.process.poll() is None:
            self.process.kill()
            self.process.wait(timeout=5)


def worker_port(base=20000, block=500):
    """A free loopback port below the OS ephemeral ranges, in a block per pytest-xdist worker.

    For tests that must hand a port number to a process started later (they cannot keep the
    socket): servers bound to port 0 only get ephemeral numbers (Linux 32768+, macOS and Windows
    49152+), and each worker (PYTEST_XDIST_WORKER=gwN; 0 when serial) searches its own block.
    """
    import socket

    name = os.environ.get("PYTEST_XDIST_WORKER", "")
    index = int(name[2:]) if name.startswith("gw") and name[2:].isdigit() else 0
    workers = max(1, int(os.environ.get("PYTEST_XDIST_WORKER_COUNT", "1") or 1))
    if index >= workers:
        # xdist gives a restarted worker a new, higher id: it has no block of its own.
        raise RuntimeError(f"worker {name} is outside the {workers} port blocks (restarted worker)")
    # The span below 32000 (the lowest ephemeral start, Linux) is split evenly between workers.
    block = min(block, (32000 - base) // workers)
    if block < 20:
        raise RuntimeError(f"too many workers ({workers}) for separate port blocks")
    start = base + index * block
    for port in range(start, start + block):
        with socket.socket() as sock:
            try:
                sock.bind(("127.0.0.1", port))
            except OSError:
                continue
        return port
    raise RuntimeError(f"no free port in {start}-{start + block - 1}")


@pytest.fixture(autouse=True)
def _honeytoken_fp(request, monkeypatch, _isolated_app_home):
    """T-143 FP1: every test runs with the decoy check on (the module switch only: nothing is
    written before a test's first AI tool run, in its own app home) and fails when a value
    matched in a test that does not mean to make one match."""
    from agent_dev.adapters import honeytokens

    honeytokens._cache.clear()
    honeytokens._unwritten.clear()
    if request.node.get_closest_marker("honeytoken_state") is not None:
        yield
        return
    monkeypatch.setattr(honeytokens, "DEFAULT_ENABLED", True)
    seen: list[str] = []
    real = honeytokens.record_trip

    def counted(stream, place, generation, resume_ids=()):
        seen.append(stream)
        return real(stream, place, generation, resume_ids)

    monkeypatch.setattr(honeytokens, "record_trip", counted)
    yield
    honeytokens._cache.clear()
    honeytokens._unwritten.clear()
    if seen and request.node.get_closest_marker("honeytoken_trip") is None:
        pytest.fail(f"A decoy value matched in a test that does not expect one (streams: {seen})")


# Measured on the whole suite (T-143 PR2b): 185 calls, 9591 bytes, 18 nonzero, 1 timeout. The
# plan's estimate was 200 calls; the floor is about 80% of what was measured, so a replay that
# silently stops (or a large share of it) fails, while ordinary test changes do not.
FP_MINIMUM = {"calls": 150, "bytes": 4096, "nonzero": 1, "timeout": 1}


def pytest_sessionfinish(session, exitstatus):
    """FP1 is not empty: a whole-suite run (no paths, keywords or marks chosen) replayed enough
    fake output on every path, the workers' counts added up (pytest-xdist)."""
    import json

    from cli_fakes import COUNTS

    factory = getattr(session.config, "_tmp_path_factory", None)
    if factory is None:
        return
    base = Path(factory.getbasetemp())
    worker = getattr(session.config, "workerinput", None)
    if worker is not None:
        (base.parent / f"honeytoken-fp-{worker['workerid']}.json").write_text(json.dumps(COUNTS))
        return
    option = session.config.option
    if not _whole_suite(session.config) or option.keyword or option.markexpr or exitstatus != 0:
        return
    total = dict(COUNTS)
    for path in base.glob("honeytoken-fp-*.json"):
        for key, number in json.loads(path.read_text()).items():
            total[key] += number
    short = [key for key, least in FP_MINIMUM.items() if total[key] < least]
    reporter = session.config.pluginmanager.get_plugin("terminalreporter")
    if reporter is not None:
        reporter.write_line(f"honeytoken FP1: {total}")
    if short:
        if reporter is not None:
            reporter.write_line(f"honeytoken FP1 measured too little: {short}")
        session.exitstatus = pytest.ExitCode.TESTS_FAILED



def _whole_suite(config):
    """The run collected the whole suite: its paths are the repository or its tests folder,
    however written (none, tests, tests/, an absolute path, the root)."""
    root = Path(config.rootpath).resolve()
    here = Path(config.invocation_params.dir)
    args = [str(arg) for arg in config.args]
    return all("::" not in arg and (here / arg).resolve() in {root, root / "tests"} for arg in args)
