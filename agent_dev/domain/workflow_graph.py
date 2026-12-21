"""Bounded declarative DAGs, deterministic scheduling and trusted metadata conditions."""

import json
import re
from copy import deepcopy
from itertools import pairwise
from typing import Any, NoReturn

from agent_dev.domain.content import digest
from agent_dev.domain.errors import DomainError, ErrorCode
from agent_dev.domain.project_roles import is_custom
from agent_dev.domain.role_policy import ROLES, role_id

KINDS = {"role", "condition", "approval", "verification", "merge", "tool"}
_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,79}$")
COMMON = {"id", "kind", "label", "position"}
FIELDS = {
    "role": {
        "role_id",
        "module",
        "allowed_paths",
        "model",
        "effort",
        "provider",
        "timeout_seconds",
        "cross_check",
        "reentry_targets",
        "design_reference",
        "tools",
        "role_file",
        "session",
    },
    "condition": {"field", "equals"},
    "approval": {"actor"},
    "verification": {"gate_ids", "expect"},
    "merge": set(),
    "tool": {
        "connection_id",
        "operation",
        "arguments",
        "capability",
        "scope",
        "required",
        "budget",
    },
}


class WorkflowValidationError(DomainError):
    """INVALID_INPUT with a safe location so editors can focus the offending input."""

    def __init__(self, message, *, node=None, field=None, edge=None):
        super().__init__(ErrorCode.INVALID_INPUT, message)
        self.location = {
            key: value
            for key, value in {"node": node, "field": field, "edge": edge}.items()
            if value is not None
        }


# Fields a condition node may test. design_reference_available ("yes"/"no") is computed by the
# server from the project profile (approved designs or design references), never task input.
CONDITION_FIELDS = frozenset({"workstream", "risk", "task_type", "design_reference_available"})

def invalid(message, *, node=None, field=None, edge=None) -> NoReturn:
    raise WorkflowValidationError(message, node=node, field=field, edge=edge)


def identifier(value):
    if not isinstance(value, str) or not _ID.fullmatch(value):
        invalid("Workflow ID는 영문·숫자로 시작하고 영문·숫자·_·- 로 된 1~80자여야 합니다.")
    return value


def strings(value, field):
    if not isinstance(value, list) or any(
        not isinstance(x, str) or not x or len(x) > 500 for x in value
    ):
        invalid("문자열 목록이 올바르지 않습니다: " + field, field=field)


def normalize(document, *, modules=None, gates=None, roles=ROLES):
    try:
        return _normalize(document, modules=modules, gates=gates, roles=roles)
    except (TypeError, KeyError, AttributeError, OverflowError, RecursionError):
        invalid("Workflow 항목의 형식이 틀렸거나 너무 깊게 중첩되었습니다.")


