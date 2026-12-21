"""T-198 PR③a: the comparisons of what an isolated command may open with what it may not, in one
module (sandbox_overlap), and the judgement right before the rules are written (gate_sandbox.render).

Specs are made here directly (the fields the rules are written from), with real folders under the
test's own folder: the comparison also asks the folders themselves (another name of one place)."""

import ast
import collections
import dataclasses
import os
import sys
from pathlib import Path

import pytest

from agent_dev.adapters import check_server, sandbox_cache_use
from agent_dev.adapters import gate_sandbox as G
from agent_dev.adapters import path_overlap as PO
from agent_dev.adapters import sandbox_ipc as I
from agent_dev.adapters import sandbox_overlap as O
from agent_dev.adapters import sandbox_paths as P
from agent_dev.adapters import sandbox_view as V

posix_only = pytest.mark.skipif(os.name == "nt", reason="verification isolation is macOS and Linux only")
TOOLS = ("sandbox-exec", "bwrap")
NOT_PATHS = {"mode", "network", "cpu_seconds", "kind", "read_only", "cache_only", "cache_record", "refused", "guard_refused",
             "notes", "ui_ports", "local_ports", "bind_refused", "app_tool"}  # fmt: skip


def test_the_moved_names_are_gone_from_their_old_place():  # S2: a test changing the old one would change nothing
    for name in ("cli_places", "CLI_RUN_READ", "CLI_RUN_WRITTEN", "reopen_temporary", "cli_guard_problem", "_resolved", "_unique"):
        assert not hasattr(P, name), name
    assert not hasattr(G, "_cli_early")
    assert G.AUTOSTART is O.AUTOSTART and G.RUNS_FOLDERS is O.RUNS_FOLDERS and O.reopen_temporary is O.reopen_check


@pytest.fixture
def made(tmp_path):
    """Folders of one project: home, worktree, caches, temporary folders, a guarded folder, a CLI home."""
    root = tmp_path.resolve()
    names = ("home/.ssh", "home/tmp/inner", "wt", "caches/k", "caches/.locks", "drs/k", "guard", "mgmt/cli/claude/s/1",
             "mgmt/cli/gemini/.gemini", "other")  # fmt: skip
    for name in names:
        (root / name).mkdir(parents=True, exist_ok=True)
    return root


def base(r: Path, **extra) -> G.Spec:
    spec = G.Spec(mode="require", writable=(str(r / "wt"),), protected_read=(str(r / "home/.ssh"),), home=(str(r / "home"),),
                  cache=str(r / "caches/k"), cache_root=str(r / "caches"), tmp_root=str(r / "drs"), tmp=str(r / "drs/k"),
                  guarded=(str(r / "guard"),), ui_ports=(8765,))  # fmt: skip
    return dataclasses.replace(spec, **extra)


def refused(spec, words=""):
    """Each tool refuses with the same words before its rules are written; the early judgement too."""
    found = set()
    for tool in TOOLS:
        with pytest.raises(G.SandboxRefused) as caught:
            G.render(spec, tool, environ={}, uid=None)
        found.add(str(caught.value))
    with pytest.raises(G.SandboxRefused):
        G._refuse(spec)
    assert len(found) == 1 and words in found.pop(), found


def renders(spec):
    for tool in TOOLS:
        assert G.render(spec, tool, environ={}, uid=None)
    G._refuse(spec)


def hidden_again(spec, reopened, places):
    """Each of ``places`` in the folder ``reopened`` opened again is hidden again by the rules written:
    macOS Q (the cache root) or S (read-hidden) after T; Linux a tmpfs mounted after the folder's bind."""
    profile, params = G.render(spec, "sandbox-exec")
    lines = profile.splitlines()
    opened = next(i for i, line in enumerate(lines) if line.startswith("(allow file-read-data file-write*") and '(param "T0")' in line)
    for place in places:
        keys = [k for k, v in params.items() if v == place and k[0] in "QS" and k[1:].isdigit()]
        assert keys, (place, params)
        at = [i for i, line in enumerate(lines) if any(f'(param "{k}")' in line for k in keys)]
        assert at and all(i > opened and lines[i].startswith("(deny file-read") for i in at), (place, at, opened)
    args = G.render(spec, "bwrap", environ={}, uid=None)
    at = {(args[i], args[i + 1]): i for i in range(len(args) - 1)}
    bound = at[("--bind-try", reopened)]
    for place in places:
        assert at.get(("--tmpfs", place), -1) > bound, (place, args)


