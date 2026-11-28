"""One usage record per real AI call (T-26, decision D-16 A).

The adapters that talk to a provider build the record where the call ends — success or
failure — and hand it to the sink their owner gave them (a task event writer, a Studio usage
report). A call counts once it was really sent: a CLI process that started, an API request
that went out. Pre-checks that stop before that record nothing. Only reported counters are
kept; a failed call without a report is recorded with empty usage, never a guess.
"""

from __future__ import annotations

import logging
import time
import uuid

from agent_dev.domain.execution_limits import safe_usage
from agent_dev.domain.usage_record import valid

PURPOSES = {"phase", "repair", "session", "fallback", "cross_check", "studio", "drift"}
# Requests that start work afresh. Only a call made again after a failed call of one of these
# (a retry, another runner, a restarted session) waits for the budget pause: the failed call
# left nothing to keep. A first call is checked by the coordinators before the attempt, and
# repairs and cross-checks are never stopped halfway: the resume would pay again for the work
# they continue (as would a fallback right after a session, which is a first call).
FRESH = {"phase", "session", "fallback"}


def call_record(provider, model, usage, detail, *, failed, purpose="phase", attempt_id="", phase_id="", seconds=None):
    """The record of one provider call (the AICallUsage event payload)."""
    record = {
        "call_id": uuid.uuid4().hex,
        "attempt_id": str(attempt_id or ""),
        "phase_id": str(phase_id or ""),
        "purpose": purpose if purpose in PURPOSES else "phase",
        "provider": str(provider or ""),
        "model": str(model or "")[:200],
        "usage": safe_usage(usage if isinstance(usage, dict) else {}),
        "failed": bool(failed),
        "recorded_at": time.time(),
    }
    detail = valid(detail if isinstance(detail, dict) else {})
    if detail:
        record["usage_detail"] = detail
    if isinstance(seconds, (int, float)) and not isinstance(seconds, bool) and 0 <= seconds < 10**7:
        record["runner_seconds"] = round(seconds, 6)
    return record


def deliver(sink, record):
    """Hand a record to its sink. A sink failure is logged and never retries the provider call."""
    if sink is None:
        return
    try:
        sink(record)
    except Exception:  # The paid call already happened; recording must not undo it.
        logging.getLogger(__name__).exception("AI call usage could not be recorded")


def check_gate(gate, request):
    """Before calling again after a failed call: the owner's gate raises the budget pause when due."""
    if gate is not None and getattr(request, "purpose", "phase") in FRESH:
        gate(request)
