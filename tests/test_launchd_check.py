"""``devroster launchd-check``: the app screen's check before a revert runs ②a's rule by its own code.

Reviews b-10 to b-15: a one-line copy of the rule kept drifting from it (one domain only, a longer
time limit, the file read first...). The check reads both domains through the watch's own reader
and the file through its own parser, and ``lo.still`` answers. No ``launchctl`` runs here: the
listings are given.
"""

from __future__ import annotations

import plistlib

import pytest

from agent_dev import entrypoints
from agent_dev.adapters import launchd_check
from agent_dev.domain import launchd_overrides as lo
from agent_dev.domain import launchd_text as lt

NAME = "com.example.n01"
FORGED = b'com.example.x" => enabled\n\t\t"com.example.n01'


def listing(*pairs: tuple[bytes, bytes]) -> bytes:
    return (b"\tdisabled services = {\n" + b"".join(b'\t\t"' + name + b'" => ' + value + b"\n" for name, value in pairs)
            + b"\t}\n")


AGREED = listing((NAME.encode(), b"disabled"), (b"com.example.b", b"enabled"))
FILE = {NAME: True, "com.example.b": False}


def ask(gui: lo.DomainRead | bytes, user: lo.DomainRead | bytes, file: dict | bytes | None, *, console: int | None = 501,
        order: list[str] | None = None) -> bool:
    said = order if order is not None else []

    def read(domain: str, uid: int) -> lo.DomainRead:
        assert uid == 501
        said.append(domain)
        given = gui if domain == lo.GUI else user
        return lo.parse(given) if isinstance(given, bytes) else given

    def plist() -> lo.PlistRead | None:
        said.append("file")
        if file is None:
            return None
        return lo.parse_plist(file if isinstance(file, bytes) else plistlib.dumps(file))

    return launchd_check.answer(NAME, lo.DISABLED, 501, read, lambda: console, plist)


def test_both_domains_and_the_file_agreeing_on_the_changed_value_say_same():
    assert ask(AGREED, AGREED, FILE)


@pytest.mark.parametrize(("gui", "user", "file"), [
    # the file lags: the listing dropped the name, the file still holds it (review b-13)
    (listing((b"com.example.b", b"enabled")), listing((b"com.example.b", b"enabled")), FILE),
    # a newline inside another name prints well formed lines of their own (review b-12)
    (listing((FORGED, b"disabled")), listing((FORGED, b"disabled")), {FORGED.decode(): True}),
    (listing((FORGED, b"disabled")), listing((FORGED, b"disabled")), {FORGED.decode(): True, NAME: True}),
    # a line out of shape, the name twice, the value moved on, a lost frame, a number for a boolean
    (AGREED + b"tail\n", AGREED, FILE),
    (listing((NAME.encode(), b"disabled"), (NAME.encode(), b"disabled")), AGREED, FILE),
    (listing((NAME.encode(), b"enabled")), listing((NAME.encode(), b"enabled")), {NAME: False}),
    (b"", AGREED, FILE),
    (AGREED, AGREED, plistlib.dumps({NAME: True, "com.example.b": 0})),
    # the other domain: the name twice there, or a file that reads inverted there (review b-15)
    (AGREED, listing((NAME.encode(), b"disabled"), (NAME.encode(), b"disabled")), FILE),
    (AGREED, listing((NAME.encode(), b"enabled"), (b"com.example.b", b"disabled")), FILE),
    # the two domains differ, a line over the limit, no file
    (AGREED, listing((NAME.encode(), b"disabled")), FILE),
    (listing((NAME.encode(), b"disabled"), (b"com.example." + b"x" * 4096, b"enabled")), AGREED,
     {**FILE, "com.example." + "x" * 4096: False}),
    (AGREED, AGREED, None),
])
def test_anything_the_rule_would_not_name_a_command_by_says_different(gui, user, file):
    assert not ask(gui, user, file)


def test_a_failed_or_slow_read_is_no_answer():
    # the watch's reader: exit code, time limit (1 second, review b-15) and size limits come with it
    assert not ask(lo.failed(lo.TIMEOUT), AGREED, FILE, console=501)
    assert not ask(AGREED, lo.failed("exec"), FILE)


def test_without_a_gui_session_of_this_user_the_user_domain_alone_answers():
    assert ask(lo.failed("exec"), AGREED, FILE, console=0)
    assert not ask(lo.failed("exec"), listing((b"com.example.b", b"enabled")), FILE, console=0)


def test_the_file_is_read_after_the_listing():
    # a value saved while the listing was read is not missed (review b-14)
    order: list[str] = []
    ask(AGREED, AGREED, FILE, order=order)
    assert order == [lo.GUI, lo.USER, "file"]


def test_a_name_that_is_no_text_says_different():
    def read(domain: str, uid: int) -> lo.DomainRead:
        raise AssertionError("nothing is read for a name no listing can hold")

    assert not launchd_check.answer("\udc80", lo.DISABLED, 501, read, lambda: 501, lambda: None)


@pytest.mark.parametrize("arguments", [[], [NAME], [NAME, "none"], [NAME, "disabled", "more"], ["", "disabled"]])
def test_the_command_takes_a_name_and_the_changed_value(arguments, capsys):
    with pytest.raises(SystemExit) as stopped:
        entrypoints.main(["launchd-check", *arguments])
    assert stopped.value.code == 2 and lt.CHECK_USAGE in capsys.readouterr().err


def test_the_screen_line_names_the_command_with_the_name_quoted():
    line = lt.check_first({"label": "com.example.n01 x", "after": "disabled"})
    assert "devroster launchd-check 'com.example.n01 x' disabled " in line


def test_the_installed_command_checks_before_anything_writes_in_the_managed_folder(tmp_path, monkeypatch):
    # ``devroster`` is ``agent_dev.fa:main``: the check comes before the CLI home and folder trust
    # are set up there (review b-16).
    from agent_dev import fa

    home = tmp_path / "dr"
    home.mkdir()
    monkeypatch.setenv("DEVROSTER_HOME", str(home))
    monkeypatch.setenv("HOME", str(tmp_path / "user"))
    with pytest.raises(SystemExit) as stopped:
        fa.main(["launchd-check"])
    assert stopped.value.code == 2 and list(home.iterdir()) == []
    assert not (tmp_path / "user").exists()
