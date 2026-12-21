"""The preview capture's programs come only from places isolated code cannot change (T-194 PR①a).

The verdict rules are tested as pure functions (``capture_places.changeable`` with the view, the
folders opened again, the user and what the file system shows all given). Tests that go through the
real path (U4, U8, U15) inject none of those: they use the real policy and file system.
"""

import dataclasses
import json
import os
import re
import shutil
import stat
import subprocess
import sys
import tempfile
from pathlib import Path
from types import SimpleNamespace

import pytest
from conftest import browser_timeout

from agent_dev.adapters import capture_places as CP
from agent_dev.adapters import gate_sandbox as G
from agent_dev.adapters import preview_capture as PC
from agent_dev.adapters import sandbox_cli_home, sandbox_ipc
from agent_dev.adapters import sandbox_view as V
from agent_dev.adapters.capture_places import Seen
from agent_dev.adapters.sandbox_view import CONTENT, ENTRY, FILE, FOLDER, Frame
from agent_dev.domain import exec_policy

UID = 501
NODE = shutil.which("node")
WORKER = Path(PC.__file__).with_name("preview_worker.cjs")
posix_only = pytest.mark.skipif(os.name == "nt", reason="the policy view is read from macOS and Linux policies")


def root_dir(owner=0, writable=False, sticky=False):
    return Seen(True, FOLDER, owner, writable, sticky)


def a_file(owner=0, writable=False):
    return Seen(True, FILE, owner, writable, False)


NO_FRAME = Frame()


def judge(path, entries, view=lambda p, k, o: False, frame=NO_FRAME, below=None):
    entries = {"/": root_dir(), **entries}
    return CP.changeable(path, view=view, reopened=frame, uid=UID, probe=lambda p: entries.get(p, CP.MISSING), below=below)


def under(*roots):
    """A view that stops every change under ``roots``."""
    return lambda p, k, o: any(p == r or p.startswith(r + "/") for r in roots)


# ---- U3: the rule (pure) -------------------------------------------------------------------------


def test_u3a_root_owned_all_the_way_is_allowed():
    entries = {"/usr": root_dir(), "/usr/bin": root_dir(), "/usr/bin/node": a_file()}
    assert judge("/usr/bin/node", entries) == (False, "")


def test_u3b_a_folder_this_user_owns_mode_0555_is_refused_when_the_policy_does_not_stop_it():
    entries = {"/opt": root_dir(), "/opt/pw": root_dir(owner=UID, writable=False), "/opt/pw/x": a_file()}
    assert judge("/opt/pw/x", entries)[0] is True  # an owner changes the mode first (B-1)
    assert judge("/opt/pw/x", entries, view=under("/opt/pw"))[0] is False  # c: the policy stops it


def test_u3b_a_file_this_user_owns_is_refused_even_read_only():
    entries = {"/opt": root_dir(), "/opt/x": a_file(owner=UID, writable=False)}
    assert judge("/opt/x", entries)[0] is True  # the owner may make it writable again (B-1)
    assert judge("/opt/x", entries, view=under("/opt/x"))[0] is False


def test_u3d_a_worktree_inside_a_source_repository_is_always_refused():
    entries = {"/r": root_dir(), "/r/.agent-dev": root_dir(), "/r/.agent-dev/worktrees": root_dir(),
               "/r/.agent-dev/worktrees/w": root_dir(), "/r/.agent-dev/worktrees/w/pw": root_dir()}  # fmt: skip
    path = "/r/.agent-dev/worktrees/w/pw"
    for frame in (Frame(roots=("/r/.agent-dev/worktrees",)), Frame()):  # by its root, or by its shape only
        assert judge(path, entries, view=under("/r"), frame=frame)[0] is True


def test_u3e_a_cache_key_folder_is_refused_and_a_folder_that_is_no_key_is_not():
    entries = {"/c": root_dir(), "/c/0123456789abcdef": root_dir(), "/c/0123456789abcdef/x": a_file(),
               "/c/c-abc123": root_dir(), "/c/c-abc123/x": a_file()}  # fmt: skip
    frame = Frame(keyed=("/c",))
    assert judge("/c/0123456789abcdef/x", entries, view=under("/c"), frame=frame)[0] is True
    assert judge("/c/c-abc123/x", entries, view=under("/c"), frame=frame)[0] is False


def test_u3f_an_entry_on_the_way_this_user_may_change_refuses_the_path():
    entries = {"/a": root_dir(owner=UID, writable=True), "/a/b": root_dir(), "/a/b/node": a_file()}
    changed, why = judge("/a/b/node", entries)
    assert changed and "/a/b" in why


def test_u3g_windows_view_leaves_only_the_folders_opened_again():
    view = V.View("win32")
    entries = {"/w": root_dir(owner=UID, writable=True), "/w/x": a_file(owner=UID, writable=True)}
    assert judge("/w/x", entries, view=view)[0] is False
    assert judge("/w/x", entries, view=view, frame=Frame(roots=("/w",)))[0] is True


def test_u3h_empty_roots_are_dropped():
    spec = G.Spec(writable=("",), cache="", tmp="")
    frame = V.reopened(spec, V.View("linux"), worktree_roots=("",), cli_root="")
    assert frame.roots == () and not frame.holds("/anything")


def test_u3i_the_measured_test_settings_pass():
    home = "/Users/u"
    entries = {"/Applications": root_dir(owner=0, writable=True), "/Applications/Google Chrome.app": root_dir(owner=UID, writable=True),
               "/Applications/Google Chrome.app/Contents": root_dir(owner=UID, writable=True),
               "/Applications/Google Chrome.app/Contents/MacOS": root_dir(owner=UID, writable=True),
               "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome": a_file(owner=UID, writable=True),
               "/Users": root_dir(), home: root_dir(owner=UID, writable=True), f"{home}/.npm": root_dir(owner=UID, writable=True),
               f"{home}/.npm/_npx": root_dir(owner=UID, writable=True), f"{home}/.npm/_npx/n": root_dir(owner=UID, writable=True)}  # fmt: skip
    view = under("/Applications", home)  # W and H
    assert judge("/Applications/Google Chrome.app/Contents/MacOS/Google Chrome", entries, view=view) == (False, "")
    assert judge(f"{home}/.npm/_npx/n", entries, view=view) == (False, "")


