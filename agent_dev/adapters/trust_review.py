"""What DevRoster would run from a cloned folder's settings, listed for the user before trusting it,
and the approval of exactly that list (T-58).

``collect`` reads everything a trusted workspace would use: AI tool, verification and preview
commands with their folders, stdio MCP connections, the messenger listener and the environment
variable names (with a mark for names that change where AI requests go). The screen gets short
``items``; the approval digest is made from the full ``canonical`` rows plus the identity of the
settings folder and state DB, so any change after the user read the list (a swapped ID, a moved
folder, another DB file) makes the approval stale. A part that cannot be read is reported, never
replaced by an empty list, and blocks the approval.

Reads the project settings, hooks, MCP connections and messenger settings, so it sits above
workspace_trust and trust_approvals; nothing below imports it.

Reads both the settings row and, as runs do, each project's latest profile plus any older profile
a task is frozen to, every task definition and approved input, and every project MCP connection
(stdio commands and remote addresses).
"""

from __future__ import annotations

import contextlib
import json
import re
import sqlite3
from dataclasses import dataclass, field
from pathlib import Path

from agent_dev.adapters import tool_configs, trust_outside, workspace_trust
from agent_dev.adapters.trust_outside import OutsideUnreadable
from agent_dev.adapters.workspace_trust import status
from agent_dev.domain import local_ports as ports_rule
from agent_dev.domain.content import digest
from agent_dev.domain.env_routing import routes_ai_requests
from agent_dev.domain.errors import DomainError, ErrorCode

SHOWN_IDS = 10
ROLE_LIMIT = 64 * 1024  # workflow_runtime.ROLE_OVERRIDE_LIMIT: what a run would accept
ROLE_FILES = 200  # more override files than any real profile has roles: not read, not trusted


def _argv(value) -> list[str]:
    if isinstance(value, str):
        return [value]
    return [str(part) for part in value] if isinstance(value, list) else []


def _ids(values) -> str:
    values = [str(v) for v in values or []]
    if not values:
        return "없음"
    shown = ", ".join(values[:SHOWN_IDS])
    return shown + (f" 외 {len(values) - SHOWN_IDS}개" if len(values) > SHOWN_IDS else "")


@dataclass
class Review:
    items: list[dict] = field(default_factory=list)
    canonical: dict = field(default_factory=dict)
    unreadable: list[str] = field(default_factory=list)
    db_identity: list[int] | None = None
    outside: str = ""
    digest: str = ""
    role_files: list = field(default_factory=list)  # (name, bytes) for the pre-trust scan only
    causes: dict = field(default_factory=dict)  # part -> "read" | "unsavable_frozen" | "unsavable_latest"


# The more serious cause stays when one part fails for several reasons (T-94).
CAUSE_ORDER = {"read": 0, "unsavable_frozen": 1, "unsavable_latest": 2}
SHAPE_ERRORS = (TypeError, ValueError, AttributeError, KeyError, RecursionError)


def _unread(review: Review, part: str, cause: str = "read") -> None:
    if part not in review.unreadable:
        review.unreadable.append(part)
    old = review.causes.get(part)
    if old is None or CAUSE_ORDER[cause] < CAUSE_ORDER[old]:
        review.causes[part] = cause


@contextlib.contextmanager
def _guard(review: Review, part: str):
    """A hand-made value of the wrong shape makes that part unreadable (no approval), never an
    error page."""
    try:
        yield
    except SHAPE_ERRORS:
        _unread(review, part)


def _settings(root, review: Review) -> dict:
    from agent_dev.adapters.project_setup import ProjectSetup

    try:
        return ProjectSetup(Path(root)).read()
    except (DomainError, OSError, *SHAPE_ERRORS):
        _unread(review, "프로젝트 설정")
        return {}


