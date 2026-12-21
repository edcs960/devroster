"""One-time launch keys of the local screens (T-182 PR①a: D9, D14, D15, D21, D27, D35, D41, D42).

conftest.py gives every test a temporary account home (``DEVROSTER_TEST_ACCOUNT_HOME``), so the
launch-key folder here is never the developer's real one.
"""

import html
import io
import json
import os
import re
import stat
import sys
import threading
import time
import types
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

import pytest
from launch_client import has_key, key_of, redeem
from test_web_session import Served

from agent_dev import app
from agent_dev.core import user_places
from agent_dev.ui import launch_text, session

posix_only = pytest.mark.skipif(os.name == "nt", reason="POSIX modes and owners")


class Tty(io.StringIO):
    def isatty(self):
        return True


@pytest.fixture
def served(tmp_path, monkeypatch):
    from agent_dev.ui.studio_server import make_server

    monkeypatch.setattr(session, "_wsl", lambda: False)
    server = Served(make_server(tmp_path / "project", 0))
    yield server
    server.close()


def folder() -> Path:
    root = session.launch_dir()
    assert root is not None
    return root


def tickets():
    return sorted(path for path in folder().iterdir() if re.fullmatch(r"[0-9a-f]{64}", path.name))


def openers():
    return sorted(folder().glob("open-*.html"))


def forwarded(address: str) -> str:
    """Where a printed opener file's address (T-182 ④c3) sends the browser; any other address as is."""
    if not address.startswith("file:"):
        return address
    from urllib.parse import urlsplit
    from urllib.request import url2pathname

    text = Path(url2pathname(urlsplit(address).path)).read_text(encoding="utf-8")
    address = html.unescape(re.search(r'content="0;url=([^"]+)"', text).group(1))
    assert "#k=" in address
    return address


def use(served, address: str) -> int:
    """What the start page does with ``address``: its POST, whose status says whether the key worked."""
    address = forwarded(address)
    assert address.startswith(served.base + "/launch?")
    return redeem(address)[0]


# --- the folder (D14, D27) ------------------------------------------------------------


def test_the_folder_belongs_to_the_account_not_to_home_or_the_management_folder(tmp_path, monkeypatch):
    account = Path(os.environ[user_places.TEST_HOME])
    expected = account / ("Library/Application Support/DevRosterLaunch" if sys.platform == "darwin" else ".local/share/devroster-launch")
    if os.name == "nt":
        expected = account / "AppData" / "Roaming" / "DevRosterLaunch"
    monkeypatch.setenv("HOME", str(tmp_path / "other-home"))
    monkeypatch.setenv("DEVROSTER_HOME", str(tmp_path / "other-management"))
    assert session.launch_dir() == expected
    if os.name != "nt":
        assert stat.S_IMODE(expected.stat().st_mode) == 0o700


@pytest.mark.parametrize("system", ["darwin", "linux", "win32"])
def test_the_folder_is_outside_the_default_management_folder(system, tmp_path, monkeypatch):
    """The real places (storage_locations.default_app_home): moving the management folder never
    copies a key from here."""
    monkeypatch.setattr(user_places, "ACCOUNT_HOME", tmp_path)
    appdata = tmp_path / "AppData" / "Roaming"
    managed = {"darwin": tmp_path / "Library" / "Application Support" / "DevRoster",
               "linux": tmp_path / ".local" / "share" / "devroster", "win32": appdata / "DevRoster"}[system]  # fmt: skip
    root = user_places.launch_root({"APPDATA": str(appdata)}, system)
    assert root.parent == managed.parent and root != managed
    assert not root.is_relative_to(managed) and not managed.is_relative_to(root)


def test_a_management_folder_that_holds_the_launch_folder_stops_keys(monkeypatch):
    monkeypatch.setenv("DEVROSTER_HOME", os.environ[user_places.TEST_HOME])
    assert session.launch_dir() is None
    assert session.ticket(9, 1) is None