def _normalize(document, *, modules=None, gates=None, roles=ROLES):
    if not isinstance(document, dict):
        invalid("Workflow 문서는 JSON 객체여야 합니다.")
    try:
        encoded = json.dumps(document, allow_nan=False).encode()
    except (ValueError, TypeError):
        invalid("Workflow에는 유한한 JSON 값만 쓸 수 있습니다.")
    if len(encoded) > 1_000_000:
        invalid("Workflow 문서가 1MB를 넘습니다.")
    if set(document) - {"schema_version", "id", "name", "description", "nodes", "edges", "layout"}:
        invalid("알 수 없는 Workflow 문서 항목입니다.")
    if type(document.get("schema_version")) is not int or document["schema_version"] != 1:
        invalid("Workflow schema_version은 1이어야 합니다.")
    identifier(document.get("id"))
    if not isinstance(document.get("name"), str) or not 1 <= len(document["name"]) <= 200:
        invalid("Workflow 이름은 1~200자여야 합니다.")
    if (
        not isinstance(document.get("description", ""), str)
        or len(document.get("description", "")) > 4000
    ):
        invalid("Workflow 설명은 4,000자 이하 문자열이어야 합니다. 설명을 줄이세요.")
    nodes, edges = document.get("nodes"), document.get("edges")
    if (
        not isinstance(nodes, list)
        or not 1 <= len(nodes) <= 60
        or not isinstance(edges, list)
        or len(edges) > 120
    ):
        invalid("Workflow는 단계 1~60개, 연결 120개 이하여야 합니다.")
    result = deepcopy(document)
    ids = set()
    for node in result["nodes"]:
        try:
            if not isinstance(node, dict) or node.get("kind") not in KINDS:
                invalid("알 수 없는 단계 종류입니다. role·condition·approval·verification·merge·tool 중에서 고르세요.", field="kind")
            if not isinstance(node.get("id"), str) or not _ID.fullmatch(node["id"]):
                invalid("단계 ID는 영문·숫자로 시작하고 영문·숫자·_·- 로 된 1~80자여야 합니다.", field="id")
            if node["id"] in ids:
                invalid("단계 ID가 중복됩니다(" + node["id"] + "). 다른 ID를 쓰세요.", field="id")
            ids.add(node["id"])
            if set(node) - (COMMON | FIELDS[node["kind"]]):
                unknown = ", ".join(sorted(map(str, set(node) - (COMMON | FIELDS[node["kind"]]))))[:200]
                invalid("단계 " + node["id"] + "에 알 수 없는 항목이 있습니다(" + unknown + "). 그 항목을 지우세요.")
            if "label" in node and (not isinstance(node["label"], str) or len(node["label"]) > 200):
                invalid("단계 이름은 200자 이하 문자열이어야 합니다.", field="label")
            if "position" in node and (
                not isinstance(node["position"], dict)
                or set(node["position"]) != {"x", "y"}
                or any(
                    type(v) not in {int, float} or abs(v) > 100000 for v in node["position"].values()
                )
            ):
                invalid("단계 위치는 x·y 숫자(±100000 이내)만 가진 객체여야 합니다.", field="position")
            kind = node["kind"]
            if kind == "role":
                try:
                    node["role_id"] = role_id(node.get("role_id"))
                except DomainError as error:
                    invalid(str(error), field="role_id")
                # Custom roles are checked against the project roster where the profile is known.
                if node["role_id"] not in roles and not is_custom(node["role_id"]):
                    invalid("등록되지 않은 역할입니다. 역할 목록에 있는 역할을 고르세요.", field="role_id")
                if "module" in node and (
                    not isinstance(node["module"], str)
                    or modules is not None
                    and node["module"] not in modules
                ):
                    invalid("알 수 없는 모듈입니다(" + str(node["module"])[:80] + "). 등록된 저장소 모듈을 고르세요.", field="module")
                for field in ("allowed_paths", "reentry_targets", "tools"):
                    if field in node:
                        strings(node[field], field)
                for path in node.get("allowed_paths", []):
                    if path.startswith("/") or ".." in path.split("/") or "\\" in path:
                        invalid("단계 경로가 프로젝트 밖을 가리킵니다.", field="allowed_paths")
                for field in ("model", "provider", "role_file"):
                    if field in node and (not isinstance(node[field], str) or len(node[field]) > 500):
                        invalid("역할 설정이 올바르지 않습니다: " + field, field=field)
                if node.get("effort", "auto") not in {
                    "auto",
                    "low",
                    "medium",
                    "high",
                    "xhigh",
                    "max",
                    "ultra",
                }:
                    invalid("알 수 없는 추론 강도입니다. 목록에 있는 값을 고르세요.", field="effort")
                if "timeout_seconds" in node and (
                    type(node["timeout_seconds"]) is not int or not 1 <= node["timeout_seconds"] <= 7200
                ):
                    invalid("단계 시간 제한은 1~7200초 정수로 쓰세요.", field="timeout_seconds")
                if node.get("design_reference", "auto") not in {"auto", "none", "stitch", "figma", "both"}:
                    invalid("디자인 참고 자료는 auto·none·stitch·figma·both 중에서 고르세요.", field="design_reference")
                if "cross_check" in node and node["cross_check"] not in {"off", "optional", "required"}:
                    invalid("교차 확인 정책은 off·optional·required 중에서 고르세요.", field="cross_check")
                if "session" in node and (
                    not isinstance(node["session"], str) or not _ID.fullmatch(node["session"])
                ):
                    invalid("세션 ID는 영문·숫자로 시작하고 영문·숫자·_·- 로 된 1~80자여야 합니다.", field="session")
            elif kind == "condition":
                if (
                    node.get("field") not in CONDITION_FIELDS
                    or not isinstance(node.get("equals"), str)
                    or not 1 <= len(node["equals"]) <= 80
                    or node["field"] == "design_reference_available"
                    and node["equals"] not in {"yes", "no"}
                ):
                    invalid(
                        "조건은 정해진 항목과 1~80자 일치 값으로만 쓸 수 있습니다(디자인 자료 유무 조건은 yes·no).",
                        field="field" if node.get("field") not in CONDITION_FIELDS else "equals",
                    )
            elif kind == "verification":
                strings(node.get("gate_ids"), "gate_ids")
                # "fail": a red check before development (the new tests must fail first).
                if node.get("expect", "pass") not in {"pass", "fail"}:
                    invalid("검증 expect는 pass나 fail이어야 합니다.", field="expect")
                if gates is not None and set(node["gate_ids"]) - set(gates):
                    invalid(
                        "알 수 없는 검사입니다(" + ", ".join(sorted(set(node["gate_ids"]) - set(gates)))[:200] + "). 등록된 검사를 고르세요.",
                        field="gate_ids",
                    )
            elif kind == "approval":
                if "actor" in node and (
                    not isinstance(node["actor"], str) or not 1 <= len(node["actor"]) <= 120
                ):
                    invalid("승인 주체는 1~120자 문자열로 쓰세요.", field="actor")
            elif kind == "tool":
                for field in ("connection_id", "operation", "capability"):
                    if not isinstance(node.get(field), str) or not re.fullmatch(
                        r"[A-Za-z0-9][A-Za-z0-9_.:-]{0,119}", node[field]
                    ):
                        invalid("도구 식별 정보가 올바르지 않습니다: " + field, field=field)
                if (
                    not isinstance(node.get("arguments", {}), dict)
                    or not isinstance(node.get("scope", ""), str)
                    or len(node.get("scope", "")) > 1000
                ):
                    invalid("도구 인수는 객체, 범위는 1000자 이하 문자열로 쓰세요.", field="scope")
                if type(node.get("required", True)) is not bool:
                    invalid("도구 required는 true나 false여야 합니다.", field="required")
                if "budget" in node and (
                    not isinstance(node["budget"], dict)
                    or set(node["budget"]) - {"max_calls", "timeout_seconds"}
                    or any(type(v) is not int or not 1 <= v <= 7200 for v in node["budget"].values())
                ):
                    invalid("도구 사용 한도는 max_calls·timeout_seconds만 1~7200 정수로 쓰세요.", field="budget")
        except WorkflowValidationError as error:
            if "node" not in error.location and isinstance(node, dict) and isinstance(node.get("id"), str):
                error.location["node"] = node["id"][:200]
            raise
    if "layout" in result:
        _layout(result["layout"], ids)
    incoming = {key: [] for key in ids}
    outgoing = {key: [] for key in ids}
    seen = set()
    by_id = {n["id"]: n for n in result["nodes"]}
    for index, edge in enumerate(edges):
        if (
            not isinstance(edge, dict)
            or set(edge) - {"from", "to", "when"}
            or edge.get("from") not in ids
            or edge.get("to") not in ids
            or edge["from"] == edge["to"]
        ):
            invalid("알 수 없거나 자기 자신을 가리키거나 형식이 틀린 연결입니다.", edge=index)
        key = (edge["from"], edge["to"], edge.get("when"))
        if key in seen:
            invalid("연결이 중복됩니다. 같은 연결 하나를 지우세요.", edge=index)
        seen.add(key)
        if by_id[edge["from"]]["kind"] == "condition":
            if type(edge.get("when")) is not bool:
                invalid("조건 연결에는 true·false 경로가 있어야 합니다.", edge=index)
        elif "when" in edge:
            invalid("when은 조건 연결에만 쓸 수 있습니다.", edge=index)
        incoming[edge["to"]].append(edge)
        outgoing[edge["from"]].append(edge)
    for node in result["nodes"]:
        if node["kind"] == "condition" and sorted(e["when"] for e in outgoing[node["id"]]) != [
            False,
            True,
        ]:
            invalid("조건에는 true 경로와 false 경로가 하나씩 있어야 합니다.", node=node["id"])
        if set(node.get("reentry_targets", [])) - ids:
            invalid("재진입 대상에 없는 단계가 있습니다. Workflow에 있는 단계 ID를 쓰세요.", node=node["id"], field="reentry_targets")
    entries = [key for key in ids if not incoming[key]]
    if len(entries) != 1:
        invalid("Workflow는 시작 단계가 하나이고 떨어진 단계가 없어야 합니다.")
    visited, active = set(), set()

    def visit(key):
        if key in active:
            invalid("Workflow에 순환이 있습니다. 연결을 고쳐 순환을 없애세요.")
        if key in visited:
            return
        active.add(key)
        for edge in outgoing[key]:
            visit(edge["to"])
        active.remove(key)
        visited.add(key)

    visit(entries[0])
    if visited != ids:
        invalid("Workflow에 닿을 수 없는 단계나 떨어진 순환이 있습니다. 모든 단계가 시작 단계에서 이어지게 연결하세요.")
    _sessions(result)
    return result


