"""Whether new launch keys wait for runs of an older DevRoster (T-182 D33).

A run started before the upgrade keeps the isolation it was started with, which does not hide the
account's launch-key folder. While one of them is alive, no new opener file or ticket is written
there; keys already given out are still used, checked and cleaned as before. Runs are found in the
process records of the current management folder and of every project it lists. Records of
another management folder cannot be listed, so the first start after an upgrade also says to
restart everything (``app.py``), whatever is found here.
"""

from __future__ import annotations

import json
import threading
import time
from pathlib import Path

from agent_dev.adapters import registry_state, storage_registry, workspace_locator
from agent_dev.core.paths import AGENT_DEV_ROOT, DATA_DIR
from agent_dev.core.storage_locations import RUNTIME_DIR, management_root
from agent_dev.domain.errors import DomainError
from agent_dev.storage.process_registry import GONE, ISOLATION_VERSION, entry_state

RECORD = "data/process_registry.json"
REMEMBER_SECONDS = 3.0  # a start, a reopen and their tickets ask together: the records read once
HELD = (
    "이전 버전 DevRoster로 시작한 작업이 아직 실행 중이거나 실행 기록을 확인하지 못해 "
    "화면을 열 일회용 주소 파일을 만들지 않았습니다. "
    "그 작업이 끝나거나 멈춘 뒤 다시 실행하면 새 보호가 적용됩니다."
)

_lock = threading.Lock()
_memo: dict = {}


def record_paths() -> list[Path]:
    """The process records of the current management folder and of every project it lists."""
    root = management_root()
    # The engine folder's own runs (legacy layout: Studio below its .agent-dev) are always looked at.
    paths = [root / RECORD, DATA_DIR / "process_registry.json", AGENT_DEV_ROOT / RUNTIME_DIR / "studio" / RECORD]
    try:
        rows = list(storage_registry.read()["workspaces"].values())
    except (OSError, ValueError, DomainError):
        rows = []
    for row in rows:
        if isinstance(row, dict) and _text(row.get("config_root")):
            paths += [Path(row["config_root"]) / RECORD, Path(row["config_root"]) / "studio" / RECORD]
    try:  # the projects of the app's list (most of them kept in the project folder itself)
        state = registry_state.read_state()
    except (OSError, ValueError, TypeError):
        state = {}
    listed, configs = state.get("roots"), state.get("configurations")
    configs = configs if isinstance(configs, dict) else {}
    # One entry at a time: a damaged one is skipped, never the whole list (its own folder and a
    # configuration folder it was moved to are both looked at).
    for root in [state.get("root"), *(listed if isinstance(listed, list) else ())]:
        mapped = configs.get(root) if isinstance(root, str) else None
        # A configuration folder inside the project (the usual {folder: folder} of a registration)
        # is the project's own: only its .agent-dev is looked at there.
        paths += _records_of(root) + _records_of(mapped, mapped=not _inside(mapped, root))
    return list(dict.fromkeys(paths))


def _records_of(given, *, mapped: bool = False) -> list[Path]:
    """Where a listed project's runs are recorded: next to its resolved databases, and always the
    places a damaged mapping elsewhere in app.json could hide (``.agent-dev`` of a project folder,
    or the databases of the configuration folder it was moved to).

    Only folders runs are written to: a plain ``data/`` or ``studio/data`` file a repository
    carries is not read, so a project's own files cannot hold new keys back."""
    if not _text(given):
        return []
    try:  # "~someone/x" of an unknown account raises RuntimeError: that entry only is skipped
        folder = Path(given).expanduser()
    except (RuntimeError, ValueError):
        return []
    if not folder.is_absolute():
        return []
    base = folder if mapped else folder / RUNTIME_DIR
    paths = [base / RECORD, base / "studio" / RECORD]
    try:
        places = workspace_locator.workspace_locations(workspace_locator.configuration_root(folder))
    except (OSError, ValueError, TypeError, DomainError):
        return paths
    return [*paths, places.state_db.parent / RECORD, places.studio_db.parent / RECORD]


def _inside(given, folder) -> bool:
    if not (_text(given) and _text(folder)):
        return False
    try:
        return Path(given).expanduser().is_relative_to(Path(folder).expanduser())
    except (RuntimeError, ValueError):
        return False


def _text(value) -> bool:
    return isinstance(value, str) and bool(value)


def old_runs(paths) -> int:
    """Live runs (or ones whose identity cannot be read) recorded without this isolation."""
    count = 0
    for path in paths:
        try:
            rows = json.loads(Path(path).read_text(encoding="utf-8")).get("processes", [])
        except (OSError, ValueError, AttributeError):
            continue
        for row in rows if isinstance(rows, list) else ():
            version = row.get("isolation_version") if isinstance(row, dict) else None
            if isinstance(row, dict) and not (type(version) is int and version >= ISOLATION_VERSION):
                count += entry_state(row) != GONE
    return count


def held(*, now: float | None = None) -> bool:
    """Whether new opener files and tickets wait (remembered for a few seconds)."""
    now = time.monotonic() if now is None else now
    with _lock:
        if _memo and now - _memo["at"] < REMEMBER_SECONDS:
            return _memo["held"]
    try:
        value = old_runs(record_paths()) > 0
    except (OSError, ValueError, TypeError, RuntimeError, DomainError):
        value = True  # records that cannot be looked at count as held: no key is written, the app still starts
    with _lock:
        _memo.update(at=now, held=value)
    return value


def forget() -> None:
    """Read the records again at the next question (tests, and a run that just ended)."""
    with _lock:
        _memo.clear()
