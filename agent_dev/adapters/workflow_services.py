"""Workflow services for a project folder, assembled above the runtime and the definitions."""

from pathlib import Path

from agent_dev.adapters.workflow_definitions import WorkflowDefinitions
from agent_dev.adapters.workflow_runtime import WorkflowRuntime


def definitions(config_root) -> WorkflowDefinitions:
    """WorkflowDefinitions on a new runtime for ``config_root`` (what WorkflowDefinitions(root) did)."""
    return WorkflowDefinitions(runtime=WorkflowRuntime(Path(config_root)))