def test_u3j_a_sticky_folder_counts_only_ones_own_entries():
    blocked = under("/s/mine")
    root_sticky = {"/s": root_dir(owner=0, writable=True, sticky=True), "/s/mine": root_dir(owner=UID, writable=True)}
    assert judge("/s/mine", root_sticky, view=blocked)[0] is False  # ① the policy stops this user's own entry
    open_dir = {"/s": root_dir(owner=0, writable=True), "/s/x": a_file()}
    assert judge("/s/x", open_dir)[0] is True  # ② 0777 without sticky: anyone's entry
    mine_sticky = {"/s": root_dir(owner=UID, writable=True, sticky=True), "/s/x": a_file(owner=0)}
    assert judge("/s/x", mine_sticky)[0] is True  # ③ the owner of a sticky folder changes every entry
    others = {"/s": root_dir(owner=0, writable=True, sticky=True), "/s/x": root_dir(owner=0)}
    assert judge("/s/x", others)[0] is False  # someone else's entry in someone else's sticky folder


def macos_tree():
    def view(path, kind, op):
        if path == "/private/tmp/drs-501" or path.startswith(("/private/tmp/drs-501/", "/private/tmp/drt-1/")) or path == "/private/tmp/drt-1":
            return True  # DRS
        return op == ENTRY and kind == FOLDER  # (deny file-write* (vnode-type DIRECTORY))

    entries = {"/private": root_dir(), "/private/tmp": root_dir(owner=0, writable=True, sticky=True),
               "/private/tmp/drs-501": root_dir(owner=UID, writable=True), "/private/tmp/drs-501/c-x": root_dir(owner=UID, writable=True),
               "/private/tmp/drt-1": root_dir(owner=UID, writable=True), "/private/tmp/drt-1/c-x": root_dir(owner=UID, writable=True),
               "/private/tmp/f": a_file(owner=UID, writable=True), "/private/tmp/d": root_dir(owner=UID, writable=True),
               "/private/tmp/d/f": a_file(owner=UID, writable=True)}  # fmt: skip
    return entries, view


def test_u3k_the_real_temporary_tree():
    entries, view = macos_tree()
    assert judge("/private/tmp/drs-501/c-x", entries, view=view) == (False, "")
    assert judge("/private/tmp/drt-1/c-x", entries, view=view) == (False, "")
    assert judge("/private/tmp/f", entries, view=view)[0] is True
    assert judge("/private/tmp/d/f", entries, view=view)[0] is True


def test_u3l_an_entry_is_asked_with_its_kind():
    entries, view = macos_tree()
    assert view("/private/tmp/d", FOLDER, ENTRY) and not view("/private/tmp/d", FILE, ENTRY)
    entries["/private/tmp/d/in"] = root_dir(owner=UID, writable=True)
    inner = lambda p, k, o: view(p, k, o) or p == "/private/tmp/d/in" or p.startswith("/private/tmp/d/in/")
    assert judge("/private/tmp/d/in", entries, view=inner)[0] is False


def test_u3m_a_folder_target_holding_a_place_written_again_is_refused():
    entries = {"/m": root_dir(), "/m/node_modules": root_dir()}
    frame = Frame(places=("/m/node_modules/pkg/.cache",))
    assert judge("/m/node_modules", entries, view=under("/m"), frame=frame)[0] is True
    assert judge("/m/node_modules", entries, view=under("/m"))[0] is False


def test_contents_of_a_folder_that_passed_by_rights_are_looked_at():
    entries = {"/usr": root_dir(), "/usr/lib": root_dir(), "/usr/lib/node_modules": root_dir(),
               "/usr/lib/node_modules/pw": root_dir(), "/usr/lib/node_modules/pw/index.js": a_file(owner=UID, writable=True)}  # fmt: skip
    walk = lambda folder: [p for p in entries if p.startswith(folder + "/")]
    changed, why = judge("/usr/lib/node_modules", entries, below=walk)
    assert changed and why.endswith("index.js")  # O-1
    entries["/usr/lib/node_modules/pw/index.js"] = a_file()
    assert judge("/usr/lib/node_modules", entries, below=walk) == (False, "")


@posix_only
def test_a_link_inside_a_walked_folder_is_judged_where_it_leads(tmp_path):
    """J-1: a PATH entry or browser folder that passed holds a link; what it leads to runs too."""
    bin_folder, writable = tmp_path / "bin", tmp_path / "w"
    bin_folder.mkdir()
    writable.mkdir()
    (writable / "node").write_text("", encoding="utf-8")
    (bin_folder / "node").symlink_to(writable / "node")
    (bin_folder / "own").symlink_to(bin_folder / "x")
    (bin_folder / "x").write_text("", encoding="utf-8")
    frame = Frame(roots=(PC._real(writable),), places=(PC._real(writable),))  # as the app builds it: places too
    # The folder passed by rights (nothing writable to this user), and the policy leaves files in it
    # open: so it is walked, and the link's target is judged.
    by_rights = lambda path: dataclasses.replace(CP.probe(path), writable=False)
    files_open = lambda p, k, o: os.path.basename(p) != V.PROBE_NAME
    judged = lambda: CP.changeable(PC._real(bin_folder), view=files_open, reopened=frame, uid=None,
                                   probe=by_rights, below=CP.listed)  # fmt: skip
    changed, why = judged()
    assert changed and "격리가 다시 쓰는 폴더 안" in why
    (bin_folder / "node").unlink()
    assert judged() == (False, "")
    # A PATH entry (listed) is looked into even where the policy stops files in it: its links run.
    (bin_folder / "node2").symlink_to(writable / "node")
    stop_all = lambda p, k, o: True
    walked = lambda always: CP.changeable(PC._real(bin_folder), view=stop_all, reopened=frame, uid=None,
                                          probe=by_rights, below=CP.listed, always=always)  # fmt: skip
    assert walked(True)[0] is True and walked(False) == (False, "")
    assert PC.Places(stop_all, frame, None).refused(PC._real(bin_folder), shallow=True)
    (bin_folder / "node2").unlink()
    # K-1/L-1: a link whose target is gone counts only if that name could be made again. "/" holds a
    # place written again far below, and only root writes it: the folder stays.
    (bin_folder / "old-app").symlink_to("/devroster-gone-k1/bin/old-app")
    assert judged() == (False, "")
    (bin_folder / "made-here").symlink_to(writable / "gone" / "node")  # a place written again
    assert judged()[0] is True


