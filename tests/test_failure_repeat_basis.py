"""T-200: a failure's repeat key comes from the command's own output (masked) before DevRoster
adds its isolation lines and hints, and whether that output was cut comes from the collection
itself; fixed texts and short summaries keep the isolation lines."""

import json
import subprocess
import sys
from pathlib import Path

import pytest
from test_ai_hooks import approve, approved_here, py, write_hooks
from test_failure_repeat import Writer, checks, prepare
from test_reusable_workspace import Runner, approved, workspace  # noqa: F401 - fixture

from agent_dev.adapters import ai_hooks, bounded_process, check_server, guarded_verification
from agent_dev.adapters import gate_sandbox as G
from agent_dev.adapters import sandbox_evidence as E
from agent_dev.domain import failure_repeat as F
from agent_dev.domain.contracts import PhaseResult
from agent_dev.domain.errors import DomainError, ErrorCode
from agent_dev.domain.test_evidence import EVIDENCE_TEXT

pytest_plugins = ["test_workflow_runtime"]

ISOLATED = {"state": "isolated", "tool": "sandbox-exec", "network": False, "local": "outside_blocked"}
# A key the code before T-200 stored for this output, with or without the isolated first line:
# copied from that code, so a row like this keeps its streak across the upgrade (D5).
PLAIN = "E assert total == 3\nrun at 12:00:01 in /tmp/abc"
PLAIN_KEY = "0ab3dba630a8539cf2c355cdccea79c4d406d5c33106bc2acb0f7c56fdcd128d"


@pytest.fixture(autouse=True)
def fresh_cache():
    G._cache.clear()
    yield
    G._cache.clear()


def isolated(monkeypatch, isolation=ISOLATED):
    monkeypatch.setattr(G, "wrap", lambda command, spec, **k: G.Wrapped(list(command), dict(isolation)))


def gate_key(row, basis=None):
    return F.gate_items([row], (), basis=basis)[0][2]


def failing(first, size):
    return f"FAILED {first}\n" + "x" * size + "\nOperation not permitted"


# --- rules (domain) ---------------------------------------------------------------------------


def test_failures_differing_only_in_their_first_line_keep_different_keys():
    """The T-183 review case: a hint made a 10,800-byte output look cut, dropping its first line."""
    raws = [failing(name, 10_800) for name in ("test_a", "test_b")]
    for isolation in (ISOLATED, dict(ISOLATED, cache="[격리 캐시 준비: npm(3초)]", notes=["참고"])):
        shown = [G.with_evidence(raw, isolation, True) for raw in raws]
        assert G.BLOCKED_HINT in shown[0]
        rows = [{"gate": "unit", "passed": False, "exit_code": 1, "evidence": s} for s in shown]
        if isolation is ISOLATED:  # measured from the shown text: merged (before T-200)
            assert gate_key(rows[0]) == gate_key(rows[1])
        based = [gate_key(r, {0: {"text": raw, "cut": False}}) for r, raw in zip(rows, raws, strict=True)]
        assert based[0] != based[1]
        cut = [gate_key(r, {0: {"text": raw, "cut": True}}) for r, raw in zip(rows, raws, strict=True)]
        assert cut[0] == cut[1]  # a cut output's first line may be partial: still dropped
    hooks = [failing(name, 3_500) for name in ("test_a", "test_b")]
    rows = [{"name": "lint", "exit_code": 1, "output": G.with_evidence(raw, ISOLATED, True, hook=True)} for raw in hooks]
    assert F.hook_items(rows[0], ()) == F.hook_items(rows[1], ())
    rows = [dict(row, repeat_basis={"text": raw, "cut": False}) for row, raw in zip(rows, hooks, strict=True)]
    assert F.hook_items(rows[0], ()) != F.hook_items(rows[1], ())


