"""T-182 D3: the default browser profiles are hidden from every isolated command (rules and folders).

macOS hides them by path rules whether or not they exist. Linux makes the default and XDG profile
folders of the account before an isolation starts and covers them, so one made later is hidden too.
Everything happens under the test's account home (DEVROSTER_TEST_ACCOUNT_HOME, set by conftest).
"""

import json
import os
import stat
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from agent_dev.adapters import gate_sandbox as G
from agent_dev.adapters import sandbox_ipc as I
from agent_dev.core import user_places

posix_only = pytest.mark.skipif(os.name == "nt", reason="no isolation on Windows")
LINUX_PROFILES = user_places.browser_profiles


def make(tmp_path, **extra):
    home, mgmt = tmp_path / "home", tmp_path / "mgmt"
    bindings = {"source": {"worktree": str(tmp_path / "wt" / "T" / "src"), "path": str(tmp_path / "src"),
                           "common_dir": str(tmp_path / "src" / ".git")}}  # fmt: skip
    return G.spec_for({"verification": {"sandbox": "prefer"}}, bindings=bindings, home=home, management=mgmt,
                      default_home=tmp_path / "defhome", timeout=10, **extra)  # fmt: skip


@pytest.fixture
def linux(monkeypatch):
    """This process computes the Linux profile folders (the isolation tool is not run)."""
    monkeypatch.setattr(user_places, "browser_profiles", lambda environ=None, platform=None: LINUX_PROFILES(environ, "linux"))
    return user_places.account_home()


def test_the_linux_folders_are_the_default_and_xdg_ones_of_the_account(tmp_path, monkeypatch):
    home = tmp_path / "account"
    base = {user_places.TEST_HOME: str(home)}  # never the real account's
    found = LINUX_PROFILES(base, "linux")
    assert found == tuple(str(home / place) for place in user_places.BROWSERS_LINUX)
    assert str(home / ".config" / "mozilla") in found and str(home / ".config" / "google-chrome-canary") in found
    # A test account home leaves the process's XDG folder out: tests never make folders in the real one.
    assert LINUX_PROFILES({**base, "XDG_CONFIG_HOME": str(tmp_path / "xdg")}, "linux") == found
    assert LINUX_PROFILES(base, "darwin") == () and LINUX_PROFILES(base, "win32") == ()
    # Only paths are computed below (nothing is made): the account's own home and an absolute XDG folder.
    monkeypatch.setattr(user_places, "ACCOUNT_HOME", None)
    xdg = LINUX_PROFILES({"XDG_CONFIG_HOME": str(tmp_path / "xdg")}, "linux")
    assert str(tmp_path / "xdg" / "google-chrome") in xdg and str(tmp_path / "xdg" / "mozilla") in xdg
    assert not any(place.startswith("rel") for place in LINUX_PROFILES({"XDG_CONFIG_HOME": "rel"}, "linux"))  # absolute only


@posix_only
def test_every_isolation_hides_the_macos_profiles_of_every_home_made_or_not(tmp_path):
    spec = make(tmp_path)
    for home in (tmp_path / "home", Path(user_places.account_home())):
        for place in user_places.BROWSERS_DARWIN:
            assert os.path.realpath(home / place) in spec.protected_read, place
    _, params = G.darwin_profile(spec)
    google = os.path.realpath(Path(user_places.account_home()) / "Library/Application Support/Google")
    assert google in params.values() and not os.path.exists(google)  # a path rule: nothing made on macOS
    # every channel's profile (Chrome Beta, Canary) is under it; Edge's channels are listed one by one
    assert os.path.realpath(home / "Library/Application Support/Microsoft Edge Beta") in spec.protected_read


@posix_only
def test_linux_makes_a_missing_profile_folder_private_and_covers_it(tmp_path, linux):
    spec = make(tmp_path)
    assert not spec.guard_refused, spec.guard_refused
    for place in LINUX_PROFILES(None, "linux"):  # this process's environment: the test account home
        real = os.path.realpath(place)
        assert real in spec.guarded and os.path.isdir(real) and stat.S_IMODE(os.stat(real).st_mode) == 0o700
    mounts = G.bwrap_args(spec, environ={}, uid=None)
    chrome = os.path.realpath(Path(linux) / ".config" / "google-chrome")
    assert any(mounts[i] == "--tmpfs" and mounts[i + 1] == chrome for i in range(len(mounts) - 1))


@posix_only
def test_an_existing_profile_is_hidden_with_its_mode_left_as_it_is(tmp_path, linux):
    chrome = Path(linux) / ".config" / "google-chrome"
    chrome.mkdir(parents=True, mode=0o755)
    os.chmod(chrome, 0o755)
    (chrome / "Cookies").write_text("cookie", encoding="utf-8")
    spec = make(tmp_path)
    assert not spec.guard_refused and os.path.realpath(chrome) in spec.guarded
    assert stat.S_IMODE(os.stat(chrome).st_mode) == 0o755 and (chrome / "Cookies").exists()


