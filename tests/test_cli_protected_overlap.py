"""T-198 D2·D4: a protected place in or around a place of the AI CLI (its home, a place read or
written again) is refused, by text or by the folder itself. Only DevRoster's own CLI folder,
protected by default, may hold the CLI's own places; the same folder protected for another reason
(a start-up folder's link pointing there) may not. The folders hidden in every isolation (launch
keys, browser profiles) are looked at again just before the rules are written."""

import ast
import os
import sys
from pathlib import Path

import pytest

from agent_dev.adapters import gate_sandbox as G
from agent_dev.adapters import sandbox_cli_home as H
from agent_dev.adapters import sandbox_ipc
from agent_dev.adapters import sandbox_overlap as O
from agent_dev.adapters import sandbox_paths as P
from agent_dev.adapters.path_overlap import DATA
from agent_dev.adapters.sandbox_ipc import KEY_PLACES

links = pytest.mark.skipif(os.name == "nt", reason="links")
darwin = pytest.mark.skipif(sys.platform != "darwin", reason="firmlinks are macOS")
posix = pytest.mark.skipif(os.name == "nt", reason="verification isolation is macOS and Linux only")
AROUND, IN = "보호 위치가 AI CLI 홈을 품음", "AI CLI 홈 안에 보호 위치가 있음"
READ_AGAIN = "읽기를 다시 허용할 위치가 보호 위치와 겹침"


@pytest.fixture(autouse=True)
def no_real_guards(monkeypatch):
    """The account's own launch-key and browser folders are never looked at or made here, and the
    account's own home adds no key place (only the fake home's)."""
    monkeypatch.setattr(sandbox_ipc, "guard_places", lambda platform=None: ())
    monkeypatch.setattr(sandbox_ipc, "key_places", lambda home, user_folder="": [os.path.join(str(home), p) for p in KEY_PLACES])


def made(tmp_path, *, inside_home=False, app=True, **extra):
    """(home, management, the AI CLI home, spec_for) over fakes; nothing runs."""
    root = tmp_path.resolve()
    home = root / "h"
    mgmt = home / "mgmt" if inside_home else root / "mgmt"
    claude = mgmt / "cli" / "claude"
    claude.mkdir(parents=True)
    home.mkdir(exist_ok=True)
    own = H.session_folder(claude, root)
    assert H.prepare(claude, own) == ""

    def spec(**more):
        args = {"app_home": claude, "app_own": own} if app else {}
        return G.spec_for({"verification": {"sandbox": "require"}}, bindings={}, locations=None, home=home,
                          management=mgmt, default_home=root / "d", **{"kind": "cli", **args, **extra, **more})  # fmt: skip

    return home, mgmt, claude, spec


def start_up_link(home, target, name="x"):
    folder = home / ".config" / "zsh"
    folder.mkdir(parents=True, exist_ok=True)
    (folder / name).symlink_to(target)


@posix
def test_the_usual_cli_places_run(tmp_path):
    """B3a: only DevRoster's own CLI folder, protected by default, holds the CLI home."""
    _home, mgmt, _claude, spec = made(tmp_path)
    made_spec = spec()
    assert not made_spec.refused, made_spec.refused
    assert str(mgmt / "cli") in made_spec.protected_read


@links
@pytest.mark.parametrize("where", ["start-up", "secret"])
def test_a_link_s_target_holding_the_cli_home_is_refused(tmp_path, where):
    """B1·B2: a start-up folder's or a secret folder's link to a folder holding the CLI home."""
    home, mgmt, _claude, spec = made(tmp_path)
    if where == "start-up":
        start_up_link(home, mgmt)
    else:
        (home / ".ssh").mkdir()
        (home / ".ssh" / "x").symlink_to(mgmt)
    assert spec().refused.endswith(AROUND), spec().refused


@links
def test_the_cli_folder_protected_for_another_reason_too_is_refused(tmp_path):
    """B3b: a start-up link to DevRoster's CLI folder itself: the same place as the default item,
    but protected for another reason (Codex plan review, P2)."""
    home, mgmt, _claude, spec = made(tmp_path)
    start_up_link(home, mgmt / "cli")
    assert spec().refused.endswith(AROUND), spec().refused


