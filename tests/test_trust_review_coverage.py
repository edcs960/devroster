"""T-58 F-4 (T-63 D3): what a run reads from a cloned folder is what the trust digest covers.

Each source a run reads is changed on its own: the trust digest must change with it. Sources a run
reads but the trust digest leaves out are listed with the reason. Every profile key a run accepts
(workflow_runtime.PROFILE_KEYS) and every MCP connection field (integrations.FIELDS) must be
covered or exempt — a new key fails here until it is classified.
"""

import json

import pytest
from test_trust_followups import _project, saved
from test_trust_pinning import _add_profile, _db, cloned

from agent_dev.adapters import trust_outside, trust_review, workflow_runtime
from agent_dev.adapters.integrations import FIELDS, Integrations

# Read by runs, deliberately outside the trust digest, with the reason.
EXEMPT = {
    "hooks": "approved on their own (ai_hooks digest); listed on the trust screen only",
    ".ai/rules": "prompt data from the repository, never commands; pinned by the task snapshot (T-49)",
    ".ai/skills": "prompt data; role CLIs never load skill folders themselves (T-104)",
    "shared connections": "the management folder's own approval, not the cloned folder's",
}
PROFILE_EXEMPT: dict = {}  # every profile key is in the digest through the whole stored content
FIELD_EXEMPT: dict = {}  # every connection field is in the digest through the whole stored row


def test_every_profile_key_and_connection_field_is_classified():
    assert set(PROFILE_EXEMPT) <= workflow_runtime.PROFILE_KEYS and all(PROFILE_EXEMPT.values())
    assert set(FIELD_EXEMPT) <= FIELDS and all(FIELD_EXEMPT.values())
    assert all(EXEMPT.values())


@pytest.mark.parametrize("key", sorted(workflow_runtime.PROFILE_KEYS - set(PROFILE_EXEMPT)))
def test_each_profile_key_a_run_accepts_changes_the_digest(tmp_path, key):
    source = saved(tmp_path)
    clone = cloned(tmp_path, source)
    before = trust_review.collect(clone)
    _add_profile(clone, lambda profile: profile.__setitem__(key, {"t63-marker": key}))
    after = trust_review.collect(clone)
    assert after.digest != before.digest, key
    assert any(isinstance(p, dict) and p.get(key) == {"t63-marker": key} for p in after.canonical["profiles"])


def _stdio_row(source, **change):
    row = {"integration": True, "id": "tool", "provider": "custom", "name": "tool", "transport": "stdio", "command": ["tool-server"],
           "environment_keys": ["TOOL_TOKEN"], "enabled": True}  # fmt: skip
    row.update(change)
    with _db(source) as sql:
        sql.execute("DELETE FROM tool_connections WHERE id='tool'")
        sql.execute("INSERT INTO tool_connections VALUES(?,?,?)", ("tool", _project(source), json.dumps(row)))


def test_whole_connection_rows_are_in_the_digest(tmp_path):
    source = saved(tmp_path)
    _stdio_row(source)
    clone = cloned(tmp_path, source)
    stored = [row for row in Integrations(clone).list() if not row.get("shared")]
    review = trust_review.collect(clone)
    assert stored and review.canonical["mcp"] == stored  # the whole row: no field is filtered out


@pytest.mark.parametrize(
    "change", [{"command": ["other-server"]}, {"environment_keys": ["OTHER"]}, {"enabled": False}, {"name": "renamed"}]
)
def test_each_connection_change_changes_the_digest(tmp_path, change):
    source = saved(tmp_path)
    _stdio_row(source)
    clone = cloned(tmp_path, source)
    before = trust_review.collect(clone).digest
    _stdio_row(clone, **change)
    assert trust_review.collect(clone).digest != before


def _role(root, text):
    folder = root / ".agent-dev" / "roles"
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "developer.md").write_text(text, encoding="utf-8")


def _messenger(root):
    path = trust_outside.messenger_path(root)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"slack": {"enabled": False, "channel_id": "C0TESTCHAN"}}), encoding="utf-8")


def _environment(root):
    from agent_dev.adapters.environment import environment_file

    path = environment_file(root)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"values": {"NEW_NAME": ""}, "vault": {}}), encoding="utf-8")


@pytest.mark.parametrize(
    "change",
    [
        pytest.param(lambda root: _role(root, "Be terse.\n"), id="role-override"),  # F-4: was outside the digest
        pytest.param(_messenger, id="messenger"),
        pytest.param(_environment, id="environment-names"),
    ],
)
def test_files_beside_the_database_a_run_reads_change_the_digest(tmp_path, change):
    source = saved(tmp_path)
    clone = cloned(tmp_path, source)
    before = trust_review.collect(clone).digest
    change(clone)
    assert trust_review.collect(clone).digest != before


def test_an_upper_case_suffix_the_run_opens_is_covered_too(tmp_path):
    source = saved(tmp_path)
    clone = cloned(tmp_path, source)
    before = trust_review.collect(clone).digest
    folder = clone / ".agent-dev" / "roles"
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "developer.MD").write_text("HIDDEN-MARKER\n", encoding="utf-8")
    after = trust_review.collect(clone)
    assert after.digest != before and [i["name"] for i in after.items if i["kind"] == "역할 지시 재정의"] == ["developer.MD"]
    if (folder / "developer.md").exists():  # a case-insensitive file system: the run reads it as well
        assert workflow_runtime.role_override(clone, "developer")[0] == "HIDDEN-MARKER\n"


def test_the_run_reads_the_role_override_the_digest_now_covers(tmp_path, monkeypatch):
    """F-4 end to end: what resolve_snapshot puts into the role text moves the digest too."""
    source = saved(tmp_path)
    clone = cloned(tmp_path, source)
    before = trust_review.collect(clone).digest
    _role(clone, "T63-ROLE-MARKER\n")
    assert workflow_runtime.role_override(clone, "developer")[0] == "T63-ROLE-MARKER\n"
    assert trust_review.collect(clone).digest != before


def test_exempt_sources_do_not_move_the_digest(tmp_path):
    source = saved(tmp_path)
    clone = cloned(tmp_path, source)
    before = trust_review.collect(clone).digest
    (clone / ".ai" / "rules").mkdir(parents=True, exist_ok=True)
    (clone / ".ai" / "rules" / "extra.md").write_text("prompt data\n", encoding="utf-8")
    assert trust_review.collect(clone).digest == before  # EXEMPT[".ai/rules"]
