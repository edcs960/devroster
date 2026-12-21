"""Isolation for project hooks and preview services (T-60 part 2)."""

import json

import pytest
from screen_port_checks import refuses_screens
from test_ai_hooks import approve, approved_here, py, write_hooks
from test_preview_host import call, extra_services, pids, prepare_and_start, preview, wait_dead  # noqa: F401 - fixture
from test_reusable_workspace import Runner, approved, workspace  # noqa: F401 - fixture

from agent_dev.adapters import ai_hooks
from agent_dev.adapters import gate_sandbox as G
from agent_dev.domain.errors import DomainError


@pytest.fixture(autouse=True)
def fresh_cache():
    G._cache.clear()
    yield
    G._cache.clear()


def maker(tmp_path, mode):
    resolved = {"verification": {"sandbox": mode, "cpu_limit": True}}

    # The fake home and management folder sit beside the worktree: inside it they could not be
    # protected, and such a spec runs nothing (T-108).
    beside = tmp_path.parent / f"{tmp_path.name}-outside"

    def spec(network, timeout):
        return G.spec_for(resolved, bindings={"s": {"worktree": str(tmp_path)}}, home=beside / "home",
                          management=beside / "mgmt", default_home=beside / "d", network=network, timeout=timeout)  # fmt: skip

    return spec


def test_a_hook_may_ask_for_the_network_and_that_is_part_of_what_is_approved(tmp_path):
    write_hooks(tmp_path, {"after_edit": [{"run": ["x"], "network": True}, {"run": ["y"], "network": False}]})
    rows = ai_hooks.read_hooks(tmp_path)["events"]["after_edit"]
    assert rows[0]["network"] is True and "network" not in rows[1]
    write_hooks(tmp_path, {"after_edit": [{"run": ["x"], "network": "yes"}]})
    with pytest.raises(DomainError):
        ai_hooks.read_hooks(tmp_path)


def test_require_that_cannot_be_met_runs_no_hook(tmp_path, monkeypatch):
    monkeypatch.setattr(G, "available", lambda **k: (None, "없음"))
    marker = tmp_path / "ran"
    bundle, config = approved_here(tmp_path, {"after_edit": [{"run": py(f"open({str(marker)!r},'w')")}]})
    with pytest.raises(G.SandboxUnavailable):
        ai_hooks.run("after_edit", bundle, tmp_path, tmp_path, {}, config_root=config, sandbox=maker(tmp_path, "require"))
    assert not marker.exists()


def test_prefer_without_isolation_says_so_in_the_hook_result(tmp_path, monkeypatch):
    monkeypatch.setattr(G, "available", lambda **k: (None, "없음"))
    bundle, config = approved_here(tmp_path, {"after_edit": [{"run": py("print('ok')")}]})
    (row,) = ai_hooks.run("after_edit", bundle, tmp_path, tmp_path, {}, config_root=config, sandbox=maker(tmp_path, "prefer"))
    assert row["ok"] and row["isolation"]["state"] == "unavailable" and row["output"].startswith("[격리 없이 실행")


def test_a_long_hook_output_keeps_its_isolation_line(tmp_path, monkeypatch):
    monkeypatch.setattr(G, "available", lambda **k: (None, "없음"))
    bundle, config = approved_here(tmp_path, {"after_edit": [{"run": py("print('x' * 9000)")}]})
    (row,) = ai_hooks.run("after_edit", bundle, tmp_path, tmp_path, {}, config_root=config, sandbox=maker(tmp_path, "prefer"))
    assert row["output"].startswith("[격리 없이 실행: 없음.") and row["output"].rstrip().endswith("x" * 100)


def test_hooks_without_a_snapshot_policy_run_as_before(tmp_path, monkeypatch):
    monkeypatch.setattr(G, "available", lambda **k: pytest.fail("no isolation asked"))
    bundle, config = approved_here(tmp_path, {"after_edit": [{"run": py("print('ok')")}]})
    (row,) = ai_hooks.run("after_edit", bundle, tmp_path, tmp_path, {}, config_root=config)
    assert row["ok"] and "isolation" not in row and row["output"].replace("\r\n", "\n") == "ok\n"


