"""Estimated cost of a task's recorded AI calls under the usage policy it was approved with."""

from agent_dev.adapters import price_catalog
from agent_dev.adapters.state.sqlite.store import WorkflowRepository
from agent_dev.adapters.usage_events import usage_calls
from agent_dev.domain.errors import DomainError
from agent_dev.domain.usage_policy import estimate


def task_policy(repository, task_id):
    try:
        resolved = repository.snapshot(task_id)["resolved"]
    except DomainError:
        return None
    return price_catalog.resolve(resolved.get("usage_policy"))


def task_basis(repository, task_id):
    from agent_dev.domain.usage_policy import cost_basis

    try:
        return cost_basis(repository.snapshot(task_id)["resolved"])
    except DomainError:
        return 1


def cost(db, task_id):
    repository = WorkflowRepository(db)
    policy = task_policy(repository, task_id)
    summary = estimate(policy, usage_calls(db, task_id), task_basis(repository, task_id))
    summary["studio_calls"] = "Studio 생성 사용량은 작업과 연결된 기록이 없어 합산하지 않습니다."
    return summary
