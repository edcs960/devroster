"""DevRoster's screens listen only on their fixed ports (T-182 PR②a: D2, D23, D32)."""

from __future__ import annotations

import errno
import re
import socket
import sys
from pathlib import Path

import pytest

from agent_dev import app
from agent_dev.adapters import cli_registry, command_line
from agent_dev.adapters.project_setup import ProjectSetup
from agent_dev.core import ui_ports
from agent_dev.domain.errors import DomainError, ErrorCode
from agent_dev.ui.local_server import LocalHTTPServer

ROOT = Path(__file__).resolve().parents[1]


class _Quiet:
    def __init__(self, *args):
        pass


def _server(port):
    return LocalHTTPServer(("127.0.0.1", port), _Quiet)


def test_the_range_is_fixed_and_the_test_block_is_apart():
    assert ui_ports.LEGACY == (8768, 8767, 8766) and ui_ports.BLOCK == tuple(range(11760, 11800))
    assert set(ui_ports.TEST_BLOCK) <= set(range(19000, 20000)) and len(ui_ports.TEST_BLOCK) == 25
    assert set(ui_ports.reserved()) == {*ui_ports.LEGACY, *ui_ports.BLOCK, *ui_ports.TEST_BLOCK}
    assert "os.environ" not in (ROOT / "agent_dev/core/ui_ports.py").read_text(encoding="utf-8")  # never widened


def test_port_zero_picks_a_free_port_of_the_block():
    with socket.socket() as taken:
        first = ui_ports.pick(lambda port: taken.bind(("127.0.0.1", port)))
        server = _server(0)
        try:
            assert server.server_port in ui_ports.TEST_BLOCK and server.server_port != first
        finally:
            server.server_close()


def test_a_candidate_counts_only_once_it_listens():
    """Linux lets two SO_REUSEADDR sockets bind one port; the first to listen keeps it."""
    real = socket.socket()
    calls = []

    class LosesTheRace:
        closed = False

        def __getattr__(self, name):
            return getattr(real, name)

        def bind(self, address):
            real.bind(address)  # the bind itself succeeds
            calls.append(("bind", address[1]))

        def listen(self, backlog):
            calls.append(("listen", backlog))
            raise OSError(errno.EADDRINUSE, "in use")

        def close(self):
            LosesTheRace.closed = True
            real.close()

    server = LocalHTTPServer(("127.0.0.1", 0), _Quiet, bind_and_activate=False)
    server.socket.close()
    server.socket = LosesTheRace()
    try:
        server.server_bind()
        server.server_activate()
        [(_, lost), (listened, _backlog)] = calls
        assert listened == "listen" and lost in ui_ports.TEST_BLOCK and LosesTheRace.closed
        assert server.server_port != lost and server.server_port in ui_ports.TEST_BLOCK
    finally:
        server.server_close()


def test_a_port_refused_for_lack_of_permission_is_not_busy():
    assert ui_ports.busy(OSError(errno.EADDRINUSE, "in use"))
    assert not ui_ports.busy(OSError(errno.EACCES, "denied"))  # every platform
    for code in (10048, 10013):  # WSAEADDRINUSE, WSAEACCES (an exclusive bind that collides)

        class Winsock(OSError):
            winerror = code

        assert ui_ports.busy(Winsock(errno.EACCES, "winsock")) is (sys.platform == "win32")


def test_a_standalone_server_that_cannot_start_says_so_in_korean():
    def no_buffers(root, port):
        raise OSError(errno.ENOBUFS, "No buffer space available")

    def busy_then_no_buffers(root, port):
        if port:
            raise OSError(errno.EADDRINUSE, "in use")
        raise OSError(errno.ENOBUFS, "No buffer space available")

    for serve in (no_buffers, busy_then_no_buffers):
        with pytest.raises(DomainError) as refused:
            ui_ports.open_screen(serve, "root", None, lambda: {"ports": {"studio": 8767}}, "studio")
        assert str(refused.value) == ui_ports.START_FAILED and refused.value.__cause__ is None


def test_a_port_outside_the_range_is_refused_in_korean():
    for port in (9999, 8765, 11800, 19999 if 19999 not in ui_ports.TEST_BLOCK else 18999):
        with pytest.raises(DomainError) as refused:
            _server(port)
        assert str(refused.value) == ui_ports.OUT_OF_RANGE


def test_a_full_block_is_refused(monkeypatch):
    with socket.socket() as taken:
        held = ui_ports.pick(lambda port: taken.bind(("127.0.0.1", port)))
        taken.listen()
        monkeypatch.setattr(ui_ports, "TEST_BLOCK", (held,))  # a block of one port, taken
        with pytest.raises(DomainError) as refused:
            _server(0)
    assert str(refused.value) == ui_ports.NO_FREE


