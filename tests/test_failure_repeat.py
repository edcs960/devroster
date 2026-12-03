"""T-45: the same deterministic check failing again, or a retry that changed nothing."""

import json
import sys
from pathlib import Path

import pytest

pytest_plugins = ["test_workflow_runtime"]

from agent_dev.domain import failure_repeat as F
from agent_dev.domain.contracts import PhaseResult
from agent_dev.domain.errors import DomainError
from agent_dev.domain.execution_limits import limits

# ---- the rules ---------------------------------------------------------------------------


def test_only_run_to_run_noise_is_removed():
    one = ("\x1b[31mFAILED\x1b[0m tests/test_a.py::test_x - assert 1 == 2\r\n"
           "at 2026-11-29T10:00:01.123Z in 0.12s, 12:00:01 took 34ms, 1.234 s\n"
           "/work/one/src/a.py:12:4 /tmp/pytest-of-me/pytest-7/x /private/var/folders/ab/cd/T/tmpk3j4\n"
           "/Users/someone/lib.py line 40 object at 0x7f3a9c01 pid 4242 127.0.0.1:53111 random-seed=5 "
           "1764412345.123456 uuid 123e4567-e89b-12d3-a456-426614174000 sha 0123456789abcdef\n"
           "1 failed, 2 passed\n")  # fmt: skip
    two = ("FAILED tests/test_a.py::test_x - assert 1 == 2\n"
           "at 2026-11-30T11:22:33.999Z in 9.99s, 23:59:59 took 1ms, 9.1 s\n"
           "/work/two/src/a.py:99:1 /tmp/pytest-of-me/pytest-9/y /var/folders/zz/yy/T/tmpqq\n"
           "/Users/other/lib.py line 77 object at 0x10000000 pid 7 127.0.0.1:1 random-seed=9 "
           "1764419999.5 uuid 00000000-0000-0000-0000-000000000000 sha fedcba9876543210\n"
           "1 failed, 2 passed\n")  # fmt: skip
    assert F.evidence_key(one, ["/work/one"]) == F.evidence_key(two, ["/work/two"])
    assert F.evidence_key(one, ["C:\\work\\one"]) != F.evidence_key(one.replace("/work/one", "C:\\work\\one"), [])
    assert F.normalize("C:\\work\\one\\a.py:3", ["C:/work/one"]) == ["<worktree>\\a.py:<n>"]
    for changed in ("assert 1 == 3", "test_y", "2 failed, 1 passed"):  # progress is never "the same"
        other = two.replace({"assert 1 == 3": "assert 1 == 2", "test_y": "test_x"}.get(changed, "1 failed, 2 passed"), changed)
        assert F.evidence_key(one, ["/work/one"]) != F.evidence_key(other, ["/work/two"]), changed
    assert F.normalize("expected 100000000000 got 100000000001") == ["expected 100000000000 got 100000000001"]
    assert F.normalize("total 100000000000 rows") == ["total 100000000000 rows"]  # digits only: a number, kept
    assert F.normalize("assert x == 0x1234abcd") == ["assert x == 0x1234abcd"]  # a value, not an address
    assert F.normalize("at 1795932118.8665092 and 1795932118.5") == ["at <time> and <time>"]  # repr of time.time()
    for folder in ("tests/home", "src/tmp", "apps/Users", "~/home"):  # project folders, not absolute paths
        a = F.evidence_key(f"FAILED {folder}/test_a.py::test_login - assert 404 == 200")
        assert a != F.evidence_key(f"FAILED {folder}/test_b.py::test_logout - assert 404 == 200"), folder
    assert F.normalize("open /tmp/abc failed, '/home/x/y' and (/Users/z)") == ["open <tmp> failed, '<home>/y' and (<home>)"]


