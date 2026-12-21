"""T-170: the stop report, what each try of a stopped finding did (rules only, no AI)."""

import json
import time
from pathlib import Path
from urllib.parse import quote

import pytest

pytest_plugins = ["test_workflow_runtime"]

from test_failure_repeat import BUILD, SAME, Writer, prepare, prepare_nodes, session_runner
from test_reusable_workspace import workspace  # noqa: F401 -- pytest fixture

from agent_dev.adapters import blocked_report as loader
from agent_dev.domain import blocked_report as R
from agent_dev.domain import failure_repeat as F
from agent_dev.domain.contracts import PhaseResult
from agent_dev.domain.errors import DomainError, ErrorCode


def explain(runtime):
    from agent_dev.adapters.task_queries import TaskQueries

    return TaskQueries(runtime.root).explain("DAG")


def report(runtime):
    return loader.load(runtime.store.db, "DAG")


def blocks(runtime):
    return [json.loads(r["payload_json"]) for r in runtime.store.db.rows(
        "SELECT payload_json FROM events WHERE aggregate_id='DAG' AND kind='ExecutionBlocked' ORDER BY version")]  # fmt: skip


# ---- a real DAG run: the report of a repeat stop and of a spent budget -------------------


def test_a_repeat_stop_reports_each_try(runtime):
    prepare(runtime, SAME, max_reentries=3)
    runner = Writer()
    result = runtime.execute("DAG", "run", runner=runner)
    assert result["reason"] == "REPEATED_FAILURE" and runner.calls.count("developer") == 3  # unchanged outcome
    stop = blocks(runtime)[-1]
    assert {k: stop[k] for k in ("cause", "check_node", "target", "gates", "streak", "generation")} == {
        "cause": "repeat_stop", "check_node": "verify", "target": "developer", "gates": ["unit"], "streak": 3,
        "generation": 2}  # fmt: skip
    got = explain(runtime)["blocked_report"]
    assert got == report(runtime) and got["cause"] == "repeat_stop" and got["rows_total"] == 3
    rows = got["rows"]
    assert [r["verdict"] for r in rows] == ["retry", "note", "stop"]
    assert [r["outcome"] for r in rows] == ["reentered", "reentered", "stopped"]
    assert [r["same_failure"] for r in rows] == [None, True, True]  # the first has nothing before it
    assert [r["repeat_note"] for r in rows] == [False, False, True]  # the third try got the note
    assert [r["generation"] for r in rows] == [0, 1, 2] and [r["attempt_no"] for r in rows] == [1, 2, 3]
    assert all(r["files"] == ["source:source.txt"] and r["count"] == 1 and r["count_exact"] for r in rows)
    assert all(r["failed_checks"] == ["unit"] and r["files_scope"] == "role" for r in rows)
    assert [r["earlier_attempts_in_generation"] for r in rows] == [0, 0, 0]
    assert rows[0]["source_changed"] is True and rows[0]["baseline_seen"]
    repairs = [json.loads(r["payload_json"]) for r in runtime.store.db.rows(
        "SELECT payload_json FROM events WHERE aggregate_id='DAG' AND kind='AttemptChangesChecked'")]  # fmt: skip
    assert any(r["baseline"].endswith("-repair") for r in repairs)
    assert all("changed" not in r for r in repairs if r["baseline"].endswith("-repair"))  # the attempt's key only


def test_a_spent_budget_is_its_own_reason_and_keeps_the_outcome(runtime):
    prepare(runtime, SAME, max_reentries=1)
    runner = Writer()
    result = runtime.execute("DAG", "run", runner=runner)
    assert result["reason"] == "WORKFLOW_VERIFICATION_FAILED" and runner.calls.count("developer") == 2
    assert blocks(runtime)[-1]["cause"] == "reentry_spent"
    explained = explain(runtime)
    codes = [r["code"] for r in explained["reasons"]]
    assert "REENTRY_SPENT" in codes and "VERIFICATION_FAILED" not in codes
    reason = next(r for r in explained["reasons"] if r["code"] == "REENTRY_SPENT")
    assert "재진입 한도" in reason["message"] and "시도별 기록" in reason["action"] and "devroster task explain DAG의 blocked_report" in reason["action"]
    rows = explained["blocked_report"]["rows"]
    assert [(r["verdict"], r["outcome"]) for r in rows] == [("retry", "reentered"), ("note", "budget_exhausted")]


def test_the_execution_view_and_a_running_task_show_it_only_when_blocked(runtime):
    from agent_dev.adapters.execution_view import view

    prepare(runtime, SAME, max_reentries=3)
    assert "blocked_report" not in explain(runtime)
    runtime.execute("DAG", "run", runner=Writer())
    assert view(runtime.root, "DAG")["blocked_report"]["rows_total"] == 3


def test_a_new_state_or_generation_unbinds_the_report(runtime):
    prepare(runtime, SAME, max_reentries=3)
    runtime.execute("DAG", "run", runner=Writer())
    assert report(runtime) is not None
    with runtime.store.db.transaction() as sql:  # e.g. a restored backup or a later transition
        sql.execute("UPDATE tasks SET version=version+1 WHERE id='DAG'")
    assert report(runtime) is None
    with runtime.store.db.transaction() as sql:
        sql.execute("UPDATE tasks SET version=version-1, generation=generation+1 WHERE id='DAG'")
    assert report(runtime) is None


