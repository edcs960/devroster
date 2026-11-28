"""One environment-name rule for the Gemini login judgment, the run environment and masking
(T-58, D12): without case on Windows, exact elsewhere, a name already present always stays."""

import pytest

from agent_dev.adapters import gemini_login
from agent_dev.domain.env_names import fill_missing, fold, lookup, matching


def test_fold_and_lookup():
    assert fold("Path", windows=True) == "PATH" and fold("Path", windows=False) == "Path"
    values = {"gemini_api_key": "a", "Gemini_Api_Key": "b"}
    assert lookup(values, "GEMINI_API_KEY", windows=True) == "a"
    assert lookup(values, "GEMINI_API_KEY", windows=False) is None
    assert matching(values, "GEMINI_API_KEY", windows=True) == ["a", "b"]
    assert lookup({"google_api_key": "g"}, "GOOGLE_API_KEY", windows=True) == "g"


def test_fill_missing_keeps_present_names_and_the_first_spelling():
    base = {"Path": "C:/bin", "GEMINI_API_KEY": ""}
    extra = {"PATH": "x", "gemini_api_key": "y", "A": "1", "a": "2", "New": "n"}
    merged = fill_missing(base, extra, windows=True)
    assert merged == {"Path": "C:/bin", "GEMINI_API_KEY": "", "A": "1", "New": "n"}
    assert base == {"Path": "C:/bin", "GEMINI_API_KEY": ""}  # input unchanged
    posix = fill_missing(base, extra, windows=False)
    assert posix["PATH"] == "x" and posix["gemini_api_key"] == "y" and posix["a"] == "2"


@pytest.fixture
def app_home(tmp_path, monkeypatch):
    for name in (*gemini_login.KEY_NAMES, *gemini_login.SWITCH_NAMES):
        monkeypatch.delenv(name, raising=False)
    folder = tmp_path / "gemini-home" / ".gemini"
    folder.mkdir(parents=True)
    return folder


@pytest.mark.parametrize("windows", [True, False])
def test_judgment_and_masking_follow_the_same_rule(app_home, monkeypatch, windows):
    monkeypatch.setattr(gemini_login, "windows_names", lambda: windows)
    (app_home / ".env").write_text("gemini_api_key=fixture-lower-123456\nPATH=/elsewhere\n", encoding="utf-8")
    state = gemini_login.login_state({"Path": "/bin"}, home=app_home.parent)
    secrets = gemini_login.app_home_secrets(app_home.parent)
    if windows:
        assert state["kind"] == "api_key"
        assert secrets == {"fixture-lower-123456"}  # the key the run uses is masked
    else:
        assert state["kind"] == "none"  # POSIX: a lower-case name is not the key
        assert secrets == set()


def test_mixed_case_google_names_are_masked_and_judged_on_windows(app_home, monkeypatch):
    monkeypatch.setattr(gemini_login, "windows_names", lambda: True)
    (app_home / ".env").write_text(
        "Google_Api_Key=fixture-mixed-123456\ngoogle_genai_use_vertexai=true\n", encoding="utf-8"
    )
    assert gemini_login.login_state({}, home=app_home.parent)["kind"] == "vertex"
    assert gemini_login.app_home_secrets(app_home.parent) == {"fixture-mixed-123456"}


def test_forced_encrypted_storage_switch_ignores_case_on_windows(app_home, monkeypatch):
    monkeypatch.setattr(gemini_login, "windows_names", lambda: True)
    (app_home / "settings.json").write_text('{"security":{"auth":{"selectedType":"oauth-personal"}}}', encoding="utf-8")
    (app_home / ".env").write_text("gemini_force_encrypted_file_storage=true\n", encoding="utf-8")
    assert gemini_login.login_state({}, home=app_home.parent)["kind"] != "google_missing"


def test_shared_key_is_not_added_twice_on_windows(monkeypatch):
    from agent_dev.adapters.credential_store import CredentialStore

    monkeypatch.setattr(CredentialStore, "shared_entry", staticmethod(lambda _name: {"GEMINI_API_KEY": "shared"}))
    monkeypatch.setattr(gemini_login, "windows_names", lambda: True)
    assert gemini_login.probe_environment({"gemini_api_key": "own"}, shared=True) == {"gemini_api_key": "own"}
    monkeypatch.setattr(gemini_login, "windows_names", lambda: False)
    assert gemini_login.probe_environment({"gemini_api_key": "own"}, shared=True)["GEMINI_API_KEY"] == "shared"


def test_judgment_reads_multi_line_and_colon_values_like_gemini(app_home):
    (app_home / ".env").write_text('GOOGLE_GENAI_USE_VERTEXAI: true\nGOOGLE_API_KEY="fixture\nkey"\n', encoding="utf-8")
    assert gemini_login.login_state({}, home=app_home.parent)["kind"] == "vertex"
    assert gemini_login.app_home_secrets(app_home.parent) == {"fixture\nkey"}
