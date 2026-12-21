"""Source scanners for the audit invariants (T-35). Pure AST and text reads: nothing is run.

Used by tests/test_audit_invariants.py (and its imports-inside-functions cap, T-97) and
tests/test_pyright_baseline.py (type-check suppression comments, T-41); kept apart so the scanners
have their own unit tests.
Known limits (documented, not detected): calls through a non-literal ``getattr``, ``importlib``
or ``__import__``; error classes called as ``module.Class(...)``; messages built at run time from
variables; call sites of an error subclass whose ``__init__`` builds the message itself (its
literal ``super().__init__`` message is checked instead).
"""

from __future__ import annotations

import ast
import importlib.util
import json
import re
import tokenize
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PACKAGE = ROOT / "agent_dev"

SPAWN_MODULES = {"subprocess", "os", "pty", "asyncio"}
SPAWN_EXACT = {
    "subprocess.Popen",
    "os.system",
    "os.popen",
    "os.posix_spawn",
    "os.posix_spawnp",
    "os.fork",
    "os.forkpty",
    "pty.spawn",
    "pty.fork",
    "asyncio.create_subprocess_exec",
    "asyncio.create_subprocess_shell",
}


def _is_spawn(full: str) -> bool:
    if full in SPAWN_EXACT:
        return True
    module, _, name = full.partition(".")
    return module == "os" and name.startswith(("spawn", "exec"))


def modules():
    """(relative path, source) of every module in agent_dev, decoded as Python does (a BOM or a
    ``coding:`` line is honoured, so the scanners see the code that runs). Broken links such as
    editor lock files are skipped. Linked folders are not walked; the pyright gate refuses links
    inside the package (T-41)."""
    for path in sorted(PACKAGE.rglob("*.py")):
        if path.is_file():
            with tokenize.open(path) as handle:
                yield path.relative_to(ROOT).as_posix(), handle.read()


def spawn_calls(source: str) -> list[str]:
    """Process-creating calls in one module, resolved through its imports (aliases and imports
    inside functions included). A name bound in the module is enough (local shadowing is not
    tracked: the conservative side)."""
    tree = ast.parse(source)
    module_alias: dict[str, str] = {}
    function_alias: dict[str, str] = {}
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                if alias.name in SPAWN_MODULES:
                    module_alias[alias.asname or alias.name] = alias.name
        elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module in SPAWN_MODULES:
            for alias in node.names:
                full = f"{node.module}.{alias.name}"
                if _is_spawn(full):
                    function_alias[alias.asname or alias.name] = full
    found = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        func = node.func
        full = None
        if isinstance(func, ast.Attribute) and isinstance(func.value, ast.Name) and func.value.id in module_alias:
            full = f"{module_alias[func.value.id]}.{func.attr}"
        elif isinstance(func, ast.Name) and func.id in function_alias:
            full = function_alias[func.id]
        elif (
            isinstance(func, ast.Call)
            and isinstance(func.func, ast.Name)
            and func.func.id == "getattr"
            and len(func.args) >= 2
            and isinstance(func.args[0], ast.Name)
            and func.args[0].id in module_alias
            and isinstance(func.args[1], ast.Constant)
            and isinstance(func.args[1].value, str)
        ):
            full = f"{module_alias[func.args[0].id]}.{func.args[1].value}"
        if full and _is_spawn(full):
            found.append(full)
    return found


def replace_calls(source: str) -> list[int]:
    """Lines that replace a file directly: ``os.replace`` (aliases and ``from os import replace``
    included) and ``<path>.replace(target)`` — one positional argument and no keywords, which no
    ``str``/``bytes``/``datetime``/``dataclasses`` replace takes."""
    tree = ast.parse(source)
    module_alias = {
        alias.asname or alias.name
        for node in ast.walk(tree)
        if isinstance(node, ast.Import)
        for alias in node.names
        if alias.name == "os"
    }
    function_alias = {
        alias.asname or alias.name
        for node in ast.walk(tree)
        if isinstance(node, ast.ImportFrom) and node.level == 0 and node.module == "os"
        for alias in node.names
        if alias.name == "replace"
    }
    found = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        func = node.func
        if isinstance(func, ast.Name) and func.id in function_alias:
            found.append(node.lineno)
        elif isinstance(func, ast.Attribute) and func.attr == "replace":
            through_os = isinstance(func.value, ast.Name) and func.value.id in module_alias
            path_like = (
                len(node.args) == 1 and not node.keywords and not isinstance(node.args[0], ast.Starred)
            ) or (not node.args and [keyword.arg for keyword in node.keywords] == ["target"])
            if through_os or path_like:
                found.append(node.lineno)
    return sorted(found)


