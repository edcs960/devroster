"""Shell start-up files, login items, history and more login files (T-197), without a real sandbox.

An isolated command may not read what a shell runs at start or end, what runs at login, or the
shells' history; tools' logins at their default places join the shared secret list. A path that
ends at a device (``~/.bash_history -> /dev/null``) is never hidden. The OS behaviour is in
``test_startup_files_sandbox_os.py``.
"""

import os
import sys
from pathlib import Path

import pytest

from agent_dev.adapters import gate_sandbox as G
from agent_dev.adapters import project_roots
from agent_dev.core import cli_home
from agent_dev.domain import sensitive_paths as S

posix_only = pytest.mark.skipif(os.name == "nt", reason="verification isolation is macOS and Linux only")


@pytest.fixture(autouse=True)
def fresh_cache():
    G._cache.clear()
    yield
    G._cache.clear()


def spec(tmp_path, **extra):
    bindings = {"source": {"worktree": str(tmp_path / "wt" / "T" / "src"), "path": str(tmp_path / "src"),
                           "common_dir": str(tmp_path / "src" / ".git")}}  # fmt: skip
    return G.spec_for({"verification": {"sandbox": "prefer"}}, bindings=bindings, home=tmp_path / "home",
                      management=tmp_path / "mgmt", default_home=tmp_path / "defhome", timeout=10, **extra)  # fmt: skip


def real(path) -> str:
    return str(Path(path).resolve())


# ---- the lists -------------------------------------------------------------------------------


def test_the_lists_have_no_repeats_and_keep_files_and_folders_apart():
    assert len(set(S.HOME_SECRET_PATHS)) == len(S.HOME_SECRET_PATHS)
    assert len(set(S.HOME_STARTUP_PATHS)) == len(S.HOME_STARTUP_PATHS)
    assert S.HOME_SECRET_FILES <= set(S.HOME_SECRET_PATHS)
    assert S.HOME_STARTUP_FOLDERS <= set(S.HOME_STARTUP_PATHS)
    assert not set(S.HOME_STARTUP_PATHS) & set(S.HOME_SECRET_PATHS)  # no Claude rule, no project refusal
    # files the tools write as files (hub keeps its token in one file, not a folder)
    for name in (".config/hub", ".config/git/credentials", ".cargo/credentials.toml", ".pgpass", ".vault-token"):
        assert name in S.HOME_SECRET_FILES, name
    for name in (".config/op", ".op", ".config/rclone"):
        assert name in S.HOME_SECRET_PATHS and name not in S.HOME_SECRET_FILES, name
    # left out on purpose: build settings a blocked read would break
    for name in (".m2", ".m2/settings.xml", ".gradle", ".terraformrc", ".yarnrc", ".yarnrc.yml", ".bundle/config"):
        assert name not in S.HOME_SECRET_PATHS and name not in S.HOME_STARTUP_PATHS, name


def test_the_planned_names_are_all_listed():
    """Written out here, not read from the lists: a name dropped from them fails this."""
    start_up = (".zshenv", ".zprofile", ".zshrc", ".zlogin", ".zlogout", ".zshenv.zwc", ".zprofile.zwc", ".zshrc.zwc",
                ".zlogin.zwc", ".zlogout.zwc", ".bashrc", ".bash_profile", ".bash_login", ".bash_logout", ".profile",
                ".zsh_history", ".bash_history", ".python_history", ".node_repl_history", ".psql_history", ".mysql_history",
                ".lesshst", ".config/fish", ".config/zsh", ".zsh_sessions", ".local/share/fish", "Library/LaunchAgents",
                ".config/environment.d", ".config/systemd/user", ".config/autostart")  # fmt: skip
    secret = (".pgpass", ".dockercfg", ".cargo/credentials", ".cargo/credentials.toml", ".gem/credentials",
              ".config/git/credentials", ".config/hub", ".composer/auth.json", ".config/composer/auth.json",
              ".terraform.d/credentials.tfrc.json", ".cache/huggingface/token", ".huggingface/token", ".vault-token",
              ".my.cnf", ".s3cfg", ".boto", ".databrickscfg", ".pulumi/credentials.json", ".config/rclone", ".config/op", ".op")  # fmt: skip
    assert set(start_up) <= set(S.HOME_STARTUP_PATHS), sorted(set(start_up) - set(S.HOME_STARTUP_PATHS))
    assert set(secret) <= set(S.HOME_SECRET_PATHS), sorted(set(secret) - set(S.HOME_SECRET_PATHS))


HISTORY = (".zhistory", ".histfile", ".sh_history", ".sqlite_history", ".irb_history", ".pry_history", ".rediscli_history",
           ".dbshell")  # fmt: skip
EDITORS = (".tmux.conf", ".config/tmux", ".vimrc", ".gvimrc", ".exrc", ".vim", ".config/nvim", ".emacs", ".emacs.d",
           ".config/emacs", ".xprofile", ".xinitrc", ".xsession", ".xsessionrc")  # fmt: skip


def test_every_file_a_shell_runs_later_is_kept_from_being_written():
    """Written from inside, these run outside the isolation at the next login or logout."""
    runs = {name for name in S.HOME_STARTUP_PATHS if not name.endswith("history") and name not in
            (".lesshst", ".zsh_sessions", ".local/share/fish", ".histfile", ".dbshell", ".bash_sessions")}  # fmt: skip
    assert runs <= set(G.AUTOSTART), sorted(runs - set(G.AUTOSTART))
    assert not {*HISTORY, ".bash_sessions"} & set(G.AUTOSTART)  # D2: kept from being read, nothing runs them


def test_the_names_added_for_history_editors_and_x_logins_are_listed():
    """D1 (T-198 D9), each list on its own: a name dropped from any of them fails this."""
    assert set(HISTORY) <= set(S.HOME_STARTUP_PATHS), sorted(set(HISTORY) - set(S.HOME_STARTUP_PATHS))
    assert ".bash_sessions" in S.HOME_STARTUP_PATHS and ".bash_sessions" in S.HOME_STARTUP_FOLDERS
    assert set(EDITORS) <= set(G.AUTOSTART), sorted(set(EDITORS) - set(G.AUTOSTART))
    assert set(G.RUNS_FOLDERS) == {".config/git", ".config/tmux", ".vim", ".config/nvim", ".emacs.d", ".config/emacs"}
    assert set(G.RUNS_FOLDERS) <= set(G.AUTOSTART)


