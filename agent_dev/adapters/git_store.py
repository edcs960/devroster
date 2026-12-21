"""A task worktree's own Git folders and the repositories nested in it (T-160 PR-3a, PR-3c).

An isolated role writes its whole worktree, ``.git`` file included, and may make a repository of
its own inside it; a preview or check may still be running after DevRoster's checks. DevRoster
then runs git there outside every isolation:

- a ``.git`` file pointing elsewhere (another repository's Git folder, a fake admin folder whose
  ``commondir`` names the real one, a sibling task's) would make the baseline's fast-import, the
  role's snapshot and the publish follow it: every git DevRoster runs there gets the worktree's
  ``Pin`` instead (its admin folder found in the common folder, which no isolated role writes),
  and ``own_worktree`` still refuses a replaced file, which a person's git would follow;
- a repository at a path the base records as a submodule gets a git of its own from status and
  diff (git_guard.NO_SUBMODULES keeps it from running), and a nested repository, a submodule moved
  to another commit or a changed ``.gitmodules`` would go out with the publish: ``nested`` refuses
  them, ``populated`` keeps such a worktree from being removed as if it held no work.
"""

import os
import stat
import subprocess
from dataclasses import dataclass, replace
from pathlib import Path

from agent_dev.adapters import git_guard, git_shape, safe_write
from agent_dev.adapters.dependency_links import git_common, named_git_dir, same_folder
from agent_dev.domain.errors import DomainError, ErrorCode
from agent_dev.domain.role_policy import listed

WORKTREE_LINK = (
    "작업 폴더의 Git 연결 파일(.git)이 이 작업의 관리 폴더를 가리키지 않아 Git을 실행하지 않았습니다({name}: {worktree}). "
    "검증 명령·훅·미리보기가 바꿨을 수 있습니다. 원본 저장소에서 git worktree repair \"{worktree}\"로 되돌리거나 "
    "작업을 취소하고 새로 승인하세요. .git이 폴더로 바뀌었으면 먼저 다른 이름으로 옮긴 뒤 repair하고, "
    "다른 작업도 이 안내로 멈추면 그 작업 폴더에도 repair를 실행하세요."
)
NESTED = (
    "작업 폴더에 하위 모듈 변경·.gitmodules 변경이나 다른 Git 저장소가 있어 게시하지 않았습니다({name}: {paths}). "
    "중첩 저장소는 그 폴더의 .git을 지우고, 하위 모듈 포인터나 .gitmodules 변경은 기준 커밋대로 되돌려"
    "(git checkout <기준 커밋> -- <경로>, 기준 커밋에 없던 것은 git rm --cached <경로>) 커밋한 뒤 다시 게시하세요. 하위 모듈을 바꿔야 하면 DevRoster 밖에서 직접 커밋하세요."
)
PIN_MOVED = (
    "작업 폴더({name}: {worktree})가 링크이거나 기록된 위치의 실제 폴더가 아니어서 Git을 실행하지 않았습니다. "
    "그 자리를 원래 폴더로 되돌리거나 작업을 취소하고 새로 승인하세요."
)
PIN_LOST = (
    "원본 저장소의 Git 폴더에서 이 작업 폴더의 관리 폴더를 하나로 찾지 못해 Git을 실행하지 않았습니다({name}: {worktree}). "
    "원본 저장소에서 git worktree list로 확인하고, 관리 폴더가 남아 있으면 git worktree repair \"{worktree}\"로 되돌리거나 "
    "작업을 취소하고 새로 승인하세요."
)
KEEP = "하위 모듈이나 다른 Git 저장소가 작업 폴더 안에 채워져 있어 남깁니다. 안을 확인한 뒤 직접 지우세요(git worktree remove --force <폴더>)."
UNREADABLE = (
    "작업 폴더의 Git 상태를 읽지 못해 멈췄습니다. 작업 폴더에서 git status --ignore-submodules=dirty로 "
    "원인을 확인한 뒤 다시 실행하세요."
)
_GITLINK = "160000"
# Written in place by a commit (T-160 PR-3b): a hard link's other name would change with them.
_IN_PLACE = ("COMMIT_EDITMSG", "logs/HEAD")
_ADMIN_FILES = ("index", "HEAD", "ORIG_HEAD", "logs", "commondir", "gitdir", "refs", "reftable", *_IN_PLACE)
_SHOWN = 5


