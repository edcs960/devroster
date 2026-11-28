"""One answer per task for "what state is it in and what should I do next" (T-24 K3).

Home (next action and task table), the work room (list, chips, primary button), the usage
page and the standalone dashboard all read these results instead of keeping their own tables.
Facts are loaded for a whole list at once (no per-row queries); the execution flag and the
preparation mode are read once per request.
"""

import json
from urllib.parse import urlencode

from agent_dev.domain.status import GROUP_LABEL, STATE_GROUP, STATE_LABEL

PREPARATION_NOTE = (
    "준비 모드에서는 AI 실행을 할 수 없습니다. 프로젝트 설정의 사용할 AI에서 AI를 켜고 인증을 확인해주세요."
)
DISABLED_NOTE = (
    "이 작업 공간은 승인 기반 실행이 꺼져 있습니다(기존 자료를 옮겨 온 작업 공간). 이전 비교 결과를 확인한 뒤 "
    "터미널에서 실행을 켜세요: devroster refactor configure execute"
)
REJECTED_NOTE = "반려된 단계가 있어 이어서 실행해도 진행되지 않습니다. 상태·차단 원인에서 해결 방법을 확인하세요."
MISSING_PUBLISH_NOTE = (
    "사용자 검토 단계인데 필수 저장소의 게시 기록을 찾지 못했습니다. 상태·차단 원인에서 게시 결과를 확인해주세요."
)
# (operation, short button label, longer label) for states without a special case.
BY_STATE = {
    "ready": ("task.run", "실행", "현재 작업 실행 준비하기"),
    "waiting_for_capacity": ("task.resume", "이어서 실행", "AI 사용량이 생기면 이어서 실행하기"),
    "verifying": ("task.verify", "검증 실행", "현재 작업 검증하기"),
    "blocked": ("task.explain", "차단 원인 보기", "막힌 이유와 재개 조건 확인하기"),
    "running": ("task.explain", "진행 상황 보기", "실행 중인 작업 확인하기"),
    "approval_pending": ("task.explain", "대기 이유 보기", "작업 승인 조건 확인하기"),
    "planned": ("task.explain", "대기 이유 보기", "작업이 기다리는 이유 확인하기"),
    "feedback_required": ("task.explain", "대기 이유 보기", "피드백·새 계획 확인하기"),
    "completed": ("task.show", "상세 보기", "작업 기록 보기"),
    "cancelled": ("task.show", "상세 보기", "작업 기록 보기"),
}


def link(path, **params):
    """A same-origin link with every value URL-encoded (task ids are free strings)."""
    return path + "?" + urlencode(params)


def execution_enabled(settings_root):
    """Whether approval-based execution is on for this workspace (config/runtime.json)."""
    try:
        flags = json.loads((settings_root / "config/runtime.json").read_text(encoding="utf-8")).get("orchestrator_v2", {})
    except (OSError, ValueError, AttributeError):
        return False
    return flags.get("execute") is True


def preparation(root):
    """Whether AI runs are blocked by preparation mode. An AI setup that cannot be read counts as
    blocked (fail closed): the list then explains how to fix it instead of offering 실행."""
    from agent_dev.adapters.preparation import is_preparation

    try:
        return bool(is_preparation(root))
    except Exception:  # noqa: BLE001 -- unreadable settings must not look ready to run
        return True


def facts(db, rows):
    """Per task id: the node waiting for a step approval, publish records and the repositories
    that must be published. Three queries for the whole list."""
    ids = [row["id"] for row in rows]
    result = {task_id: {"gate": None, "rejected": False, "published": {}, "required": [], "module": None} for task_id in ids}
    if not ids or db is None:
        return result
    marks = ",".join("?" * len(ids))
    # Current generation only: an approval waiting, or a rejected step (which approval cannot undo).
    for row in db.rows(
        f"SELECT r.task_id,r.node_id,r.state FROM workflow_node_runs r JOIN tasks t ON t.id=r.task_id AND t.generation=r.generation "
        f"WHERE r.state IN ('awaiting_approval','rejected') AND r.task_id IN ({marks}) ORDER BY r.node_id",
        tuple(ids),
    ):
        entry = result[row["task_id"]]
        if row["state"] == "rejected":
            entry["rejected"] = True
        else:
            entry["gate"] = entry["gate"] or row["node_id"]
    for row in db.rows(f"SELECT id,task_id,repository FROM publish_records WHERE task_id IN ({marks}) ORDER BY rowid DESC", tuple(ids)):
        result[row["task_id"]]["published"].setdefault(row["repository"], row["id"])
    review = [row["id"] for row in rows if row["state"] in {"pr_ready", "user_review"}]
    if review:
        marks = ",".join("?" * len(review))
        for row in db.rows(
            f"SELECT t.id,t.definition_json,s.resolved_json FROM tasks t LEFT JOIN input_snapshots s ON s.id=t.snapshot_id WHERE t.id IN ({marks})",
            tuple(review),
        ):
            entry = result[row["id"]]
            try:
                entry["module"] = json.loads(row["definition_json"] or "{}").get("handoff_scope", {}).get("module_id")
                bindings = json.loads(row["resolved_json"] or "{}").get("repositories", {})
            except ValueError:
                bindings = {}
            entry["required"] = sorted(name for name, binding in bindings.items() if binding.get("publish_required", True))
    return result


