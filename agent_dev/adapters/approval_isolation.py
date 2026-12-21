"""What an approval freezes about isolation, computed once for the confirmation and the snapshot (T-201).

The confirmation line (mode, network, local ports) used to read the latest profile while the
approval froze a handoff's pinned profile, its scope, the approved hooks or an existing snapshot.
Both now go through the functions here: ``basis`` reads the approval inputs once (each task's
profile version and digest, the hook bundle for new tasks, existing snapshot IDs, the plan's
version and digest) and ``views`` turns them into what each task's snapshot will hold.
"""

from __future__ import annotations

import json
from typing import NamedTuple

from agent_dev.adapters import ai_hooks, repository_trust, workspace_trust
from agent_dev.adapters.secrets import merged, registered_secrets, require_readable
from agent_dev.adapters.workspace_locator import project_root, settings_root
from agent_dev.domain.content import canonical, digest, redact
from agent_dev.domain.errors import DomainError, ErrorCode
from agent_dev.domain.profile_keys import unknown_keys_problem
from agent_dev.domain.test_evidence import invalid_levels

BASE = {"schema_version": 1, "tools": [], "allowed_paths": []}
HANDOFF_CHANGED = "고정된 인계 프로필이 바뀌었습니다."
MODULE_GONE = "고정된 인계 모듈을 쓸 수 없습니다."
DRAFT_CHANGED = "계획 초안의 작업 해시가 기록과 다릅니다."
HOOKS_UNREADABLE = "프로젝트 훅(.ai/hooks)을 읽지 못했습니다. 프로젝트 설정 > AI 지침 > 프로젝트 훅에서 확인해주세요."
NO_PROFILE = "프로젝트 설정을 먼저 저장해주세요."
UNREADABLE = "격리 설정을 읽지 못했습니다."
DESIGNS_FIXED = "approved_designs는 작업마다 바꿀 수 없습니다."
RECONFIRM = (
    "확인한 뒤 입력이나 프로젝트 설정·훅이 바뀌었거나 다른 요청이 먼저 승인했습니다. "
    "'입력·범위 확인'을 다시 눌러 확인한 뒤 실행해주세요."
)
# T-201: a confirmation shows only fixed texts; any other refusal is said when the approval runs.
REFUSED = "지금 설정으로는 이 승인이 거부됩니다. 승인을 실행하면 거부 이유를 볼 수 있습니다."
SHOWN = frozenset({HANDOFF_CHANGED, MODULE_GONE, DRAFT_CHANGED, HOOKS_UNREADABLE, NO_PROFILE, UNREADABLE, ai_hooks.UNAPPROVED})
PROFILE_KEYS = {
    "repository_trust", "repository_hooks",  # D-32 / T-160 D1: present only when on
    "repositories",
    "phases",
    "role_context",
    "verification",
    "runners",
    "allowed_paths",
    "tools",
    "schema_version",
    "notification",
    "retention",
    "knowledge",
    "execution_limits",
    "context_policy",
    "output_language",
    "environment_keys",
    "workflow",
    "role_files",
    "test_paths",
    "document_paths",
    "design_references",
    "approved_designs",
    "roles",
    "preview_services",
    "usage_policy",
    "skills",
    "ai_tools", "cli_sandbox",  # T-73: the AI CLI isolation (a project setting)
    "wiki_dir",
    "completion",
    "drift",
}


class Basis(NamedTuple):
    """``token``: the approval inputs as JSON; ``bundle``: the hooks read for new tasks;
    ``views``: each task's isolation part as its snapshot will hold it."""

    token: dict
    bundle: dict | None
    views: list


def merge(base, override):
    result = dict(base)
    for key, value in override.items():
        result[key] = (
            merge(result[key], value)
            if isinstance(value, dict) and isinstance(result.get(key), dict)
            else value
        )
    return result


