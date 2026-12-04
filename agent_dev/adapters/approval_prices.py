"""API models a run approval would use that no price is known for (D-03: warn, never block).

Two readings of the same rule (``domain.usage_policy.api_models`` / ``unpriced``):

- before approving (``preview_plan``, ``preview_profile``): the profile each task's snapshot will
  be made from (a handoff task's pinned profile version, otherwise the latest), with the task's
  override. It never resolves a snapshot (that prepares worktrees) and never probes CLI logins:
  shared AI tools are composed from what is stored.
- after approving (``approved``): the snapshots just frozen, which are what the run uses.

A failure here never fails or changes an approval: it becomes a note that the check did not run.
"""

from __future__ import annotations

import json
import time

from agent_dev.adapters import price_catalog
from agent_dev.adapters.global_ai import GlobalAi, compose_runners, selected_tools
from agent_dev.adapters.skill_lock import skill_changes
from agent_dev.domain.errors import DomainError
from agent_dev.domain.usage_policy import (
    api_models,
    cost_basis,
    price_warning,
    unpriced,
    unpriced_metered,
    without_daily_cap,
)

NOT_CHECKED = "가격 설정을 읽지 못해 비용을 추정할 수 없는 종량제 AI 모델이 있는지 확인하지 못했습니다. 승인에는 영향이 없습니다."


def _check(items, when, basis=None):
    """{"rows": unpriced models, "problem": ""} or the reason the check could not run.

    Cost basis 2 (every approval from T-16 on): pay-per-use tools, CLIs included; basis 1
    (an older snapshot): API tools as before.
    """
    try:
        found = {}
        for resolved in items:
            policy = price_catalog.resolve(resolved.get("usage_policy"))
            if (basis or cost_basis(resolved)) == 2:
                pairs = api_models(resolved.get("runners"), resolved.get("workflow"), include_cli=True)
                rows = unpriced_metered(policy, pairs, when)
            else:
                rows = unpriced(policy, api_models(resolved.get("runners"), resolved.get("workflow")), when)
            for row in rows:
                found[(row["provider"], row["model"])] = row
        return {"rows": [found[key] for key in sorted(found)], "problem": ""}
    except Exception:  # noqa: BLE001 -- A warning must never fail or change an approval.
        return {"rows": [], "problem": NOT_CHECKED}


def annotate(result, check):
    """``result`` with ``price_warnings``/``price_warning`` when there is something to say."""
    if check["rows"]:
        return dict(result, price_warnings=check["rows"], price_warning=price_warning(check["rows"]))
    if check["problem"]:
        return dict(result, price_warning=check["problem"])
    return result


def _with_shared_runners(profile):
    """Shared AI tools as a snapshot would compose them, from stored values only (no probe)."""
    selected = selected_tools(profile)
    if selected is None:
        return profile
    store = GlobalAi()
    shared = store.read()
    if not shared["revision"]:
        return dict(profile, runners=[])  # Approval itself will ask for the shared tools first.
    return dict(profile, runners=compose_runners(shared, selected, store.auth(), {}))


def profile_row(db, project_id, scope):
    """The profile a snapshot uses: the handoff's pinned version, or the project's latest."""
    if scope:
        rows = db.rows(
            "SELECT * FROM project_profile_versions WHERE project_id=? AND version=?",
            (project_id, scope.get("profile_version")),
        )
        if not rows or rows[0]["digest"] != scope.get("profile_digest"):
            return None  # Approval refuses this task itself.
        return rows[0]
    rows = db.rows(
        "SELECT * FROM project_profile_versions WHERE project_id=? ORDER BY version DESC LIMIT 1", (project_id,)
    )
    return rows[0] if rows else None


def _merged(stored, override):
    """The snapshot-to-be; an override cannot clear the stored mark (the approval refuses it)."""
    from agent_dev.adapters.workflow_runtime import merge

    profile = merge(stored, override)
    profile.pop("repository_trust", None)  # the override's value never counts
    if isinstance(profile.get("usage_policy"), dict):  # the daily cap is not frozen (T-72)
        kept = without_daily_cap(profile["usage_policy"])
        if kept is None:
            profile.pop("usage_policy")
        else:
            profile["usage_policy"] = kept
    if isinstance(stored, dict) and "repository_trust" in stored:
        profile["repository_trust"] = stored["repository_trust"]
    return profile


def plan_items(db, plan_id):
    """Each task's future snapshot profile and the plan's projects, read-only."""

    items, projects = [], []
    for task in db.rows("SELECT project_id,definition_json FROM tasks WHERE plan_id=? ORDER BY rowid", (plan_id,)):
        definition = json.loads(task["definition_json"] or "{}")
        row = profile_row(db, task["project_id"], definition.get("handoff_scope"))
        if row is None:
            continue
        stored = json.loads(row["content_json"])
        items.append(_with_shared_runners(_merged(stored, definition.get("config_override") or {})))
        projects.append(task["project_id"])
    return items, projects