def _runner_items(runners: dict, review: Review) -> None:
    from agent_dev.adapters.ai_providers import PROVIDERS

    for provider, row in runners.items():
        if not isinstance(row, dict):
            continue
        default = PROVIDERS.get(provider, {})
        name = provider if row.get("enabled") else f"{provider} (꺼짐)"
        # Switched-off tools too when changed: login checks and the shared-AI import read them.
        if row.get("command") and (row.get("enabled") or row["command"] != default.get("command")):
            review.items.append({"kind": "AI 도구 실행파일", "name": name, "command": _argv(row["command"])})
        # An API tool sends the value of its credential variable (from this computer's environment)
        # to its address: both are shown, with a mark when either differs from the provider's own.
        changed = any(row.get(key) and row.get(key) != default.get(key) for key in ("base_url", "credential_ref"))
        if (row.get("base_url") or row.get("credential_ref")) and (row.get("enabled") or changed):
            review.items.append({
                "kind": "AI API 연결", "name": name, "command": [],
                "detail": f"주소 {row.get('base_url') or '기본'} · 인증 환경변수 {row.get('credential_ref') or '없음'}",
                "warning": bool(changed),
            })  # fmt: skip


def reach_detail(row) -> dict:
    """What a command or hook reaches from inside its isolation, shown before it is approved (T-199 R1·R3)."""
    if row.get("network") is True:
        return {"detail": "네트워크 허용: 격리 실행에서도 외부와 실행 전부터 떠 있던 로컬 서버(DB 등)에 접속",
                "badge": "네트워크 허용", "warning": True}  # fmt: skip
    ports = ports_rule.bound(row.get("local_ports"))
    if not ports:
        return {}
    risky = ports_rule.warnings(ports)
    return {"detail": f"로컬 포트 {'·'.join(map(str, ports))} 허용(macOS): 실행 전부터 떠 있던 이 포트의 로컬 서버에 접속 — "
                      "그 서버가 허락하는 일은 모두 격리 밖에서 일어나니 테스트 전용 서버만" + (f" · 주의: {', '.join(risky)}" if risky else ""),
            "badge": "로컬 포트 허용", "warning": True}  # fmt: skip


def _command_items(verification: list, previews: list, review: Review) -> None:
    for row in verification:
        if isinstance(row, dict):
            review.items.append({
                "kind": "검증 명령", "name": str(row.get("name", "")), "command": _argv(row.get("command")),
                "folder": str(row.get("cwd") or "."), **reach_detail(row),
            })  # fmt: skip
    for row in previews:
        if isinstance(row, dict):
            refs = [str(name) for name in row.get("env_refs") or []]
            review.items.append({
                "kind": "미리보기 서비스", "name": str(row.get("id", "")),
                "command": _argv(row.get("argv") or row.get("command")), "folder": str(row.get("cwd") or "."),
                **({"detail": "넘길 환경변수 " + ", ".join(refs)} if refs else {}),
            })  # fmt: skip


def _commands(settings: dict, review: Review) -> None:
    with _guard(review, "프로젝트 설정"):
        runners = (settings.get("ai") or {}).get("runners") or {}
        verification = settings.get("verification") or []
        previews = settings.get("preview_services") or []
        review.canonical.update(runners=runners, verification=verification, preview_services=previews)
        sandbox = settings.get("verification_sandbox", "prefer")
        if sandbox != "prefer":  # the default stays out: folders trusted before keep their digest
            review.canonical["verification_sandbox"] = sandbox
        _sandbox_item(sandbox, review)
        _runner_items(runners, review)
        _command_items(verification, previews, review)


SANDBOX_LABELS = {"off": "끔(권장하지 않음)", "require": "필수"}


def _sandbox_item(mode, review: Review, before_isolation: bool = False) -> None:
    """The verification isolation when it is not the default (T-60)."""
    if before_isolation:
        review.items.append({
            "kind": "검증 격리", "name": "없음(이 기능 전에 승인됨)", "command": [], "warning": True,
            "detail": "이 작업의 검증·확인 명령은 격리 없이 실행됩니다(홈 폴더 파일·네트워크 접근 가능)",
        })  # fmt: skip
    elif mode in SANDBOX_LABELS:
        review.items.append({
            "kind": "검증 격리", "name": SANDBOX_LABELS[mode], "command": [], "warning": mode == "off",
        })  # fmt: skip


