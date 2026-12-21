"""Paths an isolated command must not move, and checks on the folders it may write (T-108).

Renaming a folder above a protected path, or replacing a link on its way, takes the path out from
under its rule; a worktree moved away and replaced by a link would point the next command's
writes wherever the link points. These helpers find what to keep in place and what to refuse.
"""

from __future__ import annotations

import os
import re
import stat
import sys
import unicodedata
from pathlib import Path

from agent_dev.adapters.path_overlap import ASKS, DATA, holding, kernel_path, within
from agent_dev.adapters.sandbox_env import SHARED, SYSTEM_PARENTS

# The isolation's own folders (bwrap makes a fresh /tmp and /dev): a host folder bound there would show
# what they hide. /var/tmp is the host's and shared: folders below it are guarded.
ISOLATION_OWN = ("/tmp", "/private/tmp", "/dev")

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
    so the link's own path is kept as well as where it points (T-108). T-198 D3: a folder ``..``
    leaves after a link is on the way too (made a link, it moves where the path ends); a ``..`` in
    the path given, before any link, is not (DevRoster's own text, nothing inside can change it)."""
    path = Path(path).expanduser()
    current, links, pending, hops = Path(path.anchor), [], list(path.parts[1:]), 0
    while pending:
        part = pending.pop(0)
        if part in (".", ""):
            continue
        if part == "..":  # ``current`` has its links resolved already: its parent is the real one
            if hops and current != Path(current.anchor) and not alias(current):
                links.append(str(current))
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


def device(real: str) -> bool:
    """A character device in /dev (``~/.bash_history -> /dev/null``): nothing secret in it, and
    hiding it would take /dev/null from every command (T-197). One anywhere else (a name a command
    could replace) and anything unsure stay protected."""
    if not within(real, "/dev"):
        return False
    try:
        return stat.S_ISCHR(os.lstat(real).st_mode)  # ``real`` has its links resolved: not followed again
    except OSError:
        return False


def protect(paths, links) -> tuple:
    """Real paths of ``paths``; the links on their way are added to ``links``. A path that ends
    at a device is left out (``device``); its links are still kept in place."""
    return protect_split(paths, links, -1)[0]


def protect_split(paths, links, own_at: int) -> tuple[tuple, tuple]:
    """(``protect(paths, links)``, the same without what only the item at ``own_at`` gave): DevRoster's
    own CLI folder, protected by default, holds the AI CLI homes; that folder protected for another
    reason too (a start-up folder's link pointing there) may not hold one (T-198 D2). Told apart by
    where it came from, never by its name: one place may come from both."""
    return protect_from(paths, links, lambda index: index != own_at)


def protect_from(paths, links, chosen) -> tuple[tuple, tuple]:
    """(``protect(paths, links)``, the real paths the items at a ``chosen(index)`` place gave, even
    if another item gave them too): where a protected place came from, told by its place in the list."""
    found, picked = [], []
    for index, path in enumerate(paths):
        if path:
            real, met = walk(path)
            links += met
            if not device(real):
                found.append(real)
                picked += [real] if chosen(index) else []
    return tuple(dict.fromkeys(found)), tuple(dict.fromkeys(picked))


def pins(paths, links) -> tuple:
    """Folders above protected paths, and links on their way, that this user could rename or
    replace: renaming a folder above moves a protected path out from under its rule (T-108). The
    folders above a link on the way are kept too (T-198: moved, the link would be read elsewhere)."""
    found = dict.fromkeys(links)
    for path in (*paths, *links):
        for parent in Path(path).parents:
            if parent != Path(parent.anchor):
                found.setdefault(str(parent))
    return tuple(p for p in found if os.path.lexists(p) and changeable(os.path.dirname(p)))


def changeable(folder) -> bool:
    """Whether this user could rename what is in ``folder``: allowed now, or its owner (who may
    make it writable from inside, where its mode is not kept)."""
    if os.access(folder, os.W_OK):
        return True
    if sys.platform == "win32":
        return False
    try:
        return os.stat(folder).st_uid == os.getuid()
    except OSError:
        return False


def secret_links(home: Path, names, limit=SECRET_SCAN_LIMIT, depth=SECRET_SCAN_DEPTH, descend=None) -> list:
    """Links inside the secret folders: where they point is a secret too (read and write). Only
    the top ``depth`` levels and ``limit`` entries of each folder are looked at: keys and settings
    sit there, and some CLI homes hold thousands of small folders (spec_for runs per command).
    With ``descend``, a link to a folder it accepts (by where the link really goes) is looked into
    as well, within the same levels: an editor reads ``lua/settings.lua`` through ``lua`` (T-198)."""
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
                            if descend and level < depth and os.path.isdir(entry.path) and descend(os.path.realpath(entry.path)):
                                folders.append((entry.path, level + 1))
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
    path = Path(target)  # holding: the measure the overlap check uses (macOS ignores case, T-198)
    return len(path.parts) <= 2 or bool(holding([str(path)], [_real(k) for k in keep]))


def gone_on_way(links) -> str:
    """Why a run is refused when a folder a protected path's way leaves by ``..`` after a link is
    not there: it cannot be kept in place, and made later it would lead the path elsewhere (T-198)."""
    gone = next((link for link in links if not os.path.lexists(link)), "")
    return f"보호할 경로가 링크 뒤 '..'로 지나가는 폴더가 없어 그 자리를 고정할 수 없음: {gone}" if gone else ""


# Why something was left out of the isolation, said with the evidence (T-111). No absolute path:
# the evidence is stored and may be quoted in a pull request.
NOTE_TMP_LINKED = "임시 폴더(TMPDIR)가 홈 안에 있고 경로에 링크가 있어 격리 안에서 다시 열지 않음(쓰기가 막힐 수 있음)"
NOTE_TMP_PROTECTED = "임시 폴더(TMPDIR)가 보호하는 위치와 겹쳐 격리 안에서 다시 열지 않음(쓰기가 막힐 수 있음)"
WIDE_NAMED = 3
NOTE_WIDE_LINK = "비밀 폴더 안 링크 {name}는 가리키는 곳이 너무 넓어(최상위 폴더나 홈·작업 폴더를 담음) 가리지 않음"
NOTE_WIDE_RUN_LINK = "나중에 실행되는 폴더 안 링크 {name}는 가리키는 곳이 너무 넓어(최상위 폴더나 홈·작업 폴더를 담음) 쓰기를 막지 않음"
NOTE_LINUX_NETWORK = ("네트워크 허용 명령: Linux에서는 이 컴퓨터의 localhost 서비스(DevRoster 화면 서버·디버그 포트 포함)와 추상 유닉스 소켓"
                      "(X11, 추상 주소를 쓰는 세션 버스 등)에 닿을 수 있어, 디버거 연결·X11 입력으로 격리 밖에서 코드가 "
                      "실행될 수 있음")  # fmt: skip  (T-111 3b-0; their limit is a later task, T-140)
# T-198 D12: a rule named otherwise than the kernel names the place matches nothing (macOS).
NOTE_OTHER_NAME = ("여는 위치가 시스템이 쓰는 경로 이름과 다른 이름(/System/Volumes/Data/... 등)으로 지정되어 격리 안에서 쓰기·읽기가 "
                   "막힐 수 있음(그 위치를 시스템이 쓰는 이름으로 지정하면 이 이유로는 막히지 않음)")  # fmt: skip
OTHER_NAME = ("보호할 위치를 시스템이 쓰는 이름과 다른 이름으로 찾아 격리 규칙이 그 위치에 맞지 않음: {path} (시스템 이름 {kernel}). "
              "링크나 설정의 경로를 시스템 이름으로 바꾸세요")  # fmt: skip
DATA_NAME = ("보호할 위치가 데이터 볼륨(/System/Volumes/Data) 아래 이름이라 격리 규칙이 그 위치에 맞는지 확인할 수 없음: {path}. "
             "링크나 설정의 경로를 /Users/... 같은 시스템 이름으로 바꾸세요")  # fmt: skip
_PATH_PARAM = re.compile(r'\((?:subpath|literal|prefix) \(param "([^"]+)"\)\)')
NOTE_USER_TMP = "사용자 임시 폴더 위치를 알지 못해 Swift·Xcode 임시 폴더를 열지 않고 IDE 연동 토큰 보호가 빠짐"


def other_names(places) -> bool:
    """Whether a place opened again is named otherwise than the kernel names it (macOS): its
    allowance would not match (NOTE_OTHER_NAME)."""
    known: dict = {}
    return any(not _same(str(p), kernel_path(p, known=known)) for p in places if p)


def other_name(paths) -> str:
    """Why nothing may run when a protected path is named otherwise than the kernel names it
    (macOS: /System/Volumes/Data/private/... is /private/... to it); empty when none is. A rule
    carrying that name matches nothing, and the place would be read and written (measured, T-198
    D12). Refused rather than renamed: a renamed denial falls where the names found placed no rule
    and stops what was open (verification of the copies, four rounds). Case and Unicode form are
    not a difference here (the volume ignores both; a link by another case was denied, measured)."""
    if sys.platform != "darwin" or not ASKS:
        return ""  # elsewhere a rule matches the name given (a Linux folder named /System/Volumes/Data too)
    known: dict = {}
    for path in paths:
        kernel = kernel_path(path, known=known) if path else ""
        if path and not _same(str(path), kernel):
            return OTHER_NAME.format(path=path, kernel=kernel)
        # Below the data volume itself: a firmlink's end left unasked (/System/Volumes/Data/usr/local is
        # /usr/local) or a folder no protected path lives in; neither is taken for the kernel's name.
        if path and within(kernel, DATA):
            return DATA_NAME.format(path=path)
    return ""


def denied_paths(profile: str, params: dict) -> tuple:
    """The paths every denial of a rendered macOS ``profile`` is written with (a pattern is not a
    path): all of them must be the kernel's names, whichever list they came from (T-198 D12)."""
    lines = (line for line in profile.splitlines() if line.lstrip().startswith("(deny "))
    return tuple(dict.fromkeys(params[name] for line in lines for name in _PATH_PARAM.findall(line)))


def _same(a: str, b: str) -> bool:
    return unicodedata.normalize("NFC", a).casefold() == unicodedata.normalize("NFC", b).casefold()


def secret_targets(linked, links, keep, home, strict=(), opened=(), note=NOTE_WIDE_LINK) -> tuple[list, list]:
    """(targets hidden, notes): where each link in a secret folder points, but a target too wide
    to hide (too_wide), noted by the link's name in the home (never where it points). A link in a
    ``strict`` folder (read later by a shell or at login) keeps a target holding a worktree or an
    ``opened`` place (the project's cache and temporary folder): the run is then refused rather
    than those files read by the user's next shell (T-197)."""
    targets, names = [], []
    for link in linked:
        found = protect([link], links)
        start_up = any(within(link, s) for s in strict)
        # A start-up link to a target holding a worktree stays (even a top folder): the run is refused then
        kept = [t for t in found if not too_wide(t, keep[:1] if start_up else keep)
                or (start_up and holding([t], [*map(_real, keep[1:]), *opened]))]  # fmt: skip
        if len(kept) < len(found):
            names.append("~/" + Path(os.path.relpath(link, home)).as_posix())
        targets += kept
    # One note however many: the list stays short enough to be shown whole (the first few named).
    shown = ", ".join(names[:WIDE_NAMED]) + (f" 외 {len(names) - WIDE_NAMED}개" if len(names) > WIDE_NAMED else "")
    return targets, [note.format(name=shown)] if names else []


def missing_guards(paths, opened, homes, covered) -> list:
    """Linux (T-111): bwrap cannot bind a protected path that does not exist yet (a link's target
    made later), so the nearest folder that does is bound read-only and nothing is made there from
    inside. Left out, a documented limit: a folder in a home (already read-only), a top or shared
    folder (/tmp, /var/tmp, /home, /mnt...) or one in the isolation's own /tmp or /dev (a host folder
    bound there would show what it hides), one holding a folder the command writes (its
    worktree, cache, temporary folder, an AI CLI home) and one already bound or hidden."""
    found = []
    for path in paths:
        folder = Path(path)
        if os.path.lexists(folder):
            continue
        while not os.path.lexists(folder) and folder != folder.parent:
            folder = folder.parent
        place = str(folder)
        if (len(folder.parts) <= 2 or any(under(place, s) for s in ISOLATION_OWN) or place in SHARED
                or place in SYSTEM_PARENTS or not folder.is_dir()
                or folder.is_symlink() or any(under(place, h) for h in homes)
                or any(under(o, place) for o in opened if o) or any(under(place, c) for c in covered)):  # fmt: skip
            continue
        found.append(place)
    return list(dict.fromkeys(found))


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
