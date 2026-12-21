"""Project environment values are private files, never snapshot or backup content."""

import contextlib
import json
import os
import re
from pathlib import Path

from agent_dev.adapters import os_vault
from agent_dev.adapters.workspace_locator import configuration_root
from agent_dev.domain.errors import DomainError, ErrorCode

MASK = "••••••••"
# environment.json format 2: plaintext "values" and OS-store "vault" entries (format 1: flat object).
FORMAT = 2
DENIED = {
    "HOME",
    "USERPROFILE",
    "PATH",
    "PYTHONPATH",
    "PYTHONHOME",
    "NODE_OPTIONS",
    "CODEX_HOME",
    "CLAUDE_CONFIG_DIR",
    "GEMINI_CLI_HOME",
    "GEMINI_CLI_SYSTEM_SETTINGS_PATH",
    "GEMINI_CLI_SYSTEM_DEFAULTS_PATH",
    "GEMINI_CLI_TRUSTED_FOLDERS_PATH",
    "GEMINI_SYSTEM_MD",
    "BASH_ENV",
    "ENV",
    "SHELLOPTS",
    "GIT_CONFIG",
    "GIT_CONFIG_GLOBAL",
    "GIT_CONFIG_SYSTEM",
    "GIT_SSH_COMMAND",
}


def environment_file(root):
    from agent_dev.adapters.workspace_locator import workspace_locations

    return workspace_locations(configuration_root(Path(root))).environment_file


def validate_key(key):
    if (
        not isinstance(key, str)
        or not re.fullmatch(r"[A-Z][A-Z0-9_]{0,99}", key)
        or key in DENIED
        or key.startswith(("LD_", "DYLD_", "GIT_CONFIG_", "PYTHON"))
    ):
        raise DomainError(
            ErrorCode.INVALID_INPUT,
            "환경변수 이름을 확인해주세요. 실행 환경을 바꾸는 시스템 키는 사용할 수 없습니다.",
        )


def _value(key, item):
    if not isinstance(item, str) or len(item) > 8000 or "\x00" in item:
        raise DomainError(ErrorCode.INVALID_INPUT, "환경변수 값 형식을 확인해주세요.")
    return item


def load_entries(root, path=None):
    """The stored form: {"values": {KEY: plaintext}, "vault": {KEY: OS-store entry}}.

    Format 1 (a flat {KEY: value} object) is read as all values in the file; it is still written
    when no value is in the OS store.
    Nothing is revealed here, so the setup screen can open even when the OS store cannot answer.
    """
    from agent_dev.core.io import UnsafeFile, read_regular_file

    path = path or environment_file(root)
    try:  # never blocks on a FIFO or device in its place (T-58)
        data = read_regular_file(path, 500_000, follow_links=False)
    except FileNotFoundError:
        return {"values": {}, "vault": {}, "settings": None}
    except (UnsafeFile, OSError):
        raise DomainError(ErrorCode.POLICY_VIOLATION, "환경변수 저장 파일을 확인해주세요.") from None
    value = json.loads(data.decode("utf-8"))
    if not isinstance(value, dict):
        raise DomainError(ErrorCode.INVALID_INPUT, "환경변수 파일 형식이 올바르지 않습니다.")
    settings = None  # never classified (T-27): every value is treated as before
    if value.get("format") == FORMAT:
        values, kept = value.get("values", {}), value.get("vault", {})
        if "settings" in value:
            settings = value["settings"]
            if not isinstance(settings, list) or not all(isinstance(key, str) for key in settings):
                raise DomainError(ErrorCode.INVALID_INPUT, "환경변수 파일 형식이 올바르지 않습니다.")
    else:
        values, kept = value, {}
    if (
        not isinstance(values, dict)
        or not isinstance(kept, dict)
        or len(values) + len(kept) > 100
        or set(values) & set(kept)
        or not all(os_vault.is_entry(entry) for entry in kept.values())
    ):
        raise DomainError(ErrorCode.INVALID_INPUT, "환경변수 파일 형식이 올바르지 않습니다.")
    for key, item in values.items():
        validate_key(key)
        _value(key, item)
    for key in kept:
        validate_key(key)
    names = set(values) | set(kept)
    if settings is not None:
        settings = sorted(key for key in set(settings) if key in names)
    return {"values": dict(values), "vault": dict(kept), "settings": settings}


