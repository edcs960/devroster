"""A server started on its own prints a new one-time address on Enter (T-182 PR④c1: D38, D41 ②, D42 ③).

The terminal is a pipe here: its read end plays standard input (``isatty`` says yes), so a test
types Enter by writing to the other end. conftest.py gives every test its own account home, so
the launch-key folder is never the developer's.
"""

import io
import os
import re
import sys
import threading
import time
from pathlib import Path

import pytest
from launch_client import key_of

from agent_dev.ui import launch_text, session, terminal_reopen

BASE = "http://127.0.0.1:9"
posix_only = pytest.mark.skipif(os.name == "nt", reason="the lock is held with fcntl here")


class Tty(io.StringIO):
    def isatty(self):
        return True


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
def keyboard(monkeypatch):
    monkeypatch.setattr(terminal_reopen, "_foreground", lambda fd: True)
    monkeypatch.setattr(terminal_reopen, "background_reads_fail", lambda: None)  # no signal change in pytest
    board = Keyboard()
    yield board
    board.close()


WRITTEN: dict[str, str] = {}  # ticket name -> the launch address its opener file forwards to


@pytest.fixture(autouse=True)
def files_here(monkeypatch):
    """The macOS·Linux branch (opener files) on every host; a test asks for Windows or WSL itself (D56)."""
    monkeypatch.setattr(session, "_platform", lambda: "linux" if sys.platform == "win32" else sys.platform)
    monkeypatch.setattr(session, "_wsl", lambda: False)


@pytest.fixture(autouse=True)
def opener_files(monkeypatch):
    """Remember what each opener file forwards to: the file goes once its key is used or replaced."""
    write = session._opener_html

    def remember(url):
        WRITTEN[session._digest(key_of(url))] = url
        return write(url)

    monkeypatch.setattr(session, "_opener_html", remember)


PRINTED = re.compile(r"(http://127\.0\.0\.1:\d+/launch\?\S+)|file://\S+/open-([0-9a-f]{64})\.html")


def addresses(stream, *, base=BASE) -> list[str]:
    """The launch addresses printed so far: a printed opener file stands for the one it forwards to."""
    found = []
    for address, name in PRINTED.findall(stream.getvalue()):
        found.append(address or WRITTEN[name])
    return [address for address in found if address.startswith(base + "/")] if base else found


def printed_files(stream) -> list[str]:
    return re.findall(r"file://\S+/open-[0-9a-f]{64}\.html", stream.getvalue())


def until(condition, seconds=5.0):
    deadline = time.monotonic() + seconds
    while not condition():
        assert time.monotonic() < deadline, "timed out"
        time.sleep(0.01)


def listening() -> bool:
    return any(thread.name == "devroster-reopen" for thread in threading.enumerate())


def opener_files_left() -> list:
    return [path for path in session.launch_dir().iterdir() if path.name.startswith("open-")]


def printed_tickets() -> list:
    root = session.launch_dir()
    assert root is not None
    return [path for path in root.iterdir() if re.fullmatch(r"[0-9a-f]{64}", path.name)]


def test_enter_prints_a_new_address_and_the_one_before_stops_working(keyboard):
    stream = Tty()
    reopen = terminal_reopen.Reopener("Studio", BASE, "/studio", stdin=keyboard, stream=stream)
    reopen.start()
    assert launch_text.ENTER_AGAIN in stream.getvalue() and len(addresses(stream)) == 1
    keyboard.type(b"\n")
    until(lambda: len(addresses(stream)) == 2)
    first, second = (key_of(address) for address in addresses(stream))
    assert not session.redeem(first, 9) and session.redeem(second, 9)  # D42 ③: one printed key per listener
    keyboard.type(b"\r\n\n")  # Windows line ends; two Enters, two addresses: only the last works
    until(lambda: len(addresses(stream)) == 4)
    third, fourth = (key_of(address) for address in addresses(stream)[2:])
    assert not session.redeem(third, 9)
    assert len(printed_tickets()) == 1
    reopen.close()  # the server stops: its printed key goes with it, and nothing is printed after
    assert not session.redeem(fourth, 9) and printed_tickets() == []
    keyboard.type(b"\n")
    reopen.issue()
    assert len(addresses(stream)) == 4
    keyboard.close()  # end of input: the reader ends
    until(lambda: not listening())


def test_end_of_input_or_a_read_error_ends_the_reader(keyboard):
    stream = Tty()
    reopen = terminal_reopen.Reopener("Studio", BASE, "/studio", stdin=keyboard, stream=stream)
    reopen.start()
    assert listening()
    os.close(keyboard.write_end)
    until(lambda: not listening())
    reopen.close()


