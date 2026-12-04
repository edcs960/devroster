"""Which login the Gemini CLI will use, from local files only (T-76).

Reads the app-private Gemini home (`settings.json`, `.env`, whether `oauth_creds.json` exists)
and the environment a run receives; never starts a process, opens a socket or reads a keychain.
Values stay in memory: results carry kinds, names and paths, never a key or token.

The order follows Gemini CLI's non-interactive rules: `security.auth.enforcedType` must match,
`security.auth.selectedType` (old `selectedAuthType`) wins over environment variables, and the
environment order is GCA > VERTEXAI > BASE_URL > API_KEY > ADC (`getAuthTypeFromEnv`). Switches
count only when exactly "true"; a `.env` value is used only when the name is not in the
environment at all (`loadEnvironment`).

The CLI would also read a `.env` from the work folder and its parents, or the app home `.env`;
the Gemini runner hides those names (runners.gemini_env, T-58) so the app home `.gemini/.env`
judged here is the only file a run loads. Names are compared the way the platform compares them
(domain.env_names: without case on Windows) and the file is parsed with Gemini's own dotenv rules
(domain.dotenv_format). Runs that still fail are caught by the failure messages (exit code 41).

Since 2026-06-18 Gemini CLI no longer serves Google AI Pro/Ultra subscriptions or the free
Code Assist for individuals; paid Gemini API keys, Vertex AI (Gemini Enterprise Agent Platform)
and Code Assist Standard/Enterprise keep working.
"""

from __future__ import annotations

import json
import os
from pathlib import Path

from agent_dev.core.io import UnsafeFile, read_regular_file
from agent_dev.domain import dotenv_format
from agent_dev.domain.env_names import fill_missing, lookup, matching

SETTINGS_LIMIT = 100_000
KEY_NAMES = (
    "GEMINI_API_KEY", "GOOGLE_API_KEY", "GOOGLE_CLOUD_PROJECT", "GOOGLE_CLOUD_PROJECT_ID",
    "GOOGLE_CLOUD_LOCATION", "GOOGLE_APPLICATION_CREDENTIALS", "GOOGLE_GEMINI_BASE_URL",
)
SWITCH_NAMES = (
    "GOOGLE_GENAI_USE_GCA", "GOOGLE_GENAI_USE_VERTEXAI", "GEMINI_CLI_USE_COMPUTE_ADC", "CLOUD_SHELL",
    "GEMINI_FORCE_ENCRYPTED_FILE_STORAGE",
)

