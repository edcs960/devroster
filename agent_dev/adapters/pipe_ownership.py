"""Own lingering stdout writers by pipe identity, never by a bare discovered PID."""

import ctypes
import errno
import os
import signal
import struct
import subprocess
import sys
import time

# Windows starts a gated supervisor; no target executes before Job assignment.
if __name__ == '__main__':
    if os.read(sys.stdin.fileno(), 1) != b'\n':
        sys.exit(1)
    from windows_launch import windows_command  # same folder; the package is not imported yet

    # KEEP_STDIN: the target reads the rest of our stdin (an AI CLI prompt, T-39); else no input.
    if sys.argv[1:2] == ['--devroster-keep-stdin']:
        sys.exit(subprocess.Popen(windows_command(sys.argv[2:])).wait())
    sys.exit(subprocess.Popen(windows_command(sys.argv[1:]), stdin=subprocess.DEVNULL).wait())

from pathlib import Path
from typing import NoReturn

from agent_dev.adapters.windows_job import WindowsJob
from agent_dev.domain.errors import DomainError, ErrorCode


def unavailable() -> NoReturn:
    raise DomainError(ErrorCode.CAPABILITY_UNAVAILABLE,
                      '출력 pipe의 프로세스 소유권을 안전하게 확인할 수 없습니다.')


def spawn(command, keep_stdin=False, **kwargs):
    """Start ``command``; on Windows behind a gate so nothing runs before Job assignment.

    ``keep_stdin``: the caller writes the target's input through ``process.stdin`` (Windows:
    the gate byte goes first and the pipe stays open for the target).
    """
    if os.name != 'nt':
        return subprocess.Popen(command, **kwargs), None
    marker = ['--devroster-keep-stdin'] if keep_stdin else []
    # -E -s: the command's PYTHONPATH (a worktree's sitecustomize) does not run in the gate (T-148).
    kwargs['stdin'] = subprocess.PIPE
    process = subprocess.Popen([sys.executable, '-E', '-s', __file__, *marker, *command], **kwargs)
    job = None
    try:
        job = WindowsJob(process)
        gate = process.stdin
        if gate is None:
            unavailable()
        gate.write(b'\n')
        gate.flush()
        if not keep_stdin:
            gate.close()
        return process, job
    except BaseException:
        if job is not None:
            job.close()
        process.kill()
        process.wait()
        for pipe in (process.stdin, process.stdout, process.stderr):
            if pipe is not None:
                pipe.close()
        raise


def pipe_still_open(fd, sink=None):
    """Read residual bytes after the reader stopped (to ``sink``, else discarded); no expensive
    scan on EOF."""
    if sys.platform == 'win32':
        unavailable()
    os.set_blocking(fd, False)
    for _ in range(16):
        try:
            chunk = os.read(fd, 65536)
        except BlockingIOError:
            return True
        if not chunk:
            return False
        if sink is not None:
            sink(chunk)
    return True


def _mac_library():
    try:
        lib = ctypes.CDLL('/usr/lib/libproc.dylib')
        lib.proc_signal_with_audittoken.argtypes = [ctypes.c_void_p, ctypes.c_int]
        lib.proc_signal_with_audittoken.restype = ctypes.c_int
        lib.proc_pidinfo.argtypes = [ctypes.c_int, ctypes.c_int, ctypes.c_uint64,
                                    ctypes.c_void_p, ctypes.c_int]
        lib.proc_pidfdinfo.argtypes = [ctypes.c_int, ctypes.c_int, ctypes.c_int,
                                      ctypes.c_void_p, ctypes.c_int]
        lib.proc_listpids.argtypes = [ctypes.c_uint32, ctypes.c_uint32,
                                     ctypes.c_void_p, ctypes.c_int]
        return lib
    except (OSError, AttributeError):
        unavailable()


def _mac_info(lib, pid, flavor, size):
    buffer = ctypes.create_string_buffer(size)
    count = lib.proc_pidinfo(pid, flavor, 0, buffer, size)
    return buffer.raw[:count] if count > 0 else b''


