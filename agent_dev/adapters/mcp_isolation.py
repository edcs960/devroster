"""The isolation a shared stdio MCP connection runs with (T-125 2b).

Every stdio connection runs isolated by default ("prefer"; the project's verification isolation
"require" makes it "require"): the server writes only its own cache and temporary folder, reads
no secret and, unless the connection allows the network, reaches no address (gate_sandbox
``cache_only``). Where isolation cannot apply it runs as before and says why: a container runtime
(docker, podman: the isolation cannot reach what it runs), Windows, or a workspace whose location
could not be settled (its cache could not be found again by a clear). ``preview`` is what the
confirmation shows, computed without any side effect (no probe, no cache, no lock); what a run
actually got is ``McpClient.isolation``, recorded by the caller (``summary``).
"""

import os
from pathlib import Path

from agent_dev.adapters import gate_sandbox, sandbox_env
from agent_dev.adapters.workspace_locator import settings_root, workspace_locations
from agent_dev.domain import launch_policy
from agent_dev.domain.errors import DomainError

CONTAINER = "컨테이너(docker·podman)는 이 격리로 막을 수 없습니다"
WINDOWS = "Windows에서는 격리하지 않습니다"
UNSETTLED = "작업 공간 위치를 확정하지 못해 격리 캐시를 둘 수 없습니다"
KEYS = ("state", "tool", "network")
# What a record keeps as the reason: one of these fixed texts, never the message it came with
# (a refusal or a preparation failure names real paths).
REASONS = {"refused": "격리할 수 없어 실행하지 않았습니다", "unavailable": "격리 도구를 쓸 수 없어 격리 없이 실행했습니다"}
FIXED = (CONTAINER, WINDOWS, UNSETTLED)


def locations_of(config):
    """The workspace whose cache a clear finds: resolved like worktrees.clear_sandbox_cache
    (spec_maker: a legacy layout's project folder resolves to its engine folder), or None."""
    try:
        return workspace_locations(settings_root(Path(config)))
    except (DomainError, OSError):
        return None


def mode(profile) -> str:
    verification = (profile or {}).get("verification") if isinstance(profile, dict) else None
    sandbox = verification.get("sandbox") if isinstance(verification, dict) else None
    return "require" if sandbox == "require" else "prefer"


def network(row) -> bool:
    return row.get("network") is True  # stored only when on (T-125 3)


def decide(row, real_path, *, locations, profile, timeout):
    """(spec, None) to run isolated, or (None, isolation) to run as before with the reason."""
    if launch_policy.is_container(row.get("command") or [], real_path or ""):
        return None, {"state": "unavailable", "reason": CONTAINER, "network": True}
    if os.name == "nt":
        return None, {"state": "unavailable", "reason": WINDOWS, "network": True}
    chosen = mode(profile)
    if locations is None:
        return _unsettled(chosen)
    spec = gate_sandbox.spec_for(
        {"verification": {"sandbox": chosen}}, bindings={}, locations=locations, kind="mcp",
        network=network(row), timeout=timeout, cache_anchor=sandbox_env.mcp_anchor(locations.config_root, row["id"]),
        cache_only=True,
    )  # fmt: skip
    if not spec.cache_record:
        return _unsettled(chosen)
    return spec, None


def _unsettled(chosen):
    if chosen == "require":
        raise gate_sandbox.SandboxUnavailable(UNSETTLED)
    return None, {"state": "unavailable", "reason": UNSETTLED, "network": True}


def preview(row, real_path, profile) -> dict:
    """What the confirmation says this connection will run with (no probe, cache or lock)."""
    if launch_policy.is_container(row.get("command") or [], real_path or ""):
        return {"state": "container", "reason": CONTAINER}
    if os.name == "nt":
        return {"state": "none", "reason": WINDOWS}
    return {"state": "planned", "mode": mode(profile), "network": network(row)}


def summary(isolation) -> dict | None:
    """What a check result or a read event keeps: the state, tool, network and a fixed reason
    (never a path, argv, value or the message a failure came with)."""
    if not isinstance(isolation, dict):
        return None
    kept = {key: isolation[key] for key in KEYS if key in isolation}
    reason = isolation.get("reason")
    if reason in FIXED:
        kept["reason"] = reason
    elif kept.get("state") in REASONS:
        kept["reason"] = REASONS[kept["state"]]
    return kept