@pytest.mark.parametrize("reason", ["input is not a terminal", "a background job"])
def test_without_a_terminal_to_read_it_says_to_restart_and_reads_nothing(keyboard, monkeypatch, reason):
    stream = Tty()
    stdin = io.StringIO() if reason == "input is not a terminal" else keyboard
    if reason == "a background job":
        monkeypatch.setattr(terminal_reopen, "_foreground", lambda fd: False)
    reopen = terminal_reopen.Reopener("Studio", BASE, "/studio", stdin=stdin, stream=stream)
    reopen.start()
    out = stream.getvalue()
    assert len(addresses(stream)) == 1 and launch_text.RESTART_AGAIN in out and launch_text.ENTER_AGAIN not in out
    assert not listening()
    reopen.close()


def test_output_that_is_not_a_terminal_gets_no_address_and_no_reader(keyboard):
    stream = io.StringIO()
    reopen = terminal_reopen.Reopener("Studio", BASE, "/studio", stdin=keyboard, stream=stream)
    reopen.start()
    out = stream.getvalue()
    assert addresses(stream) == [] and launch_text.NOT_TERMINAL in out and launch_text.SERVER_AGAIN in out
    assert not listening() and printed_tickets() == []
    reopen.close()


@posix_only
def test_a_busy_printed_key_lock_prints_no_second_address(monkeypatch):
    """The address printed before may still be on disk: no key in memory takes its place (D42 ③)."""
    import fcntl

    stream = Tty()
    reopen = terminal_reopen.Reopener("Studio", BASE, "/studio", stdin=io.StringIO(), stream=stream)
    reopen.start()
    (first,) = addresses(stream)
    monkeypatch.setattr(session, "PRINTED_LOCK_SECONDS", 0.2)
    lock = session.launch_dir() / "printed.lock"
    lock.touch()
    with open(lock, encoding="utf-8") as held:
        fcntl.flock(held, fcntl.LOCK_EX)
        reopen.issue()
    assert len(addresses(stream)) == 1 and launch_text.BUSY in stream.getvalue()
    assert session.redeem(key_of(first), 9)
    reopen.close()


def test_without_a_safe_folder_the_key_stays_in_memory_and_still_one_per_listener(monkeypatch):
    monkeypatch.setattr(session, "writable_dir", lambda: None)
    monkeypatch.setattr(session, "launch_dir", lambda create=True: None)
    stream = Tty()
    reopen = terminal_reopen.Reopener("Studio", BASE, "/studio", stdin=io.StringIO(), stream=stream)
    reopen.start()
    reopen.issue()
    first, second = (key_of(address) for address in addresses(stream))
    assert not session.redeem(first, 9)
    reopen.close()
    assert not session.redeem(second, 9)


def test_a_read_error_ends_the_reader(keyboard, monkeypatch):
    """The terminal went away, or (POSIX) the job was sent to the background with SIGTTIN ignored."""
    failed = threading.Event()

    def broken(fd, size):
        failed.set()
        raise OSError(5, "Input/output error")

    monkeypatch.setattr(session.os, "read", broken)
    stream = Tty()
    reopen = terminal_reopen.Reopener("Studio", BASE, "/studio", stdin=keyboard, stream=stream)
    reopen.start()
    until(failed.is_set)
    until(lambda: not listening())
    assert len(addresses(stream)) == 1
    reopen.close()


def _servers(root):
    from agent_dev.ui import dashboard, setup_server, studio_server

    yield "studio", studio_server.make_server(root / "a", 0), "/studio", "/api/studio/bootstrap"
    yield "setup", setup_server.make_server(root / "b", 0), "/setup", "/api/setup/bootstrap"
    yield "dashboard", dashboard.make_server(root / "c", 0), "/dashboard", "/api/tasks"


def test_an_address_from_enter_opens_each_server_on_its_own(keyboard, tmp_path, monkeypatch):
    """What the user does: Enter, then the printed address in a fresh tab (its POST), then the data."""
    from launch_client import redeem
    from test_web_session import Served, refused

    monkeypatch.setenv("DEVROSTER_HOME", str(tmp_path / "home"))
    for name, instance, page, data in _servers(tmp_path):
        server = Served(instance)
        stream, board = Tty(), Keyboard()  # each server its own terminal
        reopen = terminal_reopen.Reopener(name, server.base, page, stdin=board, stream=stream)
        try:
            reopen.start()
            board.type(b"\n")
            until(lambda out=stream: len(printed_files(out)) == 2)  # no key in what the terminal shows (D53)
            first = addresses(stream, base=server.base)[0]
            assert redeem(first)[0] == 403, name  # the one printed before stops working
            import html

            page_text = file_of(printed_files(stream)[1]).read_text(encoding="utf-8")  # where the file sends the browser
            second = html.unescape(re.search(r'content="0;url=([^"]+)"', page_text).group(1))
            status, headers, answer = redeem(second)
            assert status == 200 and answer["next"] == page, name
            cookie = headers["Set-Cookie"].split(";")[0]
            assert not refused(server.get(data, cookie=cookie, tab=answer["tab"])), name
            assert server.get(data, cookie=cookie, tab=answer["tab"])[0] == 200, name
        finally:
            reopen.close()
            server.close()
            board.close()