@pytest.mark.parametrize("isolation", [
    None, {"state": "off"}, ISOLATED, dict(ISOLATED, local="outside_blocked_all"), dict(ISOLATED, local_ports=[5432]),
    dict(ISOLATED, cache="[격리 캐시 준비: npm(3초)]"), dict(ISOLATED, notes=["참고 하나", "참고 둘"]),
    {"state": "unavailable", "reason": "도구 없음"},
], ids=["none", "off", "isolated", "all-local", "ports", "cache", "notes", "unavailable"])
def test_the_same_output_has_one_key_whatever_devroster_put_around_it(isolation, monkeypatch):
    raw = PLAIN + "\nOperation not permitted"
    row = {"gate": "unit", "passed": False, "exit_code": 1, "evidence": G.with_evidence(raw, isolation, True)}
    expected = F.evidence_key(raw)
    assert gate_key(row, {0: {"text": raw, "cut": False}}) == expected
    monkeypatch.setattr(E, "BLOCKED_HINT", "다른 안내 " + E.BLOCKED_HINT)  # a reworded hint changes nothing
    row["evidence"] = G.with_evidence(raw, isolation, True)
    assert gate_key(row, {0: {"text": raw, "cut": False}}) == expected


def test_rows_without_a_basis_keep_the_key_stored_before():
    for shown in (PLAIN, G.with_evidence(PLAIN, ISOLATED, True)):
        assert gate_key({"gate": "unit", "passed": False, "exit_code": 1, "evidence": shown}) == PLAIN_KEY
    assert F.evidence_key(PLAIN) == PLAIN_KEY  # an isolated row with no hint keeps its key once it has a basis


def test_one_long_cut_line_is_keyed_by_its_end_never_by_nothing():
    """D13: a long Korean line, cut at 4000 bytes, used to leave nothing to hash."""
    lines = ["가" * 1500 + "끝 하나\n", "가" * 1500 + "끝 둘\n"]
    assert all(F.normalize(text, cut=True) for text in lines)
    assert F.evidence_key(lines[0], cut=True) != F.evidence_key(lines[1], cut=True)
    assert F.normalize("앞\n뒤", cut=True) == ["뒤"]  # more than the cut line: dropped as before
    noisy = ["가" * 1500 + f" 끝 at 12:00:0{n} in /tmp/run{n}{'x' * n}\n" for n in (1, 2)]
    assert F.evidence_key(noisy[0], cut=True) == F.evidence_key(noisy[1], cut=True)  # noise goes before the end is taken


def test_shown_tail_keeps_the_isolation_lines():
    assert F.shown_tail("짧음", 10, ISOLATED) == "짧음"
    long = "본문 " * 100
    assert F.shown_tail(long, 50) == long[-50:] == F.shown_tail(long, 50, {"state": "off"})
    text = G.with_evidence(long, ISOLATED, True)
    shown = F.shown_tail(text, 50, ISOLATED)
    assert shown.startswith("[격리 실행") and shown.endswith(text[-50:]) and len(shown.split("\n")) == 2
    full = dict(ISOLATED, cache="[격리 캐시 준비: npm(3초)]", notes=["참고"])
    shown = F.shown_tail(G.with_evidence(long, full, True), 50, full)
    assert shown.split("\n")[:3] == G.evidence_line(full).split("\n")
    unavailable = {"state": "unavailable", "reason": "도구 없음"}
    assert F.shown_tail(G.with_evidence(long, unavailable, True), 50, unavailable).startswith("[격리 없이 실행")
    assert len(F.shown_tail("가" * 900 + "\n" + long, 50, ISOLATED).split("\n")[0]) == 600  # a long head is cut
    assert F.shown_tail("[격리 실행 printed by the gate]\n" + long, 50) == long[-50:]  # the row decides, not the text


# --- verification nodes (phase_catalog, run_gate) ----------------------------------------------


def _gate(tmp_path, code):
    from agent_dev.adapters.state.sqlite.database import Database
    from agent_dev.adapters.state.sqlite.safety import ExecutionSafety
    from agent_dev.adapters.state.sqlite.store import WorkflowRepository

    store = WorkflowRepository(Database(tmp_path / "state.db"))
    safety = ExecutionSafety(store)
    lease = safety.acquire("gate", "test", ttl=30)
    try:
        return guarded_verification.run_gate([sys.executable, "-c", code], tmp_path, {}, 20, store.db.path, lease)
    finally:
        safety.release(lease)


