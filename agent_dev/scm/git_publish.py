from __future__ import annotations

import subprocess
from dataclasses import dataclass
from pathlib import Path

from agent_dev.adapters import git_guard
from agent_dev.adapters.git_store import Pin
from agent_dev.core.paths import PROJECT_ROOT
from agent_dev.domain.errors import DomainError, ErrorCode
from agent_dev.domain.role_policy import listed


def _git_run(arguments, on_behalf=False, hooks=False, pin=None, **options):
    """git never prompts for credentials and never waits forever (exec_policy "git"), and never
    runs a program the repository's settings name (T-160). The add, commit and push run for the
    user (``on_behalf``) run the repository's hooks only when the project turned that on
    (``hooks``, repository_hooks.py). ``pin`` (git_store.Pin): a task worktree's own Git folders,
    never its ``.git`` (T-160 PR-3c); a git whose hooks run gets its Git folder alone (Pin.for_hooks)."""
    from agent_dev.adapters.process_launcher import environment, run

    argv = ["git", *(git_guard.WITH_HOOKS if hooks else git_guard.ON_BEHALF if on_behalf else git_guard.INTERNAL),
            *arguments]  # fmt: skip
    if pin is not None and hooks:
        pin = pin.for_hooks()
    try:
        return run("git", argv, env=git_guard.env(environment("git"), internal=not (on_behalf or hooks), pin=pin),
                   **options)  # fmt: skip
    except subprocess.TimeoutExpired as exc:
        raise RuntimeError(f"git {' '.join(arguments[:1])} did not finish within {exc.timeout:.0f} seconds.") from None


@dataclass(frozen=True)
class RepositoryTarget:
    name: str
    path: Path
    remote: str
    default_branch: str
    branch_prefix: str
    allowed_paths: tuple[str, ...] = ()
    pin: Pin | None = None  # a task worktree's own Git folders (T-160 PR-3c), for every git run on it


@dataclass(frozen=True)
class PublishResult:
    target: RepositoryTarget
    branch: str
    changed_files: list[str]
    diff_stat: list[str]
    commands: list[str]
    committed: bool
    pushed: bool
    skipped_reason: str = ""


def load_repository_targets(runtime: dict) -> dict[str, RepositoryTarget]:
    raw_repositories = runtime.get("repositories", {})
    targets: dict[str, RepositoryTarget] = {}
    for name, config in raw_repositories.items():
        raw_path = Path(config.get("path", ""))
        path = raw_path if raw_path.is_absolute() else PROJECT_ROOT / raw_path
        targets[name] = RepositoryTarget(
            name=name,
            path=path,
            remote=config.get("remote", "origin"),
            default_branch=config.get("default_branch", "main"),
            branch_prefix=config.get("branch_prefix", "task"),
            allowed_paths=tuple(config.get("allowed_paths", [])),
        )
    return targets


