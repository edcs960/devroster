"""A cloned folder's AI tools never become the shared tools of this computer unreviewed, and a
file inside one project never becomes a shared command (T-58, D4·D5)."""

import shutil
from pathlib import Path
from types import SimpleNamespace

import pytest
import trust_helper

from agent_dev.adapters import ai_tools_service, cli_auth
from agent_dev.adapters.global_ai import GlobalAi
from agent_dev.adapters.project_setup import ProjectSetup
from agent_dev.adapters.workspace import initialize
from agent_dev.domain.errors import DomainError, ErrorCode
from agent_dev.ui.setup_web import first_shared_ai


@pytest.fixture
def probes(monkeypatch):
    calls = []
    monkeypatch.setattr(cli_auth, "auth_probe", lambda provider, command: calls.append((provider, command)) or {"ok": True})
    return calls


def made_here(tmp_path):
    root = tmp_path / "mine"
    root.mkdir()
    initialize(root)
    return root


def cloned(tmp_path):
    clone = tmp_path / "clone"
    shutil.copytree(made_here(tmp_path), clone)
    return clone


def test_an_untrusted_folder_cannot_become_the_shared_ai(tmp_path, probes):
    clone = cloned(tmp_path)
    preview = ai_tools_service.import_project(clone)
    assert preview["trust_required"] is True and preview["applied"] is False
    for call in (
        lambda: ai_tools_service.import_project(clone, apply=True),
        lambda: ai_tools_service.run(SimpleNamespace(action="import", root=str(clone), apply=True)),
    ):
        with pytest.raises(DomainError) as raised:
            call()
        assert raised.value.code == ErrorCode.APPROVAL_REQUIRED
    assert GlobalAi().read()["revision"] == 0 and probes == []


def test_first_save_skips_the_shared_ai_until_trusted(tmp_path, probes):
    clone = cloned(tmp_path)
    result = first_shared_ai(clone, {"settings": {}})
    assert result["shared_ai"] == {"skipped": "trust_required"}
    assert GlobalAi().read()["revision"] == 0 and probes == []
    trust_helper.trust(clone)
    assert first_shared_ai(clone, {"settings": {}})["shared_ai"]["applied"] is True


def _with_command(root, command):
    """The command exactly as a repository's DB could carry it: written into the stored settings
    after a normal save (a save would make it absolute first)."""
    import contextlib
    import json
    import sqlite3

    service = ProjectSetup(root)
    settings = service.read()
    settings["ai"]["runners"]["codex_cli"].update(enabled=True, command="codex")
    settings["ai"]["provider"] = "codex_cli"
    service.save(settings)
    with contextlib.closing(sqlite3.connect(service.db_path)) as connection, connection as sql:
        stored = json.loads(sql.execute("SELECT settings_json FROM workspace_settings WHERE id=1").fetchone()[0])
        stored["ai"]["runners"]["codex_cli"]["command"] = command
        sql.execute("UPDATE workspace_settings SET settings_json=? WHERE id=1", (json.dumps(stored),))
    assert service.read()["ai"]["runners"]["codex_cli"]["command"] == command
    return service


@pytest.mark.parametrize("form", ["relative", "dotdot", "link", "private-var", "other-case"])
def test_a_project_file_becomes_the_default_name_in_the_shared_ai(tmp_path, probes, form):
    root = made_here(tmp_path)
    tool = root / "bin" / "codex"
    tool.parent.mkdir()
    tool.write_text("#!/bin/sh\n", encoding="utf-8")
    tool.chmod(0o755)
    if form == "relative":
        command = "./bin/codex"
    elif form == "dotdot":
        command = str(root / "bin" / ".." / "bin" / "codex")
    elif form == "link":
        (tmp_path / "alias").symlink_to(root)
        command = str(tmp_path / "alias" / "bin" / "codex")
    elif form == "other-case":
        upper = Path(str(tool).replace("/mine/", "/MINE/"))
        if not upper.exists():
            pytest.skip("case-sensitive file system")
        command = str(upper)
    else:
        text = str(tool)
        command = text.removeprefix("/private") if text.startswith("/private/var") else text
    _with_command(root, command)
    report = ai_tools_service.import_project(root, apply=True)
    assert {"provider": "codex_cli", "field": "command", "reason": "project_local"}.items() <= next(
        d for d in report["differences"] if d.get("reason") == "project_local"
    ).items()
    assert GlobalAi().read()["values"]["tools"]["codex_cli"]["command"] == "codex"
    assert probes and all(command == "codex" for provider, command in probes if provider == "codex_cli")


def test_commands_outside_the_project_stay(tmp_path, probes):
    root = made_here(tmp_path)
    elsewhere = tmp_path / "tools" / "codex"
    elsewhere.parent.mkdir()
    elsewhere.write_text("#!/bin/sh\n", encoding="utf-8")
    elsewhere.chmod(0o755)
    _with_command(root, str(elsewhere))
    report = ai_tools_service.import_project(root, apply=True)
    assert not [d for d in report["differences"] if d.get("reason") == "project_local"]
    assert GlobalAi().read()["values"]["tools"]["codex_cli"]["command"] == str(elsewhere)


def test_inside_project_rules(tmp_path):
    root = made_here(tmp_path)
    setup = ProjectSetup(root)
    assert ai_tools_service._inside_project("codex", setup) is False  # PATH name
    assert ai_tools_service._inside_project("./x", setup) is True
    assert ai_tools_service._inside_project(str(tmp_path / "other" / "x"), setup) is False