def test_run_gate_says_whether_it_kept_the_whole_output(tmp_path):
    assert _gate(tmp_path, "print('short')")[2] is False
    assert _gate(tmp_path, "import sys; sys.stdout.write('x' * 12000)")[2] is False
    code, text, cut = _gate(tmp_path, "import sys; sys.stdout.write('x' * 13000)")
    assert cut is True and len(text) == 12000 and code == 0


def test_a_child_left_holding_the_output_does_not_make_it_cut(tmp_path):
    """A gate leaving a child in its own session that keeps stdout open: the reader outlives the
    wait, yet 14 bytes are the whole output and its first line is whole (D14)."""
    code = ("import subprocess, sys; print('FAILED test_a', flush=True); "
            "subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(3)'], start_new_session=True)")  # fmt: skip
    returned, text, cut = _gate(tmp_path, code)
    assert returned == 0 and text.replace("\r\n", "\n") == "FAILED test_a\n" and cut is False


def test_a_verification_node_keys_each_failure_by_its_own_output(runtime, monkeypatch):
    """The real DAG: an isolated gate whose first line names the failing test, then 10,700 bytes
    and a sign that brings the hint. Each try fails differently: never a note, never a stop."""
    isolated(monkeypatch)
    seen = []
    real = F.gate_items

    def gate_items(gates, places, **kwargs):
        seen.append(kwargs.get("basis"))
        return real(gates, places, **kwargs)

    monkeypatch.setattr(F, "gate_items", gate_items)
    script = ("import sys; print('FAILED', open('source.txt').read(), 'SECRET-VALUE-T200'); "
              "print('x' * 10700); print('Operation not permitted'); sys.exit(1)")  # fmt: skip
    prepare(runtime, script, max_reentries=3, limit=2)
    runtime.store.secrets = ("SECRET-VALUE-T200",)
    result = runtime.execute("DAG", "run", runner=Writer())
    assert result["state"] == "blocked" and result["reason"] != "REPEATED_FAILURE"
    verdicts = [c["verdict"] for c in checks(runtime)]
    assert len(verdicts) >= 3 and set(verdicts) == {"retry"}, verdicts
    basis = [b[0] for b in seen if b]
    assert basis and all(set(b) == {"text", "cut"} and b["cut"] is False for b in basis)
    assert all(b["text"].startswith("FAILED attempt") and "SECRET-VALUE-T200" not in b["text"] for b in basis)
    assert not any("[격리" in b["text"] or G.BLOCKED_HINT in b["text"] for b in basis)
    events = [json.loads(r["payload_json"]) for r in runtime.store.db.rows(
        "SELECT payload_json FROM events WHERE aggregate_id='DAG' AND kind='WorkflowVerificationFinished'")]  # fmt: skip
    assert events and all("repeat_basis" not in e for e in events)
    gates = [g for e in events for g in e["gates"]]
    assert all(g["evidence"].startswith("[격리 실행") and G.BLOCKED_HINT in g["evidence"] for g in gates)
    findings = [json.loads(r["payload_json"])["decision"] for r in runtime.store.db.rows(
        "SELECT payload_json FROM events WHERE aggregate_id='DAG' AND kind='FindingDetected'")]  # fmt: skip
    tails = [d["gate_output_tail"]["unit"] for d in findings if "gate_output_tail" in d]
    assert tails and all(t.startswith("[격리 실행") and t.endswith(G.BLOCKED_HINT) for t in tails)


def test_a_verification_node_passes_on_the_cut(runtime, monkeypatch):
    seen = []
    real = F.gate_items

    def gate_items(gates, places, **kwargs):
        seen.append(kwargs.get("basis"))
        return real(gates, places, **kwargs)

    monkeypatch.setattr(F, "gate_items", gate_items)
    prepare(runtime, "import sys; sys.stdout.write('x' * 13000); sys.exit(1)", max_reentries=1)
    runtime.execute("DAG", "run", runner=Writer())
    basis = [b[0] for b in seen if b]
    assert basis and all(b["cut"] is True and len(b["text"]) == 12000 for b in basis)


