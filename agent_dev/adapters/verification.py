"""Approved argument-array verification, bounded to registered worktrees."""

import json
import os
import stat
import subprocess
import sys
import tempfile
from dataclasses import replace
from pathlib import Path

if sys.platform != "win32":  # Windows: no observation folder is bound there
    import grp

from agent_dev.adapters import gate_sandbox
from agent_dev.adapters.bounded_process import run_bounded
from agent_dev.adapters.pytest_attestation import observe, observed_folder
from agent_dev.adapters.sandbox_paths import under, worktree_problem
from agent_dev.adapters.state.sqlite.store import identifier
from agent_dev.adapters.worktrees import (
    changed_repositories,
    commit_fingerprint,
    evidence_digest,
    skipped_gate_evidence,
)
from agent_dev.domain.content import digest, redact
from agent_dev.domain.contracts import GateResult, aggregate_gates
from agent_dev.domain.errors import DomainError, ErrorCode
from agent_dev.domain.status import TaskStatus
from agent_dev.domain.transitions import TransitionContext, transition_task


class VerificationAdapter:
    def __init__(self, repository, artifacts=None, config_root=None):
        self.repository, self.artifacts = repository, artifacts
        self.config_root = config_root

    def stored_result(self, task_id, task):
        """The result of the verification that already ended this task's verifying state, when a
        retry asks again (T-54, D10): its process stopped after the result was committed and
        before the command was marked done. Only while that verification made the task's latest
        state change, its state still matches the result, and the verified source and commands
        are unchanged. The gates are not run again; ``reused`` says so."""
        db = self.repository.db
        runs = db.rows("SELECT * FROM verification_runs WHERE task_id=? ORDER BY created_at DESC, rowid DESC LIMIT 1", (task_id,))
        if not runs:
            return None
        run = runs[0]
        passed = run["state"] == "passed"
        if task.state != (TaskStatus.PR_READY if passed else TaskStatus.BLOCKED):
            return None
        events = db.rows(
            "SELECT kind,payload_json FROM events WHERE aggregate_id=? AND kind IN ('TaskStateChanged','VerificationFinished') "
            "ORDER BY version DESC LIMIT 2",
            (task_id,),
        )
        if (
            len(events) != 2
            or events[0]["kind"] != "TaskStateChanged"
            or events[1]["kind"] != "VerificationFinished"
            or json.loads(events[1]["payload_json"]).get("run_id") != run["id"]
        ):
            return None
        resolved = self.repository.snapshot(task_id)["resolved"]
        commands = resolved.get("verification", {}).get("commands", [])
        bindings = resolved.get("repositories", {})
        if run["policy_digest"] != digest({"commands": commands, "source": evidence_digest(bindings)}):
            return None
        gates = db.rows("SELECT gate,passed FROM verification_results WHERE run_id=? ORDER BY rowid", (run["id"],))
        linked = 0
        if passed:
            from agent_dev.adapters.traceability import link_criteria_tests

            try:
                linked = link_criteria_tests(db, task_id, run["id"])
            except (DomainError, ValueError, KeyError):
                linked = 0
        return {
            "task_id": task_id,
            "run_id": run["id"],
            "passed": passed,
            "state": task.state.value,
            "gates": [{"gate": g["gate"], "passed": bool(g["passed"])} for g in gates],
            "requirement_links": linked,
            "reused": True,
        }

    def verify(self, task_id: str, lease: dict) -> dict:
        self.repository.assert_change_allowed(task_id)
        task = self.repository.task(task_id)
        if task.state != TaskStatus.VERIFYING:
            stored = self.stored_result(task_id, task)
            if stored is None:
                raise DomainError(ErrorCode.POLICY_VIOLATION, "Task phases have not completed.")
            return stored
        resolved = self.repository.snapshot(task_id)["resolved"]
        from agent_dev.adapters.environment import process_environment
        from agent_dev.adapters.process_launcher import environment

        keys = resolved.get("environment_keys", [])
        # Gates run project code: the "check" policy, never the user's whole shell (S-04).
        process_env = environment(
            "check",
            allowed=keys,
            source=process_environment(self.config_root, keys) if self.config_root else None,
        )
        bindings = resolved.get("repositories", {})
        commands = resolved.get("verification", {}).get("commands", [])
        sandbox = gate_sandbox.spec_maker(self.repository, self.config_root, resolved, bindings)
        gate_sandbox.require_available(sandbox(False, 900))  # before any hook or gate runs (T-60, D8)
        isolations = {}
        before = evidence_digest(bindings)
        source_commits = commit_fingerprint(bindings)
        results = []
        observations = {}
        bundle = resolved.get("project_hooks")
        if bundle and "before_verify" in bundle.get("events", {}):
            from agent_dev.adapters import ai_hooks

            cwd = next(iter(bindings.values()))["worktree"] if bindings else bundle["root"]
            ran = ai_hooks.run(
                "before_verify", bundle, bundle["root"], cwd, {"task_id": task_id}, self.repository.secrets,
                config_root=self.config_root,  # without one, snapshot hooks never run (T-94)
                sandbox=gate_sandbox.spec_maker(self.repository, self.config_root, resolved, bindings, kind="hook"),
            )
            self.repository.event(task_id, "HookRun", {"event": "before_verify", "results": ran})
            # A failing before_verify hook is a failed required gate.
            for row in ran:
                results.append(
                    GateResult("hook:" + row["name"], row["ok"], True, row["exit_code"], row["output"])
                )
        # "changed" skips gates of repositories this task did not touch.
        changed = (
            changed_repositories(bindings)
            if resolved.get("verification", {}).get("scope") == "changed"
            else None
        )
        for item in commands:
            binding = bindings.get(item.get("repository"))
            if binding is None:
                raise DomainError(
                    ErrorCode.POLICY_VIOLATION, "Verification repository must be registered."
                )
            if changed is not None and item["repository"] not in changed:
                evidence = skipped_gate_evidence(item["repository"], binding)
                results.append(
                    GateResult(item["name"], True, item.get("required", True), None, evidence, "skipped_scope")
                )
                continue
            root = Path(binding["worktree"]).resolve()
            cwd = (root / item.get("cwd", ".")).resolve()
            command = item.get("command")
            if (
                not cwd.is_relative_to(root)
                or not isinstance(command, list)
                or not command
                or any(not isinstance(arg, str) for arg in command)
            ):
                raise DomainError(
                    ErrorCode.INVALID_INPUT, "Unsafe verification command or directory."
                )
            try:
                with observe(
                    command,
                    process_env,
                    root,
                    cwd,
                    source_roots=[b["worktree"] for b in bindings.values()],
                ) as (gate_env, read_observations):
                    timeout = max(1, int(item.get("timeout_seconds", 900)))
                    spec = with_observation(sandbox(item.get("network") is True, timeout), gate_env)
                    wrapped = gate_sandbox.wrap(command, spec, env=gate_env, cwd=cwd)
                    isolations[item["name"]] = wrapped.isolation
                    try:
                        process = run_bounded(
                            wrapped.argv, cwd=cwd, env=gate_env, timeout=timeout,
                            limit=2_000_000, tail=12000, cpu_seconds=spec.cpu_seconds,
                            watch_parent=True,  # the gate ends if DevRoster is killed (T-39, D17)
                            keep=wrapped.held,
                        )
                    finally:
                        wrapped.release()  # the project cache, held while the gate ran (T-111)
                    code = 125 if process.overflow else process.returncode
                    observations[item["name"]] = read_observations(code)
                evidence = redact(
                    process.output.decode("utf-8", errors="replace"), self.repository.secrets
                )
                if process.truncated:
                    evidence = "[Output truncated; last 12000 bytes retained.]\n" + evidence
                if process.overflow:
                    evidence = "Verification output limit exceeded (2000000 bytes).\n" + evidence
                evidence = gate_sandbox.with_evidence(evidence, wrapped.isolation, code != 0)
            except subprocess.TimeoutExpired:
                code, evidence = 124, "Verification timeout."
            except OSError:
                code, evidence = 127, "Verification executable unavailable."
            except DomainError as exc:
                if isinstance(exc, gate_sandbox.SandboxUnavailable) or exc.code != ErrorCode.CAPABILITY_UNAVAILABLE:
                    raise  # "require" that cannot be met is never a 126 gate result (T-60)
                code, evidence = 126, "Verification process cleanup could not be proven."
            results.append(
                GateResult(item["name"], code == 0, item.get("required", True), code, evidence)
            )
        if len({result.gate for result in results}) != len(results):
            raise DomainError(ErrorCode.INVALID_INPUT, "Duplicate verification gate name.")
        # Required names are part of the approved policy. Missing results fail closed.
        required_gates = set(resolved.get("verification", {}).get("required_gates", []))
        results = [
            replace(result, required=True) if result.gate in required_gates else result
            for result in results
        ]
        for missing in required_gates - {result.gate for result in results}:
            results.append(GateResult(missing, False, True, None, "Required gate missing."))
        if evidence_digest(bindings) != before:
            results.append(
                GateResult(
                    "source_unchanged", False, True, None, "Verification changed executable source."
                )
            )
        if commit_fingerprint(bindings) != source_commits:
            results.append(
                GateResult(
                    "commit_unchanged", False, True, None, "Verification changed Git revision."
                )
            )
        if not self.repository.approved(task_id):
            raise DomainError(
                ErrorCode.APPROVAL_REQUIRED, "Approvals invalidated during verification."
            )
        passed = aggregate_gates(results)
        run_id = identifier()
        with self.repository.db.transaction() as connection:
            self.repository.assert_change_allowed(task_id, connection)
            self.repository.assert_lease(connection, lease)
            self.repository._task_lease(task_id, lease)
            connection.execute(
                "INSERT INTO verification_runs VALUES(?,?,?,?,?)",
                (
                    run_id,
                    task_id,
                    "passed" if passed else "failed",
                    digest({"commands": commands, "source": before}),
                    self.repository.clock(),
                ),
            )
            for result in results:
                connection.execute(
                    "INSERT INTO verification_results VALUES(?,?,?,?,?,?,?)",
                    (
                        identifier(),
                        run_id,
                        result.gate,
                        result.passed,
                        result.required,
                        result.exit_code,
                        self.repository._json(
                            {"text": result.evidence, **({"status": result.status} if result.status else {}),
                             **_isolation(isolations, result.gate)}
                        ),
                    ),
                )
            self.repository._event(
                connection, task_id, "VerificationFinished", {"run_id": run_id, "passed": passed}
            )
            if self.artifacts is not None:
                from agent_dev.domain.content import content_digest

                directory = self.artifacts.directory(task_id)
                path = (directory / "verification" / (run_id + "-report.md")).resolve()
                if not path.is_relative_to(self.artifacts.root):
                    raise DomainError(
                        ErrorCode.POLICY_VIOLATION, "Verification report escaped output root."
                    )
                report = "# Verification report\n\n" + self.repository._json(
                    {
                        "run_id": run_id,
                        "passed": passed,
                        "snapshot_digest": self.repository.snapshot(task_id)["digest"],
                        "source_digest": before,
                        "source_commits": source_commits,
                        "policy_digest": digest({"commands": commands, "source": before}),
                        "gates": [
                            {
                                "name": r.gate,
                                "passed": r.passed,
                                "required": r.required,
                                "exit_code": r.exit_code,
                                "evidence": r.evidence,
                                "test_results": observations.get(r.gate),
                                **_isolation(isolations, r.gate),
                            }
                            for r in results
                        ],
                    }
                )
                path.parent.mkdir(exist_ok=True)
                payload = report.encode("utf-8")
                path.write_bytes(payload)
                path.chmod(0o600)
                owner = connection.execute(
                    "SELECT id FROM phase_attempts WHERE task_id=? AND state='passed' ORDER BY started_at DESC LIMIT 1",
                    (task_id,),
                ).fetchone()
                connection.execute(
                    "INSERT INTO artifacts VALUES(?,?,?,?,?,?,?,?,?)",
                    (
                        identifier(),
                        task.project_id,
                        task_id,
                        owner[0] if owner else None,
                        str(path.relative_to(self.artifacts.root)),
                        content_digest(payload),
                        "verification",
                        "trusted_gate_result",
                        self.repository.clock(),
                    ),
                )
                latest = (directory / "verification-report.md").resolve()
                if not latest.is_relative_to(self.artifacts.root):
                    raise DomainError(
                        ErrorCode.POLICY_VIOLATION, "Verification pointer escaped output root."
                    )
                latest.write_bytes(payload)
            row = connection.execute("SELECT * FROM tasks WHERE id=?", (task_id,)).fetchone()
            target = TaskStatus.PR_READY if passed else TaskStatus.BLOCKED
            transition_task(
                TaskStatus(row["state"]),
                target,
                TransitionContext(
                    verification_passed=passed,
                    expected_version=task.version,
                    current_version=row["version"],
                ),
            )
            connection.execute(
                "UPDATE tasks SET state=?,version=version+1 WHERE id=?", (target.value, task_id)
            )
            self.repository._event(
                connection, task_id, "TaskStateChanged", {"from": row["state"], "to": target.value}
            )
            if passed:
                connection.execute(
                    "UPDATE findings SET state='resolved' WHERE task_id=? AND state='open'",
                    (task_id,),
                )
        linked = 0
        if passed:
            from agent_dev.adapters.traceability import link_criteria_tests

            try:
                linked = link_criteria_tests(self.repository.db, task_id, run_id)
            except (DomainError, ValueError, KeyError):
                linked = 0  # Requirement links are evidence, never a verification gate.
        return {
            "task_id": task_id,
            "run_id": run_id,
            "passed": passed,
            "state": target.value,
            "gates": [{"gate": r.gate, "passed": r.passed} for r in results],
            "requirement_links": linked,
        }


