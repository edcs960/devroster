"""Run a drift check for one task: its approved requirements against its scoped diff.

The reviewer is one fresh AI call through the same runners Studio uses, under a lease in
the canonical DB, preferably on another model family than the one that wrote the code.
Results are task events (DriftStarted / DriftChecked / DriftFailed, then
DriftFindingProcessed per decision), so nothing in the canonical schema changes and the
history stays append-only. The call's tokens are a RunnerUsage event (phase "drift").

A project can join the check to verification (``drift.gate`` in the approved snapshot):
``after_verification`` runs it when the gates pass, and ``require_clear`` refuses a publish
until the check of the verified code has no open high finding (mode "block").
"""

from __future__ import annotations

import json
import logging
import threading
import time

from agent_dev.adapters import traceability
from agent_dev.adapters.daily_spend import DailyCapReached, studio_gate
from agent_dev.adapters.development_review import ReviewContext, collect
from agent_dev.adapters.state.sqlite.store import identifier
from agent_dev.adapters.worktrees import evidence_digest
from agent_dev.core.cli_home import run_folder
from agent_dev.domain import criteria_tests, drift, review_scorecard
from agent_dev.domain.content import digest, holds_value, outbound_strings, redact
from agent_dev.domain.errors import DomainError, ErrorCode


def named_tests(db, task_id):
    """Criterion id -> test selector, as Test Automation last named them for this task."""
    rows = db.rows(
        "SELECT payload_json FROM events WHERE aggregate_id=? AND kind='CriteriaTestsNamed' ORDER BY version DESC LIMIT 1",
        (task_id,),
    )
    named = json.loads(rows[0]["payload_json"]).get("criteria_tests") if rows else None
    return named if isinstance(named, dict) else {}


def requirements(db, task_id):
    """The imported requirements this task implements, with numbered acceptance criteria.

    Each criterion carries ``test``: the test named for it, or "".
    """
    rows = db.rows(
        "SELECT DISTINCT ir.requirement_id,ir.content_json FROM requirement_links rl "
        "JOIN imported_requirements ir ON ir.import_id=rl.import_id AND ir.requirement_id=rl.requirement_id "
        "WHERE rl.kind='task' AND rl.task_id=? ORDER BY ir.requirement_id",
        (task_id,),
    )
    result = []
    for row in rows:
        value = json.loads(row["content_json"])
        criteria = value.get("criteria_ids") or []
        result.append(
            {
                "id": row["requirement_id"],
                "title": value.get("title", ""),
                "description": value.get("description", ""),
                "acceptance": [
                    {"id": cid, "text": text} for cid, text in zip(criteria, value.get("acceptance", []), strict=False)
                ],
            }
        )
    return criteria_tests.attach(result, named_tests(db, task_id)) if result else result


def _ids(value):
    """Every ``id`` value inside requirements (kept unmasked: findings are matched by them)."""
    if isinstance(value, dict):
        return [str(v) for k, v in value.items() if k == "id"] + [i for v in value.values() for i in _ids(v)]
    if isinstance(value, list):
        return [i for item in value for i in _ids(item)]
    return []


def _outbound_requirements(value, secrets):
    """Content masked for sending; ``id`` values kept as they are (checked before, they match
    findings to requirements)."""
    if isinstance(value, dict):
        return {k: v if k == "id" else _outbound_requirements(v, secrets) for k, v in value.items()}
    if isinstance(value, list):
        return [_outbound_requirements(item, secrets) for item in value]
    return outbound_strings(value, secrets) if isinstance(value, str) else value