def test_a_hold_that_begins_after_a_printed_ticket_still_leaves_one_address(monkeypatch):
    """The first address is a ticket on disk; then a run of an older DevRoster holds new files back
    (D33): the next address is a key in memory, and the ticket printed before is withdrawn first."""
    stream = Tty()
    reopen = terminal_reopen.Reopener("Studio", BASE, "/studio", stdin=io.StringIO(), stream=stream)
    reopen.start()
    assert len(printed_tickets()) == 1
    monkeypatch.setattr(session, "writable_dir", lambda: None)
    reopen.issue()
    first, second = (key_of(address) for address in addresses(stream))
    assert printed_tickets() == []
    assert not session.redeem(first, 9) and session.redeem(second, 9)
    reopen.close()


def test_a_stuck_terminal_does_not_hold_the_stop_back():
    """Writing the address happens outside the lock that closing takes."""
    release, writing = threading.Event(), threading.Event()

    class Stuck(Tty):
        def write(self, text):
            if "open-" in text and not release.is_set():
                writing.set()
                release.wait(10)
            return super().write(text)

    stream = Stuck()
    reopen = terminal_reopen.Reopener("Studio", BASE, "/studio", stdin=io.StringIO(), stream=stream)
    worker = threading.Thread(target=reopen.issue, daemon=True)
    worker.start()
    until(writing.is_set)
    closed = threading.Thread(target=reopen.close, daemon=True)
    closed.start()
    closed.join(3)
    try:
        assert not closed.is_alive() and printed_tickets() == [] and opener_files_left() == []
    finally:
        release.set()
        worker.join(5)


def test_after_the_app_stops_a_late_fallback_prints_nothing(monkeypatch):
    """The browser fallback of the app's opening was already on its way when the app stopped."""
    from agent_dev import app

    monkeypatch.setattr(sys, "stdout", Tty())
    held = {}

    def opening(base, path, *, printer=None, **_kwargs):
        held["printer"] = printer
        return True

    monkeypatch.setattr(session, "open_in_browser", opening)
    stopping = app.Stopping()
    app.open_page(BASE, "/studio", stopping=stopping)
    stopping.stop(9)
    held["printer"]("batch")
    assert "launch?" not in sys.stdout.getvalue() and printed_tickets() == []
    app.open_page(BASE, "/studio", stopping=stopping)  # nothing at all once stopped
    assert held["printer"] is not None and printed_tickets() == []


def test_a_failed_removal_of_the_ticket_printed_before_prints_no_second_address(monkeypatch):
    """Only a ticket already gone counts as withdrawn (D42 ③): any other failure prints nothing new."""
    stream = Tty()
    reopen = terminal_reopen.Reopener("Studio", BASE, "/studio", stdin=io.StringIO(), stream=stream)
    reopen.start()
    (first,) = addresses(stream)
    original = type(session.launch_dir()).unlink

    def refuse(path, missing_ok=False):
        if re.fullmatch(r"[0-9a-f]{64}", path.name):
            raise PermissionError(13, "denied")
        return original(path, missing_ok=missing_ok)

    monkeypatch.setattr(type(session.launch_dir()), "unlink", refuse)
    reopen.issue()  # a new ticket would leave two
    monkeypatch.setattr(session, "writable_dir", lambda: None)
    reopen.issue()  # nor a key in memory
    assert len(addresses(stream)) == 1
    monkeypatch.undo()
    assert session.redeem(key_of(first), 9)
    reopen.close()


APP_WRITER = (
    "from agent_dev import app\n"
    "held = {}\n"
    "session.open_in_browser = lambda base, path, **kwargs: held.setdefault('printer', kwargs['printer']) and True\n"
    "stopping = app.Stopping()\n"
    "app.open_page('http://127.0.0.1:9', '/studio', stopping=stopping)\n"
    "writer = threading.Thread(target=held['printer'], args=('batch',), daemon=True)\n"
    "writer.start()\n"
    "writer.join(1)\n"
    "os.write(2, b'stuck\\n' if writer.is_alive() else b'not stuck\\n')\n"
    "stopping.stop(9)\n"
    "os.write(2, b'closed\\n')\n"
)

# The first opening's own lines, from the real timer: asked the browser, or could not ask it.
APP_OPENING = (
    "from agent_dev import app\n"
    "def opening(base, path, **kwargs):\n"
    "    if ASKED:\n"
    "        kwargs['requested']()\n"
    "    return ASKED\n"
    "session.open_in_browser = opening\n"
    "session.address_line = lambda *args, **kwargs: ''\n"
    "stopping = app.Stopping()\n"
    "writer = app.open_later('http://127.0.0.1:9', '/studio', stopping)\n"
    "writer.join(2)\n"
    "os.write(2, b'stuck\\n' if writer.is_alive() else b'not stuck\\n')\n"
    "stopping.stop(9)\n"
    "os.write(2, b'closed\\n')\n"
)
CHILD_WRITERS = {
    "app-printer": APP_WRITER,
    "app-requested": "ASKED = True\n" + APP_OPENING,
    "app-not-requested": "ASKED = False\n" + APP_OPENING,
}


