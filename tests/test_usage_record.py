"""T-16 1/5: the detailed usage record (schema 2). Costs still read the legacy counters."""

import json

import pytest
from test_multi_ai import api_config

from agent_dev.adapters.api_runner import ApiRunnerAdapter
from agent_dev.adapters.studio_generation import report_usage
from agent_dev.domain import usage_record as record
from agent_dev.domain.execution_limits import safe_usage
from agent_dev.runners.usage import (
    claude_detail,
    claude_result,
    codex_detail,
    codex_usage,
    gemini_detail,
)


def only(detail):
    (call,) = detail["calls"]
    return call


def test_counters_are_made_disjoint_by_the_reporting_contract():
    inside = record.part("openai_api", "gpt-5", observed=True, input_reported=100, output=9, cache_read=30, cache_write=10)
    assert (inside["input"], inside["cache_read"], inside["cache_write"], inside["reported_input"]) == (60, 30, 10, 100)
    beside = record.part("anthropic_api", "claude-x", observed=True, input_reported=100, output=9, cache_read=30, cache_write=10)
    assert (beside["input"], beside["cache_read"], beside["cache_write"]) == (100, 30, 10)
    unknown = record.part("codex_cli", "gpt-5", observed=False, input_reported=100, output=9)
    assert unknown["input"] is None and unknown["reported_input"] == 100  # never guessed
    broken = record.part("openai_api", "gpt-5", observed=True, input_reported=10, output=1, cache_read=30)
    assert broken["input"] is None and broken["cache_read"] is None and broken["reported_input"] == 10
    missing_write = record.part("openai_api", "gpt-5", observed=True, input_reported=100, output=1, cache_read=20, cache_write="x")
    assert missing_write["input"] is None and missing_write["cache_read"] == 20  # writes may hide in the input
    no_writes_reported = record.part("gemini_api", "g", observed=True, input_reported=100, output=1, cache_read=20)
    assert no_writes_reported["input"] == 80  # Gemini reports no cache writes at all
    zero = record.part("openai_api", "gpt-5", observed=True, input_reported=10, output=0, cache_read=0, cache_write=0)
    assert zero["input"] == 10 and zero["output"] == 0  # measured zero stays zero


def test_bad_values_are_dropped_never_raised():
    value = record.part("openai_api", "rm -rf /", observed=True, input_reported=-1, output=True, cache_read="3")
    assert value["model"] == "" and value["observed"] is False
    assert value["reported_input"] is None and value["output"] is None and value["cache_read"] is None
    assert record.part("openai_api", "m", observed=True, input_reported=10**13, output=1)["reported_input"] is None
    many = record.call("openai_api", "nope", [record.part("openai_api", "m", observed=True, input_reported=1, output=1)] * 30)
    assert len(many["parts"]) == record.MAX_PARTS and many["scope"] == "usage"
    assert record.call("x y", "usage", [], session="bad session!")["provider"] == ""
    assert record.detail() == {} and record.detail(record.call("openai_api", "usage", [])) == {}
    assert record.valid({"schema": 1, "calls": []}) == {} and record.valid("x") == {}


def test_lifetimes_stay_where_they_can_be_attributed():
    part = record.part("anthropic_api", "c", observed=True, input_reported=1, output=1, cache_write=10, ttl={"5m": 4, "1h": 6})
    assert (part["cache_write_5m"], part["cache_write_1h"]) == (4, 6)
    mismatch = record.part("anthropic_api", "c", observed=True, input_reported=1, output=1, cache_write=10, ttl={"5m": 4, "1h": 9})
    assert "cache_write_5m" not in mismatch


def test_merge_keeps_every_paid_response():
    one = record.detail(record.call("openai_api", "response", [record.part("openai_api", "a", observed=True, input_reported=1, output=1)]))
    two = record.detail(record.call("claude_cli", "usage", [record.part("claude_cli", "b", observed=False, input_reported=2, output=2)]))
    merged = record.merge(one, {}, two, {"schema": 1})
    assert [c["provider"] for c in merged["calls"]] == ["openai_api", "claude_cli"]
    assert record.merge({}, None) == {}


