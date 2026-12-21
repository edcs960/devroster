"""Where what an isolated command may do meets what it may not (T-198 D1): the comparisons of the
places opened again with the places protected, in one module.

Moved here unchanged from sandbox_paths and gate_sandbox (T-198 PR③a): the places an AI CLI opens
again (``cli_places``), the temporary folder opened again inside the home (``reopen_check``), the
start-up files kept from being written (``AUTOSTART``). The paths themselves (walking, links, pins)
stay in sandbox_paths: they are what is compared, not the comparison.
"""

from __future__ import annotations

import dataclasses
import os
import stat
from dataclasses import dataclass
from pathlib import Path

from agent_dev.adapters.path_overlap import holding, nested, pairs, within
from agent_dev.adapters.sandbox_paths import (
    NOTE_TMP_LINKED,
    NOTE_TMP_PROTECTED,
    under,
    worktree_problem,
)

AUTOSTART = (
    ".bashrc", ".bash_profile", ".bash_login", ".bash_logout", ".profile", ".zshrc", ".zprofile", ".zshenv",
    ".zlogin", ".zlogout", ".zshenv.zwc", ".zprofile.zwc", ".zshrc.zwc", ".zlogin.zwc", ".zlogout.zwc",
    ".config/zsh", ".config/fish", ".gitconfig", ".config/git", ".local/bin", "bin",
    "Library/LaunchAgents", ".config/autostart", ".config/systemd/user", ".config/environment.d",
    ".tmux.conf", ".config/tmux", ".vimrc", ".gvimrc", ".exrc", ".vim", ".config/nvim", ".emacs", ".emacs.d",
    ".config/emacs", ".xprofile", ".xinitrc", ".xsession", ".xsessionrc",  # T-198 D9: editors, tmux, X login
)  # fmt: skip
# Those folders of AUTOSTART whose links' targets run later too (T-198 D9: not read-hidden, their files are read)
RUNS_FOLDERS = (".config/git", ".config/tmux", ".vim", ".config/nvim", ".emacs.d", ".config/emacs")

def cli_early(management, app_home) -> tuple:
    """Where the AI CLI home will be once checked (cli_places): a link from a start-up folder to a
    wide folder holding it is kept, as one holding a worktree is (T-198 D2)."""
    return (str(Path(os.path.realpath(Path(management) / "cli")) / Path(app_home).name),) if app_home else ()


def reopen_check(temporary, raw, homes, protected=(), links=(), roots=(), inside_roots=()) -> tuple[tuple, str]:
    """(the temporary folder to write again inside the home, note): only when it is in the home and
    no link on its way could have been put there from inside (moved away and replaced, it would
    open whatever the link points at), and not inside a protected place (opened again, what the
    place holds would be read and written there, T-131), and holding no link on a protected path's
    way (written again, the link could be replaced and the path pointed elsewhere, T-197)."""
    if not any(Path(temporary).is_relative_to(h) for h in homes):
        return (), ""
    if worktree_problem(os.path.abspath(raw)) or any(within(link, temporary) for link in links):
        return (), NOTE_TMP_LINKED
    if any(under(temporary, p) for p in protected):
        return (), NOTE_TMP_PROTECTED
    # T-198 PR③a: every project's temporary folders (``roots``) neither way; the temporary folder neither in
    # nor at every project's caches (``inside_roots``, by any name); one holding them strictly hides them again (Q).
    if (any(r and (nested([temporary], [r]) or holding([temporary], [r])) for r in roots)
            or any(r and nested([temporary], [r]) for r in inside_roots)):  # fmt: skip
        return (), NOTE_TMP_PROTECTED
    return (temporary,), ""


reopen_temporary = reopen_check  # the name it had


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
    return (call.parent.name == "gemini-run" and _run_name(call.name)
            and Path(_resolved(call.parent)) == cli / "gemini-run")  # fmt: skip