def test_a_lost_lease_is_not_a_spent_budget(runtime, monkeypatch):
    prepare(runtime, SAME, max_reentries=3)
    reenter = runtime.store.reenter

    def lost(*args, **kwargs):
        if kwargs.get("evidence") and json.loads(kwargs["evidence"]).get("streak", 0) >= 2:
            raise DomainError(ErrorCode.LEASE_CONFLICT, "lease lost")
        return reenter(*args, **kwargs)

    monkeypatch.setattr(runtime.store, "reenter", lost)
    assert runtime.execute("DAG", "run", runner=Writer())["reason"] == "WORKFLOW_VERIFICATION_FAILED"
    assert "cause" not in blocks(runtime)[-1] and report(runtime) is None
    assert "REENTRY_SPENT" not in [r["code"] for r in explain(runtime)["reasons"]]


def issue_nodes(runtime, max_reentries):
    prepare_nodes(runtime, SAME, [{"id": "developer", "kind": "role", "role_id": "developer"},
                                  {"id": "qa", "kind": "role", "role_id": "qa", "reentry_targets": ["developer"]}],
                  max_reentries=max_reentries)  # fmt: skip


class Issue(Writer):
    def execute(self, request):
        super().execute(request)
        if request.phase_id == "qa":
            return PhaseResult('```json\n{"handoff_status":"issue","reentry_step_id":"developer",'
                               '"issue_type":"code","root_cause":"fix"}\n```')  # fmt: skip
        return PhaseResult('```json\n{"handoff_status":"pass"}\n```')


def lose_lease(runtime, monkeypatch):
    def lost(*args, **kwargs):
        raise DomainError(ErrorCode.LEASE_CONFLICT, "lease lost")

    monkeypatch.setattr(runtime.store, "reenter", lost)


def test_a_lost_lease_after_an_ai_issue_is_not_spent(runtime, monkeypatch):
    issue_nodes(runtime, 3)
    lose_lease(runtime, monkeypatch)
    result = runtime.execute("DAG", "run", runner=Issue())
    assert result["error"] == "LEASE_CONFLICT" and "cause" not in blocks(runtime)[-1]


def test_a_lost_lease_after_a_red_check_is_not_spent(runtime, monkeypatch):
    prepare_nodes(runtime, "print('3 passed in 0.1s')", [
        {"id": "test-automation", "kind": "role", "role_id": "test-automation"},
        {"id": "red", "kind": "verification", "gate_ids": ["unit"], "expect": "fail"},
        {"id": "developer", "kind": "role", "role_id": "developer"},
    ])  # fmt: skip
    lose_lease(runtime, monkeypatch)
    assert runtime.execute("DAG", "run", runner=session_runner())["reason"] == "RED_CHECK_PASSED"
    assert "cause" not in blocks(runtime)[-1]


def test_an_ai_issue_with_its_budget_spent_is_reported(runtime):
    issue_nodes(runtime, 1)

    runner = Issue()
    result = runtime.execute("DAG", "run", runner=runner)
    assert result["state"] == "blocked" and result["error"] == "POLICY_VIOLATION"
    assert runner.calls.count("qa") == 2
    got = report(runtime)
    assert got["cause"] == "reentry_spent" and got["check_node"] == "qa" and got["target"] == "developer"
    assert [r["issue_type"] for r in got["rows"]] == ["code", "code"]
    assert all(r["verdict"] == "" and r["same_failure"] is None for r in got["rows"])


def test_a_red_check_retry_that_changed_nothing(runtime):
    prepare_nodes(runtime, "print('3 passed in 0.1s')", [
        {"id": "test-automation", "kind": "role", "role_id": "test-automation"},
        {"id": "red", "kind": "verification", "gate_ids": ["unit"], "expect": "fail"},
        {"id": "developer", "kind": "role", "role_id": "developer"},
    ])  # fmt: skip
    assert runtime.execute("DAG", "run", runner=session_runner())["reason"] == "UNCHANGED_RETRY"
    got = report(runtime)
    assert got["target"] == "test-automation" and [r["verdict"] for r in got["rows"]] == ["retry", "note", "stop"]
    assert all(r["files_known"] and r["files"] == [] and r["count"] == 0 for r in got["rows"])


def test_in_a_session_the_row_is_the_paying_node_and_declared_paths_are_filtered(runtime):
    prepare_nodes(runtime, SAME, BUILD)
    runner = session_runner()

    class Declaring(dict):  # every developer section says what it changed
        def pop(self, node_id, default=None):
            return {"handoff_status": "pass", "changed_paths": "source.txt"} if node_id == "developer" else default

    runner.issue = Declaring()
    assert runtime.execute("DAG", "run", runner=runner)["reason"] == "REPEATED_FAILURE"
    got = report(runtime)
    assert got["target"] == "developer" and got["rows_total"] == 3
    for row in got["rows"]:
        assert row["owner_attempt"] and row["baseline_seen"]
        assert any(b.endswith("-session") for b in row["baselines"])
        assert row["files"] == ["source:source.txt"] and row["declared_files"] == ["source.txt"]
        assert row["declared_hidden"] == 0 and row["owner_attempt"] == row["attempt_id"]  # developer paid


def test_the_note_asks_for_three_lines():
    for marker in ("막힌 이유:", "시도한 것:", "다른 방법 후보:"):
        assert marker in F.REPEAT_NOTE


