"""The TCP and UDP ports in use on this computer just before an isolated command without the
network starts (macOS, T-183). See ``domain.local_ports``.

The list is trusted only when it shows the probe sockets opened here first: an empty, cut or
refused ``netstat`` (inside another sandbox it can print nothing and still exit 0) gives ``None``,
and the caller then refuses every local address. The probes' own numbers stay in the list: taking
them out would also take out another socket on the same number at another address (a ``::1``
listener next to a 127.0.0.1 probe), and they are closed before the command starts anyway.
"""

from __future__ import annotations

import socket
import subprocess
import time

from agent_dev.domain import local_ports

NETSTAT = "/usr/sbin/netstat"
TIMEOUT = 5.0  # both calls together
ENV = {"PATH": "/usr/bin:/bin:/usr/sbin:/sbin", "LC_ALL": "C"}


def probes(opened: list[socket.socket]) -> tuple[set[int], set[int]]:
    """(TCP ports, UDP ports) of listeners netstat must show; each socket is put in ``opened``
    as soon as it exists, so the caller closes it whatever fails after."""
    tcp = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    opened.append(tcp)
    udp = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    opened.append(udp)
    tcp.bind(("127.0.0.1", 0))
    tcp.listen(1)
    udp.bind(("127.0.0.1", 0))  # bound to an address: netstat shows its port as a number
    tcps, udps = {tcp.getsockname()[1]}, {udp.getsockname()[1]}
    try:  # a dual-stack listener too, so tcp6/tcp46 rows are read as well
        both = socket.socket(socket.AF_INET6, socket.SOCK_STREAM)
        opened.append(both)
        both.setsockopt(socket.IPPROTO_IPV6, socket.IPV6_V6ONLY, 0)
        both.bind(("::", 0))
        both.listen(1)
        tcps.add(both.getsockname()[1])
    except OSError:
        pass  # no IPv6 here
    return tcps, udps


def outside_ports(run=subprocess.run) -> tuple[tuple[int, ...], tuple[int, ...]] | None:
    """(TCP ports, UDP ports) in use outside the command, or ``None`` when the list cannot be
    trusted, took longer than ``TIMEOUT`` or holds more than ``local_ports.MOST`` ports."""
    opened: list[socket.socket] = []
    try:
        tcps, udps = probes(opened)
        deadline = time.monotonic() + TIMEOUT
        found: dict[str, frozenset[int]] = {}
        for proto in ("tcp", "udp"):
            left = deadline - time.monotonic()
            if left <= 0:
                return None
            done = run([NETSTAT, "-an", "-p", proto], capture_output=True, timeout=left, env=ENV,
                       encoding="utf-8", errors="replace", check=False)  # fmt: skip
            header, ports = local_ports.parse(done.stdout, proto)
            if done.returncode != 0 or done.stderr.strip() or not header:
                return None
            found[proto] = ports
        if time.monotonic() > deadline:  # answered in time per call, but late in all
            return None
        if not (tcps <= found["tcp"] and udps <= found["udp"]):
            return None
        if len(found["tcp"]) + len(found["udp"]) > local_ports.MOST:
            return None
        return tuple(sorted(found["tcp"])), tuple(sorted(found["udp"]))
    except (OSError, subprocess.SubprocessError):
        return None
    finally:
        for probe in opened:
            probe.close()
