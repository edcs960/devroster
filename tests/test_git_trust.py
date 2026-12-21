"""T-160 D2 (decided again): a source repository's shared Git settings are recorded on first use and
a later change stops prepare, a role's start, a publish (its dry run too) and a local merge until the
user trusts the settings shown (git_trust)."""

import json
import os
import shutil
from pathlib import Path

import pytest
import test_workflow_runtime
from conftest import browser_timeout
from test_repository_hooks import _approved
from test_workflow_runtime import Runner, git

from agent_dev.adapters import command_line, git_trust
from agent_dev.adapters.publishing import PublishAdapter
from agent_dev.domain.errors import DomainError


@pytest.fixture
def home(tmp_path, monkeypatch):
    folder = tmp_path / "home"
    folder.mkdir()
    monkeypatch.setenv("DEVROSTER_HOME", str(folder))
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", os.devnull)
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    return folder


@pytest.fixture
def repo(tmp_path, home):
    path = tmp_path / "repo"
    path.mkdir()
    git(path, "init", "-q", "-b", "main")
    (path / "a.txt").write_text("a\n", encoding="utf-8")
    git(path, "add", "a.txt")
    git(path, "-c", "user.name=T", "-c", "user.email=t@example.test", "commit", "-q", "-m", "a")
    return path / ".git"


def _require(common, **options):
    """The repository folder is the Git folder's parent in these tests."""
    git_trust.require(Path(common).parent, common, **options)


def _refused(common, hooks=False):
    with pytest.raises(git_trust.GitSettingsChanged) as raised:
        _require(common, name="source", hooks=hooks)
    assert raised.value.kind == "GIT_SETTINGS_CHANGED"
    return str(raised.value)


def test_first_use_records_and_the_same_settings_pass(repo, home):
    _require(repo)
    data = json.loads((home / git_trust.TRUST_FILE).read_text(encoding="utf-8"))
    assert [row["by"] for row in data["repositories"].values()] == ["first-use"]
    _require(repo)  # unchanged
    git(repo.parent, "worktree", "add", "-q", "-b", "task/T-1", str(repo.parent.parent / "task"))
    _require(repo)  # a worktree DevRoster adds names no setting


def _ssh(common):
    git(common.parent, "config", "core.sshCommand", "touch /tmp/never")


def _include(common):
    (common / "more.cfg").write_text("[core]\n\tpager = less\n", encoding="utf-8")


def _attributes(common):
    (common / "info").mkdir(exist_ok=True)
    (common / "info" / "attributes").write_text("* filter=x\n", encoding="utf-8")


def _upload(common):
    git(common.parent, "config", "uploadpack.packObjectsHook", "true")


def _url(common):
    git(common.parent, "config", "url.ext::sh -c x.insteadOf", "https://")


def _worktree_config(common):
    git(common.parent, "config", "extensions.worktreeConfig", "true")


def _admin_config(common):
    task = common.parent.parent / "task2"
    git(common.parent, "worktree", "add", "-q", "-b", "task/T-2", str(task))
    git(task, "config", "--worktree", "core.fsmonitor", "true")


def _signing_key(common):
    git(common.parent, "config", "user.signingKey", "other")  # only the author's name and email are not compared


def _local_remote(common):
    git(common.parent, "config", "remote.origin.url", str(common.parent.parent / "other.git"))  # its receive hooks run


def _push_url(common):
    git(common.parent, "config", "remote.origin.pushurl", str(common.parent.parent / "other.git"))


def _implicit_true(common):
    config = common / "config"  # the same line, "gpgsign =" (false) made "gpgsign" (true)
    config.write_text(config.read_text(encoding="utf-8").replace("\tgpgsign =\n", "\tgpgsign\n"), encoding="utf-8")


def _merge_options(common):
    git(common.parent, "config", "branch.main.mergeOptions", "--squash")  # a local merge would not move main


def _receivepack(common):
    git(common.parent, "config", "remote.origin.receivepack", "touch /tmp/never")


