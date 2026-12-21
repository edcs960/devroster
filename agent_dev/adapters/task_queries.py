"""Bounded read-only projections explain current gates and historical evidence."""

import json
import time
from dataclasses import asdict
from pathlib import Path

from agent_dev.adapters import blocked_report
from agent_dev.adapters.daily_spend import today_view
from agent_dev.adapters.secrets import registered_secrets
from agent_dev.adapters.state.sqlite.database import Database
from agent_dev.adapters.state.sqlite.store import WorkflowRepository
from agent_dev.adapters.workspace import configuration_root
from agent_dev.domain import task_reasons
from agent_dev.domain.content import redact
from agent_dev.domain.errors import DomainError, ErrorCode
from agent_dev.domain.failure_repeat import summary as repeat_summary
from agent_dev.domain.resume_note import timeline


class TaskQueries:
    def __init__(self, root: Path, db_path=None):
        from agent_dev.adapters.workflow_runtime import project_root

        self.root = configuration_root(root)
        from agent_dev.adapters.workspace_locator import workspace_locations

        self.workspace = project_root(self.root)
        self.locations = workspace_locations(self.root)
        path = Path(db_path or self.locations.state_db)
        self.db = Database(path, read_only=True) if path.is_file() else None
        self.secrets = registered_secrets(self.root)

    @staticmethod
    def limit(value):
        if not isinstance(value, int) or not 1 <= value <= 200:
            raise DomainError(ErrorCode.INVALID_INPUT, "한 번에 볼 개수는 1~200이어야 합니다. 범위 안의 값을 넣으세요.")
        return value

    def legacy_entries(self):
        from agent_dev.domain.legacy import parse_task_status

        path = self.root / "data/backlog.json"
        data = json.loads(path.read_text(encoding="utf-8")) if path.is_file() else {"tasks": []}
        entries = []
        for item in data.get("tasks", []):
            original = item.get("status", "planned")
            try:
                state = parse_task_status(original).value
            except DomainError:
                state = original
            entries.append(
                dict(
                    item,
                    id=item.get("id", item.get("task_id", "")),
                    state=state,
                    legacy_state=original,
                )
            )
        return entries

    def tasks(self, limit=100, *, search="", state="", project="", page=1):
        from agent_dev.domain.status import STATE_GROUP, STATE_LABEL, TaskStatus

        limit = self.limit(limit)
        if isinstance(page, bool) or not isinstance(page, int) or not 1 <= page <= 1_000_000:
            raise DomainError(ErrorCode.INVALID_INPUT, "페이지 번호는 1~1000000이어야 합니다. 범위 안의 값을 넣으세요.")
        if any(
            not isinstance(value, str) or len(value) > 200 for value in [search, state, project]
        ):
            raise DomainError(ErrorCode.INVALID_INPUT, "작업 검색 조건이 올바르지 않습니다. 검색어·상태·프로젝트는 200자 이하 글자여야 합니다.")
        if state and state not in {item.value for item in TaskStatus}:
            raise DomainError(ErrorCode.INVALID_INPUT, "알 수 없는 작업 상태로 거르려 했습니다. 목록에 있는 상태를 고르세요.")
        offset = (page - 1) * limit
        # Read once per request; the work room refreshes its run/resume block from this value.
        from agent_dev.adapters.task_guidance import preparation

        prepared = preparation(self.root)
        if self.db:
            clauses, parameters = [], []
            if search:
                escaped = search.replace("!", "!!").replace("%", "!%").replace("_", "!_")
                clauses.append("(id LIKE ? ESCAPE '!' OR title LIKE ? ESCAPE '!')")
                parameters.extend(["%" + escaped + "%"] * 2)
            for field, value in [("state", state), ("project_id", project)]:
                if value:
                    clauses.append(field + "=?")
                    parameters.append(value)
            where = " WHERE " + " AND ".join(clauses) if clauses else ""
            rows = self.db.rows(
                "SELECT id,project_id,title,state,version,priority FROM tasks"
                + where
                + " ORDER BY CASE state WHEN 'running' THEN 0 WHEN 'blocked' THEN 1 WHEN 'waiting_for_capacity' THEN 2 ELSE 3 END,id LIMIT ? OFFSET ?",
                tuple(parameters + [limit, offset]),
            )
            total = self.db.rows("SELECT COUNT(*) AS n FROM tasks")[0]["n"]
            filtered = self.db.rows("SELECT COUNT(*) AS n FROM tasks" + where, tuple(parameters))[
                0
            ]["n"]
            counts = {
                row["state"]: row["n"]
                for row in self.db.rows("SELECT state,COUNT(*) AS n FROM tasks GROUP BY state")
            }
            projects = self.db.rows("SELECT id,name FROM projects ORDER BY id")
            source = "canonical"
            # T-24 K3: label, group and next action from the shared rules (no per-row queries).
            from agent_dev.adapters.task_guidance import annotate
            from agent_dev.adapters.workspace_locator import settings_root

            rows = annotate(self.db, [dict(row) for row in rows], settings_root(self.root), self.root, prepared=prepared)
        else:
            entries = [
                {
                    "id": item["id"],
                    "project_id": item.get("project_id", ""),
                    "title": item.get("title", ""),
                    "state": item["state"],
                    "legacy_state": item["legacy_state"],
                    "priority": item.get("priority", "medium"),
                    # Shared wording and group; legacy rows get no next action (the work room keeps its table).
                    "label": STATE_LABEL.get(item["state"], item["state"]),
                    "group": STATE_GROUP.get(item["state"], "planned"),
                }
                for item in self.legacy_entries()
            ]
            total = len(entries)
            counts = {}
            for item in entries:
                counts[item["state"]] = counts.get(item["state"], 0) + 1
            selected = [
                item
                for item in entries
                if (not state or item["state"] == state)
                and (not project or item["project_id"] == project)
                and (
                    not search or search.casefold() in (item["id"] + " " + item["title"]).casefold()
                )
            ]
            filtered = len(selected)
            rows = selected[offset : offset + limit]
            projects = [
                {"id": value, "name": value}
                for value in sorted({item["project_id"] for item in entries if item["project_id"]})
            ]
            source = "legacy"
        group_counts = {}
        for key, n in counts.items():
            group_counts[STATE_GROUP.get(key, "planned")] = group_counts.get(STATE_GROUP.get(key, "planned"), 0) + n
        return redact(
            {
                "tasks": rows,
                "group_counts": group_counts,
                "preparation_mode": prepared,
                "total": total,
                "filtered_total": filtered,
                "page": page,
                "pages": max(1, (filtered + limit - 1) // limit),
                "has_previous": page > 1,
                "has_next": offset + limit < filtered,
                "limit": limit,
                "truncated": filtered > limit,
                "source": source,
                "counts": counts,
                "projects": projects,
                "filters": {"search": search, "state": state, "project": project},
            },
            self.secrets,
        )

    def usage(self, task_id, daily=False):
        from agent_dev.domain.execution_limits import limits

        self.show(task_id)
        assert self.db is not None
        repository = WorkflowRepository(self.db)
        task = repository.task(task_id)
        snapshot = repository.snapshot(task_id)["resolved"] if task.snapshot_id else {}
        result = {
            "task_id": task_id,
            "limits": limits(snapshot.get("execution_limits")),
            "usage": repository.execution_usage(task_id),
            "limits_source": "approved_snapshot"
            if snapshot.get("execution_limits")
            else "bounded_compatibility_defaults",
            "cost": __import__("agent_dev.adapters.execution_cost", fromlist=["cost"]).cost(self.db, task_id)
            if task.snapshot_id
            else None,
        }
        if daily:  # the CLI's `task usage`: today against the daily cap (T-72); screens read /usage
            result["daily"] = today_view(self.root)
        return result

    def show(self, task_id):
        if not self.db:
            raise DomainError(
                ErrorCode.INVALID_INPUT, "작업 데이터베이스가 없습니다. devroster init으로 작업 공간을 만들거나 이전(migrate)을 먼저 실행하세요."
            )
        return redact(asdict(WorkflowRepository(self.db).task(task_id)), self.secrets)

    def explain(self, task_id, limit=100, *, now=None):
        """Why a task is where it is and what to do next; ``now`` is the clock the caller uses
        for leases (the execution view passes its own, so both read the same moment)."""
        limit = self.limit(limit)
        now = time.time() if now is None else now
        if not self.db:
            return self.explain_legacy(task_id, limit)
        task = self.show(task_id)
        assert self.db is not None
        reasons = []

        def reason(code, text=None, action=None, kind=None):
            # Known codes take the shared wording (T-107 D7); a blocked step's own reason passes as is.
            known, todo = task_reasons.text(code, task_id) if code in task_reasons.REASONS else ("", "")
            reasons.append({"code": code, "message": text or known, "action": action or todo, **({"kind": kind} if kind else {})})

        plan = self.db.rows("SELECT * FROM task_plans WHERE id=?", (task["plan_id"],))
        approval = {"design": False, "plan": False, "snapshot": bool(task["snapshot_id"])}
        if plan:
            repository = WorkflowRepository(self.db)
            connection = self.db.connect()
            try:
                approval["design"] = repository._design_approved(
                    connection, plan[0]["design_id"], plan[0]["design_version"]
                )
            finally:
                connection.close()
            approval["plan"] = bool(
                self.db.rows(
                    "SELECT id FROM approvals WHERE target_type='plan' AND target_id=? AND target_version=? AND digest=? AND state='approved'",
                    (plan[0]["id"], plan[0]["version"], plan[0]["digest"]),
                )
            )
        terminal = task["state"] in {"completed", "cancelled"}
        if not terminal:
            if not approval["design"]:
                reason("DESIGN_APPROVAL_REQUIRED")
            if not approval["plan"]:
                reason("PLAN_APPROVAL_REQUIRED")
            if not approval["snapshot"]:
                reason("SNAPSHOT_MISSING")
        dependencies = self.db.rows(
            "SELECT t.id,t.title,t.state FROM task_dependencies d JOIN tasks t ON t.id=d.depends_on_task_id WHERE d.task_id=?",
            (task_id,),
        )
        pending = [row["id"] for row in dependencies if row["state"] != "completed"]
        if pending and not terminal:
            reason("DEPENDENCY_PENDING", task_reasons.dependencies(pending))
        path = self.root / "config/runtime.json"
        config = json.loads(path.read_text(encoding="utf-8")) if path.is_file() else {}
        flags = config.get("orchestrator_v2", {})
        if not flags.get("execute") and not terminal:
            reason("EXECUTION_DISABLED")
        if task["state"] == "waiting_for_capacity":
            reason("CAPACITY_WAIT")
        # T-176: how many times a person's note sent each finding back.
        noted = {
            row["fingerprint"]: row["n"]
            for row in self.db.rows(
                "SELECT json_extract(payload_json,'$.fingerprint') AS fingerprint,COUNT(*) AS n FROM events WHERE aggregate_id=? "
                "AND kind='FindingReentry' AND json_extract(payload_json,'$.human_note') IS NOT NULL GROUP BY 1",
                (task_id,),
            )
        }
        findings = [
            # A finding's kept repeat state (T-45) is shown as a sentence, never as raw JSON.
            dict(row, evidence=repeat_summary(row["evidence"]), human_note_reentries=noted.get(row["fingerprint"], 0))
            for row in self.db.rows(
                "SELECT id,fingerprint,severity,owner_phase,state,evidence,retries FROM findings WHERE task_id=? ORDER BY state,id LIMIT ?",
                (task_id, limit),
            )
        ]
        if any(row["state"] == "open" for row in findings):
            reason("OPEN_FINDINGS")
        attempts = self.db.rows(
            "SELECT id,phase_id,attempt_no,generation,state,started_at,ended_at FROM phase_attempts WHERE task_id=? ORDER BY started_at DESC,id DESC LIMIT ?",
            (task_id, limit),
        )
        verification = self.db.rows(
            "SELECT * FROM verification_runs WHERE task_id=? ORDER BY created_at DESC LIMIT 1",
            (task_id,),
        )
        gates = (
            self.db.rows(
                "SELECT gate,passed,required,exit_code,evidence FROM verification_results WHERE run_id=?",
                (verification[0]["id"],),
            )
            if verification
            else []
        )
        from agent_dev.domain.status import GATE_LABELS

        gates = [dict(gate, label=GATE_LABELS.get(gate["gate"], gate["gate"]), verdict="pass" if gate["passed"] else "fail") for gate in gates]
        if verification and verification[0]["state"] == "failed":
            reason("VERIFICATION_FAILED")
        snapshots = self.db.rows(
            "SELECT digest,resolved_json FROM input_snapshots WHERE id=?", (task["snapshot_id"],)
        )
        snapshot = None
        if snapshots:
            resolved = json.loads(snapshots[0]["resolved_json"])
            relocated = any(
                not Path(binding["worktree"])
                .resolve()
                .is_relative_to(self.locations.worktree_root)
                for binding in resolved.get("repositories", {}).values()
            )
            if relocated and not terminal:
                reason("SNAPSHOT_RELOCATION")
            phases = resolved.get("phases", [])
            snapshot = {
                "digest": snapshots[0]["digest"],
                "phases": [phase["id"] for phase in phases],
                "repositories": {
                    name: {"branch": binding.get("branch"), "worktree": binding.get("worktree")}
                    for name, binding in resolved.get("repositories", {}).items()
                },
            }
            eligible = [
                runner
                for runner in resolved.get("runners", [])
                if runner.get("enabled") is True and runner.get("authenticated") is True
            ]
            if not eligible and not terminal:
                reason("RUNNER_CONFIGURATION")
        events = self.db.rows(
            "SELECT version,kind,payload_json,created_at FROM events WHERE aggregate_id=? ORDER BY version DESC LIMIT ?",
            (task_id, limit),
        )
        # A person's note shows only as its length here (T-176): its masked text is in the note's state.
        events = [dict(row, payload=timeline(row["kind"], json.loads(row["payload_json"]))) for row in events]
        for row in events:
            del row["payload_json"]
        # T-170: what each try of the stopped finding did, only for the stop bound to this block.
        stopped = blocked_report.load(self.db, task_id, self.secrets) if task["state"] == "blocked" else None
        # T-176: a prepared note goes first while no stop came after it; otherwise that stop's reason does.
        note = blocked_report.note(self.db, task_id, self.secrets)
        waiting = note is not None and note["status"] == "prepared" and task["state"] in {"blocked", "waiting_for_capacity"}
        if note is not None and waiting and task["state"] == "blocked" and not note["blocked_since"]:
            reason("RESUME_NOTE_READY", *task_reasons.note_ready(note["target"], len(note["phases"]), task_id))
        elif task["state"] in {"blocked", "waiting_for_capacity"}:
            # Only the newest attempt's failure describes the current interruption.
            latest = attempts[0] if attempts else None
            failure = next(
                (
                    row
                    for row in events
                    if row["kind"] == "ExecutionBlocked"
                    and (not latest or row["created_at"] >= latest["started_at"])
                ),
                None,
            )
            if stopped and (stopped["cause"] == "reentry_spent" or stopped["reason"] in {"REPEATED_FAILURE", "UNCHANGED_RETRY"}):
                # The stop bound to this block decides, not a later unbound record (a run that lost its lease).
                reason("REENTRY_SPENT" if stopped["cause"] == "reentry_spent" else stopped["reason"])
            elif failure and failure["payload"].get("reason") == "INTERRUPTED_CHANGES":
                reason("INTERRUPTED_CHANGES")
            elif failure and failure["payload"].get("reason") == "BUDGET_PAUSE":
                reason("BUDGET_PAUSE")
            elif failure and failure["payload"].get("reason") in {"SKILLS_CHANGED", "SKILL_UNAVAILABLE"}:
                reason(failure["payload"]["reason"])
            elif failure and failure["payload"].get("reason") == "DAILY_CAP":
                reason("DAILY_CAP")
            elif failure and failure["payload"].get("reason") == "VERIFICATION_CHANGED_SOURCE":
                reason("VERIFICATION_CHANGED_SOURCE")
            elif failure and failure["payload"].get("reason") in {"REPEATED_FAILURE", "UNCHANGED_RETRY"}:
                reason(failure["payload"]["reason"])
            elif failure and failure["payload"].get("reason") == "AWAITING_WORKFLOW_APPROVAL":
                # A gate waiting for the user is a normal step, not a failure.
                reason("WORKFLOW_APPROVAL_PENDING")
            elif failure:
                payload = failure["payload"]
                code, said = payload.get("code", "TASK_BLOCKED"), payload.get("reason", "")
                if task_reasons.internal(said):  # a code such as WORKFLOW_VERIFICATION_FAILED, never shown as is
                    message, action = task_reasons.text(task_reasons.wording(said, code), task_id)
                    reason(code, message, action, payload.get("kind"))
                else:
                    reason(
                        code,
                        said or "실행이 실패했습니다.",
                        # Neutral: some causes need a newly approved task, which the reason says (T-33).
                        task_reasons.POLICY_ACTION.format(task=task_id),
                        payload.get("kind"),  # T-160: a Git settings refusal the work room can clear
                    )
            if note is not None and waiting:
                reason("RESUME_NOTE_READY", *task_reasons.note_ready(note["target"], len(note["phases"]), task_id, kept=True))
        if waiting:  # the note answers the open finding: what to do about the note comes before it
            reasons.sort(key=lambda row: row["code"] == "OPEN_FINDINGS")
        if task["state"] == "blocked" and not reasons:
            reason("TASK_BLOCKED")
        if task["state"] == "verifying":
            reason("VERIFICATION_PENDING")
        if task["state"] in {"pr_ready", "user_review"}:
            reason("REVIEW_PENDING")
        usage = self.usage(task_id)
        if task["state"] == "feedback_required":
            reason("FEEDBACK_PENDING")
        if task["state"] in {"running", "ready", "blocked", "waiting_for_capacity"} and (
            usage["usage"]["attempts"] >= usage["limits"]["max_attempts"]
            or usage["usage"]["runner_seconds"] >= usage["limits"]["max_runner_seconds"]
        ):
            reason("EXECUTION_LIMIT_REACHED")
        if task["state"] == "running":
            lease = self.db.rows("SELECT expires_at FROM leases WHERE resource=?", ("task:" + task_id,))
            if not lease or lease[0]["expires_at"] <= now:
                # The process that ran it ended before the step finished (T-54): no one holds it.
                reason("EXECUTION_STOPPED")
        next_actions = list(dict.fromkeys(row["action"] for row in reasons))
        if not next_actions:
            next_actions = [
                task_reasons.IDLE_TERMINAL
                if terminal
                else task_reasons.IDLE_RUNNING
                if task["state"] == "running"
                else task_reasons.IDLE_READY.format(task=task_id)
            ]
        result = {
            "source": "canonical",
            "task": task,
            "approvals": approval,
            "reasons": reasons,
            "next_actions": next_actions,
            "dependencies": dependencies,
            "snapshot": snapshot,
            "attempts": attempts,
            # Workflow node states of the newest generation; skipped roles are not pending.
            "node_states": {
                row["node_id"]: row["state"]
                for row in self.db.rows(
                    "SELECT node_id,state FROM workflow_node_runs WHERE task_id=? AND generation="
                    "(SELECT MAX(generation) FROM workflow_node_runs WHERE task_id=?)",
                    (task_id, task_id),
                )
            }
            if self.db.rows("SELECT 1 FROM sqlite_master WHERE name='workflow_node_runs'")
            else {},
            "findings": findings,
            "verification": verification[0] if verification else None,
            "gates": gates,
            "guidance": self._guidance(task),
            "timeline": list(reversed(events)),
            "history_limit": limit,
            "execution": usage,
            "updated_at": time.time(),
        }
        if task["state"] == "blocked":
            result["blocked_report"] = stopped
        result["resume_note"] = note
        return redact(result, self.secrets)

    def _guidance(self, task):
        from agent_dev.adapters.task_guidance import annotate
        from agent_dev.adapters.workspace_locator import settings_root

        state = getattr(task["state"], "value", task["state"])
        row = {"id": task["task_id"], "state": str(state)}
        result = annotate(self.db, [row], settings_root(self.root), self.root)[0]
        return {key: result[key] for key in ("label", "group", "group_label", "next")}

    def explain_legacy(self, task_id, limit):
        entries = self.legacy_entries()
        item = next((row for row in entries if row["id"] == task_id), None)
        if item is None:
            raise DomainError(ErrorCode.INVALID_INPUT, "알 수 없는 작업 ID입니다. 작업 목록에서 ID를 확인하세요.")
        dependencies = [
            {"id": row["id"], "title": row.get("title", ""), "state": row["state"]}
            for row in entries
            if row["id"] in item.get("depends_on", [])
        ]
        message, action = task_reasons.text("LEGACY_RECORD", task_id)
        reasons = [{"code": "LEGACY_RECORD", "message": message, "action": action}]
        if item["state"] not in {"completed", "cancelled"}:
            pending = [row["id"] for row in dependencies if row["state"] != "completed"]
            missing = [
                value
                for value in item.get("depends_on", [])
                if value not in {row["id"] for row in dependencies}
            ]
            if pending or missing:
                reasons.append(
                    {
                        "code": "DEPENDENCY_PENDING",
                        "message": task_reasons.dependencies(pending + missing),
                        "action": "선행 작업을 먼저 완료하거나, 없는 작업을 가리키면 의존 관계를 고치세요.",
                    }
                )
        return redact(
            {
                "source": "legacy",
                "task": {
                    "task_id": task_id,
                    "state": item["state"],
                    "legacy_state": item["legacy_state"],
                    "definition": item,
                },
                "approvals": {"design": None, "plan": None, "snapshot": None},
                "reasons": reasons,
                "next_actions": [row["action"] for row in reasons],
                "dependencies": dependencies,
                "snapshot": None,
                "attempts": [],
                "findings": [],
                "verification": None,
                "gates": [],
                "timeline": [],
                "history_limit": limit,
                "execution": None,
                "updated_at": time.time(),
            },
            self.secrets,
        )