# kind -> (ready, short label, cause, next action). One place for the wording (T-33).
MESSAGES = {
    "api_key": (True, "API 키(GEMINI_API_KEY)", "Gemini API 키로 실행합니다. 실제 접근은 실행할 때 확인합니다.", ""),
    "api_key_unverified": (False, "API 키 방식 · 키를 찾지 못함", "Gemini CLI가 API 키 방식으로 설정되어 있지만 키를 찾지 못했습니다.", "AI 도구 화면의 API 키에 GEMINI_API_KEY를 저장해주세요."),
    "vertex": (True, "Gemini Enterprise Agent Platform(Vertex AI)", "Vertex AI 설정으로 실행합니다. 실제 접근은 실행할 때 확인합니다.", ""),
    "vertex_incomplete": (False, "Vertex AI 설정 부족", "Gemini CLI가 Vertex AI 방식인데 GOOGLE_CLOUD_PROJECT·GOOGLE_CLOUD_LOCATION 또는 GOOGLE_API_KEY가 없습니다.", "앱 실행 환경이나 앱 전용 Gemini 홈의 .env에 설정해주세요."),
    "google_org": (True, "Google 로그인 · Google Cloud 프로젝트", "Google Cloud 프로젝트가 있는 Google 로그인(Code Assist Standard·Enterprise, 조직 계정)으로 실행합니다. 실제 접근은 실행할 때 확인합니다.", ""),
    "google_personal": (True, "개인 Google 로그인 · 2026-06-18부터 중단", "Gemini CLI가 개인 Google 로그인(Google AI Pro·Ultra·무료) 요청을 2026-06-18부터 처리하지 않습니다.", "AI 도구 화면에서 Gemini API 키로 바꾸거나 다른 AI 도구를 선택해주세요."),
    "google_missing": (False, "Google 로그인 기록 없음", "Gemini CLI가 Google 로그인 방식인데 앱 전용 Gemini 홈에 로그인 기록이 없습니다.", "AI 도구 화면에서 Gemini API 키를 저장해주세요."),
    "adc": (True, "Google Cloud 기본 자격 증명", "Google Cloud 기본 자격 증명으로 실행합니다. DevRoster는 이 자격 증명을 확인할 수 없어 실제 접근은 실행할 때 확인합니다.", ""),
    "gateway": (False, "사용자 지정 Gemini 주소", "Gemini CLI가 사용자 지정 주소(GOOGLE_GEMINI_BASE_URL) 방식인데, 이 방식은 비대화형 실행에서 지원되지 않습니다.", "GEMINI_API_KEY를 쓰도록 바꿔주세요."),
    "external": (True, "외부 인증", "Gemini CLI 설정의 외부 인증으로 실행합니다. 실제 접근은 실행할 때 확인합니다.", ""),
    "enforced_mismatch": (False, "관리 설정과 다른 로그인 종류", "Gemini CLI 관리 설정이 요구하는 로그인 종류와 현재 로그인 종류가 다릅니다.", "관리자가 정한 방식으로 다시 설정해주세요."),
    "none": (False, "로그인 필요", "Gemini CLI 로그인 방식이 설정되어 있지 않습니다.", "AI 도구 화면의 API 키에 GEMINI_API_KEY를 저장해주세요."),
    "unreadable": (False, "설정을 읽지 못함", "앱 전용 Gemini 설정(settings.json·.env)을 읽지 못했습니다.", "파일이 깨졌거나 너무 크거나 링크인지 확인해주세요."),
}
# Exit code 41 (FATAL_AUTHENTICATION_ERROR) with any other kind.
AUTH_FAILED = "Gemini CLI 인증에 실패했습니다. AI 도구 화면에서 Gemini 로그인 종류(API 키·Google Cloud 프로젝트)를 확인해주세요."
KEY_IGNORED = "CLI 설정이 Google 로그인이라 GEMINI_API_KEY를 쓰지 않습니다."
# Kinds that fail before the Gemini process starts (api_key_unverified may still run: the CLI
# keychain can hold the key, which DevRoster does not read).
FAIL_EARLY = frozenset({"none", "unreadable", "enforced_mismatch", "google_missing", "vertex_incomplete", "gateway"})
# Kinds named in a failure after the process ran.
FAILURE_KINDS = frozenset({"google_personal", "google_missing", "none", "api_key_unverified", "vertex_incomplete", "enforced_mismatch", "gateway"})

_ENV_TYPES = {
    "oauth-personal": "google",
    "gemini-api-key": "api_key",
    "vertex-ai": "vertex",
    "compute-default-credentials": "adc",
    "cloud-shell": "adc",
    "gateway": "gateway",
}


class Unreadable(Exception):
    pass


def app_gemini_home() -> Path:
    """Always the app-private home: runners override GEMINI_CLI_HOME with it (isolated_environment)."""
    from agent_dev.core.cli_home import cli_homes

    return cli_homes()["GEMINI_CLI_HOME"]


def windows_names() -> bool:
    """Whether environment names compare without case here. One place, so tests can run the
    Windows rule on any platform (changing os.name breaks pathlib)."""
    return os.name == "nt"


def _read_limited(path: Path) -> str | None:
    try:
        data = read_regular_file(path, SETTINGS_LIMIT, follow_links=False)
    except FileNotFoundError:
        return None
    except (OSError, UnsafeFile) as error:
        raise Unreadable(path.name) from error
    try:
        return data.decode("utf-8")
    except UnicodeDecodeError as error:
        raise Unreadable(path.name) from error


# The names of the app home `.gemini/.env` a Gemini run receives (T-73 1c-2a): what chooses and
# uses its login, and a proxy. Any other name there (NODE_OPTIONS, a tool path) is blanked, so
# neither DevRoster nor Gemini's own loader puts it into the run.
PROXY_NAMES = ("HTTP_PROXY", "HTTPS_PROXY", "NO_PROXY", "ALL_PROXY")
CLOUD_SHELL_PROJECT = "cloudshell-gca"  # what Gemini assigns in Cloud Shell when no file names one


def run_name(name: str) -> bool:
    upper = name.upper()
    return upper in RUN_NAMES or upper in PROXY_NAMES


def run_env(dotenv: dict[str, str]) -> dict[str, str]:
    """The app home .env as a run receives it: allowed names with their values, others blanked."""
    return {name: value if run_name(name) else "" for name, value in dotenv.items()}


def run_values(environment, dotenv: dict[str, str], *, windows: bool) -> dict[str, str]:
    """The values a run ends up with: the environment, then the app home .env filling only the
    names it lacks (allowed ones; others blank), then Cloud Shell's own assignment of
    GOOGLE_CLOUD_PROJECT from that file whatever the environment holds (Gemini CLI 0.71.1)."""
    values = fill_missing({name: str(value) for name, value in dict(environment or {}).items()}, run_env(dotenv),
                          windows=windows)  # fmt: skip
    if lookup(values, "CLOUD_SHELL", windows=windows) == "true":
        for name in [n for n in values if n.upper() == "GOOGLE_CLOUD_PROJECT"]:
            del values[name]
        values["GOOGLE_CLOUD_PROJECT"] = lookup(dotenv, "GOOGLE_CLOUD_PROJECT", windows=windows) or CLOUD_SHELL_PROJECT
    return values


