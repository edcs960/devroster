"""The app's own terminal (T-182 PR④c3): ``devroster app`` prints an opener file's address instead
of a key, reads Enter for a new one like a server started on its own, and its start, its opening
of the browser and its fallback go on while the terminal takes no output. conftest.py gives every
test a temporary account home, so the launch-key folder here is never the developer's real one."""

import contextlib
import io
import os
import re
import sys
import threading
import time
import types
from pathlib import Path

import pytest
from launch_client import has_key
from test_launch_keys import Tty, forwarded, openers, tickets, use
from test_web_session import Served

from agent_dev import app
from agent_dev.ui import launch_text, session, terminal_reopen

LINE = re.compile(r"(?:DevRoster|직접 열기)\(Cmd/Ctrl\+클릭으로, 한 번만, 10분 안에\): (\S+)")


class Keyboard:
    """Standard input that is a terminal: the read end of a pipe."""

    def __init__(self):
        self.read_end, self.write_end = os.pipe()

    def fileno(self):
        return self.read_end

    def isatty(self):
        return True

    def type(self, text: bytes):
        os.write(self.write_end, text)

    def close(self):
        for fd in (self.write_end, self.read_end):
            try:
                os.close(fd)
            except OSError:
                pass


@pytest.fixture
def served(tmp_path):
    from agent_dev.ui.studio_server import make_server

    server = Served(make_server(tmp_path / "project", 0))
    yield server
    server.close()


@pytest.fixture(autouse=True)
def files_here(monkeypatch):
    """The macOS·Linux branch (opener files) on every host (D56), and a terminal Enter can be read
    from without changing pytest's signals."""
    monkeypatch.setattr(session, "_platform", lambda: "linux")
    monkeypatch.setattr(session, "_wsl", lambda: False)
    monkeypatch.setattr(terminal_reopen, "_foreground", lambda fd: True)
    monkeypatch.setattr(terminal_reopen, "background_reads_fail", lambda: None)


def lock_tries(monkeypatch) -> threading.Event:
    """Set when a thread other than the test's own tries the printed-key lock (a use, ④d)."""
    tried = threading.Event()
    real = session.locked

    @contextlib.contextmanager
    def locked(path, **options):
        if threading.current_thread() is not threading.main_thread():
            tried.set()
        with real(path, **options):
            yield

    monkeypatch.setattr(session, "locked", locked)
    return tried


def until(condition, seconds=5.0):
    deadline = time.monotonic() + seconds
    while not condition():
        assert time.monotonic() < deadline, "timed out"
        time.sleep(0.01)


class AppServer:
    """The app's server as ``app.main`` sees it; the keys go to ``served``, a real listener of this
    process on the same port."""

    def __init__(self, port: int):
        self.server_port = port
        self.serving, self.stopped = threading.Event(), threading.Event()
        messenger = types.SimpleNamespace(autostart=lambda: None)
        self.studio = types.SimpleNamespace(
            quit=None, instance_secret="", notices=(), close=lambda: None,
            setup=types.SimpleNamespace(features=types.SimpleNamespace(messenger=messenger)),
        )  # fmt: skip

    def serve_forever(self):
        self.serving.set()
        self.stopped.wait(30)

    def shutdown(self):
        self.stopped.set()

    def server_close(self):
        pass


@pytest.fixture
def start_app(served, tmp_path, monkeypatch):
    from agent_dev.adapters import price_catalog

    server = AppServer(int(served.base.rsplit(":", 1)[1]))
    monkeypatch.setattr(app, "find_instance", lambda: (None, False))
    monkeypatch.setattr(app, "upgrade_notices", lambda unproven=False: [])
    monkeypatch.setattr(app, "upgrade_shown", lambda: None)
    monkeypatch.setattr(app, "make_server", lambda root, port: server)
    monkeypatch.setattr(app, "record_instance", lambda port: "s" * 43)
    monkeypatch.setattr(app, "clear_instance", lambda secret: None)
    monkeypatch.setattr(price_catalog, "start_auto_refresh", lambda: None)
    monkeypatch.setattr(app, "start_path", lambda root: "/setup")
    runs = []

    def start(*argv):
        thread = threading.Thread(target=app.main, args=(["--root", str(tmp_path), *argv],), daemon=True)
        thread.start()
        runs.append(thread)
        until(server.serving.is_set)
        return server

    yield start
    server.shutdown()
    for thread in runs:
        thread.join(10)