# ---- the rules, on hand-made records -----------------------------------------------------


def ev(version, kind, payload, id=None):
    return {"id": id or f"e{version}", "version": version, "kind": kind, "payload": payload}


def stopped(*middle, task=None, cause="repeat_stop", generation=1, more=()):
    """A finding fp seen twice by verify, then a bound stop at the task's version 7."""
    events = [
        ev(1, "PhaseStarted", {"attempt_id": "a1", "phase_id": "developer"}),
        ev(2, "AttemptBaselineSaved", {"baseline": "a1", "attempt_id": "a1"}),
        ev(3, "AttemptChangesChecked", {"baseline": "a1", "changed": ["app:x.py"], "changed_count": 1}),
        ev(4, "FindingDetected", {"fingerprint": "fp", "decision": {}}),
        ev(5, "FindingReentry", {"fingerprint": "fp", "generation": 1, "phases": ["developer"], "repeat_note": True}),
        ev(6, "FailureRepeatChecked", {"fingerprint": "fp", "evidence_key": "k", "verdict": "note", "gates": ["unit"],
                                       "streak": 2, "outcome": "reentered", "source_changed": True}),
        ev(10, "PhaseStarted", {"attempt_id": "a2", "phase_id": "developer"}),
        ev(11, "AttemptBaselineSaved", {"baseline": "a2", "attempt_id": "a2"}),
        ev(12, "WorkflowRoleResult", {"attempt_id": "a2", "result": {"decision": {"summary": "막힌 이유: x\n시도한 것: y"}}}),
        *middle,
        ev(20, "FindingDetected", {"fingerprint": "fp", "decision": {}}),
        ev(21, "FailureRepeatChecked", {"fingerprint": "fp", "evidence_key": "k", "verdict": "stop", "gates": ["unit"],
                                        "streak": 3, "outcome": "stopped", "source_changed": False}),
        ev(22, "ExecutionBlocked", {"fingerprint": "fp", "target": "developer", "check_node": "verify", "cause": cause,
                                    "generation": generation, "reason": "REPEATED_FAILURE"}, id="stop"),
        ev(24, "ExecutionBlockLinked", {"event_id": "stop", "task_version": 7}),
    ]  # fmt: skip
    attempts = [{"id": "a1", "phase_id": "developer", "attempt_no": 1, "generation": 0},
                {"id": "a2", "phase_id": "developer", "attempt_no": 2, "generation": 1},
                {"id": "a1b", "phase_id": "developer", "attempt_no": 4, "generation": 1},
                {"id": "copy", "phase_id": "developer", "attempt_no": 3, "generation": 1}, *more]  # fmt: skip
    events.sort(key=lambda e: e["version"])
    return R.build(task or {"state": "blocked", "version": 7, "generation": 1}, events, attempts)


def test_rows_follow_the_findings_and_the_note_retry_shows_the_ai_report():
    got = stopped()
    first, second = got["rows"]
    assert first["attempt_id"] == "a1" and second["attempt_id"] == "a2"  # the copied try is not a try
    assert first["files"] == ["app:x.py"] and second["files_known"] is False  # a2 had no change check
    assert second["repeat_note"] and second["ai_report"] == "막힌 이유: x / 시도한 것: y" and first["ai_report"] == ""
    assert second["same_failure"] and not second["source_changed"]


@pytest.mark.parametrize("task", [
    {"state": "ready", "version": 7, "generation": 1},  # resumed
    {"state": "blocked", "version": 8, "generation": 1},  # blocked again by something else
    {"state": "blocked", "version": 7, "generation": 2},  # another generation
])  # fmt: skip
def test_only_the_stop_bound_to_the_current_block_counts(task):
    assert stopped(task=task) is None


def test_a_late_stop_without_its_link_or_finding_gives_nothing():
    events = [ev(1, "FindingDetected", {"fingerprint": "fp"}),
              ev(2, "ExecutionBlocked", {"fingerprint": "fp", "generation": 0}, id="late")]  # fmt: skip
    assert R.build({"state": "blocked", "version": 3, "generation": 0}, events, []) is None
    events.append(ev(3, "ExecutionBlockLinked", {"event_id": "late", "task_version": 3}))
    assert R.build({"state": "blocked", "version": 3, "generation": 0}, events, []) is not None
    events[1]["payload"]["fingerprint"] = ""  # an old or unrelated stop
    assert R.build({"state": "blocked", "version": 3, "generation": 0}, events, []) is None


def test_other_findings_between_rows_are_counted_not_mixed():
    got = stopped(ev(13, "FindingDetected", {"fingerprint": "other"}),
                  ev(14, "FindingReentry", {"fingerprint": "other-finding", "generation": 2, "phases": ["developer"]}))
    assert got["rows_total"] == 2 and got["rows"][1]["other_reentries"] == ["other-fi"]


def test_structured_edits_are_applied_not_observed():
    got = stopped(ev(13, "StructuredRoleEditsApplied", {"node_id": "developer", "generation": 1, "paths": ["app/y.py"]}),
                  ev(14, "AttemptChangesChecked", {"baseline": "a2", "changed": [], "changed_count": 0}))  # fmt: skip
    row = got["rows"][1]
    assert row["applied_files"] == ["app/y.py"] and row["files_known"] is False and row["files"] == []


