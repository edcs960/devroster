"""T-160: every git DevRoster runs outside an isolation spreads git_guard right after "git".

A command list that starts with "git" anywhere in agent_dev is found here. It spreads
``git_guard.INTERNAL``, ``ON_BEHALF`` or ``WITH_HOOKS`` as its next element (and, handed straight to a
call, passes an environment that is not left out, None or os.environ), never sets a guarded
setting again after it, or is listed in tests/audit_known_raw_git.json. A "gh" command list is
handed to a call with ``env=git_guard.gh_env(...)``. The list only shrinks: "kept" names what is
not a git DevRoster runs outside an isolation on a repository a role may write.

Each ``git_guard.env``, ``filters_off`` and ``gh_env`` call names its worktree's ``pin=`` (T-160
PR-3c), or its place is listed in tests/audit_unpinned_git.json: a git of the source checkout,
DevRoster's own folders or a file read with ``--file``, never of a task worktree. That list only
shrinks too; the run recorders in tests/test_git_pinned*.py check the values. Both finders know
git_guard by that name only: every module reaches it as ``git_guard.<name>``, calls a guard
environment function where it names it, and never imports it renamed or takes names out of it."""

import ast
import json
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
KNOWN = json.loads((ROOT / "tests" / "audit_known_raw_git.json").read_text(encoding="utf-8"))
UNPINNED = json.loads((ROOT / "tests" / "audit_unpinned_git.json").read_text(encoding="utf-8"))
PINNABLE = {"env", "filters_off", "gh_env"}
GUARDS = {"INTERNAL", "ON_BEHALF", "WITH_HOOKS"}
FOR_THE_USER = {"ON_BEHALF", "WITH_HOOKS"}
GUARDED_SETTINGS = ("core.hooksPath", "core.fsmonitor", "protocol.ext.allow", "log.showSignature", "gc.auto",
                    "maintenance.auto")
# Only these run a step for the user (on-behalf environment; WITH_HOOKS keeps the repository's hooks).
ON_BEHALF_PLACES = {"agent_dev/scm/git_publish.py::_git_run", "agent_dev/adapters/publishing.py::_run_git",
                    "agent_dev/adapters/repository_hooks.py::_git"}
WITH_HOOKS_PLACES = {"agent_dev/scm/git_publish.py::_git_run", "agent_dev/adapters/publishing.py::_run_git"}


def _guard_names(node, home=False):
    """The git_guard names a spread element uses (every branch of a conditional), else None.
    ``home``: in git_guard.py itself, where they are bare names."""
    if not isinstance(node, ast.Starred):
        return None
    names, parts = [], [node.value]
    while parts:
        part = parts.pop()
        if isinstance(part, ast.IfExp):
            parts += [part.body, part.orelse]
            continue
        if home and isinstance(part, ast.Name) and part.id in GUARDS:
            names.append(part.id)
            continue
        if not (isinstance(part, ast.Attribute) and isinstance(part.value, ast.Name)
                and part.value.id == "git_guard" and part.attr in GUARDS):  # fmt: skip
            return None
        names.append(part.attr)
    return names


def _calls(node, name):
    """Whether ``node`` is a call of ``git_guard.<name>``."""
    return (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr == name
            and isinstance(node.func.value, ast.Name) and node.func.value.id == "git_guard")  # fmt: skip


def _sets_again(node):
    """A command element that sets a guarded setting again (any case, also through --config-env)."""
    text = ast.unparse(node).lower()
    return any(setting.lower() in text for setting in GUARDED_SETTINGS) or "--config-env" in text


def _unguarded_env(env, names):
    """An environment that is left out, None, the process's own (os.environ in any form), or the
    on-behalf environment handed to a call that runs only INTERNAL."""
    if env is None or (isinstance(env, ast.Constant) and env.value is None) or "os.environ" in ast.unparse(env):
        return True
    on_behalf_env = _calls(env, "env") and any(
        k.arg == "internal" and not (isinstance(k.value, ast.Constant) and k.value.value is True) for k in env.keywords
    )
    return on_behalf_env and not FOR_THE_USER & set(names)


