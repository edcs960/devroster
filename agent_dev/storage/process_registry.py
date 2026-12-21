from __future__ import annotations

import errno
import os
import sys
from datetime import datetime
from pathlib import Path
from typing import Any

from agent_dev.core.io import locked, read_json, write_json
from agent_dev.core.paths import DATA_DIR
from agent_dev.core.timezones import KST

# What start_identity() returns for a process that is not there any more (or a zombie).
GONE = "gone"
# Entries of runs started with the isolation that hides the launch-key folder (T-182 D33). A live
# entry without it is a run of an older DevRoster: new launch keys wait until it has ended.
ISOLATION_VERSION = 1


class ProcessRegistry:
    """Processes DevRoster started (the runners' lease supervisors), with each one's start
    identity so a PID the OS gave to another process is never taken for ours (T-95).

    Identity is the process start time from the OS (it survives exec: a re-executed framework
    Python keeps it, unlike its executable path). An entry whose identity cannot be read now is
    kept and reported unconfirmed — never dropped, never trusted as ours."""

    def __init__(self, path: Path | None = None, *, lock_timeout: float | None = None) -> None:
        self.path = Path(path) if path else DATA_DIR / "process_registry.json"
        self.lock_timeout = lock_timeout  # AI runs bound the wait (T-39, D19); None waits as before
        if not self.path.exists():
            write_json(self.path, {"processes": []})

    def read(self) -> dict[str, Any]:
        if not self.path.exists():
            return {"processes": []}
        return read_json(self.path)

    def register(
        self,
        *,
        task_id: str,
        phase: str,
        pid: int,
        command: list[str],
        kind: str = "codex_cli",
    ) -> None:
        start = _safe_identity(pid)
        with locked(self.path, self.lock_timeout):
            data = self.read()
            processes = [item for item in data.get("processes", []) if item.get("pid") != pid]
            processes.append(
                {
                    "task_id": task_id,
                    "phase": phase,
                    "pid": pid,
                    "kind": kind,
                    "command": command[:8],
                    "started_at": now_iso(),
                    "start": None if start == GONE else start,
                    "isolation_version": ISOLATION_VERSION,
                }
            )
            data["processes"] = processes
            write_json(self.path, data)

    def unregister(self, pid: int) -> None:
        with locked(self.path, self.lock_timeout):
            data = self.read()
            data["processes"] = [item for item in data.get("processes", []) if item.get("pid") != pid]
            write_json(self.path, data)

    def active(self, task_id: str | None = None) -> list[dict[str, Any]]:
        """Live entries, each a copy with ``confirmed`` (start identity matched). Entries whose
        process is gone (or whose PID now belongs to another process) are removed from the file."""
        items, gone = [], []
        for item in self.read().get("processes", []):
            if not isinstance(item, dict) or (task_id and item.get("task_id") != task_id):
                continue
            state = entry_state(item)
            if state == GONE:
                gone.append(item)
            else:
                items.append(dict(item, confirmed=state == "live"))
        if gone:
            with locked(self.path, self.lock_timeout):
                data = self.read()
                # Only the very entries judged gone: a newer entry under the same PID stays.
                data["processes"] = [
                    item for item in data.get("processes", [])
                    if not any(_same_entry(item, old) for old in gone)
                ]  # fmt: skip
                write_json(self.path, data)
        return items


def _same_entry(a, b) -> bool:
    return isinstance(a, dict) and all(a.get(k) == b.get(k) for k in ("pid", "start", "started_at"))


def entry_state(item) -> str:
    """"live" (our process, identity matched), "unknown" (alive, identity unreadable or not
    recorded — e.g. an entry from before T-95) or GONE (no process, a zombie, or a PID that now
    belongs to another process)."""
    pid = item.get("pid") if isinstance(item, dict) else None
    if not is_process_alive(pid):
        return GONE
    now = _safe_identity(pid)
    if now == GONE:
        return GONE
    recorded = item.get("start")
    if now is None or not recorded:
        return "unknown"
    return "live" if now == recorded else GONE