def diff_text(context, outbound=()):
    """Scoped unified diffs (private files and out-of-scope paths already excluded); each patch is
    masked with ``outbound`` (the send boundary list) first, then like stored content."""
    collected = collect(context, include_patches=True)
    parts, files, size, truncated = [], [], 0, not collected["complete"]
    for module in collected["modules"]:
        for entry in module["files"]:
            if entry.get("binary"):
                continue
            files.append(entry["path"])
            text = entry.get("_patch", b"").decode("utf-8", errors="replace")
            block = f"--- {module['id']}/{entry['path']} ({entry['status']})\n{context.public(outbound_strings(text, outbound))}\n"
            if size + len(block) > drift.MAX_DIFF_CHARS:
                truncated = True
                block = block[: max(0, drift.MAX_DIFF_CHARS - size)]
            parts.append(block)
            size += len(block)
            if size >= drift.MAX_DIFF_CHARS:
                break
    return "".join(parts), files, truncated


def reviewer(config_root, developer, trust=None):
    """Another model family than the developer when one is enabled, else the developer's own.

    An untrusted repository (D-32) never picks Codex: ``trust`` is the scope of the final call.
    """
    from agent_dev.adapters.project_setup import ai_defaults
    from agent_dev.adapters.repository_trust import RepositoryTrustRefused, allows
    from agent_dev.adapters.studio_generation import runner_config
    from agent_dev.domain.model_routing import select_model
    from agent_dev.domain.role_policy import independent_family

    ai = ai_defaults(config_root)
    enabled = [p for p, row in ai["runners"].items() if row.get("enabled")]
    if not enabled:
        raise DomainError(ErrorCode.CAPABILITY_UNAVAILABLE, "사용 중인 AI 도구가 없습니다. AI 도구를 먼저 설정해주세요.")
    enabled = [p for p in enabled if allows(p, trust)]
    if not enabled:
        raise RepositoryTrustRefused()
    others = [p for p in enabled if developer and independent_family(p) != independent_family(developer)]
    provider = (others or [ai["provider"] if ai["provider"] in enabled else enabled[0]])[0]
    config = runner_config(config_root, ai, provider)
    selection = select_model(config, {"title": "Drift check", "scope": []}, "drift")
    config.update(model=selection["model"], effort=selection["effort"], routing={"mode": "fixed"})
    return provider, selection["model"], config


def _events(db, task_id, kinds):
    return [
        dict(json.loads(row["payload_json"]), _kind=row["kind"], _at=row["created_at"])
        for row in db.rows(
            "SELECT kind,payload_json,created_at FROM events WHERE aggregate_id=? AND kind IN ("
            + ",".join("?" * len(kinds))
            + ") ORDER BY version",
            (task_id, *kinds),
        )
    ]


def notebook(db, task_id, prefer="", secrets=()):
    """What the owner already rebutted or accepted in this task's earlier checks, with the reason."""
    rows = _events(db, task_id, ("DriftChecked", "DriftFindingProcessed"))
    findings = drift.decided(
        [r for r in rows if r["_kind"] == "DriftChecked"], [r for r in rows if r["_kind"] == "DriftFindingProcessed"]
    )
    return review_scorecard.notebook(
        [
            {
                "title": f.get("title"),
                "state": f["state"],
                "note": f["note"],
                "about": f.get("criterion_id") or f.get("requirement_id") or f.get("file"),
                "group": f.get("category"),
            }
            for f in findings
        ],
        prefer=prefer,
        secrets=secrets,
    )


def evidence(resolved):
    """What a passed verification run stores as its policy digest, for the code as it is now."""
    commands = resolved.get("verification", {}).get("commands", [])
    return digest({"commands": commands, "source": evidence_digest(resolved.get("repositories", {}))})


def _resolved(db, task_id):
    rows = db.rows(
        "SELECT s.resolved_json FROM input_snapshots s JOIN tasks t ON t.snapshot_id=s.id WHERE t.id=?", (task_id,)
    )
    return json.loads(rows[0]["resolved_json"]) if rows else {}


def _verified(db, task_id):
    """The evidence digest of the latest verification run when it passed, else ""."""
    runs = db.rows(
        "SELECT state,policy_digest FROM verification_runs WHERE task_id=? ORDER BY rowid DESC LIMIT 1", (task_id,)
    )
    return runs[0]["policy_digest"] if runs and runs[0]["state"] == "passed" else ""