def preview_plan(db, plan_id, clock=time.time):
    """Before ``plan.approve``: each task's future snapshot profile, read-only."""
    try:
        items, _projects = plan_items(db, plan_id)
    except Exception:  # noqa: BLE001 -- Advisory only; approval reports its own errors.
        return {"rows": [], "problem": NOT_CHECKED}
    return _check(items, clock(), basis=2)  # The approval will freeze cost basis 2.


def trust_preview(db, plan_id=None, profile=None, override=None, project_id=None):
    """Before ``plan.approve``/``task.quick``: the untrusted-repository warning (D-32, D5)."""
    from agent_dev.adapters import repository_trust

    try:
        if plan_id is not None:
            items, projects = plan_items(db, plan_id)
        else:
            items, projects = [_with_shared_runners(_merged(profile or {}, override or {}))], [project_id]
        path = str(db.path)
        return repository_trust.trust_warning(
            [(item, bool(p) and repository_trust.latest_marked(path, p)) for item, p in zip(items, projects, strict=True)]
        )
    except Exception:  # noqa: BLE001 -- Advisory only; the run decides again before each call.
        return ""


def preview_profile(profile, override=None, clock=time.time):
    """Before a run made from ``profile`` with ``override`` (``task.quick``: its own graph)."""
    from agent_dev.adapters.workflow_runtime import merge

    try:
        items = [_with_shared_runners(merge(profile or {}, override or {}))]
    except Exception:  # noqa: BLE001 -- Advisory only.
        return {"rows": [], "problem": NOT_CHECKED}
    return _check(items, clock(), basis=2)


def approved(repository, task_ids, clock=time.time):
    """After approving: the snapshots just frozen for ``task_ids``."""
    items = []
    try:
        for task_id in task_ids:
            try:
                items.append(repository.snapshot(task_id)["resolved"])
            except DomainError:
                continue
    except Exception:  # noqa: BLE001 -- The approval is already saved; never fail it here.
        return {"rows": [], "problem": NOT_CHECKED}
    return _check(items, clock())


def sandbox_preview(db, plan_id=None, profile=None, override=None) -> dict:
    """Before ``plan.approve``/``task.quick``: the isolation line (T-103). A profile or override
    the approval refuses (``check_profile``/``check_override``) gets no line: the refusal says it."""
    from agent_dev.adapters import gate_sandbox, sandbox_approval

    empty = {"note": "", "warning": ""}
    try:
        if plan_id is not None:
            pairs = []
            for task in db.rows("SELECT project_id,definition_json FROM tasks WHERE plan_id=? ORDER BY rowid", (plan_id,)):
                definition = json.loads(task["definition_json"] or "{}")
                row = profile_row(db, task["project_id"], definition.get("handoff_scope"))
                if row is not None:
                    pairs.append((json.loads(row["content_json"]), definition.get("config_override") or {}))
        else:
            pairs = [(profile or {}, override or {})]
        for stored, extra in pairs:
            gate_sandbox.check_profile(stored)
            gate_sandbox.check_override(extra)
        return sandbox_approval.approval_summary(*sandbox_approval.approval_inputs(_merged(s, o) for s, o in pairs))
    except Exception:  # noqa: BLE001 -- Advisory only; the approval decides and reports its own errors.
        return empty


def skills_preview(project_root) -> str:
    """Before an approval: a line when the project's own ``.ai/skills`` has edits not committed
    (T-117). The approval copies the skills from the project folder as they are on disk
    (workflow_runtime: skills_snapshot(project_root)), the work folder starts from the commit, so
    those edits reach the roles only as the approved copy, never on the branch."""
    names = skill_changes(project_root)  # never a git command that runs the repository's filters
    count = len(names or [])
    if not count:
        return ""
    return (f"커밋하지 않은 스킬 수정 {count}개는 역할에게 승인 사본으로만 전달되고 작업 폴더(브랜치)에는 들어가지 "
            "않습니다. 브랜치에도 남기려면 커밋한 뒤 승인하세요.")  # fmt: skip


def with_sandbox(result, repository, task_ids):
    """``result`` with ``sandbox_note``/``sandbox_warning`` for the snapshots just approved."""
    summary = sandbox_approved(repository, task_ids)
    extra = {key: summary[name] for key, name in (("sandbox_note", "note"), ("sandbox_warning", "warning")) if summary[name]}
    return dict(result, **extra)


def sandbox_approved(repository, task_ids) -> dict:
    """After approving: the same line from the snapshots just frozen (CLI and messenger)."""
    from agent_dev.adapters import sandbox_approval

    try:
        resolved = []
        for task_id in task_ids:
            try:
                resolved.append(repository.snapshot(task_id)["resolved"])
            except DomainError:
                continue
        return sandbox_approval.approval_summary(*sandbox_approval.approval_inputs(resolved, missing="off"))
    except Exception:  # noqa: BLE001 -- The approval is already saved; never fail it here.
        return {"note": "", "warning": ""}