def printed(stream) -> list[str]:
    return LINE.findall(stream.getvalue())


def test_no_browser_prints_an_opener_file_and_enter_prints_a_new_one(start_app, served, monkeypatch):
    stream, keyboard = Tty(), Keyboard()
    monkeypatch.setattr(sys, "stdout", stream)
    monkeypatch.setattr(sys, "stdin", keyboard)
    try:
        server = start_app("--no-browser")
        until(lambda: len(printed(stream)) == 1)
        (first,) = printed(stream)
        assert first.startswith("file:") and not has_key(stream.getvalue())
        until(lambda: launch_text.ENTER_AGAIN in stream.getvalue())
        first = forwarded(first)
        keyboard.type(b"\n")
        until(lambda: len(printed(stream)) == 2)
        assert use(served, first) == 403 and use(served, printed(stream)[1]) == 200
        keyboard.type(b"u\n")  # the key address only when asked
        until(lambda: len(printed(stream)) == 3)
        assert printed(stream)[2].startswith(served.base + "/launch?")
        server.shutdown()
        until(lambda: tickets() == [] and openers() == [])  # withdrawn at the stop
    finally:
        keyboard.close()


def test_no_browser_with_address_prints_the_key_address(start_app, served, monkeypatch):
    stream = Tty()
    monkeypatch.setattr(sys, "stdout", stream)
    monkeypatch.setattr(sys, "stdin", io.StringIO())
    start_app("--no-browser", "--address")
    until(lambda: len(printed(stream)) == 1)
    (address,) = printed(stream)
    assert address.startswith(served.base + "/launch?") and use(served, address) == 200
    assert launch_text.APP_BY_HAND in stream.getvalue()  # no Enter here: how to get another


def test_address_needs_no_browser(capsys):
    with pytest.raises(SystemExit) as stopped:
        app.main(["--address"])
    assert stopped.value.code == 2 and app.ADDRESS_NEEDS_NO_BROWSER in capsys.readouterr().err


def test_a_fallback_after_enter_prints_nothing_and_the_enter_address_works(served, monkeypatch):
    stream = Tty()
    speaker = terminal_reopen.Speaker(stream)
    reopener = terminal_reopen.Reopener("DevRoster", served.base, "/setup", stream=stream, speaker=speaker)
    since = reopener.generation  # taken before the browser is asked
    reopener.issue()  # Enter while the opening waited
    until(lambda: len(printed(stream)) == 1)
    key = session.mint(int(served.base.rsplit(":", 1)[1]), batch="b" * 16)
    reopener.issue(batch="b" * 16, still=lambda: session.pending(key), unless_after=since)  # the late fallback
    time.sleep(0)  # (nothing is waited for: nothing was queued)
    assert len(printed(stream)) == 1 and len(tickets()) == 1
    assert use(served, printed(stream)[0]) == 200
    reopener.close()


def test_addresses_are_written_in_the_order_issued(served, monkeypatch):
    stream = Tty()
    gate, written = threading.Event(), []
    real = terminal_reopen.say

    def slow(text, target=None):
        gate.wait(5)  # the terminal takes nothing for a while
        written.append(text)
        real(text, target)

    monkeypatch.setattr(terminal_reopen, "say", slow)
    speaker = terminal_reopen.Speaker(stream)
    reopener = terminal_reopen.Reopener("DevRoster", served.base, "/setup", stream=stream, speaker=speaker)
    reopener.issue(batch="c" * 16, unless_after=0)  # the fallback first
    reopener.issue()  # then Enter
    gate.set()
    until(lambda: len(printed(stream)) == 2)
    first, second = printed(stream)
    assert written == [f"DevRoster(Cmd/Ctrl+클릭으로, 한 번만, 10분 안에): {first}", f"DevRoster(Cmd/Ctrl+클릭으로, 한 번만, 10분 안에): {second}"]
    assert len(tickets()) == 1 and len(openers()) == 1  # the first went when the second was issued
    assert use(served, second) == 200  # the last line is the one that works
    reopener.close()


