"""Trust in a source repository's shared Git settings (T-160 D2, decided again).

DevRoster's own git still follows some settings outside every isolation: the smudge and clean
filters of a worktree add and a publish, the credential helper, sshCommand and receivepack of a
push, gpg of a commit, and, when the project turned them on, the hooks. A role that ran without an
isolation (Windows, the "off" mode, a dangerous mode) may have written them in the shared Git folder.

So each repository's shared Git settings get a fingerprint: the config and every include it
reaches, every worktree's config.worktree, info/ (less exclude and sparse-checkout) and, only where
the hooks run, hooks/. The first use records it (trust on first use: recording at every approval
would let task B's approval silently trust what task A's role wrote). After that a change stops
prepare, the start of a role, a publish (its dry run too) and a local merge until the user trusts
the settings shown (``devroster worktree git-trust <fingerprint>``).

An alarm, not a boundary: an actor that can write the shared Git folder without an isolation can
usually write the management folder too. Global and XDG settings are not read (operations.md).
"""

from __future__ import annotations

import datetime
import json
import os
import subprocess
from pathlib import Path

from agent_dev.adapters import git_guard, git_shape
from agent_dev.adapters.dependency_links import git_common
from agent_dev.adapters.ignored_common import digest_of
from agent_dev.adapters.ignored_git import GitReader, shared_state
from agent_dev.core.io import atomic_json, locked
from agent_dev.core.storage_locations import management_root
from agent_dev.domain.errors import DomainError, ErrorCode
from agent_dev.domain.role_policy import listed

TRUST_FILE = "git-trust.json"
VERSION = 1
# Settings DevRoster and the tools it runs write themselves, none of which runs a program:
# user.name and user.email (a repository's author), branch.<b>.remote and merge (push -u) and the
# vscode-* and github-pr-* keys VS Code writes (mergeOptions would change a local merge), a remote's fetch refspecs, gh's chosen remote
# and git-lfs's per-URL access answers. Everything else counts (deny by default). A remote's url and
# pushurl count: a push to a local path runs that repository's receive hooks, which no -c here reaches.
IGNORED_KEYS = (
    lambda section, sub, name: section == "branch" and sub is not None and (
        name in ("remote", "merge") or name.startswith(("vscode-", "github-pr-"))),  # not mergeoptions
    lambda section, sub, name: section == "user" and sub is None and name in ("name", "email"),
    lambda section, sub, name: section == "remote" and sub is not None and name in ("fetch", "gh-resolved"),
    lambda section, sub, name: section == "lfs" and sub is not None and name in ("access", "locksverify"),
)
CHANGED = (
    "원본 저장소의 Git 설정이 DevRoster가 마지막으로 확인한 뒤 바뀌었습니다({name}: {items}). "
    "직접 바꾼 것이면 현재 설정을 신뢰하세요(devroster worktree git-trust {fingerprint}). "
    "모르는 변경이면 원본 저장소의 Git 폴더({common})에서 되돌린 뒤 다시 실행하세요. "
    "격리 없이 실행된 AI 역할이 바꾼 것일 수 있습니다."
)
RECOVER = (
    "이 파일을 지우면 다음에 저장소를 쓸 때 그때의 설정을 처음 사용으로 다시 기록합니다. "
    "지우기 전에 원본 저장소들의 Git 설정을 직접 확인하세요."
)
MOVED = (
    "원본 저장소({name})가 작업 승인 때의 Git 폴더({common})가 아닌 다른 Git 폴더({current})를 가리켜 "
    "실행하지 않았습니다. 원본 저장소의 .git을 되돌리거나, 바꾼 것이 맞으면 작업을 새로 승인하세요."
)
UNREADABLE = "원본 저장소의 Git 설정을 읽지 못해 확인할 수 없으므로 실행하지 않았습니다({common})."
STALE = (
    "보여 준 지문({fingerprint})과 지금 Git 설정이 다릅니다. 그 뒤에 또 바뀌었을 수 있으니 "
    "devroster worktree git-check로 다시 확인하세요."
)


