"""argparse's own messages in Korean (T-107 D16): the table, the fallback, the CLI and app help."""

import argparse
import ast
import logging
import re
import subprocess
import sys
from pathlib import Path

import pytest
from injection_fixtures import minimal_env

from agent_dev import app
from agent_dev.adapters import command_line
from agent_dev.core import cli_korean

HANGUL = re.compile(r"[가-힣]")
NAMED = re.compile(r"%\((\w+)\)[sr]")
POSITIONAL = re.compile(r"%[sr]")
ROOT = Path(__file__).resolve().parents[1]
FORMAT_ONLY = {"%(heading)s:", "argument %(argument_name)s: %(message)s"}
# The OS's own English reason is left out on purpose (D17); every other placeholder stays.
DROPPED = {"can't open '%(filename)s': %(error)s": {"error"}}
# Section titles, help lines and wrappers, not sentences.
NOT_SENTENCES = FORMAT_ONLY | {
    " (default: %(default)s)", "%(prog)s: error: %(message)s\n", "%(prog)s: warning: %(message)s\n", "options",
    "positional arguments", "show program's version number and exit", "show this help message and exit",
    "subcommands", "usage: ",
}  # fmt: skip


def argparse_ids():
    """Every message ID the running Python's argparse looks up through ``_`` and ``ngettext``."""
    with open(argparse.__file__, encoding="utf-8") as source:
        tree = ast.parse(source.read())
    ids = set()
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call) or not isinstance(node.func, ast.Name):
            continue
        count = {"_": 1, "ngettext": 2}.get(node.func.id, 0)
        ids |= {arg.value for arg in node.args[:count] if isinstance(arg, ast.Constant)}
    return ids


def english_words(text, *names):
    """English words left once the usage lines (argparse's names), option names, quoted values
    and the given names are taken out."""
    text = "\n".join(line for line in text.splitlines() if not line.startswith(("사용법:", " ")))
    for name in names:
        text = text.replace(name, " ")
    text = re.sub(r"`[^`]*`|'[^']*'|(?<![\w])-{1,2}[\w-]+|\[[^\]]*\]|\{[^}]*\}|\b[A-Z_]{2,}\b", " ", text)
    return re.findall(r"[A-Za-z]{3,}", text)


def test_table_has_every_argparse_message_id():
    ids = argparse_ids()
    assert len(ids) >= 30  # the AST walk found argparse's lookups at all
    assert not sorted(ids - set(cli_korean.TEXT)), "argparse에 번역 없는 문구가 생겼습니다. cli_korean.TEXT에 넣으세요."


@pytest.mark.parametrize(("source", "korean"), sorted(cli_korean.TEXT.items()))
def test_each_translation_is_korean_and_formats_like_the_original(source, korean):
    if source not in FORMAT_ONLY:
        assert HANGUL.search(korean)
    if source not in NOT_SENTENCES:
        assert korean.endswith(".")  # D3: the cause is a sentence; the --help line is the action
    assert set(NAMED.findall(korean)) == set(NAMED.findall(source)) - DROPPED.get(source, set())
    positional = POSITIONAL.findall(source)
    assert len(POSITIONAL.findall(korean)) == len(positional)
    values = {name: "x" for name in NAMED.findall(source)}
    if positional:
        korean % tuple("x" for _ in positional)
    else:
        korean % values


def parse(capsys, parser, argv):
    with pytest.raises(SystemExit) as stop:
        parser.parse_args(argv)
    captured = capsys.readouterr()
    return stop.value.code, captured.out + captured.err


CASES = [
    (["workflow", "approve", "W", "--decision", "승인"], "devroster workflow approve",
     # Python 3.11 quotes each choice ('approved', 'rejected'); 3.12+ does not.
     "--decision: 고를 수 없는 값입니다('승인'). 다음 중 하나를 쓰세요("),
    (["workflow", "save", "s", "--expected-version", "문자"], "devroster workflow save",
     "--expected-version: 값의 형식이 맞지 않습니다('문자', 필요한 형식 int)."),
    (["workflow", "show"], "devroster workflow show", "필요한 인수가 빠졌습니다(workflow_id)."),
    (["workflow", "list", "extra"], "devroster", "알 수 없는 인수입니다(extra)."),
    (["workflow", "bogus"], "devroster workflow", "고를 수 없는 값입니다('bogus')."),
]  # fmt: skip


@pytest.mark.parametrize(("argv", "prog", "expected"), CASES)
def test_cli_parse_errors_are_korean(capsys, argv, prog, expected):
    code, text = parse(capsys, command_line.parser(), argv)
    assert code == 2
    assert f"{prog}: " in text and expected in text
    if expected.endswith("쓰세요("):
        assert re.search(r"쓰세요\('?approved'?, '?rejected'?\)\.", text), text
    assert "사용법: " in text and f"`{prog} --help`로" in text
    assert not english_words(text, prog, "(extra)", "형식 int", "approved", "rejected", "workflow_id", "presets, list, show, save, validate, "
                             "preview, apply, export, import, approve, state"), text


