"""Optional project integration catalog and setup API."""

from agent_dev.adapters.integrations import Integrations
from agent_dev.domain.errors import DomainError, ErrorCode
from agent_dev.ui.local_web import LocalWeb


class IntegrationWeb(LocalWeb):
    prefix = page = "integrations"

    def __init__(self, root):
        super().__init__(root)
        self.service = Integrations(root)

    def get(self, action, query):
        if action == "bootstrap":
            return {
                "catalog": self.service.catalog(),
                "connections": self._connections(),
                "project": self.service.project,
            }
        if action == "shared":
            return self._shared()
        if action == "launch":
            return self.service.launch(query["id"])
        if action == "launch-scan":  # warnings for the confirmation, read separately (T-63 1b)
            return self.service.launch_scan(query["id"])
        if action == "catalog":
            return self.service.catalog()
        if action == "list":
            return self.service.list()
        if action == "detail":
            return self.service.show(query["id"])
        if action == "artifact":
            return self.service.cached(query["id"], query["digest"])
        if action == "export":
            return self.service.export()
        if action == "callback":
            return self.service.oauth.complete(query.get("state", ""), query.get("code", ""), self.service.show)
        return super().get(action, query)

    def _connections(self):
        """Rows for the page: a stdio row also says whether its launch command was confirmed."""
        rows = self.service.list()
        for row in rows:
            if row.get("transport") == "stdio" and row.get("command"):
                row["launch_approved"] = self.service.launch(row)["approved"]
            if row.get("shared"):
                # A shared binding can be blocked now (disabled or missing) whatever the last
                # check said; the page shows this before the stored check state (T-24 U10).
                row["shared_state"] = self.service.shared_state(row)
        return rows

    def _shared(self):
        """What the "use a shared connection" dialog needs: shared definitions (visible keys
        only), this project's credential names (no values) and the project's own rows."""
        from agent_dev.adapters.credential_store import CredentialStore
        from agent_dev.adapters.environment import load_entries, unreadable_keys
        from agent_dev.adapters.shared_integrations import SharedIntegrations

        connections = SharedIntegrations(self.root).versions()
        for entry in connections:
            for version in entry["versions"]:
                name = version.get("credential_ref", "")
                try:
                    saved = bool(name) and CredentialStore.shared_key_saved(entry["connection_id"], name)
                except DomainError:
                    saved = False
                version["credential_saved"] = saved
        config = self.service.store.config
        entries = load_entries(config)
        names = set(entries["values"]) | set(entries["vault"])
        if entries["settings"] is not None:  # never classified: every name stays a candidate
            names -= set(entries["settings"])
        try:
            unreadable = set(unreadable_keys(config))
        except DomainError:
            unreadable = set(entries["vault"])
        return {
            "connections": connections,
            "credential_keys": [
                {"name": name, "readable": name not in unreadable} for name in sorted(names)
            ],
            "local": {
                row["id"]: {
                    "version": row["version"],
                    "shared": (
                        {"connection_id": row["shared"]["connection_id"], "version": row["shared"]["version"]}
                        if row.get("shared")
                        else None
                    ),
                }
                for row in self.service.list()
            },
        }

    def post(self, action, payload):
        service = self.service
        if action == "approve-launch":
            return service.approve_launch(payload["id"], payload["digest"])
        if action == "shared-bind":
            # The same bind as /api/settings/connections/bind, for this server's own workspace
            # only: the page never names a root.
            from agent_dev.adapters.shared_integrations import SharedIntegrations
            from agent_dev.adapters.workspace_locator import configuration_root, workspace_locations

            return SharedIntegrations(self.root).bind(
                workspace_locations(configuration_root(self.root)).workspace_id,
                payload["local_id"],
                payload["connection_id"],
                payload["version"],
                payload["scopes"],
                payload["operations"],
                payload["expected_version"],
                credential_ref=payload.get("credential_ref", ""),
            )
        if action == "configure":
            return service.configure(payload["config"], payload.get("expected_version", 0))
        if action == "check":
            return service.check(
                payload["id"],
                operation=payload.get("operation", ""),
                arguments=payload.get("arguments", {}),
                scope=payload.get("scope", ""),
            )
        if action == "disable":
            return service.disable(payload["id"])
        if action == "import":
            return service.import_document(payload["document"])
        if action == "auth":
            return service.oauth.start(service.show(payload["id"]), payload["redirect_uri"])
        if action == "prepare":
            from agent_dev.adapters.integration_catalog import provider

            row = provider(payload["provider"])
            return {
                "provider": row["id"],
                "official_documentation": row["documentation"],
                "command": row["command"],
                "automatic_install": False,
                "message": "공식 설치 안내에서 버전을 고정하여 설치한 뒤 실행 파일을 등록해주세요.",
            }
        if action == "read":
            return service.call(
                payload["id"],
                payload["operation"],
                payload.get("arguments", {}),
                scope=payload["scope"],
            )
        raise DomainError(ErrorCode.INVALID_INPUT, "기능을 찾을 수 없습니다.")
