"""Korean text for argparse's own messages (T-107 D16).

argparse looks every message up through its module globals ``_`` and ``ngettext`` (gettext),
keyed by the English format string, the message ID. ``install`` swaps both for a lookup in
``TEXT``; the Korean keeps the same ``%(name)s`` placeholders (it may leave some out).

An ID the table lacks comes back as the English original and is remembered for this thread.
``Parser.error`` then prints one fixed Korean line instead of the half-English message: judging
by "is there Korean in the text" would miss an English inner message wrapped in a translated
outer one, or English beside a Korean value the user typed. ``tests/test_cli_korean.py`` reads
the running Python's argparse source and fails when it has an ID the table lacks.
"""

from __future__ import annotations

import argparse
import logging
import re
import sys
import threading
from collections.abc import Iterator
from contextlib import contextmanager

LOG = logging.getLogger(__name__)
HANGUL = re.compile(r"[가-힣]")

# Message ID (argparse source, Python 3.11-3.14) -> Korean. Developer-only IDs (ValueError for a
# parser built wrong) are kept too, so the table matches the source and the test stays simple.
TEXT = {
    " (default: %(default)s)": " (기본값: %(default)s)",
    "%(heading)s:": "%(heading)s:",
    "%(prog)s: error: %(message)s\n": "%(prog)s: 오류: %(message)s\n",
    "%(prog)s: warning: %(message)s\n": "%(prog)s: 경고: %(message)s\n",
    "%r is not callable": "호출할 수 없는 값입니다(%r).",
    "'required' is an invalid argument for positionals": "위치 인수에는 required를 쓸 수 없습니다.",
    ".__call__() not defined": ".__call__()이 없습니다.",
    "ambiguous option: %(option)s could match %(matches)s": "옵션이 여러 개와 맞습니다(%(option)s: %(matches)s). 옵션 이름을 끝까지 쓰세요.",
    'argument "-" with mode %r': '"-" 인수는 이 모드로 열 수 없습니다(%r).',
    "argument %(argument_name)s: %(message)s": "%(argument_name)s: %(message)s",
    "argument '%(argument_name)s' is deprecated": "더 이상 쓰지 않는 인수입니다(%(argument_name)s).",
    "can't open '%(filename)s': %(error)s": "파일을 열지 못했습니다(%(filename)s).",
    "cannot have multiple subparser arguments": "하위 명령 인수는 하나만 둘 수 있습니다.",
    "cannot merge actions - two groups are named %r": "같은 이름의 인수 묶음이 둘입니다(%r).",
    "command '%(parser_name)s' is deprecated": "더 이상 쓰지 않는 명령입니다(%(parser_name)s).",
    "conflicting option string: %s": "옵션 이름이 겹칩니다(%s).",
    "conflicting option strings: %s": "옵션 이름이 겹칩니다(%s).",
    "conflicting subparser alias: %s": "하위 명령 별칭이 겹칩니다(%s).",
    "conflicting subparser: %s": "하위 명령이 겹칩니다(%s).",
    "dest= is required for options like %r": "이 옵션에는 dest=가 필요합니다(%r).",
    "expected %s argument": "값이 %s개 필요합니다.",
    "expected %s arguments": "값이 %s개 필요합니다.",
    "expected at least one argument": "값이 하나 이상 필요합니다.",
    "expected at most one argument": "값은 하나까지만 줄 수 있습니다.",
    "expected one argument": "값이 하나 필요합니다.",
    "ignored explicit argument %r": "값을 받지 않는 옵션입니다(%r).",
    "invalid %(type)s value: %(value)r": "값의 형식이 맞지 않습니다(%(value)r, 필요한 형식 %(type)s).",
    "invalid choice: %(value)r (choose from %(choices)s)": "고를 수 없는 값입니다(%(value)r). 다음 중 하나를 쓰세요(%(choices)s).",
    "invalid choice: %(value)r, maybe you meant %(closest)r? (choose from %(choices)s)": (
        "고를 수 없는 값입니다(%(value)r, 비슷한 값 %(closest)r). 다음 중 하나를 쓰세요(%(choices)s)."
    ),
    "invalid conflict_resolution value: %r": "conflict_handler 값이 올바르지 않습니다(%r).",
    "invalid option string %(option)r: must start with a character %(prefix_chars)r": (
        "옵션 이름은 %(prefix_chars)r 문자로 시작해야 합니다(%(option)r)."
    ),
    "mutually exclusive arguments must be optional": "함께 쓸 수 없는 인수 묶음에는 옵션만 넣을 수 있습니다.",
    "not allowed with argument %s": "함께 쓸 수 없는 인수입니다(%s).",
    "one of the arguments %s is required": "다음 중 하나가 필요합니다(%s).",
    "option '%(option)s' is deprecated": "더 이상 쓰지 않는 옵션입니다(%(option)s).",
    "options": "옵션",
    "positional arguments": "인수",
    "show program's version number and exit": "버전 보기",
    "show this help message and exit": "이 도움말 보기",
    "subcommands": "하위 명령",
    "the following arguments are required: %s": "필요한 인수가 빠졌습니다(%s).",
    "unexpected option string: %s": "예상하지 못한 옵션입니다(%s).",
    "unknown parser %(parser_name)r (choices: %(choices)s)": "알 수 없는 명령입니다(%(parser_name)r). 다음 중 하나를 쓰세요(%(choices)s).",
    "unrecognized arguments: %s": "알 수 없는 인수입니다(%s).",
    "usage: ": "사용법: ",
}

