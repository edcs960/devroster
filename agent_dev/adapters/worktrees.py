"""Task-specific Git worktrees; the user's checkout is never a write target."""

import contextlib
import dataclasses
import os
import re
import shutil
import subprocess
import time
from pathlib import Path
from typing import Any

from agent_dev.adapters import (
    gate_sandbox,
    git_guard,
    git_shape,
    git_store,
    git_trust,
    sandbox_cache_use,
    sandbox_env,
    sandbox_ipc,
)
from agent_dev.adapters.bounded_process import run_bounded
from agent_dev.adapters.dependency_links import (
    DEPENDENCY_DIRS,
    git_common,
    is_link,
    link_dependencies,
)
from agent_dev.domain import public_failure
from agent_dev.domain.content import redact
from agent_dev.domain.errors import DomainError, ErrorCode


def git(root, *arguments, fetch_missing=False, work_tree=None, pin=None):
    """``work_tree``: the folder whose files this git reads (status, a diff against it), whose
    settings may name filters: they are all off (git_guard.filters_off), and no git runs in a
    submodule there (git_guard.NO_SUBMODULES). ``pin``: a task worktree's own Git folders
    (git_store.Pin), for every git run on one (T-160 PR-3c)."""
    if work_tree is not None and arguments[:1] in (("status",), ("diff",)):
        arguments = (arguments[0], git_guard.NO_SUBMODULES, *arguments[1:])
    environment = (
        git_guard.env(fetch_missing=fetch_missing, pin=pin) if work_tree is None
        else git_guard.filters_off(work_tree, fetch_missing=fetch_missing, pin=pin)
    )  # fmt: skip
    process = subprocess.run(
        ["git", *git_guard.INTERNAL, "-C", str(root), *arguments],
        text=True, encoding="utf-8", errors="replace",
        capture_output=True, env=environment,
        timeout=60,
        check=False,
    )
    if process.returncode:
        raise DomainError(
            ErrorCode.POLICY_VIOLATION, "Git 작업이 실패했습니다. 저장소 설정을 확인하세요."
        )
    return process.stdout.strip()


def checkout_of(repository, branch, common):
    """The working tree that has ``branch`` checked out, if any; refused (DomainError) when its Git
    folder is not ``common``'s or holds a link a fast-forward merge would follow (T-160 PR-3b)."""
    current = None
    for line in git(repository, "worktree", "list", "--porcelain").splitlines():
        if line.startswith("worktree "):
            current = line.removeprefix("worktree ")
        elif line == f"branch refs/heads/{branch}":
            return git_shape.checkout(current, common, branch) if current else None
    return None