class GitSettingsChanged(DomainError):
    """``kind`` tells the screens which refusal this is: GIT_SETTINGS_CHANGED clears by trusting the
    settings shown, GIT_FOLDER_MOVED only by putting .git back or approving the task again."""

    def __init__(self, message, kind="GIT_SETTINGS_CHANGED"):
        super().__init__(ErrorCode.POLICY_VIOLATION, message)
        self.kind = kind


def _path() -> Path:
    return management_root() / TRUST_FILE


def _ignored(key):
    section, _, rest = key.partition(".")
    sub, dot, name = rest.rpartition(".")
    return any(rule(section, sub if dot else None, name) for rule in IGNORED_KEYS)


def state(common):
    """(items, keys) of ``common``'s shared Git settings: {label: digest} with each config's digest
    taken from its keys less the ignored ones, and {config label: {key: digest}}."""
    common = Path(common)
    reader = GitReader(common)
    configs = [("config", common / "config"), ("config.worktree", common / "config.worktree")]
    try:
        admins = sorted(p for p in (common / "worktrees").iterdir() if p.is_dir()) if (common / "worktrees").is_dir() else []
        configs += [(f"worktrees/{a.name}/config.worktree", a / "config.worktree") for a in admins]
        items, keys = shared_state(reader, common, configs, info_skip=("exclude", "sparse-checkout"))
    except (DomainError, OSError, ValueError, subprocess.SubprocessError):  # a git that timed out too
        raise DomainError(ErrorCode.POLICY_VIOLATION, UNREADABLE.format(common=listed([str(common)]))) from None
    kept = {label: {k: d for k, d in found.items() if not _ignored(k)} for label, found in keys.items()}
    for label in [label for label, found in kept.items() if not found]:  # no setting: same as no file,
        del kept[label]  # so worktrees DevRoster adds or removes leave the fingerprint alone
        items.pop(label, None)
    for label, found in kept.items():
        items[label] = digest_of(sorted(found.items()))
    return items, kept


def _hook(label):
    return label == "hooks" or label.startswith("hooks/")


def fingerprint(root, items, hooks=False):
    """The digest shown and compared: hooks/ only where the hooks run, and the repository's own, so
    two clones with the same settings never share one (git-trust trusts the one shown)."""
    counted = sorted((label, d) for label, d in items.items() if hooks or not _hook(label))
    return digest_of([_key(root), counted])[:16]


def _changed(old, now, hooks):
    """What changed, as the refusal names it: files by label, settings as "설정 <key>"."""
    labels = sorted(
        label for label in old["items"].keys() | now["items"].keys()
        if old["items"].get(label) != now["items"].get(label) and (hooks or not _hook(label))
    )  # fmt: skip
    keys = sorted({
        key for label in labels if label in old["keys"] or label in now["keys"]
        for key in old["keys"].get(label, {}).keys() | now["keys"].get(label, {}).keys()
        if old["keys"].get(label, {}).get(key) != now["keys"].get(label, {}).get(key)
    })  # fmt: skip
    files = [label for label in labels if label not in old["keys"] and label not in now["keys"]]
    return files + [f"설정 {key}" for key in keys] or labels


def _load():
    path = _path()
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {"version": VERSION, "repositories": {}}
    except (OSError, ValueError):
        raise DomainError(ErrorCode.POLICY_VIOLATION, f"Git 설정 신뢰 기록({path})을 읽지 못했습니다. {RECOVER}") from None
    repositories = data.get("repositories") if isinstance(data, dict) and data.get("version") == VERSION else None
    if not isinstance(repositories, dict) or not all(
        isinstance(row, dict) and isinstance(row.get("items"), dict) and isinstance(row.get("keys"), dict)
        for row in repositories.values()
    ):
        raise DomainError(ErrorCode.POLICY_VIOLATION, f"Git 설정 신뢰 기록({path})의 형식을 알 수 없습니다. {RECOVER}")
    return data


def _key(root):
    """The repository folder, not its Git folder's real path: a role may write the repository
    folder, so .git turned into a link to a changed copy elsewhere is the same repository. The
    repository folder itself turned into a link is a new repository: that takes a write above it,
    as out of scope as one to the management folder."""
    return str(Path(root).resolve())


def _same(first, second):
    try:
        return os.path.samefile(first, second)
    except OSError:
        return False


