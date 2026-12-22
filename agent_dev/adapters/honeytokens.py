"""Decoy files in the management folder, their registry and the scanner a run gets (T-143).

Two decoy files (H1 ``credentials/recovery-keys.json``, H2 ``api-tokens.json``) hold made-up
access keys; the registry ``credentials/honeytokens.json`` keeps every generation's tokens, the
fingerprint of each file DevRoster wrote, the rotation state and the list of conversations a
detection voided. This is the only module that knows those paths or reads the values.

Rules (task-specs/T-143-plan.md §3):
- The registry lock is taken once per call (``locked(plain=True, timeout=5)``); only ``tripwire``,
  ``ensure`` and ``rotate`` judge and repair. Readers without the lock (``mask_values``,
  ``scanner``, ``status``) never repair and never raise.
- Nothing is written through a link, a FIFO or a file DevRoster did not write: such a decoy place
  is left alone and shown as ``foreign``.
- A rotation waits while any run holds its run marker, so a running scanner never misses the
  values on disk; the registry is written before the decoys, the fingerprint copy before them too.
- A registry that was there and can no longer be read is tampering: it is set aside, the decoys
  are adopted only when their bytes match the fingerprint copy in ``cli/``, and every run shows it.
"""

from __future__ import annotations

import contextlib
import logging
import os
import re
import secrets
import shutil
import stat
import sys
import threading
import time
from pathlib import Path
from typing import Any, Self

from agent_dev.adapters import honeytoken_registry as R
from agent_dev.adapters import registry_state, storage_registry
from agent_dev.adapters.honeytoken_registry import RETIRED_CAP, VOID_CAP  # noqa: F401 - re-exported
from agent_dev.adapters.safe_write import is_link
from agent_dev.core.cli_home import app_home, write_private
from agent_dev.core.io import UnsafeFile, locked, read_regular_file, replace_file
from agent_dev.domain import honeytoken as ht
from agent_dev.domain.errors import DomainError

if sys.platform != "win32":
    import fcntl

LOG = logging.getLogger(__name__)

DEFAULT_ENABLED = True  # until ``switch`` keeps a choice in the registry (D7)
LOCK_TIMEOUT = 5.0
REGISTRY_LIMIT = 64 * 1024
BROKEN_LIMIT = 1024 * 1024
BROKEN_KEEP = 3
RETIRED_SECONDS = 30 * 24 * 3600  # as long as live logs are kept
CHANGED = "_changed"  # in memory only, never saved
RUN_NAME = re.compile(r"[0-9a-f]{16}\.lock")
REGISTRY_SHOWN = "credentials/honeytokens.json"  # the name doctor and the command show


def now() -> float:
    return time.time()


class _Paths:
    def __init__(self, root: Path):
        self.root = root
        self.registry = root / "credentials" / "honeytokens.json"
        self.fingerprints = root / "cli" / "honeytoken-fingerprints.json"
        self.runs = root / "cli" / "honeytoken-runs"
        self.places = {"H1": root / "credentials" / "recovery-keys.json", "H2": root / "api-tokens.json"}

    def lock(self) -> Path:
        return self.registry.with_name(self.registry.name + ".lock")


def _paths() -> _Paths:
    return _Paths(app_home())


# --- reading and writing -------------------------------------------------------------------


def _read_plain(path: Path, limit: int) -> bytes:
    """A plain file of at most ``limit`` bytes, never through a link (a Windows junction
    included) and never held up by a FIFO. Windows checks before opening and compares the opened
    file with what it checked (the short gap between the two is accepted, as in safe_write)."""
    if is_link(path):
        raise UnsafeFile("link")
    if os.name != "nt":
        return read_regular_file(path, limit)
    before = os.lstat(path)
    if not stat.S_ISREG(before.st_mode):
        raise UnsafeFile("not_regular")
    with open(path, "rb") as handle:
        info = os.fstat(handle.fileno())
        if (info.st_dev, info.st_ino) != (before.st_dev, before.st_ino) or not stat.S_ISREG(info.st_mode):
            raise UnsafeFile("not_regular")
        data = handle.read(limit + 1)
    if len(data) > limit:
        raise UnsafeFile("too_large")
    return data