def _repositories(profile: dict, source_root: Path, review: Review) -> None:
    """The folders a task works in (a worktree and every command run there): shown with a mark
    when one is outside the project folder."""
    for name, binding in (profile.get("repositories") or {}).items():
        if not isinstance(binding, dict):
            continue
        try:
            path = (source_root / str(binding.get("path", ""))).resolve()
            inside = path == source_root or path.is_relative_to(source_root)
        except (OSError, RuntimeError, ValueError):
            path, inside = Path(str(binding.get("path", ""))), False
        review.items.append({
            "kind": "작업 대상 저장소", "name": str(name), "command": [],
            "detail": ("프로젝트 폴더 안 · " if inside else "프로젝트 폴더 밖 · ") + str(path),
            "warning": not inside, "badge": "프로젝트 폴더 밖",
        })  # fmt: skip


def _savable(provider: str, config: dict) -> bool:
    """Whether a profile's runner row is one the setup screen could have saved."""
    from agent_dev.adapters.ai_providers import normalize

    try:
        normalize(provider, config)
    except (DomainError, TypeError, ValueError, AttributeError):
        return False
    return True


def _profile_items(value, review: Review, source_root: Path | None, part: str, unsavable: str) -> set:
    """Everything a profile-shaped value (a profile, a task's own settings, an approved input) makes
    runs use: listed with the same builders, runner rows checked like a save would check them.
    Returns the environment names it passes to runs."""
    if not isinstance(value, dict):
        _unread(review, part)
        return set()
    runners = value.get("runners") or []
    if not isinstance(runners, list):
        raise TypeError("runners")
    for row in runners:  # every row runs, even two of one provider
        config = dict(row.get("config") or {}, enabled=row.get("enabled", True))
        # Keys the screen never saves (a sandbox or permission mode, …) reach the runner unseen:
        # such a value cannot be reviewed, so the folder cannot be trusted.
        if not _savable(str(row.get("provider")), config):
            _unread(review, part, unsavable)
        _runner_items({str(row.get("provider")): config}, review)
    verification = value.get("verification") or {}
    commands = verification.get("commands") if isinstance(verification, dict) else verification
    if isinstance(verification, dict):
        # Only an approved input without the key really runs without isolation (approved before).
        old = part == "승인된 실행 입력" and bool(commands) and "sandbox" not in verification
        _sandbox_item(verification.get("sandbox"), review, before_isolation=old)
    _command_items(commands or [], value.get("preview_services") or [], review)
    names = {n for n in value.get("environment_keys") or [] if isinstance(n, str)}
    if source_root is not None:
        _repositories(value, source_root, review)
    hooks = value.get("project_hooks")
    if hooks:  # an approved task's hooks: they run only with this computer's hook approval (D6)
        for event, rows in hooks["events"].items():
            for row in rows:
                review.items.append({
                    "kind": f"훅 ({event}, 이미 승인된 작업)", "name": str(row.get("name", "")),
                    "command": _argv(row.get("run")), **reach_detail(row), "warning": True, "badge": "확인 필요",
                })  # fmt: skip
    return names


