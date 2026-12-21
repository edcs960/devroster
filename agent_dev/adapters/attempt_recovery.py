"""Before a node runs again (T-31): held ignored-file refusals checked again (D8), and attempts
that never reached their check judged stretch by stretch (D5). Called by SnapshotPhaseCatalog."""

import json

from agent_dev.adapters import honeytoken_changes
from agent_dev.domain.errors import DomainError, ErrorCode


def settle_held_ignored(catalog, task_id):
    """Before anything runs again: a held ignored-file refusal stays until its contents are
    gone (D8: the shared folder made again, the Git file back to what it was)."""
    from agent_dev.adapters.ignored_watch import IgnoredChangesRefused, decode_held, still_held
    from agent_dev.domain.role_policy import listed

    held, resolved = [], set()
    for row in catalog.repository.db.rows(
        "SELECT version,kind,payload_json FROM events WHERE aggregate_id=? "
        "AND kind IN ('IgnoredChangesHeld','IgnoredChangesResolved') ORDER BY version",
        (task_id,),
    ):
        payload = json.loads(row["payload_json"])
        if row["kind"] == "IgnoredChangesHeld":
            held.append((row["version"], payload))
        else:
            resolved.add(payload.get("held"))
    if not held or all(version in resolved for version, _ in held):
        return
    bindings = catalog.repository.snapshot(task_id)["resolved"].get("repositories", {})
    for version, payload in held:
        if version in resolved:
            continue
        try:
            stored = decode_held(payload)
        except ValueError:
            raise DomainError(
                ErrorCode.POLICY_VIOLATION,
                "Git이 무시하는 파일의 보류 기록을 읽지 못해 이어서 실행하지 않았습니다. 프로젝트 비밀값 목록에 "
                "아주 짧은 값이 있으면 기록이 가려질 수 있습니다. 그 값을 정리한 뒤 진단(doctor) 결과와 함께 알려주세요.",
            ) from None
        reasons: list = []  # why a dependency link could not be made again (T-157)
        left = still_held(bindings, stored, reasons)
        if left:
            shared = any("shared" in parts for parts in left.values())
            only_removal = all(set(parts) == {"remove"} for parts in left.values())
            what = listed(f"{name}: {item}" for name, parts in left.items() for items in parts.values() for item in items)
            how = (
                "작업 폴더나 원본 저장소에서 그 파일을 직접 지운 뒤 이어서 실행하세요(다른 프로그램이 쓰고 있으면 먼저 닫으세요)."
                if only_removal
                else "원본 저장소에서 node_modules를 지우고 의존성을 다시 설치한 뒤 이어서 실행하세요. "
                "폴더를 다시 만들지 않으면 이어서 실행해도 다시 멈춥니다."
                if shared
                else "원본 저장소의 Git 폴더에서 그 파일·설정을 AI 역할이 실행되기 전 상태로 되돌린 뒤 이어서 실행하세요."
            )
            raise IgnoredChangesRefused(
                " ".join([f"AI 역할이 바꾼 Git이 무시하는 파일이 아직 남아 있습니다({what}). {how}", *reasons])
            )
        catalog.repository.event(task_id, "IgnoredChangesResolved", {"held": version, "baseline": payload.get("baseline")})

