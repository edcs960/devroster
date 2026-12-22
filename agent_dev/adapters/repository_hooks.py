"""The repository's hooks on the steps DevRoster runs for the user (T-160 D1, decided again).

The add, commit and push of a publish and the fast-forward of a local completion run with the
repository's hooks off (git_guard.ON_BEHALF): a hook runs the tests, linters and hook-framework
settings a role wrote, outside every isolation and with DevRoster's whole environment. A project
turns them back on with the setting "run the repository's hooks on publish (outside isolation)".
It counts only when both the approved snapshot and the latest profile have it, so turning it off
applies to an approved task at once; a per-task override never sets it.

With hooks off, the hooks that would have run are named in the result, and a repository that uses
Git LFS has its LFS objects pushed by DevRoster calling ``git lfs pre-push`` itself (what the
git-lfs pre-push hook does) with fixed arguments.
"""

from __future__ import annotations

import hashlib
import os
import re
import subprocess
from pathlib import Path

from agent_dev.adapters import git_guard
from agent_dev.adapters.latest_profile import UNREADABLE, latest_profile
from agent_dev.adapters.process_launcher import environment, run
from agent_dev.domain.errors import DomainError, ErrorCode

PROFILE_KEY = "repository_hooks"
SETTING = "repository_hooks"  # the setup screen's field
COMMIT_HOOKS = ("post-checkout", "pre-commit", "prepare-commit-msg", "commit-msg", "post-commit", "post-index-change",
                "reference-transaction")  # fmt: skip
PUSH_HOOKS = ("pre-push",)
MERGE_HOOKS = ("post-merge", "post-index-change", "reference-transaction")
LFS_CONFIG = ".lfsconfig"
NO_ALIAS = ("-c", "alias.lfs=")  # without git-lfs, git would run the repository's own `alias.lfs`

SHAPE_REFUSED = '게시 때 저장소 훅 실행 설정 형식을 확인해주세요({"run_on_publish": true}만 허용).'
OVERRIDE_REFUSED = "게시 때 저장소 훅 실행은 프로젝트 설정에서만 바꿀 수 있습니다(작업별 설정 불가)."
INVALID_SETTING = "게시 때 저장소 훅 실행 설정은 켜기·끄기만 고를 수 있습니다."
SKIPPED_NOTICE = (
    "저장소 훅을 실행하지 않았습니다: {names}. 훅이 부르는 시험·검사는 AI 역할이 쓴 코드를 격리 없이 실행하기 때문입니다. "
    "필요하면 프로젝트 설정의 '게시 때 저장소 훅 실행(격리 밖)'을 켜거나, 같은 검사를 DevRoster 게시 전 훅(before_publish)으로 옮기세요."
)
LFS_CHANGED = (
    "작업 폴더의 .lfsconfig가 작업 시작 때와 달라 LFS 파일을 올리지 않았습니다(올릴 서버가 바뀔 수 있습니다). "
    "작업 폴더에서 .lfsconfig를 작업 시작 때 내용으로 되돌린 뒤 다시 게시하세요. 필요한 변경이면 직접 push하고 "
    "PR을 만든 뒤 다시 게시하면 DevRoster가 그 PR을 이어받습니다."
)
LFS_MISSING = (
    "Git LFS 파일이 있는 저장소인데 git-lfs를 실행하지 못해 게시하지 않았습니다. git-lfs를 설치한 뒤 다시 게시하세요."
)
LFS_UNREADABLE = "작업 폴더의 .lfsconfig를 확인하지 못해 LFS 파일을 올리지 않았습니다. 작업 폴더 상태를 확인한 뒤 다시 게시해주세요."
LFS_FAILED = (
    "LFS 파일을 올리지 못해 push하지 않았습니다(원격 {remote}). 작업 폴더에서 'git lfs push {remote} {branch}'를 "
    "직접 실행해 원인을 확인한 뒤 다시 게시하세요."
)
UNSAFE_REMOTE = "원격 이름이나 푸시 주소가 '-'로 시작해 LFS 파일을 올리지 않았습니다(원격 {remote}). 저장소 설정을 확인해주세요."


def on(profile) -> bool:
    """The setting in a profile or snapshot: only ``{"run_on_publish": true}`` is ever stored."""
    value = profile.get(PROFILE_KEY) if isinstance(profile, dict) else None
    return isinstance(value, dict) and set(value) == {"run_on_publish"} and value["run_on_publish"] is True


def check_profile(profile) -> None:
    """A stored profile: the key is absent, or exactly ``{"run_on_publish": true}``."""
    if isinstance(profile, dict) and PROFILE_KEY in profile and not on(profile):
        raise DomainError(ErrorCode.INVALID_INPUT, SHAPE_REFUSED)


def check_override(override) -> None:
    """A per-task override never sets or clears it."""
    if isinstance(override, dict) and PROFILE_KEY in override:
        raise DomainError(ErrorCode.POLICY_VIOLATION, OVERRIDE_REFUSED)