def app_home_env(home: Path | None = None) -> dict[str, str]:
    """Names and values of the app home `.gemini/.env` as Gemini parses them ({} when there is
    none); Unreadable for a link, a non-file, a file over the limit or bytes that are not UTF-8."""
    folder = Path(home if home is not None else app_gemini_home()) / ".gemini"
    return dotenv_format.parse(_read_limited(folder / ".env") or "")


def _strip_comments(text: str) -> str:
    """JSON with // and /* */ comments, as the CLI reads settings (strip-json-comments): comments
    outside strings become spaces, strings stay as they are."""
    out, i, quoted = [], 0, False
    while i < len(text):
        char = text[i]
        if quoted:
            out.append(char)
            if char == "\\" and i + 1 < len(text):
                out.append(text[i + 1])
                i += 1
            elif char == '"':
                quoted = False
        elif char == '"':
            quoted = True
            out.append(char)
        elif text.startswith("//", i):
            end = text.find("\n", i)
            i = len(text) if end < 0 else end
            continue
        elif text.startswith("/*", i):
            end = text.find("*/", i + 2)
            i = len(text) if end < 0 else end + 2
            out.append(" ")
            continue
        else:
            out.append(char)
        i += 1
    return "".join(out)


def _settings(text: str | None) -> dict:
    if text is None:
        return {}
    try:
        data = json.loads(_strip_comments(text))
    except ValueError as error:
        raise Unreadable("settings.json") from error
    if not isinstance(data, dict):
        raise Unreadable("settings.json")
    return data


def _auth_settings(data: dict) -> tuple[str, str, bool]:
    security = data.get("security")
    auth = security.get("auth") if isinstance(security, dict) else None
    auth = auth if isinstance(auth, dict) else {}
    selected = auth.get("selectedType") or data.get("selectedAuthType") or ""
    enforced = auth.get("enforcedType") or ""
    return (
        selected if isinstance(selected, str) else "",
        enforced if isinstance(enforced, str) else "",
        auth.get("useExternal") is True,
    )


def _get(values: dict, name: str) -> str | None:
    return lookup(values, name, windows=windows_names())


def _type_from_env(values: dict) -> str:
    if _get(values, "GOOGLE_GENAI_USE_GCA") == "true":
        return "oauth-personal"
    if _get(values, "GOOGLE_GENAI_USE_VERTEXAI") == "true":
        return "vertex-ai"
    if _get(values, "GOOGLE_GEMINI_BASE_URL"):
        return "gateway"
    if _get(values, "GEMINI_API_KEY"):
        return "gemini-api-key"
    if _get(values, "CLOUD_SHELL") == "true" or _get(values, "GEMINI_CLI_USE_COMPUTE_ADC") == "true":
        return "compute-default-credentials"
    return ""


def _present(values: dict, name: str) -> bool:
    return bool(str(_get(values, name) or "").strip())


def text_of(kind: str) -> str:
    """Cause and next action in one line (runner errors, Studio)."""
    _, _, cause, action = MESSAGES[kind]
    return f"{cause} {action}".strip()


def _result(kind: str, selected: str, home: Path, notes=()) -> dict:
    ready, label, cause, action = MESSAGES[kind]
    return {
        "kind": kind,
        "ready": ready,
        "label": label,
        "message": text_of(kind),
        "cause": cause,
        "action": action,
        "selected": selected,
        "home": str(home),
        "notes": list(notes),
    }


