"""T-176: a person's note for the retry of a stopped task, the rules (domain/resume_note)."""

import json

import pytest

from agent_dev.domain import failure_repeat as F
from agent_dev.domain import resume_note as N
from agent_dev.domain.errors import DomainError, ErrorCode

GRAPH = {
    "nodes": [{"id": "architect", "kind": "role"}, {"id": "developer", "kind": "role"},
              {"id": "qa", "kind": "role"}, {"id": "ok", "kind": "approval"}, {"id": "verify", "kind": "verification"}],
    "edges": [{"from": "architect", "to": "developer"}, {"from": "developer", "to": "qa"},
              {"from": "qa", "to": "ok"}, {"from": "ok", "to": "verify"}],
}  # fmt: skip
RESOLVED = {"workflow_graph": GRAPH}


def test_a_note_is_kept_on_its_lines_within_its_size():
    assert N.clean("  첫 줄\r\n\t둘째 줄  \n") == "첫 줄\n\t둘째 줄"
    assert N.clean("x" * 2000) == "x" * 2000
    for bad in ("", " \n\t ", "x" * 2001, "a\x00b", "a\x1bb", "a\x7fb", "a\x85b", "a\rb", None, 3):
        with pytest.raises(DomainError) as raised:
            N.clean(bad)
        assert raised.value.code == ErrorCode.INVALID_INPUT, bad
    for layout in ("\u2028", "\u2029", "\u202a", "\u202e", "\u2066", "\u2069", "\u200e", "\u200f", "\u061c", "\u2060", "\ufeff"):  # they reorder or break it on screen
        with pytest.raises(DomainError) as raised:
            N.clean(f"앞{layout}뒤")
        assert raised.value.code == ErrorCode.INVALID_INPUT and "글 방향" in str(raised.value)
    assert N.clean("👩\u200d💻 이모지") == "👩\u200d💻 이모지"  # a joiner is not one of them


def test_only_a_repeat_or_a_spent_budget_on_a_role_takes_a_note():
    stop = {"cause": "repeat_stop", "target": "developer"}
    assert N.refusal(stop, RESOLVED) == "" and N.refusal(dict(stop, cause="reentry_spent"), RESOLVED) == ""
    refused = [
        N.refusal(dict(stop, cause="budget"), RESOLVED),
        N.refusal({"cause": "repeat_stop"}, RESOLVED),
        N.refusal(dict(stop, target=""), RESOLVED),
        N.refusal(stop, {}),
        N.refusal(stop, dict(RESOLVED, workflow_legacy=True)),
        N.refusal(dict(stop, target="ok"), RESOLVED),
        N.refusal(dict(stop, target="verify"), RESOLVED),
        N.refusal(dict(stop, target="gone"), RESOLVED),
    ]
    assert all(refused) and len(set(refused)) == 4  # cause, target, workflow, role


def test_an_outer_limit_refuses_a_note_and_a_budget_pause_is_never_approved_with_one():
    budget = {"max_attempts": 5, "max_runner_seconds": 100}
    fine = {"attempts": 4, "runner_seconds": 98.9}
    assert N.limit_refusal(fine, budget, False) == "" and N.limit_refusal(fine, budget, None) == ""
    assert N.limit_refusal(dict(fine, attempts=5), budget, False).startswith("실행 한도")
    assert N.limit_refusal(dict(fine, runner_seconds=99.5), budget, False).startswith("실행 한도")
    assert N.limit_refusal(fine, budget, "DAILY_CAP").startswith("오늘 하루 상한")
    assert "메모와 함께 예산을 승인하지 않습니다" in N.limit_refusal(fine, budget, True)
    assert N.limit_refusal(fine, budget, "SKILLS_CHANGED").startswith("스킬 확인")


def test_the_target_and_every_step_after_it_run_again():
    assert N.phases(GRAPH, "developer") == ["developer", "ok", "qa", "verify"]
    assert N.phases(GRAPH, "verify") == ["verify"]