def guidance(row, fact, *, execution_enabled, preparation_mode):
    """``{label, group, group_label, next: {id, button, label, href, fields, note}}``."""
    state = row["state"]
    group = STATE_GROUP.get(state, "planned")
    task_id = row["id"]

    def step(operation, button, label, note="", **fields):
        return {"id": operation, "button": button, "label": label, "fields": fields, "note": note,
                "href": link("/agent", operation=operation, task_id=task_id, **fields)}

    fact = fact or {}
    if state == "blocked" and fact.get("rejected"):
        # A rejected step blocks resuming even while other approvals wait; explain first.
        nxt = step("task.explain", "반려 내용 보기", "반려된 단계가 있어 진행할 수 없습니다 · 확인하기", REJECTED_NOTE)
    elif state == "blocked" and fact.get("gate"):
        # A workflow step waits for a person; that is a normal step, not a failure. The work room
        # holds the approval (T-24 K5); /workflows keeps it on its run tab.
        nxt = {"id": "step-approval", "button": "단계 승인하기", "label": "단계 승인하기 · " + fact["gate"], "fields": {},
               "note": "", "href": link("/agent", task=task_id, panel="steps")}
    elif state in {"pr_ready", "user_review"}:
        published = fact.get("published") or {}
        required = fact.get("required") or ([fact["module"]] if fact.get("module") else [])
        missing = [name for name in required if name not in published]
        if state == "user_review" and (missing or not published):
            # Publishing is only allowed from pr_ready; a review without every record needs a look.
            nxt = step("task.explain", "상태 확인", "게시 기록을 확인하기", MISSING_PUBLISH_NOTE)
        elif missing or not published:
            repository = (missing or [fact.get("module")])[0]
            fields = {"repository": repository} if repository else {}
            nxt = step("task.publish", "게시", "변경 게시하기 · 검증한 변경을 작업 브랜치에 커밋" + (f" ({repository})" if len(required) > 1 else ""), **fields)
        elif state == "pr_ready":
            nxt = step("task.review", "검토 상태 확인", "게시 결과 확인하기")
        else:
            nxt = step("task.complete", "완료", "작업 완료하기 · 기본 브랜치에 반영", publish_id=next(iter(published.values())))
    elif state in {"ready", "waiting_for_capacity"} and not execution_enabled:
        nxt = step("task.explain", "실행이 꺼진 이유 보기", "실행이 꺼져 있어 시작할 수 없습니다 · 켜는 방법 확인하기", DISABLED_NOTE)
    elif state in {"ready", "waiting_for_capacity"} and preparation_mode:
        nxt = step("task.explain", "준비 모드 확인", "준비 모드라 실행할 수 없습니다 · 확인하기", PREPARATION_NOTE)
    else:
        operation, button, label = BY_STATE.get(state, ("task.show", "상세 보기", "작업 기록 보기"))
        nxt = step(operation, button, label)
    return {"label": STATE_LABEL.get(state, state), "group": group, "group_label": GROUP_LABEL.get(group, group), "next": nxt}


def annotate(db, rows, settings_root, root, *, prepared=None):
    """Add guidance to canonical task rows in place (one flag read, three fact queries).
    ``prepared`` lets a caller that already read the preparation mode pass it in."""
    enabled = execution_enabled(settings_root)
    prepared = preparation(root) if prepared is None else prepared
    known = facts(db, rows)
    for row in rows:
        row.update(guidance(row, known.get(row["id"]), execution_enabled=enabled, preparation_mode=prepared))
    return rows
