"""Task-specific Git worktrees; the user's checkout is never a write target."""

import contextlib
import os
import re
import shutil
import subprocess
import time
from pathlib import Path
from typing import Any

from agent_dev.adapters import gate_sandbox, sandbox_cache_use, sandbox_env, sandbox_ipc
from agent_dev.adapters.bounded_process import run_bounded
from agent_dev.adapters.dependency_links import DEPENDENCY_DIRS, is_link, link_dependencies
from agent_dev.domain.content import redact
from agent_dev.domain.errors import DomainError, ErrorCode


def git(root, *arguments):
    process = subprocess.run(
        ["git", "-C", str(root), *arguments],
        text=True, encoding="utf-8", errors="replace",
        capture_output=True,
        timeout=60,
        check=False,
    )
    if process.returncode:
        raise DomainError(
            ErrorCode.POLICY_VIOLATION, "Git operation failed; check repository configuration."
        )
    return process.stdout.strip()


class WorktreeManager:
    def __init__(self, root, safety):
        self.root, self.safety = Path(root).resolve(), safety

    def prepare(self, task_id, repositories):
        if not task_id or Path(task_id).name != task_id or task_id in {".", ".."}:
            raise DomainError(ErrorCode.INVALID_INPUT, "Invalid task identifier.")
        result = {}
        for name, binding in repositories.items():
            if Path(name).name != name or name in {".", ".."}:
                raise DomainError(ErrorCode.INVALID_INPUT, "Invalid repository role.")
            source = Path(binding["path"]).resolve()
            if Path(git(source, "rev-parse", "--show-toplevel")).resolve() != source:
                raise DomainError(
                    ErrorCode.POLICY_VIOLATION,
                    "Repository path is a Git subdirectory. Save devroster setup again to normalize module paths before task approval.",
                )
            common = Path(
                git(source, "rev-parse", "--path-format=absolute", "--git-common-dir")
            ).resolve()
            destination = self.root / task_id / name
            branch = f"task/{task_id}/{name}"
            with self.safety.lease(f"repository:{common}"):
                if destination.exists():
                    if (
                        Path(
                            git(
                                destination,
                                "rev-parse",
                                "--path-format=absolute",
                                "--git-common-dir",
                            )
                        ).resolve()
                        != common
                        or git(destination, "branch", "--show-current") != branch
                    ):
                        raise DomainError(
                            ErrorCode.POLICY_VIOLATION,
                            "Worktree belongs to another repository or branch.",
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
                    )
                link_dependencies(source, destination, common)
            result[name] = dict(
                binding,
                path=str(source),
                worktree=str(destination),
                branch=branch,
                common_dir=str(common),
                base_commit=git(destination, "rev-parse", "HEAD"),
            )
        return result

    def release(self, binding):
        """Remove a task worktree and branch that hold no work; anything with work is kept."""
        worktree = Path(binding["worktree"])
        if not worktree.is_dir():
            return "missing"
        try:
            if not self.validate(binding):
                return "kept: worktree belongs to another branch"
            if git(worktree, "status", "--porcelain"):
                return "kept: uncommitted changes"
            if git(worktree, "rev-list", "--count", binding["base_commit"] + "..HEAD") != "0":
                return "kept: commits not in the base"
            with self.safety.lease(f"repository:{binding['common_dir']}"):
                unlink_dependencies(worktree)
                remove_worktree(binding["path"], worktree)
                # The branch has no commits of its own, so deleting it loses nothing.
                git(binding["path"], "branch", "-D", binding["branch"])
        except DomainError:
            return "kept: git refused to remove it"
        return "removed"

    @staticmethod
    def validate(binding):
        root = Path(binding["worktree"]).resolve()
        # Compare paths, not strings: Git prints C:/x/.git on Windows while the binding
        # stores the resolved C:\x\.git, and drive letters may differ in case.
        return (
            root.is_dir()
            and git(root, "branch", "--show-current") == binding["branch"]
            and Path(
                git(root, "rev-parse", "--path-format=absolute", "--git-common-dir")
            ).resolve()
            == Path(binding["common_dir"]).resolve()
        )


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


def remove_worktree(repository, worktree, attempts=None, delay=0.5):
    """`git worktree remove`, retried on Windows while an exiting process still holds a file."""
    attempts = attempts or (4 if os.name == "nt" else 1)
    for attempt in range(attempts):
        try:
            git(repository, "worktree", "remove", str(worktree))
            return
        except DomainError:
            if attempt == attempts - 1:
                raise
            time.sleep(delay * 2**attempt)