def is_process_alive(pid) -> bool:
    if isinstance(pid, bool) or not isinstance(pid, int) or pid <= 0:
        return False  # 0 and -1 would address process groups, never one process
    if os.name == "nt":
        # os.kill(pid, 0) is CTRL_C_EVENT on Windows: it would interrupt, not check.
        from agent_dev.adapters.process_group import parent_alive

        return parent_alive(pid)
    try:
        os.kill(pid, 0)
    except OSError:
        return False
    return True


def _safe_identity(pid):
    try:
        return start_identity(pid)
    except Exception:  # noqa: BLE001 - an unreadable identity is "unknown", never a failure
        return None


def start_identity(pid):
    """The OS start identity of ``pid`` ("darwin:sec.usec", "linux:<boot_id>:<starttime>",
    "nt:<creation filetime>"), GONE when there is no such process (or it is a zombie), None when
    it cannot be read here."""
    if isinstance(pid, bool) or not isinstance(pid, int) or pid <= 0:
        return GONE
    if sys.platform == "darwin":
        return _darwin_identity(pid)
    if sys.platform.startswith("linux"):
        return _linux_identity(pid)
    if os.name == "nt":
        return _windows_identity(pid)
    return None


def _darwin_identity(pid):
    import ctypes
    import struct

    library = ctypes.CDLL("/usr/lib/libproc.dylib", use_errno=True)
    library.proc_pidinfo.argtypes = [ctypes.c_int, ctypes.c_int, ctypes.c_uint64, ctypes.c_void_p, ctypes.c_int]
    library.proc_pidinfo.restype = ctypes.c_int
    buffer = ctypes.create_string_buffer(136)  # struct proc_bsdinfo
    ctypes.set_errno(0)
    size = library.proc_pidinfo(pid, 3, 0, buffer, 136)  # PROC_PIDTBSDINFO
    if size <= 0:
        return GONE if ctypes.get_errno() in (errno.ESRCH, errno.EPERM) else None
    if size < 136 or struct.unpack_from("=I", buffer.raw, 12)[0] != pid:  # pbi_pid: layout check
        return None
    status = struct.unpack_from("I", buffer.raw, 4)[0]
    if status == 5:  # SZOMB
        return GONE
    seconds, microseconds = struct.unpack_from("QQ", buffer.raw, 120)  # pbi_start_tvsec/tvusec
    return f"darwin:{seconds}.{microseconds:06d}"


def _linux_identity(pid):
    try:
        raw = Path(f"/proc/{pid}/stat").read_text(encoding="utf-8", errors="replace")
    except (FileNotFoundError, ProcessLookupError):  # gone before or while reading
        return GONE
    except OSError:
        return None
    _, separator, rest = raw.rpartition(") ")  # the name may hold ") " itself
    fields = rest.split()
    if not separator or len(fields) <= 19:
        return None
    if fields[0] in {"Z", "X", "x"}:
        return GONE
    try:
        boot = Path("/proc/sys/kernel/random/boot_id").read_text(encoding="utf-8").strip()
    except OSError:
        return None
    return f"linux:{boot}:{fields[19]}"  # field 22: start time in clock ticks since boot


def _windows_identity(pid):
    import ctypes
    from ctypes import wintypes

    kernel = ctypes.WinDLL("kernel32", use_last_error=True)  # type: ignore[attr-defined]
    kernel.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    kernel.OpenProcess.restype = wintypes.HANDLE
    kernel.GetProcessTimes.argtypes = [wintypes.HANDLE, *[ctypes.POINTER(ctypes.c_ulonglong)] * 4]
    kernel.GetProcessTimes.restype = wintypes.BOOL
    kernel.CloseHandle.argtypes = [wintypes.HANDLE]
    handle = kernel.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
    if not handle:
        return GONE if ctypes.get_last_error() in (5, 87) else None  # pyright: ignore[reportAttributeAccessIssue]  # Windows-only API; access denied / no such PID
    try:
        times = [ctypes.c_ulonglong() for _ in range(4)]
        if not kernel.GetProcessTimes(handle, *[ctypes.byref(t) for t in times]):
            return None
        return f"nt:{times[0].value}"
    finally:
        kernel.CloseHandle(handle)


def now_iso() -> str:
    return datetime.now(tz=KST).isoformat(timespec="seconds")
