"""Execution view model (EX-01): stages, current selection, timeline cursor, cost."""

import json
import subprocess
import sys
from pathlib import Path

import pytest

from agent_dev.adapters import execution_view
from agent_dev.adapters.workflow_runtime import WorkflowRuntime
from agent_dev.domain import task_reasons
from agent_dev.domain.contracts import PhaseResult

POLICY = {
    "currency": "USD",
    "alert_thresholds": [0.5, 0.9],
    "estimated_budget": 1.0,
    "price_book": [{"provider": "codex_cli", "model": "gpt-x", "input_per_million": 1.0, "cached_input_per_million": 0.1, "output_per_million": 1.0}],
}


def git(root, *args):
    subprocess.run(["git", "-C", str(root), *args], check=True, capture_output=True)


class Runner:
    def __init__(self, usage):
        self.usage = usage

    def execute(self, request):
        root = Path(json.loads(request.context)["repositories"]["source"]["worktree"])
        (root / "source.txt").write_text("implemented", encoding="utf-8")
        return PhaseResult(
            '```json\n{"handoff_status":"pass","summary":"private notes stay out"}\n```',
            provider="codex_cli",
            usage=self.usage,
            selection={"model": "gpt-x", "effort": "medium", "reason": "standard task", "private_reasoning": "chain-of-thought-marker"},
        )


@pytest.fixture
def runtime(tmp_path):
    source = tmp_path / "source"
    source.mkdir()
    (source / "source.txt").write_text("base", encoding="utf-8")
    git(source, "init", "-q")
    git(source, "add", "-A")
    git(source, "-c", "user.name=T", "-c", "user.email=t@example.test", "commit", "-qm", "base")
    root = tmp_path / "app"
    (root / "config").mkdir(parents=True)
    (root / "config/runtime.json").write_text(json.dumps({"orchestrator_v2": {"execute": True}}), encoding="utf-8")
    runtime = WorkflowRuntime(root)
    runtime.store.register_project(
        "P",
        "Project",
        {
            "repositories": {"source": {"path": str(source), "allowed_paths": ["source.txt"]}},
            "phases": [{"id": "developer", "capabilities": ["code.write"]}],
            "verification": {"commands": [{"name": "unit", "repository": "source", "command": [sys.executable, "-c", "print(1)"]}], "required_gates": ["unit"]},
            "usage_policy": POLICY,
        },
    )
    runtime.store.design("P", "D", "## Scope\nS\n## Acceptance\nA\n## Constraints\nC")
    runtime.store.approve("design", "D", 1, "user")
    runtime.store.create_plan("P", "PLAN", "D", 1, [{"id": "T", "title": "Execution task"}])
    runtime.store.approve("plan", "PLAN", 1, "user")
    runtime.store.create_snapshot("T", runtime.resolve_snapshot("T"))
    return runtime


def test_view_before_execution_has_no_fabricated_progress(runtime):
    data = execution_view.view(runtime.root, "T")
    assert data["stages"]["total"] == 1 and data["stages"]["not_started"] == 1
    assert data["current"]["recorded"] is False and data["current"]["model"] is None
    assert data["cost"]["known_calls"] == 0 and data["cost"]["unknown_calls"] == 0
    assert data["terminal"] is False and data["poll"]["active_ms"] == 3000