def _pinned(call):
    """A guard environment call that names a pin (not left out, not None)."""
    pin = next((k.value for k in call.keywords if k.arg == "pin"), None)
    return pin is not None and not (isinstance(pin, ast.Constant) and pin.value is None)


def _command_of(node):
    first = node.elts[0] if isinstance(node, (ast.List, ast.Tuple)) and node.elts else None
    return first.value if isinstance(first, ast.Constant) and first.value in ("git", "gh") else None


class _Finder(ast.NodeVisitor):
    def __init__(self, path):
        self.path, self.where, self.raw, self.passed, self.unpinned = path, [], Counter(), {}, Counter()
        self.on_behalf, self.with_hooks = set(), set()

    @property
    def place(self):
        return f"{self.path}::{'.'.join(self.where) or '<module>'}"

    def _scope(self, node):
        self.where.append(node.name)
        self.generic_visit(node)
        self.where.pop()

    visit_FunctionDef = visit_AsyncFunctionDef = visit_ClassDef = _scope

    def visit_Call(self, node):
        if any(_calls(node, name) for name in PINNABLE) and not _pinned(node):
            self.unpinned[self.place] += 1
        if node.args and _command_of(node.args[0]):
            env = next((k.value for k in node.keywords if k.arg == "env"), None)
            self.passed[id(node.args[0])] = env
        self.generic_visit(node)

    def _command(self, node):
        command = _command_of(node)
        if command == "gh":
            if not _calls(self.passed.get(id(node)), "gh_env"):
                self.raw[self.place] += 1
        elif command == "git":
            names = _guard_names(node.elts[1], self.path == "agent_dev/adapters/git_guard.py") if len(node.elts) > 1 else None
            again = any(_sets_again(e) for e in node.elts[2:])
            env = self.passed.get(id(node), ...)  # ... : not handed straight to a call
            lost = env is not ... and _unguarded_env(env, names or ())
            if names is None or again or lost:
                self.raw[self.place] += 1
            else:
                if FOR_THE_USER & set(names):
                    self.on_behalf.add(self.place)
                if "WITH_HOOKS" in names:
                    self.with_hooks.add(self.place)
        self.generic_visit(node)

    visit_List = visit_Tuple = _command  # ["git"] + arguments counts: nothing follows "git" there


def _finders():
    for file in sorted((ROOT / "agent_dev").rglob("*.py")):
        finder = _Finder(file.relative_to(ROOT).as_posix())
        finder.visit(ast.parse(file.read_text(encoding="utf-8")))
        yield finder


def _scan():
    raw, on_behalf, with_hooks = Counter(), set(), set()
    for finder in _finders():
        raw.update(finder.raw)
        on_behalf |= finder.on_behalf
        with_hooks |= finder.with_hooks
    return raw, on_behalf, with_hooks


def test_every_git_spreads_the_guard_or_is_listed_and_the_list_only_shrinks():
    raw, _, _ = _scan()
    known = Counter(KNOWN["kept"])
    new = {place: count for place, count in raw.items() if count > known[place]}
    assert not new, f"git without git_guard.INTERNAL/ON_BEHALF right after 'git' (or gh without gh_env): {new}"
    fixed = {place: count for place, count in known.items() if raw[place] < count}
    assert not fixed, f"fewer raw git calls than listed: lower tests/audit_known_raw_git.json {fixed}"


def test_every_guard_environment_names_its_pin_or_is_listed_and_the_list_only_shrinks():
    unpinned = Counter()
    for finder in _finders():
        unpinned.update(finder.unpinned)
    known = Counter(UNPINNED["kept"])
    new = {place: count for place, count in unpinned.items() if count > known[place]}
    assert not new, f"git_guard.env/filters_off/gh_env without pin= (a task worktree's git names its pin): {new}"
    fixed = {place: count for place, count in known.items() if unpinned[place] < count}
    assert not fixed, f"fewer unpinned guard environments than listed: lower tests/audit_unpinned_git.json {fixed}"


