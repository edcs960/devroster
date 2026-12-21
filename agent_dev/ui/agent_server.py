"""Web operator console with the shared loopback and CSRF boundary."""

import re

from agent_dev.adapters import git_trust, ready_run_web
from agent_dev.adapters.agent_console import AgentConsole, catalog
from agent_dev.adapters.task_queries import TaskQueries
from agent_dev.domain.content import digest
from agent_dev.domain.errors import DomainError, ErrorCode
from agent_dev.ui.local_web import LocalWeb


class AgentWeb(LocalWeb):
    prefix = page = "agent"

    def __init__(self, root, dispatcher=None):
        super().__init__(root)
        self.console = AgentConsole(root, dispatcher)

    def close(self):
        self.console.close()

    def get(self, action, query):
        if action == "bootstrap":
            tasks = TaskQueries(self.root).tasks(100)
            return {
                "catalog": catalog(),
                "workspace": str(self.console.workspace),
                "tasks": tasks,
                "jobs": self.console.history(),
                # One preparation-mode read per request (T-24 K3): the list already has it.
                "context": self.console.context(preparation_mode=tasks["preparation_mode"]),
            }
        if action == "history":
            return {"jobs": self.console.history(query.get("limit", 50))}
        if action == "tasks":
            return TaskQueries(self.root).tasks(
                100, search=query.get("search", ""), page=int(query.get("page", 1))
            )
        if action == "task":
            return TaskQueries(self.root).explain(query["id"])
        if action == "catalog":
            return catalog()
        if action == "git-check":  # T-160: what changed in the source repositories' Git settings
            return git_trust.show()
        if action == "ready-run-plans":  # T-172: the plans the ready run panel offers
            return ready_run_web.plans(self.root)
        if action == "ready-run":  # T-172: a plan's latest ready run, polled while the panel is open
            return ready_run_web.state(self.root, query.get("plan", ""))
        if action == "execution":
            from agent_dev.adapters.execution_view import view

            cursor = query.get("cursor", "0")
            return view(self.root, query.get("task", ""), int(cursor) if cursor.isdigit() else -1)
        if action == "log":
            from agent_dev.adapters.execution_view import live_log

            offset = query.get("offset", "0")
            return live_log(
                self.root,
                query.get("task", ""),
                int(offset) if offset.isdigit() else -1,
                query.get("attempt", ""),
            )
        raise DomainError(ErrorCode.INVALID_INPUT, "조회 기능을 찾을 수 없습니다.")

    def post(self, action, payload):
        if action == "preview":
            return self.console.preview(payload)
        if action == "submit":
            return self.console.start(payload)
        if action == "cancel":
            return self.console.cancel(payload["id"])
        if action == "ready-run-preview":  # T-172: the confirmation (targets, costs, refusal, digest)
            return ready_run_web.preview(self.root, payload.get("plan_id"), payload.get("limit"))
        if action == "ready-run-start":  # T-172: the confirmed run, as a console job like any other action
            fields = {"plan_id": ready_run_web.plan_id(payload.get("plan_id")),
                      "digest": payload.get("digest"), "limit": ready_run_web.limit(payload.get("limit"))}  # fmt: skip
            if not isinstance(fields["digest"], str) or not re.fullmatch(r"[0-9a-f]{16}", fields["digest"]):
                raise DomainError(ErrorCode.INVALID_INPUT, "확인 지문은 대상 확인이 보여 준 값이어야 합니다.")
            job = {"operation": "task.run-ready", "fields": fields, "options": {}}
            return self.console.start(dict(job, request_id=payload.get("request_id"), preview_digest=digest(job)))
        if action == "ready-run-stop":  # T-172 D13, D41: after the task under way, or before the next AI call
            return ready_run_web.stop(self.root, payload.get("plan_id"), payload.get("now"))
        if action == "ready-run-drift-checked":  # T-172 D52: the person checked a drift check's cost
            return ready_run_web.acknowledge(self.root, payload.get("check_id"))
        if action == "git-trust":  # T-160: only the fingerprint shown is trusted, as the CLI's git-trust
            fingerprint = payload.get("fingerprint")
            if not isinstance(fingerprint, str) or not re.fullmatch(r"[0-9a-f]{16}", fingerprint):
                raise DomainError(ErrorCode.INVALID_INPUT, "Git 설정 지문은 git-check가 보여 준 16자리 값이어야 합니다.")
            return git_trust.trust(fingerprint, actor="web")
        raise DomainError(ErrorCode.INVALID_INPUT, "실행 기능을 찾을 수 없습니다.")