def enabled(resolved, db_path, project_id) -> bool:
    """On in the approved snapshot AND in the project's latest profile; off when that profile
    cannot be read."""
    if not on(resolved):
        return False
    try:
        return on(latest_profile(db_path, project_id))
    except UNREADABLE:
        return False


def read_settings(profile, value) -> None:
    value[SETTING] = on(profile or {})


def apply(value, result, invalid) -> None:
    """Kept when a save does not mention it; stored only when on (an older profile keeps its digest)."""
    run_hooks = value.get(SETTING, on(result))
    if not isinstance(run_hooks, bool):
        invalid(INVALID_SETTING)
    value[SETTING] = run_hooks
    if run_hooks:
        result[PROFILE_KEY] = {"run_on_publish": True}
    else:
        result.pop(PROFILE_KEY, None)


def _git(path, *arguments, data=None, on_behalf=False, pin=None):
    """``pin`` (git_store.Pin): a task worktree's own Git folders, never its ``.git`` (T-160 PR-3c);
    git-lfs, which runs git itself, inherits them."""
    return run(
        "git", ["git", *(git_guard.ON_BEHALF if on_behalf else git_guard.INTERNAL), "-C", str(path), *arguments],
        env=git_guard.env(environment("git"), internal=not on_behalf, pin=pin), input=data, capture_output=True,
        text=True, encoding="utf-8", errors="replace",
    )  # fmt: skip


def _hooks_folder(path, pin=None):
    """The folder the repository's settings name for hooks (the guard's own value left out), else
    the hooks folder of its Git folder. A relative setting is read from the top of the work tree."""
    listed = _git(path, "config", "-z", "--show-scope", "--type=path", "--get-all", "core.hooksPath", pin=pin)
    parts = listed.stdout.split("\0")[:-1] if listed.returncode == 0 else []
    values = list(zip(parts[::2], parts[1::2], strict=False))
    if values and values[-1] == ("command", git_guard.HOOKS_OFF):
        values.pop()
    if values:
        return Path(path) / values[-1][1]  # an absolute value replaces the work tree's path
    common = _git(path, "rev-parse", "--path-format=absolute", "--git-common-dir", pin=pin)
    return Path(common.stdout.strip()) / "hooks" if common.returncode == 0 else None


def _named(path, pin=None) -> list[tuple[str, str]]:
    """(event, name) of the hooks the settings name that this git would run: Git 2.54 or later reads
    ``hook.<name>.command`` and ``.event`` (many; an empty one takes back those before it)."""
    if git_guard.git_version() < git_guard.NAMED_HOOKS_FROM:
        return []
    listed = _git(path, "config", "-z", "--show-scope", "--get-regexp", r"^hook\.", pin=pin)
    parts = listed.stdout.split("\0")[:-1]
    events, commands, off, switches = {}, set(), set(), {}
    for scope, entry in zip(parts[::2], parts[1::2], strict=False):
        key, given, value = entry.partition("\n")
        name, dot, last = key.partition(".")[2].rpartition(".")
        if not dot:
            continue
        if last == "enabled" and name in git_guard.HOOK_EVENTS:
            switches.setdefault(name, []).append((scope, given, value))
        elif last == "event":
            events[name] = [*events.get(name, []), value] if value else []
        elif last == "command":
            commands.add(name)
        elif last == "enabled":
            (off.add if _is_off(given, value) else off.discard)(name)
    for event, values in switches.items():
        theirs = values[:-1] if values[-1][0] == "command" else values  # the guard's own comes last
        if theirs and _is_off(*theirs[-1][1:]):
            off.add(event)
    return [(event, name) for name, wanted in events.items() if name in commands - off
            for event in dict.fromkeys(wanted) if event not in off]


def _is_off(given, value) -> bool:
    return bool(given) and re.fullmatch(r"false|no|off||\s*[+-]?(0x)?0+[kmg]?", value.lower()) is not None  # no "=": true


def skipped(path, names, pin=None) -> list[str]:
    """The hooks among ``names`` that would have run in ``path``: an executable file (any file on
    Windows) of that name in its hooks folder, and the ones its settings name. Read only; nothing
    named when it cannot be told."""
    named = [f"{event}(Git 설정 hook.{name})" for event, name in _named(path, pin) if event in names]
    return _files(path, names, pin) + named


def _files(path, names, pin=None) -> list[str]:
    folder = _hooks_folder(path, pin)
    if folder is None:
        return []
    found = []
    for name in dict.fromkeys(names):
        file = folder / name
        try:  # a folder that cannot be searched names nothing (Python 3.11 raises there)
            if file.is_file() and (os.name == "nt" or os.access(file, os.X_OK)):
                found.append(name)
        except OSError:
            return found
    return found


def notice(names) -> str:
    return SKIPPED_NOTICE.format(names=", ".join(names)) if names else ""


