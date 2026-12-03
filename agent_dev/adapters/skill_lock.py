"""Project skill lock (T-113): the skills a task was approved with stay what it runs with.

Approval records, in the snapshot's ``skill_lock``, a fingerprint of every work folder's
``.ai/skills`` (and of the project's own folder). Before every AI call of a task approved since
then (the same gate as the budget pause and the daily cap) the lock checks:

- a work folder's ``.ai/skills`` changed (this task's steps or checks edited it): the task stops
  with SKILLS_CHANGED; a resume accepts exactly the folder contents it saw (U2);
- an approved skill can no longer be served (a frozen copy gone or altered and not rebuildable,
  a catalog cache altered): the task stops with SKILL_UNAVAILABLE; a resume continues without
  that skill (U3);
- the project's own ``.ai/skills`` changed after approval: only a notice (U1), the task keeps
  the approved contents.

Older snapshots carry no ``skill_lock`` and are never checked, so nothing new stops them.
"""

from __future__ import annotations

import hashlib
import json
import os
import stat
import subprocess
from pathlib import Path
from typing import Any

from agent_dev.adapters import skill_references
from agent_dev.adapters.skill_store import tree_digest
from agent_dev.domain.content import digest, redact
from agent_dev.domain.errors import DomainError, ErrorCode

SKILLS = Path(".ai") / "skills"
ABSENT = "absent"
MAX_FILES = 2000
MAX_BYTES = 20 * 1024 * 1024
CHANGED, UNAVAILABLE = "SKILLS_CHANGED", "SKILL_UNAVAILABLE"
CODES = (CHANGED, UNAVAILABLE)


def fingerprint(folder: Path) -> str | None:
    """A digest of everything under ``folder`` (names, links as their targets, file bytes),
    ``ABSENT`` when there is no folder, None when it cannot be read within the limits: such a
    state is never accepted for good (a later read may differ)."""
    folder = Path(folder)
    try:
        info = os.lstat(folder)  # tells a missing folder from one that cannot be reached
    except FileNotFoundError:
        return ABSENT
    except OSError:
        return None
    if stat.S_ISLNK(info.st_mode):
        return "link:" + os.readlink(folder)
    rows, files, total = [], 0, 0
    try:
        for current, dirs, names in os.walk(folder, followlinks=False, onerror=_raise):
            dirs.sort()
            base = Path(current)
            for name in sorted(dirs + names):
                path = base / name
                relative = path.relative_to(folder).as_posix()
                info = os.lstat(path)
                if stat.S_ISLNK(info.st_mode):
                    rows.append(["L", relative, os.readlink(path)])
                elif stat.S_ISDIR(info.st_mode):
                    rows.append(["D", relative])
                else:
                    files += 1
                    total += info.st_size
                    if files > MAX_FILES or total > MAX_BYTES:
                        return None
                    data = skill_references.regular_bytes(path, MAX_BYTES)
                    if data is None:
                        return None
                    rows.append(["F", relative, hashlib.sha256(data).hexdigest()])
    except OSError:
        return None
    # JSON rows: a name with spaces can never pass for another row (T-113 review).
    return hashlib.sha256(json.dumps(rows, ensure_ascii=False).encode("utf-8")).hexdigest()


def _raise(error):
    raise error  # an unreadable sub-folder makes the whole fingerprint unknown


def baseline(resolved: dict, project_root: Path) -> dict:
    """What approval records: every work folder's skills, and the project's own (for U1)."""
    return {
        "v": 1,
        "source": fingerprint(Path(project_root) / SKILLS),
        "worktrees": {
            name: fingerprint(Path(binding["worktree"]) / SKILLS)
            for name, binding in sorted(resolved.get("repositories", {}).items())
        },
    }


def _events(db, task_id, kind):
    return [json.loads(row["payload_json"]) for row in db.rows(
        "SELECT payload_json FROM events WHERE aggregate_id=? AND kind=? ORDER BY version", (task_id, kind))]  # fmt: skip


