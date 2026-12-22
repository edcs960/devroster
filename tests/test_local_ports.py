"""Ports in use before a command without the network starts, refused to it on macOS (T-183)."""

import dataclasses
import socket
import subprocess
import sys
from types import SimpleNamespace

import pytest

from agent_dev.adapters import gate_sandbox as G
from agent_dev.adapters import local_listeners as L
from agent_dev.adapters import sandbox_evidence as E
from agent_dev.adapters import sandbox_ipc as I
from agent_dev.domain import local_ports

posix_only = pytest.mark.skipif(sys.platform == "win32", reason="verification isolation is macOS and Linux only")

TCP_HEAD = ("Active Internet connections (including servers)\n"
            "Proto Recv-Q Send-Q  Local Address          Foreign Address        (state)\n")  # fmt: skip
UDP_HEAD = ("Active Internet connections (including servers)\n"
            "Proto Recv-Q Send-Q  Local Address          Foreign Address\n")  # fmt: skip


def tcp(*rows):
    return TCP_HEAD + "".join(f"{proto:<6} 0 0  {local:<22} {remote:<22} {state}\n" for proto, local, remote, state in rows)


def udp(*rows):
    return UDP_HEAD + "".join(f"{proto:<6} 0 0  {local:<22} {remote}\n" for proto, local, remote in rows)


def test_listening_tcp_rows_and_bound_udp_rows_are_read():
    text = tcp(("tcp4", "127.0.0.1.5432", "*.*", "LISTEN"), ("tcp46", "*.8080", "*.*", "LISTEN"),
               ("tcp6", "fe80::1%lo0.6379", "*.*", "LISTEN"), ("tcp4", "127.0.0.1.50000", "127.0.0.1.5432", "ESTABLISHED"),
               ("tcp4", "*.*", "*.*", "CLOSED"), ("udp4", "*.5353", "*.*", ""))  # fmt: skip
    assert local_ports.parse(text, "tcp") == (True, frozenset({5432, 8080, 6379}))
    text = udp(("udp4", "*.5353", "*.*"), ("udp6", "::1.11211", "*.*"), ("udp4", "127.0.0.1.53", "127.0.0.1.60000"),
               ("udp4", "*.*", "*.*"), ("tcp4", "*.9", "*.*"))  # fmt: skip
    assert local_ports.parse(text, "udp") == (True, frozenset({5353, 11211, 53}))


@pytest.mark.parametrize("text", ["", "garbage\n", "tcp4 0 0 *.80 *.* LISTEN\n"])
def test_text_without_the_header_is_not_trusted(text):
    assert local_ports.parse(text, "tcp")[0] is False


def fake(monkeypatch, tcps=(), udps=(), *, tcp_text=None, udp_text=None, code=0, err=""):
    """The probe sockets at fixed ports 41000 (TCP) and 42000 (UDP); netstat answered from text."""
    monkeypatch.setattr(L, "probes", lambda opened: ({41000}, {42000}))
    tcp_text = tcp(*[("tcp4", f"*.{p}", "*.*", "LISTEN") for p in (41000, *tcps)]) if tcp_text is None else tcp_text
    udp_text = udp(*[("udp4", f"*.{p}", "*.*") for p in (42000, *udps)]) if udp_text is None else udp_text
    calls = []

    def run(argv, **options):
        calls.append((argv, options))
        return SimpleNamespace(returncode=code, stdout=tcp_text if argv[-1] == "tcp" else udp_text, stderr=err)

    return run, calls


def test_the_ports_in_use_are_read_with_the_probes_numbers_kept(monkeypatch):
    """A probe's number stays refused: another socket may hold it at another address (::1)."""
    run, calls = fake(monkeypatch, (5432, 8080), (5353,))
    assert L.outside_ports(run) == ((5432, 8080, 41000), (5353, 42000))
    assert [argv for argv, _ in calls] == [[L.NETSTAT, "-an", "-p", "tcp"], [L.NETSTAT, "-an", "-p", "udp"]]
    assert all(options["env"] == L.ENV and 0 < options["timeout"] <= L.TIMEOUT for _, options in calls)


@pytest.mark.parametrize("changes", [{"code": 1}, {"err": "netstat: sysctl: Operation not permitted"},
                                     {"tcp_text": ""}, {"udp_text": "nothing\n"},
                                     {"tcp_text": tcp(("tcp4", "*.5432", "*.*", "LISTEN"))}])  # fmt: skip