def test_a_gone_name_counts_only_where_it_could_be_made():
    """L-1: the first missing name, by its own name, under the nearest folder that exists."""
    entries = {"/": root_dir(), "/opt": root_dir(), "/u": root_dir(owner=UID), "/u/w": root_dir(owner=UID)}
    probe = lambda p: {"/": root_dir(), **entries}.get(p, CP.MISSING)
    frame = Frame(roots=("/u/w",), places=("/u/w",))
    made = lambda path, view: CP.could_be_made(path, view=view, reopened=frame, uid=UID, probe=probe)
    stop_all, open_all = (lambda p, k, o: True), (lambda p, k, o: False)
    assert made("/gone/x", open_all) == (False, "")  # only root makes names in "/"
    assert made("/opt/gone", open_all) == (False, "")
    assert made("/u/gone/x", stop_all) == (False, "")  # this user's folder, the policy stops new names
    assert made("/u/gone/x", open_all) == (True, "격리 안 코드가 만들 수 있는 이름: /u/gone")
    only_that_name = lambda p, k, o: p != "/u/gone"  # a policy that opens one name only (L-5)
    assert made("/u/gone/x", only_that_name)[0] is True
    assert made("/u/w/gone", stop_all)[0] is True  # under a place written again


def test_a_key_folder_in_another_unicode_form_is_held():
    nfc, nfd = "/c/\uac00", "/c/\u1100\u1161"
    key = "0123456789abcdef"
    assert Frame(keyed=(nfc,)).holds(f"{nfd}/{key}/x") and Frame(keyed=(nfd,)).holds(f"{nfc}/{key}")


def test_a_folder_that_cannot_be_listed_is_refused():
    entries = {"/usr": root_dir(), "/usr/lib": root_dir()}

    def unreadable(folder):
        yield "/usr/lib/a"
        raise PermissionError(folder)

    assert judge("/usr/lib", entries, below=unreadable)[0] is True  # adversarial I-4
    assert CP.listed is not CP.below


def test_listed_gives_only_the_entries_right_inside(tmp_path):
    (tmp_path / "a" / "b").mkdir(parents=True)
    (tmp_path / "f").write_text("", encoding="utf-8")
    assert sorted(CP.listed(str(tmp_path))) == sorted([str(tmp_path / "a"), str(tmp_path / "f")])
    with pytest.raises(OSError):
        list(CP.below(str(tmp_path / "missing")))


def test_names_in_another_unicode_form_are_the_same_place():
    nfc, nfd = "/w/\uac00", "/w/\u1100\u1161"  # the same Korean name, composed and decomposed
    assert Frame(roots=(nfc,)).holds(nfd + "/pw") and Frame(roots=(nfd,)).holds(nfc)
    assert V.folded(nfd) == V.folded(nfc)


def test_a_relative_or_missing_path_is_refused():
    assert judge("pw", {})[0] is True
    assert judge("/nowhere/x", {})[0] is True


# ---- U11: the view of the rendered policies --------------------------------------------------------


def layout(tmp_path):
    home = tmp_path / "home"
    home.mkdir()
    config = tmp_path / "proj" / ".agent-dev"
    locations = SimpleNamespace(environment_file=config / "environment.json", oauth_dir=config / "oauth", config_root=config,
                                worktree_root=config / "runtime" / "worktrees", state_db=config / "state.db")  # fmt: skip
    worktree = config / "runtime/worktrees/T/s"
    worktree.mkdir(parents=True)
    management = tmp_path / "m"
    (management / "cli" / "claude").mkdir(parents=True)
    bindings = {"s": {"worktree": str(worktree), "path": str(tmp_path / "proj"), "common_dir": str(tmp_path / "proj/.git")}}
    base = {"locations": locations, "bindings": bindings, "home": home, "management": management, "default_home": tmp_path / "d"}
    return base, worktree, management


def specs(tmp_path):
    base, _, management = layout(tmp_path)
    resolved = {"verification": {"sandbox": "prefer"}}
    app = str(management / "cli" / "claude")
    own = sandbox_cli_home.session_folder(Path(app), tmp_path)
    assert sandbox_cli_home.prepare(Path(app), own) == ""
    made = {
        "gate": G.spec_for(resolved, kind="gate", **base),
        "preview": G.spec_for(resolved, kind="preview", network=True, **base),
        "cli": G.spec_for(resolved, kind="cli", app_home=app, app_tool="claude", **base),
        "cli-own": G.spec_for(resolved, kind="cli", app_home=app, app_tool="claude", app_own=own, **base),
        "cache_only": G.spec_for(resolved, kind="mcp", cache_only=True, **{**base, "bindings": {}}),
    }
    made["read_only"] = dataclasses.replace(made["gate"], read_only=True)
    return made


@posix_only
@pytest.mark.parametrize("platform", ["darwin", "linux"])
def test_u11_every_rendered_policy_has_only_known_forms(tmp_path, platform):
    for name, spec in specs(tmp_path).items():
        assert not spec.refused, (name, spec.refused)
        view = V.write_view(spec, platform=platform, environ={"PATH": "/usr/bin"}, uid=UID)
        assert view.rules or view.mounts, name


@pytest.mark.skipif(sys.platform != "darwin", reason="the spec is made for this system: macOS has its own temporary root")
def test_u11_macos_values(tmp_path):
    spec = specs(tmp_path)["preview"]
    view = V.write_view(spec, platform="darwin")
    worktree, home = spec.writable[0], spec.home[0]
    assert view(spec.protected_write[0] + "/x", FILE, CONTENT)  # W
    assert not view(worktree + "/x", FILE, CONTENT) and not view(worktree + "/x", FILE, ENTRY)  # T
    assert view(home + "/x", FILE, CONTENT)  # H
    assert not view(spec.cache + "/x", FILE, CONTENT)
    assert view(spec.tmp_root, FOLDER, ENTRY) and view(spec.tmp_root + "/c-x", FOLDER, ENTRY)  # DRS
    assert view(spec.tmp_root + "/c-x/f", FILE, CONTENT) and not view(spec.tmp + "/f", FILE, CONTENT)
    assert view("/private/tmp/zz", FOLDER, ENTRY) and not view("/private/tmp/zz", FILE, ENTRY)  # measured (5.2 R1)
    # The capture's own folders where the app makes them (D10): stopped below, so they pass the self-check.
    profile = home + "/Library/Caches/DevRoster/capture/x"
    socket = sandbox_ipc.tmp_root() + "/c-x"
    assert all(CP.stopped_inside(folder, view) for folder in (profile, socket))


