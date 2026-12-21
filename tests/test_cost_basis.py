"""T-16 4/5: cost basis 2 — pay-per-use vs subscription in estimates, budgets, the report and warnings."""

import json

import pytest
from conftest import browser_timeout
from test_budget_pause import GRAPH, PRICE, Runner, runtime_with

from agent_dev.domain import usage_record as record
from agent_dev.domain.errors import DomainError
from agent_dev.domain.usage_policy import (
    budget_pause_due,
    cost_basis,
    crossed_thresholds,
    estimate,
    normalize_policy,
    price_call,
    with_auto_prices,
)
from agent_dev.domain.usage_report import report

NOW = 1_800_000_000
LIST = [
    {"vendor": "anthropic", "model": "claude-x", "valid_from": "1970-01-01", "input_per_million": 3.0,
     "cached_input_per_million": 0.3, "output_per_million": 15.0, "cache_write_per_million": 3.75,
     "cache_write_1h_per_million": 6.0},
    {"vendor": "openai", "model": "gpt-x", "valid_from": "1970-01-01", "input_per_million": 2.0,
     "cached_input_per_million": 0.2, "output_per_million": 8.0},
]  # fmt: skip


def policy(**value):
    return with_auto_prices(normalize_policy({"currency": "USD", **value}), LIST)


def detailed(provider, model, tokens=1_000_000):
    part = record.part(provider, model, observed=True, input_reported=tokens, output=0, cache_read=0, cache_write=0)
    return record.call(provider, "response", [part])


def call(provider, model, *calls, call_id=None):
    value = {"provider": provider, "model": model, "usage": {"input_tokens": 1_000_000, "output_tokens": 0},
             "created_at": NOW, "usage_detail": record.detail(*calls) if calls else {}}  # fmt: skip
    if call_id:
        value["call_id"] = call_id
    return value


def test_basis_1_is_today_and_basis_2_splits_by_kind():
    p = policy(estimated_budget=10.0)
    calls = [call("claude_cli", "claude-x", detailed("claude_cli", "claude-x")),
             call("openai_api", "gpt-x", detailed("openai_api", "gpt-x"))]  # fmt: skip
    old = estimate(p, calls, 1)
    assert old["budget_cost"] == old["known_cost"] == 2.0  # basis 1: the CLI has no price, as before
    assert set(old["kinds"]) == {"previous"}
    new = estimate(p, calls, 2)
    assert new["known_cost"] == 5.0 and new["budget_cost"] == 2.0 and new["budget_ratio"] == 0.2
    assert new["kinds"]["subscription"] == {"cost": 3.0, "known_calls": 1, "unknown_calls": 0}
    assert new["kinds"]["metered"]["cost"] == 2.0


def test_a_repair_that_switched_tools_is_split_inside_one_call():
    mixed = call("claude_cli", "claude-x", detailed("claude_cli", "claude-x"), detailed("openai_api", "gpt-x"))
    parts = price_call(policy(), mixed, 2)
    assert [(p["kind"], p["cost"]) for p in parts] == [("subscription", 3.0), ("metered", 2.0)]
    assert estimate(policy(), [mixed, dict(mixed)], 2)["budget_cost"] == 4.0  # no call id: both counted
    assert estimate(policy(), [dict(mixed, call_id="a"), dict(mixed, call_id="a")], 2)["budget_cost"] == 2.0


def test_choices_and_hand_prices_decide_the_kind():
    calls = [call("claude_cli", "claude-x", detailed("claude_cli", "claude-x"))]
    assert estimate(policy(billing={"claude_cli": "metered"}), calls, 2)["budget_cost"] == 3.0
    hand = [{"provider": "codex_cli", "model": "gpt-x", "input_per_million": 1.0, "output_per_million": 1.0}]
    codex = [call("codex_cli", "gpt-x", detailed("codex_cli", "gpt-x"))]
    assert estimate(policy(price_book=hand), codex, 2)["budget_cost"] == pytest.approx(1.0)  # priced by hand: metered