@pytest.mark.parametrize("network", [False, True])
def test_an_isolated_hook_runs_under_the_supervisor_with_a_cpu_limit(tmp_path, monkeypatch, network):
    from agent_dev.adapters import bounded_process

    monkeypatch.setattr(G, "available", lambda **k: (None, "없음"))
    seen, specs, wrap = {}, [], G.wrap
    monkeypatch.setattr(G, "wrap", lambda command, spec, **k: specs.append(spec) or wrap(command, spec, **k))
    real = bounded_process.run_bounded

    def record(command, **kwargs):
        seen.update(kwargs)
        return real(command, **kwargs)

    monkeypatch.setattr(bounded_process, "run_bounded", record)
    hook = {"run": py("print('ok')"), "timeout": 7, **({"network": True} if network else {})}
    bundle, config = approved_here(tmp_path, {"after_edit": [hook]})
    ai_hooks.run("after_edit", bundle, tmp_path, tmp_path, {}, config_root=config, sandbox=maker(tmp_path, "prefer"))
    import os

    assert seen["watch_parent"] is True and seen["cpu_seconds"] == 7 * (os.cpu_count() or 1)
    assert len(specs) == 1 and specs[0].network is network
    refuses_screens(specs[0])  # T-182 D24


def test_a_hooks_local_ports_reach_its_spec_and_a_failure_gets_the_hook_remedy(tmp_path, monkeypatch):
    """T-199: the approved ports go to the hook's spec; a blocked hook is told to change its hook file."""
    asked = []

    def sandbox(network, timeout, **more):
        asked.append(more)
        return G.Spec()

    isolation = {"state": "isolated", "tool": "sandbox-exec", "network": False, "local": "outside_blocked"}
    monkeypatch.setattr(G, "wrap", lambda command, spec, **k: G.Wrapped(list(command), isolation))
    hooks = [{"run": py("import sys; print('Operation not permitted'); sys.exit(1)"), "local_ports": [5432]}, {"run": py("pass")}]
    bundle, config = approved_here(tmp_path, {"after_verify": hooks})
    rows = ai_hooks.run("after_verify", bundle, tmp_path, tmp_path, {}, config_root=config, sandbox=sandbox)
    assert asked == [{}, {"local_ports": (5432,)}, {}]  # the availability check first
    assert G.BLOCKED_HINT not in rows[0]["output"] and ".ai/hooks/hooks.json" in rows[0]["output"]


def test_a_failing_after_edit_from_unavailable_isolation_stops_instead_of_sending_work_back(workspace, monkeypatch):  # noqa: F811
    """A hook that could not run isolated is not a lint failure: no developer re-entry (D20)."""
    profile = workspace / ".agent-dev/config/profile.json"
    value = json.loads(profile.read_text(encoding="utf-8"))
    value.setdefault("verification", {})["sandbox"] = "require"
    profile.write_text(json.dumps(value), encoding="utf-8")
    write_hooks(workspace, {"after_edit": [{"name": "lint", "run": py("import sys; sys.exit(3)")}]})
    approve(workspace)
    runtime = approved(workspace)
    monkeypatch.setattr(G, "available", lambda **k: (None, "없음"))
    calls = []

    class Counting(Runner):
        def execute(self, request):
            calls.append(request.phase_id)
            return super().execute(request)

    runner = Counting()
    assert runtime.store.snapshot("T")["resolved"]["workflow_legacy"] is True  # the linear path (T-103 C5)
    result = runtime.execute("T", "run", runner=runner)
    assert result["state"] == "blocked" and result.get("error") == "CAPABILITY_UNAVAILABLE", result
    (blocked,) = [json.loads(r["payload_json"]) for r in runtime.store.db.rows(
        "SELECT payload_json FROM events WHERE aggregate_id='T' AND kind='ExecutionBlocked'")]  # fmt: skip
    assert blocked["code"] == "CAPABILITY_UNAVAILABLE" and blocked["phase_id"] == "developer"
    assert calls.count("developer") == 1, calls  # never sent back to the code role
    runs = [json.loads(r["payload_json"]) for r in runtime.store.db.rows(
        "SELECT payload_json FROM events WHERE aggregate_id='T' AND kind='HookRun'")]  # fmt: skip
    assert not any(row["exit_code"] == 126 for run in runs for row in run["results"])  # never a hook result
    assert not any(row.get("exit_code") == 3 for run in runs for row in run["results"])  # the hook never ran


def test_a_launched_preview_runs_isolated_with_the_network_and_no_cpu_limit(preview, monkeypatch):  # noqa: F811
    import os

    tool, reason = G.available()
    if tool is None:
        if os.environ.get("DEVROSTER_SANDBOX_TESTS") == "required":
            pytest.fail(f"isolation is required here but unavailable: {reason}")
        pytest.skip("no isolation tool here")
    import subprocess

    from agent_dev.adapters import preview_host

    seen = []
    real = subprocess.Popen

    def capture(argv, *args, **kwargs):
        if isinstance(argv, list) and any("process_guard" in str(a) for a in argv[:4]):
            seen.append(argv)
        return real(argv, *args, **kwargs)

    monkeypatch.setattr(preview_host.subprocess, "Popen", capture)
    status, session = prepare_and_start(preview, "launch")
    assert status == 200 and session["owned"] is True, session
    try:
        (argv,) = seen
        command = argv[argv.index("--") + 1:]
        assert "--cpu-seconds" not in argv
        if tool == "sandbox-exec":
            profile = command[command.index("-p") + 1]
            assert command[0] == G.SANDBOX_EXEC and "(deny network-outbound (remote ip))" not in profile
        else:
            assert "--unshare-net" not in command
    finally:
        parent, child = pids(preview)
        call(preview["server"], "/api/review/preview-stop", {"task": "T", "session_id": session["session_id"]},
             preview["web"].token)  # fmt: skip
        assert wait_dead([parent, child])


