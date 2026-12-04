"""Reference files of project skills (.ai/skills/<name>/references/), T-75.

A skill loads in three levels: its description, its SKILL.md body, and reference files that
a role opens only when needed. At approval the body and the listed reference files (never
``scripts/`` or anything else) are copied from the bytes that were checked into a read-only,
content-addressed folder of the skill cache, so a role reads what was approved even when the
work folder changes or never had the files committed. CLI roles get that folder's paths; API
runners, which cannot open files, get the files' text inline within ``API_REFERENCE_BYTES``.
"""

from __future__ import annotations

import contextlib
import errno
import hashlib
import json
import os
import shutil
import stat
import sys
import time
import uuid
from pathlib import Path

from agent_dev.adapters.skill_store import cache_root, tree_digest
from agent_dev.domain.content import content_digest, redact
from agent_dev.domain.context_policy import (
    API_REFERENCE_BYTES,  # per call, UTF-8 bytes (user decision U1)
)
from agent_dev.domain.errors import DomainError, ErrorCode

try:  # cross-process locks: POSIX or Windows
    import fcntl
except ImportError:  # pragma: no cover - Windows
    fcntl = None
try:
    import msvcrt
except ImportError:  # POSIX
    msvcrt = None

REFERENCES_DIR = "references"
SUFFIXES = (".md", ".txt")
MAX_REFERENCE_BYTES = 32 * 1024
MAX_REFERENCES = 16
MAX_REFERENCE_TOTAL = 128 * 1024
MAX_DEPTH = 2  # references/a.md and references/topic/b.md
FROZEN_DIR = "project"
API_OMITTED = "크기 한도로 본문을 생략했습니다. 이 실행은 파일을 열 수 없으니 설명과 함께 온 참고 파일만으로 일합니다."
UNAVAILABLE = "승인 때 고정한 참고 파일 사본을 확인하지 못했습니다. 본문만으로 일합니다."


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def scan(folder: Path, secrets=()) -> tuple[list[dict], list[str], bool]:
    """(references, warnings, has_scripts) of one skill folder.

    A file outside the rules (type, size, count, depth, a link, not UTF-8, or text that looks
    like or contains a secret) is left out with a warning; the skill itself stays usable.
    """
    folder = Path(folder)
    has_scripts = (folder / "scripts").exists()
    base = folder / REFERENCES_DIR
    references, warnings, total = [], [], 0
    if base.is_symlink():
        return [], [f"{folder.name}: references 폴더가 링크라 참고 파일을 쓰지 않습니다."], has_scripts
    if not base.is_dir():
        return [], [], has_scripts
    for path in sorted(base.rglob("*")):
        relative = path.relative_to(folder).as_posix()
        if path.is_dir() and not path.is_symlink():
            continue
        depth = len(path.relative_to(base).parts)
        problem = None
        if path.is_symlink() or not path.is_file():
            problem = "링크이거나 일반 파일이 아님"
        elif depth > MAX_DEPTH:
            problem = "폴더가 너무 깊음(references/ 아래 2단계까지)"
        elif path.suffix.lower() not in SUFFIXES:
            problem = ".md·.txt만 씀"
        elif path.stat().st_nlink > 1:
            problem = "하드 링크임"
        elif path.stat().st_size > MAX_REFERENCE_BYTES:
            problem = "32KiB를 넘음"
        elif len(references) >= MAX_REFERENCES:
            problem = "참고 파일은 스킬당 16개까지"
        if problem is None:
            data = path.read_bytes()
            try:
                text = data.decode("utf-8")
            except UnicodeDecodeError:
                text, problem = "", "UTF-8이 아님"
            if problem is None and redact(text, secrets) != text:
                problem = "비밀값으로 보이는 내용이 있음"
            if problem is None and total + len(data) > MAX_REFERENCE_TOTAL:
                problem = "참고 파일 합계가 128KiB를 넘음"
            if problem is None:
                total += len(data)
                references.append({"path": relative, "bytes": len(data), "digest": _sha(data)})
        if problem:
            warnings.append(f"{folder.name}/{relative}: {problem} — 참고 파일에서 뺐습니다.")
    return references, warnings, has_scripts