@pytest.mark.parametrize("error, code, legacy", [
    (subprocess.TimeoutExpired(["x"], 1), 124, "timeout"), (FileNotFoundError("x"), 127, "unavailable"),
], ids=["timeout", "unavailable"])
def test_a_fixed_node_text_keeps_the_isolation_line_and_its_old_key(runtime, monkeypatch, error, code, legacy):
    isolated(monkeypatch)

    def run_gate(*args, **kwargs):
        raise error

    monkeypatch.setattr(guarded_verification, "run_gate", run_gate)
    prepare(runtime, "pass", max_reentries=1)
    runtime.execute("DAG", "run", runner=Writer())
    events = [json.loads(r["payload_json"]) for r in runtime.store.db.rows(
        "SELECT payload_json FROM events WHERE aggregate_id='DAG' AND kind='WorkflowVerificationFinished'")]  # fmt: skip
    rows = [g for e in events for g in e["gates"] if g["gate"] == "unit"]
    expected = G.evidence_line(ISOLATED) + "\n" + EVIDENCE_TEXT[legacy]
    assert rows and all(g["exit_code"] == code and g["evidence"] == expected for g in rows)
    from test_failure_repeat_legacy import POINTS

    keys = [c["evidence_key"] for c in checks(runtime)]
    assert keys and all(k == F.failure_key([("unit", code, POINTS[f"node {legacy}"][2])]) for k in keys)


# --- hooks ------------------------------------------------------------------------------------


def _run(tmp_path, hooks, event="after_edit", secrets=()):
    bundle, config = approved_here(tmp_path, {event: hooks})
    return ai_hooks.run(event, bundle, tmp_path, tmp_path, {}, secrets, config_root=config, sandbox=lambda *a, **k: G.Spec())


def test_a_failed_after_edit_row_carries_its_own_output(tmp_path, monkeypatch):
    isolated(monkeypatch)
    code = "import sys; print('FAILED {0} SECRET-HOOK-T200'); print('x' * 3500); print('Operation not permitted'); sys.exit(1)"
    rows = [_run(tmp_path / n, [{"name": "lint", "run": py(code.format(n))}], secrets=("SECRET-HOOK-T200",))[0]
            for n in ("a", "b")]  # fmt: skip
    for row in rows:
        assert row["output"].startswith("[격리 실행") and E.HOOK_BLOCKED_HINT in row["output"]
        assert row["repeat_basis"]["cut"] is False and row["repeat_basis"]["text"].startswith("FAILED ")
        assert "SECRET-HOOK-T200" not in json.dumps(row) and "[격리" not in row["repeat_basis"]["text"]
    assert F.hook_items(rows[0], ()) != F.hook_items(rows[1], ())
    plain = [{key: value for key, value in row.items() if key != "repeat_basis"} for row in rows]
    assert F.hook_items(plain[0], ()) == F.hook_items(plain[1], ())  # measured from the shown text: merged


def test_only_failed_after_edit_rows_carry_a_basis(tmp_path, monkeypatch):
    isolated(monkeypatch)
    fail = {"name": "f", "run": py("import sys; sys.exit(2)")}
    (ok,) = _run(tmp_path / "ok", [{"name": "ok", "run": py("print('fine')")}])
    assert "repeat_basis" not in ok
    for event in ("before_verify", "before_publish", "after_verify", "studio_confirmed"):
        (row,) = _run(tmp_path / event, [fail], event=event)
        assert not row["ok"] and "repeat_basis" not in row, event


def test_the_cut_comes_from_the_collection(tmp_path):
    rows = _run(tmp_path, [
        {"name": "bytes", "run": py("import sys; sys.stdout.write('x' * 5000); sys.exit(1)")},
    ]) + _run(tmp_path / "k", [
        {"name": "korean", "run": py("import sys; print('가' * 1500); sys.exit(1)")},  # 4,500 bytes, 1,500 characters
    ]) + _run(tmp_path / "s", [{"name": "short", "run": py("import sys; print('짧음'); sys.exit(1)")}])
    assert [r["repeat_basis"]["cut"] for r in rows] == [True, True, False]