@posix_only
@pytest.mark.parametrize("damage", ["link", "mode", "file"])
def test_a_folder_that_is_not_as_made_is_not_used(damage, tmp_path):
    root = user_places.launch_root()
    root.parent.mkdir(parents=True, exist_ok=True)
    if damage == "link":
        (tmp_path / "elsewhere").mkdir(mode=0o700)
        root.symlink_to(tmp_path / "elsewhere")
    elif damage == "mode":
        root.mkdir(mode=0o755)
        root.chmod(0o755)
    else:
        root.write_text("", encoding="utf-8")
    assert session.launch_dir() is None
    assert session.ticket(9, 1) is None
    opened = []
    assert session.open_in_browser("http://127.0.0.1:9", "/", opener=lambda target: opened.append(target) or True) is False
    assert opened == []  # The key is never handed over on a command line (D35).
    assert not (tmp_path / "elsewhere").exists() or list((tmp_path / "elsewhere").iterdir()) == []


def test_windows_refuses_a_link_or_junction_on_the_way(tmp_path):
    def lstat_with(marked):
        def fake(path):
            return types.SimpleNamespace(st_file_attributes=0x400 if Path(path) == marked else 0x10)

        return fake

    root = tmp_path / "AppData" / "Roaming" / "DevRosterLaunch"
    assert user_places.reparse_free(root, lstat_with(None))
    assert not user_places.reparse_free(root, lstat_with(tmp_path / "AppData"))
    assert not user_places.reparse_free(root, lstat_with(root))


# --- keys: expiry, listener, batches (D9, D15, D42) -----------------------------------


def test_a_key_expires_after_ten_minutes_and_purge_forgets_it():
    now = time.time()
    key = session.mint(9, now=now)
    assert not session.redeem(key, 9, now=now + session.TICKET_SECONDS + 1)
    late = session.mint(9, now=now - session.TICKET_SECONDS - 1)
    session.purge(now)
    assert not session.pending(late)


def test_a_key_works_only_at_its_listener():
    key = session.mint(9)
    assert not session.redeem(key, 10)
    assert session.redeem(key, 9)
    assert not session.redeem(key, 9)


def test_a_ticket_is_bound_to_its_listener_and_process():
    key = session.ticket(9, 4242)
    [file] = tickets()
    record = json.loads(file.read_text(encoding="utf-8"))
    assert key not in file.name and key not in file.read_text(encoding="utf-8")
    assert record["port"] == 9 and record["pid"] == 4242
    if os.name != "nt":
        assert stat.S_IMODE(file.stat().st_mode) == 0o600
    assert not session.redeem(key, 10, pid=4242)
    assert not session.redeem(key, 9, pid=4243)
    assert file.exists()  # Refused, not used up.
    assert session.redeem(key, 9, pid=4242)
    assert not file.exists() and not session.redeem(key, 9, pid=4242)


def test_an_old_ticket_or_a_damaged_one_is_refused():
    key = session.ticket(9, os.getpid())
    [file] = tickets()
    file.write_text(str(time.time() + 600), encoding="utf-8")  # the format before T-182
    assert not session.redeem(key, 9)
    file.write_text("{not json", encoding="utf-8")
    assert not session.redeem(key, 9)


def test_an_expired_ticket_is_refused():
    key = session.ticket(9, os.getpid(), now=time.time() - session.TICKET_SECONDS - 1)
    assert not session.redeem(key, 9)
    assert tickets() == []


def test_using_one_key_of_a_start_withdraws_the_others():
    batch = session.new_batch()
    memory = session.mint(9, batch=batch)
    paper = session.ticket(9, os.getpid(), batch=batch)
    other = session.mint(9)
    assert session.redeem(paper, 9)
    assert not session.redeem(memory, 9) and tickets() == []
    assert session.redeem(other, 9)  # Another start's key is not touched.


def test_only_the_last_printed_key_of_a_listener_works(served, monkeypatch):
    monkeypatch.setattr(sys, "stdout", Tty())
    first = session.printed_address(served.base, "/setup")
    second = session.printed_address(served.base, "/setup")
    assert use(served, first) == 403 and use(served, second) == 200