def profile_row(db, project_id, scope=None):
    """The profile a snapshot uses: the handoff's pinned version (None when it changed), or the latest."""
    if scope:
        rows = db.rows(
            "SELECT * FROM project_profile_versions WHERE project_id=? AND version=?",
            (project_id, scope.get("profile_version")),
        )
        if not rows or rows[0]["digest"] != scope.get("profile_digest"):
            return None
        return rows[0]
    rows = db.rows(
        "SELECT * FROM project_profile_versions WHERE project_id=? ORDER BY version DESC LIMIT 1", (project_id,)
    )
    return rows[0] if rows else None


def snapshot_profile(db, project_id, scope, pin=None):
    """The profile row a snapshot freezes: the confirmed version (``pin``, from ``pins``), else
    ``profile_row``. A confirmed row that is gone or changed asks to confirm again (T-201 D3)."""
    if pin is not None:
        rows = db.rows(
            "SELECT * FROM project_profile_versions WHERE project_id=? AND version=?", (project_id, pin["profile"][0])
        )
        if not rows or rows[0]["digest"] != pin["profile"][1]:
            raise DomainError(ErrorCode.STALE_VERSION, RECONFIRM)
        return rows[0]
    row = profile_row(db, project_id, scope)
    if row is None:
        raise DomainError(
            ErrorCode.POLICY_VIOLATION if scope else ErrorCode.INVALID_INPUT, HANDOFF_CHANGED if scope else NO_PROFILE
        )
    return row


def pins(found: Basis) -> dict:
    """What each new task's snapshot freezes from a basis, by task ID (None for a quick fix):
    its profile version and digest, its scope, and the hook bundle read with it."""
    return {
        entry.get("id"): entry if "snapshot" in entry else dict(entry, hooks=found.bundle)
        for entry in found.token["tasks"]
    }


def frozen_base(profile, override):
    """The profile and a task's override as the snapshot freezes them, after the approval's checks."""
    if (problem := unknown_keys_problem(profile, override, PROFILE_KEYS)) is not None:
        raise DomainError(ErrorCode.INVALID_INPUT, problem)  # e.g. an override's project_hooks (T-201)
    repository_trust.check_snapshot_inputs(profile, override)
    if "approved_designs" in override:
        # Approved designs change only through the approval flow (T-28), never per task.
        raise DomainError(ErrorCode.POLICY_VIOLATION, DESIGNS_FIXED)
    resolved = repository_trust.with_isolation(merge(BASE, merge(profile, override)))
    # Profiles from the CLI are not checked field by field; a snapshot must not freeze a
    # test level a report cannot read.
    if wrong := invalid_levels(resolved.get("verification", {}).get("commands", [])):
        raise DomainError(
            ErrorCode.INVALID_INPUT,
            "검증 명령의 시험 단계는 unit·integration·system·check 중 하나여야 합니다: " + ", ".join(wrong),
        )
    return resolved


def complete_masks(root):
    """The complete mask list an approval stores with, read in the runtime's settings folder."""
    config = settings_root(root)
    return merged(registered_secrets(config), require_readable(config))


def scoped_verification(verification, scope):
    """A handoff task's verification: only its selected gates, and only its module's commands."""
    module = scope["module_id"]
    return dict(
        verification,
        commands=[
            c
            for c in verification.get("commands", [])
            if c["name"] in scope["verification_gates"] and c.get("repository") == module
        ],
        required_gates=[g for g in verification.get("required_gates", []) if g in scope["verification_gates"]],
    )


