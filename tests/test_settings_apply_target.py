"""T-24 U9 K22: shared settings apply to an explicit project, with a preview that matches the apply."""

import json
import os
import shutil
import subprocess
from pathlib import Path

import pytest
from conftest import browser_timeout
from test_reusable_workspace import workspace  # noqa: F401
from test_settings_management_web import call, setup_server

from agent_dev.adapters.project_setup import ProjectSetup
from agent_dev.adapters.workflow_runtime import WorkflowRuntime
from agent_dev.adapters.workspace import initialize
from agent_dev.adapters.workspace_registry import register_root


def save_shared(base, token, values, expected):
    status, saved = call(base, "/api/settings/global", {"values": values, "expected_revision": expected}, token)
    assert status == 200, saved
    return saved["revision"]


def body(root, effective, **extra):
    return dict(
        {
            "root": str(root),
            "global_revision": effective["global_revision"],
            "expected_revision": effective["project_revision"],
            "overrides": {},
        },
        **extra,
    )


def effective_of(base, root):
    status, data = call(base, "/api/settings/effective?root=" + str(root))
    assert status == 200, data
    return data


def second_project(tmp_path):
    other = tmp_path / "other"
    (other / "src").mkdir(parents=True)
    (other / "src/a.txt").write_text("a", encoding="utf-8")
    subprocess.run(["git", "init", "-q", str(other)], check=True)
    initialize(other, name="Other", project_id="OTHER", paths=["src"])
    register_root(other)
    return other


def test_preview_matches_apply_and_writes_nothing(workspace):  # noqa: F811
    with setup_server(workspace) as (base, token):
        save_shared(base, token, {"ai": {"provider": "claude_cli", "model": "shared-m"}, "limits": {"max_attempts": 2}}, 0)
        before = effective_of(base, workspace)
        stored = ProjectSetup(workspace).read()
        status, preview = call(base, "/api/settings/apply-global/preview", body(workspace, before), token)
        assert status == 200, preview
        paths = {change["path"]: change for change in preview["changes"]}
        assert paths["ai.provider"]["before"] == stored["ai"]["provider"]
        assert paths["ai.provider"]["after"] == "claude_cli"
        assert paths["ai.runners.claude_cli.model"]["after"] == "shared-m"
        assert paths["limits.max_attempts"]["after"] == 2
        # Nothing was written by the preview.
        after_preview = effective_of(base, workspace)
        assert after_preview["project_revision"] == before["project_revision"]
        assert after_preview["profile_version"] == before["profile_version"]
        assert ProjectSetup(workspace).read() == stored
        status, applied = call(
            base, "/api/settings/apply-global", body(workspace, before, preview_digest=preview["preview_digest"]), token
        )
        assert status == 200, applied
        saved = ProjectSetup(workspace).read()
        assert saved["ai"]["provider"] == "claude_cli"
        assert saved["ai"]["runners"]["claude_cli"]["model"] == "shared-m"
        assert saved["limits"]["max_attempts"] == 2


def test_preview_keeps_default_fields_and_marks_empty_values(workspace):  # noqa: F811
    with setup_server(workspace) as (base, token):
        save_shared(base, token, {"limits": {"max_attempts": 3}}, 0)
        before = effective_of(base, workspace)
        stored = ProjectSetup(workspace).read()
        status, preview = call(base, "/api/settings/apply-global/preview", body(workspace, before), token)
        assert status == 200
        changed = {change["path"] for change in preview["changes"]}
        assert "ai.provider" not in changed  # left at the built-in default: the project keeps its value
        provider = stored["ai"]["provider"]
        status, empty = call(
            base,
            "/api/settings/apply-global/preview",
            body(workspace, before, overrides={"ai": {"model": ""}}),
            token,
        )
        model = {c["path"]: c for c in empty["changes"]}.get(f"ai.runners.{provider}.model")
        if stored["ai"]["runners"][provider].get("model") != "":
            assert model is not None and model["after"] == ""  # an explicit empty value, not inherit