# ---- J: the table, row by row (each with what stays allowed beside it) -----------------------------


@posix_only
def test_a_worktree_holding_or_inside_the_temporary_folders_root_is_refused(made):  # J2·J3·X17
    refused(base(made, writable=(str(made),), protected_read=(), home=()), "통째로 가리는 폴더")  # (the home: B first)
    refused(base(made, writable=(str(made / "drs" / "other"),)), "통째로 가리는 폴더")
    renders(base(made))  # its own temporary folder strictly inside the root: allowed (X18)


@posix_only
def test_a_worktree_holding_the_cache_root_is_refused_first_by_its_locks(made):  # J1·X16
    spec = base(made, writable=(str(made),), protected_read=(str(made / "caches/.locks"),), home=(), tmp_root="", tmp="")
    refused(spec, "보호할 위치가 작업 폴더 안에")  # A before C
    refused(dataclasses.replace(spec, protected_read=()), "통째로 가리는 폴더")
    renders(base(made, writable=(str(made / "caches" / "wt"),)))  # J4·X20b: a worktree strictly in the cache root


@posix_only
def test_a_reopened_folder_strictly_holding_the_cache_root_is_hidden_again_but_never_at_it(made):  # J7·X20a·X20c
    guard = str(made / "guard")
    spec = base(made, reopen=(str(made),), protected_read=(), guarded=(), tmp_root="", tmp="")
    renders(spec)
    hidden_again(spec, str(made), (str(made / "caches"),))  # the cache root: Q, a tmpfs after the bind
    for read in ((), (guard,)):  # a guarded folder held: refused, read-hidden or not (spec_for does not open it again)
        refused(base(made, reopen=(str(made),), protected_read=read, docker=read, tmp_root="", tmp=""), "통째로 가리는 폴더")
    refused(base(made, reopen=(str(made),), protected_read=(), guarded=()), "통째로 가리는 폴더")  # the temporary folders' root: never
    refused(base(made, reopen=(str(made / "caches"),)), "통째로 가리는 폴더")
    refused(base(made, reopen=(str(made / "guard" / "x"),)), "통째로 가리는 폴더")  # inside a hidden folder
    if sys.platform == "darwin":  # another case is the same folder there
        refused(base(made, reopen=(str(made / "CACHES"),)), "통째로 가리는 폴더")


def test_the_temporary_folder_is_not_opened_again_around_or_at_every_projects_folders(tmp_path):  # J6·X19·X20c
    home = tmp_path / "home"
    temporary = home / "tmp"
    (temporary / "drs").mkdir(parents=True)
    args = (str(temporary), str(temporary), [str(home)])
    assert O.reopen_check(*args) == ((str(temporary),), "")
    assert O.reopen_check(*args, roots=[str(temporary / "drs")]) == ((), P.NOTE_TMP_PROTECTED)  # holds the root
    assert O.reopen_check(*args, roots=[str(home)]) == ((), P.NOTE_TMP_PROTECTED)  # inside it
    assert O.reopen_check(*args, inside_roots=[str(temporary)]) == ((), P.NOTE_TMP_PROTECTED)  # at the cache root
    assert O.reopen_check(*args, inside_roots=[str(temporary / "drs")]) == ((str(temporary),), "")  # holds it: Q
    if sys.platform == "darwin":
        assert O.reopen_check(*args, inside_roots=[str(temporary).upper()]) == ((), P.NOTE_TMP_PROTECTED)


