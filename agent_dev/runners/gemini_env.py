"""The environment a Gemini CLI run starts with: no `.env` value from the repository side (T-58).

Gemini CLI runs with GEMINI_CLI_TRUST_WORKSPACE=true (headless runs in an untrusted folder fail),
so its loader walks from the work folder up to the file system root and loads the first
`.gemini/.env` or `.env` it finds, else `<GEMINI_CLI_HOME>/.gemini/.env`, else
`<GEMINI_CLI_HOME>/.env`. It never overwrites a name already in the environment, even an empty one
(checked with Gemini CLI 0.71.1, scripts/verify_gemini_env.py). So, before the run:

1. the app home `.gemini/.env` (the one file the login judgment reads, gemini_login.app_home_env)
   fills the names the environment lacks;
2. every other file Gemini could pick (each folder up from the work folder, the app home `.env`,
   and the user's own home as a precaution) gives its names an empty value, so none of its
   values gets in, whichever file Gemini picks;
3. in Cloud Shell, where Gemini assigns GOOGLE_CLOUD_PROJECT from the chosen file regardless,
   the run is refused unless that file is the app home `.gemini/.env` or there is none.

Names compare as the platform compares them (domain.env_names). Values from the masked files are
read only to find names and are never kept. Error messages name a folder, never a full path.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable
from pathlib import Path

from agent_dev.adapters.gemini_login import (
    Unreadable,
    app_home_env,
    run_env,
    text_of,
    windows_names,
)
from agent_dev.core.io import UnsafeFile, read_regular_file
from agent_dev.domain import dotenv_format
from agent_dev.domain.env_names import fill_missing, lookup
from agent_dev.domain.errors import DomainError, ErrorCode

ENV_LIMIT = 1_000_000
Ancestors = Callable[[Path], Iterable[Path]]


def _up(folder: Path) -> list[Path]:
    return [folder, *folder.parents]


def search_boundary() -> tuple[Path, Ancestors]:
    """The user's home and the folders searched upward from a work folder. Tests replace this one
    function to keep every read inside a temporary folder."""
    return Path.home(), _up


def _label(path: Path) -> str:
    parent = path.parent
    if parent.name == ".gemini":
        return f"{parent.parent.name}/.gemini/{path.name}"
    return f"{parent.name}/{path.name}"


def _exists(path: Path) -> bool:
    return path.exists()  # follows links, as Gemini's existsSync does


def selected_env_file(workspaces: Iterable[Path], gemini_home: Path, ancestors: Ancestors) -> Path | None:
    """The file Gemini's loader picks for a run in the first of ``workspaces``."""
    for folder in ancestors(next(iter(workspaces))):
        for candidate in (folder / ".gemini" / ".env", folder / ".env"):
            if _exists(candidate):
                return candidate
    for candidate in (gemini_home / ".gemini" / ".env", gemini_home / ".env"):
        if _exists(candidate):
            return candidate
    return None


def _masked_files(workspaces: Iterable[Path], gemini_home: Path, user_home: Path, ancestors: Ancestors) -> list[Path]:
    files: dict[Path, None] = {}
    for workspace in workspaces:
        for folder in ancestors(workspace):
            files.setdefault(folder / ".gemini" / ".env")
            files.setdefault(folder / ".env")
    for home in (gemini_home, user_home):
        files.setdefault(home / ".gemini" / ".env")
        files.setdefault(home / ".env")
    allowed = gemini_home / ".gemini" / ".env"
    return [path for path in files if path != allowed and not _same_file(path, allowed)]


def _same_file(path: Path, other: Path) -> bool:
    try:
        return path.resolve() == other.resolve()
    except OSError:
        return False


def _names(path: Path) -> list[str]:
    try:
        data = read_regular_file(path, ENV_LIMIT, follow_links=True)
    except (FileNotFoundError, NotADirectoryError):
        return []
    except PermissionError:
        return []  # Gemini cannot read it either
    except UnsafeFile as error:
        if error.reason == "not_regular" and path.is_dir():
            return []  # e.g. a virtual environment named .env: Gemini reads nothing from it
        raise DomainError(
            ErrorCode.POLICY_VIOLATION,
            f"작업 폴더 위의 .env 파일을 확인할 수 없어 Gemini 실행을 멈췄습니다: {_label(path)}",
        ) from None
    except OSError:
        raise DomainError(
            ErrorCode.POLICY_VIOLATION,
            f"작업 폴더 위의 .env 파일을 확인할 수 없어 Gemini 실행을 멈췄습니다: {_label(path)}",
        ) from None
    return dotenv_format.names_anywhere(data.decode("utf-8", errors="replace"))


def prepared_environment(
    workspaces: Iterable[Path],
    env: dict[str, str],
    *,
    gemini_home: Path,
    user_home: Path,
    ancestors: Ancestors | None = None,
    windows: bool | None = None,
) -> dict[str, str]:
    """A new environment for the run; ``env`` is not changed. ``workspaces`` lists the work folder
    (first: the one the process starts in) and any other spelling of it."""
    workspaces = list(workspaces)
    ancestors = ancestors or _up
    windows = windows_names() if windows is None else windows
    try:
        own = app_home_env(gemini_home)
    except Unreadable:
        raise DomainError(ErrorCode.AUTH_REQUIRED, text_of("unreadable")) from None
    prepared = fill_missing(env, run_env(own), windows=windows)  # other names blanked (T-73 1c-2a)
    for path in _masked_files(workspaces, gemini_home, user_home, ancestors):
        names = _names(path)
        if names:
            prepared = fill_missing(prepared, dict.fromkeys(names, ""), windows=windows)
    if lookup(prepared, "CLOUD_SHELL", windows=windows) == "true":
        chosen = selected_env_file(workspaces, gemini_home, ancestors)
        if chosen is not None and chosen != gemini_home / ".gemini" / ".env":
            raise DomainError(
                ErrorCode.POLICY_VIOLATION,
                f"Cloud Shell에서는 Gemini가 앱 홈 .gemini/.env 밖의 .env 파일({_label(chosen)})을 읽게 되어 "
                "실행하지 않습니다. 필요한 값은 앱 홈 .gemini/.env로 옮겨주세요.",
            )
    return prepared
