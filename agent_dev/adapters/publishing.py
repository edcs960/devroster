"""Publish evidence and approval remain separate from phase/test completion."""

import json
import subprocess
import tempfile
from pathlib import Path

from agent_dev.adapters import own_commits
from agent_dev.adapters.external_tools import ProcessOperation
from agent_dev.adapters.state.sqlite.store import identifier
from agent_dev.adapters.worktrees import WorktreeManager, evidence_digest, foreign_commits, git
from agent_dev.domain.content import digest, holds_value, outbound_strings
from agent_dev.domain.errors import DomainError, ErrorCode
from agent_dev.domain.status import TaskStatus
from agent_dev.domain.transitions import TransitionContext
from agent_dev.scm.git_publish import RepositoryTarget, publish_repository, validate_publish_paths


def completion_mode(resolved):
    """How an approved task closes (ADR 0003).

    ``local`` commits the verified task branch and fast-forwards the default branch on this
    machine; ``github`` needs pull requests with named CI checks.
    """
    mode = (resolved.get("completion") or {}).get("mode")
    if mode in {"local", "github"}:
        return mode
    # Snapshots approved before ADR 0003 keep GitHub completion where CI checks were named.
    bindings = resolved.get("repositories", {}).values()
    return "github" if any(b.get("required_ci_checks") for b in bindings) else "local"


def _contains(repository, ancestor, ref):
    """Whether ``ref`` already includes ``ancestor`` (no merge needed)."""
    return (
        subprocess.run(
            ["git", "-C", str(repository), "merge-base", "--is-ancestor", ancestor, ref],
            capture_output=True,
            timeout=30,
            check=False,
        ).returncode
        == 0
    )


def _checkout_of(repository, branch):
    """The working tree that has ``branch`` checked out, if any."""
    current = None
    for line in git(repository, "worktree", "list", "--porcelain").splitlines():
        if line.startswith("worktree "):
            current = line.removeprefix("worktree ")
        elif line == f"branch refs/heads/{branch}":
            return Path(current) if current else None
    return None


def _run_git(path, arguments, data=""):
    """Read as bytes and decoded here: text mode would turn a CR inside a commit message into a
    line break, and a registered value holding one would no longer be found."""
    process = subprocess.run(
        ["git", "-C", str(path), *arguments], input=data.encode("utf-8"), capture_output=True,
        timeout=120, check=False,
    )  # fmt: skip
    return subprocess.CompletedProcess(
        process.args, process.returncode, process.stdout.decode("utf-8", errors="replace"),
        process.stderr.decode("utf-8", errors="replace"),
    )  # fmt: skip


def _lock_file(folder, stderr):
    """The Git index lock named by a git failure in ``folder``, or None (T-54, D6).

    A git killed with DevRoster leaves ``index.lock`` behind; the next git there fails until a
    person removes it. DevRoster names the file and never deletes it (another git may own it).
    The path is the folder's own Git folder (a worktree has its own), asked of git itself."""
    if "index.lock" not in (stderr or ""):
        return None
    found = _run_git(folder, ["rev-parse", "--absolute-git-dir"])
    if found.returncode or not found.stdout.strip():
        return None
    return Path(found.stdout.strip()) / "index.lock"


def _publish_or_lock_notice(**arguments):
    """publish_repository, with a left index lock reported in plain words (other failures as before)."""
    try:
        return publish_repository(**arguments)
    except RuntimeError as exc:
        lock = _lock_file(arguments["target"].path, str(exc))
        if lock is None:
            raise
        raise DomainError(
            ErrorCode.POLICY_VIOLATION,
            f"작업 폴더의 Git 잠금 파일이 남아 게시하지 못했습니다({lock}). "
            "다른 git 명령이 실행 중이 아닌지 확인한 뒤 그 파일을 지우고 다시 게시하세요.",
        ) from None