# ---- the isolation ---------------------------------------------------------------------------


@posix_only
def test_start_up_files_history_and_new_logins_are_not_read(tmp_path):
    s = spec(tmp_path)
    for item in (*S.HOME_STARTUP_PATHS, *S.HOME_SECRET_PATHS):
        assert real(tmp_path / "home" / item) in s.protected_read, item
    for item in (".zlogout", ".bash_logout", ".bash_login", ".zshrc.zwc", ".config/zsh"):
        assert real(tmp_path / "home" / item) in s.protected_write, item
    assert s.refused == ""


@posix_only
@pytest.mark.parametrize("where", [".bash_history", ".zshrc", ".config/fish/fish_history", ".aws/cache"])
def test_a_path_ending_at_a_device_is_not_hidden_but_its_link_stays_in_place(tmp_path, where):
    """Direct (a history file) and inside a folder looked into (start-up and secret folders)."""
    link = tmp_path / "home" / where
    link.parent.mkdir(parents=True, exist_ok=True)
    link.symlink_to("/dev/null")
    s = spec(tmp_path)
    devices = [p for p in (*s.protected_read, *s.protected_write) if p == "/dev" or p.startswith("/dev/")]
    assert devices == [] and s.refused == ""
    assert str(link) in s.pinned


@posix_only
def test_a_link_inside_a_login_items_folder_hides_where_it_points(tmp_path):
    agents = tmp_path / "home" / "Library" / "LaunchAgents"
    agents.mkdir(parents=True)
    (tmp_path / "kept").mkdir()
    (tmp_path / "kept" / "job.plist").write_text("<plist/>", encoding="utf-8")
    (agents / "job.plist").symlink_to(tmp_path / "kept" / "job.plist")
    assert real(tmp_path / "kept" / "job.plist") in spec(tmp_path).protected_read


@posix_only
@pytest.mark.parametrize("name", [".zshrc", ".zlogout"])
def test_a_start_up_file_kept_in_the_worktree_runs_nothing(tmp_path, name):
    """A dotfiles repository worked on in DevRoster: the file is hidden and kept from being
    written, so its real place inside the worktree refuses the run (.zshrc before T-197 too)."""
    worktree = tmp_path / "wt" / "T" / "src"
    worktree.mkdir(parents=True)
    (worktree / "dot").write_text("echo hi", encoding="utf-8")
    (tmp_path / "home").mkdir()
    (tmp_path / "home" / name).symlink_to(worktree / "dot")
    assert "작업 폴더 안" in spec(tmp_path).refused


@posix_only
def test_linux_never_binds_a_hidden_login_again_through_the_tool_cache(tmp_path):
    """~/.cargo/config pointing at the cargo login: the cache's ``cargo/config`` is an empty file,
    while an ordinary config.toml is still bound from the home (read-only)."""
    cargo = tmp_path / "home" / ".cargo"
    cargo.mkdir(parents=True)
    (cargo / "credentials.toml").write_text("[registry]\ntoken = 'MARK'\n", encoding="utf-8")
    (cargo / "config").symlink_to(cargo / "credentials.toml")
    (cargo / "config.toml").write_text("[net]\nretry = 3\n", encoding="utf-8")
    s = spec(tmp_path)
    args = G.bwrap_args(s, environ={}, uid=None)
    binds = {args[i + 2]: (a, args[i + 1]) for i, a in enumerate(args) if a.endswith(("bind", "bind-try"))}
    assert binds[os.path.join(s.cache, "cargo", "config")] == ("--dev-bind-try", "/dev/null")
    assert binds[os.path.join(s.cache, "cargo", "config.toml")] == ("--ro-bind-try", real(cargo / "config.toml"))


@pytest.mark.skipif(not os.path.isdir("/System/Volumes/Data/private"), reason="macOS firmlinks only")
def test_a_tool_setting_naming_a_hidden_login_by_another_name_is_never_bound(tmp_path):
    """~/.cargo/config -> /System/Volumes/Data/<the login>: the same file under another real path
    (a Linux bind mount is the same case; the firmlink stands in for it here)."""
    cargo = tmp_path / "home" / ".cargo"
    cargo.mkdir(parents=True)
    (cargo / "credentials.toml").write_text("[registry]\ntoken = 'MARK'\n", encoding="utf-8")
    (cargo / "config").symlink_to("/System/Volumes/Data" + real(cargo / "credentials.toml"))
    s = spec(tmp_path)
    args = G.bwrap_args(s, environ={}, uid=None)
    binds = {args[i + 2]: (a, args[i + 1]) for i, a in enumerate(args) if a.endswith(("bind", "bind-try"))}
    assert binds[os.path.join(s.cache, "cargo", "config")] == ("--dev-bind-try", "/dev/null")


@posix_only
def test_linux_never_binds_a_folder_holding_a_hidden_path_through_the_tool_cache(tmp_path):
    """~/.gradle/init.d pointing at the home: binding it would show every hidden path under it."""
    gradle = tmp_path / "home" / ".gradle"
    gradle.mkdir(parents=True)
    (tmp_path / "home" / ".ssh").mkdir()
    (gradle / "init.d").symlink_to(tmp_path / "home", target_is_directory=True)
    s = spec(tmp_path)
    args = G.bwrap_args(s, environ={}, uid=None)
    binds = {args[i + 2]: args[i + 1] for i, a in enumerate(args) if a.endswith(("bind", "bind-try"))}
    assert binds[os.path.join(s.cache, "gradle", "init.d")] == real(Path(s.cache_root) / ".empty")