def test_a_list_that_cannot_be_trusted_gives_none(monkeypatch, changes):
    """Refused, cut, empty, or without the probe: every local address is refused then."""
    run, _ = fake(monkeypatch, (5432,), **changes)
    assert L.outside_ports(run) is None


@pytest.mark.parametrize("error", [OSError("no netstat"), subprocess.TimeoutExpired("netstat", 5)])
def test_a_failed_or_slow_netstat_gives_none(monkeypatch, error):
    monkeypatch.setattr(L, "probes", lambda opened: ({41000}, {42000}))

    def run(argv, **options):
        raise error

    assert L.outside_ports(run) is None


def test_more_ports_than_the_limit_give_none(monkeypatch):
    assert local_ports.MOST == 256
    run, _ = fake(monkeypatch, range(1000, 1254))  # 254 + the two probes: 256
    assert L.outside_ports(run) is not None
    run, _ = fake(monkeypatch, range(1000, 1255))  # 257
    assert L.outside_ports(run) is None


@pytest.mark.parametrize(("end", "late"), [(6.0, True), (4.0, False)])
def test_answers_in_time_one_by_one_but_late_in_all_give_none(monkeypatch, end, late):
    """The clock read at the start (0), before each call (1, 2: time left both times), and at the end."""
    run, calls = fake(monkeypatch, (5432,))
    readings = iter([0.0, 1.0, 2.0, end])
    monkeypatch.setattr(L, "time", SimpleNamespace(monotonic=lambda: next(readings)))
    assert (L.outside_ports(run) is None) == late
    assert len(calls) == 2  # both calls made: the last check alone decides


def test_the_probes_are_closed_whatever_fails_after_one_was_opened(monkeypatch):
    made = []

    def failing(opened):
        made.append(socket.socket())
        opened.append(made[0])
        raise OSError("bind")

    monkeypatch.setattr(L, "probes", failing)
    assert L.outside_ports() is None
    assert made[0].fileno() == -1


def test_rules_refuse_reaching_and_binding_each_kind_apart():
    assert I.outside_rules((), ()) == []
    assert I.outside_rules((5432, 8080), (5353,)) == [
        '(deny network-outbound (remote tcp "*:5432") (remote tcp "*:8080"))',
        '(deny network-bind (local tcp "*:5432") (local tcp "*:8080"))',
        '(deny network-outbound (remote udp "*:5353"))',
        '(deny network-bind (local udp "*:5353"))',
    ]


def spec(tmp_path, **changes):
    home, mgmt = tmp_path / "home", tmp_path / "mgmt"
    bindings = {"source": {"worktree": str(tmp_path / "wt" / "T" / "src"), "path": str(tmp_path / "src"),
                           "common_dir": str(tmp_path / "src" / ".git")}}  # fmt: skip
    resolved = {"verification": {"sandbox": "prefer", "cpu_limit": True}}
    made = G.spec_for(resolved, bindings=bindings, home=home, management=mgmt, default_home=tmp_path / "defhome",
                      network=False, timeout=10)  # fmt: skip
    return dataclasses.replace(made, **changes) if changes else made


LOCAL = '(allow network-outbound (remote ip "localhost:*"))'
ANY_BIND = '(deny network-bind (local ip "*:*"))'


def test_the_profile_refuses_outside_ports_or_every_local_address(tmp_path):
    lines = G.darwin_profile(spec(tmp_path), ((5432,), (5353,)))[0].splitlines()
    assert LOCAL in lines and '(deny network-outbound (remote tcp "*:5432"))' in lines
    assert lines.index(LOCAL) < lines.index('(deny network-outbound (remote tcp "*:5432"))')  # later rules win
    assert '(deny network-bind (local udp "*:5353"))' in lines
    unread = G.darwin_profile(spec(tmp_path), None)[0]
    assert LOCAL not in unread and "(deny network-outbound (remote ip))" in unread and "5432" not in unread
    assert ANY_BIND in unread.splitlines() and ANY_BIND not in lines  # the ports unknown: no bind on any of them
    for other in (spec(tmp_path, network=True), spec(tmp_path, read_only=True), spec(tmp_path, cache_only=True)):
        for outside in (((5432,), (5353,)), None):
            assert "5432" not in (profile := G.darwin_profile(other, outside)[0]) and ANY_BIND not in profile


