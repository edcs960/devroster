"""The Git part of the ignored-file watch (T-31): the worktree's .git file and the shared Git
folder's hooks, info, config and includes, read as files before any git command runs."""

from __future__ import annotations

import os
import stat
import subprocess
from pathlib import Path

from agent_dev.adapters.dependency_links import is_link
from agent_dev.adapters.ignored_common import (
    UNREADABLE,
    IgnoredChangesRefused,
    IgnoredWalkTooLarge,
    digest_of,
    path_kind,
    refuse_unreadable,
)
from agent_dev.adapters.safe_remove import remove
from agent_dev.domain.role_policy import listed

GIT_BYTES = 16 * 1024**2
GIT_ITEMS = 10_000  # files under hooks/ and info/
INCLUDES = 16
KEEP_DOTGIT = 4096
EXACT = "\0exact"  # in a held Git part: the whole part must be exactly the trusted one
PUBLISH_KEYS = (".remote", ".merge")  # branch.<name>.<key> written by DevRoster's own push

GIT = (
    "AI 역할이 Git 설정이나 훅을 바꿨습니다({name}: {items}). Git 명령을 실행할 때 함께 실행될 수 있어 "
    "막았습니다. 원본 저장소의 Git 폴더({common})에서 그 파일을 확인해 되돌린 뒤 이어서 실행하세요."
)
DOTGIT_ONLY = (
    "AI 역할이 작업 폴더의 Git 연결 파일을 바꿨습니다({name}). 작업 폴더의 Git 연결 파일은 원래대로 "
    "되돌렸습니다. 프롬프트에 넣은 문서·이슈에 의도하지 않은 지시가 있었는지 확인한 뒤 이어서 실행하세요."
)


def git_dirs(root):
    """(admin folder, common folder) of the worktree, from files only."""
    dotgit = root / ".git"
    kind = path_kind(dotgit)
    if kind == "d":
        return dotgit, dotgit
    if kind != "f":  # a link (or FIFO) would be followed by the read below
        raise IgnoredWalkTooLarge(UNREADABLE.format(path=str(dotgit)))
    if os.lstat(dotgit).st_size > KEEP_DOTGIT:
        raise IgnoredWalkTooLarge(UNREADABLE.format(path=str(dotgit)))
    text = dotgit.read_text(encoding="utf-8", errors="surrogateescape").strip()
    admin = Path(text.split(":", 1)[1].strip()) if text.startswith("gitdir:") else root / ".git"
    admin = admin if admin.is_absolute() else (root / admin)
    common_file = admin / "commondir"
    if path_kind(common_file) == "f":
        if os.lstat(common_file).st_size > KEEP_DOTGIT:
            raise IgnoredWalkTooLarge(UNREADABLE.format(path=str(common_file)))
        common = Path(common_file.read_text(encoding="utf-8", errors="surrogateescape").strip())
        common = common if common.is_absolute() else admin / common
    else:
        common = admin
    return admin, common


def config_digest(path, spend):
    """(digest, {key: digest}, include paths) of one config file, in file order (Git uses the last
    of duplicate keys). ``spend(bytes)`` counts the file against the Git byte limit first."""
    kind = path_kind(path)
    if kind is None:
        return "absent", {}, []
    link = os.readlink(path) if kind == "l" else None
    if kind == "l":  # Git reads a linked config or include through the link: so do we
        try:
            info = os.stat(path)
        except OSError:
            return digest_of("l", link, "broken"), {}, []
        if not stat.S_ISREG(info.st_mode):
            return digest_of("l", link, stat.S_IFMT(info.st_mode)), {}, []
        spend(info.st_size)
    elif kind != "f":
        return digest_of(kind), {}, []
    else:
        spend(os.lstat(path).st_size)
    from agent_dev.adapters.bounded_process import run_bounded

    run = run_bounded(
        ["git", "config", "--file", str(path), "--list", "-z"],
        cwd=path.parent, env=None, timeout=30, limit=GIT_BYTES, stderr=subprocess.DEVNULL,
    )  # fmt: skip
    if run.overflow or run.returncode != 0:
        refuse_unreadable(path)
    entries = []
    for item in run.output.decode("utf-8", "surrogateescape").split("\0"):
        if not item:
            continue
        key, _, value = item.partition("\n")
        lowered = key.lower()
        if lowered.startswith("branch.") and lowered.endswith(PUBLISH_KEYS):
            continue  # DevRoster's own publish writes these two
        # Section and variable names ignore case, a subsection ("filter.Tool.clean") does not.
        section, _, rest = key.partition(".")
        middle, _, name = rest.rpartition(".")
        entries.append((f"{section.lower()}.{middle + '.' if middle else ''}{name.lower()}", value))
    keys: dict[str, list] = {}
    for key, value in entries:
        keys.setdefault(key, []).append(value)
    includes = [
        value for key, value in entries
        if key == "include.path" or (key.lower().startswith("includeif.") and key.endswith(".path"))
    ]  # fmt: skip
    folder = path.parent
    resolved = [Path(os.path.expanduser(v)) if os.path.isabs(os.path.expanduser(v)) else folder / v for v in includes]
    whole = digest_of(entries) if link is None else digest_of("l", link, entries)
    return whole, {k: digest_of(v) for k, v in keys.items()}, resolved


def walk_error(error):
    raise error  # an unreadable Git folder is never "no files" (it becomes a refusal)