@posix_only
def test_a_protected_folder_that_is_the_worktree_itself_runs_nothing(tmp_path):
    """~/.config/zsh linked to the worktree: opening the worktree would open the hidden folder."""
    worktree = tmp_path / "wt" / "T" / "src"
    worktree.mkdir(parents=True)
    (tmp_path / "home" / ".config").mkdir(parents=True)
    (tmp_path / "home" / ".config" / "zsh").symlink_to(worktree, target_is_directory=True)
    assert "작업 폴더 안" in spec(tmp_path).refused


@pytest.mark.skipif(not os.path.isdir("/System/Volumes/Data/private"), reason="macOS firmlinks only")
@pytest.mark.parametrize("inner", ["", "inner"])
def test_a_protected_folder_naming_the_worktree_by_its_firmlink_runs_nothing(tmp_path, inner):
    """~/.config/zsh -> /System/Volumes/Data/<the worktree>: another real path, the same folder."""
    worktree = tmp_path / "wt" / "T" / "src"
    (worktree / "inner").mkdir(parents=True)
    (tmp_path / "home" / ".config").mkdir(parents=True)
    alias = Path("/System/Volumes/Data" + real(worktree)) / inner
    (tmp_path / "home" / ".config" / "zsh").symlink_to(alias, target_is_directory=True)
    assert "작업 폴더" in spec(tmp_path).refused


@posix_only
def test_a_worktree_inside_a_hidden_folder_runs_nothing(tmp_path):
    """~/.config/zsh linked to a folder holding the worktree: opening the worktree would open part
    of what is hidden."""
    (tmp_path / "wt" / "T" / "src").mkdir(parents=True)
    (tmp_path / "home" / ".config").mkdir(parents=True)
    (tmp_path / "home" / ".config" / "zsh").symlink_to(tmp_path / "wt", target_is_directory=True)
    assert "작업 폴더 안" in spec(tmp_path).refused


@posix_only
def test_a_protected_path_whose_way_passes_through_the_worktree_runs_nothing(tmp_path):
    """~/.zlogout -> worktree/a/mid -> a file outside: renaming worktree/a from inside would let the
    command choose what runs at the next logout."""
    worktree = tmp_path / "wt" / "T" / "src"
    (worktree / "a").mkdir(parents=True)
    (tmp_path / "outside").write_text("echo bye", encoding="utf-8")
    (worktree / "a" / "mid").symlink_to(tmp_path / "outside")
    (tmp_path / "home").mkdir()
    (tmp_path / "home" / ".zlogout").symlink_to(worktree / "a" / "mid")
    assert "작업 폴더 안" in spec(tmp_path).refused


@posix_only
def test_a_user_cache_holding_a_hidden_file_is_not_copied_in(tmp_path):
    """The real history file kept in the npm cache: a copy in the project's cache would show it."""
    from agent_dev.adapters import sandbox_env

    home = tmp_path / "home"
    (home / ".npm" / "_cacache").mkdir(parents=True)
    (home / ".npm" / "_cacache" / "hist").write_text("MARK", encoding="utf-8")
    (home / ".zsh_history").symlink_to(home / ".npm" / "_cacache" / "hist")
    hidden = real(home / ".npm" / "_cacache" / "hist")
    kept = tmp_path / "kept" / ("a" * 16)
    assert sandbox_env.prepare(str(kept), home, environ={}, protected=(hidden,))[0] == ""
    assert not (kept / "npm" / "_cacache").exists()
    copied = tmp_path / "copied" / ("b" * 16)
    assert sandbox_env.prepare(str(copied), home, environ={}, protected=())[0] == ""
    assert (copied / "npm" / "_cacache" / "hist").read_text(encoding="utf-8") == "MARK"  # the control


@posix_only
def test_a_cache_inside_a_hidden_folder_or_holding_a_protected_path_runs_nothing(tmp_path):
    """The project's cache is opened again inside: one in a hidden folder, or one a start-up file
    really lives in, would show (and let the command change) what is hidden."""
    from agent_dev.adapters import sandbox_env

    hidden_cache = tmp_path / "home" / ".zsh_sessions" / "cache"
    made = spec(tmp_path, environ={sandbox_env.CACHE_OVERRIDE: str(hidden_cache)})
    assert made.cache and "작업 폴더·캐시와 겹침" in made.refused
    first = spec(tmp_path, environ={sandbox_env.CACHE_OVERRIDE: str(tmp_path / "cache")})
    assert first.cache and first.refused == ""
    Path(first.cache).mkdir(parents=True)
    (Path(first.cache) / "rc").write_text("echo hi", encoding="utf-8")
    (tmp_path / "home").mkdir(exist_ok=True)
    (tmp_path / "home" / ".zlogout").symlink_to(Path(first.cache) / "rc")
    assert "작업 폴더·캐시와 겹침" in spec(tmp_path, environ={sandbox_env.CACHE_OVERRIDE: str(tmp_path / "cache")}).refused


@posix_only
def test_a_link_in_a_start_up_folder_to_a_folder_holding_the_worktree_runs_nothing(tmp_path):
    """~/.config/fish/functions -> a folder holding the worktree: too wide to hide, so in a secret
    folder it is only noted; in a start-up folder the user's next shell would read the worktree."""
    (tmp_path / "wt" / "T" / "src").mkdir(parents=True)
    (tmp_path / "home" / ".config" / "fish").mkdir(parents=True)
    (tmp_path / "home" / ".config" / "fish" / "functions").symlink_to(tmp_path / "wt", target_is_directory=True)
    assert "작업 폴더·캐시와 겹침" in spec(tmp_path).refused
    (tmp_path / "home" / ".config" / "fish" / "functions").unlink()
    (tmp_path / "home" / ".aws").mkdir()
    (tmp_path / "home" / ".aws" / "x").symlink_to(tmp_path / "wt", target_is_directory=True)
    left = spec(tmp_path)
    assert left.refused == "" and any("~/.aws/x" in note for note in left.notes)  # as before T-197
    for target in (tmp_path / "wt" / "T" / "src", tmp_path / "home"):  # the worktree itself, the home
        (tmp_path / "home" / ".aws" / "x").unlink()
        (tmp_path / "home" / ".aws" / "x").symlink_to(target, target_is_directory=True)
        left = spec(tmp_path)  # the link lies outside the worktree: compared by where it lies
        assert left.refused == "" and any("~/.aws/x" in note for note in left.notes), target


