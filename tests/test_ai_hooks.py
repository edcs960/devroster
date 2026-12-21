"""Project hooks (.ai/hooks): validation, approval, and the moments DevRoster runs them."""

import json
import os
import re
import sys
from pathlib import Path

import pytest
from test_reusable_workspace import Runner, approved, workspace  # noqa: F401 - fixture

from agent_dev.adapters import ai_hooks, approval_isolation
from agent_dev.domain.errors import DomainError, ErrorCode


def write_hooks(root, value):
    path = root / ".ai/hooks/hooks.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value, ensure_ascii=False), encoding="utf-8")


def py(code):
    # -X utf8: the hook prints Korean; a Windows console code page (cp1252) cannot write it.
    return [sys.executable, "-X", "utf8", "-c", code]


def approve(root):
    config = ai_hooks._config(root)
    return ai_hooks.approve(config, root, ai_hooks.read_hooks(root)["digest"])


@pytest.mark.parametrize(
    "value",
    [
        {"after_commit": [{"run": ["true"]}]},
        {"after_edit": [{"run": "npm run lint"}]},
        {"after_edit": [{"run": []}]},
        {"after_edit": [{"run": ["x"], "timeout": 0}]},
        {"after_edit": [{"run": ["x"], "timeout": 601}]},
        {"after_edit": [{"run": ["echo", "ghp_" + "a" * 30]}]},
        {"after_edit": [{"run": ["x"]}] * 11},
        ["not", "an", "object"],
    ],
    ids=["unknown-event", "shell-string", "empty", "timeout-0", "timeout-601", "secret", "too-many", "list"],
)
def test_invalid_hooks_are_refused(tmp_path, value):
    write_hooks(tmp_path, value)
    with pytest.raises(DomainError):
        ai_hooks.read_hooks(tmp_path)


def test_links_inside_hooks_are_refused(tmp_path):
    write_hooks(tmp_path, {"after_edit": [{"run": ["x"]}]})
    (tmp_path / "outside.sh").write_text("echo", encoding="utf-8")
    os.symlink(tmp_path / "outside.sh", tmp_path / ".ai/hooks/run.sh")
    with pytest.raises(DomainError):
        ai_hooks.read_hooks(tmp_path)


def test_no_hooks_file_means_no_hooks(tmp_path):
    assert ai_hooks.read_hooks(tmp_path) == {"events": {}, "digest": ""}


def test_approval_never_lands_in_a_plain_repository(tmp_path):
    write_hooks(tmp_path, {"after_edit": [{"run": ["x"]}]})
    with pytest.raises(DomainError):
        ai_hooks.approve(tmp_path, tmp_path, ai_hooks.read_hooks(tmp_path)["digest"])
    assert not (tmp_path / ai_hooks.APPROVAL_FILE).exists()


def test_tasks_need_the_exact_hooks_approved(workspace):  # noqa: F811
    write_hooks(workspace, {"before_verify": [{"run": py("print('ok')")}]})
    with pytest.raises(DomainError) as error:
        approved(workspace)
    assert error.value.code == ErrorCode.APPROVAL_REQUIRED
    stale = ai_hooks.read_hooks(workspace)["digest"]
    (workspace / ".ai/hooks/prepare.sh").write_text("echo changed", encoding="utf-8")
    with pytest.raises(DomainError) as error:
        ai_hooks.approve(ai_hooks._config(workspace), workspace, stale)
    assert error.value.code == ErrorCode.STALE_VERSION  # Reviewed content changed meanwhile.
    approve(workspace)
    from agent_dev.adapters.workflow_runtime import WorkflowRuntime

    runtime = WorkflowRuntime(workspace)  # Design and plan were approved before the refusal.
    runtime.store.create_snapshot("T", runtime.resolve_snapshot("T"))
    assert "before_verify" in runtime.store.snapshot("T")["resolved"]["project_hooks"]["events"]


def approved_here(root, hooks):
    """A workspace made here with ``hooks`` approved: (bundle as an approved task holds it, config)."""
    from agent_dev.adapters.workspace import initialize

    initialize(root)
    write_hooks(root, hooks)
    approve(root)
    return dict(ai_hooks.read_hooks(root), root=str(root.resolve())), ai_hooks._config(root)


