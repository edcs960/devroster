"""Decoy detections beyond the CLI process (T-143 plan S4, S6(c), S8 resume): the workflow adapter,
the runner registry, conversations that may not be resumed, the API runner and Studio."""

import json
from dataclasses import replace
from importlib.resources import files
from types import SimpleNamespace

import pytest
from test_multi_ai import api_config, api_server, response  # noqa: F401  (pytest fixture)
from test_project_setup import config
from test_studio import BRIEF, fixture_generator, wait_done
from test_workflow_session_resume import Resuming, adapter_request

pytest_plugins = ["test_workflow_runtime"]

from test_workflow_dag import prepare
from test_workflow_session_execution import ISSUE, graph

from agent_dev.adapters import cli_sandbox, honeytokens
from agent_dev.adapters.api_runner import ApiRunnerAdapter, _decoys_masked
from agent_dev.adapters.cli_runner import CliRunnerAdapter
from agent_dev.adapters.project_setup import ProjectSetup
from agent_dev.adapters.runner_registry import CapabilityRunnerRegistry, RunnerCandidate
from agent_dev.adapters.studio_generation import StudioJobs, failure_message
from agent_dev.adapters.studio_store import StudioStore
from agent_dev.application.studio import Studio
from agent_dev.domain import honeytoken as ht
from agent_dev.domain.contracts import (
    PhaseRequest,
    PhaseResult,
    TaskRecord,
    TaskStatus,
    ToolConnection,
)
from agent_dev.runners.claude_cli import ClaudeResumeUnavailableError

pytestmark = pytest.mark.honeytoken_trip  # these tests make values match on purpose


def current():
    honeytokens.ensure()
    data = json.loads(honeytokens._paths().registry.read_text())
    row = next(row for row in data["generations"] if row["id"] == data["current"])
    return row["tokens"]["H1"][0]


def trip(stream="stdout"):
    token = current()
    hit = ht.Scanner(honeytokens.R.decoys(json.loads(honeytokens._paths().registry.read_text()))).check(token)
    return ht.HoneytokenTripped(hit, stream=stream, tool="Gemini CLI")


# --- S8: conversations a detection voids ---------------------------------------------------


def test_void_version_counts_every_decoy_record(runtime):
    prepare(runtime, graph())
    store = runtime.store
    base = store.void_version("DAG")
    store.event("DAG", "ExecutionBlocked", {"code": "POLICY_VIOLATION", "reason": "x", "kind": "other"})
    store.event("DAG", "ResumeSessionIgnored", {"reason": "invalid_format"})
    assert store.void_version("DAG") == base
    for kind, payload in (
        ("HoneytokenTripped", {"place": "H1"}),
        ("ExecutionBlocked", {"code": "POLICY_VIOLATION", "reason": "x", "kind": "honeytoken"}),
        ("ResumeSessionIgnored", {"reason": "honeytoken"}),
        ("SkillsDropped", {}),
    ):
        before = store.void_version("DAG")
        store.event("DAG", kind, payload)
        assert store.void_version("DAG") > before, kind


def test_a_detection_stops_older_conversations_from_being_resumed(runtime):
    prepare(runtime, graph())
    runner = Resuming(issue={"qa": ISSUE})
    execute = runner.execute

    def tripping(request):
        if request.phase_id.startswith("qa") or "qa" in getattr(request, "node_ids", ()):
            runtime.store.event("DAG", "HoneytokenTripped", {"place": "H1", "stream": "stdout"})
        return execute(request)

    runner.execute = tripping
    assert runtime.execute("DAG", "run", runner=runner)["state"] == "verifying"
    assert runner.tokens == ["", "", "", "", ""]  # without the event the fix resumes "fake:2"


@pytest.mark.parametrize("enabled", [True, False])
def test_the_adapter_never_resumes_a_voided_conversation(runtime, tmp_path, monkeypatch, enabled):
    current()
    honeytokens.record_trip("stdout", "H1", ht.RETIRED, ("abc",))
    monkeypatch.setattr(honeytokens, "DEFAULT_ENABLED", enabled)  # checked on or off
    adapter = CliRunnerAdapter("claude_cli", {"process_env": {"PATH": "/bin"}}, tmp_path)
    seen = []

    def run(*args):
        seen.append(adapter.runner.resume_session_id)
        adapter.runner.last_session_id = "next"
        return '```json\n{"handoff_status":"pass"}\n```'

    monkeypatch.setattr(adapter.runner, "run", run)
    voided = adapter_request(runtime, "claude_cli:abc")
    adapter.execute(voided)
    assert seen == [""] and adapter.resume_voided is True
    adapter.execute(replace(voided, resume_session="claude_cli:other"))
    assert seen[-1] == "other" and adapter.resume_voided is False


# --- S4: the workflow adapter keeps the detection whole ------------------------------------