@posix_only
def test_a_copy_made_before_a_path_was_protected_stops_the_run(tmp_path):
    """The npm cache was copied in before the history file in it was hidden: the copy would show it
    until the project's cache is emptied."""
    from agent_dev.adapters import sandbox_env

    home = tmp_path / "home"
    (home / ".npm" / "_cacache").mkdir(parents=True)
    (home / ".npm" / "_cacache" / "hist").write_text("MARK", encoding="utf-8")
    cache = tmp_path / "root" / ("c" * 16)
    assert sandbox_env.prepare(str(cache), home, environ={}, protected=())[0] == ""
    assert (cache / "npm" / "_cacache" / "hist").exists()
    hidden = real(home / ".npm" / "_cacache" / "hist")
    assert sandbox_env.prepare(str(cache), home, environ={}, protected=(hidden,))[0] == sandbox_env.STALE_COPY
    assert sandbox_env.prepare(str(cache), home, environ={}, protected=())[0] == ""  # nothing else changed


@posix_only
def test_only_a_character_device_is_left_unhidden(tmp_path):
    from agent_dev.adapters.sandbox_paths import device

    (tmp_path / "plain").write_text("x", encoding="utf-8")
    assert device("/dev/null")
    blocks = [p for p in ("/dev/disk0", "/dev/sda", "/dev/vda", "/dev/nvme0n1") if os.path.exists(p)]
    if blocks:  # a block device holds a disk's bytes: it stays hidden
        assert not device(blocks[0])
    assert not device(str(tmp_path / "plain")) and not device(str(tmp_path / "missing")) and not device("/dev")


# ---- the other boundaries --------------------------------------------------------------------


def test_claude_gets_file_rules_for_new_login_files_and_nothing_for_start_up_files():
    deny = cli_home.claude_permission_rules([])["deny"]
    assert "Read(~/.config/hub)" in deny and "Read(~/.config/git/credentials)" in deny
    assert "Read(~/.op/**)" in deny and "Edit(~/.config/op/**)" in deny
    assert not any(".zshrc" in rule or "LaunchAgents" in rule or "history" in rule for rule in deny)


def test_a_project_in_a_new_login_folder_is_refused_but_not_one_in_a_start_up_folder(tmp_path, monkeypatch):
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))
    monkeypatch.setenv("DEVROSTER_HOME", str(tmp_path / "app" / "devroster"))
    for folder in (home / ".op" / "p", home / ".config" / "op", home / ".config" / "rclone" / "x"):
        assert project_roots.protected_root_problem(folder) == project_roots.SECRET, folder
    for folder in (home / ".config" / "fish" / "p", home / "Library" / "LaunchAgents" / "p", home / ".opx"):
        assert project_roots.protected_root_problem(folder) is None, folder


def test_a_project_already_in_a_new_login_folder_does_not_run(tmp_path, monkeypatch):
    """A project registered inside ~/.op before T-197 is refused where every run starts."""
    from types import SimpleNamespace

    from agent_dev.adapters.workflow_runtime import WorkflowRuntime
    from agent_dev.domain.errors import DomainError, ErrorCode

    home = tmp_path / "home"
    root = home / ".op" / "project"
    root.mkdir(parents=True)
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))
    monkeypatch.setenv("DEVROSTER_HOME", str(tmp_path / "app" / "devroster"))
    runtime = WorkflowRuntime.__new__(WorkflowRuntime)
    runtime.project_root = root
    runtime.store = SimpleNamespace(task=lambda task_id: {"id": task_id},
                                    snapshot=lambda task_id: {"resolved": {"repositories": {"source": {"path": "."}}}})  # fmt: skip
    with pytest.raises(DomainError) as refused:
        runtime.runners("t1")
    assert refused.value.code == ErrorCode.POLICY_VIOLATION and project_roots.SECRET in str(refused.value)


@posix_only
def test_a_copy_whose_run_stopped_before_its_record_was_finished_still_stops_the_run(tmp_path, monkeypatch):
    """The record is written (pending) before the copy is put in place: a started copy is refused
    whether it reached its place or not (the copy may have been put, then moved)."""
    from agent_dev.adapters import sandbox_env

    class Stopped(BaseException):
        pass

    def stop(*args):
        raise Stopped

    home = tmp_path / "home"
    (home / ".npm" / "_cacache").mkdir(parents=True)
    (home / ".npm" / "_cacache" / "hist").write_text("MARK", encoding="utf-8")
    cache = tmp_path / "root" / ("d" * 16)
    monkeypatch.setattr(sandbox_env, "_put", stop)
    with pytest.raises(Stopped):
        sandbox_env.prepare(str(cache), home, environ={})
    monkeypatch.undo()
    hidden = real(home / ".npm" / "_cacache" / "hist")
    assert not (cache / "npm" / "_cacache").exists()
    assert sandbox_env.prepare(str(cache), home, environ={}, protected=(hidden,))[0] == sandbox_env.STALE_COPY
    assert not (cache / "npm" / "_cacache").exists()  # and never copied now


@posix_only
def test_a_temporary_folder_holding_a_link_on_a_protected_path_s_way_is_not_written_again(tmp_path):
    """Linux writes a TMPDIR inside the home again: a link there on the way to ~/.zlogout could be
    replaced from inside and the next logout would run another file."""
    from agent_dev.adapters.sandbox_overlap import reopen_temporary
    from agent_dev.adapters.sandbox_paths import NOTE_TMP_LINKED

    home = tmp_path / "home"
    temporary = home / "tmp"
    temporary.mkdir(parents=True)
    link = temporary / "hop"
    assert reopen_temporary(str(temporary), str(temporary), [str(home)]) == ((str(temporary),), "")
    assert reopen_temporary(str(temporary), str(temporary), [str(home)], links=[str(link)]) == ((), NOTE_TMP_LINKED)


