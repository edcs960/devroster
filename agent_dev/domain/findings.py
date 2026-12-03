"""A finding's retry budget key, the same on the linear and the DAG path (T-34, audit #8).

The budget (``store.reenter``) counts re-entries per key. The key is what repeats — the task,
the node that raised the issue, the re-entry target and the issue's category — never the
model's wording: a rephrased ``root_cause`` or a new word for the issue type must not reset it.
The full decision, root cause included, is still recorded in the ``FindingDetected`` event.
"""

from __future__ import annotations

from agent_dev.domain.content import digest

# The issue types a role may report; anything else is "other". A fixed list bounds the keys
# per (node, target) to len(ISSUE_TYPES), whatever words a model uses (T-49 D5).
ISSUE_TYPES = (
    "implementation", "verification", "design", "requirements", "tests", "security", "documentation", "other",
)  # fmt: skip

ISSUE_TYPE_RULE = (
    "When handoff_status is not pass, issue_type is exactly one of: " + ", ".join(ISSUE_TYPES) + ". "
    "Any other value is counted as other."
)


def issue_category(value) -> str:
    """``issue_type`` from a control block, bounded to ``ISSUE_TYPES`` (unknown: ``other``)."""
    text = value.strip().lower() if isinstance(value, str) else ""
    return text if text in ISSUE_TYPES else "other"


def retry_fingerprint(task_id: str, node_id: str, target: str, issue_type) -> str:
    """The retry budget key of a finding: task, raising node, re-entry target, issue category."""
    return digest([task_id, node_id, target, issue_category(issue_type)])