@pytest.mark.parametrize(
    ("saved", "expected", "notice"),
    [
        ({"setup": 9999, "studio": 8768, "dashboard": 8766}, {"setup": 11760, "studio": 8768, "dashboard": 8766}, "설정"),
        ({"setup": 1, "studio": 2, "dashboard": 3}, {"setup": 8768, "studio": 8767, "dashboard": 8766}, "설정·Studio·현황"),
        ({"setup": 11770, "studio": 11770, "dashboard": 8766}, {"setup": 11770, "studio": 8767, "dashboard": 8766}, "Studio"),
        ({"setup": 8767, "studio": 8767, "dashboard": 8767}, {"setup": 8767, "studio": 11760, "dashboard": 8766}, "Studio·현황"),
        ({"setup": 8768, "studio": 8767, "dashboard": 8766}, {"setup": 8768, "studio": 8767, "dashboard": 8766}, ""),
        ("damaged", {"setup": 8768, "studio": 8767, "dashboard": 8766}, ""),
    ],
)
def test_saved_ports_are_read_in_range_keeping_the_valid_ones(saved, expected, notice):
    ports, said = ui_ports.normalize_saved(saved)
    assert ports == expected and ui_ports.valid_saved(ports)
    assert (notice in said and str(ports["studio"]) in said) if notice else said == ""


def test_saving_checks_the_range(tmp_path):
    service = ProjectSetup(tmp_path)
    value = service.read()
    value["ports"] = {"setup": 9999, "studio": 8767, "dashboard": 8766}
    with pytest.raises(DomainError) as refused:
        service.save(value, check_auth=False)
    assert str(refused.value) == ui_ports.SAVED_INVALID


def test_out_of_range_saved_ports_open_on_defaults_and_the_next_save_keeps_them(tmp_path, monkeypatch):
    service = ProjectSetup(tmp_path)
    value = service.read()
    assert value["ports"] == ui_ports.DEFAULTS and value["ports_notice"] == ""
    service.save(value, check_auth=False)
    stored = service.read()
    monkeypatch.setattr(ui_ports, "valid_saved", lambda ports: True)  # an older version's save
    service.save(dict(stored, ports={"setup": 8870, "studio": 8767, "dashboard": 8766}), check_auth=False)
    monkeypatch.undo()
    again = service.read()
    assert again["ports"] == {"setup": 8768, "studio": 8767, "dashboard": 8766} and "설정" in again["ports_notice"]
    service.save(again, check_auth=False)  # the read value saves as it is (the notice is not stored)
    assert service.read()["ports_notice"] == ""


def _busy():
    return OSError(errno.EADDRINUSE, "in use")


def test_a_standalone_server_says_once_that_it_moved(capsys):
    def settings():
        return {"ports": {"studio": 11770}, "ports_notice": "저장된 Studio 포트가 바뀜"}

    assert ui_ports.open_screen(lambda root, port: port, "root", None, settings, "studio") == 11770
    assert capsys.readouterr().err.count("저장된 Studio 포트가 바뀜") == 1


def test_a_busy_saved_port_gives_way_to_a_free_one_of_the_block():
    tried = []

    def serve(root, port):
        tried.append(port)
        if port:
            raise _busy()  # taken between any check and the real bind
        return "served"

    assert ui_ports.open_screen(serve, "root", None, lambda: {"ports": {"setup": 8768}}, "setup") == "served"
    assert tried == [8768, 0]


def test_a_busy_explicit_port_is_refused_in_korean_and_other_failures_too():
    def busy(root, port):
        raise _busy()

    with pytest.raises(DomainError) as refused:
        ui_ports.open_screen(busy, "root", 11771, dict, "setup")
    assert "11771" in str(refused.value) and "in use" not in str(refused.value)

    def broken(root, port):
        raise OSError(errno.ENOENT, "other")

    with pytest.raises(DomainError) as failed:
        ui_ports.open_screen(broken, "root", None, lambda: {"ports": {"setup": 8768}}, "setup")
    assert str(failed.value) == ui_ports.START_FAILED


def test_an_explicit_port_outside_the_range_is_refused_before_reading_anything():
    def settings():
        raise AssertionError("not read")

    assert ui_ports.start_port(ui_ports.TEST_BLOCK[0], settings, "setup") == ui_ports.TEST_BLOCK[0]
    with pytest.raises(DomainError) as refused:
        ui_ports.start_port(9999, settings, "setup")
    assert str(refused.value) == ui_ports.OUT_OF_RANGE