def test_a_fallback_whose_browser_came_while_writing_its_ticket_goes_with_the_batch(served, monkeypatch):
    """The browser comes after the fallback's ticket was written and closed, right before it would
    get its name. Its use waits for the printed-key lock (④d, D66), so the fallback is published
    first and then withdrawn as the used key's sibling: one session, no address that works."""
    port = int(served.base.rsplit(":", 1)[1])
    key = session.mint(port, batch="d" * 16)
    real_open, came = os.fdopen, []

    class Ticket:
        def __init__(self, stream):
            self.stream, self.text = stream, ""

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            self.stream.close()
            if self.text.startswith("{") and not browser.is_alive() and not came:  # the record, complete
                browser.start()
                assert tried.wait(5) and not came  # the use waits at the printed-key lock
            return False

        def write(self, text):
            self.text += text
            return self.stream.write(text)

    def watched(descriptor, mode="r", *args, **kwargs):
        stream = real_open(descriptor, mode, *args, **kwargs)
        return Ticket(stream) if mode == "w" else stream

    browser = threading.Thread(target=lambda: came.append(session.redeem(key, port)))
    tried = lock_tries(monkeypatch)
    monkeypatch.setattr(session.os, "fdopen", watched)
    text, _name = session.printed_file(served.base, "/setup", batch="d" * 16, still=lambda: session.pending(key))
    browser.join(10)
    assert came == [True] and text is not None and tickets() == [] and openers() == []
    assert not [path for path in session.launch_dir().iterdir() if path.name.startswith("tmp-")]


@pytest.mark.parametrize("first_used", ["browser", "printed"])
def test_a_fallback_in_memory_keeps_the_batch(served, monkeypatch, first_used):
    """With no folder to write (a key in memory, D55) the fallback still shares the browser key's batch."""
    port = int(served.base.rsplit(":", 1)[1])
    batch = session.new_batch()  # a used batch takes no second key in this process (④d)
    key = session.mint(port, batch=batch)
    monkeypatch.setattr(session, "writable_dir", lambda: None)
    text, _name = session.printed_file(served.base, "/setup", batch=batch)
    assert text is not None and has_key(text)
    other = forwarded(text).split("#k=", 1)[1]
    keys = {"browser": key, "printed": other}
    used = keys.pop(first_used)
    assert session.redeem(used, port) and not session.redeem(keys.popitem()[1], port)


def test_a_second_start_keeps_the_address_the_running_app_printed(served, monkeypatch):
    stream = Tty()
    monkeypatch.setattr(sys, "stdout", stream)
    first, _name = session.printed_file(served.base, "/setup")  # the running app's terminal (Enter)
    assert first is not None
    first = forwarded(first)
    line = app._second_line(served.base, "/setup", os.getpid(), batch="f" * 16, still=lambda: True, keep_newer=True)
    assert line == launch_text.APP_KEEP and use(served, first) == 200


def test_a_second_start_prints_an_opener_file_and_names_the_address_option(served, monkeypatch):
    stream = Tty()
    monkeypatch.setattr(sys, "stdout", stream)
    app.reopen(served.base, os.getpid(), "/setup", no_browser=True)
    out = stream.getvalue()
    assert launch_text.APP_BY_ADDRESS in out and not has_key(out)
    assert use(served, LINE.search(out).group(1)) == 200


@pytest.mark.skipif(os.name == "nt", reason="a full pipe is made with fcntl here")
@pytest.mark.parametrize("outcome", ["not-requested", "nobody-came"])
def test_a_terminal_taking_no_output_holds_back_neither_the_server_nor_the_fallback(start_app, monkeypatch, outcome):
    """Standard output is a terminal whose output is full (Ctrl+S, a full pipe): the app still
    serves, its fallback still publishes the address, and it stops."""
    import fcntl

    read_end, write_end = os.pipe()
    flags = fcntl.fcntl(write_end, fcntl.F_GETFL)
    fcntl.fcntl(write_end, fcntl.F_SETFL, flags | os.O_NONBLOCK)
    try:
        while True:
            os.write(write_end, b"x" * 4096)
    except BlockingIOError:
        pass
    fcntl.fcntl(write_end, fcntl.F_SETFL, flags)

    class Stuck(io.StringIO):
        def isatty(self):
            return True

        def fileno(self):
            return write_end

    monkeypatch.setattr(terminal_reopen, "_raw_writers", {})
    monkeypatch.setattr(sys, "stdout", Stuck())
    monkeypatch.setattr(sys, "stdin", io.StringIO())
    monkeypatch.setattr(session, "FALLBACK_SECONDS", 0.2)
    monkeypatch.setattr(session, "default_opener", lambda: (lambda target: outcome == "nobody-came"))
    try:
        server = start_app()
        until(lambda: len(tickets()) == 1)  # the fallback's printed ticket
        (ticket,) = tickets()
        assert ticket.with_name(f"open-{ticket.name}.html").exists()  # with its opener file
        server.shutdown()
        until(lambda: tickets() == [] and not ticket.with_name(f"open-{ticket.name}.html").exists())
    finally:
        os.dup2(os.open(os.devnull, os.O_WRONLY), write_end)  # the stuck writer finishes into nothing
        os.close(read_end)