# Settings that must match so one runner invocation can serve every node of a session.
SESSION_SHARED = ("module", "provider", "model")
SESSION_GAPS = {"condition", "merge"}


def execution_order(graph):
    """Node order the serial scheduler follows when every node completes (list order wins)."""
    parents = {n["id"]: set() for n in graph["nodes"]}
    for edge in graph["edges"]:
        parents[edge["to"]].add(edge["from"])
    order, done = [], set()
    while len(order) < len(graph["nodes"]):
        node = next(
            n for n in graph["nodes"] if n["id"] not in done and parents[n["id"]] <= done
        )
        order.append(node)
        done.add(node["id"])
    return order


def session_spans(graph):
    """Session id -> node ids from its first to last role, including condition/merge gaps."""
    order = execution_order(graph)
    positions = {}
    for index, node in enumerate(order):
        if node["kind"] == "role" and node.get("session"):
            positions.setdefault(node["session"], []).append(index)
    return {
        session: [n["id"] for n in order[min(found) : max(found) + 1]]
        for session, found in positions.items()
    }


def _sessions(graph):
    by_id = {n["id"]: n for n in graph["nodes"]}
    for session, span in session_spans(graph).items():
        members = []
        for key in span:
            node = by_id[key]
            if node["kind"] == "role" and node.get("session") == session:
                members.append(node)
            elif node["kind"] not in SESSION_GAPS:
                invalid("세션 단계는 이어져 있어야 합니다: " + session, node=key, field="session")
        for field in SESSION_SHARED:
            values = {n[field] for n in members if n.get(field)}
            if len(values) > 1:
                invalid(
                    "세션 단계는 같은 " + field + " 값을 써야 합니다: " + session,
                    node=members[0]["id"],
                    field=field,
                )