def _isolation(isolations, gate) -> dict:
    """{"isolation": ...} for a gate that ran with isolation on (nothing for "off": unchanged)."""
    value = isolations.get(gate)
    return {"isolation": value} if value and value.get("state") != "off" else {}


def with_observation(spec, env, platform=None):
    """Linux: the gate's isolation with the folder ``observe`` made for it bound in, since the
    sandbox's own /tmp hides it (T-110). macOS writes it where it is. A folder the command can
    already reach is not added; one that is not a real folder of this user any more (replaced by
    a link from inside another command) refuses the gate instead of opening where it points."""
    plugin = observed_folder(env)
    if not plugin or not (platform or sys.platform).startswith("linux"):
        return spec
    if any(under(plugin, place) for place in (*spec.writable, *spec.reopen, spec.cache) if place):
        return spec
    if os.path.dirname(plugin) != tempfile.gettempdir():  # only the folder observe makes there
        return replace(spec, refused=spec.refused or f"{plugin}: 정해진 위치 밖")
    why = worktree_problem(plugin) or ("" if os.path.isdir(plugin) and not os.path.islink(plugin) else "폴더가 아님")
    if why and _linked(plugin):  # said as what it is (a TMPDIR through a link)
        why = OBSERVED_LINK
    why = why or _outside_tmp(os.path.dirname(plugin)) or _shared_parent(os.path.dirname(plugin))
    if why:
        return replace(spec, refused=spec.refused or f"{plugin}: {why}")
    # Still a gap: a process of this user outside every isolation could swap the folder between this
    # check and bwrap's bind of it by path (documented, T-111).
    return replace(spec, writable=(*spec.writable, plugin))