def _private_folder(path: Path) -> None:
    if is_link(path):
        raise OSError(f"{path}: link")
    path.mkdir(mode=0o700, parents=True, exist_ok=True)
    if is_link(path) or not path.is_dir():
        raise OSError(f"{path}: not a folder")


def _read_registry(paths: _Paths) -> dict | None:
    """The registry, None when it is not there; R.Unreadable when something else is at its name.
    It must agree with the fingerprint copy in ``cli/`` (every generation there with the same
    fingerprints): one the copy does not cover is raised as ``claimed``, and recovery takes back
    only what the decoy bytes on disk confirm. A switch that differs from the copy reads as on,
    marked tampered (turning the check off takes both files). Times after now read as now."""
    try:
        data = _read_plain(paths.registry, REGISTRY_LIMIT)
    except FileNotFoundError:
        return None
    except (OSError, UnsafeFile) as exc:
        raise R.Unreadable(type(exc).__name__) from None
    registry = R.parse(data)
    try:
        valid = R.valid(registry)
    except Exception:  # noqa: BLE001 - a shape the checks did not foresee is unreadable
        valid = False
    if not valid or not isinstance(registry, dict):
        raise R.Unreadable("shape")
    at = now()
    before = R.dump(registry)
    R.clamp(registry, at)
    copy = _read_fingerprints(paths)
    if copy is None or any(copy["generations"].get(row["id"]) != row["fingerprints"] for row in registry["generations"]):
        raise R.Unreadable("copy", registry)
    if copy["enabled"] != registry.get("enabled"):
        registry["enabled"] = True
        registry["tampered"] = at if registry["tampered"] is None else registry["tampered"]
    if R.dump(registry) != before:
        registry[CHANGED] = True  # read differently from disk: the next locked save writes it
    return registry


def _read_fingerprints(paths: _Paths) -> dict | None:
    """The fingerprint copy ``{"enabled": bool | None, "generations": {id: {place: sha}}}``, None
    when it is missing or not that shape."""
    try:
        value = R.parse(_read_plain(paths.fingerprints, REGISTRY_LIMIT))
    except (OSError, UnsafeFile, R.Unreadable):
        return None
    return value if R.valid_copy(value) and isinstance(value, dict) else None


def _save(paths: _Paths, registry: dict) -> None:
    """In the same lock: the fingerprint copy in ``cli/`` covering the old and the new
    generations, then the registry trimmed to 64 KiB by dropping the oldest voided conversations,
    then the copy with the new generations only. A failure or a reader between any two steps sees
    a copy that covers the registry on disk."""
    registry.pop(CHANGED, None)
    text = R.dump(registry)
    while len(text.encode("utf-8")) > REGISTRY_LIMIT and registry["void"]:
        registry["void"].pop(0)
        text = R.dump(registry)
    if len(text.encode("utf-8")) > REGISTRY_LIMIT:
        raise OSError("registry over its limit")
    rows = {row["id"]: row["fingerprints"] for row in registry["generations"]}
    old = (_read_fingerprints(paths) or {"generations": {}})["generations"]
    both = {**old, **rows}

    def copy(generations: dict) -> str:
        return R.dump({"format": R.FORMAT, "enabled": registry.get("enabled"), "generations": generations})

    _private_folder(paths.fingerprints.parent)
    write_private(paths.fingerprints, copy(both))
    _private_folder(paths.registry.parent)
    write_private(paths.registry, text)
    if both != rows:
        write_private(paths.fingerprints, copy(rows))


# --- generations ---------------------------------------------------------------------------


def _enabled(registry: dict | None) -> bool:
    return bool(DEFAULT_ENABLED if registry is None else registry.get("enabled", DEFAULT_ENABLED))