@posix_only
def test_a_place_hidden_just_before_the_start_is_judged_before_anything_runs(made, monkeypatch):  # J8·J9·J10·R1·L3
    seen = []
    monkeypatch.setattr(G, "available", lambda **k: ("bwrap", ""))
    monkeypatch.setattr(G, "_refuse", lambda spec, real=G._refuse: seen.append(spec) or real(spec))
    for given in (made / "wt" / "key", made):  # in the worktree, around it
        monkeypatch.setattr(I, "ensure_guards", lambda places, managed=None, g=str(given): ((*places, g), ""))
        clean = base(made, guarded=(), tmp_root="", tmp="")
        with pytest.raises(G.SandboxRefused, match="보호할 위치가 작업 폴더 안에"):
            G.require_available(clean)
        assert str(given) in seen[-1].guarded and str(given) in seen[-1].protected_read  # R1: the spec made just now
        with pytest.raises(G.SandboxRefused):
            G.wrap([sys.executable, "-c", "pass"], clean, env={}, cwd=made / "wt")
    inner = str(made / "home/tmp/inner")
    monkeypatch.setattr(I, "ensure_guards", lambda places, managed=None: ((*places, inner), ""))
    with pytest.raises(G.SandboxRefused, match="통째로 가리는 폴더"):  # J10: made in the temporary folder opened again
        G.require_available(base(made, reopen=(str(made / "home/tmp"),), guarded=()))


@posix_only
def test_a_place_kept_from_being_written_in_a_session_of_the_ai_cli_is_refused(made):  # J11·J12·X26·E
    cli = made / "mgmt/cli/claude"
    spec = base(made, app_home=str(cli), app_own=str(cli / "s/1"), app_tool="claude")
    refused(dataclasses.replace(spec, protected_write=(str(cli / "s/1/cache"),)), "AI CLI 홈 안에 보호 위치가 있음")
    renders(dataclasses.replace(spec, protected_write=(str(made / "mgmt"),)))  # around it: DevRoster's folders
    renders(dataclasses.replace(spec, readable=(str(made / "other"),), protected_write=(str(made / "other" / "x"),)))  # J21: read again


@posix_only
@pytest.mark.parametrize("case", ["session", "around"])
def test_a_cache_the_command_names_is_judged_after_it_is_added_and_the_cache_is_let_go(made, monkeypatch, case):  # J11·J18 (wrap)
    """The real cache preparation adds a cache location the command named (kept from being written);
    the rules are judged with it, and a refusal there lets the project cache go."""
    monkeypatch.setattr(G, "available", lambda **k: ("bwrap", ""))
    monkeypatch.setattr(G.sandbox_env, "LINUX_PRIVATE", ())  # Linux: the test's folder is under /tmp (16.15)
    prepared = []
    monkeypatch.setattr(G, "_with_cache", lambda s, env, real=G._with_cache: prepared.append(real(s, env)) or prepared[-1])
    cli, darwin = made / "mgmt/cli/claude", sys.platform == "darwin"
    fresh = {"cache": str(made / "caches" / case), "tmp_root": str(made / f"drs-{case}"), "tmp": str(made / f"drs-{case}/k") if darwin else ""}
    if case == "session":
        spec, named, words = base(made, app_home=str(cli), app_own=str(cli / "s/1"), app_tool="claude", **fresh), cli / "s/1/pip", "AI CLI 홈 안에 보호 위치가 있음"
    else:
        (made / "t2/tmp").mkdir(parents=True)
        spec, named, words = base(made, reopen=(str(made / "t2/tmp"),), **fresh), made / "t2", "다시 여는 임시 폴더"
    with pytest.raises(G.SandboxRefused, match=words):
        G.wrap([sys.executable, "-c", "pass"], spec, env={"PIP_CACHE_DIR": str(named)}, cwd=made / "wt")
    assert len(prepared) == 1 and str(named) in prepared[0][0].protected_write  # added by the real preparation
    held = sandbox_cache_use.hold_exclusive(sandbox_cache_use.lock_path(spec.cache_root, case))
    assert held is not None  # let go
    held.close()


@posix_only
def test_a_gemini_home_is_read_only_so_a_place_kept_from_being_written_in_it_stays(made):  # J20·X32
    home = made / "mgmt/cli/gemini"
    renders(base(made, app_home=str(home), app_tool="gemini", protected_write=(str(home / ".gemini" / "settings.json"),)))


