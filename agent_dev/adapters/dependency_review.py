"""Dependency-change warnings for a task (T-171): the review screen list and the publish note.

Reads each changed dependency file of the task's registered modules on both sides (the base
commit through ``cat-file blob``, the work tree as a regular file reached without links),
within the review read limits, and compares them with ``domain.dependency_changes``. Display
only: nothing here blocks a review, a decision or a publish. What is shown is masked whole
first (account details in URLs, token shapes, registered secrets, parts of multi-line
secrets, key-like chunks) and cut only after that.
"""

from __future__ import annotations

import logging
import re
import sqlite3
from pathlib import PurePosixPath

from agent_dev.adapters import development_review as review
from agent_dev.adapters import failure_log
from agent_dev.adapters.source_explorer import forbidden
from agent_dev.domain import dependency_changes as deps
from agent_dev.domain.errors import DomainError
from agent_dev.domain.sensitive_paths import secret_name

MAX_FILES = 100
MAX_FILE_BYTES = review.MAX_FILE_BYTES  # per side
MAX_TOTAL_BYTES = review.MAX_TOTAL_BYTES
SHOWN = 200
INVISIBLE_MARK = " (보이지 않는 문자 있음)"
HIDDEN_CHANGE = " (가려진 부분이 바뀜)"
_KEY_CHUNK = re.compile(r"[A-Za-z0-9+/]{40,}")  # the review's key-like chunk (development_review)
_INVISIBLE = re.compile(r"[\u200b-\u200f\u202a-\u202e\u2066-\u2069\ufeff]")  # bidi/zero-width marks
_logger = logging.getLogger(__name__)


def _text(raw: bytes | None) -> str | None:
    if raw is None:
        return None
    try:
        return raw.decode("utf-8")
    except UnicodeDecodeError:
        return None


def _read(found, change, old_kind, new_kind, budget, secrets):
    """Both sides of one dependency file, each up to MAX_FILE_BYTES and together within ``budget``;
    returns the bytes used. A side that is too big, not UTF-8, gone or failing in git stays None
    and the domain reports it unreadable."""
    used = 0
    readable = set(deps.KIND_LABELS) - deps.NAME_ONLY
    try:
        limit = min(MAX_FILE_BYTES, budget)
        if change.status != "A" and old_kind in readable and limit > 0:
            raw = review.base_blob(found.root, found.base, found.old_path or found.path, limit, found.pin)
            used += limit if raw is None else len(raw)  # a cut read still read up to the limit
            change.old_text = _text(raw)
        limit = min(MAX_FILE_BYTES, budget - used)
        if change.status != "D" and new_kind in readable and limit > 0:
            raw = review.work_file(found.root, found.path, limit)
            used += limit if raw is None else len(raw)
            change.new_text = _text(raw)
    except DomainError as error:  # a git error for this file (a gitlink in its place, ...) is this file's only
        failure_log.log(_logger, logging.WARNING, "dependency file read failed", error, secrets)
    return max(used, 1)


def collect(context, modules=None):
    """(changes, unchecked) for the domain: every changed dependency file of ``modules`` (all by default)."""
    changes, unchecked, budget, excluded = [], 0, MAX_TOTAL_BYTES, {}
    for found in review.final_files(context, modules, private=True):
        if found is None:
            unchecked += 1  # the name list was cut (files after it were never seen) or a name was not readable
            continue
        old_kind, new_kind = deps.kind_of(found.old_path or found.path), deps.kind_of(found.path)
        if old_kind is None and new_kind is None:
            continue
        status = "A" if found.status == "U" else found.status
        change = deps.FileChange(found.module, found.path, status, found.old_path)
        new_parts = PurePosixPath(found.path).parts
        old_parts = PurePosixPath(found.old_path).parts if found.old_path else ()
        moved_out = any(map(forbidden, old_parts)) and not any(map(forbidden, new_parts))
        if moved_out:  # out of secrets/ or build/: the old side is never read; the new one is a new file
            old_kind, change = None, deps.FileChange(found.module, found.path, "A")  # (work_file never follows a link)
        elif any(map(secret_name, (*new_parts, *old_parts))):
            change.skipped = "private"  # a secret name (secrets/, .env*, .npmrc): installers read it, we never do
        elif hidden := next((name for name in (new_parts, old_parts) if any(map(forbidden, name))), None):
            folder = "/".join(hidden[: next(i for i, part in enumerate(hidden) if forbidden(part)) + 1])
            excluded[found.module, folder] = excluded.get((found.module, folder), 0) + 1
            continue  # node_modules/, build/ ...: one item per folder, never read
        elif found.linked or found.status == "T" and (found.root / found.path).is_symlink():
            change.skipped = "link"  # a dependency file behind a link: installers follow it, we never read it
        if not change.skipped and {old_kind, new_kind} - {None} - deps.NAME_ONLY:
            if len(changes) >= MAX_FILES or budget <= 0:
                unchecked += 1
                continue
            budget -= _read(found, change, old_kind, new_kind, budget, context.secrets)
        changes.append(change)
    for (module, folder), count in sorted(excluded.items()):
        changes.append(deps.FileChange(module, f"{folder}/ (선언 파일 {count}개)", "M", skipped="excluded"))
    return changes, unchecked


