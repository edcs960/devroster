"""The tool settings and the cache folder of isolated commands (T-108), without a real sandbox."""

import os
import subprocess
import sys
from pathlib import Path

import pytest

from agent_dev.adapters import sandbox_env as E


def test_tools_are_pointed_at_the_project_cache_and_offline_without_the_network(tmp_path):
    cache = str(tmp_path / "key")
    values, elsewhere = E.environment(cache, {}, home=tmp_path / "home", network=False, platform="darwin")
    assert values["UV_CACHE_DIR"] == os.path.join(cache, "uv") and values["CARGO_HOME"] == os.path.join(cache, "cargo")
    assert values["GRADLE_USER_HOME"] == os.path.join(cache, "gradle") and values["UV_OFFLINE"] == "1"
    assert values["POETRY_VIRTUALENVS_IN_PROJECT"] == "true" and "UV_LINK_MODE" not in values
    assert values["MAVEN_OPTS"] == f"-Dmaven.repo.local={os.path.join(cache, 'm2')}" and elsewhere == ()
    online, _ = E.environment(cache, {}, home=tmp_path / "home", network=True, platform="linux")
    assert "UV_OFFLINE" not in online and online["UV_LINK_MODE"] == "copy"  # never a hard link on Linux


def test_a_value_the_command_has_is_kept_only_inside_what_it_may_write(tmp_path):
    worktree, cache = tmp_path / "wt", str(tmp_path / "key")
    env = {"UV_CACHE_DIR": str(worktree / ".uv"), "CARGO_HOME": "/opt/shared-cargo", "GRADLE_USER_HOME": str(tmp_path / "home/.gradle"),
           "MAVEN_OPTS": "-Xmx2g"}  # fmt: skip
    values, elsewhere = E.environment(cache, env, home=tmp_path / "home", network=True, keep=(str(worktree),), platform="darwin")
    assert "UV_CACHE_DIR" not in values  # the worktree's own: kept
    assert values["CARGO_HOME"] == os.path.join(cache, "cargo") and values["GRADLE_USER_HOME"] == os.path.join(cache, "gradle")
    assert os.path.realpath("/opt/shared-cargo") in elsewhere  # to be kept from being written
    assert values["MAVEN_OPTS"].startswith("-Xmx2g -Dmaven.repo.local=")  # the project's options stay


def test_the_user_go_proxy_is_kept_behind_the_local_module_cache(tmp_path):
    home = tmp_path / "home"
    (home / "go/pkg/mod/cache/download").mkdir(parents=True)
    (home / "Library/Application Support/go").mkdir(parents=True)
    (home / "Library/Application Support/go/env").write_text("GOPROXY=https://corp.example/go\n", encoding="utf-8")
    values, _ = E.environment(str(tmp_path / "k"), {}, home=home, network=True, platform="darwin")
    assert values["GOPROXY"].startswith("file://") and values["GOPROXY"].endswith(",https://corp.example/go")


def test_a_program_path_with_an_equals_sign_runs_and_prints_no_environment(tmp_path):
    folder = tmp_path / "a=b"
    folder.mkdir()
    program = folder / "tool"
    program.write_text("#!/bin/sh\necho ran \"$DEVROSTER_T\"\n", encoding="utf-8")
    program.chmod(0o755)
    argv = [*E.darwin_prefix({"DEVROSTER_T": "1"}), str(program)]
    done = subprocess.run(argv, capture_output=True, text=True, env={"PATH": "/usr/bin:/bin", "BASH_ENV": str(program)},
                          check=False)  # fmt: skip
    assert done.returncode == 0 and done.stdout == "ran 1\n", done.stdout  # not env's own listing


def test_a_bad_variable_is_refused(tmp_path, monkeypatch):
    monkeypatch.setitem(E.CACHE_FOLDERS, "BAD-NAME", "x")
    with pytest.raises(ValueError):
        E.environment(str(tmp_path), {}, home=tmp_path, network=True, platform="darwin")