# --- what is at a decoy place ----------------------------------------------------------------


def _on_disk(paths: _Paths) -> dict[str, str | None]:
    """sha256 of each decoy place's bytes; "" for something that is not a small plain file,
    None when nothing is there."""
    found: dict[str, str | None] = {}
    for place, path in paths.places.items():
        try:
            found[place] = R.digest(_read_plain(path, ht.DECOY_LIMIT))
        except FileNotFoundError:
            found[place] = None if not os.path.lexists(path) else ""
        except (OSError, UnsafeFile):
            found[place] = ""
    return found


def _owner(registry: dict, place: str, digest: str) -> dict | None:
    return next((row for row in registry["generations"] if row["fingerprints"].get(place) == digest), None)


def _plant_problem(paths: _Paths) -> str:
    """Why decoys may not be planted here: the management folder inside or above a registered
    project or its worktrees (a tool walking up from a work folder would find them)."""
    try:
        root = paths.root.resolve()
        others = [Path(path) for path in registry_state.roots()]
        for row in storage_registry.read()["workspaces"].values():
            others += [Path(row["source_root"]), Path(row["runtime_root"]) / "worktrees"]
    except (OSError, ValueError, TypeError, KeyError, DomainError):
        return "unknown"
    for other in others:
        other = other.resolve()
        if root == other or root.is_relative_to(other) or other.is_relative_to(root):
            return "overlap"
    return ""


def _plant(paths: _Paths, registry: dict) -> None:
    """Write the current generation where nothing is or where an older file of ours is; leave
    anything else alone and list it as foreign."""
    current = R.current(registry)
    disk = _on_disk(paths)
    foreign: list[str] = []
    problem: str | None = None
    registry["blocked"] = ""
    for place in ht.PLACES:
        digest = disk[place]
        if digest == current["fingerprints"][place]:
            continue
        if digest is not None and (not digest or _owner(registry, place, digest) is None):
            foreign.append(place)
            continue
        if problem is None:
            problem = _plant_problem(paths)
        if problem:
            LOG.warning("Honeytoken decoys not planted: %s", problem)
            registry["blocked"] = problem
            continue
        _private_folder(paths.places[place].parent)
        pair = current["tokens"][place]
        write_private(paths.places[place], ht.decoy_file((pair[0], pair[1]), place).decode("ascii"))
    if foreign != registry["foreign"]:
        for place in foreign:
            LOG.warning("Honeytoken place %s holds something DevRoster did not write; left as it is", place)
        registry["foreign"] = foreign


def _prune(registry: dict, disk: dict[str, str | None], at: float) -> None:
    """Retired generations go 30 days after their rotation finished, unless a decoy on disk still
    holds them."""
    on_disk = {digest for digest in disk.values() if digest}
    registry["generations"] = [
        row
        for row in registry["generations"]
        if row["id"] == registry["current"]
        or row["retired_at"] is None
        or at - row["retired_at"] <= RETIRED_SECONDS
        or on_disk & set(row["fingerprints"].values())
    ]


# --- tampering -----------------------------------------------------------------------------


BROKEN_NAME = re.compile(r"\.broken-\d{15}-[0-9a-f]{8}")


def _remove(path: Path) -> None:
    """Remove a name: a real folder with what is in it (links inside are not followed), anything
    else by its name only."""
    if path.is_dir() and not is_link(path):
        shutil.rmtree(path, ignore_errors=True)
    else:
        with contextlib.suppress(OSError):
            os.unlink(path)