def login_state(environment, *, home: Path | None = None) -> dict:
    """The login kind the CLI will use for a run that receives ``environment``. ``home`` is
    for tests; by default the app-private Gemini home (never the personal ~/.gemini)."""
    folder = Path(home if home is not None else app_gemini_home()) / ".gemini"
    environment = dict(environment or {})
    try:
        data = _settings(_read_limited(folder / "settings.json"))
        dotenv = app_home_env(folder.parent)
    except Unreadable:
        return _result("unreadable", "", folder)
    # .env only fills names the environment does not have (compared as the platform compares them),
    # with the run's own filter and Cloud Shell assignment: the judgment sees what the run gets.
    values = run_values(environment, dotenv, windows=windows_names())

    configured, enforced, external = _auth_settings(data)
    selected = configured or _type_from_env(values)
    if enforced and selected != enforced:
        return _result("enforced_mismatch", selected, folder)
    if not selected:
        return _result("none", "", folder)
    if external:
        return _result("external", selected, folder)
    family = _ENV_TYPES.get(selected)
    if family == "api_key":
        return _result("api_key" if _present(values, "GEMINI_API_KEY") else "api_key_unverified", selected, folder)
    if family == "vertex":
        complete = (_present(values, "GOOGLE_CLOUD_PROJECT") and _present(values, "GOOGLE_CLOUD_LOCATION")) or _present(
            values, "GOOGLE_API_KEY"
        )
        return _result("vertex" if complete else "vertex_incomplete", selected, folder)
    if family == "adc":
        return _result("adc", selected, folder)
    if family == "gateway":
        return _result("gateway", selected, folder)
    if family == "google":
        notes = [KEY_IGNORED] if configured and _present(values, "GEMINI_API_KEY") else []
        credentials = folder / "oauth_creds.json"
        signed_in = (
            (credentials.is_file() and not credentials.is_symlink())
            or _present(values, "GOOGLE_APPLICATION_CREDENTIALS")
            or _get(values, "GEMINI_FORCE_ENCRYPTED_FILE_STORAGE") == "true"
        )
        if not signed_in:
            return _result("google_missing", selected, folder, notes)
        project = _present(values, "GOOGLE_CLOUD_PROJECT") or _present(values, "GOOGLE_CLOUD_PROJECT_ID")
        return _result("google_org" if project else "google_personal", selected, folder, notes)
    return _result("none", selected, folder)


SECRET_NAMES = ("GEMINI_API_KEY", "GOOGLE_API_KEY")
# What a Gemini CLI run needs to choose and use its login (no address override: see T-58).
AUTH_NAMES = frozenset(
    {
        "GEMINI_API_KEY", "GOOGLE_API_KEY", "GOOGLE_CLOUD_PROJECT", "GOOGLE_CLOUD_PROJECT_ID",
        "GOOGLE_CLOUD_LOCATION", "GOOGLE_APPLICATION_CREDENTIALS", "GOOGLE_GENAI_USE_GCA",
        "GOOGLE_GENAI_USE_VERTEXAI", "GEMINI_CLI_USE_COMPUTE_ADC", "GEMINI_FORCE_ENCRYPTED_FILE_STORAGE",
    }
)
RUN_NAMES = AUTH_NAMES | {"CLOUD_SHELL"}  # the app home .env names a run receives (no address override)


def app_home_secrets(home: Path | None = None) -> set[str]:
    """Credential values in the app home .env that a Gemini run may use: masked like any other
    credential of the run (never returned anywhere else)."""
    try:
        values = app_home_env(home)
    except Unreadable:
        return set()
    # every spelling that may be the key on this platform: masking more than is used is harmless
    found = (value for name in SECRET_NAMES for value in matching(values, name, windows=windows_names()))
    return {value for value in found if str(value or "").strip()}


def probe_environment(base=None, *, shared: bool = True) -> dict:
    """The environment judged for Gemini: ``base`` (default os.environ) plus the GEMINI_API_KEY
    saved on the AI tools screen when ``shared`` and ``base`` has none (it is handed to the
    Gemini runner the same way, see workflow_runtime)."""
    environment = dict(os.environ if base is None else base)
    if shared and not lookup(environment, "GEMINI_API_KEY", windows=windows_names()):
        from agent_dev.adapters.credential_store import SHARED_AI_CONNECTION, CredentialStore
        from agent_dev.domain.errors import DomainError

        try:  # same read as global_ai.shared_keys (that module imports this one)
            value = CredentialStore.shared_entry(SHARED_AI_CONNECTION).get("GEMINI_API_KEY")
        except (DomainError, OSError, ValueError):
            value = None
        if value:
            environment["GEMINI_API_KEY"] = value
    return environment


PASS_KINDS = frozenset({"api_key", "vertex", "google_org"})
WARN_KINDS = frozenset({"google_personal", "adc", "external", "api_key_unverified"})


def status_of(kind: str) -> str:
    """pass / warn / fail for a diagnosis row."""
    return "pass" if kind in PASS_KINDS else "warn" if kind in WARN_KINDS else "fail"


def failure_message(kind: str, returncode: int) -> str | None:
    """The AUTH_REQUIRED wording for a finished run, or None to keep the generic failure."""
    if kind in FAILURE_KINDS:
        return text_of(kind)
    if returncode == 41:
        return AUTH_FAILED
    return None


def is_login_message(text: str) -> bool:
    return text == AUTH_FAILED or any(text == text_of(kind) for kind in MESSAGES)
