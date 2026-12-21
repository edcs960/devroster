"""Where every real AI call of a task is recorded and gated (moved out of workflow_runtime, T-172).

``call_sink`` saves one call record right after the call ends; ``call_gate`` is asked before a
fresh call (the task's budget pause and the workspace's daily cap). The runtime's registry hands
both to the adapters that record calls.
"""

from __future__ import annotations

import logging
import time
from collections.abc import Callable
from typing import Any

from agent_dev.domain.errors import DomainError, ErrorCode


def call_sink(store: Any, task_id: str, policy: Any = None, unsaved: dict | None = None) -> Callable[[dict], None]:
    def record(call):
        for delay in (0.05, 0.2, None):
            try:
                store.event(task_id, "AICallUsage", call)
                break
            except Exception:
                if delay is None:
                    # The attempt's RunnerUsage carries it instead (never a silent zero).
                    if unsaved is not None:
                        unsaved.setdefault(call.get("attempt_id") or "", []).append(call)
                    raise
                time.sleep(delay)  # Same call_id again: readers count it once.
        # Budget alerts right after each call, a failed one too. Its own transaction, after
        # the record is committed: a failure here never undoes the record or calls again.
        thresholds = getattr(store, "record_usage_thresholds", None)
        if thresholds:
            try:
                thresholds(task_id, policy)
            except Exception:
                logging.getLogger(__name__).exception("Budget alerts could not be checked after an AI call")

    return record


def send_gate(store: Any, task_id: str, skill_check: Callable[[], None], box: dict | None = None) -> Callable[[], None]:
    """Right before every send of a task's runners (repairs, reviews and retries included): the
    skill lock, then a ready run's guard when one is set (T-172 D43). ``box["unsaved"]`` is the
    registry's records not saved yet; the registry is made after the runners, so it comes later."""

    def gate():
        skill_check()
        guard = getattr(store, "run_guard", None)
        if guard is not None:
            unsaved = (box or {}).get("unsaved") or {}
            guard.require_send(task_id, [call for calls in unsaved.values() for call in calls])

    return gate


def call_gate(store: Any, task_id: str, policy: Any = None, unsaved: dict | None = None) -> Callable[[Any], None]:
    def gate(_request):
        pause = getattr(store, "budget_pause", None)
        # Records that could not be saved yet still cost money.
        pending = [call for calls in (unsaved or {}).values() for call in calls]
        paused = (pause(task_id, policy, pending) if pending else pause(task_id, policy))[0] if pause else False
        if paused:
            # Both coordinators turn this into a blocked task the user can resume.
            raise DomainError(ErrorCode.POLICY_VIOLATION, paused if isinstance(paused, str) else "BUDGET_PAUSE")

    return gate