def plan_tasks(db, plan_id, masks=()) -> list[dict]:
    """The plan's tasks, or a handoff draft's tasks the approval will make (``_materialize_plan_draft``,
    which refuses a draft whose tasks, masked with the current list, no longer match the plan's digest)."""
    rows = db.rows(
        "SELECT id,project_id,definition_json,snapshot_id FROM tasks WHERE plan_id=? ORDER BY id", (plan_id,)
    )
    if rows:
        return [
            {"id": r["id"], "project_id": r["project_id"], "definition": json.loads(r["definition_json"] or "{}"),
             "snapshot_id": r["snapshot_id"]}
            for r in rows
        ]  # fmt: skip
    plans = db.rows("SELECT project_id FROM task_plans WHERE id=?", (plan_id,))
    events = db.rows(
        "SELECT payload_json FROM events WHERE aggregate_id=? AND kind='PlanDraftCreated' ORDER BY version DESC LIMIT 1",
        (plan_id,),
    )
    if not plans or not events:
        return []
    pending = json.loads(events[0]["payload_json"]).get("pending_tasks") or []
    plan_digest = db.rows("SELECT digest FROM task_plans WHERE id=?", (plan_id,))[0]["digest"]
    if pending and digest(redact(pending, tuple(masks))) != plan_digest:
        raise DomainError(ErrorCode.POLICY_VIOLATION, DRAFT_CHANGED)
    return sorted(
        ({"id": t["id"], "project_id": plans[0]["project_id"], "definition": t, "snapshot_id": None} for t in pending),
        key=lambda task: task["id"],
    )


def hooks(root, *, read_only):
    """The hook bundle a new task freezes, with its project folder; None without hooks.

    ``read_only``: compares with the approval ledger without ``is_trusted`` (which may update it),
    for a confirmation; the approval itself uses ``ai_hooks.snapshot_value``."""
    config = settings_root(root)
    source = project_root(config)
    if read_only:
        try:
            bundle = ai_hooks.read_hooks(source)
        except DomainError as error:  # its text may name what the file holds: a fixed text here
            raise DomainError(ErrorCode.INVALID_INPUT, HOOKS_UNREADABLE) from error
        if not bundle["events"]:
            return None
        if workspace_trust.hook_approval(config) != bundle["digest"]:
            raise DomainError(ErrorCode.APPROVAL_REQUIRED, ai_hooks.UNAPPROVED)
    else:
        bundle = ai_hooks.snapshot_value(source, config)
        if not bundle:
            return None
    return dict(bundle, root=str(source))


def _snapshot(db, snapshot_id):
    rows = db.rows("SELECT resolved_json,digest FROM input_snapshots WHERE id=?", (snapshot_id,))
    resolved = json.loads(rows[0]["resolved_json"]) if rows else None
    if resolved is None or digest(resolved) != rows[0]["digest"]:
        raise DomainError(ErrorCode.POLICY_VIOLATION, "실행 조건(스냅샷) 해시가 승인한 값과 다릅니다.")
    return resolved


def basis(db, root, *, plan_id=None, quick=None, read_only, masks=()) -> Basis:
    """The approval inputs of a plan (``plan_id``) or of a quick fix (``quick``: its project and its
    task definition as stored), read once. An input the approval refuses raises its ``DomainError``.
    ``masks``: the list the snapshots will be stored with; new tasks' views are in that stored form."""
    try:
        return _basis(db, root, plan_id, quick, read_only, tuple(masks))
    except DomainError:
        raise
    except Exception as error:
        raise DomainError(ErrorCode.INVALID_INPUT, UNREADABLE) from error