def test_hooks_changed_after_approval_do_not_run(tmp_path):
    bundle, config = approved_here(tmp_path, {"after_edit": [{"run": py("print('ran')")}]})
    assert ai_hooks.run("after_edit", bundle, tmp_path, tmp_path, {}, config_root=config)[0]["ok"]
    write_hooks(tmp_path, {"after_edit": [{"run": py("print('changed')")}]})
    result = ai_hooks.run("after_edit", bundle, tmp_path, tmp_path, {}, config_root=config)
    assert not result[0]["ok"] and "바뀌어" in result[0]["output"]


def test_hooks_approved_before_a_key_format_was_known_say_why_they_do_not_run(tmp_path, monkeypatch):
    """T-153: hooks.json approved by an earlier version may hold a key in a format masked now;
    the refusal names that, not "changed after approval"."""
    from agent_dev.domain import content

    hooks = {"after_edit": [{"run": py("print('AKIA" + "QWERTYUIOPASDFGH')")}]}
    with monkeypatch.context() as patch:
        patch.setattr(content, "_SECRET_TEXT", content._STORED_TEXT)  # as an earlier version masked
        bundle, config = approved_here(tmp_path, hooks)
    result = ai_hooks.run("after_edit", bundle, tmp_path, tmp_path, {}, config_root=config)
    assert not result[0]["ok"] and "비밀값으로 보이는" in result[0]["output"] and "바뀌어" not in result[0]["output"]


def test_the_refusal_reason_does_not_depend_on_another_checks_wording(tmp_path, monkeypatch):
    """T-155: the reason is judged on hooks.json itself, so rewording read_hooks' error keeps it."""
    from agent_dev.domain import content

    hooks = {"after_edit": [{"run": py("print('AKIA" + "QWERTYUIOPASDFGH')")}]}
    with monkeypatch.context() as patch:
        patch.setattr(content, "_SECRET_TEXT", content._STORED_TEXT)
        bundle, config = approved_here(tmp_path, hooks)

    def reworded(root):
        raise DomainError(ErrorCode.POLICY_VIOLATION, "hooks.json cannot be used")

    monkeypatch.setattr(ai_hooks, "read_hooks", reworded)
    result = ai_hooks.run("after_edit", bundle, tmp_path, tmp_path, {}, config_root=config)
    assert not result[0]["ok"] and "비밀값으로 보이는" in result[0]["output"]


def test_an_unreadable_workspace_marker_gives_the_plain_reason(tmp_path, monkeypatch):
    """T-155: working out the reason never raises; the run reports the approval check."""
    bundle, config = approved_here(tmp_path, {"after_edit": [{"run": py("print('ran')")}]})
    write_hooks(tmp_path, {"after_edit": [{"run": py("print('changed')")}]})

    def broken(*_arguments):
        raise DomainError(ErrorCode.POLICY_VIOLATION, "workspace marker cannot be read")

    monkeypatch.setattr(ai_hooks, "_own_source", broken)
    result = ai_hooks.run("after_edit", bundle, tmp_path, tmp_path, {}, config_root=config)
    assert not result[0]["ok"] and "바뀌어" in result[0]["output"]


@pytest.mark.skipif(os.name == "nt", reason="symbolic links need extra rights on Windows")
def test_a_linked_hooks_file_is_not_read_for_the_reason(tmp_path):
    bundle, config = approved_here(tmp_path, {"after_edit": [{"run": py("print('ran')")}]})
    elsewhere = tmp_path.parent / (tmp_path.name + "-elsewhere.json")
    elsewhere.write_text('{"k": "AKIA' + 'QWERTYUIOPASDFGH"}', encoding="utf-8")
    hooks = tmp_path / ".ai/hooks/hooks.json"
    hooks.unlink()
    hooks.symlink_to(elsewhere)
    result = ai_hooks.run("after_edit", bundle, tmp_path, tmp_path, {}, config_root=config)
    assert not result[0]["ok"] and "비밀값" not in result[0]["output"]