def test_two_long_korean_lines_stay_apart(tmp_path):
    rows = [_run(tmp_path / n, [{"name": "lint", "run": py(f"import sys; print('가' * 1500 + '{n}'); sys.exit(1)")}])[0]
            for n in ("하나", "둘")]  # fmt: skip
    assert all(r["repeat_basis"]["cut"] for r in rows)
    assert F.hook_items(rows[0], ()) != F.hook_items(rows[1], ())


def test_fixed_hook_texts_keep_the_isolation_line_and_never_a_hint(tmp_path, monkeypatch):
    isolated(monkeypatch)
    (timed,) = _run(tmp_path / "t", [{"name": "slow", "run": py("import time; time.sleep(5)"), "timeout": 1}])
    assert timed["exit_code"] == 124 and timed["output"] == G.evidence_line(ISOLATED) + "\n" + timed["repeat_basis"]["text"]
    assert F.failure_key(F.hook_items(timed, ())).startswith(F.UNCOMPARABLE)
    (missing,) = _run(tmp_path / "m", [{"name": "gone", "run": [str(tmp_path / "no-such-tool")]}])
    assert missing["exit_code"] == 127 and missing["output"].startswith("[격리 실행")

    def refused(*args, **kwargs):
        raise DomainError(ErrorCode.CAPABILITY_UNAVAILABLE, "정리 실패: Operation not permitted")

    monkeypatch.setattr(bounded_process, "run_bounded", refused)
    (row,) = _run(tmp_path / "r", [{"name": "r", "run": py("pass")}])
    assert row["exit_code"] == 126 and row["output"].startswith("[격리 실행") and E.HOOK_BLOCKED_HINT not in row["output"]


def test_recorded_rows_are_copies_without_the_basis(tmp_path):
    rows = [{"name": "a", "ok": False, "output": "x", "repeat_basis": {"text": "x", "cut": False}}]
    assert ai_hooks.recorded(rows) == [{"name": "a", "ok": False, "output": "x"}]
    assert "repeat_basis" in rows[0]  # the caller still keys it
    ai_hooks.log_results(tmp_path, "studio_confirmed", rows, {"source": "studio"})
    assert "repeat_basis" not in (tmp_path / ai_hooks.LOG_FILE).read_text(encoding="utf-8")
    assert [r.get("repeat_basis") for e in ai_hooks.recent(tmp_path) for r in e["results"]] == [None]


def test_a_task_hook_run_is_recorded_without_the_basis_and_returned_with_it(workspace):  # noqa: F811
    write_hooks(workspace, {"after_edit": [{"name": "lint", "run": py("import sys; print('lint 실패'); sys.exit(3)")}]})
    approve(workspace)
    runtime = approved(workspace)
    (row,) = runtime.task_hooks("T", "after_edit", {"phase": "developer"})
    assert row["repeat_basis"]["text"].replace("\r\n", "\n") == "lint 실패\n" and row["repeat_basis"]["cut"] is False
    (run,) = [json.loads(r["payload_json"]) for r in runtime.store.db.rows(
        "SELECT payload_json FROM events WHERE aggregate_id='T' AND kind='HookRun'")]  # fmt: skip
    assert run["results"] and all("repeat_basis" not in r for r in run["results"])