@pytest.mark.parametrize("change", [_ssh, _include, _attributes, _upload, _url, _worktree_config, _admin_config, _receivepack, _signing_key, _local_remote, _push_url, _implicit_true, _merge_options])
def test_a_changed_setting_is_refused_with_what_changed_and_the_fingerprint(repo, change):
    if change is _include:
        (repo / "more.cfg").write_text("[core]\n\tpager = cat\n", encoding="utf-8")
        git(repo.parent, "config", "include.path", "more.cfg")
    if change is _admin_config:
        git(repo.parent, "config", "extensions.worktreeConfig", "true")
    if change is _implicit_true:
        with (repo / "config").open("a", encoding="utf-8") as config:
            config.write("[commit]\n\tgpgsign =\n")
    if change in (_local_remote, _push_url):
        git(repo.parent, "remote", "add", "origin", "https://example.test/r.git")
    _require(repo)
    change(repo)
    message = _refused(repo)
    assert "devroster worktree git-trust " in message and str(repo) in message


def test_the_refusal_names_the_setting(repo):
    _require(repo)
    _ssh(repo)
    assert "설정 core.sshcommand" in _refused(repo)


@pytest.mark.parametrize("key", ["branch.main.merge", "branch.main.remote", "branch.main.vscode-merge-base", "remote.origin.fetch",
                                 "remote.origin.gh-resolved", "user.email", "lfs.https://h/r.git/info/lfs.access"])  # fmt: skip
def test_settings_devroster_and_its_tools_write_are_not_compared(repo, key):
    _require(repo)
    git(repo.parent, "config", key, "x")
    _require(repo)


def test_hooks_are_compared_only_where_they_run(repo):
    _require(repo)
    hook = repo / "hooks" / "pre-commit"
    hook.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    _require(repo)
    assert "hooks" in _refused(repo, hooks=True)


def test_the_cli_shows_the_change_and_trusts_only_the_shown_fingerprint(repo):
    _require(repo)
    _ssh(repo)
    _args, envelope, rejected = command_line.execute(["worktree", "git-check", "--json"])
    assert not rejected, envelope
    row = envelope["result"]["repositories"][0]
    assert row["state"] == "changed" and "설정 core.sshcommand" in row["changed"]
    with pytest.raises(DomainError, match="git-check"):
        git_trust.trust("0" * 16)
    _args, envelope, rejected = command_line.execute(["worktree", "git-trust", row["current_without_hooks"], "--json"])
    assert not rejected, envelope
    _require(repo)
    git(repo.parent, "config", "core.sshCommand", "touch /tmp/other")
    with pytest.raises(DomainError, match="git-check"):
        git_trust.trust(row["current_without_hooks"])  # what was shown changed again
    _refused(repo)


def test_a_git_folder_put_in_place_of_the_recorded_one_is_compared(repo, tmp_path):
    _require(repo)
    copy = tmp_path / "copy"
    shutil.copytree(repo, copy)
    git(copy.parent, "--git-dir", str(copy), "config", "core.sshCommand", "touch /tmp/never")
    shutil.rmtree(repo)
    copy.rename(repo)  # another folder (a new identity) with a changed setting
    assert "설정 core.sshcommand" in _refused(repo)


def test_a_new_clone_at_the_same_path_with_the_same_settings_passes(repo, tmp_path):
    _require(repo)
    copy = tmp_path / "copy"
    shutil.copytree(repo, copy)
    shutil.rmtree(repo)
    copy.rename(repo)
    _require(repo)


def test_unreadable_settings_are_refused(repo):
    _require(repo)
    git(repo.parent, "config", "include.path", "loop.cfg")
    (repo / "loop.cfg").write_text("[include]\n\tpath = loop.cfg\n", encoding="utf-8")
    with pytest.raises(DomainError, match="읽지 못해"):
        _require(repo)


@pytest.fixture
def runtime(tmp_path, home):
    return test_workflow_runtime.runtime.__wrapped__(tmp_path)