def test_old_records_are_flagged_and_resumed_sessions_are_not():
    legacy = call("openai_api", "gpt-x")
    assert price_call(policy(), legacy, 2)[0]["flags"] == ["legacy_record"]
    # Measured (T-08): a resumed Claude call reports only its own usage, so it is not an estimate.
    resumed = record.call("claude_cli", "model_usage", [record.part("claude_cli", "claude-x", observed=True, input_reported=10,
                          output=1, cache_read=0, cache_write=0)], resumed=True, session="s")  # fmt: skip
    assert price_call(policy(), call("claude_cli", "claude-x", resumed), 2)[0]["flags"] == []
    summary = estimate(policy(), [legacy, call("claude_cli", "claude-x", resumed)], 2)
    assert summary["flags"] == {"legacy_record": 1}


def test_budget_checks_use_the_budget_amount():
    p = policy(estimated_budget=2.0, alert_thresholds=[0.5], pause_at_budget=True)
    summary = estimate(p, [call("claude_cli", "claude-x", detailed("claude_cli", "claude-x", 3_000_000))], 2)
    assert summary["known_cost"] == 9.0 and summary["budget_cost"] == 0.0
    assert crossed_thresholds(p, summary) == [] and budget_pause_due(p, summary) is False
    summary = estimate(p, [call("openai_api", "gpt-x", detailed("openai_api", "gpt-x"))], 2)
    assert crossed_thresholds(p, summary) == [0.5] and budget_pause_due(p, summary) is True
    assert budget_pause_due(p, summary, approved_cost=2.0) is False


def test_krw_conversion_only_for_list_prices():
    krw = with_auto_prices(normalize_policy({"currency": "KRW", "exchange_rate": 1000}), LIST)
    summary = estimate(krw, [call("openai_api", "gpt-x", detailed("openai_api", "gpt-x"))], 2)
    assert summary["budget_cost"] == 2000.0
    no_rate = with_auto_prices(normalize_policy({"currency": "KRW", "estimated_budget": 1}), LIST)
    assert estimate(no_rate, [call("openai_api", "gpt-x", detailed("openai_api", "gpt-x"))], 2)["budget_cost"] == 0.0
    owner = with_auto_prices(normalize_policy({"currency": "KRW", "exchange_rate": 1000, "price_book": [
        {"provider": "openai_api", "model": "gpt-x", "input_per_million": 5.0, "output_per_million": 5.0}]}), LIST)  # fmt: skip
    assert estimate(owner, [call("openai_api", "gpt-x", detailed("openai_api", "gpt-x"))], 2)["budget_cost"] == 5.0


def test_cost_basis_values():
    assert cost_basis({}) == 1 and cost_basis(None) == 1 and cost_basis({"cost_basis": 2}) == 2
    for bad in ("2", True, 3, 2.0):
        with pytest.raises(DomainError):
            cost_basis({"cost_basis": bad})