@posix_only
def test_u11_macos_contents_of_a_folder_files_can_be_written_in_are_walked(tmp_path):
    """I-1: macOS denies every folder entry by kind, yet files in an unopened writable place stay
    writable; a folder target there is walked, one where the policy stops files is not."""
    spec = specs(tmp_path)["preview"]
    view = V.write_view(spec, platform="darwin")
    entries = {"/private": root_dir(), "/private/tmp": root_dir(writable=True, sticky=True),
               "/private/tmp/zz": root_dir(), "/private/tmp/zz/pw.js": a_file(owner=UID, writable=True)}  # fmt: skip
    walk = lambda folder: [p for p in entries if p.startswith(folder + "/")]
    assert judge("/private/tmp/zz", entries, view=view, below=walk) == (True, "격리 안 코드가 바꿀 수 있는 항목: /private/tmp/zz/pw.js")
    home = spec.home[0]
    chain = {str(Path(*Path(home).parts[: i + 1])): root_dir() for i in range(1, len(Path(home).parts))}
    target = home + "/pw"
    entries = {**chain, target: root_dir(), target + "/pw.js": a_file(owner=UID, writable=True)}

    def never(folder):
        raise AssertionError(f"walked a folder the policy stops: {folder}")

    assert judge(target, entries, view=view, below=never) == (False, "")


@posix_only
def test_u11_the_linux_capture_folder_is_hidden_from_the_isolation(tmp_path):
    view = V.write_view(specs(tmp_path)["preview"], platform="linux", environ={"PATH": "/usr/bin"}, uid=UID)
    assert CP.stopped_inside("/tmp/drc-x", view) and view("/tmp/drc-x", FOLDER, ENTRY)  # --tmpfs /tmp (D10)


@posix_only
def test_u11_linux_values(tmp_path):
    spec = specs(tmp_path)["preview"]
    view = V.write_view(spec, platform="linux", environ={"PATH": "/usr/bin"}, uid=UID)
    assert view("/tmp/drc-x", FOLDER, ENTRY) and view("/tmp/drc-x/f", FILE, CONTENT)  # --tmpfs /tmp
    assert not view("/opt/nowhere-protected/x", FILE, CONTENT)  # the root is bound writable
    assert view(spec.home[0] + "/x", FILE, CONTENT) and not view(spec.writable[0] + "/x", FILE, CONTENT)
    assert view(spec.writable[0], FOLDER, ENTRY)  # a mount point is not renamed


def test_u11_a_named_allow_wins_whatever_the_order():
    text = '(version 1)\n(allow default)\n(allow file-write-create (subpath "/a"))\n(deny file-write* (subpath "/a"))\n'
    view = V.View("darwin", rules=V._rules(text, {}))
    assert not view("/a/x", FILE, ENTRY) and view("/a/x", FILE, CONTENT)


def test_u11_unvalued_and_unknown_forms():
    text = '(allow default)\n(deny file-write* (require-not (subpath "/a")))\n'
    view = V.View("darwin", rules=V._rules(text, {}))
    assert not view("/b", FILE, CONTENT) and not view("/a", FILE, CONTENT)  # a deny not valued never stops
    for bad in ('(deny file-write-everything (subpath "/a"))', '(deny file-write* (prefix "/a"))', "(deny file-write* (subpath x))"):
        with pytest.raises(V.Unknown):
            V._rules(bad, {})
    with pytest.raises(V.Unknown):
        V._mounts(["--bind", "/a"])
    with pytest.raises(V.Unknown):
        V._mounts(["--overlay", "/a"])


def test_u11_a_policy_that_does_not_run_is_unknown():
    with pytest.raises(V.Unknown):
        V.write_view(G.Spec(refused="x"), platform="darwin")


@posix_only
def test_u11_without_an_anchor_the_temporary_root_is_not_protected(tmp_path):
    base, _, _ = layout(tmp_path)
    spec = G.spec_for({"verification": {"sandbox": "prefer"}}, **{**base, "locations": None, "bindings": {}})
    assert not spec.tmp_root  # no DRS rule: the self check of ①b refuses this (P3-6)


@pytest.mark.skipif(sys.platform != "darwin", reason="the spec is made for this system: macOS has its own temporary root")
def test_u11_the_frame_holds_the_shapes(tmp_path):
    spec = specs(tmp_path)["preview"]
    frame = V.reopened(spec, V.write_view(spec, platform="darwin"), worktree_roots=("/other/worktrees",), cli_root="/m/cli")
    assert frame.holds(spec.writable[0] + "/x") and frame.holds("/other/worktrees/T/x") and frame.holds("/m/cli/codex/x")
    assert frame.holds(spec.cache_root + "/fedcba9876543210/x") and frame.holds(spec.tmp_root + "/fedcba9876543210")
    assert not frame.holds(spec.tmp_root + "/c-x") and not frame.holds("/usr/bin")
    assert frame.holds(spec.writable[0].upper()) or sys.platform != "darwin"  # another case still holds


# ---- U4: links, case and the values handed over ----------------------------------------------------


def test_u4_a_link_is_judged_by_where_it_points(tmp_path):
    inside, safe = tmp_path / "wt" / "pw", tmp_path / "safe"
    inside.mkdir(parents=True)
    safe.mkdir()
    (safe / "link").symlink_to(inside)
    judged = PC.Places(lambda p, k, o: True, Frame(roots=(str((tmp_path / "wt").resolve()),)), UID)  # only the worktree is open
    assert judged.refused(PC._real(safe / "link"))
    (tmp_path / "wt" / "back").symlink_to(safe)
    assert PC._real(tmp_path / "wt" / "back") == PC._real(safe) and not judged.refused(PC._real(safe))


def test_u4_a_setting_that_is_a_link_is_judged_where_it_points(tmp_path, monkeypatch):
    worktree, safe = tmp_path / "wt", tmp_path / "safe"
    (worktree / "pw").mkdir(parents=True)
    safe.mkdir()
    (safe / "pw").symlink_to(worktree / "pw")
    (safe / "chrome").write_text("", encoding="utf-8")
    frame = Frame(roots=(PC._real(worktree),))
    monkeypatch.setattr(PC, "places", lambda context: PC.Places(lambda p, k, o: True, frame, UID))
    monkeypatch.setattr(PC, "node_for", lambda judged, environ: ("/n/node", "/n"))
    with pytest.raises(PC.Refused) as refused:
        PC._checked(None, str(safe / "pw"), str(safe / "chrome"))
    assert refused.value.code == "module_place"
    (safe / "pw").unlink()
    (safe / "pw").mkdir()
    found = PC._checked(None, str(safe / "pw"), str(safe / "chrome"))
    assert found["module"] == PC._real(safe / "pw") and found["node"] == "/n/node"
    (worktree / "chrome").write_text("", encoding="utf-8")
    (safe / "chrome-link").symlink_to(worktree / "chrome")
    with pytest.raises(PC.Refused) as refused:
        PC._checked(None, str(safe / "pw"), str(safe / "chrome-link"))
    assert refused.value.code == "browser_place"


