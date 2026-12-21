"""A one-tool MCP server (stdio) that runs the project's approved verification commands.

Claude and Gemini code roles have no shell, so they could only see test results after the
step, in DevRoster's own verification. This server lets them run exactly the approved
checks while they work: the gate list comes from the approved snapshot, the command, folder
and time limit cannot be changed by the model, and output is bounded and masked like the
verification step. It is started by the AI CLI for one step and exits with it.

    python check_server.py <config.json>
    config: {"checks": [{"name", "command": [...], "cwd", "timeout"}], "max_calls": 10}
"""

import json
import signal
import subprocess
import sys
from pathlib import Path

from agent_dev.adapters import launchd_watch
from agent_dev.domain.errors import DomainError, ErrorCode

SERVER = {"name": "devroster-checks", "version": "1"}
TOOL = "run_project_check"
OUTPUT_TAIL = 6000
DEFAULT_PROTOCOL = "2025-06-18"


def load(path):
    config = json.loads(Path(path).read_text(encoding="utf-8"))
    checks = {c["name"]: c for c in config.get("checks", [])}
    return checks, int(config.get("max_calls", 10)), config


def tool_definition(checks):
    return {
        "name": TOOL,
        "description": (
            "Run one of this project's approved verification commands (tests, lint, build) in the "
            "task worktree and return its exit code and the end of its output. Only the listed "
            "gates can run; their commands and folders are fixed by the approved plan."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {"gate": {"type": "string", "enum": sorted(checks)}},
            "required": ["gate"],
            "additionalProperties": False,
        },
    }


def run_check(check, watch=None):
    # The code role wrote what this runs: only system, toolchain and the project's approved
    # variables reach it, never the rest of the user's shell (cloud keys, tokens).
    from agent_dev.adapters import gate_sandbox
    from agent_dev.adapters.bounded_process import run_bounded
    from agent_dev.adapters.process_launcher import environment
    from agent_dev.domain.content import redact

    env = environment("check", allowed=check.get("environment_keys", []))
    spec = gate_sandbox.Spec.from_json(check.get("sandbox"))  # none: approved before T-60 (off)
    isolation = None
    try:
        wrapped = gate_sandbox.wrap(check["command"], spec, env=env, cwd=check["cwd"])
        isolation = wrapped.isolation
        # Releases the project cache (T-111), then ends the launchd watch (T-197; only with ``watch``).
        with launchd_watch.watched(wrapped, "check", source=lambda: watch):
            process = run_bounded(
                wrapped.argv, cwd=check["cwd"], env=env, timeout=max(1, int(check.get("timeout", 900))),
                limit=2_000_000, tail=OUTPUT_TAIL, cpu_seconds=spec.cpu_seconds,
                # The check ends with this server, however it dies; the runner waits for the entry in
                # record_dir to disappear before it inspects the role's changes (T-39, D10·D22).
                watch_parent=True, record_dir=check.get("record_dir"), keep=wrapped.held,
            )
        code = 125 if process.overflow else process.returncode
        output = gate_sandbox.with_evidence(process.output.decode("utf-8", errors="replace"), isolation, code != 0)
    except subprocess.TimeoutExpired:
        code, output = 124, gate_sandbox.with_evidence("제한 시간을 넘겨 중단했습니다.", isolation, False)
    except OSError:
        code, output = 127, gate_sandbox.with_evidence("검증 명령을 실행할 수 없습니다.", isolation, False)
    except DomainError as exc:
        if isinstance(exc, gate_sandbox.SandboxUnavailable) or exc.code != ErrorCode.CAPABILITY_UNAVAILABLE:
            raise  # handle() answers it without counting the call (T-60)
        text = "검증 명령의 프로세스 정리를 확인할 수 없어 실행하지 않았습니다."
        code, output = 126, gate_sandbox.with_evidence(text, isolation, False)  # fixed texts keep the line (T-200 D6)
    # The AI reads this output: mask the approved values the check itself received too
    # (the run that started this server already refused if any registered value was unreadable).
    received = tuple(value for key, value in env.items() if key in check.get("environment_keys", []) and value)
    return f"gate: {check['name']}\nexit code: {code}\n\n{redact(output, received)}"