def test_recorded_selection_cost_threshold_and_cursor(runtime):
    runtime.execute("T", "run-once", runner=Runner({"input_tokens": 600_000, "cached_input_tokens": 100_000, "output_tokens": 50_000}))
    data = execution_view.view(runtime.root, "T")
    assert data["stages"]["passed"] == 1
    assert data["current"]["model"] == "gpt-x" and data["current"]["effort"] == "medium"
    assert data["cost"]["known_calls"] == 1
    assert data["cost"]["known_cost"] == pytest.approx((500_000 * 1 + 100_000 * 0.1 + 50_000 * 1) / 1e6)
    text = json.dumps(data, ensure_ascii=False)
    assert "private notes" not in text and "chain-of-thought-marker" not in text
    events = [e["kind"] for e in data["timeline"]]
    assert "RunnerUsage" in events and events.count("UsageThresholdReached") == 1
    cursor = data["cursor"]
    again = execution_view.view(runtime.root, "T", cursor=cursor)
    assert again["timeline"] == [] and again["cursor"] == cursor
    assert again["current"]["model"] == "gpt-x" and again["current"]["reason"] == "standard task"
    assert runtime.store.record_usage_thresholds("T", POLICY) == []


def test_unmeasured_usage_is_unknown_not_zero(runtime):
    runtime.execute("T", "run-once", runner=Runner({}))
    data = execution_view.view(runtime.root, "T")
    assert data["cost"]["known_calls"] == 0 and data["cost"]["unknown_calls"] == 1
    assert data["cost"]["reasons"] == {"usage_unknown": 1}
    measurement = {m["metric"]: m for m in data["usage"]["measurements"]}
    assert measurement["input_tokens"]["value"] is None


def test_invalid_cursor_and_missing_task_are_rejected(runtime):
    from agent_dev.domain.errors import DomainError

    with pytest.raises(DomainError):
        execution_view.view(runtime.root, "T", cursor=-1)
    with pytest.raises(DomainError):
        execution_view.view(runtime.root, "missing")


def test_next_actions_pass_the_explain_wording_on():
    # explain() words every reason and action from domain.task_reasons (T-107 D7).
    rows = [{"code": "VERIFICATION_PENDING", "message": "x", "action": "y"}, {"code": "CUSTOM", "message": "raw", "action": "raw action"}]
    assert execution_view.next_actions(rows, "T-1") == rows


def test_every_reason_is_korean_with_an_action_for_the_task():
    from audit_scan import is_english

    for code, (message, action) in task_reasons.REASONS.items():
        said, todo = task_reasons.text(code, "T-1")
        assert said == message and not is_english(message) and not is_english(todo), code
        assert "{" not in todo and ("{task}" not in action or "T-1" in todo), code
    for idle in (task_reasons.IDLE_TERMINAL, task_reasons.IDLE_RUNNING, task_reasons.IDLE_READY, task_reasons.POLICY_ACTION):
        assert not is_english(idle)
    assert task_reasons.dependencies(["A", "B"]) == "선행 작업이 끝나지 않았습니다(A, B)."


def test_redaction_masks_tokens_but_not_words_ending_in_sk():
    from agent_dev.domain.content import redact

    assert redact("task-verify-1791720712817211000") == "task-verify-1791720712817211000"
    assert redact("risk-assessment-module-v2") == "risk-assessment-module-v2"
    assert redact("key=sk-abcdefghijklmnop end") == "key=**** end"
    assert redact("Bearer sk-proj-ABCDEFGHIJKLMNOP") == "Bearer ****"
    assert redact('"ghp_ABCDEFGHIJKLMNOPQR"') == '"****"'
    assert redact("sk-abcdefghijklmnop") == "****"


# Built from parts so the commit-time secret scan does not flag test values.
_KEYS = {
    "aws": "AKIA" + "QWERTYUIOPASDFGH",
    "aws-session": "ASIA" + "QWERTYUIOPASDFGH",
    "slack-bot": "xoxb-" + "1765367248-1987469832-pdFZKVeTuE8sk7oO",
    "slack-refresh": "xoxe.xoxp-" + "1-Mi0yLTE3NjUzNjcyNDgx",
    "slack-app": "xapp-" + "1-A0123BCDEF-1234567890-abcdef",
    "github-fine": "github" + "_pat_" + "11ABCDEFG0123456789_abcdefghij",
    "gitlab": "glpat-" + "abcdefghij0123456789",
    "gitlab-runner": "glrt-" + "abcdefghij0123456789",
    "slack-cookie": "xoxd-" + "Abc%2Fdef%2Bghi0123456789jkl",
    "stripe-webhook": "whsec_" + "abcdefghijklmnop12345678",
    "google": "AIza" + "SyA1234567890abcdefghijklmnopqrstuv",
    "stripe-live": "sk_live_" + "abcdefghijklmnop1234",
    "stripe-restricted": "rk_live_" + "abcdefghijklmnop1234",
}