@pytest.mark.parametrize("platform", ["darwin", "linux"])
def test_the_cache_folder_is_made_once_with_its_read_only_links(tmp_path, platform):
    home, cache = tmp_path / "home", tmp_path / "root" / "0123456789abcdef"
    assert E.prepare(str(cache), home, platform=platform, environ={}) == ("", "")
    for name in (E.STATE, E.LOCKS, E.FILL, E.EMPTY):
        assert (cache.parent / name).is_dir()
    assert (cache.parent / E.STATE / f"{cache.name}.json").is_file()
    link = cache / "gradle" / "gradle.properties"
    if platform == "darwin":
        assert link.is_symlink() and os.readlink(link) == str(home / ".gradle" / "gradle.properties")
    else:
        assert link.is_file() and not link.is_symlink() and (cache / "gradle" / "init.d").is_dir()
    assert E.prepare(str(cache), home, platform=platform, environ={}) == ("", "")  # the second time: only checked


def test_devroster_never_follows_a_link_planted_in_the_cache_folder(tmp_path):
    """An isolated command may replace anything in <key> with a link to a home file: DevRoster
    refuses instead of writing through it (G-1)."""
    home, cache = tmp_path / "home", tmp_path / "root" / "k"
    (home / ".gradle").mkdir(parents=True)
    (home / ".gradle" / "gradle.properties").write_text("mine", encoding="utf-8")
    assert E.prepare(str(cache), home, platform="darwin", environ={})[0] == ""
    gradle = cache / "gradle"
    os.rename(gradle, cache / "old")
    gradle.symlink_to(home / ".gradle")
    assert E.prepare(str(cache), home, platform="darwin", environ={})[0] != ""
    assert (home / ".gradle" / "gradle.properties").read_text(encoding="utf-8") == "mine"
    assert sorted(p.name for p in (home / ".gradle").iterdir()) == ["gradle.properties"]
    os.unlink(gradle)
    os.rename(cache / "old", gradle)
    (gradle / "gradle.properties").unlink()
    (gradle / "gradle.properties").write_text("replaced", encoding="utf-8")
    assert "gradle.properties" in E.prepare(str(cache), home, platform="darwin", environ={})[0]


def test_a_cache_folder_that_is_a_link_is_refused(tmp_path):
    (tmp_path / "elsewhere").mkdir()
    (tmp_path / "root").mkdir()
    (tmp_path / "root" / "k").symlink_to(tmp_path / "elsewhere")
    assert E.prepare(str(tmp_path / "root" / "k"), tmp_path / "home", platform="darwin", environ={})[0] != ""
    assert list((tmp_path / "elsewhere").iterdir()) == []


def test_a_repository_outside_the_home_protects_its_folder_unless_it_is_a_system_one(tmp_path):
    home = str(tmp_path / "home")
    (tmp_path / "work" / "repo").mkdir(parents=True)
    places = E.outside_home((home,), {"PATH": ""}, [str(tmp_path / "work" / "repo")])
    assert os.path.realpath(tmp_path / "work") in places
    assert "/tmp" not in E.outside_home((home,), {"PATH": ""}, ["/tmp/repo"])
    kept = E.outside_home((home,), {"PATH": ""}, [str(tmp_path / "work" / "repo")], keep=(str(tmp_path / "work" / "t"),))
    assert os.path.realpath(tmp_path / "work") not in kept  # it holds the temporary folder or the cache


def test_the_cache_root_follows_the_platform_and_an_override(tmp_path):
    assert E.cache_root(tmp_path, {}, "darwin") == tmp_path / "Library/Caches/DevRoster/sandbox"
    assert E.cache_root(tmp_path, {"XDG_CACHE_HOME": "/c"}, "linux") == Path("/c/devroster/sandbox")
    assert E.cache_root(tmp_path, {E.CACHE_OVERRIDE: "/o"}, "linux") == Path("/o")
    assert E.cache_key("/a") == E.cache_key("/a") != E.cache_key("/b") and len(E.cache_key("/a")) == E.KEY_LENGTH