def _profiles(database: Path, review: Review, source_root: Path | None = None, current: str | None = None) -> set:
    """What runs actually use: every project's latest profile (a task's snapshot is resolved from
    it, not from the settings row), older profiles tasks are frozen to, each task's own settings,
    each approved input a task runs with, and the notification each profile sends to. Returns the
    environment names they pass to runs."""
    from agent_dev.adapters.state.sqlite.database import Database

    names: set = set()
    if not database.is_file():
        return names
    try:
        db = Database(database, read_only=True)
        stored = db.rows("SELECT project_id,version,digest,content_json FROM project_profile_versions ORDER BY project_id,version")
        tasks = db.rows("SELECT id,project_id,definition_json,snapshot_id FROM tasks ORDER BY id")
        snapshots = db.rows("SELECT id,digest FROM input_snapshots ORDER BY id")
        # Only inputs a task runs with, parsed below like the run parses them (store.snapshot).
        linked = db.rows(
            "SELECT s.id,s.digest,s.resolved_json FROM input_snapshots s JOIN tasks t ON t.snapshot_id=s.id ORDER BY s.id"
        )
        connections = {r["id"]: r["content_json"] for r in db.rows("SELECT id,content_json FROM tool_connections")}
        contents = {(r["project_id"], r["version"]): json.loads(r["content_json"]) for r in stored}
    except (DomainError, OSError, sqlite3.Error, *SHAPE_ERRORS):
        _unread(review, "프로젝트 프로필")
        return names
    definitions: dict = {}
    for row in tasks:  # one odd task names its own part
        with _guard(review, "작업별 설정"):
            definitions[row["id"]] = json.loads(row["definition_json"])
    tasks = [row for row in tasks if row["id"] in definitions]
    latest: dict = {}
    shown: set = set()
    frozen = 0
    with _guard(review, "프로젝트 프로필"):
        for project, version in contents:
            latest[project] = max(version, latest.get(project, version))
        shown = {(project, version) for project, version in latest.items()}
        for row in tasks:  # a task frozen to an older profile (handoff scope) runs with that one
            scope = definitions[row["id"]].get("handoff_scope") if isinstance(definitions[row["id"]], dict) else None
            if isinstance(scope, dict) and (row["project_id"], scope.get("profile_version")) in contents:
                key = (row["project_id"], scope["profile_version"])
                frozen += key != (row["project_id"], latest.get(row["project_id"]))
                shown.add(key)
        review.canonical["profiles"] = [contents[key] for key in sorted(shown)]
        digest(review.canonical["profiles"])  # NaN and the like: this part, not the whole list
        # Which contents exist; saving the same content again adds a version but no new content.
        review.canonical["profile_versions"] = sorted({(r["project_id"], r["digest"]) for r in stored})
        for key in sorted(shown):
            with _guard(review, "프로젝트 프로필"):
                newest = key[0] == current and key[1] == latest.get(current)
                names |= _profile_items(contents[key], review, source_root, "프로젝트 프로필",
                                        "unsavable_latest" if newest else "unsavable_frozen")
        _notifications(contents, latest, connections, review)
    review.canonical["tasks"] = []
    overrides = 0
    for task, value in definitions.items():
        with _guard(review, "작업별 설정"):
            review.canonical["tasks"].append([task, digest(value)])
            override = value.get("config_override") if isinstance(value, dict) else None
            if override:
                overrides += 1
                names |= _profile_items(override, review, source_root, "작업별 설정", "unsavable_frozen")
    review.canonical["snapshots"] = [[r["id"], r["digest"]] for r in snapshots]
    for row in linked:
        with _guard(review, "승인된 실행 입력"):
            resolved = json.loads(row["resolved_json"])
            if digest(resolved) != row["digest"]:
                raise ValueError("snapshot digest")  # the run refuses it too
            names |= _profile_items(resolved, review, source_root, "승인된 실행 입력", "unsavable_frozen")
    approved = sum(1 for row in tasks if row["snapshot_id"])
    if tasks:
        review.items.append({
            "kind": "이미 있는 작업", "name": f"{len(tasks)}개", "command": [],
            "detail": f"작업별 설정을 바꾼 작업 {overrides}개 · 이전 프로필에 고정된 작업 {frozen}개 · "
            f"실행 입력이 이미 승인된 작업 {approved}개. 이 작업들은 그 작업의 설정으로 실행됩니다. "
            "직접 만든 작업이 아니면 신뢰하지 마세요.",
            "warning": bool(overrides or frozen or approved), "badge": "확인 필요",
        })  # fmt: skip
    return names