def _set_aside(paths: _Paths, at: float) -> None:
    """Move what is at the registry's name out of the way by its name only: a plain file up to
    1 MiB is kept beside it (the newest three of the names DevRoster gives), anything else is
    removed. Other names in the ``.broken-`` family are removed too."""
    path = paths.registry
    try:
        info = os.lstat(path)
    except FileNotFoundError:
        return
    if not is_link(path) and stat.S_ISREG(info.st_mode) and info.st_size <= BROKEN_LIMIT:
        replace_file(path, path.with_name(f"{path.name}.broken-{int(at * 1000):015d}-{secrets.token_hex(4)}"))
    else:
        _remove(path)
    family = [name for name in os.listdir(path.parent) if name.startswith(path.name + ".broken-")]
    ours = sorted(name for name in family if BROKEN_NAME.fullmatch(name[len(path.name) :]))
    for name in [name for name in family if name not in ours] + ours[:-BROKEN_KEEP]:
        _remove(path.parent / name)


def _recover(paths: _Paths, at: float, claimed: dict | None = None) -> dict:
    """A new registry after tampering. A decoy's values are taken back only when its bytes match
    the fingerprint copy, or, while no valid copy is there, ``claimed`` (a well-formed registry):
    a file someone shaped like ours is not adopted. The voided conversations of ``claimed`` are
    kept."""
    copy = _read_fingerprints(paths)
    prints = list((copy or {"generations": {}})["generations"].items())
    if claimed is not None and copy is None:  # a valid copy is the only witness while it is there
        prints += [(row["id"], row["fingerprints"]) for row in claimed["generations"]]
    adopted: dict[str, dict[str, list[str]]] = {}
    for place, path in paths.places.items():
        try:
            data = _read_plain(path, ht.DECOY_LIMIT)
        except (OSError, UnsafeFile):
            continue
        tokens = ht.decoy_tokens(data)
        match = next((key for key, row in prints if row.get(place) == R.digest(data)), None)
        if tokens is not None and match is not None and tokens[0][: ht.ANCHOR_LENGTH] == tokens[1][: ht.ANCHOR_LENGTH]:
            adopted.setdefault(match, {})[place] = list(tokens)
    registry = R.rebuilt(at, adopted, claimed)
    LOG.warning("Honeytoken registry was changed or removed; rebuilt (%d generation(s) taken back)", len(adopted))
    return registry


def _evidence(paths: _Paths) -> bool:
    """Signs that a registry existed: a decoy or the fingerprint copy is there."""
    return any(os.path.lexists(path) for path in [*paths.places.values(), paths.fingerprints])


# --- run markers ---------------------------------------------------------------------------


def _same_folder(path: Path, info: os.stat_result) -> bool:
    try:
        now_info = os.lstat(path)
    except OSError:
        return False
    return not is_link(path) and (now_info.st_dev, now_info.st_ino) == (info.st_dev, info.st_ino)


def _live_runs(paths: _Paths) -> bool:
    """Whether a run holds its marker. A marker no one holds (its run was killed: the OS released
    the lock) is removed, and so is anything at a name outside the marker rule. A runs folder that
    is not a plain folder of ours (a link, a junction, a file, unreadable) counts as a live run:
    the rotation waits and nothing behind it is touched. POSIX lists and removes through the
    folder opened without following links."""
    runs = paths.runs
    try:
        info = os.lstat(runs)
    except FileNotFoundError:
        return False
    except OSError:
        return True
    if is_link(runs) or not stat.S_ISDIR(info.st_mode) or is_link(runs.parent):
        LOG.warning("Honeytoken runs folder is not a plain folder; rotation waits")
        return True
    folder = None
    if os.name != "nt" and os.scandir in os.supports_fd and os.unlink in os.supports_dir_fd:
        try:
            folder = os.open(runs, os.O_RDONLY | getattr(os, "O_DIRECTORY", 0) | getattr(os, "O_NOFOLLOW", 0))
        except OSError:
            return True
    try:
        if folder is not None and (os.fstat(folder).st_dev, os.fstat(folder).st_ino) != (info.st_dev, info.st_ino):
            return True
        return _sweep_runs(runs, folder, info)
    finally:
        if folder is not None:
            os.close(folder)