def _manifest_digest(skill_text: str, references) -> str:
    rows = [["SKILL.md", _sha(skill_text.encode("utf-8"))]] + [[r["path"], r["digest"]] for r in references]
    return _sha(json.dumps(rows, ensure_ascii=False, separators=(",", ":")).encode("utf-8"))


def _regular_bytes(path: Path, limit: int) -> bytes | None:
    """A regular, unlinked file's bytes up to ``limit``, never following a link or blocking on
    a FIFO; None for anything else (a device, FIFO, link, hard link or oversized file)."""
    flags = os.O_RDONLY | getattr(os, "O_BINARY", 0) | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
    try:
        handle = os.open(path, flags)
    except OSError:
        return None
    try:
        info = os.fstat(handle)
        if not stat.S_ISREG(info.st_mode) or info.st_nlink > 1 or info.st_size > limit:
            return None
        chunks, size = [], 0
        while size <= limit:
            chunk = os.read(handle, limit + 1 - size)
            if not chunk:
                break
            chunks.append(chunk)
            size += len(chunk)
        return b"".join(chunks)
    finally:
        os.close(handle)


def regular_bytes(path: Path, limit: int) -> bytes | None:
    """Public form of the safe read, for the skill lock (T-113)."""
    return _regular_bytes(path, limit)


def _writable_retry(function, path, _error):
    """rmtree's retry for a read-only file (Windows), never for a hard link (another file)."""
    info = os.lstat(path)
    if stat.S_ISREG(info.st_mode) and info.st_nlink == 1:
        os.chmod(path, stat.S_IWRITE)
        function(path)


def _remove_tree(path: Path) -> None:
    if sys.version_info >= (3, 12):
        shutil.rmtree(path, onexc=_writable_retry)
    else:
        shutil.rmtree(path, onerror=_writable_retry)  # Python 3.11


def _read_reference(path: Path) -> bytes:
    """One reference file, read without following a link and never past the size limit."""
    # O_BINARY: Windows would otherwise turn CRLF into LF and the digest would never match.
    flags = os.O_RDONLY | getattr(os, "O_BINARY", 0) | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
    try:
        handle = os.open(path, flags)
    except FileNotFoundError:
        raise DomainError(ErrorCode.POLICY_VIOLATION, "스킬 참고 파일이 승인 중에 없어졌습니다. 다시 승인하세요.") from None
    except OSError:
        raise DomainError(ErrorCode.POLICY_VIOLATION, "스킬 참고 파일이 승인 중에 링크로 바뀌었습니다. 다시 승인하세요.") from None
    try:
        info = os.fstat(handle)
        if not stat.S_ISREG(info.st_mode) or info.st_size > MAX_REFERENCE_BYTES:
            raise DomainError(ErrorCode.POLICY_VIOLATION, "스킬 참고 파일이 승인 중에 바뀌었습니다. 다시 승인하세요.")
        return os.read(handle, MAX_REFERENCE_BYTES + 1)
    finally:
        os.close(handle)


def _lock_down(folder: Path) -> None:
    for item in sorted(folder.rglob("*"), reverse=True):
        if not item.is_symlink():  # never a link's target (verified() refuses links anyway)
            item.chmod(0o555 if item.is_dir() else 0o444)
    folder.chmod(0o555)


def _discard(folder: Path) -> None:
    """Move a damaged copy aside and delete it, so a new approval can write a good one."""
    if not folder.exists() and not folder.is_symlink():
        return
    aside = folder.with_name(f".broken-{uuid.uuid4().hex}")
    folder.rename(aside)
    if not aside.is_symlink():
        # Folders only: a file may be a hard link to something outside the cache.
        for item in [aside, *aside.rglob("*")]:
            if item.is_dir() and not item.is_symlink():
                item.chmod(0o700)
    if aside.is_dir() and not aside.is_symlink():
        _remove_tree(aside)
    else:
        try:
            aside.unlink()  # a file or link where the copy should be
        except PermissionError:
            _writable_retry(os.unlink, aside, None)