class WorktreeManager:
    def __init__(self, root, safety):
        self.root, self.safety = Path(root).resolve(), safety

    def prepare(self, task_id, repositories):
        if not task_id or Path(task_id).name != task_id or task_id in {".", ".."}:
            raise DomainError(ErrorCode.INVALID_INPUT, "작업 ID는 경로 구분자가 없는 폴더 이름 하나여야 합니다(. 과 .. 은 안 됨). 계획의 작업 ID를 고치세요.")
        result = {}
        for name, binding in repositories.items():
            if Path(name).name != name or name in {".", ".."}:
                raise DomainError(ErrorCode.INVALID_INPUT, "저장소 역할 이름은 경로 구분자가 없는 폴더 이름 하나여야 합니다(. 과 .. 은 안 됨). 설정의 저장소 역할 이름을 고치세요.")
            source = Path(binding["path"]).resolve()
            if Path(git(source, "rev-parse", "--show-toplevel")).resolve() != source:
                raise DomainError(
                    ErrorCode.POLICY_VIOLATION,
                    "저장소 경로가 Git 저장소의 하위 폴더입니다. 작업을 승인하기 전에 devroster setup을 다시 저장해 모듈 경로를 정리하세요.",
                )
            found = git_common(source)  # never another repository's folder named by a commondir file
            if found is None:
                raise DomainError(ErrorCode.CAPABILITY_UNAVAILABLE, "Git이 저장소 폴더를 알려 주지 않았습니다. 저장소 경로가 Git 저장소인지 확인해 주세요.")
            common = found[0]
            destination = self.root / task_id / name
            branch = f"task/{task_id}/{name}"
            with self.safety.lease(f"repository:{common}"):
                git_trust.require(source, common, name=name)  # T-160 D2: the add follows its smudge filters
                if destination.exists():
                    # Its admin folder is found in this repository's common folder, or it is another's.
                    try:
                        pinned = git_store.pin({"worktree": str(destination), "common_dir": str(common)}, name)
                        branched = git(destination, "branch", "--show-current", pin=pinned) == branch
                    except DomainError:
                        branched = False
                    if not branched:
                        raise DomainError(
                            ErrorCode.POLICY_VIOLATION,
                            "작업 폴더가 다른 저장소나 브랜치의 것입니다.",
                        )
                else:
                    destination.parent.mkdir(parents=True, exist_ok=True)
                    git(
                        source,
                        "worktree",
                        "add",
                        "-b",
                        branch,
                        str(destination),
                        binding.get("base_ref", "HEAD"),
                        fetch_missing=True,  # a partial clone's files come from its promisor remote
                    )
                pinned = git_store.pin({"worktree": str(destination), "common_dir": str(common)}, name)
                link_dependencies(source, destination, common, pin=pinned)
            result[name] = dict(
                binding,
                path=str(source),
                worktree=str(destination),
                branch=branch,
                common_dir=str(common),
                base_commit=git(destination, "rev-parse", "HEAD", pin=pinned),
            )
        return result

    def release(self, binding):
        """Remove a task worktree and branch that hold no work; anything with work is kept."""
        worktree = Path(binding["worktree"])
        if not worktree.is_dir():
            return "missing"
        try:
            pinned = git_store.own_worktree(binding)  # T-160 PR-3a·3c: its own Git folders, its .git naming them
            if not self.validate(binding, pinned):
                return "kept: worktree belongs to another branch"
            if git_store.populated(pinned):
                return "kept: a submodule or repository is populated in it"
            if git(worktree, "status", "--porcelain", work_tree=worktree, pin=pinned):
                return "kept: uncommitted changes"
            if git(worktree, "rev-list", "--count", binding["base_commit"] + "..HEAD", pin=pinned) != "0":
                return "kept: commits not in the base"
            with self.safety.lease(f"repository:{binding['common_dir']}"):
                _unchanged_now(git_store.own_worktree(binding))  # found again: the folder may be a link by now
                git_shape.require(binding["common_dir"], root=binding["path"])  # T-160 PR-3b: no link in it
                unlink_dependencies(worktree)
                remove_worktree(binding["path"], worktree)
                # The branch has no commits of its own, so deleting it loses nothing.
                git(binding["path"], "branch", "-D", binding["branch"])
        except DomainError:
            return "kept: git refused to remove it"
        return "removed"

    @staticmethod
    def validate(binding, pinned=None):
        """The worktree is on the task branch. Its Git folders are the pin's, found in this
        repository's common folder, so it is never another repository's (T-160 PR-3c), and its
        ``.git`` names them too (``own_worktree``): a replaced one is shown to the person, whose
        own git and editor still follow it. ``DomainError`` when either fails."""
        root = Path(binding["worktree"])
        if not root.is_dir():
            return False
        pinned = pinned or git_store.own_worktree(binding)
        return git(root, "branch", "--show-current", pin=pinned) == binding["branch"]


def unlink_dependencies(worktree):
    """Drop the dependency links first, so removing the worktree cannot reach the checkout's copy."""
    for name in DEPENDENCY_DIRS:
        link = Path(worktree) / name
        if not is_link(link):
            continue
        try:
            os.unlink(link)
        except OSError:
            os.rmdir(link)  # A Windows junction is removed as an (empty-looking) directory.


def _unchanged_now(pinned):
    """Checked again right before the removal, which with --force refuses neither uncommitted work
    nor a populated submodule itself (Git skips its submodule check then, measured)."""
    if git_store.populated(pinned):
        raise DomainError(ErrorCode.POLICY_VIOLATION, git_store.KEEP)
    if git(pinned.worktree, "status", "--porcelain", work_tree=pinned.worktree, pin=pinned):
        raise DomainError(ErrorCode.POLICY_VIOLATION, "커밋하지 않은 변경이 있어 작업 폴더를 지우지 않았습니다.")