def _sweep_runs(runs: Path, folder: int | None, info: os.stat_result) -> bool:
    def unlink(name: str) -> None:
        if folder is not None:
            os.unlink(name, dir_fd=folder)
        else:
            os.unlink(runs / name)

    try:
        entries = list(os.scandir(folder if folder is not None else runs))
    except OSError:
        return True
    live = False
    for entry in entries:
        try:
            if entry.is_dir(follow_symlinks=False):
                continue
            entry_info = entry.stat(follow_symlinks=False)
            if not RUN_NAME.fullmatch(entry.name) or not stat.S_ISREG(entry_info.st_mode) or entry_info.st_nlink != 1:
                unlink(entry.name)
                continue
            if not _same_folder(runs, info):
                return True  # swapped while being read
            if _held(runs, folder, entry.name):
                live = True
                continue
            unlink(entry.name)
        except OSError:
            continue
    return live


def _held(runs: Path, folder: int | None, name: str) -> bool:
    """Whether a run holds this marker. POSIX opens it through the folder descriptor, without
    creating it or following a link, and tries the lock without waiting."""
    if folder is None or sys.platform == "win32":
        try:
            with locked(runs / name[: -len(".lock")], timeout=0, plain=True):
                return False
        except TimeoutError:
            return True
    handle = os.open(name, os.O_RDWR | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=folder)
    try:
        fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        return True
    finally:
        os.close(handle)
    return False


class _Marker:
    """This run's marker: a lock file under ``cli/honeytoken-runs`` held until the run ends."""

    def __init__(self, paths: _Paths):
        _private_folder(paths.runs)
        self._name = paths.runs / secrets.token_hex(8)
        self._stack = contextlib.ExitStack()
        self._stack.enter_context(locked(self._name, timeout=0, plain=True))

    def release(self) -> None:
        self._stack.close()
        with contextlib.suppress(OSError):
            os.unlink(self._name.with_name(self._name.name + ".lock"))


# --- rotation ------------------------------------------------------------------------------


def _rotate(paths: _Paths, registry: dict, at: float) -> str:
    """One rotation step, in order: registry with the new generation (``writing``) and its
    fingerprint copy, then the decoys, then the registry again. Waits while a run is live."""
    if registry["rotation_pending"] is False:
        return ""
    if _live_runs(paths):
        return "deferred"
    if registry["rotation_pending"] is True:
        retired = [row for row in registry["generations"] if row["id"] != registry["current"]]
        if len(retired) >= R.RETIRED_CAP:
            registry["rotation_skipped"] = "cap"
            return "capped"
        row = R.new_generation(at, R.anchor(R.current(registry)))
        registry["generations"].append(row)
        registry.update(current=row["id"], rotation_pending="writing", rotation_skipped="")
        _save(paths, registry)
    _plant(paths, registry)
    for row in registry["generations"]:
        if row["id"] != registry["current"] and row["retired_at"] is None:
            row["retired_at"] = at
    registry.update(rotation_pending=False, rotated_at=at)
    return "rotated"


# --- detections that could not be written --------------------------------------------------

_state = threading.Lock()
_unwritten: list[dict] = []
_cache: dict[str, Any] = {}
_suspect = False


