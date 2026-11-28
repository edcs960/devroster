"""Bounded existing runner adapter, with explicit workspace and MCP configuration."""

import re
import subprocess
from collections.abc import Callable
from pathlib import Path
from typing import Any

from agent_dev.core.models import AgentConfig, PipelineStep, Task
from agent_dev.domain.contracts import PhaseResult
from agent_dev.domain.errors import DomainError, ErrorCode
from agent_dev.domain.session_ids import valid as valid_session
from agent_dev.domain.session_output import resumed_context
from agent_dev.runners.claude_cli import ClaudeCliRunner, ClaudeResumeUnavailableError
from agent_dev.runners.codex_cli import CodexCliRunner, CodexResumeUnavailableError
from agent_dev.runners.common import (
    ClaudeUsageLimitError,
    CodexUsageLimitError,
    GeminiUsageLimitError,
)
from agent_dev.runners.gemini_cli import GeminiCliRunner


def _live_log_for(provider, bindings, attempt_id, secrets=None):
    """The attempt's live log, or None when it cannot be written (the run goes on without).

    ``secrets`` is the mask list the run checked (D-20); without it (a caller that has none)
    the process-wide project's list is used as before."""
    from agent_dev.adapters.live_log import LiveLog, log_path

    if not bindings or not attempt_id:
        return None
    if secrets is None:
        try:
            from agent_dev.adapters.secrets import registered_secrets
            from agent_dev.core.paths import PROJECT_ROOT

            secrets = registered_secrets(PROJECT_ROOT)
        except Exception:  # noqa: BLE001 - masking falls back to the generic secret patterns
            secrets = ()
    try:
        return LiveLog(log_path(bindings, attempt_id), provider, secrets)
    except OSError:
        return None