def _layout(layout, ids):
    """Editor-only coordinates keyed by node ID; never read by the scheduler."""
    if not isinstance(layout, dict) or len(layout) > 60:
        invalid("Workflow 배치는 단계 ID와 좌표를 짝지은 객체(60개까지)여야 합니다.")
    for node_id, point in layout.items():
        if node_id not in ids:
            invalid("배치가 가리키는 단계가 Workflow에 없습니다(" + str(node_id)[:80] + "). 그 배치 항목을 지우거나 단계 ID를 고치세요.", field="layout")
        if (
            not isinstance(point, dict)
            or set(point) != {"x", "y"}
            or any(type(v) not in {int, float} or abs(v) > 100000 for v in point.values())
        ):
            invalid("배치 좌표가 올바르지 않습니다: " + node_id, node=node_id, field="layout")


def semantic_digest(graph):
    """Digest of execution meaning; equals digest(graph) for graphs without layout."""
    return digest({k: v for k, v in graph.items() if k != "layout"})


def layout_digest(graph):
    return digest(graph.get("layout") or {})


def _edge_key(edge):
    return json.dumps(edge, sort_keys=True)


def version_diff(before, after):
    """Node/edge/config/layout changes between two normalized graphs."""
    old = {n["id"]: n for n in before["nodes"]}
    new = {n["id"]: n for n in after["nodes"]}
    old_edges = {_edge_key(e): e for e in before["edges"]}
    new_edges = {_edge_key(e): e for e in after["edges"]}
    old_layout, new_layout = before.get("layout") or {}, after.get("layout") or {}
    return {
        "nodes": {
            "added": sorted(new.keys() - old.keys()),
            "removed": sorted(old.keys() - new.keys()),
            "changed": sorted(k for k in old.keys() & new.keys() if old[k] != new[k]),
        },
        "edges": {
            "added": [new_edges[k] for k in sorted(new_edges.keys() - old_edges.keys())],
            "removed": [old_edges[k] for k in sorted(old_edges.keys() - new_edges.keys())],
        },
        "config": sorted(
            k for k in ("name", "description") if before.get(k, "") != after.get(k, "")
        ),
        "layout": {
            "moved": sorted(
                k for k in old_layout.keys() & new_layout.keys() if old_layout[k] != new_layout[k]
            ),
            "added": sorted(new_layout.keys() - old_layout.keys()),
            "removed": sorted(old_layout.keys() - new_layout.keys()),
        },
        "semantic_changed": semantic_digest(before) != semantic_digest(after),
    }