def remove_worktree(repository, worktree, attempts=None, delay=0.5):
    """`git worktree remove`, retried on Windows while an exiting process still holds a file."""
    attempts = attempts or (4 if os.name == "nt" else 1)
    for attempt in range(attempts):
        try:
            # --force: no status of its own there (it reads submodules with --ignore-submodules=none,
            # which nothing overrides; a submodule .git made between the checks would run its filter,
            # T-160 PR-3a). It also skips Git's own populated-submodule refusal, so the callers run
            # _unchanged_now under the lease right before, on a worktree found again there (never a
            # link: the removal would follow it, measured). A git of the repository itself, whose
            # settings no role writes: Git checks the worktree's .git names its admin folder back.
            git(repository, "worktree", "remove", "--force", str(worktree))
            return
        except DomainError:
            if attempt == attempts - 1:
                raise
            time.sleep(delay * 2**attempt)


def commit_fingerprint(bindings):
    """Read bounded local Git revisions independently of the executable-byte policy."""
    return {
        name: subprocess.run(
            ["git", *git_guard.INTERNAL, "-C", str(binding["worktree"]), "rev-parse", "--verify", "HEAD"],
            capture_output=True, env=git_guard.env(pin=git_store.pin(binding, name)),
            text=True, encoding="utf-8", errors="replace",
            check=True,
            timeout=5,
        ).stdout.strip()
        for name, binding in bindings.items()
    }


OWN_TRAILER = "DevRoster-Task"  # PublishAdapter.commit_message ends every commit it makes with it
FOREIGN_SHOWN = 20
FOREIGN_SCAN = 1000
FOREIGN_BYTES = 256 * 1024
_SHA = re.compile(r"[0-9a-f]{40}|[0-9a-f]{64}")


def foreign_commits(binding, task_id, secrets=(), *, own) -> dict[str, Any]:
    """Commits on the task branch since its base that DevRoster's publish did not make.

    DevRoster commits only when publishing; a commit is its own when its full SHA is in ``own``
    (``own_commits.shas``: what DevRoster's commit step recorded making) and it carries the
    trailer ``DevRoster-Task: <task id>`` — a trailer anyone can write is not enough. Anything else (a verification script or hook that ran
    ``git commit``, a manual commit, a merge of the default branch) is listed here so it is
    never published unnoticed. Warning only: bounded, never raises, subjects are masked."""
    base = binding.get("base_commit")
    if not base:
        return {"count": None, "commits": [], "truncated": False, "error": "작업 시작 커밋을 알 수 없습니다."}
    # Each commit starts with NUL and its fields are NUL-separated: a commit message can hold
    # any control character except NUL, so a subject can never forge a field or a record.
    fields = f"%x00%H%x00%(trailers:key={OWN_TRAILER},valueonly,separator=%x1d)%x00%s"
    unreadable: dict[str, Any] = {"count": None, "commits": [], "truncated": False, "error": "작업 브랜치 커밋을 읽지 못했습니다."}
    try:
        pinned = git_store.pin(binding)
        result = run_bounded(
            ["git", *git_guard.INTERNAL, "-C", str(binding["worktree"]), "log", "--no-color",
             f"--max-count={FOREIGN_SCAN}", f"--format={fields}", f"{base}..HEAD", "--"],
            cwd=binding["worktree"], env=git_guard.env(pin=pinned), timeout=30, limit=FOREIGN_BYTES, stderr=subprocess.DEVNULL,
        )  # fmt: skip
    except (DomainError, OSError, subprocess.SubprocessError):
        return unreadable
    if result.returncode and not result.truncated:
        return unreadable
    parts = result.output.decode("utf-8", "replace").split("\0")[1:]
    records = [parts[index : index + 3] for index in range(0, len(parts), 3)]
    if result.truncated and records:
        records = records[:-1]  # the last record may be cut
    foreign = []
    for record in records:
        if len(record) != 3 or not _SHA.fullmatch(record[0]):
            return unreadable
        sha, trailers, subject = record
        if sha in own and task_id in [value.strip() for value in trailers.split("\x1d")]:
            continue
        foreign.append({"sha": sha[:12], "subject": redact(subject.rstrip("\n"), tuple(secrets))[:200]})
    complete = not result.truncated and len(records) < FOREIGN_SCAN
    if not complete and not foreign:
        # Nothing foreign in what fitted, but the rest was not read: say so rather than "none".
        return dict(unreadable, error="커밋이 너무 많거나 길어 모두 확인하지 못했습니다.", truncated=True)
    return {
        "count": len(foreign),
        "commits": foreign[:FOREIGN_SHOWN],
        "truncated": len(foreign) > FOREIGN_SHOWN or not complete,
    }