def line_count(source: str) -> int:
    return len(source.splitlines())


# ---- user-facing error messages -----------------------------------------------------------

# The two root error classes: (defining module, name) -> (message position, message keyword).
BASES = {
    ("agent_dev/domain/errors.py", "DomainError"): (1, "message"),
    ("agent_dev/domain/studio.py", "StudioError"): (0, "message"),
}
_HANGUL = re.compile(r"[가-힣]")
_WORD = re.compile(r"[A-Za-z]{3,}")
_CODE = re.compile(r"[A-Z0-9_]+")


def is_english(text: str) -> bool:
    """A message with an English word and no Hangul (an all-caps code like `INTERRUPTED_CHANGES`
    is an identifier, not a sentence)."""
    stripped = text.strip()
    return bool(_WORD.search(stripped)) and not _HANGUL.search(stripped) and not _CODE.fullmatch(stripped)


def normalize(text: str) -> str:
    return " ".join(text.split())


def _constants(tree) -> dict[str, str]:
    values = {}
    for node in tree.body:
        if isinstance(node, ast.Assign) and isinstance(node.value, ast.Constant) and isinstance(node.value.value, str):
            for target in node.targets:
                if isinstance(target, ast.Name):
                    values[target.id] = node.value.value
    return values


def message_texts(node, constants) -> list[str]:
    """Every literal text a message expression can take: both branches of `a if c else b`
    (T-107), each read by message_text."""
    if isinstance(node, ast.IfExp):
        return message_texts(node.body, constants) + message_texts(node.orelse, constants)
    text = message_text(node, constants)
    return [] if text is None else [text]


def message_text(node, constants) -> str | None:
    """The literal text of a message expression: string, f-string (placeholders as {}), `+`
    joins (non-literal parts as {}) and module string constants. None when nothing is literal."""
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value
    if isinstance(node, ast.JoinedStr):
        return "".join(v.value if isinstance(v, ast.Constant) else "{}" for v in node.values)
    if isinstance(node, ast.Name) and node.id in constants:
        return constants[node.id]
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add):
        left, right = message_text(node.left, constants), message_text(node.right, constants)
        if left is None and right is None:
            return None
        return (left if left is not None else "{}") + (right if right is not None else "{}")
    return None


def bindings(trees: dict) -> dict[str, dict[str, tuple[str, str]]]:
    """Per module: local name -> (defining module, name) for top-level classes and functions,
    followed through `from x import y [as z]` (inside functions too) across the package. A name
    imported from outside the package (or not defined where it is imported from) stays unbound."""
    paths = {}
    for path in trees:
        dotted = path[:-3].replace("/", ".")
        paths[dotted.removesuffix(".__init__")] = path
    bound = {
        path: {n.name: (path, n.name) for n in tree.body if isinstance(n, (ast.ClassDef, ast.FunctionDef))}
        for path, tree in trees.items()
    }
    imports = [
        (path, alias.asname or alias.name, paths[node.module], alias.name)
        for path, tree in trees.items()
        for node in ast.walk(tree)
        if isinstance(node, ast.ImportFrom) and node.level == 0 and node.module in paths
        for alias in node.names
    ]
    pending = set(imports)
    changed = True
    while changed:  # each import resolves once (re-exports take more than one pass)
        changed = False
        for item in sorted(pending):
            path, local, source, name = item
            target = bound[source].get(name)
            if target is not None:
                bound[path][local] = target
                pending.discard(item)
                changed = True
    return bound