def _notifications(contents: dict, latest: dict, connections: dict, review: Review) -> None:
    """Where each project's notifications go (`notification drain --apply`): the channel and the
    environment variable sent as the token, from the profile and its connection row (D8)."""
    sent = []
    for project, version in sorted(latest.items()):
        policy = contents[(project, version)].get("notification") if isinstance(contents[(project, version)], dict) else None
        if not policy:
            continue
        connection = json.loads(connections.get(str(policy.get("connection_id", "")), "null"))
        sent.append({"project": project, "policy": policy, "connection": connection})
        reference = connection.get("credential_ref") if isinstance(connection, dict) else None
        review.items.append({
            "kind": "알림 발송(Discord)", "name": str(policy.get("channel_id", "")), "command": [],
            "detail": f"연결 {policy.get('connection_id') or '없음'} · 인증 환경변수 {reference or '없음'}",
            "warning": True, "badge": "인증값 전송",
        })  # fmt: skip
    if sent:  # only then: folders without notifications keep their digest
        review.canonical["notifications"] = sent


def _connections(root, review: Review) -> None:
    from agent_dev.adapters.integrations import Integrations

    try:
        rows = Integrations(Path(root)).list()
    except (DomainError, OSError, sqlite3.Error, *SHAPE_ERRORS):
        _unread(review, "MCP 연결")
        return
    with _guard(review, "MCP 연결"):
        local = [row for row in rows if not row.get("shared")]
        review.canonical["mcp"] = local
        _connection_items(local, review)


def _connection_items(local: list, review: Review) -> None:
    for row in local:
        name = str(row.get("name") or row.get("id"))
        if row.get("transport") == "stdio":
            keys = [str(key) for key in row.get("environment_keys") or []]
            review.items.append({
                "kind": "MCP 서버", "name": name, "command": _argv(row.get("command")),
                **({"detail": "넘길 환경변수 " + ", ".join(keys)} if keys else {}),
            })  # fmt: skip
        else:  # sends this computer's credential variable to the address
            review.items.append({
                "kind": "MCP 연결(원격)", "name": name, "command": [],
                "detail": f"주소 {row.get('endpoint') or '없음'} · 인증 환경변수 {row.get('credential_ref') or '없음'}",
                "warning": bool(row.get("credential_ref")), "badge": "인증값 전송",
            })  # fmt: skip


def _dedupe(items: list[dict]) -> list[dict]:
    seen, unique = set(), []
    for item in items:
        key = json.dumps(item, sort_keys=True, ensure_ascii=False)
        if key not in seen:
            seen.add(key)
            unique.append(item)
    return unique


def _outside(root, settings: dict, review: Review, profile_names: frozenset | set = frozenset()) -> None:
    messenger = environment = None
    try:
        messenger = trust_outside.messenger(root)
    except OutsideUnreadable:
        _unread(review, "메신저 설정")
    try:
        environment = trust_outside.environment(root)
    except OutsideUnreadable:
        _unread(review, "환경변수 파일")
    review.canonical["messenger"] = messenger
    review.canonical["environment"] = environment
    try:
        review.outside = digest({"messenger": messenger, "environment": environment})
    except ValueError:  # NaN / Infinity in a hand-made file: canonical JSON refuses it
        _unread(review, "메신저 설정")
        review.outside, messenger = "", None
        review.canonical["messenger"] = None  # unreadable already blocks the approval
    acts = _acts(messenger, review)
    if acts is not None and acts["enabled"]:
        commands = [name for name, on in acts["commands"].items() if on is True]
        bots = [name for name, on in acts["bot_commands"].items() if on is True]
        review.items.append({
            "kind": "메신저(슬랙) 리스너", "name": str(acts["channel_id"] or ""),
            "command": [],
            "detail": (
                f"허용 사용자 {_ids(acts['allowed_user_ids'])} · 허용 봇 {_ids(acts['allowed_bot_ids'])}"
                f" · 명령 {', '.join(commands) or '없음'} · 봇 명령 {', '.join(bots) or '없음'}"
                f" · 알림 {'켬' if acts['notify'] else '끔'} · Socket Mode {'켬' if acts['socket_mode'] else '끔'}"
            ),
        })  # fmt: skip
    names = set(profile_names)
    with _guard(review, "프로젝트 설정"):
        names |= {n for n in settings.get("environment_keys") or [] if isinstance(n, str)}
    if environment:
        names |= set(environment["values"]) | set(environment["vault"])
    for name in sorted(n for n in names if isinstance(n, str)):
        review.items.append({"kind": "환경변수 이름", "name": name, "command": [], "warning": routes_ai_requests(name)})