@pytest.mark.skipif(os.name == "nt", reason="a pipe filled up with O_NONBLOCK plays the paused terminal")
@pytest.mark.parametrize("who", ["server", "app-printer", "app-requested", "app-not-requested"])
def test_a_paused_terminal_does_not_crash_the_stop(tmp_path, who):
    """A daemon thread stuck writing an address to standard output (a real buffered stream on a
    full pipe, as a terminal paused with Ctrl+S) must not hold a lock the interpreter needs to end."""
    import subprocess

    child = tmp_path / "child.py"
    child.write_text(
        "import fcntl, os, sys, threading, time\n"
        "from agent_dev.ui import session, terminal_reopen\n"
        "read_end, write_end = os.pipe()\n"
        "flags = fcntl.fcntl(write_end, fcntl.F_GETFL)\n"
        "fcntl.fcntl(write_end, fcntl.F_SETFL, flags | os.O_NONBLOCK)\n"
        "try:\n"
        "    while True:\n"
        "        os.write(write_end, b'x' * 4096)\n"
        "except BlockingIOError:\n"
        "    pass\n"
        "fcntl.fcntl(write_end, fcntl.F_SETFL, flags)\n"
        "class Paused(type(sys.stdout)):\n"
        "    def isatty(self): return True\n"
        "sys.stdout = Paused(open(write_end, 'wb', closefd=False), encoding='utf-8', line_buffering=True)\n"
        + (
            "reopen = terminal_reopen.Reopener('Studio', 'http://127.0.0.1:9', '/studio', stdin=None)\n"
            "writer = threading.Thread(target=reopen.issue, daemon=True)\n"
            "writer.start()\n"
            "writer.join(1)\n"
            "os.write(2, b'stuck\\n' if writer.is_alive() else b'not stuck\\n')\n"
            "reopen.close()\n"
            "os.write(2, b'closed\\n')\n"
            if who == "server"
            else CHILD_WRITERS[who]
        ),
        encoding="utf-8",
    )
    keep = ("PATH", "HOME", "TMPDIR", "LANG", "SYSTEMROOT", "DEVROSTER_TEST_ACCOUNT_HOME", "DEVROSTER_HOME")
    environment = {name: value for name, value in os.environ.items() if name in keep}
    environment["PYTHONPATH"] = str(Path(session.__file__).resolve().parents[2])
    try:
        result = subprocess.run([sys.executable, str(child)], capture_output=True, text=True, encoding="utf-8", timeout=30, env=environment, check=False)
    except subprocess.TimeoutExpired:
        pytest.fail("the server did not end while a thread was stuck writing an address")
    assert "stuck\n" in result.stderr and "not stuck" not in result.stderr  # the writer really was blocked
    assert result.returncode == 0 and "closed" in result.stderr, result.stderr


@pytest.mark.skipif(os.name == "nt", reason="POSIX modes")
def test_an_unreadable_ticket_printed_before_prints_no_second_address():
    """A ticket that cannot be read now may be the one printed before: nothing new (D42 ③)."""
    stream = Tty()
    reopen = terminal_reopen.Reopener("Studio", BASE, "/studio", stdin=io.StringIO(), stream=stream)
    reopen.start()
    (first,) = addresses(stream)
    (ticket,) = printed_tickets()
    ticket.chmod(0)
    try:
        reopen.issue()
        assert len(addresses(stream)) == 1
    finally:
        ticket.chmod(0o600)
    assert session.redeem(key_of(first), 9)
    reopen.close()


def test_a_folder_that_cannot_be_checked_now_prints_no_key_from_memory(monkeypatch):
    stream = Tty()
    reopen = terminal_reopen.Reopener("Studio", BASE, "/studio", stdin=io.StringIO(), stream=stream)
    reopen.start()
    (first,) = addresses(stream)
    monkeypatch.setattr(session, "writable_dir", lambda: None)
    monkeypatch.setattr(session, "launch_dir", lambda create=True: None)  # the folder is there, but refused now
    reopen.issue()
    assert len(addresses(stream)) == 1
    monkeypatch.undo()
    assert session.redeem(key_of(first), 9)
    reopen.close()


def test_a_ticket_that_is_not_text_is_skipped_and_the_stop_still_ends():
    stream = Tty()
    reopen = terminal_reopen.Reopener("Studio", BASE, "/studio", stdin=io.StringIO(), stream=stream)
    reopen.start()
    (session.launch_dir() / ("f" * 64)).write_bytes(b"\xff\xfe not utf-8")
    reopen.issue()
    first, second = (key_of(address) for address in addresses(stream))
    assert not session.redeem(first, 9)
    reopen.close()  # no exception: the server goes on closing
    assert not session.redeem(second, 9)


