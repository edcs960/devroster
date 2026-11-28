"""T-16 2/5: four token rates and pricing a detailed usage record (not wired to budgets yet)."""

import pytest

from agent_dev.adapters import price_catalog as store
from agent_dev.domain import price_catalog
from agent_dev.domain import usage_record as record
from agent_dev.domain.usage_policy import call_cost, detail_cost, normalize_policy, with_auto_prices

NOW = 1_800_000_000
ROW = {"vendor": "anthropic", "model": "claude-x", "valid_from": "1970-01-01", "input_per_million": 3.0,
       "cached_input_per_million": 0.3, "output_per_million": 15.0,
       "cache_write_per_million": 3.75, "cache_write_1h_per_million": 6.0}  # fmt: skip
OPENAI = {"vendor": "openai", "model": "gpt-x", "valid_from": "1970-01-01", "input_per_million": 2.0,
          "cached_input_per_million": 0.2, "output_per_million": 8.0}  # fmt: skip


def policy(rows=(ROW, OPENAI), currency="USD", book=(), exchange_rate=None):
    value = {"currency": currency, "price_book": list(book)}
    if exchange_rate:
        value["exchange_rate"] = exchange_rate
    return with_auto_prices(normalize_policy(value), list(rows))


def one(provider, model="claude-x", ttl=None, call_ttl=None, **counters):
    part = record.part(provider, model, observed=True, ttl=ttl, **counters)
    return record.detail(record.call(provider, "response", [part], ttl=call_ttl))


def test_four_token_types_each_at_their_rate():
    value = detail_cost(policy(), one("anthropic_api", input_reported=1000, output=100, cache_read=10_000,
                                      cache_write=2000, ttl={"5m": 1500, "1h": 500}), NOW)  # fmt: skip
    expected = (1000 * 3 + 10_000 * 0.3 + 100 * 15 + 1500 * 3.75 + 500 * 6) / 1_000_000
    assert value["cost"] == pytest.approx(expected) and value["parts"][0]["flags"] == []
    assert value["parts"][0]["price_source"] == "auto" and value["parts"][0]["matched_model"] == "claude-x"


def test_unknown_lifetime_and_missing_write_rate_are_flagged():
    unknown_ttl = detail_cost(policy(), one("anthropic_api", input_reported=0, output=0, cache_read=0, cache_write=1000), NOW)
    assert unknown_ttl["cost"] == pytest.approx(1000 * 3.75 / 1e6)
    assert unknown_ttl["parts"][0]["flags"] == ["cache_write_ttl_assumed"]
    no_rate = dict(ROW, cache_write_per_million=None, cache_write_1h_per_million=None)
    value = detail_cost(policy([no_rate]), one("anthropic_api", input_reported=0, output=0, cache_read=0, cache_write=1000), NOW)
    assert value["cost"] == pytest.approx(1000 * 3.0 / 1e6)
    assert value["parts"][0]["flags"] == ["cache_write_ttl_assumed", "cache_write_rate_fallback"]
    hour_missing = dict(ROW, cache_write_1h_per_million=None)
    value = detail_cost(policy([hour_missing]), one("anthropic_api", input_reported=0, output=0, cache_read=0,
                                                   cache_write=100, ttl={"5m": 0, "1h": 100}), NOW)  # fmt: skip
    assert "cache_write_rate_fallback" in value["parts"][0]["flags"]


def test_a_call_level_lifetime_is_used_only_when_it_adds_up():
    matching = one("claude_cli", input_reported=0, output=0, cache_read=0, cache_write=40, call_ttl={"5m": 30, "1h": 10})
    value = detail_cost(policy(), matching, NOW, cli_list=True)
    assert value["cost"] == pytest.approx((30 * 3.75 + 10 * 6) / 1e6) and value["parts"][0]["flags"] == []
    other_scope = one("claude_cli", input_reported=0, output=0, cache_read=0, cache_write=40, call_ttl={"5m": 6, "1h": 4})
    value = detail_cost(policy(), other_scope, NOW, cli_list=True)
    assert value["cost"] == pytest.approx(40 * 3.75 / 1e6) and value["parts"][0]["flags"] == ["cache_write_ttl_assumed"]


def test_openai_writes_that_were_not_reported():
    unmeasured = one("openai_api", "gpt-x", input_reported=1000, output=10, cache_read=200)
    value = detail_cost(policy(), unmeasured, NOW)
    assert value["cost"] == pytest.approx((800 * 2 + 200 * 0.2 + 10 * 8) / 1e6)
    assert value["parts"][0]["flags"] == ["cache_write_unmeasured"]
    pricier = dict(OPENAI, cache_write_per_million=2.5)
    value = detail_cost(policy([pricier]), unmeasured, NOW)
    assert value["cost"] is None and value["parts"][0]["reason"] == "cache_write_unmeasured"


