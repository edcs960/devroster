"""T-111 stage 3a (Linux): a protected place that does not exist yet cannot be made from inside,
the observation folder of a pytest gate is opened only from a trusted temporary folder, and a
link on its way is said as such. bwrap does not run here: argv and unit tests only (the real
behaviour is measured in the public CI, T-57)."""

import dataclasses
import os
import stat
from pathlib import Path

import pytest

from agent_dev.adapters import gate_sandbox as G
from agent_dev.adapters import verification
from agent_dev.adapters.sandbox_paths import missing_guards

posix = pytest.mark.skipif(os.name == "nt", reason="POSIX paths and modes")


@pytest.fixture(autouse=True)
def _not_the_host_tmp(monkeypatch):
    """Linux CI keeps tmp_path under /tmp, which guards and observation folders treat specially:
    these tests stand for any other folder; the /tmp rules have tests of their own."""
    from agent_dev.adapters import sandbox_paths

    monkeypatch.setattr(sandbox_paths, "ISOLATION_OWN", ("/devroster-isolation-own",))
    monkeypatch.setattr(verification, "TMP_ROOTS", ("/devroster-host-tmp",))


def _binds(args, kind):
    return [args[i + 1] for i, a in enumerate(args[:-2]) if a == kind and args[i + 1] == args[i + 2]]


@posix
def test_a_protected_place_that_does_not_exist_yet_is_kept_from_being_made(tmp_path):
    root = tmp_path.resolve()
    away, work, home = root / "away", root / "wt" / "T" / "src", root / "home"
    for folder in (away / "dots", work, home):
        folder.mkdir(parents=True)
    missing = str(away / "dots" / "zshrc-target")  # a link in the home points here; made later from inside
    spec = G.Spec(mode="require", writable=(str(work),), home=(str(home),), protected_write=(missing,))
    args = G.bwrap_args(spec, environ={}, uid=None)
    assert str(away / "dots") in _binds(args, "--ro-bind-try")
    # the folder bound read-only comes before any deeper writable bind (mounts are ordered by depth)
    assert args.index(str(away / "dots")) < args.index(str(work))


@posix
def test_the_limits_of_keeping_a_missing_place_from_being_made(tmp_path):
    root = tmp_path.resolve()
    (root / "shared" / "wt").mkdir(parents=True)
    (root / "home" / ".config").mkdir(parents=True)
    (root / "away").mkdir()
    opened = (str(root / "shared" / "wt"),)
    homes = (str(root / "home"),)
    assert missing_guards([str(root / "shared" / "x")], opened, homes, []) == []  # holds the worktree
    assert missing_guards([str(root / "home" / ".config" / "x")], opened, homes, []) == []  # the home is read-only
    assert missing_guards(["/tmp/devroster-never-there/x"], opened, homes, []) == []  # a shared folder
    assert missing_guards([str(root / "away" / "x")], opened, homes, [str(root / "away")]) == []  # already bound
    assert missing_guards([str(root / "away" / "a" / "b")], opened, homes, []) == [str(root / "away")]
    assert missing_guards([str(root / "away")], opened, homes, []) == []  # exists: bound as before


@posix
def test_an_observation_folder_with_a_folder_above_that_holds_a_link_stays_writable(tmp_path):
    """C3: the folder holding the observed folder is never made read-only for a link in it."""
    root = tmp_path.resolve()
    tmp, home = root / "tmp", root / "home"
    plugin = tmp / "devroster-pytest-abc"
    for folder in (plugin, home, root / "elsewhere"):
        folder.mkdir(parents=True)
    (tmp / "link").symlink_to(root / "elsewhere")
    spec = G.Spec(mode="require", writable=(str(plugin),), home=(str(home),), pinned=(str(tmp / "link"),))
    args = G.bwrap_args(spec, environ={}, uid=None)
    assert str(tmp) not in _binds(args, "--ro-bind-try") and str(plugin) in _binds(args, "--bind-try")


