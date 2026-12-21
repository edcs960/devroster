"""Files Git ignores that a role may change (T-31, audit #2).

The tracked-file check (``role_execution``) never sees what ``.gitignore`` hides, yet the next
verification runs those files as the user: a ``conftest.py`` under an ignored folder, a hook in
the shared Git folder, a package in the ``node_modules`` the worktree links from the checkout.

Three parts per repository, captured before and after a role:

- ``entries``: every ignored item in the worktree (``dist/`` as one item). They were all made by
  this task and are never published, so a new or changed item is removed after the role.
- ``shared``: the checkout's ``node_modules`` the worktree links to, per package key. It is not
  ours to change or undo: a change is refused (a cache folder is removed on POSIX instead).
- ``git``: the worktree's ``.git`` file and the shared Git folder's hooks, info and config,
  read as files before any git command runs. A change is refused.

A secret or start-up file (``.env``, ``sitecustomize.py``, a hook folder) among removed items
also stops the run once: a role has no reason to make one. Fingerprints are lstat fields (links
are never followed) plus the bytes of files changed within RACY_SECONDS of the first capture
(and always on Windows, where a change time is not available). No cache: this is a security
check (T-43).
"""

from __future__ import annotations

import hashlib
import json
import os
import stat
import subprocess
import time
from pathlib import Path

from agent_dev.adapters import git_guard, git_store
from agent_dev.adapters.dependency_links import DEPENDENCY_DIRS, is_link, link_dependencies
from agent_dev.adapters.ignored_common import (
    BYTES_TOO_LARGE,
    CACHE_KEYS,
    CACHE_PARENTS,
    CONTENT_BYTES,
    ENV_FOLDERS,
    LIMIT,
    LIST_BYTES,
    NOT_REMOVED,
    RACY_SECONDS,
    READ_ERRORS,
    SCOPED,
    SENSITIVE,
    SHARED,
    START_FILES,
    TOO_LARGE,
    UNREADABLE,
    IgnoredChangesRefused,
    IgnoredWalkTooLarge,
    digest_of,
    path_kind,
    refuse_unreadable,
)
from agent_dev.adapters.ignored_git import (  # noqa: F401
    EXACT,
    KEEP_DOTGIT,
    check_git,
    git_state,
    hold_git,
    walk_error,
)
from agent_dev.adapters.safe_remove import remove
from agent_dev.core.file_birth import born
from agent_dev.domain.errors import DomainError
from agent_dev.domain.role_policy import listed
from agent_dev.domain.sensitive_paths import secret_relative


class _Walk:
    """Counted, link-free fingerprints; content of recent files (all files on Windows)."""

    def __init__(self, t0, limit=None):
        self.t0, self.limit, self.items, self.bytes = t0, LIMIT if limit is None else limit, 0, 0
        self.largest: dict[str, int] = {}

    def _count(self, top):
        self.items += 1
        self.largest[top] = self.largest.get(top, 0) + 1
        if self.items > self.limit:
            raise _TooMany

    def _content(self, path, size):
        self.bytes += size
        if self.bytes > CONTENT_BYTES:
            raise _TooManyBytes
        digest = hashlib.sha256()
        with open(path, "rb") as stream:
            for block in iter(lambda: stream.read(1024 * 1024), b""):
                digest.update(block)
        return digest.hexdigest()

    def _fields(self, path, info):
        if stat.S_ISLNK(info.st_mode) or is_link(path):
            kind = "l"
        elif stat.S_ISDIR(info.st_mode):
            kind = "d"
        else:  # "o": a FIFO, socket or device is never opened (reading a FIFO would block)
            kind = "f" if stat.S_ISREG(info.st_mode) else "o"
        if os.name == "nt":
            fields = [kind, info.st_size, info.st_mtime_ns, info.st_ino,
                      getattr(info, "st_file_attributes", 0), getattr(info, "st_reparse_tag", 0)]  # fmt: skip
            racy = kind == "f"
        else:
            fields = [kind, info.st_size, info.st_mtime_ns, info.st_ctime_ns, info.st_ino, stat.S_IMODE(info.st_mode)]
            floor = (self.t0 - RACY_SECONDS) * 1e9
            racy = kind == "f" and max(info.st_mtime_ns, info.st_ctime_ns) >= floor
        if kind == "l":
            fields.append(os.readlink(path))
        elif racy:
            fields.append(self._content(path, info.st_size))
        return kind, fields

    def fingerprint(self, path, top):
        """(kind, items, digest) of ``path``; a folder is walked without following links."""
        digest, items = hashlib.sha256(), 0
        stack = [(Path(path), "")]
        first_kind = None
        while stack:
            current, relative = stack.pop()
            try:
                info = os.lstat(current)
                kind, fields = self._fields(current, info)
            except FileNotFoundError:
                continue  # gone while we looked: nothing to judge
            except OSError:
                refuse_unreadable(current)
            first_kind = first_kind or kind
            self._count(top)
            items += 1
            digest.update(repr((relative, fields)).encode("utf-8", "surrogateescape"))
            if kind == "d":
                try:
                    names = sorted(entry.name for entry in os.scandir(current))
                except FileNotFoundError:
                    continue
                except OSError:
                    refuse_unreadable(current)
                stack.extend((current / name, f"{relative}/{name}") for name in reversed(names))
        return first_kind or "-", items, digest.hexdigest()