def test_the_app_refuses_a_port_outside_the_range_in_one_korean_line(capsys):
    with pytest.raises(SystemExit) as stopped:
        app.main(["--port", "9999", "--no-browser"])
    err = capsys.readouterr().err
    assert stopped.value.code == 2 and err == ui_ports.OUT_OF_RANGE + "\n"


def test_the_app_without_a_free_screen_port_stops_in_one_korean_line(tmp_path, monkeypatch, capsys):
    def no_port(root, port):
        raise DomainError(ErrorCode.CAPABILITY_UNAVAILABLE, ui_ports.NO_FREE)

    monkeypatch.setattr(app, "find_instance", lambda: (None, False))
    monkeypatch.setattr(app, "make_server", no_port)
    with pytest.raises(SystemExit) as stopped:
        app.main(["--root", str(tmp_path), "--no-browser"])
    err = capsys.readouterr().err
    assert stopped.value.code == 2 and err == ui_ports.NO_FREE + "\n"


def test_the_app_whose_listener_cannot_start_stops_without_os_text(tmp_path, monkeypatch, capsys):
    def no_socket(root, port):
        raise OSError(errno.EMFILE, "Too many open files")

    monkeypatch.setattr(app, "find_instance", lambda: (None, False))
    monkeypatch.setattr(app, "make_server", no_socket)
    with pytest.raises(SystemExit) as stopped:
        app.main(["--root", str(tmp_path), "--no-browser"])
    err = capsys.readouterr().err
    assert stopped.value.code == 2 and err == app.SERVER_FAILED + "\n" and "Too many" not in err


def test_only_a_busy_port_moves_on_to_the_next_one():
    tried = []

    def no_buffers(port):
        tried.append(port)
        raise OSError(errno.ENOBUFS, "No buffer space available")

    with pytest.raises(OSError):
        ui_ports.pick(no_buffers)
    assert len(tried) == 1


def test_an_app_port_failing_otherwise_is_not_retried(tmp_path, monkeypatch):
    calls = []

    def studio(root, port):
        calls.append(port)
        raise OSError(errno.EMFILE, "Too many open files")

    monkeypatch.setattr("agent_dev.ui.studio_server.make_server", studio)
    monkeypatch.setattr(app, "upgrade_state_database", lambda root: None)
    with pytest.raises(OSError):
        app.make_server(tmp_path, 8767)
    assert calls == [8767]


def test_a_busy_app_port_is_left_without_chaining_the_os_text(tmp_path, monkeypatch):
    calls = []

    def studio(root, port):
        calls.append(port)
        if port:
            raise _busy()
        raise DomainError(ErrorCode.CAPABILITY_UNAVAILABLE, ui_ports.NO_FREE)

    monkeypatch.setattr("agent_dev.ui.studio_server.make_server", studio)
    monkeypatch.setattr(app, "upgrade_state_database", lambda root: None)
    with pytest.raises(DomainError) as refused:
        app.make_server(tmp_path, 8767)
    assert calls == [8767, 0] and refused.value.__context__ is None


@pytest.mark.parametrize("name", ["studio", "dashboard"])
def test_the_cli_servers_refuse_a_port_outside_the_range(tmp_path, monkeypatch, name):
    started = []
    monkeypatch.setitem(cli_registry.WEB_SERVERS, name, lambda root, port: started.append(port))
    _args, envelope, rejected = command_line.execute([name, "--root", str(tmp_path), "--port", "9999"])
    assert rejected and envelope["error"]["message"] == ui_ports.OUT_OF_RANGE and not started


def test_the_setup_screen_server_refuses_a_port_outside_the_range(tmp_path, monkeypatch):
    started = []
    monkeypatch.setitem(cli_registry.WEB_SERVERS, "setup", lambda root, port: started.append(port))
    _args, envelope, rejected = command_line.execute(["setup", "--root", str(tmp_path), "--web", "--port", "9999"])
    assert rejected and envelope["error"]["message"] == ui_ports.OUT_OF_RANGE and not started


def test_document_examples_use_screen_ports_of_the_range():
    found = []
    for path in [ROOT / "README.md", ROOT / "SECURITY.md", *sorted((ROOT / "docs").rglob("*.md"))]:
        for port in re.findall(r"--port[ =](\d+)", path.read_text(encoding="utf-8")):
            found.append((path.name, int(port)))
    assert found and all(port in (*ui_ports.LEGACY, *ui_ports.BLOCK) for _name, port in found), found
