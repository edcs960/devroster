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
import os
import shutil
import sys
import tempfile
import time
from dataclasses import asdict, dataclass, field
from pathlib import Path

from agent_dev.adapters import (
    hard_links,
    local_listeners,
    sandbox_cache_use,
    sandbox_cli_home,
    sandbox_env,
    sandbox_ipc,
    sandbox_settings,
)
from agent_dev.adapters.failure_log import public_text
from agent_dev.adapters.path_overlap import holding, kernel_path, nested, overlap_test, within
from agent_dev.adapters.sandbox_evidence import (  # noqa: F401 - names kept importable from here (T-183)
    BLOCKED_HINT,
    OFFLINE_HINT,
    evidence_line,
    with_evidence,
)
from agent_dev.adapters.sandbox_overlap import (
    AUTOSTART,
    RUNS_FOLDERS,
    cli_early,
    cli_places,
    conflict,
    guards_read,
    reopen_temporary,
    table_of,
)
from agent_dev.adapters.sandbox_paths import (
    NOTE_LINUX_NETWORK,
    NOTE_OTHER_NAME,
    NOTE_USER_TMP,
    NOTE_WIDE_RUN_LINK,
    denied_paths,
    gone_on_way,
    missing_guards,
    other_name,
    other_names,
    pins,
    protect,
    protect_from,
    protect_split,
    secret_links,
    secret_targets,
    too_wide,
    under,
    worktree_problem,
)
from agent_dev.adapters.sandbox_settings import (  # noqa: F401 - names kept importable from here (T-199)
    DEFAULT_MODE,
    MODES,
    check_mode,
    check_override,
    check_profile,
    local_ports_of,
    network_field,
    read_settings,
    save_settings,
    snapshot_verification,
)
from agent_dev.core import ui_ports
from agent_dev.domain import exec_policy
from agent_dev.domain import local_ports as ports_rule
from agent_dev.domain import sensitive_paths as secret_paths
from agent_dev.domain.errors import DomainError, ErrorCode

RETRY_AFTER = 30.0  # a failed availability probe is tried again after this (os_vault pattern)
PROBE_TIMEOUT = 5
SANDBOX_EXEC = "/usr/bin/sandbox-exec"
MDNS = sandbox_ipc.MDNS
# Writing these runs code outside the sandbox later (shell start-up, Git, autostart, PATH).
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


class SandboxUnavailable(DomainError):
    """``require`` could not be honoured on this computer: nothing ran (never exit 126)."""

    def __init__(self, reason: str, message: str = REQUIRED):
        super().__init__(ErrorCode.CAPABILITY_UNAVAILABLE, message.format(reason=reason))


class SandboxRefused(SandboxUnavailable):
    """The rules would open a place they hide (T-198 PR③a): refused before anything runs, saying why."""


