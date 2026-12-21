"""T-107 D17: a standard exception's own text never reaches the user; the log keeps the cause,
masked (registered secrets, common secret shapes and the home folder)."""

import errno
import json
import logging
import sqlite3

import pytest

from agent_dev.adapters import failure_log
from agent_dev.domain import public_failure
from agent_dev.domain.errors import DomainError, ErrorCode

SECRET = "sk-live-registered-SECRET-4242"
HOME = "/home/tester-t107"


def _locked(tmp_path):
    path = tmp_path / "state.db"
    holder = sqlite3.connect(path)
    holder.execute("CREATE TABLE t (x)")
    holder.execute("BEGIN EXCLUSIVE")
    other = sqlite3.connect(path, timeout=0)
    try:
        with pytest.raises(sqlite3.OperationalError) as caught:
            other.execute("SELECT * FROM t")
        return caught.value
    finally:
        other.close()
        holder.close()


def _missing_table():
    connection = sqlite3.connect(":memory:")
    try:
        with pytest.raises(sqlite3.OperationalError) as caught:
            connection.execute("SELECT * FROM nothing_here")
        return caught.value
    finally:
        connection.close()


def test_the_user_gets_a_fixed_korean_sentence_by_kind(tmp_path):
    denied = PermissionError(errno.EACCES, "Permission denied", f"{HOME}/project/config.json")
    missing = FileNotFoundError(errno.ENOENT, "No such file or directory", f"{HOME}/gone.json")
    broken = json.JSONDecodeError("Expecting value", '{"a": }', 6)
    cases = {
        denied: "권한이 없어",
        missing: "파일이나 폴더가 없습니다",
        broken: "JSON",
        _locked(tmp_path): "사용 중입니다",
        _missing_table(): "작업 데이터를 읽지 못했습니다",
    }
    for exc, expected in cases.items():
        text = public_failure.describe(exc, subject="설정 읽기")
        assert text.startswith("설정 읽기: ") and expected in text, text
        assert str(exc) not in text and HOME not in text
    assert "1행 7열" in public_failure.describe(broken, subject="x")
    own = DomainError(ErrorCode.INVALID_INPUT, "이미 한국어인 문구입니다.")
    assert public_failure.describe(own, subject="x") == "이미 한국어인 문구입니다."


def test_the_log_tells_causes_apart(tmp_path):
    locked, missing = public_failure.diagnostic(_locked(tmp_path)), public_failure.diagnostic(_missing_table())
    assert locked["sqlite_errorname"] == "SQLITE_BUSY" and missing["sqlite_errorname"] == "SQLITE_ERROR"
    assert "nothing_here" in str(missing["message"])
    gone = public_failure.diagnostic(FileNotFoundError(errno.ENOENT, "x", "a.json"))
    denied = public_failure.diagnostic(PermissionError(errno.EACCES, "x", "a.json"))
    assert gone["errno"] == errno.ENOENT and denied["errno"] == errno.EACCES
    position = public_failure.diagnostic(json.JSONDecodeError("Expecting value", '{\n "a": }', 8))
    assert (position["lineno"], position["colno"], position["pos"]) == (2, 7, 8)
    try:
        try:
            raise PermissionError(errno.EACCES, "Permission denied", "inner.db")
        except OSError as inner:
            raise ValueError("wrapper") from inner
    except ValueError as outer:
        chained = public_failure.diagnostic(outer)
    assert chained["chain"][0]["errno"] == errno.EACCES and chained["chain"][0]["filename"] == "inner.db"