def test_the_end_of_a_long_output_decides_and_a_cut_first_line_is_dropped():
    tail = [f"line of the failure {i}" for i in range(F.LINES)]
    assert F.evidence_key("\n".join(["early A", *tail])) == F.evidence_key("\n".join(["early B", "x", *tail]))
    assert len(F.normalize("x" * 2000)[0]) == F.LINE_WIDTH
    assert F.normalize("artial first\nreal line", cut=True) == ["real line"]
    notice = "[격리 실행: macOS sandbox-exec · 네트워크 차단]\n"
    cut_gate = notice + "x" * (F.GATE_TAIL - 10) + "\nE assert 1"
    assert F.gate_items([{"gate": "u", "passed": False, "exit_code": 1, "evidence": cut_gate}], [])[0][2] == F.evidence_key("E assert 1")
    short = notice + "partial is kept\nE assert 1"  # not cut: nothing but the notice is dropped
    assert F.gate_items([{"gate": "u", "passed": False, "exit_code": 1, "evidence": short}], [])[0][2] == F.evidence_key(
        "partial is kept\nE assert 1"
    )
    korean = "가" * 1500 + "\n실패"  # 1500 characters: under the hook tail, though over it in bytes
    assert F.hook_items({"name": "lint", "exit_code": 1, "output": korean}, [])[0][2] == F.evidence_key(korean)
    big = "x" * (F.GATE_TAIL - 10) + "\nE assert 1"
    assert F.gate_items([{"gate": "unit", "passed": False, "exit_code": 1, "evidence": big}], [])[0][2] == F.evidence_key(
        "E assert 1"
    )


def test_values_a_fix_changes_are_kept_and_a_timeout_is_never_the_same():
    assert F.evidence_key("E AssertionError: p95 latency 700ms") != F.evidence_key("E AssertionError: p95 latency 300ms")
    assert F.evidence_key("expected line 3, got line 7") != F.evidence_key("expected line 3, got line 9")
    assert F.evidence_key("request took 5s") == F.evidence_key("request took 2s")  # a summary line: noise
    above = [f"captured log {i}" for i in range(70)]
    assert F.evidence_key("\n".join(["E Differing items: 3", *above])) != F.evidence_key("\n".join(["E Differing items: 2", *above]))
    timed_out = F.failure_key([("unit", 124, F.evidence_key("Verification timeout."))])
    assert timed_out.startswith(F.UNCOMPARABLE)
    _, state = F.judge(None, timed_out, "S1", 2, "verify")
    assert F.judge(state, timed_out, "S2", 2, "verify")[0] == "retry"  # files changed: not "the same"
    assert F.judge(state, timed_out, "S1", 2, "verify")[0] == "note"  # nothing changed still counts


def test_a_failure_key_ignores_check_order_and_keeps_exit_codes():
    a, b = ("unit", 1, "k1"), ("lint", 2, "k2")
    assert F.failure_key([a, b]) == F.failure_key([b, a])
    assert F.failure_key([a]) != F.failure_key([("unit", 2, "k1")])
    assert F.failure_key([a]) == F.digest(["failure-evidence-v1", [["unit", 1, "k1"]]])
    gates = [{"gate": "unit", "passed": False, "exit_code": 1, "evidence": "e"},
             {"gate": "missing", "passed": False, "exit_code": None, "evidence": "Required gate missing."},
             {"gate": "style", "passed": False, "required": False, "exit_code": 1, "evidence": "optional"},
             {"gate": "ok", "passed": True, "exit_code": 0, "evidence": "fine"}]  # fmt: skip
    assert [item[0] for item in F.gate_items(gates, [])] == ["unit", "missing"]
    assert [item[0] for item in F.gate_items(gates, [], required_only=False)] == ["unit", "missing", "style", "ok"]


def test_the_judgement_table():
    first, state = F.judge(None, "E", "S1", 2, "verify")
    assert first == "retry" and state["streak"] == 1 and not state["noted"]
    assert F.judge("not a state", "E", "S1", 2, "verify")[0] == "retry"
    again, state = F.judge(state, "E", "S2", 3, "verify")  # same failure, files changed, below the limit
    assert again == "retry" and state["streak"] == 2
    note, state = F.judge(state, "E", "S3", 3, "verify")
    assert note == "note" and state["noted"] and state["streak"] == 3
    other, state = F.judge(state, "OTHER", "S4", 3, "verify")  # the failure changed: a new streak
    assert other == "retry" and state["streak"] == 1 and state["noted"]  # the note stays given
    stop, _ = F.judge(state, "OTHER", "S4", 3, "verify")  # nothing changed since
    assert stop == "stop" and F.stop_reason(state, "S4") == "UNCHANGED_RETRY"
    assert F.stop_reason(state, "S5") == "REPEATED_FAILURE"
    assert F.judge({"v": 1, "evidence": "E", "source": "", "streak": 1}, "E", "", 5, "v")[0] == "retry"  # no source: unknown