def _isolation_refused(check) -> str:
    """Why this check may not run under its isolation ("" when it may), in the words shown."""
    from agent_dev.adapters import gate_sandbox

    spec = gate_sandbox.Spec.from_json(check.get("sandbox"))
    try:
        gate_sandbox.require_available(spec)
    except gate_sandbox.SandboxUnavailable as exc:
        # A changed worktree or cache, or rules that would open what they hide (T-198 PR③a), say why
        # (and what to do); no isolation tool: the step note.
        return str(exc) if spec.refused or isinstance(exc, gate_sandbox.SandboxRefused) else _CHECK_REFUSED(check)
    return ""


def _CHECK_REFUSED(check=None) -> str:
    from agent_dev.adapters.gate_sandbox import CHECK_REFUSED, REFUSED, Spec

    refused = Spec.from_json((check or {}).get("sandbox")).refused  # a worktree that changed (T-108)
    return REFUSED.format(reason=refused) if refused else CHECK_REFUSED


def handle(message, checks, state):
    """The JSON-RPC response for one message, or None for a notification."""
    method, ident = message.get("method"), message.get("id")
    if ident is None:
        return None
    if method == "initialize":
        version = (message.get("params") or {}).get("protocolVersion") or DEFAULT_PROTOCOL
        result = {"protocolVersion": version, "capabilities": {"tools": {}}, "serverInfo": SERVER}
    elif method == "ping":
        result = {}
    elif method == "tools/list":
        result = {"tools": [tool_definition(checks)]}
    elif method == "tools/call":
        params = message.get("params") or {}
        gate = (params.get("arguments") or {}).get("gate")
        if params.get("name") != TOOL or gate not in checks:
            text, error = "승인된 검증 명령 이름을 지정해주세요: " + ", ".join(sorted(checks)), True
        elif state["calls"] >= state["max_calls"]:
            text, error = "이 단계에서 검증 도구를 쓸 수 있는 횟수를 모두 썼습니다.", True
        elif refused := _isolation_refused(checks[gate]):
            text, error = refused, True  # not counted: nothing ran (T-60)
        else:
            try:
                text, error = run_check(checks[gate], state.get("watch")), False
                state["calls"] += 1
            except DomainError as exc:  # isolation vanished between the check above and the run
                from agent_dev.adapters.gate_sandbox import SandboxUnavailable

                if not isinstance(exc, SandboxUnavailable):
                    raise
                text, error = str(exc) or _CHECK_REFUSED(checks[gate]), True  # why (cache, worktree…)
        result = {"content": [{"type": "text", "text": text}], "isError": error}
    else:
        return {"jsonrpc": "2.0", "id": ident, "error": {"code": -32601, "message": "Method not found"}}
    return {"jsonrpc": "2.0", "id": ident, "result": result}


def main(argv=None, stdin=None, stdout=None):
    import io

    argv = sys.argv[1:] if argv is None else argv
    # JSON-RPC is UTF-8 whatever the console code page is (cp949, or C/ASCII locales).
    stdin = stdin or io.TextIOWrapper(sys.stdin.buffer, encoding="utf-8")
    stdout = stdout or io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8", newline="\n")
    checks, max_calls, config = load(argv[0])
    watch = launchd_watch.child_monitor(config)  # never raises: the server starts without a watch
    state = {"calls": 0, "max_calls": max_calls, "watch": watch}
    for line in stdin:
        if not line.strip():
            continue
        try:
            message = json.loads(line)
        except ValueError:
            reply = {"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": "Parse error"}}
        else:
            reply = handle(message, checks, state) if isinstance(message, dict) else None
        if reply is not None:
            stdout.write(json.dumps(reply, ensure_ascii=False) + "\n")
            stdout.flush()
    return 0


if __name__ == "__main__":
    # A SIGTERM ends the server through SystemExit, so a running check is cleaned up too (D10).
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(0))
    raise SystemExit(main())
