"""Digest-bound requirement revisions; proposals never mutate current execution."""

import contextlib
import json
import re
import time
from typing import NoReturn
from urllib.parse import urlencode

from agent_dev.adapters import studio_handoff as sh
from agent_dev.adapters import wording_changes as wc
from agent_dev.adapters.change_guard import execution_guard, guard_in_transaction  # noqa: F401 - kept importable here
from agent_dev.adapters.change_guard import safe_value as _safe
from agent_dev.adapters.change_guard import secret_values as _secret_values
from agent_dev.adapters.state.sqlite.store import WorkflowRepository, identifier
from agent_dev.domain.content import canonical, digest, redact
from agent_dev.domain.errors import DomainError, ErrorCode


def fail(message, code=ErrorCode.INVALID_INPUT) -> NoReturn:
    raise DomainError(code, message)


def _id(value):
    if not isinstance(value, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]{0,99}", value):
        fail("id: 영문·숫자·밑줄·하이픈 1~100자를 사용해주세요.")
    return value


def _prepare_handoff(conn, bundle, params, secrets, **options) -> dict:
    # Keep source digests and executable selection exact; only descriptive REQ content changes.
    safe_bundle = dict(bundle, requirements=_safe(bundle["requirements"], secrets))
    _safe(bundle["source"], secrets)
    project = params.get("project_id")
    profile = conn.execute(
        "SELECT content_json FROM project_profile_versions WHERE project_id=? ORDER BY version DESC LIMIT 1",
        (project,),
    ).fetchone()
    if profile:
        _safe(json.loads(profile[0]), secrets)
    return _safe(sh._prepare(conn, safe_bundle, _safe(params, secrets), **options), secrets)


def requirement_delta(before: dict[str, str], after: dict[str, str]) -> dict[str, str]:
    return {
        key: "added"
        if key not in before
        else "removed"
        if key not in after
        else "unchanged"
        if before[key] == after[key]
        else "changed"
        for key in sorted(before.keys() | after.keys())
    }


def _project(conn, project_id):
    row = conn.execute("SELECT * FROM projects WHERE id=?", (project_id,)).fetchone()
    if row is None:
        fail("project_id: 등록된 프로젝트를 선택해주세요.")
    return dict(row)


def _load_import(conn, import_id, project_id):
    _project(conn, project_id)
    row = conn.execute("SELECT * FROM handoff_imports WHERE id=?", (import_id,)).fetchone()
    if row is None:
        fail("source_import_id: 등록된 인계를 선택해주세요.")
    if row["project_id"] != project_id:
        fail("source_import_id: 프로젝트 범위를 벗어난 인계입니다.", ErrorCode.POLICY_VIOLATION)
    return dict(row)


def _change(conn, params):
    row = conn.execute(
        "SELECT * FROM requirement_changes WHERE id=?", (params.get("change_id"),)
    ).fetchone()
    if row is None:
        fail("change_id: 변경 요청을 찾을 수 없습니다.")
    _project(conn, row["project_id"])
    if params.get("project_id") and params["project_id"] != row["project_id"]:
        fail("project_id: 변경 요청의 프로젝트와 다릅니다.", ErrorCode.POLICY_VIOLATION)
    return dict(row)


def _read_new_bundle(workspace_root, studio_id, conn=None, imported=None, secrets=()):
    """The current confirmed Studio bundle; with ``imported``, also the wording proof
    (T-22 2/2) read in the same Studio snapshot."""
    with contextlib.closing(sh._open(sh._studio_db_path(workspace_root))) as studio:
        studio.execute("BEGIN")
        bundle = sh._read_bundle(studio, studio_id)
        if imported is not None:
            bundle["wording"] = wc.proof(conn, studio, imported, bundle, secrets)
        return bundle


def _origin(conn, import_id, requirement_id, cache):
    from agent_dev.adapters.traceability import _requirement_origin

    return _requirement_origin(conn, import_id, requirement_id, cache)


def _kind(params):
    """``None`` (a normal change) or ``"wording"``; the wording record is never taken from input."""
    kind = params.get("kind")
    if kind not in (None, wc.KIND):
        fail("kind: 지원하지 않는 변경 종류입니다.")
    if "wording" in params:
        fail("wording: 문구 수정 내용은 서버가 Studio에서 다시 읽습니다.")
    return kind


def _wording_scope(conn, imported, bundle):
    """Requirements a wording change must re-prove, with why, and the old tasks linked to each.

    Directly affected requirements first; a linked task that is not completed will be blocked by
    the change guard, so every requirement it carries joins (repeated until nothing is added),
    otherwise those requirements would be left without any task that can prove them.
    """
    current = {r["id"] for r in bundle["requirements"]}
    scope = {rid: reason for rid, reason in bundle["wording"]["affected"].items() if rid in current}
    linked, cache, queue = {}, {}, list(scope)
    while queue:
        rid = queue.pop(0)
        origin = _origin(conn, imported["id"], rid, cache)
        tasks = [
            dict(row)
            for row in conn.execute(
                "SELECT t.id,t.state,t.definition_json FROM tasks t WHERE t.id IN (SELECT DISTINCT task_id FROM requirement_links "
                "WHERE import_id=? AND requirement_id=? AND task_id IS NOT NULL) ORDER BY t.id",
                (origin, rid),
            )
        ]
        linked[rid] = tasks
        for task in tasks:
            if task["state"] == "completed":
                continue
            for other in json.loads(task["definition_json"]).get("requirement_ids", []):
                if other in current and other not in scope:
                    scope[other] = "unfinished:" + task["id"]
                    queue.append(other)
    return scope, linked


