"""Installed dependencies linked from the checkout into a task worktree, shared by worktrees and
the ignored-file watch (T-31), and the info/exclude lines that hide them and the skill links."""

import os
import re
import stat
import subprocess
from pathlib import Path

from agent_dev.adapters import git_guard, safe_write
from agent_dev.adapters.safe_write import is_link
from agent_dev.domain.errors import DomainError, ErrorCode

# Installed dependencies are ignored by git, so a new worktree has none and its build and
# test commands cannot run (`sh: vitest: command not found`).
DEPENDENCY_DIRS = ("node_modules",)


def _junction(target, link):
    if os.name != "nt":
        return False
    try:
        import _winapi

        _winapi.CreateJunction(str(target), str(link))
    except (ImportError, OSError):
        return False
    return True





def link_dependencies(source, destination, common, pin=None):
    """Link the checkout's installed dependencies into a task worktree, hidden from git.

    Idempotent: an existing link is kept and only made sure to be hidden (a run that stopped
    between the link and its exclude line is finished on the next call)."""
    for name in DEPENDENCY_DIRS:
        installed, link = Path(source) / name, Path(destination) / name
        if not is_link(link):
            if not installed.is_dir() or link.exists():
                continue
            try:
                link.symlink_to(installed, target_is_directory=True)
            except OSError:
                # Windows without symlink rights (WinError 1314): a junction needs none.
                if not _junction(installed, link):
                    continue
        ensure_ignored(destination, common, name, pin=pin)


def ensure_ignored(destination, common, name, pin=None):
    """`node_modules/` matches directories only, never the link: add it to info/exclude, never
    through a link, into a FIFO or a hard link a role made of it (T-157). Checked before git reads
    it too: git would wait on a FIFO there. ``pin``: the worktree's own Git folders (T-160 PR-3c)."""
    base = os.path.realpath(common)
    if not _plain_exclude(base):
        raise DomainError(ErrorCode.POLICY_VIOLATION, EXCLUDE_REFUSED)
    try:
        ignored = subprocess.run(
            ["git", *git_guard.INTERNAL, "-C", str(destination), "check-ignore", "-q", name],
            capture_output=True,
            timeout=30,
            check=False, env=git_guard.env(pin=pin),
        )
    except subprocess.TimeoutExpired:  # a FIFO swapped in after the check, or a slow repository
        raise DomainError(ErrorCode.POLICY_VIOLATION, EXCLUDE_TIMEOUT) from None
    if ignored.returncode:
        try:
            safe_write.append(base, "info/exclude", f"\n/{name}\n".encode())
        except OSError:
            raise DomainError(ErrorCode.POLICY_VIOLATION, EXCLUDE_REFUSED) from None


def _plain_exclude(base, hard_links: bool = False) -> bool:
    """info/exclude is missing or a plain file (of its own unless ``hard_links``), and nothing on
    the way is a link."""
    if safe_write.link_on_way(base, "info/exclude"):
        return False
    try:
        info = os.lstat(os.path.join(base, "info", "exclude"))
    except FileNotFoundError:
        return True
    except OSError:
        return False
    return stat.S_ISREG(info.st_mode) and (hard_links or info.st_nlink == 1)


EXCLUDE_TIMEOUT = (
    "Git이 30초 안에 node_modules 무시 여부를 확인하지 못해 멈췄습니다. 저장소의 .git/info/exclude가 "
    "일반 파일인지 확인하고, 저장소가 느리면 잠시 뒤 다시 실행해 주세요."
)
EXCLUDE_REFUSED = (
    "Git info/exclude 파일이나 info 폴더가 링크·특수 파일·다른 파일과 공유된 파일이거나, 파일이 16MiB보다 커서 쓰지 않았습니다. "
    "저장소의 .git/info/exclude를 일반 파일로 되돌린 뒤 다시 실행해 주세요."
)


COMMONDIR_REFUSED = (
    "Git이 알려 준 저장소 폴더가 이 저장소의 것과 맞지 않아 멈췄습니다. 그대로 쓰면 다른 저장소의 파일을 바꿀 수 "
    "있어서입니다. 저장소 .git 폴더 안의 commondir 파일과 worktrees·modules 폴더가 링크로 바뀌거나 "
    "다른 저장소를 가리키지 않는지 확인해 주세요."
)
GIT_SLOW = "Git이 30초 안에 저장소 폴더를 알려 주지 않아 멈췄습니다. 저장소를 확인하고 잠시 뒤 다시 실행해 주세요."
GIT_UNREADABLE = (
    "Git이 이 저장소를 읽지 못해 멈췄습니다(저장소 설정이 깨졌거나, 다른 사용자의 저장소라 Git이 거부하는 등). "
    "저장소에서 git status로 원인을 확인한 뒤 다시 실행해 주세요."
)


