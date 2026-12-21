"""Worktree files that also have a name outside the worktrees (T-206).

Isolation judges a write by the path opened, so a hard link that was already in a worktree changes
the file outside too, whatever protects that file's own path. An isolated command cannot make such
a link itself (measured); one made outside is looked for just before each isolated run. A file is
named outside when fewer names than its link count are found in the worktrees. No rule can tell a
hard link, and a rule on its path is walked around by moving the folder it is in, so nothing runs.

Names are folder entries: each folder is read once, by device and inode (a worktree inside another
names nothing twice), never through a symbolic link.
"""

import errno
import os
import stat
import sys
import time
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field

FIND = "find . -type f -links +1"
# No name the project chose: one may hold a registered value, and each caller masks in its own way.
REFUSED = (
    "작업 폴더의 파일이 폴더 밖 파일과 이어져 있지 않은지 확인되지 않아 실행하지 않았습니다({reason}). 격리 안에서 고쳐도 밖의 원본이 "
    f"바뀔 수 있습니다. 작업 폴더에서 `{FIND}`로 찾아 복사본으로 바꾸고, 패키지는 지운 뒤 복제 방식"
    "(pnpm package-import-method=clone-or-copy, uv UV_LINK_MODE=clone)으로 다시 설치하세요."
)
SECONDS = 60  # for all the walks of one run (110,000 entries take 0.6 s, measured)
WALKS = 3  # a build may be linking its own files meanwhile: a walk that finds every name is enough
PAUSE = 0.2
GONE = frozenset({errno.ENOENT, errno.ENOTDIR, errno.ELOOP})


class Unsure(Exception):
    """The walk could not be finished: the reason, for the user."""


@dataclass
class Entry:
    links: int
    names: int


@dataclass
class Found:
    moved: bool = False  # a folder was moved or replaced meanwhile: this walk does not tell what it holds
    files: dict[tuple[int, int], Entry] = field(default_factory=dict[tuple[int, int], Entry])

    def add(self, info: os.stat_result) -> None:
        entry = self.files.setdefault((info.st_dev, info.st_ino), Entry(0, 0))
        entry.links = max(entry.links, info.st_nlink)
        entry.names += 1

    def short(self) -> int:
        """How many files have a name that was not found."""
        return sum(entry.names < entry.links for entry in self.files.values())


def problem(worktrees: Iterable[str], *, clock: Callable[[], float] = time.monotonic,
            pause: Callable[[float], object] = time.sleep) -> str:  # fmt: skip
    """Why an isolated command may not run in ``worktrees`` ("" when it may)."""
    roots = [str(root) for root in worktrees]
    if sys.platform == "win32" or not roots:
        return ""  # no isolation there
    end = clock() + SECONDS

    def tick() -> None:
        if clock() > end:
            raise Unsure(f"파일이 너무 많아 {SECONDS}초 안에 확인하지 못함")

    found = Found()
    try:
        for turn in range(WALKS):
            if turn:
                pause(PAUSE)
            found = walk(roots, tick)
            tick()  # the last folder may have taken long
            if not found.moved and not found.short():
                return ""
    except Unsure as exc:
        return str(exc)
    if found.moved:  # a name may be in what was not read
        return "확인하는 동안 작업 폴더의 폴더가 계속 바뀌어 확인을 끝내지 못함"
    return f"밖에도 이름이 있는 파일 {found.short()}개"


def walk(roots: Iterable[str], tick: Callable[[], None]) -> Found:
    found, seen = Found(), set[tuple[int, int]]()
    for root in roots:
        waiting: list[tuple[str, os.stat_result | None]] = [("", None)]
        while waiting:
            tick()
            relative, listed = waiting.pop()
            waiting += _folder(root, relative, listed, seen, found, tick)
    return found


def _folder(root: str, relative: str, listed: os.stat_result | None, seen: set[tuple[int, int]],
            found: Found, tick: Callable[[], None]) -> list[tuple[str, os.stat_result | None]]:  # fmt: skip
    """Counts the linked files of one folder; the folders in it."""
    if sys.platform == "win32":
        return []
    path, inner = os.path.join(root, relative) if relative else root, []
    try:
        opened = os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC)
    except OSError as exc:
        _unread(exc, path, listed)
        found.moved = found.moved or (listed is not None and exc.errno in GONE)
        return []
    try:
        here = os.fstat(opened)
        if listed is not None and not os.path.samestat(here, listed):
            found.moved = True
            return []
        if (here.st_dev, here.st_ino) in seen:
            return []
        seen.add((here.st_dev, here.st_ino))
        with os.scandir(opened) as entries:
            for entry in entries:
                tick()
                name = os.path.join(relative, entry.name)
                try:
                    info = entry.stat(follow_symlinks=False)
                except OSError as exc:
                    _unread(exc, path, here)
                    # A file gone meanwhile (builds do that all the time) is not looked for again.
                    found.moved = found.moved or entry.is_dir(follow_symlinks=False)
                    continue
                if stat.S_ISDIR(info.st_mode):
                    inner.append((name, info))
                elif stat.S_ISREG(info.st_mode) and info.st_nlink > 1:
                    found.add(info)
    except OSError as exc:
        _unread(exc, path, listed)
    finally:
        os.close(opened)
    return inner


def _unread(exc: OSError, path: str, info: os.stat_result | None) -> None:
    """Gone meanwhile, or another user's folder isolation cannot enter either: left out. One of this
    user's could be opened again from inside, and one that may be entered has files opened by name:
    what those hold has to be known. A worktree itself (``info`` not known) may only be missing: the
    other checks answer that."""
    if sys.platform == "win32" or exc.errno == errno.ENOENT or (info is not None and exc.errno in GONE):
        return
    if exc.errno in (errno.EACCES, errno.EPERM) and info is not None and info.st_uid != os.geteuid() and not os.access(path, os.X_OK):
        return
    raise Unsure("읽을 수 없는 폴더가 있음") from None