@pytest.mark.parametrize("provider, restart", [("claude_cli", False), ("gemini_cli", False), ("claude_cli", True)])
def test_a_detection_wins_over_the_isolation_after_check(runtime, tmp_path, monkeypatch, provider, restart):
    adapter = CliRunnerAdapter(provider, {"process_env": {"PATH": "/bin"}}, tmp_path)
    tripped = trip()
    removed = []

    def refused(runner):
        removed.append(True)  # the link is removed before the refusal
        raise cli_sandbox.CliSandboxRefused("login file turned into a link")

    monkeypatch.setattr(cli_sandbox, "decide", lambda *a, **k: cli_sandbox.Decision("isolated", "note"))
    monkeypatch.setattr(cli_sandbox, "wrapper", lambda *a, **k: None)
    monkeypatch.setattr(cli_sandbox, "check_after", refused)

    calls = []

    def run(*args):
        adapter.runner.call_started = True
        calls.append(getattr(adapter.runner, "resume_session_id", ""))
        if restart and len(calls) == 1:  # the conversation is gone: the second call detects
            raise ClaudeResumeUnavailableError("gone")
        raise tripped

    monkeypatch.setattr(adapter.runner, "run", run)
    with pytest.raises(ht.HoneytokenTripped) as caught:
        adapter.execute(adapter_request(runtime, "claude_cli:abc" if restart else ""))
    assert len(calls) == (2 if restart else 1)
    assert caught.value is tripped and str(caught.value) == str(tripped)  # never said again as Gemini's
    assert caught.value.kind == "honeytoken" and removed == [True]


def registry_with(runner):
    events = []
    connection = ToolConnection("r", "P", frozenset({"text.generate", "code.read"}), True, True, True)
    safety = SimpleNamespace(available=lambda _id: True, repository=SimpleNamespace(event=lambda *a: events.append(a)))
    return CapabilityRunnerRegistry([RunnerCandidate(connection, runner)], safety), events


def request():
    task = TaskRecord("T", "P", TaskStatus.RUNNING, 1, {"id": "T"}, None, None)
    return PhaseRequest(task, "developer", "A1", "d", 1, frozenset({"text.generate"}), "{}")


def test_the_registry_records_the_detection_without_the_value(tmp_path):
    tripped = trip()
    calls = []

    class Tripping:
        provider = "claude_cli"

        def execute(self, request):
            calls.append(request)
            raise tripped

    registry, events = registry_with(Tripping())
    with pytest.raises(ht.HoneytokenTripped):
        registry.execute(request())
    assert len(calls) == 1  # never retried, never another tool
    (row,) = [event for event in events if event[1] == "HoneytokenTripped"]
    assert set(row[2]) == {"provider", "node", "purpose", "place", "form", "partial", "stream", "generation"}
    assert ht.Scanner(honeytokens.R.decoys(json.loads(honeytokens._paths().registry.read_text()))).check(json.dumps(events)) is None


def test_a_value_masked_in_what_was_sent_is_a_task_event():
    hit = trip().hit

    class Sending:
        provider = "claude_cli"

        def execute(self, request):
            ht.seen(hit, "outbound")  # masked and sent: the call goes on
            ht.seen(hit, "outbound")  # a smaller retry masks it again: one event
            return PhaseResult("ok", "claude_cli", {}, {})

    registry, events = registry_with(Sending())
    registry.execute(request())
    rows = [event[2] for event in events if event[1] == "HoneytokenTripped"]
    assert rows == [{"provider": "r", "node": "developer", "purpose": "phase", **hit.fields(), "stream": "outbound"}]
    ht.seen(hit, "outbound")  # outside a call: nothing is kept for the next one
    with ht.collected() as bucket:
        assert bucket == []


def test_a_voided_resume_is_recorded_once():
    class Voided:
        provider = "claude_cli"
        resume_voided = True

        def execute(self, request):
            return PhaseResult("ok", "claude_cli", {}, {})

    runner = Voided()
    registry, events = registry_with(runner)
    registry.execute(request())
    assert [event[1:] for event in events if event[1] == "ResumeSessionIgnored"] == [
        ("ResumeSessionIgnored", {"provider": "r", "node": "developer", "purpose": "phase", "reason": "honeytoken"})
    ]
    assert runner.resume_voided is False


def test_an_optional_cross_check_does_not_swallow_a_detection():
    tripped = trip()

    class Reviewer:
        provider = "openai_api"

        def execute(self, request):
            raise tripped

    registry, _ = registry_with(Reviewer())
    with pytest.raises(ht.HoneytokenTripped):
        registry.cross_check(request(), PhaseResult("out", "claude_cli", {}, {}))


# --- S6(c): the API runner -----------------------------------------------------------------


