"""Decoy checks beside kept output and checked input (T-143 plan ⑥(g)(h), D16, D20): gate, hook
and final verification output is recorded and masked while the step goes on, control JSON spelled
with escapes stops the step, Studio input with a decoy value is refused."""

import json
import sys
from dataclasses import replace
from importlib.resources import files

import pytest
import test_verification_scope as scope
from test_ai_hooks import approved_here, py
from test_project_setup import config
from test_studio import BRIEF, fixture_generator, wait_done
from test_workflow_dag import prepare
from test_workflow_runtime import runtime  # noqa: F401  (pytest fixture)
from test_workflow_session_execution import ISSUE, graph
from test_workflow_session_resume import Resuming

from agent_dev.adapters import ai_hooks, honeytoken_checks, honeytokens
from agent_dev.adapters.harness import parse_harness
from agent_dev.adapters.phase_catalog import SnapshotPhaseCatalog
from agent_dev.adapters.studio_generation import (
    OutboundRefused,
    StudioJobs,
    failure_message,
    outbound_guard,
)
from agent_dev.adapters.studio_store import StudioStore
from agent_dev.application.studio import Studio
from agent_dev.domain import honeytoken as ht
from agent_dev.domain.studio import StudioError

pytestmark = pytest.mark.honeytoken_trip  # these tests put decoy values in output on purpose


@pytest.fixture
def planted():
    honeytokens.ensure()
    return current()


def current():
    data = json.loads(honeytokens._paths().registry.read_text())
    row = next(row for row in data["generations"] if row["id"] == data["current"])
    return row["tokens"]["H1"][0]


@pytest.fixture
def trips(monkeypatch):
    """Every detection recorded, as (stream, place, generation); the real record is kept."""
    recorded, real = [], honeytokens.record_trip

    def record(stream, place, generation, *rest):
        recorded.append((stream, place, generation))
        return real(stream, place, generation, *rest)

    monkeypatch.setattr(honeytokens, "record_trip", record)
    return recorded


def escaped(token):
    """Every character escaped: a token spelled only from its second character on would still
    hold itself when its first character is a digit (``\\u0035`` ends in ``5``)."""
    return "".join(f"\\u{ord(character):04x}" for character in token)


def pending():
    return json.loads(honeytokens._paths().registry.read_text())["rotation_pending"]


# --- ⑥(h), D16: kept output is recorded and masked, the step goes on ---------------------------


def failing_gate(token):
    # Reversed in the command: the stored command is masked too, the gate must print the value.
    def gate(name, repo, marker):
        script = f"print({token[::-1]!r}[::-1]); raise SystemExit(1)"
        return {"name": name, "repository": repo, "command": [sys.executable, "-c", script]}

    return gate


def test_a_gate_printing_a_decoy_fails_as_before_and_the_detection_is_recorded(planted, trips, tmp_path, monkeypatch):
    monkeypatch.setattr(scope, "gate", failing_gate(planted))
    runtime, _marker = scope.prepared(tmp_path, None)  # noqa: F811
    assert runtime.execute("T", "run", runner=scope.SourceOnly())["state"] == "verifying"
    with runtime.safety.lease("task:T") as lease:
        result = SnapshotPhaseCatalog(runtime.store, runtime.root).verify_node("T", [], lease)
    assert result["passed"] is False and all(gate["exit_code"] == 1 for gate in result["gates"])
    assert all(planted not in gate["evidence"] and "****" in gate["evidence"] for gate in result["gates"])
    assert [trip[0] for trip in trips] == ["gate_output", "gate_output"]
    assert trips[0][1:] == ("H1", ht.CURRENT) and pending() is True


def test_final_verification_output_with_a_decoy_is_recorded_and_masked(planted, trips, tmp_path, monkeypatch):
    monkeypatch.setattr(scope, "gate", failing_gate(planted))
    runtime, _marker = scope.prepared(tmp_path, None)  # noqa: F811
    assert runtime.execute("T", "run", runner=scope.SourceOnly())["state"] == "verifying"
    assert not runtime.execute("T", "verify", verify=True)["passed"]
    rows = scope.gate_rows(runtime)
    assert all(planted not in text and "****" in text for _passed, _code, text in rows.values())
    assert [trip[0] for trip in trips] == ["gate_output", "gate_output"]


def test_a_failing_hook_printing_a_decoy_is_recorded_and_masked(planted, trips, tmp_path):
    bundle, config = approved_here(tmp_path, {"after_edit": [{"run": py(f"print({planted!r}); raise SystemExit(3)")}]})
    (row,) = ai_hooks.run("after_edit", bundle, tmp_path, tmp_path, {}, honeytokens.mask_values(), config_root=config)
    assert row["exit_code"] == 3 and planted not in row["output"] and "****" in row["output"]
    assert trips == [("hook_output", "H1", ht.CURRENT)]


