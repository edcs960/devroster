"""Capabilities and persistent capacity choose candidates; providers stay inside adapters."""

import sqlite3
import time
from collections.abc import Callable
from dataclasses import dataclass, replace

from agent_dev.adapters.cli_sandbox import CliSandboxRefused
from agent_dev.domain.api_retry import MIN_TRY
from agent_dev.domain.contracts import PhaseRequest, PhaseResult, ToolConnection
from agent_dev.domain.errors import DomainError, ErrorCode
from agent_dev.domain.honeytoken import HoneytokenTripped, collected
from agent_dev.ports.workflow import RunnerPort


@dataclass(frozen=True)
class RunnerCandidate:
    connection: ToolConnection
    runner: RunnerPort


class CapabilityRunnerRegistry:
    # True when the runners record one usage record per provider call (T-26); the workflow
    # then marks its RunnerUsage rows so readers use those records instead of the merged total.
    records_calls = False
    # Set by the workflow runtime: the budget pause, asked before calling again after a failed
    # call (a retry or another runner; see ai_calls.FRESH).
    call_gate: Callable[[object], object] | None = None
    # Set by the workflow runtime (T-30, D-32): False for a provider this project may not call
    # now (Codex in an untrusted repository). Asked before every candidate, so a mark turned on
    # after approval applies to the next step, retry, candidate switch and cross check.
    provider_gate: Callable[[str], bool] | None = None

    def _allowed(self, candidate) -> bool:
        return self.provider_gate is None or self.provider_gate(getattr(candidate.runner, "provider", ""))

    def usage_fields(self, attempt_id):
        """RunnerUsage fields of an attempt: its calls are call records (T-26).

        A record the sink could not save travels in the RunnerUsage row instead, so a failed
        save never drops a call that was paid for.
        """
        if not self.records_calls:
            return {}
        unsaved = self.unsaved.pop(attempt_id, [])
        return {"usage_mode": "calls", **({"unsaved_calls": unsaved[:50]} if unsaved else {})}

    def __init__(self, candidates: list[RunnerCandidate], safety, cooldown_seconds: int = 1800):
        self.candidates, self.safety = candidates, safety
        self.cooldown_seconds = cooldown_seconds
        self.unsaved: dict[str, list] = {}  # attempt id -> call records the sink could not save


    def _note_isolation(self, candidate, request, purpose):
        """T-73: a CLI that ran without the isolation its approval prefers leaves an event, also
        for a call with no live log (an optional review)."""
        state = getattr(getattr(candidate.runner, "isolation", None), "state", "")
        name = {"isolated": "CliSandboxIsolated", "refused": "CliSandboxRefused"}.get(state, "CliSandboxNotIsolated")
        note = state in ("isolated", "refused") or getattr(candidate.runner, "isolation_note", "")
        repository = getattr(self.safety, "repository", None)
        if note and repository is not None:
            try:  # a note only: a call is never lost because the note could not be saved
                repository.event(request.task.task_id, name,
                                 {"provider": candidate.connection.connection_id, "purpose": purpose, "node": request.phase_id})  # fmt: skip
            except (DomainError, sqlite3.Error, OSError):
                pass  # the phase's live log carries the same line

    def _note(self, candidate, request, purpose, error=None, seen=()):
        """The call's events: its isolation, decoy detections (the masked fields only, never the
        value; ``seen``: values masked in what was sent, the call went on) and a conversation the
        decoy registry voided (T-143 ⑧⑩)."""
        self._note_isolation(candidate, request, purpose)
        repository = getattr(self.safety, "repository", None)
        voided = getattr(candidate.runner, "resume_voided", False) is True
        if voided:
            candidate.runner.resume_voided = False
        rows = [("HoneytokenTripped", fields) for fields in seen]
        rows += [("HoneytokenTripped", error.fields())] if isinstance(error, HoneytokenTripped) else []
        rows += [("ResumeSessionIgnored", {"reason": "honeytoken"})] if voided else []
        if repository is None:
            return
        for kind, fields in rows:
            try:  # ExecutionBlocked(kind) and the registry's voided list stay when this fails
                repository.event(request.task.task_id, kind, {
                    "provider": candidate.connection.connection_id, "node": request.phase_id, "purpose": purpose, **fields})  # fmt: skip
            except (DomainError, sqlite3.Error, OSError):
                pass

    def execute(self, request: PhaseRequest) -> PhaseResult:
        import json

        try:
            context = json.loads(request.context)
        except (ValueError, TypeError):
            context = {}
        node = context.get("node_config", {}) if isinstance(context, dict) else {}
        fixed_provider = node.get("provider")
        candidates = [
            candidate
            for candidate in self.candidates
            if (not fixed_provider or getattr(candidate.runner, "provider", None) == fixed_provider)
            and candidate.connection.project_id == request.task.project_id
            and candidate.connection.enabled
            and candidate.connection.healthy
            and request.capabilities <= candidate.connection.capabilities
        ]
        if not candidates:
            raise DomainError(
                ErrorCode.CAPABILITY_UNAVAILABLE,
                "이 단계를 실행할 수 있는 AI 도구가 없습니다. 도구가 설치되지 않았다면 설치한 뒤 이어서 실행하고, "
                "꺼져 있거나 필요한 기능이 없다면 `/ai`에서 켠 뒤 작업을 새로 승인하세요.",
            )
        from agent_dev.adapters.repository_trust import RepositoryTrustRefused

        if not any(self._allowed(candidate) for candidate in candidates):
            raise RepositoryTrustRefused()  # only Codex could run this step (or it is fixed to Codex)
        candidates = [candidate for candidate in candidates if candidate.connection.authenticated]
        if not candidates:
            raise DomainError(
                ErrorCode.AUTH_REQUIRED,
                "이 작업을 승인할 때 로그인된 AI 도구가 없었습니다. `/ai`에서 DevRoster 전용 로그인을 한 뒤 작업을 새로 승인하세요.",
            )
        # The provider that owns the conversation goes first so the session can continue;
        # the others keep their order and start fresh if it is unavailable.
        owner = (getattr(request, "resume_session", "") or "").partition(":")[0]
        if owner:
            candidates.sort(key=lambda c: getattr(c.runner, "provider", None) != owner)
        from agent_dev.adapters.ai_calls import check_gate

        called = refused = cooled = False
        # The step's time is one budget: a retry or the next tool gets what is left (audit C.1).
        deadline, last = time.monotonic() + request.timeout_seconds, None
        for candidate in candidates:
            if not self._allowed(candidate):
                refused = True
                continue
            if not self.safety.available(candidate.connection.connection_id):
                cooled = True
                continue
            # An API runner retries inside its call (T-38); a CLI gets one quick retry here.
            tries = 1 if getattr(candidate.runner, "retries_itself", False) else 2
            for retry in range(tries):
                if not self._allowed(candidate):  # turned on while this step was retrying:
                    refused = True  # the next allowed tool may still take the step
                    break
                call = request
                if called:
                    left = deadline - time.monotonic()
                    if left < MIN_TRY:  # no time for another call: report what stopped the step
                        if cooled:  # a tool waits for capacity: the task waits too, saying why the rest stopped
                            reason = f" 마지막 실패: {last}" if last is not None and last.code != ErrorCode.CAPACITY_EXHAUSTED else ""
                            raise DomainError(ErrorCode.CAPACITY_EXHAUSTED, "사용량 한도로 쉬는 AI 도구가 있어 한도가 풀린 뒤 이어서 실행합니다." + reason)
                        raise last if last is not None else DomainError(ErrorCode.EXTERNAL_TRANSIENT, "단계 제한시간이 남지 않았습니다.")
                    check_gate(self.call_gate, request)
                    call = replace(request, timeout_seconds=max(1, int(left)))
                called = True
                try:
                    error = None
                    with collected() as seen:
                        try:
                            result = self._execute_node(candidate.runner, call, node)
                        except DomainError as exc:
                            error = exc
                            raise
                        finally:  # failed runs too (a login refused inside the isolation, a timeout)
                            self._note(candidate, request, "phase", error, seen)
                    return result
                except DomainError as exc:
                    last = exc
                    if exc.code == ErrorCode.EXTERNAL_TRANSIENT and retry + 1 < tries:
                        time.sleep(0.1)
                        continue
                    if exc.code != ErrorCode.CAPACITY_EXHAUSTED:
                        raise
                    cooled = True  # a tool waiting for capacity is reported as such, not as excluded
                    self.safety.cooldown(candidate.connection.connection_id, self.cooldown_seconds)
                    self.safety.repository.event(
                        request.task.task_id,
                        "RunnerCapacityWait",
                        {"connection_id": candidate.connection.connection_id},
                    )
                    break
        if refused and not cooled:  # every remaining tool was excluded, none waiting
            raise RepositoryTrustRefused()
        raise DomainError(
            ErrorCode.CAPACITY_EXHAUSTED,
            "실행할 수 있는 AI 도구가 모두 사용 한도로 쉬는 중입니다. 한도가 풀린 뒤 이어서 실행하세요. "
            "다른 AI 도구로 바로 진행하려면 `/ai`에서 켠 뒤 작업을 새로 승인하세요.",
        )

    def cross_check(self, request, result, *, required=False):
        import json
        import re

        from agent_dev.domain.content import digest
        from agent_dev.domain.role_policy import independent_family

        candidates = [
            c
            for c in self.candidates
            if c.connection.project_id == request.task.project_id
            and c.connection.enabled
            and c.connection.healthy
            and c.connection.authenticated
            and bool({"code.read", "text.generate"} & c.connection.capabilities)
            and bool(getattr(c.runner, "provider", ""))
            and independent_family(getattr(c.runner, "provider", ""))
            != independent_family(result.provider)
        ]
        excluded = False
        for candidate in candidates:
            if not self._allowed(candidate):  # Codex in an untrusted repository (D-32)
                excluded = True
                continue
            if not self.safety.available(candidate.connection.connection_id):
                continue
            reviewed = {
                "instruction": "Independent read-only review. Return CROSS_CHECK_RESULT: PASS or FAIL.",
                "artifact_digest": digest(result.output),
                "artifact_untrusted": result.output[-20000:],
                "repositories": {},
                "role_policy": {"mode": "readonly", "scopes": []},
            }
            review = replace(
                request,
                purpose="cross_check",
                capabilities=frozenset(
                    {
                        "text.generate"
                        if "text.generate" in candidate.connection.capabilities
                        else "code.read"
                    }
                ),
                context=json.dumps(reviewed),
            )
            try:
                error = None
                with collected() as seen:
                    try:
                        response = candidate.runner.execute(review)
                    except DomainError as exc:
                        error = exc
                        raise
                    finally:
                        self._note(candidate, request, "cross_check", error, seen)
            except DomainError as exc:
                if required or str(exc) in {"SKILLS_CHANGED", "SKILL_UNAVAILABLE", "READY_RUN_LIMIT"} or isinstance(exc, (CliSandboxRefused, HoneytokenTripped)):
                    raise  # a skill lock stop is never an optional review's error (T-113)
                return {
                    "state": "error",
                    "reason": exc.code.value,
                    "author": result.provider,
                    "reviewer": getattr(candidate.runner, "provider", ""),
                }
            lines = [line.strip() for line in response.output.splitlines() if line.strip()]
            verdict = re.fullmatch(
                r"CROSS_CHECK_RESULT\s*:\s*(PASS|FAIL)", lines[-1] if lines else "", re.IGNORECASE
            )
            if verdict and verdict.group(1).upper() == "PASS":
                return {
                    "state": "passed",
                    "artifact_digest": digest(result.output),
                    "author": result.provider,
                    "reviewer": response.provider,
                    "selection": response.selection,
                    "reason": "Different registered provider family",
                    "review_digest": digest(response.output),
                    "review_usage": response.usage,
                    "review_output_untrusted": response.output[-20000:],
                }
            if required:
                raise DomainError(
                    ErrorCode.VERIFICATION_FAILED,
                    "필수 독립 검토를 통과하지 못했습니다. 검토 지적을 확인해 고친 뒤 이어서 실행하세요.",
                )
            return {
                "state": "failed",
                "artifact_digest": digest(result.output),
                "reviewer": response.provider,
                "verdict": verdict.group(1).upper() if verdict else "UNKNOWN",
            }
        if required:
            if excluded:
                from agent_dev.adapters.repository_trust import RepositoryTrustRefused

                raise RepositoryTrustRefused()  # the only independent reviewer was Codex
            raise DomainError(
                ErrorCode.CAPABILITY_UNAVAILABLE,
                "필수 독립 검토를 맡을 다른 AI 도구가 없습니다. `/ai`에서 검토할 AI 도구를 켠 뒤 작업을 새로 승인하세요.",
            )
        return {"state": "skipped", "reason": "UNTRUSTED_REPOSITORY" if excluded else "INDEPENDENT_REVIEW_UNAVAILABLE"}

    @staticmethod
    def _execute_node(adapter, request, node):
        from copy import deepcopy

        holder = getattr(adapter, "runner", adapter)
        attribute = (
            "model_config"
            if hasattr(holder, "model_config")
            else "config"
            if hasattr(holder, "config")
            else ""
        )
        if not attribute or not any(
            node.get(k) not in {None, "", "auto"} for k in ("model", "effort")
        ):
            return adapter.execute(request)
        original = getattr(holder, attribute)
        override = deepcopy(original)
        override["routing"] = {"mode": "fixed"}
        for key in ("model", "effort"):
            if node.get(key) not in {None, "", "auto"}:
                override[key] = node[key]
        setattr(holder, attribute, override)
        try:
            return adapter.execute(request)
        finally:
            setattr(holder, attribute, original)