def test_a_protected_folder_holding_the_cli_home_is_refused_when_asked_directly(tmp_path):
    """B3c."""
    _home, mgmt, claude, _spec = made(tmp_path)
    found = O.cli_places(mgmt, claude, (), (), (str(mgmt),), beyond_cli=(str(mgmt),))
    assert found[3].endswith(AROUND), found


@links
def test_where_a_protected_place_came_from_is_told_by_its_place_in_the_list(tmp_path):
    """B3d: one real place from the default item and another: kept beyond it; from it only: left out.
    What is protected is the same as before."""
    (tmp_path / "cli").mkdir()
    (tmp_path / "other").symlink_to(tmp_path / "cli")
    cli, other = tmp_path / "cli", tmp_path / "other"
    for paths, own_at, beyond in (([cli, other], 0, (str(cli.resolve()),)), ([cli], 0, ()), ([other, cli], 1, (str(cli.resolve()),))):
        found, left = P.protect_split(paths, [], own_at)
        assert found == P.protect(paths, []) and left == beyond, (paths, own_at)


@links
def test_a_start_up_link_to_the_home_holding_the_cli_home_is_kept_and_refused(tmp_path):
    """B5a: the home is a wide folder, left out of a secret folder's targets; a start-up link to it
    holding the CLI home is kept, as one holding a worktree is (no worktree, no cache here)."""
    home, _mgmt, _claude, spec = made(tmp_path, inside_home=True)
    start_up_link(home, home)
    assert spec().refused.endswith(AROUND), spec().refused


@links
def test_a_start_up_link_to_the_home_holding_a_place_read_again_is_kept_and_refused(tmp_path):
    """B5b."""
    home, _mgmt, _claude, spec = made(tmp_path, app=False)
    (home / "docs").mkdir()
    start_up_link(home, home)
    assert spec(readable=[home / "docs"]).refused.endswith(READ_AGAIN), spec(readable=[home / "docs"]).refused


@darwin
def test_a_plain_place_read_again_by_another_name_of_a_protected_folder_is_refused(tmp_path):
    """B6a·B6c: the CLI folder, or a secret folder, read again by its data volume name: another name
    even resolved, the same folder."""
    _home, mgmt, _claude, _spec = made(tmp_path)
    secret = tmp_path.resolve() / "ssh"
    secret.mkdir()
    cli = str((mgmt / "cli").resolve())
    for place in (DATA + cli, DATA + str(secret)):
        found = O.cli_places(mgmt, None, (), (place,), (cli, str(secret)))
        assert found[3].endswith(READ_AGAIN), (place, found)


def test_a_plain_place_read_again_holding_a_protected_folder_is_refused(tmp_path):
    """B6d: as before."""
    _home, mgmt, _claude, _spec = made(tmp_path)
    (tmp_path / "docs" / "ssh").mkdir(parents=True)
    found = O.cli_places(mgmt, None, (), (tmp_path / "docs",), (str((tmp_path / "docs" / "ssh").resolve()),))
    assert found[3].endswith(READ_AGAIN), found


@posix
def test_the_cache_is_filled_without_the_contents_hidden(tmp_path, monkeypatch):
    """B7c (D4): the hidden contents (the management folder) are kept out of the cache copy too."""
    seen = {}

    def prepare(cache, home, protected=(), **_):
        seen["protected"] = protected
        return "stop", ""

    monkeypatch.setattr(G.sandbox_env, "prepare", prepare)
    spec = G.Spec(mode="require", cache=str(tmp_path / "c" / "p"), cache_root=str(tmp_path / "c"),
                  protected_read=(str(tmp_path / "keys"),), content_read=(str(tmp_path / "mgmt"),), home=(str(tmp_path),))  # fmt: skip
    with pytest.raises(G.SandboxUnavailable):
        G._with_cache(spec, {})
    assert seen["protected"] == (str(tmp_path / "keys"), str(tmp_path / "mgmt"))