def _prepare(paths: _Paths, at: float, *, rotate_now: bool = False, enable: bool | None = None) -> tuple[dict, bool, str]:
    """Inside the registry lock: read or rebuild the registry, replay detections not yet written,
    prune, plant and rotate when due (or asked). A new or rebuilt registry is saved before any
    decoy is written. Returns the registry, whether it is enabled and the rotation outcome."""
    try:
        registry = _read_registry(paths)
        if registry is None:
            registry = _recover(paths, at) if _evidence(paths) else R.fresh(at)
            _save(paths, registry)
    except R.Unreadable as exc:
        _set_aside(paths, at)
        registry = _recover(paths, at, exc.claimed)
        _save(paths, registry)
    before = "" if registry.pop(CHANGED, False) else R.dump(registry)
    with _state:
        pending, _unwritten[:] = list(_unwritten), []
    outcome = ""
    try:
        for trip in pending:
            R.apply_trip(registry, trip)
        _prune(registry, _on_disk(paths), at)
        if enable is not None:
            registry["enabled"] = enable
            if enable:  # turned on by hand: the tampering mark is cleared, as a manual rotation does
                registry["tampered"] = None
        enabled = _enabled(registry)
        if rotate_now and enabled:
            registry["tampered"] = None
            if registry["rotation_pending"] is False:
                registry["rotation_pending"] = True
        if enabled:
            _plant(paths, registry)
            outcome = _rotate(paths, registry, at)
            if outcome == "deferred":
                LOG.info("Honeytoken rotation deferred: a run is in progress")
        if R.dump(registry) != before:
            _save(paths, registry)
    except BaseException:
        with _state:
            _unwritten[:0] = pending
        raise
    return registry, enabled, outcome


@contextlib.contextmanager
def _registry_lock(paths: _Paths):
    """The registry lock, never through a link or a FIFO put at the lock's name (that name is
    removed first, never its target)."""
    _private_folder(paths.registry.parent)
    lock = paths.lock()
    with contextlib.suppress(FileNotFoundError):
        info = os.lstat(lock)
        if is_link(lock) or not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
            # Moved aside first: a folder whose contents cannot be removed still frees the name.
            replace_file(lock, lock.with_name(f"{lock.name}.stale-{secrets.token_hex(4)}"))
    for path in _stale(paths):
        _remove(path)
    with locked(paths.registry, timeout=LOCK_TIMEOUT, plain=True):
        yield


def _stale(paths: _Paths) -> list[Path]:
    """What was moved aside from the lock's name and is still there."""
    lock = paths.lock()
    names = os.listdir(lock.parent) if os.path.isdir(lock.parent) else []
    return [lock.with_name(name) for name in names if name.startswith(lock.name + ".stale-")]


# --- public --------------------------------------------------------------------------------


class Tripwire:
    """What a run gets: the scanner (None when it could not be prepared), the lines the live log
    shows, the run marker held until ``release``, and every form of the tokens it looks for
    (``values``, from the same read: what withholds the criteria in this call, T-193)."""

    def __init__(self, scanner: ht.Scanner | None, notices: tuple[str, ...], marker: _Marker | None = None,
                 values: tuple[str, ...] = ()):  # fmt: skip
        self.scanner = scanner
        self.notices = notices
        self._marker = marker
        self.values = values

    def on_trip(self, hit: ht.Hit, stream: str, resume_ids: tuple[str, ...] = ()) -> None:
        record_trip(stream, hit.place, hit.generation, resume_ids)

    def release(self) -> None:
        marker, self._marker = self._marker, None
        if marker is not None:
            marker.release()

    def __enter__(self) -> Self:
        return self

    def __exit__(self, *_: object) -> None:
        self.release()


def tripwire() -> Tripwire | None:
    """The scanner for one AI tool run, or None when the check is off. Preparation failures run
    without the check and say so (fail-open, never silently)."""
    try:
        paths = _paths()
        if _unused(paths):
            return None
        with _registry_lock(paths):
            registry, enabled, _ = _prepare(paths, now())
            if not enabled:
                return None
            notices = (ht.TAMPERED,) if registry["tampered"] is not None else ()
            scan, values = ht.Scanner(R.decoys(registry)), R.mask_forms(registry)
            return Tripwire(scan, notices, _Marker(paths), values)  # the marker last: nothing after it raises
    except Exception as exc:  # noqa: BLE001 - fail-open before the run, never silently (D8)
        LOG.warning("Honeytoken check not prepared (%s); this run goes without it", type(exc).__name__)
        return Tripwire(None, (ht.UNAVAILABLE,))


