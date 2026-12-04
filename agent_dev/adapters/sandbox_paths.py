"""Paths an isolated command must not move, and checks on the folders it may write (T-108).

Renaming a folder above a protected path, or replacing a link on its way, takes the path out from
under its rule; a worktree moved away and replaced by a link would point the next command's
writes wherever the link points. These helpers find what to keep in place and what to refuse.
"""

from __future__ import annotations

import os
from pathlib import Path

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


# Why something was left out of the isolation, said with the evidence (T-111). No absolute path:
# the evidence is stored and may be quoted in a pull request.
NOTE_TMP_LINKED = "임시 폴더(TMPDIR)가 홈 안에 있고 경로에 링크가 있어 격리 안에서 다시 열지 않음(쓰기가 막힐 수 있음)"
WIDE_NAMED = 3
NOTE_WIDE_LINK = "비밀 폴더 안 링크 {name}는 가리키는 곳이 너무 넓어(최상위 폴더나 홈·작업 폴더를 담음) 가리지 않음"
NOTE_LINUX_NETWORK = ("네트워크 허용 명령: Linux에서는 이 컴퓨터의 localhost 서비스(디버그 포트 포함)와 추상 유닉스 소켓"
                      "(X11, 추상 주소를 쓰는 세션 버스 등)에 닿을 수 있어, 디버거 연결·X11 입력으로 격리 밖에서 코드가 "
                      "실행될 수 있음")  # fmt: skip  (T-111 3b-0; their limit is a later task, T-140)
NOTE_USER_TMP = "사용자 임시 폴더 위치를 알지 못해 Swift·Xcode 임시 폴더를 열지 않고 IDE 연동 토큰 보호가 빠짐"


def reopen_temporary(temporary, raw, homes) -> tuple[tuple, str]:
    """(the temporary folder to write again inside the home, note): only when it is in the home and
    no link on its way could have been put there from inside (moved away and replaced, it would
    open whatever the link points at)."""
    if not any(Path(temporary).is_relative_to(h) for h in homes):
        return (), ""
    if worktree_problem(os.path.abspath(raw)):
        return (), NOTE_TMP_LINKED
    return (temporary,), ""


def secret_targets(linked, links, keep, home) -> tuple[list, list]:
    """(targets hidden, notes): where each link in a secret folder points, but a target too wide
    to hide (too_wide), noted by the link's name in the home (never where it points)."""
    targets, names = [], []
    for link in linked:
        found = protect([link], links)
        kept = [t for t in found if not too_wide(t, keep)]
        if len(kept) < len(found):
            names.append("~/" + Path(os.path.relpath(link, home)).as_posix())
        targets += kept
    # One note however many: the list stays short enough to be shown whole (the first few named).
    shown = ", ".join(names[:WIDE_NAMED]) + (f" 외 {len(names) - WIDE_NAMED}개" if len(names) > WIDE_NAMED else "")
    return targets, [NOTE_WIDE_LINK.format(name=shown)] if names else []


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


def _resolved(path) -> str:
    return str(Path(path).expanduser().resolve())


def _unique(paths) -> tuple:
    return tuple(dict.fromkeys(_resolved(p) for p in paths if p))


def _cli_input(raw: Path, cli: Path) -> bool:
    """A file DevRoster made for one CLI call in its CLI folder: cli/claude-settings/<file> or
    cli/gemini-run/<16 hex>/<file> (the folder name as run_folder makes it)."""
    if raw.parent.name == "claude-settings" and Path(_resolved(raw.parent)) == cli / "claude-settings":
        return True
    call = raw.parent
    return (call.parent.name == "gemini-run" and len(call.name) == 16 and all(c in "0123456789abcdef" for c in call.name)
            and Path(_resolved(call.parent)) == cli / "gemini-run")  # fmt: skip


def cli_places(management, app_home, app_kept, readable, protected_read, opened=()) -> tuple:
    """T-73: (app_home, app_kept, readable, why refused) as real paths, checked before they are
    opened: the home is a real folder of this user right under DevRoster's CLI folder; each kept
    file is a real file inside it reached through no link (a link put there by an earlier run
    would point the rules at something else); a readable place overlaps no protected place and
    nothing written (the CLI home, worktrees, caches, temporary folders): inside a written folder
    it could be moved away and back, around one it would be written again by the deeper bind."""
    cli = Path(_resolved(Path(management) / "cli"))
    app, kept = "", ()
    if app_home:
        raw = Path(os.path.abspath(app_home))  # not resolved: a link is refused, never followed
        if Path(_resolved(raw.parent)) != cli or raw.is_symlink() or not raw.is_dir() or worktree_problem(raw, cli):
            return "", (), (), f"{raw}: AI CLI 홈이 DevRoster CLI 폴더 바로 아래의 실제 폴더가 아님"
        app = str(cli / raw.name)
        if any(under(p, app) for p in protected_read if p != str(cli)):  # reopening it would open them too
            return "", (), (), f"{app}: AI CLI 홈 안에 보호 위치가 있음"
        found = []
        for item in app_kept:
            path = Path(os.path.abspath(item))
            inside = path.is_relative_to(raw) and path != raw
            if not inside or worktree_problem(path, raw) or path.is_symlink() or not path.is_file():
                return "", (), (), f"{path}: AI CLI 홈 안 DevRoster 파일이 홈 안의 실제 파일이 아님"
            found.append(str(Path(app) / path.relative_to(raw)))
        kept = _unique(found)
    # Claude's settings file (1b-2 decision 1) and a Gemini call's input files (T-73 1c-0: policy,
    # settings, ignore list in cli/gemini-run/<call>) stay in DevRoster's CLI folder, outside every
    # CLI home, so no isolated CLI writes them: read again as those exact real files only.
    settings = set()
    for item in readable:
        raw = Path(os.path.abspath(item))
        if _cli_input(raw, cli):
            info = os.lstat(raw) if os.path.lexists(raw) else None
            if (raw.is_symlink() or raw.parent.is_symlink() or info is None or not raw.is_file()
                    or info.st_nlink > 1):  # fmt: skip
                return "", (), (), f"{raw}: DevRoster가 만든 CLI 입력 파일이 실제 파일이 아님"
            settings.add(_resolved(raw))
    places = _unique(_resolved(p) for p in readable)
    for place in places:
        if not os.path.exists(place):
            return "", (), (), f"{place}: 읽기를 다시 허용할 위치가 없음"
        if place in settings:
            if any(under(p, place) or under(place, p) for p in protected_read if p != str(cli)):
                return "", (), (), f"{place}: 읽기를 다시 허용할 위치가 보호 위치와 겹침"
        elif under(place, str(cli)) or any(under(p, place) or under(place, p) for p in protected_read):
            return "", (), (), f"{place}: 읽기를 다시 허용할 위치가 보호 위치와 겹침"
        if any(under(w, place) or under(place, w) for w in (*opened, *((app,) if app else ())) if w):
            return "", (), (), f"{place}: 읽기를 다시 허용할 위치가 쓰는 위치와 겹침"
    return app, kept, places, ""
