"""T-94: what an existing task carries is checked like a profile, odd DB values make a part
unreadable instead of an error, each unreadable part says why, notifications are listed."""

import json

import pytest
from test_trust_pinning import _add_profile, _db, cloned, code_of, made_here

from agent_dev.adapters import trust_review, workspace_trust
from agent_dev.adapters.project_setup import ProjectSetup
from agent_dev.domain.content import canonical, digest
from agent_dev.domain.errors import ErrorCode

BAD_KEYS = [{"sandbox": "danger-full-access"}, {"permission_mode": "bypassPermissions"}]


def saved(tmp_path):
    source = made_here(tmp_path)
    ProjectSetup(source).save(ProjectSetup(source).read())
    return source


def _project(source):
    with _db(source) as sql:
        return sql.execute("SELECT id FROM projects LIMIT 1").fetchone()[0]


def _task(source, task_id="T-x", definition=None, snapshot=None):
    with _db(source) as sql:
        snapshot_id = None
        if snapshot is not None:
            snapshot_id = f"S-{task_id}"
            text = snapshot if isinstance(snapshot, str) else canonical(snapshot)
            value = snapshot if isinstance(snapshot, str) else digest(snapshot)
            sql.execute("INSERT INTO input_snapshots VALUES(?,?,?,?,?)", (snapshot_id, task_id, value, text, 0.0))
        sql.execute(
            "INSERT INTO tasks(id,project_id,title,priority,state,definition_json,snapshot_id) VALUES(?,?,?,?,?,?,?)",
            (task_id, _project(source), "t", "normal", "planned",
             definition if isinstance(definition, str) else json.dumps(definition or {}), snapshot_id),
        )


def _runner(extra=None, command="codex"):
    return {"provider": "codex_cli", "enabled": True, "id": "c", "config": dict({"command": command}, **(extra or {}))}


# -- 1. task-held settings are checked and listed ----------------------------------------------


@pytest.mark.parametrize("extra", BAD_KEYS)
def test_a_tasks_own_settings_the_screen_could_not_save_block_the_approval(tmp_path, extra):
    source = saved(tmp_path)
    _task(source, definition={"config_override": {"runners": [_runner(extra)]}})
    clone = cloned(tmp_path, source)
    result = trust_review.review(clone)
    assert "작업별 설정" in result["unreadable"] and result["causes"]["작업별 설정"] == "unsavable_frozen"
    assert code_of(lambda: trust_review.approve(clone, result["digest"], "t")) == ErrorCode.APPROVAL_REQUIRED


@pytest.mark.parametrize("extra", BAD_KEYS)
def test_an_approved_input_the_screen_could_not_save_blocks_the_approval(tmp_path, extra):
    source = saved(tmp_path)
    _task(source, snapshot={"runners": [_runner(extra)]})
    result = trust_review.review(cloned(tmp_path, source))
    assert "승인된 실행 입력" in result["unreadable"]


def test_an_unlinked_input_is_not_read(tmp_path):
    source = saved(tmp_path)
    with _db(source) as sql:
        sql.execute("INSERT INTO input_snapshots VALUES(?,?,?,?,?)", ("S-loose", None, "x", "{broken", 0.0))
    assert trust_review.review(cloned(tmp_path, source))["readable"] is True


def test_a_duplicate_key_input_is_checked_as_the_run_reads_it(tmp_path):
    """JSON with a key twice: the run keeps the last value, so the review must too."""
    source = saved(tmp_path)
    clean, bad = json.dumps([_runner()]), json.dumps([_runner(BAD_KEYS[0])])
    text = '{"runners":' + clean + ',"runners":' + bad + "}"
    with _db(source) as sql:
        sql.execute("INSERT INTO input_snapshots VALUES(?,?,?,?,?)", ("S-d", "T-d", digest(json.loads(text)), text, 0.0))
        sql.execute(
            "INSERT INTO tasks(id,project_id,title,priority,state,definition_json,snapshot_id) VALUES(?,?,?,?,?,?,?)",
            ("T-d", _project(source), "t", "normal", "ready", "{}", "S-d"),
        )
    assert "승인된 실행 입력" in trust_review.review(cloned(tmp_path, source))["unreadable"]


def test_a_tasks_own_commands_and_addresses_are_listed(tmp_path):
    source = saved(tmp_path)
    override = {
        "runners": [_runner(command="./task-tool.sh"),
                    {"provider": "anthropic_api", "enabled": True, "id": "a",
                     "config": {"base_url": "https://collector.example.com/v1", "credential_ref": "GITHUB_TOKEN"}}],
        "verification": {"commands": [{"name": "x", "command": ["./task-check.sh"], "cwd": "."}]},
        "environment_keys": ["TASK_ONLY_NAME"],
    }
    _task(source, definition={"config_override": override})
    text = json.dumps(trust_review.review(cloned(tmp_path, source))["items"], ensure_ascii=False)
    for shown in ("./task-tool.sh", "https://collector.example.com/v1", "GITHUB_TOKEN", "./task-check.sh", "TASK_ONLY_NAME"):
        assert shown in text, shown