class CliRunnerAdapter:
    def __init__(self, provider: str, config: dict, workspace: Path, lease_config=None):
        config = dict(config)
        # The run's checked mask list for the live log (D-20); never handed to the runner.
        self.log_secrets = tuple(config.pop("log_secrets", ())) or None
        # The run's boundary list (T-27 2/2): masks the prompt right before it is sent.
        self._masks = config.pop("mask_secrets", ())
        approved_dirs = [Path(path).resolve() for path in config.get("approved_add_dirs", [])]
        if any(not path.is_relative_to(workspace.resolve().parent) for path in approved_dirs):
            raise DomainError(
                ErrorCode.POLICY_VIOLATION,
                "Additional repositories must be approved task worktrees.",
            )
        # Approved skill folders are read-only references inside the verified skill cache.
        skill_dirs = [Path(path).resolve() for path in config.get("skill_dirs", [])]
        if skill_dirs:
            from agent_dev.adapters.skill_store import cache_root

            skill_root = cache_root().resolve()
            outside = any(not path.is_relative_to(skill_root) for path in skill_dirs)
        else:
            outside = False
        if outside:
            raise DomainError(
                ErrorCode.POLICY_VIOLATION, "Skill folders must come from the verified cache."
            )
        # Approved screen designs (T-28 2/4): exactly one task folder below design-delivery.
        design_dirs = [Path(path) for path in config.pop("design_dirs", [])]
        design_root = config.pop("design_root", "")
        if design_dirs and (
            not design_root
            or Path(design_root).name != "design-delivery"
            or len(design_dirs) != 1
            or any(
                path.is_symlink()
                or path.resolve().parent != Path(design_root).resolve()
                or not re.fullmatch(r"[A-Za-z0-9_.-]{1,120}", path.name)
                for path in design_dirs
            )
        ):
            raise DomainError(
                ErrorCode.POLICY_VIOLATION, "Design folders must be this task's delivery folder."
            )
        design_dirs = [path.resolve() for path in design_dirs]
        config = dict(
            config,
            workspace_path=str(workspace),
            timeout_seconds=1800,
            inject_shared_mcp=False,
            inline_prompt=True,
            add_dirs=[],
            extra_args=[],
            load_env_files=False,
            collect_usage=True,
            # Events while running (tool calls, messages) for the live log; the final result
            # is the stream's last "result" event (runners/usage.py).
            output_format="stream-json",
            process_registry_path=str(
                Path(lease_config["db"]).parent / "data/process_registry.json"
            )
            if lease_config
            else None,
        )
        # MCP is absent by default; only grants from approved snapshots may add it.
        config["mcp_config"] = []
        config["required_mcp_servers"] = {}
        factories = {
            "codex_cli": CodexCliRunner,
            "claude_cli": ClaudeCliRunner,
            "gemini_cli": GeminiCliRunner,
        }
        if provider not in factories:
            raise DomainError(ErrorCode.CAPABILITY_UNAVAILABLE, "Unknown runner adapter.")
        # Approved verification commands a Claude code role may run while working (check_server).
        self.project_checks = list(config.pop("project_checks", []) or [])
        self.provider, self.runner = provider, factories[provider](config)
        # Codex reads outside the workspace already and --add-dir would grant writes there.
        self.runner.add_dirs = approved_dirs + (
            [] if provider == "codex_cli" else skill_dirs + design_dirs
        )
        self.runner.lease_config = lease_config
        if provider == "claude_cli":
            # The runner adds the isolation options (once). The last element is always the
            # --tools value: execute() and Studio generation replace extra_args[-1].
            self.runner.extra_args = ["--tools", "Read,Grep,Glob"]
        elif provider == "codex_cli":
            # Inspect the same app-private home that the runner actually launches with.
            import tomllib

            from agent_dev.core.cli_home import isolated_environment

            source = Path(isolated_environment(self.runner.process_env)["CODEX_HOME"]) / "config.toml"
            if source.is_file():
                names = tomllib.loads(source.read_text(encoding="utf-8")).get("mcp_servers", {}).keys()
                self.runner.extra_args = [
                    argument
                    for name in names
                    for argument in ["-c", "mcp_servers." + name + ".enabled=false"]
                ]

    CHECK_TOOL = "mcp__devroster__run_project_check"

    def _attach_checks(self, code_allowed):
        """Give a Claude code role the approved checks as an MCP tool for this call only."""
        if self.provider != "claude_cli" or not code_allowed or not self.project_checks:
            return None
        import json
        import sys
        import tempfile

        folder = Path(tempfile.mkdtemp(prefix="devroster-checks-"))
        config, servers = folder / "checks.json", folder / "mcp.json"
        records = folder / "records"  # one wait entry per running check (T-39, D22)
        checks = [dict(check, record_dir=str(records)) for check in self.project_checks]
        config.write_text(json.dumps({"checks": checks, "max_calls": 10}), encoding="utf-8")
        servers.write_text(
            json.dumps(
                {
                    "mcpServers": {
                        "devroster": {
                            "type": "stdio",
                            "command": sys.executable,
                            "args": ["-m", "agent_dev.adapters.check_server", str(config)],
                        }
                    }
                }
            ),
            encoding="utf-8",
        )
        self._saved = (list(self.runner.mcp_config), list(self.runner.extra_args))
        self.runner.mcp_config = [*self.runner.mcp_config, str(servers)]
        self.runner.extra_args = [*self.runner.extra_args, "--allowedTools", self.CHECK_TOOL]
        return folder

    def _detach_checks(self, folder):
        if folder is None:
            return
        import shutil

        self.runner.mcp_config, self.runner.extra_args = self._saved
        shutil.rmtree(folder, ignore_errors=True)

    def _live_log(self, request, bindings):
        return _live_log_for(self.provider, bindings, request.attempt_id, self.log_secrets)

    # Set by the owner (workflow runtime, Studio): receives one record per real provider call.
    usage_sink: Callable[[dict], object] | None = None
    # Set by the workflow runtime: the budget pause, asked before a session is restarted.
    call_gate: Callable[[object], object] | None = None
    # Set by the workflow runtime (T-30, D-32): raises for a provider the project may not call
    # now. The last line of defence: every call and restart passes here.
    trust_gate: Callable[[str], object] | None = None

    def _call(self, task, agent, step, prompt, request):
        """One provider invocation, recorded once it really started, whether it worked or not."""
        import time as clock

        from agent_dev.adapters.ai_calls import call_record, deliver

        if self.trust_gate is not None:
            self.trust_gate(self.provider)

        self.runner.last_usage, self.runner.last_usage_detail = {}, {}
        if hasattr(self.runner, "call_started"):
            self.runner.call_started = False
        started, failed = clock.monotonic(), True
        try:
            output = self.runner.run(task, agent, step, prompt)
            failed = False
            return output
        finally:
            if getattr(self.runner, "call_started", False):
                selection = getattr(self.runner, "last_selection", {}) or {}
                deliver(self.usage_sink, call_record(
                    self.provider, selection.get("model", ""), getattr(self.runner, "last_usage", {}),
                    getattr(self.runner, "last_usage_detail", {}), failed=failed,
                    purpose=getattr(request, "purpose", "phase"), attempt_id=getattr(request, "attempt_id", ""),
                    phase_id=request.phase_id, seconds=clock.monotonic() - started,
                ))  # fmt: skip

    def _restart(self, task, agent, step, request, prompt=None):
        """The conversation is gone: start over with the full context (a second call)."""
        from agent_dev.adapters.ai_calls import check_gate

        check_gate(self.call_gate, request)
        self.runner.resume_session_id = ""
        return self._call(task, agent, step, request.context if prompt is None else prompt, request)

    @property
    def mask_secrets(self):
        """The boundary list, read again for every call when the run passed a reader: a value
        registered while the run goes on is masked in the next prompt (T-27 2/2)."""
        masks: Any = self._masks() if callable(self._masks) else self._masks
        return tuple(str(mask) for mask in masks or ())

    def _outbound(self, context):
        """The prompt as sent: registered secret values masked in its text, JSON keys included.
        Local control (worktree paths, write scope, checks) keeps reading the original request."""
        from agent_dev.domain.content import OutboundCollision, outbound_text

        try:
            return outbound_text(context, self.mask_secrets)
        except OutboundCollision:
            raise DomainError(
                ErrorCode.POLICY_VIOLATION, "비밀값을 가리면 보낼 내용의 항목 이름이 겹쳐 AI에 보내지 않았습니다."
            ) from None

    # Supervisor poll interval + its grace (process_guard): long enough for a check to be ended.
    CHECK_SETTLE = 2.0 + 0.2 + 1.0

    def _settle_checks(self, raising=True):
        """Every check this call started is gone before the role's changes are inspected (D22).

        The entry exists from before its supervisor started until the check group is gone, so an
        empty folder proves it. A leftover entry fails the call (D6) instead of letting a check
        write after the inspection.
        """
        folder = getattr(self, "_checks_folder", None)
        if folder is None or getattr(self, "_checks_settled", False):
            return
        self._checks_settled = True  # one wait per call (the finally after a failed settle skips)
        import time

        records = folder / "records"
        deadline = time.monotonic() + self.CHECK_SETTLE
        while True:
            left = [p for p in records.glob("*.json")] if records.is_dir() else []
            if not left:
                return
            if time.monotonic() >= deadline:
                break
            time.sleep(0.02)
        if raising:
            from agent_dev.runners.process import NOT_PROVEN

            raise DomainError(ErrorCode.CAPABILITY_UNAVAILABLE, NOT_PROVEN)

    def execute(self, request):
        import sys

        self._checks_folder, self._checks_settled = None, False
        try:
            return self._execute(request)
        finally:
            # On an error path the error wins; a check that outlived the call still blocks the
            # folder removal until the grace ends.
            self._settle_checks(raising=sys.exc_info()[0] is None)
            self._detach_checks(self._checks_folder)

    def _execute(self, request):
        import json

        from agent_dev.adapters.role_execution import capture, enforce

        context = json.loads(request.context)
        bindings = context.get("repositories", {})
        role_policy = context.get("role_policy", {})
        if not role_policy:
            from agent_dev.domain.role_policy import legacy_role, policy

            canonical = legacy_role(
                {"id": request.phase_id, "capabilities": list(request.capabilities)}
            )
            role_policy = policy(
                canonical,
                project_paths=context.get("write_scope", [])
                or list(
                    dict.fromkeys(
                        p for binding in bindings.values() for p in binding.get("allowed_paths", [])
                    )
                ),
            )
        before = capture(bindings)
        self.runner.timeout_seconds = request.timeout_seconds
        task = Task.from_dict(request.task.definition)
        code_allowed = (
            "code.write" in request.capabilities and role_policy.get("mode", "code") == "code"
        )
        agent = AgentConfig(
            request.phase_id, request.phase_id, "", code_allowed, "Approved snapshot phase"
        )
        step = PipelineStep(
            request.phase_id,
            request.phase_id,
            f"outputs/{request.phase_id}-output.md",
            f"prompts/{request.phase_id}-prompt.md",
        )
        if self.provider == "claude_cli":
            tools = "Read,Grep,Glob,Edit,Write" if code_allowed else "Read,Grep,Glob"
            self.runner.extra_args[-1] = tools
            # Settings are not loaded, so "dontAsk" would deny every Edit/Write call. Code roles
            # auto-accept edits; their paths are still checked against the role policy below.
            self.runner.permission_mode = "acceptEdits" if code_allowed else "dontAsk"
        self._checks_folder = self._attach_checks(code_allowed)
        if hasattr(self.runner, "sandbox"):
            self.runner.sandbox = "workspace-write" if code_allowed else "read-only"
        # Only this provider's own session ids are resumable; anything else starts fresh.
        prefix = self.provider + ":"
        resumable = hasattr(self.runner, "resume_session_id")
        resume_id = (
            request.resume_session[len(prefix) :]
            if resumable and request.resume_session.startswith(prefix)
            else ""
        )
        if resume_id and not valid_session(resume_id):
            # Last line before a process: a stored id never becomes an option (T-49, D6).
            raise DomainError(ErrorCode.POLICY_VIOLATION, "이어하기 대화 ID 형식이 올바르지 않아 실행하지 않았습니다.")
        if resumable:
            self.runner.resume_session_id = resume_id
        self.runner.live_log = self._live_log(request, bindings)
        sent = self._outbound(request.context)
        try:
            try:
                prompt = resumed_context(sent) if resume_id else sent
                output = self._call(task, agent, step, prompt, request)
            except (ClaudeResumeUnavailableError, CodexResumeUnavailableError):
                output = self._restart(task, agent, step, request, sent)
        except (ClaudeUsageLimitError, CodexUsageLimitError, GeminiUsageLimitError):
            raise DomainError(ErrorCode.CAPACITY_EXHAUSTED, "Runner quota exhausted.") from None
        except subprocess.TimeoutExpired:
            raise DomainError(ErrorCode.EXTERNAL_TRANSIENT, "Runner timed out.") from None
        except (RuntimeError, OSError, ValueError) as exc:
            text = str(exc).lower()
            if "model" in text and "not supported" in text:
                raise DomainError(
                    ErrorCode.CAPABILITY_UNAVAILABLE,
                    "Configured model is unsupported by this CLI account. Select a supported model in the project profile and approve a new task.",
                ) from None
            if any(
                marker in text
                for marker in ("not logged in", "unauthorized", "authentication", "login required")
            ):
                raise DomainError(
                    ErrorCode.AUTH_REQUIRED, "Runner requires authentication."
                ) from None
            raise DomainError(
                ErrorCode.POLICY_VIOLATION,
                "Runner execution failed; inspect restricted local evidence.",
            ) from None
        if len(output) > 2_000_000:
            raise DomainError(ErrorCode.INVALID_INPUT, "Runner response exceeds evidence limit.")
        self._settle_checks()  # before the inspection: no check may still change files
        if role_policy:
            direct_policy = dict(role_policy, mode="readonly") if not code_allowed else role_policy
            enforce(bindings, before, direct_policy, context.get("node_config", {}).get("module"))
        else:
            # Legacy code.write is only a compatibility input; inspect this attempt's delta.
            legacy_policy = {"mode": "code" if code_allowed else "readonly", "scopes": []}
            enforce(bindings, before, legacy_policy)
        session = getattr(self.runner, "last_session_id", "") if resumable else ""
        if resumable:
            self.runner.resume_session_id = ""
        return PhaseResult(
            output,
            self.provider,
            getattr(self.runner, "last_usage", {}),
            getattr(self.runner, "last_selection", {}),
            resume_session=prefix + session if session else "",
            usage_detail=getattr(self.runner, "last_usage_detail", {}) or {},
        )
