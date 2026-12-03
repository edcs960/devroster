"""Paths an isolated command must not move, and checks on the folders it may write (T-108).

Renaming a folder above a protected path, or replacing a link on its way, takes the path out from
under its rule; a worktree moved away and replaced by a link would point the next command's
writes wherever the link points. These helpers find what to keep in place and what to refuse.
"""

from __future__ import annotations

import os
from pathlib import Path

MAX_LINKS = 40  # links followed on one path (the system's own limit is about this)
SECRET_SCAN_LIMIT = 500  # entries looked at in each secret folder for links
SECRET_SCAN_DEPTH = 2  # levels: ~/.aws/credentials, ~/.ssh/keys/id (deeper ones are not looked at)


def _real(path) -> str:
    return str(Path(path).expanduser().resolve())


def alias(path: Path) -> bool:
    """macOS /tmp, /var and /etc: links right under / that only an administrator can change."""
    return path.parent == Path(path.anchor)


def walk(path) -> tuple:
    """(real path, links met on the way). Whoever may write a link's folder can replace the link,
    so the link's own path is kept as well as where it points (T-108)."""
    path = Path(path).expanduser()
    current, links, pending, hops = Path(path.anchor), [], list(path.parts[1:]), 0
    while pending:
        part = pending.pop(0)
        if part in (".", ""):
            continue
        if part == "..":  # ``current`` has its links resolved already: its parent is the real one
            current = current.parent
            continue
        step = current / part
        if step.is_symlink() and hops < MAX_LINKS:
            # One link at a time: a chain a -> b -> c has b on the way too, and b can be replaced.
            hops += 1
            if not alias(step):
                links.append(str(step))
            target = Path(os.readlink(step))
            target = target if target.is_absolute() else step.parent / target
            current, pending = Path(target.anchor), [*target.parts[1:], *pending]
            continue
        current = step
    return os.path.realpath(current), links  # a loop the user made ends here, not in an error


def protect(paths, links) -> tuple:
    """Real paths of ``paths``; the links on their way are added to ``links``."""
    found = []
    for path in paths:
        if path:
            real, met = walk(path)
            found.append(real)
            links += met
    return tuple(dict.fromkeys(found))


def pins(paths, links) -> tuple:
    """Folders above protected paths, and links on their way, that this user could rename or
    replace: renaming a folder above moves a protected path out from under its rule (T-108)."""
    found = dict.fromkeys(links)
    for path in paths:
        for parent in Path(path).parents:
            if parent != Path(parent.anchor):
                found.setdefault(str(parent))
    return tuple(p for p in found if os.path.lexists(p) and os.access(os.path.dirname(p), os.W_OK))


def secret_links(home: Path, names, limit=SECRET_SCAN_LIMIT, depth=SECRET_SCAN_DEPTH) -> list:
    """Links inside the secret folders: where they point is a secret too (read and write). Only
    the top ``depth`` levels and ``limit`` entries of each folder are looked at: keys and settings
    sit there, and some CLI homes hold thousands of small folders (spec_for runs per command)."""
    found = []
    for name in names:
        seen, folders = 0, [(str(home / name), 1)]
        while folders and seen < limit:
            folder, level = folders.pop()
            try:
                with os.scandir(folder) as entries:
                    for entry in entries:
                        seen += 1
                        if entry.is_symlink():
                            found.append(Path(entry.path))
                        elif level < depth and entry.is_dir(follow_symlinks=False):
                            folders.append((entry.path, level + 1))
                        if seen >= limit:
                            break
            except OSError:
                continue
    return found


def too_wide(target, keep) -> bool:
    """A link in a secret folder that points at /, a top folder (/usr, /Applications) or a folder
    holding the home or a worktree: hiding all of that would break every command, so it is left
    out (the secret folder itself stays hidden)."""
    path = Path(target)
    return len(path.parts) <= 2 or any(Path(_real(k)).is_relative_to(path) for k in keep)


def worktree_problem(path, root=None) -> str:
    """Why a writable worktree may not be opened: DevRoster made it a real folder of this user
    under the worktree root, so a link on its way, another owner or another place means it was
    replaced from inside an earlier command (T-108)."""
    path = Path(path)
    start = Path(path.anchor) if root is None else Path(os.path.realpath(root))
    if not path.is_relative_to(start):
        return "정해진 위치 밖"
    # Only the steps an isolated command could have made: the worktree root itself may sit behind
    # a link the user made (a cache on another disk, /home on Silverblue).
    current = start
    for part in path.parts[len(start.parts):]:
        current = current / part
        if current.is_symlink() and not alias(current):
            return f"경로에 링크가 있음: {current}"
    getuid = getattr(os, "getuid", None)  # Windows has no owner ids (and no isolation)
    if os.path.lexists(path) and getuid is not None and path.lstat().st_uid != getuid():
        return "소유자가 다름"
    return ""


def under(path, folder) -> bool:
    return path == folder or Path(path).is_relative_to(folder)