def unreadable_keys(root):
    """Keys whose value is kept in the OS store but cannot be returned on this computer now."""
    missing = []
    for key, entry in load_entries(root)["vault"].items():
        try:
            os_vault.reveal_value(entry)
        except os_vault.VaultError:
            missing.append(key)
    return sorted(missing)


def read_environment(root, *, strict=True, keys=None):
    """{KEY: value} of the project environment.

    A value kept in the OS store that cannot be returned (a locked keychain, a folder copied from
    another computer or account) raises AUTH_REQUIRED naming the key; with ``strict=False`` it is
    left out instead (output redaction must not fail a whole command). With ``keys``, only those
    keys must be readable: a run never stops on a value it does not use.
    """
    stored = load_entries(root)
    result = dict(stored["values"])
    for key, entry in stored["vault"].items():
        try:
            result[key] = os_vault.reveal_value(entry)
        except os_vault.VaultError:
            if strict and (keys is None or key in keys):
                raise DomainError(
                    ErrorCode.AUTH_REQUIRED,
                    f"환경변수 {key}의 값을 OS 보안 저장소에서 읽지 못했습니다. 키체인 잠금을 확인하거나, "
                    "다른 컴퓨터·계정에서 옮겨온 설정이면 프로젝트 설정에서 값을 다시 입력해주세요.",
                ) from None
    return result


def stored_form(previous, values, kept_keys=(), settings=None):
    """The file content for ``values`` (plaintext) and ``kept_keys`` (carried over as stored).

    Returns (content, created, dropped): OS-store entries made now (forget them if the save
    fails) and entries no longer referenced (forget them once the save is committed). A value
    that equals the one already kept in the OS store keeps its entry; any other value goes to
    the OS store when one is in use, else stays in the file.

    ``settings`` (T-27) names the values marked as plain settings; None keeps the previous
    classification, which may be "never classified". Once classified, the format-2 wrapper is
    kept even without OS-store entries (format 1 cannot carry it; today's reader ignores it).
    """
    content = {"format": FORMAT, "values": {}, "vault": {}}
    settings = previous.get("settings") if settings is None else settings
    created, reused = [], set()
    for key in kept_keys:
        if key in previous["vault"]:
            content["vault"][key] = previous["vault"][key]
            reused.add(key)
        elif key in previous["values"]:
            content["values"][key] = previous["values"][key]
    for key, value in values.items():
        entry = previous["vault"].get(key)
        if entry is not None:
            try:
                same = os_vault.reveal_value(entry) == value
            except os_vault.VaultError:
                same = False
            if same and value:
                content["vault"][key] = entry
                reused.add(key)
                continue
        # An empty value (a name copied without its value) is not a secret, and reads as no value yet.
        entry = os_vault.protect_value(f"DevRoster/env/{key}", value) if value else None
        if entry is None:
            content["values"][key] = value
        else:
            content["vault"][key] = entry
            created.append(entry)
    dropped = [entry for key, entry in previous["vault"].items() if key not in reused]
    if settings is not None:
        names = set(content["values"]) | set(content["vault"])
        content["settings"] = sorted(key for key in set(settings) if key in names)
        return content, created, dropped
    if not content["vault"]:
        # Nothing in the OS store (Linux, DEVROSTER_VAULT=file): keep format 1, which every version reads.
        return content["values"], created, dropped
    return content, created, dropped


def forget(entries):
    for entry in entries:
        os_vault.forget_value(entry)


