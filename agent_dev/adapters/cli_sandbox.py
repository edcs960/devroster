"""AI CLI isolation, the setting and the decision before each call (T-73 1b-1, D-33).

A project profile may set ``cli_sandbox`` to ``off`` (default, not stored), ``prefer`` or
``require``. It is a project setting: a task's override can never set or clear it, and every new
approved snapshot records the mode explicitly (an older snapshot without the key runs ``off``).
The decision is made before anything of the CLI runs (its ``--help`` probe included). Claude
runs isolated where the OS tool exists (1b-2): ``wrapper`` makes the final isolation right before
the process starts (process.launch), with Claude's shared home narrowed to its login files and
this task's session folder (sandbox_cli_home). Where isolation cannot run, ``require`` stops the
step before any AI call and ``prefer`` runs it as before, saying so; once isolation was chosen,
a failure to build it stops the step (never a run without it). Gemini (1c-2b) runs isolated the
same way: its home read only (its login and settings files), this call's policy, settings and
ignore files read again, its own sandbox turned off inside ours. Codex: not yet.
"""

from __future__ import annotations

import dataclasses
import os
from pathlib import Path

from agent_dev.adapters import gate_sandbox, sandbox_ipc
from agent_dev.adapters import sandbox_cli_home as rules
from agent_dev.domain.errors import DomainError, ErrorCode
from agent_dev.domain.runner_failure import RunnerFailure

KEY = "cli_sandbox"
MODES = ("off", "prefer", "require")
CLI_PROVIDERS = ("claude_cli", "codex_cli", "gemini_cli")
# The tools isolated: the environment name of its home and its rules (sandbox_cli_home.TOOLS).
HOMES = {"claude_cli": ("CLAUDE_CONFIG_DIR", "claude"), "gemini_cli": ("GEMINI_CLI_HOME", "gemini")}
SHAPE_REFUSED = "cli_sandbox는 off, prefer, require 중 하나여야 합니다."
OVERRIDE_REFUSED = "AI CLI 격리(cli_sandbox)는 프로젝트 설정입니다. 작업별 설정으로 바꿀 수 없습니다."
NOT_YET = ("AI CLI 격리가 '필수'인데 {provider}는 아직 격리해 실행할 수 없어 AI를 호출하지 않고 멈췄습니다"
           "(실험 기능, 연결 전). 계속하려면 프로젝트 프로필의 cli_sandbox를 prefer나 off로 바꾼 뒤 작업을 새로 "
           "승인하세요. 인계로 만든 작업은 바꾼 프로필 버전을 다시 고정해야 합니다.")  # fmt: skip
NOT_ISOLATED = "[AI CLI 격리(실험, 우선 사용): {provider}는 아직 격리 없이 실행합니다]"
UNAVAILABLE = "[AI CLI 격리(실험, 우선 사용): 격리를 쓸 수 없어({reason}) {provider}를 격리 없이 실행합니다]"
ISOLATED = "[AI CLI 격리(실험): {provider}를 OS 격리 안에서 실행합니다. 로그인 파일과 이 작업의 세션 폴더만 씁니다]"
ISOLATED_GEMINI = ("[AI CLI 격리(실험): {provider}를 OS 격리 안에서 실행합니다. 홈에는 쓰지 않고 로그인·설정 파일과 "
                   "이번 호출의 정책 파일만 읽습니다]")  # fmt: skip
REQUIRED_UNAVAILABLE = ("AI CLI 격리가 '필수'인데 격리를 쓸 수 없어({reason}) AI를 호출하지 않고 멈췄습니다. 계속하려면 "
                        "프로젝트 프로필의 cli_sandbox를 prefer나 off로 바꾼 뒤 작업을 새로 승인하세요.")  # fmt: skip
GUARD_REFUSED = ("격리에서 가릴 폴더(화면 실행 키·브라우저 프로필)를 준비하지 못해 AI를 호출하지 않고 멈췄습니다({reason}). "
                 "이유에 나온 폴더가 이 사용자의 폴더(실행 키 폴더는 권한 0700)이고 관리 폴더와 겹치지 않는지 확인하세요.")
WRAP_REFUSED = ("AI CLI 격리를 준비하지 못해 AI를 호출하지 않고 멈췄습니다({reason}). 격리 없이 실행하려면 프로젝트 "
                "프로필의 cli_sandbox를 off로 바꾼 뒤 작업을 새로 승인하세요.")  # fmt: skip