def _evidence(conn, db, import_id, req_id, task_id):
    from agent_dev.adapters import traceability as tr

    rows = conn.execute(
        "SELECT * FROM requirement_links WHERE import_id=? AND requirement_id=? ORDER BY id",
        (import_id, req_id),
    ).fetchall()
    evidence = []
    for row in rows:
        if row["task_id"] not in (None, task_id):
            continue
        item = dict(row)
        evaluated = tr._evaluate(conn, db, row)
        item["current_state"] = evaluated["state"]
        if row["kind"] in {"file", "test", "commit"}:
            try:
                context = tr._context(
                    conn, dict(row, criteria_ids=json.loads(row["criteria_json"]))
                )
                from agent_dev.adapters.worktrees import commit_fingerprint, evidence_digest

                item["current_digest"] = tr._mapped_digest(dict(row), context[-1])
                item["current_proof"] = tr._proof(
                    conn, db, dict(row, criteria_ids=json.loads(row["criteria_json"])), context
                )[0]
                if context[3]:
                    item["source_bytes"] = evidence_digest(context[3].get("repositories", {}))
                    item["source_commits"] = commit_fingerprint(context[3].get("repositories", {}))
            except (DomainError, OSError, ValueError, KeyError):
                item["current_digest"] = None
        evidence.append(item)
    return evidence


def _impacts(conn, db, imported, delta, decisions):
    if not isinstance(decisions, list):
        fail("impact_decisions: 배열이 필요합니다。")
    impacts = []
    consumed = set()
    origin_cache = {}
    for req_id, disposition in delta.items():
        if disposition not in {"changed", "removed"}:
            continue
        origin_id = _origin(conn, imported["id"], req_id, origin_cache)
        origin = _load_import(conn, origin_id, imported["project_id"])
        linked = [
            r[0]
            for r in conn.execute(
                "SELECT DISTINCT task_id FROM requirement_links WHERE import_id=? AND requirement_id=? AND task_id IS NOT NULL ORDER BY task_id",
                (origin_id, req_id),
            )
        ]
        manual = [
            d.get("task_id")
            for d in decisions
            if isinstance(d, dict) and d.get("requirement_id") == req_id and d.get("task_id")
        ]
        targets = sorted(set(linked + manual)) or [None]
        for tid in targets:
            selected = [
                (i, d)
                for i, d in enumerate(decisions)
                if isinstance(d, dict)
                and d.get("requirement_id") == req_id
                and d.get("task_id") == tid
            ]
            if len(selected) > 1:
                fail("impact_decisions: 중복 영향 판단입니다.")
            decision = selected[0][1] if selected else {}
            if selected:
                consumed.add(selected[0][0])
            task = (
                conn.execute("SELECT * FROM tasks WHERE id=?", (tid,)).fetchone() if tid else None
            )
            if tid:
                if not task or task["project_id"] != imported["project_id"]:
                    fail(
                        "task_id: 프로젝트 범위를 벗어난 영향 작업입니다.",
                        ErrorCode.POLICY_VIOLATION,
                    )
                definition = json.loads(task["definition_json"])
                if tid not in linked and not (
                    req_id in definition.get("requirement_ids", [])
                    and task["plan_id"] == origin["plan_id"]
                ):
                    fail(
                        "task_id: 요구사항과 연결된 실제 작업을 선택해주세요.",
                        ErrorCode.POLICY_VIOLATION,
                    )
            evidence = _evidence(conn, db, origin_id, req_id, tid)
            ed = digest(evidence)
            if "evidence_digest" in decision and decision["evidence_digest"] != ed:
                fail("evidence_digest: 서버 근거와 다릅니다.", ErrorCode.STALE_VERSION)
            state = decision.get("disposition", disposition if tid in linked else "unknown")
            reason = decision.get("exclusion_reason", "").strip()
            if (
                state not in {disposition, "unknown", "excluded"}
                or (state == "excluded" and not reason)
                or (not tid and state != "excluded" and state != "unknown")
            ):
                fail("impact_decisions: 실제 매핑 또는 제외 이유가 필요합니다.")
            lease = (
                conn.execute("SELECT * FROM leases WHERE resource=?", ("task:" + tid,)).fetchone()
                if tid
                else None
            )
            inferred = []
            if tid:
                inferred = [
                    {"task_id": r[0], "reason": "작업 의존 관계에서 추론", "inferred": True}
                    for r in conn.execute(
                        "SELECT task_id FROM task_dependencies WHERE depends_on_task_id=? UNION SELECT depends_on_task_id FROM task_dependencies WHERE task_id=? LIMIT 200",
                        (tid, tid),
                    )
                ]
            impacts.append(
                {
                    "evidence_import_id": origin_id,
                    "inferred_candidates": inferred,
                    "task_id": tid,
                    "requirement_id": req_id,
                    "task_version": task["version"] if task else None,
                    "task_state": task["state"] if task else None,
                    "task_digest": digest(dict(task)) if task else None,
                    "lease": dict(lease) if lease and lease["expires_at"] > time.time() else None,
                    "evidence": evidence,
                    "evidence_digest": ed,
                    "disposition": state,
                    "exclusion_reason": reason,
                    "followup_task_id": None,
                }
            )
    if consumed != set(range(len(decisions))):
        fail("impact_decisions: 현재 변경 요구사항·작업에 없는 판단입니다.")
    return impacts