# run_folder folders a command opens again in the CLI folder, by kind (T-159): (name, part) is
# cli/<name>/<16 hex>[/<part>]. Read: the scanner's copy, a gate's pytest plugin; written: that
# gate's observations file, its content only (the same run's plugin read too).
CLI_RUN_READ = {"scan": ("scan", ""), "gate": ("pytest-observe", "plugin")}
CLI_RUN_WRITTEN = {"gate": ("pytest-observe", "observations.json")}


def _run_name(name: str) -> bool:
    return len(name) == 16 and all(c in "0123456789abcdef" for c in name)


def _cli_folder(raw: Path, cli: Path, shape) -> Path | None:
    """cli/<name>/<16 hex>[/<part>] as its real path, when ``raw`` names one (its <name> folder
    really cli/<name>), or None. Whether each step is a real folder is checked apart."""
    if not shape:
        return None
    name, part = shape
    run = raw.parent if part else raw
    if (part and raw.name != part) or run.parent.name != name or not _run_name(run.name):
        return None
    return cli / name / run.name / part if Path(_resolved(run.parent)) == cli / name else None


def _run_problem(place: Path, cli: Path, file: bool = False) -> str:
    """Why cli/<name>/<16 hex>[/<part>] is not DevRoster's own: each step below the CLI folder a
    real folder (no link) of this user that no one else may write (the CLI folder itself is
    compared as its real path: a management folder moved through a link is fine)."""
    getuid = getattr(os, "getuid", None)
    step = cli
    for part in place.relative_to(cli).parts:
        step = step / part
        try:
            info = os.lstat(step)
        except OSError:
            return "없음"
        if (file and step == place) and not (stat.S_ISREG(info.st_mode) and info.st_nlink == 1):
            return "링크가 하나뿐인 일반 파일이 아님"  # written in place: never a link, a FIFO or another file's name
        if not (file and step == place) and not stat.S_ISDIR(info.st_mode):
            return "실제 폴더가 아님"
        if getuid is not None and (info.st_uid != getuid() or info.st_mode & (stat.S_IWGRP | stat.S_IWOTH)):
            return "다른 사용자가 쓸 수 있거나 이 사용자의 폴더가 아님"
    return ""


def _no(why: str) -> tuple:
    return "", (), (), why, ()


