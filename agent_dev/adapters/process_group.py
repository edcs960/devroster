"""Process-group pinning below every module that starts and stops process trees (T-39).

Standard library only: ``process_guard`` imports it as a script without the package, and
``bounded_process``/``stdio_transport``/``runners.common`` import it as a package module, so the
shared code lives once without an import cycle (the ``windows_job`` pattern).

A POSIX child is observed with ``waitid(WNOWAIT)``: its exit is seen without reaping it, so the
PID and its process group cannot be reused while we still signal the group.
"""

import ctypes
import errno
import os
import signal
import struct
import subprocess
import sys

# <sys/wait.h> on macOS: P_PID, WEXITED | WNOHANG | WNOWAIT. `siginfo_t.si_pid` is at offset 12.
_DARWIN_P_PID = 1
_DARWIN_WAIT_OPTIONS = 0x4 | 0x1 | 0x20
_SIGINFO_SIZE = 128


class GroupPinUnavailable(OSError):
    """This Python/OS cannot observe a child's exit without reaping it."""


def _libc_waitid():
    """os.waitid exists on macOS only from Python 3.13; older versions call libc directly."""
    if hasattr(os, "waitid") or sys.platform != "darwin":
        return None
    try:
        function = ctypes.CDLL(None, use_errno=True).waitid
    except (OSError, AttributeError):
        return None
    function.argtypes = [ctypes.c_int, ctypes.c_uint32, ctypes.c_void_p, ctypes.c_int]
    function.restype = ctypes.c_int
    return function


_LIBC_WAITID = _libc_waitid()


def pin_check():
    """The waitid options to use; GroupPinUnavailable when pinning is impossible here."""
    if sys.platform != "win32" and hasattr(os, "waitid") and hasattr(os, "P_PID"):
        return os.WEXITED | os.WNOHANG | os.WNOWAIT
    if _LIBC_WAITID is not None:
        return _DARWIN_WAIT_OPTIONS
    raise GroupPinUnavailable(errno.ENOSYS, "waitid(WNOWAIT) is not available")


def _exited_pid(pid):
    """PID of an exited but still unreaped child (0 while it runs); ChildProcessError once reaped.

    WNOWAIT keeps the zombie, so the PID and its group cannot be reused while we hold it.
    """
    options = pin_check()
    # The platform/version test mirrors typeshed's os.waitid (pyright); hasattr decides at runtime.
    if (sys.platform != "win32" and (sys.platform != "darwin" or sys.version_info >= (3, 13))
            and hasattr(os, "waitid")):
        result = os.waitid(os.P_PID, pid, options)
        return 0 if result is None else result.si_pid
    assert _LIBC_WAITID is not None
    info = ctypes.create_string_buffer(_SIGINFO_SIZE)
    while _LIBC_WAITID(_DARWIN_P_PID, pid, info, options) != 0:
        code = ctypes.get_errno()
        if code == errno.EINTR:
            continue
        if code == errno.ECHILD:
            raise ChildProcessError(code, os.strerror(code))
        raise OSError(code, os.strerror(code))
    return struct.unpack_from("=i", info.raw, 12)[0]


def exited_unreaped(process):
    """Observe exit without releasing the child PID/group identity."""
    with process._waitpid_lock:
        if process.returncode is not None:
            return True
        try:
            return _exited_pid(process.pid) != 0
        except ChildProcessError:
            return True


def signal_owned_group(process, sig):
    # Serialize with Popen poll/wait; never signal a reaped, reusable PID.
    with process._waitpid_lock:
        if process.returncode is not None:
            return
        try:
            exited = _exited_pid(process.pid)
        except ChildProcessError:
            return
        if sys.platform == "win32":  # after the reaped checks: an exited child stays a no-op
            raise GroupPinUnavailable(errno.ENOSYS, "process groups do not exist on Windows")
        try:
            os.killpg(process.pid, sig)
        except ProcessLookupError:
            pass
        except PermissionError:
            # macOS rejects a zombie-only group. Keep its original exit status.
            if exited == 0:
                # send_signal's internal poll cannot reap while we hold this lock.
                process.send_signal(sig)


def terminate_tree(child):
    """Kill the child's whole tree; never signal a child that was already reaped."""
    if os.name == "nt":
        if child.poll() is not None:
            return  # taskkill cannot find the tree of an exited root (the runner's Job covers it)
        try:
            subprocess.run(
                ["taskkill", "/PID", str(child.pid), "/T", "/F"],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=5,
                check=False,
            )
        except (OSError, subprocess.TimeoutExpired):
            child.kill()
        return
    # Its own session (start_new_session): the group is pinned until we reap it, even when the
    # direct child already exited and only grandchildren are left.
    signal_owned_group(child, signal.SIGKILL)


def parent_alive(pid):
    """POSIX: a zombie parent counts as alive here; use parent_gone() for supervision."""
    if os.name != "nt":
        try:
            os.kill(pid, 0)
            return True
        except OSError:
            return False
    from ctypes import wintypes

    kernel = ctypes.WinDLL("kernel32", use_last_error=True)  # type: ignore[attr-defined]
    kernel.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    kernel.OpenProcess.restype = wintypes.HANDLE
    kernel.GetExitCodeProcess.argtypes = [wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD)]
    kernel.CloseHandle.argtypes = [wintypes.HANDLE]
    handle = kernel.OpenProcess(0x1000, False, pid)
    if not handle:
        return False
    try:
        code = wintypes.DWORD()
        return bool(kernel.GetExitCodeProcess(handle, ctypes.byref(code)) and code.value == 259)
    finally:
        kernel.CloseHandle(handle)


def parent_gone(expected_parent):
    """The supervising parent is gone. POSIX: we were re-parented (a zombie parent is gone too)."""
    if os.name != "nt":
        return os.getppid() != expected_parent or not parent_alive(expected_parent)
    return not parent_alive(expected_parent)
