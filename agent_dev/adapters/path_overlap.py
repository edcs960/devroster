"""Whether one path is or lies in another: by the text (case folded where volumes ignore case)
and by the folder itself, so the same folder under another name (a macOS firmlink such as
/System/Volumes/Data/Users, a Linux bind mount) is caught too (T-197)."""

from __future__ import annotations

import functools
import os
import stat
import sys
from pathlib import Path

if sys.platform == "darwin":  # F_GETPATH: the name the kernel gives an open folder (T-198 D12)
    import fcntl

ASKS = sys.platform == "darwin"  # fixed when loaded: a test setting sys.platform elsewhere has no fcntl.F_GETPATH
DATA = "/System/Volumes/Data"  # macOS: the data volume, whose folders are firmlinked to /Users, /private, ...
_OPEN = os.O_RDONLY | getattr(os, "O_DIRECTORY", 0) | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)


def kernel_path(path, *, opener=os.open, known: dict | None = None) -> str:
    """macOS: ``path`` as the kernel names it, so a sandbox rule written with it matches. A rule
    written with another name of the same folder (/System/Volumes/Data/private/... for
    /private/...) matches nothing: the place it protects is read and written (measured, T-198
    D12). The nearest real folder above the last name is opened and asked its name; the rest
    follows as written, so the last name is never opened (a protected folder itself: no privacy
    prompt, no file, FIFO or device opened) and a link at the end stays where it lies. The part
    above the last name is taken to be a real path already (links resolved). Elsewhere: as is.
    ``known`` keeps the folders already asked within one rendering."""
    text = str(path)
    if sys.platform != "darwin" or not ASKS or not os.path.isabs(text):
        return text
    known = {} if known is None else known
    folder, last = os.path.split(text.rstrip(os.sep) or os.sep)
    rest = [last] if last else []
    while True:
        named = _folder_name(folder, opener, known)
        if named is not None:
            break
        folder, name = os.path.split(folder)
        rest.insert(0, name)
    if named == DATA and rest:  # a firmlink itself (/System/Volumes/Data/Users): its own name is /Users
        inner = _folder_name(os.path.join(folder, rest[0]), opener, known)
        if inner is not None:
            named, rest = inner, rest[1:]
    return os.path.join(named, *rest)


def _folder_name(folder: str, opener, known: dict) -> str | None:
    """The kernel's name of ``folder`` when it is a real folder (not a link) that opens; None
    otherwise. The root always has one."""
    if sys.platform != "darwin":
        return folder
    if folder in known:
        return known[folder]
    named = None
    try:
        if stat.S_ISDIR(os.lstat(folder).st_mode):
            fd = opener(folder, _OPEN)
            try:
                named = os.fsdecode(fcntl.fcntl(fd, fcntl.F_GETPATH, bytes(1024)).split(b"\0", 1)[0]) or None
            finally:
                os.close(fd)
    except (OSError, ValueError):
        named = None
    if named is None and folder == os.path.dirname(folder):
        named = folder  # the root: never above it
    known[folder] = named
    return named


def within(path, folder) -> bool:
    """``path`` is ``folder`` or lies in it, by its text. macOS volumes ignore case by default: there
    the case is folded (on a volume that does not, this only refuses more, T-197)."""
    return _under(_text(path), _text(folder))


def _text(path) -> str:
    return _folded(path if isinstance(path, str) else str(path), sys.platform == "darwin")


@functools.lru_cache(maxsize=8192)  # one judgement compares the same few hundred paths many times (T-198 PR③a)
def _folded(path: str, fold: bool) -> str:
    text = str(Path(path))  # by parts, as Path.is_relative_to (faster)
    return text.casefold() if fold else text


def _under(path: str, folder: str) -> bool:
    return path == folder or path.startswith(folder if folder.endswith(os.sep) else folder + os.sep)


def _id(text: str, follow: bool):
    try:
        info = os.stat(text) if follow else os.lstat(text)
    except (OSError, ValueError):
        return None
    return info.st_dev, info.st_ino


def _ids(path, known: dict, follow: bool) -> tuple:
    """(device, inode) of ``path`` and each of its folders that exists (the same folder under
    another name: a macOS firmlink such as /System/Volumes/Data/Users, a Linux bind mount). A
    link at the end is followed only with ``follow``: where a link lies is not where it points."""
    text = str(Path(path))
    if not follow and ("at", text) not in known:
        known["at", text] = _id(text, False)
    found = [_followed(text, known) if follow else known["at", text]]
    while (parent := os.path.dirname(text)) != text:
        text = parent
        if text not in known:
            known[text] = _id(text, True)
        found.append(known[text])
    return tuple(found)


def _followed(text: str, known: dict):
    if text not in known:
        known[text] = _id(text, True)
    return known[text]


def nested(paths, folders, known: dict | None = None) -> list:
    """Those of ``paths`` that are or lie in one of ``folders`` (by text, or by the folder itself;
    a path that is a link: by where the link lies). ``known``: what was looked up, shared by calls
    made together (T-198 PR③a: one judgement asks the same folders many times)."""
    folders, known = [str(f) for f in folders], {} if known is None else known
    own = {_followed(f, known) for f in folders} - {None}
    return [p for p in paths if any(within(p, f) for f in folders) or own.intersection(_ids(p, known, False))]


def holding(folders, paths, known: dict | None = None) -> list:
    """Those of ``folders`` that are or hold one of ``paths`` (by text, or by the folder itself)."""
    paths, known = [str(p) for p in paths], {} if known is None else known
    held = set().union(*(_ids(p, known, True) for p in paths)) - {None}
    return [f for f in folders if any(within(p, f) for p in paths) or _followed(str(f), known) in held]


def pairs(paths, folders, known: dict | None = None, *, follow: bool = False) -> list:
    """(path, folder) for each of ``paths`` that is or lies in each of ``folders``, by text or by the
    folder itself, every path's folders looked up once for all of ``folders`` (T-198 PR③a: a row
    comparing many places with many in one call). A link at the end of a path: where it lies, or
    with ``follow`` where it points. ``nested`` is (``follow`` off) and ``holding`` is (on) this,
    told only whether a pair was found."""
    folders, known = [str(f) for f in folders], {} if known is None else known
    own = [(f, _followed(f, known)) for f in folders]
    found = []
    for path in paths:
        ids = set(_ids(path, known, follow)) - {None}
        found += [(path, f) for f, i in own if within(path, f) or i in ids]
    return found


def overlap_test(protected):
    """A test whether a path is, lies in or holds one of ``protected``; each protected path's
    folders are looked up once, not again for every path tested (a link at the end of the tested
    path is taken where it lies)."""
    texts, known = [str(p) for p in protected], {}
    folded = [_text(t) for t in texts]
    own = {_id(t, True) for t in texts} - {None}
    held = set().union(*(_ids(t, known, True) for t in texts)) - {None}

    def test(path) -> bool:
        path, text = str(path), _text(path)
        return (any(_under(text, t) or _under(t, text) for t in folded) or bool(own.intersection(_ids(path, known, False)))
                or _id(path, True) in held)  # fmt: skip

    return test
