"""How much memory the computer has left, before a ready run starts its next task (T-172 D14).

No process is started: macOS answers through ``sysctlbyname`` (the kernel's free percentage and
its pressure level), Linux through ``/proc/meminfo`` (MemAvailable), Windows through
``GlobalMemoryStatusEx``. Anything that cannot be read is ``unknown``: the run goes on and the
result table says so.
"""

from __future__ import annotations

import ctypes
import sys
from collections.abc import Callable
from pathlib import Path
from typing import Any

LOW_PERCENT = 10  # free memory below this is "low" (D14: Windows memory load 90% or more)
MEMINFO = Path("/proc/meminfo")
_PRESSURE = {1: "normal", 2: "warning", 4: "critical"}  # kern.memorystatus_vm_pressure_level


def _sysctl(name: str) -> int:
    """One integer sysctl value of macOS."""
    library = ctypes.CDLL(None, use_errno=True)
    value = ctypes.c_int64(0)
    size = ctypes.c_size_t(ctypes.sizeof(value))
    if library.sysctlbyname(name.encode("ascii"), ctypes.byref(value), ctypes.byref(size), None, ctypes.c_size_t(0)):
        raise OSError(ctypes.get_errno(), name)
    if size.value == 4:  # an int: the low four bytes (little-endian on every Mac DevRoster runs on)
        return ctypes.c_int32(value.value & 0xFFFFFFFF).value
    return value.value


def _darwin(sysctl: Callable[[str], int]) -> tuple[int, str]:
    pressure = _PRESSURE.get(sysctl("kern.memorystatus_vm_pressure_level"), "unknown")
    return sysctl("kern.memorystatus_level"), pressure


def _linux(meminfo: Path) -> int:
    fields: dict[str, int] = {}
    for line in meminfo.read_text(encoding="utf-8").splitlines():
        key, _, rest = line.partition(":")
        parts = rest.split()
        if parts:
            fields[key.strip()] = int(parts[0])
    total = fields["MemTotal"]
    if total <= 0:
        raise ValueError("MemTotal")
    return fields["MemAvailable"] * 100 // total


def _windows() -> int:
    if sys.platform != "win32":
        return -1

    class Status(ctypes.Structure):
        _fields_ = [
            ("dwLength", ctypes.c_uint32),
            ("dwMemoryLoad", ctypes.c_uint32),
            ("ullTotalPhys", ctypes.c_uint64),
            ("ullAvailPhys", ctypes.c_uint64),
            ("ullTotalPageFile", ctypes.c_uint64),
            ("ullAvailPageFile", ctypes.c_uint64),
            ("ullTotalVirtual", ctypes.c_uint64),
            ("ullAvailVirtual", ctypes.c_uint64),
            ("ullAvailExtendedVirtual", ctypes.c_uint64),
        ]

    status = Status()
    status.dwLength = ctypes.sizeof(Status)
    if not ctypes.WinDLL("kernel32", use_last_error=True).GlobalMemoryStatusEx(ctypes.byref(status)):
        raise OSError(ctypes.get_last_error(), "GlobalMemoryStatusEx")
    return 100 - int(status.dwMemoryLoad)


def check(
    platform: str = sys.platform,
    *,
    meminfo: Path = MEMINFO,
    sysctl: Callable[[str], int] = _sysctl,
    windows: Callable[[], int] = _windows,
) -> dict[str, Any]:
    """``{"state": "ok"|"low"|"unknown", "free_percent", "pressure"}``; never raises."""
    pressure = ""
    try:
        if platform == "darwin":
            free, pressure = _darwin(sysctl)
        elif platform == "linux":
            free = _linux(meminfo)
        elif platform == "win32":
            free = windows()
        else:
            free = -1
    except (OSError, ValueError, KeyError, AttributeError, ctypes.ArgumentError):
        free = -1
    if not 0 <= free <= 100:
        return {"state": "unknown", "free_percent": None, "pressure": pressure or None}
    # macOS and Linux: under 10% free; Windows: a memory load of 90% or more (10% free is low there).
    low = free < LOW_PERCENT or (platform == "win32" and free <= LOW_PERCENT) or pressure in {"warning", "critical"}
    return {"state": "low" if low else "ok", "free_percent": free, "pressure": pressure or None}
