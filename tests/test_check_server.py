"""Claude code roles can run only the approved verification commands, through a one-tool MCP server."""

import json
import subprocess
import sys

from screen_port_checks import refuses_screens

from agent_dev.adapters.bounded_process import module_python
from agent_dev.adapters.check_server import TOOL
from agent_dev.adapters.cli_runner import CliRunnerAdapter
from agent_dev.adapters.gate_sandbox import Spec
from agent_dev.adapters.workflow_runtime import project_checks


def server(tmp_path, checks, max_calls=10):
    config = tmp_path / "checks.json"
    config.write_text(json.dumps({"checks": checks, "max_calls": max_calls}), encoding="utf-8")
    return subprocess.Popen(
        [*module_python("agent_dev.adapters.check_server"), str(config)],
        stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True, encoding="utf-8",
    )


def ask(process, ident, method, params=None):
    process.stdin.write(json.dumps({"jsonrpc": "2.0", "id": ident, "method": method, "params": params or {}}) + "\n")
    process.stdin.flush()
    return json.loads(process.stdout.readline())


def test_only_listed_gates_run_with_their_fixed_command(tmp_path):
    checks = [{"name": "unit", "command": [sys.executable, "-c", "print('ok from gate')"], "cwd": str(tmp_path), "timeout": 30}]
    process = server(tmp_path, checks, max_calls=1)
    try:
        assert ask(process, 1, "initialize", {"protocolVersion": "2025-06-18"})["result"]["capabilities"] == {"tools": {}}
        tools = ask(process, 2, "tools/list")["result"]["tools"]
        assert [t["name"] for t in tools] == [TOOL] and tools[0]["inputSchema"]["properties"]["gate"]["enum"] == ["unit"]
        refused = ask(process, 3, "tools/call", {"name": TOOL, "arguments": {"gate": "rm -rf /"}})["result"]
        assert refused["isError"] and "unit" in refused["content"][0]["text"]
        ran = ask(process, 4, "tools/call", {"name": TOOL, "arguments": {"gate": "unit"}})["result"]
        assert not ran["isError"] and "exit code: 0" in ran["content"][0]["text"] and "ok from gate" in ran["content"][0]["text"]
        limited = ask(process, 5, "tools/call", {"name": TOOL, "arguments": {"gate": "unit"}})["result"]
        assert limited["isError"] and "횟수" in limited["content"][0]["text"]
        assert "error" in ask(process, 6, "resources/list")
    finally:
        process.stdin.close()
        process.wait(timeout=10)


def test_gates_are_bound_to_the_task_worktree_and_cannot_leave_it(tmp_path):
    worktree = tmp_path / "task" / "source"
    (worktree / "web").mkdir(parents=True)
    resolved = {
        "repositories": {"source": {"worktree": str(worktree)}},
        "verification": {"commands": [
            {"name": "unit", "repository": "source", "command": ["pytest"], "timeout_seconds": 60},
            {"name": "web", "repository": "source", "command": ["npm", "test"], "cwd": "web", "network": True},
            {"name": "escape", "repository": "source", "command": ["ls"], "cwd": "../.."},
            {"name": "other", "repository": "missing", "command": ["ls"]},
        ]},
    }
    checks = project_checks(resolved)
    assert [(c["name"], c["cwd"]) for c in checks] == [("unit", str(worktree.resolve())), ("web", str((worktree / "web").resolve()))]
    assert checks[0]["timeout"] == 60 and checks[1]["timeout"] == 900
    for check, network in zip(checks, (False, True)):  # T-182 D24: as the check server reads it back
        spec = Spec.from_json(json.loads(json.dumps(check["sandbox"])))
        assert spec.network is network
        refuses_screens(spec)


def test_only_claude_code_roles_get_the_tool_and_only_for_one_call(tmp_path):
    checks = [{"name": "unit", "command": ["pytest"], "cwd": str(tmp_path), "timeout": 60}]
    adapter = CliRunnerAdapter("claude_cli", {"project_checks": checks}, tmp_path)
    before = (list(adapter.runner.mcp_config), list(adapter.runner.extra_args))
    assert adapter._attach_checks(False) is None
    folder = adapter._attach_checks(True)
    assert adapter.runner.extra_args[-2:] == ["--allowedTools", "mcp__devroster__run_project_check"]
    servers = json.loads((folder / "mcp.json").read_text(encoding="utf-8"))
    server = servers["mcpServers"]["devroster"]
    assert [server["command"], *server["args"][:-1]] == module_python("agent_dev.adapters.check_server")  # T-137
    adapter._detach_checks(folder)
    assert (list(adapter.runner.mcp_config), list(adapter.runner.extra_args)) == before and not folder.exists()
    codex = CliRunnerAdapter("codex_cli", {"project_checks": checks}, tmp_path)
    assert codex._attach_checks(True) is None  # Codex already has its own sandboxed shell.