def test_u4_names_are_judged_as_the_folder_lists_them(tmp_path):
    (tmp_path / "Real").mkdir()
    if not (tmp_path / "REAL").exists():
        pytest.skip("this volume tells letter cases apart")
    assert CP.true_case(tmp_path.resolve() / "REAL") == str(tmp_path.resolve() / "Real")


def test_u4_relative_settings_are_refused_before_any_verdict():
    for module, executable, code in (("pw", "/bin/sh", "module_place"), ("/tmp", "chrome", "browser_place")):
        with pytest.raises(PC.Refused) as refused:
            PC._checked(None, module, executable)
        assert refused.value.code == code


PASS = SimpleNamespace(refused=lambda p, inside=False, shallow=False: "")


def test_u2_the_worker_gets_real_paths_and_runs_the_judged_node(monkeypatch):
    seen = {}

    def run(argv, **kwargs):
        seen.update(argv=argv, folder_there=os.path.isdir(kwargs["cwd"]), **kwargs)
        return SimpleNamespace(returncode=0, stdout='{"ok": true}\n')

    monkeypatch.setattr(PC, "_run", run)
    monkeypatch.setenv("NODE_OPTIONS", "--require /x/evil.js")
    monkeypatch.setenv("PLAYWRIGHT_BROWSERS_PATH", "/x")
    config = {"module": "/r/pw", "module_root": "/r", "executable": "/r/chrome", "node": "/n/node", "path": "/n", "judged": PASS}
    assert PC.run_worker(config, {"module": "/link/pw", "executable": "/link/chrome", "url": "u"}) == (0, {"ok": True})
    sent = json.loads(seen["input"])
    assert seen["argv"][0] == "node" and seen["executable"] == "/n/node" and seen["timeout"] == PC.WORKER_TIMEOUT
    assert (sent["module"], sent["module_root"], sent["executable"], sent["url"]) == ("/r/pw", "/r", "/r/chrome", "u")
    env, cwd = seen["env"], seen["cwd"]  # D8/D9: system basics only, in the capture's own folder
    assert seen["folder_there"] and env["TMPDIR"] == cwd and env["PATH"] == "/n" and "PLAYWRIGHT_BROWSERS_PATH" not in env
    assert env.get("NODE_OPTIONS") == PC.TEST_ENV.get("NODE_OPTIONS")  # the test slot preload only, never the app's
    assert not os.path.exists(cwd)  # removed after the run
    if sys.platform == "darwin":
        assert os.path.isdir(os.path.dirname(env["MAC_CHROMIUM_TMPDIR"])) and not os.path.exists(env["MAC_CHROMIUM_TMPDIR"])


RISKY = ("NODE_OPTIONS", "NODE_PATH", "PLAYWRIGHT_DISABLE_FORCED_CHROMIUM_PROXIED_LOOPBACK", "HTTP_PROXY",
         "ANTHROPIC_API_KEY", "DYLD_INSERT_LIBRARIES", "LD_PRELOAD", "DEVROSTER_TEST_SESSION")  # fmt: skip


@pytest.mark.parametrize("platform", ["darwin", "linux"])
def test_u1_u9_the_worker_environment_keeps_system_basics_only(monkeypatch, platform):
    for name in RISKY:
        monkeypatch.setenv(name, "x")
    monkeypatch.setenv("LANG", "ko_KR.UTF-8")
    monkeypatch.setenv("LC_ALL", "ko_KR.UTF-8")
    monkeypatch.setattr(PC, "TEST_ENV", {})
    env = PC.worker_env({"path": "/n:/m"}, PC.Folders("/p/x", "/s/c-x"), platform)
    assert not set(RISKY) & set(env) and env["LANG"] == env["LC_ALL"] == "ko_KR.UTF-8"
    assert "HOME" in env or os.name == "nt"
    assert env["PATH"] == "/n:/m" and env["TMPDIR"] == env["TEMP"] == env["TMP"] == "/p/x"
    assert env.get("MAC_CHROMIUM_TMPDIR") == ("/s/c-x" if platform == "darwin" else None)


@pytest.fixture
def short_folder():
    """A folder with a short path (a socket path has a byte budget; pytest's own folders are long)."""
    folder = tempfile.mkdtemp(prefix="drt-", dir="/tmp")
    yield folder
    shutil.rmtree(folder, ignore_errors=True)


@posix_only
@pytest.mark.parametrize("platform", ["darwin", "linux"])
def test_u12_the_socket_budget(short_folder, monkeypatch, platform):
    budget, base = PC.SOCKET_BUDGET[platform], PC._real(short_folder)
    made = len("/c-xxxxxxxx") if platform == "darwin" else len("/drc-xxxxxxxx")
    for extra, expected in ((0, None), (1, "socket_path_long")):
        parent = os.path.join(base, "x" * (budget - PC.SOCKET_NAME_ROOM - made - len(base) - 1 + extra))
        os.makedirs(parent, mode=0o700, exist_ok=True)
        monkeypatch.setattr(PC, "PROFILE_PARENT", parent)
        monkeypatch.setattr(PC, "SOCKET_PARENT", parent)
        if expected:
            with pytest.raises(PC.Refused) as refused:
                PC.make_folders(PASS, platform)
            assert refused.value.code == expected and not [n for n in os.listdir(parent) if n.startswith(("c-", "drc-"))]
        else:
            assert len(os.fsencode(PC.make_folders(PASS, platform).socket)) + PC.SOCKET_NAME_ROOM == budget
        shutil.rmtree(parent)