def _is_guard(module):
    """A dotted module name (relative or not) whose last part is git_guard."""
    return (module or "").rsplit(".", 1)[-1] == "git_guard"


def _loose_guards(tree, home=False):
    """Every way a module could reach git_guard other than ``git_guard.<name>`` the finders above
    read: an import that renames it or takes its names out of it, the module or a guard
    environment function held in another name or handed on (``g = git_guard``, ``e = git_guard.env``),
    its full dotted path, or an import of it by a name in a string. ``home``: git_guard.py itself."""
    found = []
    parents = {child: node for node in ast.walk(tree) for child in ast.iter_child_nodes(node)}
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            found += [a.name for a in node.names if _is_guard(a.name) and a.asname not in (None, "git_guard")]
        elif isinstance(node, ast.ImportFrom):
            module = "." * node.level + (node.module or "")
            joined = module if module.endswith(".") else f"{module}."
            if _is_guard(module) and not home:
                found += [joined + a.name for a in node.names]
            found += [joined + a.name for a in node.names if a.name == "git_guard" and a.asname not in (None, "git_guard")]
        elif isinstance(node, ast.Name) and node.id == "git_guard":
            parent = parents.get(node)
            if not (isinstance(parent, ast.Attribute) and parent.value is node):
                found.append(f"git_guard held or handed on (line {node.lineno})")
        elif isinstance(node, ast.Attribute) and node.attr == "git_guard":
            found.append(f"{ast.unparse(node)} (line {node.lineno})")
        elif isinstance(node, ast.Attribute) and node.attr in PINNABLE and isinstance(node.value, ast.Name) \
                and node.value.id == "git_guard":  # fmt: skip
            parent = parents.get(node)
            if not (isinstance(parent, ast.Call) and parent.func is node):
                found.append(f"git_guard.{node.attr} held or handed on (line {node.lineno})")
        elif isinstance(node, ast.Call) and any(
            isinstance(a, ast.Constant) and isinstance(a.value, str) and "git_guard" in a.value for a in node.args
        ) and ast.unparse(node.func).rsplit(".", 1)[-1] in ("import_module", "__import__"):
            found.append(f"{ast.unparse(node)} (line {node.lineno})")
    return found


def test_git_guard_is_reached_only_by_its_own_name():
    loose = {}
    for file in sorted((ROOT / "agent_dev").rglob("*.py")):
        path = file.relative_to(ROOT).as_posix()
        found = _loose_guards(ast.parse(file.read_text(encoding="utf-8")), path == "agent_dev/adapters/git_guard.py")
        if found:
            loose[path] = found
    assert not loose, f"reach git_guard as git_guard.<name> only (from agent_dev.adapters import git_guard): {loose}"