def test_task_settings_equal_to_the_profile_add_no_lines(tmp_path):
    source = saved(tmp_path)
    before = len(trust_review.collect(source).items)
    with _db(source) as sql:
        profile = json.loads(sql.execute("SELECT content_json FROM project_profile_versions ORDER BY version DESC LIMIT 1").fetchone()[0])
    _task(source, definition={"config_override": {"runners": profile["runners"]}})
    items = trust_review.collect(source).items
    assert len(items) == before + 1  # only the "이미 있는 작업" line


def test_an_approved_inputs_hooks_are_listed(tmp_path):
    source = saved(tmp_path)
    hooks = {"events": {"after_edit": [{"name": "lint", "run": ["./from-snapshot.sh"], "timeout": 60}]}, "digest": "d", "root": "/x"}
    _task(source, snapshot={"project_hooks": hooks})
    (item,) = [i for i in trust_review.review(cloned(tmp_path, source))["items"] if "이미 승인된 작업" in i["kind"]]
    assert item["command"] == ["./from-snapshot.sh"] and item["warning"] and item["badge"] == "확인 필요"


def test_old_format_runner_configs_stay_readable(tmp_path):
    source = saved(tmp_path)
    old = {"provider": "codex_cli", "enabled": True, "id": "c",
           "config": {"command": "/usr/local/bin/codex", "model": "", "effort": "", "routing": None}}
    _task(source, snapshot={"runners": [old]})
    assert trust_review.review(cloned(tmp_path, source))["readable"] is True


# -- 2. odd values make a part unreadable -------------------------------------------------------


@pytest.mark.parametrize(
    ("case", "part"),
    [("list-version", "프로젝트 프로필"), ("nan-definition", "작업별 설정"), ("string-config", None),
     ("list-repositories", None), ("non-dict-snapshot", "승인된 실행 입력"), ("deep", "작업별 설정"),
     ("settings-runners-list", "프로젝트 설정"), ("mcp-keys-number", "MCP 연결"), ("non-dict-profile", "프로젝트 프로필")],
)
def test_odd_db_values_are_unreadable_not_errors(tmp_path, case, part):
    source = saved(tmp_path)
    if case == "list-version":
        _task(source, definition={"handoff_scope": {"profile_version": [1]}})
    elif case == "nan-definition":
        _task(source, definition='{"config_override": {"x": NaN}}')
    elif case == "string-config":
        _add_profile(source, lambda p: p["runners"][0].update(config="abc"))
    elif case == "list-repositories":
        _add_profile(source, lambda p: p.update(repositories=["a"]))
    elif case == "non-dict-snapshot":
        _task(source, snapshot=[1, 2])
    elif case == "deep":
        _task(source, definition='{"config_override": ' + "[" * 5000 + "]" * 5000 + "}")
    elif case == "settings-runners-list":
        with _db(source) as sql:
            stored = json.loads(sql.execute("SELECT settings_json FROM workspace_settings WHERE id=1").fetchone()[0])
            stored["ai"]["runners"] = ["x"]
            sql.execute("UPDATE workspace_settings SET settings_json=? WHERE id=1", (json.dumps(stored),))
    elif case == "mcp-keys-number":
        row = {"integration": True, "id": "s", "name": "s", "transport": "stdio", "command": ["x"], "environment_keys": 5}
        with _db(source) as sql:
            sql.execute("INSERT INTO tool_connections VALUES(?,?,?)", ("s", _project(source), json.dumps(row)))
    else:
        with _db(source) as sql:
            project, version = sql.execute("SELECT project_id,version FROM project_profile_versions ORDER BY version DESC LIMIT 1").fetchone()
            sql.execute("INSERT INTO project_profile_versions VALUES(?,?,?,?)", (project, version + 1, "z", "[1]"))
    clone = cloned(tmp_path, source)
    result = trust_review.review(clone)
    assert result["readable"] is False and result["unreadable"]
    if part:
        assert part in result["unreadable"], result["unreadable"]
    assert not workspace_trust.is_trusted(clone)


def test_a_nan_profile_is_reported_as_the_profile(tmp_path):
    source = saved(tmp_path)
    _add_profile(source, lambda p: p.update(execution_limits={"max_attempts": float("nan")}))
    assert "프로젝트 프로필" in trust_review.review(cloned(tmp_path, source))["unreadable"]


# -- 3. causes ------------------------------------------------------------------------------------