def freeze(cache: Path, source: Path, name: str, skill_text: str, references) -> dict:
    """Copy the checked body and listed reference files into ``cache/project/<digest>/<name>``.

    The body is written from the text approval read; each reference is read once more and must
    match the digest scan() recorded (a file changed, removed or swapped for a link in between
    fails the approval instead of freezing other bytes). Written to a staging folder, then
    renamed; a damaged copy already there is replaced, a good one reused (read-only).
    """
    digest = _manifest_digest(skill_text, references)
    base = Path(cache).resolve() / FROZEN_DIR
    final = base / digest / name
    outside = DomainError(ErrorCode.POLICY_VIOLATION, "스킬 사본 폴더가 캐시 밖을 가리킵니다. 관리 폴더의 skills/project를 확인하세요.")
    try:
        base.mkdir(parents=True, exist_ok=True)
        if base.is_symlink() or base.resolve() != base:
            raise outside  # checked before anything is created under it (T-113)
        (base / digest).mkdir(exist_ok=True)
        if not (base / digest).resolve().is_relative_to(base):
            raise outside
        with _locked(base / f".lock-{digest}"):  # approvals and rebuilds in other processes (T-113)
            return _freeze_locked(base, digest, final, source, name, skill_text, references)
    except OSError as exc:
        raise _copy_failed(exc) from None



def _copy_failed(exc: OSError) -> DomainError:
    """Why a skill copy could not be made, in Korean; a path too long for the system gets its own
    advice (a deep DEVROSTER_HOME), never the system's English message (T-117)."""
    path = str(exc.filename or "")
    if exc.errno == errno.ENAMETOOLONG or getattr(exc, "winerror", None) == 206:
        return DomainError(ErrorCode.POLICY_VIOLATION, f"관리 폴더 경로가 너무 길어({len(path)}자) 스킬 사본을 만들지 못했습니다. "
                           "DEVROSTER_HOME을 짧은 경로로 옮긴 뒤 다시 승인하세요.")  # fmt: skip
    if getattr(exc, "winerror", None) == 3 and len(path) >= 240:  # "path not found": too long, or really missing
        return DomainError(ErrorCode.POLICY_VIOLATION, f"스킬 사본 경로를 찾지 못했습니다({len(path)}자). 경로가 너무 길거나 "
                           "관리 폴더의 일부가 없어졌을 수 있습니다. DEVROSTER_HOME 위치를 확인한 뒤 다시 승인하세요.")  # fmt: skip
    return DomainError(ErrorCode.POLICY_VIOLATION, f"스킬 사본을 만들지 못했습니다({exc.strerror or exc}). 관리 폴더의 skills/project를 확인한 뒤 다시 승인하세요.")

@contextlib.contextmanager
def _locked(path: Path, wait: float = 30.0):
    """An exclusive lock on ``path`` across processes, waiting at most ``wait`` seconds."""
    handle = os.open(path, os.O_RDWR | os.O_CREAT, 0o600)
    deadline = time.monotonic() + wait
    try:
        while True:
            try:
                if msvcrt is not None:  # platform names read by getattr: one source for every OS
                    getattr(msvcrt, "locking")(handle, getattr(msvcrt, "LK_NBLCK"), 1)  # noqa: B009
                elif fcntl is not None:
                    getattr(fcntl, "flock")(handle, getattr(fcntl, "LOCK_EX") | getattr(fcntl, "LOCK_NB"))  # noqa: B009
                break
            except OSError:
                if time.monotonic() > deadline:
                    raise
                time.sleep(0.05)
        yield
    finally:
        os.close(handle)  # closing releases the lock


def _freeze_locked(base, digest, final, source, name, skill_text, references) -> dict:
    try:
        if verified(final, skill_text, references):
            _lock_down(final)  # a copy left writable by an interrupted approval
            if verified(final, skill_text, references):
                return {"folder": str(final), "frozen_digest": digest}
        staging = base / f".staging-{uuid.uuid4().hex}" / name
        staging.mkdir(parents=True)
        try:
            (staging / "SKILL.md").write_bytes(skill_text.encode("utf-8"))
            for item in references:
                path = Path(source) / item["path"]
                if any(p.is_symlink() for p in [path, *path.parents][: len(Path(item["path"]).parts) + 1]):
                    raise DomainError(ErrorCode.POLICY_VIOLATION, "스킬 참고 파일이 승인 중에 링크로 바뀌었습니다. 다시 승인하세요.")
                data = _read_reference(path)
                if _sha(data) != item["digest"]:
                    raise DomainError(ErrorCode.POLICY_VIOLATION, "스킬 참고 파일이 승인 중에 바뀌었습니다. 다시 승인하세요.")
                target = staging / item["path"]
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_bytes(data)
            try:
                staging.rename(final)  # a folder: fails, never merges, when one is already there
            except OSError:
                if not verified(final, skill_text, references):
                    _discard(final)  # damaged (or half-written): replace it
                    staging.rename(final)
            _lock_down(final)
        finally:
            shutil.rmtree(staging.parent, ignore_errors=True)
    except OSError as exc:
        raise _copy_failed(exc) from None
    if not verified(final, skill_text, references):
        raise DomainError(ErrorCode.POLICY_VIOLATION, "스킬 참고 파일 사본을 확인하지 못했습니다. 다시 승인하세요.")
    return {"folder": str(final), "frozen_digest": digest}