STOPPED = "드리프트 검사가 중단되었습니다. 다시 검사해주세요."
START_GRACE = 30  # seconds between recording a start and taking its lease (D8)


def _current(db, task_id, rows, lease=None):
    """(current check, running, stopped): only the latest start counts (T-54). It runs while its
    own lease lives (the lease row names it), or for a short grace before it could take the
    lease; it stopped when it is unfinished and neither holds. Earlier unfinished starts were
    replaced and never make the current check look busy."""
    starts = [r for r in rows if r["_kind"] == "DriftStarted"]
    if not starts:
        return None, False, False
    current = starts[-1]
    if any(r["_kind"] in {"DriftChecked", "DriftFailed"} and r["id"] == current["id"] for r in rows):
        return current, False, False
    now = time.time()
    if lease is None:
        lease = db.rows("SELECT holder,expires_at FROM leases WHERE resource=?", ("drift:" + task_id,))
    if lease and lease[0]["holder"] == current["id"]:
        running = lease[0]["expires_at"] > now  # it had the lease: an ended lease means it stopped
    else:
        running = now - current["_at"] < START_GRACE
    running = running and now - current["_at"] < 1800
    return current, running, not running


def status(db, task_id):
    rows = _events(db, task_id, ("DriftStarted", "DriftChecked", "DriftFailed", "DriftFindingProcessed"))
    _check, running, stopped = _current(db, task_id, rows)
    failure = next((r for r in reversed(rows) if r["_kind"] == "DriftFailed"), None)
    checks = [r for r in rows if r["_kind"] == "DriftChecked"]
    decisions = [r for r in rows if r["_kind"] == "DriftFindingProcessed"]
    failed = failure["message"] if failure and (not checks or failure["_at"] > checks[-1]["_at"]) else ""
    result = {
        "running": running,
        "latest": drift.view(checks, decisions),
        "failure": STOPPED if stopped else failed,
        "categories": drift.CATEGORIES,
    }
    reqs = requirements(db, task_id)
    # Deterministic, no AI: which criteria have a test named for them at all.
    # A directly written design has no requirements: its DC criteria are shown, the gate stays off.
    result["criteria"] = criteria_tests.coverage(reqs) if reqs else traceability.design_criteria(db, task_id)["coverage"]
    mode = drift.gate_mode(_resolved(db, task_id))
    result["gate"] = drift.gate(
        mode,
        bool(reqs),
        result["latest"],
        result["running"],
        bool(result["failure"]),
        _verified(db, task_id) if mode != "off" else "",
    )
    return result


def require_clear(db, task_id):
    """Refuse a publish while the project's drift gate blocks it (mode "block" only)."""
    gate = status(db, task_id)["gate"]
    if gate["blocks"]:
        raise DomainError(ErrorCode.VERIFICATION_FAILED, "드리프트 검사 때문에 게시할 수 없습니다. " + gate["message"])
    return gate


def after_verification(config_root, db, task_id, generator=None, guard=None):
    """Run the check once verification passed, when the project joined it to verification.

    Waits for the reviewer: verification runs in a command that ends right after. Never
    raises: the check is evidence beside the gates, and a failure is recorded as DriftFailed.
    """
    try:
        gate = status(db, task_id)["gate"]
        if gate["state"] in {"off", "not_applicable", "running", "open", "clear"}:
            return gate
        from agent_dev.adapters.secrets import registered_secrets
        from agent_dev.adapters.studio_generation import project_guidance
        from agent_dev.domain.output_language import DEFAULT

        language = project_guidance(config_root, "specs").get("language") or DEFAULT
        return start(config_root, db, task_id, registered_secrets(config_root), language, generator, wait=True, guard=guard)["gate"]
    except Exception as exc:  # noqa: BLE001 -- verification already passed; report, never fail it.
        message = str(exc) if isinstance(exc, DomainError) else "드리프트 검사를 시작하지 못했습니다."
        return {"mode": "", "state": "skipped", "blocks": False, "message": message}


