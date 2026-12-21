"""Codex CLI runner and its MCP config injection helpers."""

from __future__ import annotations

import os
import re
import subprocess
from copy import deepcopy
from pathlib import Path

from agent_dev.adapters.windows_launch import windows_command
from agent_dev.core.cli_home import isolated_environment, run_folder
from agent_dev.core.models import AgentConfig, PipelineStep, Task
from agent_dev.core.paths import PROJECT_ROOT
from agent_dev.domain.errors import DomainError, ErrorCode
from agent_dev.domain.honeytoken import HoneytokenTripped
from agent_dev.domain.model_routing import select_model
from agent_dev.domain.session_ids import valid as valid_session
from agent_dev.runners.common import (
    CliRunFailed,
    CodexUsageLimitError,
    ensure_mcp_servers,
    is_usage_limit_message,
    load_cli_env_files,
    read_answer_file,
    resolve_project_path,
)

# Passed to every exec and resume as a config override: `codex exec` never accepted
# -a/--ask-for-approval, and a top-level -a only reaches the interactive UI.
APPROVAL_POLICY = "never"
# Options extra_args may not carry: they would change approvals, the sandbox or the profile
# behind the runner's back (`-c` takes the last value, profiles layer over config).
BLOCKED_FLAGS = frozenset(
    {
        "-a", "--ask-for-approval", "-s", "--sandbox", "-p", "--profile", "--full-auto",
        "--approve-for-me", "--dangerously-bypass-approvals-and-sandbox", "--yolo",
        "--dangerously-bypass-hook-trust", "--ignore-rules",
    }
)
SHORT_VALUE_FLAGS = ("-a", "-s", "-p")  # also refused when joined to their value (-sX)
BLOCKED_KEYS = (
    "approval_policy", "approvals_reviewer", "sandbox_mode", "sandbox_workspace_write", "profile", "profiles",
    "skills",  # skill folders stay off (T-104)
)  # fmt: skip
EXTRA_ARGS_REFUSED = "실행 인수에 승인·샌드박스 설정을 직접 넣을 수 없습니다."


def _config_key(value: str) -> str:
    """`approval_policy` from ` "approval_policy" =never`: the dotted key before the first `=`,
    each part stripped of spaces and quotes."""
    key = value.split("=", 1)[0]
    return ".".join(part.strip().strip("\"'").strip() for part in key.strip().split("."))


def check_extra_args(extra_args) -> None:
    args = [str(arg) for arg in extra_args]
    index = 0
    while index < len(args):
        arg = args[index]
        name = arg.split("=", 1)[0]
        if name in BLOCKED_FLAGS or (len(arg) > 2 and arg[:2] in SHORT_VALUE_FLAGS and not arg.startswith("--")):
            raise DomainError(ErrorCode.POLICY_VIOLATION, EXTRA_ARGS_REFUSED)
        value = None
        if arg in {"-c", "--config"}:
            if index + 1 >= len(args):
                raise DomainError(ErrorCode.POLICY_VIOLATION, EXTRA_ARGS_REFUSED)
            value = args[index + 1]
            index += 1
        elif arg.startswith("--config="):
            value = arg[len("--config="):]
        elif arg.startswith("-c="):  # clap also takes the short option joined with "="
            value = arg[3:]
        elif arg.startswith("-c") and not arg.startswith("--"):
            value = arg[2:]
        if value is not None:
            key = _config_key(value)
            if "=" not in value or not key or any(key == blocked or key.startswith(blocked + ".") for blocked in BLOCKED_KEYS):
                raise DomainError(ErrorCode.POLICY_VIOLATION, EXTRA_ARGS_REFUSED)
        index += 1


class CodexResumeUnavailableError(RuntimeError):
    """The requested thread no longer exists; callers retry with a new session."""