def _text(base, name):
    """A small regular file's text (never through a link), or None."""
    try:
        data = safe_write.read_regular(base, name, 4096)
    except OSError:
        return None
    return None if data is None else data.decode("utf-8", "surrogateescape").strip()


@dataclass(frozen=True)
class Pin:
    """A task worktree's own Git folders, found without its ``.git`` file (T-160 PR-3c).

    Every git DevRoster runs on the worktree gets them as ``GIT_DIR``, ``GIT_COMMON_DIR`` and
    ``GIT_WORK_TREE`` (git_guard.env ``pin=``): a ``.git`` an isolated preview or check replaces
    after any check, a ``commondir`` file or a sibling's admin folder is then never followed
    (measured, Git 2.50.1). A git whose hooks run (``for_hooks``) gets ``GIT_DIR`` alone: the
    other two would reach every git a hook starts, another repository's included (measured)."""

    worktree: Path
    admin: Path
    common: Path
    hooks: bool = False

    def variables(self):
        if self.hooks:
            return {"GIT_DIR": str(self.admin)}
        return {"GIT_DIR": str(self.admin), "GIT_COMMON_DIR": str(self.common), "GIT_WORK_TREE": str(self.worktree)}

    def for_hooks(self):
        return replace(self, hooks=True)


_FOUND: dict[tuple[str, str], Path] = {}


def _identity(path):
    """A folder's (device, inode), never through a link at its last step; None for anything else."""
    info = os.lstat(path)
    return (info.st_dev, info.st_ino) if stat.S_ISDIR(info.st_mode) else None


def _identity_or_none(path):
    try:
        return _identity(path)
    except OSError:
        return None


def _names(admin, identity):
    """``admin`` is a plain admin folder whose ``gitdir`` names ``<this folder>/.git``. The folder
    is compared as a file, never as text: Git records it in its own Unicode form (NFC on macOS,
    measured) and a relative path when ``worktree.useRelativePaths`` is on. Anything unreadable
    on the way is no match."""
    try:
        if safe_write.is_link(admin) or not admin.is_dir():
            return False
        if any(safe_write.link_on_way(admin, name) for name in _ADMIN_FILES):
            return False
        if any(git_shape.shared_file(admin / name) for name in _IN_PLACE):
            return False
        back = _text(admin, "gitdir")
        if not back:
            return False
        dotgit = Path(os.path.normpath(admin / back))
        return dotgit.name == ".git" and _identity(dotgit.parent) == identity
    except OSError:
        return False


def _found(common, identity):
    """The one admin folder of ``common`` naming this worktree, or None (none, more than one, or a
    common folder that cannot be read: refused as not found, PIN_LOST)."""
    folder = common / "worktrees"
    try:
        if safe_write.is_link(folder) or not folder.is_dir():
            return None
        with os.scandir(folder) as entries:
            matches = [Path(entry.path) for entry in entries if _names(Path(entry.path), identity)]
    except OSError:
        return None
    return matches[0] if len(matches) == 1 else None


def pin(binding, name=""):
    """The worktree's ``Pin``, or ``DomainError``: the worktree is a link or not where it was made
    (``PIN_MOVED``), or the common folder (which no isolated role writes) holds no single admin
    folder naming it (``PIN_LOST``). Found again each time; the admin folder found is kept for this
    process and only checked again."""
    worktree = Path(binding["worktree"])
    label = name or worktree.name
    common = binding.get("common_dir")
    if not common:
        # prepare records both: a binding made before the common folder was, from its checkout (no
        # role writes it); a repository's own checkout named as the worktree alone, from itself.
        found = git_common(binding.get("path") or binding["worktree"])
        if found is None:
            raise DomainError(ErrorCode.POLICY_VIOLATION, PIN_LOST.format(name=label, worktree=worktree))
        common = found[0]
    common = Path(common)
    try:
        identity = _identity(worktree)
        moved = identity is None or os.path.normcase(os.path.realpath(worktree)) != os.path.normcase(os.path.abspath(worktree))
    except OSError:
        identity, moved = None, True
    if moved:  # a link, or a folder above it one: git would read where it leads
        raise DomainError(ErrorCode.POLICY_VIOLATION, PIN_MOVED.format(name=label, worktree=worktree))
    if common.name == ".git" and _identity_or_none(common.parent) == identity:
        return Pin(worktree, common, common)  # the repository's own checkout
    key = (str(common), str(worktree))
    admin = _FOUND.get(key)
    if admin is None or not _names(admin, identity):
        admin = _found(common, identity)
        if admin is None:
            _FOUND.pop(key, None)
            raise DomainError(ErrorCode.POLICY_VIOLATION, PIN_LOST.format(name=label, worktree=worktree))
        _FOUND[key] = admin
    return Pin(worktree, admin, common)