def test_the_written_log_masks_secrets_and_home_everywhere(monkeypatch, caplog):
    monkeypatch.setattr(failure_log, "homes", lambda: (HOME,))
    logger = logging.getLogger("t107.failure")
    try:
        try:
            raise PermissionError(errno.EACCES, f"denied with token {SECRET}", f"{HOME}/x/{SECRET}.json")
        except OSError as inner:
            raise RuntimeError(f"while reading {HOME}/settings with {SECRET}") from inner
    except RuntimeError as exc:
        with caplog.at_level(logging.WARNING, logger="t107.failure"):
            failure_log.log(logger, logging.WARNING, "settings read", exc, secrets=(SECRET,))
    (record,) = caplog.records
    assert record.exc_info is None and record.exc_text is None  # no raw traceback beside ours
    written = logging.Formatter("%(message)s").format(record)
    assert "settings read" in written and "Traceback" in written and "PermissionError" in written
    assert "'errno': 13" in written and "~/x/" in written  # the cause is kept, the home shown as ~
    assert SECRET not in written and HOME not in written


def test_a_web_failure_is_logged_with_the_projects_registered_values_masked(tmp_path, monkeypatch, caplog):
    """The final handler passes its project root: values registered there (not only common
    secret shapes) are masked in the log, and the response holds none of the cause."""
    import threading
    import urllib.error
    import urllib.request

    from agent_dev.ui.local_web import LocalWeb, make_server

    asked = []

    def registered(root):
        asked.append(root)
        return (SECRET,)

    monkeypatch.setattr(failure_log, "registered_secrets", registered)
    monkeypatch.setattr(failure_log, "homes", lambda: (HOME,))

    class Failing(LocalWeb):
        prefix = page = "failing"

        def get(self, action, query):
            raise PermissionError(errno.EACCES, f"denied {SECRET}", f"{HOME}/state/{SECRET}.db")

    server = make_server(Failing(tmp_path))
    threading.Thread(target=server.serve_forever, daemon=True).start()
    port = server.server_address[1]
    try:
        request = urllib.request.Request(f"http://127.0.0.1:{port}/api/failing/x", headers={"Host": f"127.0.0.1:{port}"})
        with caplog.at_level(logging.ERROR, logger="agent_dev.ui.local_web"), pytest.raises(urllib.error.HTTPError) as answer:
            urllib.request.urlopen(request, timeout=30)
        assert answer.value.code == 503 and SECRET not in answer.value.read().decode()
    finally:
        server.shutdown()
        server.server_close()
    assert asked and all(str(root).startswith(str(tmp_path)) for root in asked)
    written = "\n".join(logging.Formatter("%(message)s").format(r) for r in caplog.records)
    assert "PermissionError" in written and "~/state/" in written
    assert SECRET not in written and HOME not in written


def test_a_windows_path_and_a_cut_message_keep_nothing_of_a_secret():
    home = "C:\\Users\\tester"
    exc = PermissionError(errno.EACCES, "denied", f"{home}\\AppData\\{SECRET}.json")
    text = public_failure.render(exc, (SECRET,), (home,))
    assert SECRET not in text and "tester" not in text and "~" in text
    cut = RuntimeError("x" * (public_failure.MESSAGE_CHARS - 5) + SECRET)  # the cut falls inside the value
    assert SECRET[:5] not in public_failure.render(cut, (SECRET,), ())


def test_a_windows_sharing_violation_is_in_use_not_denied():
    violation = PermissionError(errno.EACCES, "The process cannot access the file")
    violation.winerror = 32  # what Windows sets beside EACCES
    assert "다른 프로그램이 쓰고 있습니다" in public_failure.describe(violation, subject="x")


def test_escaped_spellings_of_a_secret_and_a_home_never_reach_the_log(monkeypatch, caplog):
    """``str(OSError)`` writes its file name with ``repr``: quotes and backslashes come out
    escaped. The final log line is checked, not the fields one by one."""
    secret = "sk-q'uo\"te-PRIVATE-9191"
    home = "/home/o'brien-t107"
    monkeypatch.setattr(failure_log, "homes", lambda: (home,))
    exc = FileNotFoundError(errno.ENOENT, "missing", f"{home}/{secret}.json")
    wrapped = RuntimeError(repr(str(exc)))  # a message that already holds a repr
    wrapped.__cause__ = exc
    with caplog.at_level(logging.WARNING):
        failure_log.log(logging.getLogger("t107"), logging.WARNING, "read", wrapped, (secret,))
    written = "\n".join(logging.Formatter("%(message)s").format(r) for r in caplog.records)
    assert "FileNotFoundError" in written and "~/" in written
    assert "PRIVATE-9191" not in written and "brien" not in written