@posix_only
def test_a_copy_put_in_place_before_its_record_was_finished_or_a_lost_record_stops_the_run(tmp_path, monkeypatch):
    from agent_dev.adapters import sandbox_env

    class Stopped(BaseException):
        pass

    put = sandbox_env._put

    def put_then_stop(*args):
        put(*args)
        raise Stopped

    home = tmp_path / "home"
    (home / ".npm" / "_cacache").mkdir(parents=True)
    (home / ".npm" / "_cacache" / "hist").write_text("MARK", encoding="utf-8")
    hidden = real(home / ".npm" / "_cacache" / "hist")
    cache = tmp_path / "root" / ("e" * 16)
    monkeypatch.setattr(sandbox_env, "_put", put_then_stop)
    with pytest.raises(Stopped):
        sandbox_env.prepare(str(cache), home, environ={})
    monkeypatch.undo()
    assert (cache / "npm" / "_cacache" / "hist").exists()  # the copy is in place, its record still pending
    assert sandbox_env.prepare(str(cache), home, environ={}, protected=(hidden,))[0] == sandbox_env.STALE_COPY
    # the record lost altogether (a clear stopped half way before T-197, a damaged file): still refused
    (tmp_path / "root" / ".state" / f"{cache.name}.json").unlink()
    assert sandbox_env.prepare(str(cache), home, environ={}, protected=(hidden,))[0] == sandbox_env.STALE_COPY
    sandbox_env.clear(str(cache))
    assert sandbox_env.prepare(str(cache), home, environ={}, protected=(hidden,))[0] == ""


@posix_only
def test_a_start_up_link_to_a_top_folder_refuses_only_when_it_holds_the_worktree(tmp_path):
    top = Path("/", tmp_path.resolve().parts[1])  # /private (macOS) or /tmp (Linux): holds the worktree
    (tmp_path / "wt" / "T" / "src").mkdir(parents=True)
    fish = tmp_path / "home" / ".config" / "fish"
    fish.mkdir(parents=True)
    (fish / "functions").symlink_to(top, target_is_directory=True)
    assert "작업 폴더·캐시와 겹침" in spec(tmp_path).refused
    (fish / "functions").unlink()
    (fish / "functions").symlink_to("/usr", target_is_directory=True)  # a top folder without it: left out
    made = spec(tmp_path)
    assert made.refused == "" and "/usr" not in made.protected_read



def _copied(tmp_path, name):
    """A project cache holding a copy of the npm cache, whose file the history now really is."""
    from agent_dev.adapters import sandbox_env

    home = tmp_path / "home"
    (home / ".npm" / "_cacache").mkdir(parents=True, exist_ok=True)
    (home / ".npm" / "_cacache" / "hist").write_text("MARK", encoding="utf-8")
    cache = tmp_path / "root" / (name * 16)
    assert sandbox_env.prepare(str(cache), home, environ={}, protected=())[0] == ""
    assert (cache / "npm" / "_cacache" / "hist").exists()
    return home, cache, real(home / ".npm" / "_cacache" / "hist")


@posix_only
@pytest.mark.parametrize("record", ["lost", "list", "no-made", "entry-missing", "entry-null", "entry-bad-source",
                                    "entry-no-state", "entry-empty-real"])
def test_a_copy_without_a_usable_record_stops_the_run_even_with_copying_off(tmp_path, record):
    import json

    from agent_dev.adapters import sandbox_env

    home, cache, hidden = _copied(tmp_path, "f")
    state = tmp_path / "root" / ".state" / f"{cache.name}.json"
    damaged = {"list": {"made": 1, "filled": []}, "no-made": {"filled": {}}, "entry-missing": {"made": 1, "filled": {}},
               "entry-null": {"made": 1, "filled": {"npm/_cacache": None}},
               "entry-bad-source": {"made": 1, "filled": {"npm/_cacache": {"source": 5, "method": "복사"}}},
               "entry-no-state": {"made": 1, "filled": {"npm/_cacache": {"source": "/nowhere-t197"}}},
               "entry-empty-real": {"made": 1, "filled": {"npm/_cacache": {"source": "/nowhere-t197", "real": "", "method": "복사"}}}}  # fmt: skip
    if record == "lost":
        state.unlink()
    else:
        state.write_text(json.dumps(damaged[record]), encoding="utf-8")
    off = {sandbox_env.FILL_SWITCH: "off"}
    assert sandbox_env.prepare(str(cache), home, environ=off, protected=(hidden,))[0] == sandbox_env.STALE_COPY
    # With the whole record (or the place's own entry) damaged, where the copy came from is not known:
    # refused even with nothing protected. A place with no entry is the project's own cache.
    unknown = record != "entry-missing"
    assert sandbox_env.prepare(str(cache), home, environ=off, protected=())[0] == (sandbox_env.STALE_COPY if unknown else "")


@posix_only
@pytest.mark.parametrize("other", [{"source": 5}, {"source": "/x"}, "text"])
def test_a_damaged_entry_for_one_tool_never_lets_another_tool_s_copy_through(tmp_path, other):
    """uv's entry damaged (no uv copy there), npm's whole: npm's copy is still checked."""
    import json

    from agent_dev.adapters import sandbox_env

    home, cache, hidden = _copied(tmp_path, "p")
    state = tmp_path / "root" / ".state" / f"{cache.name}.json"
    record = json.loads(state.read_text(encoding="utf-8"))
    record["filled"] = {"uv": other, **record["filled"]}
    state.write_text(json.dumps(record), encoding="utf-8")
    assert not (cache / "uv").exists()
    assert sandbox_env.prepare(str(cache), home, environ={}, protected=(hidden,))[0] == sandbox_env.STALE_COPY