def protect_existing(root):
    """Move values still written in this workspace's environment file to the OS store (counts only)."""
    from agent_dev.adapters.workspace_locator import locate
    from agent_dev.core.io import atomic_json

    report = {"moved": 0, "left": 0}
    if os_vault.vault() is None:
        report["left"] = len(load_entries(root)["values"])
        return report
    managed = locate(Path(root)).managed_root
    if not managed.is_dir():
        return report
    from agent_dev.adapters.trust_approvals import saving_outside

    # The lock the project setup save holds, so a save in progress is never overwritten; a
    # trusted workspace keeps its pin on the environment file (T-58).
    with saving_outside(root) as wrote:
        stored = load_entries(root)
        wrote.unchanged("environment")  # read after the pin check: still the trusted file?
        if not stored["values"]:
            return report
        content, created, dropped = stored_form(stored, stored["values"], kept_keys=list(stored["vault"]))
        try:
            atomic_json(environment_file(root), content)
        except BaseException:
            forget(created)
            raise
        wrote(environment=content)
        forget(dropped)
    report["moved"] = len(created)
    report["left"] = len(content["values"])
    return report


def unclassified_keys(root):
    """Never classified (T-27): names whose values are not masked at the send boundary because
    their name does not look secret (masked on screens and in records as before). Names only."""
    from agent_dev.config.settings import is_secret_key

    entries = load_entries(root)
    if entries["settings"] is not None:
        return []
    return sorted(key for key in {*entries["values"], *entries["vault"]} if not is_secret_key(key))


def short_secret_keys(root, limit=6):
    """Names of values kept as secrets that are shorter than ``limit``: masking them can hide the
    same letters elsewhere in prompts and commit text (doctor hint, T-27). Names only."""
    entries = load_entries(root)
    settings = set(entries["settings"] or ())
    loose = set(unclassified_keys(root))
    short = [k for k, v in entries["values"].items() if k not in settings | loose and 0 < len(v) < limit]
    for key, entry in entries["vault"].items():
        if key in settings | loose:
            continue
        try:
            value = os_vault.reveal_value(entry)
        except os_vault.VaultError:
            continue
        if 0 < len(value) < limit:
            short.append(key)
    return sorted(short)


def storage_report(root):
    """How many project values are kept where (no names, no values)."""
    stored = load_entries(root)
    unreadable = len(unreadable_keys(root)) if stored["vault"] else 0
    return {"file": len(stored["values"]), "protected": len(stored["vault"]) - unreadable, "unreadable": unreadable}


def process_environment(root, keys):
    if not isinstance(keys, list) or len(keys) > 100:
        raise DomainError(ErrorCode.INVALID_INPUT, "승인된 환경변수 이름 목록이 필요합니다.")
    for key in keys:
        validate_key(key)
    values = read_environment(root, keys=keys)
    missing = [key for key in keys if key not in values]
    if missing:
        raise DomainError(
            ErrorCode.INVALID_INPUT, "환경변수 값을 다시 설정해주세요: " + ", ".join(missing)
        )
    from agent_dev.core.cli_home import isolated_environment

    return isolated_environment(dict(os.environ, **{key: values[key] for key in keys}))


@contextlib.contextmanager
def setup_lock(root):
    """The lock the project setup save holds: connection saves take it too, so a value cannot
    become a plain setting and a credential at the same time (T-27). Taken even before the first
    save made the folder: otherwise a first classification and a first connection could each pass
    their check and both be saved. A thread that holds it may take it again (trust_outside)."""
    from agent_dev.adapters.trust_outside import setup_lock as lock

    with lock(root):
        yield


def refuse_settings_as_credentials(root, names):
    """A value marked as a plain setting (T-27) is not masked, so it can never back a credential."""
    used = {name for name in names if isinstance(name, str) and name}
    overlap = sorted(used & set(load_entries(root)["settings"] or ()))
    if overlap:
        raise DomainError(
            ErrorCode.INVALID_INPUT,
            "일반 설정(가리지 않음)으로 표시한 환경변수는 연결 인증에 쓸 수 없습니다: "
            + ", ".join(overlap)
            + ". 설정 화면에서 비밀값으로 바꾼 뒤 연결하세요.",
        )