def start(config_root, db, task_id, secrets=(), language="Korean", generator=None, wait=False, guard=None):
    """Queue one drift check in the background; ``generator`` replaces the AI call in tests.
    ``guard``: a ready run's RunGuard (T-172), asked for the reviewer and before the send."""
    from agent_dev.adapters import workspace_trust

    workspace_trust.require(config_root, "드리프트 검사")
    from agent_dev.adapters.secrets import merged, require_readable

    # D-20: the diff goes to an AI masked with the full list only (the one that passed the check).
    secrets = merged(secrets, require_readable(config_root))
    context = ReviewContext(db, task_id, secrets)
    if status(db, task_id)["running"]:
        raise DomainError(ErrorCode.POLICY_VIOLATION, "드리프트 검사가 이미 진행 중입니다.")
    reqs = requirements(db, task_id)
    if not reqs:
        raise DomainError(
            ErrorCode.INVALID_INPUT,
            "이 작업에 연결된 요구사항이 없습니다. Studio에서 개발 인계한 작업만 드리프트를 검사할 수 있습니다.",
        )
    usage = db.rows(
        "SELECT payload_json FROM events WHERE aggregate_id=? AND kind='RunnerUsage' ORDER BY version DESC LIMIT 1",
        (task_id,),
    )
    developer = json.loads(usage[0]["payload_json"]).get("provider", "") if usage else ""
    from agent_dev.adapters.repository_trust import TrustScope, marked

    # The selection and the call use the same scope: the task's snapshot and its latest profile.
    project = db.rows("SELECT project_id FROM tasks WHERE id=?", (task_id,))[0]["project_id"]
    trust = TrustScope(str(db.path), project, marked(context.resolved))
    provider, model, config = reviewer(config_root, developer, trust)
    if guard is not None:
        guard.drift(task_id, provider, model)  # a reviewer or billing other than confirmed: no check (D44)
    # T-27 2/2: requirement texts were stored before a value may have been registered, so they
    # are masked right before sending (ids stay: findings are matched by them). Module ids and
    # file paths head each diff block unmasked (findings name them), so a secret in one stops
    # the check instead. The diff is masked for sending before the stored-content masking, which
    # could otherwise cut an escape in half and hide a value from the search.
    from agent_dev.adapters.secrets import boundary
    from agent_dev.adapters.studio_generation import credential_values

    outbound = boundary(config_root, credential_values(config), context.secrets)
    diff, files, truncated = diff_text(context, outbound)
    if not files:
        raise DomainError(ErrorCode.INVALID_INPUT, "검사할 코드 변경이 없습니다.")
    if holds_value([*files, *context.resolved.get("repositories", {}), *_ids(reqs)], outbound):
        raise DomainError(
            ErrorCode.POLICY_VIOLATION,
            "모듈 이름, 파일 경로나 요구사항·수용 기준 ID에 비밀값이 들어 있어 드리프트 검사를 AI에 보내지 않았습니다.",
        )
    check_id = "DRIFT-" + identifier()
    # The check counts for exactly this code and these gates (see drift.gate).
    checked = evidence(context.resolved)
    with context.store.db.transaction() as connection:
        # Checked again on the write transaction itself: two starts can never both pass (T-54).
        if _running_on(connection, task_id):
            raise DomainError(ErrorCode.POLICY_VIOLATION, "드리프트 검사가 이미 진행 중입니다.")
        context.store._event(
            connection,
            task_id,
            "DriftStarted",
            {"id": check_id, "provider": provider, "model": model, "files": len(files), "truncated": truncated},
        )
    # The diff and earlier decisions are masked again with the boundary list too: it also finds
    # values written in their JSON-escaped form (a secret pasted into source as a JSON string).
    data = {
        "requirements": _outbound_requirements(reqs, outbound),
        "diff": diff,
        "language": language,
    }
    earlier = redact(outbound_strings(notebook(db, task_id, secrets=outbound), outbound), context.secrets)
    if earlier:
        data["decided"] = earlier
    # Everything the reviewer receives (the output language from the settings included) is masked
    # once more as a whole; ids were checked above and stay as they are.
    data = _outbound_requirements(data, outbound)
    criteria = {c["id"] for r in reqs for c in r["acceptance"]}
    spend_gate = studio_gate(config_root) if guard is None else studio_gate(config_root, extra=lambda: guard.require_send(task_id))
    if guard is not None:
        config = dict(config, skill_gate=spend_gate)  # again right before the send itself (D50)
    worker = threading.Thread(
        target=_run,
        args=(context, task_id, check_id, data, provider, model, config, {r["id"] for r in reqs}, criteria, files, truncated, generator, checked, trust,
              spend_gate),
        name="devroster-drift",
        daemon=True,
    )
    worker.start()
    if wait:
        worker.join()
    return status(db, task_id)


