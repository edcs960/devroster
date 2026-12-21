import json
import subprocess
from pathlib import Path

from agent_dev.adapters import git_store, honeytoken_checks, launchd_watch, safe_write
from agent_dev.domain.errors import DomainError, ErrorCode
from agent_dev.domain.test_evidence import EVIDENCE_TEXT, LEGACY_EVIDENCE


class SnapshotPhaseCatalog:
    def __init__(self, repository, project_root: Path):
        self.repository, self.project_root = repository, Path(project_root).resolve()

    def phases(self, task):
        resolved = self.repository.snapshot(task.task_id)["resolved"]
        phases = resolved.get("phases", [])
        if not phases or any(
            not isinstance(p, dict)
            or not isinstance(p.get("id"), str)
            or not p["id"]
            or Path(p["id"]).name != p["id"]
            or p["id"] in {".", ".."}
            or not isinstance(p.get("capabilities", []), list)
            or any(not isinstance(c, str) for c in p.get("capabilities", []))
            for p in phases
        ):
            raise DomainError(ErrorCode.INVALID_INPUT, "승인된 단계 목록이 필요합니다.")
        if len({phase["id"] for phase in phases}) != len(phases):
            raise DomainError(ErrorCode.INVALID_INPUT, "단계 ID가 중복됩니다.")
        from agent_dev.domain.role_policy import legacy_role, policy

        result = []
        for phase in phases:
            requested = set(phase.get("capabilities", ["code.read"]))
            authority = policy(legacy_role(phase))
            caps = requested & set(authority["capabilities"])
            if requested == {"text.generate"} and authority["mode"] != "code":
                caps = requested
            result.append((phase["id"], frozenset(caps or {"code.read"})))
        return result

    def preflight(self, task):
        resolved = self.repository.snapshot(task.task_id)["resolved"]
        if not resolved.get("workflow_graph") or resolved.get("workflow_legacy", False):
            self.phases(task)
        resolved = self.repository.snapshot(task.task_id)["resolved"]
        repositories = resolved.get("repositories", {})
        return bool(repositories) and all(
            Path(binding["worktree"]).is_dir() and (Path(binding["worktree"]) / ".git").exists()
            for binding in repositories.values()
        )

    def verify_node(self, task_id, gate_ids, lease):
        """Execute registered gates, recording real evidence before advancing the DAG."""
        self.repository.assert_change_allowed(task_id)
        import subprocess

        from agent_dev.adapters.worktrees import (
            changed_repositories,
            commit_fingerprint,
            evidence_digest,
            skipped_gate_evidence,
        )
        from agent_dev.domain.content import redact

        resolved = self.repository.snapshot(task_id)["resolved"]
        from agent_dev.adapters.environment import process_environment
        from agent_dev.adapters.process_launcher import environment

        keys = resolved.get("environment_keys", [])
        process_env = environment(
            "check", allowed=keys, source=process_environment(self.project_root, keys)
        )
        commands = resolved.get("verification", {}).get("commands", [])
        selected = [c for c in commands if not gate_ids or c["name"] in gate_ids]
        missing = set(gate_ids) - {c["name"] for c in selected}
        results = [
            {"gate": name, "passed": False, "exit_code": None, "evidence": "Required gate missing."}
            for name in sorted(missing)
        ]
        # Row index -> what its repeat key is computed from: DevRoster's own fixed evidence as the pre-T-107
        # English, masked as it was then (D18); a gate's {"text", "cut"} (T-200). Returned, never recorded.
        basis = {}
        bindings = resolved.get("repositories", {})
        from agent_dev.adapters import gate_sandbox

        sandbox = gate_sandbox.spec_maker(self.repository, self.project_root, resolved, bindings)
        gate_sandbox.require_available(sandbox(False, 900))  # before any gate runs (T-60, D8)
        before = evidence_digest(bindings)
        # Like final verification: a gate must not move HEAD either (D-19), not only file bytes.
        commits_before = commit_fingerprint(bindings)
        changed = (
            changed_repositories(bindings)
            if resolved.get("verification", {}).get("scope") == "changed"
            else None
        )
        for item in selected:
            binding = bindings.get(item.get("repository"))
            if not binding:
                raise DomainError(
                    ErrorCode.POLICY_VIOLATION, "검증할 저장소를 먼저 등록하세요."
                )
            if changed is not None and item["repository"] not in changed:
                results.append(
                    {
                        "gate": item["name"],
                        "passed": True,
                        "required": item.get("required", True),
                        "exit_code": None,
                        "evidence": skipped_gate_evidence(item["repository"], binding),
                    }
                )
                continue
            root = Path(binding["worktree"]).resolve()
            cwd = (root / item.get("cwd", ".")).resolve()
            args = item.get("command")
            if (
                not cwd.is_relative_to(root)
                or not isinstance(args, list)
                or not args
                or any(not isinstance(a, str) for a in args)
            ):
                raise DomainError(ErrorCode.INVALID_INPUT, "등록된 검사 명령이 안전하지 않습니다.")
            isolation, fixed = None, ""
            try:
                from agent_dev.adapters.guarded_verification import run_gate
                timeout = min(900, max(1, int(item.get("timeout_seconds", 900))))
                spec = sandbox(item.get("network") is True, timeout, **gate_sandbox.local_ports_of(item))
                wrapped = gate_sandbox.wrap(args, spec, env=process_env, cwd=cwd)
                isolation = wrapped.isolation
                with launchd_watch.watched(wrapped, "phase"):  # releases the cache (T-111), then the watch ends
                    code, raw, cut = run_gate(wrapped.argv, cwd, process_env, timeout, self.repository.db.path, lease,
                                              cpu_seconds=spec.cpu_seconds, keep=wrapped.held)  # fmt: skip
                text = gate_sandbox.with_evidence(raw, isolation, code != 0)  # output it produced only
                basis[len(results)] = {"text": redact(raw, self.repository.secrets), "cut": cut}  # T-200: before DevRoster's lines
            except subprocess.TimeoutExpired:
                code, fixed, text = 124, "timeout", gate_sandbox.with_evidence(EVIDENCE_TEXT["timeout"], isolation, False)
            except OSError:
                code, fixed, text = 127, "unavailable", gate_sandbox.with_evidence(EVIDENCE_TEXT["unavailable"], isolation, False)
            if fixed:
                basis[len(results)] = redact(LEGACY_EVIDENCE[fixed], self.repository.secrets)
            honeytoken_checks.note(text, "gate_output")  # T-143 D16: recorded, then masked below
            results.append(
                {
                    "gate": item["name"],
                    "passed": code == 0,
                    "required": item.get("required", True),
                    "exit_code": code,
                    "evidence": redact(text, self.repository.secrets),
                    **({"isolation": isolation} if isolation and isolation.get("state") != "off" else {}),
                }
            )
        required_gates = set(resolved.get("verification", {}).get("required_gates", []))
        required_for_node = required_gates if not gate_ids else set(gate_ids) & required_gates
        for result in results:
            if result["gate"] in required_for_node:
                result["required"] = True
        present = {result["gate"] for result in results}
        for missing in sorted(required_for_node - present):
            results.append(
                {
                    "gate": missing,
                    "passed": False,
                    "required": True,
                    "exit_code": None,
                    "evidence": "Required gate missing.",
                }
            )
        if len({c["name"] for c in commands}) != len(commands):
            raise DomainError(ErrorCode.INVALID_INPUT, "검사 이름이 중복됩니다.")
        if evidence_digest(bindings) != before:
            basis[len(results)] = LEGACY_EVIDENCE["source_modified"]
            results.append(
                {
                    "gate": "source_unchanged",
                    "passed": False,
                    "required": True,
                    "evidence": EVIDENCE_TEXT["source_modified"],
                }
            )
        if commit_fingerprint(bindings) != commits_before:
            basis[len(results)] = LEGACY_EVIDENCE["commit_changed"]
            results.append(
                {
                    "gate": "commit_unchanged",
                    "passed": False,
                    "required": True,
                    "evidence": EVIDENCE_TEXT["commit_changed"],
                }
            )
        passed = bool(results) and all(r["passed"] for r in results if r.get("required", True))
        with self.repository.db.transaction() as sql:
            self.repository.assert_change_allowed(task_id, sql)
            self.repository.assert_lease(sql, lease)
            self.repository._task_lease(task_id, lease)
            self.repository._event(
                sql, task_id, "WorkflowVerificationFinished", {"passed": passed, "gates": results}
            )
        # Where the work folder stood when the gates ran: a failure with the same value as the
        # previous one means nothing changed in between (T-45).
        return {"passed": passed, "gates": results, "source_state": before, "repeat_basis": basis}

    def source_state(self, task_id):
        """What verification sees of the work folders (T-45: did a retry change anything)."""
        from agent_dev.adapters import worktrees

        return worktrees.evidence_digest(self.repository.snapshot(task_id)["resolved"].get("repositories", {}))

    def role_before(self, task_id, node_id):
        from agent_dev.adapters.role_execution import capture

        # With the Git-ignored part (T-31): too many ignored items stop here, before the AI call.
        return capture(self.repository.snapshot(task_id)["resolved"].get("repositories", {}), ignored=True)

    def save_baseline(self, task_id, node_id, attempt_id, before, session=False, repair=False, node_ids=None):
        """Where this attempt started, so what it leaves behind can be checked or undone later.

        A session's baseline has its own name: the crash check judges one node's policy and
        must not read it as that node's baseline.
        """
        from agent_dev.adapters.role_execution import save_baseline

        if before is None:
            return
        resolved = self.repository.snapshot(task_id)["resolved"]
        bindings = resolved.get("repositories", {})
        key = attempt_id + ("-session" if session else "-repair" if repair else "")
        policy, module = self.direct_policy(resolved, node_ids or [node_id], session=session, repair=repair)
        try:
            save_baseline(bindings, key, before, {"policy": policy, "module": module, "node_id": node_id})
        except (OSError, ValueError, subprocess.SubprocessError) as exc:
            # Without a baseline what this attempt leaves could not be checked after an error, so
            # the role does not run (T-31, D9).
            self.repository.event(task_id, "AttemptBaselineSkipped", {"attempt_id": attempt_id, "node_id": node_id})
            raise DomainError(
                ErrorCode.POLICY_VIOLATION,
                f"이 단계가 시작한 상태를 저장하지 못해 AI 역할을 실행하지 않았습니다: {type(exc).__name__}. "
                "작업 폴더 옆 .attempts 폴더의 쓰기 권한과 디스크 공간을 확인한 뒤 이어서 실행하세요.",
            ) from None
        # Its order among the task's baselines (event versions survive restarts, T-31 part 2).
        self.repository.event(
            task_id, "AttemptBaselineSaved",
            {"baseline": key, "attempt_id": attempt_id, "node_id": node_id, "parent": attempt_id if repair else None,
             **({"members": list(node_ids or [node_id])} if session else {})},  # its stop report owner (T-170)
        )  # fmt: skip

    def direct_policy(self, resolved, node_ids, session=False, repair=False):
        """(policy, module) a stretch is judged with: the session union, or the node's own policy
        as its direct check applies it (a structured role writes nothing itself), readonly for a
        format repair. The normal check and the recovery check use this one function."""
        from agent_dev.domain.role_policy import session_policy

        nodes = {n["id"]: n for n in (resolved.get("workflow_graph") or {}).get("nodes", [])}
        phases = {p["id"]: p for p in resolved.get("phases", [])}
        modules = {(nodes.get(n) or phases.get(n) or {}).get("module") for n in node_ids} - {None}
        module = next(iter(modules)) if len(modules) == 1 else None
        if repair:
            return {"mode": "readonly", "scopes": []}, module
        if session:
            policies = resolved.get("role_policies", {})
            return session_policy([policies.get(n, {}) for n in node_ids]), module
        policy = self.role_policy(resolved, node_ids[0])
        return (dict(policy, mode="readonly") if policy.get("mode") == "structured" else policy), module

    def role_policy(self, resolved, node_id):
        """The node's role policy (a legacy phase's built from its capabilities)."""
        role_policy = resolved.get("role_policies", {}).get(node_id, {})
        if role_policy:
            return role_policy
        from agent_dev.domain.role_policy import legacy_role, policy

        graph = resolved.get("workflow_graph")
        node = next((n for n in (graph or {}).get("nodes", []) if n["id"] == node_id), {"id": node_id})
        phase = next((p for p in resolved.get("phases", []) if p["id"] == node_id), node)
        paths = resolved.get("allowed_paths", []) or list(
            dict.fromkeys(p for b in resolved.get("repositories", {}).values() for p in b.get("allowed_paths", []))
        )
        role_policy = policy(
            legacy_role(phase),
            project_paths=paths,
            node_paths=phase.get("allowed_paths", []),
            test_paths=resolved.get("test_paths", []),
            document_paths=resolved.get("document_paths", []),
        )
        if role_policy["mode"] == "code" and "code.write" not in phase.get("capabilities", []):
            role_policy["mode"] = "readonly"
        return role_policy

    def _enforce(self, task_id, node_ids, before, role_policy, module, session=False):
        """``enforce``, and a refusal is recorded so the next run can put those files back."""
        from agent_dev.adapters.ignored_watch import IgnoredChangesRefused, encode_held
        from agent_dev.adapters.role_execution import (
            enforce,
            has_baseline,
            refused_changes,
        )

        bindings = self.repository.snapshot(task_id)["resolved"].get("repositories", {})
        attempt_id, key = self._baseline_key(task_id, node_ids, session)
        reverts = bool(key) and has_baseline(bindings, key)
        report: dict = {}
        # Every hold and check of one judgement is written in one transaction: a crash in the middle
        # never leaves a stretch marked checked without its holds (or the other way round).
        try:
            after = enforce(bindings, before, role_policy, module, reverts=reverts, report=report)
        except IgnoredChangesRefused as refusal:
            events = []
            if refusal.held:
                events.append(("IgnoredChangesHeld",
                               {"baseline": key, "node_id": node_ids[0], "held": encode_held(refusal.held)}))  # fmt: skip
            if refusal.git:
                self.record_events(task_id, events)
                raise  # no git command runs until the Git files are back (T-31)
            refused = refused_changes(bindings, before, role_policy, module)
            events += self._hold_events(node_ids[0], attempt_id, key if reverts else None, before, refused)
            if refusal.complete:
                events += self._checked_events(key, before, refusal.removed)
            self.record_events(task_id, events)
            raise
        except DomainError:
            refused = refused_changes(bindings, before, role_policy, module)
            events = self._hold_events(node_ids[0], attempt_id, key if reverts else None, before, refused)
            self.record_events(task_id, events + self._checked_events(key, before, {}))  # judged: the holds undo it
            raise
        self.record_events(task_id, self._checked_events(key, before, report.get("removed", {}), after))
        return after, reverts

    def _hold_events(self, node_id, attempt_id, baseline, before, refused):
        from agent_dev.adapters.role_execution import refused_hold

        return [("RefusedChangesHeld", refused_hold(node_id, attempt_id, baseline, before, refused))] if refused else []

    def _checked(self, task_id, key, before, removed):
        self.record_events(task_id, self._checked_events(key, before, removed))

    def _checked_events(self, key, before, removed, after=None):
        """This baseline (and its format repair's) was judged; what was removed (first 50) and,
        when the whole check passed (``after``), what the role changed (first 50, T-170)."""
        from agent_dev.adapters.role_execution import IGNORED, changed_names

        if not isinstance(before, dict) or IGNORED not in before:
            return []
        # A file name need not be UTF-8: stored as text Python can always encode.
        items = [
            f"{name}:{path}".encode("utf-8", "replace").decode("utf-8")
            for name, paths in (removed or {}).items() for path in paths
        ]  # fmt: skip
        # The node's check covers its whole start: the attempt and a format repair's stretch (the
        # repair was refused right away when it changed files).
        changed = changed_names(before, after) if after is not None else None
        return [
            ("AttemptChangesChecked", {"baseline": baseline, "removed": items[:50], "removed_count": len(items),
                                       **({"changed": changed[:50], "changed_count": len(changed)} if changed is not None and baseline == key else {})})
            for baseline in [key] + ([f"{key}-repair"] if key and not key.endswith(("-session", "-repair")) else [])
        ]  # fmt: skip

    def _baseline_key(self, task_id, node_ids, session=False):
        """(attempt id, baseline name) of the attempt that is running one of ``node_ids``."""
        rows = self.repository.db.rows(
            "SELECT id,phase_id FROM phase_attempts WHERE task_id=? AND state='running' "
            "ORDER BY started_at DESC, id DESC",
            (task_id,),
        )
        attempt_id = next((r["id"] for r in rows if r["phase_id"] in node_ids), None)
        return attempt_id, attempt_id + ("-session" if session else "") if attempt_id else None

    def _hold_refused(self, task_id, node_id, attempt_id, baseline, before, refused):
        if not refused:
            return
        from agent_dev.adapters.role_execution import refused_hold

        self.repository.event(task_id, "RefusedChangesHeld", refused_hold(node_id, attempt_id, baseline, before, refused))

    def record_events(self, task_id, events):
        """Several events in one transaction: all of them, or none (a recovery is never half
        recorded, so it is judged again whole after a crash)."""
        with self.repository.db.transaction() as sql:
            for kind, payload in events:
                self.repository._event(sql, task_id, kind, payload)

    def settle_held_ignored(self, task_id):
        from agent_dev.adapters.attempt_recovery import settle_held_ignored

        settle_held_ignored(self, task_id)

    def settle_unchecked(self, task_id):
        from agent_dev.adapters.attempt_recovery import settle_unchecked

        settle_unchecked(self, task_id)

    def discard_refused(self, task_id):
        """Put back what an earlier attempt changed outside what its role may change.

        The task stopped when that was found, and it is being run again: without this the
        next attempt would take those files as its starting point and they would stay until
        publish. They are copied aside (.attempts/<attempt>-refused) and restored to where
        that attempt started; changes the role was allowed to make are kept.
        """
        from agent_dev.adapters.role_execution import (
            backup_dir,
            capture,
            load_baseline,
            restore_paths,
            unrestored_why,
        )
        from agent_dev.domain.role_policy import listed

        held, settled = [], set()
        for row in self.repository.db.rows(
            "SELECT version,kind,payload_json FROM events WHERE aggregate_id=? "
            "AND kind LIKE 'RefusedChanges%' ORDER BY version",
            (task_id,),
        ):
            payload = json.loads(row["payload_json"])
            if row["kind"] == "RefusedChangesHeld":
                held.append((row["version"], payload))
            else:
                settled.add(payload.get("held"))
        bindings = self.repository.snapshot(task_id)["resolved"].get("repositories", {})
        for version, payload in held:
            if version in settled:
                continue
            current = capture(bindings)
            left = {}
            for name, paths in payload["paths"].items():
                start = payload["before"].get(name, {})
                now = current.get(name, {})
                # A list in the stored event is the (digest, executable) pair capture returns.
                paths = [p for p in paths if now.get(p) != (tuple(start[p]) if start.get(p) else None)]
                if paths and name in bindings:
                    left[name] = paths
            record = {
                "held": version,
                "attempt_id": payload.get("attempt_id"),
                "node_id": payload.get("node_id"),
                "paths": left,
            }
            if not left:
                self.repository.event(task_id, "RefusedChangesNone", record)  # Already put back by hand.
                continue
            names = listed(p for paths in left.values() for p in paths)
            baseline = load_baseline(bindings, payload["baseline"]) if payload.get("baseline") else None
            if baseline is None:
                raise DomainError(
                    ErrorCode.POLICY_VIOLATION,
                    f"이전 실행이 바꾸면 안 되는 파일을 바꾼 것이 작업 폴더에 남아 있습니다: {names}. "
                    "되돌릴 기준이 저장되지 않아 자동으로 되돌릴 수 없습니다. "
                    "작업 폴더에서 그 변경을 직접 되돌린 뒤 이어서 실행하세요.",
                )
            # One copy folder per baseline: stretches of one attempt never overwrite each other.
            backup = backup_dir(bindings, f"{payload.get('baseline') or payload.get('attempt_id') or version}-refused")
            try:
                restore_paths(bindings, baseline, left, backup)
            except (OSError, KeyError, subprocess.SubprocessError) as error:
                raise DomainError(
                    ErrorCode.POLICY_VIOLATION,
                    f"이전 실행이 바꾸면 안 되는 파일을 바꾼 것을 되돌리지 못했습니다: {names}. "
                    f"되돌리는 중에 {unrestored_why(error)} 멈췄습니다. "  # the cause, as resuming says it (T-157)
                    "작업 폴더에서 그 변경을 직접 되돌린 뒤 이어서 실행하세요.",
                ) from None
            self.repository.event(task_id, "RefusedChangesDiscarded", dict(record, backup=str(backup)))

    def recover_interrupted(self, task_id, node_id):
        """Check what earlier attempts left in the worktree before this node runs.

        First, files an attempt was refused for are put back (``discard_refused``). Then the
        crashed attempt of this node, if any: nothing changed, or changes within the node's
        role policy: continue (the role picks up its own partial work). Changes the role was
        not allowed to make: copy them aside and stop with INTERRUPTED_CHANGES; when the
        user resumes, put those paths back to where the attempt started and continue.
        """
        self.settle_held_ignored(task_id)
        self.settle_unchecked(task_id)
        self.discard_refused(task_id)
        from agent_dev.adapters.role_execution import (
            capture,
            changed_since,
            refused_between,
            restorable,
            restore_paths,
            unrestored_reason,
        )

        rows = self.repository.db.rows(
            "SELECT id,state FROM phase_attempts WHERE task_id=? AND phase_id=? ORDER BY started_at DESC, id DESC LIMIT 1",
            (task_id, node_id),
        )
        if not rows or rows[0]["state"] != "interrupted":
            return
        attempt_id = rows[0]["id"]
        handled = {}
        for row in self.repository.db.rows(
            "SELECT kind,payload_json FROM events WHERE aggregate_id=? AND kind LIKE 'InterruptedChanges%'",
            (task_id,),
        ):
            payload = json.loads(row["payload_json"])
            if payload.get("attempt_id") == attempt_id:
                handled[row["kind"]] = payload
        if handled.keys() & {"InterruptedChangesKept", "InterruptedChangesDiscarded", "InterruptedChangesNone"}:
            return
        resolved = self.repository.snapshot(task_id)["resolved"]
        bindings = resolved.get("repositories", {})
        chain = self._attempt_chain(task_id, bindings, attempt_id)
        if not chain:
            return  # Started before baselines existed, or the baseline could not be written.
        changed = changed_since(bindings, chain[0][1]["capture"])
        # Stretch by stretch (the attempt, its format repair, its session), each judged with the
        # policy stored with its baseline: a repair may change nothing, a structured role writes
        # nothing itself, a session may write what any member may (T-31 part 2).
        now = capture(bindings)
        stretches = []
        for index, (key, baseline) in enumerate(chain):
            end = chain[index + 1][1]["capture"] if index + 1 < len(chain) else now
            if "policy" in baseline:
                policy, module = baseline["policy"], baseline.get("module")
            else:  # saved before policies were stored: the same direct policy as a check now
                policy, module = self.direct_policy(resolved, [node_id])
            refused = refused_between(bindings, baseline["capture"], end, policy, module)
            if refused:
                stretches.append((key, baseline, refused))
        # A change made and undone (net nothing) still counts when a stretch may not make it.
        for _, _, refused in stretches:
            for name, paths in refused.items():
                changed[name] = sorted(set(changed.get(name, [])) | set(paths))
        record = {"attempt_id": attempt_id, "node_id": node_id, "paths": changed}
        if not changed:
            self.repository.event(task_id, "InterruptedChangesNone", record)
            return
        if "InterruptedChangesHeld" in handled:
            # The user resumed after the stop: undo what each stretch was not allowed to do, the
            # latest stretch first, each back to where that stretch started. The copy made at the
            # stop stays as it was: each stretch keeps what it replaces in its own folder.
            backup = Path(handled["InterruptedChangesHeld"]["backup"])
            try:
                for _key, baseline, refused in stretches:  # nothing written unless every stretch can be
                    restorable(bindings, baseline, refused)
                for key, baseline, refused in reversed(stretches):
                    restore_paths(bindings, baseline, refused, backup / "replaced" / key)
            except (OSError, KeyError, subprocess.SubprocessError) as error:  # named as what it is (T-157)
                raise DomainError(ErrorCode.POLICY_VIOLATION, unrestored_reason(error)) from None
            self.repository.event(task_id, "InterruptedChangesDiscarded", record)
            return
        if stretches:
            backup = Path(next(iter(bindings.values()))["worktree"]).resolve().parent / ".attempts" / (attempt_id + "-interrupted")
            for name, paths in changed.items():
                root = Path(bindings[name]["worktree"]).resolve()
                for relative in paths:  # what was there at the stop, never through a link (T-154)
                    try:
                        safe_write.copy_regular(root, relative, backup / name / relative)
                    except OSError as error:
                        raise DomainError(ErrorCode.POLICY_VIOLATION, unrestored_reason(error)) from None
            self.repository.event(task_id, "InterruptedChangesHeld", dict(record, backup=str(backup)))
            raise DomainError(ErrorCode.POLICY_VIOLATION, "INTERRUPTED_CHANGES")
        self.repository.event(task_id, "InterruptedChangesKept", record)

    def _attempt_chain(self, task_id, bindings, attempt_id):
        """[(key, baseline)] of one attempt in save order: the attempt, its format repair, its
        session. An attempt saved before the order was recorded: its own baseline (or session)."""
        from agent_dev.adapters.role_execution import load_baseline

        keys = [
            json.loads(r["payload_json"])["baseline"]
            for r in self.repository.db.rows(
                "SELECT payload_json FROM events WHERE aggregate_id=? AND kind='AttemptBaselineSaved' ORDER BY version",
                (task_id,),
            )
            if json.loads(r["payload_json"]).get("attempt_id") == attempt_id
        ]
        # A baseline whose tracked files were already checked (a session that passed its check
        # before the node ran alone in the same attempt) is not judged again.
        done = {
            p["baseline"]
            for p in (json.loads(r["payload_json"]) for r in self.repository.db.rows(
                "SELECT payload_json FROM events WHERE aggregate_id=? AND kind='AttemptChangesChecked'", (task_id,)
            ))
            if not p.get("parts") or "tracked" in p["parts"]
        }  # fmt: skip
        keys = [key for key in keys if key not in done] or ([] if keys else [attempt_id, attempt_id + "-session"])
        chain = [(key, load_baseline(bindings, key)) for key in keys]
        chain = [(key, baseline) for key, baseline in chain if baseline is not None]
        return chain if keys != [attempt_id, attempt_id + "-session"] else chain[:1]

    def enforce_session(self, task_id, node_ids, before, declared=None):
        """Check one session invocation's changes against the union of member code policies.

        Returns the changed paths. Paths a node declares (`changed_paths`) must also fit that
        node's own policy, so a session cannot launder one role's write through another.
        """
        from agent_dev.domain.role_policy import REVERTS, allowed_path, listed, session_policy

        resolved = self.repository.snapshot(task_id)["resolved"]
        policies = resolved.get("role_policies", {})
        nodes = {n["id"]: n for n in resolved.get("workflow_graph", {}).get("nodes", [])}
        modules = {nodes.get(n, {}).get("module") for n in node_ids} - {None}
        bindings = resolved.get("repositories", {})
        after, reverts = self._enforce(
            task_id,
            list(node_ids),
            before,
            session_policy([policies.get(n, {}) for n in node_ids]),
            next(iter(modules)) if modules else None,
            session=True,
        )
        changed, roots, owners = [], {}, {}
        for name, binding in bindings.items():
            previous, current = before.get(name, {}), after.get(name, {})
            for path in sorted(previous.keys() | current.keys()):
                if previous.get(path) != current.get(path):
                    changed.append(path)
                    roots[path] = binding
                    owners[path] = name
        declared = declared or {}
        for node_id, paths in declared.items():
            policy = policies.get(node_id, {})
            for path in paths:
                if path not in roots:
                    continue  # Declared but unchanged: nothing to attribute.
                binding = roots[path]
                narrowed = dict(
                    policy, scopes=policy.get("scopes", []) + [binding.get("allowed_paths", [])]
                )
                if policy.get("mode") != "code" or not allowed_path(
                    Path(binding["worktree"]), path, narrowed
                ):
                    # The session as a whole may write this file, this node may not: left in
                    # place, the next run would start from it and the write would stand.
                    attempt_id, key = self._baseline_key(task_id, list(node_ids), session=True)
                    self._hold_refused(
                        task_id, node_id, attempt_id, key if reverts else None, before, {owners[path]: [path]}
                    )
                    undo = (
                        REVERTS.format(what="이 변경을")
                        if reverts
                        else "작업 폴더에서 그 변경을 되돌린 뒤 이어서 실행하세요."
                    )
                    raise DomainError(
                        ErrorCode.POLICY_VIOLATION,
                        f"세션의 '{node_id}' 단계가 자기 수정 허용 경로 밖의 파일을 바꿨다고 "
                        f"보고했습니다: {listed([path])}. {undo}",
                    )
        attributed = {path for paths in declared.values() for path in paths}
        return {"changed": changed, "unattributed": [p for p in changed if p not in attributed]}

    def _current_run(self, sql, task_id, lease, generation):
        """Inside the transaction that writes a role's result: the run still holds the task, in
        the same generation, running and approved. A run that lost it writes nothing."""
        if lease is None or generation is None:
            raise DomainError(ErrorCode.LEASE_CONFLICT, "구조화 편집은 지금 작업을 실행할 권한이 있어야 합니다.")
        self.repository._task_lease(task_id, lease)
        self.repository.assert_lease(sql, lease)
        current = sql.execute("SELECT generation,state FROM tasks WHERE id=?", (task_id,)).fetchone()
        if (
            current is None
            or current["generation"] != generation
            or current["state"] != "running"
            or not self.repository._approved(sql, task_id)
        ):
            raise DomainError(ErrorCode.POLICY_VIOLATION, "구조화 편집이 늦었거나 작업 승인이 올바르지 않습니다.")

    def apply_role_result(self, task_id, node_id, output, before=None, lease=None, generation=None):
        import re

        from agent_dev.domain.role_policy import apply_structured

        resolved = self.repository.snapshot(task_id)["resolved"]
        graph = resolved.get("workflow_graph")
        if graph:
            node = next(n for n in graph["nodes"] if n["id"] == node_id)
        else:
            node = next(p for p in resolved.get("phases", []) if p["id"] == node_id)
        role_policy = self.role_policy(resolved, node_id)
        if before is not None:
            direct_policy, _ = self.direct_policy(resolved, [node_id])
            self._enforce(task_id, [node_id], before, direct_policy, node.get("module"))
        if role_policy.get("mode") != "structured":
            return
        parsed = json_blocks(output)
        proposal = next((p for p in parsed if isinstance(p, dict) and "edits" in p), None)
        if proposal is None and re.search(r'```json\s*\{\s*"edits"', output):
            # A proposal we cannot read must not pass as if the documents were updated.
            raise DomainError(ErrorCode.INVALID_INPUT, "구조화 편집을 해석하지 못했습니다.")
        named = (proposal or {}).get("criteria_tests")
        # Read after verification passes to link requirements to their tests. Only the role
        # asked to name them (Test Automation): a writer's map must not replace its choice.
        # A test names its file ("tests/a.py" or "tests/a.py::name"); one in a handoff note
        # DevRoster keeps out of the project is none.
        # Kept as written (ends trimmed) or not at all: a name cut short names another test.
        tests = {
            str(k)[:80]: test
            for k, v in list(named.items() if isinstance(named, dict) else ())[:200]
            if isinstance(v, str) and len(test := v.strip()) <= 300
            and (file := test.split("::", 1)[0].strip()) and not handoff_note(file)
        }
        mapping = (
            {"node_id": node_id, "criteria_tests": tests}
            if tests and role_policy.get("structured_kind") == "tests"
            else None
        )
        # `{"edits": []}` is a readable answer: the role proposes no change.
        edits = [
            edit
            for edit in (proposal or {}).get("edits") or []
            # DevRoster keeps task handoff notes itself; they never belong in the project.
            if not handoff_note(str(edit.get("path", "")) if isinstance(edit, dict) else "")
        ]
        if not edits:
            if mapping:  # tests already in the project: nothing to apply first, but only the run still holding the task names them
                with self.repository.db.transaction() as sql:
                    self._current_run(sql, task_id, lease, generation)
                    self.repository._event(sql, task_id, "CriteriaTestsNamed", mapping)
            return
        # Without these profile keys every proposal falls outside the role scope.
        missing = {"tests": "test_paths", "documents": "document_paths"}.get(
            role_policy.get("structured_kind", "")
        )
        if missing and not resolved.get(missing):
            raise DomainError(
                ErrorCode.POLICY_VIOLATION,
                f"프로필에 {missing}가 없어 {node_id} 수정안을 적용할 수 없습니다. "
                f"프로필 {missing}에 허용 경로(예: tests, docs)를 추가해주세요.",
            )
        bindings = resolved.get("repositories", {})
        module = node.get("module")
        if not module and len(bindings) != 1:
            raise DomainError(
                ErrorCode.POLICY_VIOLATION,
                "구조화 역할에는 저장소 모듈을 직접 지정하세요.",
            )
        binding = bindings[module] if module else next(iter(bindings.values()))
        narrowed = dict(
            role_policy, scopes=role_policy["scopes"] + [binding.get("allowed_paths", [])]
        )
        from agent_dev.adapters.role_execution import ignored_paths, unrestored_why
        from agent_dev.domain.role_policy import listed

        proposed = [e["path"] for e in edits if isinstance(e, dict) and isinstance(e.get("path"), str)]
        # An ignore rule in the same batch would hide another proposed file from this check.
        hidden = [p for p in proposed if Path(p).name.lower() == ".gitignore"]
        hidden += ignored_paths(Path(binding["worktree"]), proposed, git_store.pin(binding))
        if hidden:
            raise DomainError(
                ErrorCode.POLICY_VIOLATION,
                f"{node_id} 수정안이 Git이 무시하는 경로를 바꾸려 해 적용하지 않았습니다: {listed(hidden)}. "
                "무시되는 파일은 검토·게시되지 않으므로 수정안은 추적되는 파일만 바꿀 수 있습니다.",
            )
        with self.repository.db.transaction() as sql:
            self._current_run(sql, task_id, lease, generation)
            try:
                apply_structured(Path(binding["worktree"]).resolve(), edits, narrowed, write=safe_write.write)
            except OSError as error:
                raise DomainError(
                    ErrorCode.POLICY_VIOLATION,
                    f"{node_id} 수정안을 쓰는 중에 {unrestored_why(error)} 멈췄습니다. "
                    "앞쪽 파일은 이미 쓰였을 수 있으니 작업 폴더를 확인한 뒤 다시 실행하세요.",
                ) from error
            # (refused above when a path is Git-ignored: written after the check, never reviewed)
            self.repository._event(
                sql,
                task_id,
                "StructuredRoleEditsApplied",
                {
                    "node_id": node_id,
                    "generation": generation,
                    "paths": [edit["path"] for edit in edits],
                },
            )
            if mapping:  # only once its tests are written: a refused proposal names none
                self.repository._event(sql, task_id, "CriteriaTestsNamed", mapping)


def handoff_note(path):
    """Agent handoff checkpoints (AGENTS.md §11) that a role may try to write into the project."""
    parts = Path(path).parts
    return bool(parts) and (parts[-1] == "latest-checkpoint.md" or "checkpoints" in parts[:-1])


def json_blocks(output):
    """JSON values that follow each ```json marker.

    Decoding the value itself, instead of cutting at the next fence, keeps code fences that
    appear inside string values (Markdown documents) intact.
    """
    import json
    import re

    decoder = json.JSONDecoder()
    values = []
    for match in re.finditer(r"```json[ \t]*\n?", output):
        start = match.end()
        while start < len(output) and output[start].isspace():
            start += 1
        try:
            value, _ = decoder.raw_decode(output, start)
        except json.JSONDecodeError:
            continue
        values.append(value)
    return values