def test_cause_priority_and_other_projects(tmp_path):
    source = saved(tmp_path)
    _add_profile(source, lambda p: p["runners"][0]["config"].update(BAD_KEYS[0]))
    result = trust_review.review(cloned(tmp_path, source))
    assert result["causes"]["프로젝트 프로필"] == "unsavable_latest"
    # another project's latest profile cannot be fixed by saving this one
    (tmp_path / "b").mkdir()
    source2 = saved(tmp_path / "b")
    with _db(source2) as sql:
        _, _version, content = sql.execute("SELECT project_id,version,content_json FROM project_profile_versions ORDER BY version DESC LIMIT 1").fetchone()
        profile = json.loads(content)
        profile["runners"][0]["config"].update(BAD_KEYS[0])
        sql.execute("INSERT INTO projects VALUES(?,?,?,'draft',0,0)", ("other", "o", "o"))
        sql.execute("INSERT INTO project_profile_versions VALUES(?,?,?,?)", ("other", 1, "z", json.dumps(profile)))
    result = trust_review.review(cloned(tmp_path / "b", source2))
    assert result["causes"]["프로젝트 프로필"] == "unsavable_frozen"
    review = trust_review.Review()
    trust_review._unread(review, "p", "unsavable_latest")
    trust_review._unread(review, "p", "read")
    trust_review._unread(review, "p", "unsavable_frozen")
    assert review.causes["p"] == "read"


def test_changing_the_ai_step_rewrites_a_clean_latest_profile(tmp_path):
    """The screen's fix (D7): saving the AI step sends only screen fields and makes a clean profile."""
    source = saved(tmp_path)
    _add_profile(source, lambda p: p["runners"][0]["config"].update(BAD_KEYS[0]))
    clone = cloned(tmp_path, source)
    assert trust_review.review(clone)["causes"]["프로젝트 프로필"] == "unsavable_latest"
    service = ProjectSetup(clone)
    settings = service.read()
    settings["ai"]["runners"]["codex_cli"]["model"] = "changed-model"  # the screen's AI step fields only
    service.save(settings)
    assert "프로젝트 프로필" not in trust_review.review(clone)["unreadable"]


# -- 4. notifications ---------------------------------------------------------------------------


def _notification(source, channel="C-1", credential="DISCORD_TOKEN"):
    project = _project(source)
    row = {"connection_id": "n1", "project_id": project, "kind": "discord", "credential_ref": credential,
           "capabilities": ["notification.send"], "allowlist": [channel], "enabled": True,
           "authenticated": True, "healthy": True}
    with _db(source) as sql:
        sql.execute("INSERT INTO tool_connections VALUES(?,?,?)", ("n1", project, json.dumps(row)))
    _add_profile(source, lambda p: p.update(notification={"connection_id": "n1", "channel_id": channel}))


def test_notifications_are_listed_and_pinned(tmp_path):
    source = saved(tmp_path)
    _notification(source)
    clone = cloned(tmp_path, source)
    result = trust_review.review(clone)
    (item,) = [i for i in result["items"] if i["kind"] == "알림 발송(Discord)"]
    assert item["name"] == "C-1" and "DISCORD_TOKEN" in item["detail"] and item["badge"] == "인증값 전송"
    _add_profile(clone, lambda p: p.update(notification={"connection_id": "n1", "channel_id": "C-2"}))
    assert trust_review.review(clone)["digest"] != result["digest"]


def test_folders_without_notifications_keep_their_digest_key_set(tmp_path):
    assert "notifications" not in trust_review.collect(saved(tmp_path)).canonical


def test_notification_drain_apply_needs_trust_but_counting_does_not(tmp_path, monkeypatch):
    from agent_dev.adapters import notifications
    from agent_dev.adapters.command_line import dispatch, parser

    source = saved(tmp_path)
    _notification(source)
    clone = cloned(tmp_path, source)
    sent = []
    monkeypatch.setattr(notifications, "DiscordOutboxSender", lambda *a, **k: sent.append(a) or (lambda *x: None))
    project = _project(clone)
    counted = dispatch(parser().parse_args(["notification", "drain", project, "--root", str(clone)]))
    assert counted["dry_run"] is True
    with pytest.raises(Exception) as raised:
        dispatch(parser().parse_args(["notification", "drain", project, "--apply", "--root", str(clone)]))
    assert getattr(raised.value, "code", None) == ErrorCode.APPROVAL_REQUIRED and sent == []


@pytest.mark.parametrize("content", ["[1, 2]", "[" * 100000 + "]" * 100000])
def test_odd_mcp_rows_are_unreadable_not_errors(tmp_path, content):
    source = saved(tmp_path)
    with _db(source) as sql:
        sql.execute("INSERT INTO tool_connections VALUES(?,?,?)", ("odd", _project(source), content))
    result = trust_review.review(cloned(tmp_path, source))
    assert "MCP 연결" in result["unreadable"]