@posix_only
def test_a_place_kept_from_being_written_around_the_reopened_temporary_folder_is_refused(made):  # J18·J19·X12·X13·F
    tmp = made / "home/tmp"
    refused(base(made, reopen=(str(tmp),), protected_write=(str(made / "home"),)), "다시 여는 임시 폴더")
    refused(base(made, reopen=(str(tmp),), protected_write=(str(tmp),)), "다시 여는 임시 폴더")
    inner = base(made, reopen=(str(tmp),), protected_write=(str(tmp / "inner"),))
    renders(inner)  # strictly inside: written again over the folder, then kept again by K
    _profile, params = G.render(inner, "sandbox-exec")
    assert any(params[k] == str(tmp / "inner") for k in params if k.startswith("K"))


@posix_only
def test_the_check_servers_folder_in_the_worktree_is_refused(made):  # J13
    spec = G.Spec.from_json(G.with_write_blocked(base(made).to_json(), made / "wt" / "checks"))
    refused(spec, "보호할 위치가 작업 폴더 안에")


@posix_only
def test_a_place_of_the_ai_cli_meeting_a_folder_hidden_everywhere_is_refused(made):  # X29·D
    cli = made / "mgmt/cli/claude"
    refused(base(made, app_home=str(cli), guarded=(str(cli / "s"),)), "실행 키·브라우저 보호 폴더와 겹침")
    refused(base(made, readable=(str(made / "guard" / "x"),)), "실행 키·브라우저 보호 폴더와 겹침")


@posix_only
@pytest.mark.parametrize(
    ("field", "where"),
    [("protected_read", "wt/a"), ("protected_read", "."), ("content_read", "wt/a"), ("protected_write", "wt/a"),
     ("pinned", "wt/a"), ("docker", "wt/d.sock")],
)  # fmt: skip
def test_a_hidden_place_in_or_around_a_folder_written_again_is_refused(made, field, where):  # X1·X2·X7·X8·X10·X15·A
    refused(base(made, **{field: (str((made / where).resolve()),)}), "보호할 위치가 작업 폴더 안에")


@posix_only
def test_what_only_hides_contents_or_writing_may_hold_the_worktree(made):  # X9·X11·X15
    renders(base(made, content_read=(str(made),), protected_write=(str(made),), pinned=(str(made),)))


@posix_only
def test_the_home_opened_again_is_refused(made):  # X23·B
    refused(base(made, writable=(str(made),), protected_read=(), home=(str(made / "home"),)), "홈 폴더가")
    refused(base(made, home=("/",)), "홈 폴더가")


@posix_only
def test_a_scan_and_an_mcp_server_open_nothing_that_is_judged(made):  # J16·J17·X39
    renders(base(made, read_only=True, writable=(), tmp_root=str(made / "wt")))  # read-only: no temporary root
    renders(base(made, cache_only=True))
    refused(base(made, cache_only=True, protected_read=(str(made / "caches/k/x"),)), "보호할 위치가 작업 폴더 안에")  # X39


# ---- where it is asked ----------------------------------------------------------------------------


@posix_only
def test_wrap_judges_early_and_right_before_the_rules_with_what_was_added(made, monkeypatch):  # J14·R2
    tables, rendered = [], []
    monkeypatch.setattr(G, "available", lambda **k: ("bwrap", ""))
    monkeypatch.setattr(G, "table_of", lambda spec, real=G.table_of: tables.append(spec) or real(spec))
    monkeypatch.setattr(G, "bwrap_args", lambda spec, **k: rendered.append(spec) or [])
    extra = str(made / "other")
    monkeypatch.setattr(G, "_with_cache", lambda s, env: (dataclasses.replace(s, protected_write=(*s.protected_write, extra)), {}, ""))
    monkeypatch.setattr(G, "_hold", lambda spec: None)
    G.wrap([sys.executable, "-c", "pass"], base(made), env={}, cwd=made / "wt")
    assert len(tables) == 2 and rendered == [tables[1]] and extra in rendered[0].protected_write