def _mac_identity(lib, pid):
    raw = _mac_info(lib, pid, 17, 56)
    if len(raw) != 56:
        return None
    return struct.unpack_from('=Q', raw, 16)[0], struct.unpack_from('=i', raw, 32)[0]


def _mac_pipe(lib, pid, fd):
    buffer = ctypes.create_string_buffer(184)
    if lib.proc_pidfdinfo(pid, fd, 6, buffer, 184) != 184:
        return None
    flags = struct.unpack_from('=I', buffer.raw)[0]
    handle, peer = struct.unpack_from('=QQ', buffer.raw, 160)
    return flags, handle, peer


def _mac_cleanup(fd):
    if sys.platform != 'darwin':
        unavailable()
    lib = _mac_library()
    own = _mac_pipe(lib, os.getpid(), fd)
    if own is None:
        unavailable()
    if not own[2]:
        return
    target_handle = own[2]
    # Kernel pointer identity remains pinned by our open read endpoint.
    size = lib.proc_listpids(4, os.getuid(), None, 0)
    if size <= 0:
        unavailable()
    pids = (ctypes.c_int * (size // 4 + 64))()
    count = lib.proc_listpids(4, os.getuid(), pids, ctypes.sizeof(pids))
    if count <= 0:
        unavailable()
    for pid in pids[:count // 4]:
        if pid <= 0 or pid == os.getpid():
            continue
        identity = _mac_identity(lib, pid)
        bsd = _mac_info(lib, pid, 3, 136)
        if identity is None or len(bsd) != 136:
            continue
        values = struct.unpack_from('=12I', bsd)
        if values[3] != pid or values[5] != os.getuid():
            continue
        descriptors = _mac_info(lib, pid, 1, 8 * 8192)
        matched = False
        for offset in range(0, len(descriptors) - 7, 8):
            other_fd, kind = struct.unpack_from('=iI', descriptors, offset)
            if kind != 6:
                continue
            pipe = _mac_pipe(lib, pid, other_fd)
            if pipe is not None and pipe[0] & 2 and pipe[1] == target_handle:
                matched = True
                break
        if not matched or _mac_identity(lib, pid) != identity:
            continue
        # Signal syscall validates PID version atomically, blocking PID reuse.
        token = (ctypes.c_uint32 * 8)(0, values[5], values[6], values[7], values[8], pid, 0, identity[1])
        result = lib.proc_signal_with_audittoken(ctypes.byref(token), signal.SIGKILL)
        if result not in (0, errno.ESRCH):
            unavailable()


def _linux_cleanup(fd):
    if (sys.platform != 'linux' or not hasattr(os, 'pidfd_open')
            or not hasattr(signal, 'pidfd_send_signal')):
        unavailable()
    wanted = f'pipe:[{os.fstat(fd).st_ino}]'
    for candidate in Path('/proc').iterdir():
        if not candidate.name.isdigit() or int(candidate.name) == os.getpid():
            continue
        handle = None
        try:
            handle = os.pidfd_open(int(candidate.name))
            if candidate.stat().st_uid != os.getuid():
                continue
            for entry in (candidate / 'fd').iterdir():
                if os.readlink(entry) != wanted:
                    continue
                flags = next(line.split()[1] for line in (candidate / 'fdinfo' / entry.name).read_text(encoding="utf-8").splitlines()
                             if line.startswith('flags:'))
                if int(flags, 8) & os.O_ACCMODE == os.O_RDONLY:
                    continue
                signal.pidfd_send_signal(handle, signal.SIGKILL)
                break
        except (FileNotFoundError, ProcessLookupError, PermissionError):
            continue
        finally:
            if handle is not None:
                os.close(handle)


def cleanup_pipe(fd, sink=None):
    """End every writer still holding the pipe; returns only after end of file was read.
    ``sink`` receives the bytes read meanwhile (counted output, never silently dropped)."""
    deadline = time.monotonic() + 0.5
    while pipe_still_open(fd, sink):
        if sys.platform == 'darwin':
            _mac_cleanup(fd)
        elif sys.platform.startswith('linux'):
            _linux_cleanup(fd)
        else:
            unavailable()
        if time.monotonic() >= deadline:
            if pipe_still_open(fd, sink):
                unavailable()
            return
        time.sleep(.01)