def test_the_api_runner_sends_decoys_masked_and_checks_the_answer(api_server):  # noqa: F811
    token = current()
    adapter = ApiRunnerAdapter("compatible_api", api_config("compatible_api", api_server.url))
    adapter.generate("prompt " + token, {"id": "T"}, "dev")
    sent = json.dumps(api_server.calls[-1][2])
    assert token not in sent and ht.MASK in sent
    assert json.loads(honeytokens._paths().registry.read_text())["rotation_pending"] is True
    api_server.payload = response("compatible_api", "answer " + token)
    with pytest.raises(ht.HoneytokenTripped) as caught:
        adapter.generate("clean prompt", {"id": "T"}, "dev")
    assert caught.value.stream == "answer"


@pytest.mark.parametrize("provider", ["compatible_api", "openai_api", "anthropic_api", "gemini_api"])
def test_a_cut_api_answer_with_a_decoy_value_still_stops(api_server, provider):  # noqa: F811
    token = current()
    payload = response(provider, "answer " + token)
    cut = {"compatible_api": ("choices", 0, "finish_reason", "length"), "openai_api": ("status", None, None, "incomplete"),
           "anthropic_api": ("stop_reason", None, None, "max_tokens"), "gemini_api": ("candidates", 0, "finishReason", "MAX_TOKENS")}[provider]
    if cut[1] is None:
        payload[cut[0]] = cut[3]
    else:
        payload[cut[0]][cut[1]][cut[2]] = cut[3]
    api_server.payload = payload
    adapter = ApiRunnerAdapter(provider, api_config(provider, api_server.url))
    with ht.collected(), pytest.raises(ht.HoneytokenTripped) as caught:
        adapter.generate("clean prompt", {"id": "T"}, "dev")
    assert caught.value.stream == "answer"  # never "the answer was cut"


def test_a_current_value_after_a_retired_one_sent_to_an_api_books_the_rotation(api_server):  # noqa: F811
    old = current()
    honeytokens.rotate()
    new = current()
    assert json.loads(honeytokens._paths().registry.read_text())["rotation_pending"] is False
    adapter = ApiRunnerAdapter("compatible_api", api_config("compatible_api", api_server.url))
    with ht.collected() as seen:
        adapter.generate("prompt " + old + " then " + new, {"id": "T"}, "dev")
    sent = json.dumps(api_server.calls[-1][2])
    assert old not in sent and new not in sent
    assert json.loads(honeytokens._paths().registry.read_text())["rotation_pending"] is True
    assert [row["generation"] for row in seen] == [ht.CURRENT] and seen[0]["stream"] == "outbound"


def test_a_retired_value_in_the_prompt_and_a_current_one_in_the_image_note_book_the_rotation():
    old = current()
    honeytokens.rotate()
    new = current()
    images = {"note": "designs " + new, "items": [], "fewer": lambda: None}
    with ht.collected() as seen:
        _decoys_masked(honeytokens.scanner(), "prompt " + old, images, None)
    assert [row["generation"] for row in seen] == [ht.CURRENT]
    assert json.loads(honeytokens._paths().registry.read_text())["rotation_pending"] is True


def test_the_api_image_note_is_masked_in_every_retry():
    token = current()
    scanner = honeytokens.scanner()
    def build(note):
        return {"note": note + " " + token, "items": [], "fewer": lambda: build("fewer")}

    _, masked = _decoys_masked(scanner, "p", build("designs"), None)
    assert token not in masked["note"] and token not in masked["fewer"]()["note"]
    assert token not in masked["fewer"]()["fewer"]()["note"]


# --- S4: Studio ----------------------------------------------------------------------------


def test_studio_shows_the_detection_message_itself():
    tripped = trip()
    assert failure_message(tripped, shared_ai=True) == str(tripped)


def test_a_detection_in_a_studio_review_stops_the_round_at_once(tmp_path):
    tripped, reviews = trip(), []

    def generator(kind, data, provider, model, workspace, grant):
        if kind != "review":
            return fixture_generator(kind, data)
        reviews.append(provider)
        raise tripped

    settings = config(tmp_path)
    for provider in ("codex_cli", "claude_cli", "gemini_cli"):
        settings["ai"]["runners"][provider]["enabled"] = True
    settings["ai"]["provider"] = "codex_cli"
    ProjectSetup(tmp_path).save(settings)
    studio = Studio(StudioStore(tmp_path), files("agent_dev.ui").joinpath("assets"))
    jobs = StudioJobs(studio, generator, config_root=tmp_path)
    try:
        item = studio.create("메모", BRIEF)
        pid = item["project"]["id"]
        jobs.start(pid, item["project"]["version"], "specs")
        item = wait_done(studio, pid)
        for question in item["spec"]["payload"]["questions"]:
            question["answer"] = "답변"
        item = studio.save_specs(pid, item["project"]["version"], item["spec"]["payload"])
        jobs.start_review(pid, item["project"]["version"], ["design", "comprehension"])
        item = wait_done(studio, pid)
    finally:
        jobs.close()
    assert len(reviews) == 1  # no other reviewer is called once a decoy value was seen
    assert item["jobs"][0]["state"] != "done" and item["jobs"][0]["message"] == str(tripped)
