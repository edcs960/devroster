"""Isolated execution of project code that DevRoster runs itself (T-60, audit #3).

Verification gates (the final gate and DAG verification nodes) and the check commands a role
calls during a step run project code (tests, builds, the AI-written code they import) with the
user's own rights: the home folder's secrets, DevRoster's state and the network were reachable.

Here each such command is wrapped:

- macOS: ``sandbox-exec -p <profile>`` with every path passed by ``-D`` (never spliced into the
  profile text). The profile language has no public documentation and the tool is marked
  deprecated; the rules below follow what was measured on macOS 26 (docs/architecture.md §11).
- Linux: ``bwrap`` (bubblewrap) with a read-only view of what must not change, the secrets hidden
  and only this task's worktree writable again; a private network namespace unless the command
  is allowed the network.
- Windows: no isolation (D11). ``prefer`` runs as before and says so; ``require`` refuses.

The mode comes from the approved snapshot (``verification.sandbox``): ``off``, ``prefer`` or
``require``. A snapshot without the key (approved before this existed) runs as before (``off``).
"""

from __future__ import annotations

import dataclasses
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
from dataclasses import asdict, dataclass, field
from pathlib import Path

from agent_dev.adapters import sandbox_cache_use, sandbox_cli_home, sandbox_env, sandbox_ipc
from agent_dev.adapters.sandbox_paths import (
    NOTE_LINUX_NETWORK,
    NOTE_USER_TMP,
    cli_places,
    missing_guards,
    pins,
    protect,
    reopen_temporary,
    secret_links,
    secret_targets,
    under,
    worktree_problem,
)
from agent_dev.domain.errors import DomainError, ErrorCode

MODES = ("off", "prefer", "require")
DEFAULT_MODE = "prefer"
RETRY_AFTER = 30.0  # a failed availability probe is tried again after this (os_vault pattern)
PROBE_TIMEOUT = 5
SANDBOX_EXEC = "/usr/bin/sandbox-exec"
MDNS = sandbox_ipc.MDNS
# Writing these runs code outside the sandbox later (shell start-up, Git, autostart, PATH).
AUTOSTART = (
    ".bashrc", ".bash_profile", ".profile", ".zshrc", ".zprofile", ".zshenv", ".zlogin",
    ".config/fish", ".gitconfig", ".config/git", ".local/bin", "bin",
    "Library/LaunchAgents", ".config/autostart", ".config/systemd/user", ".config/environment.d",
)  # fmt: skip
# Docker sockets: reaching one is the host's full rights (default places; links resolved too).
DOCKER_SOCKETS = (
    "/var/run/docker.sock", "~/.docker/run/docker.sock", "~/.colima/default/docker.sock",
    "~/.orbstack/run/docker.sock", "~/.rd/docker.sock",
)  # fmt: skip

UNAVAILABLE_WINDOWS = "Windows에서는 격리 실행을 지원하지 않습니다"
UNAVAILABLE_OTHER = "이 운영체제에서는 격리 실행을 지원하지 않습니다"
NO_BWRAP = (
    "이 컴퓨터에 bubblewrap(bwrap)이 없습니다 — 배포판 패키지 관리자로 bubblewrap을 설치하면 "
    "다음 검증부터 격리됩니다"
)
REQUIRED = (
    "이 프로젝트는 검증 격리를 '필수'로 승인했지만 이 컴퓨터에서 격리 실행을 쓸 수 없습니다({reason}). "
    "Linux는 bubblewrap을 설치한 뒤 다시 검증하세요(30초 뒤 다시 확인합니다). Windows이거나 설치할 수 "
    "없으면 프로젝트 설정 > 개발·검증에서 검증 격리를 '우선 사용'으로 바꾸고 새로 승인한 작업에서 실행하세요."
)
CHECK_REFUSED = (
    "격리 실행을 쓸 수 없어 확인 명령을 실행하지 않았습니다. 단계가 끝난 뒤 DevRoster 검증이 같은 규칙으로 처리합니다."
)
BLOCKED_HINT = (
    "격리 실행에서 막힌 접근(파일 쓰기·네트워크)이 원인일 수 있습니다. 격리 실행은 홈 폴더와 정해 둔 위치에 "
    "쓰지 못하고, 도구 캐시는 DevRoster가 프로젝트별 폴더로 돌립니다. 홈에 직접 쓰는 테스트는 임시 폴더를 쓰게 "
    "바꾸고, xcodebuild는 -derivedDataPath, SwiftPM은 --cache-path를 작업 폴더 안으로 지정하세요. macOS에서는 폴더·"
    "소켓을 작업 폴더·캐시·임시 폴더 안에서만 만들 수 있으니 /tmp 경로를 직접 쓰지 말고 TMPDIR을 쓰세요. 이 컴퓨터에서 "
    "실행 중인 다른 프로그램(소켓·디버그 포트)과 시스템 서비스(앱 열기·클립보드 등)에는 닿지 못할 수 있습니다. "
    "네트워크가 필요한 명령이면 설정에서 그 명령의 '네트워크 허용'을 켜세요."
)
OFFLINE_HINT = (
    "네트워크가 막힌 격리 실행에서 받을 패키지가 프로젝트 캐시에 없었을 수 있습니다. 설정 > 개발·검증에서 이 "
    "명령의 '네트워크 허용'을 켜고 한 번 실행해 캐시를 채운 뒤 다시 끄세요. 내 컴퓨터의 도구 캐시가 그 뒤 "
    "채워졌다면 프로젝트 격리 캐시를 비우면(devroster worktree cache-clear --apply) 다음 실행 때 다시 복사합니다."
)
_OFFLINE_SIGNS = ("network was disabled", "failed to lookup address", "ENOTCACHED", "ENOTFOUND", "EAI_AGAIN",
                  "--offline was specified", "failed to download", "No cached version", "dial tcp: lookup",
                  "module lookup disabled", "Failed to establish a new connection")  # fmt: skip