def test_digest_refuses_changes_after_the_preview(workspace):  # noqa: F811
    with setup_server(workspace) as (base, token):
        revision = save_shared(base, token, {"limits": {"max_attempts": 2}}, 0)
        before = effective_of(base, workspace)
        _, preview = call(base, "/api/settings/apply-global/preview", body(workspace, before), token)
        # A shared change after the preview (here a new cap) must make the apply ask again.
        save_shared(base, token, {"limits": {"max_attempts": 2}, "limit_caps": {"max_attempts": 5}}, revision)
        status, refused = call(
            base, "/api/settings/apply-global", body(workspace, before, preview_digest=preview["preview_digest"]), token
        )
        assert status == 409 and "미리보기" in refused["error"]
        # A lower cap than the previewed value is that conflict too, not a plain input error.
        before = effective_of(base, workspace)
        _, preview = call(base, "/api/settings/apply-global/preview", body(workspace, before), token)
        latest = call(base, "/api/settings/global")[1]["settings"]["revision"]
        save_shared(base, token, {"limits": {"max_attempts": 1}, "limit_caps": {"max_attempts": 1}}, latest)
        status, refused = call(
            base, "/api/settings/apply-global", body(workspace, before, preview_digest=preview["preview_digest"]), token
        )
        assert status == 409, refused
        latest = call(base, "/api/settings/global")[1]["settings"]["revision"]
        save_shared(base, token, {"limits": {"max_attempts": 2}}, latest)
        # A profile-only change (as /workflows makes, settings revision unchanged) is refused too.
        before = effective_of(base, workspace)
        _, preview = call(base, "/api/settings/apply-global/preview", body(workspace, before), token)
        runtime = WorkflowRuntime(workspace)
        profile = json.loads((workspace / ".agent-dev/config/profile.json").read_text(encoding="utf-8"))
        version = runtime.store.db.rows("SELECT version FROM projects WHERE id='EXAMPLE'")[0]["version"]
        runtime.store.revise_profile("EXAMPLE", dict(profile, max_attempts=profile.get("max_attempts", 2)), version)
        assert effective_of(base, workspace)["project_revision"] == before["project_revision"]
        status, refused = call(
            base, "/api/settings/apply-global", body(workspace, before, preview_digest=preview["preview_digest"]), token
        )
        assert status == 409
        # Without a digest the old contract still applies (revision check only).
        status, _ = call(base, "/api/settings/apply-global", body(workspace, before), token)
        assert status == 200


def test_targets_must_be_this_workspace_or_registered(workspace, tmp_path):  # noqa: F811
    stranger = tmp_path / "stranger"
    stranger.mkdir()
    with setup_server(workspace) as (base, token):
        save_shared(base, token, {"limits": {"max_attempts": 2}}, 0)
        before = effective_of(base, workspace)
        for root in (str(stranger), "relative/path"):
            status, data = call(base, "/api/settings/effective?root=" + root)
            assert status == 400, data
            for path in ("/api/settings/apply-global/preview", "/api/settings/apply-global"):
                status, data = call(base, path, dict(body(workspace, before), root=root), token)
                assert status == 400, (path, data)
        # The preview is a POST behind the token like every write.
        status, _ = call(base, "/api/settings/apply-global/preview", body(workspace, before))
        assert status == 403
        status, _ = call(base, "/api/settings/apply-global/preview", body(workspace, before), "wrong")
        assert status == 403


