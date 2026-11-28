"""Shared pieces of the ignored-file watch (T-31): limits, messages, refusals, path kinds."""

from __future__ import annotations

import hashlib
import os
import stat
import subprocess
from typing import NoReturn

from agent_dev.adapters.dependency_links import is_link
from agent_dev.domain.errors import DomainError, ErrorCode
from agent_dev.domain.role_policy import listed

LIMIT = 200_000  # items walked per repository (D4)
RACY_SECONDS = 2.0
CONTENT_BYTES = 4 * 1024**3 if os.name == "nt" else 256 * 1024**2
LIST_BYTES = 64 * 1024**2
CACHE_PARENTS = (".cache", ".vite")  # their sub-folders are cache keys
CACHE_KEYS = (".vitest",)
SCOPED = (".pnpm",)  # like "@scope": one key per child
ENV_FOLDERS = frozenset({".venv", "venv", ".tox", ".nox", "site-packages"})
START_FILES = frozenset({"sitecustomize.py", "usercustomize.py"})
UNREADABLE = "Git이 무시하는 파일을 읽지 못해 AI 역할이 바꾼 것을 확인할 수 없으므로 실행하지 않았습니다: {path}"
TOO_LARGE = (
    "작업 폴더와 연결된 의존성 폴더에서 Git이 무시하는 파일이 {limit:,}개를 넘어 AI 역할이 바꾼 것을 "
    "확인할 수 없으므로 실행하지 않았습니다({name}, 큰 폴더: {largest}). 작업 폴더({worktree})의 큰 빌드 "
    "폴더는 지워도 검증이 다시 만듭니다. 원본 저장소의 node_modules가 크면 쓰지 않는 패키지를 정리하세요."
)
BYTES_TOO_LARGE = (
    "방금 바뀐 Git이 무시하는 파일이 {size:,}MB를 넘어 AI 역할이 바꾼 것을 확인할 수 없으므로 실행하지 "
    "않았습니다. 의존성 설치나 빌드가 끝난 뒤 잠시 기다렸다가 이어서 실행하세요."
)
SHARED = (
    "AI 역할이 원본 저장소에서 연결한 의존성 폴더를 바꿨습니다({name}: {keys}). 이 폴더는 원본 저장소 "
    "{source}의 것이라 원본 저장소와 같은 폴더를 쓰는 다른 작업에도 영향을 줍니다. 원본 저장소에서 "
    "node_modules를 지우고 의존성을 다시 설치(예: npm ci — 쓰는 패키지 관리자의 설치 명령)한 뒤 이어서 "
    "실행하세요. 폴더를 다시 만들지 않으면 이어서 실행해도 다시 멈춥니다."
)
SENSITIVE = (
    "AI 역할이 Git이 무시하는 민감·실행 파일을 만들거나 바꿨습니다({name}: {paths}). 검증 단계에서 "
    "읽히거나 실행될 수 있어 작업 폴더에서 지웠습니다. 프롬프트에 넣은 문서·이슈에 의도하지 않은 지시가 "
    "있었는지 확인한 뒤 이어서 실행하세요."
)
NOT_REMOVED = "AI 역할이 남긴 무시 파일을 지우지 못했습니다: {path}. 작업 폴더에서 직접 지운 뒤 이어서 실행하세요."


# Everything a read of the ignored state can raise; each is a read failure, never a pass.
READ_ERRORS = (DomainError, OSError, ValueError, subprocess.SubprocessError)


def printable(message):
    """A refusal text that can always be stored: a file name that is not UTF-8 becomes "?"."""
    return str(message).encode("utf-8", "replace").decode("utf-8")


class IgnoredWalkTooLarge(DomainError):
    def __init__(self, message):
        super().__init__(ErrorCode.POLICY_VIOLATION, printable(message))


class IgnoredChangesRefused(DomainError):
    """``held``: {repository: {"shared": {key: root id after}, "git": {label: digest before}}}."""

    def __init__(self, message, held=None, git=False, removed=None, complete=True):
        super().__init__(ErrorCode.POLICY_VIOLATION, printable(message))
        self.held = held or {}
        self.git = git
        self.removed = removed or {}
        self.complete = complete  # False: the check could not finish (not marked as checked)


def path_kind(path):
    """"f", "d", "l", "o" (other) or None when the path does not exist. Any other error is a read
    failure (raised): an unreadable path is never taken as absent (is_file()/exists() would)."""
    try:
        info = os.lstat(path)
    except (FileNotFoundError, NotADirectoryError):
        return None
    if stat.S_ISLNK(info.st_mode) or is_link(path):
        return "l"
    if stat.S_ISDIR(info.st_mode):
        return "d"
    return "f" if stat.S_ISREG(info.st_mode) else "o"


def refuse_unreadable(path) -> NoReturn:
    raise DomainError(ErrorCode.POLICY_VIOLATION, UNREADABLE.format(path=listed([str(path)])))


def digest_of(*parts):
    digest = hashlib.sha256()
    for part in parts:
        digest.update(repr(part).encode("utf-8", "surrogateescape"))
        digest.update(b"\0")
    return digest.hexdigest()