def test_expired_files_go_while_the_app_runs(monkeypatch):
    """What a second start printed for this app and nobody used goes within a minute (D62)."""
    monkeypatch.setattr(session, "RETRY_SECONDS", 0.05)
    key = session.ticket(9, 4242, printed=True)
    assert key is not None
    (old,) = tickets()
    stale = time.time() - session.TICKET_SECONDS - 5
    os.utime(old, (stale, stale))
    stopping = app.Stopping()
    stopping.purge_until_stopped()
    until(lambda: not old.exists())
    stopping.stop(9)
    until(lambda: not any(thread.name == "devroster-purge" for thread in threading.enumerate()))


def _app_in_a_terminal(tmp_path):
    """``devroster app --no-browser`` with a pseudo terminal for its standard input and output.
    Returns (process, terminal end, base, page, printed address)."""
    import pty
    import select
    import subprocess

    project = tmp_path / "project"
    project.mkdir()
    keep = ("PATH", "HOME", "TMPDIR", "LANG", "DEVROSTER_TEST_ACCOUNT_HOME")
    environment = {name: value for name, value in os.environ.items() if name in keep}
    environment.update(DEVROSTER_HOME=str(tmp_path / "home"), DEVROSTER_VAULT="file", PYTHONPATH=str(Path(app.__file__).resolve().parents[1]))
    master, slave = pty.openpty()
    child = subprocess.Popen([sys.executable, "-m", "agent_dev.app", "--root", str(project), "--no-browser"],
                             stdin=slave, stdout=slave, stderr=subprocess.PIPE, env=environment)  # fmt: skip
    os.close(slave)
    seen, deadline = b"", time.monotonic() + 60
    while time.monotonic() < deadline:
        ready, _, _ = select.select([master], [], [], 0.5)
        if ready:
            try:
                seen += os.read(master, 4096)
            except OSError:
                break
        text = seen.decode("utf-8", "replace")
        start, address = re.search(r"DevRoster: (http://127\.0\.0\.1:\d+)(\S*)", text), LINE.search(text)
        if start and address:
            return child, master, start.group(1), start.group(2), address.group(1), text
    child.kill()
    pytest.fail(f"the app printed no address: {seen!r}")


def _stop_app(child, master):
    import signal

    child.send_signal(signal.SIGINT)
    try:
        child.wait(30)
    finally:
        os.close(master)


def _wsl_host() -> bool:
    import platform

    return "microsoft" in platform.uname().release.lower()


@pytest.mark.skipif(os.name == "nt" or _wsl_host(), reason="a pseudo terminal; Windows and WSL print the key address (D56)")
def test_the_real_app_in_a_terminal_prints_an_opener_file_and_no_key(tmp_path):
    child, master, base, _page, address, text = _app_in_a_terminal(tmp_path)
    try:
        assert address.startswith("file:") and "#k=" not in text
        assert len(tickets()) == 1 and len(openers()) == 1  # the same launch-key folder as here
        assert forwarded(address).startswith(base + "/launch?")  # (the browser test uses it)
    finally:
        _stop_app(child, master)
    assert tickets() == [] and openers() == []  # what it printed went with it


@pytest.mark.skipif(os.name == "nt", reason="a pseudo terminal; Windows prints the key address (D56)")
def test_a_browser_given_the_real_apps_opener_file_gets_a_working_tab(tmp_path):
    """The file the real app printed, opened as a new tab's first page, brings the browser through
    the start page to a tab whose key works (the scope ends there: a terminal's click and sandboxed
    browsers are not checked). Opt in like the other browser tests."""
    import platform
    import shutil
    import subprocess

    from conftest import browser_timeout

    module = os.environ.get("AGENT_DEV_TEST_PLAYWRIGHT_MODULE")
    executable = os.environ.get("AGENT_DEV_TEST_BROWSER_EXECUTABLE")
    if not shutil.which("node") or not module or not executable:
        pytest.skip("Opt in with an installed Playwright module and browser executable; no auto install.")
    if not Path(module).exists() or not Path(executable).is_file():
        pytest.skip("Configured optional browser or Playwright module is unavailable.")
    if "microsoft" in platform.uname().release.lower():
        pytest.skip("WSL prints the address, not an opener file (D56).")
    child, master, base, page, address, _text = _app_in_a_terminal(tmp_path)
    try:
        environment = {
            key: value for key, value in os.environ.items()
            if key in {"PATH", "HOME", "TMPDIR", "LANG", "NODE_OPTIONS"} or key.startswith("DEVROSTER_TEST_BROWSER_SLOT")
        }  # no DEVROSTER_TEST_SESSION: the browser earns its cookie and tab key
        result = subprocess.run(
            ["node", str(Path(__file__).with_name("opener_file_browser.cjs")), address, base + page,
             "/api/setup/bootstrap", module, executable],
            check=False, capture_output=True, text=True, encoding="utf-8", errors="replace",
            timeout=browser_timeout(60), env=environment,
        )  # fmt: skip
        assert result.returncode == 0, result.stdout + result.stderr
    finally:
        _stop_app(child, master)