_BLOCKED_SIGNS = ("Operation not permitted", "EPERM", "Name or service not known",
                  "nodename nor servname", "Temporary failure in name resolution", "Read-only file system")  # fmt: skip


class SandboxUnavailable(DomainError):
    """``require`` could not be honoured on this computer: nothing ran (never exit 126)."""

    def __init__(self, reason: str, message: str = REQUIRED):
        super().__init__(ErrorCode.CAPABILITY_UNAVAILABLE, message.format(reason=reason))


REFUSED_CACHE = (
    "프로젝트 격리 캐시 폴더가 처음 만든 상태와 달라 실행하지 않았습니다({reason}). 프로젝트 격리 캐시를 "
    "비운 뒤 다시 실행하세요."
)
REFUSED = (
    "격리 실행을 시작하지 않았습니다({reason}). 격리 설정과 관계없이 명령을 실행하지 않습니다. 작업 폴더가 "
    "바뀌었다면 작업을 취소하고 새로 실행하고, 홈 폴더·보호 위치와 작업 폴더가 겹치면 작업 폴더 위치를 바꾸세요."
)
CACHE_FAILED = (
    "프로젝트 격리 캐시 폴더를 준비하지 못해 실행하지 않았습니다({reason}). 디스크 공간과 권한을 확인한 뒤 다시 "
    "실행하세요."
)


@dataclass(frozen=True)
class Spec:
    """What one isolated command may do. Paths are real paths (macOS /tmp is /private/tmp)."""

    mode: str = "off"
    network: bool = False
    writable: tuple = ()
    protected_write: tuple = ()
    protected_read: tuple = ()  # neither read nor written (secrets)
    content_read: tuple = ()  # contents not read (macOS file-read-data), never written either
    cpu_seconds: int | None = None
    kind: str = "gate"
    docker: tuple = field(default=())
    read_only: bool = False  # nothing written anywhere (a scanner of a staged copy, T-63)
    pinned: tuple = ()  # may not be renamed, removed or replaced (folders above protected paths, links)
    refused: str = ""  # why this command may not run at all (a worktree that changed, T-108)
    home: tuple = ()  # not written (T-108); the first is the one the tools' own settings are read from
    cache: str = ""  # this project's tool caches (written), under cache_root (not written)
    cache_root: str = ""
    reopen: tuple = ()  # written again inside the home: the temporary folder when it is there
    user_tmp: str = ""  # macOS: the folder of the user's temporary folders (T-110)
    tmp_root: str = ""  # macOS: the folder of each project's temporary folder (not written)
    tmp: str = ""  # macOS: this project's temporary folder (TMPDIR; written)
    # T-73 (kind "cli"): an AI CLI's own home inside the protected CLI folder, read and written
    # again (its login refreshes there); the files DevRoster put in it are not written; `readable`
    # are protected places read again, never written (settings, approved skills). With `app_own`
    # (this task's session folder) the home is narrowed and `app_hidden` hidden (sandbox_cli_home).
    app_home: str = ""
    app_kept: tuple = ()
    readable: tuple = ()
    app_own: str = ""
    app_hidden: tuple = ()
    app_tool: str = ""  # "gemini": the home read only, `app_read` its files (T-73 1c)
    app_read: tuple = ()
    notes: tuple = ()  # what was left out and why, said with the evidence (T-111)

    def to_json(self) -> dict:
        return asdict(self)

    @classmethod
    def from_json(cls, value) -> Spec:
        if not isinstance(value, dict):
            return cls()
        known = {k: value[k] for k in cls.__dataclass_fields__ if k in value}
        for key in ("writable", "protected_write", "protected_read", "content_read", "docker", "pinned", "home",
                    "reopen", "app_kept", "readable", "app_hidden", "app_read", "notes"):  # fmt: skip
            if key in known:
                known[key] = tuple(str(p) for p in known[key])
        return cls(**known)


@dataclass(frozen=True)
class Wrapped:
    argv: list
    isolation: dict
    held: sandbox_cache_use.Hold | None = None  # the project cache held in use until release()

    @property
    def fds(self) -> tuple:
        """For the supervisor that ends the command: the cache held until the command is gone."""
        return sandbox_cache_use.fds(self.held)

    def release(self) -> None:
        """Once the command and what it started are gone: a clear may remove the cache again."""
        if self.held is not None:
            self.held.close()


# ---- settings and snapshot (D-29) -------------------------------------------------------------


def _invalid(message):
    raise DomainError(ErrorCode.INVALID_INPUT, message)


