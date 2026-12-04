"""The daily cap on pay-per-use AI cost (T-72): stored only when set, read live, stops new calls."""

import json

import pytest
from test_budget_pause import GRAPH, PRICE, Runner, runtime_with

from agent_dev.adapters import daily_spend
from agent_dev.adapters.task_queries import TaskQueries
from agent_dev.domain import daily_cap
from agent_dev.domain.errors import DomainError
from agent_dev.domain.usage_policy import normalize_policy, with_auto_prices, without_daily_cap


def set_cap(runtime, value):
    """Save the project's cap the way the settings screen does (a new profile version)."""
    row = runtime.store.db.rows("SELECT version FROM projects WHERE id='P'")[0]
    profile = json.loads(runtime.store.db.rows(
        "SELECT content_json FROM project_profile_versions WHERE project_id='P' ORDER BY version DESC LIMIT 1")[0]["content_json"])
    profile["usage_policy"]["daily_cap"] = value
    runtime.store.revise_profile("P", profile, row["version"])


# ---- the setting ------------------------------------------------------------------------------


def test_the_cap_is_stored_only_when_set_and_checked():
    assert "daily_cap" not in normalize_policy({"price_book": PRICE})  # profiles keep their bytes
    assert normalize_policy({"daily_cap": 5})["daily_cap"] == 5.0
    for wrong in (0, -1, 2_000_000_000, "10", True):
        with pytest.raises(DomainError):
            normalize_policy({"daily_cap": wrong})
    with pytest.raises(DomainError, match="환율"):
        normalize_policy({"currency": "KRW", "daily_cap": 10000})  # the USD list needs a rate
    assert normalize_policy({"currency": "KRW", "exchange_rate": 1400, "daily_cap": 10000})["daily_cap"] == 10000.0


def test_a_snapshot_never_keeps_the_cap_and_a_cap_alone_is_no_cost_setting():
    only = normalize_policy({"daily_cap": 3})
    assert without_daily_cap(only) is None  # nothing else was set: the task reads "no cost settings"
    kept = without_daily_cap(normalize_policy({"daily_cap": 3, "estimated_budget": 5.0}))
    assert "daily_cap" not in kept and kept["estimated_budget"] == 5.0
    assert without_daily_cap({"currency": "USD"}) == {"currency": "USD"}
    assert with_auto_prices(only, [])["automatic_only"] is True


def test_the_days_total_counts_pay_per_use_only_and_converts():
    cap = {"cap": 10.0, "currency": "KRW", "exchange_rate": 1000.0}
    kinds = {"metered": {"USD": 0.004, "KRW": 3.0}, "previous": {"KRW": 2.0}, "subscription": {"USD": 99.0}}
    result = daily_cap.total(kinds, {"metered": 2, "subscription": 5}, cap)
    assert result == {"spent": 9.0, "unknown_calls": 2, "unconverted_calls": 0, "reached": False}
    assert daily_cap.total({"metered": {"EUR": 1.0}}, {}, cap)["unconverted_calls"] == 1
    assert daily_cap.total({"metered": {"KRW": 10.0}}, {}, cap)["reached"] is True


# ---- tasks ------------------------------------------------------------------------------------


@pytest.mark.parametrize("graph", [None, GRAPH], ids=["phases", "workflow-graph"])
def test_a_task_stops_at_the_cap_and_a_resume_stops_again_until_it_is_raised(tmp_path, graph):
    runtime = runtime_with(tmp_path, {"price_book": PRICE, "daily_cap": 2.0}, graph)
    assert "daily_cap" not in json.dumps(runtime.store.snapshot("T")["resolved"].get("usage_policy") or {})
    runner = Runner()
    first = runtime.execute("T", "run-1", runner=runner)
    assert first["state"] == "blocked" and len(runner.calls) == 2  # 2.0 USD spent today
    assert "DAILY_CAP" in [row["code"] for row in TaskQueries(runtime.root).explain("T")["reasons"]]
    again = runtime.execute("T", "run-2", runner=runner)
    assert again["state"] == "blocked" and len(runner.calls) == 2  # never approved past it (U3)
    assert not runtime.store.db.rows("SELECT 1 FROM events WHERE aggregate_id='T' AND kind='BudgetPauseApproved'")
    set_cap(runtime, 10.0)
    resumed = runtime.execute("T", "run-3", runner=runner)
    assert resumed["state"] != "blocked" and len(runner.calls) == 3


