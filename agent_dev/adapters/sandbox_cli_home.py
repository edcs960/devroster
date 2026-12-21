"""An AI CLI's own home inside the isolation (T-73, D-33).

The home is DevRoster's CLI folder for that tool (its login refreshes there); it is opened again
inside the hidden CLI folder, the files DevRoster keeps in it stay read-only. With ``app_own``
(Claude, 1b-2) the home is narrowed: every task shares one home, so in isolation the CLI reads it,
writes only its login files (a rename next to them) and the session folder of the folder it works
in; every other folder in the home (other tasks' sessions, todos, file history, shell
snapshots...) and the prompt history are hidden: denied on macOS, empty and thrown away on Linux.
Which other places Claude writes is measured in stage 2 and the lists here completed then.
"""

from __future__ import annotations

import json
import os
import re
import stat
from pathlib import Path

from agent_dev.adapters import sandbox_ipc
from agent_dev.adapters.sandbox_paths import under
from agent_dev.core.cli_home import read_private, valid_context_name

SESSIONS = "projects"
HIDDEN = (SESSIONS, "todos", "file-history", "session-env", "shell-snapshots", "debug", "plans", "statsig")
HIDDEN_FILES = ("history.jsonl", "CLAUDE.md")  # every task's prompts; the user memory every run would load
# Made beforehand so they are hidden too: on Linux one made inside would stay in the shared home
# (user agents, commands, skills an isolated run could leave for every later one).
MADE_HIDDEN = ("agents", "commands", "skills", "output-styles")
KEPT_OPEN = ("backups",)  # login backups (.claude.json.backup.*): made beforehand, macOS cannot make it inside
NAME_LIMIT = 200  # a longer name Claude shortens its own way: refused until measured (stage 2)


def session_name(cwd) -> str:
    """The folder name Claude keeps a working folder's sessions under: every character other
    than a letter or digit of its real path made ``-`` (stage 2 confirms it)."""
    return re.sub(r"[^A-Za-z0-9]", "-", os.path.realpath(cwd))


def session_folder(app_home, cwd) -> str:
    """``<home>/projects/<name>``, '' when the name is too long to be known."""
    name = session_name(cwd)
    return "" if len(name) > NAME_LIMIT else os.path.join(str(app_home), SESSIONS, name)


def same_name(cwd, worktree_root) -> str:
    """Another task's worktree (``<root>/<task>/<repository>``) whose sessions would share this
    one's folder (``a/1-r`` and ``a-1/r`` make the same name), '' if none."""
    name, mine = session_name(cwd), os.path.realpath(cwd)
    try:
        tasks = sorted(os.scandir(worktree_root), key=lambda e: e.name)
    except OSError:
        return ""
    for task in tasks:
        try:
            repositories = list(os.scandir(task.path)) if task.is_dir(follow_symlinks=False) else []
        except OSError:
            continue
        for repository in repositories:
            if os.path.realpath(repository.path) != mine and session_name(repository.path) == name:
                return repository.path
    return ""


def foreign_session(own, cwd, limit=200, head=65536) -> str:
    """A session in ``own`` that another working folder wrote (another project's worktree whose
    name came out the same: ``my app`` and ``my-app``), '' if none. Claude writes the folder a
    session ran in as ``"cwd"`` on its lines; the first ``head`` bytes of each file are read."""
    mine = os.path.realpath(cwd)
    try:
        files = sorted(e.path for e in os.scandir(own) if e.name.endswith(".jsonl") and e.is_file(follow_symlinks=False))
    except OSError:
        return ""
    for path in files[:limit]:
        try:  # never held up by a FIFO swapped in after the listing
            fd = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0))
            with os.fdopen(fd, "rb") as handle:
                if not stat.S_ISREG(os.fstat(handle.fileno()).st_mode):
                    continue
                text = handle.read(head).decode("utf-8", errors="replace")
        except OSError:
            continue
        for value in re.findall(r'"cwd"\s*:\s*"((?:[^"\\]|\\.)*)"', text):
            try:
                found = json.loads(f'"{value}"')
            except ValueError:
                return path
            if os.path.realpath(found) != mine:
                return path
    return ""