def settle_unchecked(catalog, task_id):
    """Attempts that never reached their check (a refusal inside a call, a timeout, an error, a
    format repair that changed files) are judged now, before anything runs again (D5).

    The baselines saved after the last checked one form a chain in save order (event
    versions). The ignored part is judged once from the chain's first baseline to now (Git
    first, before any git command). Tracked files stretch by stretch: baseline i's capture to
    baseline i+1's (the last to now), each with the policy stored with baseline i; what may
    not be changed is held, the latest stretch first, so ``discard_refused`` puts each back
    to where its stretch started. An interrupted attempt's tracked files stay with
    ``recover_interrupted`` (INTERRUPTED_CHANGES); its ignored part is judged here.
    """
    from agent_dev.adapters.ignored_watch import IgnoredChangesRefused, encode_held
    from agent_dev.adapters.role_execution import (
        capture,
        judge_ignored,
        load_baseline,
        refused_between,
    )

    saved, checked = [], set()
    for row in catalog.repository.db.rows(
        "SELECT version,kind,payload_json FROM events WHERE aggregate_id=? "
        "AND kind IN ('AttemptBaselineSaved','AttemptChangesChecked') ORDER BY version",
        (task_id,),
    ):
        payload = json.loads(row["payload_json"])
        if row["kind"] == "AttemptBaselineSaved":
            saved.append(payload)
        else:
            checked.add(payload.get("baseline"))
    last = max((i for i, p in enumerate(saved) if p["baseline"] in checked), default=-1)
    states = {
        r["id"]: r["state"]
        for r in catalog.repository.db.rows("SELECT id,state FROM phase_attempts WHERE task_id=?", (task_id,))
    }
    chain = [p for p in saved[last + 1 :] if p["baseline"] not in checked and states.get(p["attempt_id"]) != "running"]
    if not chain:
        return
    bindings = catalog.repository.snapshot(task_id)["resolved"].get("repositories", {})
    loaded = [(p, load_baseline(bindings, p["baseline"])) for p in chain]
    loaded = [(p, b) for p, b in loaded if b is not None]
    if not loaded:
        return
    first = loaded[0][1]
    removed: dict = {}
    if first.get("ignored"):
        try:
            removed = judge_ignored(bindings, first["ignored"], accepted_holds(catalog, task_id, {p["baseline"] for p, _ in loaded}))
        except IgnoredChangesRefused as refusal:
            if refusal.held:
                catalog.repository.event(
                    task_id, "IgnoredChangesHeld",
                    {"baseline": loaded[0][0]["baseline"], "node_id": loaded[0][0].get("node_id"),
                     "held": encode_held(refusal.held)},
                )  # fmt: skip
            raise
    now = capture(bindings)
    # T-143 ⑥(f): what these attempts wrote is checked before anything runs on it (a timeout or an
    # error never reached the adapter's check, and the next attempt would start from it).
    honeytoken_changes.changed_files(bindings, first["capture"], now, loaded[0][0]["baseline"], "AI 도구")
    holds = []
    for index, (payload, baseline) in enumerate(loaded):
        if states.get(payload["attempt_id"]) == "interrupted":
            continue  # recover_interrupted's (kept as INTERRUPTED_CHANGES)
        end = loaded[index + 1][1]["capture"] if index + 1 < len(loaded) else now
        policy = baseline.get("policy") or catalog.direct_policy(
            catalog.repository.snapshot(task_id)["resolved"], [payload.get("node_id")]
        )[0]
        refused = refused_between(bindings, baseline["capture"], end, policy, baseline.get("module"))
        if refused:
            holds.append((payload, baseline, refused))
    from agent_dev.adapters.role_execution import refused_hold

    events = [
        ("RefusedChangesHeld",
         refused_hold(payload.get("node_id"), payload["attempt_id"], payload["baseline"], baseline["capture"], refused))
        for payload, baseline, refused in reversed(holds)  # latest stretch first
    ]  # fmt: skip
    items = [f"{name}:{path}".encode("utf-8", "replace").decode("utf-8") for name, paths in removed.items() for path in paths]
    for payload, _ in loaded:
        parts = ["ignored"] if states.get(payload["attempt_id"]) == "interrupted" else ["ignored", "tracked"]
        events.append(("AttemptChangesChecked", {
            "baseline": payload["baseline"], "source": "recovery", "parts": parts,
            "removed": items[:50], "removed_count": len(items),
        }))  # fmt: skip
    catalog.record_events(task_id, events)  # the holds and the checks together, or none


def accepted_holds(catalog, task_id, baselines):
    """{repository: shared keys} of resolved holds on these baselines: the user made them
    again as asked, so judging the stretch again does not hold them a second time."""
    from agent_dev.adapters.ignored_watch import decode_held

    held, resolved = {}, set()
    for row in catalog.repository.db.rows(
        "SELECT version,kind,payload_json FROM events WHERE aggregate_id=? "
        "AND kind IN ('IgnoredChangesHeld','IgnoredChangesResolved') ORDER BY version",
        (task_id,),
    ):
        payload = json.loads(row["payload_json"])
        if row["kind"] == "IgnoredChangesHeld" and payload.get("baseline") in baselines:
            held[row["version"]] = payload
        elif row["kind"] == "IgnoredChangesResolved":
            resolved.add(payload.get("held"))
    accepted: dict = {}
    for version, payload in held.items():
        if version not in resolved:
            continue
        try:
            parts = decode_held(payload)
        except ValueError:
            continue
        for name, part in parts.items():
            accepted.setdefault(name, set()).update(part.get("shared") or {})
    return accepted