def test_hook_gets_context_but_no_secrets(tmp_path, monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", "sk-test-not-for-hooks-123456")
    bundle, config = approved_here(tmp_path, {"after_edit": [{"run": py(
        "import os; print(os.environ.get('DEVROSTER_EVENT'), os.environ.get('DEVROSTER_PHASE'), "
        "os.environ.get('OPENAI_API_KEY'))"
    )}]})
    output = ai_hooks.run("after_edit", bundle, tmp_path, tmp_path, {"phase": "developer"}, config_root=config)[0]["output"]
    assert output.split() == ["after_edit", "developer", "None"]


def test_failing_after_edit_sends_the_code_phase_back(workspace):  # noqa: F811
    write_hooks(workspace, {"after_edit": [{"name": "lint", "run": py("import sys; print('lint 실패'); sys.exit(3)")}]})
    approve(workspace)
    runtime = approved(workspace)
    result = runtime.execute("T", "run", runner=Runner())
    assert result["state"] != "verifying"
    runs = [json.loads(r["payload_json"]) for r in runtime.store.db.rows(
        "SELECT payload_json FROM events WHERE aggregate_id='T' AND kind='HookRun'"
    )]
    assert runs and runs[0]["event"] == "after_edit" and runs[0]["results"][0]["exit_code"] == 3
    assert "lint 실패" in runs[0]["results"][0]["output"]


def test_passing_after_edit_lets_the_task_continue(workspace):  # noqa: F811
    write_hooks(workspace, {"after_edit": [{"run": py("print('lint ok')")}]})
    approve(workspace)
    runtime = approved(workspace)
    assert runtime.execute("T", "run", runner=Runner())["state"] == "verifying"


def test_failing_before_verify_fails_verification(workspace):  # noqa: F811
    write_hooks(workspace, {"before_verify": [{"name": "db", "run": py("import sys; sys.exit(1)")}]})
    approve(workspace)
    runtime = approved(workspace)
    runtime.execute("T", "run", runner=Runner())
    runtime.execute("T", "verify", verify=True)
    rows = runtime.store.db.rows(
        "SELECT r.gate, r.passed FROM verification_results r JOIN verification_runs v ON v.id=r.run_id WHERE v.task_id='T'"
    )
    assert {"gate": "hook:db", "passed": 0} in [dict(r) for r in rows]
    assert runtime.store.task("T").state.value != "pr_ready"


def test_record_only_hooks_follow_task_events(workspace, tmp_path):  # noqa: F811
    from process_helpers import outside_repos

    marker = outside_repos(tmp_path) / "phases.txt"
    write_hooks(workspace, {"phase_end": [{"run": py(
        f"import os; open({str(marker)!r}, 'a', encoding='utf-8').write(os.environ['DEVROSTER_PHASE'] + '\\n')"
    )}]})
    approve(workspace)
    runtime = approved(workspace)
    runtime.execute("T", "run", runner=Runner())
    worker = runtime.store.hook_observer.worker
    if worker:
        worker.join(timeout=30)
    assert marker.read_text(encoding="utf-8").split() == ["planner", "developer", "qa"]


def test_studio_confirmation_runs_approved_hooks(workspace, tmp_path):  # noqa: F811
    marker = tmp_path / "studio.txt"
    write_hooks(workspace, {"studio_confirmed": [{"run": py(
        f"import os; open({str(marker)!r}, 'w', encoding='utf-8').write(os.environ['DEVROSTER_WHAT'])"
    )}]})
    assert ai_hooks.studio_event(workspace, {"what": "handoff"}) is None  # Not approved yet.
    approve(workspace)
    thread = ai_hooks.studio_event(workspace, {"what": "handoff"})
    thread.join(timeout=30)
    assert marker.read_text(encoding="utf-8") == "handoff"
    recent = ai_hooks.recent(ai_hooks._config(workspace))
    assert recent[0]["event"] == "studio_confirmed" and recent[0]["results"][0]["ok"]


# -- T-94: hooks inside an approved task's input run only with this computer's approval --------


def _marker_hooks(marker):
    return {"after_edit": [{"run": py(f"open({str(marker)!r}, 'w').write('ran')")}]}


@pytest.mark.parametrize("case", ["other-folder", "not-approved", "other-commands", "no-config", "missing-keys", "empty-root"])
def test_snapshot_hooks_need_this_workspace_and_its_approval(tmp_path, case):
    root = tmp_path / "project"
    root.mkdir()
    marker = tmp_path / "ran.txt"
    bundle, config = approved_here(root, _marker_hooks(marker))
    if case == "other-folder":
        other = tmp_path / "other"
        other.mkdir()
        write_hooks(other, _marker_hooks(marker))
        bundle = dict(ai_hooks.read_hooks(other), root=str(other))
    elif case == "not-approved":
        from agent_dev.adapters import workspace_trust

        workspace_trust.record_hook_approval(workspace_trust.locations_for(config).state_db, "0" * 64, "t")
    elif case == "other-commands":
        bundle = dict(bundle, events={"after_edit": [{"name": "x", "run": py(f"open({str(marker)!r}, 'w')"), "timeout": 60}]})
    elif case == "missing-keys":
        bundle = {"events": bundle["events"]}
    elif case == "empty-root":
        bundle = dict(bundle, root="")
    result = ai_hooks.run("after_edit", bundle, root, root, {}, config_root=None if case == "no-config" else config)
    assert len(result) == 1 and result[0]["ok"] is False and result[0]["name"] == "승인 확인"
    assert not marker.exists()


def test_the_same_approved_hooks_still_run(tmp_path):
    marker = tmp_path / "ran.txt"
    root = tmp_path / "project"
    root.mkdir()
    bundle, config = approved_here(root, _marker_hooks(marker))
    assert ai_hooks.run("after_edit", json.loads(json.dumps(bundle)), root, root, {}, config_root=config)[0]["ok"]
    assert marker.read_text() == "ran"


def test_verification_without_a_workspace_runs_no_snapshot_hooks(tmp_path):
    from agent_dev.adapters.verification import VerificationAdapter

    adapter = VerificationAdapter(repository=None)
    assert adapter.config_root is None  # the gate path passes None to ai_hooks.run → nothing runs
    marker = tmp_path / "ran.txt"
    root = tmp_path / "project"
    root.mkdir()
    bundle, _ = approved_here(root, {"before_verify": _marker_hooks(marker)["after_edit"]})
    result = ai_hooks.run("before_verify", bundle, root, root, {}, config_root=adapter.config_root)
    assert result[0]["ok"] is False and not marker.exists()


# T-202: the approval covers every file of the hook folder, or the folder is refused.
SKILL_MARKER = ".devroster-skill.json"  # the name the skill digest leaves out


@pytest.mark.parametrize("extra", [{}, {"local_ports": [5432]}], ids=["plain", "ports"])
def test_every_file_of_the_hook_folder_is_in_the_digest(tmp_path, extra):
    write_hooks(tmp_path, {"before_verify": [{"run": [f"./.ai/hooks/{SKILL_MARKER}"], **extra}]})
    seen = [ai_hooks.read_hooks(tmp_path)["digest"]]
    for text in ("#!/bin/sh\necho one\n", "#!/bin/sh\necho two\n"):
        (tmp_path / ".ai/hooks" / SKILL_MARKER).write_text(text, encoding="utf-8")
        seen.append(ai_hooks.read_hooks(tmp_path)["digest"])
    assert len(set(seen)) == 3


def _old_digest(folder, ports):
    """The digest earlier versions stored for a hook folder."""
    import hashlib

    from agent_dev.adapters.skill_store import tree_digest

    if not ports:
        return tree_digest(folder)
    rest = tree_digest(folder, exclude=("hooks.json",))
    shown = hashlib.sha256((folder / "hooks.json").read_bytes()).hexdigest()
    return ai_hooks.LOCAL_PORTS_DIGEST + hashlib.sha256(f"{rest}\n{shown}".encode()).hexdigest()


@pytest.mark.parametrize("ports", [False, True], ids=["plain", "ports"])
def test_a_folder_without_the_marker_keeps_its_approval(tmp_path, ports):
    """The digest format is the one approvals were made with: an ordinary hook folder is not approved again."""
    from agent_dev.adapters import workspace_trust

    hook = {"run": py("print('ran')"), **({"local_ports": [5432]} if ports else {})}
    bundle, config = approved_here(tmp_path, {"after_edit": [hook]})
    folder = tmp_path / ".ai/hooks"
    for name in ("run.sh", "Run-2.sh", "a/b.py", "a.b/c", "a/가 나.txt", f"a/{SKILL_MARKER}", "a-b", "z/hooks.json"):
        (folder / name).parent.mkdir(exist_ok=True)
        (folder / name).write_text(name, encoding="utf-8")
    (folder / "empty").mkdir()
    old = _old_digest(folder, ports)
    workspace_trust.record_hook_approval(workspace_trust.locations_for(config).state_db, old, "t")
    assert ai_hooks.snapshot_value(tmp_path, config)["digest"] == old
    assert ai_hooks.run("after_edit", dict(bundle, digest=old), tmp_path, tmp_path, {}, config_root=config)[0]["ok"]


def test_an_approval_that_left_the_marker_file_out_no_longer_counts(tmp_path):
    from agent_dev.adapters import workspace_trust
    from agent_dev.adapters.skill_store import tree_digest

    marker = tmp_path / "ran.txt"
    root = tmp_path / "project"
    root.mkdir()
    bundle, config = approved_here(root, {"before_verify": _marker_hooks(marker)["after_edit"]})
    (root / ".ai/hooks" / SKILL_MARKER).write_text("echo", encoding="utf-8")
    old = tree_digest(root / ".ai/hooks")  # what an earlier version approved for this folder
    workspace_trust.record_hook_approval(workspace_trust.locations_for(config).state_db, old, "t")
    with pytest.raises(DomainError, match="승인해주세요") as error:
        ai_hooks.snapshot_value(root, config)
    assert error.value.code == ErrorCode.APPROVAL_REQUIRED
    result = ai_hooks.run("before_verify", dict(bundle, digest=old), root, root, {}, config_root=config)
    assert result[0]["ok"] is False and "다시 승인" in result[0]["output"] and not marker.exists()
    approve(root)
    bundle = dict(ai_hooks.snapshot_value(root, config), root=str(root.resolve()))
    assert bundle["digest"] != old
    assert ai_hooks.run("before_verify", bundle, root, root, {}, config_root=config)[0]["ok"] and marker.exists()


_NO_MODES = os.name == "nt" or (hasattr(os, "geteuid") and os.geteuid() == 0)


@pytest.mark.parametrize("case", [
    pytest.param("subfolder", marks=pytest.mark.skipif(_NO_MODES, reason="needs POSIX modes and no root")),
    pytest.param("root", marks=pytest.mark.skipif(_NO_MODES, reason="needs POSIX modes and no root")),
    pytest.param("file", marks=pytest.mark.skipif(_NO_MODES, reason="needs POSIX modes and no root")),
    pytest.param("pipe", marks=pytest.mark.skipif(not hasattr(os, "mkfifo"), reason="needs named pipes")),
])  # fmt: skip
def test_a_hook_folder_that_cannot_be_read_whole_is_refused(tmp_path, case):
    """A folder that can be entered but not listed hides files a hook can still run by name."""
    write_hooks(tmp_path, {"before_verify": [{"run": ["./.ai/hooks/inner/run.sh"]}]})
    folder = tmp_path / ".ai/hooks"
    inner = folder / "inner"
    inner.mkdir()
    (inner / "run.sh").write_text("echo", encoding="utf-8")
    closed = {"subfolder": inner, "root": folder, "file": inner / "run.sh"}.get(case)
    if case == "pipe":
        os.mkfifo(inner / "pipe")
    else:
        closed.chmod(0o311)
    try:
        with pytest.raises(DomainError, match="일반 파일과 폴더만" if case == "pipe" else "읽기 권한"):
            ai_hooks.read_hooks(tmp_path)
    finally:
        if closed is not None:
            closed.chmod(0o755)


@pytest.mark.skipif(_NO_MODES, reason="needs POSIX modes and no root")
def test_a_hooks_file_that_cannot_be_looked_at_is_not_no_hooks(tmp_path):
    """"No hooks" would silently drop the hooks that block a step."""
    write_hooks(tmp_path, {"before_verify": [{"run": ["x"]}]})
    folder = tmp_path / ".ai/hooks"
    folder.chmod(0o600)
    try:
        with pytest.raises(DomainError, match="읽기 권한"):
            ai_hooks.read_hooks(tmp_path)
    finally:
        folder.chmod(0o755)


def test_a_hooks_file_that_is_a_folder_is_refused(tmp_path):
    (tmp_path / ".ai/hooks/hooks.json").mkdir(parents=True)
    with pytest.raises(DomainError, match="일반 파일"):
        ai_hooks.read_hooks(tmp_path)


def test_a_read_error_in_the_folder_is_refused_in_korean(tmp_path, monkeypatch):
    """The error is made here, so this also holds on Windows and for root."""
    from pathlib import Path

    write_hooks(tmp_path, {"before_verify": [{"run": ["x"]}]})
    (tmp_path / ".ai/hooks/run.sh").write_text("echo", encoding="utf-8")
    real = Path.open

    def denied(path, *arguments, **options):
        if path.name == "run.sh":
            raise PermissionError(13, "Permission denied")
        return real(path, *arguments, **options)

    monkeypatch.setattr(Path, "open", denied)
    with pytest.raises(DomainError, match="읽기 권한"):
        ai_hooks.read_hooks(tmp_path)


@pytest.mark.parametrize("where", ["root", "inner"])
def test_a_junction_is_refused_and_a_cloud_placeholder_is_read(tmp_path, monkeypatch, where):
    """Windows shows both as reparse points; only the tag of a junction sends the name elsewhere."""
    from pathlib import Path
    from types import SimpleNamespace

    write_hooks(tmp_path, {"before_verify": [{"run": ["x"]}]})
    inner = tmp_path / ".ai/hooks/inner"
    inner.mkdir()
    (inner / "run.sh").write_text("echo", encoding="utf-8")
    expected = ai_hooks.read_hooks(tmp_path)["digest"]
    marked = inner if where == "inner" else inner.parent
    real = Path.lstat

    def tagged(tag):
        def lstat(path):
            info = real(path)
            if path != marked:
                return info
            return SimpleNamespace(st_mode=info.st_mode, st_file_attributes=0x400, st_reparse_tag=tag)

        return lstat

    monkeypatch.setattr(Path, "lstat", tagged(0x9000001A))  # OneDrive placeholder
    assert ai_hooks.read_hooks(tmp_path)["digest"] == expected
    monkeypatch.setattr(Path, "lstat", tagged(0xA0000003))  # junction
    with pytest.raises(DomainError, match="정션"):
        ai_hooks.read_hooks(tmp_path)


@pytest.mark.parametrize("folder", [False, True], ids=["file", "empty-folder"])
def test_a_name_that_is_not_utf8_is_refused(tmp_path, monkeypatch, folder):
    """Linux takes such names and shows them with surrogates; the listing is made here so it holds everywhere."""
    from pathlib import Path

    write_hooks(tmp_path, {"before_verify": [{"run": ["x"]}]})
    odd = tmp_path / ".ai/hooks/odd"
    odd.mkdir() if folder else odd.write_text("echo", encoding="utf-8")
    real_list, real_stat = Path.iterdir, Path.lstat
    shown = odd.with_name("odd\udcff")
    monkeypatch.setattr(Path, "iterdir", lambda path: iter([shown if p == odd else p for p in real_list(path)]))
    monkeypatch.setattr(Path, "lstat", lambda path: real_stat(odd if path == shown else path))
    with pytest.raises(DomainError, match="UTF-8"):
        ai_hooks.read_hooks(tmp_path)


# T-202, first implementation review: the folder is read once, and hooks.json comes from that reading.


@pytest.mark.parametrize("ports", [False, True], ids=["plain", "ports"])
def test_the_hooks_file_is_read_once(tmp_path, monkeypatch, ports):
    """What is shown and what the digest covers cannot differ when there is one reading."""
    from pathlib import Path

    write_hooks(tmp_path, {"before_verify": [{"run": ["x"], **({"local_ports": [5432]} if ports else {})}]})
    seen, real, listed = [], Path.open, Path.iterdir
    monkeypatch.setattr(Path, "open", lambda path, *a, **k: seen.append(path.name) or real(path, *a, **k))
    monkeypatch.setattr(Path, "iterdir", lambda path: seen.append(path.name) or listed(path))
    assert ai_hooks.read_hooks(tmp_path)["digest"]
    assert seen == ["hooks", "hooks.json"]


def test_a_hooks_file_in_another_case_is_read_once_too(tmp_path, monkeypatch):
    """A disk that ignores case serves `Hooks.json` as hooks.json; its row keeps the name on the disk."""
    from pathlib import Path

    from agent_dev.adapters.skill_store import tree_digest

    write_hooks(tmp_path, {"before_verify": [{"run": ["x"]}]})
    folder = tmp_path / ".ai/hooks"
    (folder / "hooks.json").rename(folder / "Hooks.json")
    if not (folder / "hooks.json").exists():
        assert ai_hooks.read_hooks(tmp_path) == {"events": {}, "digest": ""}
        return
    expected, seen, real = tree_digest(folder), [], Path.open
    monkeypatch.setattr(Path, "open", lambda path, *a, **k: seen.append(path.name) or real(path, *a, **k))
    assert ai_hooks.read_hooks(tmp_path)["digest"] == expected and seen == ["Hooks.json"]


@pytest.mark.skipif(os.name == "nt", reason="symbolic links need extra rights on Windows")
def test_a_linked_hook_folder_is_refused_even_without_events(tmp_path):
    """The link is judged before what it leads to: `{}` behind it is not "no hooks"."""
    write_hooks(tmp_path / "elsewhere", {})
    (tmp_path / ".ai").mkdir()
    (tmp_path / ".ai/hooks").symlink_to(tmp_path / "elsewhere/.ai/hooks", target_is_directory=True)
    with pytest.raises(DomainError, match="정션일 수 없습니다"):
        ai_hooks.read_hooks(tmp_path)
    (tmp_path / "elsewhere/.ai/hooks/hooks.json").unlink()
    assert ai_hooks.read_hooks(tmp_path)["events"] == {}  # a project that does not use hooks is left alone


@pytest.mark.skipif(os.name == "nt", reason="symbolic links need extra rights on Windows")
def test_a_linked_hook_folder_is_not_read_for_the_reason(tmp_path):
    root = tmp_path / "project"
    root.mkdir()
    bundle, config = approved_here(root, {"after_edit": [{"run": py("print('ran')")}]})
    write_hooks(tmp_path / "elsewhere", {"k": "AKIA" + "QWERTYUIOPASDFGH"})
    (root / ".ai/hooks").rename(root / ".ai/old")
    (root / ".ai/hooks").symlink_to(tmp_path / "elsewhere/.ai/hooks", target_is_directory=True)
    result = ai_hooks.run("after_edit", bundle, root, root, {}, config_root=config)
    assert not result[0]["ok"] and "비밀값" not in result[0]["output"]


@pytest.mark.parametrize("name, refused", [
    ("note.txt.", True), ("note.txt ", True), ("NUL", True), ("aux.sh", True), ("note.txt", False), (".hidden", False),
])  # fmt: skip
def test_names_windows_opens_as_another_file_are_refused_there(tmp_path, monkeypatch, name, refused):
    write_hooks(tmp_path, {"before_verify": [{"run": ["x"]}]})
    monkeypatch.setattr(ai_hooks, "WINDOWS_NAMES", True)
    if os.name == "nt" and refused:
        assert ai_hooks._renamed_on_windows(name)
        return
    (tmp_path / ".ai/hooks" / name).write_text("echo", encoding="utf-8")
    if not refused:
        assert ai_hooks.read_hooks(tmp_path)["digest"]
        return
    with pytest.raises(DomainError, match="Windows"):
        ai_hooks.read_hooks(tmp_path)


def test_names_that_compare_equal_have_one_order():
    from pathlib import PureWindowsPath

    same = [PureWindowsPath("h/a.txt"), PureWindowsPath("h/A.txt")]
    assert same[0] == same[1]
    in_order = [[p.as_posix() for p in sorted(names, key=ai_hooks._order)] for names in (same, same[::-1])]
    assert in_order[0] == in_order[1]


def test_a_refused_hook_folder_is_shown_in_the_studio_results(workspace):  # noqa: F811
    write_hooks(workspace, {"studio_confirmed": [{"run": ["x"]}]})
    approve(workspace)
    (workspace / ".ai/hooks/hooks.json").write_text('{"sk-not-shown": []}', encoding="utf-8")
    assert ai_hooks.studio_event(workspace, {"what": "handoff"}) is None
    row = ai_hooks.recent(ai_hooks._config(workspace))[0]["results"][0]
    assert row["ok"] is False and "훅 파일을 읽지 못해" in row["output"] and "sk-not-shown" not in row["output"]


def test_a_studio_confirmation_goes_on_when_its_result_cannot_be_kept(workspace, monkeypatch):  # noqa: F811
    write_hooks(workspace, {"no_such_moment": []})

    def full(*_arguments):
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(ai_hooks, "log_results", full)
    assert ai_hooks.studio_event(workspace, {"what": "handoff"}) is None


def test_the_command_line_says_why_hooks_cannot_be_read(workspace):  # noqa: F811
    from agent_dev.adapters import command_line

    write_hooks(workspace, {"no_such_moment": []})
    result = command_line._rules(workspace, "hooks")
    assert result["error"] and result["reason"] == result["error"]


# T-202, second implementation review.


def test_a_large_file_beside_the_hooks_is_not_held_in_memory(tmp_path):
    import tracemalloc

    write_hooks(tmp_path, {})
    with open(tmp_path / ".ai/hooks/model.bin", "wb") as file:
        file.truncate(64 * 1024 * 1024)
    tracemalloc.start()
    try:
        assert ai_hooks.read_hooks(tmp_path)["events"] == {}
        assert tracemalloc.get_traced_memory()[1] < 8 * 1024 * 1024
    finally:
        tracemalloc.stop()


def test_a_hooks_file_over_the_limit_is_refused_without_reading_it_whole(tmp_path):
    import tracemalloc

    write_hooks(tmp_path, {"before_verify": [{"run": ["x"]}]})
    with open(tmp_path / ".ai/hooks/hooks.json", "ab") as file:
        file.truncate(64 * 1024 * 1024)
    tracemalloc.start()
    try:
        with pytest.raises(DomainError, match="64KiB"):
            ai_hooks.read_hooks(tmp_path)
        assert tracemalloc.get_traced_memory()[1] < 8 * 1024 * 1024
    finally:
        tracemalloc.stop()


def test_a_hooks_file_nested_too_deep_is_refused_in_korean(tmp_path, monkeypatch):
    bundle, config = approved_here(tmp_path, {"after_edit": [{"run": py("print('ran')")}]})

    def too_deep(_text):  # how deep the decoder goes differs by Python version: its error is made here
        raise RecursionError("maximum recursion depth exceeded")

    with monkeypatch.context() as patch:
        patch.setattr(ai_hooks.json, "loads", too_deep)
        with pytest.raises(DomainError, match="hooks.json"):
            ai_hooks.read_hooks(tmp_path)
    (tmp_path / ".ai/hooks/hooks.json").write_text("[" * 30000 + "]" * 30000, encoding="utf-8")
    result = ai_hooks.run("after_edit", bundle, tmp_path, tmp_path, {}, config_root=config)
    assert result[0]["ok"] is False and "다시 승인" in result[0]["output"]


def test_a_studio_confirmation_goes_on_with_a_hooks_file_nested_too_deep(workspace):  # noqa: F811
    write_hooks(workspace, {"studio_confirmed": [{"run": ["x"]}]})
    (workspace / ".ai/hooks/hooks.json").write_text("[" * 30000 + "]" * 30000, encoding="utf-8")
    assert ai_hooks.studio_event(workspace, {"what": "handoff"}) is None
    assert ai_hooks.recent(ai_hooks._config(workspace))[0]["results"][0]["ok"] is False


def test_a_name_windows_cannot_look_up_is_refused_for_its_name(tmp_path, monkeypatch):
    """The listing shows `run.sh.`, the ordinary path finds nothing: say the name, not the permission."""
    from pathlib import Path

    write_hooks(tmp_path, {"before_verify": [{"run": ["x"]}]})
    listed = Path.iterdir
    monkeypatch.setattr(ai_hooks, "WINDOWS_NAMES", True)
    monkeypatch.setattr(Path, "iterdir", lambda path: iter([*listed(path), path / "run.sh."]))
    with pytest.raises(DomainError, match="Windows"):
        ai_hooks.read_hooks(tmp_path)


def test_two_files_windows_compares_as_equal_both_count(tmp_path, monkeypatch):
    from pathlib import Path, PureWindowsPath

    write_hooks(tmp_path, {"before_verify": [{"run": ["x"]}]})
    folder = tmp_path / ".ai/hooks"
    (folder / "a.txt").write_text("lower", encoding="utf-8")
    if (folder / "A.txt").exists():
        pytest.skip("this disk ignores case")
    (folder / "A.txt").write_text("upper", encoding="utf-8")
    monkeypatch.setattr(ai_hooks, "_order", lambda path: (PureWindowsPath(path), path.as_posix()))
    first, listed = ai_hooks.read_hooks(tmp_path)["digest"], Path.iterdir
    with monkeypatch.context() as patch:
        patch.setattr(Path, "iterdir", lambda path: iter(list(listed(path))[::-1]))
        assert ai_hooks.read_hooks(tmp_path)["digest"] == first
    for name in ("a.txt", "A.txt"):
        kept = (folder / name).read_text(encoding="utf-8")
        (folder / name).write_text("changed", encoding="utf-8")
        assert ai_hooks.read_hooks(tmp_path)["digest"] != first
        (folder / name).write_text(kept, encoding="utf-8")


def test_messages_send_the_user_to_the_setup_step_that_holds_the_hook_list():
    page = (Path(ai_hooks.__file__).parents[1] / "ui/assets/setup.html").read_text(encoding="utf-8")
    steps = {re.search(r"<h2>([^<]+)</h2>", part)[1]: part for part in page.split("<section ") if "data-setup-step" in part and "<h2>" in part}
    [holder] = [name for name, part in steps.items() if 'id="ai-hooks-list"' in part]
    for message in (ai_hooks.UNAPPROVED, approval_isolation.HOOKS_UNREADABLE):
        assert f"프로젝트 설정 > {holder} > 프로젝트 훅" in message