@pytest.mark.parametrize("terminal", [True, False])
def test_the_usual_start_adds_nothing_when_enter_cannot_be_read(terminal):
    """The app that opens a browser prints an address only as a fallback; with no Enter to read
    (standard input is no terminal) or no terminal at all its start adds no line."""
    stream = Tty() if terminal else io.StringIO()
    reopener = terminal_reopen.Reopener("DevRoster", "http://127.0.0.1:9", "/", stdin=io.StringIO(), stream=stream)
    reopener.start(issue=False)
    assert stream.getvalue() == "" and tickets() == [] and reopener.generation == 0
    reopener.close()


def test_a_fallback_whose_browser_came_leaves_no_address_that_works(served, monkeypatch):
    """The browser comes while the fallback is being issued: its use waits for it (④d, D66), and
    the fallback goes with the used batch."""
    port = int(served.base.rsplit(":", 1)[1])
    key = session.mint(port, batch="g" * 16)
    write = session._opener_html
    used: list[bool] = []
    browser = threading.Thread(target=lambda: used.append(session.redeem(key, port)))

    tried = lock_tries(monkeypatch)

    def browser_arrives(url):
        browser.start()
        assert tried.wait(5) and not used  # the use waits at the printed-key lock
        return write(url)

    monkeypatch.setattr(session, "_opener_html", browser_arrives)
    stream = Tty()
    reopener = terminal_reopen.Reopener("DevRoster", served.base, "/setup", stream=stream)
    reopener.issue(batch="g" * 16, still=lambda: session.pending(key), unless_after=0)
    browser.join(10)
    [line] = stream.getvalue().splitlines()  # printed (D66), and withdrawn with the batch right after
    assert line.startswith("DevRoster(") and "file://" in line
    assert used == [True] and tickets() == [] and openers() == []
    reopener.close()


def test_an_enter_that_got_no_address_does_not_stop_the_fallback(served, monkeypatch):
    stream = Tty()
    reopener = terminal_reopen.Reopener("DevRoster", served.base, "/setup", stream=stream)
    real, calls = session.printed_file, []

    def busy_once(*args, **kwargs):
        calls.append(1)
        return (None, "") if len(calls) == 1 else real(*args, **kwargs)

    monkeypatch.setattr(session, "printed_file", busy_once)
    reopener.issue()  # Enter while the printed-key lock was busy: only a message
    assert launch_text.BUSY in stream.getvalue() and reopener.generation == 0
    reopener.issue(batch="h" * 16, unless_after=0)  # the fallback still prints
    assert len(printed(stream)) == 1 and use(served, printed(stream)[0]) == 200
    reopener.close()


def test_a_ticket_record_without_the_printed_field_does_not_stop_the_check(served):
    import json

    root = session.launch_dir()
    port = int(served.base.rsplit(":", 1)[1])
    record = {"expires": time.time() + 600, "port": port, "pid": os.getpid(), "batch": "i" * 16}  # an older record
    (root / ("a" * 64)).write_text(json.dumps(record), encoding="utf-8")
    assert not session.printed_alive(served.base, os.getpid())
    text, _name = session.printed_file(served.base, "/setup")
    assert text is not None and session.printed_alive(served.base, os.getpid())
    (root / ("a" * 64)).unlink()