def _unpushed_messages(path, remote):
    """Messages of every commit reachable from HEAD that a push target does not have.

    What a target has is read from each push URL itself (``ls-remote``; a push goes to every
    one of them), not from local tracking refs that may belong to another URL; when one cannot
    be read, every commit counts for it. Messages are asked for in UTF-8 whatever the log
    encoding setting says."""
    messages = []
    for url in git(path, "remote", "get-url", "--push", "--all", remote).splitlines():
        listed = _run_git(path, ["ls-remote", url])
        tips = [line.split("\t", 1)[0] for line in listed.stdout.splitlines()] if listed.returncode == 0 else []
        known = []
        if tips:
            check = _run_git(path, ["cat-file", "--batch-check"], "\n".join(tips) + "\n")
            rows = [line.split() for line in check.stdout.splitlines()]
            known = [row[0] for row in rows if len(row) == 3 and row[1] in {"commit", "tag"}]
        log = _run_git(
            path, ["log", "--encoding=UTF-8", "--format=%B", "--stdin"], "\n".join(["HEAD", "--not", *known]) + "\n"
        )
        if log.returncode:
            raise DomainError(ErrorCode.POLICY_VIOLATION, "Git operation failed; check repository configuration.")
        messages.append(log.stdout)
    return "\n".join(messages)


