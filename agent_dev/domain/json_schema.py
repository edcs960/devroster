"""A small JSON Schema (2020-12 subset) checker shared by MCP tool inputs and, later, harness
results (T-59; T-46 reuses it: one checker, not two).

Every keyword of a schema node is checked (AND): a matching ``anyOf`` branch never skips the
node's own ``type``, ``required`` or ``additionalProperties``. A keyword outside the supported
set is refused when a value reaches the node that has it (it cannot constrain a value that
never reaches it); ``schema_problems`` walks the whole schema statically so a caller can warn
early. ``pattern`` and ``format`` are annotations only: a server-supplied regular expression can
take exponential time in Python's ``re`` while holding the GIL, so it is never run here (the
server checks its own patterns). Work is bounded by depth and step limits. Results are data
(``Problem``), never messages: callers word them.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from fractions import Fraction

MAX_DEPTH = 32  # schema nesting followed while checking (references included)
MAX_STEPS = 10_000  # (schema node, value) visits in one check: nested anyOf cannot explode
MAX_WORK = 1_000_000  # list and object entries read from schema nodes (each node once)

TYPES = frozenset({"object", "array", "string", "boolean", "integer", "number", "null"})
SCHEMA_KEYS = frozenset({"additionalProperties", "propertyNames", "items", "not", "if", "then", "else"})
SCHEMA_LISTS = frozenset({"allOf", "anyOf", "oneOf", "prefixItems"})
COUNTS = frozenset({"minLength", "maxLength", "minItems", "maxItems", "minProperties", "maxProperties"})
BOUNDS = frozenset({"minimum", "maximum", "exclusiveMinimum", "exclusiveMaximum"})
SUPPORTED = (SCHEMA_KEYS | SCHEMA_LISTS | COUNTS | BOUNDS
             | {"type", "enum", "const", "properties", "required", "dependentRequired", "uniqueItems",
                "multipleOf", "$ref"})  # fmt: skip
ANNOTATIONS = frozenset({
    "$schema", "$id", "$comment", "$anchor", "$defs", "definitions", "$vocabulary", "id",
    "title", "description", "default", "examples", "example", "deprecated", "readOnly", "writeOnly",
    "format", "pattern", "contentEncoding", "contentMediaType", "contentSchema", "discriminator",
    "nullable", "markdownDescription", "enumDescriptions",
})  # fmt: skip


@dataclass(frozen=True)
class Problem:
    """``kind``: "schema" (outside the supported subset or malformed), "limit" (too deep or too
    much work) or "value" (the value breaks the schema). ``path``: where in the value (a missing
    or extra property's name is its last part); for a schema problem, where in the schema."""

    kind: str
    keyword: str
    path: tuple = ()


class _Budget(Exception):
    def __init__(self, keyword, path):
        self.problem = Problem("limit", keyword, path)


def _number(value) -> bool:
    if isinstance(value, bool):
        return False
    return isinstance(value, int) or (isinstance(value, float) and math.isfinite(value))


def _schema(value) -> bool:
    return isinstance(value, (dict, bool))


def _shape(node) -> list[str]:
    """Keywords of this node that are unsupported or malformed (no recursion)."""
    bad = []
    for key, item in node.items():
        if not isinstance(key, str):
            bad.append("schema")
            continue
        if key in ANNOTATIONS or key.startswith("x-"):
            continue
        ok = key in SUPPORTED
        if key == "type":
            ok = (isinstance(item, str) and item in TYPES) or (isinstance(item, list) and item and all(
                isinstance(t, str) and t in TYPES for t in item)
                                     and len(set(item)) == len(item))  # fmt: skip
        elif key == "enum":
            ok = isinstance(item, list)
        elif key == "properties":
            ok = isinstance(item, dict) and all(_schema(v) for v in item.values())
        elif key == "required":
            ok = isinstance(item, list) and all(isinstance(v, str) for v in item)
        elif key == "dependentRequired":
            ok = isinstance(item, dict) and all(isinstance(v, list) and all(isinstance(n, str) for n in v)
                                                for v in item.values())  # fmt: skip
        elif key in SCHEMA_KEYS:
            ok = _schema(item)
        elif key in SCHEMA_LISTS:
            ok = isinstance(item, list) and (bool(item) or key == "prefixItems") and all(_schema(v) for v in item)
        elif key in COUNTS:
            ok = isinstance(item, int) and not isinstance(item, bool) and item >= 0
        elif key in BOUNDS:
            ok = _number(item)
        elif key == "multipleOf":
            ok = _number(item) and item > 0
        elif key == "uniqueItems":
            ok = isinstance(item, bool)
        elif key == "$ref":
            ok = isinstance(item, str)
        if not ok:
            bad.append(key)
    return bad


def _canon(value):
    """A hashable JSON value: bools apart from numbers, 1 equal to 1.0, object keys unordered."""
    if isinstance(value, bool):
        return ("b", value)
    if isinstance(value, (int, float)):
        return ("n", value)
    if isinstance(value, str):
        return ("s", value)
    if value is None:
        return ("z",)
    if isinstance(value, list):
        return ("l", tuple(_canon(v) for v in value))
    if isinstance(value, dict):
        return ("d", tuple(sorted((str(k), _canon(v)) for k, v in value.items())))
    return ("?", repr(value))


def _subschemas(node) -> list:
    """The schema positions directly below ``node`` (never enum, const, default or example values)."""
    found = [node[k] for k in SCHEMA_KEYS if k in node]
    found += [v for k in SCHEMA_LISTS if isinstance(node.get(k), list) for v in node[k]]
    for table in ("properties", "$defs", "definitions"):
        if isinstance(node.get(table), dict):
            found += list(node[table].values())
    return found


def _nested_ids(root) -> bool:
    """Does a schema below the root set its own ``$id``/``id`` (a new base for references)? Only
    schema positions are walked; a schema too large to walk fully counts as yes (refuse refs)."""
    stack, work = [root], 0
    while stack:
        node = stack.pop()
        if not isinstance(node, dict):
            continue
        if node is not root and isinstance(node.get("$id", node.get("id")), str):
            return True
        below = _subschemas(node)
        work += 1 + len(below)
        if work > MAX_WORK:
            return True
        stack.extend(below)
    return False


def _size(value) -> int:
    """How many JSON entries ``value`` holds, counted up to the work budget (iterative)."""
    stack, count = [value], 0
    while stack and count <= MAX_WORK:
        item = stack.pop()
        count += 1
        if isinstance(item, list):
            stack.extend(item)
        elif isinstance(item, dict):
            stack.extend(item.values())
    return count


def _is(kind, value) -> bool:
    return {
        "object": isinstance(value, dict), "array": isinstance(value, list), "string": isinstance(value, str),
        "boolean": isinstance(value, bool), "null": value is None,
        "integer": (isinstance(value, int) and not isinstance(value, bool))
        or (isinstance(value, float) and value.is_integer()),
        "number": isinstance(value, (int, float)) and not isinstance(value, bool),
    }[kind]  # fmt: skip


def _multiple(value, step) -> bool:
    if isinstance(value, int) and isinstance(step, int):
        return value % step == 0
    try:
        return (Fraction(repr(value)) / Fraction(repr(step))).denominator == 1
    except (OverflowError, ValueError, ZeroDivisionError):
        return False


class _Checker:
    def __init__(self, root, limit):
        self.root, self.limit = root, limit
        self.steps = self.work = 0
        self.seen: dict = {}  # id(node) -> (bad keywords, enum set): a node's own work is done once
        self.nested_ids = _nested_ids(root)
        self.canons: dict = {}  # id(value) -> (value, canonical form): a big argument is canonicalized once

    def canon(self, value):
        known = self.canons.get(id(value))
        if known is None:
            known = self.canons[id(value)] = (value, _canon(value))  # value kept: its id stays unique
        return known[1]

    def facts(self, node):
        """A node's shape and enum set, computed once however often references reach it; the
        first computation is charged to the step budget by the node's size."""
        known = self.seen.get(id(node))
        if known is None:
            size = sum(len(node[k]) for k in ("enum", "required", "properties", "dependentRequired", "allOf",
                                              "anyOf", "oneOf", "prefixItems") if isinstance(node.get(k), (list, dict)))  # fmt: skip
            dependent = node.get("dependentRequired")
            if isinstance(dependent, dict):
                size += sum(len(v) for v in dependent.values() if isinstance(v, list))
            if "const" in node:
                size += _size(node["const"])
            self.work += size
            if self.work > MAX_WORK:
                raise _Budget("steps", ())
            bad = _shape(node)
            facts: tuple = (None, None, (), {})
            if not bad:  # what every visit compares with, made once: duplicates dropped
                facts = (frozenset(_canon(v) for v in node["enum"]) if "enum" in node else None,
                         _canon(node["const"]) if "const" in node else None,
                         tuple(dict.fromkeys(node.get("required", []))),
                         {k: tuple(dict.fromkeys(v)) for k, v in node.get("dependentRequired", {}).items()})  # fmt: skip
            known = self.seen[id(node)] = (node, bad, facts)  # node kept: its id stays unique
        return known[1], known[2]

    def resolve(self, ref):
        if self.nested_ids:  # a nested $id moves the base: refused rather than resolved wrongly
            return None
        for prefix, table in (("#/$defs/", "$defs"), ("#/definitions/", "definitions")):
            name = ref[len(prefix):] if ref.startswith(prefix) else None
            defs = self.root.get(table) if isinstance(self.root, dict) else None
            if name and "/" not in name and "~" not in name and isinstance(defs, dict) and _schema(defs.get(name)):
                return defs[name]
        return None

    def passes(self, node, value, path, depth):
        found = self.check(node, value, path, depth, 1)
        if any(p.kind != "value" for p in found):
            raise _Found(found)
        return not found

    def check(self, node, value, path, depth, limit) -> list[Problem]:
        self.steps += 1
        if self.steps > MAX_STEPS:
            raise _Budget("steps", ())
        if depth > MAX_DEPTH:
            raise _Budget("depth", path)
        if node is True:
            return []
        if node is False:
            return [Problem("value", "false", path)]
        if not isinstance(node, dict):
            return [Problem("schema", "schema", path)]
        bad, facts = self.facts(node)
        if bad:
            return [Problem("schema", key, path) for key in bad]
        out: list[Problem] = []

        def add(items):
            out.extend(items)
            return len(out) >= limit

        if "$ref" in node:
            target = self.resolve(node["$ref"])
            if target is None:
                return [Problem("schema", "$ref", path)]
            if add(self.check(target, value, path, depth + 1, limit)):
                return out[:limit]
        kind = node.get("type")
        if kind is not None and not any(_is(k, value) for k in ([kind] if isinstance(kind, str) else kind)):
            return [Problem("value", "type", path)]
        values, constant = facts[0], facts[1]
        if values is not None and self.canon(value) not in values:
            add([Problem("value", "enum", path)])
        if "const" in node and self.canon(value) != constant:
            add([Problem("value", "const", path)])
        for branch in node.get("allOf", []):
            if add(self.check(branch, value, path, depth + 1, limit)):
                return out[:limit]
        if "anyOf" in node and not any(self.passes(b, value, path, depth + 1) for b in node["anyOf"]):
            add([Problem("value", "anyOf", path)])
        if "oneOf" in node and sum(self.passes(b, value, path, depth + 1) for b in node["oneOf"]) != 1:
            add([Problem("value", "oneOf", path)])
        if "not" in node and self.passes(node["not"], value, path, depth + 1):
            add([Problem("value", "not", path)])
        if "if" in node and ("then" in node or "else" in node):  # if alone has no effect
            branch = node.get("then") if self.passes(node["if"], value, path, depth + 1) else node.get("else")
            if branch is not None and add(self.check(branch, value, path, depth + 1, limit)):
                return out[:limit]
        for check in (self.object, self.array, self.string, self.number):
            if add(check(node, value, path, depth, limit)):
                break
        return out[:limit]

    def object(self, node, value, path, depth, limit):
        if not isinstance(value, dict):
            return []
        out = []
        _, _, required, dependent = self.facts(node)[1]
        for keyword, names in (("required", required),
                               *(("dependentRequired", v) for k, v in dependent.items() if k in value)):  # fmt: skip
            for name in names:
                if name not in value:
                    out.append(Problem("value", keyword, (*path, name)))
                    if len(out) >= limit:
                        return out
        count = len(value)
        if count < node.get("minProperties", 0) or count > node.get("maxProperties", count):
            out.append(Problem("value", "properties", path))
        properties = node.get("properties", {})
        for key, item in value.items():
            if len(out) >= limit:
                break
            if "propertyNames" in node:
                out += self.check(node["propertyNames"], key, (*path, key), depth + 1, limit)
            if key in properties:
                out += self.check(properties[key], item, (*path, key), depth + 1, limit)
            elif "additionalProperties" in node:
                extra = node["additionalProperties"]
                out += ([Problem("value", "additionalProperties", (*path, key))] if extra is False
                        else self.check(extra, item, (*path, key), depth + 1, limit))  # fmt: skip
        return out

    def array(self, node, value, path, depth, limit):
        if not isinstance(value, list):
            return []
        out = []
        top = node.get("maxItems", len(value))
        if len(value) < node.get("minItems", 0) or len(value) > top:
            return [Problem("value", "maxItems" if len(value) > top else "minItems", path)]
        if node.get("uniqueItems") and len({self.canon(v) for v in value}) != len(value):
            out.append(Problem("value", "uniqueItems", path))
        prefix = node.get("prefixItems", [])
        for index, item in enumerate(value):
            if len(out) >= limit:
                break
            branch = prefix[index] if index < len(prefix) else node.get("items", True)
            out += self.check(branch, item, (*path, index), depth + 1, limit)
        return out

    def string(self, node, value, path, depth, limit):
        if not isinstance(value, str):
            return []
        if len(value) > node.get("maxLength", len(value)):
            return [Problem("value", "maxLength", path)]
        if len(value) < node.get("minLength", 0):
            return [Problem("value", "minLength", path)]
        return []

    def number(self, node, value, path, depth, limit):
        if not _number(value):
            return []
        out = []
        if (("minimum" in node and value < node["minimum"]) or ("maximum" in node and value > node["maximum"])
                or ("exclusiveMinimum" in node and value <= node["exclusiveMinimum"])
                or ("exclusiveMaximum" in node and value >= node["exclusiveMaximum"])):  # fmt: skip
            out.append(Problem("value", "range", path))
        if "multipleOf" in node and not _multiple(value, node["multipleOf"]):
            out.append(Problem("value", "multipleOf", path))
        return out


class _Found(Exception):
    """A schema or limit problem met inside a branch that is only tried: it stops the check."""

    def __init__(self, problems):
        self.problems = problems


def _caps(value, max_string, max_items):
    """The product caps over the whole value, under any schema (iterative: no deep recursion)."""
    # Each entry links to its parent; a path is built only for the one problem found (no copying
    # per level, so a deep value stays linear).
    stack: list = [(value, None)]
    while stack:
        entry = stack.pop()
        item = entry[0]
        keyword = None
        if isinstance(item, str) and max_string is not None and len(item) > max_string:
            keyword = "maxLength"
        elif isinstance(item, float) and not math.isfinite(item):  # wherever it is, whatever the schema
            keyword = "range"
        elif isinstance(item, list):
            if max_items is not None and len(item) > max_items:
                keyword = "maxItems"
            else:
                stack.extend((v, (entry, i)) for i, v in enumerate(item))
        elif isinstance(item, dict):
            if max_string is not None and any(isinstance(k, str) and len(k) > max_string for k in item):
                keyword = "maxLength"
            else:
                stack.extend((v, (entry, k)) for k, v in item.items())
        if keyword:
            path, link = [], entry[1]
            while link is not None:
                path.append(link[1])
                link = link[0][1]
            return Problem("value", keyword, tuple(reversed(path)))
    return None


def problems(schema, value, *, limit=20, max_string=None, max_items=None) -> list[Problem]:
    """What is wrong with ``value`` for ``schema``: schema problems of a node the value reached
    first (the check cannot go on), else up to ``limit`` value problems. The top level must be an
    object schema (a dict). ``max_string``/``max_items``: product caps under any schema."""
    if not isinstance(schema, dict):
        return [Problem("schema", "schema", ())]
    capped = _caps(value, max_string, max_items)
    if capped:
        return [capped]
    checker = _Checker(schema, max(1, limit))
    try:
        found = checker.check(schema, value, (), 0, max(1, limit))
    except _Budget as stop:
        return [stop.problem]
    except _Found as stop:
        found = stop.problems
    except RecursionError:  # a value or enum nested past Python's stack: refused, never leaked
        return [Problem("limit", "depth", ())]
    serious = [p for p in found if p.kind != "value"]
    return serious or found[: max(1, limit)]


def schema_problems(schema) -> list[Problem]:
    """Every unsupported or malformed keyword anywhere in ``schema`` (independent of any value),
    for an early warning. Only schema positions are walked: property names and enum, const or
    default values are never read as keywords."""
    found: list[Problem] = []
    steps = 0
    checker = _Checker(schema, 1) if isinstance(schema, dict) else None  # one reference resolver

    def walk(node, path, depth):
        nonlocal steps
        steps += 1
        if steps > MAX_STEPS or depth > MAX_DEPTH:
            raise _Budget("steps" if steps > MAX_STEPS else "depth", path)
        if isinstance(node, bool):
            return
        if not isinstance(node, dict):
            found.append(Problem("schema", "schema", path))
            return
        bad = _shape(node)
        found.extend(Problem("schema", key, path) for key in bad)
        if "$ref" in node and "$ref" not in bad and checker is not None and checker.resolve(node["$ref"]) is None:
            found.append(Problem("schema", "$ref", path))
        for key in SCHEMA_KEYS:
            if key not in bad and key in node:
                walk(node[key], (*path, key), depth + 1)
        for key in SCHEMA_LISTS:
            if key not in bad and key in node:
                for index, item in enumerate(node[key]):
                    walk(item, (*path, key, index), depth + 1)
        if "properties" not in bad:
            for name, item in node.get("properties", {}).items():
                walk(item, (*path, "properties", name), depth + 1)
        for table in ("$defs", "definitions"):
            if isinstance(node.get(table), dict):
                for name, item in node[table].items():
                    walk(item, (*path, table, name), depth + 1)

    if not isinstance(schema, dict):
        return [Problem("schema", "schema", ())]
    try:
        walk(schema, (), 0)
    except _Budget as stop:
        return [stop.problem]
    except RecursionError:
        return [Problem("limit", "depth", ())]
    return found