def _uses_lfs(path, pin=None):
    """A repository with LFS files: a ``filter.lfs`` setting (``git lfs install`` writes one for
    every repository) and either LFS objects kept here or a tracked file the lfs filter applies to."""
    if _git(path, "config", "-z", "--name-only", "--get-regexp", r"^filter\.lfs\.", pin=pin).returncode != 0:
        return False
    common = _git(path, "rev-parse", "--path-format=absolute", "--git-common-dir", pin=pin)
    if common.returncode == 0 and (Path(common.stdout.strip()) / "lfs").is_dir():
        return True
    return bool(_git(path, "ls-files", "-z", "--", ":(attr:filter=lfs)", pin=pin).stdout)


def _lfsconfig_unchanged(path, base, pin=None):
    """git-lfs reads ``.lfsconfig`` from the work tree first, then the index, then HEAD: each one,
    under any case of the name (a case-insensitive file system finds it), holds what the base
    commit held. Ignored and untracked files count too; anything that cannot be read refuses."""
    held = _git(path, "rev-parse", "--verify", "-q", f"{base}:{LFS_CONFIG}", pin=pin)
    if held.returncode not in (0, 1):
        raise DomainError(ErrorCode.POLICY_VIOLATION, LFS_UNREADABLE)
    oid = held.stdout.strip() if held.returncode == 0 else None
    hashed = _git(path, "rev-parse", "--show-object-format", pin=pin)
    if hashed.returncode != 0 or hashed.stdout.strip() not in ("sha1", "sha256"):
        raise DomainError(ErrorCode.POLICY_VIOLATION, LFS_UNREADABLE)
    index = _git(path, "ls-files", "-s", "-z", pin=pin)
    tree = _git(path, "ls-tree", "-z", "HEAD", pin=pin)
    if index.returncode or tree.returncode:
        raise DomainError(ErrorCode.POLICY_VIOLATION, LFS_UNREADABLE)
    present = False  # a base .lfsconfig taken away everywhere sends LFS objects to another address
    # "<mode> <oid> <stage>\t<name>" from the index, "<mode> <type> <oid>\t<name>" from HEAD
    for listed, at in ((index.stdout, 1), (tree.stdout, 2)):
        for entry in filter(None, listed.split("\0")):
            info, name = entry.split("\t", 1)
            if name.lower() == LFS_CONFIG:
                present = True
                if name != LFS_CONFIG or info.split()[at] != oid:
                    return False
    try:
        names = {entry.name for entry in os.scandir(path) if entry.name.lower() == LFS_CONFIG}
        try:  # the name git-lfs opens: a file system that folds case (Unicode's too) finds it under another
            os.lstat(Path(path) / LFS_CONFIG)
            names.add(LFS_CONFIG)
        except FileNotFoundError:
            pass
        for name in sorted(names):
            present = True
            file = Path(path) / name
            if file.is_symlink() or not file.is_file() or oid is None:  # read through no link
                return False
            data = file.read_bytes()  # its blob id, as git would store it unfiltered
            if hashlib.new(hashed.stdout.strip(), b"blob %d\0" % len(data) + data).hexdigest() != oid:
                return False
    except OSError:
        raise DomainError(ErrorCode.POLICY_VIOLATION, LFS_UNREADABLE) from None
    return present or oid is None


def push_lfs(path, remote, branch, base, pin=None) -> bool:
    """Before a push with hooks off: in a repository with LFS files, the branch's LFS objects go up
    as the git-lfs pre-push hook sends them, once per push URL, the remote side given as unknown
    (zeros). Measured with a stand-in git-lfs only (arguments and input as its manual describes);
    not with git-lfs itself. Returns whether LFS was used."""
    if not _uses_lfs(path, pin):
        return False
    if not _lfsconfig_unchanged(path, base, pin):
        raise DomainError(ErrorCode.POLICY_VIOLATION, LFS_CHANGED)
    if _git(path, *NO_ALIAS, "lfs", "version", pin=pin).returncode != 0:  # found as git finds it (its exec path too)
        raise DomainError(ErrorCode.POLICY_VIOLATION, LFS_MISSING)
    if remote.startswith("-"):  # never read as an option
        raise DomainError(ErrorCode.POLICY_VIOLATION, UNSAFE_REMOTE.format(remote=remote))
    sha = _git(path, "rev-parse", "HEAD", pin=pin).stdout.strip()
    urls = _git(path, "remote", "get-url", "--push", "--all", remote, pin=pin)
    if urls.returncode != 0 or not sha:
        raise DomainError(ErrorCode.POLICY_VIOLATION, LFS_FAILED.format(remote=remote, branch=branch))
    ref = f"refs/heads/{branch}"
    for url in urls.stdout.splitlines():
        if url.startswith("-"):
            raise DomainError(ErrorCode.POLICY_VIOLATION, UNSAFE_REMOTE.format(remote=remote))
        try:
            sent = _git(path, *NO_ALIAS, "lfs", "pre-push", remote, url, data=f"{ref} {sha} {ref} {'0' * len(sha)}\n",
                        on_behalf=True, pin=pin)  # fmt: skip
        except subprocess.TimeoutExpired:
            sent = None
        if sent is None or sent.returncode != 0:
            raise DomainError(ErrorCode.POLICY_VIOLATION, LFS_FAILED.format(remote=remote, branch=branch))
    return True
