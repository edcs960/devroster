"""Project-scoped MCP application service with explicit read operations and evidence."""

import os
import re
import time
from pathlib import Path
from typing import Any, NoReturn
from urllib.parse import urlencode, urlsplit

from agent_dev.adapters import launch_identity, mcp_isolation, trust_approvals
from agent_dev.adapters.environment import read_environment, validate_key
from agent_dev.adapters.integration_arguments import bound_arguments
from agent_dev.adapters.integration_catalog import catalog, provider
from agent_dev.adapters.integration_store import IntegrationStore
from agent_dev.adapters.mcp_client import McpClient, remote_address
from agent_dev.domain import launch_policy
from agent_dev.domain.content import canonical, digest, redact
from agent_dev.domain.errors import DomainError, ErrorCode
from agent_dev.domain.mcp_protocol import annotation_conflict, schema_refusal, validate_arguments

IDENTIFIER = re.compile(r"[a-zA-Z][a-zA-Z0-9_-]{0,79}")
FIELDS = {
    "id",
    "provider",
    "name",
    "transport",
    "endpoint",
    "command",
    "credential_ref",
    "scopes",
    "enabled",
    "local",
    "operations",
    "bound_arguments",
    "environment_keys",
    "supported_client",
    "token_mode",
    "oauth_client_id",
    "network",  # T-125: a stdio server's network, stored only when allowed
}


def invalid(message, code=ErrorCode.INVALID_INPUT) -> NoReturn:
    raise DomainError(code, message)


def network_default(config) -> bool:
    """A new connection of a catalog server that needs the network starts with it allowed (T-125)."""
    try:
        return provider(config.get("provider", "")).get("network") is True
    except DomainError:
        return False


def _attempted(attempt):
    client = attempt.get("client")
    return mcp_isolation.summary(getattr(client, "isolation", None) if client is not None else attempt.get("isolation"))


def _record(row, attempt):
    """A check result keeps the isolation of this attempt (none for a remote connection)."""
    found = _attempted(attempt)
    if found is None:
        row.pop("isolation", None)
    else:
        row["isolation"] = found


def unusable_notice(schemas) -> str:
    """The tools whose input schema DevRoster cannot check (they are refused when called, T-59)."""
    refused = [(name, why) for name, schema in sorted(schemas.items()) if (why := schema_refusal(schema))]
    if not refused:
        return ""
    shown = ", ".join(f"{name if len(name) <= 60 else name[:60] + '…'}({why})" for name, why in refused[:3])
    return f" 일부 입력이 거부될 수 있는 도구: {shown}" + (f" 외 {len(refused) - 3}개." if len(refused) > 3 else ".")


