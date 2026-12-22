"""Verification isolation without a real sandbox (T-60): settings, snapshots, rules, availability
and the wiring of the final gate, DAG nodes and the check server. Runs on every OS."""

import dataclasses
import json
import os
import re
import stat
import subprocess
import sys
import tempfile
from pathlib import Path
from types import SimpleNamespace

import pytest

from agent_dev.adapters import gate_sandbox as G
from agent_dev.adapters import sandbox_approval as A
from agent_dev.adapters import sandbox_ipc as I
from agent_dev.adapters import sandbox_view as V
from agent_dev.adapters.sandbox_ipc import PIN_OPS
from agent_dev.adapters.sandbox_paths import (
    NOTE_TMP_LINKED,
    changeable,
    pins,
    protect,
    protect_from,
    walk,
)
from agent_dev.adapters.sandbox_view import CONTENT, FILE
from agent_dev.core import user_places
from agent_dev.domain.errors import DomainError, ErrorCode

# The isolation runs on macOS and Linux only (§11): these build and read its POSIX paths and folders.
posix_only = pytest.mark.skipif(os.name == "nt", reason="verification isolation is macOS and Linux only")
HOST_SHARED = "/var/tmp"  # the host's shared folder, seen as it is inside the isolation (not made new)


@pytest.fixture(autouse=True)
def fresh_cache():
    G._cache.clear()
    yield
    G._cache.clear()


def tool(monkeypatch, name, reason=""):
    monkeypatch.setattr(G, "available", lambda **k: (name, reason))


def spec(tmp_path, mode="prefer", network=False, **extra):
    home, mgmt = tmp_path / "home", tmp_path / "mgmt"
    bindings = {"source": {"worktree": str(tmp_path / "wt" / "T" / "src"), "path": str(tmp_path / "src"),
                           "common_dir": str(tmp_path / "src" / ".git")}}  # fmt: skip
    resolved = {"verification": {"sandbox": mode, "cpu_limit": True}}
    return G.spec_for(resolved, bindings=bindings, home=home, management=mgmt, default_home=tmp_path / "defhome",
                      network=network, timeout=10, **extra)  # fmt: skip


# --- settings and snapshots --------------------------------------------------------------------


@pytest.mark.parametrize("value", ["on", "", None, 1, "PREFER"])
def test_an_unknown_mode_is_refused(value):
    with pytest.raises(DomainError) as refused:
        G.check_mode(value)
    assert refused.value.code == ErrorCode.INVALID_INPUT and "검증 격리" in str(refused.value)


def test_defaults_are_not_stored_so_profiles_keep_their_bytes():
    value, result = {}, {"verification": {"commands": []}}
    G.save_settings(value, result, ("all", "changed"))
    assert result == {"verification": {"commands": []}} and value["verification_sandbox"] == "prefer"
    for mode in ("off", "require"):
        result = {"verification": {}}
        G.save_settings({"verification_sandbox": mode}, result, ("all",))
        assert result["verification"]["sandbox"] == mode
    assert G.network_field({}) == {} and G.network_field({"network": False}) == {}
    assert G.network_field({"network": True}) == {"network": True}
    with pytest.raises(DomainError):
        G.network_field({"network": "yes"})


def test_the_snapshot_writes_the_mode_and_an_old_snapshot_stays_off():
    assert G.snapshot_verification({"commands": []}) == {"commands": [], "sandbox": "prefer", "cpu_limit": True}
    assert G.snapshot_verification({"sandbox": "require"})["sandbox"] == "require"
    assert G.mode_of({"verification": {"commands": []}}) == "off"  # approved before T-60
    assert G.mode_of({}) == "off"
    old = G.spec_for({"verification": {"commands": []}}, bindings={}, home="/h", management="/m", default_home="/d")
    assert old.mode == "off" and old.cpu_seconds is None


@pytest.mark.parametrize("override", [
    {"verification": ["x"]}, {"verification": "off"}, {"verification": None},
    {"verification": {"sandbox": "off"}}, {"verification": {"sandbox": "require"}},
    {"verification": {"commands": [{"name": "unit", "network": True}]}},
    {"verification": {"commands": [{"name": "unit", "network": False}]}},
    {"verification": {"commands": "x"}}, {"verification": {"commands": ["x"]}},
])  # fmt: skip
def test_a_task_override_never_changes_isolation(override):
    with pytest.raises(DomainError):
        G.check_override(override)


def test_overrides_without_isolation_pass():
    G.check_override({"workflow": {"document": {}}})
    G.check_override({"verification": {"commands": [{"name": "unit", "command": ["x"]}]}})
    G.check_override(None)


@pytest.mark.parametrize("profile", [
    {"verification": ["x"]}, {"verification": {"sandbox": "always"}}, {"verification": {"sandbox": 1}},
    {"verification": {"commands": [{"name": "u", "network": "yes"}]}}, {"verification": {"commands": "x"}},
])  # fmt: skip
def test_a_profile_with_unreadable_isolation_is_refused(profile):
    with pytest.raises(DomainError):
        G.check_profile(profile)


def test_approval_refuses_an_override_that_turns_isolation_off():
    from agent_dev.adapters import repository_trust

    with pytest.raises(DomainError):
        repository_trust.check_snapshot_inputs({"verification": {"commands": []}}, {"verification": {"sandbox": "off"}})
    resolved = repository_trust.with_isolation({"verification": {"commands": []}})
    assert resolved["verification"]["sandbox"] == "prefer" and resolved["verification"]["cpu_limit"] is True
    assert "verification" not in repository_trust.with_isolation({})


# --- paths and rules ---------------------------------------------------------------------------


def test_the_spec_protects_secrets_state_and_sources_and_opens_only_the_worktree(tmp_path):
    from agent_dev.domain.sensitive_paths import HOME_SECRET_FILES, HOME_SECRET_PATHS

    s = spec(tmp_path)
    real = lambda p: str(Path(p).resolve())
    for item in (*HOME_SECRET_PATHS, *HOME_SECRET_FILES):
        assert real(tmp_path / "home" / item) in s.protected_read, item
    assert real(tmp_path / "mgmt" / "cli") in s.protected_read and real(tmp_path / "mgmt" / "credentials") in s.protected_read
    for path in (tmp_path / "mgmt", tmp_path / "defhome", tmp_path / "src", tmp_path / "src" / ".git",
                 tmp_path / "home" / ".zshrc", tmp_path / "home" / "Library/LaunchAgents", tmp_path / "home" / ".local/bin"):  # fmt: skip
        assert real(path) in s.protected_write, path
    assert s.writable == (real(tmp_path / "wt" / "T" / "src"),)
    assert s.cpu_seconds == 10 * (os.cpu_count() or 1)


def test_paths_are_real_paths(tmp_path):
    (tmp_path / "real").mkdir()
    (tmp_path / "link").symlink_to(tmp_path / "real", target_is_directory=True)
    s = G.spec_for({"verification": {"sandbox": "prefer"}}, bindings={"s": {"worktree": str(tmp_path / "link")}},
                   home=tmp_path, management=tmp_path / "m", default_home=tmp_path / "d")  # fmt: skip
    assert s.writable == (str((tmp_path / "real").resolve()),)
    assert "링크" in s.refused  # DevRoster makes worktrees as real folders: a link means it was replaced


def test_the_check_folder_keeps_the_folders_above_it_in_place(tmp_path):
    (tmp_path / "tmp" / "checks").mkdir(parents=True)
    value = G.with_write_blocked(spec(tmp_path).to_json(), tmp_path / "tmp" / "checks")
    assert str((tmp_path / "tmp").resolve()) in G.Spec.from_json(value).pinned


@posix_only
def test_a_secret_link_to_a_wide_folder_is_left_out(tmp_path):
    (tmp_path / "home" / ".ssh").mkdir(parents=True)
    (tmp_path / "home" / ".ssh" / "everything").symlink_to("/")
    (tmp_path / "home" / ".ssh" / "up").symlink_to(tmp_path)  # holds the home and the worktree
    (tmp_path / "keys").mkdir()
    (tmp_path / "home" / ".ssh" / "keys").symlink_to(tmp_path / "keys")
    s = spec(tmp_path)
    assert "/" not in s.protected_read and str(tmp_path.resolve()) not in s.protected_read
    assert str((tmp_path / "keys").resolve()) in s.protected_read


def test_bwrap_binds_nothing_under_a_hidden_secret_folder(tmp_path):
    (tmp_path / "home" / ".ssh" / "inner").mkdir(parents=True)
    (tmp_path / "wt" / "T" / "src").mkdir(parents=True)
    hidden = str((tmp_path / "home" / ".ssh").resolve())
    s = dataclasses.replace(spec(tmp_path), protected_write=spec(tmp_path).protected_write + (hidden + "/inner",))
    mounts = _mounts(G.bwrap_args(s, environ={}, uid=None))
    assert ("--tmpfs", None, hidden) in mounts and all(m[2] != hidden + "/inner" for m in mounts)


def test_the_check_folder_is_added_to_what_may_not_be_written(tmp_path):
    value = G.with_write_blocked(spec(tmp_path).to_json(), tmp_path / "devroster-checks-x")
    assert str((tmp_path / "devroster-checks-x").resolve()) in value["protected_write"]
    assert G.Spec.from_json(value).mode == "prefer"


def test_the_macos_profile_opens_the_worktree_last_and_passes_paths_as_parameters(tmp_path):
    s = spec(tmp_path)
    profile, params = G.darwin_profile(s)
    lines = profile.splitlines()
    allow = next(i for i, line in enumerate(lines) if line.startswith("(allow file-read-data file-write*"))
    denies = [i for i, line in enumerate(lines) if line.startswith(("(deny file-read", "(deny file-write"))
              and not any(k in line for k in ('literal (param "L', "/dev/bpf", '"CLONES'))]  # its own entry, packet devices, the clone folder (T-206)
    assert denies and allow > max(denies)  # later rules win
    # only the worktree's own entry is denied after it (it may not be moved or replaced, T-108)
    assert lines[allow + 1].startswith(f'(deny {PIN_OPS} (literal (param "L0"))') and params["L0"] == s.writable[0]
    assert "file-write-data" not in PIN_OPS  # "may I write here?" stays answerable (T-119)
    every = {"acl", "create", "flags", "mode", "mount", "owner", "setugid", "times", "unlink", "unmount", "xattr"}
    assert set(PIN_OPS.split()) == {f"file-write-{op}" for op in every}  # nothing else left open
    assert s.cache in params.values() and s.cache in [params[f"L{i}"] for i in range(1, 3)]  # the cache, too
    assert str(tmp_path) not in profile  # paths only through -D
    assert set(params.values()) >= set(s.writable) | set(s.protected_read) | set(s.protected_write)
    assert "(deny network-outbound (remote ip))" in profile and '"localhost:*"' in profile and G.MDNS not in profile
    # every socket outside the command's folders is closed (Docker's and the name service's too, T-110)
    assert "com.apple.SecurityServer" in profile and "(deny network-outbound (remote unix-socket))" in lines
    online = G.darwin_profile(spec(tmp_path, network=True))[0]
    assert "(remote ip))" not in online and f'(path-literal "{G.MDNS}")' in online


def test_a_local_layout_reopens_reading_its_worktree(tmp_path):
    """The worktree sits under .agent-dev, whose contents are denied: reading it is opened again."""
    config = tmp_path / "proj" / ".agent-dev"
    locations = SimpleNamespace(environment_file=config / "environment.json", oauth_dir=config / "oauth",
                                config_root=config, worktree_root=config / "runtime" / "worktrees",
                                state_db=config / "state.db")  # fmt: skip
    s = G.spec_for({"verification": {"sandbox": "prefer"}}, locations=locations, home=tmp_path / "h",
                   management=tmp_path / "m", default_home=tmp_path / "d",
                   bindings={"s": {"worktree": str(config / "runtime/worktrees/T/s")}})  # fmt: skip
    assert str(config.resolve()) in s.content_read
    profile, params = G.darwin_profile(s)
    reopen = next(line for line in profile.splitlines() if line.startswith("(allow file-read-data file-write*"))
    assert "file-read-data" in reopen and str((config / "runtime/worktrees/T/s").resolve()) in params.values()


def _mounts(args):
    """(operation, source, destination) of bwrap's filesystem options, in order."""
    found, index = [], 0
    while index < len(args):
        part = args[index]
        if part == "--tmpfs" or part == "--proc" or part == "--dev":
            found.append((part, None, args[index + 1]))
            index += 2
        elif part.startswith("--") and part.endswith(("bind", "bind-try")):
            found.append((part, args[index + 1], args[index + 2]))
            index += 3
        else:
            index += 1
    return found


def assert_no_mount_covers_an_earlier_one(args):
    mounts = [m for m in _mounts(args) if m[2] not in ("/", "/proc", "/dev")]
    places = [m[2] for m in mounts]
    assert len(places) == len(set(places)), places  # one operation per path
    for i, (_, _, early) in enumerate(mounts):
        for _, _, late in mounts[i + 1:]:
            assert not (early + "/").startswith(late + "/"), (late, "covers", early)


def test_bwrap_options_apply_in_order(tmp_path, monkeypatch):
    for name in ("mgmt", "src", "home/.ssh", "wt/T/src"):
        (tmp_path / name).mkdir(parents=True)
    (tmp_path / "home" / ".netrc").write_text("x", encoding="utf-8")
    args = G.bwrap_args(spec(tmp_path), environ={}, uid=None)
    assert args[:3] == ["--die-with-parent", "--new-session", "--unshare-pid"] and "--unshare-net" in args
    mounts = _mounts(args)
    worktree = str((tmp_path / "wt/T/src").resolve())
    assert ("--bind-try", worktree, worktree) in mounts
    assert ("--tmpfs", None, str((tmp_path / "home/.ssh").resolve())) in mounts
    assert ("--ro-bind-try", "/dev/null", str((tmp_path / "home/.netrc").resolve())) in mounts
    assert ("--ro-bind-try", str((tmp_path / "src").resolve()), str((tmp_path / "src").resolve())) in mounts
    assert str((tmp_path / "home/.aws").resolve()) not in args  # missing ones are skipped
    assert_no_mount_covers_an_earlier_one(args)
    assert "--unshare-net" not in G.bwrap_args(spec(tmp_path, network=True), environ={}, uid=None)