@posix_only
def test_a_copy_recorded_without_where_it_really_came_from_stops_the_run(tmp_path):
    """An earlier version kept only the path it copied from: a link on that path changed since
    would hide where the copy came from, so such a copy is refused until the cache is cleared."""
    import json

    from agent_dev.adapters import sandbox_env

    home, cache, _ = _copied(tmp_path, "q")
    state = tmp_path / "root" / ".state" / f"{cache.name}.json"
    record = json.loads(state.read_text(encoding="utf-8"))
    del record["filled"]["npm/_cacache"]["real"]
    state.write_text(json.dumps(record), encoding="utf-8")
    assert sandbox_env.prepare(str(cache), home, environ={}, protected=())[0] == sandbox_env.STALE_COPY
    sandbox_env.clear(str(cache))
    assert sandbox_env.prepare(str(cache), home, environ={}, protected=())[0] == ""


@posix_only
@pytest.mark.parametrize("copying", ["on", "off"])
def test_a_user_cache_left_out_as_hidden_lets_the_tool_make_its_own_there(tmp_path, copying):
    """~/.zsh_history -> ~/.npm/_cacache/hist: the npm cache is not copied, npm makes its own
    cache in that place from inside, and the next runs still go (after a cache clear too)."""
    from agent_dev.adapters import sandbox_env

    home = tmp_path / "home"
    (home / ".npm" / "_cacache").mkdir(parents=True)
    (home / ".npm" / "_cacache" / "hist").write_text("MARK", encoding="utf-8")
    hidden = real(home / ".npm" / "_cacache" / "hist")
    cache = tmp_path / "root" / ("r" * 16)
    environ = {} if copying == "on" else {sandbox_env.FILL_SWITCH: "off"}
    for _ in range(2):
        assert sandbox_env.prepare(str(cache), home, environ=environ, protected=(hidden,))[0] == ""
        assert not (cache / "npm" / "_cacache").exists()
        (cache / "npm" / "_cacache").mkdir(parents=True)  # npm, from inside
        (cache / "npm" / "_cacache" / "own").write_text("x", encoding="utf-8")
        assert sandbox_env.prepare(str(cache), home, environ=environ, protected=(hidden,))[0] == ""
        assert sandbox_env.prepare(str(cache), home, environ=environ, protected=(hidden,))[0] == ""
        sandbox_env.clear(str(cache))


@posix_only
def test_a_record_lost_with_no_copy_left_starts_again(tmp_path):
    """No copy there when the record went missing: a new record is written (not one that the
    next run would take for a damaged one)."""
    from agent_dev.adapters import sandbox_env

    home, cache, _ = _copied(tmp_path, "s")
    state = tmp_path / "root" / ".state" / f"{cache.name}.json"
    state.unlink()
    sandbox_env.remove_tree(cache / "npm")
    assert sandbox_env.prepare(str(cache), home, environ={}, protected=())[0] == ""
    assert (cache / "npm" / "_cacache" / "hist").exists()  # copied again, recorded in a whole record
    assert sandbox_env.prepare(str(cache), home, environ={}, protected=())[0] == ""


@posix_only
def test_an_old_copy_is_said_in_its_own_words(tmp_path, monkeypatch):
    from agent_dev.adapters import sandbox_env

    s = spec(tmp_path)
    assert s.cache and not s.read_only
    monkeypatch.setattr(sandbox_env, "prepare", lambda *a, **k: (sandbox_env.STALE_COPY, ""))
    with pytest.raises(G.SandboxUnavailable) as caught:
        G._with_cache(s, {})
    assert str(caught.value) == sandbox_env.STALE_COPY  # not inside "the cache differs from how it was made"


@posix_only
def test_a_lost_record_is_not_judged_by_where_the_cache_is_copied_from_now(tmp_path):
    """The copy came from ~/.npm/_cacache; the record is lost and that cache moved away: the copy
    there still holds what the history file was, so the run is refused, not let through."""
    from agent_dev.adapters import sandbox_env

    home, cache, hidden = _copied(tmp_path, "m")
    (tmp_path / "root" / ".state" / f"{cache.name}.json").unlink()
    (home / ".npm").rename(home / ".npm-old")
    assert sandbox_env.prepare(str(cache), home, environ={}, protected=(hidden,))[0] == sandbox_env.STALE_COPY
    assert sandbox_env.prepare(str(cache), home, environ={}, protected=())[0] == sandbox_env.STALE_COPY


@posix_only
def test_a_finished_copy_moved_inside_the_cache_still_stops_the_run(tmp_path):
    from agent_dev.adapters import sandbox_env

    home, cache, hidden = _copied(tmp_path, "n")
    (cache / "npm" / "_cacache").rename(cache / "npm" / "moved")
    assert sandbox_env.prepare(str(cache), home, environ={}, protected=(hidden,))[0] == sandbox_env.STALE_COPY


@posix_only
def test_a_user_cache_that_is_itself_a_link_is_never_copied(tmp_path):
    from agent_dev.adapters import sandbox_env

    home = tmp_path / "home"
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    (elsewhere / "secret").write_text("MARK", encoding="utf-8")
    (home / ".npm").mkdir(parents=True)
    (home / ".npm" / "_cacache").symlink_to(elsewhere, target_is_directory=True)
    cache = tmp_path / "root" / ("o" * 16)
    assert sandbox_env.prepare(str(cache), home, environ={}, protected=())[0] == ""
    assert not (cache / "npm" / "_cacache").exists()


@pytest.mark.skipif(not os.path.isdir("/System/Volumes/Data/private"), reason="macOS firmlinks only")
def test_the_same_folder_under_its_firmlink_name_still_overlaps(tmp_path):
    """/System/Volumes/Data/private/... is the same folder as /private/... (another real path)."""
    from agent_dev.adapters import path_overlap, sandbox_env

    folder = Path(real(tmp_path))
    alias = "/System/Volumes/Data" + str(folder)
    assert os.path.realpath(alias) != str(folder) and os.path.samefile(alias, folder)
    assert path_overlap.nested([alias + "/x"], [folder]) == [alias + "/x"]
    assert path_overlap.holding([folder], [alias + "/x"]) == [folder]
    assert path_overlap.nested([str(folder / "x")], [alias])
    assert sandbox_env._overlaps(alias, path_overlap.overlap_test([folder / "x"]))
    assert sandbox_env._overlaps(str(folder / "x"), path_overlap.overlap_test([alias]))
    assert path_overlap.overlap_test([folder / "x"])(alias) and path_overlap.overlap_test([alias + "/x"])(folder)
    assert not path_overlap.nested([str(tmp_path.parent)], [folder]) and not path_overlap.holding([folder], [str(tmp_path.parent)])


