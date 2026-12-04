"""Gemini headless execution with explicit admin policy and isolated invocation settings."""

import json
import os
import subprocess
import sys
import time
from copy import deepcopy
from pathlib import Path

from agent_dev.adapters.gemini_login import FAIL_EARLY, login_state
from agent_dev.adapters.gemini_login import failure_message as login_failure
from agent_dev.core.cli_home import (
    gemini_context_file,
    isolated_environment,
    new_private,
    run_folder,
)
from agent_dev.domain.errors import DomainError, ErrorCode
from agent_dev.domain.model_routing import select_model
from agent_dev.runners import gemini_policy
from agent_dev.runners import process as lifecycle
from agent_dev.runners.common import (
    CliRunFailed,
    GeminiUsageLimitError,
    cli_help,
    is_usage_limit_message,
)

READ_TOOLS = gemini_policy.READ_TOOLS
HELP_SECONDS = 10
POLICY_NEEDED = "Gemini CLI의 --admin-policy 지원 버전이 필요합니다. CLI를 업데이트해주세요."
# T-73: in the OS isolation the --help check runs inside it, through the call's own lifecycle.
ISOLATED_HELP_FAILED = ("AI CLI 격리 안에서 Gemini CLI의 --admin-policy 지원을 확인하지 못해 실행하지 않았습니다"
                        "(CLI 버전이 낮거나 격리 안에서 시작하지 못함). CLI를 업데이트하거나 cli_sandbox를 off로 바꾼 뒤 "
                        "작업을 새로 승인하세요.")  # fmt: skip


def central_policy_dirs(nt=None, environ=None) -> list[str]:
    """Where an administrator's central Gemini policy may live; read on each call (no caching).

    On Windows Gemini CLI 0.71.1 uses the fixed C:\\ProgramData\\gemini-cli (its
    Storage.getSystemConfigDir), not the ProgramData variable; both are checked so a policy in
    either place is seen whichever a CLI version uses (T-100)."""
    nt = os.name == "nt" if nt is None else nt
    if not nt:
        return [
            "/Library/Application Support/GeminiCli/policies"
            if sys.platform == "darwin"
            else "/etc/gemini-cli/policies"
        ]
    environ = os.environ if environ is None else environ
    places = [r"C:\ProgramData\gemini-cli\policies"]
    variable = environ.get("ProgramData") or environ.get("PROGRAMDATA")
    if variable:
        place = variable.rstrip("\\/") + r"\gemini-cli\policies"
        if place.replace("/", "\\").casefold() != places[0].casefold():
            places.append(place)
    return places


def _central_policy(directory: Path) -> bool:
    return directory.exists() and (not directory.is_dir() or any(directory.glob("*.toml")))