class _TooMany(Exception):
    pass


class _TooManyBytes(Exception):
    pass


# --- capture ---------------------------------------------------------------------------------


def _listed_ignored(root, binding):
    from agent_dev.adapters.bounded_process import run_bounded

    pinned = git_store.pin(binding)  # the worktree's own Git folders, never its .git (T-160 PR-3c)

    run = run_bounded(
        ["git", *git_guard.INTERNAL, "-C", str(root), "ls-files", "-z", "--others", "--ignored",
         "--exclude-standard", "--directory"],
        cwd=root, env=git_guard.env(pin=pinned), timeout=120, limit=LIST_BYTES, stderr=subprocess.DEVNULL,
    )  # fmt: skip
    if run.overflow or run.returncode != 0:
        raise IgnoredWalkTooLarge(UNREADABLE.format(path=str(root)))
    names = [n.rstrip("/") for n in run.output.decode("utf-8", "surrogateescape").split("\0") if n]
    return sorted(set(names))


def _shared_keys(source):
    """{key: (path, cache)} of the checkout's node_modules."""
    keys = {}

    def add(key, value):
        keys[key] = value
        if len(keys) > LIMIT:
            raise IgnoredWalkTooLarge(TOO_LARGE.format(limit=LIMIT, name="node_modules", largest=key, worktree=source))

    for entry in sorted(os.scandir(source), key=lambda e: e.name):
        path = Path(entry.path)
        folder = entry.is_dir(follow_symlinks=False) and not is_link(path)  # a junction is a link
        if folder and (entry.name.startswith("@") or entry.name in SCOPED + CACHE_PARENTS):
            cache = entry.name in CACHE_PARENTS
            for child in sorted(os.scandir(path), key=lambda e: e.name):
                add(f"{entry.name}/{child.name}", (Path(child.path), cache))
        else:
            add(entry.name, (path, entry.name in CACHE_KEYS))
    return keys


def _root_id(path):
    """Device and inode of ``path`` (not followed), plus its birth time where Linux records one:
    Linux hands a deleted folder's inode number to the next new folder, so without it a folder
    made again (the reinstall a hold asks for) would look like the same folder."""
    info = os.lstat(path)
    birth = born(path, follow=False)
    if birth is None or birth[0] != info.st_ino:
        return [info.st_dev, info.st_ino]
    return [info.st_dev, info.st_ino, birth[1]]


def _same_id(recorded, now) -> bool:
    """One root identity against another. One recorded without a birth time (before it was
    recorded, or a filesystem without one) is compared on device and inode only."""
    if recorded is None or now is None:
        return recorded == now
    recorded, now = list(recorded), list(now)
    if len(recorded) != len(now):
        size = min(len(recorded), len(now))
        return recorded[:size] == now[:size]
    return recorded == now