def test_the_linear_path_keys_each_hook_failure_by_its_own_output(workspace, monkeypatch):  # noqa: F811
    """An after_edit hook whose first line changes every try, with a hint after a long output:
    every retry is a new failure, and the cause the code role reads keeps the isolation line."""
    isolated(monkeypatch)
    code = ("import sys; print('FAILED', open('src/source.txt').read()); print('x' * 3500); "
            "print('Operation not permitted'); sys.exit(1)")  # fmt: skip
    write_hooks(workspace, {"after_edit": [{"name": "lint", "run": py(code)}]})
    approve(workspace)
    runtime = approved(workspace)
    tries = []

    class Changing(Runner):
        def execute(self, request):
            if request.phase_id != "developer":
                return super().execute(request)
            tries.append(request.phase_id)
            binding = json.loads(request.context)["repositories"]["source"]
            (Path(binding["worktree"]) / "src/source.txt").write_text(f"try {len(tries)}", encoding="utf-8")
            return PhaseResult('```json\n{"handoff_status":"pass"}\n```')

    runtime.execute("T", "run", runner=Changing())
    verdicts = [json.loads(r["payload_json"])["verdict"] for r in runtime.store.db.rows(
        "SELECT payload_json FROM events WHERE aggregate_id='T' AND kind='FailureRepeatChecked' ORDER BY version")]  # fmt: skip
    assert len(verdicts) >= 2 and set(verdicts) == {"retry"}, verdicts
    causes = [json.loads(r["payload_json"])["decision"]["root_cause"] for r in runtime.store.db.rows(
        "SELECT payload_json FROM events WHERE aggregate_id='T' AND kind='FindingDetected'")]  # fmt: skip
    assert causes and all(c.split(": ", 1)[1].startswith("[격리 실행") and c.endswith(E.HOOK_BLOCKED_HINT) for c in causes)


def test_a_dag_role_node_keys_each_hook_failure_by_its_own_output(runtime, monkeypatch, tmp_path):
    """The DAG's after_edit hooks (workflow_dag): the real ai_hooks.run, isolated, with a first line
    that changes every try and a hint after a long output: never a note, and the cause the node reads
    keeps the isolation line."""
    from test_failure_repeat import prepare_nodes

    isolated(monkeypatch)
    counter = tmp_path / "count"
    code = (f"import sys, pathlib; p = pathlib.Path({str(counter)!r}); n = int(p.read_text() if p.exists() else 0) + 1; "
            "p.write_text(str(n)); print('FAILED test', n); print('x' * 3500); print('Operation not permitted'); sys.exit(1)")  # fmt: skip
    bundle, config = approved_here(tmp_path / "hooks", {"after_edit": [{"name": "lint", "run": py(code)}]})

    def task_hooks(task_id, event, context):
        return ai_hooks.run(event, bundle, tmp_path, tmp_path, context, config_root=config, sandbox=lambda *a, **k: G.Spec())

    prepare_nodes(runtime, "pass", [{"id": "developer", "kind": "role", "role_id": "developer", "reentry_targets": ["developer"]}])
    monkeypatch.setattr(runtime, "task_hooks", task_hooks)
    runtime.execute("DAG", "run", runner=Writer())
    verdicts = [c["verdict"] for c in checks(runtime)]
    assert int(counter.read_text()) >= 2 and len(verdicts) >= 2 and set(verdicts) == {"retry"}, verdicts
    causes = [json.loads(r["payload_json"])["decision"]["root_cause"] for r in runtime.store.db.rows(
        "SELECT payload_json FROM events WHERE aggregate_id='DAG' AND kind='FindingDetected'")]  # fmt: skip
    assert causes and all(c.split(": ", 1)[1].startswith("[격리 실행") and c.endswith(E.HOOK_BLOCKED_HINT) for c in causes)


def test_failure_text_keeps_the_isolation_line():
    row = {"event": "before_publish", "name": "n", "ok": False, "exit_code": 1, "isolation": ISOLATED,
           "output": G.with_evidence("본문 " * 600 + "Operation not permitted", ISOLATED, True, hook=True)}  # fmt: skip
    text = ai_hooks.failure_text([row])
    assert text.split(": ", 1)[1].startswith("[격리 실행") and text.endswith(E.HOOK_BLOCKED_HINT)
    plain = dict(row, output="본문 " * 600)
    del plain["isolation"]
    assert ai_hooks.failure_text([plain]).endswith(("본문 " * 600)[-1500:])


# --- final verification and the check server --------------------------------------------------