def _prepare_preview(conn, db, bundle, params) -> dict:
    secret_values = _secret_values(db)
    params = _safe(params, secret_values)
    kind = _kind(params)
    project_id = params.get("project_id")
    imported = _load_import(conn, params.get("source_import_id"), project_id)
    if (
        params.get("new_studio_id", imported["source_studio_id"]) != imported["source_studio_id"]
        or bundle["project"]["id"] != imported["source_studio_id"]
    ):
        fail(
            "new_studio_id: 같은 Studio 프로젝트의 새 버전만 사용할 수 있습니다.",
            ErrorCode.POLICY_VIOLATION,
        )
    reason, actor = params.get("reason", "").strip(), params.get("actor", "").strip()
    if not reason or not actor:
        fail("reason·actor: 변경 이유와 작성자가 필요합니다.")
    reason, actor = redact(reason, secret_values), redact(actor, secret_values)
    before = {
        r["requirement_id"]: r["content_digest"]
        for r in conn.execute(
            "SELECT * FROM imported_requirements WHERE import_id=? ORDER BY requirement_id",
            (imported["id"],),
        )
    }
    after = {
        r["id"]: digest(sh.normalized_requirement(r, secret_values)) for r in bundle["requirements"]
    }
    delta = requirement_delta(before, after)
    record = None
    if kind == wc.KIND:
        record = bundle.get("wording")
        if not record or record["source_import_id"] != imported["id"]:
            fail(wc.NOT_WORDING, ErrorCode.POLICY_VIOLATION)
        if any(d in {"added", "removed"} for d in delta.values()):
            fail(wc.NOT_WORDING, ErrorCode.POLICY_VIOLATION)
        scope, _linked = _wording_scope(conn, imported, bundle)
        # Same text, yet re-proved: the follow-up edits what the old evidence covered.
        for rid in scope:
            delta[rid] = "changed"
        record = dict(record, scope=scope)
    decisions = params.get("impact_decisions", [])
    impacts = _impacts(conn, db, imported, delta, decisions)
    handoff = dict(
        params.get("handoff", {}),
        project_id=project_id,
        source_studio_id=imported["source_studio_id"],
    )
    needed = {r for r, d in delta.items() if d in {"added", "changed"}}
    if "tasks" not in handoff:
        default = _prepare_handoff(
            conn, bundle, handoff, secret_values, enforce_existing_intent=False,
            cache_root=sh.cache_root_for(db),
        )
        tasks = [
            t for t in default["selection"]["tasks"] if needed.intersection(t["requirement_ids"])
        ]
        # Removal-only revisions require a deliberately selected cleanup task in the current scope.
        if not tasks:
            tasks = default["selection"]["tasks"]
        handoff["tasks"] = tasks
    prepared = _prepare_handoff(
        conn, bundle, handoff, secret_values, required_requirement_ids=needed, enforce_existing_intent=False,
        cache_root=sh.cache_root_for(db),
    )
    tasks = prepared["selection"]["tasks"]
    if record is not None:
        # A wording change re-proves exactly its scope: every linked old task is affected and
        # the follow-ups carry only scope requirements (the design note says only texts changed).
        if any(i["task_id"] and i["disposition"] != "changed" for i in impacts):
            fail("impact_decisions: 문구 수정에서는 연결된 이전 작업을 제외할 수 없습니다.", ErrorCode.POLICY_VIOLATION)
        if any(set(t["requirement_ids"]) - set(record["scope"]) for t in tasks):
            fail("tasks: 문구 수정의 후속 작업에는 다시 증명할 요구사항만 넣을 수 있습니다.", ErrorCode.POLICY_VIOLATION)
    extra = {r for t in tasks for r in t["requirement_ids"] if delta[r] == "unchanged"}
    justification = params.get("unchanged_followup_reason", "").strip()
    if extra and not justification and any(d != "unchanged" for d in delta.values()):
        fail("unchanged_followup_reason: 변경 없는 요구사항의 추가 작업 이유가 필요합니다.")
    followups = params.get("followup_mapping", [])
    if not isinstance(followups, list):
        fail("followup_mapping: 배열이 필요합니다.")
    used = set()
    for impact in impacts:
        matches = [
            (i, m)
            for i, m in enumerate(followups)
            if isinstance(m, dict)
            and m.get("requirement_id") == impact["requirement_id"]
            and m.get("task_id") == impact["task_id"]
        ]
        if len(matches) > 1:
            fail("followup_mapping: 중복 매핑입니다.")
        candidates = [t["id"] for t in tasks if impact["requirement_id"] in t["requirement_ids"]]
        if matches:
            i, m = matches[0]
            used.add(i)
            target = m.get("followup_task_id")
            if target not in {t["id"] for t in tasks} or (
                delta[impact["requirement_id"]] != "removed"
                and not any(
                    t["id"] == target and impact["requirement_id"] in t["requirement_ids"]
                    for t in tasks
                )
            ):
                fail("followup_task_id: 검증된 새 계획의 작업을 선택해주세요.")
        else:
            target = candidates[0] if len(candidates) == 1 else None
        impact["planned_followup_task_id"] = target
    if used != set(range(len(followups))):
        fail("followup_mapping: 영향 대상에 없는 매핑입니다.")
    intent = {
        **({"kind": kind} if kind else {}),
        "project_id": project_id,
        "source_import_id": imported["id"],
        "new_studio_id": imported["source_studio_id"],
        "reason": reason,
        "actor": actor,
        "handoff": prepared["selection"],
        "impact_decisions": decisions,
        "followup_mapping": followups,
        "unchanged_followup_reason": justification,
    }
    latest_import = conn.execute(
        "SELECT id FROM handoff_imports WHERE project_id=? AND source_studio_id=? ORDER BY created_at DESC,rowid DESC LIMIT 1",
        (project_id, imported["source_studio_id"]),
    ).fetchone()[0]
    proof = {
        "current_import_id": latest_import,
        "intent": intent,
        "source": _safe(bundle["source"], secret_values),
        "source_bundle_digest": bundle["bundle_digest"],
        "profile_digest": prepared["profile_digest"],
        "handoff_digest": prepared["preview_digest"],
        "before_digests": before,
        "after_digests": after,
        "delta": delta,
        "impacts": impacts,
        # Only for wording changes, so a normal proposal keeps today's digest.
        **({"wording": record} if record is not None else {}),
    }
    proof = _safe(proof, secret_values)
    return dict(
        proof,
        project_id=project_id,
        source_import_id=imported["id"],
        preview_digest=digest(proof),
        source_spec_digest=bundle["spec"]["digest"],
        source_mock_digest=bundle["mock"]["digest"],
        selection=intent,
        handoff=prepared,
    )