@darwin
@pytest.mark.parametrize("where", ["in", "around"])
def test_a_cli_home_named_by_the_data_volume_meets_a_protected_folder_by_the_folder_itself(tmp_path, where):
    """B8a·B8b: the management folder and the CLI home given by the data volume's name, a protected
    folder by the kernel's: the names disagree, the folders do not."""
    _home, mgmt, claude, _spec = made(tmp_path)
    (claude / "keys").mkdir()
    protected = str((claude / "keys").resolve()) if where == "in" else str(mgmt.resolve())
    found = O.cli_places(DATA + str(mgmt.resolve()), DATA + str(claude.resolve()), (), (), (protected,), beyond_cli=(protected,))
    assert found[3].endswith(IN if where == "in" else AROUND), found
    assert P.OTHER_NAME.split(":")[0] not in found[3] and "데이터 볼륨" not in found[3]


@darwin
@links
def test_spec_for_says_the_cli_home_s_reason_before_another_name_s(tmp_path):
    """B8c: the management folder by the data volume's name is refused for that too (D12), but the
    CLI home's reason comes first."""
    home, mgmt, claude, _spec = made(tmp_path)
    start_up_link(home, mgmt.resolve())
    own = H.session_folder(claude, tmp_path.resolve())
    refused = G.spec_for({"verification": {"sandbox": "require"}}, bindings={}, locations=None, home=home,
                         management=DATA + str(mgmt.resolve()), default_home=tmp_path / "d", kind="cli",
                         app_home=DATA + str(claude.resolve()), app_own=own).refused  # fmt: skip
    assert refused.endswith(AROUND), refused


@posix
@pytest.mark.parametrize("where", ["around", "in"])
def test_a_folder_hidden_in_every_isolation_meets_the_cli_home(tmp_path, monkeypatch, where):
    """B10: no exception for those (launch keys, a browser profile)."""
    _home, mgmt, claude, spec = made(tmp_path)
    place = str(mgmt.resolve()) if where == "around" else str(claude.resolve())
    monkeypatch.setattr(sandbox_ipc, "guard_places", lambda platform=None: (place,))
    monkeypatch.setattr(sandbox_ipc, "prepare_guards", lambda places, managed: "")
    assert spec().refused.endswith(AROUND if where == "around" else IN), spec().refused


@posix
def test_a_folder_hidden_and_made_again_just_before_running_is_looked_at_again(tmp_path, monkeypatch):
    """B11·B12: spec_for saw nothing; the folders made again just before the rules meet the CLI home.
    Refused before any rule is written; with no isolation tool under ``prefer``, nothing is refused
    (nothing is isolated: nothing could be covered)."""
    _home, mgmt, _claude, spec = made(tmp_path)
    clean = spec()
    assert not clean.refused, clean.refused
    monkeypatch.setattr(sandbox_ipc, "ensure_guards", lambda given, managed=None: ((str(mgmt.resolve()),), ""))
    monkeypatch.setattr(G, "available", lambda **_: ("sandbox-exec", ""))

    def no_rules(*_args, **_kw):
        raise AssertionError("rules written")

    monkeypatch.setattr(G, "darwin_profile", no_rules)
    monkeypatch.setattr(G, "bwrap_args", no_rules)
    with pytest.raises(G.SandboxUnavailable) as caught:
        G.wrap(["true"], clean, env={}, cwd=tmp_path)
    assert "AI CLI 자리가 실행 키·브라우저 보호 폴더와 겹침" in str(caught.value)
    assert O.cli_guard_problem(clean.app_home, (), (), (str(mgmt.resolve()),))
    assert not O.cli_guard_problem(clean.app_home, (), (), (str(tmp_path / "elsewhere"),))
    plugin, kept = tmp_path / "x" / "plugin", tmp_path / "y" / "observations.json"
    assert O.cli_guard_problem("", (str(plugin),), (), (str(plugin),))  # a place read again, only
    assert O.cli_guard_problem("", (), (str(kept),), (str(kept.parent),))  # a file written again, only
    for field, place in (("readable", tmp_path / "plugin"), ("writable_again", tmp_path / "run" / "observations.json")):
        guard = str(place if field == "readable" else place.parent)
        monkeypatch.setattr(sandbox_ipc, "ensure_guards", lambda given, managed=None, guard=guard: ((guard,), ""))
        with pytest.raises(G.SandboxUnavailable) as caught:
            G.wrap(["true"], G.dataclasses.replace(clean, **{field: (str(place),)}), env={}, cwd=tmp_path)
        assert str(place) in str(caught.value) and "실행 키·브라우저 보호 폴더" in str(caught.value), field
    monkeypatch.setattr(sandbox_ipc, "ensure_guards", lambda given, managed=None: ((str(mgmt.resolve()),), ""))
    monkeypatch.setattr(G, "available", lambda **_: (None, "없음"))
    wrapped = G.wrap(["true"], G.dataclasses.replace(clean, mode="prefer"), env={}, cwd=tmp_path)
    assert wrapped.isolation["state"] == "unavailable"


