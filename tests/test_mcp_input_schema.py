"""T-59: a tool whose input schema DevRoster cannot check is named at check time and refused
when called; other tools of the connection keep working."""

import pytest

from agent_dev.adapters.integration_catalog import catalog
from agent_dev.adapters.integrations import Integrations
from agent_dev.domain.content import digest
from agent_dev.domain.errors import DomainError, ErrorCode

PROVIDER = next(p for p in catalog() if p["operations"] and p.get("group") != "browser" and len(p["operations"]) >= 2)
OPERATIONS = sorted(PROVIDER["operations"])
GOOD, ODD = OPERATIONS[0], OPERATIONS[1]


def connect(tmp_path, monkeypatch, odd_schema):
    monkeypatch.setattr("agent_dev.adapters.integrations.remote_address", lambda *a, **kw: None)
    # A real installed file: the launch confirmation covers its contents (T-114).
    installed = tmp_path / 'installed'
    installed.mkdir(exist_ok=True)
    def which(cmd, _dir=installed):
        path = _dir / cmd
        path.write_text('#!/bin/sh\n', encoding='utf-8') if not path.exists() else None
        return str(path)
    monkeypatch.setattr('agent_dev.adapters.launch_identity.shutil.which', which)
    monkeypatch.setattr(Integrations, "_credentials", lambda *a: "fixture-token")
    calls = []

    class FakeClient:
        def __init__(self, *args, **kw):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *args):
            pass

        def tools(self):
            odd = PROVIDER["operations"][ODD]["tool"]
            return [{"name": op["tool"], "inputSchema": odd_schema if op["tool"] == odd else {"type": "object"}}
                    for op in PROVIDER["operations"].values()]  # fmt: skip

        def call(self, name, args):
            calls.append(name)
            return {"content": [{"type": "text", "text": "result"}]}

    app = Integrations(tmp_path, client_factory=FakeClient)
    app.configure({"id": "fixture", "provider": PROVIDER["id"], "scopes": ["fixture"], "supported_client": True})
    if app.show("fixture")["transport"] == "stdio":
        assert app.check("fixture")["state"] == "approval_required"
        app.approve_launch("fixture", app.launch("fixture")["digest"])
    return app, calls


IF_SCHEMA = {"type": "object", "if": {"required": ["a"]}, "then": {"required": ["b"]}, "patternProperties": {}}


def test_the_check_names_the_tool_and_keeps_the_schemas_and_digest(tmp_path, monkeypatch):
    app, _ = connect(tmp_path, monkeypatch, IF_SCHEMA)
    row = app.check("fixture")
    assert row["state"] == "partial" and "일부 입력이 거부될 수 있는 도구" in row["message"] and "'patternProperties'" in row["message"]
    stored = app.show("fixture")
    assert stored["schema_digest"] == digest(stored["tool_schemas"]) and IF_SCHEMA in stored["tool_schemas"].values()
    ready = app.check("fixture", operation=GOOD, scope="fixture")  # another tool reads fine; the notice stays
    assert ready["state"] == "ready" and "일부 입력이 거부될 수 있는 도구" in ready["message"]


def test_calling_the_tool_is_refused_before_the_server_sees_it(tmp_path, monkeypatch):
    app, calls = connect(tmp_path, monkeypatch, IF_SCHEMA)
    app.check("fixture", operation=GOOD, scope="fixture")  # ready: a later call is not checked again
    calls.clear()
    with pytest.raises(DomainError) as error:
        app.call("fixture", ODD, {}, scope="fixture")
    assert error.value.code == ErrorCode.CAPABILITY_UNAVAILABLE and calls == []
    assert app.call("fixture", GOOD, {}, scope="fixture")["trust"] == "untrusted_data"  # the rest keeps working
    assert app.check("fixture", operation=ODD, scope="fixture")["state"] == "error"


def test_a_sibling_constraint_violation_is_refused_before_the_server_sees_it(tmp_path, monkeypatch):
    sibling = {"type": "object", "properties": {"path": {"type": "string"}}, "required": ["path"],
               "anyOf": [{"required": ["a"]}, {"required": ["b"]}]}  # fmt: skip
    app, calls = connect(tmp_path, monkeypatch, sibling)
    app.check("fixture", operation=GOOD, scope="fixture")
    calls.clear()
    with pytest.raises(DomainError) as error:
        app.call("fixture", ODD, {"a": 1}, scope="fixture")
    assert error.value.code == ErrorCode.INVALID_INPUT and "path" in str(error.value) and calls == []


def test_many_unusable_tools_are_summed_up():
    from agent_dev.adapters.integrations import unusable_notice

    text = unusable_notice({f"t{i}": {"patternProperties": {}} for i in range(5)} | {"ok": {"type": "object"}})
    assert text.count("규칙 미지원") == 3 and "외 2개" in text and "ok" not in text
    assert unusable_notice({"ok": {"type": "object"}}) == ""