class CodexCliRunner:
    """Runs Codex CLI against generated run prompt files."""

    def __init__(self, config: dict | None = None) -> None:
        config = config or {}
        if config.get("load_env_files", True):
            load_cli_env_files()
        self.process_registry_path = config.get("process_registry_path")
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
        self.command = config.get("command", "codex")
        self.model = config.get("model", "")
        self.model_config = deepcopy({key: config[key] for key in ("model", "effort", "routing") if key in config})
        self.last_selection = {}
        self.sandbox = config.get("sandbox", "workspace-write")
        if "approval" in config and config["approval"] != APPROVAL_POLICY:
            raise DomainError(ErrorCode.POLICY_VIOLATION, "Codex 승인 정책은 never로 고정되어 있어 바꿀 수 없습니다.")
        self.skip_git_repo_check = bool(config.get("skip_git_repo_check", True))
        self.extra_args = list(config.get("extra_args", []))
        self.add_dirs = [resolve_project_path(path) for path in config.get("add_dirs", [])]
        self.required_mcp_servers = dict(config.get("required_mcp_servers", {}))
        # Inject the shared .mcp.json servers (the same file Claude CLI reads via
        # --mcp-config) into `codex exec` as `-c mcp_servers.*` config overrides so
        # both runners see the same MCP servers. Disable with codex_cli.inject_shared_mcp=false.
        self.inject_shared_mcp = bool(config.get("inject_shared_mcp", True))
        self._known_mcp_names: set[str] | None = None

    def run(self, task: Task, agent: AgentConfig, step: PipelineStep, prompt: str) -> str:
        # Before anything runs (mcp list) or is created (the output file).
        check_extra_args(self.extra_args)
        self.last_usage = {}
        self.last_usage_detail = {}
        self.call_started = False  # True once the provider process exists (a call that counts).
        self.last_session_id = ""
        self.last_tripwire = None  # the decoy check of this call only (T-143)
        self.last_selection = select_model(self.model_config, task.to_dict(), step.step_id)
        self.skill_args = self._skill_args()  # before anything runs; refuses when they cannot be off
        self.ensure_required_mcp_servers(step)

        instruction = self.inline_instruction + prompt

        # The answer file lives in a folder of DevRoster's own (T-157): the user's temporary folder
        # is writable by every Codex sandbox, so a role (or another task's Codex) could put a FIFO,
        # a link or other text there. Codex itself (not its sandboxed commands) writes the file; an
        # isolation put around Codex later must grant this folder. Removed afterwards (D16).
        with run_folder("codex-output") as folder:
            return self._run_with_output(task, step, instruction, folder / "last-message.md")

    def _skill_args(self):
        """Every skill folder Codex would read turned off (T-104): found first (no process), then
        this exact Codex proves it honours the setting; ``--ignore-rules`` when it knows it."""
        from agent_dev.runners import codex_skills
        from agent_dev.runners.process import pin_executable

        env = isolated_environment(self.process_env)
        files = codex_skills.skill_files(self.workspace_path, self.add_dirs, codex_skills.home_folder(env))
        args = codex_skills.config_args(files)
        pinned = pin_executable([self.command], env)[0]  # the file the run starts; MISSING as before
        codex_skills.ensure_supported(pinned, env)
        return args + codex_skills.ignore_rules_args(pinned, env, resume=bool(self.resume_session_id))

    def _run_with_output(self, task, step, instruction, codex_output_path):
        if self.resume_session_id:
            if not valid_session(self.resume_session_id):
                raise DomainError(ErrorCode.POLICY_VIOLATION, "이어하기 대화 ID 형식이 올바르지 않아 실행하지 않았습니다.")
            # `exec resume` has no -C, --sandbox or --add-dir: the process cwd selects the
            # workspace and config overrides carry the same sandbox.
            command = [
                self.command,
                "exec",
                "resume",
                self.resume_session_id,
                "-c",
                "sandbox_mode=" + _toml_scalar(self.sandbox),
                "-c",
                "approval_policy=" + _toml_scalar(APPROVAL_POLICY),
                "--output-last-message",
                str(codex_output_path),
            ]
            if self.add_dirs:
                roots = ", ".join(_toml_scalar(str(path)) for path in self.add_dirs)
                command.extend(["-c", f"sandbox_workspace_write.writable_roots=[{roots}]"])
        else:
            command = [
                self.command,
                "exec",
                "-C",
                str(self.workspace_path),
                "--sandbox",
                self.sandbox,
                "-c",
                "approval_policy=" + _toml_scalar(APPROVAL_POLICY),
                "--output-last-message",
                str(codex_output_path),
            ]
            for path in self.add_dirs:
                command.extend(["--add-dir", str(path)])
        if self.last_selection["model"]:
            command.extend(["--model", self.last_selection["model"]])
        if self.last_selection["effort"]:
            command.extend(["-c", "model_reasoning_effort=" + self.last_selection["effort"]])
        if self.skip_git_repo_check:
            command.append("--skip-git-repo-check")
        # Rules arrive in the prompt; never merge the project's own AGENTS.md, rules or skills.
        command.extend(["-c", "project_doc_max_bytes=0", *getattr(self, "skill_args", [])])
        if self.inject_shared_mcp:
            injectable = self._injectable_mcp_servers(read_shared_mcp_servers())
            command.extend(build_codex_mcp_config_args(injectable, self.process_env or os.environ))
        if self.collect_usage:
            command.append("--json")
        command.extend(self.extra_args)
        # The prompt always goes on stdin ("-", T-185): never on the command line, where every
        # process of the same user can read it. ``exec`` and ``exec resume`` both read "-".
        command.append("-")

        from agent_dev.runners import process as lifecycle

        live = getattr(self, "live_log", None)
        # Codex reads a stdin that is not a terminal until it ends: the prompt is written and the
        # pipe closed, so an app without a terminal never waits there.
        run = None
        try:
            run = lifecycle.launch(
                self, command, kind="codex_cli", task_id=task.task_id, phase=step.step_id,
                input_text=instruction,
                on_line=live.write if live is not None else None,
            )  # fmt: skip
        except Exception as exc:  # noqa: BLE001 - raised again below, after the answer file check
            failure = exc
        else:
            failure = None
        if failure is not None:  # a failed run's answer file is checked before its folder goes
            if lifecycle.watching(self) and not isinstance(failure, HoneytokenTripped):
                lifecycle.check_answer(self, read_answer_file(codex_output_path), getattr(failure, "output", "") or "")
            raise failure
        assert run is not None
        stdout, stderr = run.stdout, run.stderr

        # Usage first: reading the answer file may fail after the provider already counted tokens.
        if self.collect_usage:
            from agent_dev.runners.usage import codex_session

            self._keep_usage(stdout)
            self.last_session_id = codex_session(stdout) if run.returncode == 0 else ""
        answer = read_answer_file(codex_output_path)
        lifecycle.check_answer(self, answer, stdout)
        output_text = (answer if answer is not None else "(읽지 않음: 마지막 답 파일이 일반 파일이 아님)").strip()
        if run.returncode != 0:
            message = "\n".join(
                [
                    "Codex CLI execution failed.",
                    f"Command: {' '.join(command[:2])} ...",
                    f"Return Code: {run.returncode}",
                    "stdout:",
                    stdout.strip() or "(empty)",
                    "stderr:",
                    stderr.strip() or "(empty)",
                    "last message:",
                    output_text or "(empty)",
                ]
            )
            if is_usage_limit_message(message):
                raise CodexUsageLimitError(message)
            if self.resume_session_id and "no rollout found" in message:
                raise CodexResumeUnavailableError(message)
            raise CliRunFailed(message, run.returncode, stdout, stderr)
        if answer is None:  # stdout is not the answer either: stop rather than take it
            raise DomainError(
                ErrorCode.POLICY_VIOLATION,
                "Codex 마지막 답 파일이 일반 파일이 아니거나 너무 커서 읽지 않았습니다. 단계를 다시 실행해 주세요.",
            )
        return output_text or stdout.strip()

    def _keep_usage(self, stdout):
        """Usage the provider reported in ``stdout`` (turn events), also of a failed run."""
        if isinstance(stdout, bytes):
            stdout = stdout.decode("utf-8", "replace")
        if not self.collect_usage or not stdout:
            return
        from agent_dev.runners.usage import codex_detail, codex_usage

        self.last_usage = codex_usage(stdout)
        self.last_usage_detail = codex_detail(stdout, self.last_selection.get("model", ""))

    def ensure_required_mcp_servers(self, step: PipelineStep) -> None:
        ensure_mcp_servers(
            command=self.command,
            required_mcp_servers=self.required_mcp_servers,
            step=step,
            label="Codex",
            line_indicates_enabled=lambda name, line: bool(
                line.split() and line.split()[0] == name and "enabled" in line
            ),
            fix_hint="Run `codex mcp list` and configure the missing server before rerunning the pipeline.",
        )

    def _injectable_mcp_servers(self, servers: dict) -> dict:
        """Only inject .mcp.json servers Codex does not already define natively.

        The user's ~/.codex/config.toml may already configure servers (e.g. github
        with a bearer token, figma via OAuth); overriding those with raw -c headers
        would degrade working auth. So injection is strictly additive.
        """
        if not isinstance(servers, dict) or not servers:
            return {}
        known = self._codex_known_server_names()
        return {name: spec for name, spec in servers.items() if name not in known}

    def _codex_known_server_names(self) -> set[str]:
        if self._known_mcp_names is not None:
            return self._known_mcp_names
        names: set[str] = set()
        try:
            completed = subprocess.run(
                windows_command([self.command, "mcp", "list"]),
                cwd=self.workspace_path,
                env=isolated_environment(self.process_env),
                timeout=30,
                text=True, encoding="utf-8", errors="replace",
                capture_output=True,
                check=False,
            )
            for line in (completed.stdout or "").splitlines():
                tokens = line.split()
                if tokens and tokens[0] not in {"Name", "Url", "Command"}:
                    names.add(tokens[0])
        except Exception:  # noqa: BLE001 - best effort; fall back to injecting all
            names = set()
        self._known_mcp_names = names
        return names