def verified(folder, skill_text: str, references) -> bool:
    """True when ``folder`` holds exactly the approved body and reference files."""
    folder = Path(folder)
    try:
        if folder.is_symlink() or not (folder / "SKILL.md").is_file():
            return False
        expected = {"SKILL.md": _sha(skill_text.encode("utf-8"))} | {r["path"]: r["digest"] for r in references}
        found = {}
        for path in folder.rglob("*"):
            if path.is_symlink():
                return False
            if path.is_dir():
                continue
            data = _regular_bytes(path, MAX_REFERENCE_BYTES + 64 * 1024)
            if data is None:
                return False  # a FIFO, device, hard link or oversized file was put in the copy
            found[path.relative_to(folder).as_posix()] = content_digest(data)
        return found == expected
    except OSError:
        return False


def usable(item: dict, cache: Path, secrets=()) -> bool:
    """A frozen copy that is inside the skill cache, unchanged, and free of the secrets known now."""
    folder = item.get("folder")
    if not folder or not Path(folder).resolve().is_relative_to(Path(cache).resolve()):
        return False
    if not verified(folder, item["text"], item.get("references", [])):
        return False
    if redact(item["text"], secrets) != item["text"]:
        return False  # the frozen SKILL.md holds a value registered after approval
    for reference in item.get("references", []):
        data = _regular_bytes(Path(folder) / reference["path"], MAX_REFERENCE_BYTES)
        if data is None:
            return False
        text = data.decode("utf-8", errors="replace")
        if redact(text, secrets) != text:
            return False  # a value registered after approval: the folder is not handed out
    return True


def _inline(entries, cache, budget):
    used = 0
    seen = set()
    for entry in sorted(entries, key=lambda e: e.get("name", "")):
        folder, refs = entry.pop("folder", None), entry.get("references") or []
        if not refs:
            continue
        included, skipped = [], []
        root = Path(folder) if folder else Path()
        ok = bool(folder) and root.resolve().is_relative_to(Path(cache).resolve())
        for ref in sorted(refs, key=lambda r: r["path"]):
            if ref["digest"] in seen:
                entry.setdefault("references_sent_above", []).append(ref["path"])  # same file, sent once
                continue
            data = None
            target = (root / ref["path"]).resolve() if ok else None
            if ok and target is not None and target.is_relative_to(root.resolve()):
                data = _regular_bytes(target, MAX_REFERENCE_BYTES)
                if data is not None and _sha(data) != ref["digest"]:
                    data = None
            if data is None or used + len(data) > budget:
                skipped.append(ref["path"])
                continue
            used += len(data)
            seen.add(ref["digest"])
            included.append({"path": ref["path"], "text": data.decode("utf-8")})
        if included:
            entry["reference_texts"] = included
        if skipped:
            entry["references_not_included"] = skipped
    return used


def inline_for_api(context: str, cache: Path, budget: int = API_REFERENCE_BYTES) -> str:
    """The context with project skills' reference files inline, for runners that cannot open
    files. Returned unchanged (the same object) when no skill lists reference files, so older
    snapshots send exactly what they always did."""
    if '"folder"' not in context:
        return context
    try:
        value = json.loads(context)
    except (TypeError, ValueError):
        return context
    if not isinstance(value, dict):
        return context
    groups = []
    skills = value.get("project_skills")
    if isinstance(skills, list):
        groups.append(skills)
    elif isinstance(skills, dict):
        groups.append(list(skills.values()))
    for node in value.get("nodes", []) if isinstance(value.get("nodes"), list) else []:
        if isinstance(node, dict) and isinstance(node.get("project_skills"), list):
            groups.append(node["project_skills"])
    entries = [e for group in groups for e in group if isinstance(e, dict) and e.get("folder")]
    if not entries:
        return context
    _inline(entries, cache, budget)
    for entry in entries:
        entry.pop("folder", None)  # a local path means nothing to an API model
        if "instructions_omitted" in entry:
            entry["instructions_omitted"] = API_OMITTED
    return json.dumps(value, ensure_ascii=False)