def test_a_folder_whose_check_is_refused_prints_no_key_from_memory(monkeypatch):
    stream = Tty()
    reopen = terminal_reopen.Reopener("Studio", BASE, "/studio", stdin=io.StringIO(), stream=stream)
    reopen.start()
    (first,) = addresses(stream)
    monkeypatch.setattr(session, "writable_dir", lambda: None)
    monkeypatch.setattr(session, "launch_dir", lambda create=True: None)

    def refused(path, *args, **kwargs):
        raise PermissionError(13, "denied")

    monkeypatch.setattr(session.os, "lstat", refused)
    reopen.issue()
    assert len(addresses(stream)) == 1
    monkeypatch.undo()
    assert session.redeem(key_of(first), 9)
    reopen.close()


class PipeOut:
    """Standard output on a real descriptor (a pipe), as ``say`` sees a terminal."""

    def __init__(self, fd, encoding="utf-8"):
        self._fd, self.encoding = fd, encoding

    def fileno(self):
        return self._fd


@pytest.fixture
def own_writers(monkeypatch):
    """``say`` keeps one unbuffered writer per descriptor number: these tests start from none and
    close theirs, so a later pipe that gets the same number does not meet a writer from here."""
    writers = {}
    monkeypatch.setattr(terminal_reopen, "_raw_writers", writers)
    yield writers
    for writer in writers.values():
        writer.close()


def test_say_writes_the_line_straight_to_the_descriptor(own_writers):
    read_end, write_end = os.pipe()
    try:
        terminal_reopen.say("새 주소 ✓", PipeOut(write_end))
        terminal_reopen.say("둘째 줄", PipeOut(write_end))  # the same unbuffered writer again
        assert len(own_writers) == 1
        os.close(write_end)
        write_end = None
        received = b""
        while chunk := os.read(read_end, 1024):  # to the end: a missing line fails, not hangs
            received += chunk
        assert received.decode("utf-8") == "새 주소 ✓\n둘째 줄\n"
    finally:
        os.close(read_end)
        if write_end is not None:
            os.close(write_end)


@pytest.mark.skipif(os.name == "nt", reason="O_NONBLOCK and a closed pipe end behave this way on POSIX")
def test_say_gives_up_the_line_on_a_full_or_gone_terminal(own_writers):
    import fcntl

    read_end, write_end = os.pipe()
    try:
        fcntl.fcntl(write_end, fcntl.F_SETFL, fcntl.fcntl(write_end, fcntl.F_GETFL) | os.O_NONBLOCK)
        try:
            while True:
                os.write(write_end, b"x" * 4096)
        except BlockingIOError:
            pass
        terminal_reopen.say("가득 참", PipeOut(write_end))  # nothing written, nothing raised
        os.close(read_end)
        read_end = None
        terminal_reopen.say("닫힘", PipeOut(write_end))  # the reader went away: nothing raised
    finally:
        if read_end is not None:
            os.close(read_end)
        os.close(write_end)


def test_a_descriptor_that_is_not_a_terminal_is_not_in_the_foreground():
    read_end, write_end = os.pipe()
    try:
        assert terminal_reopen._foreground(read_end) is (os.name == "nt")
    finally:
        os.close(read_end)
        os.close(write_end)


@pytest.mark.skipif(os.name == "nt", reason="SIGTTIN is POSIX only")
def testbackground_reads_fail_instead_of_stopping_the_server():
    import signal

    if threading.current_thread() is not threading.main_thread():
        pytest.skip("signal handlers are set from the main thread only")
    before = signal.getsignal(signal.SIGTTIN)
    try:
        signal.signal(signal.SIGTTIN, signal.SIG_DFL)  # so the change itself is what is seen
        terminal_reopen.background_reads_fail()
        assert signal.getsignal(signal.SIGTTIN) == signal.SIG_IGN
    finally:
        signal.signal(signal.SIGTTIN, before)


class TtyIn(io.StringIO):
    def isatty(self):
        return True


def test_an_input_terminal_without_a_descriptor_takes_no_enter():
    reopen = terminal_reopen.Reopener("Studio", BASE, "/studio", stdin=TtyIn(), stream=Tty())
    assert not reopen.interactive()
    reopen._listen()  # no descriptor to read: returns at once
    reopen.close()


def test_a_ticket_that_is_not_json_is_skipped():
    stream = Tty()
    reopen = terminal_reopen.Reopener("Studio", BASE, "/studio", stdin=io.StringIO(), stream=stream)
    reopen.start()
    (session.launch_dir() / ("e" * 64)).write_text("12345", encoding="utf-8")
    (session.launch_dir() / ("d" * 64)).write_text("not json", encoding="utf-8")
    reopen.issue()
    first, second = (key_of(address) for address in addresses(stream))
    assert not session.redeem(first, 9)
    reopen.close()
    assert not session.redeem(second, 9)


