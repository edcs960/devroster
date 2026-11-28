"""T-26 (D-16 A): one usage record per real AI call, where the call ends — success or failure."""

import json
import subprocess
import sys
from types import SimpleNamespace

import pytest
from test_approval_prices import project  # noqa: F401  (pytest fixture)
from test_multi_ai import api_config, api_server  # noqa: F401  (pytest fixture)

from agent_dev.adapters.ai_calls import call_record, deliver
from agent_dev.adapters.api_runner import ApiRunnerAdapter
from agent_dev.adapters.cli_runner import CliRunnerAdapter
from agent_dev.domain.errors import DomainError

TRUNCATED = {
    "anthropic_api": {"model": "claude-x", "stop_reason": "max_tokens", "content": [{"type": "text", "text": "par"}],
                      "usage": {"input_tokens": 10, "output_tokens": 50, "cache_read_input_tokens": 3,
                                "cache_creation_input_tokens": 4}},
    "openai_api": {"model": "gpt-x", "status": "incomplete", "output": [],
                   "usage": {"input_tokens": 20, "output_tokens": 60, "input_tokens_details": {"cached_tokens": 5}}},
    "gemini_api": {"modelVersion": "gemini-x", "candidates": [{"finishReason": "MAX_TOKENS", "content": {"parts": []}}],
                   "usageMetadata": {"promptTokenCount": 30, "candidatesTokenCount": 70, "cachedContentTokenCount": 10}},
    "compatible_api": {"model": "m", "choices": [{"finish_reason": "length", "message": {"content": "x"}}],
                       "usage": {"prompt_tokens": 40, "completion_tokens": 80}},
}  # fmt: skip
EXPECTED = {
    "anthropic_api": {"input_tokens": 14, "output_tokens": 50, "cached_input_tokens": 3},
    "openai_api": {"input_tokens": 20, "output_tokens": 60, "cached_input_tokens": 5},
    "gemini_api": {"input_tokens": 30, "output_tokens": 70, "cached_input_tokens": 10},
    "compatible_api": {"input_tokens": 40, "output_tokens": 80},
}


def test_a_record_has_its_own_id_and_never_invents_counters():
    first = call_record("codex_cli", "m", {"input_tokens": 3, "bogus": "x"}, {}, failed=True, purpose="nope", seconds=-1)
    second = call_record("codex_cli", "m", {}, {}, failed=False)
    assert first["call_id"] != second["call_id"]
    assert first["usage"] == {"input_tokens": 3} and first["purpose"] == "phase" and "runner_seconds" not in first
    assert second["usage"] == {} and "usage_detail" not in second

    def broken(record):
        raise RuntimeError("db down")

    deliver(broken, first)  # logged, never raised: the paid call must not be retried for this
    deliver(None, first)


@pytest.mark.parametrize("provider", sorted(TRUNCATED))
def test_a_rejected_api_answer_is_recorded_with_its_usage(api_server, provider):  # noqa: F811
    api_server.payload = TRUNCATED[provider]
    adapter = ApiRunnerAdapter(provider, api_config(provider, api_server.url))
    records = []
    adapter.usage_sink = records.append
    with pytest.raises(DomainError):
        adapter.generate("hello", {"title": "t"}, "planner")
    (record,) = records
    assert record["failed"] is True and record["provider"] == provider
    assert record["usage"] == EXPECTED[provider]
    assert record["usage_detail"]["calls"][0]["parts"][0]["model"] in {"claude-x", "gpt-x", "gemini-x", "m"}


def test_http_errors_count_as_calls_without_usage_and_pre_checks_do_not(api_server):  # noqa: F811
    api_server.status = 500
    adapter = ApiRunnerAdapter("compatible_api", api_config("compatible_api", api_server.url))
    records = []
    adapter.usage_sink = records.append
    with pytest.raises(DomainError):
        adapter.generate("hello", {"title": "t"}, "planner")
    assert [(r["failed"], r["usage"]) for r in records] == [(True, {})]
    missing_key = ApiRunnerAdapter("compatible_api", dict(api_config("compatible_api", api_server.url), process_env={}))
    missing_key.usage_sink = records.append
    with pytest.raises(DomainError):
        missing_key.generate("hello", {"title": "t"}, "planner")
    assert len(records) == 1  # the request never went out


def test_a_successful_api_call_is_recorded_once(api_server):  # noqa: F811
    adapter = ApiRunnerAdapter("compatible_api", api_config("compatible_api", api_server.url))
    records = []
    adapter.usage_sink = records.append
    adapter.execute(SimpleNamespace(capabilities=frozenset({"text.generate"}), context="hi",
                                    task=SimpleNamespace(definition={"title": "t"}), phase_id="planner",
                                    timeout_seconds=30, attempt_id="A1", purpose="repair"))  # fmt: skip
    (record,) = records
    assert (record["failed"], record["attempt_id"], record["purpose"], record["phase_id"]) == (False, "A1", "repair", "planner")
    assert record["usage"] == {"input_tokens": 3, "output_tokens": 5}