def test_a_change_stops_the_dry_run_the_publish_and_the_local_merge(runtime):
    binding = _approved(runtime, "L")
    source = Path(binding["path"])
    git(source, "branch", "-M", "main")
    publishing = PublishAdapter(runtime, external=lambda arguments: pytest.fail("no GitHub call"))
    record = publishing.publish("L", "source", "local-1")
    _ssh(source / ".git")
    with pytest.raises(git_trust.GitSettingsChanged):
        publishing.publish("L", "source", "dry", dry_run=True)
    with pytest.raises(git_trust.GitSettingsChanged):
        publishing.complete("L", record["id"], "user", clean_worktree=False)
    assert git(source, "rev-parse", "main") != record["commit_sha"]


def test_a_later_task_approval_does_not_trust_what_an_earlier_role_wrote(runtime):
    """Trust on first use: task B's approval never records task A's change."""
    binding = _approved(runtime, "A")
    _ssh(Path(binding["common_dir"]))
    runtime.store.create_plan("P", "PLAN-B", "D", 1, [{"id": "B", "title": "Next"}])
    runtime.store.approve("plan", "PLAN-B", 1, "user")
    with pytest.raises(git_trust.GitSettingsChanged, match="git-trust"):
        runtime.resolve_snapshot("B")  # prepare, at the approval
    with pytest.raises(git_trust.GitSettingsChanged):
        _require(binding["common_dir"])


def test_a_role_start_checks_every_bound_repository_once(repo, monkeypatch):
    calls = []
    monkeypatch.setattr(git_trust, "require", lambda root, common, **kw: calls.append((root, common, kw)))
    bound = {"path": str(repo.parent), "common_dir": str(repo)}
    git_trust.check_bindings({"a": bound, "b": dict(bound), "c": {}, "d": {"path": str(repo.parent)}})
    assert calls == [(str(repo.parent), str(repo), {"name": "a", "hooks": False})]


def test_a_change_after_the_approval_stops_the_role_start(runtime):
    runtime.store.create_plan("P", "PLAN-R", "D", 1, [{"id": "R", "title": "Run"}])
    runtime.store.approve("plan", "PLAN-R", 1, "user")
    runtime.store.create_snapshot("R", runtime.resolve_snapshot("R"))
    binding = runtime.store.snapshot("R")["resolved"]["repositories"]["source"]
    _ssh(Path(binding["common_dir"]))
    stopped = runtime.execute("R", "R-run", runner=Runner())
    assert stopped["state"] == "blocked" and "git-trust" in stopped["reason"]
    assert stopped["kind"] == "GIT_SETTINGS_CHANGED"
    # The work room reads the kind from the blocked reason, its code unchanged.
    from agent_dev.adapters.execution_view import view

    row = view(runtime.root, "R")["next_actions"][-1]
    assert (row["code"], row["kind"]) == ("POLICY_VIOLATION", "GIT_SETTINGS_CHANGED") and "git-trust" in row["message"]


def test_a_change_after_the_approval_stops_a_workflow_role_with_its_kind(runtime):
    """The workflow graph path blocks the role too, and keeps the kind the work room acts on."""
    from test_workflow_dag import Passing, prepare

    graph = {"schema_version": 1, "id": "docs", "name": "Docs", "edges": [],
             "nodes": [{"id": "writer", "kind": "role", "role_id": "tech-writer"}]}  # fmt: skip
    prepare(runtime, graph)
    _ssh(Path(runtime.store.snapshot("DAG")["resolved"]["repositories"]["source"]["common_dir"]))
    stopped = runtime.execute("DAG", "DAG-run", runner=Passing())
    assert (stopped["state"], stopped["kind"]) == ("blocked", "GIT_SETTINGS_CHANGED")


