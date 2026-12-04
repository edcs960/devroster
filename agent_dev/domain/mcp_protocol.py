"""MCP era detection and safe, statically bound HTTP request metadata."""

import base64
import json
import math
import re
from typing import NoReturn

from agent_dev.domain.errors import DomainError, ErrorCode
from agent_dev.domain.json_schema import ANNOTATIONS, SUPPORTED, problems, schema_problems

MODERN_PROTOCOLS = ("2026-07-28",)
LEGACY_PROTOCOLS = frozenset({"2025-11-25", "2025-06-18", "2025-03-26", "2024-11-05"})
MODERN_ERRORS = frozenset({-32020, -32021, -32022})
CLIENT_INFO = {"name": "devroster", "version": "0.6.1"}
MAX_BYTES = 2 * 1024 * 1024
TOKEN = re.compile(r"[!#$%&'*+.^_`|~0-9A-Za-z-]+\Z")


def invalid(message, code=ErrorCode.INVALID_INPUT) -> NoReturn:
    raise DomainError(code, message)


class RpcError(DomainError):
    """Keep only structured compatibility facts, never server diagnostic strings."""

    def __init__(self, error):
        code = error.get("code")
        self.rpc_code = code if type(code) is int else None
        data = error.get("data")
        supported = data.get("supported", []) if isinstance(data, dict) else []
        self.supported = (
            supported
            if isinstance(supported, list) and all(isinstance(v, str) for v in supported)
            else []
        )
        super().__init__(
            ErrorCode.CAPABILITY_UNAVAILABLE
            if self.rpc_code in MODERN_ERRORS
            else ErrorCode.EXTERNAL_TRANSIENT,
            "MCP 프로토콜/클라이언트 기능이 호환되지 않습니다."
            if self.rpc_code in MODERN_ERRORS
            else "MCP 요청 오류. 도구/입력 스키마를 확인해주세요.",
        )


def metadata(version):
    return {
        "io.modelcontextprotocol/protocolVersion": version,
        "io.modelcontextprotocol/clientInfo": dict(CLIENT_INFO),
        "io.modelcontextprotocol/clientCapabilities": {},
    }


def same_id(actual, expected):
    return type(actual) is type(expected) and actual == expected


def decode_object(raw):
    try:
        text = raw.decode("utf-8", errors="strict")
    except UnicodeDecodeError:
        invalid("MCP 응답 UTF-8 형식이 올바르지 않습니다.")
    try:
        value = json.loads(
            text, parse_constant=lambda _: invalid("MCP JSON 숫자가 유효하지 않습니다.")
        )
    except (ValueError, RecursionError):
        invalid("MCP 응답 JSON 형식이 올바르지 않습니다.")
    if not isinstance(value, dict):
        invalid("MCP 응답은 JSON 객체여야 합니다.")
    pending: list[tuple[object, int]] = [(value, 0)]
    while pending:
        node, depth = pending.pop()
        if depth > 64:
            invalid("MCP JSON 중첩 한도를 초과했습니다.")
        if isinstance(node, dict):
            pending.extend((item, depth + 1) for item in node.values())
        elif isinstance(node, list):
            pending.extend((item, depth + 1) for item in node)
    return value


def stdio_response(value):
    """Validate every envelope before response correlation or notification discard."""
    if value.get("jsonrpc") != "2.0":
        invalid("MCP JSON-RPC 응답 형식이 올바르지 않습니다.")
    if "method" in value:
        if (
            not isinstance(value["method"], str)
            or not value["method"]
            or "params" in value
            and not isinstance(value["params"], dict)
            or "result" in value
            or "error" in value
        ):
            invalid("MCP JSON-RPC notification 형식이 올바르지 않습니다.")
        if "id" in value:
            invalid("MCP 서버 요청 실행은 허용하지 않습니다.", ErrorCode.CAPABILITY_UNAVAILABLE)
        return False
    if ("result" in value) == ("error" in value):
        invalid("MCP JSON-RPC 응답 형식이 올바르지 않습니다.")
    if "id" not in value or type(value["id"]) not in (int, str):
        invalid("MCP 응답 요청 ID 타입이 올바르지 않습니다.")
    if "result" in value and not isinstance(value["result"], dict):
        invalid("MCP JSON-RPC result 형식이 올바르지 않습니다.")
    if "error" in value:
        error = value["error"]
        if (
            not isinstance(error, dict)
            or type(error.get("code")) is not int
            or "message" in error
            and not isinstance(error["message"], str)
        ):
            invalid("MCP JSON-RPC 오류 형식이 올바르지 않습니다.")
    return True