def _acts(messenger, review: Review) -> dict | None:
    """The messenger settings as the listener will act on them (defaults filled in), checked the way
    a save checks them: a value the screen could not have saved (a non-bool switch, an ID list
    that is a string, …) makes the file unreadable rather than shown narrower than it acts."""
    if not isinstance(messenger, dict):
        return None
    from agent_dev.adapters.messenger import effective, normalize_settings

    try:
        return normalize_settings(effective(messenger))
    except (AttributeError, TypeError, ValueError, DomainError):
        _unread(review, "메신저 설정")
        return None


STATES = {"read": "읽음", "unreadable": "읽지 못함", "not_read": "읽기 한도로 내용 안 봄", "link": "링크(따라가지 않음)"}


def _tool_configs(root, review: Review) -> None:
    """Other AI tools' settings anywhere in the project folder (T-114): listed with what they may
    change, and in the digest (path, kind, read state, warnings) only when there are some."""
    found = tool_configs.scan(Path(workspace_trust.locations_for(root).source_root))
    if not found["rows"] and not found["partial"]:
        return
    for path, _kind, state, marks in found["rows"][:50]:
        review.items.append({
            "kind": "프로젝트의 AI 도구 설정", "name": path, "command": [],
            "detail": str(STATES.get(state, state)) + (" · 주의: " + ", ".join(marks) if marks else "")
            + " · 그 도구를 이 폴더에서 열면 적용될 수 있음(Codex는 신뢰한 프로젝트의 .codex 설정을 역할 실행에도 적용할 수 있음)",
        })  # fmt: skip
    if len(found["rows"]) > 50:
        review.items.append({"kind": "프로젝트의 AI 도구 설정", "name": f"외 {len(found['rows']) - 50}개", "command": [], "detail": "목록 생략"})
    if found["partial"]:
        review.items.append({"kind": "프로젝트의 AI 도구 설정", "name": "일부만 검사", "command": [],
                             "detail": "폴더가 커서 검사 한도(항목 10만 개)까지만 찾았습니다."})  # fmt: skip
    review.canonical["tool_configs"] = {"rows": found["rows"], "partial": found["partial"]}


def _roles(root, review: Review) -> None:
    """Role instruction overrides a run would put into the AI's instructions (D2, T-63): listed,
    and in the digest only when there is one, so folders without them keep their digest."""
    from agent_dev.core.io import UnsafeFile, read_regular_file
    from agent_dev.domain.content import content_digest

    directory = Path(workspace_trust.locations_for(root).role_dir)
    if not directory.exists() and not directory.is_symlink():
        return
    if directory.is_symlink() or not directory.is_dir():
        _unread(review, "역할 지시 재정의")
        return
    rows = []
    try:
        entries = sorted(directory.iterdir())
        if sum(1 for path in entries if path.suffix.lower() == ".md") > ROLE_FILES:
            raise OSError("too many role override files")
        for path in entries:
            if path.suffix.lower() != ".md":  # developer.MD opens as developer.md on macOS/Windows
                continue
            data = read_regular_file(path, ROLE_LIMIT)
            data.decode("utf-8")
            rows.append([path.name, content_digest(data)])
            review.role_files.append((path.name, data))
            review.items.append({
                "kind": "역할 지시 재정의", "name": path.name, "command": [],
                "detail": f"{len(data)}바이트 · AI 지시에 들어감 · 권한은 바꾸지 못함",
            })  # fmt: skip
    except (UnsafeFile, OSError, UnicodeDecodeError):
        _unread(review, "역할 지시 재정의")
        return
    if rows:
        review.canonical["role_overrides"] = rows