class PublishAdapter:
    def __init__(self, runtime, *, external=None):
        self.runtime, self.store, self.external = runtime, runtime.store, external

    def _gh(self, worktree, args):
        return (
            self.external(args)
            if self.external
            else ProcessOperation(["gh", *args], worktree).execute(120)
        )

    def commit_message(self, task_id, repository_name, secrets=()):
        """Latest AI-written commit_message from a passed phase output, safe-checked.

        Prefers the node working on this repository's module; falls back to the task title.
        """
        import json
        import re

        from agent_dev.domain.output_language import clean_commit_message

        resolved = self.store.snapshot(task_id)["resolved"]
        modules = {
            n["id"]: n.get("module")
            for n in resolved.get("workflow_graph", {}).get("nodes", [])
        }
        rows = self.store.db.rows(
            "SELECT a.path, p.phase_id FROM artifacts a JOIN phase_attempts p ON p.id=a.attempt_id "
            "WHERE a.task_id=? AND a.kind='phase_output' AND p.state='passed' ORDER BY a.created_at DESC",
            (task_id,),
        )
        found = []
        for row in rows:
            path = (self.runtime.artifacts.root / row["path"]).resolve()
            if not path.is_relative_to(self.runtime.artifacts.root) or not path.is_file():
                continue
            text = path.read_text(encoding="utf-8", errors="replace")
            for block in re.findall(r"```(?:json)?\s*(.*?)\s*```", text, re.DOTALL):
                try:
                    control = json.loads(block)
                except ValueError:
                    continue
                if isinstance(control, dict) and control.get("handoff_status") == "pass":
                    raw = control.get("commit_message")
                    # T-27 2/2: masked on the original, before it is normalized (CRLF to LF would
                    # change a registered value written with CRLF); a masked message is not used.
                    cleaned = clean_commit_message(
                        outbound_strings(raw, tuple(secrets)) if isinstance(raw, str) else raw
                    )
                    if cleaned:
                        found.append((modules.get(row["phase_id"]), cleaned))
        chosen = next((m for module, m in found if module == repository_name), None) or (
            found[0][1] if found else None
        )
        task = self.store.task(task_id)
        # T-27 2/2: the text written by the AI or taken from the title is masked with the boundary
        # list (before the title is shortened: a cut value is no longer found); the ownership
        # trailer is added after it, unmasked (publish refuses a trailer that would hold a secret).
        if chosen:
            chosen = outbound_strings(chosen, tuple(secrets))
        else:
            chosen = outbound_strings(str(task.definition.get("title") or task_id), tuple(secrets))[:100]
        return f"{chosen}\n\nDevRoster-Task: {task_id}"

    def pull_request_body(self, task_id, message, foreign=None):
        """The AI's own explanation (commit body) plus the facts DevRoster verified.

        Commits DevRoster did not make are listed by short sha only: their subjects are not
        DevRoster's text and may hold unregistered secrets, so they never leave this machine."""
        from agent_dev.domain.output_language import language

        resolved = self.store.snapshot(task_id)["resolved"]
        korean = language(resolved).startswith(("한국", "ko", "Ko"))
        explanation = message.split("\n", 1)[1].strip() if "\n" in message else ""
        runs = self.store.db.rows(
            "SELECT id FROM verification_runs WHERE task_id=? ORDER BY created_at DESC LIMIT 1",
            (task_id,),
        )
        gates = (
            self.store.db.rows(
                "SELECT gate, passed FROM verification_results WHERE run_id=? ORDER BY gate",
                (runs[0]["id"],),
            )
            if runs
            else []
        )
        heading = "## 검증" if korean else "## Verification"
        passed, failed = ("통과", "실패") if korean else ("passed", "failed")
        lines = [explanation, "", heading] if explanation else [heading]
        lines += [f"- {g['gate']}: {passed if g['passed'] else failed}" for g in gates] or ["-"]
        requirements = self.store.task(task_id).definition.get("requirement_ids") or []
        if requirements:
            lines += ["", ("## 요구사항" if korean else "## Requirements"), ", ".join(requirements)]
        if foreign and foreign.get("count"):
            more = " 이상" if korean and foreign.get("truncated") else "+" if foreign.get("truncated") else ""
            lines += [
                "",
                "## DevRoster가 만들지 않은 커밋" if korean else "## Commits not made by DevRoster",
                (f"{foreign['count']}개{more}: " if korean else f"{foreign['count']}{more}: ")
                + ", ".join(c["sha"] for c in foreign["commits"]),
            ]
        return "\n".join(lines) + "\n"

    def _foreign(self, binding, task_id):
        return foreign_commits(binding, task_id, self.store.secrets, own=own_commits.shas(self.store.db, task_id))

    def publish(self, task_id, repository_name, request_id, *, dry_run=False):
        self.store.assert_change_allowed(task_id)
        self.runtime.validate_snapshot_paths(task_id)
        task = self.store.task(task_id)
        if task.state != TaskStatus.PR_READY or not self.store.approved(task_id):
            raise DomainError(
                ErrorCode.APPROVAL_REQUIRED,
                "Publish requires current approvals and passing verification.",
            )
        bindings = self.store.snapshot(task_id)["resolved"].get("repositories", {})
        if repository_name not in bindings:
            raise DomainError(ErrorCode.INVALID_INPUT, "Unregistered publish repository.")
        runs = self.store.db.rows(
            "SELECT * FROM verification_runs WHERE task_id=? ORDER BY created_at DESC LIMIT 1",
            (task_id,),
        )
        commands = (
            self.store.snapshot(task_id)["resolved"].get("verification", {}).get("commands", [])
        )
        if (
            not runs
            or runs[0]["state"] != "passed"
            or runs[0]["policy_digest"]
            != digest({"commands": commands, "source": evidence_digest(bindings)})
        ):
            raise DomainError(
                ErrorCode.VERIFICATION_FAILED,
                "Source changed after verification; approve a new task plan.",
            )
        from agent_dev.adapters import drift_check

        # A project may hold publishing until the drift check of this verified code is clear.
        drift_check.require_clear(self.store.db, task_id)
        local = completion_mode(self.store.snapshot(task_id)["resolved"]) == "local"
        if not dry_run:
            from agent_dev.adapters.secrets import require_readable

            # D-20: before the before_publish hooks run (their output is recorded) and before
            # the commit, PR body and pushed records: mask with exactly the checked list.
            self.store.secrets = tuple(set(self.store.secrets) | set(require_readable(self.runtime.root)))
            from agent_dev.adapters.ai_hooks import failure_text

            # before_publish hooks (secret scan, commit rules): a failure stops the publish.
            failed = failure_text(
                self.runtime.task_hooks(task_id, "before_publish", {"repository": repository_name})
            )
            if failed:
                raise DomainError(ErrorCode.VERIFICATION_FAILED, failed)
        binding = bindings[repository_name]
        outbound = ()
        if not dry_run:
            from agent_dev.adapters.secrets import boundary

            outbound = boundary(self.runtime.root, (), self.store.secrets)
            # Identifiers sent as they are (masking would change them): the ownership trailer, and,
            # when the result goes to GitHub, the branch, base branch, remote and module names.
            names = [f"DevRoster-Task: {task_id}"]
            if not local:
                # The values actually used below (RepositoryTarget applies the same defaults).
                names += [
                    str(binding.get("branch", "")),
                    str(binding.get("remote", "origin")),
                    str(binding.get("default_branch", "main")),
                    repository_name,
                ]
            if holds_value(names, outbound):
                raise DomainError(
                    ErrorCode.POLICY_VIOLATION,
                    "작업 번호·브랜치·모듈 이름에 비밀값과 같은 글자가 있어 게시하지 않았습니다. "
                    "짧은 비밀값이나 이름을 확인해주세요.",
                )
        # The commit message the code role wrote in the project's language, else a fallback.
        message = self.commit_message(task_id, repository_name, outbound)
        if not WorktreeManager.validate(binding):
            raise DomainError(ErrorCode.POLICY_VIOLATION, "Publish worktree ownership mismatch.")
        target = RepositoryTarget(
            repository_name,
            Path(binding["worktree"]),
            binding.get("remote", "origin"),
            binding.get("default_branch", "main"),
            "task",
            tuple(binding.get("allowed_paths", [])),
        )
        committed = git(
            target.path, "diff", "--name-only", binding["base_commit"], "HEAD"
        ).splitlines()
        if committed:
            validate_publish_paths(target.path, committed, list(target.allowed_paths))
        if outbound and not local:
            # T-27 2/2: every commit the push target does not have yet is pushed as it is (an
            # earlier publish attempt whose push failed, a local completion before the base
            # commit); their messages may hold a value registered since then.
            messages = _unpushed_messages(target.path, target.remote)
            if holds_value(messages, outbound):
                raise DomainError(
                    ErrorCode.POLICY_VIOLATION,
                    "이미 만든 커밋 메시지에 비밀값이 들어 있어 게시하지 않았습니다. "
                    "작업 브랜치의 커밋 메시지를 고친 뒤 다시 게시해주세요.",
                )
        if dry_run:
            result = publish_repository(
                target=target,
                task_id=task_id,
                commit=True,
                push=not local,
                branch=binding["branch"],
                message=message,
                dry_run=True,
            )
            return {
                "dry_run": True,
                "branch": result.branch,
                "commands": result.commands,
                "completion": "local" if local else "github",
                # D-19: commits DevRoster did not make go out with the publish (warning only).
                "foreign_commits": self._foreign(binding, task_id),
            }
        self.runtime.require_flag("publish")
        key = f"publish:{task_id}:{repository_name}:{self.store.snapshot(task_id)['digest']}"

        def operation():
            with (
                self.runtime.safety.lease(f"task:{task_id}") as lease,
                self.runtime.safety.lease(f"repository:{binding['common_dir']}"),
            ):
                current = self.store.task(task_id)
                if (
                    current.state != TaskStatus.PR_READY
                    or current.version != task.version
                    or not self.store.approved(task_id)
                ):
                    raise DomainError(
                        ErrorCode.STALE_VERSION, "Publish task changed while acquiring ownership."
                    )
                if runs[0]["policy_digest"] != digest(
                    {"commands": commands, "source": evidence_digest(bindings)}
                ):
                    raise DomainError(
                        ErrorCode.VERIFICATION_FAILED, "Verified source changed before publish."
                    )
                rows = self.store.db.rows(
                    "SELECT * FROM publish_records WHERE idempotency_key=?", (key,)
                )

                def commit_step():
                    return _publish_or_lock_notice(
                        target=target, task_id=task_id, commit=True, push=False,
                        branch=binding["branch"], message=message, dry_run=False,
                    )  # fmt: skip

                if local:
                    # Local completion: commit the verified changes on the task branch only.
                    if rows:
                        return dict(rows[0], foreign_commits=self._foreign(binding, task_id))
                    own_commits.commit(self.store, lease, task_id, repository_name, target.path, commit_step)
                    publish_id, sha = identifier(), git(target.path, "rev-parse", "HEAD")
                    with self.store.db.transaction() as sql:
                        self.store.assert_change_allowed(task_id, sql)
                        self.store.assert_lease(sql, lease)
                        sql.execute(
                            "INSERT INTO publish_records VALUES(?,?,?,?,?,NULL,'pending','unmerged',?)",
                            (publish_id, task_id, repository_name, binding["branch"], sha, key),
                        )
                        self.store._event(
                            sql, task_id, "LocalCommitCreated", {"publish_id": publish_id, "sha": sha}
                        )
                    return dict(
                        self.store.db.rows("SELECT * FROM publish_records WHERE id=?", (publish_id,))[0],
                        foreign_commits=self._foreign(binding, task_id),
                    )
                if rows and rows[0]["pr_number"]:
                    return dict(rows[0], foreign_commits=self._foreign(binding, task_id))
                # A crash after a push is recovered by querying the branch's existing PR first.
                existing = json.loads(
                    self._gh(
                        target.path,
                        [
                            "pr",
                            "list",
                            "--head",
                            binding["branch"],
                            "--state",
                            "all",
                            "--json",
                            "number,headRefOid",
                        ],
                    )
                )
                if not existing:
                    # Commit, record it, then push (D3): the record exists before the branch or the
                    # pull request body can show DevRoster's own commit as someone else's.
                    own_commits.commit(self.store, lease, task_id, repository_name, target.path, commit_step)
                    _publish_or_lock_notice(
                        target=target,
                        task_id=task_id,
                        commit=False,
                        push=True,
                        branch=binding["branch"],
                        message=message,
                        dry_run=False,
                    )
                    with tempfile.TemporaryDirectory() as folder:
                        body = Path(folder) / "body.md"
                        body.write_text(
                            outbound_strings(
                                self.pull_request_body(task_id, message, self._foreign(binding, task_id)), outbound
                            ),
                            encoding="utf-8",
                        )
                        self._gh(
                            target.path,
                            [
                                "pr",
                                "create",
                                "--draft",
                                "--head",
                                binding["branch"],
                                "--base",
                                target.default_branch,
                                "--title",
                                message.split("\n", 1)[0],
                                "--body-file",
                                str(body),
                            ],
                        )
                    existing = json.loads(
                        self._gh(
                            target.path,
                            [
                                "pr",
                                "list",
                                "--head",
                                binding["branch"],
                                "--state",
                                "all",
                                "--json",
                                "number,headRefOid",
                            ],
                        )
                    )
                if len(existing) != 1:
                    raise DomainError(
                        ErrorCode.POLICY_VIOLATION, "Expected exactly one task pull request."
                    )
                publish_id = rows[0]["id"] if rows else identifier()
                sha = git(target.path, "rev-parse", "HEAD")
                if existing[0].get("headRefOid") != sha:
                    raise DomainError(
                        ErrorCode.STALE_VERSION, "PR head differs from verified worktree."
                    )
                with self.store.db.transaction() as sql:
                    self.store.assert_change_allowed(task_id, sql)
                    self.store.assert_lease(sql, lease)
                    sql.execute(
                        "INSERT INTO publish_records VALUES(?,?,?,?,?,?,'pending','unmerged',?) ON CONFLICT(idempotency_key) DO UPDATE SET commit_sha=excluded.commit_sha,pr_number=excluded.pr_number",
                        (
                            publish_id,
                            task_id,
                            repository_name,
                            binding["branch"],
                            sha,
                            str(existing[0]["number"]),
                            key,
                        ),
                    )
                    self.store._event(
                        sql, task_id, "PullRequestCreated", {"publish_id": publish_id, "sha": sha}
                    )
                return dict(
                    self.store.db.rows("SELECT * FROM publish_records WHERE id=?", (publish_id,))[0],
                    foreign_commits=self._foreign(binding, task_id),
                )

        return self.runtime.safety.command(
            request_id, {"operation": "publish", "key": key}, operation
        )

    def _local_state(self, binding, record):
        """Local completion: the committed branch is unchanged, and merged once the default
        branch contains it."""
        worktree = binding["worktree"]
        passed = (
            git(worktree, "rev-parse", "HEAD") == record["commit_sha"]
            and not git(worktree, "status", "--porcelain")
        )
        merged = _contains(
            binding["path"], record["commit_sha"], f"refs/heads/{binding.get('default_branch', 'main')}"
        )
        return passed, merged

    def _merge_locally(self, task_id):
        """Fast-forward each repository's default branch to its verified task commit."""
        bindings = self.store.snapshot(task_id)["resolved"]["repositories"]
        for record in self.store.db.rows(
            "SELECT * FROM publish_records WHERE task_id=?", (task_id,)
        ):
            binding = bindings[record["repository"]]
            source, sha = Path(binding["path"]), record["commit_sha"]
            default = binding.get("default_branch", "main")
            ref = f"refs/heads/{default}"
            if _contains(source, sha, ref):
                continue
            tip = git(source, "rev-parse", ref)
            if not _contains(source, tip, sha):
                raise DomainError(
                    ErrorCode.POLICY_VIOLATION,
                    f"{default} 브랜치가 작업 시작 후 바뀌어 빠른 병합을 할 수 없습니다. "
                    f"작업 브랜치에 {default}를 반영하고 다시 검증한 뒤 완료해주세요.",
                )
            with self.runtime.safety.lease(f"repository:{binding['common_dir']}"):
                checkout = _checkout_of(source, default)
                if checkout is None:
                    git(source, "update-ref", ref, sha, tip)
                elif git(checkout, "status", "--porcelain", "--untracked-files=no"):
                    raise DomainError(
                        ErrorCode.POLICY_VIOLATION,
                        f"{checkout}에 커밋하지 않은 변경이 있어 {default}에 병합할 수 없습니다. "
                        "변경을 정리한 뒤 다시 완료해주세요.",
                    )
                else:
                    moved = _run_git(checkout, ["merge", "--ff-only", sha])
                    if moved.returncode:
                        lock = _lock_file(checkout, moved.stderr)
                        if lock is None:
                            raise DomainError(
                                ErrorCode.POLICY_VIOLATION,
                                f"{checkout}에서 {default}를 작업 커밋으로 빠르게 옮기지 못했습니다. 저장소 상태를 확인해주세요.",
                            )
                        raise DomainError(
                            ErrorCode.POLICY_VIOLATION,
                            f"{checkout}의 Git 잠금 파일이 남아 기본 브랜치에 병합하지 못했습니다({lock}). "
                            "다른 git 명령이 실행 중이 아닌지 확인한 뒤 그 파일을 지우고 다시 완료하세요.",
                        )

    def _refresh(self, task_id, lease):
        resolved = self.store.snapshot(task_id)["resolved"]
        bindings = resolved["repositories"]
        local = completion_mode(resolved) == "local"
        records = self.store.db.rows("SELECT * FROM publish_records WHERE task_id=?", (task_id,))
        updated = {}
        for record in records:
            binding = bindings[record["repository"]]
            if local:
                passed, merged = self._local_state(binding, record)
                self._record_review(task_id, lease, record, passed, merged)
                updated[record["repository"]] = {"passed": passed, "merged": merged}
                continue
            view = json.loads(
                self._gh(
                    binding["worktree"],
                    [
                        "pr",
                        "view",
                        record["pr_number"],
                        "--json",
                        "headRefOid,state,statusCheckRollup",
                    ],
                )
            )
            checks = view.get("statusCheckRollup") or []
            required = set(binding.get("required_ci_checks", []))
            results = {
                check.get("name", check.get("context")): check.get("conclusion", check.get("state"))
                for check in checks
            }
            passed = bool(required) and all(results.get(name) == "SUCCESS" for name in required)
            passed = passed and view.get("headRefOid") == record["commit_sha"]
            merged = view.get("state") == "MERGED"
            self._record_review(task_id, lease, record, passed, merged)
            updated[record["repository"]] = {"passed": passed, "merged": merged}
        required_repositories = {
            name for name, binding in bindings.items() if binding.get("publish_required", True)
        }
        all_passed = bool(required_repositories) and all(
            updated.get(name, {}).get("passed") for name in required_repositories
        )
        all_merged = all_passed and all(updated[name]["merged"] for name in required_repositories)
        return all_passed, all_merged

    def _record_review(self, task_id, lease, record, passed, merged):
        with self.store.db.transaction() as sql:
            self.store.assert_change_allowed(task_id, sql)
            self.store.assert_lease(sql, lease)
            sql.execute(
                "UPDATE publish_records SET ci_state=?,merge_state=? WHERE id=?",
                (
                    "passed" if passed else "failed",
                    "merged" if merged else "unmerged",
                    record["id"],
                ),
            )
            self.store._event(
                sql,
                task_id,
                "PullRequestReviewed",
                {"publish_id": record["id"], "ci_passed": passed, "merged": merged},
            )

    def review(self, task_id):
        self.store.assert_change_allowed(task_id)
        self.runtime.validate_snapshot_paths(task_id)
        self.runtime.require_flag("publish")
        if not self.store.approved(task_id):
            raise DomainError(ErrorCode.APPROVAL_REQUIRED, "Current publish approvals required.")
        with self.runtime.safety.lease(f"task:{task_id}") as lease:
            passed, merged = self._refresh(task_id, lease)
            task = self.store.task(task_id)
            if passed and task.state == TaskStatus.PR_READY:
                task = self.store.transition(
                    task_id,
                    TaskStatus.USER_REVIEW,
                    TransitionContext(
                        pr_created=True, ci_passed=True, expected_version=task.version
                    ),
                    lease,
                )
            return {
                "task_id": task_id,
                "state": task.state.value,
                "ci_passed": passed,
                "merged": merged,
            }

    def complete(self, task_id, publish_id, actor, clean_worktree=True):
        self.store.assert_change_allowed(task_id)
        self.runtime.validate_snapshot_paths(task_id)
        if not actor:
            raise DomainError(ErrorCode.APPROVAL_REQUIRED, "Explicit local-user approval required.")
        self.runtime.require_flag("publish")
        if not self.store.approved(task_id):
            raise DomainError(ErrorCode.APPROVAL_REQUIRED, "Current publish approvals required.")
        if not self.store.db.rows(
            "SELECT id FROM publish_records WHERE id=? AND task_id=?", (publish_id, task_id)
        ):
            raise DomainError(ErrorCode.INVALID_INPUT, "Unknown publish evidence.")
        local = completion_mode(self.store.snapshot(task_id)["resolved"]) == "local"
        with self.runtime.safety.lease(f"task:{task_id}") as lease:
            passed, merged = self._refresh(task_id, lease)
            if local and passed and not merged:
                # The explicit completion approval is the merge decision for local completion.
                self._merge_locally(task_id)
                passed, merged = self._refresh(task_id, lease)
            if not passed or not merged:
                raise DomainError(
                    ErrorCode.VERIFICATION_FAILED,
                    "게시한 작업 커밋이 바뀌었거나 기본 브랜치에 병합되지 않았습니다. 다시 게시·검증해주세요."
                    if local
                    else "All required repositories need merged PRs and successful named CI checks.",
                )
            task = self.store.task(task_id)
            if task.state == TaskStatus.COMPLETED:
                return {"task_id": task_id, "state": task.state.value}
            if task.state == TaskStatus.PR_READY:
                task = self.store.transition(
                    task_id,
                    TaskStatus.USER_REVIEW,
                    TransitionContext(
                        pr_created=True, ci_passed=True, expected_version=task.version
                    ),
                    lease,
                )
            with self.store.db.transaction() as sql:
                self.store.assert_change_allowed(task_id, sql)
                self.store.assert_lease(sql, lease)
                self.store._event(
                    sql, task_id, "UserApproval", {"actor": actor, "publish_id": publish_id}
                )
            findings = self.store.db.rows(
                "SELECT id FROM findings WHERE task_id=? AND state='open'", (task_id,)
            )
            task = self.store.transition(
                task_id,
                TaskStatus.COMPLETED,
                TransitionContext(
                    user_approved=True,
                    merge_policy_satisfied=True,
                    no_blocking_findings=not findings,
                    expected_version=task.version,
                ),
                lease,
            )
        # Merged code is the new baseline; refresh the code graph outside the task lease.
        from agent_dev.adapters import code_graph

        result = {
            "task_id": task_id,
            "state": task.state.value,
            "code_graph": code_graph.refresh(self.runtime.project_root),
        }
        if clean_worktree:
            # Same rules as `devroster worktree prune`: only merged work with nothing
            # uncommitted goes; anything else stays with its reason.
            from agent_dev.adapters.worktrees import cleanup

            try:
                done = cleanup(self.store, self.runtime.safety, task_id=task_id, apply=True)
                result["worktrees"] = [
                    {"repository": row["repository"], "result": row.get("result", "kept"), "reason": row["reason"]}
                    for row in done["worktrees"]
                ]
            except (DomainError, OSError) as error:
                result["worktrees"] = [{"result": "kept", "reason": f"정리하지 못했습니다: {error}"}]
        return result