def test_a_cap_set_after_approval_applies_to_the_task(tmp_path):
    runtime = runtime_with(tmp_path, {"price_book": PRICE})  # approved without a cap
    set_cap(runtime, 1.0)
    runner = Runner()
    assert runtime.execute("T", "run-1", runner=runner)["state"] == "blocked" and len(runner.calls) == 1


def test_a_cap_that_cannot_be_read_stops_instead_of_passing(tmp_path):
    runtime = runtime_with(tmp_path, {"price_book": PRICE})
    set_cap(runtime, "lots")  # saved around the checks (an older CLI)
    runner = Runner()
    result = runtime.execute("T", "run-1", runner=runner)
    assert result["state"] == "blocked" and result["reason"] == "DAILY_CAP" and runner.calls == []


def test_without_a_cap_nothing_changes(tmp_path):
    runtime = runtime_with(tmp_path, {"price_book": PRICE})
    runner = Runner()
    assert runtime.execute("T", "run-1", runner=runner)["state"] != "blocked" and len(runner.calls) == 3
    assert daily_spend.for_workspace(runtime.root).today() is None


def test_todays_spend_matches_what_ran_and_the_cap_project_is_the_settings_one(tmp_path):
    runtime = runtime_with(tmp_path, {"price_book": PRICE, "daily_cap": 50.0})
    runtime.execute("T", "run-1", runner=Runner())
    day = daily_spend.for_workspace(runtime.root).today()
    assert day["spent"] == 3.0 and day["cap"] == 50.0 and not day["reached"] and day["project_id"] == "P"
    runtime.store.register_project("Q", "Other", {"usage_policy": {"daily_cap": 1.0}})
    # Two projects and no workspace setting: the smaller cap (the safe side).
    assert daily_spend.cap_setting(runtime.store.db)["project_id"] == "Q"
    assert daily_spend.cap_setting(runtime.store.db, marker_project="P")["cap"] == 50.0  # the marker's project
    with runtime.store.db.transaction() as connection:
        connection.execute("INSERT INTO workspace_settings(id,revision,settings_json) VALUES(1,1,?)",
                           (json.dumps({"project_id": "P"}),))  # fmt: skip
    assert daily_spend.cap_setting(runtime.store.db)["project_id"] == "P"


def test_a_pending_call_is_counted_once(tmp_path):
    runtime = runtime_with(tmp_path, {"price_book": PRICE, "daily_cap": 50.0})
    runtime.execute("T", "run-1", runner=Runner())
    spend = daily_spend.for_workspace(runtime.root)
    attempt = json.loads(runtime.store.db.rows(
        "SELECT payload_json FROM events WHERE kind='RunnerUsage' LIMIT 1")[0]["payload_json"])["attempt_id"]
    saved = {"call_id": attempt, "provider": "codex_cli", "model": "gpt-x",
             "usage": {"input_tokens": 600_000, "output_tokens": 400_000}}  # fmt: skip
    fresh = dict(saved, call_id="new-call")
    assert spend.today("T", [saved])["spent"] == 3.0  # already saved: not twice
    assert spend.today("T", [fresh])["spent"] == 4.0


# ---- Studio, deliverables, drift --------------------------------------------------------------


def test_the_studio_gate_refuses_once_the_cap_is_reached(tmp_path):
    runtime = runtime_with(tmp_path, {"price_book": PRICE, "daily_cap": 2.0})
    gate = daily_spend.studio_gate(runtime.root)
    gate()  # nothing spent yet
    runtime.execute("T", "run-1", runner=Runner())
    with pytest.raises(daily_spend.DailyCapReached, match="하루 상한"):
        gate()