def result(value):
    if value.get("jsonrpc") != "2.0" or ("result" in value) == ("error" in value):
        invalid("MCP JSON-RPC 응답 형식이 올바르지 않습니다.")
    if "error" in value:
        if not isinstance(value["error"], dict):
            invalid("MCP JSON-RPC 오류 형식이 올바르지 않습니다.")
        raise RpcError(value["error"])
    output = value["result"]
    if not isinstance(output, dict) or output.get("isError"):
        invalid("MCP 도구 호출에 실패했습니다.", ErrorCode.EXTERNAL_TRANSIENT)
    if output.get("resultType", "complete") != "complete":
        invalid(
            "MCP 추가 입력/작업/서버 실행 기능은 지원하지 않습니다.",
            ErrorCode.CAPABILITY_UNAVAILABLE,
        )
    return output


def discover_result(value):
    """A blind legacy unknown-method success isn't evidence of modern semantics."""
    markers = {"supportedVersions", "ttlMs", "cacheScope", "resultType"}
    if not markers.intersection(value):
        return None
    versions, ttl = value.get("supportedVersions"), value.get("ttlMs")
    if (
        not isinstance(versions, list)
        or not versions
        or any(not isinstance(v, str) for v in versions)
        or not isinstance(value.get("capabilities"), dict)
        or type(ttl) not in (int, float)
        or isinstance(ttl, float)
        and not math.isfinite(ttl)
        or ttl < 0
        or not isinstance(value.get("cacheScope"), str)
        or value["cacheScope"] not in {"public", "private"}
        or value.get("resultType") != "complete"
    ):
        invalid("MCP DiscoverResult 형식이 올바르지 않습니다.", ErrorCode.CAPABILITY_UNAVAILABLE)
    for version in MODERN_PROTOCOLS:
        if version in versions:
            return version
    invalid("서버와 호환되는 modern MCP 버전이 없습니다.", ErrorCode.CAPABILITY_UNAVAILABLE)


def encode_header(value):
    if type(value) is bool:
        text = "true" if value else "false"
    elif type(value) is int and abs(value) <= 2**53 - 1:
        text = str(value)
    elif isinstance(value, str):
        text = value
    else:
        invalid("MCP 헤더 입력은 안전 범위의 integer/string/boolean이어야 합니다.")
    if (
        text != text.strip()
        or any(ord(c) < 32 or ord(c) > 126 for c in text)
        or text.startswith("=?base64?")
        and text.endswith("?=")
    ):
        return "=?base64?" + base64.b64encode(text.encode("utf-8")).decode("ascii") + "?="
    return text


def header_bindings(schema):
    """Inspect all schema nodes: annotations outside a properties-only path invalidate tools."""
    bindings, names = [], set()

    def visit(node, path, reachable, depth=0):
        if depth > 32:
            invalid("MCP 헤더 스키마 중첩 한도를 초과했습니다.")
        if isinstance(node, list):
            for child in node:
                visit(child, path, False, depth + 1)
        elif isinstance(node, dict):
            if "x-mcp-header" in node:
                name, kind = node["x-mcp-header"], node.get("type")
                if (
                    not reachable
                    or not path
                    or not isinstance(name, str)
                    or not TOKEN.fullmatch(name)
                    or name.lower() in names
                    or kind not in ("integer", "string", "boolean")
                ):
                    invalid("MCP x-mcp-header 도구 정의가 유효하지 않습니다.")
                names.add(name.lower())
                bindings.append((path, name, kind))
            for key, child in node.items():
                if key == "properties" and isinstance(child, dict):
                    for prop, subschema in child.items():
                        visit(subschema, (*path, prop), reachable, depth + 1)
                elif isinstance(child, (dict, list)):
                    visit(child, path, False, depth + 1)

    visit(schema, (), True)
    return bindings


def parameter_headers(bindings, arguments):
    headers = {}
    for path, name, kind in bindings:
        value = arguments
        for key in path:
            value = value.get(key) if isinstance(value, dict) else None
        if value is None:
            continue
        expected = {"integer": int, "string": str, "boolean": bool}[kind]
        if type(value) is not expected:
            invalid("MCP 헤더 입력 타입이 스키마와 일치하지 않습니다.")
        headers["Mcp-Param-" + name] = encode_header(value)
    return headers


# ---- tool input schemas (T-59): domain/json_schema checks, this words it -------------------

