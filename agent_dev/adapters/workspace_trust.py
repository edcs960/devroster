"""Whether DevRoster may run what a workspace's own settings ask it to run.

A workspace whose configuration sits inside the project folder (the portable or local
layout, or an unregistered external marker there) can arrive with the repository: a
cloned ``.agent-dev`` may carry runner commands, verification commands, MCP servers and
hook approvals written by someone else. Such a workspace is trusted only when

- this machine's DevRoster created its state DB (recorded when the DB file is created), or
- the user reviewed it and trusted it here, or
- it was already registered in the app when this check was introduced (first use seeds
  the registered workspaces, so upgrading changes nothing for existing projects).

Every decision lives in the management folder, never in the project, so a repository
cannot ship its own trust. A decision names the DB file by path and file identity
(device, inode and, on Linux, birth time): a different folder cloned or restored to the
same path later is a different file and starts untrusted. Linux filesystems hand a freed
inode number to the next new file, so device and inode alone would accept a replaced
file there; see ``_identity``. Workspaces whose configuration DevRoster keeps outside the
project (a registered external mapping, the legacy engine folder) need no trust.
Hook approvals live here too, keyed by the same state DB, and so do the confirmations of
stdio MCP launch commands (one per connection, naming the exact command the user saw).

Version 3 (T-58) also pins, per decision, the digest of the settings that sit next to the DB and
travel with the folder (messenger and environment files, trust_outside): when they change
outside DevRoster the workspace is no longer trusted. DevRoster's own saves refresh the pin
(trust_approvals.after_write). A folder without a state DB is trusted only while neither
file exists, and a DB DevRoster creates pins "neither file", so files that came with the folder
are reviewed first (D9).

Every write of the ledger is one transaction: the outermost ``_update`` of a thread takes the
lock, reads, applies every change (nested ones included: creating a DB inside records it) and
writes once; an exception writes nothing. Never call ``status()`` or take the setup lock inside
it (lock order: setup lock, then the ledger lock).
"""

from __future__ import annotations

import json
import threading
import time
from pathlib import Path

from agent_dev.adapters import trust_outside
from agent_dev.adapters.trust_outside import EMPTY_OUTSIDE, OutsideUnreadable
from agent_dev.core.io import atomic_json, locked
from agent_dev.core.storage_locations import management_root
from agent_dev.domain.errors import DomainError, ErrorCode

TRUST_FILE = "workspace-trust.json"
# 2: a file identity also carries the birth time where the system reports one.
# 3: a decision also pins the digest of the settings outside the DB ("outside").
VERSION = 3
SECTIONS = ("databases", "hooks", "commands")


def _path() -> Path:
    return management_root() / TRUST_FILE


def _outdated(value: dict) -> bool:
    version = value.get("version", 1)
    return type(version) is not int or version < VERSION


def _read() -> dict:
    """The trust file with every decision in the current identity format.

    A version 1 file named each DB by device and inode only. An entry that still names
    the file at its path is read with that file's full identity; the next write (entry
    points make one through ``ensure_seeded``) stores it. From then on an old-style
    entry cannot match a file whose system reports a birth time.
    """
    value = _load()
    if not _outdated(value):
        return value
    for section in SECTIONS:
        rows = value.get(section)
        for key, row in rows.items() if isinstance(rows, dict) else ():
            known = row.get("file") if isinstance(row, dict) else None
            current = _identity(key) if isinstance(known, list) and len(known) == 2 else None
            if current is not None and current[:2] == known:
                row["file"] = current
    return value


def _workspace_of(database: str):
    """The settings folder whose state DB is ``database``, or None (the outside pin then waits
    for the first ``status()`` of that folder)."""
    candidates = []
    try:
        from agent_dev.adapters.registry_state import roots

        candidates.extend(Path(root) for root in roots())
    except (OSError, TypeError, ValueError):
        pass
    folder = Path(database).parent
    candidates.extend((folder, folder.parent))
    for root in candidates:
        try:
            if _key(locations_for(root).state_db) == database:
                return root
        except (DomainError, OSError, ValueError):
            continue
    return None


def _pin_outside(value: dict) -> None:
    """Upgrade to version 3 (D2): a decision without a pin keeps its trust and pins what is there
    now, when its workspace can be found and read."""
    for key, row in (value.get("databases") or {}).items():
        if not isinstance(row, dict) or "outside" in row or not _matches(row, key):
            continue
        root = _workspace_of(key)
        if root is None:
            continue
        try:
            row["outside"] = trust_outside.outside_digest(root)
        except (OutsideUnreadable, DomainError, OSError, ValueError):
            continue