def git_state(root):
    """{label: digest}, the stored .git file and the changed-key guide, files only (bounded: Git
    bytes, items, includes)."""
    state, keys, budget = {}, {}, [0, 0]

    def spend(size):
        budget[0] += size
        if budget[0] > GIT_BYTES:
            raise IgnoredWalkTooLarge(UNREADABLE.format(path=str(root / ".git")))

    def count():
        budget[1] += 1
        if budget[1] > GIT_ITEMS:
            raise IgnoredWalkTooLarge(UNREADABLE.format(path=str(root / ".git")))

    def content(path):
        info, prefix = os.lstat(path), ()
        if stat.S_ISLNK(info.st_mode) or is_link(path):
            # Git runs a linked hook's target: its link and the target's bytes both count.
            prefix = ("l", os.readlink(path))
            try:
                info = os.stat(path)
            except OSError:
                return digest_of(*prefix, "broken")
        if not stat.S_ISREG(info.st_mode):
            return digest_of(*prefix, "o", stat.S_IFMT(info.st_mode))  # never opened (a FIFO would block)
        spend(info.st_size)
        # The executable bit decides whether Git runs a hook.
        return digest_of(*prefix, bool(info.st_mode & 0o111), path.read_bytes())

    dotgit = root / ".git"
    stored = None
    try:
        admin, common = git_dirs(root)
        dotgit_kind = path_kind(dotgit)
        if dotgit_kind == "f":
            spend(os.lstat(dotgit).st_size)
            data = dotgit.read_bytes()
            state[".git"] = digest_of("f", data)
            stored = data.decode("utf-8", "surrogateescape") if len(data) <= KEEP_DOTGIT else None
        else:
            state[".git"] = digest_of(dotgit_kind or "-", os.readlink(dotgit) if dotgit_kind == "l" else "")
        for folder, skip in ((common / "hooks", ()), (common / "info", ("exclude",))):
            folder_kind = path_kind(folder)
            if folder_kind != "d":
                if folder_kind is not None:  # a link or file in place of the folder
                    state[folder.name] = digest_of(folder_kind, os.readlink(folder) if folder_kind == "l" else "")
                continue
            for top, folders, files in os.walk(folder, onerror=walk_error):
                count()  # every folder too (empty ones cost a walk step)
                folders[:] = sorted(f for f in folders if not is_link(Path(top, f)))
                for name in sorted(files) + [f for f in os.listdir(top) if is_link(Path(top, f)) and f not in files]:
                    path = Path(top, name)
                    relative = path.relative_to(folder).as_posix()
                    if relative in skip:
                        continue
                    count()
                    label = f"{folder.name}/{relative}"
                    state[label] = content(path)
        for name in ("commondir", "gitdir"):
            path = admin / name
            kind = path_kind(path)
            state[name] = "absent" if kind is None else content(path) if kind == "f" else digest_of(kind)
        # Both config files and every include they reach (nested), in one bounded queue.
        pending, seen = [("config", common / "config"), ("config.worktree", admin / "config.worktree")], set()
        while pending:
            label, path = pending.pop(0)
            if str(path) in seen:
                continue
            seen.add(str(path))
            if len(seen) > INCLUDES + 2:
                raise IgnoredWalkTooLarge(UNREADABLE.format(path=str(path)))
            state[label], keys[label], includes = config_digest(path, spend)
            pending.extend((f"include:{p}", p) for p in includes)
    except IgnoredWalkTooLarge:
        raise
    except (OSError, ValueError, subprocess.SubprocessError):
        refuse_unreadable(dotgit)
    return {"items": state, "dotgit": stored, "keys": keys, "common": str(common)}


def check_git(bindings, before):
    """Before any git command: a changed Git file is refused (the .git file is put back)."""
    held, messages = {}, []
    for name, binding in bindings.items():
        old = before["repos"].get(name)
        if old is None:
            continue
        root = Path(binding["worktree"]).resolve()
        dotgit = root / ".git"
        if old["git"]["dotgit"] is not None and not (
            path_kind(dotgit) == "f" and os.lstat(dotgit).st_size <= KEEP_DOTGIT
            and digest_of("f", dotgit.read_bytes()) == old["git"]["items"][".git"]
        ):  # fmt: skip (a larger .git file is a change: never read whole)
            # Put the worktree's .git file back first: it decides which Git folder is read.
            if path_kind(dotgit) is not None:
                remove(root, ".git")
            dotgit.write_bytes(old["git"]["dotgit"].encode("utf-8", "surrogateescape"))  # no newline change
            restored = True
        else:
            restored = False
        now = git_state(root)
        changed = sorted(k for k in old["git"]["items"].keys() | now["items"].keys()
                         if old["git"]["items"].get(k) != now["items"].get(k))  # fmt: skip
        if not changed and not restored:
            continue
        # Held at the whole trusted Git part, released only when it is exactly that again: a
        # restored pointer (commondir) can never hide what was added where it pointed before.
        held[name] = {"git": dict(old["git"]["items"], **{EXACT: "1"})}
        keys = [
            key for label in changed if label in old["git"]["keys"]
            for key in old["git"]["keys"][label].keys() | now["keys"].get(label, {}).keys()
            if old["git"]["keys"][label].get(key) != now["keys"].get(label, {}).get(key)
        ]  # fmt: skip
        items = [k for k in changed if k not in old["git"]["keys"]] + [f"설정 {k}" for k in sorted(set(keys))]
        if not changed:
            messages.append(DOTGIT_ONLY.format(name=name))
        else:
            messages.append(GIT.format(name=name, items=listed(items), common=now["common"]))
    if held:
        raise IgnoredChangesRefused(" ".join(messages), held, git=True)


def hold_git(before):
    """The Git part could not be read after the role: held at the trusted fingerprints, released
    only when the whole Git part is exactly that again (nothing added)."""
    return {name: {"git": dict(repo["git"]["items"], **{EXACT: "1"})} for name, repo in before["repos"].items()}