@posix_only
def test_folders_above_protected_paths_and_links_on_their_way_are_pinned(tmp_path):
    home = tmp_path / "home"
    (home / ".config" / "git").mkdir(parents=True)
    (tmp_path / "dotfiles").mkdir()
    (tmp_path / "dotfiles" / "zshrc").write_text("# shell", encoding="utf-8")
    (home / ".zshrc").symlink_to(tmp_path / "dotfiles" / "zshrc")
    s = spec(tmp_path)
    real = tmp_path.resolve()
    assert str(real / "dotfiles" / "zshrc") in s.protected_write  # where the link points
    assert str(real / "home" / ".zshrc") in s.pinned  # and the link itself (it could be replaced)
    for folder in (real / "home" / ".config", real / "home", real / "dotfiles"):
        assert str(folder) in s.pinned  # every folder above a protected path that could be renamed
    assert str(real / "home" / ".config" / "fish") not in s.pinned  # missing ones are not
    profile, params = G.darwin_profile(s)
    line = next(line for line in profile.splitlines() if '(literal (param "P' in line)
    assert line.startswith(f"(deny {PIN_OPS}") and str(real / "home") in params.values()


def test_bwrap_pins_folders_above_protected_paths_before_the_paths_themselves(tmp_path):
    home = tmp_path / "home"
    (home / ".config" / "git").mkdir(parents=True)
    (home / ".config" / "systemd" / "user").mkdir(parents=True)
    (tmp_path / "wt" / "T" / "src").mkdir(parents=True)
    args = G.bwrap_args(spec(tmp_path), environ={}, uid=None)
    mounts = _mounts(args)
    real_home = str(home.resolve())
    assert ("--ro-bind-try", real_home, real_home) in mounts  # nothing in the home is renamed (T-108)
    config = str((home / ".config").resolve())
    assert ("--bind-try", config, config) not in mounts  # a pin under it would make it writable again
    assert_no_mount_covers_an_earlier_one(args)


def test_bwrap_never_binds_a_folder_inside_a_read_only_view_writable_again(tmp_path):
    """A local layout: .agent-dev is read-only, runtime/ under it is a folder above the protected
    worktree root. Bound to itself it would be writable again (and needs no pin: ro already)."""
    config = tmp_path / "proj" / ".agent-dev"
    (config / "runtime" / "worktrees" / "T" / "s").mkdir(parents=True)
    locations = SimpleNamespace(environment_file=config / "environment.json", oauth_dir=config / "oauth",
                                config_root=config, worktree_root=config / "runtime" / "worktrees",
                                state_db=config / "state.db")  # fmt: skip
    s = G.spec_for({"verification": {"sandbox": "prefer"}}, locations=locations, home=tmp_path / "h",
                   management=tmp_path / "m", default_home=tmp_path / "d",
                   bindings={"s": {"worktree": str((config / "runtime/worktrees/T/s").resolve())}})  # fmt: skip
    runtime = str((config / "runtime").resolve())
    assert runtime in s.pinned and s.refused == ""
    args = G.bwrap_args(s, environ={}, uid=None)
    assert ("--bind-try", runtime, runtime) not in _mounts(args)
    assert_no_mount_covers_an_earlier_one(args)


def test_a_worktree_replaced_by_a_link_runs_nothing_even_when_preferred(tmp_path, monkeypatch):
    tool(monkeypatch, "sandbox-exec")
    (tmp_path / "elsewhere").mkdir()
    (tmp_path / "wt" / "T").mkdir(parents=True)
    (tmp_path / "wt" / "T" / "src").symlink_to(tmp_path / "elsewhere")
    s = spec(tmp_path)
    assert "링크" in s.refused
    for mode in ("prefer", "require"):
        refused = dataclasses.replace(s, mode=mode)
        with pytest.raises(G.SandboxUnavailable, match="격리 실행을 시작하지 않았습니다"):
            G.wrap(["/bin/echo", "x"], refused, env={"PATH": "/bin"}, cwd=tmp_path)
        with pytest.raises(G.SandboxUnavailable):
            G.require_available(refused)
    assert G.wrap(["/bin/echo"], dataclasses.replace(s, mode="off"), env={}, cwd=tmp_path).argv == ["/bin/echo"]


def test_a_worktree_outside_its_place_or_with_a_protected_path_inside_runs_nothing(tmp_path):
    (tmp_path / "wt" / "T" / "src").mkdir(parents=True)
    locations = SimpleNamespace(environment_file=tmp_path / "c" / "environment.json", oauth_dir=tmp_path / "c" / "o",
                                config_root=tmp_path / "c", worktree_root=tmp_path / "other",
                                state_db=tmp_path / "c" / "state.db")  # fmt: skip
    assert "정해진 위치 밖" in spec(tmp_path, locations=locations).refused
    inside = spec(tmp_path, extra_write=[tmp_path / "wt" / "T" / "src" / ".git" / "hooks"])
    assert "작업 폴더 안" in inside.refused
    assert spec(tmp_path).refused == ""


@posix_only
def test_links_inside_secret_folders_protect_where_they_point(tmp_path):
    (tmp_path / "home" / ".aws").mkdir(parents=True)
    (tmp_path / "keep").mkdir()
    (tmp_path / "keep" / "credentials").write_text("K", encoding="utf-8")
    (tmp_path / "home" / ".aws" / "credentials").symlink_to(tmp_path / "keep" / "credentials")
    s = spec(tmp_path)
    assert str((tmp_path / "keep" / "credentials").resolve()) in s.protected_read


def test_bwrap_hides_the_runtime_folder_only_when_it_exists(tmp_path):
    run = tmp_path / "run"
    run.mkdir()
    s = spec(tmp_path)
    assert str(run) not in G.bwrap_args(s, environ={"XDG_RUNTIME_DIR": str(tmp_path / "missing")}, uid=None)
    (tmp_path / "file").write_text("x", encoding="utf-8")
    file_args = G.bwrap_args(s, environ={"XDG_RUNTIME_DIR": str(tmp_path / "file")}, uid=None)
    assert str(tmp_path / "file") not in file_args and os.path.realpath(tmp_path / "file") not in file_args
    args = G.bwrap_args(s, environ={"XDG_RUNTIME_DIR": str(run)}, uid=None)
    assert args.count(os.path.realpath(run)) == 1 and args[args.index(os.path.realpath(run)) - 1] == "--tmpfs"


# --- availability and wrapping -----------------------------------------------------------------


def test_success_is_cached_and_failure_is_tried_again_after_30_seconds(monkeypatch):
    calls, now = [], [0.0]
    answers = iter([(None, "no"), (None, "no"), ("bwrap", ""), ("bwrap", "")])
    monkeypatch.setattr(G, "_detect", lambda platform: calls.append(platform) or next(answers))
    clock = lambda: now[0]
    assert G.available(platform="linux", clock=clock) == (None, "no")
    now[0] = 10
    assert G.available(platform="linux", clock=clock) == (None, "no") and len(calls) == 1
    now[0] = 31
    assert G.available(platform="linux", clock=clock) == (None, "no") and len(calls) == 2
    now[0] = 62
    assert G.available(platform="linux", clock=clock) == ("bwrap", "") and len(calls) == 3
    now[0] = 10_000
    assert G.available(platform="linux", clock=clock) == ("bwrap", "") and len(calls) == 3


def test_windows_has_no_isolation():
    assert G._detect("win32") == (None, G.UNAVAILABLE_WINDOWS)


def test_the_linux_probe_runs_like_a_real_call(monkeypatch):
    seen = []
    monkeypatch.setattr(G.shutil, "which", lambda name, **k: "/usr/bin/bwrap")
    monkeypatch.setattr(G.sandbox_ipc, "probe", lambda argv, timeout: seen.append(argv) or "nope")
    tool_, reason = G._detect("linux")
    assert tool_ is None and "nope" in reason and "--new-session" in seen[0] and "--unshare-net" in seen[0]
    monkeypatch.setattr(G.shutil, "which", lambda name, **k: None)
    assert G._detect("linux") == (None, G.NO_BWRAP)


def test_prefer_without_a_tool_runs_unwrapped_and_says_so(tmp_path, monkeypatch):
    tool(monkeypatch, None, "없음")
    wrapped = G.wrap([sys.executable, "-c", "pass"], spec(tmp_path), env=dict(os.environ), cwd=tmp_path)
    assert wrapped.argv == [sys.executable, "-c", "pass"] and wrapped.isolation == {"state": "unavailable", "reason": "없음"}
    assert G.evidence_line(wrapped.isolation).startswith("[격리 없이 실행: 없음.")


def test_require_without_a_tool_refuses_before_anything_runs(tmp_path, monkeypatch):
    tool(monkeypatch, None, "없음")
    with pytest.raises(G.SandboxUnavailable) as refused:
        G.require_available(spec(tmp_path, "require"))
    assert refused.value.code == ErrorCode.CAPABILITY_UNAVAILABLE and "필수" in str(refused.value)
    with pytest.raises(G.SandboxUnavailable):
        G.wrap(["x"], spec(tmp_path, "require"), env={}, cwd=tmp_path)
    G.require_available(spec(tmp_path, "prefer"))  # prefer never refuses


def test_off_runs_the_command_as_it_was(tmp_path, monkeypatch):
    monkeypatch.setattr(G, "available", lambda **k: pytest.fail("off never probes"))
    wrapped = G.wrap(["make", "test"], spec(tmp_path, "off"), env={}, cwd=tmp_path)
    assert wrapped.argv == ["make", "test"] and G.evidence_line(wrapped.isolation) == ""


def test_a_missing_program_is_found_missing_before_wrapping(tmp_path, monkeypatch):
    tool(monkeypatch, "sandbox-exec")
    with pytest.raises(FileNotFoundError):
        G.wrap(["no-such-program-xyz"], spec(tmp_path), env={"PATH": str(tmp_path)}, cwd=tmp_path)
    with pytest.raises(FileNotFoundError):
        G.wrap(["./missing.sh"], spec(tmp_path), env={}, cwd=tmp_path)


@posix_only
def test_wrapping_names_the_program_by_its_path(tmp_path, monkeypatch):
    tool(monkeypatch, "sandbox-exec")
    monkeypatch.setattr(G.local_listeners, "outside_ports", lambda: ((5432,), ()))
    wrapped = G.wrap([sys.executable, "-c", "pass"], spec(tmp_path), env=dict(os.environ), cwd=tmp_path)
    wrapped.release()
    assert wrapped.argv[0] == G.SANDBOX_EXEC and wrapped.argv[-3:] == [sys.executable, "-c", "pass"]
    assert wrapped.isolation == {"state": "isolated", "tool": "sandbox-exec", "network": False, "local": "outside_blocked"}
    monkeypatch.setattr(G.shutil, "which", lambda name, **k: "/usr/bin/bwrap" if name == "bwrap" else sys.executable)
    tool(monkeypatch, "bwrap")
    wrapped = G.wrap(["python3", "-c", "pass"], spec(tmp_path), env={"PATH": "/x"}, cwd=tmp_path)
    wrapped.release()
    assert wrapped.argv[0] == "/usr/bin/bwrap" and wrapped.argv[-4:] == ["--", sys.executable, "-c", "pass"]


def test_a_blocked_failure_gets_a_hint_only_when_it_looks_blocked():
    isolated = {"state": "isolated", "tool": "bwrap", "network": False}
    assert G.BLOCKED_HINT in G.with_evidence("PermissionError: Operation not permitted", isolated, True)
    assert G.BLOCKED_HINT not in G.with_evidence("assert 1 == 2", isolated, True)
    assert G.with_evidence("ok", {"state": "off"}, False) == "ok"


# --- the paths that run gates ------------------------------------------------------------------


def test_the_check_server_refuses_without_counting_when_require_cannot_be_met(tmp_path, monkeypatch):
    from agent_dev.adapters import check_server

    tool(monkeypatch, None, "없음")
    checks = {"unit": {"name": "unit", "command": [sys.executable, "-c", "print('ran')"], "cwd": str(tmp_path),
                       "timeout": 30, "sandbox": spec(tmp_path, "require").to_json()}}  # fmt: skip
    state = {"calls": 0, "max_calls": 1}
    call = {"jsonrpc": "2.0", "id": 1, "method": "tools/call",
            "params": {"name": check_server.TOOL, "arguments": {"gate": "unit"}}}  # fmt: skip
    answer = check_server.handle(call, checks, state)["result"]
    assert answer["isError"] is True and G.CHECK_REFUSED in answer["content"][0]["text"] and state["calls"] == 0
    checks["unit"]["sandbox"] = spec(tmp_path, "prefer").to_json()
    answer = check_server.handle(call, checks, state)["result"]
    assert answer["isError"] is False and "ran" in answer["content"][0]["text"] and state["calls"] == 1
    assert "[격리 없이 실행: 없음." in answer["content"][0]["text"]


@posix_only
@pytest.mark.skipif(G.available()[0] is None, reason="needs an isolation tool")
def test_the_check_server_runs_nothing_and_counts_nothing_while_a_file_is_linked_outside(tmp_path):
    """T-206: the AI is told what to do, never a name (it may hold a registered value)."""
    from agent_dev.adapters import check_server

    made = spec(tmp_path, "require")
    worktree, original = Path(made.writable[0]), tmp_path / "original"
    worktree.mkdir(parents=True, exist_ok=True)
    original.write_text("ORIGINAL", encoding="utf-8")
    os.link(original, worktree / "plain-words-no-pattern-knows")
    checks = {"unit": {"name": "unit", "command": [sys.executable, "-c", "open('plain-words-no-pattern-knows', 'a').write('x'); print('ran')"],
                       "cwd": str(worktree), "timeout": 30, "sandbox": made.to_json()}}  # fmt: skip
    state = {"calls": 0, "max_calls": 1}
    call = {"jsonrpc": "2.0", "id": 1, "method": "tools/call",
            "params": {"name": check_server.TOOL, "arguments": {"gate": "unit"}}}  # fmt: skip
    answer = check_server.handle(call, checks, state)["result"]
    text = answer["content"][0]["text"]
    assert answer["isError"] is True and "파일 1개" in text and "plain-words" not in text and str(tmp_path) not in text and state["calls"] == 0
    assert original.read_text(encoding="utf-8") == "ORIGINAL"