# --- T-182 PR④c2: an opener file's address instead of the key (D53, D56, D57, D59) ---------------


def file_of(uri: str) -> Path:
    from urllib.parse import urlsplit
    from urllib.request import url2pathname

    return Path(url2pathname(urlsplit(uri).path))  # file:///C:/… on Windows


def test_a_terminal_gets_an_opener_file_that_carries_the_key_and_shows_none(keyboard):
    stream = Tty()
    reopen = terminal_reopen.Reopener("Studio", BASE, "/studio", stdin=keyboard, stream=stream)
    reopen.start()
    (uri,) = printed_files(stream)
    assert "#k=" not in stream.getvalue() and launch_text.BY_ADDRESS in stream.getvalue()
    file = file_of(uri)
    assert file.parent == session.launch_dir()
    if os.name == "posix":  # Windows has no such mode bits
        assert oct(file.stat().st_mode & 0o777) == "0o600"
    (address,) = addresses(stream)
    import html

    assert html.escape(address, quote=True) in file.read_text(encoding="utf-8")
    keyboard.type(b"\n")
    until(lambda: len(printed_files(stream)) == 2)
    assert not file.exists()  # the one printed before went with its ticket
    second = file_of(printed_files(stream)[1])
    assert session.redeem(key_of(addresses(stream)[1]), 9) and not second.exists()  # used: gone
    reopen.close()
    assert printed_tickets() == [] and opener_files_left() == []


def test_u_prints_the_key_address_and_still_one_key_per_listener(keyboard):
    stream = Tty()
    reopen = terminal_reopen.Reopener("Studio", BASE, "/studio", stdin=keyboard, stream=stream)
    reopen.start()
    keyboard.type(b" U \n")
    until(lambda: "#k=" in stream.getvalue())
    assert opener_files_left() == [] and len(printed_tickets()) == 1  # the file printed before is gone
    keyboard.type(b"\n")
    until(lambda: len(printed_files(stream)) == 2)
    by_address = re.findall(r"http://127\.0\.0\.1:9/launch\?\S+", stream.getvalue())[0]
    assert not session.redeem(key_of(by_address), 9)
    reopen.close()


@pytest.mark.parametrize("where", ["win32", "wsl"])
def test_windows_and_wsl_print_the_key_address(where, monkeypatch):
    """No isolation to hide the key from on Windows; a Windows browser cannot read the Linux file (D56)."""
    if where == "win32":
        monkeypatch.setattr(session, "_platform", lambda: "win32")
    else:
        monkeypatch.setattr(session, "_wsl", lambda: True)
    stream = Tty()
    reopen = terminal_reopen.Reopener("Studio", BASE, "/studio", stdin=io.StringIO(), stream=stream)
    reopen.start()
    assert printed_files(stream) == [] and opener_files_left() == [] and len(printed_tickets()) == 1
    assert session.redeem(key_of(addresses(stream)[0]), 9)
    assert launch_text.BY_ADDRESS not in stream.getvalue()
    reopen.close()


@pytest.mark.parametrize("failing", ["opener", "ticket"])
def test_no_file_written_means_no_address_and_nothing_left(failing, monkeypatch):
    """D57: no key address in place of the file; D59: a ticket appears only complete."""
    stream = Tty()
    reopen = terminal_reopen.Reopener("Studio", BASE, "/studio", stdin=io.StringIO(), stream=stream)
    write = session._private_file

    def refuse(path, text, *, staged=False, ready=None, first=None, hold=None):
        if (failing == "opener") is path.name.startswith("open-"):
            if failing == "ticket":  # the text is written, then giving it its name fails
                monkeypatch.setattr(session.os, "rename", lambda *a: (_ for _ in ()).throw(OSError(28, "full")))
            else:
                raise OSError(28, "full")
        return write(path, text, staged=staged, ready=ready, first=first, hold=hold)

    monkeypatch.setattr(session, "_private_file", refuse)
    reopen.start()
    monkeypatch.undo()
    assert "#k=" not in stream.getvalue() and printed_files(stream) == [] and launch_text.BUSY in stream.getvalue()
    assert [path.name for path in session.launch_dir().iterdir() if not path.name.startswith(("printed", "."))] == []
    reopen.close()


def test_each_printed_pair_goes_at_its_expiry_with_one_cleaner(monkeypatch):
    monkeypatch.setattr(session, "TICKET_SECONDS", 0)
    stream = Tty()
    reopen = terminal_reopen.Reopener("Studio", BASE, "/studio", stdin=io.StringIO(), stream=stream)
    before = set(threading.enumerate())
    reopen.start()
    reopen.issue()
    reopen.issue()
    cleaners = [thread for thread in threading.enumerate() if thread not in before and thread.name == "devroster-reopen-clean"]
    assert cleaners == [reopen._cleaner]
    until(lambda: printed_tickets() == [] and opener_files_left() == [], seconds=5)
    reopen.close()
    until(lambda: not cleaners[0].is_alive())