class FakeRunner:
    def __init__(self, *outcomes):
        self.outcomes = list(outcomes)
        self.last_selection = {"model": "fixture-model"}
        self.last_usage, self.last_usage_detail, self.call_started = {}, {}, False

    def run(self, task, agent, step, prompt):
        started, usage, error = self.outcomes.pop(0)
        self.call_started = started
        self.last_usage = usage
        if error:
            raise error
        return "output"


def adapter_with(runner):
    adapter = CliRunnerAdapter.__new__(CliRunnerAdapter)
    adapter.provider, adapter.runner = "claude_cli", runner
    records = []
    adapter.usage_sink = records.append
    return adapter, records


def test_the_cli_adapter_records_every_started_call():
    request = SimpleNamespace(attempt_id="A1", phase_id="developer", purpose="phase")
    adapter, records = adapter_with(FakeRunner((True, {"input_tokens": 5}, None),
                                               (True, {"input_tokens": 7}, RuntimeError("exit 1")),
                                               (False, {}, RuntimeError("not logged in"))))  # fmt: skip
    assert adapter._call(None, None, None, "p", request) == "output"
    with pytest.raises(RuntimeError):
        adapter._call(None, None, None, "p", request)
    with pytest.raises(RuntimeError):
        adapter._call(None, None, None, "p", request)  # never started: nothing recorded
    assert [(r["failed"], r["usage"]) for r in records] == [(False, {"input_tokens": 5}), (True, {"input_tokens": 7})]
    assert all(r["attempt_id"] == "A1" and r["model"] == "fixture-model" for r in records)


def test_cli_runners_keep_what_a_failed_run_reported():
    from agent_dev.runners.claude_cli import ClaudeCliRunner
    from agent_dev.runners.codex_cli import CodexCliRunner
    from agent_dev.runners.gemini_cli import GeminiCliRunner

    claude = ClaudeCliRunner.__new__(ClaudeCliRunner)
    claude.collect_usage, claude.last_selection, claude.resume_session_id = True, {"model": "opus"}, ""
    claude.last_usage, claude.last_usage_detail = {}, {}
    claude._keep_usage(json.dumps({"type": "result", "is_error": True, "usage": {"input_tokens": 9, "output_tokens": 2}}))
    assert claude.last_usage == {"input_tokens": 9, "output_tokens": 2}
    claude._keep_usage("not json at all")  # nothing readable: earlier value kept, nothing invented
    codex = CodexCliRunner.__new__(CodexCliRunner)
    codex.collect_usage, codex.last_selection = True, {"model": "gpt"}
    codex._keep_usage(json.dumps({"type": "turn.completed", "usage": {"input_tokens": 4, "output_tokens": 1}}))
    assert codex.last_usage == {"input_tokens": 4, "output_tokens": 1}
    gemini = GeminiCliRunner.__new__(GeminiCliRunner)
    gemini.last_usage_detail = {}
    gemini._keep_usage(json.dumps({"error": "x", "stats": {"models": {"g": {"tokens": {"prompt": 5, "candidates": 1, "cached": 0}}}}}))
    assert gemini.last_usage_detail["calls"][0]["parts"][0]["model"] == "g"


def test_a_streaming_timeout_keeps_the_output_that_arrived(tmp_path):
    from agent_dev.runners.process import run_cli

    partial = []
    with pytest.raises(subprocess.TimeoutExpired) as timed_out:
        run_cli(
            [sys.executable, "-c", "import sys,time; print('{\"usage\": 1}'); sys.stdout.flush(); time.sleep(30)"],
            env=None, cwd=tmp_path, input_text=None, timeout=2, on_line=lambda *a: None,
            on_partial=partial.append, grace=0.5,
        )  # fmt: skip
    assert '{"usage": 1}' in timed_out.value.output and '{"usage": 1}' in partial[0]


def test_cross_checks_are_marked_as_such():
    from agent_dev.adapters.runner_registry import CapabilityRunnerRegistry, RunnerCandidate
    from agent_dev.domain.contracts import (
        PhaseRequest,
        PhaseResult,
        TaskRecord,
        TaskStatus,
        ToolConnection,
    )

    seen = []

    class Reviewer:
        provider = "openai_api"

        def execute(self, request):
            seen.append(request.purpose)
            return PhaseResult("CROSS_CHECK_RESULT: PASS", "openai_api", {}, {})

    connection = ToolConnection("r", "P", frozenset({"text.generate"}), True, True, True)
    safety = SimpleNamespace(available=lambda _id: True)
    registry = CapabilityRunnerRegistry([RunnerCandidate(connection, Reviewer())], safety)
    task = TaskRecord("T", "P", TaskStatus.RUNNING, 1, {"id": "T"}, None, None)
    request = PhaseRequest(task, "developer", "A1", "d", 1, frozenset({"code.write"}), "{}")
    registry.cross_check(request, PhaseResult("out", "claude_cli", {}, {}))
    assert seen == ["cross_check"]


