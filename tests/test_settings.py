from agent_dev.config import settings


def test_masked_settings_round_trip_preserves_secrets(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, 'ENV_PATH', tmp_path/'.env')
    monkeypatch.setattr(settings, 'MCP_CONFIG_PATH', tmp_path/'.mcp.json')
    settings.set_env_vars({'API_KEY': 'original-secret'})
    settings.set_env_vars({'API_KEY': '****'})
    assert settings.read_env_pairs()['API_KEY'] == 'original-secret'
    settings.replace_mcp_servers({'tool': {'headers': {'Authorization': 'Bearer original-secret'}}})
    settings.replace_mcp_servers({'tool': {'headers': {'Authorization': '****'}}})
    assert settings.read_mcp_servers()['tool']['headers']['Authorization'] == 'Bearer original-secret'


def test_a_partly_masked_value_shown_back_keeps_the_stored_value():
    """T-153: a webhook URL is shown as "https://****"; saving the form unchanged must not
    replace the stored URL with that text. An edited value is saved as written."""
    from agent_dev.config.settings import preserve_masked

    stored = {"hook": "https://hooks.slack.com/services/T0123ABCD/B0456EFGH/" + "aBcD1234" * 3, "plain": "x"}
    assert preserve_masked({"hook": "https://****", "plain": "x"}, stored) == stored
    assert preserve_masked({"hook": "https://new.example/****x"}, stored)["hook"] == "https://new.example/****x"
    assert preserve_masked({"hook": "****"}, stored)["hook"] == stored["hook"]
    assert preserve_masked({"hook": "https://changed"}, stored)["hook"] == "https://changed"


def test_a_partly_masked_value_is_judged_in_linear_time():
    """T-153: the check is a plain scan, so a long value with several masks that does not match
    returns at once instead of backtracking."""
    import time

    from agent_dev.config.settings import _partly_masked

    assert _partly_masked("a****c****e", "abcde") and not _partly_masked("a****c****e", "ace")
    assert _partly_masked("****", "x") and not _partly_masked("ab****", "ab")
    assert _partly_masked("a********c", "abxc") and not _partly_masked("a********c", "abc")  # each mask stands for something
    assert _partly_masked("a****b****c", "axbyc") and not _partly_masked("a****b****c", "abbc")
    started = time.perf_counter()
    for masks in (2, 4, 50):
        value = "****".join(["a"] * (masks + 1)) + "b"
        assert not _partly_masked(value, "a" * 20000)
    assert time.perf_counter() - started < 1