def _basis(db, root, plan_id, quick, read_only, masks) -> Basis:
    token: dict = {"plan": None, "tasks": [], "hooks": None}
    if plan_id is not None:
        plans = db.rows("SELECT version,digest FROM task_plans WHERE id=?", (plan_id,))
        token["plan"] = [plans[0]["version"], plans[0]["digest"]] if plans else None
        tasks = plan_tasks(db, plan_id, masks)
    else:
        tasks = [{"id": None, "project_id": quick["project_id"], "definition": quick["definition"], "snapshot_id": None}]
    views, fresh, entries = [], [], []
    for task in tasks:
        if task["snapshot_id"]:
            token["tasks"].append({"id": task["id"], "snapshot": task["snapshot_id"]})
            views.append(_snapshot(db, task["snapshot_id"]))
            continue
        scope = task["definition"].get("handoff_scope")
        row = snapshot_profile(db, task["project_id"], scope)
        view = frozen_base(json.loads(row["content_json"]), task["definition"].get("config_override") or {})
        if scope:
            if scope["module_id"] not in view.get("repositories", {}):
                raise DomainError(ErrorCode.POLICY_VIOLATION, MODULE_GONE)  # refused before the approval is stored
            view["verification"] = scoped_verification(view.get("verification", {}), scope)
        entry = {"profile": [row["version"], row["digest"]], "scope": scope}
        token["tasks"].append(entry if task["id"] is None else dict(entry, id=task["id"]))
        views.append(view)
        fresh.append(len(views) - 1)
        entries.append(token["tasks"][-1])
    bundle = hooks(root, read_only=read_only) if fresh else None
    if bundle:
        # The events shown as well as the folder digest: a file changed and changed back while it
        # was read gives events and a digest of different contents (T-201 review).
        token["hooks"] = digest({"events": bundle["events"], "digest": bundle["digest"]})
    for index, entry in zip(fresh, entries, strict=True):
        if bundle:
            views[index]["project_hooks"] = bundle
        # As ``create_snapshot`` stores it (masked): names and their count are what the approval reports.
        views[index] = json.loads(canonical(redact(views[index], masks)))
        # What the snapshot stores about isolation (its scoped commands and hooks, masked): a value
        # registered since that masks a stored name asks to confirm again; other modules do not.
        entry["view"] = digest({k: views[index].get(k) for k in ("verification", "project_hooks")})
    return Basis(token, bundle, views)


def confirmed(store, root, args) -> dict | None:
    """The web approval's confirmed basis, read again before the approval is stored: ``pins`` of it,
    or None for an approval without one (CLI, messenger). A changed basis asks to confirm again;
    a refused input (a changed pinned profile, a module gone) is refused here, before ``approve``.
    The complete mask list is read once here, into ``store.secrets``: the design check, the compare
    and the snapshots all use it."""
    token = getattr(args, "_confirmed_basis", None)
    if token is None:
        return None
    # The list compared with is the list the approval and its snapshots are stored with.
    store.secrets = merged(store.secrets, complete_masks(root))
    now = basis(store.db, root, plan_id=args.plan_id, read_only=False, masks=store.secrets)
    if now.token != token:
        raise DomainError(ErrorCode.STALE_VERSION, RECONFIRM)
    return pins(now)


def snapshots(store, runtime, rows, pinned, masks) -> dict:
    """Each task's snapshot ID after the approval. ``pinned`` (from ``confirmed``): an existing
    snapshot is the confirmed one, a new one freezes the confirmed inputs and is never one made
    meanwhile. Without it, as before: an existing snapshot keeps its ID."""
    if pinned is None:
        return {
            r["id"]: r["snapshot_id"] or store.create_snapshot(r["id"], runtime.resolve_snapshot(r["id"], secrets=masks))
            for r in rows
        }
    if sorted(r["id"] for r in rows) != sorted(pinned):
        raise DomainError(ErrorCode.STALE_VERSION, RECONFIRM)
    made = {}
    for r in rows:
        pin = pinned[r["id"]]
        if "snapshot" in pin:
            made[r["id"]] = pin["snapshot"]
            continue
        if r["snapshot_id"]:
            raise DomainError(ErrorCode.STALE_VERSION, RECONFIRM)
        try:
            made[r["id"]] = store.create_snapshot(  # with the one list ``confirmed`` compared with
                r["id"], runtime.resolve_snapshot(r["id"], secrets=store.secrets, basis=pin), fresh=True
            )
        except DomainError as error:
            if error.code is not ErrorCode.STALE_VERSION:
                raise
            raise DomainError(ErrorCode.STALE_VERSION, RECONFIRM) from error
    return made