def changed_repositories(bindings):
    """Repository roles whose task worktree differs from its base commit.

    Committed, staged, unstaged and untracked (not ignored) changes all count. A binding
    without a known base commit, or a Git error, counts as changed so it is never skipped.
    """
    changed = set()
    for name, binding in bindings.items():
        root = Path(binding["worktree"]).resolve()
        base = binding.get("base_commit")
        if not base:
            changed.add(name)
            continue
        try:
            pinned = git_store.pin(binding, name)
            environment = git_guard.filters_off(root, pin=pinned)
            if git_store.populated(pinned):  # what changed in it is not read (T-160 PR-3a)
                raise DomainError(ErrorCode.POLICY_VIOLATION, git_store.KEEP)
        except DomainError:
            changed.add(name)
            continue
        diff = subprocess.run(
            # No diff program the repository names: its exit code would decide "unchanged" (T-160).
            ["git", *git_guard.INTERNAL, "-C", str(root), "diff", "--quiet", git_guard.NO_SUBMODULES, "--no-ext-diff", "--no-textconv",
             base, "--"],
            capture_output=True, env=environment,
            timeout=30,
            check=False,
        )
        untracked = subprocess.run(
            ["git", *git_guard.INTERNAL, "-C", str(root), "ls-files", "-z", "--others", "--exclude-standard"],
            capture_output=True, env=git_guard.env(pin=pinned),
            timeout=30,
            check=False,
        )
        if diff.returncode != 0 or untracked.returncode != 0 or untracked.stdout:
            changed.add(name)
    return changed


def skipped_gate_evidence(name, binding):
    return (
        f"Skipped: repository '{name}' has no changes since base commit "
        f"{str(binding.get('base_commit', ''))[:12]} (verification scope: changed)."
    )


def evidence_digest(bindings):
    """Fingerprint executable source including staged, unstaged and untracked bytes."""
    from agent_dev.domain.content import content_digest, digest

    result = {}
    for name, binding in bindings.items():
        root = Path(binding["worktree"]).resolve()
        names = (
            subprocess.run(
                [
                    "git",
                    *git_guard.INTERNAL,  # a role could set an fsmonitor in the shared config (T-31)
                    "-C",
                    str(root),
                    "ls-files",
                    "-z",
                    "--cached",
                    "--others",
                    "--exclude-standard",
                ],
                capture_output=True,
                check=True,
                timeout=30,
                env=git_guard.env(pin=git_store.pin(binding, name)),
            )
            .stdout.decode(errors="surrogateescape")
            .split("\0")
        )
        files = {}
        for filename in sorted(set(names) - {""}):
            path = root / filename
            if path.is_symlink() or not path.resolve().is_relative_to(root):
                raise DomainError(
                    ErrorCode.POLICY_VIOLATION, "소스 근거에 밖을 가리키는 심볼릭 링크가 있습니다."
                )
            files[filename] = (
                {
                    "digest": content_digest(path.read_bytes()),
                    "executable": bool(path.stat().st_mode & 0o111),
                }
                if path.is_file()
                else "<deleted>"
            )
        result[name] = {"files": files}
    return digest(result)


# Cleanup of finished tasks ---------------------------------------------------------------
# release() runs only when a task is cancelled and keeps anything with commits outside the
# base, so a task merged on GitHub (squash: new commit IDs) kept its worktree forever.

FINISHED = ("completed", "cancelled")


def _folder_size(root):
    total = 0
    for folder, directories, files in os.walk(root, followlinks=False):
        directories[:] = [d for d in directories if d != ".git" and not os.path.islink(os.path.join(folder, d))]
        for name in files:
            path = os.path.join(folder, name)
            if not os.path.islink(path):
                with contextlib.suppress(OSError):
                    total += os.lstat(path).st_size
    return total


def _contained(binding, pinned):
    """The task branch's work is in the source checkout's current branch or its base ref."""
    worktree = Path(binding["worktree"])
    head = subprocess.run(
        ["git", *git_guard.INTERNAL, "-C", str(worktree), "rev-parse", "HEAD"], capture_output=True, text=True,
        encoding="utf-8", errors="replace", timeout=30, check=False, env=git_guard.env(pin=pinned),
    ).stdout.strip()
    if not head:
        return False
    for ref in dict.fromkeys(["HEAD", binding.get("base_ref") or "HEAD"]):
        check = subprocess.run(
            ["git", *git_guard.INTERNAL, "-C", str(binding["path"]), "merge-base", "--is-ancestor", head, ref],
            capture_output=True, timeout=30, check=False, env=git_guard.env(),
        )
        if check.returncode == 0:
            return True
    return False