def test_two_baselines_give_a_lower_bound():
    session = [ev(13, "AttemptBaselineSaved", {"baseline": "s-session", "attempt_id": "s", "members": ["developer", "qa"]}),
               ev(9, "PhaseStarted", {"attempt_id": "s", "phase_id": "architect"}),
               ev(14, "AttemptChangesChecked", {"baseline": "s-session", "changed": ["app:z"], "changed_count": 70}),
               ev(15, "AttemptChangesChecked", {"baseline": "a2", "changed": ["app:x.py"], "changed_count": 1})]  # fmt: skip
    row = stopped(*session, more=[{"id": "s", "phase_id": "architect", "attempt_no": 1, "generation": 1}])["rows"][1]
    assert row["owner_attempt"] == "s" and row["count"] == 70 and row["count_exact"] is False
    assert row["files"] == ["app:x.py", "app:z"]


def test_shown_text_is_masked_cut_and_on_one_line():
    assert R.text("/Users/someone/work/x.py") == "<home>/work/x.py"
    assert R.text("a\n\n b\r\nc") == "a / b / c"
    assert len(R.text("x" * 2000, 1000)) == 1000 and R.text("x" * 2000, 1000).endswith("…")
    shown, hidden = R.declared(["app/x.py", "/etc/passwd", "../up", "C:\\x", "~/.ssh", "a\nb", "ok\\win.py", 3,
                                "file:///etc/passwd", "vscode://file/etc/x"])  # fmt: skip
    assert shown == ["app/x.py", "ok\\win.py", "3"] and hidden == 7


def test_the_loader_masks_secrets_before_any_cut(runtime):
    prepare(runtime, SAME, max_reentries=3)
    secret = "plainword" + "Q" * 12

    class Reporting(Writer):
        def execute(self, request):
            super().execute(request)
            escaped = "".join(f"%{ord(c):02X}" for c in secret[:4]) + secret[4:]
            summary = f"막힌 이유: {secret} at {Path.home()}/x\n시도한 것: {escaped} file:///%55sers/someone/y name%20one.py code%FF.py"
            return PhaseResult('```json\n' + json.dumps({"handoff_status": "pass", "summary": summary}) + "\n```")

    runtime.execute("DAG", "run", runner=Reporting())
    rows = loader.load(runtime.store.db, "DAG", (secret,))["rows"]
    note = rows[-1]["ai_report"]
    assert secret not in json.dumps(rows) and str(Path.home()) not in note and "<home>/x" in note
    assert secret[4:] not in json.dumps(rows) and "someone" not in note  # escaped: decoded, then masked
    assert "name%20one.py code%FF.py" in note  # an escape that hides nothing is kept as written
    assert "\n" not in note and rows[0]["ai_report"] == ""


def test_secrets_are_masked_on_the_shown_text_at_any_escape_depth_and_cut():
    first, second = "plainword" + "Q" * 12, "privateD" + "Z" * 12
    deep = "%" + "25" * 3 + "70" + second[1:]  # four rounds of escapes: past both decoders alone
    shallow = "%70" + first[1:]
    line = f"{shallow} name%20one.py file:///Users/someone/{deep}"
    for limit in (40, 60, 80, 300):  # a cut anywhere leaves no part of a secret
        shown = R.text(line, limit, (first, second))
        assert "lainword" not in shown and "rivateD" not in shown and "someone" not in shown, shown
    assert "name%20one.py" in R.text(line, 300, (first, second))
    # Decoded whole with the home folder: no escape left, still masked.
    assert "lainword" not in R.text(f"file:///%55sers/someone/{shallow}", 300, (first,))


def test_deep_escapes_multi_line_secrets_and_doubled_separators_are_masked():
    secret, lines = "privateD" + "Z" * 12, "line1secret\nline2secret"
    for hidden in ("%25252570" + secret[1:], "file:///%25252555sers/me/x"):  # deeper than unescape goes
        shown = R.text(f"see {hidden} ok%20one.py", 300, (secret,))
        assert "rivateD" not in shown and "me/x" not in shown and "<escaped>" in shown and "ok%20one.py" in shown
    twice = "file:///Users/alice/" + quote(quote(lines))  # a secret on two lines, decoded with the home
    assert "line1secret" not in R.text(twice, 300, (lines,)) and "alice" not in R.text(twice, 300, (lines,))
    for path in (r"No such file: 'C:\\Users\\bob\\proj\\a.py'", r"\/Users\/bob\/a.py", "/Users//bob/a.py"):
        assert "bob" not in R.text(path), path
    for path in (r"app\\Models\\Users\\Profile.cs", "src//home/page.tsx", "docs//Users/guide.md"):
        assert R.text(path) == path  # a project folder after a doubled separator is not a home