def _init(node: ast.ClassDef):
    return next((i for i in node.body if isinstance(i, ast.FunctionDef) and i.name == "__init__"), None)


def _super_calls(function):
    for inner in ast.walk(function):
        if (
            isinstance(inner, ast.Call)
            and isinstance(inner.func, ast.Attribute)
            and inner.func.attr == "__init__"
            and isinstance(inner.func.value, ast.Call)
            and isinstance(inner.func.value.func, ast.Name)
            and inner.func.value.func.id == "super"
        ):
            yield inner


def _argument(call, position, keyword):
    for item in call.keywords:
        if keyword is not None and item.arg == keyword:
            return item.value
    if position is not None and len(call.args) > position:
        return call.args[position]
    return None


def error_classes(trees: dict, bound) -> dict[tuple[str, str], tuple[int | None, str | None, tuple | None]]:
    """(module, class) -> (call-site message position, message keyword, parent) for every error
    class. A subclass without __init__ keeps its parent's; one whose __init__ hands a parameter
    straight to super().__init__ as the message takes that parameter's place; any other __init__
    gets (None, None): its own literal super().__init__ message is checked instead."""
    classes = {key: (*value, None) for key, value in BASES.items()}
    defs = {
        (path, n.name): n for path, tree in trees.items() for n in tree.body if isinstance(n, ast.ClassDef)
    }
    changed = True
    while changed:
        changed = False
        for key, node in defs.items():
            if key in classes:
                continue
            parent = next(
                (bound[key[0]].get(b.id) for b in node.bases if isinstance(b, ast.Name) and bound[key[0]].get(b.id) in classes),
                None,
            )
            if parent is None:
                continue
            init = _init(node)
            if init is None:
                classes[key] = (*classes[parent][:2], parent)
            else:
                position, keyword = None, None
                for call in _super_calls(init):
                    expression = _argument(call, *classes[parent][:2])
                    if isinstance(expression, ast.Name):
                        positional = [a.arg for a in init.args.args][1:]
                        if expression.id in positional:
                            position, keyword = positional.index(expression.id), expression.id
                        elif expression.id in [a.arg for a in init.args.kwonlyargs]:
                            keyword = expression.id
                classes[key] = (position, keyword, parent)
            changed = True
    return classes


def helper_functions(trees: dict, bound, classes) -> dict[tuple[str, str], set[tuple[int | None, str]]]:
    """Module functions that hand one of their parameters straight to an error class as its
    message and raise or return that error: `invalid(message)`, `_require(fact, code, message)`,
    `_error(code, message)` (T-107). Maps the function to every such parameter's (position,
    name), so call sites are read at each place. A parameter that only shares a name with a message (an
    input text, a commit message) does not make a helper: it must reach the message slot."""
    found = {}
    for path, tree in trees.items():
        for node in tree.body:
            if not isinstance(node, ast.FunctionDef):
                continue
            positional = [a.arg for a in node.args.posonlyargs + node.args.args]
            keyword_only = [a.arg for a in node.args.kwonlyargs]
            for inner in ast.walk(node):
                call = inner.exc if isinstance(inner, ast.Raise) else inner.value if isinstance(inner, ast.Return) else None
                if not (isinstance(call, ast.Call) and isinstance(call.func, ast.Name)):
                    continue
                target = bound[path].get(call.func.id)
                if target not in classes:
                    continue
                expression = _argument(call, *classes[target][:2])
                if isinstance(expression, ast.Name) and expression.id in positional + keyword_only:
                    name = expression.id
                    found.setdefault((path, node.name), set()).add((positional.index(name) if name in positional else None, name))
    return found