def test_purge_removes_only_old_key_files_and_keeps_running_app_records():
    session.ticket(9, 1)
    root = folder()
    [fresh] = tickets()
    old = root / f"open-{'a' * 64}.html"
    record = root / "instance-0123456789abcdef.json"
    for path in (old, record):
        path.write_text("x", encoding="utf-8")
    past = time.time() - session.TICKET_SECONDS - 5
    for path in (old, record):
        os.utime(path, (past, past))
    session.purge()
    assert not old.exists() and fresh.exists() and record.exists()


# --- opening a browser (D35) ----------------------------------------------------------


def test_the_browser_is_given_a_private_file_not_the_key(monkeypatch):
    monkeypatch.setattr(session, "_wsl", lambda: False)
    monkeypatch.setattr(session, "OPENER_SECONDS", 0.3)
    opened = []
    assert session.open_in_browser("http://127.0.0.1:9", "/agent", opener=lambda target: opened.append(target) or True)
    [target] = opened
    [file] = openers()
    assert file.as_uri() == target
    text = file.read_text(encoding="utf-8")
    key = key_of(html.unescape(text))
    assert key not in target
    if os.name != "nt":
        assert stat.S_IMODE(file.stat().st_mode) == 0o600
    deadline = time.time() + 5
    while file.exists() and time.time() < deadline:
        time.sleep(0.05)
    assert not file.exists() and not session.redeem(key, 9)
    assert opened == [target]


def test_using_the_key_removes_the_file_that_carried_it(served):
    opened = []
    session.open_in_browser(served.base, "/setup", opener=lambda target: opened.append(target) or True)
    [file] = openers()
    address = html.unescape(re.search(r'url=([^"]+)"', file.read_text(encoding="utf-8")).group(1))
    # D36 ①: opening the start page uses nothing, so the file stays until the key is used.
    assert served.get(address[len(served.base) :].partition("#")[0])[0] == 200 and file.exists()
    assert use(served, address) == 200
    assert not file.exists()
    time.sleep(0.3)
    assert len(opened) == 1


@pytest.mark.parametrize("system", ["linux", "darwin-argv", "darwin-stdin", "win32"])
def test_nobody_came_the_address_goes_only_where_no_command_line_shows_it(system, monkeypatch):
    monkeypatch.setattr(session, "_wsl", lambda: False)
    monkeypatch.setattr(session, "FALLBACK_SECONDS", 0.2)
    monkeypatch.setattr(session, "_platform", lambda: system.split("-")[0])
    monkeypatch.setattr(session, "STDIN_BROWSER", system == "darwin-stdin")
    opened, printed = [], []
    browser = lambda target: opened.append(target) or True
    if system == "darwin-stdin":  # the default opener (osascript reads the address on stdin)
        monkeypatch.setattr(session, "default_opener", lambda: browser)
        given = None
    else:  # an opener given the address as an argument (BROWSER, xdg-open)
        given = browser
    assert session.open_in_browser("http://127.0.0.1:9", "/", opener=given, wait=True, printer=lambda *a: printed.append(a))
    assert opened[0].startswith("file:")
    if system in ("darwin-stdin", "win32"):
        assert len(opened) == 2 and has_key(opened[1]) and printed == []
    else:
        assert len(opened) == 1 and len(printed) == 1  # a new key is printed (or how to get one)
    assert not any(has_key(target) for target in opened[:1])


def test_wsl_hands_no_address_to_an_opener(monkeypatch):
    monkeypatch.setattr(session, "_wsl", lambda: True)
    opened = []
    assert session.open_in_browser("http://127.0.0.1:9", "/", opener=lambda target: opened.append(target) or True) is False
    assert opened == [] and openers() == []


def test_a_missing_browser_does_not_stop_the_app(monkeypatch):
    monkeypatch.setattr(session, "OPENER_SECONDS", 0.05)

    def broken(_target):
        raise RuntimeError("no browser")

    assert session.open_in_browser("http://127.0.0.1:9", "/", opener=broken) is False


# --- what is printed (D41, D42) -------------------------------------------------------