def test_a_check_approved_before_isolation_runs_as_before(tmp_path, monkeypatch):
    from agent_dev.adapters import check_server

    monkeypatch.setattr(G, "available", lambda **k: pytest.fail("no isolation for an old check"))
    text = check_server.run_check({"name": "unit", "command": [sys.executable, "-c", "print('ok')"],
                                   "cwd": str(tmp_path), "timeout": 30})  # fmt: skip
    assert text.replace("\r\n", "\n").endswith("ok\n") and "격리" not in text


def test_project_checks_carry_their_isolation(tmp_path):
    resolved = {"repositories": {"s": {"worktree": str(tmp_path), "path": str(tmp_path / "src")}},
                "verification": {"sandbox": "require", "cpu_limit": True,
                                 "commands": [{"name": "unit", "repository": "s", "command": ["x"], "network": True},
                                              {"name": "lint", "repository": "s", "command": ["y"]}]}}  # fmt: skip
    checks = G.project_checks(resolved)
    assert [c["sandbox"]["mode"] for c in checks] == ["require", "require"]
    assert [c["sandbox"]["network"] for c in checks] == [True, False]


def test_final_verification_stops_before_hooks_and_gates_when_require_cannot_be_met(tmp_path, monkeypatch):
    """Nothing runs, nothing is recorded, the task stays VERIFYING; never a 126 gate result."""
    from agent_dev.adapters import verification

    tool(monkeypatch, None, "없음")
    monkeypatch.setattr(verification, "run_bounded", lambda *a, **k: pytest.fail("a gate ran"))
    repository = SimpleNamespace(
        assert_change_allowed=lambda task: None,
        task=lambda task: SimpleNamespace(state=verification.TaskStatus.VERIFYING),
        snapshot=lambda task: {"resolved": {"verification": {"sandbox": "require", "commands": [
            {"name": "unit", "repository": "s", "command": [sys.executable, "-c", "pass"]}]},
            "repositories": {"s": {"worktree": str(tmp_path)}},
            "project_hooks": {"events": {"before_verify": [{}]}, "root": str(tmp_path)}}},
        db=SimpleNamespace(path=tmp_path / "state.db"),
    )  # fmt: skip
    monkeypatch.setattr("agent_dev.adapters.ai_hooks.run", lambda *a, **k: pytest.fail("a hook ran"))
    with pytest.raises(G.SandboxUnavailable):
        verification.VerificationAdapter(repository).verify("T", {})


def test_a_sandbox_error_during_a_gate_is_not_a_cleanup_failure(tmp_path, monkeypatch):
    """Isolation that vanished between the check and the run is raised, not recorded as 126."""
    from agent_dev.adapters import verification

    calls = iter([("sandbox-exec", ""), (None, "사라짐")])
    monkeypatch.setattr(G, "available", lambda **k: next(calls))
    monkeypatch.setattr(verification, "evidence_digest", lambda bindings: "d")
    monkeypatch.setattr(verification, "commit_fingerprint", lambda bindings: "c")
    repository = SimpleNamespace(
        assert_change_allowed=lambda task: None, secrets=(),
        task=lambda task: SimpleNamespace(state=verification.TaskStatus.VERIFYING),
        snapshot=lambda task: {"resolved": {"verification": {"sandbox": "require", "commands": [
            {"name": "unit", "repository": "s", "command": [sys.executable, "-c", "pass"]}]},
            "repositories": {"s": {"worktree": str(tmp_path)}}}},
        db=SimpleNamespace(path=tmp_path / "state.db"),
    )  # fmt: skip
    with pytest.raises(G.SandboxUnavailable):
        verification.VerificationAdapter(repository).verify("T", {})


def test_the_cpu_limit_reaches_the_supervisor(monkeypatch, tmp_path):
    from agent_dev.adapters import bounded_process

    seen = []
    monkeypatch.setattr(bounded_process, "spawn", lambda argv, **k: seen.append(argv) or (_ for _ in ()).throw(OSError(2, "x")))
    with pytest.raises(OSError):
        bounded_process.run_bounded(["x"], cwd=tmp_path, env=None, timeout=5, limit=10, watch_parent=True, cpu_seconds=7)
    if os.name != "nt":
        assert seen and "--cpu-seconds" in seen[0] and seen[0][seen[0].index("--cpu-seconds") + 1] == "7"


@pytest.mark.skipif(os.name == "nt", reason="RLIMIT_CPU is POSIX")
def test_the_cpu_limit_stays_within_an_existing_hard_limit(monkeypatch):
    import resource

    from agent_dev.adapters import process_guard

    set_to = []
    monkeypatch.setattr(resource, "getrlimit", lambda kind: (100, 50))
    monkeypatch.setattr(resource, "setrlimit", lambda kind, value: set_to.append(value))
    process_guard.cpu_limit(900)()
    assert set_to == [(50, 50)]
    monkeypatch.setattr(resource, "getrlimit", lambda kind: (resource.RLIM_INFINITY, resource.RLIM_INFINITY))
    process_guard.cpu_limit(10)()
    assert set_to[-1] == (10, 15)


def test_trust_review_shows_isolation_that_is_not_the_default(tmp_path):
    from agent_dev.adapters import trust_review

    review = trust_review.Review()
    trust_review._commands({"verification_sandbox": "off", "verification": [
        {"name": "unit", "command": ["x"], "network": True}]}, review)  # fmt: skip
    assert review.canonical["verification_sandbox"] == "off"
    kinds = [(i["kind"], i.get("name"), i.get("badge")) for i in review.items]
    assert ("검증 격리", "끔(권장하지 않음)", None) in kinds and ("검증 명령", "unit", "네트워크 허용") in kinds
    default = trust_review.Review()
    trust_review._commands({"verification": []}, default)
    assert "verification_sandbox" not in default.canonical  # folders trusted before keep their digest
    old = trust_review.Review()
    trust_review._profile_items({"verification": {"commands": [{"name": "u", "command": ["x"]}]}}, old, None,
                                "승인된 실행 입력", "unsavable_frozen")  # fmt: skip
    assert any(i["kind"] == "검증 격리" and i["warning"] for i in old.items)
    profile = trust_review.Review()
    trust_review._profile_items({"verification": {"commands": [{"name": "u", "command": ["x"]}]}}, profile, None,
                                "프로젝트 프로필", "unsavable_latest")  # fmt: skip
    assert not any(i["kind"] == "검증 격리" for i in profile.items)


def test_a_spec_survives_json():
    s = G.Spec(mode="require", network=True, writable=("/a",), cpu_seconds=5)
    assert G.Spec.from_json(json.loads(json.dumps(s.to_json()))) == s
    assert G.Spec.from_json(None) == G.Spec()


def test_a_dag_verification_node_stops_before_its_gates_when_require_cannot_be_met(tmp_path, monkeypatch):
    from agent_dev.adapters import environment, guarded_verification
    from agent_dev.adapters.phase_catalog import SnapshotPhaseCatalog

    tool(monkeypatch, None, "없음")
    monkeypatch.setattr(environment, "process_environment", lambda root, keys: {})
    monkeypatch.setattr(guarded_verification, "run_gate", lambda *a, **k: pytest.fail("a gate ran"))
    repository = SimpleNamespace(
        assert_change_allowed=lambda task: None, secrets=(),
        snapshot=lambda task: {"resolved": {"verification": {"sandbox": "require", "commands": [
            {"name": "unit", "repository": "s", "command": [sys.executable, "-c", "pass"]}]},
            "repositories": {"s": {"worktree": str(tmp_path)}}}},
        db=SimpleNamespace(path=tmp_path / "state.db"),
    )  # fmt: skip
    with pytest.raises(G.SandboxUnavailable):
        SnapshotPhaseCatalog(repository, tmp_path).verify_node("T", ["unit"], {})


def test_bwrap_skips_a_missing_worktree_and_binds_a_docker_socket_once(tmp_path):
    (tmp_path / "docker.sock").write_text("", encoding="utf-8")
    (tmp_path / "link.sock").symlink_to(tmp_path / "docker.sock")
    s = G.Spec(mode="prefer", writable=(str(tmp_path / "missing"),),
               docker=(str(tmp_path / "docker.sock"), str(tmp_path / "link.sock")))  # fmt: skip
    args = G.bwrap_args(s, environ={}, uid=None)
    assert "--bind" not in args and args.count(os.path.realpath(tmp_path / "docker.sock")) == 1


# --- T-103: the approval screen's isolation line --------------------------------------------


def _probe(tool, reason=""):
    return lambda: (tool, reason)


@pytest.mark.parametrize(
    ("modes", "tool", "note", "warned"),
    [
        (["prefer"], "sandbox-exec", "검증 격리: 우선 사용 · 이 컴퓨터: macOS 격리 가능(sandbox-exec) · 홈 폴더 쓰기 막음(도구 캐시는 프로젝트별 복사본)", ""),
        (["prefer"], "bwrap", "검증 격리: 우선 사용 · 이 컴퓨터: Linux 격리 가능(bubblewrap) · 홈 폴더 쓰기 막음(도구 캐시는 프로젝트별 복사본)", ""),
        (["prefer"], None, "검증 격리: 우선 사용 · 이 컴퓨터: 격리 없이 실행됩니다(이유)", ""),
        (["require"], "bwrap", "검증 격리: 필수 · 이 컴퓨터: Linux 격리 가능(bubblewrap) · 홈 폴더 쓰기 막음(도구 캐시는 프로젝트별 복사본)", ""),
        (["require"], None, "검증 격리: 필수 · 이 컴퓨터: 격리 실행을 쓸 수 없습니다(이유)", "required"),
        (["require", "require", "prefer"], "bwrap", "검증 격리: 우선 사용(1개 작업)·필수(2개 작업) · 이 컴퓨터: Linux 격리 가능(bubblewrap) · 홈 폴더 쓰기 막음(도구 캐시는 프로젝트별 복사본)", ""),
        (["require", "off"], None, "검증 격리: 끔(1개 작업)·필수(1개 작업) · 이 컴퓨터: 격리 실행을 쓸 수 없습니다(이유)", "both"),
    ],
)
def test_approval_summary(modes, tool, note, warned):
    summary = A.approval_summary(modes, probe=_probe(tool, "이유"))
    assert summary["note"] == note
    if warned in ("required", "both"):
        assert summary["warning"].startswith("검증 격리가 '필수'인데") and "(이유)" in summary["warning"]
    if warned == "both":
        assert summary["warning"].endswith(A.APPROVAL_OFF)
    if not warned:
        assert summary["warning"] == ""


def test_approval_summary_without_isolation_never_probes_and_lists_network_names_once():
    never = lambda: pytest.fail("all off: nothing to probe")
    off = A.approval_summary(["off"], ["e2e", "build", "e2e", None, ""], probe=never)
    assert off == {"note": "검증 격리: 끔 · 네트워크 허용 명령: e2e, build(외부와 실행 전부터 떠 있던 로컬 서버에 접속)", "warning": A.APPROVAL_OFF}
    assert A.approval_summary([], probe=never) == {"note": "", "warning": ""}
    assert A.approval_summary(["loose"], probe=never) == {"note": "", "warning": ""}


def test_approval_inputs_read_profiles_and_old_snapshots():
    profile = {"verification": {"commands": [{"name": "e2e", "network": True}, {"name": "unit", "network": "yes"}]}}
    assert A.approval_inputs([profile, {}]) == (["prefer", "prefer"], ["e2e"], [])
    assert A.approval_inputs([{}], missing="off") == (["off"], [], [])


# --- T-103 C8·C9: a snapshot approved before isolation existed runs exactly as approved ---------

KINDS = [("gate", False), ("hook", False), ("check", False), ("preview", True)]


def _maker(tmp_path, resolved, kind):
    worktree = tmp_path / "wt"
    worktree.mkdir(exist_ok=True)
    bindings = {"src": {"worktree": str(worktree), "path": str(tmp_path / "src")}}
    return G.spec_maker(SimpleNamespace(db=SimpleNamespace(path=tmp_path / "state.db")), None, resolved, bindings,
                        kind=kind), worktree  # fmt: skip


@pytest.mark.parametrize(("kind", "network"), KINDS)
def test_an_old_snapshot_runs_every_command_kind_unwrapped(tmp_path, monkeypatch, kind, network):
    monkeypatch.setattr(G, "available", lambda **k: pytest.fail("an old snapshot never asks for isolation"))
    argv = [sys.executable, "-c", "print('as approved')"]
    for resolved in ({}, {"verification": {"commands": []}}):  # no isolation key at all
        maker, worktree = _maker(tmp_path, resolved, kind)
        wrapped = G.wrap(argv, maker(network, 30), env=dict(os.environ), cwd=worktree)
        assert wrapped.argv == argv and wrapped.isolation == {"state": "off"}


@pytest.mark.parametrize(("kind", "network"), KINDS)
def test_a_new_snapshot_asks_for_isolation_on_every_command_kind(tmp_path, monkeypatch, kind, network):
    asked = []
    monkeypatch.setattr(G, "available", lambda **k: asked.append(kind) or (None, "없음"))
    maker, worktree = _maker(tmp_path, {"verification": G.snapshot_verification({})}, kind)
    wrapped = G.wrap([sys.executable, "-c", "pass"], maker(network, 30), env=dict(os.environ), cwd=worktree)
    assert asked == [kind] and wrapped.isolation["state"] == "unavailable"


def test_old_snapshot_checks_carry_no_isolation(tmp_path, monkeypatch):
    monkeypatch.setattr(G, "available", lambda **k: pytest.fail("never asked"))
    worktree = tmp_path / "wt"
    worktree.mkdir()
    resolved = {"repositories": {"src": {"worktree": str(worktree)}},
                "verification": {"commands": [{"name": "unit", "repository": "src", "command": ["true"]}]}}  # fmt: skip
    (check,) = G.project_checks(resolved)
    assert G.Spec.from_json(check["sandbox"]).mode == "off", check