def test_clis_use_the_list_only_from_cost_basis_2_and_dated_names_match():
    detail = one("claude_cli", "claude-x-20260101", input_reported=10, output=1, cache_read=0, cache_write=0)
    assert detail_cost(policy(), detail, NOW)["parts"][0]["reason"] == "price_missing"
    value = detail_cost(policy(), detail, NOW, cli_list=True)
    assert value["cost"] == pytest.approx((10 * 3 + 15) / 1e6) and value["parts"][0]["matched_model"] == "claude-x"
    not_a_date = one("claude_cli", "claude-x-20261399", input_reported=10, output=1, cache_read=0, cache_write=0)
    assert detail_cost(policy(), not_a_date, NOW, cli_list=True)["cost"] is None
    other_vendor = one("openai_api", "gpt-x-20260101", input_reported=10, output=1, cache_read=0, cache_write=0)
    assert detail_cost(policy(), other_vendor, NOW)["cost"] is None  # aliases only for Anthropic


def test_owner_prices_win_and_the_list_is_converted():
    book = [{"provider": "claude_cli", "model": "claude-x", "valid_from": "2020-01-01",
             "input_per_million": 1, "output_per_million": 1}]  # fmt: skip
    detail = one("claude_cli", input_reported=1000, output=1000, cache_read=0, cache_write=0)
    value = detail_cost(policy(book=book), detail, NOW, cli_list=True)
    assert value["parts"][0]["price_source"] == "owner" and value["cost"] == pytest.approx(2000 / 1e6)
    krw = detail_cost(policy(currency="KRW", exchange_rate=1400), detail, NOW, cli_list=True)
    assert krw["cost"] == pytest.approx((1000 * 3 + 1000 * 15) / 1e6 * 1400)


def test_a_partly_unknown_call_has_no_total_but_a_subtotal():
    known = record.part("anthropic_api", "claude-x", observed=True, input_reported=1000, output=0, cache_read=0, cache_write=0)
    unknown = record.part("anthropic_api", "mystery", observed=True, input_reported=1000, output=0, cache_read=0, cache_write=0)
    value = detail_cost(policy(), record.detail(record.call("anthropic_api", "response", [known, unknown])), NOW)
    assert value["cost"] is None and value["known_subtotal"] == pytest.approx(3000 / 1e6)
    assert value["reasons"] == {"estimated_auto": 1, "price_missing": 1}
    assert detail_cost(None, record.detail(record.call("anthropic_api", "response", [known])), NOW)["cost"] is None
    assert detail_cost(policy(), {}, NOW)["cost"] is None
    gemini = one("gemini_api", "g", input_reported=10, output=1, cache_read=0)
    assert detail_cost(policy(), gemini, NOW)["reasons"] == {"price_missing": 1}


def test_agrees_with_the_legacy_price_without_cache_writes():
    detail = one("anthropic_api", input_reported=1000, output=200, cache_read=5000, cache_write=0)
    legacy = record.legacy(detail)
    assert detail_cost(policy(), detail, NOW)["cost"] == pytest.approx(
        call_cost(policy(), {"provider": "anthropic_api", "model": "claude-x", "usage": legacy, "created_at": NOW})[0]
    )


def rows(*items):
    return price_catalog.valid_rows([dict(ROW, model=m, valid_from=d, input_per_million=p) for m, d, p in items])


def test_write_rates_are_validated_and_absence_is_kept():
    base = {k: v for k, v in ROW.items() if not k.startswith("cache_write")}
    assert "cache_write_per_million" not in price_catalog.valid_rows([base])[0]
    for bad in (-1, True, "3", float("nan"), float("inf")):
        assert price_catalog.valid_rows([dict(ROW, cache_write_per_million=bad)]) == []
    kept = price_catalog.valid_rows([dict(ROW, cache_write_per_million=None, cache_write_1h_per_million=0)])[0]
    assert kept["cache_write_per_million"] is None and kept["cache_write_1h_per_million"] == 0


def test_history_takes_the_new_rates_once_without_a_new_row():
    old = {k: v for k, v in ROW.items() if not k.startswith("cache_write")}
    fresh = [dict(ROW)]
    merged = price_catalog.merge([dict(old, valid_from="2026-01-01")], [{k: v for k, v in fresh[0].items() if k != "valid_from"}], "2027-01-01")
    assert len(merged) == 1 and merged[0]["valid_from"] == "2026-01-01" and merged[0]["cache_write_per_million"] == 3.75
    # Once the keys exist, a later change is a dated price change as before.
    changed = dict(fresh[0], cache_write_per_million=4.5)
    merged = price_catalog.merge(merged, [{k: v for k, v in changed.items() if k != "valid_from"}], "2027-02-01")
    assert [r["valid_from"] for r in merged] == ["2026-01-01", "2027-02-01"]
    # A changed older price is not a fill-in.
    moved = dict(fresh[0], input_per_million=9.0)
    merged = price_catalog.merge([dict(old, valid_from="2026-01-01")], [{k: v for k, v in moved.items() if k != "valid_from"}], "2027-01-01")
    assert [r["valid_from"] for r in merged] == ["2026-01-01", "2027-01-01"]
    assert "cache_write_per_million" not in merged[0]