@posix_only
def test_the_check_server_says_why_and_counts_nothing(made, monkeypatch):  # J22
    monkeypatch.setattr(G, "available", lambda **k: ("bwrap", ""))
    monkeypatch.setattr(I, "ensure_guards", lambda places, managed=None: ((*places, str(made / "wt" / "key")), ""))
    ran = []
    monkeypatch.setattr(check_server, "run_check", lambda *a, **k: ran.append(a) or "ran")
    checks = {"unit": {"name": "unit", "command": ["x"], "cwd": str(made / "wt"), "timeout": 30,
                       "sandbox": base(made, guarded=()).to_json()}}  # fmt: skip
    state = {"calls": 0, "max_calls": 3}
    call = {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": check_server.TOOL, "arguments": {"gate": "unit"}}}
    answer = check_server.handle(call, checks, state)["result"]
    assert answer["isError"] and "보호할 위치가 작업 폴더 안에" in answer["content"][0]["text"]
    assert ran == [] and state["calls"] == 0


@posix_only
def test_a_view_is_rendered_with_the_guarded_folders_read_hidden_as_a_start_does(made):  # a preview capture's view
    """spec_for leaves the guarded folders out of protected_read (the start adds them, ``_guarded``): a
    view of the rules is rendered as the start renders them, the guarded folder hidden."""
    guard = str(made / "guard")
    spec = base(made)
    assert guard in spec.guarded and guard not in spec.protected_read
    view = V.write_view(spec, platform="darwin")
    assert any(not rule.allow and ("subpath", guard) in rule.filters for rule in view.rules)
    assert V.write_view(spec, platform="linux").opened
    held = base(made, reopen=(str(made / "home/tmp"),), guarded=(str(made / "home/tmp/inner"),))
    for platform in ("darwin", "linux"):  # as the start: refused
        with pytest.raises(V.Unknown):
            V.write_view(held, platform=platform)


@posix_only
@pytest.mark.parametrize(("where", "mode", "kind"), [("home/tmp/browser", "prefer", "gate"), ("home/tmp", "require", "gate"),
                                                    ("home", "prefer", "gate"), ("home/tmp/browser", "off", "cli")])  # fmt: skip
def test_a_temporary_folder_meeting_a_guarded_folder_is_not_opened_again(tmp_path, monkeypatch, where, mode, kind):  # C (spec_for)
    """An AI CLI runs isolated (require) whatever the verification's mode: its guarded folders are known at once."""
    home = tmp_path / "home"
    (home / "tmp" / "browser").mkdir(parents=True)
    monkeypatch.setattr(I, "guard_places", lambda platform=None: (str((tmp_path / where).resolve()),))
    monkeypatch.setattr(I, "prepare_guards", lambda places, managed: "")
    bindings = {"source": {"worktree": str(tmp_path / "wt" / "T" / "src"), "path": str(tmp_path / "src"),
                           "common_dir": str(tmp_path / "src" / ".git")}}  # fmt: skip
    made = G.spec_for({"verification": {"sandbox": mode}}, bindings=bindings, home=home, management=tmp_path / "mgmt", kind=kind,
                      default_home=tmp_path / "defhome", timeout=10, user_tmp="/private/var/folders/a/b", tempdir=str(home / "tmp"))  # fmt: skip
    assert made.reopen == () and P.NOTE_TMP_PROTECTED in made.notes, (made.reopen, made.notes)
    assert made.guarded


def test_linux_temporary_variables_not_opened_again_point_at_its_own_tmp(tmp_path):  # TEMP·TMP as TMPDIR (linux_args)
    home, wt = tmp_path / "home", tmp_path / "wt"
    env = {"TEMP": str(home / "tmp"), "TMP": str(wt / "t"), "TMPDIR": str(home / "tmp")}
    assert I.linux_tmp_env(env, keep=(str(wt),), platform="linux") == {"TEMP": "/tmp"}  # the worktree's own: kept
    assert I.linux_tmp_env(env, keep=(str(wt), str(home / "tmp")), platform="linux") == {}  # opened again: kept
    assert I.linux_tmp_env(env, keep=(), platform="darwin") == {}  # macOS: darwin_env
    assert I.linux_tmp_env({"TEMP": ".scratch"}, keep=(str(wt),), platform="linux") == {}  # the child's working folder's own


@posix_only
@pytest.mark.parametrize("field", ["writable", "cache", "tmp"])
def test_each_folder_written_again_is_compared(made, field):  # S1 (a field of the table left out of its row: X4)
    where = {"writable": made / "wt", "cache": made / "caches/k", "tmp": made / "drs/k"}[field]
    renders(base(made))
    refused(base(made, protected_read=(str(where / "secret"),)), "보호할 위치가 작업 폴더 안에")


@posix_only
def test_a_view_of_rules_that_would_open_what_they_hide_is_refused(made):  # J23
    with pytest.raises(V.Unknown):
        V.write_view(base(made, writable=(str(made),), protected_read=()), platform="darwin")
    assert V.write_view(base(made), platform="linux").opened


@posix_only
def test_what_spec_for_checked_of_the_ai_cli_reaches_the_rules_unchanged(made, monkeypatch):  # J26
    cli = made / "mgmt/cli/claude"
    spec = base(made, kind="cli", app_home=str(cli), app_own=str(cli / "s/1"), readable=(str(made / "other"),), reopen=(str(made / "home/tmp"),))
    seen = []
    monkeypatch.setattr(G, "available", lambda **k: ("bwrap", ""))
    monkeypatch.setattr(G, "bwrap_args", lambda s, **k: seen.append(s) or [])
    monkeypatch.setattr(G, "_hold", lambda spec: None)
    monkeypatch.setattr(G, "_with_cache", lambda s, env: (dataclasses.replace(s, protected_write=(*s.protected_write, str(made / "x"))), {}, ""))
    G.wrap([sys.executable, "-c", "pass"], spec, env={}, cwd=made / "wt")
    keys = ("app_home", "app_own", "app_kept", "app_hidden", "app_read", "app_tool", "readable", "writable_again", "writable", "reopen", "cache", "tmp")
    for after in (seen[0], G.Spec.from_json(spec.to_json())):
        assert {k: getattr(after, k) for k in keys} == {k: getattr(spec, k) for k in keys}
    mcp = dataclasses.replace(spec, cache_only=True)
    for emptied in ("writable", "reopen", "app_home", "writable_again"):
        assert not getattr(mcp, emptied)
    assert {k: getattr(mcp, k) for k in keys if k not in ("writable", "reopen", "app_home", "writable_again")} == {
        k: getattr(spec, k) for k in keys if k not in ("writable", "reopen", "app_home", "writable_again")}


# ---- structure ------------------------------------------------------------------------------------


def _renderer_fields() -> set:
    """Spec fields the renderers and their helpers read (``spec.<name>``), looked up apart from ROLES."""
    found = set()
    for module in ("gate_sandbox", "sandbox_ipc", "sandbox_cli_home"):
        tree = ast.parse((Path(G.__file__).parent / f"{module}.py").read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name) and node.value.id == "spec":
                found.add(node.attr)
    return found & set(G.Spec.__dataclass_fields__)


def test_every_path_a_rule_is_written_with_has_a_role_or_a_reason():  # S1 (a field forgotten)
    paths = set(G.Spec.__dataclass_fields__) - NOT_PATHS
    assert paths == set(O.ROLES) | set(O.RENDER_EXTRAS), sorted(paths ^ (set(O.ROLES) | set(O.RENDER_EXTRAS)))
    assert _renderer_fields() - NOT_PATHS <= paths
    assert not set(O.ROLES) & set(O.RENDER_EXTRAS)


def test_the_rules_are_written_only_through_render():  # S5: any reference anywhere, a call or not, an alias or a name in a string too
    names = {"darwin_profile", "bwrap_args"}
    found = []
    for path in sorted((Path(G.__file__).parents[1]).rglob("*.py")):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        parents = {child: node for node in ast.walk(tree) for child in ast.iter_child_nodes(node)}
        for node in ast.walk(tree):
            if isinstance(node, ast.alias):
                hit = node.name.rpartition(".")[2] in names or node.asname in names
            elif isinstance(node, ast.Constant):
                hit = node.value in names
            else:
                hit = (node.id if isinstance(node, ast.Name) else node.attr if isinstance(node, ast.Attribute) else None) in names
            if hit:
                owner = parents.get(node)
                while owner is not None and not isinstance(owner, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda)):
                    owner = parents.get(owner)
                found.append((path.name, getattr(owner, "name", "<lambda>") if owner is not None else "<module>"))
    assert sorted(set(found)) == [("gate_sandbox.py", "render")], found