CLAUDE_ONE = {
    "type": "result", "result": "ok", "session_id": "s-1",
    "usage": {"input_tokens": 12, "output_tokens": 5, "cache_read_input_tokens": 100, "cache_creation_input_tokens": 40,
              "cache_creation": {"ephemeral_5m_input_tokens": 30, "ephemeral_1h_input_tokens": 10}},
    "modelUsage": {"claude-opus-x-20260101": {"inputTokens": 12, "outputTokens": 5, "cacheReadInputTokens": 100,
                                              "cacheCreationInputTokens": 40, "costUSD": 0.1}},
}  # fmt: skip


def test_claude_one_model_matches_the_legacy_counters():
    stdout = json.dumps(CLAUDE_ONE)
    detail = claude_detail(stdout, "opus", resumed=False, session="s-1")
    call = only(detail)
    assert (call["provider"], call["scope"], call["resumed"], call["session"]) == ("claude_cli", "model_usage", False, "s-1")
    (part,) = call["parts"]
    assert part["model"] == "claude-opus-x-20260101" and part["observed"] is True
    assert (part["input"], part["output"], part["cache_read"], part["cache_write"]) == (12, 5, 100, 40)
    assert (part["cache_write_5m"], part["cache_write_1h"]) == (30, 10)
    assert record.legacy(detail) == claude_result(stdout)[1]


def test_claude_several_models_and_stream_and_no_model_usage():
    value = dict(CLAUDE_ONE, modelUsage={
        "claude-opus-x": {"inputTokens": 10, "outputTokens": 4, "cacheReadInputTokens": 90, "cacheCreationInputTokens": 30},
        "claude-haiku-x": {"inputTokens": 2, "outputTokens": 1, "cacheReadInputTokens": 10, "cacheCreationInputTokens": 10},
    })  # fmt: skip
    stream = "\n".join([json.dumps({"type": "system"}), json.dumps(value)])
    call = only(claude_detail(stream, "opus", resumed=True, session="s-1"))
    assert [p["model"] for p in call["parts"]] == ["claude-opus-x", "claude-haiku-x"]
    assert all("cache_write_5m" not in p for p in call["parts"])
    assert call["cache_write_ttl"] == {"5m": 30, "1h": 10, "scope": "usage"} and call["resumed"] is True
    bare = {k: v for k, v in CLAUDE_ONE.items() if k != "modelUsage"}
    call = only(claude_detail(json.dumps(bare), "opus"))
    assert call["scope"] == "usage" and call["parts"][0]["model"] == "opus" and call["parts"][0]["observed"] is False
    assert claude_detail("not json", "opus") == {} and claude_detail(json.dumps({"type": "result"}), "") == {}


def test_codex_sums_turns_and_marks_missing_counters_unknown():
    turns = [
        {"type": "turn.completed", "usage": {"input_tokens": 100, "cached_input_tokens": 40, "output_tokens": 7}},
        {"type": "item.completed"},
        {"type": "turn.completed", "usage": {"input_tokens": 50, "cached_input_tokens": 10, "output_tokens": 3}},
    ]
    stdout = "\n".join(json.dumps(t) for t in turns) + "\nnoise"
    detail = codex_detail(stdout, "gpt-5")
    (part,) = only(detail)["parts"]
    assert (part["model"], part["observed"], part["reported_input"], part["cache_read"], part["output"]) == ("gpt-5", False, 150, 50, 10)
    # This Codex version reports no cache writes, so the fresh share stays unknown (never guessed).
    assert part["input"] is None and part["cache_write"] is None
    assert record.legacy(detail) == codex_usage(stdout)
    with_writes = [dict(t, usage=dict(t["usage"], cache_write_input_tokens=5)) if "usage" in t else t for t in turns]
    (part,) = only(codex_detail("\n".join(json.dumps(t) for t in with_writes), "gpt-5"))["parts"]
    assert (part["input"], part["cache_read"], part["cache_write"]) == (90, 50, 10)
    # One turn that does not add up is not hidden by another turn's input.
    odd = [{"type": "turn.completed", "usage": {"input_tokens": 10, "cached_input_tokens": 30, "cache_write_input_tokens": 0, "output_tokens": 1}},
           {"type": "turn.completed", "usage": {"input_tokens": 100, "cached_input_tokens": 0, "cache_write_input_tokens": 0, "output_tokens": 1}}]  # fmt: skip
    (part,) = only(codex_detail("\n".join(json.dumps(t) for t in odd), "gpt-5"))["parts"]
    assert (part["input"], part["cache_read"], part["reported_input"]) == (None, None, 110)
    turns[2]["usage"].pop("cached_input_tokens")
    (part,) = only(codex_detail("\n".join(json.dumps(t) for t in turns), "gpt-5"))["parts"]
    assert part["cache_read"] is None and part["input"] is None
    assert codex_detail("{}", "gpt-5") == {}