def preview(canonical_db, workspace_root, params):
    _safe(params, _secret_values(canonical_db))
    with contextlib.closing(canonical_db.connect()) as conn:
        conn.execute("BEGIN")
        imported = _load_import(conn, params.get("source_import_id"), params.get("project_id"))
        bundle = _read_new_bundle(
            workspace_root,
            params.get("new_studio_id", imported["source_studio_id"]),
            conn,
            imported if _kind(params) == wc.KIND else None,
            _secret_values(canonical_db),
        )
        return _prepare_preview(conn, canonical_db, bundle, params)



def wording_draft(canonical_db, workspace_root, params):
    """A ready-to-preview requirement change for a wording-only Studio edit (T-22 2/2, D-23).

    Read-only. Every old task linked to an affected requirement is an impact (it proved criteria
    the follow-up must prove again); one follow-up task per module carries the new wording. The
    result is the input of ``preview`` with ``kind: "wording"``; the server re-derives the wording
    record there, so nothing here is trusted later.
    """
    secret_values = _secret_values(canonical_db)
    _safe(params, secret_values)
    project_id = params.get("project_id")
    with contextlib.closing(canonical_db.connect()) as conn:
        conn.execute("BEGIN")
        _project(conn, project_id)
        if params.get("source_import_id"):
            imported = _load_import(conn, params["source_import_id"], project_id)
        else:
            row = conn.execute(
                "SELECT id FROM handoff_imports WHERE project_id=? AND (?='' OR source_studio_id=?) "
                "ORDER BY created_at DESC,rowid DESC LIMIT 1",
                (project_id, params.get("studio_id", ""), params.get("studio_id", "")),
            ).fetchone()
            if row is None:
                fail("source_import_id: 이 프로젝트에 Studio 인계가 없습니다.")
            imported = _load_import(conn, row[0], project_id)
        latest = conn.execute(
            "SELECT id FROM handoff_imports WHERE project_id=? AND source_studio_id=? ORDER BY created_at DESC,rowid DESC LIMIT 1",
            (project_id, imported["source_studio_id"]),
        ).fetchone()[0]
        if latest != imported["id"]:
            fail("source_import_id: 이 Studio 프로젝트의 가장 최근 인계에서 시작해주세요.", ErrorCode.STALE_VERSION)
        plan = conn.execute("SELECT state FROM task_plans WHERE id=?", (imported["plan_id"],)).fetchone()
        if plan is None or plan["state"] != "approved":
            fail(
                "이전 인계의 계획을 먼저 승인해주세요. 승인 전에는 이어서 고칠 작업이 정해지지 않았습니다.",
                ErrorCode.APPROVAL_REQUIRED,
            )
        bundle = _read_new_bundle(workspace_root, imported["source_studio_id"], conn, imported, secret_values)
        scope, linked = _wording_scope(conn, imported, bundle)
        profile = conn.execute(
            "SELECT version,content_json FROM project_profile_versions WHERE project_id=? ORDER BY version DESC LIMIT 1",
            (project_id,),
        ).fetchone()
        if profile is None:
            fail("profile_version: 등록된 프로파일이 필요합니다.")
        config = json.loads(profile["content_json"])
        repositories = config.get("repositories", {})
        gates = [g for g in config.get("verification", {}).get("commands", [])]
        fallback = {}
        for _title, ids, module in sh.default_tasks(bundle, repositories):
            for rid in ids:
                fallback.setdefault(rid, module)
        decisions, modules = [], {}
        for rid in scope:
            tasks = linked.get(rid, [])
            if not tasks:
                decisions.append(
                    {
                        "requirement_id": rid,
                        "task_id": None,
                        "disposition": "excluded",
                        "exclusion_reason": "연결된 이전 작업 없음 — 후속 작업에서 구현",
                    }
                )
                group = modules.setdefault(fallback.get(rid) or next(iter(repositories)), {"requirements": set(), "tasks": []})
                group["requirements"].add(rid)
                continue
            for task in tasks:
                definition = json.loads(task["definition_json"])
                module = definition.get("module_id")
                if module not in repositories:
                    module = fallback.get(rid) or next(iter(repositories))
                decisions.append({"requirement_id": rid, "task_id": task["id"], "disposition": "changed", "_module": module})
                group = modules.setdefault(module, {"requirements": set(), "tasks": []})
                group["requirements"].add(rid)
                group["tasks"].append(dict(task, definition=definition))
        pairs = bundle["wording"]["pairs"]
        label = wc.summary(pairs)
        base = re.sub(r"[^A-Za-z0-9_-]", "-", str(project_id))[:40] + "-S" + str(bundle["spec"]["revision"])
        followups, used = [], set()
        for index, (module, group) in enumerate(sorted(modules.items()), start=1):
            candidate = sh.suggest_id(conn, "tasks", f"T-{base}-W{index:02d}")
            while candidate in used:
                candidate += "x"
            used.add(candidate)
            unfinished = any(t["state"] != "completed" for t in group["tasks"])
            screens_only = group["tasks"] and all(
                "frontend" not in t["definition"].get("workstreams", []) for t in group["tasks"]
            ) and all(scope[r] == "screen" for r in group["requirements"])
            title = (
                f"[{module}] 새 명세로 이어서 구현(문구 수정 포함)"
                if unfinished
                else f"[{module}] 문구 수정 뒤 재검증"
                if screens_only
                else f"[{module}] 문구 수정 반영: {label}"
            )
            followups.append(
                {
                    "id": candidate,
                    "title": title[:200],
                    "module_id": module,
                    "requirement_ids": sorted(group["requirements"]),
                    "verification_gates": [g["name"] for g in gates if g.get("repository") == module],
                }
            )
        by_module = {f["module_id"]: f["id"] for f in followups}
        mapping = [
            {"requirement_id": d["requirement_id"], "task_id": d["task_id"], "followup_task_id": by_module[d.pop("_module")]}
            for d in decisions
            if d["task_id"]
        ]
        titles = {r["id"]: r["title"] for r in bundle["requirements"]}
        return _safe(
            {
                "kind": wc.KIND,
                "project_id": project_id,
                "source_import_id": imported["id"],
                "new_studio_id": imported["source_studio_id"],
                "reason": ("문구 수정: " + label)[:500],
                "handoff": {"profile_version": profile["version"], "tasks": followups},
                "impact_decisions": decisions,
                "followup_mapping": mapping,
                "summary": {
                    "pairs": pairs,
                    "fields": bundle["wording"]["fields"],
                    "field_count": bundle["wording"]["field_count"],
                    "affected": [
                        {"id": rid, "title": titles.get(rid, ""), "reason": reason} for rid, reason in scope.items()
                    ],
                },
            },
            secret_values,
        )


