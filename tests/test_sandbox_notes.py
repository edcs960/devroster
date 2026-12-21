"""T-111 stage 1: what the isolation left out is said (the evidence, the preview, the AI CLI log),
the user temporary folder found again after a failure and never guessed wider, and the hint's macOS
mark. (The JVM attach socket exception of stage 1 was removed in T-120.)"""

import os
import re
import sys
import tempfile
from types import SimpleNamespace

import pytest

from agent_dev.adapters import gate_sandbox as G
from agent_dev.adapters import sandbox_ipc
from agent_dev.adapters import sandbox_paths as P

posix_only = pytest.mark.skipif(os.name == "nt", reason="links")


def spec(tmp_path, **extra):
    bindings = {"source": {"worktree": str(tmp_path / "wt" / "T" / "src"), "path": str(tmp_path / "src"),
                           "common_dir": str(tmp_path / "src" / ".git")}}  # fmt: skip
    extra.setdefault("user_tmp", "/private/var/folders/a/b")
    return G.spec_for({"verification": {"sandbox": "prefer"}}, bindings=bindings, home=tmp_path / "home",
                      management=tmp_path / "mgmt", default_home=tmp_path / "defhome", timeout=10, **extra)  # fmt: skip


def test_the_blocked_hint_says_the_tmp_advice_is_for_macos():
    assert "macOS에서는" in G.BLOCKED_HINT and "/tmp 경로를 직접 쓰지 말고" in G.BLOCKED_HINT


@posix_only
def test_a_temporary_folder_left_closed_and_a_wide_secret_link_are_said_without_their_paths(tmp_path):
    home = tmp_path / "home"
    (home / ".ssh").mkdir(parents=True)
    (home / ".ssh" / "everything").symlink_to("/")
    (home / "elsewhere").mkdir()
    (home / "t2").symlink_to(home / "elsewhere")
    s = spec(tmp_path, tempdir=str(home / "t2"))
    assert s.reopen == () and P.NOTE_TMP_LINKED in s.notes
    assert P.NOTE_WIDE_LINK.format(name="~/.ssh/everything") in s.notes
    isolation = {"state": "isolated", "tool": "sandbox-exec", "network": False, "notes": list(s.notes)}
    shown = G.with_evidence("failed", isolation, failed=True)
    assert f"[격리 참고: {P.NOTE_TMP_LINKED}]" in shown and str(tmp_path) not in shown
    assert G.Spec.from_json(s.to_json()).notes == s.notes
    (home / "tmp").mkdir()
    assert not spec(tmp_path, tempdir=str(home / "tmp")).notes[1:]  # a real folder: only the wide link said


def test_an_unknown_user_temporary_folder_is_said_and_stops_an_isolated_gemini(tmp_path, monkeypatch):
    monkeypatch.setattr(sys, "platform", "darwin")
    s = spec(tmp_path, user_tmp="")
    assert P.NOTE_USER_TMP in s.notes and not s.refused
    home = tmp_path / "mgmt" / "cli" / "gemini"
    home.mkdir(parents=True)
    gemini = spec(tmp_path, user_tmp="", kind="cli", app_home=home, app_tool="gemini")
    assert "Gemini IDE" in gemini.refused
    assert not spec(tmp_path, kind="cli", app_home=home, app_tool="gemini").refused  # known: runs


def test_the_user_temporary_folder_is_asked_again_after_a_failure(monkeypatch):
    monkeypatch.setattr(sys, "platform", "darwin")
    monkeypatch.setattr(sandbox_ipc, "_USER_TMP", {})
    answers, now = ["", "", "/private/var/folders/xy/zz"], [100.0]
    monkeypatch.setattr(sandbox_ipc, "_getconf", lambda: answers.pop(0))
    monkeypatch.setattr(sandbox_ipc, "_from_tmpdir", lambda environ: "")
    clock = lambda: now[0]
    assert sandbox_ipc.user_tmp(clock=clock) == ""
    now[0] += sandbox_ipc.USER_TMP_RETRY - 1
    assert sandbox_ipc.user_tmp(clock=clock) == "" and len(answers) == 2  # not asked again yet
    now[0] += 2
    assert sandbox_ipc.user_tmp(clock=clock) == "" and len(answers) == 1
    now[0] += sandbox_ipc.USER_TMP_RETRY + 1
    assert sandbox_ipc.user_tmp(clock=clock) == "/private/var/folders/xy/zz" and answers == []
    assert sandbox_ipc.user_tmp(clock=clock) == "/private/var/folders/xy/zz"  # kept once found