CHECKS_NOTE = ("[DevRoster] AI CLI 격리 중이라 확인 명령 도구(run_project_check)가 연결되지 않았습니다. 확인 명령을 "
               "실행했다고 쓰지 마세요. 검증은 이 단계 뒤 DevRoster가 합니다.\n")  # fmt: skip
CHECKS_LOG = "[AI CLI 격리(실험): 확인 명령 도구를 연결하지 않았습니다. 검증은 단계 뒤에 합니다]"
ISOLATED_FAILURE = (" AI CLI 격리(실험) 안에서 실행했고 격리 밖에서 다시 호출하지 않았습니다.{login} 격리 없이 실행하려면 "
                    "프로젝트 프로필의 cli_sandbox를 off로 바꾼 뒤 작업을 새로 승인하세요.")  # fmt: skip
KEYCHAIN = " 격리 안에서는 macOS 구독 로그인이 키체인을 읽지 못할 수 있어 다시 로그인해도 같은 실패가 날 수 있습니다."
# Gemini writes nothing in its home inside the isolation: said on every failure after it started
# (T-73 1c-2 decision 4), with what a login cannot do there.
GEMINI_HOME = (" 격리 안에서는 Gemini가 홈에 쓰지 못해(로그인 갱신·대화 기록·키체인·암호화 파일 저장) 멈췄을 수 "
               "있습니다. 홈 밖의 Google 자격 증명 파일(ADC·Vertex)도 보호 위치에 있으면 읽지 못합니다.")  # fmt: skip
LINKED = ("AI CLI 격리 실행 뒤 {tool} 로그인 파일 자리에 링크가 생겨 지우고 멈췄습니다({path}). 격리 없는 {tool} 실행이 그 "
          "링크를 따라가지 않게 하려는 조치입니다. AI 도구 화면에서 {tool}에 다시 로그인한 뒤 이어서 실행하세요.")  # fmt: skip
TOOL_NAMES = {"claude": "Claude", "gemini": "Gemini"}
NO_PATH = "이 실행 경로는 격리를 연결하지 않음"


@dataclasses.dataclass(frozen=True)
class Decision:
    """``state``: off (as before, nothing said), unisolated (prefer that could not isolate, the
    note says so), isolated (the run is wrapped)."""

    state: str = "off"
    note: str = ""


class CliSandboxRefused(DomainError):
    """The step stops before any AI call: never retried, cooled down or handed to another tool,
    and never swallowed by an optional review (T-73)."""

    def __init__(self, message):
        super().__init__(ErrorCode.POLICY_VIOLATION, message)


def check_profile(profile) -> None:
    """A stored profile: the key is absent or one of MODES (null and other shapes refused)."""
    if isinstance(profile, dict) and KEY in profile and profile[KEY] not in MODES:
        raise DomainError(ErrorCode.INVALID_INPUT, SHAPE_REFUSED)


def check_override(override) -> None:
    """A task's override never names it, whatever the value (it is the project's setting)."""
    if override is not None and not isinstance(override, dict):
        raise DomainError(ErrorCode.INVALID_INPUT, "작업별 설정은 객체여야 합니다.")
    if isinstance(override, dict) and KEY in override:
        raise DomainError(ErrorCode.POLICY_VIOLATION, OVERRIDE_REFUSED)


def mode_of(resolved) -> str:
    """The approved mode: absent (approved before T-73) is off; a value that cannot be read is
    require, the side that never runs a CLI unisolated by mistake."""
    value = (resolved or {}).get(KEY, "off") if isinstance(resolved, dict) else "off"
    return value if value in MODES else "require"


def snapshot(resolved: dict) -> dict:
    """A new approved snapshot names the mode, so a later default never changes it."""
    resolved[KEY] = mode_of(resolved)
    return resolved


def runner_options(resolved, repository, config_root, provider) -> dict:
    """The approved checks (a Claude code role), the mode and, for a tool isolated (HOMES) with
    isolation on, the maker of its isolation (gate_sandbox.spec_maker, kind "cli")."""
    claude, mode = provider == "claude_cli", mode_of(resolved)
    bindings = resolved.get("repositories", {})
    return {
        "project_checks": gate_sandbox.project_checks(resolved, repository, config_root) if claude else [],
        KEY: mode,
        "cli_spec": gate_sandbox.spec_maker(repository, config_root, resolved, bindings, kind="cli")
        if provider in HOMES and mode != "off" else None,
    }  # fmt: skip