def test_studio_reports_a_failed_api_generation_once(api_server):  # noqa: F811
    from agent_dev.adapters.studio_generation import cli_generate

    api_server.payload = TRUNCATED["compatible_api"]
    reports = []

    def sink(provider, model, usage, *, detail=None, failed=False):
        reports.append((provider, model, usage, failed))

    grant = {"runner_config": api_config("compatible_api", api_server.url), "usage_sink": sink, "holder": "J"}
    with pytest.raises(DomainError):
        cli_generate("specs", {"title": "t", "brief": "b"}, "compatible_api", "fixture-model", None, grant)
    assert reports == [("compatible_api", "m", {"input_tokens": 40, "output_tokens": 80}, True)]
    api_server.payload = {"choices": [{"finish_reason": "stop", "message": {"content": "not json"}}],
                          "usage": {"prompt_tokens": 1, "completion_tokens": 1}}  # fmt: skip
    reports.clear()
    with pytest.raises(Exception):  # noqa: B017 -- the answer is not the planning JSON
        cli_generate("specs", {"title": "t", "brief": "b"}, "compatible_api", "fixture-model", None, grant)
    assert len(reports) == 1 and reports[0][3] is False  # the call itself worked: reported once, not failed


def test_the_workflow_runtime_records_calls_as_task_events(project):  # noqa: F811
    from test_approval_prices import approve_plan

    from agent_dev.adapters.workflow_runtime import WorkflowRuntime

    approve_plan(project, lambda profile: None)
    runtime = WorkflowRuntime(project)
    registry = runtime.runners("T")
    assert registry.records_calls is True and registry.candidates
    sink = registry.candidates[0].runner.usage_sink
    sink(call_record("codex_cli", "gpt-x", {"input_tokens": 1}, {}, failed=True, attempt_id="A9", phase_id="developer"))
    rows = runtime.store.db.rows("SELECT payload_json FROM events WHERE aggregate_id='T' AND kind='AICallUsage'")
    (payload,) = [json.loads(r["payload_json"]) for r in rows]
    assert payload["attempt_id"] == "A9" and payload["failed"] is True and payload["usage"] == {"input_tokens": 1}


def test_concurrent_calls_on_one_api_adapter_keep_their_own_records(api_server):  # noqa: F811
    import threading
    import time

    adapter = ApiRunnerAdapter("compatible_api", api_config("compatible_api", api_server.url))
    records = []
    adapter.usage_sink = records.append
    api_server.hold = True
    errors = []

    def slow():
        try:
            adapter.generate("a", {"title": "t"}, "developer", 1, purpose="phase", attempt_id="A1")
        except DomainError as error:
            errors.append(error)

    thread = threading.Thread(target=slow)
    thread.start()
    assert api_server.started.wait(5)
    api_server.hold = False
    adapter.generate("b", {"title": "t"}, "developer", 30, purpose="cross_check", attempt_id="A2")
    thread.join(10)
    api_server.release.set()
    time.sleep(0.05)
    by_attempt = {r["attempt_id"]: r for r in records}
    assert errors and by_attempt["A1"]["failed"] is True and by_attempt["A1"]["usage"] == {}
    assert by_attempt["A1"]["purpose"] == "phase"
    assert by_attempt["A2"]["failed"] is False and by_attempt["A2"]["purpose"] == "cross_check"


def test_bytes_output_of_a_timeout_is_read_too():
    from agent_dev.runners.claude_cli import ClaudeCliRunner

    claude = ClaudeCliRunner.__new__(ClaudeCliRunner)
    claude.collect_usage, claude.last_selection, claude.resume_session_id = True, {"model": "opus"}, ""
    claude.last_usage, claude.last_usage_detail = {}, {}
    claude._keep_usage(json.dumps({"type": "result", "usage": {"input_tokens": 42, "output_tokens": 7}}).encode())
    assert claude.last_usage == {"input_tokens": 42, "output_tokens": 7}


def test_a_failing_studio_usage_report_never_hides_the_call_outcome(monkeypatch):
    from agent_dev.adapters import studio_generation
    from agent_dev.domain.errors import ErrorCode

    calls = []

    class Runner:
        extra_args, last_selection, last_usage, last_usage_detail = [""], {"model": "m"}, {"input_tokens": 1}, {}
        call_started = True

        def run(self, *args):
            calls.append(1)
            raise DomainError(ErrorCode.CAPACITY_EXHAUSTED, "quota")

    class Adapter:
        def __init__(self, *args):
            self.runner = Runner()

    def broken(*args, **kwargs):
        raise studio_generation.StudioError("usage store unavailable")

    monkeypatch.setattr(studio_generation, "CliRunnerAdapter", Adapter)
    with pytest.raises(DomainError) as error:
        studio_generation.cli_generate("specs", {"title": "t", "brief": "b"}, "claude_cli", "m", None,
                                       {"holder": "J", "usage_sink": broken})  # fmt: skip
    assert error.value.code == ErrorCode.CAPACITY_EXHAUSTED and calls == [1]
