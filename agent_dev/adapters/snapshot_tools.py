"""Freeze narrowly selected integration grants and cached design references."""

from copy import deepcopy

from agent_dev.adapters.design_references import DesignReferences
from agent_dev.adapters.integrations import Integrations
from agent_dev.domain.content import digest
from agent_dev.domain.errors import DomainError
from agent_dev.domain.integration_binding import binding_digest


def bind(root, resolved):
    app = Integrations(root)
    graph = deepcopy(resolved.get("workflow_graph", {}))
    grants = []
    warnings = []
    if not resolved.get("workflow_legacy", True):
        for role in list(graph.get("nodes", [])):
            if role["kind"] != "role" or not role.get("tools"):
                continue
            previous = None
            for index, connection_id in enumerate(role["tools"][:10]):
                try:
                    row = app.show(connection_id)
                except DomainError:
                    warnings.append(
                        {
                            "node": role["id"],
                            "connection_id": connection_id,
                            "state": "skipped",
                            "reason": "CONNECTION_NOT_REGISTERED",
                        }
                    )
                    continue
                reason = app.shared_state(row)
                if reason:
                    warnings.append(
                        {
                            "node": role["id"],
                            "connection_id": connection_id,
                            "state": "skipped",
                            "reason": reason,
                        }
                    )
                    continue
                operations = list(row["operations"])
                if not operations or not row["scopes"]:
                    warnings.append(
                        {
                            "node": role["id"],
                            "connection_id": connection_id,
                            "state": "skipped",
                            "reason": "OPERATION_OR_SCOPE_NOT_CONFIGURED",
                        }
                    )
                    continue
                operation = operations[0]
                key = "tool-" + digest([role["id"], connection_id, index])[:24]
                node = {
                    "id": key,
                    "kind": "tool",
                    "connection_id": connection_id,
                    "operation": operation,
                    "capability": row["operations"][operation]["capability"],
                    "scope": row["scopes"][0],
                    "arguments": dict(row["bound_arguments"]),
                    "required": False,
                    "budget": {"timeout_seconds": 30},
                }
                graph["nodes"].append(node)
                if previous:
                    graph["edges"].append({"from": previous, "to": key})
                else:
                    for edge in graph["edges"]:
                        if edge["to"] == role["id"]:
                            edge["to"] = key
                previous = key
            if previous:
                graph["edges"].append({"from": previous, "to": role["id"]})
        for node in graph.get("nodes", []):
            if node["kind"] != "tool":
                continue
            try:
                row = app.show(node["connection_id"])
            except DomainError:
                continue
            spec = row["operations"].get(node["operation"])
            if (
                app.shared_state(row)
                or not spec
                or node.get("scope", "") not in row["scopes"]
                or node["capability"] != spec["capability"]
            ):
                continue
            grants.append(
                {
                    "connection_id": row["id"],
                    "operations": [node["operation"]],
                    "capabilities": [spec["capability"]],
                    "scope": node["scope"],
                    "binding_digest": binding_digest(row),
                    "schema_digest": row["schema_digest"],
                }
            )
        from agent_dev.domain.workflow_graph import normalize

        resolved["workflow_graph"] = normalize(graph)
    resolved["tools"] = grants + resolved.get("tools", [])
    resolved["tool_preparation_warnings"] = warnings
    references = resolved.get("design_references", [])
    if isinstance(references, list) and references:
        resolved["design_reference_bundles"] = DesignReferences(root).bundle(references)
    if "approved_designs" in resolved:
        resolved["approved_design_records"] = approved_records(root, resolved["approved_designs"])
        delivery = delivery_nodes(
            resolved.get("workflow_graph", {}), resolved["approved_design_records"]
        )
        if delivery:
            resolved["approved_design_delivery"] = {"nodes": delivery}
    return resolved


def delivery_nodes(graph, records):
    """Which role node receives which approved design (T-28 2/4), frozen with the snapshot."""
    from agent_dev.domain.design_reference import receives
    from agent_dev.domain.role_policy import role_id

    nodes = {}
    for node in graph.get("nodes", []):
        if node.get("kind") != "role" or not node.get("role_id"):
            continue
        role = role_id(node["role_id"])
        ids = [
            record["id"]
            for record in records
            if receives(node.get("design_reference"), role, record["provider"])
        ]
        if ids:
            nodes[node["id"]] = ids
    return nodes


def approved_records(root, ids):
    """Freeze approved designs (T-28): each record and asset is checked again, so a run never
    uses a changed or missing approval. Delivery to roles comes in stage 2/3."""
    from agent_dev.adapters import design_assets
    from agent_dev.domain.design_reference import approval_ids

    service = DesignReferences(root)
    records = []
    for key in approval_ids(ids):
        record = service.approval(key)
        for asset in record["assets"]:
            design_assets.read(service.cache, asset["name"])
        records.append(
            {
                "id": key,
                "provider": record["provider"],
                "content_digest": record["content_digest"],
                "screens": record["screens"],
                "assets": [asset["name"] for asset in record["assets"]],
            }
        )
    return records