def test_the_note_and_the_limit():
    assert F.REPEAT_NOTE.startswith("같은 실패 반복, 다른 접근 시도")
    assert limits()["same_failure_limit"] == 2
    for bad in (1, 21, True):
        with pytest.raises(DomainError):
            limits({"same_failure_limit": bad})
    assert F.summary(json.dumps({"v": 1, "streak": 2, "noted": True})) == "같은 검사 실패 2회째 · 다른 접근 메모를 줌"
    assert F.summary("") == "" and F.summary("plain text") == "plain text"


# ---- a real DAG run, fake runners, real gates --------------------------------------------


def prepare(runtime, gate_script, max_reentries=3, nodes=("architect", "developer", "qa")):
    profile = json.loads(runtime.store.db.rows(
        "SELECT content_json FROM project_profile_versions ORDER BY version DESC LIMIT 1")[0]["content_json"])  # fmt: skip
    roles = [{"id": n, "kind": "role", "role_id": n} for n in nodes]
    graph = {"schema_version": 1, "id": "loop", "name": "Loop",
             "nodes": [*roles, {"id": "verify", "kind": "verification", "gate_ids": ["unit"]}],
             "edges": [{"from": a, "to": b} for a, b in zip([*nodes], [*nodes[1:], "verify"], strict=True)]}  # fmt: skip
    profile["workflow"] = {"document": graph}
    profile["verification"]["commands"][0]["command"] = [sys.executable, "-c", gate_script]
    profile["allowed_paths"] = ["source.txt"]
    profile["execution_limits"] = {"max_reentries": max_reentries}
    runtime.store.revise_profile("P", profile, 0)
    runtime.store.create_plan("P", "PLAN2", "D", 1, [{"id": "DAG", "title": "Implement"}])
    runtime.store.approve("plan", "PLAN2", 1, "user")
    runtime.store.create_snapshot("DAG", runtime.resolve_snapshot("DAG"))


class Writer:
    """The developer writes ``source.txt`` each time (``write(n)`` gives the n-th content)."""

    def __init__(self, write=lambda n: f"attempt {n}"):
        self.write, self.calls, self.contexts = write, [], {}

    def execute(self, request):
        context = json.loads(request.context)
        self.calls.append(request.phase_id)
        self.contexts.setdefault(request.phase_id, []).append(context)
        if request.phase_id == "developer":
            content = self.write(self.calls.count("developer"))
            if content is not None:
                folder = next(iter(context["repositories"].values()))["worktree"]
                Path(folder, "source.txt").write_text(content, encoding="utf-8")
        return PhaseResult('```json\n{"handoff_status":"pass"}\n```')


SAME = ("import sys, time, tempfile; print('E assert total == 3'); "
        "print('run at', time.time(), 'in', tempfile.mkdtemp()); sys.exit(1)")  # noise on its own line


def checks(runtime):
    return [json.loads(r["payload_json"]) for r in runtime.store.db.rows(
        "SELECT payload_json FROM events WHERE aggregate_id='DAG' AND kind='FailureRepeatChecked' ORDER BY version")]  # fmt: skip


def test_the_same_failure_gets_one_note_then_stops(runtime):
    prepare(runtime, SAME, max_reentries=3)
    runner = Writer()
    result = runtime.execute("DAG", "run", runner=runner)
    assert result["state"] == "blocked" and result["reason"] == "REPEATED_FAILURE"
    assert runner.calls.count("developer") == 3  # first try, a retry, the retry with the note
    assert [(c["verdict"], c["outcome"]) for c in checks(runtime)] == [
        ("retry", "reentered"), ("note", "reentered"), ("stop", "stopped")]  # fmt: skip
    notes = ["repeat_failure_note" in c for c in runner.contexts["developer"]]
    assert notes == [False, False, True] and not any("repeat_failure_note" in c for c in runner.contexts["qa"])
    finding = runtime.store.db.rows("SELECT retries, evidence FROM findings WHERE task_id='DAG'")[0]
    assert finding["retries"] == 2 and json.loads(finding["evidence"])["noted"]
    from agent_dev.adapters.task_queries import TaskQueries

    explained = TaskQueries(runtime.root).explain("DAG")
    assert [f["evidence"] for f in explained["findings"]] == ["같은 검사 실패 2회째 · 다른 접근 메모를 줌"]
    assert "REPEATED_FAILURE" in [r["code"] for r in explained["reasons"]]