def own_worktree(binding, name="", pinned=None):
    """The worktree's ``Pin``, once its ``.git`` file names that pin's admin folder too
    (``WORKTREE_LINK``). DevRoster's own git never reads the file; a person's git and their
    editor's do, so a replaced one is shown rather than passed over."""
    pinned = pinned or pin(binding, name)
    dotgit = pinned.worktree / ".git"
    try:
        info = os.lstat(dotgit)
        if stat.S_ISREG(info.st_mode):
            named = named_git_dir(pinned.worktree)
            ok = named is not None and same_folder(named, pinned.admin)
        else:  # the repository's own checkout keeps its folder; a link or a role's folder never passes
            ok = stat.S_ISDIR(info.st_mode) and pinned.admin == pinned.common and same_folder(dotgit, pinned.common)
    except OSError:
        ok = False
    if not ok:
        label = name or pinned.worktree.name
        raise DomainError(ErrorCode.POLICY_VIOLATION, WORKTREE_LINK.format(name=label, worktree=pinned.worktree))
    return pinned


def own_worktrees(bindings):
    """``own_worktree`` of every binding with a worktree: their pins by name."""
    return {
        name: own_worktree(binding, name)
        for name, binding in bindings.items()
        if binding.get("worktree") and binding.get("common_dir")
    }


def _git(pinned, arguments, environment):
    process = subprocess.run(
        ["git", *git_guard.INTERNAL, "-C", str(pinned.worktree), *arguments],
        capture_output=True, env=environment, timeout=60, check=False,
    )  # fmt: skip
    if process.returncode:
        raise DomainError(ErrorCode.POLICY_VIOLATION, UNREADABLE)
    return [entry.decode("utf-8", "surrogateescape") for entry in process.stdout.split(b"\0") if entry]


def populated(pinned):
    """The submodule paths of the index whose folder holds a ``.git`` (a repository of its own)."""
    found = []
    for entry in _git(pinned, ["ls-files", "-z", "--stage"], git_guard.env(pin=pinned)):
        meta, _, path = entry.partition("\t")
        if meta.split(" ")[0] == _GITLINK and os.path.lexists(Path(pinned.worktree, path, ".git")):
            found.append(path)
    return found


def nested(pinned, base):
    """What a publish of the worktree must not carry: submodules moved or added or removed since
    ``base``, a changed ``.gitmodules``, repositories of their own not yet tracked (``x/``) and
    populated submodules (``populated``)."""
    found = set(populated(pinned))
    environment = git_guard.filters_off(pinned.worktree, pin=pinned)
    for staged in ((), ("--cached",)):  # the work tree, and the index a publish commits
        raw = _git(pinned, ["diff", *staged, "--raw", "-z", "--no-renames", git_guard.NO_SUBMODULES, base, "--"], environment)
        for header, path in zip(raw[::2], raw[1::2], strict=False):
            modes = header.lstrip(":").split(" ")[:2]
            if _GITLINK in modes or path == ".gitmodules":
                found.add(path)
    for path in _git(pinned, ["ls-files", "-z", "--others", "--exclude-standard"], git_guard.env(pin=pinned)):
        if path.endswith("/") or path == ".gitmodules":  # a folder holding its own repository is one entry
            found.add(path.rstrip("/"))
    return sorted(found)


def refuse_nested(binding, name="", pinned=None):
    found = nested(pinned or pin(binding, name), binding["base_commit"])
    if found:
        raise DomainError(ErrorCode.POLICY_VIOLATION, NESTED.format(name=name, paths=listed(found, _SHOWN)))