def check_mode(value) -> str:
    if value not in MODES:
        _invalid("검증 격리는 '우선 사용(prefer)', '필수(require)', '끔(off)' 중 하나여야 합니다.")
    return value


def check_profile(profile) -> None:
    """A profile from the database or the CLI is checked like one the setup screen saved."""
    verification = (profile or {}).get("verification") if isinstance(profile, dict) else None
    if verification is None:
        return
    if not isinstance(verification, dict):
        _invalid("프로필의 verification 형식이 올바르지 않아 승인할 수 없습니다.")
    if "sandbox" in verification:
        check_mode(verification["sandbox"])
    commands = verification.get("commands", [])
    if not isinstance(commands, list):
        _invalid("프로필의 검증 명령 목록 형식이 올바르지 않아 승인할 수 없습니다.")
    for item in commands:
        if isinstance(item, dict) and "network" in item and not isinstance(item["network"], bool):
            _invalid("검증 명령의 '네트워크 허용'은 참/거짓이어야 합니다.")


def check_override(override) -> None:
    """A task's config_override never changes isolation (plan items and quick fixes may carry
    AI-written content): no verification that is not a mapping, no sandbox, no network."""
    if not isinstance(override, dict) or "verification" not in override:
        return
    verification = override["verification"]
    if not isinstance(verification, dict):
        _invalid("작업별 설정으로 검증 설정 전체를 바꿀 수 없습니다.")
    if "sandbox" in verification:
        _invalid("작업별 설정으로 검증 격리를 바꿀 수 없습니다.")
    commands = verification.get("commands")
    if commands is None:
        return
    if not isinstance(commands, list) or any(not isinstance(item, dict) for item in commands):
        _invalid("작업별 설정의 검증 명령 목록 형식이 올바르지 않습니다.")
    if any("network" in item for item in commands):
        _invalid("작업별 설정으로 검증 명령의 네트워크 허용을 바꿀 수 없습니다.")


def read_settings(profile, value) -> None:
    """The setup screen's verification scope and isolation, read from the saved profile."""
    verification = (profile or {}).get("verification") or {}
    value["verification_scope"] = verification.get("scope", "all")
    value["verification_sandbox"] = verification.get("sandbox", DEFAULT_MODE)


def save_settings(value, result, scopes) -> None:
    """Defaults are not stored, so existing profiles keep their bytes and digest."""
    scope = value.get("verification_scope", "all")
    if scope not in scopes:
        _invalid("검증 범위를 확인해주세요.")
    value["verification_scope"] = scope
    if scope != "all":
        result["verification"]["scope"] = scope
    mode = check_mode(value.get("verification_sandbox", DEFAULT_MODE))
    value["verification_sandbox"] = mode
    if mode != DEFAULT_MODE:
        result["verification"]["sandbox"] = mode


def network_field(command) -> dict:
    """A verification command's "network allowed" (stored only when on)."""
    value = command.get("network", False)
    if not isinstance(value, bool):
        _invalid("검증 명령의 '네트워크 허용'은 참/거짓이어야 합니다.")
    return {"network": True} if value else {}


def snapshot_verification(verification: dict) -> dict:
    """What the approved snapshot records: the mode always written out, the CPU limit on."""
    value = dict(verification or {})
    value["sandbox"] = check_mode(value.get("sandbox", DEFAULT_MODE))
    value["cpu_limit"] = True
    return value


def mode_of(resolved) -> str:
    """A snapshot approved before isolation existed has no key: it runs as it was approved."""
    verification = (resolved or {}).get("verification") or {}
    return verification.get("sandbox", "off") if isinstance(verification, dict) else "off"


# ---- which paths ------------------------------------------------------------------------------


def _real(path) -> str:
    return str(Path(path).expanduser().resolve())


def _uniq(paths) -> tuple:
    return tuple(dict.fromkeys(_real(p) for p in paths if p))