def test_a_record_only_check_never_raises_and_does_nothing_when_off(planted, trips, monkeypatch):
    monkeypatch.setattr(honeytokens, "scanner", lambda: None)
    honeytoken_checks.note("out " + planted, "gate_output")
    assert trips == []

    class Broken:
        def spans(self, data):
            raise RuntimeError("broken")

    monkeypatch.setattr(honeytokens, "scanner", lambda: Broken())
    honeytoken_checks.note("out " + planted, "gate_output")
    assert trips == []


def test_a_retired_value_in_gate_output_is_recorded_without_booking_a_rotation(planted, trips):
    honeytokens.rotate()
    data = json.loads(honeytokens._paths().registry.read_text())
    data["rotation_pending"] = False
    honeytokens._paths().registry.write_text(json.dumps(data))
    honeytokens._cache.clear()
    honeytoken_checks.note("old " + planted, "gate_output")
    assert len(trips) == 1 and trips[0][0] == "gate_output" and trips[0][2] != ht.CURRENT
    assert pending() is False


# --- ⑥(g): control JSON spelled with escapes ------------------------------------------------


@pytest.mark.parametrize("where", ["value", "key"])
def test_a_decoy_spelled_with_escapes_in_control_json_stops_and_is_recorded_once(planted, trips, where):
    control = {"handoff_status": "pass", "summary": "see " + escaped(planted)}
    if where == "key":
        control = {"handoff_status": "pass", escaped(planted): "x"}
    output = "```json\n" + json.dumps(control).replace("\\\\u", "\\u") + "\n```"
    for _ in range(3):  # the same answer is parsed again (sections, declared changes, the session)
        with pytest.raises(ht.HoneytokenTripped) as raised:
            parse_harness(output)
        assert raised.value.stream == "decoded" and raised.value.kind == "honeytoken"
    assert trips == [("decoded", "H1", ht.CURRENT)]


@pytest.mark.parametrize("fenced", [True, False])
def test_a_control_key_itself_spelled_with_escapes_still_stops_on_a_decoy(planted, trips, fenced):
    body = '{"\\u0068andoff_status": "pass", "summary": "see ' + escaped(planted) + '"}'
    output = "```json\n" + body + "\n```" if fenced else "done.\n" + body
    with pytest.raises(ht.HoneytokenTripped):
        parse_harness(output)
    assert trips == [("decoded", "H1", ht.CURRENT)]


def test_an_escaped_decoy_outside_any_block_stops_too(planted, trips):
    output = 'note: "' + escaped(planted) + '"\n```json\n{"handoff_status": "pass"}\n```'
    with pytest.raises(ht.HoneytokenTripped):
        parse_harness(output)
    assert len(trips) == 1


def test_control_json_without_a_decoy_parses_as_before(planted, trips):
    assert parse_harness('```json\n{"handoff_status": "pass", "summary": "caf\\u00e9"}\n```')["summary"] == "café"
    assert trips == []


def test_a_decoy_in_a_control_answer_blocks_the_task_without_asking_for_a_repair(planted, trips, runtime):  # noqa: F811
    prepare(runtime, graph())
    runner = Resuming(issue={"qa": dict(ISSUE, root_cause="read " + planted)})
    execute = runner.execute

    def spelled(request):
        result = execute(request)
        return replace(result, output=result.output.replace(planted, escaped(planted)))

    runner.execute = spelled
    runtime.execute("DAG", "run", runner=runner)
    kinds = [row["kind"] for row in runtime.store.db.rows("SELECT kind FROM events WHERE aggregate_id='DAG'")]
    blocked = [
        json.loads(row["payload_json"])
        for row in runtime.store.db.rows("SELECT payload_json FROM events WHERE kind='ExecutionBlocked'")
    ]
    assert any(item.get("kind") == "honeytoken" for item in blocked)
    assert "ControlRepairRequested" not in kinds
    assert [trip[0] for trip in trips] == ["decoded"]
    assert runtime.store.void_version("DAG") > 0


# --- ⑥(b'), D20: Studio input -----------------------------------------------------------------


def studio(tmp_path, screen=honeytoken_checks.studio_input):
    return Studio(StudioStore(tmp_path), files("agent_dev.ui").joinpath("assets"), screen=screen)


@pytest.mark.parametrize("field", ["title", "brief"])
def test_a_brief_or_title_with_a_decoy_is_never_saved(planted, trips, tmp_path, field):
    service = studio(tmp_path)
    values = {"title": "메모", "brief": BRIEF, field: "읽은 값 " + planted}
    with pytest.raises(StudioError) as raised:
        service.create(values["title"], values["brief"])
    assert raised.value.status == 409 and str(raised.value) == ht.STUDIO_SAVE
    item = service.create("메모", BRIEF)
    with pytest.raises(StudioError):
        service.save_brief(item["project"]["id"], item["project"]["version"], values["brief"], values["title"])
    assert service.store.detail(item["project"]["id"])["project"]["brief"] == BRIEF
    assert [trip[0] for trip in trips] == ["studio_input", "studio_input"]