def test_a_missing_inner_id_gives_the_fixed_korean_line(capsys, monkeypatch):
    # Korean input, translated outer "argument ...: ...", English inner "invalid choice": no half-English line.
    monkeypatch.delitem(cli_korean.TEXT, "invalid choice: %(value)r (choose from %(choices)s)")
    monkeypatch.delitem(cli_korean.TEXT, "invalid choice: %(value)r, maybe you meant %(closest)r? (choose from %(choices)s)",
                        raising=False)
    code, text = parse(capsys, command_line.parser(), ["workflow", "approve", "W", "--decision", "승인"])
    assert code == 2
    assert f"devroster workflow approve: {cli_korean.FALLBACK}" in text
    assert "invalid choice" not in text and "choose from" not in text and "승인" not in text


def test_the_miss_record_starts_over_with_each_parse(capsys, monkeypatch):
    parser = command_line.parser()
    monkeypatch.delitem(cli_korean.TEXT, "unrecognized arguments: %s")
    _, text = parse(capsys, parser, ["workflow", "list", "extra"])
    assert cli_korean.FALLBACK in text
    monkeypatch.undo()
    assert parser.parse_args(["workflow", "list"]).namespace == "workflow"
    _, text = parse(capsys, parser, ["workflow", "show"])
    assert "필요한 인수가 빠졌습니다(workflow_id)" in text and cli_korean.FALLBACK not in text


def test_cli_help_is_korean(capsys):
    code, text = parse(capsys, command_line.parser(), ["--help"])
    assert code == 0
    assert text.startswith("사용법: devroster ")
    for english in ("usage:", "options:", "positional arguments", "show this help message"):
        assert english not in text


def test_app_help_is_korean_with_its_own_description(capsys):
    code, text = parse(capsys, app.argument_parser(), ["--help"])
    assert code == 0
    assert text.startswith("사용법: devroster app ")
    assert "로컬 웹 작업 공간을 띄우고 브라우저로 엽니다." in text
    assert "Desktop launcher" not in text
    assert not english_words(text, "devroster app", "형식 int"), text


def test_app_parse_error_is_korean(capsys):
    code, text = parse(capsys, app.argument_parser(), ["--port", "문자"])
    assert code == 2
    assert "devroster app: --port: 값의 형식이 맞지 않습니다('문자', 필요한 형식 int)." in text
    assert not english_words(text, "devroster app", "형식 int"), text


def test_a_missing_plural_id_is_remembered_too(monkeypatch):
    monkeypatch.delitem(cli_korean.TEXT, "expected %s arguments")
    with cli_korean.parsing():
        assert cli_korean.ngettext("expected %s argument", "expected %s arguments", 1) == "값이 %s개 필요합니다."
        assert cli_korean.missed() == ["expected %s arguments"]


def test_a_miss_leaves_no_english_on_stderr_without_log_handlers(tmp_path):
    # A fresh process with no logging set up: only the fixed Korean line, no English ID anywhere.
    script = (
        "from agent_dev.core import cli_korean\n"
        "del cli_korean.TEXT['invalid choice: %(value)r (choose from %(choices)s)']\n"
        "cli_korean.TEXT.pop('invalid choice: %(value)r, maybe you meant %(closest)r? (choose from %(choices)s)', None)\n"
        "parser = cli_korean.Parser(prog='devroster x')\n"
        "parser.add_argument('--decision', choices=['approved', 'rejected'])\n"
        "parser.parse_args(['--decision', '승인'])\n"
    )
    env = {**minimal_env(tmp_path), "PYTHONPATH": str(ROOT), "PYTHONIOENCODING": "utf-8"}
    result = subprocess.run([sys.executable, "-c", script], cwd=tmp_path, env=env, capture_output=True,
                            text=True, encoding="utf-8", timeout=30, check=False)  # fmt: skip
    assert result.returncode == 2
    assert f"devroster x: {cli_korean.FALLBACK}" in result.stderr
    assert "invalid choice" not in result.stderr and "choose from" not in result.stderr, result.stderr


def test_a_miss_is_logged_below_warning(caplog, monkeypatch):
    monkeypatch.delitem(cli_korean.TEXT, "unrecognized arguments: %s")
    caplog.set_level(logging.DEBUG, logger=cli_korean.__name__)
    with cli_korean.parsing():
        cli_korean.gettext("unrecognized arguments: %s")
    records = [r for r in caplog.records if r.name == cli_korean.__name__]
    assert records and all(r.levelno < logging.WARNING for r in records)


def test_our_own_titles_passing_through_gettext_are_not_misses():
    # Python 3.11 passes add_subparsers' title and description (ours, Korean or None) through ``_``.
    with cli_korean.parsing():
        assert cli_korean.gettext("명령") == "명령"
        assert cli_korean.gettext(None) is None  # type: ignore[arg-type]
        assert cli_korean.missed() == []
        parser = cli_korean.Parser(prog="devroster x")
        parser.add_subparsers(dest="name", title="명령", metavar="<명령>").add_parser("go")
        parser.parse_args(["go"])
        assert cli_korean.missed() == []


def test_install_is_idempotent():
    cli_korean.install()
    cli_korean.install()
    assert argparse._ is cli_korean.gettext  # type: ignore[attr-defined]
    assert argparse.ngettext is cli_korean.ngettext  # type: ignore[attr-defined]