def _same_entry(old, new) -> bool:
    """A shared key's [digest, root identity, cache] unchanged."""
    if old is None or new is None:
        return old == new
    return old[0] == new[0] and old[2] == new[2] and _same_id(old[1], new[1])


def snapshot(bindings, t0=None, known=None):
    """The ignored part of ``capture``. ``known`` (the before snapshot): items not in it are only
    listed as new (they are removed anyway); the walk limit then counts what was there before.

    Too many bytes of recently changed files (dependencies just installed): a first capture
    waits RACY_SECONDS once and captures again with a new clock, so they are no longer recent.
    """
    for attempt in range(2):
        start = time.time() if t0 is None else t0
        try:
            return _snapshot_once(bindings, start, known)
        except _TooManyBytes:
            if t0 is not None or attempt:
                raise IgnoredWalkTooLarge(BYTES_TOO_LARGE.format(size=CONTENT_BYTES // 1024**2)) from None
            time.sleep(RACY_SECONDS)
    raise AssertionError("unreachable")


def _shared_part(binding, root, linked, walk, before_states=None):
    """The checkout's linked dependencies, without any git command: {key: [digest, id, cache]},
    the folder identities and states. The folder itself is a key too ("node_modules/": its kind
    and link target), and a folder that is a link is walked through only as the same link."""
    shared, source_ids, source_states = {}, {}, {}
    for folder in DEPENDENCY_DIRS:
        if linked.get(folder, "absent") in ("absent", "real"):
            continue
        source = Path(binding.get("path") or root) / folder
        source_kind = path_kind(source)
        if source_kind is None:
            continue
        state = digest_of(source_kind, os.readlink(source) if source_kind == "l" else "")
        root_id = _root_id(source)
        source_ids[folder], source_states[folder] = root_id, state
        shared[f"{folder}/"] = [state, root_id, False]
        if not _walkable(source, source_kind, state, (before_states or {}).get(folder) if before_states is not None else state):
            continue  # a link that is not the one before the role: never walked through
        for key, (path, cache) in _shared_keys(source).items():
            _, _, digest = walk.fingerprint(path, f"{folder}/{key}")
            shared[f"{folder}/{key}"] = [digest, _root_id(path), cache]
    return shared, source_ids, source_states


def _walkable(source, kind, state, trusted_state):
    """A folder, or a link to a folder that is the same link as before the role."""
    if kind == "d":
        return True
    return kind == "l" and state == trusted_state and os.path.isdir(source)


def trusted_base(binding, root, folder, states):
    """The checkout's folder to remove a cache key under: the folder itself, or the real folder
    behind a link that is the same link as before the role; None when it cannot be trusted."""
    source = Path(binding.get("path") or root) / folder
    try:
        kind = path_kind(source)
        if kind == "d":
            return source
        if kind == "l" and digest_of("l", os.readlink(source)) == (states or {}).get(folder):
            return Path(os.path.realpath(source))
    except OSError:
        return None
    return None


def shared_without_git(bindings, before):
    """After a Git refusal (no git command may run): the linked dependencies' changes, held like
    settle() would, and every worktree item held for removal once Git is back (D8)."""
    held = {}
    for name, binding in bindings.items():
        old = before["repos"].get(name)
        if old is None:
            continue
        root = Path(binding["worktree"]).resolve()
        try:
            new, _, _ = _shared_part(binding, root, old["links"], _Walk(before["t0"]), old.get("source_states", {}))
            changed = {
                key: (new.get(key) or old["shared"][key])[1]
                for key in old["shared"].keys() | new.keys()
                if not _same_entry(old["shared"].get(key), new.get(key))
            }
        except (*READ_ERRORS, _TooMany, _TooManyBytes):  # over a limit too: never a pass
            changed = hold_after_failure({name: binding}, {"repos": {name: old}}).get(name, {}).get("shared", {})
        held[name] = {"remove": _cleanup_later(old), "source_states": old.get("source_states", {})}
        if changed:
            held[name]["shared"] = changed
    return held


def _cleanup_later(old):
    """Every worktree item removed, and DevRoster's dependency link made again, before the next run."""
    links = [folder for folder, state in old["links"].items() if state not in ("absent", "real")]
    return {"worktree": [], "shared": [], "relink": links, "all": True}


def hold_everything(bindings, before):
    """When even the hold could not be worked out: each linked folder as a whole, and a full
    cleanup before the next run."""
    held = {}
    for name, old in before["repos"].items():
        if name not in bindings:
            continue
        held[name] = {"remove": _cleanup_later(old), "source_states": old.get("source_states", {})}
        folders = {f"{folder}/": old.get("source_ids", {}).get(folder)
                   for folder, state in old["links"].items() if state not in ("absent", "real")}  # fmt: skip
        if folders:
            held[name]["shared"] = folders
    return held


def _snapshot_once(bindings, t0, known):
    repos = {}
    for name, binding in bindings.items():
        root = Path(binding["worktree"]).resolve()
        walk = _Walk(t0)
        git = git_state(root, git_store.pin(binding, name))  # its own Git folders (T-160 PR-3c)
        before = (known or {}).get("repos", {}).get(name)
        entries, new = {}, []
        links = {}
        try:
            names = _listed_ignored(root, binding)
            if sum(1 for n in names if before is None or n in before["entries"]) > LIMIT:
                raise _TooMany  # before walking; new items are removed, never walked
            for relative in names:
                if relative in DEPENDENCY_DIRS and _our_link(root, relative, binding):
                    continue  # judged as a link below; any other link there is an item
                if before is not None and relative not in before["entries"]:
                    new.append(relative)
                    continue
                kind, _, digest = walk.fingerprint(root / relative, relative)
                entries[relative] = [kind, digest]
            for folder in DEPENDENCY_DIRS:
                link_kind = path_kind(root / folder)
                links[folder] = (
                    digest_of("l", os.readlink(root / folder)) if link_kind == "l"
                    else "real" if link_kind else "absent"
                )  # fmt: skip
            linked = before["links"] if before is not None else links
            trusted = before.get("source_states", {}) if before is not None else None
            shared, source_ids, source_states = _shared_part(binding, root, linked, walk, trusted)
        except _TooMany:
            largest = ", ".join(f"{k} {v:,}개" for k, v in sorted(walk.largest.items(), key=lambda kv: -kv[1])[:3])
            raise IgnoredWalkTooLarge(
                TOO_LARGE.format(limit=LIMIT, name=name, largest=largest or "-", worktree=root)
            ) from None
        repos[name] = {"git": git, "entries": entries, "new": new, "links": links, "shared": shared,
                       "source_ids": source_ids, "source_states": source_states}  # fmt: skip
    return {"t0": t0, "repos": repos}


# --- judge -----------------------------------------------------------------------------------


def _start_file(relative):
    parts = [p.lower() for p in Path(relative).parts]
    if any(p in ENV_FOLDERS for p in parts):
        return False  # an environment a check made (uv run, tox): removed, not a signal
    name = parts[-1] if parts else ""
    return (
        secret_relative(relative) or name.endswith(".pth") or name in START_FILES or ".git" in parts
        or relative.lower().startswith(".husky/_/") or "/.husky/_/" in relative.lower()
    )  # fmt: skip


def _flagged(root, relative, budget=LIMIT):
    """Secret or start-up names inside an item about to be removed (bounded)."""
    found = [relative] if _start_file(relative) else []
    top = root / relative
    if path_kind(top) == "d":
        for folder, folders, files in os.walk(top, onerror=walk_error):
            for item in folders + files:
                budget -= 1
                if budget < 0:
                    return found
                path = Path(folder, item).relative_to(root).as_posix()
                if _start_file(path):
                    found.append(path)
            folders[:] = [f for f in folders if not is_link(Path(folder, f))]
    return found


def settle(bindings, before, after, accepted=None):
    """Remove what the role left in the worktree; refuse shared and flagged changes.

    Shared changes are judged first, so a removal that fails can never keep them from being held.
    Returns {repository: [removed items]}; raises IgnoredChangesRefused after the removal.
    """
    removed, held, messages, complete = {}, {}, [], True
    for name, binding in bindings.items():
        old, new = before["repos"].get(name), after["repos"].get(name)
        if old is None or new is None:
            continue
        root = Path(binding["worktree"]).resolve()
        source_root = Path(binding.get("path") or root)
        gone, failed, shared_changed, caches = [], [], {}, []
        stuck: dict = {"worktree": [], "shared": [], "relink": []}
        accept = set((accepted or {}).get(name, ()))
        # A whole folder made again (the reinstall the hold asked for) after a resolved hold under
        # it: everything in it is the reinstall's, not the role's.
        remade = {
            key for key in old["shared"]
            if key.endswith("/") and not _same_entry(old["shared"].get(key), new["shared"].get(key))
            and any(k == key or k.startswith(key) for k in accept)
        }  # fmt: skip
        for key in old["shared"].keys() | new["shared"].keys():
            if _same_entry(old["shared"].get(key), new["shared"].get(key)) or key in accept:
                continue  # unchanged, or a held key the user already made again (resolved)
            if any(key.startswith(folder) for folder in remade):
                continue
            entry = new["shared"].get(key) or old["shared"].get(key)
            if entry[2] and os.name != "nt":
                caches.append(key)
                continue
            # A deleted key is held at its id before the role: gone, or installed again, releases it.
            shared_changed[key] = (new["shared"].get(key) or old["shared"][key])[1]
        if shared_changed:
            held.setdefault(name, {})["shared"] = shared_changed
            held[name]["source_states"] = old.get("source_states", {})
            source = source_root / DEPENDENCY_DIRS[0]
            messages.append(SHARED.format(name=name, keys=listed(sorted(shared_changed)), source=source))
        targets = list(new["new"]) + [r for r, fp in new["entries"].items() if old["entries"].get(r, fp) != fp]
        flagged: list = []

        # Three separate stages (caches, items, the link last): one failing never skips the others.
        for key in caches:
            folder, _, inner = key.partition("/")
            base = trusted_base(binding, root, folder, old.get("source_states"))
            if base is None:  # the folder is not what it was: held, never removed through it
                failed.append(key)
                stuck["shared"].append(key)
                continue
            _drop(base, inner, key, stuck["shared"], gone, failed)
        try:
            for relative in targets:
                flagged += _flagged(root, relative)
                _drop(root, relative, relative, stuck["worktree"], gone, failed)
        except READ_ERRORS:
            # An unreadable name inside an item: this repository's ignored items are cleaned up
            # again before the next run (what is held so far stays held).
            stuck["all"] = True
            failed.append("(무시 파일)")
        for folder, state in new["links"].items():
            previous = old["links"].get(folder)
            if state == previous:
                continue
            try:
                if path_kind(root / folder) is not None:
                    remove(root, folder)  # whatever the role put there (a link it made, too)
                if previous not in (None, "absent", "real"):
                    link_dependencies(source_root, root, binding.get("common_dir") or root, pin=git_store.pin(binding, name))
                gone.append(folder)
            except READ_ERRORS as error:  # a git check-ignore that timed out too
                failed.append(folder)
                if isinstance(error, DomainError) and str(error) not in messages:
                    messages.append(str(error))  # why: an info/exclude refused, git not answering
                # DevRoster's own link is made again; anything else the role put there is removed.
                if previous not in (None, "absent", "real"):
                    stuck["relink"].append(folder)
                    if folder in stuck["worktree"]:
                        stuck["worktree"].remove(folder)  # linking again replaces what is there
                else:
                    stuck["worktree"].append(folder)
        if gone:
            removed[name] = gone
        if flagged:
            messages.append(SENSITIVE.format(name=name, paths=listed(flagged)))
        if failed:
            # Held until removed: the next run removes it again (or finds it gone) first.
            held.setdefault(name, {})["remove"] = stuck
            held[name]["source_states"] = old.get("source_states", {})  # to remove through it again
            complete = False
            messages.append(NOT_REMOVED.format(path=listed(failed)))
    if messages:
        raise IgnoredChangesRefused(" ".join(messages), held, removed=removed, complete=complete)
    return removed


def _relink(root, folder, binding, reasons=None):
    """A dependency link that could not be restored: DevRoster's own link again, or held (why it
    was not made, an info/exclude refused or git not answering, added to ``reasons``)."""
    try:
        if not _our_link(root, folder, binding) and path_kind(root / folder) is not None:
            remove(root, folder)
        # Links again and makes sure the link is hidden; a link it may not make (no rights, the
        # checkout has no such folder) is what preparing the worktree would do too.
        link_dependencies(Path(binding.get("path") or root), root, binding.get("common_dir") or root, pin=git_store.pin(binding))
        return []
    except READ_ERRORS as error:
        if reasons is not None and isinstance(error, DomainError) and str(error) not in reasons:
            reasons.append(str(error))
        return [folder]


def _drop(base, relative, label, stuck, gone, failed):
    try:
        remove(base, relative)
        gone.append(label)
    except OSError:
        failed.append(label)
        stuck.append(label)


def still_held(bindings, held, reasons=None):
    """What of a held refusal is still there: {repository: {"git"|"shared": [items]}} (empty when
    resolved).

    A shared key is resolved only when it is gone or its folder was made again (another root
    identity: the user reinstalled); a Git item only when it is back to its digest before the
    role (or gone, for an item the role added). Touching or editing never resolves (D8).
    """
    left = {}
    for name, parts in held.items():
        binding = bindings.get(name)
        if binding is None:
            continue
        root = Path(binding["worktree"]).resolve()
        git, shared = [], []
        if parts.get("git"):
            now = git_state(root, git_store.pin(binding, name))["items"]
            expected = {k: v for k, v in parts["git"].items() if k != EXACT}
            git = [label for label, digest in expected.items() if now.get(label, "absent") != digest]
            if EXACT in parts["git"]:
                git += sorted(label for label in now.keys() - expected.keys())  # anything added
        for key, identity in (parts.get("shared") or {}).items():
            folder, _, inner = key.partition("/")
            path = Path(binding.get("path") or root) / folder / inner
            try:
                folder_kind = path_kind(Path(binding.get("path") or root) / folder)
            except OSError:
                shared.append(key)
                continue
            if inner and folder_kind not in (None, "d"):
                base = Path(binding.get("path") or root) / folder
                try:
                    state = digest_of(folder_kind, os.readlink(base) if folder_kind == "l" else "")
                except OSError:
                    shared.append(key)
                    continue
                if state != (parts.get("source_states") or {}).get(folder):
                    shared.append(key)  # the folder is not the link it was: never judged through it
                    continue
            try:
                now = _root_id(path)
            except (FileNotFoundError, NotADirectoryError):
                continue  # gone
            except OSError:
                shared.append(key)  # still unreadable: kept held
                continue
            if identity is None or _same_id(identity, now):
                shared.append(key)
        stuck = []
        pending = dict(parts.get("remove") or {})
        if git:
            # No git command (the cleanup lists with git) while the Git part is still changed.
            pending, stuck = {}, list(_pending_items(parts.get("remove") or {}))
        if pending.pop("all", False):
            left_over = _clear(root, binding)  # the whole worktree part again (its list was unreadable)
            stuck += ["(무시 파일 목록)"] if left_over.get("all") else left_over.get("worktree", [])
        # A fixed order (events are stored with sorted keys): remove first, then link again.
        for kind in ("worktree", "shared", "relink"):
            for item in pending.get(kind, []):
                if kind == "relink":
                    stuck += _relink(root, item, binding, reasons)
                    continue
                if kind == "worktree":
                    base, relative = root, item
                else:
                    folder, _, relative = item.partition("/")
                    trusted = trusted_base(binding, root, folder, parts.get("source_states"))
                    if trusted is None:
                        stuck.append(item)  # the folder is not what it was: never removed through it
                        continue
                    base = trusted
                try:
                    if path_kind(base / relative) is None:
                        continue  # really gone
                    remove(base, relative)  # removed now, before anything runs
                except OSError:
                    stuck.append(item)  # unreadable or still busy: kept held
        if git or shared or stuck:
            left[name] = {k: v for k, v in (("git", git), ("shared", shared), ("remove", stuck)) if v}
    return left


def _pending_items(remove_part):
    items = [i for kind in ("worktree", "shared", "relink") for i in remove_part.get(kind, [])]
    return items + (["(무시 파일 목록)"] if remove_part.get("all") else [])


def clear_items(bindings, before):
    """The after state could not be read: remove every ignored worktree item (all made by this
    task). Never raises: returns {repository: {"worktree": [items not removed], "all": True when
    the list itself could not be read}} for the hold, so the next run cleans up first."""
    failed: dict[str, dict] = {}
    for name, binding in bindings.items():
        if name not in before["repos"]:
            continue
        left = _clear(Path(binding["worktree"]).resolve(), binding)
        if left:
            failed[name] = left
    return failed


def _our_link(root, folder, binding):
    """The dependency link DevRoster made: pointing at the checkout's own folder."""
    try:
        source = Path(binding.get("path") or root) / folder
        return is_link(root / folder) and os.path.samefile(root / folder, source)
    except (OSError, ValueError):
        return False


def _clear(root, binding):
    try:
        names = _listed_ignored(root, binding)
    except READ_ERRORS:  # a timed-out git list too
        return {"worktree": [], "all": True}
    stuck = []
    for relative in names:
        if relative in DEPENDENCY_DIRS and _our_link(root, relative, binding):
            continue
        try:
            remove(root, relative)
        except OSError:
            stuck.append(relative)
    return {"worktree": stuck, "all": False} if stuck else {}

def hold_after_failure(bindings, before):
    """The after state could not be read: every linked dependency key is held at its **current**
    root identity (a package the role made again is held too), released only when made again
    after this; cache keys are removed (POSIX) or held (Windows). Only names are listed here."""
    held = {}
    for name, binding in bindings.items():
        old = before["repos"].get(name)
        # Every repository whose dependencies were linked before (even an empty folder).
        if old is None or all(state in ("absent", "real") for state in old["links"].values()):
            continue
        keys: dict = {}
        for folder in DEPENDENCY_DIRS:
            source = Path(binding.get("path") or binding["worktree"]) / folder
            try:
                source_kind = path_kind(source)
                if source_kind is None:
                    continue
                state = digest_of(source_kind, os.readlink(source) if source_kind == "l" else "")
                if not _walkable(source, source_kind, state, old.get("source_states", {}).get(folder)):
                    keys[f"{folder}/"] = _root_id(source)  # not the folder it was: never listed through
                    continue
            except OSError:
                # Unreadable: the whole folder is held at its identity before the role (released
                # only when made again; nothing that changes times can release it).
                keys[f"{folder}/"] = old.get("source_ids", {}).get(folder)
                continue
            # Through a link that is the same as before: remove under the real folder (POSIX never
            # opens a link as the base).
            base = Path(os.path.realpath(source)) if source_kind == "l" else source
            try:
                for key, (path, cache) in _shared_keys(source).items():
                    if cache and os.name != "nt":
                        try:
                            remove(base, Path(path).relative_to(source).as_posix())
                            continue
                        except OSError:
                            pass  # held like any other key
                    keys[f"{folder}/{key}"] = _root_id(path)
            except READ_ERRORS:
                # Not even the names can be read: the whole folder is held until made again.
                try:
                    keys[f"{folder}/"] = _root_id(source)
                except OSError:
                    keys[f"{folder}/"] = old.get("source_ids", {}).get(folder)
        if keys:
            held[name] = {"shared": keys, "source_states": old.get("source_states", {})}
    return held


def encode_held(held):
    """A hold as stored in an event: ASCII JSON as hex. Event payloads are masked (a key such as
    "node_modules/js-tokens" would lose its identity) and must be UTF-8 (a file name need not
    be); hex goes through both unchanged."""
    from agent_dev.domain.content import Unmasked

    return Unmasked(json.dumps(held, ensure_ascii=True, sort_keys=True).encode("ascii").hex())


def decode_held(payload):
    return json.loads(bytes.fromhex(payload["held"]).decode("ascii")) if payload.get("held") else {}
