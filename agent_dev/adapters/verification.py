"""Approved argument-array verification, bounded to registered worktrees."""

import json
import subprocess
from dataclasses import replace
from pathlib import Path

from agent_dev.adapters import gate_sandbox, honeytoken_checks, launchd_watch
from agent_dev.adapters.bounded_process import run_bounded
from agent_dev.adapters.pytest_attestation import observe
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
from agent_dev.domain.test_evidence import EVIDENCE_TEXT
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
                raise DomainError(ErrorCode.POLICY_VIOLATION, "작업 단계가 아직 끝나지 않았습니다.")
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
            self.repository.event(task_id, "HookRun", {"event": "before_verify", "results": ai_hooks.recorded(ran)})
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
                    ErrorCode.POLICY_VIOLATION, "검증할 저장소를 먼저 등록하세요."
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
                    ErrorCode.INVALID_INPUT, "검증 명령이나 실행 폴더가 안전하지 않습니다. 등록된 검사 명령과 폴더를 확인하세요."
                )
            try:
                with observe(
                    command,
                    process_env,
                    root,
                    cwd,
                    source_roots=[b["worktree"] for b in bindings.values()],
                ) as (gate_env, read_observations, places):
                    timeout = max(1, int(item.get("timeout_seconds", 900)))
                    # The observation plugin read, its output written, in the CLI folder (T-159).
                    spec = sandbox(item.get("network") is True, timeout, **places, **gate_sandbox.local_ports_of(item))
                    wrapped = gate_sandbox.wrap(command, spec, env=gate_env, cwd=cwd)
                    isolations[item["name"]] = wrapped.isolation
                    with launchd_watch.watched(wrapped, "gate"):  # releases the cache (T-111), then the watch ends
                        process = run_bounded(
                            wrapped.argv, cwd=cwd, env=gate_env, timeout=timeout,
                            limit=2_000_000, tail=12000, cpu_seconds=spec.cpu_seconds,
                            watch_parent=True,  # the gate ends if DevRoster is killed (T-39, D17)
                            keep=wrapped.held,
                        )
                    code = 125 if process.overflow else process.returncode
                    observations[item["name"]] = read_observations(code)
                evidence = process.output.decode("utf-8", errors="replace")
                honeytoken_checks.note(evidence, "gate_output")  # T-143 D16: recorded, then masked
                evidence = redact(evidence, self.repository.secrets)
                if process.truncated:
                    evidence = EVIDENCE_TEXT["output_truncated"] + "\n" + evidence
                if process.overflow:
                    evidence = EVIDENCE_TEXT["output_limit"] + "\n" + evidence
                evidence = gate_sandbox.with_evidence(evidence, wrapped.isolation, code != 0)
            except subprocess.TimeoutExpired:
                code, evidence = 124, _fixed("timeout", isolations.get(item["name"]))
            except OSError:
                code, evidence = 127, _fixed("unavailable", isolations.get(item["name"]))
            except DomainError as exc:
                if isinstance(exc, gate_sandbox.SandboxUnavailable) or exc.code != ErrorCode.CAPABILITY_UNAVAILABLE:
                    raise  # "require" that cannot be met is never a 126 gate result (T-60)
                code, evidence = 126, _fixed("cleanup_unproven", isolations.get(item["name"]))
            results.append(
                GateResult(item["name"], code == 0, item.get("required", True), code, evidence)
            )
        if len({result.gate for result in results}) != len(results):
            raise DomainError(ErrorCode.INVALID_INPUT, "검사 이름이 중복됩니다.")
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
                    "source_unchanged", False, True, None, EVIDENCE_TEXT["source_changed"]
                )
            )
        if commit_fingerprint(bindings) != source_commits:
            results.append(
                GateResult(
                    "commit_unchanged", False, True, None, EVIDENCE_TEXT["commit_changed"]
                )
            )
        if not self.repository.approved(task_id):
            raise DomainError(
                ErrorCode.APPROVAL_REQUIRED, "검증 중에 승인이 무효가 되었습니다. 바뀐 내용을 확인하고 다시 승인하세요."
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
                        ErrorCode.POLICY_VIOLATION, "검증 보고서 경로가 출력 폴더 밖을 가리킵니다."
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
                        ErrorCode.POLICY_VIOLATION, "검증 기록 포인터가 출력 폴더 밖을 가리킵니다."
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


def _fixed(name, isolation) -> str:
    """DevRoster's own text for a gate that never finished keeps that gate's isolation line too
    (T-200 D6), never a hint. Only the gate's own record: a failed wrap leaves none."""
    return gate_sandbox.with_evidence(EVIDENCE_TEXT[name], isolation, False)


def _isolation(isolations, gate) -> dict:
    """{"isolation": ...} for a gate that ran with isolation on (nothing for "off": unchanged)."""
    value = isolations.get(gate)
    return {"isolation": value} if value and value.get("state") != "off" else {}