def decide(mode, provider, maker=None) -> Decision:
    """Before anything of the CLI runs. Raises CliSandboxRefused when isolation is required and
    cannot run (Codex: not wired yet; Claude and Gemini: no OS tool, or a call path without a
    maker such as Studio)."""
    if provider not in CLI_PROVIDERS or mode == "off":
        return Decision()
    mode = mode if mode in MODES else "require"
    if provider not in HOMES:
        if mode == "require":
            raise CliSandboxRefused(NOT_YET.format(provider=provider))
        return Decision("unisolated", NOT_ISOLATED.format(provider=provider))
    why = sandbox_ipc.required_now()  # T-182 D31: before anything of the CLI, isolated or not
    if why:
        raise CliSandboxRefused(GUARD_REFUSED.format(reason=why))
    tool, reason = gate_sandbox.available() if maker is not None else (None, NO_PATH)
    if tool is None:
        if mode == "require":
            raise CliSandboxRefused(REQUIRED_UNAVAILABLE.format(reason=reason))
        return Decision("unisolated", UNAVAILABLE.format(reason=reason, provider=provider))
    said = ISOLATED_GEMINI if provider == "gemini_cli" else ISOLATED
    return Decision("isolated", said.format(provider=provider))


def _refused(reason) -> CliSandboxRefused:
    return CliSandboxRefused(WRAP_REFUSED.format(reason=str(reason)[:300]))


def wrapper(maker, runner, provider="claude_cli"):
    """``wrap(command, env)`` for process.launch: the final isolation made right before the CLI
    starts. Claude's home is narrowed to its login files and this task's session folder; its
    settings file and the approved skill and design folders are read again. Gemini's home is read
    only, with this call's own files read again. Anything that cannot be built stops the step
    (CliSandboxRefused): the CLI never runs unisolated after this."""
    variable, tool = HOMES.get(provider, ("", ""))

    def wrap(command, env):
        if not tool:  # an empty or unknown tool is refused before its isolation is made
            raise _refused(f"{provider}: 격리할 수 없는 AI CLI")
        env = dict(env, DISABLE_AUTOUPDATER="1")  # no self-update inside (or around) the isolation
        try:
            home = env[variable]
            if tool == "gemini":
                env, spec = _gemini(maker, runner, command, env, home)
            else:
                spec = _claude(maker, runner, command, home)
            runner.cli_home, runner.cli_tool = home, tool
            spec = dataclasses.replace(spec, mode="require")  # the CLI's own mode, never the verification's
            wrapped = gate_sandbox.wrap(command, spec, env=env, cwd=os.path.realpath(runner.workspace_path))
            runner.cli_held = wrapped  # process.launch releases the project cache once the CLI ended (T-111)
            if wrapped.isolation.get("state") != "isolated":
                raise _refused(wrapped.isolation.get("reason", "격리 상태가 아님"))
            if tool == "gemini" and rules.gemini_reads(home, spec.app_home) != (spec.app_read, ""):
                raise _refused("Gemini 홈 파일이 격리를 만드는 사이 바뀜")  # read again once the rules are made
        except CliSandboxRefused:
            release(runner)
            raise
        except (DomainError, OSError, KeyError, ValueError) as error:
            release(runner)
            raise _refused(error) from None
        log = getattr(runner, "live_log", None)
        if log is not None:  # what the isolation left out, and why (T-111)
            for note in wrapped.isolation.get("notes", ()):
                log.note(f"[격리 참고: {note}]")
        return wrapped.argv, env

    return wrap


def release(runner) -> None:
    """The project cache the last isolated call held, let go (process.launch, once the CLI ended)."""
    held, runner.cli_held = getattr(runner, "cli_held", None), None
    if held is not None:
        held.release()