def test_home_folders_written_in_other_shapes_are_masked():
    # T-177: a JSON-escaped Linux home, a path glued to a Korean or accented word, a UNC share,
    # an upper-case or numeric localhost link.
    for path in (r'"\/home\/bob\/x"', "경로는/Users/bob/x", "é/home/bob/x", r"\\server\Users\bob\x",
                 "file://LOCALHOST/Users/bob/x", "file://127.0.0.1/home/bob/x"):
        assert "bob" not in R.text(path), path
    for path in (r"\\\\server\\Users\\bob\\x", r"\\server\share\Users\bob\x", r"\\wsl$\Ubuntu\home\bob\x",
                 "VSCODE://FILE/Users/bob/x", r"err\n/home/bob/x.py", r"err\t/Users/bob/x",
                 "/Users/[bob]/x", "/home/]bob/x", r"경로:\\server\Users\bob\x", r"file:\\server\Users\bob",
                 r"path:\\wsl$\Ubuntu\home\bob\x", r"FileSystem::\\server\Users\bob\x", "/Users/bob[1]/x", "/Users/bo]b/x", "/home/b]]ob/x"):  # brackets
        assert "bob" not in R.text(path), path
    assert R.text("[/home/bob] [/Users/bob]") == "[<home>] [<home>]"  # a closing bracket is not part of the name
    assert R.text("/Users/bo]b/x") == R.text("/home/b]]ob/x") == "<home>/x"  # ...unless the name goes on after it
    for path in ("app:src/home/page.tsx", "docs//Users/guide.md", "GET /api/v1/items", r"C:\home\bob\x",
                 r"C:\\proj\\home\\x", r"D:\\src\\users\\list.py",
                 "file://127x0y0z1/home/bob"):
        assert R.text(path) == path
    assert R.text("내앱/home/page.tsx") == "내앱<home>"  # glued to a Korean word: masked, on purpose


def test_a_long_word_is_shown_in_linear_time(time_budget):
    for word in ("a%" * 6000, "x" * 20000, "x/" * 6000, "/" * 12000, "\\" * 12000, "/Users" + "/" * 12000, "C:" + "/" * 12000, "\\\\" * 6000, "\\\\a" * 4000, "/Users/" + "]" * 12000):
        began = time.process_time()
        R.text(word, R.REPORT_CHARS, ("privateDZZZZZZZZZZZZ",))
        assert time.process_time() - began < time_budget(0.5)


def test_two_baselines_never_count_fewer_files_than_they_name():
    checked = {k: {"payload": {"changed": [name], "changed_count": 1}} for k, name in (("k1", "a.py"), ("k2", "b.py"))}
    files = R._files(["k1", "k2"], checked, False, ())
    assert files["files"] == ["a.py", "b.py"] and files["count"] == 2 and not files["count_exact"]


def test_hooks_and_earlier_tries_of_a_generation_are_named():
    hooked = ev(12, "WorkflowRoleResult", {"attempt_id": "a2", "result": {"hooks": [{"name": "fmt", "ok": True}]}})
    retried = ev(9, "PhaseStarted", {"attempt_id": "a1b", "phase_id": "developer"})
    events_task = {"state": "blocked", "version": 7, "generation": 1}
    got = stopped(hooked, retried, task=events_task)
    row = got["rows"][1]
    assert row["files_scope"] == "before_hooks"  # the change check ran before the hooks
    assert row["attempt_id"] == "a2" and row["earlier_attempts_in_generation"] == 1


def test_the_latest_rows_are_kept():
    middle = [e for n in range(12) for e in (ev(30 + 2 * n, "FindingDetected", {"fingerprint": "fp"}),)]
    got = R.build({"state": "blocked", "version": 9, "generation": 0}, [
        *middle, ev(60, "ExecutionBlocked", {"fingerprint": "fp", "generation": 0}, id="s"),
        ev(61, "ExecutionBlockLinked", {"event_id": "s", "task_version": 9})], [])  # fmt: skip
    assert got["rows_total"] == 12 and len(got["rows"]) == R.ROWS and got["rows"][0]["finding_version"] == 34


def test_a_format_repair_baseline_is_not_a_try():
    row = stopped(ev(13, "AttemptBaselineSaved", {"baseline": "a2-repair", "attempt_id": "a2"}))["rows"][1]
    assert row["baselines"] == ["a2"]


def test_a_linked_stop_needs_a_finding_and_the_last_link_wins():
    found = ev(1, "FindingDetected", {"fingerprint": "fp"})
    plain = ev(2, "ExecutionBlocked", {"reason": "x", "generation": 0}, id="plain")
    tied = ev(3, "ExecutionBlocked", {"fingerprint": "fp", "generation": 0}, id="tied")
    task = {"state": "blocked", "version": 4, "generation": 0}
    assert R.build(task, [found, plain, ev(4, "ExecutionBlockLinked", {"event_id": "plain", "task_version": 4})], []) is None
    links = [ev(5, "ExecutionBlockLinked", {"event_id": "plain", "task_version": 4}),
             ev(6, "ExecutionBlockLinked", {"event_id": "tied", "task_version": 4})]  # fmt: skip
    assert R.build(task, [found, plain, tied, *links], [])["block_version"] == 3


def test_an_uncomparable_key_is_never_the_same_failure():
    assert F.same_failure("k", "k") and not F.same_failure("", "") and not F.same_failure("k", "j")
    assert not F.same_failure(F.UNCOMPARABLE + "x", F.UNCOMPARABLE + "x")


def test_a_try_of_another_generation_is_unknown_and_the_note_follows_the_reentry():
    # F reentered developer with the note (gen 1); then H reentered only qa (gen 2); F again.
    got = stopped(ev(13, "FindingReentry", {"fingerprint": "h", "generation": 2, "phases": ["qa"]}),
                  task={"state": "blocked", "version": 7, "generation": 2}, generation=2)  # fmt: skip
    row = got["rows"][1]
    assert row["generation"] == 2 and row["attempt_id"] is None and not row["baseline_seen"]
    assert row["repeat_note"] is False and row["ai_report"] == "" and row["files_known"] is False