def cache() -> Path:
    """Where approval freezes project skills: the verified skill cache (shared, content-addressed)."""
    return cache_root()


def _catalog_ok(item) -> bool:
    try:
        return (Path(item["path"]) / "SKILL.md").is_file() and tree_digest(Path(item["path"])) == item["tree_digest"]
    except (DomainError, OSError, KeyError):
        return False


def dirs(resolved: dict, secrets=(), excluded=()) -> list[str]:
    """Folders a CLI role may read: approved catalog skills, and (since T-75) the frozen copies
    of project skills that still check out. The runner refuses any of them outside the cache."""
    # A catalog cache that no longer matches its approved digest is not granted (T-113).
    paths = [item["path"] for name, item in resolved.get("approved_skills", {}).get("items", {}).items()
             if "catalog:" + name not in excluded and _catalog_ok(item)]  # fmt: skip
    if resolved.get("skill_loading"):
        root = cache()
        paths += [
            item["folder"]
            for name, item in (resolved.get("project_skills") or {}).get("items", {}).items()
            if "project:" + name not in excluded and usable(item, root, secrets)
        ]
    return paths


def holds_masked(folder, masks) -> bool:
    """True when any file of a frozen copy holds one of ``masks`` or cannot be read safely."""
    root = Path(folder)
    try:
        for path in root.rglob("*"):
            if path.is_dir() and not path.is_symlink():
                continue
            data = _regular_bytes(path, MAX_REFERENCE_BYTES + 64 * 1024)
            text = "" if data is None else data.decode("utf-8", errors="replace")
            if data is None or redact(text, masks) != text:
                return True
    except OSError:
        return True
    return False


def recheck(context: str, masks, withdrawn=()) -> tuple[str, set[str]]:
    """Check frozen copies listed in a prompt again with this call's mask list (T-75).

    A value registered while a run goes on is masked in the next prompt, but a role reading a
    copy's file would get it plain. Copies holding such a value lose their ``folder`` and
    reference list here, and their folders are returned so the runner stops granting them.
    Returns the same string when nothing changes (older snapshots list no folders)."""
    withdrawn = set(withdrawn)
    if '"folder"' not in context or not (masks or withdrawn):
        return context, set()
    try:
        value = json.loads(context)
    except (TypeError, ValueError):
        return context, set()
    if not isinstance(value, dict):
        return context, set()
    groups = [value.get("project_skills")]
    nodes = value.get("nodes")
    groups += [n.get("project_skills") for n in (nodes if isinstance(nodes, list) else []) if isinstance(n, dict)]
    bad: set[str] = set()
    for group in groups:
        entries: list = list(group.values()) if isinstance(group, dict) else list(group) if isinstance(group, list) else []
        for entry in entries:
            folder = entry.get("folder") if isinstance(entry, dict) else None
            if not folder:
                continue
            if folder in withdrawn:
                bad.add(folder)
            files = [] if folder in bad else [Path(folder) / "SKILL.md"] + [Path(folder) / r["path"] for r in entry.get("references") or []]
            for path in files:
                data = _regular_bytes(path, MAX_REFERENCE_BYTES + 64 * 1024)
                text = "" if data is None else data.decode("utf-8", errors="replace")
                if data is None or redact(text, masks) != text:
                    bad.add(folder)
                    break
            if folder in bad:
                entry.pop("folder", None)
                entry.pop("references", None)
                entry["references_unavailable"] = UNAVAILABLE
    if not bad:
        return context, set()
    return json.dumps(value, ensure_ascii=False), bad


def copies(resolved: dict) -> list[str]:
    """Every frozen copy an approved task may ever have handed out, usable now or not: a later
    call checks them all, so a copy withdrawn from the grant list stays under watch (T-75)."""
    if not resolved.get("skill_loading"):
        return []
    return [item["folder"] for item in (resolved.get("project_skills") or {}).get("items", {}).values() if item.get("folder")]