LOGIN_FILES = (".credentials.json", ".claude.json")


def _login_entries(home) -> list:
    """The login files and everything next to them a login refresh writes (top and backups/),
    and the backups folder itself."""
    found = [str(Path(home) / "backups")]
    for folder in (Path(home), Path(home) / "backups"):
        if folder.is_symlink():
            continue  # never listed through a link
        try:
            entries = list(os.scandir(folder))
        except OSError:
            continue
        found += [e.path for e in entries if e.name.startswith(LOGIN_FILES)]
    return sorted(found)


def _linked(home, entries=None) -> list:
    """Entries an unisolated run could be led elsewhere by: a link (the backups folder too), a file
    hard-linked to another, a FIFO or other special file. A real folder is fine (a lock folder)."""
    found = []
    for path in _login_entries(home) if entries is None else entries:
        try:
            info = os.lstat(path)
        except OSError:
            continue
        if stat.S_ISLNK(info.st_mode) or (stat.S_ISREG(info.st_mode) and info.st_nlink > 1) or not (
            stat.S_ISREG(info.st_mode) or stat.S_ISDIR(info.st_mode)
        ):
            found.append(path)
    return found


def login_problem(home) -> str:
    """The first such entry, '' when there is none."""
    found = _linked(home)
    return found[0] if found else ""


def quarantine(home) -> list:
    """Remove every such entry (only the entry: a link's target is never touched), going on past
    one that cannot be removed, through folder handles (T-157: a backups folder swapped for a link
    after the check never leads the removal elsewhere). Returns those removed."""
    return _remove_bad(home, lambda name: name == "backups" or name.startswith(LOGIN_FILES), "backups", LOGIN_FILES)


# Gemini (T-73 1c-2b): what an unisolated Gemini run reads in its home after an isolated one.
GEMINI_LOGIN = ("oauth_creds.json", "google_accounts.json", "installation_id", "mcp-oauth-tokens", "settings.json", ".env")


def _gemini_entries(home) -> list:
    """The .gemini folder itself, the home's own .env and the login and settings files in .gemini
    (never listed through a link)."""
    folder = Path(home) / ".gemini"
    found = [str(folder), str(Path(home) / ".env")]
    if not folder.is_symlink():
        try:
            found += [e.path for e in os.scandir(folder) if e.name.startswith(GEMINI_LOGIN)]
        except OSError:
            pass
    return sorted(found)


def home_problem(home) -> str:
    """The home and the CLI folder holding it are real folders, not links (a home that is a link
    would lead every check and removal below into another folder). '' when they are."""
    for path in (Path(home), Path(home).parent):
        if path.is_symlink() or not path.is_dir():
            return f"{path}: 실제 폴더가 아니거나 링크임"
    return ""


def gemini_login_problem(home) -> str:
    found = _linked(home, _gemini_entries(home))
    return found[0] if found else ""


def _bad(info) -> bool:
    return stat.S_ISLNK(info.st_mode) or (stat.S_ISREG(info.st_mode) and info.st_nlink > 1) or not (
        stat.S_ISREG(info.st_mode) or stat.S_ISDIR(info.st_mode))  # fmt: skip


def gemini_quarantine(home) -> list:
    """As quarantine (only the entry is removed: a .gemini made a link, the link, not its target)."""
    return _remove_bad(home, lambda name: name in (".env", ".gemini"), ".gemini", GEMINI_LOGIN)