def test_a_spec_keeps_what_was_written_before_the_cap(monkeypatch):
    from agent_dev.adapters import studio_generation as generation

    calls = []

    def call(kind, data):
        calls.append(kind)
        if kind == "spec_requirements":
            return {"requirements": [], "screens": [], "questions": []}
        if len(calls) > 2:
            raise daily_spend.DailyCapReached()
        return {"documents": {}}

    monkeypatch.setattr(generation, "validate_core", lambda core, brief: None)
    monkeypatch.setattr(generation, "validate_documents", lambda value, names: {n: "본문" for n in names})
    result = generation.staged_specs({"brief": "b"}, call)
    assert result["daily_cap"] is True and result["failed_documents"]
    assert calls.count("spec_documents") == 2  # after the cap, the other groups are not called
    with pytest.raises(daily_spend.DailyCapReached):
        generation.staged_specs({"brief": "b"}, lambda kind, data: (_ for _ in ()).throw(daily_spend.DailyCapReached()))


def test_the_cap_message_is_shown_as_it_is():
    from agent_dev.adapters import studio_generation as generation

    assert generation.failure_message(daily_spend.DailyCapReached(), False) == daily_spend.REACHED


def test_the_usage_page_shows_today_against_the_cap(tmp_path):
    from agent_dev.adapters import usage_dashboard

    runtime = runtime_with(tmp_path, {"price_book": PRICE})
    assert usage_dashboard.summary(runtime.root)["daily_cap"] == {"state": "none"}
    set_cap(runtime, 2.0)
    runtime.execute("T", "run-1", runner=Runner())
    day = usage_dashboard.summary(runtime.root)["daily_cap"]
    assert day["state"] == "set" and day["spent"] == 2.0 and day["reached"] and day["unreadable_tasks"] == 0
    set_cap(runtime, "lots")
    assert usage_dashboard.summary(runtime.root)["daily_cap"] == {"state": "unreadable"}


def test_task_usage_shows_today_only_when_asked(tmp_path):
    runtime = runtime_with(tmp_path, {"price_book": PRICE, "daily_cap": 50.0})
    runtime.execute("T", "run-1", runner=Runner())
    queries = TaskQueries(runtime.root)
    assert "daily" not in queries.usage("T")  # task screens poll this: no day report there
    day = queries.usage("T", daily=True)["daily"]
    assert day["state"] == "set" and day["spent"] == 3.0 and day["cap"] == 50.0


# ---- review fixes (Codex, 2026-12-03) ---------------------------------------------------------


def test_a_studio_gate_that_cannot_read_the_db_stops(monkeypatch, tmp_path):
    import sqlite3

    class Broken:
        def today(self):
            raise sqlite3.OperationalError("database is locked")

    monkeypatch.setattr(daily_spend, "for_workspace", lambda root, clock: Broken())
    with pytest.raises(daily_spend.DailyCapReached) as stopped:
        daily_spend.studio_gate(tmp_path)()
    assert str(stopped.value) == daily_spend.DB_UNREADABLE  # says it is the DB, not the cap setting

    def unreadable(root, clock):
        raise PermissionError("no access")

    monkeypatch.setattr(daily_spend, "for_workspace", unreadable)
    with pytest.raises(daily_spend.DailyCapReached, match="읽지 못해"):
        daily_spend.studio_gate(tmp_path)()


def test_caps_in_different_currencies_compare_in_usd(tmp_path):
    runtime = runtime_with(tmp_path, {"price_book": PRICE, "daily_cap": 10.0})  # 10 USD
    runtime.store.register_project("Q", "Other", {"usage_policy": {
        "currency": "KRW", "exchange_rate": 1400, "daily_cap": 1000}})  # fmt: skip  # about 0.71 USD
    assert daily_spend.cap_setting(runtime.store.db)["project_id"] == "Q"


def test_a_cleared_cap_null_is_no_cap(tmp_path):
    runtime = runtime_with(tmp_path, {"price_book": PRICE, "daily_cap": 1.0})
    set_cap(runtime, None)  # the CLI clears the cap with null
    runner = Runner()
    assert runtime.execute("T", "run-1", runner=runner)["state"] != "blocked" and len(runner.calls) == 3


