"""Shared runner primitives: protocol, errors, env loading, MCP preflight."""

from __future__ import annotations

import hashlib
import os
import subprocess
import threading
import time
from collections import OrderedDict
from collections.abc import Callable
from pathlib import Path
from typing import NamedTuple, Protocol

from agent_dev.adapters.windows_launch import find_executable, windows_command
from agent_dev.core.io import UnsafeFile, read_regular_file
from agent_dev.core.models import AgentConfig, PipelineStep, Task
from agent_dev.core.paths import AGENT_DEV_ROOT, PROJECT_ROOT


class AgentRunner(Protocol):
    def run(self, task: Task, agent: AgentConfig, step: PipelineStep, prompt: str) -> str:
        ...


class CodexUsageLimitError(RuntimeError):
    """Raised when Codex CLI reports a quota or usage-limit condition."""


class GeminiUsageLimitError(RuntimeError):
    """Gemini CLI usage capacity exhausted."""


class ClaudeUsageLimitError(RuntimeError):
    """Raised when Claude CLI reports a usage-limit condition."""


class CliRunFailed(RuntimeError):
    """A CLI run that exited non-zero. ``str()`` keeps the internal English text the usage-limit
    and resume checks read; the adapter classifies it from these fields for the user (T-33)."""

    def __init__(self, message, returncode, stdout, stderr):
        super().__init__(message)
        self.returncode = returncode
        self.stdout = stdout
        self.stderr = stderr


class RunnerFailoverExhaustedError(RuntimeError):
    """Raised when every configured CLI runner has hit a usage limit."""


def load_env_file(path: Path) -> None:
    if not path.exists():
        return
    for raw_line in path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        key = key.strip()
        value = value.strip().strip('"').strip("'")
        if key and key not in os.environ:
            os.environ[key] = value


def load_cli_env_files() -> None:
    load_env_file(PROJECT_ROOT / ".env")
    load_env_file(AGENT_DEV_ROOT / ".env")


def resolve_project_path(path: str) -> Path:
    candidate = Path(path)
    return candidate if candidate.is_absolute() else PROJECT_ROOT / candidate


ANSWER_LIMIT = 64 * 1024 * 1024  # as much as a CLI's stdout (process.STDOUT_LIMIT)


def read_answer_file(path: Path, limit: int | None = None) -> str | None:
    """The text a CLI wrote to its answer file, "" when it wrote none, or None when what is there is
    not a regular file of at most ``limit`` bytes (a FIFO, a device, a link): never followed, never
    waited on (T-157)."""
    try:
        data = read_regular_file(path, ANSWER_LIMIT if limit is None else limit)
    except FileNotFoundError:
        return ""
    except (UnsafeFile, OSError):
        return None
    return data.decode("utf-8", "replace")


def is_usage_limit_message(message: str) -> bool:
    normalized = message.lower()
    indicators = [
        "usage limit",
        "rate limit",
        "quota",
        "insufficient_quota",
        "limit reached",
        "limit exceeded",
        "weekly limit",
        "5 hour",
        "5-hour",
        "usage cap",
        "message limit",
        "session limit",
        "maximum usage",
        "try again later",
        "too many requests",
        "you've hit your",
        "you have hit your",
        "resets",
    ]
    return any(indicator in normalized for indicator in indicators)


def ensure_mcp_servers(
    *,
    command: str,
    required_mcp_servers: dict,
    step: PipelineStep,
    label: str,
    line_indicates_enabled: Callable[[str, str], bool],
    fix_hint: str,
) -> None:
    """Shared `<cli> mcp list` preflight for phase-required MCP servers.

    ``line_indicates_enabled(name, line)`` encodes each CLI's list format
    (Codex: first token + 'enabled'; Claude: name + Connected/✓/enabled).
    """
    required = [
        name
        for name, phase_ids in required_mcp_servers.items()
        if not phase_ids or step.step_id in set(phase_ids)
    ]
    if not required:
        return

    from agent_dev.core.cli_home import isolated_environment

    try:
        completed = subprocess.run(
            windows_command([command, "mcp", "list"]),
            cwd=PROJECT_ROOT,
            env=isolated_environment(),
            timeout=30,
            text=True, encoding="utf-8", errors="replace",
            capture_output=True,
            check=False,
        )
    except subprocess.TimeoutExpired:
        raise RuntimeError(f"{label} MCP server preflight did not finish within 30 seconds.") from None
    output = f"{completed.stdout}\n{completed.stderr}"
    if completed.returncode != 0:
        raise RuntimeError(
            f"{label} MCP server preflight failed.\n"
            f"Command: {command} mcp list\n"
            f"Return Code: {completed.returncode}\n"
            f"Output:\n{output.strip() or '(empty)'}"
        )

    missing = [
        name
        for name in required
        if not any(line_indicates_enabled(name, line) for line in output.splitlines())
    ]
    if missing:
        raise RuntimeError(
            f"Required {label} MCP server is not enabled for this phase.\n"
            f"Phase: {step.step_id}\n"
            f"Missing: {', '.join(missing)}\n"
            f"{fix_hint}"
        )