def test_a_setup_failure_masks_the_values_of_the_project_the_request_named(tmp_path, monkeypatch, caplog):
    """The setup server runs for project A; a request about project B that fails is logged with
    B's registered values masked (and A's)."""
    from test_project_setup import request, server

    from agent_dev.ui import setup_web

    first, second = tmp_path / "a", tmp_path / "b"
    first.mkdir()
    second.mkdir()
    values = {str(first.resolve()): "value-of-a-1111", str(second): "value-of-b-2222"}
    asked = []

    def registered(root):
        asked.append(str(root))
        return (values.get(str(root), ""),)

    def read(self):
        raise PermissionError(errno.EACCES, "denied", f"{self.root}/{values[str(second)]}/{values[str(first.resolve())]}")

    monkeypatch.setattr(failure_log, "registered_secrets", registered)
    monkeypatch.setattr(failure_log, "configuration_root", lambda root: root)
    monkeypatch.setattr(setup_web.ProjectSetup, "read", read)
    with server(first) as base, caplog.at_level(logging.ERROR, logger="agent_dev.ui.setup_web"):
        status, body = request(base, f"/api/setup/bootstrap?root={second}")
    assert status == 503 and b"value-of" not in body
    assert str(second) in asked and str(first.resolve()) in asked
    written = "\n".join(logging.Formatter("%(message)s").format(r) for r in caplog.records)
    assert "PermissionError" in written and "value-of" not in written


def test_logging_a_failure_never_asks_the_keychain(monkeypatch):
    """A locked or slow keychain must not delay an error reply: the log uses only values this
    process already holds. A timeout is remembered like a refusal, not asked again at once."""
    import base64
    import subprocess

    from agent_dev.adapters import os_vault

    os_vault.forget_cache()
    calls = []

    def slow(self, arguments, stdin=None):
        calls.append(arguments)
        raise os_vault.VaultError("unavailable")  # what _run gives for a timeout

    monkeypatch.setattr(os_vault.Keychain, "_run", slow)
    monkeypatch.setattr(os_vault, "reader", lambda kind, *a: os_vault.Keychain() if kind == "keychain" else None)
    entry = {"kind": "keychain", "token": "a" * 32}
    monkeypatch.setattr(failure_log, "registered_secrets", lambda root: (os_vault.reveal_value(entry),))
    monkeypatch.setattr(failure_log, "configuration_root", lambda root: root)
    try:
        assert failure_log.registered("/project") == () and calls == []
        for _ in range(2):
            with pytest.raises(os_vault.VaultError):
                os_vault.reveal_value(entry)
        assert len(calls) == 1  # the timeout was remembered

        os_vault.forget_cache()
        text = os_vault.PREFIX + base64.urlsafe_b64encode(SECRET.encode()).decode()
        monkeypatch.setattr(
            os_vault.Keychain, "_run",
            lambda self, arguments, stdin=None: calls.append(arguments) or subprocess.CompletedProcess(arguments, 0, text + "\n", ""),
        )
        assert os_vault.reveal_value(entry) == SECRET and len(calls) == 2
        assert failure_log.registered("/project") == (SECRET,) and len(calls) == 2  # held, not asked
    finally:
        os_vault.forget_cache()


def test_a_folder_that_is_not_a_project_still_masks_the_shared_values(monkeypatch):
    """A request may name a folder that is no project (any more): its read fails, and the log
    still masks this device's shared connection values instead of nothing."""
    def no_project(root):
        raise DomainError(ErrorCode.INVALID_INPUT, "프로젝트가 아닙니다.")

    monkeypatch.setattr(failure_log, "configuration_root", no_project)
    monkeypatch.setattr(failure_log.CredentialStore, "shared_state", staticmethod(lambda directory=None: ((SECRET,), [])))
    assert failure_log.registered("/not-a-project") == (SECRET,)
    assert failure_log.registered(None) == (SECRET,)