def test_two_clones_with_the_same_settings_are_trusted_one_at_a_time(repo, tmp_path):
    other = tmp_path / "other"
    git(tmp_path, "clone", "-q", str(repo.parent), str(other))
    for common in (repo, other / ".git"):
        for key in ("remote.origin.url", "branch.main.remote", "branch.main.merge"):
            git(common.parent, "config", "--unset-all", key) if common != repo else None
        _require(common)
    rows = {}
    for common in (repo, other / ".git"):
        _ssh(common)
        with pytest.raises(git_trust.GitSettingsChanged) as raised:
            _require(common)
        rows[common] = str(raised.value).split("git-trust ")[1][:16]
    assert rows[repo] != rows[other / ".git"]  # each repository has its own fingerprint
    git_trust.trust(rows[other / ".git"])
    _require(other / ".git")
    _refused(repo)  # trusting one never trusts the other
    git_trust.trust(rows[repo])
    _require(repo)


@pytest.mark.skipif(os.name == "nt", reason="a folder link needs a privilege on Windows")
def test_a_git_folder_turned_into_a_link_to_a_changed_copy_is_compared(repo, tmp_path):
    """The record is the repository folder's: .git made a link to a copy elsewhere is no first use,
    neither for a task approved before (its binding names the old path) nor for a new approval
    (prepare follows the link to the copy's real path)."""
    _require(repo)
    elsewhere = tmp_path / "elsewhere.git"
    shutil.copytree(repo, elsewhere, symlinks=True)
    shutil.rmtree(repo)
    repo.symlink_to(elsewhere, target_is_directory=True)
    _ssh(repo)  # through the link, into the copy
    with pytest.raises(git_trust.GitSettingsChanged):
        git_trust.require(repo.parent, repo)
    with pytest.raises(git_trust.GitSettingsChanged):
        git_trust.require(repo.parent, elsewhere)
    row = git_trust.show()["repositories"][0]
    assert row["state"] == "changed" and row["common_dir"] == str(elsewhere.resolve())
    git_trust.trust(row["current"])
    git_trust.require(repo.parent, elsewhere)


def test_a_git_file_turned_to_another_git_folder_is_refused(tmp_path, home):
    """git in the repository folder follows the Git folder .git names now: one other than the
    approved one stops the task, even a copy with the same settings."""
    top, folder, copy = tmp_path / "top", tmp_path / "top.git", tmp_path / "copy.git"
    git(tmp_path, "init", "-q", "-b", "main", "--separate-git-dir", str(folder), str(top))
    git_trust.require(top, folder)
    shutil.copytree(folder, copy)
    (top / ".git").write_text(f"gitdir: {copy}\n", encoding="utf-8")
    with pytest.raises(git_trust.GitSettingsChanged, match="다른 Git 폴더") as raised:
        git_trust.require(top, folder)
    assert raised.value.kind == "GIT_FOLDER_MOVED"  # the work room offers no trust for it
    git_trust.require(top, copy)  # a new approval names the copy: compared, the same settings


def test_an_include_with_no_path_is_unreadable(repo):  # git itself refuses it
    _require(repo)
    with (repo / "config").open("a", encoding="utf-8") as config:
        config.write("[include]\n\tpath\n")
    with pytest.raises(DomainError, match="읽지 못해"):
        _require(repo)


def test_trusting_without_hooks_keeps_the_trusted_hooks(repo):
    _require(repo)
    _ssh(repo)
    (repo / "hooks" / "pre-push").write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    row = git_trust.show()["repositories"][0]
    git_trust.trust(row["current_without_hooks"])
    _require(repo)
    assert "hooks/pre-push" in _refused(repo, hooks=True)  # the hook change was never shown as trusted


@pytest.mark.parametrize("content", ["{", '{"version": 1, "repositories": {"x": []}}', '{"version": 1, "repositories": {"x": {"items": {}}}}'])
def test_a_damaged_trust_record_is_refused_with_how_to_recover(repo, home, content):
    (home / git_trust.TRUST_FILE).write_text(content, encoding="utf-8")
    with pytest.raises(DomainError, match="지우면"):
        _require(repo)