@pytest.mark.parametrize("name", sorted(_KEYS))
def test_redaction_masks_more_key_formats(name):
    import json as _json

    from agent_dev.domain.content import redact

    key = _KEYS[name]
    for text in (key, f"token={key} end", _json.dumps("line\n" + key), "q=%22" + key + "%22"):
        assert key not in redact(text), text


def test_redaction_keeps_placeholders_examples_and_lookalikes():
    from agent_dev.domain.content import redact

    for text in (
        "AKIA" + "IOSFODNN7EXAMPLE",  # AWS's documented example key
        "AKIA" + "QWERTYUIOPASDFGHJ",  # one character too long for a key id
        "MAKIA" + "QWERTYUIOPASDFGH",  # not at a word start
        "AKIA" + "0123456789ABCDEF",  # 0, 1, 8, 9 are not base32: not an AWS key id
        "xoxb-your-token",
        "xoxb-…",
        "xoxb-fixture-secret",
        "sk_test_" + "abcdefghijklmnop1234",  # Stripe test keys are not matched
        "github" + "_pat_short",
        "AIza" + "short",
    ):
        assert redact(text) == text, text


def test_redaction_masks_slack_webhook_paths_plain_and_json_escaped():
    import json as _json

    from agent_dev.domain.content import redact

    path = "T0123ABCD/B0456EFGH/" + "aBcD1234" * 3
    for kind in ("services", "workflows", "triggers"):
        url = "https://hooks.slack.com/" + kind + "/" + path
        assert redact(url) == "https://****"
        assert redact(url.upper().replace(path.upper(), path)) == "HTTPS://****"
        assert path.split("/")[-1] not in redact(_json.dumps(url).replace("/", "\\/"))
    placeholder = "https://hooks.slack.com/services/T00000000/B00000000/" + "X" * 24
    assert redact(placeholder) == placeholder  # Slack's documented example


def test_a_registered_value_inside_a_key_masks_the_whole_key():
    """T-153: masking the registered part first used to break the key's shape, leaving the rest."""
    import json as _json

    from agent_dev.domain.content import redact

    key = _KEYS["slack-bot"]
    for part in ("1987469832", "pdFZK", key[:9]):
        masked = redact(f"token={key} end", (part,))
        assert masked == "token=**** end", (part, masked)
    glued = "REGVAL" + _KEYS["stripe-live"]  # a key right after a registered value
    assert _KEYS["stripe-live"][8:] not in redact(glued, ("REGVAL",))
    placeholder = "glpat-" + "x" * 20  # a placeholder in text that also holds a registered value
    assert redact("reg=REGVAL " + placeholder, ("REGVAL",)) == "reg=**** " + placeholder
    gitlab = _KEYS["gitlab"]
    nested = _json.dumps(_json.dumps({"x": "x=" + gitlab}))  # a key inside an escaped JSON literal
    for part in ("lpat-abcdef", "0123456"):
        masked = redact(nested, (part,))
        assert "abcdefghij" not in masked and "0123456789" not in masked, (part, masked)