def spec_for(resolved, *, bindings, locations=None, db_path=None, kind="gate", network=False, timeout=900,
             home=None, management=None, default_home=None, extra_write=(), environ=None, passwd_home=None,
             tempdir=None, memo=None, user_tmp=None, app_home=None, app_kept=(), readable=(), app_own=None, app_tool="") -> Spec:  # fmt: skip
    """The isolation of one command of this task (§4.3). ``locations`` may be None (unknown)."""
    from agent_dev.domain.sensitive_paths import HOME_SECRET_FILES, HOME_SECRET_PATHS

    mode = mode_of(resolved)
    if mode not in MODES:
        mode = "require"  # an unreadable value never turns isolation off
    home = Path(home) if home else Path.home()
    if management is None or default_home is None:
        from agent_dev.core.storage_locations import default_app_home, management_root

        management = management if management is not None else management_root()
        default_home = default_home if default_home is not None else default_app_home()
    management = Path(management)
    read = [home / item for item in HOME_SECRET_PATHS] + [home / item for item in HOME_SECRET_FILES]
    read += [management / "cli", management / "credentials"]
    user_tmp = sandbox_ipc.user_tmp() if user_tmp is None else user_tmp
    notes = ([NOTE_USER_TMP] if sys.platform == "darwin" and not user_tmp else []) + ([NOTE_LINUX_NETWORK] if network and sys.platform.startswith("linux") else [])  # fmt: skip
    read += sandbox_ipc.key_places(home, user_tmp)
    content = [management]
    write = [management, default_home]
    if locations is not None:
        read += [locations.environment_file, locations.oauth_dir]
        content += [locations.config_root]
        write += [locations.config_root, locations.worktree_root, locations.state_db.parent]
    if db_path:
        content.append(Path(db_path).parent)
        write.append(Path(db_path).parent)
    for binding in (bindings or {}).values():
        write += [binding.get("path"), binding.get("common_dir")]
    write += [home / item for item in AUTOSTART]
    write += list(extra_write)
    linked = secret_links(home, [name for name in HOME_SECRET_PATHS if name not in HOME_SECRET_FILES])
    limits = (resolved or {}).get("verification") or {}
    cpu = None
    if isinstance(limits, dict) and limits.get("cpu_limit") and kind not in ("preview", "cli"):
        cpu = max(1, int(timeout)) * (os.cpu_count() or 1)
    sockets = [home / p[2:] if p.startswith("~/") else Path(p) for p in DOCKER_SOCKETS]
    docker = tuple(dict.fromkeys([_real(p) for p in sockets] + [str(p) for p in sockets]))
    links: list = []
    worktrees = [b.get("worktree") for b in (bindings or {}).values() if b.get("worktree")]
    keep = [home, *worktrees]
    homes = sandbox_env.homes(home, passwd_home)
    temporary = os.path.realpath(tempdir or tempfile.gettempdir())
    anchor = locations.config_root if locations is not None else next(
        (b.get("path") for b in (bindings or {}).values() if b.get("path")), None)  # fmt: skip
    root = _real(sandbox_env.cache_root(home, environ)) if anchor else ""
    cache = os.path.join(root, sandbox_env.cache_key(anchor)) if anchor else ""
    sources = [b.get("path") for b in (bindings or {}).values() if b.get("path")]
    tmp_root = sandbox_ipc.tmp_root(environ) if cache else ""
    tmp = os.path.join(tmp_root, os.path.basename(cache)) if tmp_root else ""
    write += sandbox_env.outside_home(homes, environ, sources, keep=(temporary, cache, tmp))
    memo = {} if memo is None else memo  # a task's commands look at the home's links once (N-3)
    if "outbound" not in memo:
        memo["outbound"] = sandbox_env.outbound(homes, Path(home), environ, keep=(*worktrees, cache, temporary, tmp))
    write += list(memo["outbound"])
    targets, wide = secret_targets(linked, links, keep, home)
    # The caches' locks and records: never taken or read from inside (another project held up, T-111).
    read, notes = read + targets + ([os.path.join(root, d) for d in (sandbox_env.LOCKS, sandbox_env.STATE)] if root else []), notes + wide
    protected_read, content_read = protect(read, links), protect(content, links)
    protected_write = protect(write, links)
    worktree_root = locations.worktree_root if locations is not None else None
    refused = next((f"{w}: {why}" for w in worktrees if (why := worktree_problem(w, worktree_root))), "")
    if cache and not refused and (why := worktree_problem(cache, root)):
        refused = f"{cache}: {why}"
    writable = _uniq(worktrees)
    inside = [p for p in protected_read + content_read + protected_write
              if any(Path(p).is_relative_to(w) and p != w for w in writable)]  # fmt: skip
    if inside and not refused:
        refused = f"보호할 위치가 작업 폴더 안에 있음: {inside[0]}"
    opened = [p for p in (*writable, cache) if p]
    if not refused and any(h == "/" or any(Path(h).is_relative_to(o) for o in opened) for h in homes):
        refused = "홈 폴더가 / 이거나 작업 폴더·캐시 폴더 안에 있음"  # the folders opened again would open it
    # A temporary folder inside the home is written again, unless a link on its way could have been
    # put there from inside (moved away and replaced, it would open whatever the link points at).
    reopen, why_tmp = reopen_temporary(temporary, tempdir or tempfile.gettempdir(), homes)
    notes += [why_tmp] if why_tmp else []
    app, app_kept, readable, why = cli_places(management, app_home, app_kept, readable, protected_read,
                                              opened=(*writable, *reopen, cache, tmp))  # fmt: skip
    # app_own None: the whole home (1a). Given, even empty (a name too long to know), it is checked:
    # an empty one is refused, never the whole home opened instead.
    own, app_hidden, why_own = (sandbox_cli_home.places(app_home, app, app_own, app_kept) if app and app_own is not None
                                else ("", (), ""))  # fmt: skip
    app_read, why_tool = ((), f"{app_tool}: 모르는 AI CLI") if app_tool not in sandbox_cli_home.TOOLS else ((), "")
    if app and app_tool == "gemini":
        app_read, why_tool = sandbox_cli_home.gemini_reads(app_home, app) if app_own is None else ((), "Gemini는 세션 폴더 없이 실행")
    if app and app_tool == "gemini" and NOTE_USER_TMP in notes:  # its IDE token would not be protected
        why_tool = why_tool or "사용자 임시 폴더 위치를 알지 못해 Gemini IDE 연동 토큰을 보호할 수 없음"
    refused = refused or why or why_own or why_tool
    return Spec(
        mode=mode, network=bool(network), kind=kind, cpu_seconds=cpu, docker=docker, writable=writable,
        protected_read=protected_read, content_read=content_read, protected_write=protected_write,
        pinned=pins(protected_read + content_read + protected_write + ((root,) if root else ()), links),
        refused=refused,
        home=homes, cache=cache, cache_root=root, reopen=reopen, tmp_root=tmp_root, tmp=tmp,
        user_tmp=user_tmp, notes=tuple(dict.fromkeys(notes)),
        app_home=app, app_kept=app_kept, readable=readable, app_own=own, app_hidden=app_hidden,
        app_tool=app_tool if app else "", app_read=app_read,
    )  # fmt: skip


