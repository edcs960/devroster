"""Checks made before a plan approval is stored (T-192)."""

from agent_dev.adapters.secrets import merged, require_readable
from agent_dev.domain import design_criteria
from agent_dev.domain.errors import DomainError, ErrorCode


def snapshot_masks(store, root, plan_id: str, listed=None) -> tuple[str, ...] | None:
    """The mask list new snapshots of a plan are resolved with, read once in the snapshot's
    settings folder (T-173): None for a handoff plan or when every task has its snapshot. A
    direct-design plan whose design holds a registered value (as written, or joined over
    comments, list marks or table cells as the criteria read it) is refused here, before the
    approval, a snapshot or a worktree is made: ``design refine`` masks it in a new version."""
    direct = not store.db.rows("SELECT 1 FROM handoff_imports WHERE plan_id=?", (plan_id,))
    unbound = store.db.rows("SELECT 1 FROM tasks WHERE plan_id=? AND snapshot_id IS NULL", (plan_id,))
    if not (direct and unbound):
        return None
    masks = require_readable(root) if listed is None else tuple(listed)  # ``listed``: the web compare's list (T-201)
    rows = store.db.rows(
        "SELECT d.content FROM task_plans p JOIN design_documents d"
        " ON d.id=p.design_id AND d.version=p.design_version WHERE p.id=?",
        (plan_id,),
    )
    if rows and design_criteria.holds(rows[0]["content"], merged(store.secrets, masks)):
        raise DomainError(ErrorCode.POLICY_VIOLATION, design_criteria.REFUSED)
    return masks