def _retry(conn, key, payload_digest):
    row = conn.execute("SELECT * FROM commands WHERE key=?", (key,)).fetchone()
    if row:
        if row["request_digest"] != payload_digest:
            fail("request_id: 다른 입력에 사용된 키입니다.", ErrorCode.STALE_VERSION)
        return json.loads(row["result_json"])
    return None


def _command(conn, key, payload_digest, result):
    conn.execute(
        "INSERT INTO commands VALUES(?,?,'done',?,?)",
        (key, payload_digest, canonical(result), time.time()),
    )


def propose(canonical_db, workspace_root, params):
    _safe(params, _secret_values(canonical_db))
    key, pd = "changes:" + _id(params.get("request_id")), digest(params)
    with canonical_db.transaction() as conn:
        cached = _retry(conn, key, pd)
        if cached is not None:
            return cached
        imported = _load_import(conn, params.get("source_import_id"), params.get("project_id"))
        bundle = _read_new_bundle(
            workspace_root,
            params.get("new_studio_id", imported["source_studio_id"]),
            conn,
            imported if _kind(params) == wc.KIND else None,
            _secret_values(canonical_db),
        )
        current = _prepare_preview(conn, canonical_db, bundle, params)
        if current["preview_digest"] != params.get("preview_digest"):
            fail(
                "미리보기 이후 원본·대상·프로파일·근거·입력이 변경되었습니다. 새 미리보기가 필요합니다.",
                ErrorCode.STALE_VERSION,
            )
        cid = identifier()
        conn.execute(
            "INSERT INTO requirement_changes VALUES(?,?,?,?,?,?,?,?,?,?,?,?,'proposed',0,?,?,NULL)",
            (
                cid,
                params["project_id"],
                imported["id"],
                None,
                imported["source_studio_id"],
                current["source_spec_digest"],
                current["source_mock_digest"],
                current["source_bundle_digest"],
                canonical(current),
                digest(current),
                current["intent"]["reason"],
                current["intent"]["actor"],
                key,
                time.time(),
            ),
        )
        for i in current["impacts"]:
            if i["task_id"] is None:
                continue  # NOT NULL schema: unresolved impacts remain in immutable proposal JSON.
            conn.execute(
                "INSERT INTO requirement_change_impacts VALUES(?,?,?,?,?,?,?,?)",
                (
                    cid,
                    i["task_id"],
                    i["requirement_id"],
                    i["task_version"],
                    i["evidence_digest"],
                    i["disposition"],
                    i["exclusion_reason"],
                    None,
                ),
            )
        WorkflowRepository(canonical_db)._event(
            conn,
            params["project_id"],
            "RequirementChangeProposed",
            {
                "change_id": cid,
                "reason": current["intent"]["reason"],
                "actor": current["intent"]["actor"],
                "delta_summary": current["delta"],
            },
        )
        result = {
            "change_id": cid,
            "project_id": params["project_id"],
            "state": "proposed",
            "version": 0,
        }
        _command(conn, key, pd, result)
        return result