def _claude(maker, runner, command, home):
    cwd = os.path.realpath(runner.workspace_path)
    if why := rules.home_problem(home):
        raise _refused(why)
    own = rules.session_folder(home, cwd)
    if not own:
        raise _refused("작업 폴더 경로가 길어 세션 폴더를 정할 수 없음")
    if rules.same_name(cwd, Path(cwd).parent.parent):  # <worktrees>/<task>/<repository>
        raise _refused("다른 작업 폴더와 세션 폴더 이름이 같음")
    why = rules.prepare(home, own) or rules.claim_session(home, own, cwd) or rules.login_problem(home)
    if why:
        rules.quarantine(home)
        raise _refused(why)
    runner.cli_home = home
    if rules.foreign_session(own, cwd):  # another project's worktree with the same name
        raise _refused("세션 폴더에 다른 작업 폴더의 대화 기록이 있음")
    settings = [command[i + 1] for i, arg in enumerate(command[:-1]) if arg == "--settings"]
    readable = [str(p) for p in getattr(runner, "read_only_dirs", []) if os.path.exists(p)] + settings
    return maker(True, runner.timeout_seconds, app_home=home, app_own=own, readable=readable, app_tool="claude")


# Gemini's own sandbox (Docker, Podman or its Seatbelt profile) is never started inside ours: it
# would run the tools outside this isolation's rules. Set after the app home .env was applied.
GEMINI_OFF = {"GEMINI_SANDBOX": "false", "SANDBOX": "", "SEATBELT_PROFILE": ""}


def _gemini(maker, runner, command, env, home):
    """This call's policy, settings and ignore files (runner.cli_inputs, made in its own folder)
    are the files read again; the command and the environment must name exactly those."""
    inputs = tuple(str(p) for p in getattr(runner, "cli_inputs", ()) or ())
    if len(inputs) != 3 or len({os.path.dirname(p) for p in inputs}) != 1:
        raise _refused("이번 호출의 Gemini 정책·설정·무시 파일이 없음")
    policy, settings, _ignore = inputs
    named = [command[i + 1] for i, arg in enumerate(command[:-1]) if arg == "--admin-policy"]
    joined = [arg for arg in command if str(arg).startswith("--admin-policy=")]
    probe = [str(arg) for arg in command[1:]] == ["--help"]  # the check names no policy, nothing else does
    if joined or named != ([] if probe else [policy]) or env.get("GEMINI_CLI_SYSTEM_SETTINGS_PATH") != settings:
        raise _refused("Gemini 실행이 이번 호출의 정책·설정 파일을 가리키지 않음")
    if why := rules.home_problem(home):  # checked before anything in it is looked at or removed
        raise _refused(why)
    why = rules.gemini_login_problem(home)
    if why:
        rules.gemini_quarantine(home)
        raise _refused(why)
    readable = [str(p) for p in getattr(runner, "read_only_dirs", []) if os.path.exists(p)] + list(inputs)
    spec = maker(True, runner.timeout_seconds, app_home=home, readable=readable, app_tool="gemini")
    return dict(env, **GEMINI_OFF), spec


def isolated_failure(failure, provider="claude_cli"):
    """The same failure (kind and code kept), saying it ran isolated and what to do. A Gemini
    DomainError of its own (a login it judged after the run) is said the same way, code kept."""
    if provider == "gemini_cli":
        said = ISOLATED_FAILURE.format(login=GEMINI_HOME)
    else:
        said = ISOLATED_FAILURE.format(login=KEYCHAIN if getattr(failure, "kind", "") == "login" else "")
    if isinstance(failure, RunnerFailure):
        return RunnerFailure(failure.code, str(failure) + said, failure.kind, failure.name)
    return DomainError(failure.code, str(failure) + said)


def check_after(runner) -> None:
    """After an isolated run: a login file it turned into a link (or a hard link) is removed and
    the step stops, before any unisolated run of that tool (auth status, Studio) could follow it.
    Gemini: its login and settings files and the .gemini folder they are in."""
    home, tool = getattr(runner, "cli_home", ""), getattr(runner, "cli_tool", "claude")
    gemini = tool == "gemini"
    if home and (moved := rules.home_problem(home)):  # nothing removed through a home made a link
        raise CliSandboxRefused(LINKED.format(path=moved, tool=TOOL_NAMES.get(tool, tool)))
    found = (rules.gemini_login_problem(home) if gemini else rules.login_problem(home)) if home else ""
    if found:
        rules.gemini_quarantine(home) if gemini else rules.quarantine(home)
        raise CliSandboxRefused(LINKED.format(path=found, tool=TOOL_NAMES.get(tool, tool)))