@posix_only
def test_tmpdir_stands_in_only_when_it_is_exactly_this_user_s_temporary_folder(tmp_path, monkeypatch):
    real = os.path.realpath(tempfile.gettempdir())
    if sys.platform == "darwin" and P.Path(real).parts[:4] == ("/", "private", "var", "folders"):
        assert sandbox_ipc._from_tmpdir({"TMPDIR": real + "/"}) == os.path.dirname(real)
        assert sandbox_ipc._from_tmpdir({"TMPDIR": real.removeprefix("/private")}) == os.path.dirname(real)
    (tmp_path / "link").symlink_to(real)
    for value in ("/tmp", "", "var/folders/ab/cd/T", str(tmp_path / "link"), str(tmp_path)):
        assert sandbox_ipc._from_tmpdir({"TMPDIR": value}) == "", value
    shaped = tmp_path / "T"
    shaped.mkdir(mode=0o755)
    monkeypatch.setattr(sandbox_ipc, "USER_TMP_SHAPE", re.compile(re.escape(str(shaped.resolve()))))
    assert sandbox_ipc._from_tmpdir({"TMPDIR": str(shaped.resolve())}) == ""  # not 0700
    shaped.chmod(0o700)
    assert sandbox_ipc._from_tmpdir({"TMPDIR": str(shaped.resolve())}) == str(tmp_path.resolve())
    monkeypatch.setattr(os, "getuid", lambda: os.stat(shaped).st_uid + 1)
    assert sandbox_ipc._from_tmpdir({"TMPDIR": str(shaped.resolve())}) == ""  # another user's


def test_an_isolated_cli_says_what_was_left_out_in_its_live_log(tmp_path, monkeypatch):
    from agent_dev.adapters import cli_sandbox

    said = []
    monkeypatch.setattr(G, "wrap", lambda command, spec, *, env, cwd: G.Wrapped(["SANDBOX", *command],
                        {"state": "isolated", "notes": [P.NOTE_USER_TMP]}))  # fmt: skip
    home = tmp_path.resolve() / "cli" / "claude"
    home.mkdir(parents=True)
    work = tmp_path.resolve() / "w" / "T" / "src"
    work.mkdir(parents=True)
    runner = SimpleNamespace(workspace_path=str(work), timeout_seconds=30, read_only_dirs=[],
                             live_log=SimpleNamespace(note=said.append))  # fmt: skip
    maker = lambda network, timeout, **cli: G.Spec(mode="require")
    cli_sandbox.wrapper(maker, runner)(["/bin/claude"], {"CLAUDE_CONFIG_DIR": str(home)})
    assert said == [f"[격리 참고: {P.NOTE_USER_TMP}]"]


@posix_only
def test_many_wide_secret_links_make_one_note_and_every_note_is_kept(tmp_path):
    """3rd review: eleven or more notes were cut to ten when read back; links now make one note."""
    home = tmp_path / "home"
    (home / ".ssh").mkdir(parents=True)
    for index in range(12):
        (home / ".ssh" / f"wide{index:02d}").symlink_to("/")
    (home / "elsewhere").mkdir()
    (home / "t2").symlink_to(home / "elsewhere")
    s = spec(tmp_path, tempdir=str(home / "t2"))
    wide = [n for n in s.notes if n.startswith("비밀 폴더 안 링크")]
    assert len(wide) == 1 and "외 9개" in wide[0] and P.NOTE_TMP_LINKED in s.notes


def test_a_linux_command_allowed_the_network_is_told_what_it_still_reaches(tmp_path, monkeypatch):
    """T-111 3b-0: the host's network namespace (localhost debug ports, abstract unix sockets)."""
    monkeypatch.setattr(sys, "platform", "linux")
    assert P.NOTE_LINUX_NETWORK in spec(tmp_path, network=True).notes
    assert P.NOTE_LINUX_NETWORK not in spec(tmp_path, network=False).notes  # its own namespace
    monkeypatch.setattr(sys, "platform", "darwin")
    assert P.NOTE_LINUX_NETWORK not in spec(tmp_path, network=True).notes  # macOS denies the debug ports


def test_a_temporary_folder_inside_a_protected_place_is_not_opened_again(tmp_path):
    """T-131: opened again, a temporary folder inside a protected place (here the home's .ssh) would
    be read and written there; one beside it still is."""
    home = tmp_path / "home"
    for folder in (home / ".ssh" / "tmp", home / "tmp"):
        folder.mkdir(parents=True)
    inside = spec(tmp_path, tempdir=str(home / ".ssh" / "tmp"))
    assert inside.reopen == () and P.NOTE_TMP_PROTECTED in inside.notes
    beside = spec(tmp_path, tempdir=str(home / "tmp"))
    assert beside.reopen == (os.path.realpath(home / "tmp"),) and P.NOTE_TMP_PROTECTED not in beside.notes


def test_a_temporary_folder_inside_the_cache_root_is_not_opened_again(tmp_path):
    """T-149: TMPDIR set to the cache root or another project's cache would open that cache for
    reading, writing and running: not opened again, with a note."""
    from agent_dev.adapters import gate_sandbox as G
    from agent_dev.adapters import sandbox_env

    home = tmp_path / "home"
    root = home / "caches" / "sbx"
    other = root / "otherkey"
    other.mkdir(parents=True)
    base = {"bindings": {}, "home": home, "management": tmp_path / "mgmt", "default_home": tmp_path / "defhome",
            "cache_anchor": tmp_path / "cfg", "environ": {sandbox_env.CACHE_OVERRIDE: str(root)}}  # fmt: skip
    for tempdir in (root, other):
        s = G.spec_for({"verification": {"sandbox": "prefer"}}, tempdir=str(tempdir), **base)
        assert s.reopen == () and any("보호하는 위치" in note for note in s.notes), (tempdir, s.notes)