def _counted(run) -> collections.Counter:
    """Calls made while ``run`` runs: the comparisons, the folder lookups, and what would read the disk
    beyond them (resolving links, listing folders), seen by the profiler (nothing replaced)."""
    codes = {PO.nested.__code__: "nested", PO.holding.__code__: "holding", PO.pairs.__code__: "pairs", PO._id.__code__: "_id",
             os.path.realpath.__code__: "realpath"}  # fmt: skip
    counts = collections.Counter()

    def seen(frame, event, arg):
        if event == "call" and frame.f_code in codes:
            counts[codes[frame.f_code]] += 1
        elif event == "c_call" and arg in (os.scandir, os.listdir):
            counts["listing"] += 1

    sys.setprofile(seen)
    try:
        run()
    finally:
        sys.setprofile(None)
    return counts


@posix_only
@pytest.mark.parametrize("places", [1, 5])
def test_one_judgement_compares_in_a_few_calls_whatever_the_number_of_places(made, places):  # C1 (D17)
    cli = made / "mgmt/cli/claude"
    secrets = tuple(str(made / "home" / f"secret{i}") for i in range(120))
    five = {"app_own": str(cli / "s/1"), "readable": (str(made / "other"), str(made / "mgmt")), "writable_again": (str(made / "home/tmp"),)}
    spec = base(made, protected_read=secrets, app_home=str(cli), app_tool="claude", **(five if places == 5 else {}))
    table = O.table_of(spec)
    assert len([p for p in (*table.cli_write, *table.cli_read) if p]) == places
    hidden = (*table.read, *table.content, *table.write, *table.ways, *table.whole, *table.home)
    opened = (*table.written, *table.reopen, *table.cli_write, *table.cli_read)
    PO._folded.cache_clear()
    counts = _counted(lambda: O.conflict(table))
    assert counts["pairs"] and counts["_id"], counts  # the profiler saw them
    assert counts["nested"] + counts["holding"] + counts["pairs"] <= 10, counts
    assert counts["_id"] <= 10 * (len(hidden) + len(opened)), counts
    assert counts["realpath"] == 0 and counts["listing"] == 0, counts