def _observed(monkeypatch, tmp_path, mode):
    parent = tmp_path / "t"
    parent.mkdir()
    plugin = parent / "devroster-pytest-abc"
    plugin.mkdir()
    parent.chmod(mode)
    monkeypatch.setattr(verification.tempfile, "gettempdir", lambda: str(parent))
    monkeypatch.setattr(verification, "observed_folder", lambda env: str(plugin))
    monkeypatch.setattr(verification, "_outside_tmp", lambda parent: "")  # its own test below
    monkeypatch.setattr(verification, "_own_group", lambda info: True)  # its own test below
    return parent, plugin


@posix
def test_the_observation_folder_is_opened_only_from_a_temporary_folder_others_cannot_change(tmp_path, monkeypatch):
    base = G.Spec(mode="prefer", writable=("/w",))
    parent, plugin = _observed(monkeypatch, tmp_path, 0o700)
    assert verification.with_observation(base, {}, platform="linux").writable == ("/w", str(plugin))
    parent.chmod(0o775)  # this user's own group (umask 002): fine
    assert verification.with_observation(base, {}, platform="linux").writable[-1] == str(plugin)
    parent.chmod(0o777)  # anyone may rename it away
    assert "sticky" in verification.with_observation(base, {}, platform="linux").refused
    monkeypatch.setattr(verification, "_own_group", lambda info: False)  # a group others are in
    parent.chmod(0o775)
    assert "sticky" in verification.with_observation(base, {}, platform="linux").refused
    parent.chmod(0o700)
    parent.parent.chmod(0o777)  # a folder above it, too
    try:
        assert "sticky" in verification._shared_parent(str(parent))
    finally:
        parent.parent.chmod(0o700)
    parent.chmod(0o1777)  # /tmp's own shape: this user's folder in it cannot be touched by others
    assert verification.with_observation(base, {}, platform="linux").writable[-1] == str(plugin)
    monkeypatch.setattr(os, "getuid", lambda: os.stat(parent).st_uid + 1)  # another user's (not root)
    assert "다른 사용자 소유" in verification._shared_parent(str(parent))  # whatever its sticky bit
    parent.chmod(stat.S_IRWXU)


@posix
def test_a_link_on_the_observation_folder_s_way_is_said_as_such(tmp_path, monkeypatch):
    real = tmp_path / "real"
    (real / "devroster-pytest-abc").mkdir(parents=True)
    (tmp_path / "via").symlink_to(real)
    plugin = tmp_path / "via" / "devroster-pytest-abc"
    monkeypatch.setattr(verification.tempfile, "gettempdir", lambda: str(tmp_path / "via"))
    monkeypatch.setattr(verification, "observed_folder", lambda env: str(plugin))
    monkeypatch.setattr(verification, "_outside_tmp", lambda parent: "")
    made = verification.with_observation(G.Spec(mode="prefer"), {}, platform="linux")
    assert verification.OBSERVED_LINK in made.refused and dataclasses.replace(made, refused="").writable == ()
    assert Path(real / "devroster-pytest-abc").is_dir()


@posix
def test_the_observation_folder_is_opened_only_under_the_host_s_tmp(tmp_path, monkeypatch):
    """3a adversarial review (middle): elsewhere outside the home other isolated commands write and
    could swap the folder for a link between the check and the bind; /tmp is each one's own."""
    monkeypatch.setattr(verification, "TMP_ROOTS", ("/tmp", "/private/tmp"))
    assert verification._outside_tmp("/tmp") == "" and verification._outside_tmp("/tmp/me") == ""
    assert verification._outside_tmp("/var/devroster-never/t") == verification.OBSERVED_OUTSIDE_TMP
    monkeypatch.setattr(verification, "TMP_ROOTS", ("/devroster-host-tmp",))  # tmp_path stands outside it
    parent = tmp_path / "scratch"
    (parent / "devroster-pytest-abc").mkdir(parents=True)
    parent.chmod(0o700)
    monkeypatch.setattr(verification.tempfile, "gettempdir", lambda: str(parent))
    monkeypatch.setattr(verification, "observed_folder", lambda env: str(parent / "devroster-pytest-abc"))
    made = verification.with_observation(G.Spec(mode="prefer"), {}, platform="linux")
    assert verification.OBSERVED_OUTSIDE_TMP in made.refused


