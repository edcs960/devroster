"""Remove one item under a base folder without ever following a link on the way (T-31).

POSIX walks with ``dir_fd`` and ``O_NOFOLLOW``, so a parent swapped for a link between the check
and the removal is never entered; Windows checks every parent and removes a junction only.
"""

import os
import shutil
import stat
import sys
from pathlib import Path

from agent_dev.adapters.dependency_links import is_link


def _writable_retry(function, path, _error):
    os.chmod(path, stat.S_IWRITE)  # a read-only file on Windows
    function(path)


def remove(base, relative):
    """Remove ``base/relative`` without ever following a link on the way (POSIX: dir_fd)."""
    parts = Path(relative).parts
    if not parts or ".." in parts or Path(relative).is_absolute() or Path(relative).drive or Path(relative).root:
        raise OSError(f"not inside: {relative}")
    if os.name == "nt":
        path = Path(base, *parts)
        for parent in path.relative_to(base).parents:
            if str(parent) != "." and is_link(Path(base) / parent):
                raise OSError(f"goes through a link: {relative}")
        if is_link(path):
            try:
                os.unlink(path)
            except OSError:
                os.rmdir(path)
        elif path.is_dir():
            if sys.version_info >= (3, 12):
                shutil.rmtree(path, onexc=_writable_retry)
            else:
                shutil.rmtree(path, onerror=_writable_retry)  # Python 3.11
        elif os.path.lexists(path):
            os.chmod(path, stat.S_IWRITE)
            os.unlink(path)
        return
    flags = os.O_RDONLY | os.O_DIRECTORY | getattr(os, "O_NOFOLLOW", 0)
    fd = os.open(base, flags)
    try:
        for part in parts[:-1]:
            try:
                child = os.open(part, flags, dir_fd=fd)
            except FileNotFoundError:
                return
            os.close(fd)
            fd = child
        try:
            info = os.stat(parts[-1], dir_fd=fd, follow_symlinks=False)
        except FileNotFoundError:
            return
        if stat.S_ISDIR(info.st_mode):
            shutil.rmtree(parts[-1], dir_fd=fd)
        else:
            os.unlink(parts[-1], dir_fd=fd)
    finally:
        os.close(fd)