def publish_repository(
    *,
    target: RepositoryTarget,
    task_id: str,
    commit: bool,
    push: bool,
    branch: str | None,
    message: str | None,
    dry_run: bool,
    include_paths: list[str] | None = None,
    hooks: bool = False,
) -> PublishResult:
    pin = target.pin
    ensure_git_repository(target.path, pin)
    selected_branch = branch or f"{target.branch_prefix}/{task_id}"
    commands: list[str] = []
    if commit or push:
        if selected_branch == target.default_branch:
            raise DomainError(ErrorCode.POLICY_VIOLATION, "기본 브랜치로는 게시할 수 없습니다. 작업 브랜치를 쓰세요.")
        _git_run(["check-ref-format", "--branch", selected_branch],
                 pin=pin, cwd=target.path, check=True, capture_output=True)
    allowed = list(include_paths or target.allowed_paths)
    dirty_paths = git_dirty_paths(target.path, pin)
    if commit and dirty_paths:
        validate_publish_paths(target.path, dirty_paths, allowed)

    if commit or push or branch:
        run_git(
            target.path,
            ["switch", selected_branch],
            commands,
            dry_run=dry_run,
            fallback=["switch", "-c", selected_branch],
            pin=pin,
        )
    else:
        current = git_output(target.path, ["branch", "--show-current"], pin)
        selected_branch = current or target.default_branch

    changed_before = git_status(target.path, pin)
    diff_stat_before = git_diff_stat(target.path, pin)
    committed = False
    pushed = False
    skipped_reason = ""

    if commit:
        if not changed_before:
            skipped_reason = "no changes to commit"
        else:
            # Literal file paths include deletions; no directory-wide or global staging.
            add_args = ["--literal-pathspecs", "add", "--", *dirty_paths]
            run_git(target.path, add_args, commands, dry_run=dry_run, on_behalf=True, hooks=hooks, pin=pin)
            if not dry_run:
                _refuse_staged_submodules(target.path, pin)
            commit_message = message or default_commit_message(task_id, target.name)
            run_git(target.path, ["commit", "-m", commit_message], commands, dry_run=dry_run, on_behalf=True,
                    hooks=hooks, pin=pin)  # fmt: skip
            committed = not dry_run

    if push:
        run_git(
            target.path,
            ["push", "--no-follow-tags", "-u", target.remote, selected_branch],  # push.followTags would send tags unchecked
            commands,
            dry_run=dry_run,
            on_behalf=True,
            hooks=hooks,
            pin=pin,
        )
        pushed = not dry_run

    changed_after = git_status(target.path, pin)
    return PublishResult(
        target=target,
        branch=selected_branch,
        changed_files=changed_after,
        diff_stat=diff_stat_before,
        commands=commands,
        committed=committed,
        pushed=pushed,
        skipped_reason=skipped_reason,
    )


STAGED_SUBMODULE = (
    "게시 중에 하위 모듈이나 다른 Git 저장소가 작업 폴더에 생겨 커밋하지 않았습니다({paths}). "
    "실행 중인 미리보기를 멈추고 그 폴더의 .git을 지우거나 되돌린 뒤 다시 게시하세요."
)


def _refuse_staged_submodules(path: Path, pin: Pin | None = None) -> None:
    """What the add staged, checked again before the commit (T-160 PR-3a): a repository made or a
    submodule moved after the publish's own check (a preview still running) would go in as a
    submodule otherwise."""
    raw = _git_run(["diff", "--cached", "--raw", "-z", "--no-renames", git_guard.NO_SUBMODULES, "HEAD", "--"],
                   pin=pin, cwd=path, capture_output=True, check=True).stdout.decode("utf-8", "surrogateescape").split("\0")  # fmt: skip
    found = [name for header, name in zip(raw[::2], raw[1::2], strict=False)
             if "160000" in header.lstrip(":").split(" ")[:2] or name == ".gitmodules"]  # fmt: skip
    if found:
        _git_run(["reset", "-q", "--", *found], pin=pin, cwd=path, capture_output=True, check=False)
        raise DomainError(ErrorCode.POLICY_VIOLATION, STAGED_SUBMODULE.format(paths=listed(found)))


def ensure_git_repository(path: Path, pin: Pin | None = None) -> None:
    if not path.exists():
        raise RuntimeError(f"Repository path does not exist: {path}")
    result = _git_run(
        ["rev-parse", "--show-toplevel"],
        pin=pin,
        cwd=path,
        text=True, encoding="utf-8", errors="replace",
        capture_output=True,
        check=False,
    )
    if result.returncode != 0:
        raise RuntimeError(f"Not a git repository: {path}")


def git_dirty_paths(path: Path, pin: Pin | None = None) -> list[str]:
    raw = _git_run(["status", git_guard.NO_SUBMODULES, "--porcelain=v1", "-z", "--untracked-files=all"],
                         pin=pin, cwd=path, capture_output=True, check=True).stdout
    records = raw.decode("utf-8", errors="surrogateescape").split("\0")
    names, index = [], 0
    while index < len(records):
        record = records[index]
        index += 1
        if not record:
            continue
        names.append(record[3:])
        if "R" in record[:2] or "C" in record[:2]:
            if index >= len(records) or not records[index]:
                raise DomainError(ErrorCode.INVALID_INPUT, "Git 이름 바꾸기 상태를 해석하지 못했습니다.")
            names.append(records[index])
            index += 1
    return list(dict.fromkeys(names))


