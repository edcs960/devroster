import http.client
import os
import sys
from pathlib import Path

import pytest

from agent_dev.ui import session

PRELOAD = Path(__file__).with_name("browser_session_preload.cjs")
LOCAL = {"127.0.0.1", "localhost"}

# Tests call the local screens the way a browser the app opened does: the screens answer
# only requests that carry the session cookie (``agent_dev.ui.session``). Every request a
# test sends to this computer through ``http.client`` (``urllib`` included) gets the cookie
# unless it sets a ``Cookie`` header itself. A test that checks the refusal uses a
# connection class with ``session_cookie = False`` (see ``test_web_session.py``).
_putrequest = http.client.HTTPConnection.putrequest
_putheader = http.client.HTTPConnection.putheader
_endheaders = http.client.HTTPConnection.endheaders


def _request(self, *args, **kwargs):
    self._has_cookie = False
    return _putrequest(self, *args, **kwargs)


def _header(self, header, *values):
    name = header.decode("ascii", "replace") if isinstance(header, bytes) else header
    if name.lower() == "cookie":
        self._has_cookie = True
    return _putheader(self, header, *values)


def _end(self, *args, **kwargs):
    if self.host in LOCAL and getattr(self, "session_cookie", True) and not getattr(self, "_has_cookie", True):
        _putheader(self, "Cookie", f"{session.COOKIE_PREFIX}test={session.SECRET}")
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
    config.addinivalue_line("markers", "skill_probe: run the CLIs' real skill-off checks (T-104)")
    config.addinivalue_line("markers", "scanner: look for safe-anything where a test put one (T-63)")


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


@pytest.fixture(autouse=True)
def _isolated_app_home(tmp_path_factory):
    """Keep CLI app homes out of the real user profile and undo env changes."""
    saved = dict(os.environ)
    # The developer's own credentials (API keys, tokens) never reach a test: a failing assertion
    # can print a whole set of masked values, and a run must not depend on them anyway.
    from agent_dev.config.settings import is_secret_key

    for name in [name for name in os.environ if is_secret_key(name)]:
        del os.environ[name]
    os.environ["DEVROSTER_HOME"] = str(tmp_path_factory.mktemp("devroster-home"))
    # Tests never write to the real keychain; a test of the OS store passes its own.
    os.environ["DEVROSTER_VAULT"] = "file"
    # Isolated commands keep tool caches per project (T-108): never in the real user cache.
    os.environ["DEVROSTER_SANDBOX_CACHE"] = str(tmp_path_factory.mktemp("sandbox-cache"))
    os.environ["DEVROSTER_SANDBOX_FILL"] = "off"  # and never filled from the developer's own caches
    # Each project's own temporary folder (macOS only, T-110): not in the real /private/tmp.
    if sys.platform == "darwin":
        os.environ["DEVROSTER_SANDBOX_TMP"] = str(tmp_path_factory.mktemp("sandbox-tmp"))
    # Browser tests start their own Chromium through node; see the preload file.
    os.environ["DEVROSTER_TEST_SESSION"] = session.SECRET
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
    # `<cli> --help` results are cached per process (runners.common.cli_help).
    from agent_dev.runners.common import clear_cli_help_cache

    clear_cli_help_cache()
    yield
    os.environ.clear()
    os.environ.update(saved)


# Line tracing (coverage on Python 3.11, a debugger) makes pure-Python loops several times
# slower; Python 3.12+ coverage uses sys.monitoring and costs almost nothing. Timing tests
# guard against quadratic slowdowns, so they keep their budget and only widen it while a
# trace function is installed (measured: about 4.5x on 3.11 for the wording analysis).
TRACED_FACTOR = 6


def traced_factor() -> int:
    return TRACED_FACTOR if sys.gettrace() is not None and sys.version_info < (3, 12) else 1


@pytest.fixture
def time_budget():
    """``time_budget(seconds)``: the limit for a timing assertion in this run."""
    return lambda seconds: seconds * traced_factor()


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