def apply(canonical_db, workspace_root, params):
    _safe(params, _secret_values(canonical_db))
    if type(params.get("expected_version")) is not int:
        fail("expected_version: 정수가 필요합니다.")
    key, pd = "apply_change:" + _id(params.get("request_id")), digest(params)
    studio = None
    try:
        with canonical_db.transaction() as conn:
            cached = _retry(conn, key, pd)
            if cached is not None:
                return cached  # Exact retry never needs the external Studio.
            change = _change(conn, params)
            if change["version"] != params["expected_version"] or change["state"] != "proposed":
                fail("expected_version: 제안 상태·버전이 변경되었습니다.", ErrorCode.STALE_VERSION)
            proposal = json.loads(change["proposal_json"])
            if proposal["current_import_id"] != change["source_import_id"]:
                fail(
                    "source_import_id: 현재 개정의 인계를 선택해 다시 미리보기해주세요.",
                    ErrorCode.STALE_VERSION,
                )
            for impact in proposal["impacts"]:
                if impact["disposition"] == "unknown":
                    fail(
                        "미확정 영향이 있습니다. 실제 작업 매핑 또는 이유가 있는 제외 판단으로 다시 제안해주세요.",
                        ErrorCode.APPROVAL_REQUIRED,
                    )
                if impact["disposition"] == "excluded":
                    continue
                tid = impact["task_id"]
                task = conn.execute("SELECT state FROM tasks WHERE id=?", (tid,)).fetchone()
                lease = conn.execute(
                    "SELECT expires_at FROM leases WHERE resource=?", ("task:" + tid,)
                ).fetchone()
                if task["state"] in {"running", "verifying", "waiting_for_capacity"} or (
                    lease and lease["expires_at"] > time.time()
                ):
                    fail(
                        f"영향 작업 {tid}의 실행/lease가 활성 상태입니다. 기존 취소 후 lease 해제·만료를 기다리고 새 미리보기를 진행해주세요.",
                        ErrorCode.LEASE_CONFLICT,
                    )
                if not impact["planned_followup_task_id"]:
                    fail(
                        "후속 작업 매핑이 필요합니다. 새 계획의 작업을 선택해 다시 제안해주세요.",
                        ErrorCode.APPROVAL_REQUIRED,
                    )
            studio = sh._open(sh._studio_db_path(workspace_root), writable=True)
            studio.execute("BEGIN IMMEDIATE")
            bundle = sh._read_bundle(studio, change["source_studio_id"])
            if proposal["intent"].get("kind") == wc.KIND:
                bundle["wording"] = wc.proof(
                    conn,
                    studio,
                    _load_import(conn, change["source_import_id"], change["project_id"]),
                    bundle,
                    _secret_values(canonical_db),
                )
            current = _prepare_preview(conn, canonical_db, bundle, proposal["intent"])
            if current["preview_digest"] != proposal["preview_digest"]:
                fail(
                    "미리보기 이후 원본·대상·프로파일·작업·근거가 변경되었습니다. 새 미리보기가 필요합니다.",
                    ErrorCode.STALE_VERSION,
                )
            existing = conn.execute(
                "SELECT id FROM handoff_imports WHERE project_id=? AND source_studio_id=? AND spec_digest=? AND mock_digest=?",
                (
                    change["project_id"],
                    change["source_studio_id"],
                    change["source_spec_digest"],
                    change["source_mock_digest"],
                ),
            ).fetchone()
            if existing:
                fail(
                    "이 원본은 이미 인계되었습니다. 기존 변경을 확인하거나 새 원본으로 미리보기해주세요.",
                    ErrorCode.STALE_VERSION,
                )
            written = sh._write_handoff(
                conn,
                canonical_db,
                bundle,
                current["handoff"],
                "changes:apply:" + change["id"],
                wording=current.get("wording"),
            )
            conn.execute(
                "UPDATE requirement_changes SET state='applied',version=version+1,target_import_id=?,applied_at=? WHERE id=?",
                (written["import_id"], time.time(), change["id"]),
            )
            repo = WorkflowRepository(canonical_db)
            repo._event(
                conn,
                change["project_id"],
                "RequirementChangeApplied",
                dict(change_id=change["id"], **written),
            )
            result = {
                "change_id": change["id"],
                "project_id": change["project_id"],
                "target_import_id": written["import_id"],
                "design_id": written["design_id"],
                "plan_id": written["plan_id"],
                "state": "applied",
                "version": 1,
                "next_actions": [
                    {
                        "href": "/agent?"
                        + urlencode(
                            {
                                "operation": "design.approve",
                                "design_id": written["design_id"],
                                "version": 1,
                            }
                        ),
                        "label": "1. 새 설계 승인",
                    },
                    {
                        "href": "/agent?"
                        + urlencode({"operation": "plan.approve", "plan_id": written["plan_id"]}),
                        "label": "2. 설계 승인 후 새 계획 승인",
                    },
                    {
                        "href": "/traceability?"
                        + urlencode(
                            {"project_id": change["project_id"], "import_id": written["import_id"]}
                        ),
                        "label": "후속 작업과 실제 검증 근거",
                    },
                ],
            }
            _command(conn, key, pd, result)
        return result
    finally:
        if studio is not None:
            studio.rollback()
            studio.close()


def reject(canonical_db, params):
    params = _safe(params, _secret_values(canonical_db))
    if (
        type(params.get("expected_version")) is not int
        or not params.get("reason", "").strip()
        or not params.get("actor", "").strip()
    ):
        fail("expected_version·reason·actor: 버전·거부 이유·작성자가 필요합니다.")
    with canonical_db.transaction() as conn:
        change = _change(conn, params)
        if change["version"] != params["expected_version"] or change["state"] != "proposed":
            fail("expected_version: 제안 상태·버전이 변경되었습니다.", ErrorCode.STALE_VERSION)
        conn.execute(
            "UPDATE requirement_changes SET state='rejected',version=version+1 WHERE id=?",
            (change["id"],),
        )
        WorkflowRepository(canonical_db)._event(
            conn,
            change["project_id"],
            "RequirementChangeRejected",
            {
                "change_id": change["id"],
                "reason": params["reason"].strip(),
                "actor": params["actor"].strip(),
            },
        )
        return {"change_id": change["id"], "state": "rejected", "version": change["version"] + 1}


def _pagination(params):
    try:
        limit, offset = int(params.get("limit", 100)), int(params.get("offset", 0))
    except (ValueError, TypeError):
        fail("limit·offset: 정수가 필요합니다.")
    if not 1 <= limit <= 200 or offset < 0:
        fail("limit: 1~200, offset: 0 이상이어야 합니다.")
    return limit, offset