OBSERVED_LINK = "pytest 관찰 폴더(임시 폴더 TMPDIR) 경로에 링크가 있음 — TMPDIR을 링크 없는 실제 경로로 지정하세요"


def _linked(path) -> bool:
    """A link at ``path`` or on its way (the folders above it)."""
    return any(os.path.islink(p) for p in (path, *Path(path).parents) if str(p) != "/")


TMP_ROOTS = ("/tmp", "/private/tmp")  # the host's /tmp, which no isolated command reaches (each has its own)
OBSERVED_OUTSIDE_TMP = ("pytest 관찰 폴더가 /tmp 밖(TMPDIR)에 있음 — 다른 격리 명령이 쓸 수 있는 곳이라 열지 않습니다. "
                        "TMPDIR을 /tmp 아래로 지정하세요")  # fmt: skip


def _outside_tmp(parent) -> str:
    """Linux (T-111): only under the host's /tmp, which no isolated command reaches (each has its
    own /tmp); a folder elsewhere outside the home is written by other isolated commands, which
    could swap the observation folder for a link between this check and bwrap's bind."""
    real = os.path.realpath(parent)
    return "" if any(real == t or real.startswith(t + "/") for t in TMP_ROOTS) else OBSERVED_OUTSIDE_TMP


def _own_group(info) -> bool:
    """This user's folder in this user's own group, which no one else is in."""
    if sys.platform == "win32" or info.st_uid != os.getuid() or info.st_gid != os.getgid():
        return False
    try:
        return not grp.getgrgid(info.st_gid).gr_mem
    except KeyError:
        return False


def _shared_parent(parent) -> str:
    """Why the temporary folder holding the observation folder, or a folder above it up to /tmp,
    may not be trusted (T-111): another user's (they could replace it whatever its sticky bit), or
    writable by others without the sticky bit (they could rename it away). Group-writable is fine
    only for this user's own folder in this user's own group with no other member (umask 002 with
    a user private group). '' when trusted."""
    getuid = getattr(os, "getuid", None)
    folder = os.path.realpath(parent)
    while True:
        try:
            info = os.stat(folder)
        except OSError as exc:
            return f"임시 폴더를 확인하지 못함: {exc.strerror or exc}"
        if getuid is not None and info.st_uid not in (0, getuid()):
            return "임시 폴더(TMPDIR)가 다른 사용자 소유"
        shared = info.st_mode & stat.S_IWOTH or (info.st_mode & stat.S_IWGRP and not _own_group(info))
        if shared and not info.st_mode & stat.S_ISVTX:
            return "임시 폴더(TMPDIR)를 다른 사용자가 쓸 수 있고 sticky 비트가 없음"
        if folder in TMP_ROOTS or os.path.dirname(folder) == folder:
            return ""
        folder = os.path.dirname(folder)