@pytest.mark.parametrize("terminal", [True, False])
@pytest.mark.parametrize("outcome", ["opened", "failed"])
def test_the_app_prints_a_key_only_to_a_terminal_and_only_when_needed(served, monkeypatch, capsys, terminal, outcome):
    monkeypatch.setattr(session, "_platform", lambda: "linux")  # opener files (D56: Windows prints the address)
    stream = Tty() if terminal else io.StringIO()
    monkeypatch.setattr(sys, "stdout", stream)
    def asked(*args, requested=None, **kwargs):
        if outcome == "opened":
            requested()
        return outcome == "opened"

    monkeypatch.setattr(session, "open_in_browser", asked)
    app.open_page(served.base, "/setup")
    out = stream.getvalue()
    assert (launch_text.REQUESTED if outcome == "opened" else launch_text.NOT_REQUESTED) in out
    assert (launch_text.APP_AGAIN in out) is (outcome == "opened")
    if outcome == "opened" or not terminal:
        assert not has_key(out)
    else:
        printed = re.search(r"(file:\S+)", out.split(launch_text.NOT_REQUESTED)[1]).group(1)
        assert not has_key(out) and use(served, printed) == 200
    if not terminal and outcome == "failed":
        assert launch_text.NOT_TERMINAL in out and launch_text.APP_BY_HAND in out


@pytest.mark.parametrize("terminal", [True, False])
def test_a_second_start_without_a_browser_prints_a_key_only_to_a_terminal(served, monkeypatch, terminal):
    monkeypatch.setattr(session, "_platform", lambda: "linux")  # opener files (D56: Windows prints the address)
    stream = Tty() if terminal else io.StringIO()
    monkeypatch.setattr(sys, "stdout", stream)
    monkeypatch.setattr(app, "find_instance", lambda: ((served.base, os.getpid()), False))
    app.main(["--no-browser"])
    out = stream.getvalue()
    assert launch_text.NO_BROWSER in out
    if terminal:
        address = re.search(r"직접 열기\(Cmd/Ctrl\+클릭으로, 한 번만, 10분 안에\): (file:\S+)", out).group(1)
        assert not has_key(out) and launch_text.APP_BY_ADDRESS in out  # an opener file's address (④c3)
        address = forwarded(address)
        assert use(served, address) == 200 and use(served, address) == 403
        assert openers() == []
    else:
        assert not has_key(out) and launch_text.NOT_TERMINAL in out and launch_text.APP_BY_HAND in out


@pytest.mark.parametrize("host", ["win32", "wsl"])
def test_a_second_start_on_windows_or_wsl_prints_the_address_and_no_file(served, monkeypatch, host):
    """D56: no opener file for a terminal there; the key address, only to a terminal."""
    monkeypatch.setattr(session, "_platform", lambda: "win32" if host == "win32" else "linux")
    monkeypatch.setattr(session, "_wsl", lambda: host == "wsl")
    stream = Tty()
    monkeypatch.setattr(sys, "stdout", stream)
    monkeypatch.setattr(app, "find_instance", lambda: ((served.base, os.getpid()), False))
    app.main(["--no-browser"])
    out = stream.getvalue()
    address = re.search(r"직접 열기\(Cmd/Ctrl\+클릭으로, 한 번만, 10분 안에\): (\S+)", out).group(1)
    assert address.startswith(served.base + "/launch?") and openers() == [] and launch_text.APP_BY_ADDRESS not in out
    app.main(["--no-browser"])  # once more: the first stops working
    second = re.findall(r"직접 열기\(Cmd/Ctrl\+클릭으로, 한 번만, 10분 안에\): (\S+)", stream.getvalue())[1]
    assert openers() == [] and use(served, address) == 403 and use(served, second) == 200


def test_a_second_start_without_a_browser_twice_leaves_only_the_last_key(served, monkeypatch):
    monkeypatch.setattr(session, "_platform", lambda: "linux")  # opener files replaced (D56: not on Windows)
    stream = Tty()
    monkeypatch.setattr(sys, "stdout", stream)
    monkeypatch.setattr(app, "find_instance", lambda: ((served.base, os.getpid()), False))
    app.main(["--no-browser"])
    (first,) = re.findall(r"직접 열기\(Cmd/Ctrl\+클릭으로, 한 번만, 10분 안에\): (\S+)", stream.getvalue())
    first = forwarded(first)
    app.main(["--no-browser"])
    _, second = re.findall(r"직접 열기\(Cmd/Ctrl\+클릭으로, 한 번만, 10분 안에\): (\S+)", stream.getvalue())
    assert len(openers()) == 1  # the first file went with its ticket
    assert use(served, first) == 403 and use(served, second) == 200