def test_gemini_cli_stats_per_model():
    data = {"response": "ok", "stats": {"models": {
        "gemini-pro-x": {"tokens": {"prompt": 100, "candidates": 20, "cached": 60, "thoughts": 5, "total": 125}},
        "gemini-flash-x": {"tokens": {"prompt": 10, "candidates": 2, "cached": 0}},
        "broken": "x",
    }}}  # fmt: skip
    call = only(gemini_detail(data))
    assert call["scope"] == "stats"
    pro, flash = call["parts"]
    assert (pro["model"], pro["input"], pro["cache_read"], pro["output"]) == ("gemini-pro-x", 40, 60, 25)
    assert (flash["input"], flash["output"]) == (10, 2)
    assert gemini_detail({"response": "ok"}) == {} and gemini_detail(None) == {}


API_RESPONSES = {
    "openai_api": {"model": "gpt-5-x", "status": "completed", "output": [{"type": "message", "content": [{"type": "output_text", "text": "ok"}]}],
                   "usage": {"input_tokens": 100, "output_tokens": 9,
                             "input_tokens_details": {"cached_tokens": 30, "cache_write_tokens": 20}}},
    "anthropic_api": {"model": "claude-x", "stop_reason": "end_turn", "content": [{"type": "text", "text": "ok"}],
                      "usage": {"input_tokens": 12, "output_tokens": 5, "cache_read_input_tokens": 100,
                                "cache_creation_input_tokens": 40,
                                "cache_creation": {"ephemeral_5m_input_tokens": 40, "ephemeral_1h_input_tokens": 0}}},
    "gemini_api": {"modelVersion": "gemini-x", "candidates": [{"finishReason": "STOP", "content": {"parts": [{"text": "ok"}]}}],
                   "usageMetadata": {"promptTokenCount": 100, "candidatesTokenCount": 20, "thoughtsTokenCount": 5,
                                     "cachedContentTokenCount": 60}},
    "xai_api": {"model": "grok-x", "choices": [{"finish_reason": "stop", "message": {"content": "ok"}}],
                "usage": {"prompt_tokens": 100, "completion_tokens": 9, "prompt_tokens_details": {"cached_tokens": 40}}},
}  # fmt: skip
EXPECTED = {
    "openai_api": ("gpt-5-x", 50, 30, 20, 9),
    "anthropic_api": ("claude-x", 12, 100, 40, 5),
    "gemini_api": ("gemini-x", 40, 60, None, 25),
    "xai_api": ("grok-x", 60, 40, None, 9),
}


@pytest.mark.parametrize("provider", sorted(API_RESPONSES))
def test_api_responses_give_one_observed_part(provider):
    adapter = ApiRunnerAdapter(provider, api_config(provider, "https://api.example.test"))
    payload = API_RESPONSES[provider]
    detail = adapter.detail(payload, {"model": "configured"})
    (part,) = only(detail)["parts"]
    assert (part["model"], part["input"], part["cache_read"], part["cache_write"], part["output"]) == EXPECTED[provider]
    assert part["observed"] is True and only(detail)["scope"] == "response"
    assert record.legacy(detail) == safe_usage(adapter.decode(payload)[1])  # same counters as today
    if provider == "anthropic_api":
        assert (part["cache_write_5m"], part["cache_write_1h"]) == (40, 0)
    unnamed = dict(payload)
    unnamed.pop("modelVersion" if provider == "gemini_api" else "model")
    (part,) = only(adapter.detail(unnamed, {"model": "configured"}))["parts"]
    assert (part["model"], part["observed"]) == ("configured", False)