def spec_maker(repository, config_root, resolved, bindings, *, kind="gate", extra_write=()):
    """spec(network, timeout) for this task's commands (the workspace paths read once)."""
    locations = None
    if config_root:
        from agent_dev.adapters.workspace_locator import settings_root, workspace_locations

        try:  # a legacy layout's project folder resolves to its engine folder: one cache key for all (T-111)
            locations = workspace_locations(settings_root(Path(config_root)))
        except (DomainError, OSError):
            locations = None  # the management folder and the bindings are still protected
    db_path = getattr(getattr(repository, "db", None), "path", None)
    memo: dict = {}

    def spec(network, timeout, **cli):  # cli: app_home, app_own, readable (T-73)
        return spec_for(
            resolved, bindings=bindings, locations=locations, db_path=db_path, kind=kind,
            network=network, timeout=timeout, extra_write=extra_write, memo=memo, **cli,
        )  # fmt: skip

    return spec


def project_checks(resolved, repository=None, config_root=None):
    """The approved verification commands bound to the task worktrees, for check_server, each
    with the isolation it runs under (the check folder is added when it is made)."""
    bindings = resolved.get("repositories", {})
    sandbox = spec_maker(repository, config_root, resolved, bindings, kind="check")
    checks = []
    for item in resolved.get("verification", {}).get("commands", []):
        binding = bindings.get(item.get("repository"))
        command = item.get("command")
        if not binding or not isinstance(command, list) or not command:
            continue
        root = Path(binding["worktree"]).resolve()
        cwd = (root / item.get("cwd", ".")).resolve()
        if not cwd.is_relative_to(root):
            continue
        timeout = int(item.get("timeout_seconds", 900))
        checks.append(
            {
                "name": item["name"],
                "command": command,
                "cwd": str(cwd),
                "timeout": timeout,
                # Names only: the values reach check_server through the runner's environment.
                "environment_keys": list(resolved.get("environment_keys", [])),
                "sandbox": sandbox(item.get("network") is True, timeout).to_json(),
            }
        )
    return checks


def with_write_blocked(value, folder) -> dict:
    """A serialized spec that also may not write ``folder`` (the check server's own files)."""
    spec = Spec.from_json(value)
    links: list = []
    added = protect([folder], links)
    pinned = tuple(dict.fromkeys(spec.pinned + pins(added, links)))  # the folders above it too (T-108)
    return Spec(**{**spec.to_json(), "protected_write": spec.protected_write + added, "pinned": pinned}).to_json()


# ---- the rules --------------------------------------------------------------------------------


def darwin_profile(spec: Spec) -> tuple[str, dict]:
    """(profile text, -D parameters). Later rules win among rules of the same operations
    (measured): denials first, this task's folders opened again, then fixed in place; then what
    the command may reach outside its files (sandbox_ipc, T-110)."""
    params: dict = {}
    counters: dict = {}

    def group(prefix, paths, kind="subpath"):
        names = []
        for path in paths:
            index = counters.get(prefix, 0)
            counters[prefix] = index + 1
            name = f"{prefix}{index}"
            params[name] = path
            names.append(f'(param "{name}")' if kind == "param-only" else f'({kind} (param "{name}"))')
        return " ".join(names)

    opened = (*spec.writable, *((spec.cache,) if spec.cache else ()), *spec.reopen, *((spec.tmp,) if spec.tmp else ()))
    lines = ["(version 1)", "(allow default)", *sandbox_ipc.darwin_head(spec, group, opened)]
    if spec.protected_read:
        lines.append(f"(deny file-read* file-write* {group('R', spec.protected_read)})")
    if spec.content_read:
        lines.append(f"(deny file-read-data {group('C', spec.content_read)})")
    if spec.protected_write:
        lines.append(f"(deny file-write* {group('W', spec.protected_write)})")
    if spec.home and not spec.read_only:  # T-108: nothing written in the home but what is opened below
        lines.append(f"(deny file-write* {group('H', spec.home + ((spec.cache_root,) if spec.cache_root else ()))})")
    if spec.pinned:
        lines.append(f"(deny {sandbox_ipc.PIN_OPS} {group('P', spec.pinned, 'literal')})")
    lines += sandbox_ipc.darwin_before_reopen(spec, group)
    if spec.read_only:
        lines.append("(deny file-write*)")  # last of the file rules: no folder is opened again
    elif opened:
        # A local layout keeps the worktree under .agent-dev (contents denied above): read it again.
        lines.append(f"(allow file-read-data file-write* {group('T', opened)})")
        # The worktree and the cache folder stay where they are: moved away and replaced by a link,
        # the next command's would be wherever the link points (measured, T-108). Inside they are
        # open, but for the read-only links to the user's own tool settings.
        tmp = (spec.tmp, spec.tmp_root) if spec.tmp else ()
        fixed = (*spec.writable, *spec.reopen, *_cache_fixed(spec), *tmp)
        lines.append(f"(deny {sandbox_ipc.PIN_OPS} {group('L', fixed, 'literal')})")
        # A protected place inside a folder opened again (the check server's files in a temporary
        # folder that is in the home) is denied again after it: later rules win.
        again = (*spec.reopen, *((spec.cache,) if spec.cache else ()))
        secret = tuple(p for p in spec.protected_read if any(under(p, o) for o in again))
        kept = tuple(p for p in spec.protected_write + spec.content_read if any(under(p, o) for o in again))
        if secret:
            lines.append(f"(deny file-read* file-write* {group('S', secret)})")
        if kept:
            lines.append(f"(deny file-write* {group('K', kept)})")
    lines += sandbox_cli_home.darwin(spec, group)
    lines.append('(deny mach-lookup (global-name "com.apple.SecurityServer") (global-name "com.apple.securityd.xpc"))')
    lines += sandbox_ipc.darwin_tail(spec, group)
    return "\n".join(lines) + "\n", params