@posix_only
def test_a_config_folder_kept_elsewhere_gets_the_profile_where_the_link_leads(tmp_path, linux):
    dotfiles = tmp_path / "dotfiles" / "config"
    dotfiles.mkdir(parents=True)
    (Path(linux) / ".config").symlink_to(dotfiles, target_is_directory=True)
    spec = make(tmp_path)
    made = (dotfiles / "google-chrome").resolve()
    assert not spec.guard_refused and str(made) in spec.guarded
    assert made.is_dir() and stat.S_IMODE(made.stat().st_mode) == 0o700
    assert not any(os.path.islink(p) for p in spec.guarded)  # by its real path: bwrap mounts no link
    read = G.Spec.from_json(json.loads(json.dumps(spec.to_json())))
    assert not read.guard_refused and read.guarded == spec.guarded  # the check server takes it as it is


@posix_only
def test_an_existing_profile_reached_by_a_link_is_hidden_where_it_is(tmp_path, linux):
    elsewhere = tmp_path / "disk" / "chrome"
    elsewhere.mkdir(parents=True)
    (Path(linux) / ".config").mkdir()
    (Path(linux) / ".config" / "google-chrome").symlink_to(elsewhere, target_is_directory=True)
    spec = make(tmp_path)
    assert not spec.guard_refused and str(elsewhere.resolve()) in spec.guarded


@posix_only
@pytest.mark.parametrize("target", ["home", "root"])
def test_a_profile_link_reaching_too_wide_runs_nothing(tmp_path, linux, target):
    (Path(linux) / ".config").mkdir()
    (Path(linux) / ".config" / "chromium").symlink_to(Path(linux) if target == "home" else Path("/"))
    spec = make(tmp_path)
    assert I.TOO_WIDE in spec.guard_refused
    with pytest.raises(G.SandboxUnavailable):
        G.wrap(["true"], spec, env={}, cwd=str(tmp_path))


@posix_only
def test_another_users_profile_or_a_file_in_its_place_runs_nothing(tmp_path, linux):
    chrome = Path(linux) / ".config" / "google-chrome"
    chrome.mkdir(parents=True)
    real = os.lstat
    other = lambda path: SimpleNamespace(st_mode=real(path).st_mode, st_uid=os.getuid() + 1)
    assert I.prepare_profile(str(chrome), lstat=other) == I.NOT_OWN
    chrome.rmdir()
    assert I.prepare_profile(str(chrome), lstat=other) == I.NOT_OWN  # made in another user's folder: refused
    chrome.write_text("", encoding="utf-8")
    assert I.prepare_profile(str(chrome)) == user_places.NOT_FOLDER


@posix_only
def test_a_profile_removed_after_the_spec_was_saved_is_made_again_before_the_command(tmp_path, linux, monkeypatch):
    spec = G.Spec.from_json(json.loads(json.dumps(make(tmp_path).to_json())))  # saved, as for the check server
    chrome = Path(os.path.realpath(Path(linux) / ".config" / "google-chrome"))
    chrome.rmdir()
    monkeypatch.setattr(G, "available", lambda **k: (None, "없음"))  # prefer without a tool: still made first
    G.wrap(["true"], spec, env={}, cwd=str(tmp_path))
    assert chrome.is_dir() and stat.S_IMODE(chrome.stat().st_mode) == 0o700


@posix_only
def test_a_profile_made_by_a_parent_with_another_xdg_is_kept(tmp_path, monkeypatch):
    parent, server = (str(tmp_path / name / "google-chrome") for name in ("parent-xdg", "server-xdg"))
    monkeypatch.setattr(user_places, "browser_profiles", lambda environ=None, platform=None: (parent,))
    spec = G.Spec.from_json(json.loads(json.dumps(make(tmp_path).to_json())))  # the parent's XDG folder
    monkeypatch.setattr(user_places, "browser_profiles", lambda environ=None, platform=None: (server,))
    places, why = I.ensure_guards(spec.guarded)  # the check server's own XDG folder
    assert not why and os.path.realpath(parent) in places and os.path.realpath(server) in places


@pytest.mark.skipif(sys.platform == "win32", reason="no isolation on Windows")
def test_packaged_browsers_are_hidden_when_there_and_never_made(tmp_path):
    snap = Path(user_places.account_home()) / "snap" / "firefox"
    spec = make(tmp_path)
    assert os.path.realpath(snap) in spec.protected_read and not snap.exists()