def test_a_stored_list_is_completed_from_the_bundled_list_for_the_same_period(monkeypatch):
    old = {k: v for k, v in ROW.items() if not k.startswith("cache_write")}
    monkeypatch.setattr(store, "_stored", lambda: {"rows": [dict(old), dict(old, model="claude-y", input_per_million=5.0)]})
    monkeypatch.setattr(store, "bundled", lambda: ([dict(ROW), dict(ROW, model="claude-y")], "2026-11-01"))
    current = {r["model"]: r for r in store.rows()}
    assert current["claude-x"]["cache_write_per_million"] == 3.75  # same three prices: same period
    assert "cache_write_per_million" not in current["claude-y"]  # different input price: left alone


def test_the_bundled_list_has_write_prices_and_kept_its_other_prices():
    bundled, _taken = store.bundled()
    anthropic = [r for r in bundled if r["vendor"] == "anthropic" and r.get("cache_write_per_million")]
    assert anthropic and all(r["cache_write_per_million"] > r["input_per_million"] for r in anthropic)


def test_a_write_price_change_keeps_every_older_price_period():
    from agent_dev.domain.usage_policy import call_cost

    history = [dict(ROW, valid_from=f"202{i}-01-01", input_per_million=float(i + 1)) for i in range(5)]
    oldest_call = {"provider": "anthropic_api", "model": "claude-x", "created_at": 1_590_000_000,  # 2020
                   "usage": {"input_tokens": 1_000_000, "output_tokens": 0}}  # fmt: skip
    history[0]["valid_from"] = "1970-01-01"
    before = call_cost(policy(price_catalog.valid_rows(history)), oldest_call)
    fresh = {k: v for k, v in dict(history[-1], cache_write_per_million=9.9).items() if k != "valid_from"}
    merged = price_catalog.merge(history, [fresh], "2027-01-01")
    assert len(merged) == 6 and call_cost(policy(merged), oldest_call) == before == (1.0, "estimated_auto")


def test_each_missing_write_rate_falls_back_to_the_input_price():
    hour_missing = dict(ROW, cache_write_1h_per_million=None)
    value = detail_cost(policy([hour_missing]), one("anthropic_api", input_reported=0, output=0, cache_read=0,
                                                   cache_write=1_000_000, ttl={"5m": 0, "1h": 1_000_000}), NOW)  # fmt: skip
    assert value["cost"] == pytest.approx(3.0)
    base_missing = dict(ROW, cache_write_per_million=None)
    value = detail_cost(policy([base_missing]), one("anthropic_api", input_reported=0, output=0, cache_read=0,
                                                   cache_write=2_000_000, ttl={"5m": 1_000_000, "1h": 1_000_000}), NOW)  # fmt: skip
    assert value["cost"] == pytest.approx(3.0 + 6.0)


def test_the_owner_price_book_takes_write_prices():
    from agent_dev.domain.errors import DomainError

    row = {"provider": "claude_cli", "model": "claude-x", "valid_from": "2020-01-01", "input_per_million": 1,
           "output_per_million": 1, "cache_write_per_million": 2, "cache_write_1h_per_million": 0}  # fmt: skip
    book = normalize_policy({"currency": "USD", "price_book": [row]})["price_book"]
    assert book[0]["cache_write_per_million"] == 2 and book[0]["cache_write_1h_per_million"] == 0
    plain = normalize_policy({"currency": "USD", "price_book": [{k: v for k, v in row.items() if not k.startswith("cache_write")}]})
    assert "cache_write_per_million" not in plain["price_book"][0]  # older profiles read the same
    for bad in (-1, "x", True):
        with pytest.raises(DomainError):
            normalize_policy({"currency": "USD", "price_book": [dict(row, cache_write_per_million=bad)]})
    detail = one("claude_cli", input_reported=0, output=0, cache_read=0, cache_write=1_000_000, ttl={"5m": 1_000_000, "1h": 0})
    value = detail_cost(policy(book=[row]), detail, NOW, cli_list=True)
    assert value["cost"] == pytest.approx(2.0) and value["parts"][0]["price_source"] == "owner"


def test_many_write_price_changes_never_drop_an_older_period():
    history = [dict(ROW, valid_from=f"202{i}-01-01", input_per_million=float(i + 1)) for i in range(5)]
    history[0]["valid_from"] = "1970-01-01"
    oldest_call = {"provider": "anthropic_api", "model": "claude-x", "created_at": 1_590_000_000,
                   "usage": {"input_tokens": 1_000_000, "output_tokens": 0}}  # fmt: skip
    merged = history
    for day in range(1, 12):
        fresh = {k: v for k, v in dict(history[-1], cache_write_per_million=float(day)).items() if k != "valid_from"}
        merged = price_catalog.merge(merged, [fresh], f"2027-01-{day:02d}")
    assert call_cost(policy(merged), oldest_call) == (1.0, "estimated_auto")
    last = [r for r in merged if r["input_per_million"] == 5.0]
    # Every write-price change keeps its own dates (no row is dropped inside a period).
    assert [r["cache_write_per_million"] for r in last] == [3.75, *map(float, range(1, 12))]