def _user_caches(home):
    (home / ".cache" / "uv" / "wheels").mkdir(parents=True)
    (home / ".cache" / "uv" / "wheels" / "a.whl").write_bytes(b"wheel")
    (home / ".cache" / "uv" / "link").symlink_to(home / ".ssh")
    (home / ".npm" / "_cacache").mkdir(parents=True)
    (home / ".npm" / "_cacache" / "index").write_text("npm", encoding="utf-8")


@pytest.mark.parametrize("platform", ["darwin", "linux"])
def test_the_cache_is_filled_once_from_copies_of_the_user_caches(tmp_path, platform):
    if sys.platform != "darwin" and platform == "darwin":
        pytest.skip("cp -c is macOS")
    home, cache = tmp_path / "home", tmp_path / "root" / "k"
    _user_caches(home)
    why, note = E.prepare(str(cache), home, platform=platform, environ={})
    assert why == "" and note.startswith("[격리 캐시 준비: ") and "uv " in note and "npm " in note, note
    assert (cache / "uv" / "wheels" / "a.whl").read_bytes() == b"wheel"
    assert (cache / "npm" / "_cacache" / "index").read_text(encoding="utf-8") == "npm"
    assert (cache / "uv" / "link").is_symlink()  # links stay links: never followed into the home
    assert os.stat(cache / "uv" / "wheels" / "a.whl").st_ino != os.stat(home / ".cache/uv/wheels/a.whl").st_ino
    (cache / "uv" / "wheels" / "a.whl").write_bytes(b"changed")  # a write inside isolation
    assert (home / ".cache" / "uv" / "wheels" / "a.whl").read_bytes() == b"wheel"  # never reaches the user's
    assert E.prepare(str(cache), home, platform=platform, environ={}) == ("", "")  # filled once
    state = __import__("json").loads((cache.parent / E.STATE / "k.json").read_text(encoding="utf-8"))
    assert set(state["filled"]) == {"uv", "npm/_cacache"}
    assert E.fill_sources(home, {E.FILL_SWITCH: "off"}, platform) == []


def test_a_tool_folder_made_inside_isolation_first_is_moved_aside_not_followed(tmp_path):
    home, cache = tmp_path / "home", tmp_path / "root" / "k"
    assert E.prepare(str(cache), home, platform="linux", environ={}) == ("", "")
    (home / ".ssh").mkdir(parents=True)
    (cache / "uv").symlink_to(home / ".ssh")  # what an isolated command could leave there
    _user_caches(home)
    why, _ = E.prepare(str(cache), home, platform="linux", environ={})
    assert why == "" and (cache / "uv").is_dir() and not (cache / "uv").is_symlink()
    assert list((home / ".ssh").iterdir()) == []  # nothing written through the link
    assert any(p.name.startswith(".discarded-") for p in cache.iterdir())


def test_a_cache_over_the_copy_limit_is_skipped_and_said(tmp_path, monkeypatch):
    home, cache = tmp_path / "home", tmp_path / "root" / "k"
    _user_caches(home)
    monkeypatch.setattr(E, "TOOL_LIMIT", 1)
    why, note = E.prepare(str(cache), home, platform="linux", environ={})
    assert why == "" and "건너뜀(1GiB 또는 파일 20만 개 넘음)" in note and not (cache / "uv").exists()


def test_clearing_removes_the_cache_and_its_record(tmp_path):
    home, cache = tmp_path / "home", tmp_path / "root" / "k"
    _user_caches(home)
    E.prepare(str(cache), home, platform="linux", environ={})
    assert E.clear(str(cache)) == {"cache": str(cache), "cleared": True}
    assert not cache.exists() and not (cache.parent / E.STATE / "k.json").exists()
    assert (home / ".cache" / "uv" / "wheels" / "a.whl").exists()  # the user's own stays
    assert E.clear(str(cache))["cleared"] is False
    (tmp_path / "elsewhere").mkdir()
    cache.symlink_to(tmp_path / "elsewhere")
    with pytest.raises(OSError, match="링크"):
        E.clear(str(cache))
    assert cache.is_symlink() and (tmp_path / "elsewhere").is_dir()  # left as it was for the user to see