def _run(context, task_id, check_id, data, provider, model, config, req_ids, criteria, files, truncated, generator, checked="", trust=None,
         spend_gate=None):
    from agent_dev.adapters.state.sqlite.safety import ExecutionSafety
    from agent_dev.adapters.studio_generation import cli_generate
    from agent_dev.domain.execution_limits import safe_usage
    from agent_dev.domain.usage_record import valid as valid_detail

    store, reports = context.store, []
    started = time.monotonic()

    from agent_dev.adapters.ai_calls import call_record

    def report(used_provider, used_model, usage, *, detail=None, failed=False):
        # The record is made now, so the call keeps its own time (written with the check's end).
        reports.append((used_provider, used_model, usage, detail, call_record(
            used_provider, used_model or model, usage, detail or {}, failed=failed, purpose="drift",
            attempt_id=check_id, phase_id="drift",
        )))  # fmt: skip

    def failed(exc):
        known = isinstance(exc, (DomainError, DailyCapReached))  # the daily cap says why (T-72)
        message = str(exc) if known else "드리프트 검사에 실패했습니다. AI 도구 로그인·키를 확인해주세요."
        return "DriftFailed", {"id": check_id, "message": message[:500], "cause": type(exc).__name__}

    acquired = False
    try:
        # The AI CLI's folder: in DevRoster's CLI folder, not the temporary one an isolated role of
        # another task may write (a settings file or AGENTS.md put there would steer the check),
        # and removed afterwards (T-159).
        with run_folder("drift") as workspace, ExecutionSafety(store).lease(
            "drift:" + task_id, ttl=120, holder=check_id
        ) as lease:
            acquired = True
            if not _owned(store, lease, task_id, check_id):
                return  # replaced while waiting for the lease: no AI call, nothing recorded
            grant = dict(
                lease, db=str(context.db.path), runner_config=config, usage_sink=report,
                trust_scope=trust,
            )  # fmt: skip
            try:
                if spend_gate:
                    spend_gate()  # today's cap reached: DriftFailed, so a blocking gate holds publishing
                output = (generator or cli_generate)("drift", data, provider, model, workspace, grant)
                findings = drift.parse(output, req_ids, criteria, set(files))
                kind, payload = "DriftChecked", {
                    "id": check_id, "provider": provider, "model": model, "files": len(files),
                    "truncated": truncated, "findings": findings, "evidence": checked,
                }  # fmt: skip
            except Exception as exc:  # noqa: BLE001 -- the screen shows a safe reason, never provider output.
                kind, payload = failed(exc)
            _record_owned(store, lease, task_id, check_id, kind, payload)  # inside the lease: fenced
    except Exception as exc:  # noqa: BLE001 -- the lease could not be taken (or was lost on the way out)
        if not acquired:
            # Never taken: say so if this is still the current check. A check that held its lease
            # already wrote (or was refused) inside it; a lost heartbeat after that adds nothing.
            _record_owned(store, None, task_id, check_id, *failed(exc))
    finally:
        seconds = round(time.monotonic() - started, 3)
        unsaved = []
        for *_call, record in reports:
            # One record per call (T-26); the RunnerUsage rows below say the check has them.
            try:
                store.event(task_id, "AICallUsage", record)
            except Exception:  # The first RunnerUsage row carries it instead (never a zero).
                unsaved.append(record)
                logging.getLogger(__name__).exception("Drift check call usage could not be recorded")
        for index, (used_provider, used_model, usage, detail, _record) in enumerate(reports):
            store.event(
                task_id,
                "RunnerUsage",
                {
                    "attempt_id": check_id,
                    "phase_id": "drift",
                    "provider": used_provider,
                    "usage": safe_usage(usage),
                    **({"usage_detail": valid} if (valid := valid_detail(detail or {})) else {}),
                    "selection": {"model": used_model or model},
                    "runner_seconds": seconds,
                    "ai_call": True,
                    "usage_mode": "calls",
                    **({"unsaved_calls": unsaved[:50]} if unsaved and index == 0 else {}),
                },
            )
        thresholds = getattr(store, "record_usage_thresholds", None)
        if reports and thresholds:
            # A drift check's calls count toward the task's budget alerts like any other call.
            try:
                thresholds(task_id, _resolved(context.db, task_id).get("usage_policy"))
            except Exception:
                logging.getLogger(__name__).exception("Budget alerts could not be checked after a drift check")