def validate_publish_paths(root: Path, changed: list[str], allowed: list[str]) -> None:
    if not allowed:
        raise DomainError(ErrorCode.POLICY_VIOLATION, "게시할 파일 경로를 작업에 명시해야 합니다.")
    root = root.resolve()
    normalized = []
    for value in allowed:
        path = Path(value)
        if path.is_absolute() or ".." in path.parts or value in {"", "."}:
            raise DomainError(ErrorCode.POLICY_VIOLATION, "게시 허용 경로 목록이 안전하지 않습니다.")
        if not (root/path).resolve().is_relative_to(root):
            raise DomainError(ErrorCode.POLICY_VIOLATION, "게시할 경로가 저장소 밖을 가리킵니다.")
        normalized.append(path.as_posix().rstrip("/"))
    outside = [
        value
        for value in changed
        if not (root/value).resolve().is_relative_to(root)
        or not any(value == entry or value.startswith(entry+"/") for entry in normalized)
    ]
    if outside:
        raise DomainError(
            ErrorCode.POLICY_VIOLATION,
            f"수정 허용 경로 밖의 변경이 있어 게시하지 않았습니다: {listed(outside)}. "
            f"수정 허용 경로: {listed(normalized, 8, sort=False)}. "
            "작업 폴더에서 그 변경을 되돌린 뒤 다시 게시하세요. 필요한 파일이면 프로젝트 설정의 "
            "모듈 '수정 허용 경로'에 추가한 뒤 계획을 새로 승인하세요.",
        )


def git_status(path: Path, pin: Pin | None = None) -> list[str]:
    output = git_output(path, ["status", git_guard.NO_SUBMODULES, "--short"], pin)
    return [line for line in output.splitlines() if line.strip()]


def git_diff_stat(path: Path, pin: Pin | None = None) -> list[str]:
    outputs = [
        git_output(path, ["diff", git_guard.NO_SUBMODULES, "--stat"], pin),
        git_output(path, ["diff", git_guard.NO_SUBMODULES, "--cached", "--stat"], pin),
    ]
    lines: list[str] = []
    for output in outputs:
        for line in output.splitlines():
            clean = line.strip()
            if clean and clean not in lines:
                lines.append(clean)
    return lines


def git_output(path: Path, args: list[str], pin: Pin | None = None) -> str:
    result = _git_run(
        args,
        pin=pin,
        cwd=path,
        text=True, encoding="utf-8", errors="replace",
        capture_output=True,
        check=False,
    )
    if result.returncode != 0:
        raise RuntimeError(result.stderr.strip() or result.stdout.strip())
    return result.stdout.strip()


def run_git(
    path: Path,
    args: list[str],
    commands: list[str],
    *,
    dry_run: bool,
    fallback: list[str] | None = None,
    on_behalf: bool = False,
    hooks: bool = False,
    pin: Pin | None = None,
) -> None:
    command_text = "git " + " ".join(args)
    commands.append(command_text)
    if dry_run:
        return

    result = _git_run(
        args,
        on_behalf,
        hooks,
        pin,
        cwd=path,
        text=True, encoding="utf-8", errors="replace",
        capture_output=True,
        check=False,
    )
    if result.returncode == 0:
        return
    stderr = result.stderr.strip()
    # Only take the "create the branch" fallback when the failure actually
    # means the branch doesn't exist yet. Falling back on any other failure
    # (dirty tree, permission error, detached HEAD weirdness) would silently
    # start a fresh branch instead of surfacing the real problem.
    branch_missing = "invalid reference" in stderr or "did not match any" in stderr
    if fallback is not None and branch_missing:
        fallback_text = "git " + " ".join(fallback)
        commands.append(fallback_text)
        fallback_result = _git_run(
            fallback,
            pin=pin,
            cwd=path,
            text=True, encoding="utf-8", errors="replace",
            capture_output=True,
            check=False,
        )
        if fallback_result.returncode == 0:
            return
        raise RuntimeError(fallback_result.stderr.strip() or fallback_result.stdout.strip())
    raise RuntimeError(stderr or result.stdout.strip())


def default_commit_message(task_id: str, target_name: str) -> str:
    return f"{task_id}: update {target_name}"