def test_the_cli_clears_only_when_no_task_runs(tmp_path, monkeypatch):
    from types import SimpleNamespace

    from agent_dev.adapters import gate_sandbox, worktrees
    from agent_dev.domain.errors import DomainError

    cache = tmp_path / "root" / "k"
    E.prepare(str(cache), tmp_path / "home", platform="linux", environ={})
    tmp = tmp_path / "drs" / "k"
    tmp.mkdir(parents=True)
    (tmp / "left").write_text("x", encoding="utf-8")
    record = cache.parent / E.STATE / "k.tmp.json"
    record.write_text("{}", encoding="utf-8")
    made = gate_sandbox.Spec(cache=str(cache), tmp=str(tmp), cache_root=str(cache.parent))
    monkeypatch.setattr(gate_sandbox, "spec_maker", lambda *a, **k: lambda n, t: made)
    busy = SimpleNamespace(db=SimpleNamespace(rows=lambda *a: [{"id": "T-1"}]))
    idle = SimpleNamespace(db=SimpleNamespace(rows=lambda *a: []))
    assert worktrees.clear_sandbox_cache(busy, tmp_path)["busy_tasks"] == ["T-1"] and cache.exists()  # a preview
    with pytest.raises(DomainError, match="T-1"):
        worktrees.clear_sandbox_cache(busy, tmp_path, apply=True)
    assert worktrees.clear_sandbox_cache(idle, tmp_path, apply=True)["applied"] is True and not cache.exists()
    assert not tmp.exists() and not record.exists()  # the project's temporary folder goes too (T-110)


def test_a_folder_the_project_cache_already_has_is_kept(tmp_path):
    """A tool the project filled itself (network allowed once) before the user's own cache appeared:
    it stays, never pushed aside (M-3)."""
    home, cache = tmp_path / "home", tmp_path / "root" / "k"
    E.prepare(str(cache), home, platform="linux", environ={})
    (cache / "uv").mkdir()
    (cache / "uv" / "mine").write_text("project", encoding="utf-8")
    _user_caches(home)
    E.prepare(str(cache), home, platform="linux", environ={})
    assert (cache / "uv" / "mine").read_text(encoding="utf-8") == "project"
    assert not any(p.name.startswith(".discarded-") for p in cache.iterdir())


def test_filling_stops_at_its_time_budget_and_goes_on_next_time(tmp_path, monkeypatch):
    home, cache = tmp_path / "home", tmp_path / "root" / "k"
    _user_caches(home)
    monkeypatch.setattr(E, "FILL_BUDGET", -1.0)
    why, note = E.prepare(str(cache), home, platform="linux", environ={})
    assert why == "" and "다음 실행에" in note and not (cache / "uv").exists()
    monkeypatch.setattr(E, "FILL_BUDGET", 180.0)
    assert E.prepare(str(cache), home, platform="linux", environ={})[1].count("복") >= 1 and (cache / "uv").is_dir()


def test_clearing_removes_read_only_folders_too(tmp_path):
    home, cache = tmp_path / "home", tmp_path / "root" / "k"
    E.prepare(str(cache), home, platform="linux", environ={})
    (cache / "go-mod" / "m@v1").mkdir(parents=True)
    (cache / "go-mod" / "m@v1" / "go.mod").write_text("module m", encoding="utf-8")
    os.chmod(cache / "go-mod" / "m@v1" / "go.mod", 0o444)
    os.chmod(cache / "go-mod" / "m@v1", 0o555)
    os.chmod(cache / "go-mod", 0o555)
    assert E.clear(str(cache))["cleared"] is True
    assert not cache.exists() and not [p for p in (cache.parent / E.FILL).iterdir() if p.name.startswith("trash-")]


