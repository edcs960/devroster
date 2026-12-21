"""Whether code the preview capture runs sits where isolated code could change it (T-194 D11).

One rule: a path is refused when any entry on it (from below ``/`` down to the path) could be
renamed, removed or made again by the code inside the isolation, when the file's own bytes could be
written by it, or when a folder target holds a place the isolation writes again. "Could" needs both
this user's rights and the isolation policy not stopping it (``sandbox_view``). ``changeable`` is a
pure function: the policy view, the folders opened again, the user and what the file system shows
are all given to it.
"""

from __future__ import annotations

import itertools
import os
import stat
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from pathlib import Path, PurePath

from agent_dev.adapters.sandbox_view import CONTENT, ENTRY, FILE, FOLDER, PROBE_NAME, folded

WALK_LIMIT = 200_000  # entries below a folder target looked at before giving up (refused)


@dataclass(frozen=True)
class Seen:
    exists: bool
    kind: str = FILE  # FILE or FOLDER (a link is seen as itself, a file)
    owner: int | None = None
    writable: bool = False  # this user may write it (``access(W_OK)``)
    sticky: bool = False
    link: bool = False


MISSING = Seen(False)


def probe(path) -> Seen:
    """What the file system shows of ``path`` itself (a link is not followed)."""
    try:
        info = os.lstat(path)
    except OSError:
        return MISSING
    kind = FOLDER if stat.S_ISDIR(info.st_mode) else FILE
    writable = not stat.S_ISLNK(info.st_mode) and os.access(path, os.W_OK)
    return Seen(True, kind, getattr(info, "st_uid", None), writable, bool(info.st_mode & stat.S_ISVTX),
                stat.S_ISLNK(info.st_mode))  # fmt: skip


def below(folder) -> Iterable[str]:
    """Every entry under ``folder``, links not followed (D11 (1) for what lies inside, O-1). A folder
    that cannot be listed raises: what is not seen is never passed."""
    def failed(error: OSError):
        raise error

    for root, folders, files in os.walk(folder, followlinks=False, onerror=failed):
        for name in (*folders, *files):
            yield os.path.join(root, name)


def listed(folder) -> Iterable[str]:
    """The entries right inside ``folder`` (a ``PATH`` entry: only what is run from it, T-194 I-4)."""
    with os.scandir(folder) as entries:
        return [entry.path for entry in entries]


def _changes(parent: Seen, uid, item: str, seen: Seen, *, view, frame) -> bool:
    """(1) The entry ``item`` may be renamed, removed or made again from inside."""
    if not (parent.writable or (uid is not None and parent.owner == uid)):
        return False
    if parent.sticky and parent.owner != uid and seen.owner != uid:
        return False  # a sticky folder of someone else: only one's own entries change
    return frame.holds(item) or not view(item, seen.kind or FILE, ENTRY)


def _writes(path: str, seen: Seen, uid, *, view, frame) -> bool:
    """(2) The bytes of ``path`` (a file) or a new entry in it (a folder) may be written from inside."""
    if not (seen.writable or (uid is not None and seen.owner == uid)):  # an owner may change the mode first
        return False
    if frame.holds(path):
        return True
    if seen.kind == FOLDER:
        inside = os.path.join(path, PROBE_NAME)
        return not (view(inside, FILE, ENTRY) and view(inside, FOLDER, ENTRY))
    return not view(path, FILE, CONTENT)


def stopped_inside(folder: str, view) -> bool:
    """The policy stops every new entry in ``folder`` and the bytes of a file there. A folder rule
    alone does not (macOS always denies folder entries by kind, yet files in them stay writable,
    T-194 I-1): only then are the folder's contents left unwalked."""
    inside = os.path.join(folder, PROBE_NAME)
    return all(view(inside, kind, op) for kind, op in ((FILE, ENTRY), (FILE, CONTENT), (FOLDER, ENTRY)))