@posix
def test_a_place_read_again_meets_every_project_s_cache(tmp_path):
    """B13: the cache root is hidden in every isolation and only this project's cache opened again
    (its own rules): another project's cache is not read again (Codex verify 1, P2)."""
    home, mgmt, _claude, spec = made(tmp_path, app=False)
    root = tmp_path.resolve() / "caches"
    (root / "other").mkdir(parents=True)
    place = root / "other"
    environ = {"DEVROSTER_SANDBOX_CACHE": str(root), "HOME": str(home), "PATH": "/usr/bin:/bin"}
    made_spec = spec(readable=[place], environ=environ, cache_anchor=mgmt)
    assert made_spec.cache_root == str(root) and made_spec.refused.endswith(READ_AGAIN), made_spec.refused
    (tmp_path / "elsewhere").mkdir()
    assert not spec(readable=[tmp_path.resolve() / "elsewhere"], environ=environ, cache_anchor=mgmt).refused

@darwin
def test_a_place_read_again_meets_every_project_s_temporary_folder(tmp_path):
    """B14: the same for the root of the projects' temporary folders, hidden whole on macOS (Codex
    verify 2, P2): one list of every folder the rules hide, not one at a time."""
    home, mgmt, _claude, spec = made(tmp_path, app=False)
    roots = tmp_path.resolve() / "caches", tmp_path.resolve() / "drs"
    (roots[1] / "other").mkdir(parents=True)
    environ = {"DEVROSTER_SANDBOX_CACHE": str(roots[0]), "DEVROSTER_SANDBOX_TMP": str(roots[1]), "HOME": str(home), "PATH": "/usr/bin:/bin"}
    made_spec = spec(readable=[roots[1] / "other"], environ=environ, cache_anchor=mgmt)
    assert made_spec.tmp_root == str(roots[1]) and made_spec.refused.endswith(READ_AGAIN), made_spec.refused
    # A scan runs read-only and the rules hide no temporary folder then: its staged copy in the CLI
    # folder, the management folder in the temporary root, is read (Codex verify 3, P2).
    _home, mgmt, _claude, spec = made(roots[1] / "in", app=False)
    staged = mgmt / "cli" / "scan" / "0123456789abcdef"
    staged.mkdir(parents=True)
    environ["DEVROSTER_SANDBOX_TMP"] = str(roots[1])
    scan = spec(readable=[staged], environ=environ, cache_anchor=mgmt, kind="scan")
    assert scan.tmp_root == str(roots[1]) and not scan.refused and scan.readable, scan.refused
    (mgmt / "docs").mkdir()
    assert spec(readable=[mgmt / "docs"], environ=environ, cache_anchor=mgmt).refused.endswith(READ_AGAIN)


@posix
def test_a_place_read_again_holding_a_folder_whose_contents_are_hidden_is_refused(tmp_path):
    """B15: DevRoster's folders keep their contents hidden; a place read again may lie in one (the
    approved skills), never hold one."""
    _home, _mgmt, _claude, spec = made(tmp_path, app=False)
    outer = tmp_path.resolve() / "outer"
    (outer / "db").mkdir(parents=True)
    made_spec = spec(readable=[outer], db_path=outer / "db" / "state.db")
    assert str(outer / "db") in made_spec.content_read and made_spec.refused.endswith(READ_AGAIN), made_spec.refused
    (outer / "db" / "skills").mkdir()
    assert not spec(readable=[outer / "db" / "skills"], db_path=outer / "db" / "state.db").refused