def test_paths_with_spaces_are_not_split(tmp_path):
    home = tmp_path / "my home"
    (home / ".m2" / "repository").mkdir(parents=True)
    (home / "go/pkg/mod/cache/download").mkdir(parents=True)
    values, _ = E.environment(str(tmp_path / "k"), {"MAVEN_OPTS": "-Xmx1g"}, home=home, network=True, platform="darwin")
    assert "MAVEN_OPTS" not in values  # Maven splits it at spaces: the project's own value stays
    assert values["GOPROXY"].startswith("file://") and "my%20home" in values["GOPROXY"]


def test_links_to_dev_null_or_a_shared_temporary_folder_are_never_denied_whole(tmp_path):
    """A history file linked to /dev/null is common: /dev/null and /tmp must stay writable (N-1)."""
    home = tmp_path / "home"
    home.mkdir()
    (home / ".bash_history").symlink_to("/dev/null")
    (home / "tmp").symlink_to("/tmp")
    (tmp_path / "dots").mkdir()
    (home / ".vimrc").symlink_to(tmp_path / "dots")
    found = {os.path.realpath(p) for p in E.outbound((str(home.resolve()),), home, {"PATH": ""}, "darwin")}
    assert "/dev/null" not in found and not [p for p in found if p in E.SHARED or p.startswith("/dev")]
    assert str((tmp_path / "dots").resolve()) in found


def test_a_large_folder_does_not_hide_the_next_one(tmp_path, monkeypatch):
    home = tmp_path / "home"
    support, agents = home / "Library/Application Support", home / "Library/LaunchAgents"
    support.mkdir(parents=True)
    agents.mkdir(parents=True)
    for index in range(30):
        (support / f"app{index}").mkdir()
    (tmp_path / "away").mkdir()
    (agents / "job.plist").symlink_to(tmp_path / "away")
    monkeypatch.setattr(E, "OUTBOUND_LIMIT", 10)  # each folder has its own budget
    found = {os.path.realpath(p) for p in E.outbound((str(home.resolve()),), home, {"PATH": ""}, "darwin")}
    assert str((tmp_path / "away").resolve()) in found


if sys.platform == "win32":  # pragma: no cover
    pytestmark = pytest.mark.skip("no isolation on Windows")


def test_chrome_crash_reports_go_to_the_project_cache(tmp_path):
    """T-127: a full Chromium stops at start-up when its crash report database cannot be made in the
    home's config (read-only inside); the isolation points it at the project cache (Linux CI)."""
    cache = str(tmp_path / "cache" / "k")
    for platform in ("linux", "darwin"):
        values, _ = E.environment(cache, {}, home=tmp_path / "home", network=False, platform=platform)
        assert values["BREAKPAD_DUMP_LOCATION"] == str(Path(cache) / "chrome-crash")


def test_a_command_value_in_the_isolation_s_own_tmp_is_not_protected_on_linux(tmp_path):
    """Codex review of 4af5e68: on Linux /tmp and /dev/shm are the isolation's own, so a command's
    value there never reaches the host and is not protected (that would bind the host's /tmp back
    over the private one); on macOS /tmp is the host's and stays protected."""
    cache = str(tmp_path / "cache" / "k")
    elsewhere = "/opt/devroster-probe-npm"  # outside the home, /tmp and /dev/shm on either OS (not made)
    env = {"BREAKPAD_DUMP_LOCATION": "/tmp", "XDG_CACHE_HOME": "/dev/shm/x", "npm_config_cache": elsewhere}
    _, linux = E.environment(cache, env, home=tmp_path / "home", network=False, platform="linux")
    assert os.path.realpath("/tmp") not in linux and "/tmp" not in linux and elsewhere in linux  # still protected
    assert not any(p.startswith("/dev/shm") for p in linux)
    _, darwin = E.environment(cache, env, home=tmp_path / "home", network=False, platform="darwin")
    assert os.path.realpath("/tmp") in darwin