def test_the_loose_guard_finder_catches_what_it_should():
    code = '''
from agent_dev.adapters import git_guard
from agent_dev.adapters import git_guard as git_guard
import agent_dev.adapters.git_guard as git_guard
from agent_dev.adapters.git_guard import env as git_env
from agent_dev.adapters.git_guard import INTERNAL
from agent_dev.adapters import git_guard as guard
from . import git_guard as guard2
from .git_guard import env
import agent_dev.adapters.git_guard as guard3
from agent_dev.adapters import safe_write as git_guard_other
from agent_dev.adapters import not_git_guard
from agent_dev.adapters.not_git_guard import env as other_env

def f(root, pin):
    run(["git", *git_guard.INTERNAL, "status"], env=git_guard.env(pin=pin))
    g = git_guard
    e = git_guard.env
    use(git_guard)
    agent_dev.adapters.git_guard.env()
    importlib.import_module("agent_dev.adapters.git_guard")
    __import__("agent_dev.adapters.git_guard")
    importlib.import_module("agent_dev.adapters.safe_write")
    git_guard.filters_off(root, pin=pin)
'''
    assert sorted(_loose_guards(ast.parse(code))) == sorted([
        "agent_dev.adapters.git_guard.env", "agent_dev.adapters.git_guard.INTERNAL", "agent_dev.adapters.git_guard",
        ".git_guard", ".git_guard.env", "agent_dev.adapters.git_guard",
        "git_guard held or handed on (line 17)", "git_guard.env held or handed on (line 18)",
        "git_guard held or handed on (line 19)", "agent_dev.adapters.git_guard (line 20)",
        "importlib.import_module('agent_dev.adapters.git_guard') (line 21)", "__import__('agent_dev.adapters.git_guard') (line 22)",
    ])


def test_the_pin_finder_catches_what_it_should():
    code = '''
def f(a, pin):
    git_guard.env()
    git_guard.env(pin=None)
    git_guard.env(internal=False, pin=pin)
    git_guard.filters_off(a)
    git_guard.filters_off(a, pin=pin)
    git_guard.gh_env()
    git_guard.gh_env(pin=pin.for_hooks() if a else pin)
    env()
    other.env()
'''
    finder = _Finder("x.py")
    finder.visit(ast.parse(code))
    assert finder.unpinned == Counter({"x.py::f": 4})


def test_only_the_steps_run_for_the_user_can_keep_the_repository_hooks():
    _, on_behalf, with_hooks = _scan()
    assert on_behalf == ON_BEHALF_PLACES and with_hooks == WITH_HOOKS_PLACES


def test_the_finder_catches_what_it_should():
    code = '''
def f(a):
    ["git", "-C", a]
    ["git", *git_guard.INTERNAL, "-C", a]
    ("git", *(git_guard.ON_BEHALF if a else git_guard.INTERNAL))
    ["git", *other.INTERNAL]
    ["git"] + a
    run(["gh", "api"])
    run(["gh", "api"], env=git_guard.gh_env())
    run(["git", *git_guard.INTERNAL, "status"])
    run(["git", *git_guard.INTERNAL, "status"], env=None)
    run(["git", *git_guard.INTERNAL, "status"], env=os.environ)
    run(["git", *git_guard.INTERNAL, "status"], env=git_guard.env())
    ["git", *git_guard.INTERNAL, "-c", "core.hooksPath=.husky", "commit"]
    ["git", *git_guard.INTERNAL, "-c", "core.hookspath=.husky", "commit"]
    run(["git", *git_guard.INTERNAL, "status"], env=dict(os.environ))
    run(["git", *git_guard.INTERNAL, "status"], env=git_guard.env(internal=False))
    run(["git", *git_guard.ON_BEHALF, "push"], env=git_guard.env(internal=False))
    ["git", *(git_guard.WITH_HOOKS if a else git_guard.ON_BEHALF if a else other.X)]
    run(["git", *(git_guard.WITH_HOOKS if a else git_guard.INTERNAL), "push"], env=git_guard.env(internal=False))

class C:
    def f(self):
        ["git", "status"]
'''
    finder = _Finder("x.py")
    finder.visit(ast.parse(code))
    assert finder.raw == Counter({"x.py::f": 12, "x.py::C.f": 1}) and finder.on_behalf == {"x.py::f"}
    assert finder.with_hooks == {"x.py::f"}


def test_the_guard_is_only_setting_pairs():
    """gh_env hands INTERNAL on as settings: it holds nothing but -c pairs."""
    from agent_dev.adapters import git_guard

    for guard in (git_guard.INTERNAL, git_guard.ON_BEHALF, git_guard.WITH_HOOKS):
        assert set(guard[::2]) == {"-c"} and all("=" in setting for setting in guard[1::2])