def test_the_report_splits_every_bucket():
    def payload(provider, model, attempt, detail=None, ai_call=True):
        return {"attempt_id": attempt, "provider": provider, "usage": {"input_tokens": 1_000_000, "output_tokens": 0},
                "selection": {"model": model}, "usage_detail": detail or {}, "ai_call": ai_call}  # fmt: skip

    calls = [
        {"task_id": "NEW", "created_at": NOW, "payload": payload("claude_cli", "claude-x", "a1", record.detail(detailed("claude_cli", "claude-x")))},
        {"task_id": "NEW", "created_at": NOW, "payload": payload("openai_api", "gpt-x", "a2", record.detail(detailed("openai_api", "gpt-x")))},
        {"task_id": "NEW", "created_at": NOW, "payload": payload("openai_api", "gpt-x", "a2", record.detail(detailed("openai_api", "gpt-x")))},
        {"task_id": "NEW", "created_at": NOW, "payload": payload("openai_api", "gpt-x", "a3", ai_call=False)},
        {"task_id": "OLD", "created_at": NOW, "payload": payload("openai_api", "gpt-x", "b1")},
        {"studio_id": "S", "policy_key": "studio", "created_at": NOW, "payload": payload("claude_cli", "claude-x", "s1"),
         "priced": {"cost": 3.0, "currency": "USD", "reason": "estimated_auto", "basis": 2, "billing": "subscription"}},
        {"studio_id": "S", "policy_key": "studio", "created_at": NOW, "payload": payload("codex_cli", "gpt-x", "s2"),
         "priced": {"cost": 1.0, "currency": "USD", "reason": "estimated"}},
        {"studio_id": "S", "policy_key": "studio", "created_at": NOW, "payload": payload("openai_api", "gpt-x", "s3"),
         "priced": {"cost": None, "currency": "USD", "reason": "price_missing", "basis": 2, "billing": "metered"}},
    ]  # fmt: skip
    tasks = [{"id": "NEW", "title": "n", "state": "running"}, {"id": "OLD", "title": "o", "state": "running"}]
    result = report(tasks, calls, {"NEW": policy(), "OLD": policy(), "studio": policy()}, bases={"NEW": 2})
    assert result["totals"]["kinds"] == {"metered": {"USD": 2.0}, "previous": {"USD": 3.0}, "subscription": {"USD": 6.0}}
    assert result["totals"]["cost"] == {"USD": 11.0}  # every priced call, as before
    assert result["cost"]["kinds"]["metered"] == {"known_calls": 1, "unknown_calls": 1}
    studio = next(r for r in result["by_studio"] if r["id"] == "S")
    assert studio["planning"]["kinds"] == {"previous": {"USD": 1.0}, "subscription": {"USD": 3.0}}


def test_new_approvals_freeze_basis_2_and_a_subscription_never_pauses(tmp_path):
    policy_value = {"estimated_budget": 1.0, "pause_at_budget": True, "price_book": PRICE,
                    "billing": {"codex_cli": "subscription"}}  # fmt: skip
    runtime = runtime_with(tmp_path, policy_value, GRAPH)
    assert runtime.store.snapshot("T")["resolved"]["cost_basis"] == 2
    runner = Runner()
    result = runtime.execute("T", "run-1", runner=runner)
    assert result["state"] != "blocked" and len(runner.calls) == 3  # subscription: not in the budget
    alerts = runtime.store.db.rows("SELECT kind FROM events WHERE aggregate_id='T' AND kind='UsageThresholdReached'")
    assert alerts == []


def test_the_workflow_path_now_records_budget_alerts(tmp_path):
    runtime = runtime_with(tmp_path, {"estimated_budget": 1.0, "alert_thresholds": [1.0], "price_book": PRICE}, GRAPH)
    runtime.execute("T", "run-1", runner=Runner())
    alerts = [json.loads(r["payload_json"]) for r in runtime.store.db.rows(
        "SELECT payload_json FROM events WHERE aggregate_id='T' AND kind='UsageThresholdReached'")]  # fmt: skip
    assert [a["threshold"] for a in alerts] == [1.0] and alerts[0]["cost_basis"] == 2 and alerts[0]["budget_cost"] >= 1.0