def test_a_second_start_opens_the_browser_without_printing_a_key(served, monkeypatch):
    stream = Tty()
    monkeypatch.setattr(sys, "stdout", stream)
    monkeypatch.setattr(app, "find_instance", lambda: ((served.base, os.getpid()), False))

    def browser(target):
        """A browser that reads the private file and follows it, as the real one does."""
        [file] = openers()
        assert file.as_uri() == target
        address = html.unescape(re.search(r'url=([^"]+)"', file.read_text(encoding="utf-8")).group(1))
        assert use(served, address) == 200
        return True

    monkeypatch.setattr(session, "default_opener", lambda: browser)
    started = time.monotonic()
    app.main([])
    assert time.monotonic() - started < session.FALLBACK_SECONDS
    out = stream.getvalue()
    assert not has_key(out) and launch_text.REQUESTED in out
    assert openers() == [] and tickets() == []


def test_a_second_start_that_cannot_keep_keys_says_what_to_do(served, monkeypatch, capsys):
    monkeypatch.setattr(app, "find_instance", lambda: ((served.base, os.getpid()), False))
    monkeypatch.setattr(session, "launch_dir", lambda create=True: None)
    app.main(["--no-browser"])
    out = capsys.readouterr().out
    assert launch_text.NO_KEYS in out and not has_key(out)


@pytest.mark.parametrize("module", ["studio_server", "setup_server", "dashboard"])
@pytest.mark.parametrize("terminal", [True, False])
@pytest.mark.parametrize("host", ["files", "win32", "wsl"])
def test_a_server_started_on_its_own_prints_a_key_only_to_a_terminal(module, terminal, host, tmp_path, monkeypatch):
    import importlib

    monkeypatch.setattr(session, "_platform", lambda: "win32" if host == "win32" else "linux")
    monkeypatch.setattr(session, "_wsl", lambda: host == "wsl")

    target = importlib.import_module(f"agent_dev.ui.{module}")
    stream = Tty() if terminal else io.StringIO()
    monkeypatch.setattr(sys, "stdout", stream)
    started = {}

    class Fake:
        server_port = 9
        server_address = ("127.0.0.1", 9)
        studio = types.SimpleNamespace(close=lambda: None)

        def serve_forever(self):
            started["out"] = stream.getvalue()
            raise KeyboardInterrupt

        def server_close(self):
            pass

    monkeypatch.setattr(target, "make_server", lambda *a, **k: Fake())
    target.serve(tmp_path, 9)
    out = started["out"]
    # macOS·Linux: an opener file's address, which carries no key (D53); Windows·WSL: the address (D56)
    assert has_key(out) is (terminal and host != "files")
    assert ("file://" in out) is (terminal and host == "files")
    if not terminal:
        assert launch_text.NOT_TERMINAL in out and launch_text.SERVER_AGAIN in out
        assert launch_text.REQUESTED not in out
    else:  # pytest's standard input is no terminal: no Enter, restart instead (D41 ②)
        assert launch_text.RESTART_AGAIN in out and launch_text.ENTER_AGAIN not in out
    assert not [path for path in folder().iterdir() if re.fullmatch(r"[0-9a-f]{64}|open-.+", path.name)]  # withdrawn at stop


# --- the running app (D21) ------------------------------------------------------------


class _Liar(BaseHTTPRequestHandler):
    def do_GET(self):
        body = json.dumps({"can_quit": True, "proof": "0" * 64}).encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):
        pass


@pytest.fixture
def liar():
    server = HTTPServer(("127.0.0.1", 0), _Liar)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    yield server.server_address[1]
    server.shutdown()
    server.server_close()


def write_record(port, pid, secret="s" * 43):
    app.instance_path(folder()).write_text(json.dumps({"port": port, "pid": pid, "secret": secret}), encoding="utf-8")