def test_a_brief_saved_before_is_refused_before_anything_is_sent(planted, trips, tmp_path):
    service, calls = studio(tmp_path, screen=None), []

    def generator(kind, data, *rest):
        calls.append(kind)
        return fixture_generator(kind, data)

    item = service.create("메모", BRIEF + "\n" + planted)  # stored before the check existed
    jobs = StudioJobs(service, generator)
    try:
        with pytest.raises(StudioError) as raised:
            jobs.start(item["project"]["id"], item["project"]["version"], "specs")
    finally:
        jobs.close()
    assert raised.value.status == 409 and str(raised.value) == ht.STUDIO_INPUT
    assert calls == [] and [trip[0] for trip in trips] == ["studio_input"]


def test_the_outbound_check_refuses_a_decoy_even_without_a_project(planted, trips):
    with pytest.raises(OutboundRefused) as raised:
        outbound_guard(None, {"brief": "x " + planted})
    assert str(raised.value) == ht.STUDIO_INPUT
    clean = {"brief": BRIEF}
    assert outbound_guard(None, clean) is clean and len(trips) == 1


def test_a_current_value_after_a_retired_one_books_the_rotation(planted, trips):
    honeytokens.rotate()
    honeytokens._cache.clear()
    honeytoken_checks.note("old " + planted + " new " + current(), "hook_output")
    assert trips == [("hook_output", "H1", ht.CURRENT)]


def test_a_spec_saved_or_generated_with_a_decoy_is_never_stored(planted, trips, tmp_path):
    service = studio(tmp_path)
    item = service.create("메모", BRIEF)
    pid = item["project"]["id"]

    def generator(kind, data, *rest):
        result = fixture_generator(kind, data)
        if kind in {"specs", "spec_requirements"}:
            result["requirements"][0]["description"] = "read " + planted  # decoded from the answer
        return result

    jobs = StudioJobs(service, generator)
    try:
        jobs.start(pid, item["project"]["version"], "specs")
        done = wait_done(service, pid)
    finally:
        jobs.close()
    # The decoded answer stops the step like any detection, before it is used or stored
    assert done["jobs"][0]["state"] != "done" and done["jobs"][0]["message"].startswith("AI 도구 출력에")
    assert service.store.detail(pid)["spec"] is None
    assert [trip[0] for trip in trips] == ["decoded"]


def test_a_hand_edited_spec_or_a_comment_with_a_decoy_is_refused(planted, trips, tmp_path):
    service = studio(tmp_path)
    item = service.create("메모", BRIEF)
    pid = item["project"]["id"]
    jobs = StudioJobs(service, fixture_generator)
    try:
        jobs.start(pid, item["project"]["version"], "specs")
        item = wait_done(service, pid)
    finally:
        jobs.close()
    payload = json.loads(json.dumps(item["spec"]["payload"]))
    payload["requirements"][0]["description"] = "read " + planted
    with pytest.raises(StudioError) as raised:
        service.save_specs(pid, item["project"]["version"], payload)
    assert raised.value.status == 409 and str(raised.value) == ht.STUDIO_SAVE
    with pytest.raises(StudioError):
        service.process_finding(pid, item["project"]["version"], "F", "accepted", "read " + planted)
    assert [trip[0] for trip in trips] == ["studio_input", "studio_input"]


@pytest.mark.parametrize(
    "call",
    [
        lambda service, pid, version, text: service.add_comment(pid, version, 1, "S", "E", text),
        lambda service, pid, version, text: service.process_comments(pid, version, 1, ["C"], "resolved", text),
        lambda service, pid, version, text: service.approve_screen(pid, version, 1, "S", text),
        lambda service, pid, version, text: service.process_finding(pid, version, "F", "rebutted", text),
    ],
)
def test_comments_and_memos_with_a_decoy_are_refused_before_anything_is_read(planted, trips, tmp_path, call):
    service = studio(tmp_path)
    item = service.create("메모", BRIEF)
    with pytest.raises(StudioError) as raised:
        call(service, item["project"]["id"], item["project"]["version"], "read " + planted)
    assert raised.value.status == 409 and str(raised.value) == ht.STUDIO_SAVE
    assert [trip[0] for trip in trips] == ["studio_input"]


def test_a_refusal_to_store_keeps_its_own_message():
    assert failure_message(StudioError(ht.STUDIO_SAVE, 409), shared_ai=True) == ht.STUDIO_SAVE
    assert failure_message(StudioError("다른 오류"), shared_ai=True) != "다른 오류"