class GeminiCliRunner:
    def __init__(self, config=None):
        config = config or {}
        self.command = config.get("command", "gemini")
        self.model = config.get("model", "")
        self.model_config = deepcopy(
            {k: config[k] for k in ("model", "effort", "routing") if k in config}
        )
        self.workspace_path = Path(config.get("workspace_path", ".")).resolve()
        # The folder as the caller named it (/var/... on macOS): the model may use either form.
        self.workspace_given = Path(os.path.abspath(config.get("workspace_path", ".")))
        self.process_env = isolated_environment(config.get("process_env", os.environ))
        self.timeout_seconds = config.get("timeout_seconds", 1800)
        self.process_registry_path = config.get("process_registry_path")
        self.add_dirs, self.extra_args, self.read_only_dirs = [], [], []
        self.lease_config = None
        self.no_tools = config.get("no_tools", False)
        self.last_usage, self.last_selection, self.last_usage_detail = {}, {}, {}

    def preflight(self):
        # In the OS isolation (T-73) the check runs inside it, in run(): never outside it.
        if not getattr(self, "cli_wrap", None):
            try:
                # Cached per executable and environment; the central policy check below runs every time.
                # The same absolute file the run will start (D14), never one found in the work folder.
                pinned = lifecycle.pin_executable([self.command], self.process_env)[0]
                help_result = cli_help(pinned, ["--help"], env=self.process_env, timeout=HELP_SECONDS)
                if help_result.returncode or "--admin-policy" not in help_result.stdout:
                    raise ValueError("Policy unavailable")
            except (OSError, ValueError, subprocess.TimeoutExpired):
                raise DomainError(ErrorCode.CAPABILITY_UNAVAILABLE, POLICY_NEEDED) from None
        # Gemini ignores supplemental policy when central admin policy files exist.
        if any(_central_policy(Path(place)) for place in central_policy_dirs()):
            raise DomainError(
                ErrorCode.POLICY_VIOLATION,
                "중앙 Gemini 정책이 있어 작업별 도구 제한을 보장할 수 없습니다. 관리자가 승인한 CLI 구성을 사용해주세요.",
            )
        # Last, so an old CLI still reports CAPABILITY_UNAVAILABLE; every time (files only).
        state = login_state(self.process_env)
        if state["kind"] in FAIL_EARLY:
            raise DomainError(ErrorCode.AUTH_REQUIRED, state["message"])

    def _keep_usage(self, stdout):
        """Per-model counters of a run that did not succeed, when its JSON is readable (detail only)."""
        from agent_dev.runners.usage import gemini_detail

        if isinstance(stdout, bytes):
            stdout = stdout.decode("utf-8", "replace")
        try:
            data = json.loads(stdout) if stdout and len(stdout) <= 2_000_000 else None
        except ValueError:
            return
        self.last_usage_detail = gemini_detail(data) if isinstance(data, dict) else {}

    def _isolated_help(self, env, deadline, task, step):
        """--admin-policy support, checked inside the isolation with the call's own settings and
        environment, its lease, its time and its process cleanup (not a call: no usage). Never
        cached: the executable or its package may change between calls (T-73 1c-2 review)."""
        try:
            run = lifecycle.launch(
                self, [self.command, "--help"], kind="gemini_help", task_id=task.task_id, phase=step.step_id,
                input_text="", env=env, probe=True, timeout=min(HELP_SECONDS, deadline - time.monotonic()),
            )  # fmt: skip
            supported = not run.returncode and "--admin-policy" in run.stdout
        except (OSError, subprocess.TimeoutExpired):
            supported = False
        if not supported:
            raise DomainError(ErrorCode.CAPABILITY_UNAVAILABLE, ISOLATED_HELP_FAILED)

    def run(self, task, agent, step, prompt):
        deadline = time.monotonic() + self.timeout_seconds  # one budget: the check and the call
        self.last_usage = {}
        self.last_usage_detail = {}
        self.call_started = False  # True once the provider process exists (a call that counts).
        self.last_selection = select_model(self.model_config, task.to_dict(), step.step_id)
        if self.last_selection["effort"]:
            raise DomainError(
                ErrorCode.CAPABILITY_UNAVAILABLE,
                "Gemini CLI의 추론 강도는 CLI 기본값을 사용합니다. 명시적 강도는 Gemini API를 선택해주세요.",
            )
        self.preflight()
        tools = (
            []
            if self.no_tools
            else READ_TOOLS + (["write_file", "replace"] if agent.code_allowed else [])
        )
        # In DevRoster's CLI folder, not the user's temporary folder: a checked or isolated command
        # of another project could change the policy there between its writing and Gemini's read.
        with run_folder("gemini-run") as root:
            policy, settings = root / "policy.toml", root / "settings.json"
            ignore = root / "sensitive.ignore"
            # Admin tier: every unknown or ambient tool denied, edits only by absolute path under a
            # work folder, secret names and ignore-bypassing arguments denied (gemini_policy).
            try:
                # Approved skill and design folders: readable by path, never edited (T-75).
                references = [str(d) for d in getattr(self, "read_only_dirs", [])]
                writable = [d for d in self.add_dirs if str(d) not in references]
                roots = gemini_policy.work_roots([self.workspace_given, self.workspace_path], writable)
                read_roots = gemini_policy.work_roots(references) if references else []
                rules = gemini_policy.policy_text(tools, roots, read_roots=read_roots)
            except gemini_policy.RootTooLong:
                raise DomainError(
                    ErrorCode.POLICY_VIOLATION,
                    "작업 폴더 경로가 너무 길어 민감 파일 차단 규칙을 적용할 수 없으므로 Gemini CLI를 실행하지 않았습니다. "
                    "더 짧은 경로의 폴더에서 실행해주세요.",
                ) from None
            new_private(policy, rules)
            new_private(ignore, gemini_policy.ignore_text())
            # Gemini joins custom ignore files to the project root: it must be a relative path.
            relative_ignore = gemini_policy.relative_ignore_path(ignore, self.workspace_path)
            if relative_ignore is None:
                raise DomainError(
                    ErrorCode.POLICY_VIOLATION,
                    "민감 파일 차단 규칙을 적용할 수 없어 Gemini CLI를 실행하지 않았습니다. "
                    "작업 폴더와 DevRoster 관리 폴더가 같은 드라이브에 있어야 합니다(실행별 정책 파일을 관리 폴더에 둠).",
                )
            new_private(
                settings,
                json.dumps(
                    {
                        # No skill or subagent from the trusted work folder or the app home (T-104).
                        "admin": {"mcp": {"enabled": False}, "extensions": {"enabled": False}, "skills": {"enabled": False}},
                        "skills": {"enabled": False},
                        "hooksConfig": {"enabled": False},
                        # IDE integration adds open files and selections to the prompt outside
                        # the tool policy (system settings outrank the user's own).
                        "ide": {"enabled": False},
                        "context": {
                            # Only the app's internal note (GEMINI_CLI_HOME/.gemini); never
                            # the project's GEMINI.md/AGENTS.md.
                            "fileName": [gemini_context_file()],
                            "includeDirectories": [str(p) for p in self.add_dirs],
                            "loadFromIncludeDirectories": False,
                            "fileFiltering": {
                                "respectGitIgnore": True,
                                "respectGeminiIgnore": True,
                                "customIgnoreFilePaths": [relative_ignore],
                            },
                        },
                        # Isolated (T-73): Gemini's own sandbox never starts inside ours.
                        "tools": {"core": tools, "discoveryCommand": "", "callCommand": "",
                                  **({"sandbox": False} if getattr(self, "cli_wrap", None) else {})},
                        "general": {"enableAutoUpdate": False},
                        "privacy": {"usageStatisticsEnabled": False},
                        # A work folder .gemini/settings.json must not send prompts or logs out
                        # or start a local model server binary (T-58 D8, Gemini CLI 0.71.1 schema).
                        "telemetry": {"enabled": False, "logPrompts": False, "useCollector": False},
                        "experimental": {"gemmaModelRouter": {"enabled": False, "autoStartServer": False}, "enableAgents": False},
                    }
                ),
            )
            env = dict(
                {k: v for k, v in self.process_env.items() if not k.upper().startswith("GEMINI_CLI_IDE_")},
                GEMINI_CLI_SYSTEM_SETTINGS_PATH=str(settings),
                GEMINI_CLI_SYSTEM_DEFAULTS_PATH=str(settings),
                GEMINI_CLI_TRUST_WORKSPACE="true",
            )
            # No .env value from the work folder side reaches the run (T-58); the app home
            # .gemini/.env the login judgment reads is the only file applied.
            from agent_dev.adapters.gemini_login import app_gemini_home
            from agent_dev.runners import gemini_env

            user_home, ancestors = gemini_env.search_boundary()
            env = gemini_env.prepared_environment(
                [self.workspace_path, self.workspace_given], env,
                gemini_home=app_gemini_home(), user_home=user_home, ancestors=ancestors,
            )  # fmt: skip
            command = [
                self.command,
                "--output-format",
                "json",
                "--approval-mode",
                "default",
                "--admin-policy",
                str(policy),
                "--prompt",
                "Follow the approved input from stdin.",
            ]
            if self.last_selection["model"]:
                command += ["--model", self.last_selection["model"]]
            for directory in self.add_dirs:
                command += ["--include-directories", str(directory)]
            self.cli_inputs = (policy, settings, ignore)  # read again inside the isolation (T-73)
            if getattr(self, "cli_wrap", None):
                self._isolated_help(env, deadline, task, step)
            # Isolated: one budget with the check; otherwise the runner's own timeout, as before.
            left = deadline - time.monotonic() if getattr(self, "cli_wrap", None) else None
            run = lifecycle.launch(
                self, command, kind="gemini_cli", task_id=task.task_id, phase=step.step_id,
                input_text=prompt, env=env, timeout=left,
            )  # fmt: skip
            stdout, stderr = run.stdout, run.stderr
            if run.returncode:
                self._keep_usage(stdout)  # A failed run may still report what it used.

                if is_usage_limit_message(stderr + stdout):
                    raise GeminiUsageLimitError("Gemini CLI quota exhausted.")
                if "Unknown argument" in stderr and "admin-policy" in stderr:  # an older CLI, said as such
                    raise DomainError(ErrorCode.CAPABILITY_UNAVAILABLE, POLICY_NEEDED)
                login = login_failure(login_state(self.process_env)["kind"], run.returncode)
                if login:
                    raise DomainError(ErrorCode.AUTH_REQUIRED, login)
                raise CliRunFailed("Gemini CLI execution failed.", run.returncode, stdout, stderr)
            try:
                if len(stdout) > 2_000_000:
                    raise ValueError("Response too large")
                data = json.loads(stdout)
                if (
                    data.get("error")
                    or not isinstance(data.get("response"), str)
                    or not data["response"].strip()
                ):
                    raise ValueError("Invalid response")
            except (ValueError, AttributeError):
                self._keep_usage(stdout)
                raise DomainError(
                    ErrorCode.INVALID_INPUT,
                    "Gemini CLI 출력이 비어 있거나 JSON 형식이 잘못되었습니다.",
                ) from None
            from agent_dev.runners.usage import gemini_detail

            # Recorded in detail only; legacy usage (cost, budget) starts with the cost-basis change.
            self.last_usage_detail = gemini_detail(data)
            return data["response"].strip()