def test_an_opener_file_left_after_its_ticket_went_is_removed_at_stop():
    stream = Tty()
    reopen = terminal_reopen.Reopener("Studio", BASE, "/studio", stdin=io.StringIO(), stream=stream)
    reopen.start()
    (ticket,) = printed_tickets()
    ticket.unlink()  # used, while removing its opener file failed
    assert len(opener_files_left()) == 1
    reopen.close()
    assert opener_files_left() == []


def test_a_start_removes_what_a_server_stopped_by_force_left_and_keeps_the_rest():
    root = session.launch_dir()
    old, fresh = root / ("a" * 64), root / ("b" * 64)
    for path in (old, fresh, root / f"open-{'a' * 64}.html", root / f"tmp-{'c' * 32}"):
        path.write_text("{}", encoding="utf-8")
    past = time.time() - session.TICKET_SECONDS - 60
    for path in (old, root / f"open-{'a' * 64}.html", root / f"tmp-{'c' * 32}"):
        os.utime(path, (past, past))
    reopen = terminal_reopen.Reopener("Studio", BASE, "/studio", stdin=io.StringIO(), stream=io.StringIO())
    reopen.start()
    names = {path.name for path in root.iterdir()}
    assert fresh.name in names and old.name not in names and f"tmp-{'c' * 32}" not in names
    reopen.close()


def test_the_file_address_of_a_folder_with_spaces_opens_that_file(tmp_path, monkeypatch):
    place = tmp_path / "Application Support" / "DevRosterLaunch"
    place.parent.mkdir()
    monkeypatch.setattr(session, "LAUNCH_ROOT", place)
    stream = Tty()
    reopen = terminal_reopen.Reopener("Studio", BASE, "/studio", stdin=io.StringIO(), stream=stream)
    reopen.start()
    (uri,) = printed_files(stream)
    assert "%20" in uri and " " not in uri and file_of(uri).parent == place and file_of(uri).is_file()
    reopen.close()


def test_a_printed_opener_file_opens_the_screen_in_a_real_browser(tmp_path, monkeypatch):
    """The browser gets only the file's address (as from a terminal click), follows it to the start
    page, uses the key there and reaches the data (D53). Opt in like the other browser tests."""
    import platform
    import shutil
    import subprocess

    from conftest import browser_timeout
    from test_web_session import Served

    from agent_dev.ui.studio_server import make_server

    module = os.environ.get("AGENT_DEV_TEST_PLAYWRIGHT_MODULE")
    executable = os.environ.get("AGENT_DEV_TEST_BROWSER_EXECUTABLE")
    if not shutil.which("node") or not module or not executable:
        pytest.skip("Opt in with an installed Playwright module and browser executable; no auto install.")
    if not Path(module).exists() or not Path(executable).is_file():
        pytest.skip("Configured optional browser or Playwright module is unavailable.")
    if os.name == "nt" or "microsoft" in platform.uname().release.lower():
        pytest.skip("Windows and WSL print the address, not an opener file (D56).")
    monkeypatch.setenv("DEVROSTER_HOME", str(tmp_path / "home"))
    server = Served(make_server(tmp_path / "one", 0))
    try:
        uri, name = session.printed_file(server.base, "/studio")
        assert uri.startswith("file://") and name
        environment = {
            key: value for key, value in os.environ.items()
            if key in {"PATH", "HOME", "TMPDIR", "LANG", "NODE_OPTIONS"} or key.startswith("DEVROSTER_TEST_BROWSER_SLOT")
        }  # no DEVROSTER_TEST_SESSION: the browser earns its cookie and tab key
        result = subprocess.run(
            ["node", str(Path(__file__).with_name("opener_file_browser.cjs")), uri, server.base + "/studio",
             "/api/studio/bootstrap", module, executable],
            check=False, capture_output=True, text=True, encoding="utf-8", errors="replace",
            timeout=browser_timeout(60), env=environment,
        )  # fmt: skip
        assert result.returncode == 0, result.stdout + result.stderr
        assert not (session.launch_dir() / name).exists() and opener_files_left() == []  # used, file gone
    finally:
        server.close()