def _cache_fixed(spec: Spec) -> tuple:
    if not spec.cache:
        return ()
    return (spec.cache, *(os.path.join(spec.cache, folder) for folder in sandbox_env.READ_LINKS),
            *sandbox_env.link_paths(spec.cache))  # fmt: skip


def _runtime_dirs(environ, uid) -> list:
    found = []
    xdg = environ.get("XDG_RUNTIME_DIR")
    if xdg and os.path.isdir(xdg):
        found.append(os.path.realpath(xdg))
    if uid is not None and os.path.isdir(f"/run/user/{uid}"):
        found.append(os.path.realpath(f"/run/user/{uid}"))
    return list(dict.fromkeys(found))


_AUTO = object()


def bwrap_args(spec: Spec, *, environ=None, uid=_AUTO) -> list:
    """bwrap options in the order they apply: read-only views, secrets hidden, the session bus
    and Docker hidden, this task's worktree writable again (filesystem options apply in order)."""
    environ = os.environ if environ is None else environ
    if uid is _AUTO:
        uid = os.getuid() if hasattr(os, "getuid") else None
    args = ["--die-with-parent", "--new-session", "--unshare-pid"]
    if not spec.network:
        args.append("--unshare-net")
    if spec.read_only:
        args += ["--ro-bind", "/", "/", "--dev", "/dev", "--proc", "/proc"]
    else:
        args += ["--dev-bind", "/", "/", "--proc", "/proc"]
    mounts: dict = {}  # one operation per path (T-108)

    def mount(path, *operation):
        mounts.setdefault(path, list(operation))

    args += sandbox_ipc.linux_args(spec, mount)  # T-110

    for path in spec.protected_read:
        if os.path.isdir(path):
            mount(path, "--tmpfs", path)
        elif os.path.exists(path):
            mount(path, "--ro-bind-try", "/dev/null", path)
    for path in spec.protected_write + spec.content_read + (() if spec.read_only else spec.home):
        if os.path.exists(path):
            mount(path, "--ro-bind-try", path, path)
    if spec.cache_root and not spec.read_only:
        mount(spec.cache_root, "--ro-bind-try", spec.cache_root, spec.cache_root)
    for path in _runtime_dirs(environ, uid):
        mount(path, "--tmpfs", path)
    for path in (os.path.realpath(p) for p in spec.docker):
        if os.path.exists(path) and not os.path.isdir(path):
            mount(path, "--ro-bind-try", "/dev/null", path)
    made = (*spec.writable, *spec.reopen, spec.cache, spec.tmp, spec.app_home)  # last: never in place of a hiding
    for folder in () if spec.read_only else missing_guards(spec.protected_read + spec.protected_write, made, spec.home, list(mounts)):
        mount(folder, "--ro-bind-try", folder, folder)
    hidden = [path for path, operation in mounts.items() if operation[0] == "--tmpfs"]
    covered = list(mounts)
    opened = (*spec.writable, *spec.reopen, *((spec.cache,) if spec.cache else ()))
    for path in () if spec.read_only else spec.pinned:
        # A link cannot be bound: the folder holding it is made read-only instead, unless that folder
        # holds what this command writes (Z1b).
        folder = os.path.dirname(path)
        if (os.path.islink(path) and len(Path(folder).parts) > 2 and not any(under(folder, c) for c in covered)
                and not any(under(o, folder) for o in opened)):  # fmt: skip
            mount(folder, "--ro-bind-try", folder, folder)
    covered = list(mounts)
    for path in () if spec.read_only else spec.pinned:  # read-only: nothing is bound writable
        # A folder above a protected path becomes a mount point (renaming it fails). One inside a
        # read-only view is already fixed, and binding it again would make it writable.
        if os.path.isdir(path) and not os.path.islink(path) and not any(under(path, c) for c in covered):
            mount(path, "--bind-try", path, path)
    for path in () if spec.read_only else (*spec.writable, *spec.reopen):
        mount(path, "--bind-try", path, path)  # a missing folder is skipped (bwrap would not start)
    if spec.cache and not spec.read_only:
        mount(spec.cache, "--bind-try", spec.cache, spec.cache)
        for folder in sandbox_env.READ_LINKS:  # mount points: not renamed or replaced from inside
            mount(os.path.join(spec.cache, folder), "--bind-try", *[os.path.join(spec.cache, folder)] * 2)
        home = Path(spec.home[0]) if spec.home else Path.home()
        for link in sandbox_env.link_paths(spec.cache):  # the user's own settings, read-only
            source = sandbox_env.link_source(home, link)
            if not source.exists():
                source = Path(spec.cache_root) / sandbox_env.EMPTY if os.path.isdir(link) else Path("/dev/null")
            mount(link, "--ro-bind-try", str(source), link)
    again: list = []  # T-73: the CLI's own home brought back under the hidden CLI folder
    sandbox_cli_home.linux(spec, mounts, again)
    # Shallower first: a later mount must never sit above an earlier one, or it would bring the
    # host's folder back over it (H4). Equal depths keep the order above.
    # Nothing else is bound under a hidden secret folder: the bind would bring the host's files back.
    ordered = sorted((p for p in mounts if p in again or not any(p != h and under(p, h) for h in hidden)),
                     key=lambda p: len(Path(p).parts))  # fmt: skip
    return args + [part for path in ordered for part in mounts[path]] + sandbox_cli_home.linux_after(spec, hidden)