REFUSED_CACHE = (
    "프로젝트 격리 캐시 폴더가 처음 만든 상태와 달라 실행하지 않았습니다({reason}). 프로젝트 격리 캐시를 "
    "비운 뒤 다시 실행하세요."
)
REFUSED = (
    "격리 실행을 시작하지 않았습니다({reason}). 격리 설정과 관계없이 명령을 실행하지 않습니다. 작업 폴더가 "
    "바뀌었다면 작업을 취소하고 새로 실행하고, 홈 폴더·보호 위치와 작업 폴더가 겹치면 작업 폴더 위치를 바꾸세요."
)
REFUSED_GUARD = (
    "격리에서 가릴 폴더(화면 실행 키·브라우저 프로필)를 준비하지 못해 실행하지 않았습니다({reason}). 격리 설정과 "
    "관계없이 명령을 실행하지 않습니다. 이유에 나온 폴더가 이 사용자의 폴더(실행 키 폴더는 권한 0700)이고 관리 "
    "폴더와 겹치지 않는지 확인하세요."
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
    cache_only: bool = False  # T-125 (an MCP server): nothing written but its cache and temporary folder
    cache_record: str = ""  # T-125 1b: the workspace's record its cache key is added to (sandbox_env.note_mcp)
    pinned: tuple = ()  # may not be renamed, removed or replaced (folders above protected paths, links)
    refused: str = ""  # why this command may not run at all (a worktree that changed, T-108)
    guard_refused: str = ""  # T-182 D31: a folder below could not be made ready; nothing runs (a scan keeps it)
    guarded: tuple = ()  # T-182 D31: hidden whether or not it exists, made again right before each start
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
    writable_again: tuple = ()  # T-159 (kind "gate"): a run folder's output in the CLI folder, written again
    notes: tuple = ()  # what was left out and why, said with the evidence (T-111)
    ui_ports: tuple = field(default_factory=ui_ports.reserved)  # T-182 D1: screen ports refused (the test block carried)
    local_ports: tuple = ()  # T-199: local TCP ports a command without the network may reach (macOS)
    bind_refused: tuple = ()  # T-199 D15: the ports this task approved for reaching, never served from inside

    def to_json(self) -> dict:
        return asdict(self)

    def __post_init__(self):  # T-125: an MCP server opens only its cache and its own tmp, however the spec was made
        for name, empty in (("writable", ()), ("reopen", ()), ("app_home", ""), ("writable_again", ())) if self.cache_only else ():
            object.__setattr__(self, name, empty)

    @classmethod
    def from_json(cls, value) -> Spec:
        if not isinstance(value, dict):
            return cls()
        known = {k: value[k] for k in cls.__dataclass_fields__ if k in value}
        for key in ("writable", "protected_write", "protected_read", "content_read", "docker", "pinned", "home",
                    "reopen", "app_kept", "readable", "app_hidden", "app_read", "notes", "writable_again", "guarded"):  # fmt: skip
            if key in known:
                known[key] = tuple(str(p) for p in known[key])
        known["ui_ports"] = sandbox_ipc.ui_ports_from_json(known.get("ui_ports"))  # never fewer than this range
        known["local_ports"], known["bind_refused"] = ports_rule.kept(known.get("local_ports"), sandbox_settings.refused_local_ports()), ports_rule.bound(known.get("bind_refused"))  # T-199 S4: never more opened, never fewer refused
        given = known.get("guarded", ())
        known["guarded"] = tuple(p for p in given if os.path.isabs(p) and not os.path.islink(p))
        if len(known["guarded"]) != len(given):  # never silently fewer hidden places
            known["guard_refused"] = known.get("guard_refused") or "가릴 위치가 절대 경로가 아니거나 링크임"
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


# ---- settings and snapshot (D-29): sandbox_settings ----------------------------------------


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
             tempdir=None, memo=None, user_tmp=None, app_home=None, app_kept=(), readable=(), app_own=None, app_tool="", writable_again=(),
             cache_anchor=None, cache_only=False, local_ports=()) -> Spec:  # fmt: skip
    """The isolation of one command of this task (§4.3). ``locations`` may be None (unknown)."""
    mode = mode_of(resolved)
    if mode not in MODES:
        mode = "require"  # an unreadable value never turns isolation off
    home = Path(home) if home else Path.home()
    if management is None or default_home is None:
        from agent_dev.core.storage_locations import default_app_home, management_root

        management = management if management is not None else management_root()
        default_home = default_home if default_home is not None else default_app_home()
    management = Path(management)
    read = [home / item for item in (*secret_paths.HOME_SECRET_PATHS, *secret_paths.HOME_STARTUP_PATHS)]  # T-197: start-up files, history
    cli_at = len(read)  # DevRoster's own CLI folder: it holds the AI CLI homes (T-198 D2, protect_split)
    read += [management / "cli", management / "credentials"]
    user_tmp = sandbox_ipc.user_tmp() if user_tmp is None else user_tmp
    notes = ([NOTE_USER_TMP] if sys.platform == "darwin" and not user_tmp else []) + ([NOTE_LINUX_NETWORK] if network and sys.platform.startswith("linux") else [])  # fmt: skip
    local_ports, port_notes = sandbox_settings.opened_ports(resolved, local_ports, network)  # T-199 (D17: an older approval opens none)
    notes += port_notes
    read += sandbox_ipc.key_places(home, user_tmp)
    guarded = sandbox_ipc.guard_places() if mode != "off" or kind == "cli" else ()  # T-182 D31: made before the paths are pinned (an AI CLI runs require)
    guard_refused = sandbox_ipc.prepare_guards(guarded, management)
    guarded = tuple(dict.fromkeys(os.path.realpath(p) for p in guarded))  # D3: where a linked profile really is (JSON takes no link)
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
    runs_at = set(range(len(write), len(write) + len(AUTOSTART)))  # what runs later: met neither way by a CLI place (D14)
    write += [home / item for item in AUTOSTART]
    write += list(extra_write)
    linked = secret_links(home, [n for n in secret_paths.HOME_SECRET_PATHS if n not in secret_paths.HOME_SECRET_FILES] + sorted(secret_paths.HOME_STARTUP_FOLDERS))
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
    anchor = cache_anchor or (locations.config_root if locations is not None else next(
        (b.get("path") for b in (bindings or {}).values() if b.get("path")), None))  # fmt: skip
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
    run_linked = secret_links(home, RUNS_FOLDERS, descend=lambda target: not too_wide(target, keep))
    run_targets, run_wide = secret_targets(run_linked, links, keep, home, note=NOTE_WIDE_RUN_LINK)
    runs_at |= set(range(len(write), len(write) + len(run_targets)))
    write += run_targets
    targets, wide = secret_targets(linked, links, keep, home, strict=[home / f for f in secret_paths.HOME_STARTUP_FOLDERS], opened=[p for p in (cache, tmp, *cli_early(management, app_home), *(os.path.realpath(os.path.expanduser(p)) for p in readable)) if p])  # as cli_places reads it; a loop is refused there
    # The caches' locks and records: never taken or read from inside (another project held up, T-111).
    read, notes = read + targets + ([os.path.join(root, d) for d in (sandbox_env.LOCKS, sandbox_env.STATE)] if root else []), notes + wide + run_wide
    (protected_read, beyond_cli), content_read = protect_split(read, links, cli_at), protect(content, links)
    protected_write, runs = protect_from(write, links, runs_at.__contains__)
    worktree_root = locations.worktree_root if locations is not None else None
    refused = next((f"{w}: {why}" for w in worktrees if (why := worktree_problem(w, worktree_root))), "")
    if cache and not refused and (why := worktree_problem(cache, root)):
        refused = f"{cache}: {why}"
    refused = refused or gone_on_way(links)
    writable = _uniq(worktrees)
    # T-197: a worktree or this project's cache/temporary folder (opened again) that is, holds or lies in a protected path, or a link on its way (by any name)
    inside = nested((*protected_read, *content_read, *protected_write, *links), places := [*writable, *filter(None, (cache, tmp))]) + holding((*protected_read, *runs), places)  # what runs later holding a worktree: written there, it runs (T-198)
    if inside and not refused:
        refused = f"보호할 위치가 작업 폴더 안에 있거나 작업 폴더·캐시와 겹침: {inside[0]}"
    opened = [p for p in (*writable, cache) if p]
    if not refused and any(h == "/" or any(Path(h).is_relative_to(o) for o in opened) for h in homes):
        refused = "홈 폴더가 / 이거나 작업 폴더·캐시 폴더 안에 있음"  # the folders opened again would open it
    # A temporary folder inside the home is written again, unless a link on its way could have been
    # put there from inside (moved away and replaced, it would open whatever the link points at).
    reopen, why_tmp = reopen_temporary(temporary, tempdir or tempfile.gettempdir(), homes, (*protected_read, *content_read, *protected_write, *((root,) if root else ())), links=links, roots=(tmp_root, *guarded), inside_roots=(root,))  # T-149: not in the cache root; T-198: nor at a guarded folder
    notes += [why_tmp] if why_tmp else []
    app, app_kept, readable, why, again = cli_places(management, app_home, app_kept, readable, protected_read,
                                                     opened=(*writable, *reopen, cache, tmp), kind=kind, written=writable_again, guarded=(*protected_write, *links) if app_tool != "gemini" else (), runs=(*runs, *protect(run_linked, [])) if app_tool != "gemini" else (),
                                                     beyond_cli=beyond_cli, guards=(*guarded, *filter(None, (root, tmp_root if kind != "scan" else ""))), hidden=content_read)  # fmt: skip  # a scan runs read-only: no DRS
    # app_own None: the whole home (1a). Given, even empty (a name too long to know), it is checked:
    # an empty one is refused, never the whole home opened instead.
    own, app_hidden, why_own = (sandbox_cli_home.places(app_home, app, app_own, app_kept) if app and app_own is not None
                                else ("", (), ""))  # fmt: skip
    app_read, why_tool = ((), f"{app_tool}: 모르는 AI CLI") if app_tool not in sandbox_cli_home.TOOLS else ((), "")
    if app and app_tool == "gemini":
        app_read, why_tool = sandbox_cli_home.gemini_reads(app_home, app) if app_own is None else ((), "Gemini는 세션 폴더 없이 실행")
    if app and app_tool == "gemini" and NOTE_USER_TMP in notes:  # its IDE token would not be protected
        why_tool = why_tool or "사용자 임시 폴더 위치를 알지 못해 Gemini IDE 연동 토큰을 보호할 수 없음"
    notes += [NOTE_OTHER_NAME] if other_names((*writable, cache, tmp, *reopen, app, own, *readable)) else []
    pinned = pins(protected_read + content_read + protected_write + ((root,) if root else ()), links)
    refused = refused or why or why_own or why_tool or ("MCP 격리: 작업 폴더·CLI 홈은 열지 않음" if cache_only and (worktrees or app) else "")
    refused = refused or other_name((*protected_read, *content_read, *protected_write, *pinned, root, tmp_root))  # T-198 D12 (wrap: every denial)
    return Spec(
        mode=mode, network=bool(network), kind=kind, cpu_seconds=cpu, cache_only=bool(cache_only), docker=docker, writable=writable,
        protected_read=protected_read, content_read=content_read, protected_write=protected_write,
        pinned=pinned,
        refused=refused, guarded=guarded, guard_refused=guard_refused,
        home=homes, cache=cache, cache_root=root, reopen=reopen, tmp_root=tmp_root, tmp=tmp,
        user_tmp=user_tmp, notes=tuple(dict.fromkeys(notes)),
        app_home=app, app_kept=app_kept, readable=readable, app_own=own, app_hidden=app_hidden, writable_again=again,
        local_ports=local_ports, bind_refused=sandbox_settings.approved_ports(resolved),
        app_tool=app_tool if app else "", app_read=app_read, cache_record=sandbox_env.mcp_record(root, sandbox_env.cache_key(locations.config_root)) if cache_only and cache and locations is not None else "",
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
                "sandbox": sandbox(item.get("network") is True, timeout, **local_ports_of(item)).to_json(),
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


def darwin_profile(spec: Spec, outside=((), ())) -> tuple[str, dict]:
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
    # T-138: other projects' caches are not read either; this project's is opened again below (T).
    lines += [f"(deny file-read-data {group('C', hidden)})"] if (hidden := (*spec.content_read, *((spec.cache_root,) if spec.cache_root else ()))) else []
    if spec.protected_write:
        lines.append(f"(deny file-write* {group('W', spec.protected_write)})")
    if spec.home and not spec.read_only:  # T-108: nothing written in the home but what is opened below
        lines.append(f"(deny file-write* {group('H', spec.home + ((spec.cache_root,) if spec.cache_root else ()))})")
    if spec.pinned:
        lines.append(f"(deny {sandbox_ipc.PIN_OPS} {group('P', spec.pinned, 'literal')})")
    lines += sandbox_ipc.darwin_before_reopen(spec, group)
    if spec.read_only or spec.cache_only:
        lines.append("(deny file-write*)")  # every file rule above made moot; read-only: nothing opened again
        lines += [f"(allow file-write* {sandbox_ipc.DEV_WRITTEN})"] if spec.cache_only else []  # still /dev/null etc.
    if opened and not spec.read_only:
        # A local layout keeps the worktree under .agent-dev (contents denied above): read it again.
        lines.append(f"(allow file-read-data file-write* {group('T', opened)})")
        # Protected places inside a folder opened again (a project or the check server's files in a temporary folder in the
        # home) are denied again, file-read-data by name: T names it, and a named operation wins over file-read* whatever the
        # order (measured, T-131). This task's folders inside them are opened once more, then what is protected in those.
        again = (*spec.reopen, *((spec.cache,) if spec.cache else ()))
        # By the rules' own measure: macOS ignores case (T-198), a protected path otherwise named would be left open again.
        q, s, k = (tuple(p for p in v if any(within(p, o) for o in again)) for v in (hidden, spec.protected_read, spec.protected_write))  # hidden: + cache root
        mine = tuple(o for o in opened if any(within(o, c) for c in q + k))
        qi, ki = (tuple(p for p in v if any(within(p, o) and not within(o, p) for o in mine)) for v in (q, k))
        for ops, key, paths in (("deny file-read-data file-write*", "Q", q), ("deny file-write*", "K", k), ("allow file-read-data file-write*", "U", mine),
                                ("deny file-read-data file-write*", "QI", qi), ("deny file-write*", "KI", ki),
                                ("deny file-read* file-read-data file-write*", "S", s)):  # fmt: skip
            lines += [f"({ops} {group(key, paths)})"] if paths else []
        # The worktree and the cache stay where they are: moved away and replaced by a link, the next command's would be
        # wherever the link points (measured, T-108). Inside they are open, but for the read-only links to tool settings.
        fixed = (*spec.writable, *spec.reopen, *_cache_fixed(spec), *((spec.tmp, spec.tmp_root) if spec.tmp else ()))
        lines.append(f"(deny {sandbox_ipc.PIN_OPS} {group('L', fixed, 'literal')})")
    lines += sandbox_cli_home.darwin(spec, group)
    lines.append('(deny mach-lookup (global-name "com.apple.SecurityServer") (global-name "com.apple.securityd.xpc"))')
    lines += sandbox_ipc.darwin_tail(spec, group, outside)
    return "\n".join(lines) + "\n", params


# The paths a macOS rule is written with (Spec fields); docker is Linux only.
_PATHS = ("writable", "protected_write", "protected_read", "content_read", "pinned", "guarded", "home", "reopen",
          "app_kept", "readable", "app_hidden", "app_read", "writable_again")  # fmt: skip
_PATH = ("cache", "cache_root", "user_tmp", "tmp_root", "tmp", "app_home", "app_own")


def kernel_spec(spec: Spec) -> Spec:
    """``spec`` with every path named as the kernel names it (macOS; elsewhere the same spec), for
    the capture, which holds a place by either name (sandbox_view.reopened, T-198 D12). The rules
    keep the names found: a protected path the kernel names otherwise runs nothing (other_name)."""
    if sys.platform != "darwin":
        return spec
    known: dict = {}
    named = {k: tuple(kernel_path(p, known=known) for p in getattr(spec, k)) for k in _PATHS}
    named |= {k: kernel_path(v, known=known) if v else v for k in _PATH if (v := getattr(spec, k))}
    return dataclasses.replace(spec, **named)


def _cache_fixed(spec: Spec) -> tuple:
    if not spec.cache:
        return ()
    return (spec.cache, *(os.path.join(spec.cache, folder) for folder in sandbox_env.READ_LINKS),
            *sandbox_env.link_paths(spec.cache))  # fmt: skip


_AUTO = object()


def fresh_covered(path) -> bool:
    """Linux: ``path`` is or holds a mount bwrap makes new (/tmp, /dev/shm): mounted, the host's would
    be put back over it (T-198)."""
    return any(under(fresh, path) for fresh in sandbox_ipc.LINUX_FRESH)


def host_pins(pinned, made) -> list:
    """What is kept in place on Linux: not a host path in a mount bwrap makes new (it is not seen
    there; bound, the host's would be seen again), unless in what this command opens."""
    return [p for p in pinned if not any(under(p, f) for f in sandbox_ipc.LINUX_FRESH) or any(m and under(p, m) for m in made)]


def bwrap_args(spec: Spec, *, environ=None, uid=_AUTO) -> list:
    """bwrap options in the order they apply: read-only views, secrets hidden, the session bus
    and Docker hidden, this task's worktree writable again (filesystem options apply in order)."""
    environ = os.environ if environ is None else environ
    if uid is _AUTO:
        uid = os.getuid() if os.name != "nt" and hasattr(os, "getuid") else None
    args = ["--die-with-parent", "--new-session", "--unshare-pid"]
    if not spec.network:
        args.append("--unshare-net")
    if spec.read_only or spec.cache_only:
        args += ["--ro-bind", "/", "/", "--dev", "/dev", "--proc", "/proc"]
    else:
        args += ["--dev-bind", "/", "/", "--proc", "/proc"]
    mounts: dict = {}  # one operation per path (T-108)
    made = (*spec.writable, *spec.reopen, spec.cache, spec.tmp, spec.app_home)  # last: never in place of a hiding

    def mount(path, *operation):
        if spec.read_only or not fresh_covered(path):  # T-198: never the host's /tmp over the new one
            mounts.setdefault(path, list(operation))

    args += sandbox_ipc.linux_args(spec, mount)  # T-110

    if spec.cache_root and os.path.isdir(spec.cache_root):  # T-138: other projects' caches hidden (read-only too), this one bound again
        mount(spec.cache_root, "--tmpfs", spec.cache_root)
    for path in spec.guarded:  # T-182 D31: made just now; hidden even if it was not there before
        mount(path, "--tmpfs", path)
    for path in spec.protected_read:
        if os.path.isdir(path):
            mount(path, "--tmpfs", path)
        elif os.path.exists(path):
            mount(path, "--ro-bind-try", "/dev/null", path)
    for path in spec.protected_write + spec.content_read + (() if spec.read_only else spec.home):
        if os.path.exists(path):
            mount(path, "--ro-bind-try", path, path)
    for path in sandbox_ipc.runtime_dirs(environ, uid):
        mount(path, "--tmpfs", path)
    for path in (os.path.realpath(p) for p in spec.docker):
        if os.path.exists(path) and not os.path.isdir(path):
            mount(path, "--ro-bind-try", "/dev/null", path)
    for folder in () if spec.read_only else missing_guards(spec.protected_read + spec.protected_write, made, spec.home, list(mounts)):
        mount(folder, "--ro-bind-try", folder, folder)
    hidden = [path for path, operation in mounts.items() if operation[0] == "--tmpfs"]
    covered = list(mounts)
    opened = (*spec.writable, *spec.reopen, *((spec.cache,) if spec.cache else ()))
    fixed = spec.read_only or spec.cache_only  # the root is read-only: nothing is bound writable but the cache
    for path in () if fixed else host_pins(spec.pinned, made):
        # A link cannot be bound: the folder holding it is made read-only instead, unless that folder
        # holds what this command writes (Z1b).
        folder = os.path.dirname(path)
        if (os.path.islink(path) and len(Path(folder).parts) > 2 and not any(under(folder, c) for c in covered)
                and not any(under(o, folder) for o in opened)):  # fmt: skip
            mount(folder, "--ro-bind-try", folder, folder)
    covered = list(mounts)
    for path in () if fixed else host_pins(spec.pinned, made):  # read-only: nothing is bound writable
        # A folder above a protected path becomes a mount point (renaming it fails). One inside a
        # read-only view is already fixed, and binding it again would make it writable.
        if os.path.isdir(path) and not os.path.islink(path) and not any(under(path, c) for c in covered):
            mount(path, "--bind-try", path, path)
    for path in () if fixed else (*spec.writable, *spec.reopen):
        mount(path, "--bind-try", path, path)  # a missing folder is skipped (bwrap would not start)
    if spec.cache and not spec.read_only:
        mount(spec.cache, "--bind-try", spec.cache, spec.cache)
        for folder in sandbox_env.READ_LINKS:  # mount points: not renamed or replaced from inside
            mount(os.path.join(spec.cache, folder), "--bind-try", *[os.path.join(spec.cache, folder)] * 2)
        home, hides = Path(spec.home[0]) if spec.home else Path.home(), overlap_test(spec.protected_read)
        for link in sandbox_env.link_paths(spec.cache):  # the user's own settings, read-only
            source = sandbox_env.link_source(home, link)
            real = os.path.realpath(source)  # T-197: bound as checked, never a protected path or one holding it
            if not source.exists() or hides(real):
                real = os.path.realpath(Path(spec.cache_root) / sandbox_env.EMPTY) if Path(link).name in sandbox_env.FOLDER_LINKS else "/dev/null"
            mount(link, *(("--dev-bind-try", "/dev/null") if real == "/dev/null" else ("--ro-bind-try", real)), link)  # T-139/T-150: nodev; /dev/null by name, no link to re-resolve
    again: list = [p for p in mounts if spec.cache_root and any(under(p, o) and under(o, spec.cache_root) for o in opened) and not any(p != h and h != spec.cache_root and under(p, h) for h in hidden)]  # T-138: only what this task opens / T-73
    sandbox_cli_home.linux(spec, mounts, again)
    # Shallower first: a later mount must never sit above an earlier one, or it would bring the
    # host's folder back over it (H4). Equal depths keep the order above.
    # Nothing else is bound under a hidden secret folder: the bind would bring the host's files back.
    ordered = sorted((p for p in mounts if p in again or not any(p != h and under(p, h) for h in hidden)),
                     key=lambda p: len(Path(p).parts))  # fmt: skip
    return args + [part for path in ordered for part in mounts[path]] + sandbox_cli_home.linux_after(spec, hidden)


# ---- availability -----------------------------------------------------------------------------

_cache: dict = {}


def _detect(platform) -> tuple:
    if platform == "darwin":
        if not os.path.exists(SANDBOX_EXEC):
            return None, "macOS 격리(sandbox-exec)를 찾지 못했습니다"
        why = sandbox_ipc.probe([SANDBOX_EXEC, "-p", "(version 1)(allow default)", "/usr/bin/true"], PROBE_TIMEOUT)
        return ("sandbox-exec", "") if why is None else (None, f"macOS 격리(sandbox-exec)를 시작하지 못했습니다: {why}")
    if platform.startswith("linux"):
        tool = shutil.which("bwrap")
        if not tool:
            return None, NO_BWRAP
        why = sandbox_ipc.probe([tool, "--die-with-parent", "--new-session", "--unshare-pid", "--unshare-net",
                      "--dev-bind", "/", "/", "--proc", "/proc", "--", sys.executable, "-c", "pass"], PROBE_TIMEOUT)  # fmt: skip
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
    spec = _guarded(spec)  # judged with what it hides just now (T-198 PR③a)
    tool, reason = available()
    if tool is None and spec.mode == "require":
        raise SandboxUnavailable(reason)
    if tool is not None:
        _refuse(spec)


# ---- wrapping ---------------------------------------------------------------------------------


def _guarded(spec: Spec) -> Spec:
    """T-182 D31, before the tool is looked at: the launch-key folder hidden in every isolation, made
    again where it is gone, else nothing runs (also under ``prefer`` without a tool)."""
    places, why = sandbox_ipc.ensure_guards(spec.guarded) if not spec.guard_refused else ((), spec.guard_refused)
    if why:
        raise SandboxUnavailable(why, REFUSED_GUARD)
    return guards_read(dataclasses.replace(spec, guarded=places))


def _refuse(spec: Spec) -> None:
    """A worktree replaced from inside an earlier command runs nothing, even under ``prefer``; nor do
    rules that would open a place they hide (said early: ``render`` refuses them in any case)."""
    if spec.mode == "off":
        return
    if spec.refused:
        cache = bool(spec.cache) and spec.refused.startswith(spec.cache + ":")
        raise SandboxRefused(spec.refused, REFUSED_CACHE if cache else REFUSED)
    if why := conflict(table_of(spec)):
        raise SandboxRefused(why, REFUSED)


def render(spec: Spec, tool: str, *, outside=((), ()), environ=None, uid=_AUTO):
    """The rules of ``spec`` for ``tool``, the one place they are written from (T-198 PR③a): judged first
    with the very spec written, what was added since spec_for too (the folders made again, a cache named)."""
    if why := conflict(table_of(spec)):
        raise SandboxRefused(why, REFUSED)
    return darwin_profile(spec, outside) if tool == "sandbox-exec" else bwrap_args(spec, environ=environ, uid=uid)


DIRECT = {"NO_PROXY": "*", "no_proxy": "*"}  # T-183: every request direct, the system proxy too (macOS)
JAVA_IPV4 = "-Djava.net.preferIPv4Stack=true"


def offline(values, env, darwin: bool) -> tuple:
    """(variables, names to remove) for a command without the network (T-183): the proxy names are
    removed and NO_PROXY=* set, or a tool reading the system proxy when none is named (Python,
    reqwest on macOS) sends even its own 127.0.0.1 requests there. On macOS Java is held to IPv4
    sockets: the profile's ``localhost`` does not match ``::ffff:127.0.0.1``, so its own loopback failed."""
    unset = tuple(name for name in exec_policy.proxy_names(env) if name not in DIRECT)
    values = {**values, **DIRECT}
    if darwin:
        base = values.get("JAVA_TOOL_OPTIONS") or env.get("JAVA_TOOL_OPTIONS")
        values["JAVA_TOOL_OPTIONS"] = f"{base} {JAVA_IPV4}" if base else JAVA_IPV4
    return values, unset


def wrap(command, spec: Spec, *, env, cwd) -> Wrapped:
    if spec.mode == "off":
        return Wrapped(list(command), {"state": "off"})
    spec = _guarded(spec)
    tool, reason = available()
    if tool is None:
        if spec.mode == "require":
            raise SandboxUnavailable(reason)
        return Wrapped(list(command), {"state": "unavailable", "reason": reason})
    _refuse(spec)  # isolation would run: a changed worktree or cache, or rules opening what they hide, run nothing
    if not spec.read_only and (why := hard_links.problem(spec.writable)):  # T-206: on every run, a link is made outside at any time
        raise SandboxRefused(why, hard_links.REFUSED)
    program = [sandbox_ipc.executable(command, env, cwd), *command[1:]]
    isolation = {"state": "isolated", "tool": tool, "network": spec.network, **({"notes": list(spec.notes)} if spec.notes else {})}
    # The project cache held in use from before it is prepared until the caller releases it: a clear never removes it, or the temporary folder, under a command (T-111).
    held = _hold(spec)
    try:
        spec, values, note = _with_cache(spec, env or {})
        if note:
            isolation["cache"] = note
        # Without the network: no proxy names, every request direct (T-183)
        values, unset = (values, ()) if spec.network else offline(values, os.environ if env is None else env, tool == "sandbox-exec")
        if tool == "sandbox-exec":
            outside = ((), ())
            if not (spec.network or spec.read_only or spec.cache_only):  # read just before it starts (T-183)
                outside = local_listeners.outside_ports()
                isolation["local"] = "all_blocked" if outside is None else "outside_blocked"
                isolation.update({"local_ports": list(spec.local_ports)} if spec.local_ports else {})  # T-199 D11
            profile, params = render(spec, tool, outside=outside)
            if why := other_name(denied_paths(profile, params)):  # T-198 D12: every denial, added since spec_for too
                raise SandboxUnavailable(why, REFUSED)
            defines = [part for name, value in params.items() for part in ("-D", f"{name}={value}")]
            argv = [SANDBOX_EXEC, *defines, "-p", profile, *sandbox_env.darwin_prefix(values, unset), *program]
        else:  # the host's own environment decides which runtime folder to hide (the command's is reduced)
            argv = [shutil.which("bwrap") or "bwrap", *render(spec, tool), *sandbox_env.bwrap_env(values, unset), "--", *program]
    except BaseException:
        if held is not None:
            held.close()
        raise
    return Wrapped(argv, isolation, held)


def _hold(spec: Spec):
    if not spec.cache or spec.read_only:
        return None
    try:
        key, record = os.path.basename(spec.cache), spec.cache_record  # T-125 1b: an MCP server's cache recorded once held
        return sandbox_cache_use.hold_shared(sandbox_cache_use.lock_path(spec.cache_root, key), then=record and (lambda: sandbox_env.note_mcp(record, key)) or None)
    except OSError as exc:
        raise SandboxUnavailable(public_text(exc, subject=sandbox_env.PREPARE_FAILED, what="sandbox cache hold failed"), CACHE_FAILED) from None


def _with_cache(spec: Spec, env) -> tuple:
    """(spec, variables, note of what was copied in): the project cache made or checked first (outside isolation), the tools
    pointed at it, and a cache location the command's own value named outside the home kept from
    being written (M-1)."""
    if not spec.cache or spec.read_only:
        return spec, {}, ""
    home = Path(spec.home[0]) if spec.home else Path.home()
    why, note = sandbox_env.prepare(spec.cache, home, protected=(*spec.protected_read, *spec.content_read), **({"environ": {**os.environ, sandbox_env.FILL_SWITCH: "off"}} if spec.cache_only else {}))
    if why:
        failed = why.startswith(sandbox_env.PREPARE_FAILED)
        raise SandboxUnavailable(why, CACHE_FAILED if failed else "{reason}" if why == sandbox_env.STALE_COPY else REFUSED_CACHE)  # T-197: says why itself
    if spec.tmp:  # macOS: the project's own temporary folder (sockets are reached only there, T-110)
        why = sandbox_ipc.prepare_tmp(spec.tmp_root, spec.tmp, tmp_state(spec))
        if why:
            raise SandboxUnavailable(why, CACHE_FAILED if "준비하지 못함" in why else REFUSED_CACHE)
    values, elsewhere = sandbox_env.environment(spec.cache, env, home=home, network=spec.network,
                                                keep=(*spec.writable, *spec.reopen))  # fmt: skip
    values.update(sandbox_ipc.darwin_env(spec.tmp, env, keep=spec.writable) if spec.tmp else sandbox_ipc.linux_tmp_env(env, keep=(*spec.writable, *spec.reopen, spec.cache)))
    extra = tuple(p for p in elsewhere if not any(Path(p).is_relative_to(h) for h in spec.home)
                  and not any(Path(w).is_relative_to(p) for w in (*spec.writable, spec.cache)))  # fmt: skip
    if extra:  # the folders above it stay in place too (X3)
        pinned = tuple(dict.fromkeys(spec.pinned + pins(extra, [])))
        spec = dataclasses.replace(spec, protected_write=spec.protected_write + extra, pinned=pinned)
    return spec, values, note


def tmp_state(spec: Spec) -> Path:
    """Where the project's temporary folder is recorded (outside isolation)."""
    return Path(spec.cache_root) / sandbox_env.STATE / f"{os.path.basename(spec.cache)}.tmp.json"
