"""Bounded existing runner adapter, with explicit workspace and MCP configuration."""

import json
import os
import re
import subprocess
from collections.abc import Callable
from pathlib import Path
from typing import Any

from agent_dev.adapters import cli_sandbox, live_log, skill_references
from agent_dev.core.models import AgentConfig, PipelineStep, Task
from agent_dev.domain import runner_failure
from agent_dev.domain.content import outbound_text, redact
from agent_dev.domain.contracts import PhaseResult
from agent_dev.domain.errors import DomainError, ErrorCode
from agent_dev.domain.session_ids import valid as valid_session
from agent_dev.domain.session_output import resumed_context
from agent_dev.runners.claude_cli import ClaudeCliRunner, ClaudeResumeUnavailableError
from agent_dev.runners.codex_cli import CodexCliRunner, CodexResumeUnavailableError
from agent_dev.runners.common import (
    ClaudeUsageLimitError,
    CliRunFailed,
    CodexUsageLimitError,
    GeminiUsageLimitError,
)
from agent_dev.runners.gemini_cli import GeminiCliRunner


class CliRunnerAdapter:
    def __init__(self, provider: str, config: dict, workspace: Path, lease_config=None):
        config = dict(config)
        # The run's checked mask list for the live log (D-20); never handed to the runner.
        self.log_secrets = tuple(config.pop("log_secrets", ())) or None
        # The run's boundary list (T-27 2/2): masks the prompt right before it is sent.
        self._masks = config.pop("mask_secrets", ())
        self.skill_gate = config.pop("skill_gate", None)  # the skill lock, before every call (T-113)
        copies = config.pop("skill_copies", [])  # the approved snapshot's frozen skill copies (T-75)
        approved_dirs = [Path(path).resolve() for path in config.get("approved_add_dirs", [])]
        if any(not path.is_relative_to(workspace.resolve().parent) for path in approved_dirs):
            raise DomainError(
                ErrorCode.POLICY_VIOLATION,
                "추가 저장소는 승인된 작업 폴더만 쓸 수 있어 실행하지 않았습니다. 계획의 대상 저장소를 확인하고 새로 승인하세요.",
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
                ErrorCode.POLICY_VIOLATION, "스킬 폴더가 확인된 캐시가 아니어서 실행하지 않았습니다. 스킬 캐시 위치를 확인하거나 작업을 새로 승인하세요."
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
                ErrorCode.POLICY_VIOLATION, "디자인 폴더가 이 작업의 전달 폴더가 아니어서 실행하지 않았습니다. 디자인 전달을 다시 확인하세요."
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
            raise DomainError(ErrorCode.CAPABILITY_UNAVAILABLE, "알 수 없는 AI 도구입니다. 프로젝트 설정에서 AI 도구를 다시 고른 뒤 새로 승인하세요.")
        # Approved verification commands a Claude code role may run while working (check_server).
        self.project_checks = list(config.pop("project_checks", []) or [])
        self.cli_sandbox = cli_sandbox.mode_of({cli_sandbox.KEY: config.pop("cli_sandbox", "off")})  # T-73, approved
        self.cli_spec = config.pop("cli_spec", None)  # its isolation maker (Claude, mode not off)
        self.isolation = cli_sandbox.Decision()
        self.provider, self.runner = provider, factories[provider](config)
        self.instruction = getattr(self.runner, "inline_instruction", None)
        # Codex reads outside the workspace already and --add-dir would grant writes there.
        self.runner.add_dirs = approved_dirs + (
            [] if provider == "codex_cli" else skill_dirs + design_dirs
        )
        # Skill and design folders are references: readable, never edited (Gemini's policy, T-75).
        self.runner.read_only_dirs = [] if provider == "codex_cli" else skill_dirs + design_dirs
        # Frozen project skill copies (T-75): checked again before every call with its masks.
        project_copies = skill_references.cache().resolve() / "project"
        # Every copy of the approved snapshot, granted now or not: a resumed session may hold a
        # path a former call listed (only those inside the cache are ever checked or granted).
        watched = [Path(path).resolve() for path in copies] + skill_dirs
        self.frozen_dirs = list(dict.fromkeys(d for d in watched if d.is_relative_to(project_copies)))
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
        from agent_dev.adapters.gate_sandbox import with_write_blocked

        # The checks may not rewrite their own settings, records or server (T-39 §3.5, T-60).
        checks = [dict(check, record_dir=str(records), sandbox=with_write_blocked(check.get("sandbox"), folder))
                  for check in self.project_checks]  # fmt: skip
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
        return live_log.for_attempt(self.provider, bindings, request.attempt_id, self.log_secrets)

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
        if getattr(self, "skill_gate", None) is not None:
            self.skill_gate()

        # Frozen skill copies checked again with this call's masks (T-75): a value registered
        # mid-run is never read plain from a copy the runner may still open.
        masks = self.mask_secrets if hasattr(self, "_masks") else ()
        # Every granted project copy, by its real path (a prompt path may itself be masked).
        gone = {d for d in getattr(self, "frozen_dirs", []) if masks and skill_references.holds_masked(d, masks)}
        if gone and self.provider == "codex_cli":
            # Codex reads outside its work folder without --add-dir: withdrawing cannot stop it.
            raise DomainError(
                ErrorCode.POLICY_VIOLATION,
                "실행 중 등록한 비밀값이 승인된 스킬 사본에 있어 Codex로 실행하지 않았습니다. 스킬에서 값을 지우고 작업을 다시 승인하세요.",
            )
        if gone:
            self.runner.add_dirs = [d for d in self.runner.add_dirs if Path(d).resolve() not in gone]
            self.runner.read_only_dirs = [d for d in getattr(self.runner, "read_only_dirs", []) if Path(d).resolve() not in gone]
        # The prompt names them as given or masked: both forms are withdrawn there.
        forms = {str(d) for d in gone} | {outbound_text(json.dumps(str(d)), masks)[1:-1] for d in gone}
        prompt, _unusable = skill_references.recheck(prompt, masks, forms)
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

    def _note_failure(self, failure, exc):
        """The exit code and the cause in the live log; Gemini writes nothing there while it runs,
        so its error lines are added (masked like every line, at most 20 lines)."""
        log = self.runner.live_log
        if log is None:
            return
        log.note(f"[실패] 종료 코드 {exc.returncode} · 분류: {runner_failure.KIND_NAMES[failure.kind]}")
        if self.provider == "gemini_cli":
            lines = [line for line in (exc.stderr or "").splitlines() if "error" in line.lower() or "실패" in line][-20:]
            for line in lines:
                log.note("[알림] " + redact(line, log.secrets)[:200])  # masked before the cut

    def _isolated(self, failure, isolated):
        """A Gemini failure once its isolated run started, said so (code, kind kept); else as is."""
        ran = isolated and self.provider == "gemini_cli" and getattr(self.runner, "call_started", False)
        return cli_sandbox.isolated_failure(failure, self.provider) if ran else failure

    def _execute(self, request):
        import json

        # T-73: decided before anything of the CLI runs (its --help probe included); a required
        # isolation that is not possible stops here, before any AI call.
        self.isolation, self.isolation_note, self.runner.cli_wrap = cli_sandbox.Decision(), "", None
        if hasattr(self.runner, "call_started"):  # never the last call's: every gate below runs before it is set
            self.runner.call_started = False
        self.isolation = decision = cli_sandbox.decide(self.cli_sandbox, self.provider, self.cli_spec)
        isolated = decision.state == "isolated"
        self.isolation_note = decision.note if decision.state == "unisolated" else ""
        self.runner.cli_wrap = cli_sandbox.wrapper(self.cli_spec, self.runner, self.provider) if isolated else None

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
        # Isolated: the check server would run outside it, so no check tool (said to the CLI and the log).
        self._checks_folder = None if isolated else self._attach_checks(code_allowed)
        unchecked = isolated and code_allowed and self.provider == "claude_cli" and bool(self.project_checks)
        if self.instruction is not None:
            self.runner.inline_instruction = self.instruction + (cli_sandbox.CHECKS_NOTE if unchecked else "")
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
        if decision.note and self.runner.live_log is not None:
            self.runner.live_log.note(decision.note)
            if unchecked:
                self.runner.live_log.note(cli_sandbox.CHECKS_LOG)
        sent = self._outbound(request.context)
        try:
            try:
                prompt = resumed_context(sent) if resume_id else sent
                output = self._call(task, agent, step, prompt, request)
            except (ClaudeResumeUnavailableError, CodexResumeUnavailableError):
                output = self._restart(task, agent, step, request, sent)
            except cli_sandbox.CliSandboxRefused:
                self.isolation = cli_sandbox.Decision("refused", decision.note)  # no AI call happened
                raise
            finally:
                if isolated:  # a login file the isolated run made a link stops the step (and is removed)
                    cli_sandbox.check_after(self.runner)
        except (ClaudeUsageLimitError, CodexUsageLimitError, GeminiUsageLimitError):
            raise self._isolated(runner_failure.quota(self.provider), isolated) from None
        except subprocess.TimeoutExpired:
            raise self._isolated(runner_failure.timeout(self.provider), isolated) from None
        except CliRunFailed as exc:
            # Classified from the exit code and the CLI's own error output, never its answer
            # (T-33); the raw text stays in the masked live log only.
            failure = runner_failure.classify_cli(
                self.provider, returncode=exc.returncode, stdout=exc.stdout, stderr=exc.stderr,
                supervised=bool(getattr(self.runner, "lease_config", None)), posix=os.name != "nt",
                log=self.runner.live_log is not None,
            )  # fmt: skip
            self._note_failure(failure, exc)
            raise (cli_sandbox.isolated_failure(failure, self.provider) if isolated else failure) from None
        except cli_sandbox.CliSandboxRefused:
            raise
        except DomainError as error:
            # Gemini judges a login itself after the run: said once, code kept, only once it ran isolated.
            if str(error) in {"SKILLS_CHANGED", "SKILL_UNAVAILABLE"}:
                raise  # a skill lock stop keeps its exact text (runner_registry)
            said = self._isolated(error, isolated)
            if said is error:
                raise
            raise said from None
        except (RuntimeError, OSError, ValueError):
            # Not the tool's own exit: the work folder, a settings file or the answer file.
            failure = runner_failure.unknown(self.provider, log=self.runner.live_log is not None)
            ran = isolated and getattr(self.runner, "call_started", False)  # said only once it ran isolated
            raise (cli_sandbox.isolated_failure(failure, self.provider) if ran else failure) from None
        if len(output) > 2_000_000:
            raise DomainError(ErrorCode.INVALID_INPUT, "AI 도구 응답이 2MB를 넘어 결과를 쓰지 않았습니다. 작업 범위를 줄여 다시 실행하세요.")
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
