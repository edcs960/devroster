"""One generation forward for a reentry: shared by the store's reentry and a person's note (T-176).

The steps in ``phase_ids`` run again; every other passed step and node is carried into the new
generation as it was, and terminal attempts are never changed. Runs inside the caller's
transaction, after the caller checked its lease.
"""

import uuid

from agent_dev.domain.content import digest


def advance(repository, connection, task_id: str, phase_ids: list[str], lease: dict) -> int:
    """The new generation (the task version goes up with it)."""
    generation = connection.execute(
        "SELECT generation+1 FROM tasks WHERE id=?", (task_id,)
    ).fetchone()[0]
    # Reuse unaffected passes in the new generation; never mutate terminal attempts.
    passed = connection.execute(
        "SELECT * FROM phase_attempts WHERE task_id=? AND state='passed' AND generation=?",
        (task_id, generation - 1),
    ).fetchall()
    for attempt in passed:
        if attempt["phase_id"] not in phase_ids:
            number = connection.execute(
                "SELECT MAX(attempt_no)+1 FROM phase_attempts WHERE task_id=? AND phase_id=?",
                (task_id, attempt["phase_id"]),
            ).fetchone()[0]
            key = digest(
                [task_id, attempt["phase_id"], generation, "inherited", attempt["id"]]
            )
            connection.execute(
                "INSERT INTO phase_attempts VALUES(?,?,?,?,?,'passed',?,?,?,?,?)",
                (
                    uuid.uuid4().hex,
                    task_id,
                    attempt["phase_id"],
                    number,
                    generation,
                    key,
                    lease["resource"],
                    lease["token"],
                    repository.clock(),
                    repository.clock(),
                ),
            )
    old_nodes = connection.execute(
        "SELECT * FROM workflow_node_runs WHERE task_id=? AND generation=? AND state IN ('passed','skipped')",
        (task_id, generation - 1),
    ).fetchall()
    for node in old_nodes:
        if node["node_id"] not in phase_ids:
            connection.execute("INSERT INTO workflow_node_runs VALUES(?,?,?,?,?,?,?)",
                (task_id,node["node_id"],generation,node["state"],node["input_digest"],node["result_json"],0))
    connection.execute("UPDATE tasks SET generation=?,version=version+1 WHERE id=?", (generation, task_id))
    return generation