def _fragments(context):
    return {
        part.strip() for secret in context.secrets if secret and "\n" in secret for part in secret.splitlines() if part.strip()
    }


def _shown(context, fragments, text, cut=True):
    if not isinstance(text, str):
        return text
    clean = _INVISIBLE.sub("", text)  # first, so a mark inside a secret cannot split it
    if any(fragment in clean for fragment in fragments):
        return "****"
    clean = _KEY_CHUNK.sub("****", context.public(deps.hide_credentials(clean)))
    clean = clean if len(clean) <= SHOWN or not cut else clean[: SHOWN - 1] + "…"
    return clean + INVISIBLE_MARK if _INVISIBLE.search(text) else clean  # so "lo<RLO>dash" never reads as lodash


def dependency_signals(context, modules=None):
    """Dependency-change warnings over the final state of every module (display only, no gate)."""
    changes, unchecked = collect(context, modules)
    result = deps.signals(changes, unchecked)
    fragments = _fragments(context)
    for item in result["items"]:
        for key in ("path", "old_path"):
            if isinstance(item.get(key), str):
                item[key] = _shown(context, fragments, item[key])
        for entry in item["changed"]:  # a change inside what is masked (a token, a commit id) still shows
            hidden = _shown(context, fragments, entry["old"], cut=False) == _shown(context, fragments, entry["new"], cut=False)
            entry["hidden"] = hidden
        for entry in (*item["added"], *item["removed"], *item["changed"]):
            for key in ("name", "spec", "old", "new"):
                if key in entry:
                    entry[key] = _shown(context, fragments, entry[key])
            if entry.pop("hidden", False):
                entry["new"] += HIDDEN_CHANGE
    return result


NOTE_PARTIAL = "바뀐 파일이 많아 의존성 선언 파일을 모두 확인하지는 못했습니다. 변경 검토 화면의 '의존성 변경'에서 확인하세요."
NOTE_FAILED = "의존성 선언 파일 변경을 확인하지 못했습니다. 변경 검토 화면의 '의존성 변경'에서 확인하세요."


def publish_note(database, task_id, repository, secrets=()):
    """One line for the publish preview: what changed in this repository's dependency files.
    Counts only (no names), so nothing here needs masking beyond the counts."""
    try:
        context = review.ReviewContext(database, task_id, secrets)
    except DomainError:  # no such task or no snapshot yet: nothing to publish from here either
        return ""
    if repository not in context.bindings:
        return ""
    try:
        result = deps.signals(*collect(context, [repository]))
    except (DomainError, OSError, ValueError, KeyError, RecursionError, sqlite3.Error) as error:
        failure_log.log(_logger, logging.WARNING, "dependency publish note failed", error, secrets)
        return NOTE_FAILED
    items = result["items"]
    if not items:
        return "" if result["complete"] else NOTE_PARTIAL
    added = sum(item["counts"]["added"] for item in items)
    changed = sum(item["counts"]["changed"] for item in items)
    removed = sum(item["counts"]["removed"] for item in items)
    parts = [f"새 의존성 {added}개", f"버전 변경 {changed}개", f"제거 {removed}개"]
    if not result["complete"]:
        parts.append("일부 파일은 읽지 못함")
    unfound = sum(1 for item in items if item.get("script_only"))
    if unfound:  # Gradle read approximately: a change was made, nothing was recognised
        parts.append(f"근사로 읽어 변화를 찾지 못한 Gradle 파일 {unfound}개")
    head = "주의" if result["warnings"] or not result["complete"] or unfound else "참고"
    return (
        f"{head}: 의존성 선언 파일 {len(items)}개가 바뀌었습니다({', '.join(parts)}). 변경 검토 화면의 '의존성 변경'에서"
        " 확인하고, 프로젝트 검증 명령이 바뀐 도구·버전을 실제로 쓰는지도 확인하세요."
    )