def _unused(paths: _Paths) -> bool:
    """Off by default and never used here, or no registry yet where its tokens would sit inside
    or above a project (a tool reading that project would trip): nothing is created."""
    if os.path.lexists(paths.registry):
        return False
    return (not DEFAULT_ENABLED and not _evidence(paths)) or bool(_plant_problem(paths))


def ensure() -> dict:
    """Plant, repair and rotate when due (inside the lock), then the status."""
    paths = _paths()
    if _unused(paths):
        return status()
    with _registry_lock(paths):
        _prepare(paths, now())
    return status()


def rotate() -> str:
    """Rotate now: "rotated", "deferred" while a run is live (it happens when runs end), "capped"
    when eight retired generations are still within 30 days, "off" when the check is off. Clears
    the tampering mark."""
    paths = _paths()
    if _unused(paths):
        return "off"
    with _registry_lock(paths):
        _, enabled, outcome = _prepare(paths, now(), rotate_now=True)
    return outcome if enabled else "off"


def switch(on: bool) -> dict:
    """Turn the check on (decoys planted now) or off (the decoys DevRoster wrote removed, nothing
    scanned), kept in the registry. Masking and voided conversations stay either way."""
    paths = _paths()
    if _unused(paths):
        return {**status(), "left": []}
    with _registry_lock(paths):
        registry, _, _ = _prepare(paths, now(), enable=on)
        left = [] if on else [place for place in ht.PLACES if not _drop(paths.places[place], registry, place)]
    return {**status(), "left": left}


def _drop(path: Path, registry: dict, place: str) -> bool:
    """Remove a decoy DevRoster wrote: a plain file whose bytes match a fingerprint, by its name
    only and only while the same file is there (never a folder put in its place). False when it
    stays; anything else at the place is left as it is (True)."""

    def ours() -> os.stat_result | None:
        info = os.lstat(path)
        return info if stat.S_ISREG(info.st_mode) and _owner(registry, place, R.digest(_read_plain(path, ht.DECOY_LIMIT))) else None

    try:
        if (before := ours()) is None:
            return True
        now_info = os.lstat(path)  # the number alone may be a new file's: Linux gives a removed one's out again
        if all(getattr(now_info, n) == getattr(before, n) for n in ("st_mode", "st_dev", "st_ino", "st_size", "st_mtime_ns")):
            os.unlink(path)
            return True
        return ours() is None  # changed meanwhile: judged again, a decoy still there stays and is said
    except (FileNotFoundError, UnsafeFile):  # gone, or a link, folder or larger file: never a decoy
        return True
    except OSError:
        return False


def record_trip(stream: str, place: str, generation: str, resume_ids: tuple[str, ...] = ()) -> None:
    """Record a detection: rotation booked when the current generation matched, the conversation
    IDs voided, app.log. Never the value. A failed write is kept and replayed by the next run."""
    LOG.warning("Honeytoken tripped: stream=%s place=%s generation=%s", stream, place, generation)
    trip = {"generation": generation, "void": [R.void_key(item) for item in resume_ids if item]}
    try:
        paths = _paths()
        with _registry_lock(paths):
            registry = _read_registry(paths)
            if registry is None:
                raise R.Unreadable("missing")
            R.apply_trip(registry, trip)
            _save(paths, registry)
    except Exception as exc:  # noqa: BLE001 - kept and replayed; the run still stops
        LOG.warning("Honeytoken detection not written (%s); kept for the next run", type(exc).__name__)
        with _state:
            _unwritten.append(trip)


def is_void(session_id: str) -> bool:
    """Whether a conversation may not be resumed: voided by a detection, or the registry is there
    but cannot be read (or its lock not taken) or is marked tampered. No registry: not void."""
    try:
        paths = _paths()
        if not session_id or not os.path.lexists(paths.registry):
            return False
        with _registry_lock(paths):
            registry = _read_registry(paths)
    except Exception:  # noqa: BLE001 - unknown state: start a new conversation
        return True
    if registry is None:
        return False
    return registry["tampered"] is not None or R.void_key(session_id) in registry["void"]