def changeable(path, *, view: Callable, reopened, uid, probe: Callable = probe,
               below: Callable | None = None, always: bool = False) -> tuple[bool, str]:  # fmt: skip
    """(True, why) when isolated code could change what runs from ``path`` (an absolute real path).
    ``below`` walks a folder target the policy leaves open inside; ``always`` walks it anyway (a
    ``PATH`` entry: its few entries, links included, are what runs)."""
    path = str(path)
    if not PurePath(path).is_absolute():
        return True, "절대 경로가 아님"
    if reopened.holds(path):
        return True, "격리가 다시 쓰는 폴더 안"
    parts = Path(path).parts
    chain = [os.path.join(*parts[: i + 1]) for i in range(len(parts))]
    seen_parent = probe(chain[0])
    for item in chain[1:]:
        seen = probe(item)
        if not seen.exists:
            return True, f"없는 경로: {item}"
        if _changes(seen_parent, uid, item, seen, view=view, frame=reopened):
            return True, f"격리 안 코드가 바꿀 수 있는 항목: {item}"
        seen_parent = seen
    target = seen_parent
    if _writes(path, target, uid, view=view, frame=reopened):
        return True, f"격리 안 코드가 쓸 수 있음: {path}"
    if target.kind == FOLDER:
        if reopened.holds_below(path):
            return True, f"격리가 다시 쓰는 자리가 안에 있음: {path}"
        if below is not None and (always or not stopped_inside(path, view)):
            return _inside(path, target, uid, view=view, frame=reopened, probe=probe, below=below)
    return False, ""


def _inside(folder: str, seen: Seen, uid, *, view, frame, probe, below) -> tuple[bool, str]:
    """A folder target that passed by rights, not by the policy: what lies under it (O-1)."""
    parents = {folder: seen}
    try:
        items = list(itertools.islice(below(folder), WALK_LIMIT + 1))
    except OSError:
        return True, f"안의 항목을 읽지 못함: {folder}"
    if len(items) > WALK_LIMIT:
        return True, f"안의 항목이 너무 많아 확인하지 못함: {folder}"
    for item in items:
        seen_item = probe(item)
        parent = parents.get(os.path.dirname(item)) or probe(os.path.dirname(item))
        if _changes(parent, uid, item, seen_item, view=view, frame=frame) or \
                _writes(item, seen_item, uid, view=view, frame=frame):  # fmt: skip
            return True, f"격리 안 코드가 바꿀 수 있는 항목: {item}"
        if seen_item.kind == FOLDER:
            parents[item] = seen_item
        if seen_item.link:  # what a link inside leads to runs too (J-1); its target, judged as a path
            target = os.path.realpath(item)
            if target != folder and not target.startswith(folder.rstrip(os.sep) + os.sep):
                judge = changeable if os.path.lexists(target) else could_be_made
                changed, why = judge(target, view=view, reopened=frame, uid=uid, probe=probe)
                if changed:
                    return True, why
    return False, ""


def could_be_made(path, *, view: Callable, reopened, uid, probe: Callable = probe) -> tuple[bool, str]:
    """(True, why) when isolated code could make ``path``, a name that does not exist (a link whose
    target is gone: a removed app's link is common in ``/usr/local/bin``, K-1/L-1). The entries down
    to the nearest existing folder are judged as in ``changeable``; then only the first missing
    name is asked about, by its own name: could it be made there? What else lies in that folder
    does not matter (nothing of it runs)."""
    path = str(path)
    if reopened.holds(path):
        return True, "격리가 다시 쓰는 폴더 안"
    parts = Path(path).parts
    chain = [os.path.join(*parts[: i + 1]) for i in range(len(parts))]
    seen_parent = probe(chain[0])
    for item in chain[1:]:
        seen = probe(item)
        if not seen.exists:
            maker = seen_parent.kind == FOLDER and (seen_parent.writable or (uid is not None and seen_parent.owner == uid))
            if maker and not all(view(item, kind, ENTRY) for kind in (FILE, FOLDER)):  # held names: above
                return True, f"격리 안 코드가 만들 수 있는 이름: {item}"
            return False, ""
        if _changes(seen_parent, uid, item, seen, view=view, frame=reopened):
            return True, f"격리 안 코드가 바꿀 수 있는 항목: {item}"
        seen_parent = seen
    return changeable(path, view=view, reopened=reopened, uid=uid, probe=probe)  # made meanwhile: as it is


def true_case(path) -> str:
    """``path`` with each name as the folder lists it (macOS volumes mostly ignore case, N-4/O-2):
    a value written in another case is judged and passed by its real names."""
    path = str(path)
    parts = Path(path).parts
    if not parts:
        return path
    result = parts[0]
    for name in parts[1:]:
        try:
            names = os.listdir(result)
        except OSError:
            return os.path.join(result, *parts[len(Path(result).parts):])
        if name not in names:
            same = [n for n in names if folded(n) == folded(name)]
            name = same[0] if len(same) == 1 else name
        result = os.path.join(result, name)
    return result


def module_root(module) -> str:
    """The outermost ``node_modules`` folder above the module's real path, else the module folder."""
    real = Path(os.path.realpath(module))
    for index, part in enumerate(real.parts):
        if part == "node_modules":
            return str(Path(*real.parts[: index + 1]))
    return str(real if real.is_dir() else real.parent)
