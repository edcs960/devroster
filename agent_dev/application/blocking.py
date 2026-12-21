"""A stop bound to the blocked transition that made it (T-170).

The stop report (domain/blocked_report) trusts only a stop whose ``ExecutionBlockLinked`` names
the task version its own lease-checked transition made: a late stop of a run that lost its lease
never transitions, so it never binds, and a later transition makes an older binding stale.
"""

from agent_dev.domain.errors import ErrorCode
from agent_dev.domain.status import TaskStatus
from agent_dev.domain.transitions import TransitionContext


def linked_fields(store, task_id: str, extra) -> dict:
    """The cause fields (``failure_repeat.blocked_fields``) with the generation of the stop."""
    if not extra:
        return {}
    return dict(extra, generation=int(getattr(store, "generation", lambda _task: 0)(task_id) or 0))


def bind(store, task_id: str, event_id, record) -> None:
    """After a lease-checked transition: this stop made the task version ``record`` carries."""
    version = getattr(record, "version", None)
    if event_id and isinstance(version, int):
        store.event(task_id, "ExecutionBlockLinked", {"event_id": event_id, "task_version": version})


def block(store, checkpoint, task_id, lease, reason, code=ErrorCode.POLICY_VIOLATION, kind=None, extra=None):
    """Record the stop, move a running task to blocked (or waiting for capacity), and bind the
    two when the stop has a cause (``extra``)."""
    current = store.task(task_id)
    target = (
        TaskStatus.WAITING_FOR_CAPACITY
        if code == ErrorCode.CAPACITY_EXHAUSTED
        else TaskStatus.BLOCKED
    )
    linked = linked_fields(store, task_id, extra)
    payload = {"code": code.value, "reason": reason, **({"kind": kind} if kind else {}), **linked}
    event_id = store.event(task_id, "ExecutionBlocked", payload)
    if current.state == TaskStatus.RUNNING:
        record = store.transition(
            task_id,
            target,
            TransitionContext(
                capacity_exhausted=target == TaskStatus.WAITING_FOR_CAPACITY,
                expected_version=current.version,
            ),
            lease,
        )
        if linked:
            bind(store, task_id, event_id, record)
    checkpoint(task_id, lease, reason)
    return {"task_id": task_id, "state": target.value, "error": code.value, "reason": reason, **({"kind": kind} if kind else {})}
