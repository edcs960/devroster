"""T-198 D12: a macOS sandbox rule written with another name of the same folder
(/System/Volumes/Data/private/... for /private/...) matches nothing (measured), so the place it
protects would be read and written. A protected path the kernel names otherwise runs nothing; the
rules themselves are as before. Real isolation: test_kernel_path_sandbox_os.py."""

import os
import sys
import unicodedata
from types import SimpleNamespace

import pytest

from agent_dev.adapters import gate_sandbox as G
from agent_dev.adapters import sandbox_paths as P
from agent_dev.adapters import sandbox_view as V
from agent_dev.adapters.path_overlap import DATA, kernel_path

darwin = pytest.mark.skipif(sys.platform != "darwin", reason="firmlinks and F_GETPATH are macOS")


def data(path) -> str:
    """The data volume's name of a path under a firmlinked folder (/private, /Users, ...)."""
    return DATA + str(path)


def recorder(log):
    def opener(path, flags):
        log.append(path)
        return os.open(path, flags)

    return opener


@pytest.mark.skipif(sys.platform == "darwin", reason="the other systems")
def test_other_systems_keep_the_path_as_given(tmp_path):
    given = data(tmp_path.resolve() / "keys")
    assert kernel_path(given) == given
    spec = G.Spec(protected_read=(given,))
    assert G.kernel_spec(spec) is spec
    assert P.other_name([given, DATA, DATA + "/usr/local"]) == ""  # a folder of that name there is a folder (Codex, P2)


def test_relative_and_empty_paths_are_left_alone():
    assert kernel_path("rel/x") == "rel/x" and kernel_path("") == ""


@darwin
def test_a_data_volume_name_becomes_the_kernel_s_name(tmp_path):
    real = tmp_path.resolve() / "a" / "keys"
    real.mkdir(parents=True)
    assert str(real).startswith("/private/")
    assert kernel_path(data(real)) == str(real)
    assert kernel_path(data(real / "missing" / "deeper")) == str(real / "missing" / "deeper")  # up to what exists
    assert kernel_path(str(real)) == str(real)  # the kernel's name already: unchanged


@darwin
def test_a_firmlinked_folder_itself_is_named_as_the_kernel_names_it():
    assert kernel_path(DATA + "/Users") == "/Users"
    assert kernel_path(DATA + "/private") == "/private"
    assert kernel_path(DATA) == DATA


@darwin
def test_the_last_name_is_never_opened(tmp_path):
    """A protected folder itself (a keychain, a browser profile) is not opened on every run: no
    privacy prompt; a file or FIFO at the end is not opened either."""
    base = tmp_path.resolve()
    locked = base / "locked"
    locked.mkdir()
    fifo = base / "pipe"
    os.mkfifo(fifo)
    (base / "file").write_text("x", encoding="utf-8")
    locked.chmod(0)
    try:
        for last in (locked, fifo, base / "file"):
            log = []
            assert kernel_path(data(last), opener=recorder(log)) == str(last)
            assert data(last) not in log and str(last) not in log, log
            assert log == [data(base)], log  # only its folder, once
    finally:
        locked.chmod(0o700)


@darwin
def test_a_link_at_the_end_stays_where_it_lies(tmp_path):
    base = tmp_path.resolve()
    (base / "target").mkdir()
    (base / "link").symlink_to(base / "target")
    assert kernel_path(data(base / "link")) == str(base / "link")


@darwin
def test_a_folder_that_does_not_open_is_passed_for_the_one_above(tmp_path):
    base = tmp_path.resolve()
    (base / "shut" / "in").mkdir(parents=True)
    log = []

    flags_seen = set()

    def opener(path, flags):
        log.append(path)
        flags_seen.add(flags)
        if path.endswith("/in"):
            raise PermissionError(13, "denied")
        return os.open(path, flags)

    assert kernel_path(data(base / "shut" / "in" / "x"), opener=opener) == str(base / "shut" / "in" / "x")
    assert log == [data(base / "shut" / "in"), data(base / "shut")], log
    # read only, a folder, never through a link at its end, never waiting (a FIFO swapped in)
    assert flags_seen == {os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_NONBLOCK}, flags_seen
    assert kernel_path("/x") == "/x" and kernel_path("/") == "/"


@darwin
def test_one_rendering_asks_each_folder_once(tmp_path):
    base = tmp_path.resolve()
    log, known = [], {}
    for name in ("a", "b", "c"):
        kernel_path(data(base / name), opener=recorder(log), known=known)
    assert log == [data(base)], log