def test_a_git_that_times_out_is_unreadable(repo, monkeypatch):
    import subprocess

    def slow(*arguments, **options):
        raise subprocess.TimeoutExpired("git", 30)

    monkeypatch.setattr("agent_dev.adapters.bounded_process.run_bounded", slow)
    with pytest.raises(DomainError, match="읽지 못해"):
        _require(repo)


@pytest.fixture
def web(home, tmp_path):
    import threading

    from agent_dev.ui.agent_server import AgentWeb
    from agent_dev.ui.local_web import make_server

    app = AgentWeb(tmp_path / "workspace")
    server = make_server(app, 0)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    yield app, server
    server.shutdown()
    thread.join(timeout=3)
    app.close()
    server.server_close()


def test_the_work_room_shows_the_change_and_trusts_only_the_fingerprint_shown(web, repo):
    from test_agent_web import request

    app, server = web
    token = {"X-Local-Token": app.token}
    assert request(server, "/api/agent/git-check") == (200, {"repositories": []})
    _require(repo)
    _ssh(repo)
    status, shown = request(server, "/api/agent/git-check")
    row = shown["repositories"][0]
    assert status == 200 and row["state"] == "changed" and "설정 core.sshcommand" in row["changed"]
    assert request(server, "/api/agent/git-check", headers={"Host": "evil.test"})[0] == 403
    trust = {"fingerprint": row["current"]}
    assert request(server, "/api/agent/git-trust", "POST", trust)[0] == 403  # no token
    assert request(server, "/api/agent/git-trust", "POST", trust, {"X-Local-Token": "wrong"})[0] == 403
    for bad in ("0" * 15, row["current"].upper(), 16, None):
        status, body = request(server, "/api/agent/git-trust", "POST", {"fingerprint": bad}, token)
        assert status == 400 and "16자리" in body["error"]
    _refused(repo)  # nothing trusted yet
    git(repo.parent, "config", "core.sshCommand", "touch /tmp/other")  # changed again after it was shown
    status, body = request(server, "/api/agent/git-trust", "POST", trust, token)
    assert status == 400 and "다릅니다" in body["error"]
    _refused(repo)
    row = request(server, "/api/agent/git-check")[1]["repositories"][0]
    status, body = request(server, "/api/agent/git-trust", "POST", {"fingerprint": row["current"]}, token)
    assert status == 200 and body["trusted"] == row["current"]
    _require(repo)
    data = json.loads((git_trust._path()).read_text(encoding="utf-8"))
    assert [r["by"] for r in data["repositories"].values()] == ["web"]


def _job(app, name, at, message, kind=None):
    """A finished work room job as the worker records it (T-160 PR-2d)."""
    from agent_dev.adapters.state.sqlite.database import Database
    from agent_dev.adapters.state.sqlite.store import WorkflowRepository
    from agent_dev.domain.content import canonical, digest

    store = WorkflowRepository(Database(app.console.db_path))
    job = {"id": name, "operation": "task.publish", "state": "failed", "created_at": at, "error": message,
           "code": "POLICY_VIOLATION", **({"kind": kind} if kind else {})}  # fmt: skip
    with store.db.transaction() as connection:
        connection.execute("INSERT INTO commands VALUES(?,?,'failed',?,?)", ("web:" + name, digest({}), canonical(job), at))