def test_a_review_answer_with_a_decoy_stops_before_any_finding_is_stored(planted, trips, tmp_path):
    from agent_dev.adapters.project_setup import ProjectSetup

    def generator(kind, data, *rest):
        result = fixture_generator(kind, data)
        if kind == "review":
            result = dict(result, note="read " + planted)  # decoded from an escaped answer
        return result

    settings = config(tmp_path)
    settings["ai"]["runners"]["codex_cli"]["enabled"] = True
    settings["ai"]["provider"] = "codex_cli"
    ProjectSetup(tmp_path).save(settings)
    service = Studio(StudioStore(tmp_path), files("agent_dev.ui").joinpath("assets"))
    jobs = StudioJobs(service, generator, config_root=tmp_path)
    try:
        item = service.create("메모", BRIEF)
        pid = item["project"]["id"]
        jobs.start(pid, item["project"]["version"], "specs")
        item = wait_done(service, pid)
        for question in item["spec"]["payload"]["questions"]:
            question["answer"] = "답변"
        item = service.save_specs(pid, item["project"]["version"], item["spec"]["payload"])
        jobs.start_review(pid, item["project"]["version"], ["design"])
        item = wait_done(service, pid)
    finally:
        jobs.close()
    assert item["jobs"][0]["state"] != "done" and item["jobs"][0]["message"].startswith("AI 도구 출력에")
    assert planted not in json.dumps(service.store.detail(pid), ensure_ascii=False)
    assert [trip[0] for trip in trips] == ["decoded"]


# --- review round 3 (two reviewers while Codex was out of quota) ------------------------------


class Poisoned(Resuming):
    """The first verify session: qa reports an issue, the reviewer section after it carries an
    escaped decoy (that section is dropped by the reentry, so only the early parses see it)."""

    def __init__(self, token, issue):
        super().__init__(issue)
        self.token, self.done = token, False

    def execute(self, request):
        result = super().execute(request)
        if request.node_ids and "reviewer" in request.node_ids and not self.done:
            self.done = True
            output = result.output.replace(
                '{"handoff_status": "pass"}', '{"handoff_status": "pass", "summary": "' + escaped(self.token) + '"}'
            )
            return replace(result, output=output)
        return result


def test_a_decoy_in_a_session_section_that_is_dropped_still_blocks(planted, trips, runtime):  # noqa: F811
    prepare(runtime, graph())
    runtime.execute("DAG", "run", runner=Poisoned(planted, issue={"qa": ISSUE}))
    blocked = [
        json.loads(row["payload_json"])
        for row in runtime.store.db.rows("SELECT payload_json FROM events WHERE kind='ExecutionBlocked'")
    ]
    assert any(item.get("kind") == "honeytoken" for item in blocked)
    assert [trip[0] for trip in trips] == ["decoded"] and runtime.store.void_version("DAG") > 0


@pytest.mark.parametrize("levels", [1, 2, 3])
def test_a_decoy_escaped_again_and_again_is_found(planted, trips, levels):
    text = planted
    for _ in range(levels):
        text = json.dumps(text)[1:-1].replace(planted[0], f"\\u{ord(planted[0]):04x}", 1) if text == planted else json.dumps(text)[1:-1]
    honeytoken_checks.note("gate said " + text, "gate_output")
    with pytest.raises(ht.HoneytokenTripped):
        honeytoken_checks.answer({"requirements": [{"description": text}]})
    assert honeytoken_checks.studio_input({"brief": text}) is True
    assert [trip[0] for trip in trips] == ["gate_output", "decoded", "studio_input"]


def test_an_answer_over_the_size_limit_is_checked_first(planted, trips):
    output = "x" * 2_000_001 + escaped(planted)
    with pytest.raises(ht.HoneytokenTripped):
        parse_harness(output)
    assert len(trips) == 1


def test_wording_pairs_with_a_decoy_are_refused_before_anything_is_planned(planted, trips, tmp_path):
    service = studio(tmp_path)
    item = service.create("메모", BRIEF)
    items = [{"old": "메모", "new": "노트"}, {"old": "없는 문구", "new": "x" + planted}]
    for call in (
        lambda: service.wording_preview(item["project"]["id"], item["project"]["version"], items),
        lambda: service.wording_apply(item["project"]["id"], item["project"]["version"], items, "d", True),
    ):
        with pytest.raises(StudioError) as raised:
            call()
        assert str(raised.value) == ht.STUDIO_SAVE
    assert [trip[0] for trip in trips] == ["studio_input", "studio_input"]


def test_the_quick_decoding_matches_the_mapped_one():
    from agent_dev.domain.content import _unescaped, unescaped

    for text in ['a\\u0041b', '\\\\u0041', '\\n\\t\\"\\/x', 'no escape', '\\q stays', '"\\u00e9"', '\\']:
        assert unescaped(text) == _unescaped(text)[0], text