def test_the_usage_page_shows_the_kinds_apart(tmp_path):
    import os
    import shutil
    import subprocess
    import threading
    from pathlib import Path

    from agent_dev.ui.local_web import make_server
    from agent_dev.ui.usage_server import UsageWeb

    module = os.environ.get("AGENT_DEV_TEST_PLAYWRIGHT_MODULE")
    executable = os.environ.get("AGENT_DEV_TEST_BROWSER_EXECUTABLE")
    if not module or not executable or not shutil.which("node"):
        pytest.skip("Opt in to installed Playwright/browser; no installation.")
    from dataclasses import replace

    api_price = dict(PRICE[0], provider="openai_api")
    policy_value = {"price_book": [*PRICE, api_price], "billing": {"codex_cli": "subscription"}}
    runtime = runtime_with(tmp_path, policy_value, GRAPH)

    class Mixed(Runner):  # The first answer comes from a pay-per-use API, the rest from the CLI.
        def execute(self, request):
            result = super().execute(request)
            if len(self.calls) != 1:
                return result
            # It also reports cached input (inside its input count): the cache hit rate tile (T-32).
            return replace(result, provider="openai_api", usage=dict(result.usage, cached_input_tokens=150_000))

    runtime.execute("T", "run-1", runner=Mixed())
    web = UsageWeb(runtime.root)
    server = make_server(web)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        result = subprocess.run(
            ["node", str(Path(__file__).with_name("usage_kinds_browser.cjs")), module, executable,
             f"http://127.0.0.1:{server.server_address[1]}"],
            capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=browser_timeout(120), check=False,
        )  # fmt: skip
        assert result.returncode == 0, result.stdout + result.stderr
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


def test_a_lifetime_split_without_a_total_is_still_priced():
    part = record.part("anthropic_api", "claude-x", observed=True, input_reported=0, output=0, cache_read=0,
                       ttl={"5m": 1_000_000, "1h": 0})  # fmt: skip
    assert part["cache_write"] is None and part["cache_write_5m"] == 1_000_000
    p = policy(estimated_budget=1.0, pause_at_budget=True)
    summary = estimate(p, [call("anthropic_api", "claude-x", record.call("anthropic_api", "response", [part]))], 2)
    assert summary["budget_cost"] == 3.75 and budget_pause_due(p, summary) is True


def test_studio_keeps_the_known_share_of_a_partly_priced_call(tmp_path):
    from agent_dev.adapters.studio_generation import record_usage
    from agent_dev.adapters.studio_store import StudioStore

    store = StudioStore(tmp_path)
    with store.transaction() as db:
        db.execute("INSERT INTO projects(id,title,brief,created) VALUES('S','t','b',0)")
    known = record.part("claude_cli", "claude-x", observed=True, input_reported=1_000_000, output=0, cache_read=0, cache_write=0)
    unknown = record.part("claude_cli", "mystery", observed=True, input_reported=1_000_000, output=0, cache_read=0, cache_write=0)
    detail = record.detail(record.call("claude_cli", "model_usage", [known, unknown]))
    record_usage(store, "J", "S", "specs", [("claude_cli", "claude-x", {"input_tokens": 2_000_000}, detail)], 1.0, policy(), ())
    with store.transaction() as db:
        event = json.loads(db.execute("SELECT payload FROM events WHERE kind='job.usage'").fetchone()[0])
    assert event["cost"] is None and event["cost_basis"] == 2 and event["billing"] == "subscription"
    assert [(p["model"], p["cost"]) for p in event["parts"]] == [("claude-x", 3.0), ("mystery", None)]
    studio_call = {"studio_id": "S", "policy_key": "studio", "created_at": NOW,
                   "payload": {"attempt_id": "s1", "provider": "claude_cli", "usage": {"input_tokens": 2_000_000},
                               "selection": {"model": "claude-x"}},
                   "priced": {"cost": None, "currency": "USD", "reason": event["cost_reason"], "basis": 2,
                              "billing": "subscription", "parts": event["parts"]}}  # fmt: skip
    result = report([], [studio_call], {"studio": policy()})
    assert result["totals"]["kinds"] == {"subscription": {"USD": 3.0}}
    assert result["cost"]["kinds"]["subscription"] == {"known_calls": 1, "unknown_calls": 1}
    flagged = [dict(p, flags=["cache_write_ttl_assumed"]) for p in event["parts"]]
    studio_call["priced"]["parts"] = flagged
    assert report([], [studio_call], {"studio": policy()})["cost"]["flags"] == {"cache_write_ttl_assumed": 2}