def test_the_kept_repeat_state_is_marked_as_given_another_try():
    state = {"v": 1, "evidence": "E", "source": "S", "streak": 1, "noted": False, "check": "verify"}
    kept = json.loads(N.repeat_state({"repeat_state": json.dumps(state)}) or "")
    assert kept == dict(state, noted=True)
    for odd in ({}, {"repeat_state": ""}, {"repeat_state": "{"}, {"repeat_state": "[1]"}, {"repeat_state": '{"v": 2}'}):
        assert N.repeat_state(odd) is None
    # The same failure after the note stops at once; another failure retries.
    assert F.judge(kept, "E", "S2", 2, "verify")[0] == "stop"
    assert F.judge(kept, "E2", "S2", 2, "verify")[0] == "retry"


def test_the_stop_keeps_its_repeat_state_only_when_a_check_judged_it():
    guard = {"state": '{"v": 1}', "event": {"gates": ["unit"], "streak": 2}}
    assert F.blocked_fields("fp", "verify", "developer", "repeat_stop", guard)["repeat_state"] == '{"v": 1}'
    assert "repeat_state" not in F.blocked_fields("fp", "qa", "developer", "reentry_spent")


def test_only_the_first_step_of_the_note_retry_in_its_generation_gets_the_note():
    latest = {"human_note": "n1", "generation": 3, "phases": ["developer", "qa"]}
    assert N.human_retry(latest, 3, ["developer"]) and N.human_retry(latest, 3, ["qa", "developer"])
    assert not N.human_retry(latest, 3, ["qa"]) and not N.human_retry(latest, 4, ["developer"])
    assert not N.human_retry(dict(latest, human_note=""), 3, ["developer"])
    assert not N.human_retry({"repeat_note": True, "generation": 3, "phases": ["developer"]}, 3, ["developer"])
    assert not F.note_retry(latest, 3, ["developer"])  # the fixed note is not given with a person's note


def test_a_timeline_shows_a_note_only_as_its_length():
    payload = {"note": "비밀 메모", "chars": 5, "target": "developer"}
    assert N.timeline("ResumeNoteApplied", payload) == {"note": "(사람 메모 5자)", "chars": 5, "target": "developer"}
    assert N.timeline("WorkflowNodeApproved", {"note": "승인 메모"}) == {"note": "승인 메모"}
    assert payload["note"] == "비밀 메모"  # a copy
    full = dict(payload, actor="ACTOR", request_id="REQ", phases=["developer"], generation=2, digest="d")
    assert N.timeline("ResumeNoteApplied", full, for_ai=True) == {
        "note": "(사람 메모 5자)", "chars": 5, "target": "developer", "phases": ["developer"], "generation": 2}  # fmt: skip


def test_where_a_note_is_follows_the_prompt_and_the_next_stop():
    # Not delivered yet: prepared while the task waits in the note's generation.
    for state in ("blocked", "running", "waiting_for_capacity", "ready"):
        assert N.status(2, 2, state, False, False) == "prepared"
    assert N.status(2, 3, "blocked", False, False) == "not_delivered"  # a newer generation
    assert N.status(2, 2, "completed", False, False) == "not_delivered"
    assert N.status(2, 2, "verifying", False, False) == "not_delivered"  # the run went past the target
    assert N.status(2, 2, "blocked", False, True) == "not_delivered"  # a finding stopped it, target skipped
    # Built into the target's prompt: delivered until a finding stops that try.
    assert N.status(2, 2, "running", True, False) == "delivered"
    assert N.status(2, 2, "blocked", True, True) == "used"
    assert N.status(2, 3, "blocked", True, False) == "used"
    assert N.status(2, 2, "cancelled", True, False) == "used"


def test_the_ready_reason_names_the_target_and_the_steps():
    from agent_dev.domain import task_reasons

    message, action = task_reasons.note_ready("developer", 3, "DAG")
    assert message == "사람 메모가 준비되어 있습니다."
    assert "developer 단계부터 3단계" in action and action.endswith("(devroster task resume DAG)")
    assert task_reasons.note_ready("developer", 3, "DAG", kept=True)[0] == task_reasons.NOTE_KEPT
    assert "--note FILE" in task_reasons.text("REENTRY_SPENT", "DAG")[1]