def test_progress_is_never_stopped(runtime):
    script = ("import sys; t=open('source.txt').read(); n=int(t.split()[-1]); "
              "print(f'{3 - n} failed'); sys.exit(0 if n >= 3 else 1)")  # fmt: skip
    prepare(runtime, script, max_reentries=3)
    runner = Writer()
    assert runtime.execute("DAG", "run", runner=runner)["state"] == "verifying"
    assert runner.calls.count("developer") == 3
    assert runtime.store.db.rows("SELECT evidence FROM findings")[0]["evidence"] == ""  # the pass ended the streak


def test_with_the_default_limit_the_budget_still_decides(runtime):
    prepare(runtime, SAME, max_reentries=1)
    runner = Writer()
    result = runtime.execute("DAG", "run", runner=runner)
    assert result["reason"] == "WORKFLOW_VERIFICATION_FAILED" and runner.calls.count("developer") == 2
    # What really happened is recorded: the note was due, but the budget ended the task first.
    assert [(c["verdict"], c["outcome"]) for c in checks(runtime)] == [("retry", "reentered"), ("note", "budget_exhausted")]
    assert not any("repeat_failure_note" in c for c in runner.contexts["developer"])


def test_a_stop_comes_before_a_spent_budget(runtime):
    prepare(runtime, SAME, max_reentries=2)
    runner = Writer()
    assert runtime.execute("DAG", "run", runner=runner)["reason"] == "REPEATED_FAILURE"


def test_a_retry_that_changed_nothing_stops_after_the_note(runtime):
    prepare(runtime, "import sys; print('E broken', open('source.txt').read()); sys.exit(1)", max_reentries=5)
    runner = Writer(lambda n: "first" if n == 1 else None)  # the developer stops changing files
    result = runtime.execute("DAG", "run", runner=runner)
    assert result["reason"] == "UNCHANGED_RETRY"
    assert [c["verdict"] for c in checks(runtime)] == ["retry", "note", "stop"]


def test_an_optional_gate_output_is_not_part_of_the_failure_key():
    items = F.gate_items([{"gate": "unit", "passed": False, "exit_code": 1, "evidence": "E a"},
                          {"gate": "noise", "passed": False, "required": False, "exit_code": 1, "evidence": "1"}], [])  # fmt: skip
    again = F.gate_items([{"gate": "unit", "passed": False, "exit_code": 1, "evidence": "E a"},
                          {"gate": "noise", "passed": False, "required": False, "exit_code": 1, "evidence": "2"}], [])  # fmt: skip
    assert F.failure_key(items) == F.failure_key(again)


def test_a_passing_verification_node_ends_the_streak(runtime):
    prepare(runtime, SAME, max_reentries=3)
    with _lease(runtime) as lease:
        with runtime.store.db.transaction() as sql:
            sql.execute("INSERT INTO findings VALUES('f1','DAG','fp','high','developer','open',?,1)",
                        (json.dumps({"v": 1, "evidence": "E", "source": "S", "streak": 2, "noted": False, "check": "verify"}),))  # fmt: skip
            sql.execute("INSERT INTO findings VALUES('f2','DAG','fp2','high','developer','open',?,1)",
                        (json.dumps({"v": 1, "evidence": "E", "source": "S", "streak": 2, "noted": False, "check": "other"}),))  # fmt: skip
        runtime.store.reset_repeat("DAG", "verify", lease)
    rows = {r["id"]: r["evidence"] for r in runtime.store.db.rows("SELECT id, evidence FROM findings")}
    assert rows["f1"] == "" and json.loads(rows["f2"])["streak"] == 2


def _lease(runtime):
    from agent_dev.adapters.state.sqlite.safety import ExecutionSafety

    return ExecutionSafety(runtime.store).lease("task:DAG")


def test_an_ai_issue_keeps_the_repeat_state_and_a_spent_budget_writes_nothing(runtime):
    prepare(runtime, SAME, max_reentries=1)
    with _lease(runtime) as lease:
        state = json.dumps({"v": 1, "evidence": "E", "source": "S", "streak": 1, "noted": False, "check": "verify"})
        runtime.store.reenter("DAG", ["developer"], "fp", 3, lease, evidence=state)
        runtime.store.reenter("DAG", ["developer"], "fp", 3, lease)  # an AI issue: no evidence
        assert runtime.store.finding("DAG", "fp")["evidence"] == state
        with pytest.raises(DomainError):
            runtime.store.reenter("DAG", ["developer"], "fp", 2, lease, evidence="{}")
        assert runtime.store.finding("DAG", "fp") == {"retries": 2, "evidence": state}