def _remove_bad(home, top, inner, prefixes) -> list:
    """Remove the bad entries (``_bad``) among the home's names ``top`` accepts and the names in
    its ``inner`` folder starting with ``prefixes``, through folder handles opened without following
    a link: never in a folder elsewhere. Nothing is removed when the home itself is not a real
    folder (home_problem) or where removing by folder handle is not supported."""
    if home_problem(home) or os.unlink not in getattr(os, "supports_dir_fd", set()):
        return []
    nofollow = os.O_RDONLY | getattr(os, "O_DIRECTORY", 0) | getattr(os, "O_NOFOLLOW", 0)
    removed: list = []
    try:
        outer = os.open(home, nofollow)
    except OSError:
        return removed
    try:
        removed += _remove_in(outer, home, top)
        try:
            folder = os.open(inner, nofollow, dir_fd=outer)
        except OSError:
            return removed
        try:
            removed += _remove_in(folder, os.path.join(home, inner), lambda name: name.startswith(prefixes))
        finally:
            os.close(folder)
    finally:
        os.close(outer)
    return removed


def _remove_in(folder: int, shown, wanted) -> list:
    removed = []
    try:
        names = sorted(name for name in os.listdir(folder) if wanted(name))
    except OSError:
        return removed
    for name in names:
        try:
            if _bad(os.stat(name, dir_fd=folder, follow_symlinks=False)):
                os.unlink(name, dir_fd=folder)
                removed.append(os.path.join(shown, name))
        except OSError:
            continue
    return removed


def claim_session(home, own, cwd) -> str:
    """The session folder belongs to one working folder: recorded outside the home (DevRoster's
    CLI folder, out of every isolation's reach) by an exclusive create, so two worktrees whose
    names come out the same (``my app``, ``my-app``) never share one, even started together."""
    owners = Path(home).parent / "claude-session-owners"
    mine = os.path.realpath(cwd)
    try:
        owners.mkdir(mode=0o700, exist_ok=True)
        if owners.is_symlink() or not owners.is_dir():
            return f"{owners}: 실제 폴더가 아님"
        path = owners / os.path.basename(own)
        # Written whole first, then linked in place: the record is never seen half written.
        draft = owners / f".{os.path.basename(own)}.{os.getpid()}.{os.urandom(4).hex()}"
        with open(draft, "xb") as handle:
            handle.write(mine.encode("utf-8"))
        try:
            os.link(draft, path)
        except FileExistsError:
            fd = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0))
            with os.fdopen(fd, "rb") as handle:
                if not stat.S_ISREG(os.fstat(handle.fileno()).st_mode) or handle.read(8192).decode("utf-8", "replace") != mine:
                    return "다른 작업 폴더와 세션 폴더 이름이 같음"
        finally:
            draft.unlink(missing_ok=True)
    except OSError as error:
        return f"{owners}: {error.strerror or error}"
    return ""


def prepare(app_home, own) -> str:
    """Make the session folder and the hidden places (this user only) before the isolation is
    built: on Linux each is a mount point, and a place made later inside would be shared. Returns
    why not ('' when ready); a link on the way is refused, never followed."""
    home = Path(app_home)
    folders = [home / name for name in (*HIDDEN, *MADE_HIDDEN, *KEPT_OPEN)] + ([Path(own)] if own else [])
    try:
        for folder in folders:
            if folder.is_symlink() or folder.parent.is_symlink():
                return f"{folder}: 링크"
            folder.mkdir(mode=0o700, exist_ok=True)
            if folder.is_symlink() or not folder.is_dir():
                return f"{folder}: 실제 폴더가 아님"
        for name in HIDDEN_FILES:
            path = home / name
            if path.is_symlink():
                return f"{path}: 링크"
            flags = os.O_WRONLY | os.O_CREAT | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
            fd = os.open(path, flags, 0o600)  # a FIFO there never holds this up
            try:
                if not stat.S_ISREG(os.fstat(fd).st_mode):
                    return f"{path}: 일반 파일이 아님"
            finally:
                os.close(fd)
    except OSError as error:
        return f"{error.filename or app_home}: {error.strerror or error}"
    return ""