def english_messages(sources: dict[str, str]) -> list[tuple[str, str, str]]:
    """(module, constructor, normalized message) for every English user-facing error message."""
    trees = {path: ast.parse(source) for path, source in sources.items()}
    bound = bindings(trees)
    classes = error_classes(trees, bound)
    helpers = helper_functions(trees, bound, classes)
    found = []
    for path, tree in trees.items():
        constants = _constants(tree)
        for node in ast.walk(tree):
            # literal super().__init__ messages inside an error class with its own __init__
            if isinstance(node, ast.ClassDef) and (path, node.name) in classes and (path, node.name) not in BASES:
                parent = classes[(path, node.name)][2]
                init = _init(node)
                if init is not None:
                    for call in _super_calls(init):
                        _collect(found, path, node.name, call, *classes[parent][:2], constants)
            if not isinstance(node, ast.Call) or not isinstance(node.func, ast.Name):
                continue
            target = bound[path].get(node.func.id)
            if target in classes:
                _collect(found, path, target[1], node, *classes[target][:2], constants)
            elif target in helpers:
                for place in sorted(helpers[target], key=str):
                    _collect(found, path, target[1], node, *place, constants)
    return found


def _collect(found, path, name, call, position, keyword, constants):
    if position is None and keyword is None:
        return
    expression = _argument(call, position, keyword)
    for text in message_texts(expression, constants) if expression is not None else []:
        if is_english(text):
            found.append((path, name, normalize(text)))


def _gate():
    """scripts/pyright_baseline.py, which owns the suppression scanners (T-41 stage 2): the gate
    refuses the same comments when run on its own, so the rules live in one place."""
    spec = importlib.util.spec_from_file_location("pyright_baseline_gate", ROOT / "scripts" / "pyright_baseline.py")
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


_GATE = _gate()
type_suppressions = _GATE.type_suppressions
no_type_check_uses = _GATE.no_type_check_uses


# ---- imports inside functions (T-97) ---------------------------------------------------------

_DYNAMIC = ("__import__", "import_module")
_DYNAMIC_MODULES = ("importlib", "builtins")


def _dynamic_names(tree) -> set[str]:
    """Names bound to ``__import__`` or ``import_module`` anywhere in the module: the two
    themselves, ``from importlib import import_module as load`` and plain assignments such as
    ``load = __import__`` or ``load = importlib.import_module`` (followed until nothing changes)."""
    names = set(_DYNAMIC)
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and node.level == 0 and node.module in _DYNAMIC_MODULES:
            names.update(alias.asname or alias.name for alias in node.names if alias.name in _DYNAMIC)
    bindings = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Assign):
            bindings += [(target, node.value) for target in node.targets]
        elif isinstance(node, (ast.AnnAssign, ast.NamedExpr)) and node.value is not None:
            bindings.append((node.target, node.value))
    changed = True
    while changed:
        changed = False
        for target, value in bindings:
            if isinstance(target, ast.Name) and target.id not in names and _is_dynamic_function(value, names):
                names.add(target.id)
                changed = True
    return names


def _is_dynamic_function(node, names) -> bool:
    """``__import__``/``import_module`` by name (aliases in ``names``), as any attribute
    (``importlib.x``, ``builtins.x``), through a literal ``getattr(…, "…")`` or a literal subscript
    (``__builtins__["…"]``, ``vars(builtins)["…"]``)."""
    if isinstance(node, ast.Name):
        return node.id in names and isinstance(node.ctx, ast.Load)  # binding an alias is not a use
    if isinstance(node, ast.Attribute):
        return node.attr in _DYNAMIC and isinstance(node.ctx, ast.Load)
    if isinstance(node, ast.Subscript):
        return isinstance(node.slice, ast.Constant) and node.slice.value in _DYNAMIC
    return (
        isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id == "getattr"
        and len(node.args) >= 2 and isinstance(node.args[1], ast.Constant) and node.args[1].value in _DYNAMIC
    )