# ---- availability -----------------------------------------------------------------------------

_cache: dict = {}


def _probe(argv) -> str | None:
    """None when the probe ran, else the first line of why not."""
    try:
        done = subprocess.run(argv, capture_output=True, timeout=PROBE_TIMEOUT, check=False,
                              stdin=subprocess.DEVNULL)  # fmt: skip
    except subprocess.TimeoutExpired:
        return "격리 확인이 시간 안에 끝나지 않았습니다"
    except OSError as exc:
        return str(exc)
    if done.returncode == 0:
        return None
    first = (done.stderr or b"").decode("utf-8", errors="replace").strip().splitlines()
    return first[0] if first else f"종료 코드 {done.returncode}"


def _detect(platform) -> tuple:
    if platform == "darwin":
        if not os.path.exists(SANDBOX_EXEC):
            return None, "macOS 격리(sandbox-exec)를 찾지 못했습니다"
        why = _probe([SANDBOX_EXEC, "-p", "(version 1)(allow default)", "/usr/bin/true"])
        return ("sandbox-exec", "") if why is None else (None, f"macOS 격리(sandbox-exec)를 시작하지 못했습니다: {why}")
    if platform.startswith("linux"):
        tool = shutil.which("bwrap")
        if not tool:
            return None, NO_BWRAP
        why = _probe([tool, "--die-with-parent", "--new-session", "--unshare-pid", "--unshare-net",
                      "--dev-bind", "/", "/", "--proc", "/proc", "--", sys.executable, "-c", "pass"])  # fmt: skip
        if why is None:
            return "bwrap", ""
        return None, f"bwrap을 실행할 수 없습니다(사용자 이름공간이 막혀 있을 수 있습니다): {why}"
    if platform in ("win32", "cygwin") or os.name == "nt":
        return None, UNAVAILABLE_WINDOWS
    return None, UNAVAILABLE_OTHER


def available(*, platform=None, clock=time.monotonic) -> tuple:
    """(tool or None, reason). Success is kept for the process; a failure for RETRY_AFTER."""
    platform = platform or sys.platform
    now = clock()
    cached = _cache.get(platform)
    if cached and (cached[0] is not None or now - cached[2] < RETRY_AFTER):
        return cached[0], cached[1]
    tool, reason = _detect(platform)
    _cache[platform] = (tool, reason, now)
    return tool, reason


def require_available(spec: Spec) -> None:
    """Before any gate, hook or check runs: a ``require`` that cannot be met stops here."""
    if spec.mode == "off":
        return
    tool, reason = available()
    if tool is None and spec.mode == "require":
        raise SandboxUnavailable(reason)
    if tool is not None:
        _refuse(spec)


# ---- wrapping ---------------------------------------------------------------------------------


def _executable(command, env, cwd) -> str:
    """The program found before wrapping, so a missing one stays the usual exit 127."""
    first = command[0]
    if os.sep in first or (os.altsep and os.altsep in first):
        path = Path(first) if os.path.isabs(first) else Path(cwd) / first
        if path.is_file() and os.access(path, os.X_OK):
            return str(path)
        raise FileNotFoundError(first)
    found = shutil.which(first, path=(env or {}).get("PATH"))
    if not found:
        raise FileNotFoundError(first)
    return found


def _refuse(spec: Spec) -> None:
    """A worktree replaced from inside an earlier command runs nothing, even under ``prefer``."""
    if spec.refused and spec.mode != "off":
        cache = bool(spec.cache) and spec.refused.startswith(spec.cache + ":")
        raise SandboxUnavailable(spec.refused, REFUSED_CACHE if cache else REFUSED)