FALLBACK = "명령 인수를 해석하지 못했습니다."

_state = threading.local()
_install_lock = threading.Lock()


def missed() -> list[str]:
    """IDs this thread looked up without a translation since its last parse began."""
    found = getattr(_state, "missed", None)
    if found is None:
        found = _state.missed = []
    return found


def gettext(message: str) -> str:
    # Python 3.11 also passes our own subparser title and description (Korean, or None) through
    # ``_``: those are not argparse message IDs and stay as they are.
    if not isinstance(message, str) or HANGUL.search(message):
        return message
    korean = TEXT.get(message)
    if korean is None:
        missed().append(message)
        # Debug only: a warning would reach stderr through logging's last-resort handler, English
        # ID and all, ahead of the fixed Korean line.
        LOG.debug("argparse 문구 번역이 없습니다(%r)", message)
        return message
    return korean


def ngettext(singular: str, plural: str, count: int) -> str:
    # Korean has one form; still look both up so a missing plural ID is remembered too.
    one, many = gettext(singular), gettext(plural)
    return one if count == 1 else many


def install() -> None:
    """Point argparse's message lookups at ``TEXT`` (idempotent, process-wide)."""
    with _install_lock:
        if getattr(argparse, "_", None) is not gettext:
            setattr(argparse, "_", gettext)  # noqa: B010 - argparse declares no such attribute for pyright
            setattr(argparse, "ngettext", ngettext)  # noqa: B010


@contextmanager
def parsing() -> Iterator[None]:
    """Start a fresh miss record for the outermost parse; nested subcommand parses keep it."""
    depth = getattr(_state, "depth", 0)
    if depth == 0:
        missed().clear()
    _state.depth = depth + 1
    try:
        yield
    finally:
        _state.depth = depth


class Parser(argparse.ArgumentParser):
    """Korean section titles, help line and parse errors; subcommands inherit the class."""

    def __init__(self, *args, **kwargs):
        install()
        kwargs.setdefault("add_help", False)
        super().__init__(*args, **kwargs)
        self._optionals.title = "옵션"
        self._positionals.title = "인수"
        self.add_argument("-h", "--help", action="help", help="이 도움말 보기")

    def parse_known_args(self, *args, **kwargs):
        # parse_args goes through here too; its "unrecognized arguments" lookup comes after this
        # returns and still lands in the record, which is only cleared when a parse begins.
        with parsing():
            return super().parse_known_args(*args, **kwargs)

    def error(self, message):
        if missed():
            message = FALLBACK
        self.print_usage(sys.stderr)
        self.exit(2, f"{self.prog}: {message}\n`{self.prog} --help`로 사용할 수 있는 명령을 확인하세요.\n")
