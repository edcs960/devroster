"""Installed dependencies linked from the checkout into a task worktree (no git, no package
imports beyond the standard library), shared by worktrees and the ignored-file watch (T-31)."""

import os
import stat
import subprocess
from pathlib import Path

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


def is_link(path):
    """A symlink or a Windows junction: removing it must never touch what it points to."""
    try:
        info = os.lstat(path)
    except OSError:
        return False
    reparse = getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400)
    return stat.S_ISLNK(info.st_mode) or bool(getattr(info, "st_file_attributes", 0) & reparse)



def link_dependencies(source, destination, common):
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
        ensure_ignored(destination, common, name)


def ensure_ignored(destination, common, name):
    """`node_modules/` matches directories only, never the link: add it to info/exclude."""
    ignored = subprocess.run(
        ["git", "-c", "core.fsmonitor=false", "-C", str(destination), "check-ignore", "-q", name],
        capture_output=True,
        timeout=30,
        check=False,
    )
    if ignored.returncode:
        exclude = Path(common) / "info" / "exclude"
        exclude.parent.mkdir(exist_ok=True)
        with exclude.open("a", encoding="utf-8") as handle:
            handle.write(f"\n/{name}\n")