def wrap(command, spec: Spec, *, env, cwd) -> Wrapped:
    if spec.mode == "off":
        return Wrapped(list(command), {"state": "off"})
    tool, reason = available()
    if tool is None:
        if spec.mode == "require":
            raise SandboxUnavailable(reason)
        return Wrapped(list(command), {"state": "unavailable", "reason": reason})
    _refuse(spec)  # isolation would run: a changed worktree or cache runs nothing
    program = [_executable(command, env, cwd), *command[1:]]
    isolation = {"state": "isolated", "tool": tool, "network": spec.network, **({"notes": list(spec.notes)} if spec.notes else {})}
    # The project cache held in use from before it is prepared until the caller releases it (the
    # command ended): a clear never removes it, or the temporary folder, under a command (T-111).
    held = _hold(spec)
    try:
        spec, values, note = _with_cache(spec, env or {})
        if note:
            isolation["cache"] = note
        if tool == "sandbox-exec":
            profile, params = darwin_profile(spec)
            defines = [part for name, value in params.items() for part in ("-D", f"{name}={value}")]
            argv = [SANDBOX_EXEC, *defines, "-p", profile, *sandbox_env.darwin_prefix(values), *program]
        else:  # the host's own environment decides which runtime folder to hide (the command's is reduced)
            argv = [shutil.which("bwrap") or "bwrap", *bwrap_args(spec), *sandbox_env.bwrap_env(values), "--", *program]
    except BaseException:
        if held is not None:
            held.close()
        raise
    return Wrapped(argv, isolation, held)


def _hold(spec: Spec):
    if not spec.cache or spec.read_only:
        return None
    try:
        return sandbox_cache_use.hold_shared(sandbox_cache_use.lock_path(spec.cache_root, os.path.basename(spec.cache)))
    except OSError as exc:
        raise SandboxUnavailable(f"{sandbox_env.PREPARE_FAILED}: {exc}", CACHE_FAILED) from None


def _with_cache(spec: Spec, env) -> tuple:
    """(spec, variables, note of what was copied in): the project cache made or checked first (outside isolation), the tools
    pointed at it, and a cache location the command's own value named outside the home kept from
    being written (M-1)."""
    if not spec.cache or spec.read_only:
        return spec, {}, ""
    home = Path(spec.home[0]) if spec.home else Path.home()
    why, note = sandbox_env.prepare(spec.cache, home)
    if why:
        failed = why.startswith(sandbox_env.PREPARE_FAILED)
        raise SandboxUnavailable(why, CACHE_FAILED if failed else REFUSED_CACHE)
    if spec.tmp:  # macOS: the project's own temporary folder (sockets are reached only there, T-110)
        why = sandbox_ipc.prepare_tmp(spec.tmp_root, spec.tmp, tmp_state(spec))
        if why:
            raise SandboxUnavailable(why, CACHE_FAILED if "준비하지 못함" in why else REFUSED_CACHE)
    values, elsewhere = sandbox_env.environment(spec.cache, env, home=home, network=spec.network,
                                                keep=(*spec.writable, *spec.reopen))  # fmt: skip
    values.update(sandbox_ipc.darwin_env(spec.tmp, env, keep=spec.writable))
    extra = tuple(p for p in elsewhere if not any(Path(p).is_relative_to(h) for h in spec.home)
                  and not any(Path(w).is_relative_to(p) for w in (*spec.writable, spec.cache)))  # fmt: skip
    if extra:  # the folders above it stay in place too (X3)
        pinned = tuple(dict.fromkeys(spec.pinned + pins(extra, [])))
        spec = dataclasses.replace(spec, protected_write=spec.protected_write + extra, pinned=pinned)
    return spec, values, note


def tmp_state(spec: Spec) -> Path:
    """Where the project's temporary folder is recorded (outside isolation)."""
    return Path(spec.cache_root) / sandbox_env.STATE / f"{os.path.basename(spec.cache)}.tmp.json"


def evidence_line(isolation) -> str:
    """The first evidence line (Korean, shown to the user)."""
    state = (isolation or {}).get("state")
    if state == "isolated":
        tool = "macOS sandbox-exec" if isolation.get("tool") == "sandbox-exec" else "bubblewrap"
        net = "네트워크 허용(이 명령)" if isolation.get("network") else "네트워크 차단"
        cache = f"\n{isolation['cache']}" if isolation.get("cache") else ""
        notes = "".join(f"\n[격리 참고: {note}]" for note in isolation.get("notes", ()))
        return f"[격리 실행: {tool} · {net}]{cache}{notes}"
    if state == "unavailable":
        return f"[격리 없이 실행: {isolation.get('reason')}. 홈 폴더 파일과 네트워크에 접근할 수 있었습니다.]"
    return ""


def with_evidence(evidence: str, isolation, failed: bool) -> str:
    line = evidence_line(isolation)
    if not line:
        return evidence
    text = line + "\n" + evidence
    if failed and isolation.get("state") == "isolated" and any(sign in evidence for sign in _BLOCKED_SIGNS):
        text += "\n" + BLOCKED_HINT
    if failed and isolation.get("state") == "isolated" and not isolation.get("network") and any(
        sign in evidence for sign in _OFFLINE_SIGNS
    ):
        text += "\n" + OFFLINE_HINT
    return text


def spec_json(spec: Spec) -> str:
    return json.dumps(spec.to_json(), sort_keys=True)