@posix_only
def test_u13_the_folders_pass_the_same_verdict_or_are_refused(short_folder, monkeypatch):
    monkeypatch.setattr(PC, "PROFILE_PARENT", short_folder)
    asked = []

    def refuse(path, inside=False, shallow=False):
        asked.append(path)
        return "격리 안 코드가 쓸 수 있음"

    with pytest.raises(PC.Refused) as refused:
        PC.make_folders(SimpleNamespace(refused=refuse), "linux")
    assert refused.value.code == "temp_place" and asked and os.listdir(short_folder) == []  # judged, then removed
    folders = PC.make_folders(PASS, "linux")
    assert folders.profile == folders.socket and os.path.basename(folders.profile).startswith("drc-")
    assert stat.S_IMODE(os.stat(folders.profile).st_mode) == 0o700
    monkeypatch.setattr(PC, "SOCKET_PARENT", short_folder)
    folders = PC.make_folders(PASS, "darwin")
    assert os.path.basename(folders.socket).startswith("c-") and folders.profile != folders.socket
    open_root = os.path.join(short_folder, "open")
    os.mkdir(open_root)
    os.chmod(open_root, 0o755)
    monkeypatch.setattr(PC, "SOCKET_PARENT", open_root)
    with pytest.raises(PC.Refused) as refused:
        PC.make_folders(PASS, "darwin")  # C-5: a socket root others may list is not used
    assert refused.value.code == "temp_place" and os.listdir(open_root) == []


@posix_only
def test_u13_the_socket_root_must_be_this_users_own(tmp_path):
    open_root = tmp_path / "open"
    open_root.mkdir(mode=0o755)
    open_root.chmod(0o755)
    assert sandbox_ipc.prepare_root(str(open_root)) != ""
    link = tmp_path / "link"
    link.symlink_to(tmp_path / "made")
    (tmp_path / "made").mkdir(mode=0o700)
    assert sandbox_ipc.prepare_root(str(link)) != ""
    assert sandbox_ipc.prepare_root(str(tmp_path / "new")) == "" and stat.S_IMODE(os.stat(tmp_path / "new").st_mode) == 0o700


@posix_only
def test_u13_a_socket_root_not_this_users_own_is_never_swept(short_folder, monkeypatch):
    shared = os.path.join(short_folder, "shared")
    os.makedirs(os.path.join(shared, "c-old"))
    os.chmod(shared, 0o755)
    old = os.stat(shared).st_mtime - PC.STALE_SECONDS - 5
    os.utime(os.path.join(shared, "c-old"), (old, old))
    monkeypatch.setattr(PC, "PROFILE_PARENT", short_folder)
    monkeypatch.setattr(PC, "SOCKET_PARENT", shared)
    PC.sweep("darwin", now=old + PC.STALE_SECONDS + 10)
    assert os.path.isdir(os.path.join(shared, "c-old"))  # K-2: swept only after the root passed prepare_root


@posix_only
def test_u13_old_capture_folders_of_this_user_are_swept(tmp_path, monkeypatch):
    monkeypatch.setattr(PC, "PROFILE_PARENT", str(tmp_path))
    old, fresh, other = tmp_path / "drc-old", tmp_path / "drc-new", tmp_path / "keep-old"
    for folder in (old, fresh, other):
        folder.mkdir()
    now = os.stat(fresh).st_mtime
    for folder in (old, other):
        os.utime(folder, (now - PC.STALE_SECONDS - 5, now - PC.STALE_SECONDS - 5))
    PC.sweep("linux", now=now)
    assert not old.exists() and fresh.exists() and other.exists()


def test_u7_every_code_has_korean_text():
    codes = ("node_missing", "node_place", "node_shim", "node_failed", "node_old", "module_place", "browser_place",
             "place_unknown", "temp_place", "socket_path_long", "sandbox_failed", "launch_failed", "left_origin", "worker",
             "no_port", "proxy_unused", "udp_check_unavailable", "webrtc_unguarded")  # fmt: skip
    assert set(codes) <= set(PC.TEXT) and all(re.search("[가-힣]", PC.TEXT[code]) for code in codes)


def test_u2_a_failed_worker_is_told_in_korean_and_logged_only(caplog):
    assert PC.worker_failure(0, {"final_url": "u"}, True) == ""
    assert PC.worker_failure(1, {"error": "net::ERR_X at /Users/u/secret", "code": "launch_failed"}, False) == PC.TEXT["launch_failed"]
    assert PC.worker_failure(1, {"error": "raw text"}, False) == PC.TEXT["worker"]
    assert PC.worker_failure(0, {}, False) == PC.TEXT["worker"]  # no screenshot
    assert PC.worker_failure(2, {"code": "left_origin"}, False) == PC.TEXT["left_origin"]
    assert all("raw text" not in text and "ERR_X" not in text for text in PC.TEXT.values())


# ---- U5: finding Node --------------------------------------------------------------------------------


@posix_only
def test_u5_node_is_found_on_absolute_entries_only(tmp_path, monkeypatch):
    first, second = tmp_path / "a", tmp_path / "b"
    first.mkdir()
    second.mkdir()
    (first / "node").write_text("", encoding="utf-8")  # not executable: skipped
    (second / "node").write_text("", encoding="utf-8")
    (second / "node").chmod(0o755)
    assert PC.find_node(f"{first}:{second}", windows=False, sep=":") == str(second / "node")
    monkeypatch.chdir(second)
    assert PC.find_node(".:b", windows=False, sep=":") == ""  # never a relative entry or the current folder
    (first / "node.cmd").write_text("", encoding="utf-8")
    (second / "node.exe").write_text("", encoding="utf-8")
    assert PC.find_node(f"{first};{second}", windows=True, sep=";") == str(second / "node.exe")


def test_u5_the_path_kept_has_real_judged_entries_only(tmp_path):
    good, bad, link = tmp_path / "good", tmp_path / "bad", tmp_path / "link"
    good.mkdir()
    bad.mkdir()
    link.symlink_to(good)
    judged = SimpleNamespace(refused=lambda p, inside=False, shallow=False: "x" if p == PC._real(bad) else "")
    kept = PC.kept_path(os.pathsep.join([str(link), "rel", str(bad), str(tmp_path / "missing"), str(good)]), judged)
    assert kept.split(os.pathsep) == [PC._real(good)]


# ---- U10: asking Node where it is -------------------------------------------------------------------


class FakeNodes:
    """``_run`` answering for made-up Node paths: {path: (answer path, version)}."""

    def __init__(self, answers):
        self.answers, self.calls = answers, []

    def __call__(self, argv, **kwargs):
        self.calls.append(kwargs)
        where, version = self.answers[kwargs["executable"]]
        return SimpleNamespace(returncode=0 if where else 1, stdout=f"{where}\n{version}\n" if where else "")


