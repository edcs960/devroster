"""The app's list of registered project folders (app.json), read without project setup.

workspace_trust seeds its ledger from this list; workspace_registry, which also writes it, imports
project setup and so cannot be imported by the trust ledger.
"""

import json
from pathlib import Path

from agent_dev.adapters.workspace_locator import locate
from agent_dev.core.cli_home import app_home
from agent_dev.domain.errors import DomainError

LIMIT = 100


def root_path(value):
    if not isinstance(value, str) or not value.strip() or len(value) > 4096:
        raise ValueError("프로젝트 폴더 경로를 입력해주세요.")
    path = Path(value).expanduser()
    if not path.is_absolute():
        raise ValueError("최상위 폴더의 절대 경로를 입력해주세요.")
    return path.resolve()


def state_file():
    return app_home() / "app.json"


def read_state():
    try:
        value = json.loads(state_file().read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}
    if not isinstance(value, dict):
        raise TypeError("앱의 프로젝트 목록 형식을 확인해주세요.")
    return value


def roots():
    value = read_state()
    entries = value.get("roots", [])
    if not isinstance(entries, list):
        raise TypeError("앱의 프로젝트 목록 형식을 확인해주세요.")
    result = []
    for entry in [value.get("root"), *entries]:
        if not isinstance(entry, str):
            continue
        path = str(root_path(entry))
        try:
            path = str(locate(Path(path)).source_root)  # what ProjectSetup(path).root is
        except (OSError, ValueError, DomainError):
            pass  # Keep damaged project entries visible with their own error state.
        if path not in result:
            result.append(path)
    return result[:LIMIT]