def test_an_address_printed_between_the_two_checks_is_kept(served, monkeypatch):
    """The running app's Enter publishes one after the second start looked and before it took the
    printed-key lock: the lock's own check keeps it, and the second start says so."""
    first, _name = session.printed_file(served.base, "/setup")
    assert first is not None
    first = forwarded(first)
    real, looks = session.printed_alive, []

    def missed_once(base, pid):
        looks.append(1)
        return False if len(looks) == 1 else real(base, pid)

    monkeypatch.setattr(session, "printed_alive", missed_once)
    monkeypatch.setattr(sys, "stdout", Tty())
    line = app._second_line(served.base, "/setup", os.getpid(), batch="j" * 16, still=lambda: True, keep_newer=True)
    assert line == launch_text.APP_KEEP and use(served, first) == 200


@pytest.mark.skipif(os.name == "nt", reason="a full pipe is made with fcntl here")
@pytest.mark.parametrize("argv", [["--no-browser"], []])
def test_an_app_whose_terminal_takes_no_output_still_ends(tmp_path, argv):
    """A real ``app.main`` in a child whose standard output is a terminal that takes nothing (a full
    pipe): the fallback is still published and the process ends when its server stops."""
    import subprocess

    child = tmp_path / "child.py"
    child.write_text(
        "import fcntl, os, sys, threading, time, types\n"
        "read_end, write_end = os.pipe()\n"
        "flags = fcntl.fcntl(write_end, fcntl.F_GETFL)\n"
        "fcntl.fcntl(write_end, fcntl.F_SETFL, flags | os.O_NONBLOCK)\n"
        "try:\n"
        "    while True:\n"
        "        os.write(write_end, b'x' * 4096)\n"
        "except BlockingIOError:\n"
        "    pass\n"
        "fcntl.fcntl(write_end, fcntl.F_SETFL, flags)\n"
        "os.dup2(write_end, 1)\n"
        "class Stuck(type(sys.stdout)):\n"
        "    def isatty(self): return True\n"
        "sys.stdout = Stuck(open(1, 'wb', closefd=False), encoding='utf-8')\n"  # buffered, as a real standard output
        "from agent_dev import app\n"
        "from agent_dev.adapters import price_catalog\n"
        "from agent_dev.ui import session\n"
        "session._platform = lambda: 'linux'\n"
        "session._wsl = lambda: False\n"
        "session.FALLBACK_SECONDS = 0.2\n"
        "session.default_opener = lambda: (lambda target: False)\n"
        "price_catalog.start_auto_refresh = lambda: None\n"
        "class Server:\n"
        "    server_port = 11799\n"
        "    studio = types.SimpleNamespace(quit=None, instance_secret='', notices=(), close=lambda: None,\n"
        "        setup=types.SimpleNamespace(features=types.SimpleNamespace(messenger=types.SimpleNamespace(autostart=lambda: None))))\n"
        "    def serve_forever(self):\n"
        "        deadline = time.monotonic() + 20\n"
        "        while time.monotonic() < deadline and not any(len(p.name) == 64 for p in session.launch_dir().iterdir()):\n"
        "            time.sleep(0.05)\n"
        "        os.write(2, b'published\\n' if any(len(p.name) == 64 for p in session.launch_dir().iterdir()) else b'none\\n')\n"
        "    def shutdown(self): pass\n"
        "    def server_close(self): pass\n"
        "app.make_server = lambda root, port: Server()\n"
        "app.record_instance = lambda port: 's' * 43\n"
        "app.clear_instance = lambda secret: None\n"
        f"app.main(['--root', {str(tmp_path / 'project')!r}, *{argv!r}])\n"
        "os.write(2, b'ended\\n')\n",
        encoding="utf-8",
    )
    (tmp_path / "project").mkdir()
    keep = ("PATH", "HOME", "TMPDIR", "LANG", "DEVROSTER_TEST_ACCOUNT_HOME")
    environment = {name: value for name, value in os.environ.items() if name in keep}
    environment.update(DEVROSTER_HOME=str(tmp_path / "home"), DEVROSTER_VAULT="file", PYTHONPATH=str(Path(app.__file__).resolve().parents[1]))
    try:
        result = subprocess.run([sys.executable, str(child)], capture_output=True, text=True, encoding="utf-8",
                                timeout=60, env=environment, check=False)  # fmt: skip
    except subprocess.TimeoutExpired:
        pytest.fail("the app did not end while its terminal took no output")
    assert "published\n" in result.stderr and "ended\n" in result.stderr, result.stderr
    assert result.returncode == 0, result.stderr  # also no stuck buffered writer at the interpreter's end
    assert tickets() == []  # withdrawn at the stop