def cleanup_plan(store, task_id="") -> dict[str, Any]:
    """Worktrees of finished tasks: which can go (work merged, nothing uncommitted) and why not."""
    query = "SELECT id,state FROM tasks WHERE state IN (?,?)" + (" AND id=?" if task_id else "") + " ORDER BY id"
    rows = []
    for task in store.db.rows(query, (*FINISHED, task_id) if task_id else FINISHED):
        try:
            bindings = store.snapshot(task["id"])["resolved"].get("repositories", {})
        except DomainError:
            continue  # Never approved: no worktree was made.
        merged = {
            r["repository"]
            for r in store.db.rows(
                "SELECT repository FROM publish_records WHERE task_id=? AND merge_state='merged'", (task["id"],)
            )
        }
        for name, binding in bindings.items():
            worktree = Path(binding["worktree"])
            row = {"task_id": task["id"], "task_state": task["state"], "repository": name,
                   "worktree": str(worktree), "branch": binding.get("branch", "")}
            if not worktree.is_dir():
                continue
            try:
                try:
                    pinned = git_store.own_worktree(binding, name)
                    git_shape.require(binding["common_dir"], name=name, root=binding["path"])
                except DomainError as exc:  # its own guidance (git worktree repair), not a generic one
                    rows.append(dict(row, action="keep", reason=str(exc)))
                    continue
                if not WorktreeManager.validate(binding, pinned):
                    rows.append(dict(row, action="keep", reason="다른 저장소나 브랜치의 폴더입니다."))
                    continue
                if git_store.populated(pinned):
                    rows.append(dict(row, action="keep", reason=git_store.KEEP))
                    continue
                dirty = subprocess.run(
                    ["git", *git_guard.INTERNAL, "-C", str(worktree), "status", git_guard.NO_SUBMODULES, "--porcelain"], capture_output=True,
                    text=True, encoding="utf-8", errors="replace", timeout=60, check=True,
                    env=git_guard.filters_off(worktree, pin=pinned),
                ).stdout.strip()
            except (DomainError, subprocess.SubprocessError, OSError):
                rows.append(dict(row, action="keep", reason="Git으로 상태를 확인하지 못했습니다."))
                continue
            if dirty:
                rows.append(dict(row, action="keep", reason="커밋하지 않은 변경이 있습니다."))
            elif name in merged or _contained(binding, pinned):
                rows.append(dict(row, action="remove", reason="작업이 기준 브랜치에 병합되었습니다.",
                                 bytes=_folder_size(worktree)))
            else:
                rows.append(dict(row, action="keep", reason="병합되지 않은 커밋이 있습니다. 병합하거나 직접 정리하세요."))
    removable = [r for r in rows if r["action"] == "remove"]
    return {"worktrees": rows, "removable": len(removable), "bytes": sum(r.get("bytes", 0) for r in removable)}


def cleanup(store, safety, task_id="", apply=False, only=None) -> dict[str, Any]:
    """Preview by default; with apply, remove the worktrees and task branches the plan allows.

    ``only`` limits removal to the worktree folders the user saw in a preview, so a task that
    finished between preview and apply is not removed without being shown first.
    """
    plan = cleanup_plan(store, task_id)
    if not apply:
        return dict(plan, applied=False)
    chosen = None if only is None else {str(path) for path in only}
    for row in plan["worktrees"]:
        if row["action"] != "remove":
            continue
        if chosen is not None and row["worktree"] not in chosen:
            row["result"] = "kept: not in the preview"
            continue
        binding = store.snapshot(row["task_id"])["resolved"]["repositories"][row["repository"]]
        try:
            with safety.lease(f"repository:{binding['common_dir']}"):
                # Found again under the lease (T-160 PR-3a·3c): what the preview saw may have changed since.
                _unchanged_now(git_store.own_worktree(binding, row["repository"]))
                git_shape.require(binding["common_dir"], name=row["repository"], root=binding["path"])
                unlink_dependencies(binding["worktree"])
                remove_worktree(binding["path"], binding["worktree"])
                with contextlib.suppress(DomainError):
                    git(binding["path"], "branch", "-D", binding["branch"])  # Merged; may be gone.
            row["result"] = "removed"
        except DomainError:
            row["result"] = "kept: git refused to remove it"
            continue
        task_folder = Path(binding["worktree"]).parent
        if not any(p.name != ".attempts" for p in task_folder.iterdir()):
            from agent_dev.adapters import live_log

            live_log.archive(task_folder / ".attempts")  # Logs stay readable for 30 more days.
            shutil.rmtree(task_folder / ".attempts", ignore_errors=True)  # Crash baselines of this task.
            with contextlib.suppress(OSError):
                task_folder.rmdir()
    return dict(plan, applied=True)