def places(app_home, app, app_own, kept=()) -> tuple[str, tuple, str]:
    """(session folder, hidden places, why refused) as real paths, checked before they are opened:
    the session folder is a real folder right under the home's sessions folder, reached through
    no link (one put there by an earlier run would point the rules at something else)."""
    raw_home, raw = Path(os.path.abspath(app_home)), Path(os.path.abspath(app_own or "/"))
    if not app_own or raw.parent != raw_home / SESSIONS or raw.is_symlink() or raw.parent.is_symlink() or not raw.is_dir():
        return "", (), f"{raw}: 세션 폴더가 AI CLI 홈의 {SESSIONS} 바로 아래 실제 폴더가 아님"
    own = os.path.join(app, SESSIONS, raw.name)
    found, why = hidden(app, own)
    # A kept file's folders are bound again (Linux): inside a hidden place they would bring the
    # host's folder back over its tmpfs, other tasks' files with it.
    inside = next((k for k in kept if any(under(k, p) for p in (*found, own))), "")
    why = why or (f"{inside}: DevRoster가 둔 파일이 가린 위치나 세션 폴더 안에 있음" if inside else "")
    return ("", (), why) if why else (own, found, "")


def hidden(app, own) -> tuple[tuple, str]:
    """(places hidden inside the home, why refused): the folders in HIDDEN and every other real
    folder at the top of the home except KEPT_OPEN, and HIDDEN_FILES; ``own`` must be exactly a
    real folder right under the sessions folder."""
    home = Path(app)
    if Path(own).parent != home / SESSIONS:
        return (), f"{own}: 세션 폴더가 AI CLI 홈의 {SESSIONS} 바로 아래가 아님"
    places = []
    try:
        entries = sorted(os.scandir(home), key=lambda e: e.name)
    except OSError as error:
        return (), f"{home}: {error.strerror or error}"
    names = {entry.name: entry for entry in entries}
    for name in (*HIDDEN, *HIDDEN_FILES):
        entry = names.get(name)
        if entry is None or entry.is_symlink() or not (entry.is_dir() if name in HIDDEN else entry.is_file()):
            return (), f"{home / name}: 가릴 위치가 준비되지 않았거나 링크임"
        if name in HIDDEN_FILES and entry.stat(follow_symlinks=False).st_nlink > 1:  # T-150: written outside, another file would change
            return (), f"{home / name}: 가릴 파일이 다른 파일의 하드 링크임"
    for entry in entries:
        if entry.name in HIDDEN or entry.name in HIDDEN_FILES:
            places.append(entry.path)
        elif entry.is_dir(follow_symlinks=False) and entry.name not in KEPT_OPEN and not entry.name.startswith(LOGIN_FILES):
            places.append(entry.path)  # Linux keeps writing into it otherwise, shared by every task
    own_path = Path(own)
    if own_path.is_symlink() or not own_path.is_dir():
        return (), f"{own}: 세션 폴더가 실제 폴더가 아님"
    return tuple(places), ""


# Gemini (T-73 1c): what it may read in its home, nothing else; it writes nothing there (macOS
# denies, Linux shows an empty tmpfs whose writes are thrown away). Its login is read only (API
# key first; an OAuth refresh is measured in stage 2), its chats and checkpoints are not kept.
GEMINI_READ = (".gemini/settings.json", ".gemini/.env", ".gemini/oauth_creds.json", ".gemini/google_accounts.json",
               ".gemini/installation_id")  # fmt: skip  (the run's system settings are its own call's file)
TOOLS = ("", "claude", "gemini")  # "" = the home as 1a opened it (no narrowing)