def test_older_studio_records_count_at_the_current_price_book(tmp_path, monkeypatch):
    runtime = runtime_with(tmp_path, {"price_book": PRICE, "daily_cap": 1.5})
    old = {"studio_id": "S", "policy_key": daily_spend.STUDIO_POLICY, "priced": None, "created_at": 4e9,
           "payload": {"attempt_id": "studio-1", "phase_id": "studio:spec", "provider": "codex_cli",
                       "usage": {"input_tokens": 600_000, "output_tokens": 400_000},
                       "selection": {"model": "gpt-x"}, "purpose": "studio"}}  # fmt: skip
    monkeypatch.setattr(daily_spend, "studio_usage", lambda path, since: ([old, dict(old, payload=dict(
        old["payload"], attempt_id="studio-2"))], {}))  # fmt: skip
    day = daily_spend.for_workspace(runtime.root).today()
    assert day["spent"] == 2.0 and day["reached"]  # as /usage prices them, not "cost not known"


def test_one_broken_snapshot_counts_as_unknown_without_stopping_everything(tmp_path, monkeypatch):
    runtime = runtime_with(tmp_path, {"price_book": PRICE, "daily_cap": 50.0})
    runtime.execute("T", "run-1", runner=Runner())

    def broken(self, task_id):
        raise json.JSONDecodeError("bad", "{", 1)  # snapshots are immutable in the DB; read it broken

    monkeypatch.setattr(daily_spend.WorkflowRepository, "snapshot", broken)
    day = daily_spend.for_workspace(runtime.root).today()
    assert day["unreadable_tasks"] == ["T"] and day["spent"] == 0.0 and day["unknown_calls"] == 3


# ---- review fixes, round 2 (Codex, 2026-12-03) ------------------------------------------------


def test_a_cost_in_another_currency_counts_with_its_own_rate():
    cap = {"cap": 1.0, "currency": "USD", "exchange_rate": None}
    kinds = {"metered": {"KRW": 14_000.0}}
    assert daily_cap.total(kinds, {}, cap)["unconverted_calls"] == 1  # no rate: said, not dropped silently
    counted = daily_cap.total(kinds, {}, cap, daily_cap.rates_of([{"currency": "KRW", "exchange_rate": 1400}]))
    assert counted["spent"] == 10.0 and counted["reached"] and counted["unconverted_calls"] == 0
    rates = daily_cap.rates_of([{"currency": "KRW", "exchange_rate": 1400}, {"currency": "KRW", "exchange_rate": 1300},
                                {"currency": "USD"}, None])  # fmt: skip
    assert rates == {"KRW": 1300}  # the smaller rate counts more: the safe side
    euro = {"cap": 20000.0, "currency": "KRW", "exchange_rate": 1400.0}
    assert daily_cap.total({"metered": {"EUR": 10.0}}, {}, euro, {"EUR": 0.5})["spent"] == 28000.0


def test_a_state_db_that_cannot_be_opened_stops_the_studio_gate(tmp_path, monkeypatch):
    from agent_dev.domain.errors import ErrorCode

    runtime = runtime_with(tmp_path, {"price_book": PRICE, "daily_cap": 5.0})

    def newer(*args, **kwargs):
        raise DomainError(ErrorCode.INVALID_INPUT, "schema is newer than this app")

    monkeypatch.setattr(daily_spend, "Database", newer)
    with pytest.raises(daily_spend.DailyCapReached) as stopped:
        daily_spend.studio_gate(runtime.root)()
    assert str(stopped.value) == daily_spend.DB_UNREADABLE
    assert daily_spend.today_view(runtime.root) == {"state": "unreadable"}


# ---- review fixes, round 3 (Codex, 2026-12-03) ------------------------------------------------


def test_a_workspace_marker_that_cannot_be_read_stops_the_gate(tmp_path, monkeypatch):
    from agent_dev.domain.errors import ErrorCode

    def damaged(root):
        raise DomainError(ErrorCode.INVALID_INPUT, "workspace.json is damaged")

    monkeypatch.setattr(daily_spend.workspace_locator, "workspace_locations", damaged)
    with pytest.raises(daily_spend.DailyCapReached) as stopped:
        daily_spend.studio_gate(tmp_path)()
    assert str(stopped.value) == daily_spend.DB_UNREADABLE