def test_a_second_start_finds_the_app_that_proves_its_record(served):
    secret = app.record_instance(served.port)
    served.instance.studio.instance_secret = secret
    assert app.running_instance() == (served.base, os.getpid())
    assert app.running_instance() == (served.base, os.getpid())  # asked again: the same one
    if os.name != "nt":
        assert stat.S_IMODE(app.instance_path(folder()).stat().st_mode) == 0o600


def test_a_listener_that_only_answers_is_not_trusted(liar):
    write_record(liar, os.getpid())  # a live process, a port that answers, no proof
    assert app.running_instance() is None
    assert app.instance_path(folder()).exists()  # its process lives: the record stays


def test_without_a_record_nothing_is_trusted_not_even_the_default_port():
    assert app.running_instance() is None


def test_a_half_written_or_foreign_record_is_ignored(served):
    app.instance_path(folder()).write_text('{"port": ', encoding="utf-8")
    assert app.running_instance() is None
    write_record(served.port, os.getpid(), secret="short")
    assert app.running_instance() is None


def test_a_dead_apps_record_is_removed_only_if_unchanged(liar, monkeypatch):
    write_record(liar, 999999)
    newer = {"port": liar, "pid": 999998, "secret": "n" * 43}

    def meanwhile(pid):  # another app writes its record between the check and the removal
        app.instance_path(folder()).write_text(json.dumps(newer), encoding="utf-8")
        return False

    monkeypatch.setattr(app, "is_process_alive", meanwhile)
    assert app.running_instance() is None
    assert json.loads(app.instance_path(folder()).read_text(encoding="utf-8")) == newer
    monkeypatch.setattr(app, "is_process_alive", lambda pid: False)
    assert app.running_instance() is None
    assert not app.instance_path(folder()).exists()


def test_an_app_that_ends_removes_only_its_own_record(served):
    mine = app.record_instance(served.port)
    write_record(served.port, os.getpid(), secret="o" * 43)  # another start took the place since
    app.clear_instance(mine)
    assert app.instance_path(folder()).exists()
    app.clear_instance("o" * 43)
    assert not app.instance_path(folder()).exists()


def test_an_app_running_for_more_than_ten_minutes_is_still_found(served):
    served.instance.studio.instance_secret = app.record_instance(served.port)
    session.purge(time.time() + 3 * session.TICKET_SECONDS)
    assert app.running_instance() == (served.base, os.getpid())


def test_moving_the_management_folder_leaves_launch_files_behind(served, tmp_path, monkeypatch):
    served.instance.studio.instance_secret = app.record_instance(served.port)
    session.ticket(served.port, os.getpid())
    session.open_in_browser(served.base, "/", opener=lambda target: True)
    before = sorted(path.name for path in folder().iterdir())
    monkeypatch.setenv("DEVROSTER_HOME", str(tmp_path / "moved"))
    assert sorted(path.name for path in folder().iterdir()) == before
    assert not (tmp_path / "moved").exists() or not list((tmp_path / "moved").rglob("open-*.html"))


# --- isolation hides the folder (D14) -------------------------------------------------


def test_every_isolation_hides_the_launch_folder_whatever_home_it_was_given(tmp_path, monkeypatch):
    from agent_dev.adapters import gate_sandbox

    monkeypatch.setenv("DEVROSTER_HOME", str(tmp_path / "isolating-process"))
    key = session.ticket(9, 1)
    assert key
    spec = gate_sandbox.spec_for({}, bindings={}, home=tmp_path / "fake-home", management=tmp_path / "isolating-process",
                                 default_home=tmp_path / "default", user_tmp="")  # fmt: skip
    root = os.path.realpath(user_places.launch_root())
    assert any(os.path.realpath(path) == root for path in spec.protected_read)
    if sys.platform == "darwin":
        profile, params = gate_sandbox.darwin_profile(spec)
        assert root in profile or root in json.dumps(params)


# --- review round 1 -------------------------------------------------------------------