def gemini_reads(app_home, app) -> tuple[tuple, str]:
    """(files Gemini reads in its home, why refused) as real paths: GEMINI_READ and the app's
    context note (.gemini/DEVROSTER-*.md) where present, each a plain file of its own (no link,
    no hard link, no FIFO) reached through no link."""
    raw = Path(os.path.abspath(app_home))
    folder = raw / ".gemini"
    if folder.is_symlink():
        return (), f"{folder}: 링크"
    # The one note the run's settings name (context-file-name), not every DEVROSTER-*.md there.
    name = (read_private(raw / "context-file-name") or "").strip()
    notes = [name] if valid_context_name(name) else []
    found = []
    for rel in (*GEMINI_READ, *(f".gemini/{n}" for n in notes)):
        try:
            info = os.lstat(raw / rel)
        except FileNotFoundError:
            continue
        except OSError as error:
            return (), f"{raw / rel}: {error.strerror or error}"
        if not stat.S_ISREG(info.st_mode) or info.st_nlink > 1:
            return (), f"{raw / rel}: 일반 파일이 아님(링크·하드링크·특수 파일)"
        found.append(os.path.join(app, rel))
    return tuple(found), ""


def kept_folders(spec) -> tuple:
    """The folders between the CLI home and each kept file, shallower first."""
    steps = set()
    for path in spec.app_kept:
        folder = os.path.dirname(path)
        while folder != spec.app_home and under(folder, spec.app_home):
            steps.add(folder)
            folder = os.path.dirname(folder)
    return tuple(sorted(steps, key=lambda p: (len(Path(p).parts), p)))


def login_pattern(app) -> str:
    """The login files and what is written next to them to replace one (``.claude.json.tmp.1``,
    ``.credentials.json.lock``, ``backups/.claude.json.backup.2``)."""
    return "^" + re.escape(app) + r"/(backups/)?\.(credentials|claude)\.json[^/]*$"  # SBPL has no (?:


def darwin(spec, group) -> list:
    """The home opened again (fixed in place), the files DevRoster keeps in it denied again after
    it, protected places read again (later rules win; writes stay denied above). An allow names
    file-read-data: a denial naming that operation (DevRoster's folder) wins over a file-read*
    allow whatever the order (measured on macOS 26). Narrowed (``app_own``): read only, the
    login files written, the hidden places denied again, the session folder opened."""
    lines = []
    if spec.app_home and not spec.read_only and spec.app_tool == "gemini":
        # Read only, its own files only: the folders on the way are looked up, nothing listed.
        folders = (spec.app_home, os.path.join(spec.app_home, ".gemini"))
        lines.append(f"(allow file-read-metadata {group('GM', folders, 'literal')})")
        if spec.app_read:
            lines.append(f"(allow file-read* file-read-data {group('GR', spec.app_read, 'literal')})")
        lines.append(f"(deny {sandbox_ipc.PIN_OPS} {group('AL', (*folders, *spec.app_read), 'literal')})")
    elif spec.app_home and not spec.read_only:
        if spec.app_own:
            lines.append(f"(allow file-read* file-read-data {group('A', (spec.app_home,))})")
            lines.append(f"(allow file-write* (regex {group('AW', (login_pattern(spec.app_home),), 'param-only')}))")
            dirs = tuple(p for p in spec.app_hidden if os.path.basename(p) not in HIDDEN_FILES)
            files = tuple(p for p in spec.app_hidden if os.path.basename(p) in HIDDEN_FILES)
            lines.append(f"(deny file-read* file-read-data file-write* {group('AH', dirs)} {group('AF', files, 'literal')})")
            lines.append(f"(allow file-read-metadata {group('AS', (os.path.dirname(spec.app_own),), 'literal')})")
            lines.append(f"(allow file-read* file-read-data file-write* {group('AO', (spec.app_own,))})")
            # No link made anywhere in the shared home: an unisolated run would follow it (a login file
            # turned into a link to ~/.zshrc, or a hard link to a worktree file).
            lines.append(f"(deny file-link {group('AX', (spec.app_home,))})")
            lines.append(f"(deny file-write-create (require-all {group('AY', (spec.app_home,))} (vnode-type SYMLINK)))")
        else:
            lines.append(f"(allow file-read* file-read-data file-write* {group('A', (spec.app_home,))})")
        # The home, the hidden folders, the session folder and the folders on the way to each kept
        # file stay where they are: moved away and back, what is inside could be reached around them.
        steps = (spec.app_home, *spec.app_hidden, *((spec.app_own,) if spec.app_own else ()), *kept_folders(spec))
        lines.append(f"(deny {sandbox_ipc.PIN_OPS} {group('AL', steps, 'literal')})")
        if spec.app_kept:
            lines.append(f"(deny file-write* {group('AK', spec.app_kept)})")
    if spec.readable:  # read again, and never written even inside a folder that is
        lines.append(f"(allow file-read* file-read-data {group('RD', spec.readable)})")
        lines.append(f"(deny file-write* {group('RW', spec.readable)})")
        # It and every folder above it stay where they are: moved away and back (a user's
        # temporary folder is written), its files could be changed in between.
        above = {str(p) for r in spec.readable for p in (Path(r), *Path(r).parents) if p != Path(p.anchor)}
        lines.append(f"(deny {sandbox_ipc.PIN_OPS} {group('RP', tuple(sorted(above)), 'literal')})")
    if spec.writable_again and not spec.read_only:  # T-159: a gate's observations, after every denial above
        # The one file DevRoster made, its content only: never renamed, swapped, linked, flagged
        # or replaced (every other file-write operation stays denied), nothing made beside it.
        lines.append(f"(allow file-read* file-read-data file-write-data {group('WA', spec.writable_again, 'literal')})")
        lines.append(f"(deny file-link {group('WX', spec.writable_again, 'literal')})")
    return lines