def test_structured_edits_of_an_earlier_try_are_not_this_tries():
    before = ev(8, "StructuredRoleEditsApplied", {"node_id": "developer", "generation": 1, "paths": ["old.py"]})
    assert stopped(before)["rows"][1]["applied_files"] == []


def test_home_folders_in_file_links_are_masked():
    for link in ("file:///Users/someone/w/x.py", "file:///home/someone/w/x.py", "file:///C:/Users/someone/w/x.py",
                 "file://localhost/Users/someone/w/x.py", "vscode://file/Users/someone/w/x.py",
                 "C:/users/someone/w/x.py", "/users/someone/w/x.py", "C:/Users/some one/w/x.py", "file:///%55sers/someone/w/x.py", "file:///%2555sers/someone/w/x.py", "file:///c:/USERS/some one/w/x.py"):  # fmt: skip
        assert "some" not in R.text(link) and "<home>/w/x.py" in R.text(link)
    assert R.text("app:src/home/page.tsx") == "app:src/home/page.tsx"  # a project folder named home
    for link in ("file:///Users/first%20last/src/a.py", "file:///C:/Users/first%2520last/src/a.py"):
        assert "first" not in R.text(link) and "last" not in R.text(link) and "<home>/src/a.py" in R.text(link)
    # Escapes elsewhere are kept as written: decoding them would name another file.
    kept = "repo:src/name%20one.py code%FF.py app:src/home%2Fpage.tsx"
    assert R.text(kept) == kept
    assert R.declared(["%2e%2e/private.txt", "%2Fetc/passwd", "ok%20one.py"]) == (["ok%20one.py"], 2)


def test_an_old_spent_budget_is_not_the_reason_of_a_later_block(runtime):
    prepare(runtime, SAME, max_reentries=1)
    runtime.execute("DAG", "run", runner=Writer())
    assert "REENTRY_SPENT" in [r["code"] for r in explain(runtime)["reasons"]]
    with runtime.store.db.transaction() as sql:  # blocked again later without a new stop record
        sql.execute("UPDATE tasks SET version=version+2 WHERE id='DAG'")
    explained = explain(runtime)
    assert explained["blocked_report"] is None and "REENTRY_SPENT" not in [r["code"] for r in explained["reasons"]]


def test_another_findings_note_is_not_this_findings_note():
    # H's own note reentry made the generation F was seen in again: F's try got H's note, not F's.
    h = ev(13, "FindingReentry", {"fingerprint": "h", "generation": 2, "phases": ["developer"], "repeat_note": True})
    started = ev(14, "PhaseStarted", {"attempt_id": "a3", "phase_id": "developer"})
    row = stopped(h, started, task={"state": "blocked", "version": 7, "generation": 2}, generation=2,
                  more=[{"id": "a3", "phase_id": "developer", "attempt_no": 5, "generation": 2}])["rows"][1]  # fmt: skip
    assert row["attempt_id"] == "a3" and row["repeat_note"] is False and row["ai_report"] == ""


def test_a_session_baseline_of_an_older_generation_is_not_the_owner():
    old = [ev(2, "PhaseStarted", {"attempt_id": "s0", "phase_id": "architect"}),
           ev(3, "AttemptBaselineSaved", {"baseline": "s0-session", "attempt_id": "s0", "members": ["developer"]})]  # fmt: skip
    row = stopped(*old, more=[{"id": "s0", "phase_id": "architect", "attempt_no": 1, "generation": 0}])["rows"][1]
    assert row["owner_attempt"] is None and row["baselines"] == ["a2"]


def test_a_later_unbound_stop_does_not_hide_the_bound_reason(runtime):
    prepare(runtime, SAME, max_reentries=1)
    runtime.execute("DAG", "run", runner=Writer())
    # A run that lost its lease records its own stop late, with no link to this block.
    runtime.store.event("DAG", "ExecutionBlocked", {"code": "VERIFICATION_FAILED", "reason": "WORKFLOW_VERIFICATION_FAILED"})
    explained = explain(runtime)
    assert explained["blocked_report"]["cause"] == "reentry_spent"
    assert "REENTRY_SPENT" in [r["code"] for r in explained["reasons"]]


def test_the_ai_report_survives_a_failing_hook(runtime, monkeypatch):
    prepare_nodes(runtime, SAME, [{"id": "developer", "kind": "role", "role_id": "developer", "reentry_targets": ["developer"]}])
    failing = [{"ok": False, "name": "lint", "exit_code": 1, "output": "E501 line too long"}]
    monkeypatch.setattr(runtime, "task_hooks", lambda task_id, event, context: failing if event == "after_edit" else [])

    class Reporting(Writer):
        def execute(self, request):
            super().execute(request)
            return PhaseResult('```json\n' + json.dumps({"handoff_status": "pass", "summary": "막힌 이유: lint"}) + "\n```")

    assert runtime.execute("DAG", "run", runner=Reporting())["reason"] == "REPEATED_FAILURE"
    rows = report(runtime)["rows"]
    assert [r["repeat_note"] for r in rows] == [False, False, True]
    assert rows[-1]["ai_report"] == "막힌 이유: lint" and rows[-1]["files_scope"] == "before_hooks"