@posix_only
@pytest.mark.skipif(hasattr(os, "geteuid") and os.geteuid() == 0, reason="root renames regardless of the mode")
def test_a_clear_that_fails_to_move_the_cache_keeps_its_record(tmp_path):
    from agent_dev.adapters import sandbox_env

    home, cache, hidden = _copied(tmp_path, "g")
    fill = tmp_path / "root" / ".fill"
    fill.chmod(0o500)  # the move into the trash fails
    try:
        with pytest.raises(OSError):
            sandbox_env.clear(str(cache))
    finally:
        fill.chmod(0o700)
    assert (tmp_path / "root" / ".state" / f"{cache.name}.json").exists() and (cache / "npm" / "_cacache" / "hist").exists()
    assert sandbox_env.prepare(str(cache), home, environ={}, protected=(hidden,))[0] == sandbox_env.STALE_COPY


@posix_only
def test_a_start_up_link_to_a_top_folder_holding_the_project_cache_is_kept(tmp_path):
    from agent_dev.adapters.sandbox_paths import secret_targets

    top = Path("/", tmp_path.resolve().parts[1])
    folder = tmp_path / "home" / ".config" / "fish"
    folder.mkdir(parents=True)
    (folder / "functions").symlink_to(top, target_is_directory=True)
    keep = [tmp_path / "home", Path("/nonexistent-t197/wt")]  # the worktree is not under it
    args = ([folder / "functions"], [], keep, tmp_path / "home")
    assert real(top) in secret_targets(*args, strict=[folder], opened=[str(tmp_path / "cache")])[0]
    assert real(top) not in secret_targets(*args, strict=[folder])[0]  # nothing opened under it: left out
    if os.path.isdir("/System/Volumes/Data" + str(top)):  # the cache named by its macOS firmlink
        alias = "/System/Volumes/Data" + real(tmp_path / "cache")
        (tmp_path / "cache").mkdir()
        assert real(top) in secret_targets(*args, strict=[folder], opened=[alias])[0]


@pytest.mark.skipif(sys.platform != "darwin", reason="macOS volumes ignore case by default")
def test_a_protected_path_written_in_another_case_still_keeps_its_cache_out(tmp_path):
    """~/.zsh_history -> ~/.NPM/_cacache/hist names the same file as ~/.npm/_cacache/hist there
    (by the text too: a place not made yet has no folder to compare)."""
    from agent_dev.adapters import path_overlap, sandbox_env

    assert path_overlap.within("/nowhere-t197/Home/.NPM/x", "/nowhere-t197/home/.npm")

    home = tmp_path / "home"
    (home / ".npm" / "_cacache").mkdir(parents=True)
    (home / ".npm" / "_cacache" / "hist").write_text("MARK", encoding="utf-8")
    hidden = real(home / ".npm" / "_cacache" / "hist").replace("/.npm/", "/.NPM/")
    cache = tmp_path / "root" / ("h" * 16)
    assert sandbox_env.prepare(str(cache), home, environ={}, protected=(hidden,))[0] == ""
    assert not (cache / "npm" / "_cacache").exists()


# ---- T-198 D9: more history, editors' settings and where their links point -----------------


@posix_only
def test_more_history_is_not_read_and_editors_settings_are_not_written(tmp_path):
    """D3: a history kept elsewhere through a link is hidden where it is; an editor's settings are kept from being written."""
    home = tmp_path / "home"
    (home / ".bash_sessions").mkdir(parents=True)
    (tmp_path / "elsewhere").write_text("x", encoding="utf-8")
    (home / ".bash_sessions" / "x").symlink_to(tmp_path / "elsewhere")
    s = spec(tmp_path)
    assert real(home / ".sqlite_history") in s.protected_read and real(tmp_path / "elsewhere") in s.protected_read
    for item in (".vimrc", ".config/nvim"):
        assert real(home / item) in s.protected_write, item
    assert not s.refused, s.refused


@posix_only
@pytest.mark.parametrize("item", [".vimrc", ".config/nvim/lua/settings.lua"])
def test_an_editor_s_settings_in_the_worktree_refuse_the_run(tmp_path, item):
    """D5·H1: an editor's settings file, or a link in its folder, whose place is in the worktree."""
    home, worktree = tmp_path / "home", tmp_path / "wt" / "T" / "src"
    worktree.mkdir(parents=True)
    (worktree / "settings").write_text("x", encoding="utf-8")
    (home / item).parent.mkdir(parents=True, exist_ok=True)
    (home / item).symlink_to(worktree / "settings")
    assert "보호할 위치가 작업 폴더 안에 있거나 작업 폴더·캐시와 겹침" in spec(tmp_path).refused


@posix_only
def test_where_a_link_in_an_editor_s_folder_points_is_kept_from_being_written(tmp_path):
    """H2: written, it would run at the next start of the editor; read, it is the editor's own setting."""
    home = tmp_path / "home"
    (home / ".config" / "nvim" / "lua").mkdir(parents=True)
    (tmp_path / "dotfiles").mkdir()
    (tmp_path / "dotfiles" / "settings.lua").write_text("x", encoding="utf-8")
    link = home / ".config" / "nvim" / "lua" / "settings.lua"
    link.symlink_to(tmp_path / "dotfiles" / "settings.lua")
    s = spec(tmp_path)
    target = real(tmp_path / "dotfiles" / "settings.lua")
    assert target in s.protected_write and target not in s.protected_read and str(link) in s.pinned
    assert not s.refused, s.refused