def _checks_adapter(tmp_path):
    checks = [{"name": "unit", "command": ["pytest"], "cwd": str(tmp_path), "timeout": 60}]
    return CliRunnerAdapter("claude_cli", {"project_checks": checks}, tmp_path)


def _left(base):
    return sorted(path.name for path in base.iterdir()) if base.exists() else []


def test_the_checks_are_kept_in_the_cli_folder_not_the_temporary_one(tmp_path):
    """T-159: an isolated role of another task may write the temporary folder; a changed mcp.json
    command or check sandbox would run outside any isolation."""
    import os
    import stat

    from agent_dev.core.cli_home import app_home

    adapter = _checks_adapter(tmp_path)
    folder = adapter._attach_checks(True)
    base = app_home() / "cli" / "claude-checks"
    assert folder.parent == base and stat.S_IMODE(os.stat(folder).st_mode) == 0o700
    assert adapter.runner.mcp_config[-1] == str(folder / "mcp.json")
    assert (base / f"{folder.name}.lock").exists()  # held while the call runs: never swept
    adapter._detach_checks(folder)
    assert _left(base) == []


def test_a_failure_while_the_checks_are_written_leaves_no_folder(tmp_path, monkeypatch):
    from agent_dev.core.cli_home import app_home

    adapter = _checks_adapter(tmp_path)
    before = (list(adapter.runner.mcp_config), list(adapter.runner.extra_args))

    def full(folder, server):
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(adapter, "_fill_checks", full)
    try:
        adapter._attach_checks(True)
    except OSError:
        # Asked while the error (and the frame that made the folder) is still held: closed by
        # the code, not by the garbage collector afterwards.
        assert _left(app_home() / "cli" / "claude-checks") == []
    else:
        raise AssertionError("the failure was swallowed")
    assert (list(adapter.runner.mcp_config), list(adapter.runner.extra_args)) == before


def test_a_check_not_proven_ended_still_gives_the_settings_back(tmp_path, monkeypatch):
    """T-159 plan review: _settle_checks raising skipped _detach_checks, leaving the folder and
    the call's MCP settings in place."""
    from agent_dev.core.cli_home import app_home
    from agent_dev.domain.errors import DomainError, ErrorCode

    adapter = _checks_adapter(tmp_path)
    before = (list(adapter.runner.mcp_config), list(adapter.runner.extra_args))

    def run(request):
        adapter._checks_folder = adapter._attach_checks(True)
        return "done"

    def not_proven(raising=True):
        raise DomainError(ErrorCode.CAPABILITY_UNAVAILABLE, "not proven")

    monkeypatch.setattr(adapter, "_execute", run)
    monkeypatch.setattr(adapter, "_settle_checks", not_proven)
    try:
        adapter.execute(None)
    except DomainError:
        pass
    else:
        raise AssertionError("the check was taken as ended")
    assert _left(app_home() / "cli" / "claude-checks") == []
    assert (list(adapter.runner.mcp_config), list(adapter.runner.extra_args)) == before

def test_a_worktree_s_own_agent_dev_does_not_stand_in_for_the_check_server(tmp_path):
    """The AI CLI starts the server in the worktree: -m would import the worktree's agent_dev (T-137)."""
    worktree, marker = tmp_path / "worktree", tmp_path / "ran"
    fake = worktree / "agent_dev" / "adapters"
    fake.mkdir(parents=True)
    for folder in (worktree / "agent_dev", fake):
        (folder / "__init__.py").write_text("", encoding="utf-8")
    (fake / "check_server.py").write_text(f"open({str(marker)!r}, 'a').write('x')\n", encoding="utf-8")
    config = tmp_path / "checks.json"
    config.write_text(json.dumps({"checks": [], "max_calls": 1}), encoding="utf-8")
    env = {"PATH": "/usr/bin:/bin", "PYTHONPATH": str(worktree)}
    old = subprocess.run([sys.executable, "-m", "agent_dev.adapters.check_server", str(config)], cwd=worktree, env=env,
                         input="", capture_output=True, text=True, timeout=30, check=False)  # fmt: skip
    assert marker.exists(), old.stderr  # the check itself works: the old start ran the worktree's file
    marker.unlink()
    new = subprocess.run([*module_python("agent_dev.adapters.check_server"), str(config)], cwd=worktree, env=env,
                         input="", capture_output=True, text=True, timeout=30, check=False)  # fmt: skip
    assert not marker.exists() and new.returncode == 0, new.stderr