@posix_only
@pytest.mark.parametrize(("ports", "local"), [(((5432,), ()), "outside_blocked"), (None, "all_blocked")])
def test_wrapping_reads_the_ports_just_before_and_says_what_was_refused(tmp_path, monkeypatch, ports, local):
    monkeypatch.setattr(G, "available", lambda **k: ("sandbox-exec", ""))
    monkeypatch.setattr(L, "outside_ports", lambda: ports)
    wrapped = G.wrap([sys.executable, "-c", "pass"], spec(tmp_path), env={"PATH": "/x"}, cwd=tmp_path)
    wrapped.release()
    assert wrapped.isolation["local"] == local
    profile = wrapped.argv[wrapped.argv.index("-p") + 1]
    assert ("5432" in profile) == (ports is not None)
    first = G.evidence_line(wrapped.isolation)
    assert first.endswith("실행 전부터 떠 있던 로컬 서버도 차단)]" if ports else "포트 목록을 읽지 못해 로컬 포함 모두)]"), first


@posix_only
def test_wrapping_does_not_read_the_ports_when_nothing_local_is_open(tmp_path, monkeypatch):
    monkeypatch.setattr(G, "available", lambda **k: ("sandbox-exec", ""))

    def read():
        raise AssertionError("read")

    monkeypatch.setattr(L, "outside_ports", read)
    for changes in ({"network": True}, {"read_only": True}, {"cache_only": True}):
        wrapped = G.wrap([sys.executable, "-c", "pass"], spec(tmp_path, **changes), env={"PATH": "/x"}, cwd=tmp_path)
        wrapped.release()
        assert "local" not in wrapped.isolation


def test_the_ports_are_not_kept_in_the_spec(tmp_path):
    """The port list lives only in the profile: nothing of it in the Spec a check server reads back."""
    assert "outside" not in str(spec(tmp_path).to_json()) and "local" not in spec(tmp_path).to_json()


@pytest.mark.parametrize(("isolation", "words"), [
    ({"state": "isolated", "tool": "sandbox-exec", "network": False, "local": "outside_blocked"},
     "네트워크 차단(실행 전부터 떠 있던 로컬 서버도 차단)"),
    ({"state": "isolated", "tool": "sandbox-exec", "network": False, "local": "all_blocked"},
     "네트워크 차단(포트 목록을 읽지 못해 로컬 포함 모두)"),
    ({"state": "isolated", "tool": "bwrap", "network": False}, "네트워크 차단(로컬은 이 명령이 연 서버만)"),
    ({"state": "isolated", "tool": "sandbox-exec", "network": False}, "네트워크 차단]"),  # a record from before
    ({"state": "isolated", "tool": "bwrap", "network": True}, "네트워크 허용(이 명령)]"),
])  # fmt: skip
def test_the_first_evidence_line_says_what_local_servers_were_reached(isolation, words):
    assert words in G.evidence_line(isolation)


@pytest.mark.parametrize("local", ["outside_blocked", "all_blocked"])
def test_a_blocked_failure_gets_one_advice_whatever_the_port_list_did(local):
    """One hint (the failure key of the same output stays the same), naming when port 0 does not help."""
    isolation = {"state": "isolated", "tool": "sandbox-exec", "network": False, "local": local}
    text = E.with_evidence("OSError: [Errno 1] Operation not permitted", isolation, True)
    assert text.endswith("\n" + E.BLOCKED_HINT)
    assert "0번 포트로 자동 배정" in E.BLOCKED_HINT and "포트 목록을 읽지 못해 로컬 포함 모두" in E.BLOCKED_HINT


@pytest.mark.skipif(sys.platform != "darwin", reason="netstat as macOS prints it")
def test_netstat_here_shows_a_server_opened_before():
    tcp_server, udp_server = socket.socket(socket.AF_INET, socket.SOCK_STREAM), socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        tcp_server.bind(("127.0.0.1", 0))
        tcp_server.listen(1)
        udp_server.bind(("127.0.0.1", 0))
        found = L.outside_ports()
        assert found is not None
        assert tcp_server.getsockname()[1] in found[0] and udp_server.getsockname()[1] in found[1]
    finally:
        tcp_server.close()
        udp_server.close()