def accepted(db, task_id) -> tuple[dict, set]:
    """({module: work folder fingerprint a resume accepted}, {skill names continued without})."""
    folders, names = {}, set()
    for payload in _events(db, task_id, "SkillCheckAccepted"):
        folders.update(payload.get("worktrees", {}))
        names |= set(payload.get("unavailable", []))
    return folders, names


def excluded(db, resolved, task_id) -> set:
    """Skills a resume chose to continue without (U3); only for locked snapshots."""
    return accepted(db, task_id)[1] if resolved.get("skill_lock") else set()


class SkillLock:
    """The check the store runs with the budget pause (``store.skill_lock``)."""

    def __init__(self, store, project_root, cache=None):
        self.store, self.project_root = store, Path(project_root)
        self.cache = cache or skill_references.cache()
        self.masks: Any = None  # the run's per-call mask reader, set by the gate (T-113 R3)

    def check(self, task_id):
        """(code, summary) when the task must stop before its next AI call, else (False, None)."""
        try:
            resolved = self.store.snapshot(task_id)["resolved"]
        except DomainError:
            return False, None
        lock = resolved.get("skill_lock")
        if not lock:
            return False, None
        db = self.store.db
        folders, names = accepted(db, task_id)
        changed = {}
        for module, expected in lock.get("worktrees", {}).items():
            binding = resolved.get("repositories", {}).get(module) or {}
            now = fingerprint(Path(binding.get("worktree", "")) / SKILLS) if binding.get("worktree") else None
            # Unknown now (over the limits, unreadable) always stops: it can never be accepted.
            if now is None or (now != expected and folders.get(module) != now):
                changed[module] = now
        unavailable = sorted(set(self._unavailable(resolved)) - names)
        self._notice_source(task_id, lock)
        if not changed and not unavailable:
            return False, None
        summary = {"skill_check": {"worktrees": changed, "unavailable": unavailable,
                                   "files": self._files(resolved, changed)}}  # fmt: skip
        self._record(task_id, summary)
        return (CHANGED if changed else UNAVAILABLE), summary

    def granted(self, resolved, task_id, masks):
        """Folders a CLI may read, after the check has rebuilt what it can (T-113)."""
        self.masks = masks
        self.check(task_id)
        return skill_references.dirs(resolved, masks(), excluded(self.store.db, resolved, task_id))

    def accept(self, task_id, summary):
        """A resume after a skill check stop accepts only what the user saw when the task
        stopped: a folder changed again since, or one that could not be read, stops again."""
        check, seen = summary["skill_check"], self._at_stop(task_id)
        dropped = [n for n in check.get("unavailable", []) if n in seen.get("unavailable", [])]
        if dropped:  # a session that had these skills is not resumed (workflow_dag.resume_session)
            self.store.event(task_id, "SkillsDropped", {"names": dropped})
        self.store.event(task_id, "SkillCheckAccepted", {
            "worktrees": {m: fp for m, fp in check.get("worktrees", {}).items()
                          if fp is not None and seen.get("worktrees", {}).get(m) == fp},
            "unavailable": [n for n in check.get("unavailable", []) if n in seen.get("unavailable", [])],
        })  # fmt: skip

    def _at_stop(self, task_id) -> dict:
        """The SkillCheck recorded before the latest skill check stop."""
        rows = self.store.db.rows(
            "SELECT kind,payload_json FROM events WHERE aggregate_id=? AND kind IN ('SkillCheck','ExecutionBlocked') "
            "ORDER BY version", (task_id,))  # fmt: skip
        last, seen = {}, {}
        for row in rows:
            payload = json.loads(row["payload_json"])
            if row["kind"] == "SkillCheck":
                last = payload
            elif payload.get("reason") in CODES:
                seen = last
        return seen

    def _unavailable(self, resolved):
        # The mask list as it is now: a value registered mid-run is never written into a copy.
        source: Any = self.masks() if callable(self.masks) else getattr(self.store, "secrets", ())
        secrets = tuple(source or ())
        for name, item in (resolved.get("project_skills") or {}).get("items", {}).items():
            usable = not item.get("folder") or skill_references.usable(item, self.cache, secrets)
            if not usable and not self._rebuild(name, item, resolved, secrets):
                yield "project:" + name  # (source, name): a catalog skill of the same name is another skill
        for name, item in (resolved.get("approved_skills") or {}).get("items", {}).items():
            try:
                ok = (Path(item["path"]) / "SKILL.md").is_file() and tree_digest(Path(item["path"])) == item["tree_digest"]
            except (DomainError, OSError, KeyError):
                ok = False
            if not ok:
                yield "catalog:" + name

    def _rebuild(self, name, item, resolved, secrets) -> bool:
        """Freeze a missing or altered copy again from bytes that match the approval: the
        project folder first, then a work folder. Nothing is written when the body or a
        reference holds a value registered now (T-113 R3)."""
        if redact(item["text"], secrets) != item["text"]:
            return False
        sources = [self.project_root / item["path"]]
        sources += [Path(b["worktree"]) / item["path"] for b in resolved.get("repositories", {}).values() if b.get("worktree")]
        for source in sources:
            refs = [skill_references.regular_bytes(source / r["path"], skill_references.MAX_REFERENCE_BYTES)
                    for r in item.get("references", [])]  # fmt: skip
            if any(data is None or hashlib.sha256(data).hexdigest() != r["digest"]
                   for data, r in zip(refs, item.get("references", []), strict=True)):  # fmt: skip
                continue
            if any(redact(data.decode("utf-8", errors="replace"), secrets) != data.decode("utf-8", errors="replace")
                   for data in refs if data is not None):  # fmt: skip
                return False
            try:
                frozen = skill_references.freeze(self.cache, source, name, item["text"], item.get("references", []))
            except DomainError:
                continue
            if frozen["folder"] == item["folder"] and skill_references.usable(item, self.cache, secrets):
                return True
        return False

    def _files(self, resolved, changed):
        """Up to 10 changed paths per module for the reason shown to the user."""
        result = {}
        for module in changed:
            worktree = (resolved.get("repositories", {}).get(module) or {}).get("worktree")
            try:
                out = subprocess.run(
                    ["git", "status", "--porcelain", "--untracked-files=all", "--", str(SKILLS)],
                    cwd=worktree, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=10,
                    check=False, env={"PATH": os.environ.get("PATH", ""), "GIT_TERMINAL_PROMPT": "0"},
                ).stdout if worktree else ""  # fmt: skip
            except (OSError, subprocess.SubprocessError):
                out = ""
            result[module] = [line[3:] for line in out.splitlines() if line[3:]][:10]
        return result

    def _record(self, task_id, summary):
        latest = _events(self.store.db, task_id, "SkillCheck")[-1:]
        mark = digest(summary)
        if not latest or latest[0].get("digest") != mark:
            self.store.event(task_id, "SkillCheck", dict(summary["skill_check"], digest=mark))

    def _notice_source(self, task_id, lock):
        now = fingerprint(self.project_root / SKILLS)
        if now in (lock.get("source"), None):
            return
        seen = {p.get("fingerprint") for p in _events(self.store.db, task_id, "SkillSourceChanged")}
        if now not in seen:
            self.store.event(task_id, "SkillSourceChanged", {"fingerprint": now})


def granted_dirs(store, resolved, task_id, masks) -> list[str]:
    """Folders a CLI may read: after the lock rebuilt what it can, without dropped skills."""
    lock = getattr(store, "skill_lock", None)
    return lock.granted(resolved, task_id, masks) if lock else skill_references.dirs(resolved, masks())


def stop_if_needed(store, task_id, masks=None) -> None:
    """Run right before every AI call an adapter makes, repairs and reviews included: the
    budget gate only covers fresh calls, so the skill lock is checked here too (T-113 R2)."""
    lock = getattr(store, "skill_lock", None)
    if lock and masks is not None:
        lock.masks = masks  # the store gate's checks in this run use it too
    code = lock.check(task_id)[0] if lock else False
    if code:
        raise DomainError(ErrorCode.POLICY_VIOLATION, code)