def cli_places(management, app_home, app_kept, readable, protected_read, opened=(), kind="", written=(), guarded=(), *,
               beyond_cli=None, guards=(), hidden=(), runs=()) -> tuple:  # fmt: skip
    """T-73: (app_home, app_kept, readable, why refused, written) as real paths, checked before they are
    opened: the home is a real folder of this user right under DevRoster's CLI folder; each kept
    file is a real file inside it reached through no link (a link put there by an earlier run
    would point the rules at something else); a readable place overlaps no protected place and
    nothing written (the CLI home, worktrees, caches, temporary folders): inside a written folder
    it could be moved away and back, around one it would be written again by the deeper bind.
    T-198 D2: a protected place in or around a place of the AI CLI is refused, by text or by the
    folder itself; only DevRoster's own CLI folder, protected by default (``beyond_cli`` leaves it
    out), may hold the CLI's own places, never a plain place read again. ``guards``: the folders
    hidden whole in every isolation (launch keys, browser profiles, every project's cache and
    temporary folder: this one's opened by its own rules), never left out. ``hidden``: the folders
    whose contents are hidden (DevRoster's folders): a place of the CLI may lie in one (only that
    place is opened again: the CLI folder, approved skills), never hold one. Every folder the rules
    hide is compared here. ``guarded``: what is kept from being written and the links and folders on
    the way: a place written again (the CLI home, a file) may not hold one, may lie in one (DevRoster's
    folders hold the CLI homes). ``runs``: what is kept from being written because it runs later
    (start-up files, editors' settings and where their links point): neither way (T-198 D14)."""
    cli = Path(_resolved(Path(management) / "cli"))
    beyond_cli = tuple(p for p in protected_read if p != str(cli)) if beyond_cli is None else beyond_cli
    every, beyond = (*protected_read, *guards), (*beyond_cli, *guards)
    holds = [str(h) for h in hidden if h]
    blocked = [*holds, *(str(g) for g in guarded if g)]  # in a place written again: refused (read again: RW keeps it)
    app, kept = "", ()
    if app_home:
        raw = Path(os.path.abspath(app_home))  # not resolved: a link is refused, never followed
        if Path(_resolved(raw.parent)) != cli or raw.is_symlink() or not raw.is_dir() or worktree_problem(raw, cli):
            return _no(f"{raw}: AI CLI 홈이 DevRoster CLI 폴더 바로 아래의 실제 폴더가 아님")
        app = str(cli / raw.name)
        if hit := (_meets_protected(app, every, beyond, cli_shaped=True) or _meets_protected(app, runs, runs, cli_shaped=False)
                   or ("in" if nested(blocked, [app]) else "")):  # fmt: skip
            return _no(f"{app}: AI CLI 홈 안에 보호 위치가 있음" if hit == "in" else f"{app}: 보호 위치가 AI CLI 홈을 품음")
        found = []
        for item in app_kept:
            path = Path(os.path.abspath(item))
            inside = path.is_relative_to(raw) and path != raw
            if not inside or worktree_problem(path, raw) or path.is_symlink() or not path.is_file():
                return _no(f"{path}: AI CLI 홈 안 DevRoster 파일이 홈 안의 실제 파일이 아님")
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
                return _no(f"{raw}: DevRoster가 만든 CLI 입력 파일이 실제 파일이 아님")
            settings.add(_resolved(raw))
        elif (run := _cli_folder(raw, cli, CLI_RUN_READ.get(kind))) is not None:
            if why := _run_problem(run, cli):  # a link is refused, never followed
                return _no(f"{raw}: DevRoster가 만든 CLI 실행 폴더가 실제 폴더가 아님({why})")
            settings.add(str(run))
    places = _unique(_resolved(p) for p in readable)
    again = []
    for item in written:  # only a gate's observations file, its plugin read in the same run
        raw = Path(os.path.abspath(item))
        run = _cli_folder(raw, cli, CLI_RUN_WRITTEN.get(kind))
        if run is None:
            return _no(f"{raw}: 쓰기를 다시 허용할 위치가 DevRoster CLI 실행 폴더가 아님")
        if why := _run_problem(run, cli, file=True):
            return _no(f"{raw}: DevRoster가 만든 CLI 실행 폴더가 실제 폴더가 아님({why})")
        if str(run.parent / CLI_RUN_READ[kind][1]) not in places:
            return _no(f"{raw}: 같은 실행의 plugin 폴더 없이 쓰기를 다시 허용할 수 없음")
        out = str(run)
        if (_meets_protected(out, every, beyond, cli_shaped=True) or _meets_protected(out, runs, runs, cli_shaped=False)
                or nested(blocked, [out])):  # fmt: skip
            return _no(f"{out}: 쓰기를 다시 허용할 위치가 보호 위치와 겹침")
        if any(under(w, out) or under(out, w) for w in (*opened, *((app,) if app else ()), *places) if w):
            return _no(f"{out}: 쓰기를 다시 허용할 위치가 다른 여는 위치와 겹침")
        again.append(out)
    for place in places:
        if not os.path.exists(place):
            return _no(f"{place}: 읽기를 다시 허용할 위치가 없음")
        shaped = place in settings  # a plain place read again may not meet the CLI folder either
        if (_meets_protected(place, every, beyond, cli_shaped=shaped) or (not shaped and under(place, str(cli)))
                or nested(holds, [place])):  # fmt: skip
            return _no(f"{place}: 읽기를 다시 허용할 위치가 보호 위치와 겹침")
        if any(under(w, place) or under(place, w) for w in (*opened, *((app,) if app else ())) if w):
            return _no(f"{place}: 읽기를 다시 허용할 위치가 쓰는 위치와 겹침")
    return app, kept, places, "", tuple(dict.fromkeys(again))