def _load() -> dict:
    try:
        value = json.loads(_path().read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}
    except (OSError, ValueError):
        # A damaged file trusts nothing new; it never silently trusts everything.
        return {"version": VERSION, "databases": {}, "hooks": {}, "commands": {}, "damaged": True}
    return value if isinstance(value, dict) else {}


def _write(value: dict) -> None:
    atomic_json(_path(), dict(value, version=VERSION))


def _key(path) -> str:
    return str(Path(path).expanduser().resolve())


def _born(path) -> tuple[int, int] | None:
    """(inode, birth time in ns) of a file on Linux, when the filesystem records one."""
    from agent_dev.core.file_birth import born

    return born(path)


def _identity(path) -> list[int] | None:
    """What tells this file from any other file that is ever at this path.

    Device and inode are enough on macOS and Windows, which do not hand a freed file
    number to a new file. Linux filesystems (ext4, XFS, Btrfs, overlayfs) do, so the
    birth time is added there. A filesystem that reports none (some network and FUSE
    mounts, ext4 with 128-byte inodes) keeps device and inode only.
    """
    try:
        info = Path(path).stat()
    except OSError:
        return None
    born = _born(path)
    if born is None or born[0] != info.st_ino:
        # No birth time, or the file changed between the two calls: the shorter identity
        # never matches a decision that recorded a birth time.
        return [info.st_dev, info.st_ino]
    return [info.st_dev, info.st_ino, born[1]]


def _entry(origin: str, database, **extra) -> dict:
    return {"origin": origin, "file": _identity(database), "at": time.time(), **extra}


def database_identity(path) -> list[int] | None:
    """The identity a decision records for the file at ``path`` (None when there is none)."""
    return _identity(path)


def _matches(entry, database) -> bool:
    return isinstance(entry, dict) and entry.get("file") is not None and entry.get("file") == _identity(database)


def locations_for(root):
    from agent_dev.adapters.workspace_locator import configuration_root, workspace_locations

    return workspace_locations(configuration_root(Path(root)))


def needs_trust(locations) -> bool:
    """Only configuration that can travel with the project folder needs a decision."""
    return locations.needs_trust


def _seeded(value: dict) -> dict:
    """First use: trust the workspaces the app already knew, so upgrading changes nothing."""
    if "databases" in value:
        return value
    value = {"databases": {}, "hooks": {}}
    from agent_dev.adapters.registry_state import roots

    try:
        known = roots()
    except (OSError, TypeError, ValueError):
        known = []
    now = time.time()
    for root in known:
        try:
            database = locations_for(root).state_db
        except (DomainError, OSError, ValueError):
            continue
        if database.is_file():
            entry: dict = dict(_entry("registered", database), at=now)
            try:
                entry["outside"] = trust_outside.outside_digest(root)
            except (OutsideUnreadable, DomainError, OSError, ValueError):
                pass  # pinned on first status() of that folder
            value["databases"][_key(database)] = entry
    return value


_open = threading.local()


def _update(change) -> dict:
    """Apply ``change`` to the ledger in one transaction (see the module notes)."""
    current = getattr(_open, "value", None)
    if current is not None:
        change(current)  # nested in this thread: same value, written once by the outer call
        return current
    with locked(_path()):
        outdated = _outdated(_load())
        value = _seeded(_read())
        value.setdefault("databases", {})
        value.setdefault("hooks", {})
        value.setdefault("commands", {})
        if outdated and not value.get("damaged"):
            _pin_outside(value)
        _open.value = value
        try:
            change(value)
        finally:
            _open.value = None
        _write(value)
        return value


def ensure_seeded() -> None:
    """Seed from the registry before this run registers anything new.

    Entry points call this first, so a folder opened for the first time right after an
    upgrade (``devroster app --root <clone>``) is not mistaken for an already-known one.
    """
    try:
        value = _read()
        if "databases" not in value or _outdated(value):
            _update(lambda _value: None)  # Also stores identities read from a version 1 file.
    except (DomainError, OSError, ValueError, TypeError):
        pass  # Without a trust file every in-folder workspace asks for trust.


