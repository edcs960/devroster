"""A file's birth time on Linux, to tell a file from a new one that reuses its inode number.

Linux filesystems (ext4, XFS, Btrfs, overlayfs) hand a freed inode number to the next new file,
so device and inode alone cannot tell "the same folder" from "a folder made again at the same
path". macOS and Windows do not reuse them that way; there this returns None.
"""

from __future__ import annotations

import ctypes
import functools
import os
import sys

AT_FDCWD = -100
AT_SYMLINK_NOFOLLOW = 0x100
STATX_INO = 0x100
STATX_BTIME = 0x800


@functools.cache
def _statx():
    """libc's statx on Linux, or None (another system, or a libc without it)."""
    if sys.platform != "linux":
        return None
    try:
        call = ctypes.CDLL(None, use_errno=True).statx
    except (OSError, AttributeError):
        return None
    call.argtypes = [ctypes.c_int, ctypes.c_char_p, ctypes.c_int, ctypes.c_uint, ctypes.c_char_p]
    call.restype = ctypes.c_int
    return call


def born(path, *, follow: bool = True) -> tuple[int, int] | None:
    """(inode, birth time in ns) of ``path`` on Linux when the filesystem records one, else None.

    Asked by path (never opened: closing a file here would drop the POSIX locks SQLite holds on
    it in this process). ``follow=False`` describes a link itself, like ``os.lstat``.
    """
    call = _statx()
    if call is None:
        return None
    buffer = ctypes.create_string_buffer(256)  # struct statx
    flags = 0 if follow else AT_SYMLINK_NOFOLLOW
    if call(AT_FDCWD, os.fsencode(path), flags, STATX_INO | STATX_BTIME, buffer) != 0:
        return None
    raw = buffer.raw
    wanted = STATX_INO | STATX_BTIME
    if int.from_bytes(raw[0:4], sys.byteorder) & wanted != wanted:  # stx_mask
        return None
    inode = int.from_bytes(raw[32:40], sys.byteorder)  # stx_ino
    seconds = int.from_bytes(raw[80:88], sys.byteorder, signed=True)  # stx_btime
    return inode, seconds * 1_000_000_000 + int.from_bytes(raw[88:92], sys.byteorder)