@pytest.fixture
def nodes(tmp_path, monkeypatch):
    folder = tmp_path / "bin"
    folder.mkdir()
    made = {}
    for name in ("node", "real-node", "node-20", "other"):
        (folder / name).write_text("", encoding="utf-8")
        (folder / name).chmod(0o755)
        made[name] = PC._real(folder / name)
    monkeypatch.setattr(PC, "_asked", {})
    return folder, made


def ask(folder, answers, monkeypatch, refused=lambda p, inside=False, shallow=False: ""):
    fake = FakeNodes(answers)
    monkeypatch.setattr(PC, "_run", fake)
    judged = SimpleNamespace(refused=refused)
    return fake, (lambda: PC.node_for(judged, {"PATH": str(folder), "NODE_OPTIONS": "--require x"}))


@posix_only
def test_u10_a_shim_is_replaced_by_the_node_it_runs(nodes, monkeypatch):
    folder, made = nodes
    fake, call = ask(folder, {made["node"]: (made["real-node"], "22.15.0"), made["real-node"]: (made["real-node"], "22.15.0")}, monkeypatch)
    node, path_value = call()
    assert node == made["real-node"] and path_value == PC._real(folder)
    assert all(c["cwd"] == "/" and "NODE_OPTIONS" not in c["env"] and c["env"]["PATH"] == path_value for c in fake.calls)
    fake.calls.clear()
    assert call()[0] == made["real-node"] and not fake.calls  # asked once per node and mtime
    blocked = lambda p, inside=False, shallow=False: "x" if p == made["real-node"] else ""
    _, again = ask(folder, {}, monkeypatch, refused=blocked)
    with pytest.raises(PC.Refused) as refused:
        again()  # the remembered answer is judged again
    assert refused.value.code == "node_place"


@posix_only
@pytest.mark.parametrize(("answers", "code"), [
    ({"node": ("real-node", "22.15.0"), "real-node": ("other", "22.15.0")}, "node_shim"),
    ({"node": ("node", "22.14.1")}, "node_old"),
    ({"node": ("node", "21.9.0")}, "node_old"),
    ({"node": ("", "")}, "node_failed"),
])  # fmt: skip
def test_u10_refusals(nodes, monkeypatch, answers, code):
    folder, made = nodes
    _, call = ask(folder, {made[k]: (made[v[0]] if v[0] else "", v[1]) for k, v in answers.items()}, monkeypatch)
    with pytest.raises(PC.Refused) as refused:
        call()
    assert refused.value.code == code


@posix_only
def test_u10_the_node_a_shim_names_is_judged(nodes, monkeypatch):
    folder, made = nodes
    blocked = lambda p, inside=False, shallow=False: "x" if p == made["real-node"] else ""
    _, call = ask(folder, {made["node"]: (made["real-node"], "24.0.0")}, monkeypatch, refused=blocked)
    with pytest.raises(PC.Refused) as refused:
        call()
    assert refused.value.code == "node_place"


@posix_only
@pytest.mark.parametrize("version", ["22.15.0", "23.5.0", "24.1.0"])
def test_u10_a_real_file_under_another_name_passes(nodes, monkeypatch, version):
    folder, made = nodes
    (folder / "node").unlink()
    (folder / "node").symlink_to(folder / "node-20")
    _, call = ask(folder, {made["node-20"]: (made["node-20"], version)}, monkeypatch)
    assert call()[0] == made["node-20"]


def test_a_script_node_is_judged_with_its_interpreter(tmp_path):
    script = tmp_path / "node"
    script.write_text("#!/opt/x/bin/python3 -I\n", encoding="utf-8")
    assert PC._interpreter(str(script)) == (PC._real("/opt/x/bin/python3"),)
    script.write_text("#!/usr/bin/env node\n", encoding="utf-8")
    assert PC._interpreter(str(script)) == (PC._real("/usr/bin/env"),)
    script.write_text("#!/usr/bin/env -S /opt/y/node --flag\n", encoding="utf-8")
    assert PC._interpreter(str(script)) == (PC._real("/usr/bin/env"), PC._real("/opt/y/node"))
    script.write_bytes(b"\x7fELF")
    assert PC._interpreter(str(script)) == ()


def test_a_get_shows_the_last_capture_verdict_and_never_judges(tmp_path, monkeypatch):
    """I-3: the review screen's GET reads the settings and the last refusal only."""
    context = SimpleNamespace(config_root=tmp_path)
    monkeypatch.setattr(PC, "_verdicts", {})
    (tmp_path / "pw").mkdir()
    (tmp_path / "chrome").write_text("", encoding="utf-8")
    monkeypatch.setenv("DEVROSTER_PLAYWRIGHT_MODULE", str(tmp_path / "pw"))
    monkeypatch.setenv("DEVROSTER_BROWSER_EXECUTABLE", str(tmp_path / "gone"))
    assert PC.browser_state(context) == {"browser_available": False}  # a setting whose file is not there
    monkeypatch.setenv("DEVROSTER_BROWSER_EXECUTABLE", str(tmp_path / "chrome"))

    def refuse(*args):
        raise PC.Refused("module_place", "x")

    monkeypatch.setattr(PC, "_checked", lambda *a: pytest.fail("a GET judged"))
    assert PC.browser_state(context) == {"browser_available": True}
    monkeypatch.setattr(PC, "_checked", refuse)
    assert PC.browser_config(context)["code"] == "module_place"
    monkeypatch.setattr(PC, "_checked", lambda *a: pytest.fail("a GET judged"))
    assert PC.browser_state(context) == {"browser_available": False, "browser_reason": PC.TEXT["module_place"]}
    monkeypatch.setattr(PC, "_checked", lambda *a: {"module": "/m/pw"})
    assert PC.browser_config(context)["available"] is True
    monkeypatch.setattr(PC, "_checked", lambda *a: pytest.fail("a GET judged"))
    assert PC.browser_state(context) == {"browser_available": True}
    monkeypatch.delenv("DEVROSTER_BROWSER_EXECUTABLE")
    assert PC.browser_state(context) == {"browser_available": False}


def test_the_capture_environment_keeps_system_basics_only():
    env = exec_policy.environment("capture", {"PATH": "/usr/bin", "HOME": "/h", "LANG": "C", "LC_ALL": "C", "NODE_OPTIONS": "x",
                                              "NODE_PATH": "x", "HTTP_PROXY": "x", "ANTHROPIC_API_KEY": "x", "DYLD_INSERT_LIBRARIES": "x"})  # fmt: skip
    assert set(env) == {"PATH", "HOME", "LANG", "LC_ALL"}