def lazy_imports(source: str) -> list[tuple[int, str, str]]:
    """Imports that run when a function is called, as (line, function, module) (T-97).

    Counted: every ``import``/``from … import`` statement (one per statement) and every use of
    ``__import__``/``import_module`` — called or only referenced (a default argument, a value
    passed on), by name, alias (plain, annotated and ``:=`` assignments followed), attribute,
    literal ``getattr`` or literal subscript — anywhere under a ``def``, ``async def`` or
    ``lambda`` node: the conservative side, so its decorators, defaults and annotations count too,
    and classes defined inside it. Aliases are collected for the whole module, so a same-named
    local can be counted too (more, never fewer). Not counted: module level, including its
    ``if``/``try``/``with`` blocks, ``if TYPE_CHECKING:`` and class bodies, which run on import.
    Known limits (documented, not detected): ``exec``/``compile``, ``runpy``, ``importlib.util``
    loaders, ``pkgutil.resolve_name``, ``pydoc.locate``, a non-literal ``getattr``/subscript,
    aliases kept in containers, attributes or tuple/``for``/``with`` targets, and modules added to
    an existing ``import``/``from … import`` statement.
    """
    tree = ast.parse(source)
    dynamic = _dynamic_names(tree)
    found: list[tuple[int, str, str]] = []

    def visit(node, function, owner):
        for child in ast.iter_child_nodes(node):
            if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef)):
                name = f"{owner}.{child.name}" if owner else child.name
                visit(child, name, name)
                continue
            if isinstance(child, ast.Lambda):
                scope = function or owner
                visit(child, f"{scope}.<lambda>" if scope else "<lambda>", owner)
                continue
            if isinstance(child, ast.ClassDef):
                visit(child, function, f"{owner}.{child.name}" if owner else child.name)
                continue
            if function:
                if isinstance(child, ast.Import):
                    found.append((child.lineno, function, ", ".join(alias.name for alias in child.names)))
                elif isinstance(child, ast.ImportFrom):
                    found.append((child.lineno, function, "." * child.level + (child.module or "")))
                elif isinstance(child, ast.Call) and _is_dynamic_function(child.func, dynamic):
                    first = child.args[0] if child.args else None
                    module = first.value if isinstance(first, ast.Constant) and isinstance(first.value, str) else "?"
                    found.append((child.lineno, function, module))
                    for part in (*child.args, *child.keywords):  # the callee itself is this one use
                        visit(part, function, owner)
                    continue
                elif _is_dynamic_function(child, dynamic):
                    found.append((child.lineno, function, "?"))  # referenced, called elsewhere
                    continue
            visit(child, function, owner)

    visit(tree, "", "")
    return sorted(found)


def validate_lazy_baseline(text: str) -> dict[str, int]:
    """The files of tests/audit_known_lazy_imports.json, refusing duplicate keys, unknown
    top-level keys, counts that are not whole numbers of at least 1, unsorted or odd paths."""

    def pairs(items):
        keys = [key for key, _ in items]
        if len(keys) != len(set(keys)):
            raise ValueError(f"중복 키: {sorted(k for k in set(keys) if keys.count(k) > 1)}")
        return dict(items)

    data = json.loads(text, object_pairs_hook=pairs)
    if not isinstance(data, dict) or set(data) != {"_comment", "files"} or not isinstance(data["files"], dict):
        raise ValueError("최상위 키는 _comment, files 두 개여야 합니다")
    files = data["files"]
    if list(files) != sorted(files):
        raise ValueError("files는 경로 순으로 정렬해야 합니다")
    for path, count in files.items():
        if not (path.startswith("agent_dev/") and path.endswith(".py")) or ".." in path.split("/"):
            raise ValueError(f"agent_dev 안의 .py 경로가 아닙니다: {path}")
        if isinstance(count, bool) or not isinstance(count, int) or count < 1:
            raise ValueError(f"개수는 1 이상 정수여야 합니다: {path}={count!r}")
    return files


def lazy_import_drift(current: dict[str, int], baseline: dict[str, int]):
    """(grown, new, shrunk, gone) between measured counts and the baseline, each a sorted list of
    (path, baseline, measured); a file absent from one side counts 0 there."""
    grown, new, shrunk, gone = [], [], [], []
    for path in sorted(set(current) | set(baseline)):
        old, now = baseline.get(path, 0), current.get(path, 0)
        if now > old:
            (grown if old else new).append((path, old, now))
        elif now < old:
            (shrunk if now else gone).append((path, old, now))
    return grown, new, shrunk, gone