def test_only_a_user_s_own_private_group_may_write(monkeypatch):
    from types import SimpleNamespace

    if os.name == "nt":
        pytest.skip("POSIX groups")
    mine = SimpleNamespace(st_uid=os.getuid(), st_gid=os.getgid())
    monkeypatch.setattr(verification.grp, "getgrgid", lambda gid: SimpleNamespace(gr_mem=[]))
    assert verification._own_group(mine) is True
    monkeypatch.setattr(verification.grp, "getgrgid", lambda gid: SimpleNamespace(gr_mem=["someone"]))
    assert verification._own_group(mine) is False
    assert verification._own_group(SimpleNamespace(st_uid=os.getuid() + 1, st_gid=os.getgid())) is False


@posix
def test_a_guard_never_lands_in_the_isolation_s_own_folders(tmp_path, monkeypatch):
    from agent_dev.adapters import sandbox_paths

    own = tmp_path.resolve() / "own"
    (own / "x").mkdir(parents=True)
    monkeypatch.setattr(sandbox_paths, "ISOLATION_OWN", (str(own),))
    assert missing_guards([str(own / "x" / "y")], (), (), []) == []
    monkeypatch.setattr(sandbox_paths, "ISOLATION_OWN", ())
    assert missing_guards([str(own / "x" / "y")], (), (), []) == [str(own / "x")]


@posix
def test_a_guard_never_takes_the_place_of_a_hidden_runtime_folder_or_lands_in_tmp(tmp_path):
    """3a adversarial review (high): the runtime folder's tmpfs stays (its sockets: session bus,
    agents); a folder under /tmp is never bound into the isolation's own /tmp."""
    root = tmp_path.resolve()
    run, home, work = root / "run", root / "home", root / "wt" / "T" / "src"
    for folder in (run, home, work):
        folder.mkdir(parents=True)
    spec = G.Spec(mode="require", writable=(str(work),), home=(str(home),),
                  protected_read=(str(run / "ssh-agent.socket"),))  # a home link's missing target there
    args = G.bwrap_args(spec, environ={"XDG_RUNTIME_DIR": str(run)}, uid=None)
    assert ["--tmpfs", str(run)] == args[args.index(str(run)) - 1: args.index(str(run)) + 1]
    assert str(run) not in _binds(args, "--ro-bind-try")


@posix
def test_each_exclusion_of_a_missing_place_guard_holds(tmp_path):
    """Review of d5e5ae0 (middle): every exclusion, one at a time (each removed alone fails a check)."""
    root = tmp_path.resolve()
    (root / "away" / "a").mkdir(parents=True)
    (root / "link").symlink_to(root / "away")
    (root / "file").write_text("x", encoding="utf-8")
    (root / "cli" / "gemini").mkdir(parents=True)
    home = str(root / "home")
    assert missing_guards([str(root / "away" / "a" / "b")], (), (home,), []) == [str(root / "away" / "a")]
    assert missing_guards([str(root / "file" / "b")], (), (home,), []) == []  # nearest is a file: not a folder
    if os.path.isdir("/private/var/folders"):  # a system parent deeper than the top (macOS)
        assert missing_guards(["/private/var/folders/devroster-never/x"], (), (home,), []) == []
    assert missing_guards([str(root / "link" / "b")], (), (home,), []) == []  # the nearest is a link
    # an AI CLI home is a place the command writes
    assert missing_guards([str(root / "cli" / "x")], (str(root / "cli" / "gemini"),), (home,), []) == []
    spec = G.Spec(mode="require", read_only=True, protected_read=(str(root / "away" / "a" / "b"),))
    assert str(root / "away" / "a") not in _binds(G.bwrap_args(spec, environ={}, uid=None), "--ro-bind-try")
    secret = G.Spec(mode="require", protected_read=(str(root / "away" / "a" / "b"),))  # a secret's missing target too
    assert str(root / "away" / "a") in _binds(G.bwrap_args(secret, environ={}, uid=None), "--ro-bind-try")
    gemini = G.Spec(mode="require", app_home=str(root / "cli" / "gemini"), protected_read=(str(root / "cli" / "x"),))
    assert str(root / "cli") not in _binds(G.bwrap_args(gemini, environ={}, uid=None), "--ro-bind-try")
