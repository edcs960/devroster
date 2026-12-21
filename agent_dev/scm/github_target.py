"""Which GitHub repository a publish's ``gh`` works on (T-161).

gh picks its base repository from the checkout (``remote.<r>.gh-resolved``, then remote names);
a role can set that key without the Git settings check noticing. The publish names the
repository itself (``--repo HOST/OWNER/REPO``): the one its push URLs name, or the project
setting ``repositories.<name>.github_repository``. Pure: no files, no processes.
"""

from __future__ import annotations

import re
from urllib.parse import urlsplit

from agent_dev.domain.errors import DomainError, ErrorCode

PROFILE_KEY = "github_repository"
_HOST = re.compile(r"^[a-z0-9]([a-z0-9.-]*[a-z0-9])?$")
_OWNER = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,99}$")
_NAME = re.compile(r"^[A-Za-z0-9._-]{1,100}$")
_SAME_HOST = {"www.github.com": "github.com", "ssh.github.com": "github.com"}
_SCHEMES = {"https", "ssh", "git+ssh", "ssh+git"}

UNKNOWN = (
    "원격 {remote}의 push 주소에서 PR을 만들 GitHub 저장소를 알 수 없어 게시하지 않았습니다. "
    "주소가 https://호스트/소유자/저장소 또는 git@호스트:소유자/저장소 형식인지 확인하거나, "
    "프로젝트 설정 repositories.{name}.github_repository에 호스트/소유자/저장소를 적어 주세요."
)
SEVERAL = (
    "원격 {remote}의 push 주소들이 서로 다른 저장소를 가리켜 PR을 만들 저장소를 정할 수 없습니다. "
    "push 주소를 하나로 정리하거나 repositories.{name}.github_repository를 적어 주세요."
)
MISMATCH = (
    "프로젝트 설정의 github_repository({chosen})와 원격 {remote}의 push 주소 저장소({found})가 달라 "
    "게시하지 않았습니다. fork로 push하고 원래 저장소에 PR을 여는 흐름은 아직 지원하지 않습니다."
)
SHAPE = "github_repository는 호스트/소유자/저장소 형식이어야 합니다(예: github.com/OWNER/REPO)."
BLANK = (
    "원격 {remote}의 push 주소에 빈 주소나 공백·제어 문자가 든 주소가 있어 게시하지 않았습니다. "
    "저장소 설정의 remote 주소를 확인해 주세요."
)
OPTION = "원격 이름이 '-'로 시작해 게시하지 않았습니다(원격 {remote}). 프로젝트 설정의 remote를 확인해 주세요."


def _host(value: str | None) -> str | None:
    host = (value or "").lower().removesuffix(".")
    host = _SAME_HOST.get(host, host)
    return host if _HOST.fullmatch(host) else None


def _path(host: str | None, path: str) -> str | None:
    path = path.removeprefix("/").removesuffix("/").removesuffix(".git")
    parts = path.split("/")
    if host is None or len(parts) != 2:
        return None
    owner, name = parts
    if not _OWNER.fullmatch(owner) or not _NAME.fullmatch(name) or name in {".", ".."} or name[0] in ".-":
        return None
    return f"{host}/{owner}/{name}"


def parse_github_remote(url: str) -> str | None:
    """``host/owner/repo`` a push URL names, or None. User information never reaches the result."""
    if not isinstance(url, str) or not url or not url.isascii() or url.startswith("-"):
        return None
    if any(ch.isspace() or ord(ch) < 32 or ord(ch) == 127 for ch in url) or any(c in url for c in "%?#"):
        return None
    if "::" in url:  # ext::, fd::: a transport program, never a repository
        return None
    if "://" in url:
        try:
            parts = urlsplit(url)
            port = parts.port
        except ValueError:
            return None
        if parts.scheme.lower() not in _SCHEMES or parts.query or parts.fragment:
            return None
        if parts.scheme.lower() == "https" and port not in (None, 443):
            return None
        return _path(_host(parts.hostname), parts.path)
    head, colon, path = url.partition(":")
    if not colon or "/" in head:  # a local path, never scp form
        return None
    host = head.rpartition("@")[2]
    if len(host) < 2:  # C:/x is a Windows drive
        return None
    return _path(_host(host), path)


def parse_profile_value(value) -> str | None:
    """The setting's ``HOST/OWNER/REPO`` (normalised), or None when it is not that shape."""
    if not isinstance(value, str) or value.count("/") != 2:
        return None
    host, _, rest = value.partition("/")
    if not host or any(ch.isspace() for ch in value) or not value.isascii() or "@" in host or ":" in host:
        return None
    return _path(_host(host), rest)


def check_profile(profile) -> None:
    """Each repository's ``github_repository`` is absent or ``HOST/OWNER/REPO``."""
    repositories = profile.get("repositories") if isinstance(profile, dict) else None
    if not isinstance(repositories, dict):
        return
    for binding in repositories.values():
        if isinstance(binding, dict) and PROFILE_KEY in binding and parse_profile_value(binding[PROFILE_KEY]) is None:
            raise DomainError(ErrorCode.INVALID_INPUT, SHAPE)


def _key(repository: str) -> str:
    return repository.lower()


def choose(urls, setting, remote: str, name: str) -> str:
    """The repository every ``gh`` call of a publish names (``--repo``).

    With the setting: every push URL that names a GitHub repository names the same owner and
    name (case ignored, host not compared: an ssh alias host is allowed); others (a local path,
    an alias) are allowed. Without it: every push URL names the same host, owner and name."""
    if str(remote).startswith("-"):
        raise DomainError(ErrorCode.POLICY_VIOLATION, OPTION.format(remote=remote))
    if not urls or any(not url or any(ch.isspace() or ord(ch) < 32 or ord(ch) == 127 for ch in url) for url in urls):
        raise DomainError(ErrorCode.POLICY_VIOLATION, BLANK.format(remote=remote))  # never read loosely
    parsed = [parse_github_remote(url) for url in urls]
    if setting is not None:
        chosen = parse_profile_value(setting)
        if chosen is None:
            raise DomainError(ErrorCode.INVALID_INPUT, SHAPE)
        for found in parsed:
            if found is not None and _key(found.split("/", 1)[1]) != _key(chosen.split("/", 1)[1]):
                raise DomainError(
                    ErrorCode.POLICY_VIOLATION, MISMATCH.format(chosen=chosen, remote=remote, found=found)
                )
        return chosen
    named = [found for found in parsed if found is not None]
    if not named or len(named) != len(parsed):
        raise DomainError(ErrorCode.POLICY_VIOLATION, UNKNOWN.format(remote=remote, name=name))
    if len({_key(found) for found in named}) != 1:
        raise DomainError(ErrorCode.POLICY_VIOLATION, SEVERAL.format(remote=remote, name=name))
    return named[0]