def _scan(root, found: Review) -> dict | None:
    """safe-anything warnings on the MCP commands and role overrides (never in the digest, D10)."""
    from agent_dev.adapters import security_scan

    servers = [row for row in found.canonical.get("mcp") or [] if isinstance(row, dict)]
    if not servers and not found.role_files:
        return None
    try:
        target = digest({"mcp": servers, "roles": found.canonical.get("role_overrides")})
    except ValueError:
        return None
    locations = workspace_trust.locations_for(root)
    workspace = str(Path(locations.config_root).resolve())

    def build(staged):
        from agent_dev.adapters import scan_staging

        security_scan.add_mcp(staged, servers)
        for index, (name, data) in enumerate(found.role_files):
            scan_staging.add(staged, f"역할 지시 재정의/{name}", data, instructions=True, copy=f"roles/{index}/{name}")

    return security_scan.cached_scan(workspace, "trust", "settings", target, build, locations=locations,
                                     forbidden=(locations.source_root, locations.config_root))  # fmt: skip


def _hooks(root, review: Review) -> None:
    from agent_dev.adapters import ai_hooks

    try:
        hooks = ai_hooks.read_hooks(Path(status(root)["source_root"]))["events"]
    except (DomainError, OSError, ValueError):
        review.items.append({"kind": "훅 (별도 승인 필요)", "name": "훅 파일을 읽지 못함", "command": []})
        return
    for event, rows in hooks.items():
        for row in rows:
            review.items.append({"kind": f"훅 ({event}, 별도 승인 필요)", "name": row["name"], "command": row["run"], **reach_detail(row)})


def collect(root) -> Review:
    """Everything a trusted workspace would use, whether it is trusted or not."""
    review = Review()
    locations = workspace_trust.locations_for(root)
    database = locations.state_db
    review.db_identity = workspace_trust.database_identity(database) if database.is_file() else None
    settings = _settings(root, review) if database.is_file() else {}
    _commands(settings, review)
    profile_names = _profiles(
        database, review, Path(locations.source_root).resolve(), str(settings.get("project_id") or "") or None
    )
    _connections(root, review)
    _outside(root, settings, review, profile_names)
    _roles(root, review)
    _tool_configs(root, review)
    _hooks(root, review)  # separately approved: listed, not part of the digest
    review.items = _dedupe(review.items)
    target = {
        "config": str(Path(locations.config_root).resolve()),
        "database": str(Path(database).expanduser().resolve()),
        "identity": review.db_identity,
    }
    try:
        review.digest = digest({"canonical": review.canonical, "target": target})
    except ValueError:
        _unread(review, "프로젝트 설정")
        review.digest = ""
    return review


def review(root) -> dict:
    """What DevRoster would run from this folder's settings, for the user to read before trusting."""
    result = status(root)
    if not result["needs_trust"]:
        return dict(result, items=[], readable=True, digest="")
    found = collect(root)
    scan = None if result["trusted"] else _scan(root, found)  # warnings only, outside the digest
    return dict(
        result,
        scan=scan,
        items=[] if result["trusted"] else found.items,
        digest=found.digest,
        readable=not found.unreadable,
        unreadable=found.unreadable,
        causes=found.causes,
    )


DIGEST = re.compile(r"[0-9a-f]{64}")


def approve(root, digest_value, actor: str) -> dict:
    """Trust the folder only if it is still exactly what the user reviewed (``digest_value``).

    The whole check-and-record runs under the setup lock, so DevRoster's own saves wait; a write
    that skips the lock is caught by the ledger transaction (trust_approvals.trust)."""
    if not isinstance(digest_value, str) or not DIGEST.fullmatch(digest_value):
        raise DomainError(ErrorCode.INVALID_INPUT, "확인한 설정 목록의 값이 필요합니다. 목록을 다시 불러와주세요.")
    from agent_dev.adapters import trust_approvals

    if status(root)["needs_trust"]:
        with trust_outside.setup_lock(root):
            found = collect(root)
            if found.unreadable:
                raise DomainError(
                    ErrorCode.APPROVAL_REQUIRED,
                    "설정을 읽지 못해 신뢰할 수 없습니다: " + ", ".join(found.unreadable),
                )
            if found.digest != digest_value:
                raise DomainError(ErrorCode.STALE_VERSION, "확인한 뒤 설정이 바뀌었습니다. 목록을 다시 확인해주세요.")
            trust_approvals.trust(root, actor, expected_db=found.db_identity, outside=found.outside)
    return review(root)