def linux(spec, mounts: dict, again: list) -> None:
    """bwrap: the home and the places read again are the only binds kept under a hidden folder
    (deliberately brought back, deeper than it); DevRoster's files in that home read-only.
    Required binds (no -try): a place gone since the spec was made stops the command instead of
    running it unprotected. The folders on the way to a kept file are mount points: not renamed.
    Narrowed: each hidden folder an empty tmpfs (written and thrown away), a hidden file bound to
    /dev/null with device access (--bind is nodev: opening it was refused, T-139), so it reads empty
    and writes are thrown away; the session folder bound back inside the sessions tmpfs."""

    def bring(path, *operation):
        mounts[path] = list(operation)
        again.append(path)

    if spec.app_home and not spec.read_only and spec.app_tool == "gemini":
        bring(spec.app_home, "--tmpfs", spec.app_home)  # written and thrown away
        for path in spec.app_read:
            bring(path, "--ro-bind", path, path)
    elif spec.app_home and not spec.read_only:
        bring(spec.app_home, "--bind", spec.app_home, spec.app_home)
        for place in spec.app_hidden:
            if os.path.basename(place) in HIDDEN_FILES:
                bring(place, "--dev-bind", "/dev/null", place)
            else:
                bring(place, "--tmpfs", place)
        if spec.app_own:
            bring(spec.app_own, "--bind", spec.app_own, spec.app_own)
        for folder in kept_folders(spec):  # inside a readable place it stays read-only
            bring(folder, "--ro-bind" if any(under(folder, r) for r in spec.readable) else "--bind", folder, folder)
        for path in spec.app_kept:
            bring(path, "--ro-bind", path, path)
    for path in spec.readable:  # read-only even inside a folder written (deeper binds come later)
        bring(path, "--ro-bind", path, path)
    for path in () if spec.read_only else spec.writable_again:  # T-159: required, after the hidden CLI folder (a mount point: not renamed or removed)
        bring(path, "--bind", path, path)


def linux_after(spec, hidden) -> list:
    """Gemini, once everything is bound: its home's tmpfs and the hidden folder holding this call's
    files read again made read-only, so nothing is renamed or made there to stand in for a file
    read again (as macOS denies). /tmp and /dev/shm are never among them: they stay writable."""
    if not spec.app_home or spec.read_only or spec.app_tool != "gemini":
        return []
    places = [spec.app_home] + [h for h in hidden if h not in ("/tmp", "/dev/shm") and any(under(r, h) for r in spec.readable)]
    return [part for place in dict.fromkeys(places) for part in ("--remount-ro", place)]