# ---- T-170 PR②: the work room table in a real browser ---------------------------------------


def test_the_history_keeps_the_latest_try_under_every_cap():
    # T-176 PR1 (D10): long names with quotes and backslashes, 20 to a list, three lists, 8 rows.
    name = 'a"\\b' * 60  # 300 characters that each grow when written as JSON
    row = {"generation": 0, "attempt_no": 1, "files_known": True, "files_scope": "role", "streak": 1,
           "same_failure": None, "source_changed": True, "verdict": "retry", "outcome": "reentered",
           "repeat_note": False, "count": 45, "applied_count": 30, "files": [name] * 20, "applied_files": [name] * 20,
           "failed_checks": [name] * 25, "ai_report": "보고", "declared_files": ["x"], "declared_hidden": 1}  # fmt: skip
    found = [dict(row, attempt_no=n) for n in range(1, 9)]
    shown = R.history(found)
    assert shown[-1]["attempt_no"] == 8 and len(shown) < 8  # the oldest go first
    assert len(json.dumps(shown, ensure_ascii=False)) <= R.HISTORY_CHARS
    for item in shown:
        assert len(json.dumps(item, ensure_ascii=False)) <= R.HISTORY_ROW_CHARS
        assert not {"ai_report", "declared_files", "declared_hidden", "count"} & set(item)
        assert all(len(n) <= R.HISTORY_NAME_CHARS for key in ("files", "applied_files", "failed_checks") for n in item[key])
        assert item["applied_files"] == [] and item["applied_files_more"] == 30  # emptied first
        assert len(item["files"]) + item["files_more"] == 45  # then the changed files
        assert item["failed_checks"] and len(item["failed_checks"]) + item["failed_checks_more"] == 25  # kept longest
    for length in range(60, 121):  # the whole list as one JSON text: as many rows as fit, no more
        found = [dict(row, files=["f" * length] * 5, applied_files=[], failed_checks=["unit"], count=5, applied_count=0)] * 30
        shown = R.history(found)
        assert len(json.dumps(shown, ensure_ascii=False)) <= R.HISTORY_CHARS < len(json.dumps(shown + shown[:1], ensure_ascii=False))
    small = R.history([dict(row, files=["a.py"], applied_files=[], failed_checks=["unit"], count=1, applied_count=0)])
    assert small[0]["files"] == ["a.py"] and small[0]["files_more"] == small[0]["applied_files_more"] == 0


def test_a_note_keeps_its_lines_and_hides_what_it_must(time_budget):
    # T-176: a person's note keeps its lines; secrets, encoded secrets and home folders are masked.
    secret = "s3cretValue42"
    note = f"첫 줄 /Users/alice/proj/a.py\n둘째 줄 {secret} 와 {quote(quote(secret))}\n셋째"
    shown = R.note_text(note, secrets=(secret,))
    assert shown.split("\n")[0] == "첫 줄 <home>/proj/a.py" and len(shown.split("\n")) == 3
    assert secret not in shown and "s3cret" not in shown and "alice" not in shown
    for folded in (f"{secret[:6]}\n{secret[6:]}", f"{secret[:6]}  \n\t{secret[6:]} 끝", f"{secret[:6]}\r\n\n{secret[6:]}"):
        masked = R.note_text(folded, secrets=(secret,))
        assert secret[:6] not in masked and secret[6:] not in masked and masked.count("****") == 2, masked
    assert "끝" in R.note_text(f"{secret[:6]}  \n\t{secret[6:]} 끝", secrets=(secret,))
    # Another character put into the break is not caught: a known limit (the store masked the note).
    assert secret[:6] in R.note_text(f"{secret[:6]}\n- {secret[6:]}", secrets=(secret,))
    assert R.note_text("x" * 2500).endswith("…") and len(R.note_text("x" * 2500)) == R.NOTE_CHARS
    assert R.note_text("한 줄", secrets=(secret,)) == "한 줄"
    deep = quote(quote(quote(quote("x y"))))  # still escaped after three decodings: hidden
    assert R.note_text(f"a {deep} b") == "a <escaped> b" and R.note_text(f"a {quote(secret + '/x')} b", secrets=(secret,)) == "a ****/x b"
    began = time.process_time()
    R.note_text((" " * 3000 + "\n") * 3 + "\t" * 6000, secrets=(secret,))
    R.note_text("a" * 20000 + "\n", secrets=("a" * 600,))  # overlapping finds: each place masked once
    assert time.process_time() - began < time_budget(0.5)