def test_final_fixed_texts_keep_their_own_gate_s_line(runtime, monkeypatch):
    """The first gate runs isolated; the next fails before it is wrapped: no line borrowed (D6)."""

    def wrap(command, spec, **kwargs):
        if "missing-tool" in command[0]:
            raise FileNotFoundError(command[0])
        return G.Wrapped(list(command), dict(ISOLATED))

    monkeypatch.setattr(G, "wrap", wrap)
    rows = _final(runtime, "FX", [
        {"name": "slow", "repository": "source", "command": [sys.executable, "-c", "import time; time.sleep(5)"], "timeout_seconds": 1},
        {"name": "gone", "repository": "source", "command": ["missing-tool"]},
    ])  # fmt: skip
    assert rows["slow"]["text"] == G.evidence_line(ISOLATED) + "\n" + EVIDENCE_TEXT["timeout"]
    assert rows["gone"]["text"] == EVIDENCE_TEXT["unavailable"] and "isolation" not in rows["gone"]


def _final(runtime, name, commands):
    from test_workflow_runtime import Runner as Plain

    profile = json.loads(runtime.store.db.rows(
        "SELECT content_json FROM project_profile_versions ORDER BY version DESC LIMIT 1")[0]["content_json"])  # fmt: skip
    profile["verification"] = {"commands": commands, "required_gates": [c["name"] for c in commands]}
    runtime.store.revise_profile("P", profile, 0)
    runtime.store.create_plan("P", f"{name}-PLAN", "D", 1, [{"id": name, "title": "Fixed texts", "system_name": "Example"}])
    runtime.store.approve("plan", f"{name}-PLAN", 1, "user")
    runtime.store.create_snapshot(name, runtime.resolve_snapshot(name))
    assert runtime.execute(name, f"{name}-run", runner=Plain())["state"] == "verifying"
    runtime.execute(name, f"{name}-verify", verify=True)
    return {r["gate"]: json.loads(r["evidence"]) for r in runtime.store.db.rows("SELECT gate, evidence FROM verification_results")}


def test_a_gate_ending_with_a_fixed_text_s_code_keeps_one_line(runtime, monkeypatch):
    """A gate that exits 124, 126 or 127 itself (a shell's "command not found") is its own output:
    the isolation line is put once, never again as for DevRoster's fixed texts."""
    isolated(monkeypatch)
    commands = [{"name": f"exit{n}", "repository": "source",
                 "command": [sys.executable, "-c", f"import sys; print('sh: foo: command not found'); sys.exit({n})"]}
                for n in (124, 126, 127)]  # fmt: skip
    rows = _final(runtime, "EX", commands)
    for n in (124, 126, 127):
        assert rows[f"exit{n}"]["text"].replace("\r\n", "\n") == G.evidence_line(ISOLATED) + "\nsh: foo: command not found\n", n


@pytest.mark.parametrize("error, code", [(subprocess.TimeoutExpired(["x"], 1), 124), (FileNotFoundError("x"), 127)])
def test_the_check_server_fixed_texts_keep_the_line(tmp_path, monkeypatch, error, code):
    isolated(monkeypatch)

    def failing_run(*args, **kwargs):
        raise error

    monkeypatch.setattr(bounded_process, "run_bounded", failing_run)
    text = check_server.run_check({"name": "unit", "command": [sys.executable, "-c", "pass"], "cwd": str(tmp_path)})
    assert f"exit code: {code}\n\n[격리 실행" in text and G.BLOCKED_HINT not in text


def test_the_check_server_cleanup_text_keeps_the_line_and_no_hint(tmp_path, monkeypatch):
    isolated(monkeypatch)

    def unproven(*args, **kwargs):
        raise DomainError(ErrorCode.CAPABILITY_UNAVAILABLE, "Operation not permitted")

    monkeypatch.setattr(bounded_process, "run_bounded", unproven)
    text = check_server.run_check({"name": "unit", "command": [sys.executable, "-c", "pass"], "cwd": str(tmp_path)})
    assert "exit code: 126\n\n[격리 실행" in text and G.BLOCKED_HINT not in text and "Operation not permitted" not in text