def test_placeholders_of_the_newer_formats_stay_but_the_earlier_formats_still_mask():
    from agent_dev.domain.content import redact

    for text in ("glpat-" + "x" * 20, "xoxb-" + "0" * 10 + "-" + "0" * 10 + "-" + "x" * 12, "AKIA" + "X" * 16,
                 "github" + "_pat_" + "x" * 30):  # fmt: skip
        assert redact(text) == text, text
    for text in ("ghp_" + "a" * 30, "sk-" + "a" * 24):
        assert redact(text) == "****", text
    for key in (_KEYS["gitlab"], _KEYS["slack-bot"]):  # a real key with padding after it
        for padding in ("x" * 16, "-" + "x" * 16, "X" * 16):
            assert key not in redact(key + padding), key + padding
    assert _KEYS["aws"] not in redact(_KEYS["aws"] + "-" + "X" * 16)  # a key id has a fixed length


def test_webhook_paths_are_masked_url_encoded_and_escaped_twice():
    import json as _json

    from agent_dev.domain.content import redact

    path = "T0123ABCD/B0456EFGH/" + "aBcD1234" * 3
    url = "https://hooks.slack.com/services/" + path
    encoded = url.replace(":", "%3A").replace("/", "%2F")
    for text in (encoded, encoded.replace("%2F", "%2f"), _json.dumps(_json.dumps(url).replace("/", "\\/"))):
        assert "aBcD1234aBcD" not in redact(text), text


def test_a_slack_cookie_stops_before_url_encoded_punctuation():
    from agent_dev.domain.content import redact

    cookie = "xoxd-" + "Abc%2Fdef%2Bghi0123456789jkl"
    assert redact("c=" + cookie + "%22%26next=1") == "c=****%22%26next=1"
    for stop in ("%3Dv", "%20v", "%3Bv", "%2Cv"):
        assert redact("c=" + cookie + stop) == "c=****" + stop, stop


def test_redaction_masks_tokens_after_escapes_and_encodings():
    import json as _json

    from agent_dev.domain.content import redact

    token = "sk-proj-ABCDEFGHIJKLMNOP"
    for text in (
        _json.dumps("line\n" + token),  # JSON-escaped newline
        _json.dumps("tab\t" + token),
        repr("log\n" + token),  # Python repr in test logs
        "key%3D" + token,  # URL-encoded '='
        "q=%22" + token + "%22",  # URL-encoded quotes
        '{"k":"\\u0022' + token + '"}',
        '"' + token + '"',
        "ghp_ABCDEFGHIJKLMNOPQRST at start",
        "x\\nghp_ABCDEFGHIJKLMNOPQRST",
    ):
        assert token not in redact(text) and "ghp_ABCDEFGHIJKLMNOPQRST" not in redact(text), text
    for word in ("task-verify-1791720712817211000", "risk-assessment-module-v2", "desk-organizer-items-2"):
        assert redact(word) == word


def test_more_spellings_are_masked():
    """T-155: a webhook escaped three times or URL-encoded twice, a registered value written as a
    URL or form value, and a key right after an encoded backslash-n."""

    from agent_dev.domain.content import redact

    path = "T0123ABCD/B0456EFGH/" + "aBcD1234" * 3
    url = "https://hooks.slack.com/services/" + path
    def escape(text):  # an encoder that writes "/" as "\\/" at every level
        return text.replace("\\", "\\\\").replace("/", "\\/")

    thrice = escape(escape(escape(url)))
    assert "com" + "\\" * 7 + "/services" in thrice
    for text in (thrice, url.replace(":", "%3A").replace("/", "%252F"),  # URL-encoded twice
                 url.replace(":", "%3A").replace("/", "%25252F")):  # three times  # fmt: skip
        assert "aBcD1234aBcD" not in redact(text), text
    for text in ("x=my%20secret%2Fvalue&y", "x=my+secret%2fvalue&y"):
        assert "secret" not in redact(text, ("my secret/value",)), text
    assert _KEYS["gitlab"] not in redact("a%5Cn" + _KEYS["gitlab"])