def test_a_studio_cost_in_won_counts_with_the_rate_it_was_priced_with(tmp_path, monkeypatch):
    runtime = runtime_with(tmp_path, {"price_book": PRICE, "daily_cap": 1.0})  # 1 USD, nothing else today
    won = {"studio_id": "S", "policy_key": daily_spend.STUDIO_POLICY, "created_at": 4e9,
           "priced": {"cost": 14_000.0, "currency": "KRW", "reason": "priced", "basis": 2, "billing": "metered",
                      "parts": [{"kind": "metered", "provider": "anthropic_api", "model": "m", "reason": "priced",
                                 "flags": [], "cost": 14_000.0}], "exchange_rate": 1400.0},
           "payload": {"attempt_id": "studio-1", "phase_id": "studio:spec", "provider": "anthropic_api",
                       "usage": {"input_tokens": 1, "output_tokens": 1}, "selection": {"model": "m"},
                       "purpose": "studio"}}  # fmt: skip
    monkeypatch.setattr(daily_spend, "studio_usage", lambda path, since: ([won], {}))
    day = daily_spend.for_workspace(runtime.root).today()
    assert day["spent"] == 10.0 and day["reached"] and day["unconverted_calls"] == 0


# ---- review fixes, round 4 (Codex, 2026-12-03) ------------------------------------------------


def test_a_registered_workspace_whose_state_db_is_gone_stops(tmp_path, monkeypatch):
    runtime = runtime_with(tmp_path, {"price_book": PRICE, "daily_cap": 5.0})
    locations = daily_spend.workspace_locator.workspace_locations(runtime.root)
    monkeypatch.setattr(daily_spend.workspace_locator, "metadata", lambda root: {"project_id": "P"})
    present = daily_spend._present
    monkeypatch.setattr(daily_spend, "_present", lambda path: path != locations.state_db and present(path))  # lost
    with pytest.raises(daily_spend.DailyCapReached) as stopped:
        daily_spend.studio_gate(runtime.root)()
    assert str(stopped.value) == daily_spend.DB_UNREADABLE
    monkeypatch.setattr(daily_spend.workspace_locator, "metadata", lambda root: None)
    assert daily_spend.for_workspace(runtime.root) is None  # before its first project: no DB, no cap


def test_a_studio_db_that_cannot_be_reached_is_not_counted_as_none(tmp_path, monkeypatch):
    runtime = runtime_with(tmp_path, {"price_book": PRICE, "daily_cap": 5.0})
    original = daily_spend.Path.stat

    def refused(self, *args, **kwargs):
        if self.name == "studio.db" or "studio" in self.parts:
            raise PermissionError("no access")
        return original(self, *args, **kwargs)

    monkeypatch.setattr(daily_spend.Path, "stat", refused)
    spend = daily_spend.DailySpend(runtime.store.db, tmp_path / "studio" / "studio.db")
    with pytest.raises(daily_spend.DailyCapUnreadable):
        spend.today()
    assert daily_spend.studio_usage(None, 0) == ([], {})
    assert daily_spend.studio_usage(tmp_path / "missing.db", 0) == ([], {})  # truly absent: none yet


@pytest.mark.parametrize("stored", ["[]", "{not json", "null"])
def test_a_workspace_setting_that_cannot_be_read_is_unreadable_not_no_cap(tmp_path, stored):
    """T-116: which project's cap applies cannot be told, so the approval screen warns (as the gate stops)."""
    runtime = runtime_with(tmp_path, {"price_book": PRICE, "daily_cap": 5.0})
    with runtime.store.db.transaction() as connection:
        connection.execute("INSERT INTO workspace_settings(id,revision,settings_json) VALUES(1,1,?)", (stored,))
    with pytest.raises(daily_spend.DailyCapUnreadable):
        daily_spend.cap_setting(runtime.store.db)
    assert daily_spend.today_view(runtime.root) == {"state": "unreadable"}