def query(canonical_db, params):
    _safe(params, _secret_values(canonical_db))
    limit, offset = _pagination(params)
    with contextlib.closing(canonical_db.connect()) as conn:
        project = params.get("project_id", "")
        if project:
            _project(conn, project)
        state = params.get("state", "")
        if state and state not in {"proposed", "applied", "rejected"}:
            fail("state: 상태 필터를 확인해주세요.")
        rows = [
            dict(r)
            for r in conn.execute(
                "SELECT * FROM requirement_changes WHERE (?='' OR project_id=?) AND (?='' OR state=?) ORDER BY created_at DESC,id LIMIT ? OFFSET ?",
                (project, project, state, state, limit + 1, offset),
            )
        ]
        return _safe({
            "changes": rows[:limit],
            "next_offset": offset + limit if len(rows) > limit else None,
        }, _secret_values(canonical_db))


def detail(canonical_db, change_id, project_id=None, workspace_root=None):
    _safe({"change_id": change_id, "project_id": project_id}, _secret_values(canonical_db))
    with contextlib.closing(canonical_db.connect()) as conn:
        conn.execute("BEGIN")
        change = _change(conn, {"change_id": change_id, "project_id": project_id})
        proposal = json.loads(change["proposal_json"])
        if change["target_import_id"]:
            target = conn.execute(
                "SELECT design_id,plan_id FROM handoff_imports WHERE id=?",
                (change["target_import_id"],),
            ).fetchone()
            change.update(dict(target))
        impacts = proposal["impacts"]
        persisted = {
            (r["task_id"], r["requirement_id"]): dict(r)
            for r in conn.execute(
                "SELECT * FROM requirement_change_impacts WHERE change_id=?", (change_id,)
            )
        }
        for impact in impacts:
            task = None
            row = persisted.get((impact["task_id"], impact["requirement_id"]))
            if row:
                impact["followup_task_id"] = row["followup_task_id"]
                task = conn.execute(
                    "SELECT state FROM tasks WHERE id=?", (row["followup_task_id"],)
                ).fetchone()
                impact["followup_state"] = task["state"] if task else "awaiting_plan_approval"
            impact["completion"] = (
                "excluded"
                if impact["disposition"] == "excluded"
                else "unresolved"
                if impact["disposition"] == "unknown"
                else "pending_revalidation"
            )
            if impact.get("followup_task_id"):
                from agent_dev.adapters import traceability

                current = conn.execute(
                    "SELECT * FROM requirement_links WHERE task_id=? AND kind='test'",
                    (impact["followup_task_id"],),
                ).fetchall()
                req = conn.execute(
                    "SELECT content_json FROM imported_requirements WHERE import_id=? AND requirement_id=?",
                    (change["target_import_id"], impact["requirement_id"]),
                ).fetchone()
                required = set(json.loads(req[0]).get("criteria_ids", [])) if req else set()
                verified = set()
                for row in current:
                    link = traceability._evaluate(conn, canonical_db, row)
                    if (
                        link["state"] == "verified"
                        and row["requirement_id"] == impact["requirement_id"]
                    ):
                        verified.update(link["criteria_ids"])
                if required and required <= verified:
                    impact["completion"] = "revalidated"
                elif impact["disposition"] == "removed" and task and task["state"] == "completed":
                    impact["completion"] = "removal_followup_completed"
        completion = None
        if proposal["intent"].get("kind") == wc.KIND and change["target_import_id"]:
            completion = _wording_completion(
                conn, canonical_db, change, (proposal.get("wording") or {}).get("scope", {}), workspace_root
            )
        return _safe({
            "change": change,
            "impacts": impacts,
            "delta": proposal["delta"],
            "selection": proposal["intent"],
            **({"wording": proposal.get("wording"), "completion": completion} if proposal["intent"].get("kind") == wc.KIND else {}),
        }, _secret_values(canonical_db))


def bootstrap(canonical_db, params, workspace_root=None):
    _safe(params, _secret_values(canonical_db))
    limit, offset = _pagination(params)
    project = params.get("project_id", "")
    secret_values = _secret_values(canonical_db)
    with contextlib.closing(canonical_db.connect()) as conn:
        conn.execute("BEGIN")
        if project:
            _project(conn, project)
        projects = [
            dict(r)
            for r in conn.execute(
                "SELECT id,name,version FROM projects ORDER BY id LIMIT ? OFFSET ?",
                (limit + 1, offset),
            )
        ]
        imports = [
            dict(r)
            for r in conn.execute(
                "SELECT * FROM handoff_imports WHERE (?='' OR project_id=?) ORDER BY created_at DESC,id LIMIT ? OFFSET ?",
                (project, project, limit + 1, offset),
            )
        ]
        profiles = (
            [
                dict(r)
                for r in conn.execute(
                    "SELECT * FROM project_profile_versions WHERE project_id=? ORDER BY version DESC LIMIT ? OFFSET ?",
                    (project, limit + 1, offset),
                )
            ]
            if project
            else []
        )
        tasks = (
            [
                dict(r)
                for r in conn.execute(
                    "SELECT * FROM tasks WHERE project_id=? ORDER BY id LIMIT ? OFFSET ?",
                    (project, limit + 1, offset),
                )
            ]
            if project
            else []
        )
        import_requirements = [
            dict(r)
            for imp in imports[:limit]
            for r in conn.execute(
                "SELECT * FROM imported_requirements WHERE import_id=? ORDER BY requirement_id",
                (imp["id"],),
            )
        ]
        sources = []
        source_ids = []
        if project:
            source_ids = [
                r[0]
                for r in conn.execute(
                    "SELECT DISTINCT source_studio_id FROM handoff_imports WHERE project_id=? ORDER BY source_studio_id LIMIT ? OFFSET ?",
                    (project, limit + 1, offset),
                )
            ]
            for sid in source_ids[:limit]:
                try:
                    bundle = _read_new_bundle(
                        workspace_root or sh.studio_root_for(canonical_db), sid
                    )
                    prepared = _prepare_handoff(
                        conn, bundle, {"project_id": project}, secret_values, enforce_existing_intent=False,
                        cache_root=sh.cache_root_for(canonical_db),
                    )

                    requirements = [
                        sh.normalized_requirement(
                            r, secret_values
                        )
                        for r in bundle["requirements"]
                    ]
                    sources.append(
                        {
                            "id": sid,
                            "finalized": True,
                            "source": _safe(bundle["source"], secret_values),
                            "bundle_digest": bundle["bundle_digest"],
                            "requirements": requirements,
                            "digests": {r["id"]: digest(r) for r in requirements},
                            "handoff": prepared["selection"],
                        }
                    )
                except DomainError as error:
                    sources.append({"id": sid, "finalized": False, "error": str(error)})
        return _safe(dict(
            query(canonical_db, params),
            projects=projects[:limit],
            imports=imports[:limit],
            profiles=profiles[:limit],
            tasks=tasks[:limit],
            import_requirements=import_requirements,
            sources=sources,
            sources_next_offset=offset + limit if project and len(source_ids) > limit else None,
            projects_next_offset=offset + limit if len(projects) > limit else None,
            imports_next_offset=offset + limit if len(imports) > limit else None,
            profiles_next_offset=offset + limit if len(profiles) > limit else None,
            tasks_next_offset=offset + limit if len(tasks) > limit else None,
            project_id=project,
        ), secret_values)