def test_the_check_server_says_why_a_changed_worktree_ran_nothing():
    from agent_dev.adapters import check_server

    refused = G.Spec(mode="prefer", refused="/w: 경로에 링크가 있음: /w").to_json()
    assert "경로에 링크가 있음" in check_server._CHECK_REFUSED({"sandbox": refused})
    assert check_server._CHECK_REFUSED({"sandbox": G.Spec(mode="require").to_json()}) == G.CHECK_REFUSED


def test_an_offline_failure_gets_the_offline_hint_and_a_filled_cache_says_so():
    isolated = {"state": "isolated", "tool": "sandbox-exec", "network": False, "cache": "[격리 캐시 준비: uv 복제(1초)]"}
    text = G.with_evidence("error: npm ERR! code ENOTCACHED", isolated, True)
    assert text.splitlines()[:2] == ["[격리 실행: macOS sandbox-exec · 네트워크 차단]", "[격리 캐시 준비: uv 복제(1초)]"]
    assert G.OFFLINE_HINT in text
    assert G.OFFLINE_HINT not in G.with_evidence("ENOTCACHED", dict(isolated, network=True), True)
    assert G.OFFLINE_HINT not in G.with_evidence("ENOTCACHED", isolated, False)


@posix_only
def test_places_outside_the_home_that_its_links_and_the_tools_reach_are_not_written(tmp_path):
    """A link in the home (dotfiles on another disk, a tool folder moved away) and the user's caches
    the tools read or are copied from: where they really are is kept from being written too (X1·X2)."""
    home, away = tmp_path / "home", tmp_path / "away"
    (home / ".config").mkdir(parents=True)
    (away / "nvim").mkdir(parents=True)
    (away / "gradle").mkdir()
    (away / "uv").mkdir()
    (home / ".config" / "nvim").symlink_to(away / "nvim")
    (home / ".gradle").symlink_to(away / "gradle")
    s = spec(tmp_path, environ={"UV_CACHE_DIR": str(away / "uv"), "PATH": ""})
    for place in ("nvim", "gradle", "uv"):
        assert str((away / place).resolve()) in s.protected_write, place
    assert str(away.resolve()) in s.pinned  # and the folder above them stays in place


def test_a_temporary_folder_in_the_home_is_reopened_only_without_a_link_on_its_way(tmp_path):
    home = tmp_path / "home"
    (home / "tmp").mkdir(parents=True)
    real = spec(tmp_path, tempdir=str(home / "tmp"))
    assert real.reopen == (str((home / "tmp").resolve()),)
    profile, params = G.darwin_profile(real)
    fixed = next(line for line in profile.splitlines() if '(literal (param "L' in line)
    assert any(params[name] == real.reopen[0] for name in re.findall(r'param "(L\d+)"', fixed))  # not moved away
    (home / "elsewhere").mkdir()
    (home / "t2").symlink_to(home / "elsewhere")
    assert spec(tmp_path, tempdir=str(home / "t2")).reopen == ()  # a link put there would open its target


@posix_only
def test_a_cache_the_command_names_outside_the_home_keeps_the_folder_above_it(tmp_path, monkeypatch):
    # tmp_path is under /tmp on Linux, which the isolation replaces (not protected since T-127):
    # the subject here is the folder kept above a protected one, wherever tmp_path is
    monkeypatch.setattr(G.sandbox_env, "LINUX_PRIVATE", ())
    (tmp_path / "shared" / "cargo").mkdir(parents=True)
    s = spec(tmp_path, passwd_home=tmp_path / "home")
    kept, _, _ = G._with_cache(s, {"CARGO_HOME": str(tmp_path / "shared" / "cargo")})
    assert str((tmp_path / "shared" / "cargo").resolve()) in kept.protected_write
    assert str((tmp_path / "shared").resolve()) in kept.pinned


@posix_only
def test_a_read_only_scan_binds_nothing_writable(tmp_path):
    """The scanner of a staged copy writes nowhere (T-63): folders kept in place for the other
    commands are not bound again for it (H-1)."""
    (tmp_path / "home" / ".config" / "git").mkdir(parents=True)
    base = spec(tmp_path)
    assert base.pinned  # what the other commands keep in place
    scan = dataclasses.replace(base, read_only=True, writable=(), protected_write=())
    ops = [m[0] for m in _mounts(G.bwrap_args(scan, environ={}, uid=None))]
    assert not [op for op in ops if op in ("--bind", "--bind-try", "--dev-bind")], ops


def test_the_policy_of_a_real_scan_copy_is_read_only(tmp_path):
    """Made on every system, before a sandbox tool is looked for."""
    from agent_dev.adapters import scan_staging, security_scan

    with scan_staging.staging() as (staged, _home):
        real = security_scan._spec(None, staged.root.parent)
        assert real.read_only and real.pinned == () and real.refused == "" and real.readable
        if os.name == "nt":
            return  # bwrap arguments are POSIX paths
        ops = [m[0] for m in _mounts(G.bwrap_args(real, environ={}, uid=None))]
        assert not [op for op in ops if op in ("--bind", "--bind-try", "--dev-bind")], ops  # the copy read-only too


def test_a_protected_place_inside_a_reopened_temporary_folder_stays_protected(tmp_path):
    home = tmp_path / "home"
    (home / "tmp" / "checks").mkdir(parents=True)
    s = G.Spec.from_json(G.with_write_blocked(spec(tmp_path, tempdir=str(home / "tmp")).to_json(), home / "tmp" / "checks"))
    profile, params = G.darwin_profile(s)
    lines = profile.splitlines()
    allow = next(i for i, line in enumerate(lines) if line.startswith("(allow file-read-data file-write*"))
    again = next(i for i, line in enumerate(lines) if '(param "K' in line)
    assert again > allow and str((home / "tmp" / "checks").resolve()) in params.values()


def test_a_changed_worktree_without_a_sandbox_tool_runs_as_preferred(tmp_path, monkeypatch):
    tool(monkeypatch, None, "없음")
    refused = G.Spec(mode="prefer", refused="x")
    assert G.wrap(["/bin/echo"], refused, env={}, cwd=tmp_path).isolation["state"] == "unavailable"
    G.require_available(refused)  # nothing to refuse: it runs unisolated as 'prefer' says
    with pytest.raises(G.SandboxUnavailable):
        G.require_available(dataclasses.replace(refused, mode="require"))


def test_a_cache_that_cannot_be_made_says_so(tmp_path, monkeypatch):
    tool(monkeypatch, "sandbox-exec")
    from agent_dev.adapters import sandbox_env

    monkeypatch.setattr(sandbox_env, "prepare", lambda *a, **k: (f"{sandbox_env.PREPARE_FAILED}: 공간 없음", ""))
    with pytest.raises(G.SandboxUnavailable, match="준비하지 못해"):
        G.wrap([sys.executable], spec(tmp_path), env={"PATH": os.path.dirname(sys.executable)}, cwd=tmp_path)
    monkeypatch.setattr(sandbox_env, "prepare", lambda *a, **k: ("gradle/x", ""))
    with pytest.raises(G.SandboxUnavailable, match="처음 만든 상태와 달라"):
        G.wrap([sys.executable], spec(tmp_path), env={"PATH": os.path.dirname(sys.executable)}, cwd=tmp_path)


def test_a_cache_folder_replaced_by_a_link_points_at_clearing_the_cache(tmp_path, monkeypatch):
    tool(monkeypatch, "sandbox-exec")
    s = spec(tmp_path)
    os.makedirs(os.path.dirname(s.cache), exist_ok=True)
    (tmp_path / "elsewhere").mkdir()
    os.symlink(tmp_path / "elsewhere", s.cache)
    with pytest.raises(G.SandboxUnavailable, match="격리 캐시를 비운 뒤"):
        G.wrap([sys.executable], spec(tmp_path), env={"PATH": os.path.dirname(sys.executable)}, cwd=tmp_path)


def test_a_tasks_commands_look_at_the_homes_links_once(tmp_path, monkeypatch):
    from agent_dev.adapters import sandbox_env

    calls = []
    real = sandbox_env.outbound
    monkeypatch.setattr(sandbox_env, "outbound", lambda *a, **k: calls.append(1) or real(*a, **k))
    maker = G.spec_maker(None, None, {"verification": {"sandbox": "prefer"}}, {})
    maker(False, 10)
    maker(True, 20)
    assert calls == [1]


@posix_only
def test_a_link_on_the_way_outside_the_home_stays_in_place(tmp_path):
    """~/.gradle -> data/lnk -> data/real: the link in between could be replaced to point the tools'
    writes elsewhere, so it is kept in place too, not only where it ends (Z1)."""
    data = tmp_path / "data"
    (data / "real").mkdir(parents=True)
    (data / "lnk").symlink_to(data / "real")
    (data / "real2").mkdir()
    (data / "lnk2").symlink_to(data / "real2")
    (tmp_path / "home" / ".config").mkdir(parents=True)
    (tmp_path / "home" / ".gradle").symlink_to(data / "lnk")  # a tool's own place
    (tmp_path / "home" / ".config" / "nvim").symlink_to(data / "lnk2")  # found by looking at the home
    s = spec(tmp_path)
    for name in ("real", "real2"):
        assert str((data / name).resolve()) in s.protected_write
    for name in ("lnk", "lnk2"):
        assert str(data.resolve() / name) in s.pinned