def clear_sandbox_cache(store, config_root, apply=False) -> dict[str, Any]:
    """The isolation cache of this workspace (tool caches its isolated commands use, T-108) and its
    MCP servers' caches (one per connection, T-125): shown, and with apply removed so the next
    isolated command makes and fills them again. Never while a task is running or verifying, nor
    while any isolated command or MCP server holds one of them in use (a preview, a hook started
    after its task: sandbox_cache_use, T-111). ``config_root`` is the workspace's settings root, the
    one its commands use (WorkflowRuntime.root)."""
    spec = gate_sandbox.spec_maker(store, config_root, {}, {})(False, 0)
    cache = spec.cache
    if not cache:  # never a quiet "nothing there" when the commands' key could not be found
        raise DomainError(ErrorCode.POLICY_VIOLATION, "이 작업 공간의 격리 캐시 위치를 알 수 없어 비우지 않았습니다.")
    record = sandbox_env.mcp_record(spec.cache_root, os.path.basename(cache))
    busy = [row["id"] for row in store.db.rows("SELECT id FROM tasks WHERE state IN ('running','verifying')")]
    holds: list = []
    try:
        try:
            # The keys read and every cache taken under the record's lock: a server records its key
            # only once it holds its cache, so none starts unseen in between (Codex review of 51734a0).
            with sandbox_env.mcp_record_held(record) if record else contextlib.nullcontext():
                servers = sandbox_env.mcp_keys(record) if record else []
                places = [(cache, spec.tmp)] + [
                    (os.path.join(spec.cache_root, key), os.path.join(spec.tmp_root, key) if spec.tmp_root else "")
                    for key in servers]  # fmt: skip
                exists = any(os.path.isdir(c) or bool(t) and os.path.lexists(t) for c, t in places)
                result: dict[str, Any] = {"cache": cache, "exists": exists, "busy_tasks": busy, "applied": False,
                                          "mcp_caches": len(servers)}  # fmt: skip
                if not apply or not exists:
                    return result
                if busy:
                    raise DomainError(ErrorCode.POLICY_VIOLATION, "실행 중이거나 검증 중인 작업이 있어 격리 캐시를 비우지 않았습니다: "
                                      + ", ".join(busy))  # fmt: skip
                for folder, _ in places:  # every one held before any is removed: all of them or none
                    held = sandbox_cache_use.hold_exclusive(sandbox_cache_use.lock_path(spec.cache_root, os.path.basename(folder)))
                    if held is None:  # whatever the tasks' states: a preview, a hook after its task or an MCP server holds it
                        raise DomainError(ErrorCode.POLICY_VIOLATION, "격리 캐시를 쓰는 명령(미리보기·훅·검증·MCP 서버 등)이 실행 중이라 비우지 않았습니다.")
                    holds.append(held)
            # Removed outside the record's lock (a server starting meanwhile is not kept waiting on
            # it): one whose cache is held here waits for its hold, then records its key again.
            for folder, folder_tmp in places:
                sandbox_env.clear(folder)
                if folder_tmp:  # macOS: the project's own temporary folder and its record (T-110), under its lock
                    sandbox_ipc.clear_tmp(folder_tmp, gate_sandbox.tmp_state(dataclasses.replace(spec, cache=folder)))
            if servers:  # still held
                sandbox_env.forget_mcp(record, servers)
        except OSError as exc:
            raise DomainError(ErrorCode.POLICY_VIOLATION, public_failure.describe(exc, subject="격리 캐시를 비우지 못했습니다")) from exc
    finally:
        for held in holds:
            held.close()
    return dict(result, exists=False, applied=True)