DRIFT_SATISFIED = {"clear": "통과", "off": "해당 없음(검사 꺼짐)", "not_applicable": "해당 없음"}


def _wording_completion(conn, db, change, scope, workspace_root):
    """When a wording change is fully carried (D-23 ④), judged on the new import itself.

    Every scope requirement needs all its criteria verified by test evidence of the new import;
    drift is read for every task of the new plan; deliverables are those the earlier wording
    imports had (the same walk the carry uses), each confirmed on the new import.
    """
    from agent_dev.adapters import deliverable_drafts, drift_check, traceability
    from agent_dev.domain import deliverables
    from agent_dev.domain.studio import StudioError

    target = conn.execute("SELECT * FROM handoff_imports WHERE id=?", (change["target_import_id"],)).fetchone()
    design = conn.execute(
        "SELECT state FROM design_documents WHERE id=? ORDER BY version DESC LIMIT 1", (target["design_id"],)
    ).fetchone()
    plan = conn.execute("SELECT state FROM task_plans WHERE id=?", (target["plan_id"],)).fetchone()
    items = [
        {"key": "design", "label": "새 설계 승인", "done": bool(design and design["state"] == "approved"), "detail": ""},
        {"key": "plan", "label": "새 계획 승인", "done": bool(plan and plan["state"] == "approved"), "detail": ""},
    ]
    missing = []
    cache = {}
    for rid in sorted(scope):
        row = conn.execute(
            "SELECT content_json FROM imported_requirements WHERE import_id=? AND requirement_id=?", (target["id"], rid)
        ).fetchone()
        required = set(json.loads(row[0]).get("criteria_ids", [])) if row else set()
        verified = set()
        for link in conn.execute(
            "SELECT * FROM requirement_links WHERE import_id=? AND requirement_id=? AND kind='test'", (target["id"], rid)
        ).fetchall():
            evaluated = traceability._evaluate(conn, db, link, cache)
            if evaluated["state"] == "verified":
                verified.update(evaluated["criteria_ids"])
        if not required or not required <= verified:
            missing.append(rid)
    items.append(
        {
            "key": "revalidated",
            "label": "새 인계에서 수용 기준 다시 증명",
            "done": not missing,
            "detail": ", ".join(missing),
        }
    )
    tasks = [r[0] for r in conn.execute("SELECT id FROM tasks WHERE plan_id=? ORDER BY id", (target["plan_id"],))]
    drift_states = {}
    for task_id in tasks:
        try:
            drift_states[task_id] = drift_check.status(db, task_id)["gate"]["state"]
        except (DomainError, OSError, ValueError, KeyError):
            drift_states[task_id] = "unknown"
    pending = {t: s for t, s in drift_states.items() if s not in DRIFT_SATISFIED}
    items.append(
        {
            "key": "drift",
            "label": "후속 작업 드리프트 검사",
            "done": bool(tasks) and not pending,
            "detail": ", ".join(f"{t}: {DRIFT_SATISFIED.get(s, s)}" for t, s in drift_states.items())
            or "후속 작업이 아직 없습니다(계획 승인 뒤 생깁니다).",
        }
    )
    expected, confirmed, note = set(), set(), ""
    try:
        if workspace_root is None:
            raise StudioError("작업 공간을 알 수 없습니다.")
        record = wc.change_for_target(workspace_root, target["id"]) or {"earlier": []}
        for earlier in record["earlier"]:
            _spec, drafts, _at = deliverable_drafts.package_sources(workspace_root, earlier, deliverables.NAMES)
            expected.update(drafts)
        _spec, drafts, _at = deliverable_drafts.package_sources(workspace_root, dict(target), deliverables.NAMES)
        confirmed = {name for name, row in drafts.items() if row["state"] == "confirmed"}
    except StudioError as error:
        note = str(error)
    left = sorted(expected - confirmed)
    items.append(
        {
            "key": "deliverables",
            "label": "납품 문서 다시 확정",
            "done": not note and not left,
            "detail": note or (", ".join(left) if left else ("해당 없음" if not expected else "모두 확정")),
        }
    )
    return {"items": items, "done": all(i["done"] for i in items), "followups": tasks}