def test_the_check_server_names_a_changed_cache_before_running(tmp_path, monkeypatch):
    from agent_dev.adapters import check_server

    tool(monkeypatch, "sandbox-exec")
    s = dataclasses.replace(spec(tmp_path), refused=f"{spec(tmp_path).cache}: 경로에 링크가 있음")
    checks = {"unit": {"name": "unit", "command": ["/bin/echo"], "cwd": str(tmp_path), "timeout": 5, "sandbox": s.to_json()}}
    call = {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": check_server.TOOL, "arguments": {"gate": "unit"}}}
    answer = check_server.handle(call, checks, {"calls": 0, "max_calls": 1})["result"]
    assert answer["isError"] is True and "격리 캐시를 비운 뒤" in answer["content"][0]["text"]


def test_relative_links_with_dots_are_kept_in_place_by_their_real_path(tmp_path):
    """~/.m2 -> ../d2/m2link (how dotfile managers link): the link on the way is pinned by the path
    the sandbox matches, not by one with .. in it (Z1a)."""
    (tmp_path / "d2" / "real").mkdir(parents=True)
    (tmp_path / "d2" / "m2link").symlink_to(tmp_path / "d2" / "real")
    (tmp_path / "home").mkdir()
    (tmp_path / "home" / ".m2").symlink_to(Path("..") / "d2" / "m2link")
    s = spec(tmp_path)
    assert str(tmp_path.resolve() / "d2" / "m2link") in s.pinned
    assert not [p for p in s.pinned if "/../" in p or p.endswith("/..")]


@posix_only
def test_bwrap_keeps_a_link_on_the_way_by_its_folder(tmp_path):
    # Not beside the repository (already read-only there), nor in /tmp (Linux makes its own there).
    with tempfile.TemporaryDirectory(dir=HOST_SHARED) as made:
        data = Path(made)
        (data / "real").mkdir(parents=True)
        (data / "lnk").symlink_to(data / "real")
        (tmp_path / "home").mkdir()
        (tmp_path / "home" / ".gradle").symlink_to(data / "lnk")
        (tmp_path / "wt" / "T" / "src").mkdir(parents=True)
        args = G.bwrap_args(spec(tmp_path), environ={}, uid=None)
        folder = str(data.resolve())
        assert ("--ro-bind-try", folder, folder) in _mounts(args)  # the link in it cannot be replaced (Z1b)
        assert_no_mount_covers_an_earlier_one(args)


def test_bwrap_never_makes_the_folder_of_a_worktree_read_only_for_a_link_in_it(tmp_path):
    work = tmp_path.parent / f"{tmp_path.name}-work"
    (work / "real").mkdir(parents=True)
    (work / "lnk").symlink_to(work / "real")
    (work / "wt").mkdir()
    (tmp_path / "home").mkdir()
    (tmp_path / "home" / ".gradle").symlink_to(work / "lnk")
    s = dataclasses.replace(spec(tmp_path), writable=(str((work / "wt").resolve()),))
    folder = str(work.resolve())
    assert ("--ro-bind-try", folder, folder) not in _mounts(G.bwrap_args(s, environ={}, uid=None))


def test_a_link_loop_does_not_stop_every_command(tmp_path):
    (tmp_path / "loop").mkdir()
    (tmp_path / "loop" / "a").symlink_to(tmp_path / "loop" / "b")
    (tmp_path / "loop" / "b").symlink_to(tmp_path / "loop" / "a")
    (tmp_path / "home").mkdir()
    (tmp_path / "home" / ".cargo").symlink_to(tmp_path / "loop" / "a")
    assert spec(tmp_path).mode == "prefer"  # made, not stopped by an error (W-3)


@posix_only  # used on macOS only (§11), but plain POSIX code: checked on Linux too so its coverage holds there
def test_the_projects_temporary_folder_is_made_checked_and_made_again(tmp_path):
    root, state = tmp_path / "drs", tmp_path / "state" / "k.tmp.json"
    folder = root / "k"
    assert I.prepare_tmp(str(root), str(folder), state) == "" and oct(folder.stat().st_mode)[-3:] == "700"
    assert I.prepare_tmp(str(root), str(folder), state) == ""
    folder.rmdir()  # cleaned away by the system: made again
    assert I.prepare_tmp(str(root), str(folder), state) == ""
    folder.rename(tmp_path / "kept-away")  # kept, so the new folder cannot reuse its inode
    folder.mkdir(mode=0o700)
    (folder / "planted").write_text("x", encoding="utf-8")  # not the one made, and not empty
    assert "처음 만든 상태와 다름" in I.prepare_tmp(str(root), str(folder), state)
    os.chmod(folder, 0o755)
    assert "권한" in I.prepare_tmp(str(root), str(folder), state)
    (tmp_path / "away").mkdir()
    link = tmp_path / "drs2"
    link.symlink_to(tmp_path / "away")
    assert I.prepare_tmp(str(link), str(link / "k"), state) != ""


def test_temporary_files_and_java_go_to_the_projects_folder_only_when_it_is_safe_to_say_so():
    values = I.darwin_env("/private/tmp/drs-1/k", {"JAVA_TOOL_OPTIONS": "-Xmx1g"})
    assert values["TMPDIR"] == values["MAC_CHROMIUM_TMPDIR"] == "/private/tmp/drs-1/k"
    assert values["JAVA_TOOL_OPTIONS"] == "-Xmx1g -Djava.io.tmpdir=/private/tmp/drs-1/k"
    assert I.darwin_env("/private/tmp/drs-1/k", {})["JAVA_TOOL_OPTIONS"] == "-Djava.io.tmpdir=/private/tmp/drs-1/k"
    assert I.darwin_env("", {}) == {} and I.darwin_env("/a b/k", {}) == {}  # never an empty or split value


def test_no_jvm_attach_socket_is_made_or_reached(tmp_path):
    """T-120: a JVM's attach socket name cannot tell this command's JVM from one outside (an agent
    loaded into a JVM outside the isolation, measured): no rule names it any more."""
    s = dataclasses.replace(spec(tmp_path), user_tmp="/private/var/folders/a/b", tmp_root="/private/tmp/drs-1")
    profile, params = G.darwin_profile(s)
    named = [n for n, v in params.items() if "java_pid" in v]
    assert named == ["JVM0", "JVM1"] and re.match(params["JVM0"], "/private/var/folders/xy/zz/T/.java_pid12.tmp")
    assert re.match(params["JVM1"], "/private/var/folders/a/b/T/.attach_pid3")  # this user's folder, as known
    rules = [line for line in profile.splitlines() if '(param "JVM0")' in line]
    assert rules == ['(deny file-write* (regex (param "JVM0") (param "JVM1")))']  # only ever denied, never allowed or reached
    assert not re.match(params["JVM0"], "/private/var/folders/xy/zz/T/other.sock")


def test_nothing_is_written_in_the_users_clone_folder(tmp_path):
    """T-206: after every folder opened again, whether the user's folders are known or not."""
    known = dataclasses.replace(spec(tmp_path), user_tmp="/private/var/folders/a/b")
    for made, patterns in ((known, 2), (dataclasses.replace(known, user_tmp=""), 1)):
        profile, params = G.darwin_profile(made)
        lines = profile.splitlines()
        (rule,) = [i for i, line in enumerate(lines) if '"CLONES' in line]
        assert lines[rule].startswith("(deny file-write* file-write-data (regex ") and lines[rule].count("param") == patterns
        assert rule > max(i for i, line in enumerate(lines) if line.startswith("(allow file") and "file-write*" in line)
        for path, denied in (("X", True), ("X/com.google.Chrome.code_sign_clone/c/MacOS/x", True), ("T/x", False), ("Xy", False)):
            assert bool(re.match(params["CLONES0"], f"/private/var/folders/a/b/{path}")) is denied, path
    view = V.write_view(known, platform="darwin")
    assert view("/private/var/folders/a/b/X/c", FILE, CONTENT) and not view("/private/var/folders/a/b/T/c", FILE, CONTENT)
    assert "CLONES" not in G.darwin_profile(dataclasses.replace(known, read_only=True))[0]


def test_the_macos_profile_reaches_out_only_where_planned(tmp_path):
    s = dataclasses.replace(spec(tmp_path), user_tmp="/private/var/folders/a/b", tmp_root="/private/tmp/drs-1",
                            tmp="/private/tmp/drs-1/k")  # fmt: skip
    profile, params = G.darwin_profile(s)
    lines = profile.splitlines()
    head = lines[2:5]
    assert head[0] == "(deny file-write* (vnode-type DIRECTORY))" and head[2] == "(deny file-write* (vnode-type SOCKET))"
    assert "(vnode-type DIRECTORY)" in head[1] and params["UT0"] == "/private/var/folders/a/b"
    reopen = next(i for i, line in enumerate(lines) if line.startswith("(allow file-read-data file-write*"))
    assert all(i < reopen for i, line in enumerate(lines) if "(param \"DRS" in line or "(param \"UTR" in line)
    assert params[re.findall(r'param "(T\d+)"', lines[reopen])[-1]] == s.tmp  # opened again, last
    for rule in ("(deny signal)", "(allow signal (target same-sandbox))", "(allow signal (signal-number 0))",
                 "(deny file-mount)", "(deny lsopen)", "(deny appleevent-send)", "(deny job-creation)",
                 '(deny mach-lookup (global-name "com.apple.pasteboard.1"))', "(deny network-outbound (remote unix-socket))",
                 '(deny network-outbound (remote ip "*:9229"))'):  # fmt: skip
        assert rule in lines, rule
    online = G.darwin_profile(dataclasses.replace(s, network=True))[0]
    assert '(deny network-outbound (remote ip "*:9229"))' in online  # debugging ports for every command
    for profile in (lines, online.splitlines(), G.darwin_profile(dataclasses.replace(s, read_only=True))[0].splitlines(),
                    G.darwin_profile(dataclasses.replace(s, cache_only=True))[0].splitlines()):  # fmt: skip
        assert profile[-2:] == list(I.PROCESS_INFO)  # other processes, last for every profile (T-195)
    assert "(target same-sandbox)" in I.PROCESS_INFO[0] and "(target self)" in I.PROCESS_INFO[0]
    assert I.PROCESS_INFO[1] == '(deny sysctl-read (sysctl-name-prefix "kern.procargs"))'


def test_bwrap_gives_the_command_its_own_tmp_shared_memory_and_ipc_and_hides_system_sockets(tmp_path, monkeypatch):
    (tmp_path / "wt" / "T" / "src").mkdir(parents=True)
    (tmp_path / "run").mkdir()
    bus = (tmp_path / "run" / "system_bus_socket").resolve()
    bus.write_text("", encoding="utf-8")
    (tmp_path / "var-run").symlink_to(tmp_path / "run")  # /var/run -> /run on Ubuntu (public CI)
    monkeypatch.setattr(I, "LINUX_SOCKETS", (str(bus), str(tmp_path / "var-run" / "system_bus_socket")))
    args = G.bwrap_args(spec(tmp_path), environ={}, uid=None)
    hidden = [m for m in _mounts(args) if m[1:] == ("/dev/null", str(bus))]
    assert len(hidden) == 1  # by its real place, once: bwrap cannot make parents through the link
    assert not any("var-run" in (part or "") for m in _mounts(args) for part in m)
    start = args.index("/proc") + 1
    assert args[start:start + 8] == ["--unshare-ipc", "--tmpfs", "/tmp", "--tmpfs", "/dev/shm", "--setenv", "TMPDIR", "/tmp"]
    assert ("--ro-bind-try", "/dev/null", str(bus)) in _mounts(args)
    worktree = str((tmp_path / "wt/T/src").resolve())
    assert ("--bind-try", worktree, worktree) in _mounts(args)  # a worktree under /tmp is bound again on top
    scan = G.bwrap_args(dataclasses.replace(spec(tmp_path), read_only=True), environ={}, uid=None)
    assert "--unshare-ipc" in scan and "/dev/shm" not in scan
    assert ("--ro-bind-try", "/dev/null", str(bus)) in _mounts(scan)  # the scanner does not reach them either


@posix_only
def test_files_that_let_a_reader_run_code_elsewhere_are_not_read(tmp_path):
    s = dataclasses.replace(spec(tmp_path, user_tmp="/private/var/folders/a/b"))
    home = (tmp_path / "home").resolve()
    for place in (".gradle/daemon", ".local/share/jupyter/runtime", ".1password"):
        assert str(home / place) in s.protected_read, place
    assert "/private/var/folders/a/b/T/gemini/ide" in s.protected_read


def test_every_debugging_port_is_closed_for_every_command(tmp_path):
    for network in (False, True):
        lines = G.darwin_profile(spec(tmp_path, network=network))[0].splitlines()
        for port in I.DEBUG_PORTS:
            assert f'(deny network-outbound (remote ip "*:{port}"))' in lines, (network, port)


def test_the_temporary_folder_settings_are_macos_only_and_keep_a_worktree_tmpdir(monkeypatch, tmp_path):
    monkeypatch.setattr(I.sys, "platform", "linux")
    assert I.tmp_root({I.TMP_OVERRIDE: str(tmp_path)}) == ""  # Linux: its own /tmp in the sandbox
    kept = I.darwin_env("/private/tmp/drs-1/k", {"TMPDIR": str(tmp_path / "wt" / "tmp")}, keep=(str(tmp_path / "wt"),))
    assert "TMPDIR" not in kept and kept["MAC_CHROMIUM_TMPDIR"] == "/private/tmp/drs-1/k"
    monkeypatch.setattr(I.sys, "platform", "darwin")
    if hasattr(os, "getuid"):
        assert I.tmp_root({I.TMP_OVERRIDE: str(tmp_path)}) == os.path.realpath(tmp_path)
        assert I.tmp_root({}) == f"/private/tmp/drs-{os.getuid()}"


def test_a_read_only_scanner_gets_no_temporary_folder_rules_and_reaches_nothing(tmp_path):
    s = dataclasses.replace(spec(tmp_path), user_tmp="/private/var/folders/a/b", tmp_root="/private/tmp/drs-1",
                            tmp="/private/tmp/drs-1/k", read_only=True)  # fmt: skip
    group = lambda prefix, paths, kind="subpath": f"({prefix} {kind} {' '.join(paths)})"
    assert I.darwin_head(s, group, opened=True) == ["(deny file-write* (vnode-type SOCKET))"]
    assert I.darwin_before_reopen(s, group) == []
    tail = I.darwin_tail(s, group)
    assert "(deny network-outbound (remote unix-socket))" in tail and "(deny network-outbound (remote ip))" in tail
    assert not [line for line in tail if line.startswith(("(allow network-outbound", "(allow file-write"))]
    writable = dataclasses.replace(s, read_only=False)
    reopen = I.darwin_before_reopen(writable, group)
    assert reopen[0].startswith("(deny file-write* (regex") and "java_pid" in reopen[0]  # no JVM attach name made (T-120)
    assert reopen[1].startswith("(deny file-read-data file-write* (DRS") and "(UTR literal" in reopen[-1]
    places = I.key_places("/h")
    assert places[: len(I.KEY_PLACES)] == [os.path.join(os.path.realpath("/h"), place) for place in I.KEY_PLACES]
    assert str(user_places.launch_root()) in places  # the screens' launch keys, whatever HOME is (T-182)
    assert I.key_places("/h", "/u")[-1] == os.path.join("/u", "T", "gemini", "ide")
    bare = dataclasses.replace(writable, user_tmp="", tmp_root="")  # neither folder known: only the JVM names denied
    assert [line for line in I.darwin_before_reopen(bare, group) if "java_pid" not in line] == []
    assert I.linux_args(s, lambda *a: None) == ["--unshare-ipc"]  # a scanner: nothing written, not even /tmp


@posix_only
def test_a_temporary_folder_that_cannot_be_checked_or_recorded_is_not_used(tmp_path):
    root, folder = tmp_path / "drs", tmp_path / "drs" / "k"
    blocker = tmp_path / "state-is-a-file"
    blocker.write_text("x", encoding="utf-8")
    assert "준비하지 못함" in I.prepare_tmp(str(root), str(folder), blocker / "k.tmp.json")
    assert I._recently_made(str(tmp_path / "missing")) is True  # unreadable: treated as put there by someone
    folder.mkdir(parents=True)  # the record's folder is checked first now (T-111): nothing made before it
    assert I._recently_made(str(folder)) is False


OUT = "observations.json"


def _observe_run(tmp_path, hexname="a" * 16):
    """cli/pytest-observe/<hex>/{plugin/,observations.json} under the spec helper's management folder."""
    run = tmp_path / "mgmt" / "cli" / "pytest-observe" / hexname
    (run / "plugin").mkdir(parents=True, exist_ok=True)
    (run / OUT).touch()
    for place in (run.parent, run, run / "plugin"):
        place.chmod(0o700)
    (run / OUT).chmod(0o600)
    (tmp_path / "wt" / "T" / "src").mkdir(parents=True, exist_ok=True)
    return run


def test_observe_puts_the_plugin_and_its_output_in_the_cli_folder_and_removes_them(tmp_path, monkeypatch):
    """T-159: not the temporary folder a role or another task's Codex may write; the places
    to open again come with it (never found again from the environment)."""

    from agent_dev.adapters.pytest_attestation import observe
    from agent_dev.core.cli_home import app_home

    monkeypatch.setattr(tempfile, "tempdir", str(tmp_path / "inside"))  # a temporary folder in the project: no matter now
    command = [sys.executable, "-m", "pytest", "-q"]
    with observe(command, {"PATH": os.path.dirname(sys.executable)}, tmp_path, tmp_path) as (env, _read, places):
        plugin, out = Path(places["readable"][0]), Path(places["writable_again"][0])
        assert plugin.parent == out.parent and plugin.parent.parent == app_home() / "cli" / "pytest-observe"
        assert env["PYTHONPATH"].split(os.pathsep)[0] == str(plugin) and (plugin.name, out.name) == ("plugin", OUT)
        (file,) = plugin.iterdir()
        assert out.is_file() and out.stat().st_size == 0  # made by DevRoster: the gate writes its content only
        if os.name != "nt":
            assert stat.S_IMODE(os.stat(plugin).st_mode) == 0o700
            assert {stat.S_IMODE(os.stat(p).st_mode) for p in (file, out)} == {0o600}
        assert repr(str(out)) in file.read_text(encoding="utf-8")
    assert not plugin.parent.exists()
    elsewhere = {"PATH": os.path.dirname(sys.executable), "PYTHONPATH": str(plugin), "PYTEST_PLUGINS": file.stem}
    with observe([sys.executable, "-m", "unittest"], elsewhere, tmp_path, tmp_path) as (env, _read, places):
        assert places == {} and env is elsewhere  # another run's folder named in the environment opens nothing
    with observe(command, {"PATH": os.path.dirname(sys.executable)}, app_home(), app_home()) as (env, _read, places):
        assert places == {}  # the CLI folder inside the project: not observed



@posix_only
def test_the_plugin_never_writes_its_observations_through_a_link_put_in_their_place(tmp_path):
    """Without isolation too: the file DevRoster made is written in place, never a link's target."""
    from agent_dev.adapters.pytest_attestation import observe

    (tmp_path / "test_one.py").write_text("def test_one():\n    pass\n", encoding="utf-8")
    target = tmp_path / "target.txt"
    target.write_text("unchanged", encoding="utf-8")
    command = [sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", "test_one.py"]
    plain = {"PATH": os.path.dirname(sys.executable), "PYTEST_DISABLE_PLUGIN_AUTOLOAD": "1"}
    with observe(command, plain, tmp_path, tmp_path) as (env, read, places):
        out = Path(places["writable_again"][0])
        out.unlink()
        out.symlink_to(target)
        done = subprocess.run(command, cwd=tmp_path, env=env, capture_output=True, text=True, timeout=120, check=False)
        assert read(done.returncode) is None and target.read_text(encoding="utf-8") == "unchanged", done.stdout

@posix_only
def test_only_a_gate_reads_its_plugin_and_writes_its_output_in_the_cli_folder(tmp_path):
    run = _observe_run(tmp_path)
    plugin, out = str((run / "plugin").resolve()), str((run / OUT).resolve())
    ok = spec(tmp_path, kind="gate", readable=[run / "plugin"], writable_again=[run / OUT])
    assert ok.readable == (plugin,) and ok.writable_again == (out,) and ok.refused == ""
    for kind in ("scan", "hook", "check", "cli", "mcp", "preview"):
        made = spec(tmp_path, kind=kind, readable=[run / "plugin"], writable_again=[run / OUT])
        assert made.writable_again == () and made.refused, kind
    assert spec(tmp_path, kind="gate", readable=[run / "plugin"]).writable_again == ()  # only what is asked
    assert "같은 실행의 plugin" in spec(tmp_path, kind="gate", writable_again=[run / OUT]).refused
    other = _observe_run(tmp_path, "b" * 16)
    assert "같은 실행의 plugin" in spec(tmp_path, kind="gate", readable=[other / "plugin"], writable_again=[run / OUT]).refused
    cli = tmp_path / "mgmt" / "cli"
    for place in (run, run / "plugin", run / "out", run.parent, cli, cli / "scan" / ("c" * 16),
                  cli / "claude" / "pytest-observe" / ("d" * 16) / OUT, tmp_path / "elsewhere",
                  run.parent / ("e" * 15) / OUT, run.parent / ("F" * 16) / OUT):  # fmt: skip
        place.mkdir(parents=True, exist_ok=True)
        made = spec(tmp_path, kind="gate", readable=[run / "plugin"], writable_again=[place])
        assert made.writable_again == () and "DevRoster CLI 실행 폴더가 아님" in made.refused, place
    same = spec(tmp_path, kind="gate", readable=[run / OUT], writable_again=[run / OUT])
    assert same.writable_again == () and same.refused  # read and written at once: never


@posix_only
def test_an_observation_output_with_a_protected_or_opened_place_in_it_is_refused(tmp_path, monkeypatch):
    """Nothing DevRoster protects or opens otherwise is (or lies in) the output written again."""
    from agent_dev.adapters import sandbox_env, sandbox_overlap

    run = _observe_run(tmp_path)
    out = run / OUT
    base = {"kind": "gate", "readable": [run / "plugin"], "writable_again": [out]}
    for extra in ({"environ": {sandbox_env.CACHE_OVERRIDE: str(out)}},  # the cache's locks: never read
                  {"db_path": out / "state.sqlite3"}, {"extra_write": [out]}):  # never written
        made = spec(tmp_path, **base, **extra)
        # the cache inside the protected CLI folder is refused before (T-197: a cache in a protected place)
        assert made.writable_again == () and ("보호 위치와 겹침" in made.refused or "작업 폴더·캐시와 겹침" in made.refused), extra
    made = spec(tmp_path, **base)
    assert made.writable_again and dataclasses.replace(made, cache_only=True).writable_again == ()  # MCP: its cache only
    monkeypatch.setitem(sandbox_overlap.CLI_RUN_READ, "gate", ("pytest-observe", ""))  # the whole run folder read
    made = spec(tmp_path, kind="gate", readable=[run], writable_again=[out])
    assert made.writable_again == () and "다른 여는 위치와 겹침" in made.refused


@posix_only
def test_a_link_or_a_place_others_may_write_on_the_observation_file_s_way_is_refused(tmp_path):
    run = _observe_run(tmp_path)
    away = tmp_path / "away"
    away.mkdir()
    (away / OUT).touch()
    asked = {"kind": "gate", "readable": [run / "plugin"], "writable_again": [run / OUT]}
    for step, why in ((run / OUT, "링크가 하나뿐인 일반 파일이 아님"), (run / "plugin", "실제 폴더가 아님")):
        moved = step.with_name(step.name + ".real")
        step.rename(moved)
        step.symlink_to(away / step.name if step.name == OUT else away, target_is_directory=step.name != OUT)
        try:
            made = spec(tmp_path, **asked)
            assert made.writable_again == () and why in made.refused, step
        finally:
            step.unlink()
            moved.rename(step)
    os.link(run / OUT, tmp_path / "second-name")  # changed from outside through another name
    try:
        assert "링크가 하나뿐인 일반 파일이 아님" in spec(tmp_path, **asked).refused
    finally:
        (tmp_path / "second-name").unlink()
    (run / OUT).unlink()
    os.mkfifo(run / OUT)
    try:
        assert "링크가 하나뿐인 일반 파일이 아님" in spec(tmp_path, **asked).refused
    finally:
        (run / OUT).unlink()
        (run / OUT).touch()
    for step in (run.parent, run, run / OUT):
        before = stat.S_IMODE(os.stat(step).st_mode)
        step.chmod(before | 0o020)
        try:
            made = spec(tmp_path, **asked)
            assert made.writable_again == () and "다른 사용자가 쓸 수 있거나" in made.refused, step
        finally:
            step.chmod(before)
    # The management folder reached through a link is fine: compared as its real path.
    (tmp_path / "via").symlink_to(tmp_path, target_is_directory=True)
    linked = G.spec_for({"verification": {"sandbox": "prefer"}}, bindings={}, home=tmp_path / "home",
                        management=tmp_path / "via" / "mgmt", default_home=tmp_path / "defhome", kind="gate",
                        readable=[run / "plugin"], writable_again=[run / OUT])  # fmt: skip
    assert linked.writable_again == (str((run / OUT).resolve()),) and linked.refused == ""


@posix_only
def test_the_observation_file_is_opened_after_every_denial_and_for_its_content_only(tmp_path):
    run = _observe_run(tmp_path)
    made = spec(tmp_path, kind="gate", readable=[run / "plugin"], writable_again=[run / OUT])
    out = made.writable_again[0]
    profile, params = G.darwin_profile(made)
    lines = profile.splitlines()
    names = {k for k, v in params.items() if v == out}
    assert {n[:2] for n in names} == {"WA", "WX"}
    (allow,) = [i for i, line in enumerate(lines) if any(f'"{n}"' in line for n in names if n.startswith("WA"))]
    assert lines[allow].startswith("(allow file-read* file-read-data file-write-data (literal ")  # no other write
    (link,) = [i for i, line in enumerate(lines) if any(f'"{n}"' in line for n in names if n.startswith("WX"))]
    assert lines[link].startswith("(deny file-link (literal ")
    denials = [i for i, line in enumerate(lines) if line.startswith(("(deny file-read* file-read-data file-write*", "(deny file-write*")) and '"CLONES' not in line]
    assert denials and allow > max(denials)  # the CLI folder's denial comes first, this allow wins
    assert not any(k.startswith(("WA", "WX")) for k in G.darwin_profile(dataclasses.replace(made, read_only=True))[1])
    args = G.bwrap_args(made, environ={}, uid=None)
    cli = str((tmp_path / "mgmt" / "cli").resolve())
    triples = list(zip(args, args[1:], args[2:]))
    order = [t for t in triples if t[0] in ("--tmpfs", "--ro-bind", "--bind") and t[1] in (cli, made.readable[0], out)]
    assert [o[:2] for o in order] == [("--tmpfs", cli), ("--ro-bind", made.readable[0]), ("--bind", out)]  # deeper than the hidden folder
    assert order[1][2] == made.readable[0] and order[2][2] == out  # required binds (no -try)
    plain = G.bwrap_args(dataclasses.replace(made, read_only=True), environ={}, uid=None)
    assert ("--bind", out, out) not in list(zip(plain, plain[1:], plain[2:]))  # read only: nothing written


# --- T-73 1a: an AI CLI's own home (no caller yet) ---------------------------------------------


def _cli(tmp_path):
    mgmt = tmp_path / "mgmt"
    claude, codex, skills = mgmt / "cli" / "claude", mgmt / "cli" / "codex", mgmt / "skills"
    for folder in (claude, codex, skills):
        folder.mkdir(parents=True)
    (claude / "settings.json").write_text("{}", encoding="utf-8")
    (skills / "SKILL.md").write_text("x", encoding="utf-8")
    return claude, codex, skills


def test_a_gate_spec_gets_no_cli_home_and_its_rules_are_unchanged(tmp_path):
    claude, _, skills = _cli(tmp_path)
    gate = spec(tmp_path)
    assert gate.app_home == "" and gate.app_kept == () and gate.readable == ()
    _, params = G.darwin_profile(gate)
    assert not any(name.startswith(("A", "AK", "AL", "RD")) for name in params), params
    assert all(op != "--bind-try" or not d.startswith(str((tmp_path / "mgmt").resolve())) for op, _, d in _mounts(G.bwrap_args(gate, environ={}, uid=None)))
    cli = spec(tmp_path, kind="cli", app_home=claude, app_kept=[claude / "settings.json"], readable=[skills])
    assert cli.cpu_seconds is None and G.Spec.from_json(cli.to_json()) == cli
    # The same spec without the CLI fields is the gate spec: nothing else changed for a CLI.
    plain = dataclasses.replace(cli, app_home="", app_kept=(), readable=(), kind="gate", cpu_seconds=gate.cpu_seconds)
    assert plain == gate


def test_only_the_cli_s_own_home_is_opened_again_and_devroster_s_files_in_it_stay_fixed(tmp_path):
    claude, codex, skills = _cli(tmp_path)
    kept = claude / "settings.json"
    s = spec(tmp_path, kind="cli", network=True, app_home=claude, app_kept=[kept], readable=[skills])
    profile, params = G.darwin_profile(s)
    lines = profile.splitlines()
    name = lambda value: next(k for k, v in params.items() if v == str(value))
    deny_cli = next(i for i, line in enumerate(lines) if line.startswith("(deny file-read* file-write*") and f'"{name((tmp_path / "mgmt" / "cli").resolve())}"' in line)
    allow = next(i for i, line in enumerate(lines) if line.startswith("(allow file-read* file-read-data file-write*") and f'"{name(claude.resolve())}"' in line)
    keep = next(i for i, line in enumerate(lines) if line.startswith("(deny file-write*") and f'"{name(kept.resolve())}"' in line)
    read = next(i for i, line in enumerate(lines) if line.startswith("(allow file-read* ") and f'"{name(skills.resolve())}"' in line)
    assert deny_cli < allow < keep and deny_cli < read  # later rules win
    assert not any(str(codex.resolve()) == v for v in params.values()), "another CLI's home is never named"
    mounts = _mounts(G.bwrap_args(s, environ={}, uid=None))
    order = [d for _, _, d in mounts]
    cli_dir = str((tmp_path / "mgmt" / "cli").resolve())
    assert ("--tmpfs", None, cli_dir) in mounts
    assert order.index(cli_dir) < order.index(str(claude.resolve())) < order.index(str(kept.resolve()))
    assert ("--bind", str(claude.resolve()), str(claude.resolve())) in mounts  # required: gone, it stops
    assert ("--ro-bind", str(kept.resolve()), str(kept.resolve())) in mounts
    assert ("--ro-bind", str(skills.resolve()), str(skills.resolve())) in mounts
    assert str(codex.resolve()) not in order


def test_a_cli_home_elsewhere_is_refused(tmp_path):
    _cli(tmp_path)
    for elsewhere in (tmp_path / "mgmt" / "cli", tmp_path / "home", tmp_path / "mgmt" / "cli" / "claude" / "deeper"):
        elsewhere.mkdir(parents=True, exist_ok=True)
        assert "AI CLI 홈" in spec(tmp_path, kind="cli", app_home=elsewhere).refused, elsewhere


def test_kept_files_and_readable_places_are_checked_before_anything_is_opened(tmp_path):
    claude, codex, skills = _cli(tmp_path)
    (claude / ".gemini").mkdir()
    (claude / ".gemini" / "DEVROSTER-a.md").write_text("x", encoding="utf-8")
    (tmp_path / "mgmt" / "credentials").mkdir()
    (tmp_path / "mgmt" / "credentials" / "key").write_text("K", encoding="utf-8")
    ok = spec(tmp_path, kind="cli", app_home=claude, app_kept=[claude / ".gemini" / "DEVROSTER-a.md"], readable=[skills])
    assert not ok.refused and ok.app_kept == (str((claude / ".gemini" / "DEVROSTER-a.md").resolve()),)
    _, params = G.darwin_profile(ok)
    pinned = {v for k, v in params.items() if k.startswith("AL")}
    assert str((claude / ".gemini").resolve()) in pinned and str(claude.resolve()) in pinned  # not moved away and back
    gemini = str((claude / ".gemini").resolve())
    order = [d for _, _, d in _mounts(G.bwrap_args(ok, environ={}, uid=None))]
    assert ("--bind", gemini, gemini) in _mounts(G.bwrap_args(ok, environ={}, uid=None))  # Linux: a mount point
    assert order.index(str(claude.resolve())) < order.index(gemini) < order.index(ok.app_kept[0])
    lines = G.darwin_profile(ok)[0].splitlines()
    above = {v for k, v in G.darwin_profile(ok)[1].items() if k.startswith("RP")}
    assert {str(skills.resolve()), str(skills.resolve().parent), str(tmp_path.resolve())} <= above  # not moved away and back
    written = next(i for i, line in enumerate(lines) if line.startswith("(deny file-write*") and '(param "RW0")' in line)
    assert written > next(i for i, line in enumerate(lines) if '(param "RD0")' in line)  # readable never written
    # A readable place never overlaps what is written: inside it could be moved away and back,
    # around it a deeper bind would write it again.
    for place in (claude / ".gemini", claude):  # inside DevRoster's CLI folder: a protected place too
        assert "위치와 겹침" in spec(tmp_path, kind="cli", app_home=claude, readable=[place]).refused, place
    worktree = tmp_path / "wt" / "T" / "src"
    worktree.mkdir(parents=True, exist_ok=True)
    for place in (worktree, tmp_path / "wt"):
        assert "쓰는 위치와 겹침" in spec(tmp_path, kind="cli", app_home=claude, readable=[place]).refused, place
    assert "위치가 없음" in spec(tmp_path, kind="cli", app_home=claude, readable=[tmp_path / "nowhere"]).refused
    (claude / "outside-link").symlink_to(tmp_path / "mgmt" / "credentials")
    (claude / "linked-key").symlink_to(tmp_path / "mgmt" / "credentials" / "key")
    for kept in (tmp_path / "mgmt" / "credentials" / "key",  # outside the home
                 claude / "outside-link" / "key",  # through a link put there
                 claude / "linked-key",  # a link itself
                 claude / "missing.json",  # nothing there
                 claude / ".." / "codex" / "x"):  # fmt: skip
        assert "실제 파일이 아님" in spec(tmp_path, kind="cli", app_home=claude, app_kept=[kept]).refused, kept
    for place in (tmp_path / "mgmt", tmp_path / "mgmt" / "cli", codex, tmp_path / "mgmt" / "credentials", tmp_path / "home"):
        place.mkdir(parents=True, exist_ok=True)
        assert "보호 위치와 겹침" in spec(tmp_path, kind="cli", app_home=claude, readable=[place]).refused, place
    (tmp_path / "mgmt" / "cli" / "alias").symlink_to(codex)  # another CLI's home through a link
    assert "실제 폴더가 아님" in spec(tmp_path, kind="cli", app_home=tmp_path / "mgmt" / "cli" / "alias").refused
    assert "실제 폴더가 아님" in spec(tmp_path, kind="cli", app_home=tmp_path / "mgmt" / "cli" / "gone").refused
    s = spec(tmp_path, kind="cli", app_home=claude)
    assert not s.refused and not any(G.under(p, s.app_home) for p in s.protected_read if p != s.app_home)


def test_a_cli_home_holding_a_protected_place_is_refused(tmp_path):
    from agent_dev.adapters.sandbox_overlap import cli_places

    claude, _, _ = _cli(tmp_path)
    inside = str((claude / "secret").resolve())
    assert "보호 위치가 있음" in cli_places(tmp_path / "mgmt", claude, (), (), (inside,))[3]
    assert cli_places(tmp_path / "mgmt", claude, (), (), (str((tmp_path / "mgmt" / "cli").resolve()),))[3] == ""


def mcp_spec(tmp_path, network=False):
    (tmp_path / "pinned").mkdir(exist_ok=True)
    made = G.spec_for({"verification": {"sandbox": "prefer"}}, bindings={}, home=tmp_path / "home",
                      management=tmp_path / "mgmt", default_home=tmp_path / "defhome", kind="mcp", network=network,
                      cache_anchor=tmp_path / "cfg" / "mcp" / "c1", cache_only=True)  # fmt: skip
    return dataclasses.replace(made, pinned=(str(tmp_path / "pinned"),))


def test_an_mcp_server_profile_denies_every_write_but_its_cache_and_the_network(tmp_path):
    """T-125 1a: every file write denied after the protections, then only the cache, its temporary
    folder and a few devices opened again; no address reached (not localhost), no port served."""
    s = mcp_spec(tmp_path)
    profile, params = G.darwin_profile(s)
    lines = profile.splitlines()
    deny = lines.index("(deny file-write*)")
    opened = next(i for i, line in enumerate(lines) if line.startswith("(allow file-read-data file-write*"))
    assert deny < opened and any("/dev/null" in line for line in lines[deny:opened + 1])
    assert s.cache in params.values() and '(allow network-outbound (remote ip "localhost:*"))' not in profile
    assert "(deny network-inbound)" in profile and "(deny network-outbound (remote ip))" in profile
    allowed = G.darwin_profile(mcp_spec(tmp_path, network=True))[0]
    assert "(deny network-outbound (remote ip))" not in allowed and "(deny network-inbound)" in allowed


def test_an_mcp_server_on_linux_sees_a_read_only_root_and_only_its_cache_bound_writable(tmp_path):
    s = mcp_spec(tmp_path)
    args = G.bwrap_args(s, environ={}, uid=None)
    assert args[args.index("--ro-bind"):args.index("--ro-bind") + 3] == ["--ro-bind", "/", "/"]
    assert ("--dev-bind", "/", "/") not in list(zip(args, args[1:], args[2:])) and "--unshare-net" in args  # the root, not /dev/null (T-150)
    bound = [args[i + 1] for i, part in enumerate(args) if part == "--bind-try"]
    assert s.cache in bound and str(tmp_path / "pinned") not in bound  # a pinned folder is not made writable again
    assert "--unshare-net" not in G.bwrap_args(mcp_spec(tmp_path, network=True), environ={}, uid=None)


def test_an_mcp_server_cache_is_never_filled_from_the_user_s_caches(tmp_path, monkeypatch):
    seen = []
    monkeypatch.setattr(G.sandbox_env, "prepare", lambda cache, home, **kw: seen.append(kw.get("environ")) or ("", ""))
    monkeypatch.setattr(G.sandbox_ipc, "prepare_tmp", lambda *a: "")
    G._with_cache(mcp_spec(tmp_path), {})
    assert seen and seen[0][G.sandbox_env.FILL_SWITCH] == "off"
    G._with_cache(spec(tmp_path), {})
    assert seen[1] is None  # a verification command's cache is filled as before


def test_an_mcp_server_opens_nothing_again_but_its_cache_and_its_own_temporary_folder(tmp_path):
    """T-125 1a (Codex): a temporary folder in the home, a worktree or a CLI home is never written
    again after the global denial, however the spec was made."""
    shared = tmp_path / "home" / "shared-tmp"
    shared.mkdir(parents=True)
    base = {"bindings": {}, "home": tmp_path / "home", "management": tmp_path / "mgmt", "kind": "mcp",
            "default_home": tmp_path / "defhome", "cache_anchor": tmp_path / "cfg" / "mcp" / "c1", "cache_only": True}  # fmt: skip
    s = G.spec_for({"verification": {"sandbox": "prefer"}}, tempdir=shared, **base)
    assert s.writable == () and s.reopen == () and str(shared) not in G.darwin_profile(s)[1].values()
    worktree = {"s": {"worktree": str(tmp_path / "wt"), "path": str(tmp_path / "src")}}
    assert G.spec_for({"verification": {"sandbox": "prefer"}}, **{**base, "bindings": worktree}).refused
    claude = tmp_path / "mgmt" / "cli" / "claude"
    claude.mkdir(parents=True)
    assert G.spec_for({"verification": {"sandbox": "prefer"}}, app_home=claude, app_tool="claude", **base).refused
    made = dataclasses.replace(s, writable=(str(tmp_path / "wt"),), reopen=(str(shared),))
    _, params = G.darwin_profile(made)
    assert str(tmp_path / "wt") not in params.values() and str(shared) not in params.values()
    assert not any(p == str(tmp_path / "wt") for p in G.bwrap_args(made, environ={}, uid=None))


@pytest.mark.parametrize("make", [lambda p: spec(p), lambda p: mcp_spec(p)])
def test_linux_hides_the_cache_root_and_binds_only_this_project_s_cache_again(tmp_path, make):
    """Other projects' caches and the fill copies are not readable inside (T-138)."""
    s = make(tmp_path)
    assert s.cache and s.cache_root
    mounts = _mounts(G.bwrap_args(s, environ={}, uid=None))
    hidden, bound = ("--tmpfs", None, s.cache_root), ("--bind-try", s.cache, s.cache)
    assert hidden in mounts and bound in mounts and mounts.index(hidden) < mounts.index(bound)
    assert not any(dest == s.cache_root for op, _, dest in mounts if op != "--tmpfs")
    params = G.darwin_profile(s)[1]
    assert any(key.startswith("C") and value == s.cache_root for key, value in params.items())  # macOS: contents denied


def test_linux_binds_a_worktree_below_the_cache_root_again(tmp_path):
    """A cache root set above the worktree (DEVROSTER_SANDBOX_CACHE) does not drop the worktree (T-138)."""
    import dataclasses

    s = spec(tmp_path)
    above = os.path.dirname(s.writable[0])
    os.makedirs(s.writable[0], exist_ok=True)
    s = dataclasses.replace(s, cache_root=above, cache=os.path.join(above, "key"))
    mounts = _mounts(G.bwrap_args(s, environ={}, uid=None))
    assert ("--tmpfs", None, above) in mounts and ("--bind-try", s.writable[0], s.writable[0]) in mounts


def test_linux_does_not_bring_back_another_project_s_cache_kept_read_only(tmp_path):
    """A write-protected path inside another project's cache (an approved cache variable pointing
    there) is not bound again over the hidden cache root: the bind would show its contents (T-138)."""
    import dataclasses

    s = spec(tmp_path)
    other = os.path.join(s.cache_root, "otherkey", "npm")
    os.makedirs(other, exist_ok=True)
    s = dataclasses.replace(s, protected_write=(*s.protected_write, other))
    mounts = _mounts(G.bwrap_args(s, environ={}, uid=None))
    assert not any(dest == other for _, _, dest in mounts) and ("--bind-try", s.cache, s.cache) in mounts


def test_linux_leaves_a_cache_root_that_does_not_exist_yet_alone(tmp_path):
    """A read-only scan prepares no cache: a missing root is not a mount point on a read-only root (T-138)."""
    import dataclasses

    s = dataclasses.replace(spec(tmp_path), cache_root=str(tmp_path / "no-cache-yet"), read_only=True)
    assert not any(dest == s.cache_root for _, _, dest in _mounts(G.bwrap_args(s, environ={}, uid=None)))


def test_running_is_opened_again_only_for_this_task_s_folders_under_the_cache_root(tmp_path):
    """T-149: the cache, a worktree or reopened folder inside the root; never the root itself, a
    folder above it, or anything for a read-only scan."""
    import dataclasses

    from agent_dev.adapters.sandbox_ipc import reopened_runs

    s = spec(tmp_path)
    root = s.cache_root
    inside, above = os.path.join(root, "wt"), os.path.dirname(root)
    assert reopened_runs(s) == (s.cache,)
    assert reopened_runs(dataclasses.replace(s, writable=(inside, above), reopen=(root,))) == (s.cache, inside)
    assert reopened_runs(dataclasses.replace(s, writable=(inside,), read_only=True)) == ()


def test_a_missing_user_setting_is_an_empty_file_not_a_refusal(tmp_path):
    """bwrap's --ro-bind is nodev: /dev/null bound there is refused on open, and cargo stops on a
    config it cannot read. A missing setting is /dev/null with device access, read as empty (T-139)."""
    s = spec(tmp_path)
    mounts = _mounts(G.bwrap_args(s, environ={}, uid=None))
    empty = [(op, dest) for op, source, dest in mounts if source == "/dev/null" and dest.startswith(s.cache)]
    assert empty and all(op == "--dev-bind-try" for op, _ in empty), empty


@pytest.mark.skipif(os.name == "nt", reason="links")
def test_a_user_setting_linked_to_dev_null_is_bound_with_device_access(tmp_path):
    """~/.cargo/config.toml -> /dev/null is the same nodev refusal through a link (T-150)."""
    s = spec(tmp_path)
    (tmp_path / "home" / ".cargo").mkdir(parents=True)
    os.symlink(tmp_path / "hop", tmp_path / "home" / ".cargo" / "config.toml")  # through a link outside the home
    os.symlink("/dev/null", tmp_path / "hop")
    mounts = _mounts(G.bwrap_args(s, environ={}, uid=None))
    target = os.path.join(s.cache, "cargo", "config.toml")
    # /dev/null by name: bwrap resolves its sources again, so a link swapped in between would get device access
    assert [(op, source) for op, source, dest in mounts if dest == target] == [("--dev-bind-try", "/dev/null")]


def test_only_a_scan_reads_its_own_run_folder_in_the_cli_folder_again(tmp_path):
    """T-159: the scanner's copy (cli/scan/<16 hex>, a real folder) is read again by a scan only;
    any other place in the CLI folder, and that folder for any other kind, stays protected."""
    cli = tmp_path / "mgmt" / "cli"
    run = cli / "scan" / ("a" * 16)
    others = [cli / "scan" / "not-a-run-name!!", cli / "scan" / ("A" * 16), cli / "scan" / ("a" * 15),
              cli / "claude" / "projects", cli / "gemini-run" / ("b" * 16), cli / "scan",
              cli / "claude" / "scan" / ("d" * 16)]  # fmt: skip
    for folder in (run, *others):
        folder.mkdir(parents=True, exist_ok=True)
    ok = spec(tmp_path, kind="scan", readable=[run])
    assert ok.readable == (str(run.resolve()),) and "readable" not in ok.refused
    for kind in ("gate", "cli", "mcp"):
        assert "보호 위치와 겹침" in spec(tmp_path, kind=kind, readable=[run]).refused, kind
    for place in others:
        assert "보호 위치와 겹침" in spec(tmp_path, kind="scan", readable=[place]).refused, place
    (cli / "scan" / ("c" * 16)).symlink_to(tmp_path / "elsewhere", target_is_directory=True)
    (tmp_path / "elsewhere").mkdir()
    assert "실제 폴더가 아님" in spec(tmp_path, kind="scan", readable=[cli / "scan" / ("c" * 16)]).refused


# --- T-183: a command without the network gets no proxy names -------------------------------------

PROXIES = {"PATH": "/x", "HTTPS_PROXY": "http://u:s3cret@proxy.test:8080", "http_proxy": "http://proxy.test:3128",
           "Ftp_Proxy": "ftp://proxy.test", "NO_PROXY": "corp.test"}  # fmt: skip


def _pairs(argv, flag):
    return [argv[i + 1] for i, part in enumerate(argv[:-1]) if part == flag]


@posix_only
def test_a_command_without_the_network_is_given_no_proxy_and_sends_everything_direct(tmp_path, monkeypatch):
    tool(monkeypatch, "sandbox-exec")
    wrapped = G.wrap([sys.executable, "-c", "pass"], spec(tmp_path), env=dict(PROXIES), cwd=tmp_path)
    wrapped.release()
    argv = wrapped.argv
    assert {"HTTPS_PROXY", "http_proxy", "Ftp_Proxy", "BASH_ENV", "ENV"} <= set(_pairs(argv, "-u"))
    assert "NO_PROXY=*" in argv and "no_proxy=*" in argv
    java = [p.split("=", 1)[1] for p in argv if p.startswith("JAVA_TOOL_OPTIONS=")]
    assert len(java) == 1 and java[0].split()[-1] == G.JAVA_IPV4  # macOS: Java over IPv4 (alone or after the tmpdir option)
    assert not any("s3cret" in part or "proxy.test" in part for part in argv)  # values never ride on argv


@posix_only
def test_a_command_with_the_network_keeps_its_proxy(tmp_path, monkeypatch):
    tool(monkeypatch, "sandbox-exec")
    wrapped = G.wrap([sys.executable, "-c", "pass"], spec(tmp_path, network=True), env=dict(PROXIES), cwd=tmp_path)
    wrapped.release()
    assert set(_pairs(wrapped.argv, "-u")) == {"BASH_ENV", "ENV"}
    assert not any(part.startswith(("NO_PROXY=", "no_proxy=")) or G.JAVA_IPV4 in part for part in wrapped.argv)


@posix_only
def test_bwrap_removes_the_proxy_names_too_and_leaves_java_alone(tmp_path, monkeypatch):
    monkeypatch.setattr(G.shutil, "which", lambda name, **k: "/usr/bin/bwrap" if name == "bwrap" else sys.executable)
    tool(monkeypatch, "bwrap")
    wrapped = G.wrap(["python3", "-c", "pass"], spec(tmp_path), env=dict(PROXIES), cwd=tmp_path)
    wrapped.release()
    argv = wrapped.argv
    assert {"HTTPS_PROXY", "http_proxy", "Ftp_Proxy"} <= set(_pairs(argv, "--unsetenv"))
    settings = {argv[i + 1]: argv[i + 2] for i, part in enumerate(argv[:-2]) if part == "--setenv"}
    assert settings.get("NO_PROXY") == "*" and settings.get("no_proxy") == "*" and G.JAVA_IPV4 not in settings.get("JAVA_TOOL_OPTIONS", "")


@posix_only
def test_without_a_given_environment_the_inherited_proxy_names_are_removed(tmp_path, monkeypatch):
    monkeypatch.setenv("HTTPS_PROXY", "http://proxy.test:1")
    tool(monkeypatch, "sandbox-exec")
    wrapped = G.wrap([sys.executable, "-c", "pass"], spec(tmp_path), env=None, cwd=tmp_path)
    wrapped.release()
    assert "HTTPS_PROXY" in _pairs(wrapped.argv, "-u")


def test_offline_values_keep_a_java_option_already_set():
    values, unset = G.offline({"JAVA_TOOL_OPTIONS": "-Djava.io.tmpdir=/t"}, {"no_proxy": "x", "ALL_PROXY": "y"}, True)
    assert values == {"JAVA_TOOL_OPTIONS": f"-Djava.io.tmpdir=/t {G.JAVA_IPV4}", "NO_PROXY": "*", "no_proxy": "*"}
    assert unset == ("ALL_PROXY",)  # no_proxy is set again, not removed
    values, _ = G.offline({}, {"JAVA_TOOL_OPTIONS": "-Xmx1g"}, True)
    assert values["JAVA_TOOL_OPTIONS"] == f"-Xmx1g {G.JAVA_IPV4}"
    assert "JAVA_TOOL_OPTIONS" not in G.offline({}, {"JAVA_TOOL_OPTIONS": "-Xmx1g"}, False)[0]


# --- T-198 D3: a folder ``..`` leaves after a link is on the way too --------------------------


def _leaving(tmp_path):
    """``~/.ssh`` pointing through the worktree's ``sub`` and four ``..`` to a folder beside it:
    made ``sub`` a link from inside, the path would end elsewhere (M1)."""
    root = tmp_path.resolve()
    worktree, home = root / "wt" / "T" / "src", root / "home"
    (worktree / "sub").mkdir(parents=True)
    (root / "keys").mkdir()
    home.mkdir()
    (home / ".ssh").symlink_to(f"{worktree / 'sub'}/../../../../keys")
    return root, worktree, home


@posix_only
def test_a_folder_left_by_dot_dot_after_a_link_is_on_the_way(tmp_path):
    """C1·C4: kept on the way; a ``..`` in the path given, before any link, is not."""
    root, worktree, home = _leaving(tmp_path)
    real, links = walk(home / ".ssh")
    assert real == str(root / "keys") and str(worktree / "sub") in links and str(home / ".ssh") in links
    (home / "a").mkdir()
    (home / "b").mkdir()
    assert walk(home / "a" / ".." / "b") == (str(home / "b"), [])


@posix_only
def test_a_protected_path_leaving_the_worktree_by_dot_dot_refuses_the_run(tmp_path):
    """C2."""
    _leaving(tmp_path)
    assert "보호할 위치가 작업 폴더 안에 있거나 작업 폴더·캐시와 겹침" in spec(tmp_path.resolve()).refused


@posix_only
def test_a_stow_link_by_dot_dot_pins_nothing_new(tmp_path):
    """C3: ``~/.config/nvim -> ../dotfiles/nvim/.config/nvim``: the folder left (``~/.config``) is
    kept in place already (protected paths lie below it); the same link without ``..`` pins the same."""
    found = []
    for name, target in (("rel", "../dotfiles/nvim/.config/nvim"), ("abs", None)):
        base = tmp_path.resolve() / name
        home = base / "home"
        (home / "dotfiles" / "nvim" / ".config" / "nvim").mkdir(parents=True)
        (home / ".config").mkdir()
        (home / ".config" / "nvim").symlink_to(target or home / "dotfiles" / "nvim" / ".config" / "nvim")
        made = spec(base)
        assert not made.refused, made.refused
        found.append({p.replace(str(base), "") for p in made.pinned})
    assert found[0] == found[1] and "/home/.config" in found[0]


@posix_only
def test_a_folder_left_by_dot_dot_in_a_temporary_folder_in_the_home_keeps_it_closed(tmp_path):
    """C5."""
    root = tmp_path.resolve()
    home = root / "home"
    (home / "t" / "x").mkdir(parents=True)
    (root / "keys").mkdir()
    (home / ".ssh").symlink_to(f"{home / 't' / 'x'}/../../../keys")
    made = spec(root, tempdir=str(home / "t"))
    assert not made.reopen and NOTE_TMP_LINKED in made.notes


@posix_only
def test_the_folders_above_a_link_or_a_folder_on_the_way_are_kept_in_place(tmp_path):
    """C6 (P2-3): ``~/.ssh -> <tmp>/routes/group/step/../next``, ``next -> <elsewhere>/keys``: the
    link, the folder left and the folders above them, not only those above the target."""
    root = tmp_path.resolve()
    group = root / "ut" / "routes" / "group"
    (group / "step").mkdir(parents=True)
    (root / "far" / "keys").mkdir(parents=True)
    (group / "next").symlink_to(root / "far" / "keys")
    (root / "home").mkdir()
    (root / "home" / ".ssh").symlink_to(f"{group / 'step'}/../next")
    pinned = set(spec(root).pinned)
    assert {str(group / "step"), str(group / "next"), str(group), str(group.parent)} <= pinned, sorted(pinned)


@posix_only
def test_where_each_protected_place_came_from_is_told_by_its_place(tmp_path):
    """G4: ``protect_from`` keeps what a chosen item gave, even if another gave it too."""
    (tmp_path / "a").mkdir()
    (tmp_path / "b").symlink_to(tmp_path / "a")
    a, b, c = tmp_path / "a", tmp_path / "b", tmp_path / "c"
    found, chosen = protect_from([a, b, c], [], lambda i: i == 1)
    assert found == protect([a, b, c], []) and chosen == (str(a.resolve()),)
    assert protect_from([a, c], [], lambda i: i == 1)[1] == (str(c.resolve()),)
    assert protect_from([a, c], [], lambda i: False)[1] == ()



@posix_only
def test_a_folder_kept_in_place_in_the_isolation_s_own_tmp_is_not_bound_from_the_host(tmp_path):
    """Linux (Codex PR② verify 1·2, P2): bwrap gives the command a fresh /tmp; binding a host
    folder there to keep it in place (a folder above, or the folder of a link on the way) would show
    the host's /tmp again. What bwrap does not make new (/var/tmp here) is still kept in place."""
    with tempfile.TemporaryDirectory(dir="/tmp") as fresh, tempfile.TemporaryDirectory(dir=HOST_SHARED) as shared:
        for top in (fresh, shared):  # a folder above a protected path; a link on the way, in its own folder
            (Path(top) / "d").mkdir()
            (Path(top) / "l").mkdir()
            (Path(top) / "l" / "lnk").symlink_to(Path(top) / "d")
        pinned = tuple(str(Path(top) / name) for top in (fresh, shared) for name in ("d", "l/lnk"))
        mounts = _mounts(G.bwrap_args(dataclasses.replace(spec(tmp_path), pinned=pinned), environ={}, uid=None))
        assert not [m for m in mounts if m[2].startswith(fresh + "/") or m[2] == fresh], mounts
        assert ("--bind-try", f"{shared}/d", f"{shared}/d") in mounts, mounts
        assert ("--ro-bind-try", f"{shared}/l", f"{shared}/l") in mounts, mounts



def test_only_what_bwrap_makes_new_is_left_unpinned_and_never_covered_on_linux():
    """Codex PR② verify 3·4: /tmp and /dev/shm are made new; /private/tmp (a plain folder on Linux)
    and the rest of /dev are the host's, seen as they are, and kept in place as before. In a new one
    only what the command opens is kept; the new mounts themselves (or what holds them) never get a
    mount over them."""
    paths = ["/private/tmp/a", "/dev/a", "/dev/shm/a", "/tmp/a", "/tmp", "/dev/shm", "/tmpx/a", "/tmp/mine/x"]
    assert G.host_pins(paths, ("/tmp/mine", None)) == ["/private/tmp/a", "/dev/a", "/tmpx/a", "/tmp/mine/x"]
    assert [p for p in ["/tmp", "/dev/shm", "/dev", "/", "/tmp/a", "/dev/null", "/private/tmp"] if G.fresh_covered(p)] == ["/tmp", "/dev/shm", "/dev", "/"]


@posix_only
@posix_only
@pytest.mark.parametrize("fresh_root", [False, True])
def test_in_a_mount_made_new_views_and_hidings_stay_and_only_pins_and_the_mount_itself_go(tmp_path, monkeypatch, fresh_root):
    """Codex PR② verify 4 (P2) and the 5th review (P2): an editor's link to /tmp or /dev/shm itself
    puts it among what is kept from being written; bound read-only, the host's would cover the new
    one. Below it (the whole test made a new mount, as /tmp is on Linux runners) what the command
    reads stays: the repository's read-only view (git reads the worktree's .git there) and the
    hiding of a secret in it; only a pin outside what the command opens goes."""
    root = str(tmp_path.resolve())
    if fresh_root:
        monkeypatch.setattr(I, "LINUX_FRESH", (root,))
    for name in ("src", "home/.ssh", "wt/T/src", "d"):
        (tmp_path / name).mkdir(parents=True)
    made = spec(tmp_path)
    s = dataclasses.replace(made, protected_write=(*made.protected_write, *((root,) if fresh_root else ())),
                            pinned=(*made.pinned, f"{root}/d"))  # fmt: skip
    mounts = _mounts(G.bwrap_args(s, environ={}, uid=None))
    assert ("--ro-bind-try", f"{root}/src", f"{root}/src") in mounts and ("--tmpfs", None, f"{root}/home/.ssh") in mounts
    assert ("--bind-try", f"{root}/wt/T/src", f"{root}/wt/T/src") in mounts
    if fresh_root:  # only the new mount itself there, nothing of the host's over it; no pin outside the worktree
        assert [m for m in mounts if m[2] == root] == [("--tmpfs", None, root)], mounts
        assert not [m for m in mounts if m[2] == f"{root}/d"], mounts


@posix_only
@pytest.mark.skipif(os.name != "nt" and os.getuid() == 0, reason="root may write anywhere")
def test_a_folder_its_owner_cannot_write_now_still_has_what_is_in_it_kept(tmp_path):
    """Codex PR② verify 3 (P2): a folder of this user made read-only (0555) can be made writable again
    from inside (its mode is not kept); what is in it is pinned all the same. A folder of the system's
    is not."""
    shut = tmp_path / "shut"
    (shut / "inner").mkdir(parents=True)
    shut.chmod(0o555)
    try:
        assert changeable(str(shut)) and str(shut / "inner") in pins((str(shut / "inner" / "x"),), [])
    finally:
        shut.chmod(0o755)
    assert not changeable("/")
