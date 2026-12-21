"""What a standard exception tells the user, and what it leaves for the log (T-107 D17).

A Python or OS exception's own text (``[Errno 13] Permission denied: '/home/…'``, a JSON parser's
position, a SQLite reason) is English and may hold paths or values. The user gets a fixed Korean
sentence chosen from the exception's kind (``describe``); the cause stays for the log only, as a
structured diagnostic (``diagnostic``) and a traceback rendered here with registered secrets and
home folders masked (``render``) — never ``exc_info``, which would print the raw text.

Pure: no environment reads. Adapters pass the secrets and home folders and write the log.
"""

from __future__ import annotations

import errno
import json
import sqlite3
import subprocess
import traceback
from collections.abc import Sequence
from typing import cast

from agent_dev.domain.content import redact
from agent_dev.domain.errors import DomainError

MESSAGE_CHARS = 2000
CHAIN_DEPTH = 5
# Windows sharing and lock violations (ERROR_SHARING_VIOLATION, ERROR_LOCK_VIOLATION).
_WINDOWS_IN_USE = {32, 33}
_IN_USE = {errno.EBUSY, getattr(errno, "ETXTBSY", errno.EBUSY)}
_DENIED = {errno.EACCES, errno.EPERM}


class Refusal(OSError):
    """An OSError DevRoster raises with its own Korean sentence (the isolation cache refuses this
    way): still caught as an OSError, shown as is. Marked by its type (``OWN_SENTENCE``), never
    guessed from the text: a standard exception may quote a Korean file name. A module that must
    not import DevRoster (sandbox_cache_use, loaded alone by the supervisor) marks its own class."""

    OWN_SENTENCE = True


def own_sentence(exc: BaseException) -> str | None:
    """The text of an exception DevRoster raised with its own sentence (DomainError, or a type
    marked ``OWN_SENTENCE = True``)."""
    if isinstance(exc, DomainError) or getattr(type(exc), "OWN_SENTENCE", False) is True:
        return str(exc)
    return None


def describe(exc: BaseException, *, subject: str) -> str:
    """One Korean sentence for ``exc`` (``subject`` names what was being read or written).
    DevRoster's own sentence (``own_sentence``) is already the user's and passes through."""
    own = own_sentence(exc)
    if own is not None:
        return own
    return f"{subject}: {_reason(exc)}"


def _reason(exc: BaseException) -> str:
    if isinstance(exc, sqlite3.Error):
        if getattr(exc, "sqlite_errorname", "") in {"SQLITE_BUSY", "SQLITE_LOCKED"}:
            return "작업 데이터가 사용 중입니다. 잠시 뒤 다시 시도하세요."
        return "작업 데이터를 읽지 못했습니다. 앱을 다시 시작한 뒤에도 같으면 서버 로그를 확인하세요."
    if isinstance(exc, json.JSONDecodeError):
        return f"파일 형식(JSON)이 올바르지 않습니다({exc.lineno}행 {exc.colno}열)."
    if isinstance(exc, UnicodeError):
        return "글자 인코딩(UTF-8)이 올바르지 않습니다."
    if isinstance(exc, subprocess.TimeoutExpired):
        return "정해진 시간 안에 끝나지 않았습니다. 잠시 뒤 다시 시도하세요."
    if isinstance(exc, OSError):
        # A Windows sharing violation also carries EACCES: its own code decides first.
        if exc.errno in _IN_USE or getattr(exc, "winerror", None) in _WINDOWS_IN_USE:
            return "다른 프로그램이 쓰고 있습니다. 잠시 뒤 다시 시도하세요."
        if exc.errno == errno.ENOENT:
            return "파일이나 폴더가 없습니다. 경로를 확인하세요."
        if exc.errno in _DENIED:
            return "권한이 없어 열 수 없습니다. 폴더 접근 권한을 확인하세요."
        if exc.errno == errno.ENOSPC:
            return "디스크 공간이 부족합니다."
        return "파일을 읽거나 쓰지 못했습니다. 서버 로그를 확인하세요."
    if isinstance(exc, (ValueError, KeyError, TypeError)):
        return "내용이 올바르지 않습니다."
    return "예상하지 못한 오류가 났습니다. 서버 로그를 확인하세요."


def _fields(exc: BaseException) -> dict[str, object]:
    fields: dict[str, object] = {"type": f"{type(exc).__module__}.{type(exc).__qualname__}"}
    for name in ("errno", "winerror", "filename", "filename2", "sqlite_errorcode", "sqlite_errorname",
                 "lineno", "colno", "pos"):  # fmt: skip
        value = getattr(exc, name, None)
        if value is not None and not callable(value):
            fields[name] = value
    return fields


def diagnostic(exc: BaseException) -> dict[str, object]:
    """The cause for the log: kind, errno and Windows code, file names, SQLite code and name,
    JSON position, the chain of causes (up to five) and the whole message (unmasked here;
    ``render`` masks every string of it and only then shortens the messages)."""
    result = _fields(exc)
    result["message"] = str(exc)
    chain: list[dict[str, object]] = []
    seen = {id(exc)}
    inner = exc.__cause__ or exc.__context__
    while inner is not None and id(inner) not in seen and len(chain) < CHAIN_DEPTH:
        seen.add(id(inner))
        chain.append({**_fields(inner), "message": str(inner)})
        inner = inner.__cause__ or inner.__context__
    if chain:
        result["chain"] = chain
    return result


def _escaped(value: str) -> set[str]:
    """``value`` as Python writes it inside a quoted ``repr``: backslashes and unprintable
    characters escaped, a quote as itself (inside double quotes) or escaped (inside single
    quotes, chosen when the whole text holds both kinds)."""
    return {repr(value)[1:-1], repr(value + "'\"")[1:-4]}


def _spellings(values: Sequence[str]) -> set[str]:
    """``values`` as written and escaped as above, once and twice (the ``repr`` of a message
    that already holds one): ``str(OSError)`` writes its file names that way."""
    found: set[str] = set()
    for value in filter(None, values):
        once = _escaped(value)
        found |= {value, *once, *(twice for item in once for twice in _escaped(item))}
    return found


def mask(text: str, secrets: Sequence[str] = (), homes: Sequence[str] = ()) -> str:
    """``text`` with registered secrets, common secret shapes and the home folders (as ``~``)
    masked, also in their escaped ``repr`` spellings (a Windows path's doubled backslashes, a
    quote in a value)."""
    masked = str(redact(text, tuple(_spellings(secrets))))
    for home in sorted(_spellings(homes), key=len, reverse=True):
        masked = masked.replace(home, "~")
    return masked


def _masked(value: object, secrets: Sequence[str], homes: Sequence[str]) -> object:
    if isinstance(value, str):
        return mask(value, secrets, homes)[:MESSAGE_CHARS]
    if isinstance(value, list):
        return [_masked(item, secrets, homes) for item in cast("list[object]", value)]
    if isinstance(value, dict):
        return {key: _masked(item, secrets, homes) for key, item in cast("dict[str, object]", value).items()}
    return value


def render(exc: BaseException, secrets: Sequence[str] = (), homes: Sequence[str] = ()) -> str:
    """The diagnostic and the full traceback (causes included) as one text. Every string is
    masked whole (registered secrets, common secret shapes, home folders) before it is shortened
    or written with ``repr``, so neither a cut nor an escape lets part of a value through."""
    fields = {key: _masked(value, secrets, homes) for key, value in diagnostic(exc).items()}
    lines = [f"{key}={value!r}" for key, value in fields.items()]
    return "\n".join(lines) + "\n" + mask("".join(traceback.format_exception(exc)), secrets, homes)