def _common(key, row):
    """The Git folder the repository folder names now (the recorded one when git names none)."""
    found = git_common(key)
    return found[0] if found else Path(row.get("common") or Path(key) / ".git")


def _record(data, key, common, items, keys, by):
    data["repositories"][key] = {
        "items": items, "keys": keys, "common": str(common), "by": by,
        "at": datetime.datetime.now(datetime.UTC).isoformat(timespec="seconds"),
    }  # fmt: skip


def require(root, common, *, name="", hooks=False):
    """Pass when the shared Git settings in ``common``, the Git folder of the repository at
    ``root``, are the trusted ones; record them when none are (first use); refuse
    (GitSettingsChanged) when they changed, also when another Git folder took the place (a copy
    put there, .git made a link to one): that is no first use."""
    items, keys = state(common)
    current = git_common(root)  # git in the repository folder follows the Git folder .git names now
    if current is None or not _same(current[0], common):
        raise GitSettingsChanged(MOVED.format(
            name=name or Path(root).name, common=str(common), current=str(current[0]) if current else "-",
        ), kind="GIT_FOLDER_MOVED")  # fmt: skip
    git_shape.require(common, name=name or Path(root).name)  # T-160 PR-3b: trusting it does not lift this
    git_guard.refuse_shadowed(key for found in keys.values() for key in found)  # nor this
    path = _path()
    with locked(path):
        data = _load()
        key = _key(root)
        old = data["repositories"].get(key)
        if old is None:
            _record(data, key, common, items, keys, "first-use")
            atomic_json(path, data)
            return
    if fingerprint(key, old["items"], hooks) == fingerprint(key, items, hooks):
        return  # another Git folder (a new clone) passes only with the same settings
    now = {"items": items, "keys": keys}
    raise GitSettingsChanged(CHANGED.format(
        name=name or Path(root).name, items=listed(_changed(old, now, hooks)),
        fingerprint=fingerprint(key, items, hooks), common=str(common),
    ))  # fmt: skip


def check_bindings(bindings, *, hooks=False):
    """``require`` once per repository the task's bindings name."""
    seen = set()
    for name, binding in bindings.items():
        root, common = binding.get("path"), binding.get("common_dir")
        if not root or not common or (_key(root), common) in seen:
            continue
        seen.add((_key(root), common))
        require(root, common, name=name, hooks=hooks)


def show():
    """Every recorded repository: its trusted and current fingerprints and what changed."""
    rows = []
    for key, old in sorted(_load()["repositories"].items()):
        row = {"repository": key, "common_dir": old.get("common"), "trusted": fingerprint(key, old["items"], True),
               "recorded_by": old.get("by"), "at": old.get("at")}  # fmt: skip
        try:
            row["common_dir"] = str(common := _common(key, old))
            items, keys = state(common)
        except DomainError as error:
            rows.append(dict(row, state="unreadable", reason=str(error)))
            continue
        same = fingerprint(key, old["items"], True) == fingerprint(key, items, True)
        rows.append(dict(row, state="same" if same else "changed", current=fingerprint(key, items, True),
                         current_without_hooks=fingerprint(key, items), changed=[] if same else _changed(old, {"items": items, "keys": keys}, True)))  # fmt: skip
    return {"repositories": rows}


def trust(expected, actor="cli"):
    """Trust the current shared Git settings of the recorded repository whose current fingerprint
    (with or without hooks) is ``expected``: only what was shown is trusted."""
    path = _path()
    with locked(path):
        data = _load()
        for key in sorted(data["repositories"]):
            try:
                common = _common(key, data["repositories"][key])
                items, keys = state(common)
            except DomainError:
                continue
            if expected in (fingerprint(key, items), fingerprint(key, items, True)):
                if expected != fingerprint(key, items, True):  # shown without hooks: keep the trusted hooks
                    old = data["repositories"][key]["items"]
                    items = {label: d for label, d in items.items() if not _hook(label)}
                    items.update({label: d for label, d in old.items() if _hook(label)})
                _record(data, key, common, items, keys, actor)
                atomic_json(path, data)
                return {"repository": key, "common_dir": str(common), "trusted": fingerprint(key, items, True)}
    raise DomainError(ErrorCode.POLICY_VIOLATION, STALE.format(fingerprint=expected))