def test_the_screen_names_both_stops():
    from agent_dev.adapters.execution_view import EVENT_LABELS, NEXT_ACTIONS
    from agent_dev.ui.presentation import REASONS

    for code in ("REPEATED_FAILURE", "UNCHANGED_RETRY"):
        assert code in NEXT_ACTIONS and code in REASONS
    assert EVENT_LABELS["FailureRepeatChecked"] == "같은 실패 확인"


def test_unchanged_retry_is_explained_in_the_cli_text(runtime):
    from agent_dev.adapters.task_queries import TaskQueries

    prepare(runtime, "import sys; print('E broken'); sys.exit(1)", max_reentries=5)
    runtime.execute("DAG", "run", runner=Writer(lambda n: "first" if n == 1 else None))
    reason = next(r for r in TaskQueries(runtime.root).explain("DAG")["reasons"] if r["code"] == "UNCHANGED_RETRY")
    assert "changed no file" in json.dumps(reason)


# ---- the red check and a session: the same rule, the note to the right node --------------


def prepare_nodes(runtime, script, nodes, max_reentries=3):
    profile = json.loads(runtime.store.db.rows(
        "SELECT content_json FROM project_profile_versions ORDER BY version DESC LIMIT 1")[0]["content_json"])  # fmt: skip
    names = [n["id"] for n in nodes]
    tail = [] if any(n.get("kind") == "verification" for n in nodes) else [{"id": "verify", "kind": "verification", "gate_ids": ["unit"]}]
    graph = {"schema_version": 1, "id": "s", "name": "S", "nodes": [*nodes, *tail],
             "edges": [{"from": a, "to": b} for a, b in zip(names, [*names[1:], *[t["id"] for t in tail]][: len(names)], strict=False) if a != b]}  # fmt: skip
    profile["workflow"] = {"document": graph}
    profile["verification"]["commands"][0]["command"] = [sys.executable, "-c", script]
    profile["allowed_paths"] = ["source.txt"]
    profile["execution_limits"] = {"max_reentries": max_reentries}
    runtime.store.revise_profile("P", profile, 0)
    runtime.store.create_plan("P", "PLAN2", "D", 1, [{"id": "DAG", "title": "Implement"}])
    runtime.store.approve("plan", "PLAN2", 1, "user")
    runtime.store.create_snapshot("DAG", runtime.resolve_snapshot("DAG"))


def session_runner():
    from test_workflow_sessions import SessionRunner

    class Recording(SessionRunner):
        def __init__(self):
            super().__init__()
            self.seen, self.n = [], 0

        def execute(self, request):
            context = json.loads(request.context)
            self.seen.append(context)
            if "developer" in (request.node_ids or (request.phase_id,)):
                self.n += 1
                folder = next(iter(context["repositories"].values()))["worktree"]
                Path(folder, "source.txt").write_text(f"attempt {self.n}", encoding="utf-8")
            return super().execute(request)

    return Recording()


def test_in_a_session_the_note_goes_to_the_developer_node_only(runtime):
    prepare_nodes(runtime, SAME, [{"id": "developer", "kind": "role", "role_id": "developer", "session": "build"},
                                  {"id": "qa", "kind": "role", "role_id": "qa", "session": "build"}])  # fmt: skip
    runner = session_runner()
    assert runtime.execute("DAG", "run", runner=runner)["reason"] == "REPEATED_FAILURE"
    last = runner.seen[-1]
    assert "repeat_failure_note" not in last and [("repeat_failure_note" in n) for n in last["nodes"]] == [True, False]
    assert not any("repeat_failure_note" in c for c in runner.seen[:-1])


def test_a_red_check_retry_that_changed_nothing_stops(runtime):
    prepare_nodes(runtime, "print('3 passed in 0.1s')", [
        {"id": "test-automation", "kind": "role", "role_id": "test-automation"},
        {"id": "red", "kind": "verification", "gate_ids": ["unit"], "expect": "fail"},
        {"id": "developer", "kind": "role", "role_id": "developer"},
    ])  # fmt: skip
    assert runtime.execute("DAG", "run", runner=session_runner())["reason"] == "UNCHANGED_RETRY"
    assert [c["verdict"] for c in checks(runtime)] == ["retry", "note", "stop"]