# ---- `<cli> --help` checks, cached per executable and environment (T-36) -------------------


class HelpResult(NamedTuple):
    returncode: int
    stdout: str
    stderr: str


HELP_CACHE_SECONDS = 600  # an npm launcher can stay put while the binary it starts changes
HELP_CACHE_SIZE = 32
_help_lock = threading.Lock()
_help_results: OrderedDict = OrderedDict()  # key -> (time stored, HelpResult)
_help_inflight: dict = {}  # key -> Event set when the running check ends (success or not)
_help_generation = 0
_clock = time.monotonic


def clear_cli_help_cache() -> None:
    """Forget every stored result; a check already running when this is called is not stored."""
    global _help_generation
    with _help_lock:
        _help_results.clear()
        _help_generation += 1


def _locate(command: str, env, cwd, nt: bool) -> str | None:
    """The file `--help` starts, found the way that start finds it: on Windows like
    windows_command (parent PATH and cwd); elsewhere like subprocess with ``env`` and ``cwd``
    (relative and empty PATH entries count from ``cwd``)."""
    if nt:
        found = find_executable(command)
        return os.path.abspath(found) if found else None
    base = Path(cwd) if cwd else Path.cwd()
    if os.sep in command or (os.altsep and os.altsep in command):
        candidates = [Path(command) if os.path.isabs(command) else base / command]
    else:
        candidates = [
            (Path(folder) if folder and os.path.isabs(folder) else base / folder) / command
            for folder in os.get_exec_path(env)
        ]
    for candidate in candidates:
        if candidate.is_file() and os.access(candidate, os.X_OK):
            return os.path.abspath(candidate)
    return None


def _help_key(found: str, args, env, cwd):
    status = os.stat(found)
    environment = os.environ if env is None else env
    fingerprint = hashlib.sha256(
        "\0".join(f"{name}={value}" for name, value in sorted(environment.items())).encode("utf-8", "surrogatepass")
    ).hexdigest()
    folder = os.path.normcase(os.path.abspath(cwd if cwd else os.getcwd()))
    return (os.path.normcase(found), os.path.realpath(found), status.st_mtime_ns, status.st_size, status.st_ino, tuple(args), folder, fingerprint)


def _run_help(command_line, env, cwd, timeout) -> HelpResult:
    completed = subprocess.run(
        command_line,
        env=env,
        cwd=cwd,
        timeout=timeout,
        capture_output=True,
        text=True, encoding="utf-8", errors="replace",
        check=False,
    )
    return HelpResult(completed.returncode, completed.stdout or "", completed.stderr or "")


def cli_help_stored(command: str, args, *, env=None, cwd=None, nt: bool | None = None) -> HelpResult | None:
    """The stored answer of ``cli_help`` for the same key, None when there is none: nothing is
    started (T-73: a CLI in the OS isolation never has its probe run outside it)."""
    nt = os.name == "nt" if nt is None else nt
    found = _locate(str(command), env, cwd, nt)
    if found is None:
        return None
    key = _help_key(found, tuple(str(arg) for arg in args), env, cwd)
    with _help_lock:
        stored = _help_results.get(key)
        return stored[1] if stored is not None and _clock() - stored[0] < HELP_CACHE_SECONDS else None


def cli_help(command: str, args, *, env=None, cwd=None, timeout: float = 30, nt: bool | None = None) -> HelpResult:
    """`command *args` (a help check) run once per executable file, arguments, cwd and
    environment for up to HELP_CACHE_SECONDS. Only exit code 0 is stored; errors (OSError,
    TimeoutExpired) propagate. Concurrent calls for one key run it once; other keys never wait."""
    nt = os.name == "nt" if nt is None else nt
    args = tuple(str(arg) for arg in args)
    found = _locate(str(command), env, cwd, nt)
    if found is None:
        return _run_help(windows_command([command, *args], nt=nt), env, cwd, timeout)
    key = _help_key(found, args, env, cwd)
    while True:
        with _help_lock:
            stored = _help_results.get(key)
            if stored is not None and _clock() - stored[0] < HELP_CACHE_SECONDS:
                _help_results.move_to_end(key)
                return stored[1]
            waiting = _help_inflight.get(key)
            if waiting is None:
                done = _help_inflight[key] = threading.Event()
                generation = _help_generation
                break
        waiting.wait()  # then look again: a failed check leaves nothing, so this caller runs it
    result = None
    try:
        result = _run_help(windows_command([found, *args], nt=nt), env, cwd, timeout)
        return result
    finally:
        with _help_lock:
            if result is not None and result.returncode == 0 and generation == _help_generation:
                _help_results[key] = (_clock(), result)
                _help_results.move_to_end(key)
                while len(_help_results) > HELP_CACHE_SIZE:
                    _help_results.popitem(last=False)
            del _help_inflight[key]
            done.set()