def test_old_sinks_keep_working_and_new_ones_get_the_detail():
    calls = []

    def old(provider, model, usage):
        calls.append(("old", provider, model, usage))

    def new(provider, model, usage, *, detail=None):
        calls.append(("new", provider, model, usage, detail))

    report_usage(old, "claude_cli", "m", {"input_tokens": 1}, {"schema": 2})
    report_usage(new, "claude_cli", "m", {"input_tokens": 1}, {"schema": 2})
    report_usage(None, "claude_cli", "m", {}, {})
    assert calls == [("old", "claude_cli", "m", {"input_tokens": 1}), ("new", "claude_cli", "m", {"input_tokens": 1}, {"schema": 2})]


def test_studio_job_usage_keeps_the_detail_and_reads_old_three_part_reports(tmp_path):
    from agent_dev.adapters.studio_generation import record_usage
    from agent_dev.adapters.studio_store import StudioStore

    store = StudioStore(tmp_path)
    with store.transaction() as db:
        db.execute("INSERT INTO projects(id,title,brief,created) VALUES('S','t','b',0)")
    detail = record.detail(record.call("codex_cli", "turns", [record.part("codex_cli", "m", observed=False, input_reported=5, output=1)]))
    record_usage(store, "J", "S", "specs", [("codex_cli", "m", {"input_tokens": 5, "output_tokens": 1}, detail),
                                            ("codex_cli", "m", {"input_tokens": 2, "output_tokens": 1})], 1.0)  # fmt: skip
    with store.transaction() as db:
        events = [json.loads(r[0]) for r in db.execute("SELECT payload FROM events WHERE kind='job.usage' ORDER BY id")]
    assert events[0]["usage_detail"] == detail and "usage_detail" not in events[1]
    assert events[0]["usage"] == {"input_tokens": 5, "output_tokens": 1}  # legacy counters unchanged


def test_claude_lifetimes_go_to_the_main_model_beside_a_side_call():
    # The shape Claude CLI reported in the T-08 measurement: a small side model plus the main model,
    # whose counters are exactly the top-level usage (cache writes all 1-hour).
    measured = {
        "type": "result", "result": "ok", "session_id": "s-1",
        "usage": {"input_tokens": 3, "output_tokens": 8, "cache_read_input_tokens": 4300, "cache_creation_input_tokens": 12361,
                  "cache_creation": {"ephemeral_5m_input_tokens": 0, "ephemeral_1h_input_tokens": 12361}},
        "modelUsage": {
            "claude-haiku-x": {"inputTokens": 8180, "outputTokens": 15, "cacheReadInputTokens": 0, "cacheCreationInputTokens": 0},
            "claude-sonnet-x": {"inputTokens": 3, "outputTokens": 8, "cacheReadInputTokens": 4300, "cacheCreationInputTokens": 12361},
        },
    }  # fmt: skip
    call = only(claude_detail(json.dumps(measured), "sonnet"))
    side, main = call["parts"]
    assert (main["cache_write_5m"], main["cache_write_1h"]) == (0, 12361) and "cache_write_5m" not in side
    assert "cache_write_ttl" not in call
    # Two rows that both look like the top-level usage: no guess, the split stays on the call.
    twin = dict(measured, modelUsage={"a": measured["modelUsage"]["claude-sonnet-x"], "b": measured["modelUsage"]["claude-sonnet-x"]})
    call = only(claude_detail(json.dumps(twin), "sonnet"))
    assert all("cache_write_5m" not in p for p in call["parts"]) and call["cache_write_ttl"]["1h"] == 12361