@posix_only
def test_a_link_in_an_editor_s_folder_pointing_too_wide_is_left_out_and_said(tmp_path):
    """H3."""
    home = tmp_path / "home"
    (home / ".config" / "nvim").mkdir(parents=True)
    (home / ".config" / "nvim" / "x").symlink_to(home)
    s = spec(tmp_path)
    assert real(home) not in s.protected_write and not s.refused
    assert any(n.startswith("나중에 실행되는 폴더 안 링크 ~/.config/nvim/x") for n in s.notes), s.notes


@posix_only
def test_an_editor_s_folder_holding_the_worktree_refuses_the_run(tmp_path):
    """Written there, the editor would run it later (Codex PR② verify 1, P2): what runs later may
    neither lie in nor hold a worktree."""
    (tmp_path / "wt" / "T" / "src").mkdir(parents=True)
    (tmp_path / "home" / ".config").mkdir(parents=True)
    (tmp_path / "home" / ".config" / "nvim").symlink_to(tmp_path / "wt")
    assert "보호할 위치가 작업 폴더 안에 있거나 작업 폴더·캐시와 겹침" in spec(tmp_path).refused


@posix_only
def test_a_link_inside_an_editor_s_linked_folder_is_followed(tmp_path):
    """Codex PR② verify 2 (P2): ``lua`` a link to a folder, ``lua/settings.lua`` in it a link into
    the worktree: the editor reads it at depth 2. Without that inner link the folder is kept from
    being written and the run goes on."""
    (tmp_path / "wt" / "T" / "src").mkdir(parents=True)
    (tmp_path / "wt" / "T" / "src" / "settings.lua").touch()
    lua = tmp_path / "home" / "dotfiles" / "nvim-lua"
    lua.mkdir(parents=True)
    (tmp_path / "home" / ".config" / "nvim").mkdir(parents=True)
    (tmp_path / "home" / ".config" / "nvim" / "lua").symlink_to(lua)
    plain = spec(tmp_path)
    assert not plain.refused and real(lua) in plain.protected_write, plain.refused
    (lua / "settings.lua").symlink_to(tmp_path / "wt" / "T" / "src" / "settings.lua")
    assert "보호할 위치가 작업 폴더 안에 있거나 작업 폴더·캐시와 겹침" in spec(tmp_path).refused


@posix_only
def test_a_link_in_an_editor_s_folder_too_wide_to_keep_is_not_looked_into(tmp_path):
    """A folder holding the worktree behind ``~/.config/nvim/all``: not looked into (a link in it, to
    a file of the worktree, is no editor's setting), only said."""
    (tmp_path / "wt" / "T" / "src").mkdir(parents=True)
    (tmp_path / "wt" / "T" / "src" / "a.txt").touch()
    (tmp_path / "wt" / "to-a").symlink_to(tmp_path / "wt" / "T" / "src" / "a.txt")
    (tmp_path / "home" / ".config" / "nvim").mkdir(parents=True)
    (tmp_path / "home" / ".config" / "nvim" / "all").symlink_to(tmp_path / "wt")
    made = spec(tmp_path)
    assert not made.refused and any("너무 넓어" in n and "쓰기를 막지 않음" in n for n in made.notes), made


@posix_only
def test_a_loop_beside_an_editor_s_linked_folder_does_not_stop_the_look(tmp_path):
    """Codex PR② verify 3·4: links looping to themselves in the editor's folder leave the next
    entries looked at. Entries are listed in no set order: with 24 loops and 5 linked folders, all
    five are found only if no loop stops the look (all five before every loop: about 1 in 118,755)."""
    (tmp_path / "wt" / "T" / "src").mkdir(parents=True)
    nvim = tmp_path / "home" / ".config" / "nvim"
    nvim.mkdir(parents=True)
    for n in range(24):
        (nvim / f"loop{n:02}").symlink_to(nvim / f"loop{n:02}")
    targets = []
    for n in range(5):
        folder, target = tmp_path / "home" / "dotfiles" / f"d{n}", tmp_path / "home" / "kept" / f"t{n}.lua"
        folder.mkdir(parents=True)
        target.parent.mkdir(exist_ok=True)
        target.touch()
        (folder / "settings.lua").symlink_to(target)
        (nvim / f"lua{n}").symlink_to(folder)
        targets.append(real(target))
    made = spec(tmp_path)
    assert not made.refused and set(targets) <= set(made.protected_write), made.refused


@pytest.mark.skipif(sys.platform != "darwin", reason="a volume that ignores case (macOS)")
def test_an_editor_s_wide_link_is_wide_by_any_case_of_its_name(tmp_path):
    """Codex PR② verify 4 (P2): ``…/WT`` is ``…/wt`` on a volume that ignores case: as wide (only said),
    not left among what runs later to refuse the run by the overlap check's own measure."""
    (tmp_path / "wt" / "T" / "src").mkdir(parents=True)
    (tmp_path / "home" / ".config" / "nvim").mkdir(parents=True)
    if not (tmp_path / "WT").exists():
        pytest.skip("this volume tells case apart")
    (tmp_path / "home" / ".config" / "nvim" / "all").symlink_to(tmp_path / "WT")
    made = spec(tmp_path)
    assert not made.refused and any("너무 넓어" in n and "쓰기를 막지 않음" in n for n in made.notes), made.refused


@posix_only
def test_a_folder_left_by_dot_dot_that_is_not_there_refuses_the_run(tmp_path):
    """Codex PR② verify 4 (P2): ``~/.ssh`` through a link, then ``step/..`` with no ``step``: nothing
    to keep in place, and made later it would lead the keys' path elsewhere. Refused; with ``step``
    there, the run goes on."""
    (tmp_path / "wt" / "T" / "src").mkdir(parents=True)
    (tmp_path / "home").mkdir()
    routes = tmp_path / "routes"
    (routes / "keys").mkdir(parents=True)
    (tmp_path / "via").symlink_to(routes)
    (tmp_path / "home" / ".ssh").symlink_to(f"{tmp_path / 'via'}/step/../keys")
    assert "'..'로 지나가는 폴더가 없어" in spec(tmp_path).refused
    (routes / "step").mkdir()
    assert not spec(tmp_path).refused
