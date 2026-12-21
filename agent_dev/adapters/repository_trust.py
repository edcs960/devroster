"""Untrusted repositories do not run Codex CLI (T-30 part 4, D-32).

The way DevRoster runs Codex (--sandbox, see T-30 plan D6 and T-92) does not limit what its
shell reads outside the work folder, so a project marked "untrusted repository" never hands its content to Codex: workflow roles, cross
checks, restarts, drift reviews, Studio generation and review, and deliverable drafts. Login
and diagnostics do not read the repository and are not affected.

The decision is made right before every call from the approved snapshot OR the project's
latest profile, so turning the mark on applies to the next step of an already approved task.
A profile that cannot be read counts as untrusted (fail closed).
"""

from __future__ import annotations

import contextlib
import json
import os
import sqlite3
from dataclasses import dataclass
from pathlib import Path

from agent_dev.adapters import cli_sandbox, repository_hooks, sandbox_settings
from agent_dev.adapters.latest_profile import UNREADABLE, latest_profile
from agent_dev.domain.errors import DomainError, ErrorCode
from agent_dev.scm import github_target

CODEX = "codex_cli"
PROFILE_KEY = "repository_trust"

REFUSED = (
    "신뢰하지 않는 저장소라 Codex CLI를 쓰지 않습니다. 대신 쓸 수 있는 도구(Claude Code CLI·Gemini CLI·"
    "API 도구)를 AI 도구 설정에서 켜고 다시 승인해주세요."
)
CODEX_ONLY = (
    "신뢰하지 않는 저장소로 표시했지만 켜 둔 AI 도구가 Codex CLI뿐이라 작업을 실행할 수 없습니다. "
    "AI 도구 메뉴에서 Claude Code CLI·Gemini CLI·API 도구 중 하나를 켜주세요."
)
WARNING = (
    "신뢰하지 않는 저장소로 표시돼 Codex CLI는 이 작업에서 쓰지 않습니다. 이유: DevRoster가 Codex를 실행하는 "
    "방식으로는 작업 폴더 밖 파일 읽기를 제한하지 않습니다. 대체: Claude Code CLI·Gemini CLI(민감 파일 차단 "
    "규칙 적용) 또는 API 도구."
)
RECHECKED = "표시는 실행 때 다시 확인하므로 승인 뒤 설정을 바꾸면 결과가 달라질 수 있습니다."
SKIPPED_REVIEWER = "Codex 검토자는 신뢰하지 않는 저장소라 건너뛰었습니다."
OVERRIDE_REFUSED = "신뢰하지 않는 저장소 표시는 프로젝트 설정에서만 바꿀 수 있습니다(작업별 설정 불가)."
SHAPE_REFUSED = '신뢰하지 않는 저장소 설정 형식을 확인해주세요({"untrusted": true}만 허용).'


class RepositoryTrustRefused(DomainError):
    """A Codex call refused for an untrusted repository; the message is shown as is."""

    def __init__(self, message: str = REFUSED):
        super().__init__(ErrorCode.POLICY_VIOLATION, message)


@dataclass(frozen=True)
class TrustScope:
    """Where the latest mark is read: the run database and the project of the call."""

    db_path: str
    project_id: str
    snapshot_untrusted: bool
    profile_optional: bool = False  # Studio by its configuration folder: no database = no mark


def check_shape(value) -> None:
    """Profile value: absent, or exactly ``{"untrusted": true}`` (false is stored as absent)."""
    if value is None:
        return
    if not isinstance(value, dict) or set(value) != {"untrusted"} or value["untrusted"] is not True:
        raise DomainError(ErrorCode.INVALID_INPUT, SHAPE_REFUSED)


def marked(profile) -> bool:
    """The mark of a profile or snapshot. Only ``{"untrusted": true}`` is ever stored, so any
    other present value is malformed and counts as marked (fail closed)."""
    return isinstance(profile, dict) and PROFILE_KEY in profile  # a present null is malformed too


def latest_marked(db_path, project_id, *, profile_optional=False) -> bool:
    """The mark in the project's latest profile; True when it cannot be read."""
    if not db_path or not os.path.exists(db_path):
        return not profile_optional
    try:
        profile = latest_profile(db_path, project_id, never_saved={})  # never saved: unmarked
        return True if not isinstance(profile, dict) else marked(profile)  # damaged: fail closed
    except UNREADABLE:
        return True