def _require(root):
    profile = root / ".agent-dev/config/profile.json"
    value = json.loads(profile.read_text(encoding="utf-8"))
    value.setdefault("verification", {})["sandbox"] = "require"
    profile.write_text(json.dumps(value), encoding="utf-8")


def test_a_record_only_hook_that_cannot_run_isolated_is_skipped_and_the_task_goes_on(workspace, monkeypatch):  # noqa: F811
    """T-103 C6: a phase_start hook under require without isolation never runs and never stops the task (D10)."""
    _require(workspace)
    marker = workspace / "phase-start-ran"
    write_hooks(workspace, {"phase_start": [{"name": "note", "run": py(f"open({str(marker)!r},'w')")}]})
    approve(workspace)
    runtime = approved(workspace)
    monkeypatch.setattr(G, "available", lambda **k: (None, "없음"))
    result = runtime.execute("T", "run", runner=Runner())
    observer = runtime.store.hook_observer
    assert observer is not None and observer.worker is not None
    observer.worker.join(timeout=30)
    assert not observer.worker.is_alive()
    assert result["state"] != "blocked", result  # record-only: the task is not stopped
    assert not marker.exists()
    assert observer.errors and set(observer.errors) == {"phase_start: SandboxUnavailable"}
    runs = runtime.store.db.rows("SELECT payload_json FROM events WHERE aggregate_id='T' AND kind='HookRun'")
    assert not [r for r in runs if json.loads(r["payload_json"])["event"] == "phase_start"]


def test_a_preview_that_requires_missing_isolation_starts_nothing_and_frees_its_lease(preview, monkeypatch):  # noqa: F811
    """T-103 C7: refused before the supervisor starts; the same service can be started again later."""
    import subprocess

    from agent_dev.adapters import preview_host
    from agent_dev.adapters.state.sqlite.safety import ExecutionSafety

    monkeypatch.setattr(G, "mode_of", lambda resolved: "require")
    monkeypatch.setattr(G, "available", lambda **k: (None, "없음"))
    real = subprocess.Popen
    started = []
    monkeypatch.setattr(preview_host.subprocess, "Popen",
                        lambda argv, *a, **k: (started.append(argv) if "process_guard" in str(argv[:2]) else None)
                        or real(argv, *a, **k))  # fmt: skip
    status, body = prepare_and_start(preview, "launch")
    assert status >= 400 and "'필수'" in body["error"], (status, body)
    assert started == []  # no supervisor, so no service
    store = preview["runtime"].store
    assert store.db.rows("SELECT 1 FROM preview_sessions") == []
    safety = ExecutionSafety(store)
    again = safety.acquire("preview:T:web", "another-holder", 30)  # nobody holds it any more
    safety.release(again)


@pytest.mark.parametrize("isolated", [True, False])
def test_a_preview_on_an_approved_port_stops_only_where_the_bind_is_refused(preview, monkeypatch, isolated):  # noqa: F811
    """T-199 S1: macOS isolation refuses serving a port the task approved for reaching, so the preview stops
    before it starts there; run without that isolation (another OS, isolation off) it starts as before."""
    import dataclasses

    real_maker = G.spec_maker

    def maker(store, config_root, resolved, bindings, **kwargs):
        made = real_maker(store, config_root, resolved, bindings, **kwargs)
        port = resolved["preview_services"][0]["port"]
        return lambda *a, **k: dataclasses.replace(made(*a, **k), bind_refused=(port,))

    tool = {"state": "isolated", "tool": "sandbox-exec", "network": True} if isolated else {"state": "off"}
    monkeypatch.setattr(G, "spec_maker", maker)
    monkeypatch.setattr(G, "wrap", lambda command, spec, **k: G.Wrapped(list(command), tool))
    status, session = prepare_and_start(preview, "launch")
    if isolated:
        assert status != 200 and "허용한 로컬 포트라" in json.dumps(session, ensure_ascii=False), session
        return
    assert status == 200, session
    parent, child = pids(preview)
    call(preview["server"], "/api/review/preview-stop", {"task": "T", "session_id": session["session_id"]}, preview["web"].token)
    assert wait_dead([parent, child])