@pytest.mark.parametrize("case", ["posix", "win32", "wsl", "hold", "unsafe folder"])
def test_output_that_is_no_terminal_gets_no_key_of_any_kind(case, monkeypatch):
    """D41: a file, a pipe or a log could be read later by an isolated command."""
    if case == "win32":
        monkeypatch.setattr(session, "_platform", lambda: "win32")
    elif case == "wsl":
        monkeypatch.setattr(session, "_wsl", lambda: True)
    elif case == "hold":
        monkeypatch.setattr(session, "writable_dir", lambda: None)
    elif case == "unsafe folder":
        monkeypatch.setattr(session, "launch_dir", lambda create=True: None)
        monkeypatch.setattr(session, "writable_dir", lambda: None)
    stream = io.StringIO()  # a file or a pipe
    before = set(session._keys)  # keys another test of this worker left for port 9 are not this one's
    reopen = terminal_reopen.Reopener("Studio", BASE, "/studio", stdin=io.StringIO(), stream=stream)
    reopen.start()
    reopen.issue()
    out = stream.getvalue()
    assert "#k=" not in out and "file://" not in out and launch_text.NOT_TERMINAL in out
    assert 9 not in session._printed and not any(session._keys[key][0] == 9 for key in set(session._keys) - before)
    monkeypatch.undo()
    assert printed_tickets() == [] and opener_files_left() == []
    reopen.close()


def test_a_hold_that_ends_while_printing_still_gives_no_ticket(monkeypatch):
    """The folder held back when the address is made: a key in memory, never a ticket printed
    as an address (which a terminal might pass on a command line)."""
    usable, calls = session.writable_dir, []

    def first_held():
        calls.append(1)
        return None if len(calls) == 1 else usable()

    monkeypatch.setattr(session, "writable_dir", first_held)
    text, name = session.printed_file(BASE, "/studio")
    assert text and "#k=" in text and name == "" and printed_tickets() == []
    session.forget_printed(9)


def test_an_opener_file_whose_writing_fails_late_is_not_left(monkeypatch):
    real_open, broken = os.fdopen, []

    class Breaks(io.StringIO):
        def close(self):
            if not self.closed:
                broken.append(self.getvalue())
                super().close()
                raise OSError(28, "full")  # the text was written; closing (flushing) it fails

    def failing(descriptor, mode="r", *args, **kwargs):
        if mode != "w" or broken:  # the lock file and anything after the first private file
            return real_open(descriptor, mode, *args, **kwargs)
        os.close(descriptor)
        return Breaks()

    monkeypatch.setattr(session.os, "fdopen", failing)
    text, name = session.printed_file(BASE, "/studio")
    monkeypatch.setattr(session.os, "fdopen", real_open)
    assert len(broken) == 1 and 'http-equiv="refresh"' in broken[0]  # it was the opener file that failed
    assert text is None and printed_tickets() == [] and opener_files_left() == []
    assert len(name) == 64  # handed to the cleaner in case the file had stayed


def test_an_opener_file_that_cannot_be_removed_after_a_failure_is_removed_later(monkeypatch):
    monkeypatch.setattr(session, "RETRY_SECONDS", 0.1)
    rename = session.os.rename
    unlink, held = Path.unlink, threading.Event()

    def refusing(path, missing_ok=False):
        if path.name.startswith("open-") and not held.is_set():
            raise PermissionError(13, "denied")
        return unlink(path, missing_ok=missing_ok)

    monkeypatch.setattr(session.os, "rename", lambda *a: (_ for _ in ()).throw(OSError(28, "full")))
    monkeypatch.setattr(Path, "unlink", refusing)  # its opener file stays for now
    stream = Tty()
    reopen = terminal_reopen.Reopener("Studio", BASE, "/studio", stdin=io.StringIO(), stream=stream)
    reopen.start()
    assert launch_text.BUSY in stream.getvalue() and printed_tickets() == [] and len(opener_files_left()) == 1
    assert list(reopen._issued)  # the cleaner keeps it
    monkeypatch.setattr(session.os, "rename", rename)
    held.set()
    until(lambda: opener_files_left() == [], seconds=5)  # the cleaner had it
    reopen.close()


def test_a_folder_refused_for_a_while_keeps_the_pair_until_removed(monkeypatch):
    """A folder that cannot be reached for a while (removal refused, and it cannot even tell the
    files are there) is not a removal: once reachable again, the pair goes."""
    monkeypatch.setattr(session, "TICKET_SECONDS", 0)
    monkeypatch.setattr(session, "RETRY_SECONDS", 0.1)
    unlink, lexists, refused, held = Path.unlink, os.path.lexists, [], threading.Event()
    root = session.launch_dir()

    def refusing(path, missing_ok=False):
        if Path(path).parent == root and not held.is_set():
            refused.append(path)
            raise PermissionError(13, "denied")
        return unlink(path, missing_ok=missing_ok)

    def hidden(path):
        return False if Path(path).parent == root and not held.is_set() else lexists(path)

    reopen = terminal_reopen.Reopener("Studio", BASE, "/studio", stdin=io.StringIO(), stream=Tty())
    reopen.start()
    monkeypatch.setattr(Path, "unlink", refusing)
    monkeypatch.setattr(session.os.path, "lexists", hidden)
    until(lambda: len(refused) >= 4, seconds=5)  # two tries of the pair
    assert len(printed_tickets()) == 1 and len(opener_files_left()) == 1
    held.set()
    until(lambda: printed_tickets() == [] and opener_files_left() == [], seconds=5)
    reopen.close()