def commit_fingerprint(bindings):
    """Read bounded local Git revisions independently of the executable-byte policy."""
    return {
        name: subprocess.run(
            ["git", "-C", str(binding["worktree"]), "rev-parse", "--verify", "HEAD"],
            capture_output=True,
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
        result = run_bounded(
            ["git", "-C", str(binding["worktree"]), "-c", "log.showSignature=false", "log", "--no-color",
             f"--max-count={FOREIGN_SCAN}", f"--format={fields}", f"{base}..HEAD", "--"],
            cwd=binding["worktree"], env=None, timeout=30, limit=FOREIGN_BYTES, stderr=subprocess.DEVNULL,
        )  # fmt: skip
    except (OSError, subprocess.SubprocessError):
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
        diff = subprocess.run(
            ["git", "-c", "core.fsmonitor=false", "-C", str(root), "diff", "--quiet", base, "--"],
            capture_output=True,
            timeout=30,
            check=False,
        )
        untracked = subprocess.run(
            ["git", "-c", "core.fsmonitor=false", "-C", str(root), "ls-files", "-z", "--others", "--exclude-standard"],
            capture_output=True,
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
                    "-c",
                    "core.fsmonitor=false",  # a role could set one in the shared config (T-31)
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
            )
            .stdout.decode(errors="surrogateescape")
            .split("\0")
        )
        files = {}
        for filename in sorted(set(names) - {""}):
            path = root / filename
            if path.is_symlink() or not path.resolve().is_relative_to(root):
                raise DomainError(
                    ErrorCode.POLICY_VIOLATION, "Source evidence contains an escaping symlink."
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


def _contained(binding):
    """The task branch's work is in the source checkout's current branch or its base ref."""
    worktree = Path(binding["worktree"])
    head = subprocess.run(
        ["git", "-C", str(worktree), "rev-parse", "HEAD"], capture_output=True, text=True,
        encoding="utf-8", errors="replace", timeout=30, check=False,
    ).stdout.strip()
    if not head:
        return False
    for ref in dict.fromkeys(["HEAD", binding.get("base_ref") or "HEAD"]):
        check = subprocess.run(
            ["git", "-C", str(binding["path"]), "merge-base", "--is-ancestor", head, ref],
            capture_output=True, timeout=30, check=False,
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
                if not WorktreeManager.validate(binding):
                    rows.append(dict(row, action="keep", reason="다른 저장소나 브랜치의 폴더입니다."))
                    continue
                dirty = subprocess.run(
                    ["git", "-C", str(worktree), "status", "--porcelain"], capture_output=True, text=True,
                    encoding="utf-8", errors="replace", timeout=60, check=True,
                ).stdout.strip()
            except (DomainError, subprocess.SubprocessError, OSError):
                rows.append(dict(row, action="keep", reason="Git으로 상태를 확인하지 못했습니다."))
                continue
            if dirty:
                rows.append(dict(row, action="keep", reason="커밋하지 않은 변경이 있습니다."))
            elif name in merged or _contained(binding):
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
    """The isolation cache of this workspace (tool caches its isolated commands use, T-108): shown,
    and with apply removed so the next isolated command makes and fills it again. Never while a
    task is running or verifying, nor while any isolated command holds it in use (a preview, a
    hook started after its task: sandbox_cache_use, T-111). ``config_root`` is the workspace's
    settings root, the one its commands use (WorkflowRuntime.root)."""
    spec = gate_sandbox.spec_maker(store, config_root, {}, {})(False, 0)
    cache, tmp = spec.cache, spec.tmp
    if not cache:  # never a quiet "nothing there" when the commands' key could not be found
        raise DomainError(ErrorCode.POLICY_VIOLATION, "이 작업 공간의 격리 캐시 위치를 알 수 없어 비우지 않았습니다.")
    busy = [row["id"] for row in store.db.rows("SELECT id FROM tasks WHERE state IN ('running','verifying')")]
    exists = bool(cache) and os.path.isdir(cache) or bool(tmp) and os.path.lexists(tmp)
    result: dict[str, Any] = {"cache": cache, "exists": exists, "busy_tasks": busy, "applied": False}
    if not apply or not result["exists"]:
        return result
    if busy:
        raise DomainError(ErrorCode.POLICY_VIOLATION, "실행 중이거나 검증 중인 작업이 있어 격리 캐시를 비우지 않았습니다: "
                          + ", ".join(busy))  # fmt: skip
    try:
        held = sandbox_cache_use.hold_exclusive(sandbox_cache_use.lock_path(spec.cache_root, os.path.basename(cache)))
    except OSError as exc:
        raise DomainError(ErrorCode.POLICY_VIOLATION, str(exc)) from exc
    if held is None:  # whatever the tasks' states: a preview or a hook after its task holds it too
        raise DomainError(ErrorCode.POLICY_VIOLATION, "격리 캐시를 쓰는 명령(미리보기·훅·검증 등)이 실행 중이라 비우지 않았습니다.")
    try:
        sandbox_env.clear(cache)
        if tmp:  # macOS: the project's own temporary folder and its record (T-110), under its lock
            sandbox_ipc.clear_tmp(tmp, gate_sandbox.tmp_state(spec))
    except OSError as exc:
        raise DomainError(ErrorCode.POLICY_VIOLATION, str(exc)) from exc
    finally:
        held.close()
    return dict(result, exists=False, applied=True)