@darwin
def test_the_capture_frame_holds_another_task_s_places_by_either_name(tmp_path):
    """The preview capture refuses a tool inside another task's cache or temporary folder. The rules
    are written with the kernel's names; the roots, given in the data volume's name or the kernel's,
    are held in both, and so is the tool's path (Codex verification 1, P2)."""
    base = tmp_path.resolve()
    cache_root, tmp_root, work = base / "cache", base / "tmp", base / "work"
    for folder in (cache_root / "0123456789abcdef", tmp_root / "fedcba9876543210", work):
        folder.mkdir(parents=True)
    key, tkey = "fedcba9876543210", "0123456789abcdef"
    for given in (str, data):
        spec = G.Spec(mode="require", writable=(given(work),), cache=given(cache_root / "0123456789abcdef"),
                      cache_root=given(cache_root), tmp=given(tmp_root / "fedcba9876543210"), tmp_root=given(tmp_root))
        frame = V.reopened(spec, V.write_view(spec, platform="darwin"))
        for name in (str, data):
            assert frame.holds(name(cache_root / key / "bin" / "tool")), (given, name)
            assert frame.holds(name(tmp_root / tkey / "tool")), (given, name)
            assert frame.holds(name(work / "x")), (given, name)
            assert frame.holds_below(name(base)), (given, name)
        assert not frame.holds("/usr/bin/true")


def made(tmp_path, home_name="home"):
    """spec_for over a fake home, management folder and project (nothing runs)."""
    root = tmp_path.resolve()
    home, mgmt, source = root / home_name, root / "mgmt", root / "src"
    config = source / ".agent-dev"
    work = config / "runtime" / "worktrees" / "T" / "src"
    for folder in (home / ".ssh", mgmt / "cli", source / ".git", work, root / "defhome", root / "dbdir"):
        folder.mkdir(parents=True, exist_ok=True)
    locations = SimpleNamespace(environment_file=config / "environment.json", oauth_dir=config / "oauth",
                                config_root=config, worktree_root=config / "runtime" / "worktrees",
                                state_db=root / "dbdir" / "x.db")  # fmt: skip
    bindings = {"src": {"worktree": str(work), "path": str(source), "common_dir": str(source / ".git")}}
    return home, lambda: G.spec_for({"verification": {"sandbox": "require"}}, bindings=bindings, locations=locations,
                                    db_path=root / "dbdir" / "x.db", home=home, management=mgmt,
                                    default_home=root / "defhome", timeout=2)  # fmt: skip


@darwin
def test_a_protected_path_the_kernel_names_otherwise_runs_nothing(tmp_path):
    """~/.ssh links to its folder by the data volume's name: the spec says why nothing runs (a rule
    by that name would not hold, and a rule renamed would fall where nothing was placed; Codex,
    four rounds of the copies)."""
    home, spec_for = made(tmp_path)
    assert not spec_for().refused  # the usual home: nothing named otherwise
    keys = tmp_path.resolve() / "keys"
    keys.mkdir()
    (home / ".ssh").rmdir()
    (home / ".ssh").symlink_to(data(keys))
    spec = spec_for()
    assert data(keys) in spec.protected_read, spec.protected_read  # the name found is kept
    assert spec.refused == P.OTHER_NAME.format(path=data(keys), kernel=str(keys)), spec.refused
    with pytest.raises(G.SandboxUnavailable):
        G.require_available(spec)


@darwin
def test_a_secret_folder_link_to_a_top_folder_by_the_data_volume_s_name_runs_nothing(tmp_path):
    """/System/Volumes/Data/Applications is /Applications: never denied by that name (it would stop
    every tool), never kept by the name found (it would not hold): nothing runs, saying which."""
    home, spec_for = made(tmp_path)
    (home / ".ssh" / "apps").symlink_to(DATA + "/Applications")
    assert "/Applications" in spec_for().refused
    (home / ".ssh" / "apps").unlink()
    (home / ".ssh" / "apps2").symlink_to("/Applications")
    spec = spec_for()
    assert not spec.refused, spec.refused
    assert any("~/.ssh/apps2" in note for note in spec.notes), spec.notes