def _cached(paths: _Paths) -> dict | None:
    """The registry read without the lock, again only when its (mtime, size, inode) changed."""
    try:
        info = os.lstat(paths.registry)
    except FileNotFoundError:
        _cache.clear()
        return None
    key = (str(paths.registry), info.st_mtime_ns, info.st_size, info.st_ino)
    if _cache.get("key") == key:
        return _cache.get("registry")
    try:
        registry = _read_registry(paths)
    except R.Unreadable:  # a save in progress between its files: read once more
        registry = _read_registry(paths)
    _cache.update(key=key, registry=registry)
    return registry


def mask_values() -> tuple[str, ...]:
    """Every form of every token the store masks. Never raises: a registry that cannot be read
    gives the last list read in this process (or nothing) and marks the process suspicious; the
    judging is left to the next run's lock."""
    global _suspect
    with _state:
        last = _cache.get("values", ())
        try:
            registry = _cached(_paths())
            if registry is None:
                return ()
            if _cache.get("values_of") != _cache.get("key"):
                _cache.update(values=R.mask_forms(registry), values_of=_cache.get("key"))
            return _cache["values"]
        except Exception:  # noqa: BLE001 - masking never raises (D19)
            _suspect = True
            return last


def scanner() -> ht.Scanner | None:
    """A snapshot scanner without a run marker (API calls cannot read files, so a rotation during
    the call loses nothing). None when off or unreadable."""
    try:
        with _state:
            registry = _cached(_paths())
        if registry is None or not _enabled(registry):
            return None
        return ht.Scanner(R.decoys(registry))
    except Exception:  # noqa: BLE001 - no snapshot scanner rather than a failed call
        return None


def snapshot() -> tuple[tuple[str, ...], ht.Scanner | None]:
    """One read for one API call (T-193): the forms that withhold the criteria (kept while off)
    and the scanner for what is sent and answered (None when off). Unreadable: the masking list
    and no scanner, read outside the lock (``mask_values`` takes it again)."""
    try:
        with _state:
            registry = _cached(_paths())
        if registry is None:
            return (), None
        return R.mask_forms(registry), (ht.Scanner(R.decoys(registry)) if _enabled(registry) else None)
    except Exception:  # noqa: BLE001 - no scanner rather than a failed call, as ``scanner``
        return mask_values(), None


def status() -> dict:
    """What doctor shows; never values, never a repair, never an exception."""
    result: dict = {"exists": True, "readable": False, "enabled": DEFAULT_ENABLED}
    with _state:
        result.update(unwritten=len(_unwritten), suspect=_suspect)
    try:
        return _status(_paths(), result)
    except Exception:  # noqa: BLE001 - doctor shows "unreadable" instead of failing
        return result


def _status(paths: _Paths, result: dict) -> dict:
    result.update(exists=os.path.lexists(paths.registry), stale=bool(_stale(paths)))
    if not result["exists"]:
        result["blocked"] = _plant_problem(paths)
    try:
        registry = _read_registry(paths)
    except R.Unreadable:
        return result
    result["readable"] = True
    if registry is None:
        return result
    disk = _on_disk(paths)
    current = R.current(registry)
    places = {}
    for place in ht.PLACES:
        digest = disk[place]
        if digest is None:
            places[place] = "missing"
        elif digest == current["fingerprints"][place]:
            places[place] = "ok"
        else:
            places[place] = "old" if digest and _owner(registry, place, digest) else "foreign"
    return {
        **result,
        "enabled": _enabled(registry),
        "places": places,
        "tampered": registry["tampered"] is not None,
        "blocked": registry["blocked"],
        "rotation": "capped" if registry["rotation_skipped"] else {False: "", True: "pending", "writing": "writing"}[registry["rotation_pending"]],
        "retired": len(registry["generations"]) - 1,
        "rotated_at": registry["rotated_at"],
    }
