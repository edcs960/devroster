"""Process liveness for "nothing is left" assertions (T-39; T-54 uses the same names).

``alive`` ignores zombies (an exited child that only waits to be reaped is not running).
``wait_gone`` waits at most GONE_WAIT: a supervisor's watch interval plus its grace plus room,
the longest legitimate path from "the parent is gone" to "the command is killed".
``identity_source`` is Python code a test child runs to record its pid and start identity in a
JSON file, so ``cleanup_record`` only ever kills that very process (never a reused PID).
"""

import atexit
import functools
import hashlib
import json
import os
import shutil
import signal
import sys
import tempfile
import time
from pathlib import Path

from agent_dev.adapters import pipe_ownership as ownership
from agent_dev.adapters.process_guard import GUARD_GRACE, WATCH_INTERVAL

GONE_WAIT = GUARD_GRACE + WATCH_INTERVAL + 3.0


def alive(pid):
    if os.name == "nt":
        from agent_dev.adapters.process_group import parent_alive

        return parent_alive(pid)
    if sys.platform == "darwin":
        return len(ownership._mac_info(ownership._mac_library(), pid, 3, 136)) == 136
    try:
        return Path(f"/proc/{pid}/stat").read_text(encoding="utf-8").split(") ")[1][0] != "Z"
    except (FileNotFoundError, ProcessLookupError):  # gone, or reaped between open and read
        return False


def wait_gone(pids, timeout=GONE_WAIT):
    """True when none of ``pids`` runs any more within ``timeout`` (False otherwise)."""
    deadline = time.monotonic() + timeout
    while True:
        if not any(alive(pid) for pid in pids):
            return True
        if time.monotonic() >= deadline:
            return False
        time.sleep(0.02)


def namespaced():
    """Linux isolation runs a command in its own PID namespace (bwrap --unshare-pid): the pids it
    records are that namespace's, not this host's, so they cannot be checked from here."""
    if not sys.platform.startswith("linux"):
        return False
    from agent_dev.adapters import gate_sandbox

    return gate_sandbox.available()[0] == "bwrap"


def marked(marker):
    """Linux: pids of running processes whose command line holds ``marker`` (zombies have none)."""
    found = []
    for entry in os.listdir("/proc"):
        if not entry.isdigit() or int(entry) == os.getpid():
            continue
        try:
            command = Path(f"/proc/{entry}/cmdline").read_bytes().replace(b"\0", b" ")
        except OSError:
            continue
        if marker.encode() in command:
            found.append(int(entry))
    return found


def wait_unmarked(marker, timeout=GONE_WAIT):
    """True when no process holding ``marker`` in its command line runs within ``timeout``."""
    deadline = time.monotonic() + timeout
    while marked(marker):
        if time.monotonic() >= deadline:
            return False
        time.sleep(0.05)
    return True


def identity_source(record):
    """Python statements that write {pid, version} of the running process to ``record``."""
    if os.name == "nt":  # creation time (FILETIME): a reused PID has another one
        version = ("import ctypes; k=ctypes.windll.kernel32; k.GetCurrentProcess.restype=ctypes.c_void_p; "
                   "t=[ctypes.c_ulonglong() for _ in range(4)]; "
                   "k.GetProcessTimes(ctypes.c_void_p(k.GetCurrentProcess()),*[ctypes.byref(x) for x in t]); "
                   "version=t[0].value")  # fmt: skip
    elif sys.platform == "darwin":
        version = ("import ctypes,struct; b=ctypes.create_string_buffer(56); l=ctypes.CDLL('/usr/lib/libproc.dylib'); "
                   "l.proc_pidinfo(os.getpid(),17,0,b,56); version=struct.unpack_from('i',b.raw,32)[0]")  # fmt: skip
    else:
        version = "version=pathlib.Path('/proc/self/stat').read_text().split(') ')[1].split()[19]"
    return (f"import os,json,pathlib; {version}; "
            f"pathlib.Path({str(record)!r}).write_text(json.dumps(dict(pid=os.getpid(),version=version)))")  # fmt: skip


def recorded_pid(record):
    return json.loads(Path(record).read_text(encoding="utf-8"))["pid"]


def cleanup_record(record):
    """Kill the recorded process only if it is still that very process (start identity)."""
    record = Path(record)
    if not record.exists():
        return
    value = json.loads(record.read_text(encoding="utf-8"))
    if not alive(value["pid"]):
        return
    if os.name == "nt":
        _windows_kill_if_same(value["pid"], value["version"])
    elif sys.platform == "darwin":
        import ctypes

        token = (ctypes.c_uint32 * 8)(0, os.getuid(), os.getgid(), os.getuid(), os.getgid(), value["pid"], 0, value["version"])
        ownership._mac_library().proc_signal_with_audittoken(ctypes.byref(token), signal.SIGKILL)
    else:
        fd = os.pidfd_open(value["pid"])
        try:
            start = Path(f"/proc/{value['pid']}/stat").read_text(encoding="utf-8").split(") ")[1].split()[19]
            if start == value["version"]:
                signal.pidfd_send_signal(fd, signal.SIGKILL)
        finally:
            os.close(fd)


def _windows_kill_if_same(pid, created):
    """Terminate through one handle, only when its creation time is the recorded one."""
    import ctypes
    from ctypes import wintypes

    kernel = ctypes.WinDLL("kernel32", use_last_error=True)  # type: ignore[attr-defined]
    kernel.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    kernel.OpenProcess.restype = wintypes.HANDLE
    kernel.GetProcessTimes.argtypes = [wintypes.HANDLE, *[ctypes.POINTER(ctypes.c_ulonglong)] * 4]
    kernel.TerminateProcess.argtypes = [wintypes.HANDLE, wintypes.UINT]
    kernel.CloseHandle.argtypes = [wintypes.HANDLE]
    handle = kernel.OpenProcess(0x1000 | 0x0001, False, pid)  # QUERY_LIMITED_INFORMATION | TERMINATE
    if not handle:
        return
    try:
        times = [ctypes.c_ulonglong() for _ in range(4)]
        if kernel.GetProcessTimes(handle, *[ctypes.byref(t) for t in times]) and times[0].value == created:
            kernel.TerminateProcess(handle, 1)
    finally:
        kernel.CloseHandle(handle)


def outside_repos(tmp_path):
    """A folder for files a test's gates and hooks write, not beside its repositories: an isolated
    command may not write next to a repository outside the home (T-108). On Linux not under /tmp
    either: an isolated command gets its own (T-198), so what it writes there is gone with it."""
    if sys.platform == "linux":
        folder = _outside_tmp() / hashlib.sha256(str(tmp_path).encode()).hexdigest()[:16]
    else:
        folder = tmp_path.parent / f"{tmp_path.name}-outside"
    folder.mkdir(exist_ok=True)
    return folder


@functools.cache
def _outside_tmp():
    folder = Path(tempfile.mkdtemp(prefix="devroster-test-", dir="/var/tmp"))
    atexit.register(shutil.rmtree, folder, ignore_errors=True)
    return folder