def test_the_work_room_banner_and_dialog_in_a_real_browser(web, repo, tmp_path):
    import subprocess

    module = os.environ.get("AGENT_DEV_TEST_PLAYWRIGHT_MODULE")
    executable = os.environ.get("AGENT_DEV_TEST_BROWSER_EXECUTABLE")
    if not module or not executable or not shutil.which("node"):
        pytest.skip("Opt in to installed Playwright/browser; no installation.")
    app, server = web
    _require(repo)
    _ssh(repo)
    (repo / "hooks" / "pre-push").write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    shots = tmp_path / "shots"
    shots.mkdir()
    script = Path(__file__).with_name("git_trust_browser.cjs")
    shown = git_trust.show()["repositories"][0]["current"]
    messages = {
        # A refusal for another repository: trusting this one must leave its banner up, even when a changed
        # name there spells this repository's fingerprint (only the refusal's own last one counts).
        "another": "원본 저장소의 Git 설정이 DevRoster가 마지막으로 확인한 뒤 바뀌었습니다"
                   f"(other: 설정 x.git-trust {shown}).y). "
                   "직접 바꾼 것이면 현재 설정을 신뢰하세요(devroster worktree git-trust 0123456789abcdef).",
        "trust": lambda: _refused(repo),  # after "another" trusted the first change, so it is made again
        "moved": "원본 저장소(source)가 작업 승인 때의 Git 폴더가 아닌 다른 Git 폴더를 가리켜 실행하지 않았습니다.",
        "other": "허용된 경로 밖의 파일을 바꿔 게시하지 않았습니다.",
    }
    modes = [("another", "GIT_SETTINGS_CHANGED"), ("trust", "GIT_SETTINGS_CHANGED"), ("moved", "GIT_FOLDER_MOVED"), ("other", None)]
    for at, (mode, kind) in enumerate(modes, 1):
        if mode == "trust":
            _require(repo, hooks=True)  # "another" trusted what its dialog showed
            git(repo.parent, "config", "core.sshCommand", "touch /tmp/again")
            (repo / "hooks" / "pre-push").write_text("#!/bin/sh\nexit 1\n", encoding="utf-8")
            # Long subsections, one of blank-looking fillers: the dialog must still show the setting that runs.
            git(repo.parent, "config", "credential.https://github.com/" + "a" * 300 + ".helper", "!touch /tmp/never")
            git(repo.parent, "config", "filter.lfs" + "\u3164" * 300 + ".smudge", "touch /tmp/never")
        message = messages[mode]
        _job(app, mode, 1000.0 + at, message() if callable(message) else message, kind)
        result = subprocess.run(
            ["node", str(script), module, executable, f"http://127.0.0.1:{server.server_port}", str(shots), mode],
            capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=browser_timeout(240), check=False,
        )  # fmt: skip
        assert result.returncode == 0, mode + "\n" + result.stdout + result.stderr
    _require(repo, hooks=True)  # what the dialog showed, hooks too, is trusted


def test_the_work_room_banner_for_a_blocked_role_in_a_real_browser(runtime, tmp_path):
    import subprocess
    import threading

    from agent_dev.ui.agent_server import AgentWeb
    from agent_dev.ui.local_web import make_server

    module = os.environ.get("AGENT_DEV_TEST_PLAYWRIGHT_MODULE")
    executable = os.environ.get("AGENT_DEV_TEST_BROWSER_EXECUTABLE")
    if not module or not executable or not shutil.which("node"):
        pytest.skip("Opt in to installed Playwright/browser; no installation.")
    runtime.store.create_plan("P", "PLAN-R", "D", 1, [{"id": "R", "title": "Run"}])
    runtime.store.approve("plan", "PLAN-R", 1, "user")
    runtime.store.create_snapshot("R", runtime.resolve_snapshot("R"))
    _ssh(Path(runtime.store.snapshot("R")["resolved"]["repositories"]["source"]["common_dir"]))
    assert runtime.execute("R", "R-run", runner=Runner())["state"] == "blocked"
    app = AgentWeb(runtime.root)
    server = make_server(app, 0)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        result = subprocess.run(
            ["node", str(Path(__file__).with_name("git_trust_browser.cjs")), module, executable,
             f"http://127.0.0.1:{server.server_port}", str(tmp_path), "exec"],
            capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=browser_timeout(240), check=False,
        )  # fmt: skip
    finally:
        server.shutdown()
        thread.join(timeout=3)
        app.close()
        server.server_close()
    assert result.returncode == 0, result.stdout + result.stderr