def git_common(root) -> tuple[Path, str] | None:
    """The repository's common Git folder and ``root``'s prefix in it, or None (not a repository).

    A role that commits writes the Git folder: a ``commondir`` file there, or the admin folder of
    a linked worktree (or the ``worktrees`` folder above it) made a link, makes git name another
    repository's folder, and its info/exclude would be written, a worktree made from it (T-157).
    The Git folder must be the one ``root``'s ``.git`` names, reached without a link at its last
    three steps, and the common folder that folder itself or the one its ``worktrees/<name>``
    sits in."""
    try:
        found = subprocess.run(
            ["git", *git_guard.INTERNAL, "-C", str(root), "rev-parse", "--show-toplevel", "--absolute-git-dir", "--git-common-dir",
             "--show-prefix"],
            capture_output=True, text=True, encoding="utf-8", errors="surrogateescape", timeout=30, check=False, env=git_guard.env(),
        )  # fmt: skip
    except subprocess.TimeoutExpired:
        raise DomainError(ErrorCode.POLICY_VIOLATION, GIT_SLOW) from None
    except OSError:
        return None  # no git: nothing to hide from it
    lines = found.stdout.split("\n")
    if found.returncode or len(lines) < 4:
        if os.path.lexists(os.path.join(root, ".git")):  # a repository git failed to read
            raise DomainError(ErrorCode.POLICY_VIOLATION, GIT_UNREADABLE)
        return None
    top, git_dir = Path(lines[0]), Path(os.path.realpath(lines[1]))
    # A relative common folder is relative to where git ran, as git spells it (the top folder and
    # the prefix carry the letter case on disk, as the Git folder does; ``root`` may not).
    common = Path(os.path.realpath(os.path.join(lines[0], lines[3], lines[2])))
    named = named_git_dir(top)
    if named is None or not same_folder(named, git_dir) or not (
        same_folder(git_dir, common) or (git_dir.parent.name == "worktrees" and same_folder(git_dir.parent.parent, common))
    ):
        raise DomainError(ErrorCode.POLICY_VIOLATION, COMMONDIR_REFUSED)
    return common, lines[3]


def same_folder(first: Path, second: Path) -> bool:
    """The same folder (a case-insensitive file system may spell it two ways)."""
    try:
        return first == second or os.path.samefile(first, second)
    except OSError:
        return False


def named_git_dir(top: Path) -> Path | None:
    """The Git folder ``top/.git`` names (the folder itself, a link to one, or a ``gitdir:`` file's),
    its real path; None when a link is on the last three steps of a ``gitdir:`` file's path (the
    admin folder, ``worktrees`` or ``modules``, the Git folder: in the common folder a role
    writes) or it is anything else."""
    dotgit = top / ".git"
    try:
        info = os.lstat(dotgit)
    except OSError:
        return None
    if stat.S_ISLNK(info.st_mode) and os.path.isdir(dotgit):
        return Path(os.path.realpath(dotgit))  # the person's own link at .git (roles never write it)
    if stat.S_ISDIR(info.st_mode):
        admin = dotgit
    elif stat.S_ISREG(info.st_mode):
        try:
            data = safe_write.read_regular(top, ".git", 4096) or b""
        except OSError:
            return None
        line = data.decode("utf-8", "surrogateescape").strip()
        if not line.startswith("gitdir:"):
            return None
        admin = top / line[len("gitdir:"):].strip()
    else:
        return None
    if any(os.path.islink(folder) for folder in (admin, admin.parent, admin.parent.parent)):
        return None
    return Path(os.path.realpath(admin))


def rewrite_exclude(common, start: str, end: str, lines) -> None:
    """Replace the block between ``start`` and ``end`` in info/exclude with ``lines`` (no block when
    empty), bytes kept as they are. An info/exclude that is a link (a user's dotfiles, or a role's
    link to a file of theirs) or a special file is refused (OSError), as ensure_ignored does:
    replacing it would drop the rules it holds. A hard link is read and replaced by a file of its
    own (a new file renamed over the name), never written through."""
    base = os.path.realpath(common)
    if not _plain_exclude(base, hard_links=True):
        raise safe_write.NotPlainFile("info/exclude is a link or a special file")
    data = safe_write.read_regular(base, "info/exclude", EXCLUDE_LIMIT)
    if data is None:
        if os.path.lexists(os.path.join(base, "info", "exclude")):
            # Not read (a link or FIFO swapped in since the check; over the limit raises): written
            # over, the rules it holds would be gone without a word (T-157).
            raise safe_write.NotPlainFile("info/exclude changed while it was read")
        data = b""
    marks = [mark.encode("utf-8") for mark in (start, end)]
    data = re.sub(re.escape(marks[0]) + rb".*?" + re.escape(marks[1]) + rb"\n?", b"", data, flags=re.DOTALL)
    if lines:
        block = "\n".join([start, *lines, end]).encode("utf-8") + b"\n"
        data = (data.rstrip(b"\n") + b"\n" if data.strip() else b"") + block
    safe_write.write(base, "info/exclude", data)


EXCLUDE_LIMIT = 16 * 1024 * 1024
