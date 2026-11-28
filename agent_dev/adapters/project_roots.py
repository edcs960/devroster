"""Folders that may never be a project or a module repository (T-30 part 3, audit Q12).

A project folder is read and written by AI tools and backed up: the home folder (or anything
above it), DevRoster's own management folder, and the home login folders (.ssh, .aws, ...) must
not become one. Paths are compared by identity (device and inode) along the parent chain, so case
differences on macOS, /var -> /private/var and symbolic links do not slip past; a path that does
not exist yet is compared by its resolved, case-normalized text (case-folded on macOS). The real
path of the input is checked as well as the given one.
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

from agent_dev.core.cli_home import app_home
from agent_dev.domain.errors import DomainError, ErrorCode
from agent_dev.domain.sensitive_paths import HOME_SECRET_FILES, HOME_SECRET_PATHS

HOME = "홈 폴더(또는 그 상위 폴더)는 프로젝트로 등록할 수 없습니다. 프로젝트 저장소 폴더를 선택해주세요."
MANAGED = "DevRoster 관리 폴더와 그 안·위의 폴더는 프로젝트로 등록할 수 없습니다. 프로젝트 저장소 폴더를 선택해주세요."
SECRET = "로그인 정보가 있는 폴더(.ssh·.aws 등)와 그 안·위의 폴더는 프로젝트로 등록할 수 없습니다."


def _text(path: Path) -> str:
    text = os.path.normcase(os.path.realpath(path))
    # macOS volumes are case-insensitive by default: a missing "~/.SSH" would become "~/.ssh".
    return text.casefold() if sys.platform == "darwin" else text


def _keys(path: Path) -> set:
    """Identity of one folder: (device, inode) when it exists, else its resolved text.

    An existing folder is never compared by text: on a case-sensitive volume "Work" and "work"
    are different folders with the same case-folded text.
    """
    try:
        info = os.stat(path)
    except (OSError, ValueError):
        return {("text", _text(path))}
    return {("id", info.st_dev, info.st_ino)}


def _chain(path: Path, stop: Path | None = None) -> set:
    """Keys of ``path`` and its parents (up to, not including, ``stop``)."""
    keys: set = set()
    for candidate in (path, *path.parents):
        if stop is not None and candidate == stop:
            break
        keys |= _keys(candidate)
    return keys


def _unique(paths) -> list[Path]:
    seen, result = set(), []
    for path in paths:
        if str(path) not in seen:
            seen.add(str(path))
            result.append(path)
    return result


def _homes() -> list[Path]:
    homes = [Path.home()]
    variable = os.environ.get("HOME") or os.environ.get("USERPROFILE")
    if variable:
        homes.append(Path(variable))
    # A home reached through a symbolic link: its real parents are protected too.
    return _unique([*homes, *(Path(os.path.realpath(home)) for home in homes)])


def protected_root_problem(path) -> str | None:
    """Why ``path`` cannot be a project (or module repository) folder, or None.

    Both the given path and its real path are checked: a link to a folder inside ``~/.ssh``
    or ``link/..`` (the text drops "..", the file system follows the link first) is caught.
    """
    given = Path(os.path.abspath(os.path.expanduser(str(path))))
    targets = _unique([given, Path(os.path.realpath(os.path.expanduser(str(path))))])
    target_keys = set().union(*(_keys(target) for target in targets))
    target_chain = set().union(*(_chain(target) for target in targets))
    homes = _homes()
    if any(target_keys & _chain(home) for home in homes):  # the home folder or one of its parents
        return HOME
    managed = app_home()
    for folder in _unique([managed, Path(os.path.realpath(managed))]):
        if _keys(folder) & target_chain or target_keys & _chain(folder):
            return MANAGED
    for home in homes:
        for item in HOME_SECRET_PATHS:
            if item in HOME_SECRET_FILES:
                continue
            folder = home / item
            # Inside the folder, or the folder itself / one of its parents below the home
            # (``~/.config`` holds ``~/.config/gcloud``); the home and above were refused above.
            if _keys(folder) & target_chain or target_keys & _chain(folder, stop=home):
                return SECRET
            real = Path(os.path.realpath(folder))
            # A login folder linked elsewhere (~/.ssh -> /data/auth/ssh): its real parents hold it.
            if real != folder and target_keys & _chain(real):
                return SECRET
    return None


def require_unprotected(project_root, repositories) -> None:
    """Refuse a project on the home folder (or a module on a login folder) registered before T-30.

    The AI tools, verification commands and worktrees would work in it, so a run stops here
    before any process starts.
    """
    root = Path(project_root)
    folders = [root]
    for binding in (repositories or {}).values():
        if isinstance(binding, dict) and binding.get("path"):
            folders.append(root / str(binding["path"]))
    for folder in folders:
        problem = protected_root_problem(folder)
        if problem:
            raise DomainError(ErrorCode.POLICY_VIOLATION, problem)