def test_registered_but_unusable_targets_are_refused(workspace, tmp_path, monkeypatch):  # noqa: F811
    other = second_project(tmp_path)
    with setup_server(workspace) as (base, token):
        save_shared(base, token, {"limits": {"max_attempts": 2}}, 0)
        before = effective_of(base, workspace)
        target = effective_of(base, other)
        # A configuration location that resolves to another project's folder is refused.
        from agent_dev.adapters import workspace_registry

        monkeypatch.setattr(workspace_registry, "configuration_for", lambda _path: workspace)
        status, data = call(base, "/api/settings/apply-global/preview", body(other, target), token)
        assert status == 400 and "맞지 않습니다" in data["error"], data
        monkeypatch.undo()
        # A registered project whose folder is gone is refused (and listed as unavailable).
        shutil.rmtree(other)
        status, data = call(base, "/api/settings/apply-global/preview", body(other, target), token)
        assert status == 400 and "폴더가 없거나" in data["error"], data
        status, data = call(base, "/api/settings/apply-global", body(other, target), token)
        assert status == 400
        rows = {row["root"]: row for row in call(base, "/api/settings/projects")[1]["projects"]}
        assert rows[str(other.resolve())]["available"] is False
        assert call(base, "/api/settings/apply-global/preview", body(workspace, before), token)[0] == 200


def test_registered_project_is_listed_and_applied_separately(workspace, tmp_path):  # noqa: F811
    other = second_project(tmp_path)
    with setup_server(workspace) as (base, token):
        save_shared(base, token, {"limits": {"max_attempts": 2}}, 0)
        status, listing = call(base, "/api/settings/projects")
        assert status == 200
        rows = {row["root"]: row for row in listing["projects"]}
        current, second = rows[str(workspace.resolve())], rows[str(other.resolve())]
        assert current["current"] and current["pending_global"]
        assert second["pending_global"] and not second["current"]
        current_before = ProjectSetup(workspace).read()
        target = effective_of(base, other)
        status, preview = call(base, "/api/settings/apply-global/preview", body(other, target), token)
        assert status == 200 and preview["root"] == str(other.resolve())
        status, _ = call(
            base, "/api/settings/apply-global", body(other, target, preview_digest=preview["preview_digest"]), token
        )
        assert status == 200
        assert ProjectSetup(other).read()["limits"]["max_attempts"] == 2
        assert ProjectSetup(workspace).read() == current_before  # the open workspace is untouched
        rows = {row["root"]: row for row in call(base, "/api/settings/projects")[1]["projects"]}
        assert rows[str(other.resolve())]["pending_global"] is False
        assert rows[str(workspace.resolve())]["pending_global"] is True


def test_templates_preview_shows_role_changes_and_workflow(workspace):  # noqa: F811
    with setup_server(workspace) as (base, token):
        stored = ProjectSetup(workspace).read()
        roles = dict(stored["roles"], session_mode=not stored["roles"].get("session_mode", False))
        save_shared(base, token, {"templates": {"roles": roles}}, 0)
        before = effective_of(base, workspace)
        status, without = call(base, "/api/settings/apply-global/preview", body(workspace, before), token)
        assert status == 200 and not any(c["path"].startswith("roles.") for c in without["changes"])
        status, preview = call(base, "/api/settings/apply-global/preview", body(workspace, before, templates=True), token)
        assert status == 200
        assert any(c["path"] == "roles.session_mode" for c in preview["changes"])
        assert preview["preview_digest"] != without["preview_digest"]


def test_settings_tabs_browser(workspace, tmp_path):  # noqa: F811
    module = os.environ.get("AGENT_DEV_TEST_PLAYWRIGHT_MODULE")
    executable = os.environ.get("AGENT_DEV_TEST_BROWSER_EXECUTABLE")
    if not module or not executable or not shutil.which("node"):
        pytest.skip("Opt in with installed Playwright and browser; no installation.")
    other = second_project(tmp_path)
    (tmp_path / "moves").mkdir()
    with setup_server(workspace) as (base, token):
        save_shared(base, token, {"limits": {"max_attempts": 2}}, 0)
        result = subprocess.run(
            [
                "node",
                str(Path(__file__).with_name("settings_tabs_browser.cjs")),
                base,
                str(workspace.resolve()),
                str(other.resolve()),
                str(tmp_path / "moves"),
                module,
                executable,
            ],
            capture_output=True,
            check=False,
            text=True, encoding="utf-8", errors="replace",
            timeout=browser_timeout(180),
        )
        assert result.returncode == 0, result.stdout + result.stderr
        assert result.stdout.strip().endswith("ok")