@posix_only
@pytest.mark.skipif(sys.platform != "darwin", reason="macOS volumes ignore case")
def test_a_worktree_in_the_cache_root_by_another_case_is_run_again_there(made):  # D16 XC
    (made / "caches/wt").mkdir()
    spec = base(made, writable=(str(made / "CACHES" / "wt"),))
    renders(spec)  # strictly inside the cache root: allowed
    assert str(made / "CACHES" / "wt") in I.reopened_runs(spec)


@posix_only
def test_the_cache_prepared_right_before_the_start_changes_nothing_spec_for_checked(made, monkeypatch):  # J26 (the real _with_cache)
    monkeypatch.setattr(G.sandbox_env, "LINUX_PRIVATE", ())  # Linux: the test's folder is under /tmp (16.15)
    cli = made / "mgmt/cli/claude"
    spec = base(made, kind="cli", app_home=str(cli), app_own=str(cli / "s/1"), readable=(str(made / "other"),), reopen=(str(made / "home/tmp"),),
                cache=str(made / "caches/new"), tmp_root=str(made / "drs2"), tmp=str(made / "drs2/new") if sys.platform == "darwin" else "")  # made by the preparation
    named = made / "elsewhere" / "pip"
    after, _values, _note = G._with_cache(spec, {"PIP_CACHE_DIR": str(named)})
    assert str(named) in after.protected_write  # a cache location the command named: kept from being written
    keys = ("app_home", "app_own", "app_kept", "app_hidden", "app_read", "app_tool", "readable", "writable_again", "writable", "reopen", "cache", "tmp")
    assert {k: getattr(after, k) for k in keys} == {k: getattr(spec, k) for k in keys}
