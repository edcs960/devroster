"""Settings that travel with a project folder outside its state DB, read strictly (T-58).

A trusted workspace stays trusted while its state DB is the same file (workspace_trust). Two files
can still arrive or change next to that DB: the messenger settings (``config/messenger.json``) and
the project environment file (``environment.json``). Their digest is pinned in the trust ledger;
this module reads them and computes it.

Strict means: a missing file is "none"; a link, a folder, a FIFO, a file over the limit or content
that is not the expected JSON is ``OutsideUnreadable`` (never a default). The environment file is
fingerprinted from its parsed form: plain values by hash, OS-store entries by their reference
(kind and token, never opened), the plain-settings classification (T-27) with "never classified"
kept apart from "empty". Key order and indentation do not change the digest.

It also holds the setup lock (``managed/setup``, the lock the project save takes) with same-thread
re-entry, so a save that checks trust while holding it does not wait for itself. Lock order is
always this setup lock before the trust ledger lock.

Imports only the locator, core and domain: workspace_trust (the ledger) imports this module, and
messenger / environment / project_setup import the ledger through trust_approvals.
"""

from __future__ import annotations

import contextlib
import hashlib
import json
import threading
from collections.abc import Iterator
from pathlib import Path

from agent_dev.core.io import UnsafeFile, locked, read_regular_file
from agent_dev.domain.content import canonical, digest
from agent_dev.domain.errors import DomainError, ErrorCode

MESSENGER_LIMIT = 1_000_000
ENVIRONMENT_LIMIT = 500_000
EMPTY_OUTSIDE = digest({"messenger": None, "environment": None})


class OutsideUnreadable(Exception):
    """``part`` is "messenger" or "environment"."""

    def __init__(self, part: str):
        super().__init__(part)
        self.part = part


def _locate(root):
    from agent_dev.adapters.workspace_locator import locate

    return locate(Path(root))


def messenger_path(root) -> Path:
    from agent_dev.adapters.workspace_locator import settings_root

    return settings_root(Path(root)) / "config" / "messenger.json"


def environment_path(root) -> Path:
    return _locate(root).locations.environment_file


def _json(path: Path, limit: int, part: str):
    try:
        data = read_regular_file(path, limit, follow_links=False)
    except FileNotFoundError:
        return None
    except (OSError, UnsafeFile):
        raise OutsideUnreadable(part) from None
    try:
        value = json.loads(data.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        raise OutsideUnreadable(part) from None
    if not isinstance(value, dict):
        raise OutsideUnreadable(part)
    return value


def messenger_of(value) -> dict | None:
    """The pinned part of a messenger file's content: its ``slack`` object exactly as stored."""
    if value is None or "slack" not in value:
        return None
    if not isinstance(value["slack"], dict):
        raise OutsideUnreadable("messenger")
    return value["slack"]


def messenger(root) -> dict | None:
    """The ``slack`` object exactly as stored, or None when there is no messenger setting."""
    return messenger_of(_json(messenger_path(root), MESSENGER_LIMIT, "messenger"))


def _hash(value) -> str:
    return hashlib.sha256(canonical(value).encode()).hexdigest()


def environment(root) -> dict | None:
    """The environment file's fingerprint (no value, no OS-store call), or None when it is absent
    or holds nothing."""
    return environment_of(_json(environment_path(root), ENVIRONMENT_LIMIT, "environment"))


def environment_of(value) -> dict | None:
    """The fingerprint of an environment file's parsed content (see ``environment``)."""
    if value is None:
        return None
    if value.get("format") == 2:
        values, vault, settings = value.get("values", {}), value.get("vault", {}), value.get("settings")
        form = 2
        if "settings" in value and not (isinstance(settings, list) and all(isinstance(k, str) for k in settings)):
            raise OutsideUnreadable("environment")
    else:
        values, vault, settings, form = value, {}, None, 1
    if not isinstance(values, dict) or not isinstance(vault, dict):
        raise OutsideUnreadable("environment")
    if not all(isinstance(k, str) and isinstance(v, str) for k, v in values.items()):
        raise OutsideUnreadable("environment")
    if not all(isinstance(e, dict) and isinstance(e.get("kind"), str) and isinstance(e.get("token"), str) for e in vault.values()):
        raise OutsideUnreadable("environment")
    if not values and not vault and settings is None:
        return None  # an empty file (a first save writes one) holds nothing: same as none
    return {
        "format": form,
        "values": {key: hashlib.sha256(item.encode()).hexdigest() for key, item in values.items()},
        "vault": {key: _hash({"kind": entry["kind"], "token": entry["token"]}) for key, entry in vault.items()},
        "settings": None if settings is None else sorted(set(settings)),
    }


def outside_digest(root) -> str:
    """One digest of both files; EMPTY_OUTSIDE when neither exists. Raises OutsideUnreadable."""
    return digest({"messenger": messenger(root), "environment": environment(root)})


def parts(root) -> dict:
    """Both pinned parts as they are now (for a save to say what it changes). Raises OutsideUnreadable."""
    return {"messenger": messenger(root), "environment": environment(root)}


def digest_of(parts_value: dict) -> str:
    return digest({"messenger": parts_value["messenger"], "environment": parts_value["environment"]})


def has_outside(root) -> bool:
    """Whether either file is present (for listing them before a DB exists)."""
    return messenger_path(root).exists() or environment_path(root).exists()


# -- setup lock ---------------------------------------------------------------------------

_held = threading.local()


def _depths() -> dict:
    if not hasattr(_held, "depths"):
        _held.depths = {}
    return _held.depths


def _key(managed: Path) -> str:
    return str(Path(managed).resolve())


@contextlib.contextmanager
def lock_managed(managed: Path) -> Iterator[None]:
    """The setup lock of one management folder; a thread that holds it may enter again."""
    managed = Path(managed)
    key = _key(managed)
    depths = _depths()
    if depths.get(key):
        depths[key] += 1
        try:
            yield
        finally:
            depths[key] -= 1
        return
    if managed.is_symlink():
        raise DomainError(ErrorCode.INVALID_INPUT, "관리 폴더에 심볼릭 링크를 사용할 수 없습니다.")
    managed.mkdir(parents=True, exist_ok=True, mode=0o700)
    with locked(managed / "setup"):
        depths[key] = 1
        try:
            yield
        finally:
            depths.pop(key, None)


@contextlib.contextmanager
def setup_lock(root) -> Iterator[None]:
    """The lock the project setup save holds, for the workspace selected by ``root``."""
    with lock_managed(_locate(root).managed_root):
        yield


def holding(root) -> bool:
    """Whether this thread already holds the setup lock of ``root``."""
    try:
        return bool(_depths().get(_key(_locate(root).managed_root)))
    except (DomainError, OSError, ValueError):
        return False


def managed_exists(root) -> bool:
    try:
        return _locate(root).managed_root.is_dir()
    except (DomainError, OSError, ValueError):
        return False