@links
def test_a_place_read_again_that_is_a_link_to_itself_is_refused_not_raised(tmp_path):
    """A link looping to itself where a scan's staged copy should be: refused by the shape check, as
    before, never an error raised on the way (Codex verify 4, P2)."""
    _home, mgmt, _claude, spec = made(tmp_path, app=False)
    staged = mgmt / "cli" / "scan" / "0123456789abcdef"
    staged.parent.mkdir(parents=True)
    staged.symlink_to(staged)
    made_spec = spec(readable=[staged], kind="scan")
    assert made_spec.refused and not made_spec.readable, made_spec.refused

# ---- T-198 D14: what is kept from being written, in a place of the CLI written again ----------
WRITE_AGAIN = "쓰기를 다시 허용할 위치가 보호 위치와 겹침"


def observe_run(mgmt, hexname="a" * 16):
    """cli/pytest-observe/<hex>/{plugin/,observations.json}, as a gate's run makes them."""
    run = mgmt / "cli" / "pytest-observe" / hexname
    (run / "plugin").mkdir(parents=True, exist_ok=True)
    (run / "observations.json").touch()
    for place in (run.parent, run, run / "plugin"):
        place.chmod(0o700)
    (run / "observations.json").chmod(0o600)
    return run


@links
@pytest.mark.parametrize("where", ["autostart", "link-on-way", "folder-left", "editor-link", "editor-folder-link"])
def test_what_is_kept_from_being_written_in_the_cli_home_is_refused(tmp_path, where):
    """E1·E2·E3·H5: a start-up file whose place is in the CLI home (written again there, it would
    run later), a link on a protected path's way there, a folder ``..`` leaves there, a link in an
    editor's folder pointing there (or in a folder linked from there, Codex PR② verify 2)."""
    home, _mgmt, claude, spec = made(tmp_path)
    outside = tmp_path.resolve() / "outside"
    outside.mkdir()
    (claude / "d").mkdir()
    if where == "autostart":
        (claude / "f").touch()
        (home / ".gitconfig").symlink_to(claude / "f")
    elif where == "link-on-way":
        (claude / "lnk").symlink_to(outside)
        (home / ".ssh").symlink_to(claude / "lnk")
    elif where == "folder-left":
        (home / ".ssh").symlink_to(f"{claude.resolve() / 'd'}/../../../../outside")
    else:  # a file of the session, opened again for writing (AO)
        session = Path(H.session_folder(claude, tmp_path.resolve()))
        (session / "f").touch()
        lua = home / ".config" / "nvim" / "lua" if where == "editor-link" else home / "dotfiles" / "lua"
        lua.mkdir(parents=True)
        (lua / "x.lua").symlink_to(session / "f")
        if where == "editor-folder-link":
            (home / ".config" / "nvim").mkdir(parents=True)
            (home / ".config" / "nvim" / "lua").symlink_to(lua)
    assert spec().refused.endswith(IN), spec().refused


@links
def test_what_runs_later_holding_the_cli_home_is_refused(tmp_path):
    """G1 (P2-1): an editor's folder pointing at DevRoster's CLI folder: no exception for what runs
    later, though the management folder itself (kept from being written) may hold the home (G3, B3a)."""
    home, mgmt, _claude, spec = made(tmp_path)
    (home / ".config").mkdir()
    (home / ".config" / "nvim").symlink_to(mgmt / "cli")
    assert spec().refused.endswith(AROUND), spec().refused



