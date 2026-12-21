"""T-16 3/5: billing kind per tool (D-15) and cache-write prices in project settings."""

import json
import os
import shutil
import subprocess
import threading
from pathlib import Path

import pytest
import trust_helper
from conftest import browser_timeout
from test_reusable_workspace import workspace  # noqa: F401  (pytest fixture)

from agent_dev.domain.errors import DomainError
from agent_dev.domain.usage_policy import billing_kind, normalize_policy, with_auto_prices

ROW = {"provider": "codex_cli", "model": "gpt-x", "input_per_million": 1, "output_per_million": 2}


def test_billing_choices_are_validated_and_only_kept_when_given():
    policy = normalize_policy({"billing": {"codex_cli": "metered", "openai_api": "subscription"}})
    assert policy["billing"] == {"codex_cli": "metered", "openai_api": "subscription"}
    assert "billing" not in normalize_policy({"currency": "USD", "price_book": [ROW]})
    for bad in ({"codex_cli": "free"}, {"Bad Name": "metered"}, ["codex_cli"], {f"tool_{i}": "metered" for i in range(31)}):
        with pytest.raises(DomainError):
            normalize_policy({"billing": bad})


def test_the_default_kind_and_explicit_choices():
    assert billing_kind(None, "claude_cli") == "subscription"
    assert billing_kind(None, "openai_api") == "metered"
    assert billing_kind(None, "mystery") == "metered"
    priced = normalize_policy({"price_book": [ROW]})
    assert billing_kind(priced, "codex_cli") == "metered"  # priced by hand: counted in budgets as before
    assert billing_kind(priced, "claude_cli") == "subscription"
    chosen = normalize_policy({"price_book": [ROW], "billing": {"codex_cli": "subscription", "openai_api": "subscription"}})
    assert billing_kind(chosen, "codex_cli") == "subscription" and billing_kind(chosen, "openai_api") == "subscription"
    before = json.dumps(chosen, sort_keys=True)
    billing_kind(chosen, "codex_cli")
    assert json.dumps(chosen, sort_keys=True) == before  # reading never changes the policy


def test_a_billing_only_policy_still_reads_as_no_cost_settings():
    from agent_dev.domain.usage_policy import estimate

    only = with_auto_prices(normalize_policy({"billing": {"codex_cli": "metered"}}), [])
    assert only is not None
    auto_only = with_auto_prices(normalize_policy({"billing": {"codex_cli": "metered"}}),
                                 [{"vendor": "openai", "model": "m", "valid_from": "1970-01-01", "input_per_million": 1.0,
                                   "cached_input_per_million": None, "output_per_million": 1.0}])  # fmt: skip
    assert auto_only["automatic_only"] is True
    assert estimate(auto_only, [{"provider": "codex_cli", "model": "x", "usage": {}}])["configured"] is False


def test_settings_round_trip_keeps_billing_and_write_prices(workspace):  # noqa: F811
    from agent_dev.adapters.project_setup import ProjectSetup

    setup = ProjectSetup(workspace)
    settings = setup.read()
    settings["usage_policy"] = {"billing": {"codex_cli": "metered"},
                                "price_book": [dict(ROW, cache_write_per_million=2.5)]}  # fmt: skip
    saved = setup.save(settings)
    policy = saved["settings"]["usage_policy"]
    assert policy["billing"] == {"codex_cli": "metered"} and policy["price_book"][0]["cache_write_per_million"] == 2.5
    settings = setup.read()
    settings["usage_policy"] = {"billing": {"codex_cli": "subscription"}}
    assert setup.save(settings)["settings"]["usage_policy"]["billing"] == {"codex_cli": "subscription"}  # billing alone is kept
    settings = setup.read()
    settings["usage_policy"] = None
    assert setup.save(settings)["settings"].get("usage_policy") is None  # explicit removal still works


def test_billing_settings_in_a_browser(workspace, tmp_path, monkeypatch):  # noqa: F811
    module = os.environ.get("AGENT_DEV_TEST_PLAYWRIGHT_MODULE")
    executable = os.environ.get("AGENT_DEV_TEST_BROWSER_EXECUTABLE")
    if not module or not executable or not shutil.which("node"):
        pytest.skip("Opt in to installed Playwright/browser; no installation.")
    monkeypatch.setenv("DEVROSTER_HOME", str(tmp_path / "app-home"))
    from agent_dev.ui.studio_server import make_server

    trust_helper.trust(workspace)
    server = make_server(workspace, port=0)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        result = subprocess.run(
            ["node", str(Path(__file__).with_name("billing_settings_browser.cjs")), module, executable,
             f"http://127.0.0.1:{server.server_port}"],
            capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=browser_timeout(120), check=False,
        )  # fmt: skip
        assert result.returncode == 0, result.stdout + result.stderr
    finally:
        server.shutdown()
        server.studio.close()
        server.server_close()
        thread.join(timeout=5)


def test_billing_only_reads_as_no_cost_settings_even_without_a_price_list():
    from agent_dev.domain.usage_policy import estimate

    calls = [{"provider": "codex_cli", "model": "x", "usage": {"input_tokens": 1, "output_tokens": 1}}]
    without = estimate(with_auto_prices(None, []), calls)
    billing_only = estimate(with_auto_prices(normalize_policy({"billing": {"codex_cli": "metered"}}), []), calls)
    assert without["configured"] is False and billing_only["configured"] is False
    assert billing_only["known_cost"] == without["known_cost"]
