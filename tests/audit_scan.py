"""Source scanners for the audit invariants (T-35). Pure AST and text reads: nothing is run.

Used by tests/test_audit_invariants.py; kept apart so the scanners have their own unit tests.
Known limits (documented, not detected): calls through a non-literal ``getattr``, ``importlib``
or ``__import__``; error classes called as ``module.Class(...)``; messages built at run time from
variables; call sites of an error subclass whose ``__init__`` builds the message itself (its
literal ``super().__init__`` message is checked instead).
"""

from __future__ import annotations

import ast
import re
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
    """(relative path, source) of every module in agent_dev."""
    for path in sorted(PACKAGE.rglob("*.py")):
        yield path.relative_to(ROOT).as_posix(), path.read_text(encoding="utf-8")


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


def helper_functions(trees: dict, bound, classes) -> set[tuple[str, str]]:
    """Module functions whose first parameter is `message` and that raise an error class: the
    `invalid(message)` / `denied(message)` helpers. Unrelated same-named functions do not count."""
    found = set()
    for path, tree in trees.items():
        for node in tree.body:
            if not isinstance(node, ast.FunctionDef) or not node.args.args or node.args.args[0].arg != "message":
                continue
            for inner in ast.walk(node):
                if (
                    isinstance(inner, ast.Raise)
                    and isinstance(inner.exc, ast.Call)
                    and isinstance(inner.exc.func, ast.Name)
                    and bound[path].get(inner.exc.func.id) in classes
                ):
                    found.add((path, node.name))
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
                _collect(found, path, target[1], node, 0, "message", constants)
    return found


def _collect(found, path, name, call, position, keyword, constants):
    if position is None and keyword is None:
        return
    expression = _argument(call, position, keyword)
    text = message_text(expression, constants) if expression is not None else None
    if text is not None and is_english(text):
        found.append((path, name, normalize(text)))