_NAME = re.compile(r"[A-Za-z$][A-Za-z0-9_$-]{0,39}\Z")
_VALUE_WORDS = {
    "type": "MCP 입력 타입/선택값을 확인해주세요.", "enum": "MCP 입력 타입/선택값을 확인해주세요.",
    "const": "MCP 고정 입력값이 다릅니다.", "false": "MCP 도구 스키마가 이 입력을 허용하지 않습니다.",
    "minItems": "MCP 배열 입력 개수를 확인해주세요.", "maxItems": "MCP 배열 입력 개수를 확인해주세요.",
    "uniqueItems": "MCP 배열 입력에 같은 값이 있습니다.",
    "minLength": "MCP 문자열 길이를 확인해주세요.", "maxLength": "MCP 문자열 길이를 확인해주세요.",
    "range": "MCP 숫자 범위를 확인해주세요.", "multipleOf": "MCP 숫자 단위를 확인해주세요.",
    "properties": "MCP 입력 필드 개수를 확인해주세요.",
}  # fmt: skip
STRING_LIMIT, ITEM_LIMIT = 8000, 1000  # product caps under any tool schema


_KNOWN_RULES = SUPPORTED | ANNOTATIONS | {
    "patternProperties", "dependentSchemas", "dependencies", "contains", "minContains", "maxContains",
    "additionalItems", "unevaluatedProperties", "unevaluatedItems", "$dynamicRef", "$recursiveRef",
}  # fmt: skip


def _shown(name) -> str:
    # A server picks field names: only short identifiers are repeated, so a name cannot carry a sentence.
    return name if isinstance(name, str) and len(name) <= 24 and _NAME.match(name) else "(이름 생략)"


def _rule(keyword) -> str:
    return f"'{keyword}'" if keyword in _KNOWN_RULES else "알 수 없는 규칙"


def _schema_message(problem) -> str:
    if problem.kind == "limit":
        return "MCP 도구 입력이나 입력 스키마가 너무 깊거나 복잡해 검사하지 못했습니다."
    if problem.keyword == "$ref":
        return "참조형($ref) 입력 스키마 중 DevRoster가 해석하지 못하는 참조가 있어 이 입력을 검사할 수 없습니다."
    if problem.keyword == "schema":
        return "이 도구의 입력 스키마 형식이 올바르지 않아 입력을 검사할 수 없습니다."
    return (f"이 도구의 입력 스키마에 DevRoster가 지원하지 않거나 형식이 맞지 않는 규칙({_rule(problem.keyword)})이 있어 "
            "이 입력을 검사할 수 없습니다. 연결을 다시 검사해도 같으면 이 도구 대신 다른 도구를 등록해주세요.")  # fmt: skip


def validate_arguments(schema, value):
    """Refuse ``value`` unless it fits the tool's input ``schema`` (every keyword of a node, the
    supported subset only; ``pattern``/``format`` are not run)."""
    found = problems(schema, value, limit=5, max_string=STRING_LIMIT, max_items=ITEM_LIMIT)
    if not found:
        return
    first = found[0]
    if first.kind != "value":
        invalid(_schema_message(first), ErrorCode.CAPABILITY_UNAVAILABLE)
    if first.keyword in {"required", "dependentRequired", "additionalProperties"}:
        names = ", ".join(list(dict.fromkeys(_shown(p.path[-1]) for p in found if p.keyword == first.keyword and p.path))[:3])
        lead = "MCP 도구에 알 수 없는 입력 필드입니다" if first.keyword == "additionalProperties" else "MCP 도구의 필수 입력값을 확인해주세요"
        invalid(f"{lead}: {names}" if names else lead + ".")
    invalid(_VALUE_WORDS.get(first.keyword, "MCP 입력값이 도구 스키마와 일치하지 않습니다."))


def schema_refusal(schema) -> str | None:
    """Why a tool's input schema cannot be used (for the connection check's notice), or None."""
    found = schema_problems(schema)
    if not found:
        return None
    first = found[0]
    if first.keyword == "$ref":
        return "참조 미지원"
    if first.kind == "limit":
        return "복잡도 한도"
    if first.keyword == "schema":
        return "스키마 형식 오류"
    return f"'{first.keyword}' 규칙 미지원" if first.keyword in _KNOWN_RULES else "알 수 없는 규칙 미지원"


def annotation_conflict(tool) -> str:
    """Why a tool's own annotations contradict a read-only use, or '' (T-114).

    Annotations come from the server and are untrusted: only explicit values that say the tool
    writes or destroys count (readOnlyHint false, destructiveHint true); nothing here ever widens
    what a connection may do. Missing or malformed annotations decide nothing."""
    notes = tool.get("annotations") if isinstance(tool, dict) else None
    if not isinstance(notes, dict):
        return ""
    if notes.get("destructiveHint") is True:
        return "서버가 이 도구를 삭제·변경하는 도구(destructiveHint)로 표시합니다."
    if notes.get("readOnlyHint") is False:
        return "서버가 이 도구를 읽기 전용이 아니라고(readOnlyHint=false) 표시합니다."
    return ""