def _running_on(connection, task_id):
    """Whether the current check is running, read on ``connection`` (inside a transaction)."""
    rows = [
        dict(json.loads(payload), _kind=kind, _at=created_at)
        for kind, payload, created_at in connection.execute(
            "SELECT kind,payload_json,created_at FROM events WHERE aggregate_id=? "
            "AND kind IN ('DriftStarted','DriftChecked','DriftFailed') ORDER BY version",
            (task_id,),
        ).fetchall()
    ]
    lease = [
        {"holder": holder, "expires_at": expires_at}
        for holder, expires_at in connection.execute(
            "SELECT holder,expires_at FROM leases WHERE resource=?", ("drift:" + task_id,)
        ).fetchall()
    ]
    return _current(None, task_id, rows, lease)[1]


def _is_current(connection, task_id, check_id):
    row = connection.execute(
        "SELECT payload_json FROM events WHERE aggregate_id=? AND kind='DriftStarted' ORDER BY version DESC LIMIT 1",
        (task_id,),
    ).fetchone()
    return bool(row) and json.loads(row[0]).get("id") == check_id


def _owned(store, lease, task_id, check_id):
    """True while ``lease`` still holds the drift lease and the check is still the current one."""
    with store.db.transaction() as connection:
        try:
            store.assert_lease(connection, lease)
        except DomainError:
            return False
        return _is_current(connection, task_id, check_id)


def _record_owned(store, lease, task_id, check_id, kind, payload):
    """Write a check's result only if it still owns its lease (when it had one) and is still the
    current check: a late, replaced check never lands after the current one's result (T-54)."""
    with store.db.transaction() as connection:
        if lease is not None:
            try:
                store.assert_lease(connection, lease)
            except DomainError:
                return False
        if not _is_current(connection, task_id, check_id):
            return False
        store._event(connection, task_id, kind, payload)
        return True


def decide(db, task_id, check_id, finding_id, state, note=""):
    if state not in drift.STATES:
        raise DomainError(ErrorCode.INVALID_INPUT, "처리 상태를 확인해주세요.")
    note = note.strip()[:4000] if isinstance(note, str) else ""
    if state in {"accepted", "rebutted"} and not note:
        raise DomainError(ErrorCode.INVALID_INPUT, "수용·반박에는 이유를 적어주세요.")
    latest = status(db, task_id)["latest"]
    if not latest or latest["id"] != check_id or finding_id not in {f["id"] for f in latest["findings"]}:
        raise DomainError(ErrorCode.STALE_VERSION, "최신 드리프트 검사의 지적이 아닙니다. 새로 불러와 주세요.")
    ReviewContext(db, task_id).store.event(
        task_id, "DriftFindingProcessed", {"check_id": check_id, "finding_id": finding_id, "state": state, "note": note}
    )
    return status(db, task_id)