def test_the_default_opener_is_the_controller_that_was_checked(monkeypatch):
    """Not ``webbrowser.open``, which would try the next registered browser (a console one that
    takes the address as an argument) when osascript fails."""
    controller = types.SimpleNamespace(open=lambda url: True)
    monkeypatch.setattr(session, "_platform", lambda: "darwin")
    monkeypatch.setattr(session, "STDIN_BROWSER", True)
    monkeypatch.setattr(session.webbrowser, "get", lambda *a: controller)
    assert session.default_opener() == controller.open
    monkeypatch.setattr(session, "STDIN_BROWSER", False)
    assert session.default_opener() == session.webbrowser.open


def test_two_processes_making_the_folder_at_once_both_use_it(monkeypatch):
    real = os.mkdir

    def racing(path, mode=0o777):
        real(path, mode)
        raise FileExistsError(path)

    monkeypatch.setattr(session.os, "mkdir", racing)
    assert session.launch_dir() is not None


def test_printing_at_the_same_moment_leaves_one_printed_key(monkeypatch):
    keys = []
    threads = [threading.Thread(target=lambda: keys.append(session.ticket(9, 4242, printed=True))) for _ in range(8)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert len(tickets()) == 1
    assert sum(session.redeem(key, 9, pid=4242) for key in keys) == 1


def test_a_printed_ticket_withdraws_the_printed_memory_key_of_the_listener():
    memory = session.mint(9, printed=True)
    session.ticket(9, os.getpid(), printed=True)
    assert not session.redeem(memory, 9)


@pytest.mark.parametrize("wsl", [True, False])
def test_a_second_start_that_could_not_ask_leaves_no_ticket(wsl, monkeypatch):
    monkeypatch.setattr(session, "_wsl", lambda: wsl)
    monkeypatch.setattr(session, "_platform", lambda: "linux")
    assert session.open_in_browser("http://127.0.0.1:9", "/", pid=4242, opener=lambda target: False) is False
    assert tickets() == [] and openers() == []


def test_a_second_start_says_it_asked_before_it_prints_a_key_and_leaves_no_file(served, monkeypatch):
    stream = Tty()
    monkeypatch.setattr(sys, "stdout", stream)
    monkeypatch.setattr(session, "FALLBACK_SECONDS", 0.2)
    monkeypatch.setattr(session, "_platform", lambda: "linux")
    monkeypatch.setattr(session, "default_opener", lambda: lambda target: True)  # a browser that never comes
    app.open_page(served.base, "/setup", os.getpid())
    out = stream.getvalue()
    assert out.index(launch_text.REQUESTED) < out.index("직접 열기")
    assert out.count(launch_text.APP_AGAIN) == 1 and not has_key(out)  # an opener file's address (④c3)
    printed = re.search(r"직접 열기\(Cmd/Ctrl\+클릭으로, 한 번만, 10분 안에\): (file:\S+)", out).group(1)
    assert len(openers()) == 1  # the browser's file is gone (this process ends); the printed one stays
    assert use(served, printed) == 200
    assert openers() == []  # the running app removed it when its key was used


def test_a_page_without_a_session_tells_how_to_get_an_address(served):
    _status, _headers, body = served.get("/setup")
    assert "devroster app --no-browser" in body and "시작할 때 출력된" not in body
    assert "앱을 띄운 터미널에 Enter 안내가 있으면" in body and "다른 프로젝트 화면이면 시작 화면에서" in body  # ④c3


@pytest.mark.skipif(os.name == "nt", reason="the lock is held with fcntl here")
def test_a_held_printed_key_lock_does_not_hang_a_start(monkeypatch):
    import fcntl

    monkeypatch.setattr(session, "PRINTED_LOCK_SECONDS", 0.3)
    lock = folder() / "printed.lock"
    lock.touch()
    with open(lock, encoding="utf-8") as held:
        fcntl.flock(held, fcntl.LOCK_EX)
        started = time.monotonic()
        assert session.ticket(9, 4242, printed=True) is None
        assert time.monotonic() - started < 3
    assert session.ticket(9, 4242, printed=True)


def test_the_page_without_a_session_also_tells_how_to_reopen_a_server_started_on_its_own(served):
    _status, _headers, body = served.get("/setup")
    assert "setup --web" in body and "띄운 터미널에서 Enter" in body and "다시 시작" in body
