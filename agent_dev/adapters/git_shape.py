"""No link inside a source repository's shared Git folder before DevRoster's git writes there (T-160).

An actor without an isolation (a project's hook, another tool, the person) or an old Android
``repo`` layout can make an entry of the shared Git folder (common_dir) a symbolic link or a
Windows junction. Git follows it: a ``worktrees`` link makes ``worktree add`` put the admin folder
in another repository and ``worktree remove`` delete that repository's working folder, a
``refs/heads`` or ``objects`` link moves that repository's branches and objects, a ``config`` link
writes its settings (measured, macOS Git 2.50.1). So every place DevRoster's git writes the shared
folder checks it first, under the repository lock, and refuses a link; trusting the Git settings
(git_trust) does not lift it.

Judged by walking down from the real Git folder with lstat, never by comparing text: a
case-insensitive file system and Unicode forms (NFD on macOS) would make text tell two names of one
folder apart. Only entries DevRoster's git writes are looked at; ``hooks``, ``info`` and ``lfs``
are not (operations.md). ``refs`` and ``logs/refs`` are walked whole: the ref a write lands on
follows a remote's fetch mapping or a symbolic ref, both inside them. Files git writes in place (a
reflog, COMMIT_EDITMSG) are refused as hard links too: the other name would change with them.
Files git replaces by rename (config, packed-refs, index) leave a hard link's other name as it was.

An alarm, not a boundary: between the check and git a few milliseconds pass, a bind mount on the
same file system is not seen, and git the person runs still follows the link.
"""

from __future__ import annotations

import os
import stat
from pathlib import Path

from agent_dev.adapters import safe_write
from agent_dev.adapters.dependency_links import git_common, named_git_dir, same_folder
from agent_dev.domain.errors import DomainError, ErrorCode
from agent_dev.domain.role_policy import listed

# Top-level entries DevRoster's git writes (worktree add, commit, push -u, update-ref, branch -D,
# fast-import, write-tree; useRelativePaths writes config, measured).
SHARED = ("config", "packed-refs", "refs", "logs", "objects", "worktrees", "reftable")
# Folders below them a write goes through; ``objects`` and ``reftable`` are listed one level down,
# ``refs`` and ``logs/refs`` walked whole.
BELOW = ("logs/refs", "objects/pack")
LISTED = ("objects", "reftable", "worktrees")
WALKED = ("refs", "logs/refs")
WALK_LIMIT = 100_000
# In each admin folder: the way to its own refs and reflogs (walked as WALKED).
ADMIN = ("refs", "logs", "logs/refs")
UNREAD = "확인하지 못함"
# A checkout's own Git folder entries a fast-forward merge writes (reftable keeps HEAD there).
CHECKOUT_FILES = (
    "index",
    "HEAD",
    "ORIG_HEAD",
    "COMMIT_EDITMSG",
    "logs",
    "logs/HEAD",
    "refs",
    "reftable",
)

LINKED = (
    "원본 저장소 Git 폴더의 {items}이(가) 링크(Windows 정션 포함)여서 Git을 실행하지 않았습니다"
    "({name}: {common}). 그대로 쓰면 링크가 가리키는 다른 저장소의 브랜치·개체·설정을 바꿀 수 있습니다. "
    "그 항목을 실제 폴더·파일로 되돌린 뒤 다시 실행하세요. 다른 저장소의 개체를 함께 쓰려면 링크 대신 "
    "objects/info/alternates를 쓰세요."
)
TOO_MANY = (
    "원본 저장소 Git 폴더의 refs·logs/refs 항목이 {limit}개를 넘어 링크가 없는지 확인하지 못해 Git을 "
    "실행하지 않았습니다({name}: {common}). 그 저장소에서 git pack-refs --all을 실행하고 오래된 "
    "reflog를 정리(git reflog expire)한 뒤 다시 실행하세요."
)
CHECKOUT = (
    "{branch} 브랜치를 체크아웃한 폴더({checkout})의 Git 폴더가 원본 저장소의 것이 아니거나 그 안의 "
    "{items}이(가) 링크여서 병합하지 않았습니다. 그 폴더에서 git rev-parse --git-common-dir로 확인하고 "
    "링크를 실제 파일로 되돌린 뒤 다시 완료하세요."
)
MOVED = (
    "{name}의 Git 폴더가 기록한 원본 저장소 Git 폴더({common})가 아니어서(지금: {current}) Git을 "
    "실행하지 않았습니다. .git을 되돌리거나 작업을 다시 승인해 주세요."
)


class TooMany(Exception):
    """More entries under refs and logs/refs than are walked."""


def shared_file(path) -> bool:
    """A regular file with another name (a hard link): a write in place changes that one too."""
    try:
        info = os.lstat(path)
    except OSError:
        return False
    return stat.S_ISREG(info.st_mode) and info.st_nlink > 1


def _listed(base, folder):
    """Entries right under ``folder`` that are links; a folder that cannot be listed is named too:
    git may still reach a path under it it knows."""
    if safe_write.is_link(base / folder) or not (base / folder).is_dir():
        return []
    try:
        with os.scandir(base / folder) as entries:
            return [f"{folder}/{entry.name}" for entry in entries if safe_write.is_link(entry.path)]
    except OSError:
        return [f"{UNREAD} {folder}"]