def test_each_model_gets_its_own_cost_in_the_report():
    mixed = record.detail(detailed("claude_cli", "claude-x"), detailed("openai_api", "gpt-x"))
    payload = {"attempt_id": "a", "provider": "claude_cli", "usage": {"input_tokens": 2_000_000, "output_tokens": 0},
               "selection": {"model": "claude-x"}, "usage_detail": mixed}  # fmt: skip
    result = report([{"id": "T", "title": "t", "state": "running"}], [{"task_id": "T", "created_at": NOW, "payload": payload}],
                    {"T": policy()}, bases={"T": 2})  # fmt: skip
    rows = {(r["provider"], r["model"]): r for r in result["by_model"]}
    assert rows[("claude_cli", "claude-x")]["cost"] == {"USD": 3.0} and rows[("claude_cli", "claude-x")]["calls"] == 1
    assert rows[("openai_api", "gpt-x")]["cost"] == {"USD": 2.0} and rows[("openai_api", "gpt-x")]["calls"] == 0
    assert result["totals"]["calls"] == 1 and result["totals"]["input_tokens"] == 2_000_000


def test_the_dashboard_reads_the_stored_parts(tmp_path, monkeypatch):
    from agent_dev.adapters import usage_dashboard
    from agent_dev.adapters.studio_generation import record_usage
    from agent_dev.adapters.studio_store import StudioStore

    store = StudioStore(tmp_path)
    with store.transaction() as db:
        db.execute("INSERT INTO projects(id,title,brief,created) VALUES('S','t','b',0)")
    known = record.part("claude_cli", "claude-x", observed=True, input_reported=1_000_000, output=0, cache_read=0, cache_write=0)
    unknown = record.part("claude_cli", "mystery", observed=True, input_reported=1_000_000, output=0, cache_read=0, cache_write=0)
    many = [record.call("claude_cli", "model_usage", [known] * 20), record.call("claude_cli", "model_usage", [known, unknown])]
    record_usage(store, "J", "S", "specs", [("claude_cli", "claude-x", {"input_tokens": 1}, record.detail(*many))], 1.0, policy(), ())
    calls, _titles = usage_dashboard.studio_usage(store.path, 0)
    parts = calls[0]["priced"]["parts"]
    assert len(parts) == 22  # nothing cut off
    result = report([], calls, {"studio": policy()})
    assert result["totals"]["kinds"] == {"subscription": {"USD": 63.0}}
    rows = {(r["provider"], r["model"]): r["cost"] for r in result["by_model"]}
    assert rows[("claude_cli", "claude-x")] == {"USD": 63.0} and rows[("claude_cli", "mystery")] == {}


def test_studio_keeps_the_rate_a_cost_in_another_currency_was_priced_with(tmp_path):
    from agent_dev.adapters.studio_generation import record_usage
    from agent_dev.adapters.studio_store import StudioStore

    store = StudioStore(tmp_path)
    with store.transaction() as db:
        db.execute("INSERT INTO projects(id,title,brief,created) VALUES('S','t','b',0)")
    won = with_auto_prices(normalize_policy({"currency": "KRW", "exchange_rate": 1400}), LIST)
    record_usage(store, "J", "S", "specs", [("claude_cli", "claude-x", {"input_tokens": 1})], 1.0, won, ())
    record_usage(store, "K", "S", "specs", [("claude_cli", "claude-x", {"input_tokens": 1})], 1.0, policy(), ())
    with store.transaction() as db:
        events = [json.loads(row[0]) for row in db.execute("SELECT payload FROM events WHERE kind='job.usage' ORDER BY id")]
    assert events[0]["currency"] == "KRW" and events[0]["exchange_rate"] == 1400.0  # a daily cap in USD converts it (T-72)
    assert "exchange_rate" not in events[1]  # a USD record stays as it was
