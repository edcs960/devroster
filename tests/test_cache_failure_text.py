"""T-107 PR4 (D17): the isolation cache's failures reach the user as Korean sentences; the
operating system's own English text stays in the masked log."""

import errno
import logging
from types import SimpleNamespace

import pytest

from agent_dev.adapters import gate_sandbox, sandbox_cache_use, sandbox_env


def test_cache_prepare_failure_keeps_os_text_in_the_log(tmp_path, caplog):
    blocker = tmp_path / "file"
    blocker.write_text("x")  # the cache's parent is a file: making its folders fails
    with caplog.at_level(logging.WARNING, logger="agent_dev.adapters.failure_log"):
        why, note = sandbox_env.prepare(str(blocker / "key"), tmp_path)
    assert why.startswith(sandbox_env.PREPARE_FAILED + ": ") and note == ""
    assert "directory" not in why.lower() and "errno" not in why.lower()
    assert "sandbox cache prepare failed" in caplog.text and "NotADirectoryError" in caplog.text


def test_cache_hold_failure_keeps_os_text_in_the_log(monkeypatch, caplog):
    def refuse(*_args, **_kwargs):
        raise OSError(errno.EACCES, "Permission denied", "/cache/locks/key")

    monkeypatch.setattr(sandbox_cache_use, "hold_shared", refuse)
    spec = SimpleNamespace(cache="/cache/key", read_only=False, cache_root="/cache", cache_record=None)
    with (
        caplog.at_level(logging.WARNING, logger="agent_dev.adapters.failure_log"),
        pytest.raises(gate_sandbox.SandboxUnavailable) as caught,
    ):
        gate_sandbox._hold(spec)
    text = str(caught.value)
    assert sandbox_env.PREPARE_FAILED in text and "권한" in text
    assert "Permission denied" not in text and "Permission denied" in caplog.text



def test_devroster_own_refusal_passes_through_unlogged(caplog):
    # The isolation cache refuses with its own Korean sentence (public_failure.Refusal, still an
    # OSError): shown as is and not logged as a failure. Marked by type, never by its text: a
    # standard exception quoting a Korean file name is the system's and stays in the log.
    import shutil

    from agent_dev.adapters.failure_log import public_text
    from agent_dev.domain.public_failure import Refusal, own_sentence

    busy = Refusal("격리 캐시를 비우는 중이라 실행하지 않았습니다. 잠시 뒤 다시 실행하세요.")
    with caplog.at_level(logging.WARNING, logger="agent_dev.adapters.failure_log"):
        assert public_text(busy, subject="캐시", what="x") == busy.args[0]
    assert caplog.text == ""
    quoted = shutil.ReadError("비공개_자료.zip is not a zip file")
    assert own_sentence(quoted) is None and own_sentence(OSError("한국어 문장")) is None
    with caplog.at_level(logging.WARNING, logger="agent_dev.adapters.failure_log"):
        text = public_text(quoted, subject="캐시", what="y")
    assert "zip" not in text and "비공개_자료" not in text and "is not a zip file" in caplog.text


def test_a_changed_cache_keeps_its_system_cause_in_the_log(tmp_path, caplog):
    with pytest.raises(sandbox_env.CacheChanged) as caught:
        sandbox_env._open_folder(str(tmp_path / "missing"))
    assert caught.value.__cause__ is not None and "No such file" not in str(caught.value)
    with caplog.at_level(logging.WARNING, logger="agent_dev.adapters.sandbox_env"):
        assert sandbox_env._changed(caught.value, "prepare refused") == str(caught.value)
    assert "prepare refused" in caplog.text and "FileNotFoundError" in caplog.text
    caplog.clear()
    with caplog.at_level(logging.WARNING, logger="agent_dev.adapters.sandbox_env"):
        assert sandbox_env._changed(sandbox_env.CacheChanged("소유자가 다름"), "z") == "소유자가 다름"
    assert caplog.text == ""


@pytest.mark.parametrize("content", ["{not json", "{}"])
def test_an_unreadable_mcp_record_is_said_in_devroster_s_own_words(tmp_path, content):
    from agent_dev.domain.public_failure import describe

    record = tmp_path / "mcp.json"
    record.write_text(content, encoding="utf-8")
    with pytest.raises(OSError) as caught:
        sandbox_env.mcp_keys(str(record))
    assert describe(caught.value, subject="격리 캐시를 비우지 못했습니다").startswith("MCP 격리 캐시 기록을 읽지 못했습니다")
