"""Claude CLI runner."""

from __future__ import annotations

import subprocess
from copy import deepcopy
from pathlib import Path

from agent_dev.core.cli_home import RUNNER_NOTE, claude_settings_file, isolated_environment
from agent_dev.core.models import AgentConfig, PipelineStep, Task
from agent_dev.core.paths import PROJECT_ROOT
from agent_dev.domain.errors import DomainError, ErrorCode
from agent_dev.domain.model_routing import select_model
from agent_dev.domain.session_ids import valid as valid_session
from agent_dev.runners.common import (
    ClaudeUsageLimitError,
    CliRunFailed,
    ensure_mcp_servers,
    is_usage_limit_message,
    load_cli_env_files,
    resolve_project_path,
)

# No user/project/local settings file: only the --settings file below (managed policy still
# applies on its own). Always passed, exactly once; not configurable.
SETTING_SOURCES = ""
# Isolation options only the runner sets; extra_args may not repeat or override them.
RUNNER_ONLY_OPTIONS = frozenset(
    {"--setting-sources", "--strict-mcp-config", "--settings", "--append-system-prompt", "--disable-slash-commands"}
)


class ClaudeResumeUnavailableError(RuntimeError):
    """The requested conversation no longer exists; callers retry with a new session."""


class ClaudeCliRunner:
    """Runs Claude CLI against generated run prompt files."""

    def __init__(self, config: dict | None = None) -> None:
        config = config or {}
        if config.get("load_env_files", True):
            load_cli_env_files()
        self.process_registry_path = config.get("process_registry_path")
        self.lease_config = config.get("lease_config")
        self.process_env = config.get("process_env")
        self.workspace_path = Path(config.get("workspace_path", PROJECT_ROOT)).resolve()
        self.timeout_seconds = int(config.get("timeout_seconds", 1800))
        self.inline_instruction = config.get("inline_instruction", "Return one Harness Control JSON result. Follow the approved phase scope.\n")
        self.collect_usage = bool(config.get("collect_usage", False))
        self.last_usage = {}
        self.last_usage_detail = {}
        # Set per invocation by the caller; last_session_id is read back after run().
        self.resume_session_id = ""
        self.last_session_id = ""
        self.command = config.get("command", "claude")
        self.model = config.get("model", "")
        self.model_config = deepcopy({key: config[key] for key in ("model", "effort", "routing") if key in config})
        self.last_selection = {}
        self.permission_mode = config.get("permission_mode", "dontAsk")
        self.output_format = config.get("output_format", "text")
        self.extra_args = list(config.get("extra_args", []))
        self.add_dirs = [resolve_project_path(path) for path in config.get("add_dirs", [])]
        self.mcp_config = [
            str(resolve_project_path(path))
            for path in config.get("mcp_config", [])
        ]
        self.inject_shared_mcp = bool(config.get("inject_shared_mcp", True))
        self.required_mcp_servers = dict(config.get("required_mcp_servers", {}))
        # This workspace's credential files and folders (paths only), denied to the tools (T-30).
        self.sensitive_locations = dict(config.get("sensitive_locations") or {})

    def isolation_args(self) -> list[str]:
        """DevRoster MCP servers, app-private settings, no project instruction files."""
        args = []
        shared = PROJECT_ROOT / ".mcp.json"
        if self.inject_shared_mcp and shared.is_file() and str(shared) not in self.mcp_config:
            args.extend(["--mcp-config", str(shared)])
        args.extend(["--strict-mcp-config", "--setting-sources", SETTING_SOURCES])
        # claudeMdExcludes keeps project CLAUDE.md/AGENTS.md/rules out even with OAuth
        # login (--bare would need an API key); the internal note replaces them.
        args.extend(
            [
                "--settings",
                str(
                    claude_settings_file(
                        self.workspace_path,
                        PROJECT_ROOT,
                        *self.add_dirs,
                        work_roots=[self.workspace_path, *self.add_dirs],
                        sensitive=self.sensitive_locations,
                    )
                ),
                "--append-system-prompt",
                RUNNER_NOTE,
            ]
        )
        # Project skills are already off (no project settings source); this is depth (T-104).
        return args + self._no_skills()

    def _no_skills(self) -> list[str]:
        """``--disable-slash-commands`` ("Disable all skills") when this Claude Code knows it. In
        the OS isolation (T-73) the probe never runs, inside or outside it: an earlier answer is
        used, else the option is left out (project skills are already off, no settings source)."""
        from agent_dev.runners.common import cli_help, cli_help_stored
        from agent_dev.runners.process import pin_executable

        env = isolated_environment(self.process_env)
        try:
            # The same absolute file the run starts (D14): never one found in the work folder.
            pinned = pin_executable([self.command], env)[0]
            isolated = getattr(self, "cli_wrap", None)
            found = cli_help_stored(pinned, ["--help"], env=env) if isolated else cli_help(pinned, ["--help"], env=env, timeout=10)
        except (DomainError, OSError, subprocess.TimeoutExpired):
            return []  # the run itself reports a missing CLI
        known = found is not None and found.returncode == 0 and "--disable-slash-commands" in found.stdout
        return ["--disable-slash-commands"] if known else []

    def check_extra_args(self) -> None:
        """The isolation options appear once, from isolation_args(); extra_args (changed by
        callers after construction) may not add them in either `--x v` or `--x=v` form."""
        for arg in self.extra_args:
            if str(arg).split("=", 1)[0] in RUNNER_ONLY_OPTIONS:
                raise DomainError(ErrorCode.POLICY_VIOLATION, "실행 인수에 격리 설정 옵션을 직접 넣을 수 없습니다.")

    def run(self, task: Task, agent: AgentConfig, step: PipelineStep, prompt: str) -> str:
        self.check_extra_args()
        self.last_usage = {}
        self.last_usage_detail = {}
        self.call_started = False  # True once the provider process exists (a call that counts).
        self.last_session_id = ""
        self.last_selection = select_model(self.model_config, task.to_dict(), step.step_id)
        self.ensure_required_mcp_servers(step)
        instruction = self.inline_instruction + prompt

        command = [
            self.command,
            "--print",
            "--output-format",
            self.output_format,
            *(["--verbose"] if self.output_format == "stream-json" else []),
            "--permission-mode",
            self.permission_mode,
        ]
        if self.last_selection["model"]:
            command.extend(["--model", self.last_selection["model"]])
        if self.last_selection["effort"]:
            command.extend(["--effort", self.last_selection["effort"]])
        if self.resume_session_id:
            if not valid_session(self.resume_session_id):
                raise DomainError(ErrorCode.POLICY_VIOLATION, "이어하기 대화 ID 형식이 올바르지 않아 실행하지 않았습니다.")
            command.extend(["--resume", self.resume_session_id])
        for path in self.add_dirs:
            command.extend(["--add-dir", str(path)])
        for path in self.mcp_config:
            command.extend(["--mcp-config", path])
        command.extend(self.isolation_args())
        command.extend(self.extra_args)

        from agent_dev.runners import process as lifecycle

        live = getattr(self, "live_log", None)
        run = lifecycle.launch(
            self, command, kind="claude_cli", task_id=task.task_id, phase=step.step_id,
            input_text=instruction, on_line=live.write if live is not None else None,
        )  # fmt: skip
        stdout, stderr = run.stdout, run.stderr
        if run.returncode != 0:
            self._keep_usage(stdout)  # A failed run may still report what it used.
            message = "\n".join(
                [
                    "Claude CLI execution failed.",
                    f"Command: {' '.join(command[:2])} ...",
                    f"Return Code: {run.returncode}",
                    "stdout:",
                    stdout.strip() or "(empty)",
                    "stderr:",
                    stderr.strip() or "(empty)",
                ]
            )
            if is_usage_limit_message(message):
                raise ClaudeUsageLimitError(message)
            if self.resume_session_id and "No conversation found" in message:
                raise ClaudeResumeUnavailableError(message)
            raise CliRunFailed(message, run.returncode, stdout, stderr)
        if self.collect_usage:
            from agent_dev.runners.usage import claude_detail, claude_result, claude_session

            result, self.last_usage = claude_result(stdout)
            self.last_session_id = claude_session(stdout)
            self.last_usage_detail = claude_detail(
                stdout,
                self.last_selection.get("model", ""),
                resumed=bool(self.resume_session_id),
                session=self.last_session_id,
            )
            return result
        return stdout.strip()

    def _keep_usage(self, stdout):
        """Usage the provider reported in ``stdout`` of a run that did not succeed; never guessed."""
        if isinstance(stdout, bytes):
            stdout = stdout.decode("utf-8", "replace")
        if not self.collect_usage or not stdout:
            return
        from agent_dev.runners.usage import claude_detail, claude_result

        try:
            self.last_usage = claude_result(stdout)[1]
            self.last_usage_detail = claude_detail(
                stdout, self.last_selection.get("model", ""), resumed=bool(self.resume_session_id)
            )
        except (ValueError, TypeError, AttributeError):
            pass

    def ensure_required_mcp_servers(self, step: PipelineStep) -> None:
        ensure_mcp_servers(
            command=self.command,
            required_mcp_servers=self.required_mcp_servers,
            step=step,
            label="Claude",
            line_indicates_enabled=lambda name, line: name in line
            and ("Connected" in line or "✓" in line or "enabled" in line),
            fix_hint=(
                "Run `claude mcp list` and approve/configure the missing server "
                "before rerunning the pipeline."
            ),
        )