def _walked(base, folder, seen):
    """Links anywhere under ``folder`` (never gone through), and hard-linked reflogs under
    ``logs/refs``. ``seen`` counts entries across folders; past WALK_LIMIT raises TooMany."""
    found, stack = [], [folder]
    while stack:
        current = stack.pop()
        path = base / current
        if safe_write.is_link(path) or not path.is_dir():
            continue  # the folder itself was judged by its parent (or by SHARED/BELOW)
        try:
            with os.scandir(path) as entries:
                items = list(entries)
        except OSError:
            found.append(f"{UNREAD} {current}")  # git may still reach a ref under it it knows
            continue
        seen[0] += len(items)
        if seen[0] > WALK_LIMIT:
            raise TooMany
        for entry in items:
            relative = f"{current}/{entry.name}"
            if safe_write.is_link(entry.path):
                found.append(relative)
            elif entry.is_dir(follow_symlinks=False):
                stack.append(relative)
            elif folder.endswith("logs/refs") and shared_file(entry.path):
                found.append(f"하드 링크 {relative}")
    return found


def odd(common) -> list[str]:
    """The entries of ``common`` DevRoster's git writes that are links or junctions (and hard-linked
    reflogs), as POSIX paths from it, sorted; empty for a plain Git folder. Raises TooMany."""
    base = Path(os.path.realpath(common))
    found = {way for name in (*SHARED, *BELOW) if (way := safe_write.link_on_way(base, name))}
    for folder in LISTED:
        found.update(_listed(base, folder))
    seen = [0]
    for folder in WALKED:
        found.update(_walked(base, folder, seen))
    # A worktree's own refs (refs/worktree, refs/bisect, refs/rewritten) and their reflogs live in
    # its admin folder: a remote's fetch mapping may name them.
    for admin in _admins(base):
        found.update(
            way for name in ADMIN if (way := safe_write.link_on_way(base, f"{admin}/{name}"))
        )
        for folder in WALKED:
            found.update(_walked(base, f"{admin}/{folder}", seen))
    return sorted(found)


def _admins(base):
    """The admin folders under ``worktrees`` (as paths from ``base``), links left out: SHARED names
    a ``worktrees`` link and LISTED one inside it."""
    folder = base / "worktrees"
    if safe_write.is_link(folder) or not folder.is_dir():
        return []
    try:
        with os.scandir(folder) as entries:
            return [
                f"worktrees/{e.name}"
                for e in entries
                if not safe_write.is_link(e.path) and e.is_dir(follow_symlinks=False)
            ]
    except OSError:
        return []  # listed by _listed already


def require(common, *, name="", root=None) -> None:
    """Refuse (DomainError) a link among the entries of ``common`` DevRoster's git writes, or a
    hard-linked reflog; with ``root``, also a repository whose Git folder is no longer ``common``
    (a copy put in its place)."""
    label = name or Path(root or common).name
    if root is not None:
        current = git_common(root)
        if current is None or not same_folder(current[0], Path(common)):
            raise DomainError(ErrorCode.POLICY_VIOLATION, MOVED.format(
                name=label, common=str(common), current=str(current[0]) if current else "-",
            ))  # fmt: skip
    try:
        problems = odd(common)
    except TooMany:
        raise DomainError(ErrorCode.POLICY_VIOLATION, TOO_MANY.format(
            limit=WALK_LIMIT, name=label, common=str(common),
        )) from None  # fmt: skip
    if problems:
        raise DomainError(ErrorCode.POLICY_VIOLATION, LINKED.format(
            items=listed(problems), name=label, common=str(common),
        ))  # fmt: skip


def require_bindings(bindings) -> None:
    """``require`` once per shared Git folder the task's bindings name."""
    seen: list[Path] = []
    for name, binding in bindings.items():
        common = binding.get("common_dir")
        if not common or any(same_folder(Path(common), other) for other in seen):
            continue
        seen.append(Path(common))
        require(common, name=name)


def checkout(path, common, branch="") -> Path:
    """``path``, the folder that has ``branch`` checked out, when its Git folder is ``common``'s
    and the entries a fast-forward merge writes there are no links (nor a hard-linked reflog);
    refuse (DomainError) otherwise."""
    problems = []
    current = git_common(path)
    git_dir = named_git_dir(Path(path))
    if current is None or not same_folder(current[0], Path(common)) or git_dir is None:
        problems.append(".git")
    else:
        problems += [name for name in CHECKOUT_FILES if safe_write.link_on_way(git_dir, name)]
        problems += [
            f"하드 링크 {name}"
            for name in ("logs/HEAD", "COMMIT_EDITMSG")
            if shared_file(git_dir / name)
        ]
        try:
            seen = [0]
            problems += [way for folder in WALKED for way in _walked(git_dir, folder, seen)]
        except TooMany:
            problems.append(f"{UNREAD} refs")
    if problems:
        raise DomainError(ErrorCode.POLICY_VIOLATION, CHECKOUT.format(
            branch=branch, checkout=str(path), items=listed(sorted(set(problems))),
        ))  # fmt: skip
    return Path(path)