@darwin
def test_another_case_or_unicode_form_is_not_another_name(tmp_path):
    """The volume ignores both: a link by another case was denied before D12 (measured, the OS
    test), and a Korean folder name typed in one Unicode form is the folder stored in the other."""
    base = tmp_path.resolve()
    stored = base / unicodedata.normalize("NFC", "비밀") / "keys"
    stored.mkdir(parents=True)
    for given in (str(stored).replace("비밀", unicodedata.normalize("NFD", "비밀")), str(stored).upper()):
        assert not P.other_name([given]), given
    assert P.other_name(["", str(stored)]) == ""
    assert P.other_name([data(stored)]) == P.OTHER_NAME.format(path=data(stored), kernel=str(stored))


@darwin
def test_the_capture_view_answers_alike_for_either_name(tmp_path):
    """A tool path asked in the data volume's name gets the answer its kernel name gets (the kernel
    matches the rules against its own name; Codex verification 2, P2). A protected path named
    otherwise never reaches a rule (it runs nothing)."""
    base = tmp_path.resolve()
    kept, work = base / "kept", base / "work"
    for folder in (kept, work):
        folder.mkdir()
    spec = G.Spec(mode="require", writable=(str(work),), protected_write=(str(kept),), home=(str(base),))
    view = V.write_view(spec, platform="darwin")
    for path in (kept / "tool", work / "tool", base / "other"):
        assert view(data(path), V.FILE, V.CONTENT) == view(str(path), V.FILE, V.CONTENT), path
    assert view(data(kept / "tool"), V.FILE, V.CONTENT) and not view(data(work / "tool"), V.FILE, V.CONTENT)


@darwin
def test_a_place_opened_by_another_name_under_a_protected_folder_stays_shut(tmp_path):
    """Codex verification 4 and 5: a temporary folder, a CLI session folder or a project cache named
    with the data volume's name under a protected folder named with the kernel's. The names found
    disagree, so nothing reopens them: they stay shut as before D12."""
    base = tmp_path.resolve()
    prot = base / "prot"
    for folder in ("tmp", "cli/claude/sessions/s", "cache/p"):
        (prot / folder).mkdir(parents=True)
    spec = G.Spec(mode="require", protected_write=(str(prot),), reopen=(data(prot / "tmp"),),
                  app_home=data(prot / "cli" / "claude"), app_own=data(prot / "cli" / "claude" / "sessions" / "s"),
                  cache=data(prot / "cache" / "p"), cache_root=data(prot / "cache"), writable=(str(base / "work"),))  # fmt: skip
    # T-198 PR③a: rules opening again what a protected folder holds are refused before they are written,
    # by either name (the folder itself is compared): nothing reopens them, nothing runs.
    with pytest.raises(V.Unknown):
        V.write_view(spec, platform="darwin")
    named = G.Spec(mode="require", protected_write=(str(prot),), reopen=(str(prot / "tmp"),), writable=(str(base / "work"),))
    with pytest.raises(V.Unknown):
        V.write_view(named, platform="darwin")  # the same names
    with pytest.raises(G.SandboxRefused, match="다시 여는 임시 폴더를 품거나"):
        G.render(spec, "sandbox-exec")


@darwin
def test_a_place_opened_by_another_name_is_noted(tmp_path):
    _home, spec_for = made(tmp_path)
    assert P.NOTE_OTHER_NAME not in spec_for().notes
    assert P.other_names([data(tmp_path.resolve())]) and not P.other_names([str(tmp_path.resolve()), ""])
    assert not P.other_names([str(tmp_path.resolve()).upper()])  # another case is the same place


@darwin
def test_a_name_left_below_the_data_volume_is_refused():
    """The end of a nested firmlink is not asked (the last name is never opened):
    /System/Volumes/Data/usr/local is /usr/local. A name left below the data volume runs nothing
    (Codex, P2)."""
    assert P.other_name([DATA + "/usr/local"]) == P.DATA_NAME.format(path=DATA + "/usr/local") and P.other_name([DATA])
    assert not P.other_name(["/usr/local", "/private/tmp"])


def test_every_denial_s_path_is_found_whatever_its_list():
    lines = ['(deny file-read* file-write* (subpath (param "R0")))', '(allow file-write* (subpath (param "T0")))',
             '(deny file-write-create (require-all (literal (param "P0")) (vnode-type SYMLINK)))',
             '(deny file-write* (regex (param "J0")))', '  (deny file-read-data (subpath (param "DRS0")) (literal (param "R0")))']
    profile = "\n".join(lines)
    params = {"R0": "/r", "T0": "/t", "P0": "/p", "J0": "^/j", "DRS0": "/s"}
    assert P.denied_paths(profile, params) == ("/r", "/p", "/s")