def test_claude_lifetimes_go_to_the_call_when_the_scopes_disagree():
    resumed = dict(CLAUDE_ONE, usage=dict(CLAUDE_ONE["usage"], cache_creation={"ephemeral_5m_input_tokens": 6, "ephemeral_1h_input_tokens": 4}))
    call = only(claude_detail(json.dumps(resumed), "opus", resumed=True, session="s-1"))
    assert "cache_write_5m" not in call["parts"][0] and call["parts"][0]["cache_write"] == 40
    assert call["cache_write_ttl"] == {"5m": 6, "1h": 4, "scope": "usage"}  # kept, with its scope


def test_studio_masks_provider_metadata_before_storing(tmp_path):
    from agent_dev.adapters.studio_generation import record_usage
    from agent_dev.adapters.studio_store import StudioStore

    store = StudioStore(tmp_path)
    with store.transaction() as db:
        db.execute("INSERT INTO projects(id,title,brief,created) VALUES('S','t','b',0)")
    leaked = "sk-exampleCredential1234567890"
    part = record.part("claude_cli", leaked, observed=True, input_reported=1, output=1)
    detail = record.detail(record.call("claude_cli", "usage", [part], session="REGISTERED-42"))
    record_usage(store, "J", "S", "specs", [("claude_cli", "m", {"input_tokens": 1}, detail)], 1.0, None, ("REGISTERED-42",))
    with store.transaction() as db:
        stored = db.execute("SELECT payload FROM events WHERE kind='job.usage'").fetchone()[0]
    assert leaked not in stored and "REGISTERED-42" not in stored


def test_an_invalid_write_count_is_unknown_and_a_missing_mask_list_keeps_the_legacy_record(tmp_path, monkeypatch):
    for provider in ("compatible_api", "xai_api", "exaone_api"):
        bad = record.part(provider, "m", observed=True, input_reported=100, output=1, cache_read=20, cache_write="invalid")
        assert bad["input"] is None and bad["cache_write"] is None
        absent = record.part(provider, "m", observed=True, input_reported=100, output=1, cache_read=20)
        assert absent["input"] == 80  # these providers report no writes at all

    from agent_dev.adapters import secrets, studio_generation
    from agent_dev.adapters.studio_store import StudioStore

    def broken(root):
        raise OSError("store locked")

    monkeypatch.setattr(secrets, "registered_secrets", broken)
    assert studio_generation.masking_values(tmp_path) is None
    store = StudioStore(tmp_path / "s")
    with store.transaction() as db:
        db.execute("INSERT INTO projects(id,title,brief,created) VALUES('S','t','b',0)")
    detail = record.detail(record.call("claude_cli", "usage", [record.part("claude_cli", "m", observed=True, input_reported=1, output=1)]))
    studio_generation.record_usage(store, "J", "S", "specs", [("claude_cli", "m", {"input_tokens": 1}, detail)], 1.0, None, None)
    with store.transaction() as db:
        stored = json.loads(db.execute("SELECT payload FROM events WHERE kind='job.usage'").fetchone()[0])
    assert stored["usage"] == {"input_tokens": 1} and "usage_detail" not in stored


def test_studio_masks_the_model_name_and_parts_too(tmp_path):
    from agent_dev.adapters.studio_generation import record_usage
    from agent_dev.adapters.studio_store import StudioStore

    store = StudioStore(tmp_path)
    with store.transaction() as db:
        db.execute("INSERT INTO projects(id,title,brief,created) VALUES('S','t','b',0)")
    record_usage(store, "J", "S", "specs", [("claude_cli", "model-REGISTERED-7", {"input_tokens": 3, "output_tokens": 1})],
                 1.0, None, ("REGISTERED-7",))  # fmt: skip
    record_usage(store, "J", "S", "specs", [("claude_cli", "sk-exampleCredential1234567890", {"input_tokens": 3})], 1.0, None, None)
    with store.transaction() as db:
        rows = [json.loads(r[0]) for r in db.execute("SELECT payload FROM events WHERE kind='job.usage' ORDER BY id")]
    text = json.dumps(rows)
    assert "REGISTERED-7" not in text and "sk-exampleCredential1234567890" not in text
    assert rows[0]["usage"] == {"input_tokens": 3, "output_tokens": 1}  # numbers untouched