class Integrations:
    def __init__(self, root, *, client_factory=McpClient):
        self.store, self.client_factory = IntegrationStore(root), client_factory
        self.root, self.project = self.store.root, self.store.project
        from agent_dev.adapters.integration_oauth import IntegrationOAuth

        self.oauth = IntegrationOAuth(self.store.config)

    def catalog(self):
        return catalog()

    def list(self):
        return self.store.list()

    def show(self, key):
        return self.store.get(key)

    def configure(self, config, expected_version=0, *, _persist=True):
        if isinstance(config, dict) and "network" not in config and _persist:
            # T-125: an edit that does not say keeps what was allowed; a new one gets the catalog's
            existing = next((r for r in self.list() if r["id"] == config.get("id")), None)
            config = dict(config, network=existing.get("network") is True if existing else network_default(config))
        row = self.connection_row(config, self.project)
        from agent_dev.adapters.environment import refuse_settings_as_credentials, setup_lock

        if not _persist:
            refuse_settings_as_credentials(self.store.config, [row["credential_ref"], *row["environment_keys"]])
            return row
        with setup_lock(self.store.config):  # checked and saved while no classification is saved
            refuse_settings_as_credentials(self.store.config, [row["credential_ref"], *row["environment_keys"]])
            return self.store.save(row, expected_version)

    @staticmethod
    def connection_row(config, project):
        """A validated, credential-free connection row (project or shared definition)."""
        if not isinstance(config, dict) or set(config) - FIELDS:
            invalid("연결 설정에는 등록된 필드와 credential 참조만 입력해주세요.")
        key, provider_id = config.get("id", ""), config.get("provider", "")
        if not isinstance(key, str) or not IDENTIFIER.fullmatch(key):
            invalid("연결 ID는 영문으로 시작하는 이름이 필요합니다.")
        base = provider(provider_id)
        row: dict[str, Any] = dict(
            config,
            id=key,
            provider=provider_id,
            project_id=project,
            name=config.get("name", base["name"]),
            transport=config.get("transport", base["transport"]),
            endpoint=config.get("endpoint", base["endpoint"]),
            command=config.get("command", base["command"]),
            scopes=config.get("scopes", []),
            credential_ref=config.get("credential_ref", ""),
            enabled=config.get("enabled", True),
            local=config.get("local", False),
            bound_arguments=config.get("bound_arguments", {}),
            environment_keys=config.get("environment_keys", []),
            token_mode=config.get("token_mode", "balanced"),
            network=config.get("network", False),  # absent: not allowed (a stored row, a definition)
            state="configured",
            checked_at=None,
            schema_digest="",
            tool_schemas={},
        )
        if not isinstance(row["network"], bool):
            invalid("네트워크 허용은 참/거짓이어야 합니다.")
        if row["network"] is not True or row["transport"] != "stdio":
            row.pop("network")  # stored only when allowed: an existing row keeps its bytes and digests
        if (
            not isinstance(row["enabled"], bool)
            or not isinstance(row["local"], bool)
            or row["token_mode"] not in {"off", "balanced", "aggressive"}
        ):
            invalid("활성화/토큰 절약 설정을 확인해주세요.")
        if (
            not isinstance(row["name"], str)
            or len(row["name"]) > 120
            or not isinstance(row["bound_arguments"], dict)
        ):
            invalid("연결 이름/고정 입력값을 확인해주세요.")
        for label in ("scopes", "command", "environment_keys"):
            if (
                not isinstance(row[label], list)
                or len(row[label]) > 100
                or any(
                    not isinstance(v, str) or not v or len(v) > 1000 or "\x00" in v
                    for v in row[label]
                )
            ):
                invalid("MCP 범위/실행 인수/환경변수 이름을 확인해주세요.")
        for name in [
            *row["environment_keys"],
            *([row["credential_ref"]] if row["credential_ref"] else []),
        ]:
            validate_key(name)
        if row["transport"] in {"http", "api"}:
            if row["transport"] == "api" and provider_id != "figma":
                invalid("이 제공자의 REST 대체 연결을 지원하지 않습니다.")
            if row["transport"] == "http":
                parsed = urlsplit(row["endpoint"])
                if (
                    not row["local"]
                    and base["endpoint"]
                    and parsed.hostname != urlsplit(base["endpoint"]).hostname
                ):
                    invalid("제공자의 공식 MCP 주소를 사용해주세요.")
                remote_address(row["endpoint"], local=row["local"])
        elif row["transport"] == "stdio":
            if not row["command"] and row["enabled"]:
                invalid("설치된 MCP 실행 파일과 인수가 필요합니다.")
            reason = launch_policy.blocked(row["command"], environment=row["environment_keys"]) if row["command"] else ""
            if reason:
                invalid(reason)
        else:
            invalid("지원되는 MCP 연결 방식이 아닙니다.")
        if provider_id == "figma" and row["transport"] == "api":
            base["operations"] = {
                name: {"tool": name, "capability": "design.read"}
                for name in ("get_file", "get_nodes", "get_images")
            }
        operations = config.get("operations", base["operations"])
        if not isinstance(operations, dict) or len(operations) > 100:
            invalid("명시적인 도구 권한 매핑이 필요합니다.")
        for name, spec in operations.items():
            if (
                not isinstance(name, str)
                or len(name) > 100
                or not isinstance(spec, dict)
                or set(spec) - {"tool", "capability", "fixed_arguments"}
            ):
                invalid("도구 이름/권한 매핑을 확인해주세요.")
            if provider_id != "custom" and name not in base["operations"]:
                invalid("이 제공자의 검증된 읽기 도구만 등록할 수 있습니다.")
            if (
                not isinstance(spec.get("tool"), str)
                or not isinstance(spec.get("capability"), str)
                or not spec["capability"].endswith(".read")
            ):
                invalid("읽기 기능과 실제 도구 이름을 명시해주세요.")
            if provider_id != "custom" and (
                spec["tool"] != base["operations"][name]["tool"]
                or spec["capability"] != base["operations"][name]["capability"]
            ):
                invalid("검증된 도구 이름을 변경할 수 없습니다.")
        row["operations"] = operations
        if len(canonical(row).encode()) > 100_000:
            invalid("연결 설정이 너무 큽니다.")
        return row

    def shared_state(self, row):
        """None when usable; otherwise why a shared binding is blocked right now."""
        if not row.get("shared"):
            return None
        from agent_dev.adapters.shared_binding_state import binding_state

        return binding_state(row["shared"])

    def _require_shared(self, row):
        reason = self.shared_state(row)
        if reason:
            invalid(
                "공통 연결이 비활성화되었거나 없어 사용할 수 없습니다: " + reason,
                ErrorCode.CAPABILITY_UNAVAILABLE,
            )

    def _credentials(self, row):
        if row.get("shared"):
            # Shared bindings resolve only their selected reference, inside this workspace.
            reference = row["shared"].get("credential", "")
            if not reference:
                return ""
            from agent_dev.adapters.credential_store import CredentialStore

            locations = self.store.locations
            values = CredentialStore(locations).resolve(
                reference, locations.workspace_id, row["endpoint"]
            )
            return next(iter(values.values()))
        values = read_environment(self.store.config, keys=[row["credential_ref"]] if row["credential_ref"] else [])
        return (
            values.get(row["credential_ref"], os.environ.get(row["credential_ref"], ""))
            if row["credential_ref"]
            else ""
        ) or self.oauth.token(row["id"], row["endpoint"])

    def _credential_or_empty(self, row):
        try:
            return self._credentials(row)
        except DomainError as error:
            if error.code != ErrorCode.AUTH_REQUIRED:
                raise
            return ""

    def launch(self, key, fresh=False):
        """What starting this stdio connection runs here, for the user to confirm.

        The command table (domain.launch_policy) only steers people away from install-on-run
        launchers, shells and wrappers; it cannot tell a safe program from ``python3 -c``. The
        boundary is this: a stdio server starts only after the user confirmed the resolved
        executable, its contents and those of script arguments, its arguments and the
        environment names it receives (T-114). Any change asks again. ``fresh`` measures the
        files anew (right before a launch); listings may reuse a measurement of unchanged files.
        """
        row = key if isinstance(key, dict) else self.show(key)
        if row.get("transport") != "stdio" or not row.get("command"):
            invalid("로컬 실행(stdio) 연결만 실행 확인이 필요합니다.")
        measured = launch_identity.measure(self.root, row["command"], fresh)
        executable = measured["executable"]
        base = {"executable": executable, "command": list(row["command"]), "environment_keys": sorted(row["environment_keys"]),
                **({"network": True} if mcp_isolation.network(row) else {})}  # allowing it asks again (T-125)
        value = digest(dict(base, v=2, content=measured["content"], scripts=measured["scripts"]))
        from agent_dev.adapters import workspace_trust

        stored = workspace_trust.command_approval_item(self.store.config, row["id"])
        blocked = launch_policy.blocked(row["command"], measured["real_path"], row.get("environment_keys", ()))
        usable = bool(executable) and not blocked and not measured["problem"]
        # Confirmed before T-114 (no contents in the digest): accepted, recorded at the first launch (U2).
        legacy = usable and bool(stored) and stored.get("digest") == digest(base) and not stored.get("base")
        return {
            "id": row["id"],
            "name": row["name"],
            "executable": executable,
            "real_path": measured["real_path"],
            "arguments": list(row["command"][1:]),
            "environment_keys": base["environment_keys"],
            "fingerprint": measured["content"][:12],
            "scripts": [[path, value_[:12]] for path, value_ in measured["scripts"]],
            "digest": value,
            "base": digest(base),
            "found": bool(executable),
            "blocked": blocked,
            "problem": measured["problem"],
            "content_changed": usable and bool(stored) and stored.get("base") == digest(base) and stored.get("digest") != value,
            "legacy": legacy,
            "approved": usable and (stored.get("digest") == value or legacy),
            # What it will run with (T-125): shown beside the command, never part of the digest.
            "isolation": mcp_isolation.preview(row, measured["real_path"], self._profile()),
        }

    def launch_scan(self, key):
        """safe-anything warnings on this launch command, for the confirmation only (T-63 1b):
        never part of the launch digest or the approval."""
        from agent_dev.adapters import security_scan

        row = key if isinstance(key, dict) else self.show(key)
        launch = self.launch(row)
        workspace = str(Path(self.store.config).resolve())
        locations, forbidden = security_scan.boundary(self.store.config)
        return security_scan.cached_scan(workspace, "launch", row["id"], launch["digest"],
                                         lambda staged: security_scan.add_mcp(staged, [row]),
                                         locations=locations, forbidden=forbidden)  # fmt: skip

    def approve_launch(self, key, digest_value, actor="local-user"):

        launch = self.launch(key, fresh=True)
        if not launch["found"]:
            invalid("MCP 실행 파일을 찾을 수 없습니다. 먼저 설치하거나 경로를 확인해주세요.")
        if launch["blocked"] or launch["problem"]:
            invalid(launch["blocked"] or launch["problem"])
        if digest_value != launch["digest"]:
            invalid(
                "확인한 뒤에 실행 명령이 바뀌었습니다. 다시 열어 확인해주세요.",
                ErrorCode.STALE_VERSION,
            )
        trust_approvals.approve_command(self.store.config, launch["id"], launch["digest"], actor, launch["base"])
        return self.launch(key, fresh=True)

    def _require_trust(self, row):
        """A project's own connection came with its settings: a stdio command to run, or an address
        that receives this computer's credential. Either needs the settings trusted (T-58)."""
        if not row.get("shared"):
            from agent_dev.adapters import workspace_trust

            workspace_trust.require(
                self.store.config, "MCP 서버 실행" if row.get("transport") == "stdio" else "MCP 연결 사용"
            )

    def _annotations(self, row, tools):
        """A custom connection declares its tools read-only: refuse a tool its server marks as
        writing (T-114). Catalog providers' tools are reviewed with the catalog, not judged here."""
        if row.get("provider") != "custom":
            return
        used = {op["tool"] for op in row.get("operations", {}).values()}
        conflicts = [f"{tool.get('name')}: {reason}" for tool in tools if isinstance(tool, dict)
                     and tool.get("name") in used and (reason := annotation_conflict(tool))]  # fmt: skip
        if conflicts:
            invalid("읽기 도구로 등록한 도구를 서버가 쓰기 도구로 표시해 쓰지 않습니다. " + "; ".join(conflicts[:3]),
                    ErrorCode.POLICY_VIOLATION)  # fmt: skip

    def _profile(self):
        from agent_dev.adapters.project_setup import ProjectSetup

        try:
            return ProjectSetup(self.root).current_profile()[2]
        except (DomainError, OSError, ValueError):
            return None  # no profile: an MCP server still runs isolated ("prefer")

    def _client(self, row, timeout=30, attempt=None):
        """``attempt`` (a dict) keeps this attempt's client or refused isolation for the caller's
        record, even when the client then fails to start (T-125)."""
        attempt = {} if attempt is None else attempt
        attempt.clear()  # only this attempt: a check's read never reports its list's client
        self._require_trust(row)
        launch = self.launch(row, fresh=True) if row.get("transport") == "stdio" else None
        if launch and launch["approved"] and launch["legacy"]:
            # U2: the earlier confirmation moves to this measurement, only if no one changed it since.
            moved = trust_approvals.approve_command(self.store.config, launch["id"], launch["digest"], "migration:T-114",
                                                    launch["base"], expected=launch["base"])  # fmt: skip
            launch = dict(launch, approved=moved)
        if launch and (launch["blocked"] or launch["problem"]):
            invalid(launch["blocked"] or launch["problem"])
        if launch and not launch["approved"]:
            raise DomainError(
                ErrorCode.APPROVAL_REQUIRED,
                "이 MCP 서버가 실제로 실행할 명령을 아직 확인하지 않았습니다. 외부 도구 연결 "
                "화면의 '실행 확인'(또는 `devroster integration launch <연결 ID>`)에서 실행 파일 경로와 "
                "인수를 확인해주세요.",
            )
        values = read_environment(self.store.config, keys=row["environment_keys"])
        config: dict[str, Any] = dict(
            row,
            _environment={
                key: values.get(key, os.environ.get(key, "")) for key in row["environment_keys"]
            },
        )
        if launch:
            config["_executable"] = launch["executable"]  # run exactly what was measured (T-114)
        options = {}
        if launch:  # after the approval and the launch policy (T-125)
            try:
                sandbox, isolation = mcp_isolation.decide(row, launch["real_path"], profile=self._profile(),
                                                          locations=mcp_isolation.locations_of(self.store.config),
                                                          timeout=timeout)  # fmt: skip
            except DomainError as exc:
                attempt["isolation"] = {"state": "refused", "reason": str(exc)}
                raise
            options = {"sandbox": sandbox, "isolation": isolation}
        client = attempt["client"] = self.client_factory(config, credential=self._credentials(row), cwd=self.root,
                                                         timeout=timeout, **options)  # fmt: skip
        return client

    def check(self, key, *, operation="", arguments=None, scope=""):
        row, base = self.show(key), provider(self.show(key)["provider"])
        masks, attempt = (), {}
        if operation or row["transport"] == "api":
            from agent_dev.adapters.secrets import require_readable

            # D-20: a real read (an operation, or the API check that reads a file) returns or
            # stores content; refuse before anything is requested or the connection state changes.
            masks = require_readable(self.store.config)
        if not row["enabled"]:
            state, message = "disabled", "연결이 비활성화되어 있습니다."
        elif self.shared_state(row):
            state, message = "disabled", "공통 연결이 비활성화되었거나 없습니다."
        elif (
            base["supported_client_only"]
            and row["transport"] == "http"
            and not row.get("supported_client")
        ):
            state, message = (
                "auth_required",
                "지원 MCP 클라이언트 인증을 확인하거나 Figma REST 연결을 선택해주세요.",
            )
        elif row["transport"] == "stdio" and self.launch(row)["blocked"]:  # before any install advice
            state, message = "error", self.launch(row)["blocked"]
        elif row["transport"] == "stdio" and not self.launch(row)["found"]:
            state, message = "installation_required", "MCP 실행 파일을 먼저 설치해주세요."
        elif row["transport"] == "stdio" and self.launch(row)["problem"]:
            state, message = "error", self.launch(row)["problem"]
        elif row["transport"] == "stdio" and not self.launch(row)["approved"]:
            state = "approval_required"
            message = (
                "실제로 실행할 명령을 아직 확인하지 않았습니다. '실행 확인'에서 실행 파일 경로와 "
                "인수를 확인해주세요."
            )
        elif (
            row["transport"] in {"http", "api"}
            and base["auth"] != "none"
            and not self._credential_or_empty(row)
        ):
            state, message = (
                "auth_required",
                "환경 설정에서 credential 참조 또는 OAuth 인증을 연결해주세요.",
            )
        else:
            try:
                if row["transport"] == "api":
                    if not scope:
                        invalid("실제 접근할 Figma 파일 key를 입력해주세요.")
                    result = self._figma(row, scope)
                    row["state"], row["checked_at"], row["message"] = (
                        "ready",
                        time.time(),
                        "선택한 Figma 파일 읽기 성공",
                    )
                    self.store.save(row, row["version"])
                    return dict(self.show(key), sample=redact(result, (*masks, self._credentials(row))))
                with self._client(row, attempt=attempt) as client:
                    tools = client.tools()
                    row['protocol_version'] = getattr(client, 'protocol_version', '')
                    row['protocol_era'] = getattr(client, 'protocol_era', '')
                selected = {
                    tool["name"]: tool.get("inputSchema", {"type": "object"})
                    for tool in tools
                    if tool["name"] in {v["tool"] for v in row["operations"].values()}
                }
                row["tool_schemas"] = selected
                row["schema_digest"] = digest(selected)
                self._annotations(row, tools)  # a custom read declaration the server contradicts
                state, message = (
                    "partial",
                    "연결 및 도구 목록 확인 완료. 실제 읽기 검사를 실행해주세요.",
                )
                if not selected:
                    message = (
                        "허용 도구가 서버 목록과 다릅니다. 공식 스키마/권한 매핑을 확인해주세요."
                    )
                if row.get('protocol_version'):
                    message += f" MCP {row['protocol_version']} ({row['protocol_era']})."
                message += unusable_notice(selected)
                row.update(state=state, checked_at=time.time(), message=message)
                _record(row, attempt)
                self.store.save(row, row["version"])
                if operation:
                    bundle = self.call(key, operation, arguments or {}, scope=scope, _checking=True, _attempt=attempt)
                    row = self.show(key)
                    row.update(
                        state="ready", checked_at=time.time(), message=(
                            "등록 범위의 실제 읽기 성공" +
                            (f" MCP {row['protocol_version']} ({row['protocol_era']})."
                             if row.get('protocol_version') else '') + unusable_notice(row.get("tool_schemas", {}))
                        ),
                        last_read_digest=bundle["artifact_digest"]
                    )
                    _record(row, attempt)  # the read's own attempt
                    return self.store.save(row, row["version"])
                return self.show(key)
            except (DomainError, OSError, ValueError) as exc:
                from agent_dev.adapters.secrets import SecretsUnreadable

                if isinstance(exc, SecretsUnreadable):
                    raise  # about this computer's stored values, not this connection: keep its state
                row = self.show(key)
                state = (
                    "auth_required"
                    if isinstance(exc, DomainError) and exc.code == ErrorCode.AUTH_REQUIRED
                    else "error"
                )
                message = (
                    str(exc)
                    if isinstance(exc, DomainError)
                    else "연결 검사에 실패했습니다. 설치/입력/서버 상태를 확인해주세요."
                )
        row.update(state=state, checked_at=time.time(), message=message)
        _record(row, attempt)  # this attempt's isolation (none when nothing started), never an earlier one's
        return self.store.save(row, row["version"])

    def _bound(self, row, arguments, scope):
        return bound_arguments(row, arguments, scope)

    def call(
        self, connection_id, operation, arguments, *, scope="", _checking=False, expected_grant=None,
        timeout_seconds=30, extract=None, limit=None, _attempt=None
    ):
        """Read through an approved operation. Internal only (never from HTTP/CLI input):
        ``extract(content) -> (content, found)`` runs before anything is redacted, cached or
        logged, so download URLs and image blocks never reach storage (T-28); ``found`` is returned
        as ``bundle["extracted"]``. ``limit`` widens the delivered size, up to 300,000 bytes."""
        if limit is not None and (type(limit) is not int or not 1 <= limit <= 300_000):
            invalid("자료 크기 한도를 확인해주세요.")
        if type(timeout_seconds) is not int or not 1 <= timeout_seconds <= 30:
            invalid("도구 실행 제한은 1~30초입니다.")
        row = self.show(connection_id)
        self._require_shared(row)
        if not row["enabled"] or not _checking and row["state"] != "ready":
            invalid("실제 읽기 검사를 완료한 연결이 필요합니다.", ErrorCode.CAPABILITY_UNAVAILABLE)
        if expected_grant is not None:
            from agent_dev.domain.integration_binding import binding_digest

            if binding_digest(row) != expected_grant.get("binding_digest") or row[
                "schema_digest"
            ] != expected_grant.get("schema_digest"):
                invalid(
                    "승인 후 연결 설정/도구 스키마가 변경되었습니다. 새 작업 snapshot이 필요합니다.",
                    ErrorCode.STALE_VERSION,
                )
        spec = row["operations"].get(operation)
        if spec is None:
            invalid("허용된 읽기 도구를 선택해주세요.", ErrorCode.POLICY_VIOLATION)
        if spec["capability"] == "browser.read":
            invalid("브라우저 읽기는 격리 세션·현재 페이지 origin 검증을 지원하는 호스트가 필요합니다. 현재 제품 연결은 도구 목록만 확인합니다.", ErrorCode.CAPABILITY_UNAVAILABLE)
        operation_fixed = spec.get("fixed_arguments", {})
        if not isinstance(operation_fixed, dict) or any(
            key in arguments and arguments[key] != value for key, value in operation_fixed.items()
        ):
            invalid("도구의 고정 입력값을 변경할 수 없습니다.", ErrorCode.POLICY_VIOLATION)
        args = self._bound(row, dict(arguments, **operation_fixed), scope)
        from agent_dev.adapters.secrets import require_readable

        # D-20: refuse before anything is requested from the server; the content is stored and
        # later handed to AI roles, masked with exactly this list.
        masks = require_readable(self.store.config)
        attempt: dict = {} if _attempt is None else _attempt  # a check's read records it as its own
        if row["transport"] == "api":
            content = self._figma(row, scope, operation, args, timeout_seconds)
        else:
            try:
                with self._client(row, timeout_seconds, attempt=attempt) as client:
                    client.tool_guard = lambda tool: self._annotations(row, [tool])  # on a refreshed list too
                    tools = client.tools()
                    self._annotations(row, tools)
                    schemas = {
                        t["name"]: t.get("inputSchema", {"type": "object"})
                        for t in tools
                        if t["name"] in row["tool_schemas"]
                    }
                    if digest(schemas) != row["schema_digest"]:
                        invalid(
                            "도구 스키마가 변경되었습니다. 연결을 다시 검사해주세요.",
                            ErrorCode.STALE_VERSION,
                        )
                    schema = row["tool_schemas"].get(spec["tool"])
                    if schema is None:
                        invalid(
                            "이 서버에서 허용 도구를 사용할 수 없습니다.",
                            ErrorCode.CAPABILITY_UNAVAILABLE,
                        )
                    validate_arguments(schema, args)
                    content = client.call(spec["tool"], args)
            except (DomainError, OSError, ValueError) as exc:
                self.store.event("IntegrationReadFailed", {
                    "connection_id": connection_id, "operation": operation, "scope": scope,
                    "isolation": _attempted(attempt), "code": getattr(getattr(exc, "code", None), "value", type(exc).__name__),
                })  # fmt: skip
                raise
        found = []
        if extract is not None:
            content, found = extract(content)
        secret = self._credentials(row)
        content = redact(content, (*masks, *((secret,) if secret else ())))
        bundle = {
            "provider": row["provider"],
            "connection_id": connection_id,
            "operation": operation,
            "scope": scope,
            "trust": "untrusted_data",
            "content": content,
            "digest": digest(content),
            "fetched_at": time.time(),
        }
        read = {key: value for key, value in bundle.items() if key != "content"}
        if row["transport"] != "api":
            read["isolation"] = _attempted(attempt)  # the event only: the bundle is handed to AI roles
        self.store.event("IntegrationRead", read)
        cache = self.store.locations.cache_root
        directory = cache / "integration-artifacts" / connection_id
        from agent_dev.adapters.project_setup import atomic_json

        for ancestor in (cache, directory.parent, directory):
            if ancestor.is_symlink():
                invalid("자료 저장 위치에 심볼릭 링크를 사용할 수 없습니다.")
        directory.mkdir(parents=True, exist_ok=True)
        path = directory / (bundle["digest"] + ".json")
        if not path.exists():
            atomic_json(path, bundle)
        encoded = canonical(content)
        profile = self._profile()
        token_mode = (profile or {}).get("context_policy", {}).get("token_mode", row["token_mode"])
        limit = limit or (
            20_000
            if token_mode == "off"
            else 12_000
            if token_mode == "balanced"
            else 6000
        )
        bundle.update(
            artifact_digest=bundle["digest"],
            original_bytes=len(encoded.encode()),
            delivered_bytes=min(len(encoded.encode()), limit),
            token_measurement="estimated",
            truncated=len(encoded.encode()) > limit,
        )
        if bundle["truncated"]:
            bundle["content"] = encoded.encode()[:limit].decode(errors="ignore")
        if extract is not None:
            bundle["extracted"] = found
        return bundle

    def _figma(self, row, file_key, operation="get_file", arguments=None, timeout=30):
        self._require_trust(row)
        from agent_dev.adapters.mcp_client import request_remote

        if not re.fullmatch(r"[A-Za-z0-9]{1,120}", file_key) or file_key not in row["scopes"]:
            invalid("등록된 Figma 파일 key가 필요합니다.")
        token = self._credentials(row)
        if not token:
            invalid("Figma PAT를 환경 설정에서 연결해주세요.", ErrorCode.AUTH_REQUIRED)
        arguments = dict(arguments or {})
        allowed = {"file_key", "fileKey", "ids", "depth", "format", "scale"}
        if set(arguments) - allowed:
            invalid("Figma REST 읽기 입력값을 확인해주세요.")
        query = {}
        if "depth" in arguments:
            if type(arguments["depth"]) is not int or not 1 <= arguments["depth"] <= 10:
                invalid("Figma 탐색 깊이는 1~10입니다.")
            query["depth"] = arguments["depth"]
        if operation in {"get_nodes", "get_images"}:
            ids = arguments.get("ids", [])
            if isinstance(ids, str):
                ids = ids.split(",")
            if not isinstance(ids, list) or not 1 <= len(ids) <= 100 or any(
                not isinstance(item, str) or not re.fullmatch(r"[0-9]+:[0-9]+", item) for item in ids
            ):
                invalid("Figma node ID 목록이 필요합니다. 예: 12:34")
            query["ids"] = ",".join(ids)
        if operation == "get_images":
            image_format = arguments.get("format", "png")
            scale = arguments.get("scale", 1)
            if image_format not in {"png", "jpg", "svg", "pdf"} or type(scale) not in {int, float} or not 0.01 <= scale <= 4:
                invalid("Figma 이미지 형식/배율을 확인해주세요.")
            query.update(format=image_format, scale=scale)
            url = "https://api.figma.com/v1/images/" + file_key
        else:
            url = "https://api.figma.com/v1/files/" + file_key
            if operation == "get_nodes":
                url += "/nodes"
            elif operation != "get_file":
                invalid("지원하지 않는 Figma 읽기 기능입니다.")
        if query:
            url += "?" + urlencode(query)
        status, _, value = request_remote(url, headers={"X-Figma-Token": token}, timeout=timeout)
        if status != 200:
            invalid("Figma 파일 읽기에 실패했습니다.")
        return value

    def disable(self, key):
        row = self.show(key)
        row.update(enabled=False, state="disabled")
        return self.store.save(row, row["version"])

    def export(self):
        rows = self.list()
        for row in rows:
            row["operations"] = {
                name: {"tool": spec["tool"], "capability": spec["capability"]}
                for name, spec in row["operations"].items()
            }
        return {
            "schema_version": 1,
            "connections": [
                {
                    k: v
                    for k, v in row.items()
                    if k in {"id", "provider", "name", "transport", "operations", "token_mode"}
                }
                | {"enabled": False}
                # T-125: only an allowed network is written (an older version's import refuses the key;
                # an import without it is off, so off survives the round trip too)
                | ({"network": True} if row.get("network") is True else {})
                for row in rows
            ],
        }

    def import_document(self, document):
        if (
            not isinstance(document, dict)
            or document.get("schema_version") != 1
            or not isinstance(document.get("connections"), list)
            or len(document["connections"]) > 100
        ):
            invalid("MCP 가져오기 문서 형식을 확인해주세요.")
        prepared = []
        used = {row["id"] for row in self.list()}
        for source in document["connections"]:
            if not isinstance(source, dict) or set(source) - {
                "id",
                "provider",
                "name",
                "transport",
                "operations",
                "token_mode",
                "enabled",
                "network",
            }:
                invalid("가져오기에는 credential/자료 범위/경로를 포함할 수 없습니다.")
            item: dict[str, Any] = dict(source, scopes=[], enabled=False, network=source.get("network", False))
            key = item["id"]
            suffix = 1
            while key in used:
                key = item["id"] + "-copy-" + str(suffix)
                suffix += 1
            item["id"] = key
            used.add(key)
            prepared.append(item)
        validated = [self.configure(item, _persist=False) for item in prepared]
        rows = self.store.import_rows(validated)
        return {"imported": len(rows), "connections": rows, "reconnect_required": True}

    def doctor(self):
        return {
            "connections": self.list(),
            "catalog_count": len(catalog()),
            "live_calls_performed": False,
        }

    def cached(self, connection_id, artifact_digest):
        import json
        self.show(connection_id)
        if not re.fullmatch(r"[a-f0-9]{64}", artifact_digest):
            invalid("자료 digest를 확인해주세요.")
        path = (
            self.store.locations.cache_root
            / "integration-artifacts"
            / connection_id
            / (artifact_digest + ".json")
        )
        if any(p.is_symlink() for p in [path, *path.parents[:3]]) or path.stat().st_size > 3_000_000:
            invalid("원문 자료 위치/크기를 확인해주세요.")
        value = json.loads(path.read_text(encoding="utf-8"))
        if value.get("connection_id") != connection_id or value.get("digest") != artifact_digest or digest(value.get("content")) != artifact_digest:
            invalid("원문 자료 무결성 검사에 실패했습니다.")
        from agent_dev.adapters.secrets import registered_secrets
        return redact(value, registered_secrets(self.store.config))