# ---- U8: the worker loads only from inside the module root (Node) ---------------------------------


FAKE = """
const fs = require('node:fs');
module.exports = {chromium: {launch: async options => {
  fs.writeFileSync(process.env.MARK || %(mark)s, JSON.stringify(options));
  %(extra)s
  throw new Error('fake stops here');
}}};
"""


def fake_module(root, mark, extra=""):
    pw = root / "node_modules" / "playwright"
    pw.mkdir(parents=True)
    (pw / "index.js").write_text(FAKE % {"mark": json.dumps(str(mark)), "extra": extra}, encoding="utf-8")
    return pw


def run_worker(root, module):
    request = {"module": str(module), "module_root": str(root / "node_modules"), "executable": "/x", "origin": "http://127.0.0.1:1",
               "url": "http://127.0.0.1:1/", "allowed_origins": [], "viewport": {"width": 400, "height": 400},
               "screenshot": str(root / "s.png"), "timeout_ms": 1000, "max_elements": 1, "relay": PC.relay_ports(0)}  # fmt: skip
    result = subprocess.run(["node", str(WORKER)], executable=NODE, input=json.dumps(request), capture_output=True, text=True,
                            encoding="utf-8", env={"PATH": os.path.dirname(NODE or "/")}, timeout=browser_timeout(30), check=False)  # fmt: skip
    return json.loads(result.stdout.strip().splitlines()[-1])


needs_node = pytest.mark.skipif(not NODE, reason="node is not installed")


@needs_node
def test_u8_a_module_inside_the_root_loads(tmp_path):
    mark = tmp_path / "mark"
    out = run_worker(tmp_path, fake_module(tmp_path, mark))
    assert out["code"] == "launch_failed" and "fake stops here" in out["error"]
    assert json.loads(mark.read_text(encoding="utf-8"))["chromiumSandbox"] is True  # D13


@needs_node
def test_u8_a_sandbox_that_cannot_start_is_told_apart(tmp_path):
    mark = tmp_path / "mark"
    module = fake_module(tmp_path, mark, extra="throw new Error('browserType.launch: No usable sandbox! see the docs');")
    assert run_worker(tmp_path, module)["code"] == "sandbox_failed"


@needs_node
def test_u8_a_sandbox_text_after_the_page_opened_is_not_the_cause(tmp_path):
    """K-4: the markers are read only until the first page opens."""
    pw = tmp_path / "node_modules" / "playwright"
    pw.mkdir(parents=True)
    (pw / "index.js").write_text("""
module.exports = {chromium: {launch: async () => ({
  close: async () => {},
  newContext: async () => ({
    route: async () => {}, on: () => {},
    newPage: async () => ({on: () => {}, goto: async () => {
      process.stderr.write('sandbox initialization failed: later', () => {});
      throw new Error('net::ERR_CONNECTION_REFUSED');
    }}),
  }),
})}};
""", encoding="utf-8")
    out = run_worker(tmp_path, pw)
    assert out["code"] == "proxy_unused"  # the first page is the relay check (T-194 D4), not the sandbox


@needs_node
def test_u8_a_sandbox_named_only_by_the_browser_log_is_told_apart(tmp_path):
    """R2: on macOS the launch passes, the first page crashes, and only the browser's stderr names
    the sandbox (Playwright's pw:browser debug log)."""
    mark = tmp_path / "mark"
    extra = ("if (process.env.DEBUG !== 'pw:browser') throw new Error('no debug');"
             "process.stderr.write('[pid=1][err] sandbox initialization failed: Operation not permitted\\n');"
             "throw new Error('browser.newPage: Target crashed');")  # fmt: skip
    assert run_worker(tmp_path, fake_module(tmp_path, mark, extra=extra))["code"] == "sandbox_failed"


@needs_node
def test_u8_a_package_linked_outside_the_root_is_refused(tmp_path):
    mark, elsewhere = tmp_path / "mark", tmp_path / "elsewhere" / "pw"
    module = fake_module(tmp_path / "elsewhere", mark).rename(elsewhere)
    (tmp_path / "node_modules").mkdir()
    (tmp_path / "node_modules" / "playwright").symlink_to(module)
    assert run_worker(tmp_path, tmp_path / "node_modules" / "playwright")["code"] == "module_place"
    assert not mark.exists()


@needs_node
@pytest.mark.parametrize("load", ["require(%s)", "await import(require('node:url').pathToFileURL(%s).href)"])
def test_u8_a_later_load_from_outside_the_root_is_refused(tmp_path, load):
    mark, outside = tmp_path / "mark", tmp_path / "outside.js"
    outside.write_text("module.exports = 1;\n", encoding="utf-8")
    module = fake_module(tmp_path, mark, extra=load % json.dumps(str(outside)) + ";")
    assert run_worker(tmp_path, module)["code"] == "module_place"
    inside = tmp_path / "node_modules" / "inside.js"
    inside.write_text("module.exports = 1;\n", encoding="utf-8")
    (module / "index.js").write_text(FAKE % {"mark": json.dumps(str(mark)), "extra": load % json.dumps(str(inside)) + ";"}, encoding="utf-8")
    out = run_worker(tmp_path, module)
    assert out["code"] == "launch_failed" and "fake stops here" in out["error"]


# ---- U6 and U15: through the real verdict -------------------------------------------------------------


@posix_only
@pytest.mark.skipif(
    not os.environ.get("AGENT_DEV_TEST_PLAYWRIGHT_MODULE") or not os.environ.get("AGENT_DEV_TEST_BROWSER_EXECUTABLE"),
    reason="Opt in with an installed Playwright module and browser; no auto install.",
)
def test_u15_the_test_settings_pass_the_real_verdict():
    module, executable = PC._real(os.environ["AGENT_DEV_TEST_PLAYWRIGHT_MODULE"]), PC._real(os.environ["AGENT_DEV_TEST_BROWSER_EXECUTABLE"])
    spec = G.spec_for({"verification": {"sandbox": "prefer"}}, bindings={}, kind="preview", network=True)
    uid = os.getuid()
    view = V.write_view(spec, platform=sys.platform, environ={"PATH": "/usr/bin"}, uid=uid)
    judged = PC.Places(view, V.reopened(spec, view), uid)
    for path, inside in ((CP.module_root(module), True), (module, False), (PC.install_folder(executable), True), (executable, False)):
        assert not judged.refused(path, inside=inside), path