def test_masking_what_is_masked_changes_nothing():
    """T-155: a stored draft (masked when saved) is confirmed only if masking it again changes
    nothing; values ending in a quote or backslash at a JSON literal's end used not to settle."""
    import json as _json
    import random

    from agent_dev.domain.content import redact

    pieces = ['"', "\\", "n", "x", " ", "{", "}", ":", ",", "ab", "sk-", "glpat-", "0", "Q", "%22", "/", "'"]
    wraps = (lambda t: t, _json.dumps, lambda t: _json.dumps({"k": t}), lambda t: _json.dumps(_json.dumps(t)))
    chooser = random.Random(7)
    for _ in range(20000):
        value = "".join(chooser.choice(pieces) for _ in range(chooser.randint(3, 8)))
        around = ["".join(chooser.choice(pieces) for _ in range(chooser.randint(0, 6))) for _ in range(2)]
        text = chooser.choice(wraps)(around[0] + value + around[1])
        once = redact(text, (value,))
        assert redact(once, (value,)) == once, (value, text)


def test_a_value_made_of_stars_is_not_masked_again_and_again():
    """T-155: "*" is what masking writes; a registered "*" (CORS_ORIGINS=* in an unclassified
    file) must neither grow the text nor keep changing it."""
    from agent_dev.domain.content import redact

    text = "origins * and ** here"
    assert redact(text, ("*", "**")) == text
    once = redact("token " + _KEYS["gitlab"], ("*",))
    assert redact(once, ("*",)) == once == "token ****"


def test_the_backup_check_keeps_the_spellings_it_used_before():
    """T-155: rows stored before this version hold a registered value URL-encoded unmasked; the
    backup check (as in T-133) keeps to what earlier versions masked, so it does not refuse them."""
    from agent_dev.adapters import backup
    from agent_dev.domain.content import redact, redact_stored

    assert redact_stored("x=my%20secret", ("my secret",)) == "x=my%20secret"
    # A stored escaped literal holding only the URL spelling: not rewritten (its escapes kept).
    for row in ('{"payload": "{\\"a\\":\\"x\\\\/y pw%2Fx%20y\\"}"}', '{"p": "{\\"a\\":\\"\\\\u00e9 pw%2Fx%20y\\"}"}'):
        assert redact_stored(row, ("pw/x y",)) == row and not backup.changed_secret(row, ("pw/x y",)), row
    slash = '{"a": "x\\/y my%20secret"}'
    assert redact_stored(slash, ("my secret",)) == slash and not backup.changed_secret(slash, ("my secret",))
    after_escape = "q=a%5Cn" + "sk-" + "proj-ABCDEFGHIJKLMNOP"  # a key start added in T-155
    assert redact_stored(after_escape) == after_escape and not backup.changed_secret(after_escape, ())
    assert redact(after_escape) == "q=a%5Cn****"
    assert not backup.changed_secret("x=my%20secret", ("my secret",))
    assert backup.changed_secret("x=my secret", ("my secret",))
    assert redact("x=my%20secret", ("my secret",)) == "x=****"



def test_explain_passes_no_english_literal_to_a_reason():
    # Every explain() reason row is built by its reason() helper or a literal row: a hard-coded
    # English sentence anywhere in task_queries reaches the CLI and the screen (T-107 M6).
    import ast
    from pathlib import Path

    from audit_scan import is_english

    source = Path(execution_view.__file__).with_name("task_queries.py").read_text(encoding="utf-8")
    tree = ast.parse(source)
    docstrings = {
        id(node.body[0].value)
        for node in ast.walk(tree)
        if isinstance(node, (ast.Module, ast.ClassDef, ast.FunctionDef)) and node.body and isinstance(node.body[0], ast.Expr)
    }
    english = [
        node.value
        for node in ast.walk(tree)
        if isinstance(node, ast.Constant) and isinstance(node.value, str) and id(node) not in docstrings
        and " " in node.value and is_english(node.value)
        and not any(sql in node.value.upper() for sql in ("SELECT ", "ORDER BY", " LIKE ", "INSERT ", "UPDATE "))
    ]
    assert english == []
