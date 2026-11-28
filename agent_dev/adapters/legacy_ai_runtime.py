"""A legacy runtime with the project's chosen shared AI tools (reads project setup, so above global_ai)."""

from pathlib import Path

from agent_dev.adapters.ai_providers import CLI_PROVIDERS
from agent_dev.adapters.global_ai import GlobalAi, selected_tools
from agent_dev.domain.errors import DomainError


def legacy_runtime(runtime: dict) -> dict:
    """Legacy runtime with the project's chosen shared AI tools; the file itself is unchanged.

    Used when a legacy run starts, so a new shared revision applies from the next run.
    Projects without ``ai_tools`` or an empty shared store keep their runtime as saved.
    """
    root = runtime.get("setup_configuration_root")
    if not root:
        return runtime
    try:
        from agent_dev.adapters.project_setup import ProjectSetup

        profile = ProjectSetup(Path(root)).current_profile()[2]
        selected = selected_tools(profile)
        if selected is None:
            return runtime
        store = GlobalAi()
        shared = store.read()
    except (DomainError, OSError, ValueError):
        return runtime
    if not shared["revision"]:
        return runtime
    import copy

    result = copy.deepcopy(runtime)
    tools = shared["values"]["tools"]
    chosen = [p for p in selected if tools[p]["enabled"]]
    cli = [p for p in chosen if p in CLI_PROVIDERS]
    if cli:
        result["runner"] = cli[0]
        result["runner_failover"] = dict(
            result.get("runner_failover", {}), enabled=len(cli) > 1, order=cli
        )
    for provider in chosen:
        config = {k: v for k, v in tools[provider].items() if k != "enabled"}
        result[provider] = dict(result.get(provider, {}), **config)
    result["ai_settings_origin"] = {
        "global_ai_revision": shared["revision"],
        "global_ai_digest": shared["digest"],
        "selected": selected,
    }
    return result