def effective_untrusted(scope: TrustScope | None) -> bool:
    if scope is None:
        return False  # no repository behind the call (a Studio without a configuration folder)
    if scope.snapshot_untrusted:
        return True
    return latest_marked(scope.db_path, scope.project_id, profile_optional=scope.profile_optional)


def allows(provider, scope: TrustScope | None) -> bool:
    return provider != CODEX or not effective_untrusted(scope)


def refuse_codex(provider, scope: TrustScope | None) -> None:
    if not allows(provider, scope):
        raise RepositoryTrustRefused()


def studio_trust_scope(config_root, setup_factory) -> TrustScope | None:
    """Studio calls (generation, review): the project saved in that configuration folder.

    ``setup_factory`` is ``ProjectSetup`` (handed in: project_setup imports this module).
    """
    if config_root is None:
        return None
    try:
        setup = setup_factory(Path(config_root))
        project_id = setup.current_profile()[0]
        return TrustScope(str(setup.db_path), str(project_id), False, profile_optional=True)
    except Exception:  # noqa: BLE001 - the project cannot be identified: refuse Codex
        return TrustScope("", "", True)


def check_profile(profile) -> None:
    """A stored profile: the key is absent, or exactly ``{"untrusted": true}`` (null refused)."""
    cli_sandbox.check_profile(profile)  # T-73: the AI CLI isolation setting too
    repository_hooks.check_profile(profile)  # T-160 D1: the repository's hooks on publish
    github_target.check_profile(profile)  # T-161: HOST/OWNER/REPO when set
    sandbox_settings.check_profile(profile)  # T-199 R2: the CLI saves through here (its local_ports checked too)
    if isinstance(profile, dict) and PROFILE_KEY in profile:
        if profile[PROFILE_KEY] is None:
            raise DomainError(ErrorCode.INVALID_INPUT, SHAPE_REFUSED)
        check_shape(profile[PROFILE_KEY])


def check_snapshot_inputs(profile, override) -> None:
    """At approval: the mark is a project setting (a per-task override could clear it); the
    verification isolation too, and a profile's isolation fields are checked (T-60, D7)."""
    from agent_dev.adapters import gate_sandbox

    if isinstance(override, dict) and PROFILE_KEY in override:
        raise DomainError(ErrorCode.POLICY_VIOLATION, OVERRIDE_REFUSED)
    repository_hooks.check_override(override)  # T-160 D1: a project setting too
    gate_sandbox.check_override(override)
    cli_sandbox.check_override(override)  # T-73: never set or cleared per task
    github_target.check_profile(override)  # T-161: the same shape per task
    gate_sandbox.check_profile(profile)
    check_profile(profile)


def with_isolation(resolved: dict) -> dict:
    """The approved snapshot records the isolation mode explicitly and turns the CPU limit on;
    a snapshot without them (approved before) keeps running as it was approved (T-60)."""
    from agent_dev.adapters import gate_sandbox

    if isinstance(resolved.get("verification"), dict):
        resolved["verification"] = gate_sandbox.snapshot_verification(resolved["verification"])
    sandbox_settings.mark_ports(resolved)  # T-199 D17: with or without verification commands (their hooks too)
    return cli_sandbox.snapshot(resolved)  # T-73: the AI CLI isolation mode, named


def attach(registry, db_path, project_id, resolved):
    """Wire a task's registry and its CLI adapters to the decision made right before each call."""
    scope = TrustScope(str(db_path), str(project_id), marked(resolved))
    registry.provider_gate = lambda provider: allows(provider, scope)
    for candidate in getattr(registry, "candidates", []):
        if "trust_gate" in vars(type(candidate.runner)):
            candidate.runner.trust_gate = lambda provider: refuse_codex(provider, scope)
    return registry


def trusted_provider(ai, provider, trust):
    """Studio generation tool: a given Codex is refused (None); the default skips Codex for the
    next enabled tool of the shared order."""
    if provider:
        return provider if allows(provider, trust) else None
    enabled = [p for p, row in (ai["runners"] if ai else {}).items() if row.get("enabled")]
    return next((p for p in [ai["provider"] if ai else CODEX, *enabled] if allows(p, trust)), None)