def record_created(database) -> None:
    """Called when DevRoster creates a state DB: what this machine made is trusted."""
    key = _key(database)

    def change(value):
        # A new file at a known path replaces whatever was decided about the old one. What sat
        # next to it already came with the folder: pinned as "nothing", so it is reviewed (D9).
        value["databases"][key] = _entry("created", database, outside=EMPTY_OUTSIDE)
        value["hooks"].pop(key, None)
        value["commands"].pop(key, None)

    _update(change)


def _current_outside(root) -> str | None:
    try:
        return trust_outside.outside_digest(root)
    except (OutsideUnreadable, DomainError, OSError, ValueError):
        return None


def _judge(root, database) -> tuple[bool, str]:
    """(trusted, reason) from the ledger and the files as they are now."""
    current = _current_outside(root)
    if not database.is_file():
        if current == EMPTY_OUTSIDE:
            return True, ""
        return False, "outside_unreadable" if current is None else "outside_unreviewed"
    value = _read()
    if "databases" not in value:
        value = _update(lambda _value: None)  # Seed once, then decide.
    key = _key(database)
    entry = value.get("databases", {}).get(key)
    if not _matches(entry, database):
        return False, ""
    pinned = entry.get("outside")
    if pinned is None:
        if value.get("damaged") or current is None:
            return False, "outside_unreadable" if current is None else ""
        # An upgraded decision whose folder was not found at upgrade time: pin what is there now,
        # under the ledger lock with the identity checked again (D2 fallback).
        pinned_now = []

        def change(ledger):
            row = ledger["databases"].get(key)
            if _matches(row, database) and row.get("outside", current) == current:
                row["outside"] = current
                pinned_now.append(True)

        _update(change)
        # The DB or the decision may have changed before the lock: trusted only if pinned here.
        return (True, "") if pinned_now else (False, "")
    if pinned == current:
        return True, ""
    if current is None:
        return False, "outside_unreadable"
    return False, "outside_unreviewed" if pinned == EMPTY_OUTSIDE else "outside_changed"


def status(root) -> dict:
    locations = locations_for(root)
    result = {
        "needs_trust": needs_trust(locations),
        "trusted": True,
        "config_root": str(locations.config_root),
        "source_root": str(locations.source_root),
    }
    if not result["needs_trust"]:
        return result
    trusted, reason = _judge(root, locations.state_db)
    if not trusted and reason and not trust_outside.holding(root) and trust_outside.managed_exists(root):
        # A DevRoster save writes the file, then the pin: wait for one in progress and decide on
        # a consistent pair (the setup lock; a save in this thread already holds it).
        with trust_outside.setup_lock(root):
            trusted, reason = _judge(root, locations.state_db)
    result["trusted"] = trusted
    if reason:
        result["reason"] = reason
    return result


REASONS = {
    "outside_changed": "프로젝트 폴더의 메신저·환경 설정이 DevRoster 밖에서 바뀌었습니다.",
    "outside_unreviewed": "프로젝트 폴더에 아직 확인하지 않은 메신저·환경 설정이 있습니다.",
    "outside_unreadable": "프로젝트 폴더의 메신저·환경 설정 파일을 읽지 못했습니다.",
}


def is_trusted(root) -> bool:
    try:
        return status(root)["trusted"]
    except (DomainError, OSError, ValueError):
        return False


def require(root, action: str) -> None:
    try:
        state = status(root)
    except (DomainError, OSError, ValueError):
        state = {"trusted": False}
    if not state["trusted"]:
        cause = REASONS.get(str(state.get("reason", "")), "이 프로젝트 폴더의 DevRoster 설정은 이 컴퓨터에서 만든 것이 아닙니다.")
        raise DomainError(
            ErrorCode.APPROVAL_REQUIRED,
            f"{cause} {action} 전에 프로젝트 설정 화면의 '설정 신뢰'에서 실행될 명령을 확인하고 신뢰해주세요.",
        )


def pinned_outside(root) -> str | None:
    """The outside digest this workspace is trusted with (EMPTY_OUTSIDE for a folder without a DB),
    or None when there is no trusted pin (untrusted, no decision, or no trust needed)."""
    locations = locations_for(root)
    if not needs_trust(locations):
        return None
    database = locations.state_db
    if not database.is_file():
        return EMPTY_OUTSIDE
    entry = _read().get("databases", {}).get(_key(database))
    if not _matches(entry, database):
        return None
    pinned = entry.get("outside")
    return pinned if isinstance(pinned, str) else None