@links
def test_a_link_in_an_editor_s_folder_too_wide_to_keep_from_writing_still_meets_the_cli_home(tmp_path):
    """H3 with a CLI home (Codex PR② verify 1, P2): left out of what is kept from being written
    (too wide), still compared with the places written again; with no CLI home it is only said."""
    home, _mgmt, _claude, spec = made(tmp_path, inside_home=True)
    (home / ".config" / "nvim").mkdir(parents=True)
    (home / ".config" / "nvim" / "x").symlink_to(home)
    assert spec().refused.endswith(AROUND), spec().refused
    plain = made(tmp_path / "plain", inside_home=True, app=False)
    (plain[0] / ".config" / "nvim").mkdir(parents=True)
    (plain[0] / ".config" / "nvim" / "x").symlink_to(plain[0])
    assert not plain[3]().refused

@posix
@links
@pytest.mark.parametrize("where", ["holding", "start-up"])
def test_a_file_written_again_meeting_what_is_kept_from_being_written_is_refused(tmp_path, where):
    """G2: an editor's folder holding the gate's run folder; F1 (P3-b): a start-up folder's link to
    the observations file only."""
    home, mgmt, _claude, spec = made(tmp_path, app=False)
    run = observe_run(mgmt)
    if where == "holding":
        (home / ".vim").symlink_to(run)
    else:
        (home / ".config" / "fish").mkdir(parents=True)
        (home / ".config" / "fish" / "x").symlink_to(run / "observations.json")
    made_spec = spec(kind="gate", readable=[run / "plugin"], writable_again=[run / "observations.json"])
    assert made_spec.refused.endswith(WRITE_AGAIN), made_spec.refused
    clean = made(tmp_path / "clean", app=False)
    run = observe_run(clean[1])
    assert not clean[3](kind="gate", readable=[run / "plugin"], writable_again=[run / "observations.json"]).refused


@posix
def test_what_is_kept_from_being_written_in_a_place_read_again_is_kept_so(tmp_path):
    """E5: read again only (its writes kept closed again), the place may hold it."""
    _home, _mgmt, _claude, spec = made(tmp_path, app=False)
    docs = tmp_path.resolve() / "docs"
    (docs / "tools").mkdir(parents=True)
    made_spec = spec(readable=[docs], extra_write=[docs / "tools"])
    assert str(docs / "tools") in made_spec.protected_write and not made_spec.refused, made_spec.refused


@darwin
def test_a_file_written_again_by_another_name_of_what_is_kept_from_being_written_is_refused(tmp_path):
    """E6: compared by the file itself, not its name."""
    _home, mgmt, _claude, _spec = made(tmp_path)
    run = observe_run(mgmt)
    out = run / "observations.json"
    found = O.cli_places(mgmt, None, (), (run / "plugin",), (), kind="gate", written=(out,), guarded=(DATA + str(out.resolve()),))
    assert found[3].endswith(WRITE_AGAIN), found


def _kernel_calls(node, owner):
    for child in ast.iter_child_nodes(node):
        name = owner
        if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            name = f"{owner}.{child.name}" if owner else child.name
        if isinstance(child, ast.Call):
            called = child.func.attr if isinstance(child.func, ast.Attribute) else getattr(child.func, "id", "")
            if called in ("kernel_path", "kernel_spec"):
                yield name, called
        yield from _kernel_calls(child, name)


def test_the_kernel_s_names_are_asked_only_where_they_were(tmp_path):
    """B9: what is opened keeps the names found, in the rules and in every check placing them; the
    kernel's names are asked only here (a new place calling them: the reasons of T-198 §14.2 again)."""
    root = Path(G.__file__).resolve().parents[1]
    found = set()
    for path in sorted(root.rglob("*.py")):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        module = path.relative_to(root).with_suffix("").as_posix().replace("/", ".")
        found |= {(module, owner, called) for owner, called in _kernel_calls(tree, "")}
    assert found == {
        ("adapters.sandbox_paths", "other_names", "kernel_path"),
        ("adapters.sandbox_paths", "other_name", "kernel_path"),
        ("adapters.sandbox_view", "View.__call__", "kernel_path"),
        ("adapters.sandbox_view", "_names", "kernel_path"),
        ("adapters.sandbox_view", "reopened", "kernel_path"),
        ("adapters.sandbox_view", "reopened", "kernel_spec"),
        ("adapters.gate_sandbox", "kernel_spec", "kernel_path"),
    }, found