def read_shared_mcp_servers() -> dict:
    """Read the shared MCP servers map from .mcp.json (best effort)."""
    try:
        from agent_dev.config import settings as settings_service

        return settings_service.read_mcp_servers()
    except Exception:  # noqa: BLE001 - MCP injection is optional, never fatal
        return {}


_ENV_REF_PATTERN = re.compile(r"\$\{([A-Za-z_][A-Za-z0-9_]*)\}")


def _resolve_env_refs(value: str, env) -> str:
    """Replace ${VAR} references with values from env (unknown -> left as-is)."""
    return _ENV_REF_PATTERN.sub(lambda m: env.get(m.group(1), m.group(0)), value)


def _toml_scalar(value: str) -> str:
    return '"' + str(value).replace("\\", "\\\\").replace('"', '\\"') + '"'


def build_codex_mcp_config_args(servers: dict, env) -> list[str]:
    """Translate .mcp.json server specs into `codex exec -c` config overrides.

    Claude reads .mcp.json directly; Codex uses TOML config keys under
    ``mcp_servers.<name>``. ``${VAR}`` references in http headers / stdio env are
    resolved from ``env`` here because Codex does not expand them itself.

    Supported specs:
      - http : ``{"type": "http", "url": ..., "headers": {...}}``
      - stdio: ``{"command": ..., "args": [...], "env": {...}}``
    """
    args: list[str] = []
    if not isinstance(servers, dict):
        return args
    for name, spec in servers.items():
        if not isinstance(spec, dict):
            continue
        base = f"mcp_servers.{name}"
        url = str(spec.get("url", "")).strip()
        command = str(spec.get("command", "")).strip()
        if url:
            args += ["-c", f"{base}.url={_toml_scalar(url)}"]
            headers = spec.get("headers", {})
            if isinstance(headers, dict):
                for header_key, header_value in headers.items():
                    resolved = _resolve_env_refs(str(header_value), env)
                    args += ["-c", f"{base}.http_headers.{header_key}={_toml_scalar(resolved)}"]
        elif command:
            args += ["-c", f"{base}.command={_toml_scalar(command)}"]
            spec_args = spec.get("args", [])
            if isinstance(spec_args, list) and spec_args:
                rendered = ", ".join(_toml_scalar(str(item)) for item in spec_args)
                args += ["-c", f"{base}.args=[{rendered}]"]
            spec_env = spec.get("env", {})
            if isinstance(spec_env, dict) and spec_env:
                rendered = ", ".join(
                    f"{key} = {_toml_scalar(_resolve_env_refs(str(val), env))}"
                    for key, val in spec_env.items()
                )
                args += ["-c", f"{base}.env={{{rendered}}}"]
    return args
