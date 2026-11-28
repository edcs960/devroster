from agent_dev.adapters.design_references import DesignReferences
from agent_dev.domain.errors import DomainError
from agent_dev.ui.local_web import LocalWeb


class DesignReferenceWeb(LocalWeb):
    prefix = "design-references"
    page = "references"
    # A changed planning project (StudioError 409) must reach the page as a conflict it can
    # reload on, not as a generic input error (T-24 U10).
    keep_studio_status = True

    def __init__(self, root):
        super().__init__(root)
        self.service = DesignReferences(root)

    def get(self, action, query):
        if action == "bootstrap":
            from agent_dev.adapters.workflow_services import definitions

            return {
                "references": self.service.list(),
                "connections": [
                    r
                    for r in self.service.integrations.list()
                    if r["provider"] in {"figma", "stitch"}
                ],
                "profile": self._profile_target(definitions),
            }
        if action == "attach-target":
            from agent_dev.adapters.studio_store import StudioStore

            return self.service.attach_target(StudioStore(self.root), query["project_id"])
        if action == "detail":
            return self.service.get(query["id"])
        if action == "approved":
            from agent_dev.adapters.workflow_services import definitions

            return self.service.approved(definitions)
        if action == "approval":
            return self.service.approval(query["id"])
        if action == "asset":
            # Images inline with their checked type; HTML only as a plain-text download (never
            # rendered here). Every response keeps nosniff and the page CSP (responses.send).
            from agent_dev.adapters import design_assets

            data, media = design_assets.read(self.service.cache, query.get("name", ""))
            if media == "text/html":
                return data, "text/plain", "design-" + query["name"][:12] + ".html.txt"
            return data, media
        return super().get(action, query)

    def _profile_target(self, definitions):
        # Without a saved project setting the page explains that instead of failing to open.
        try:
            return self.service.profile_target(definitions)
        except DomainError:
            return None

    def post(self, action, payload):
        if action in {"inspect", "reference"}:
            return self.service.inspect(payload["connection_id"], payload["locator"])
        if action == "apply-profile":
            from agent_dev.adapters.workflow_services import definitions

            return self.service.apply_profile(payload["ids"], payload["expected_version"], definitions)
        if action in {"approve", "unapprove"}:
            from agent_dev.adapters.workflow_services import definitions

            if action == "approve":
                return self.service.approve(
                    payload["id"],
                    payload["screens"],
                    payload.get("note", ""),
                    payload["expected_version"],
                    definitions,
                )
            return self.service.unapprove(
                payload["approval_id"], payload["expected_version"], definitions
            )
        if action == "check":
            return self.service.check(payload["approval_id"])
        if action == "attach":
            from agent_dev.adapters.studio_store import StudioStore

            return self.service.attach(
                StudioStore(self.root), payload["project_id"], payload["version"], payload["ids"]
            )
        return super().post(action, payload)