def _meets_protected(place: str, every, beyond, *, cli_shaped: bool) -> str:
    """``in`` when a protected path is ``place`` or lies in it, ``around`` when ``place`` lies in one,
    empty when neither.
    By text (case folded on macOS) or by the folder itself (another name of it). A place shaped as
    DevRoster's own CLI input is compared with ``beyond`` (the CLI folder left out), any other with
    ``every``."""
    against = [str(p) for p in (beyond if cli_shaped else every) if p]
    return "in" if nested(against, [place]) else "around" if nested([place], against) else ""


CLI_MEETS = "{path}: AI CLI 자리가 실행 키·브라우저 보호 폴더와 겹침"


def cli_guard_problem(app_home, readable, writable_again, guards) -> str:
    """T-198 D2: a place of the AI CLI that a folder hidden in every isolation is in or around, looked
    at again just before the rules are written (those folders are made again then); "" if none."""
    for place in (app_home, *readable, *writable_again):
        if place and _meets_protected(place, guards, guards, cli_shaped=False):
            return CLI_MEETS.format(path=place)
    return ""


# ---- the table checked right before the rules are written (T-198 PR③a D16·D17) ----------------

INSIDE = "보호할 위치가 작업 폴더 안에 있거나 작업 폴더·캐시와 겹침: {path}"
HOME_OPENED = "홈 폴더가 / 이거나 작업 폴더·캐시 폴더 안에 있음"
WHOLE = "격리가 통째로 가리는 폴더(다른 프로젝트의 캐시·임시 폴더, 실행 키·브라우저 보호 폴더)가 작업 폴더나 다시 여는 폴더와 겹침: {path}"
CLI_HOLDS = "{path}: AI CLI 홈 안에 보호 위치가 있음"
OVER_REOPEN = "보호할 위치가 다시 여는 임시 폴더를 품거나 그 자리임: {path}"

# What each field of a Spec is to the rules, opened or hidden (in the conditions the renderers write it).
ROLES = {
    "protected_read": "read", "docker": "read", "content_read": "content", "protected_write": "write", "pinned": "ways",
    "cache_root": "whole", "tmp_root": "whole", "guarded": "whole", "home": "home",
    "writable": "written", "cache": "written", "tmp": "written", "reopen": "reopen",
    "app_home": "cli_write", "app_own": "cli_write", "writable_again": "cli_write", "readable": "cli_read", "app_read": "cli_read",
}  # fmt: skip
# Fields the renderers write that no row compares, and why (S1: a field in neither list is a field forgotten).
RENDER_EXTRAS = {
    "user_tmp": "macOS: its own rules (UT, JVM names), fixed in place by the expected renderings (RG)",
    "app_kept": "files inside the AI CLI home kept from being written (AK): inside it by design",
    "app_hidden": "places inside the AI CLI home hidden (AH): inside it by design",
}


@dataclass(frozen=True)
class Table:
    read: tuple = ()
    content: tuple = ()
    write: tuple = ()
    ways: tuple = ()
    whole: tuple = ()
    home: tuple = ()
    written: tuple = ()
    reopen: tuple = ()
    cli_write: tuple = ()
    cli_read: tuple = ()
    cache_root: str = ""
    tmp: str = ""
    tmp_root: str = ""
    cache: str = ""


def guards_read(spec):
    """``spec`` with its guarded folders read-hidden too, as every start renders it (``_guarded``): macOS
    hides them only through ``protected_read``, so a view of the rules is rendered and judged with it."""
    return dataclasses.replace(spec, protected_read=tuple(dict.fromkeys((*spec.protected_read, *spec.guarded))))