def test_a_value_written_over_lines_is_masked_before_key_formats():
    # T-176 PR1 review: a key-format first part used to be masked alone, leaving the rest.
    github = "ghp_Ab3dEf6hIj9kLm2nOp5qRs8tUv1wXy4z0A1b"
    anthropic = "sk-ant-api03-Qw1Er4Ty7Ui0Op3As6Df9Gh2Jk5Lz8Xc1Vb4Nm7Io2Pa5Sd8Fg1Hj4Kl7Zx0Cv3Bn6Mm9"
    for value, at in ((github, 16), (anthropic, 25)):
        for shown in (R.note_text(f"token {value[:at]}\n{value[at:]} end", secrets=(value,)),
                      R.text(f"{value[:at]}\n{value[at:]}", secrets=(value,))):  # fmt: skip
            assert value[at:] not in shown and value[at + 4 :] not in shown, shown
    overlapping = R.note_text("AAAASup3rS3c\nretValue", secrets=("Sup3rS3cretValue", "AAAASup3r"))
    assert "S3c" not in overlapping and "retValue" not in overlapping
    assert "Tail9Secret" not in R.note_text("x\nTail9Secret", secrets=(" Tail9Secret",))  # starts at the break
    phrase = "correct horse battery staple"  # broken where its space was
    assert "battery" not in R.note_text("correct horse\nbattery staple", secrets=(phrase,))
    # Within a line a value that is part of a key stays redact's: the key is masked whole (T-153).
    inside = "first line\nkey " + anthropic + " end"
    assert R.note_text(inside, secrets=(anthropic[13:31],)) == "first line\nkey **** end"
    assert R.text(inside, secrets=(anthropic[13:31],)) == "first line / key **** end"
    assert R.text("a\nkey " + github, secrets=(github[4:16],)) == "a / key ****"
    part = "s3cretPart9"  # registered; the keys holding it are not
    for key in ("ghp_AAAA" + part + "BBBBBBBBBBBB", "sk-ant-api03-Zq8Wv3" + part + "Rt6Yu9Io2Pa5Sd8Fg1Hj4"):
        assert R.note_text("first line\nkey " + key, secrets=(part,)) == "first line\nkey ****"
        assert R.text("first line\nkey " + key, secrets=(part,)) == "first line / key ****"
    for mark in ("\u2028", "\x0b", "\x85", "\u2029", "\x0c"):  # what splitlines breaks at, too
        assert "retValue" not in R.note_text(f"Sup3rS3c{mark}retValue", secrets=("Sup3rS3cretValue",)), repr(mark)


@pytest.mark.parametrize("script", ["blocked_report_browser.cjs", "resume_note_browser.cjs"])  # T-176 PR③: the note box
def test_the_work_room_shows_the_report_in_a_real_browser(workspace, tmp_path, monkeypatch, script):  # noqa: F811
    import os
    import shutil
    import subprocess
    import sys
    import threading

    import trust_helper
    from conftest import browser_timeout
    from test_reusable_workspace import approved

    from agent_dev.ui.studio_server import make_server

    module = os.environ.get("AGENT_DEV_TEST_PLAYWRIGHT_MODULE")
    executable = os.environ.get("AGENT_DEV_TEST_BROWSER_EXECUTABLE")
    if not module or not executable or not shutil.which("node"):
        pytest.skip("Opt in to installed Playwright/browser; no installation.")
    monkeypatch.setenv("DEVROSTER_HOME", str(tmp_path / "app-home"))
    trust_helper.trust(workspace)
    runtime = approved(workspace)
    profile = json.loads(runtime.store.db.rows(
        "SELECT content_json FROM project_profile_versions ORDER BY version DESC LIMIT 1")[0]["content_json"])  # fmt: skip
    nodes = ("developer", "qa")
    gate = profile["verification"]["commands"][0]["name"]
    profile["workflow"] = {"document": {
        "schema_version": 1, "id": "loop", "name": "Loop",
        "nodes": [*({"id": n, "kind": "role", "role_id": n} for n in nodes), {"id": "verify", "kind": "verification", "gate_ids": [gate]}],
        "edges": [{"from": a, "to": b} for a, b in zip(nodes, [*nodes[1:], "verify"], strict=True)]}}  # fmt: skip
    profile["verification"]["commands"][0]["command"] = [sys.executable, "-c", SAME]
    profile["execution_limits"] = {"max_reentries": 3}
    version = runtime.store.db.rows("SELECT version FROM projects WHERE id='EXAMPLE'")[0]["version"]
    runtime.store.revise_profile("EXAMPLE", profile, version)
    runtime.store.create_plan("EXAMPLE", "PLANB", "D", 1, [{"id": "DAG", "title": "Report", "system_name": "Example", "workstreams": ["frontend"]}])
    runtime.store.approve("plan", "PLANB", 1, "user")
    runtime.store.create_snapshot("DAG", runtime.resolve_snapshot("DAG"))

    class Reporting(Writer):
        def execute(self, request):
            super().execute(request)
            if request.phase_id == "developer":  # inside the module's allowed folder
                folder = next(iter(json.loads(request.context)["repositories"].values()))["worktree"]
                Path(folder, "src", "source.txt").write_text(f"attempt {self.calls.count('developer')}", encoding="utf-8")
            said = {"handoff_status": "pass", "summary": "<img src=x onerror=alert(1)> 막힌 이유: 같은 단정"}
            return PhaseResult("```json\n" + json.dumps(said) + "\n```")

    assert runtime.execute("DAG", "run", runner=Reporting(lambda n: None))["reason"] == "REPEATED_FAILURE"
    shots = tmp_path / "shots"
    shots.mkdir()
    server = make_server(workspace, port=0)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        result = subprocess.run(
            ["node", str(Path(__file__).with_name(script)), module, executable,
             f"http://127.0.0.1:{server.server_port}", str(shots)],
            capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=browser_timeout(180), check=False,
        )  # fmt: skip
        assert result.returncode == 0, result.stdout + result.stderr
    finally:
        server.shutdown()
        server.studio.close()
        server.server_close()
        thread.join(timeout=5)