def legacy(phases):
    if not isinstance(phases, list) or not phases:
        invalid("승인된 이전 방식 단계가 필요합니다.")
    nodes = []
    for phase in phases:
        if isinstance(phase, str):
            phase = {"id": phase}
        if not isinstance(phase, dict):
            invalid("이전 방식 단계가 올바르지 않습니다.")
        identifier(phase.get("id"))
        # Legacy IDs and instructions remain in phases; graph only supplies topology.
        node = {
            "id": phase["id"],
            "kind": "role",
            "role_id": phase.get("role_id", ALIASES_LEGACY.get(phase["id"], phase["id"])),
        }
        if "design_reference" in phase:  # an explicit choice survives (T-28); absent stays absent
            node["design_reference"] = phase["design_reference"]
        nodes.append(node)
    graph = {
        "schema_version": 1,
        "id": "legacy-linear",
        "name": "Legacy linear",
        "nodes": nodes,
        "edges": [{"from": a["id"], "to": b["id"]} for a, b in pairwise(nodes)],
    }
    if len({n["id"] for n in nodes}) != len(nodes):
        invalid("이전 방식 단계 ID가 중복됩니다.")
    return graph


ALIASES_LEGACY = {
    "design": "designer",
    "developer-common": "developer",
    "frontend-developer": "developer-frontend",
    "backend-developer": "developer-backend",
    "infra-developer": "developer-infra",
    "security-reviewer": "security",
    "fmea": "fmea-expert",
}


def condition(node, metadata):
    value = metadata.get(node["field"])
    if node["field"] == "workstream":
        value = metadata.get("workstreams", value)
    return node["equals"] in value if isinstance(value, list) else value == node["equals"]


def schedule(graph, states, metadata):
    """Return next node and active flag; wait for every predecessor, including merges."""
    for node in graph["nodes"]:
        key = node["id"]
        if states.get(key, {}).get("state") in {"passed", "skipped"}:
            continue
        parents = [e for e in graph["edges"] if e["to"] == key]
        if any(
            states.get(e["from"], {}).get("state") not in {"passed", "skipped"} for e in parents
        ):
            continue
        enabled = not parents
        by_id = {n["id"]: n for n in graph["nodes"]}
        for edge in parents:
            parent = states[edge["from"]]
            if parent["state"] == "passed" and (
                by_id[edge["from"]]["kind"] != "condition"
                or condition(by_id[edge["from"]], metadata) == edge["when"]
            ):
                enabled = True
        return node, enabled
    return None


def descendants(graph: dict[str, Any], node_id: str) -> set[str]:
    found = {node_id}
    while True:
        expanded = found | {e["to"] for e in graph["edges"] if e["from"] in found}
        if expanded == found:
            return found
        found = expanded


def impact(metadata):
    text = json.dumps(metadata, ensure_ascii=False).lower()
    return {
        "db": metadata.get("db_impact") is True
        or any(
            x in text
            for x in (
                "migration",
                "schema",
                "database",
                "repository",
                "audit",
                "revision",
                "스키마",
                "마이그레이션",
                "데이터 모델",
                "감사 로그",
            )
        ),
        "fmea": metadata.get("fmea_impact") is True
        or any(
            x in text
            for x in (
                "fmea",
                "aiag",
                "pfmea",
                "dfmea",
                "control plan",
                "rpn",
                "failure chain",
                "function chain",
            )
        ),
    }


def preview(graph, metadata):
    states = {}
    while next_node := schedule(graph, states, metadata):
        node, enabled = next_node
        states[node["id"]] = {
            "state": "passed" if enabled else "skipped",
            "kind": node["kind"],
            "role_id": node.get("role_id", ""),
        }
    required = impact(metadata)
    active_roles = {x["role_id"] for x in states.values() if x["state"] == "passed"}
    missing = [
        role
        for flag, role in [("db", "dba"), ("fmea", "fmea-expert")]
        if required[flag] and role not in active_roles
    ]
    return {"nodes": states, "impact": required, "missing_roles": missing, "digest": digest(graph)}