def trusted_team(enabled, chosen, trust):
    """Studio review team candidates without Codex when untrusted; None when one was chosen
    by name or nothing is left (the caller shows the reason)."""
    if any(not allows(p, trust) for p in chosen or []):
        return None
    return [(p, family) for p, family in enabled if allows(p, trust)] or None


def handoff_trust_scope(config_root, imported) -> TrustScope:
    """Deliverable drafts: the execution project of the handoff (not the Studio id), marked when
    any task snapshot of the handed-off plan was approved untrusted."""
    try:
        from agent_dev.adapters.workspace_locator import workspace_locations

        db_path = workspace_locations(Path(config_root).expanduser().resolve()).state_db
        uri = Path(db_path).resolve().as_uri() + "?mode=ro"
        with contextlib.closing(sqlite3.connect(uri, uri=True, timeout=5)) as connection:
            rows = connection.execute(
                "SELECT s.resolved_json FROM tasks t JOIN input_snapshots s ON s.task_id=t.id "
                "WHERE t.plan_id=?",
                (imported.get("plan_id"),),
            ).fetchall()
        loaded = [json.loads(row[0]) for row in rows]
        snapshot = any(not isinstance(item, dict) or marked(item) for item in loaded)  # damaged: closed
        return TrustScope(str(db_path), str(imported["project_id"]), snapshot)
    except (sqlite3.Error, OSError, ValueError, TypeError, KeyError):
        return TrustScope("", "", True)


def _graph(item) -> dict:
    """The workflow graph a run would use, read the same way as the approval does: a frozen
    graph, a selected workflow (wrapped in ``document`` or not), or the legacy phase list."""
    if isinstance(item.get("workflow_graph"), dict):
        return item["workflow_graph"]
    selected = item.get("workflow")
    if isinstance(selected, dict) and selected:
        graph = selected.get("document", selected)
        return graph if isinstance(graph, dict) else {}
    phases = item.get("phases")
    if isinstance(phases, list) and phases:
        from agent_dev.domain.role_policy import legacy_role
        from agent_dev.domain.workflow_graph import legacy

        try:
            phases = [{"id": p} if isinstance(p, str) else p for p in phases]
            graph = legacy(phases)
            for phase, node in zip(phases, graph["nodes"], strict=True):
                node["role_id"] = legacy_role(phase)  # the canonical role, as the approval names it
            return graph
        except (DomainError, KeyError, TypeError, ValueError):
            return {}
    return {}


def trust_warning(pairs) -> str:
    """Approval preview (D5, a warning only): ``pairs`` are (profile the snapshot will freeze,
    with shared AI tools composed; that task's project latest mark)."""
    from agent_dev.domain.role_policy import policy

    blocked: list[str] = []
    shown = False
    for item, latest in pairs:
        if not (latest or marked(item)):
            continue
        shown = True
        others = [
            set(row.get("capabilities", []))
            for row in item.get("runners", [])
            if row.get("enabled") is True and row.get("provider") != CODEX
        ]
        nodes = [n for n in _graph(item).get("nodes", []) if isinstance(n, dict) and n.get("kind") == "role"]
        if not nodes and not others:
            blocked.append("모든 단계")
        for node in nodes:
            try:
                needed = set(policy(node["role_id"])["capabilities"])
            except (KeyError, ValueError, TypeError):
                needed = {"code.read", "code.write"}
            if node.get("provider") == CODEX or not any(needed <= caps for caps in others):
                blocked.append(str(node.get("label") or node.get("id")))
    if not shown:
        return ""
    unreachable = f" 이대로 승인하면 다음 단계를 실행할 수 없습니다: {', '.join(dict.fromkeys(blocked))}." if blocked else ""
    return WARNING + unreachable + " " + RECHECKED


def annotate(result, warning: str):
    return dict(result, trust_warning=warning) if warning else result


def approved_warning(repository, task_ids) -> str:
    """After approving (terminal, messenger): the snapshots just frozen and the latest mark."""
    try:
        path = str(repository.db.path)
        return trust_warning([
            (repository.snapshot(task_id)["resolved"], latest_marked(path, repository.task(task_id).project_id))
            for task_id in task_ids
        ])  # fmt: skip
    except Exception:  # noqa: BLE001 -- the approval is saved; the run decides again anyway
        return ""