def table_of(spec) -> Table:
    """The places of ``spec`` by what the rules do with them (as darwin_profile and bwrap_args write
    them: nothing opened again read-only, a Gemini home read only)."""
    shut = spec.read_only
    gemini = spec.app_tool == "gemini"
    home = (spec.app_home,) if spec.app_home else ()
    return Table(
        read=(*spec.protected_read, *spec.docker), content=spec.content_read, write=spec.protected_write, ways=spec.pinned,
        whole=tuple(filter(None, (spec.cache_root, "" if shut else spec.tmp_root, *spec.guarded))), home=spec.home,
        written=() if shut else tuple(filter(None, (*spec.writable, spec.cache, spec.tmp))), reopen=() if shut else spec.reopen,
        cli_write=tuple(filter(None, (*(() if gemini else home), spec.app_own, *spec.writable_again))),
        cli_read=(*spec.readable, *spec.app_read, *(home if gemini else ())),
        cache_root=spec.cache_root, tmp="" if shut else spec.tmp, tmp_root="" if shut else spec.tmp_root, cache=spec.cache,
    )  # fmt: skip


def _whole_problem(t: Table, known: dict) -> str:
    """C: a folder hidden whole meets a folder opened again, but for what both renderers hide again or
    keep apart the same way: a folder opened again strictly holding the cache root by its name (Q; a
    tmpfs on Linux); one strictly inside the cache root (this project's, XC); the temporary folder
    strictly inside its root. A folder opened again holding a guarded folder is refused: spec_for does
    not open such a temporary folder again (``reopen_check`` roots). Every pair looked at in three calls:
    inside, around (where a link lies) and holding (where it points)."""
    opened = (*t.written, *t.reopen)
    inside, around = set(pairs(opened, t.whole, known)), set(pairs(t.whole, opened, known))
    held = set(pairs(t.whole, opened, known, follow=True))
    for o in opened:
        for w in t.whole:
            if (within(o, w) and within(w, o)) or ((o, w) in inside and (w, o) in around):
                return WHOLE.format(path=o)
            if (o, w) in inside:
                if not (w == t.cache_root or (o == t.tmp and w == t.tmp_root)):
                    return WHOLE.format(path=o)
            elif (w, o) in held and not (o in t.reopen and w == t.cache_root and within(w, o)):
                return WHOLE.format(path=o)
    return ""


def _cli_problem(t: Table, known: dict) -> str:
    """D: a place of the AI CLI that a folder hidden in every isolation is in or around (as
    ``cli_guard_problem``, every place in two calls)."""
    places = [p for p in (*t.cli_write, *t.cli_read) if p]
    guards = [w for w in t.whole if w not in (t.cache_root, t.tmp_root)]
    met = {p for _g, p in pairs(guards, places, known)} | {p for p, _g in pairs(places, guards, known)}
    return next((CLI_MEETS.format(path=p) for p in places if p in met), "")


def conflict(t: Table) -> str:
    """Why the rules of ``t`` would open a place they hide, by the first row that finds one ("" if none).
    A: a hidden place in a folder written again, or a read-hidden one around it. B: the home opened.
    C: a folder hidden whole (``_whole_problem``). D: a place of the AI CLI and a folder hidden in every
    isolation. E: a place kept from being written in a place of the AI CLI written again. F: a place
    hidden around the temporary folder opened again (the rules open it after hiding)."""
    known: dict = {}  # each folder looked up once for every row
    if inside := (nested((*t.read, *t.content, *t.write, *t.ways), t.written, known) + holding(t.read, t.written, known)):
        return INSIDE.format(path=inside[0])
    if any(h == "/" or any(Path(h).is_relative_to(o) for o in t.written if o != t.tmp) for h in t.home):
        return HOME_OPENED
    if why := _whole_problem(t, known):
        return why
    if why := _cli_problem(t, known):
        return why
    if hit := nested(t.write, t.cli_write, known):
        return CLI_HOLDS.format(path=hit[0])
    if hit := holding((*t.read, *t.content, *t.write), t.reopen, known):
        return OVER_REOPEN.format(path=hit[0])
    return ""