def record_trust(root, actor: str, *, expected_db, outside: str, create_database) -> None:
    """Record the user's trust of exactly what they reviewed (trust_review.approve).

    One ledger transaction: the DB must still be the file reviewed (``expected_db`` is its
    identity, None when there was no DB; then it is created here with ``create_database``) and the
    outside settings must still give ``outside``; otherwise STALE_VERSION and nothing is written.
    """
    database = locations_for(root).state_db
    key = _key(database)
    stale = DomainError(ErrorCode.STALE_VERSION, "확인한 뒤 설정이 바뀌었습니다. 목록을 다시 확인해주세요.")

    def change(value):
        if _current_outside(root) != outside:
            raise stale
        if expected_db is None:
            if database.exists():
                raise stale
            create_database(database)  # records "created" in this same transaction
        elif _identity(database) != expected_db:
            raise stale
        value["databases"][key] = _entry("trusted", database, actor=str(actor)[:80], outside=outside)

    _update(change)


def record_outside(root, create_database, *, expected: str) -> None:
    """Pin ``expected`` for a trusted DB after a DevRoster save (trust_approvals.after_write),
    only if the files give exactly that digest now; otherwise the pin stays. A DB that does not
    exist yet is created first; an untrusted one is left as it is."""
    database = locations_for(root).state_db
    key = _key(database)

    def change(value):
        if _current_outside(root) != expected:
            return  # something besides this save changed: review it
        if not database.is_file():
            create_database(database)
        row = value["databases"].get(key)
        if _matches(row, database):
            row["outside"] = expected

    _update(change)


def forget(database) -> None:
    """Drop every decision about a state DB (a restored or replaced database)."""
    key = _key(database)

    def change(value):
        value["databases"].pop(key, None)
        value["hooks"].pop(key, None)
        value["commands"].pop(key, None)

    _update(change)


def command_approval(config_root, name: str) -> str:
    """The launch digest the user confirmed for one stdio connection here, or ''."""
    return command_approval_item(config_root, name).get("digest", "")


def command_approval_item(config_root, name: str) -> dict:
    """The stored confirmation of one stdio connection ({digest, base, ...}), or {}."""
    try:
        database = locations_for(config_root).state_db
    except (DomainError, OSError, ValueError):
        return {}
    row = _read().get("commands", {}).get(_key(database))
    if not _matches(row, database):
        return {}
    item = row.get("items", {}).get(name)
    return item if isinstance(item, dict) else {}


def record_command_approval(database, name: str, digest_value: str, actor: str, base: str = "", expected: str | None = None) -> bool:
    """Store that the user confirmed this launch digest for one stdio connection of ``database``.

    The DB must exist already (trust_approvals.approve_command creates it first, which records it
    as created; recording the approval before that would be wiped by the creation record).
    ``base`` is the digest without file contents (to tell "only the contents changed"). With
    ``expected`` (moving a T-114 earlier confirmation forward, U2) the item is replaced only when
    it still holds that digest or already holds this one; returns whether it now holds this one.
    """
    key = _key(database)
    done = []

    def change(value):
        row = value["commands"].get(key)
        if not _matches(row, database):
            if expected is not None:
                return
            row = _entry("commands", database, items={})  # another file: earlier answers do not carry over
        current = (row.get("items", {}).get(name) or {}).get("digest")
        if expected is not None and current not in (expected, digest_value):
            return
        row.setdefault("items", {})[name] = {"digest": digest_value, "base": base, "actor": str(actor)[:80], "at": time.time()}
        value["commands"][key] = row
        done.append(True)

    _update(change)
    return bool(done)


def hook_approval(config_root) -> str:
    """The hook folder digest the user approved for this workspace, or ''."""
    try:
        database = locations_for(config_root).state_db
    except (DomainError, OSError, ValueError):
        return ""
    row = _read().get("hooks", {}).get(_key(database))
    return row.get("digest", "") if _matches(row, database) else ""


def record_hook_approval(database, digest_value: str, actor: str) -> None:
    """Store the approved hook folder digest for ``database`` (which must exist; see above)."""
    key = _key(database)

    def change(value):
        value["hooks"][key] = _entry("hooks", database, digest=digest_value, actor=str(actor)[:80])

    _update(change)
