"""T-73 1b-2: the narrowed Claude home as rules (every OS; test_cli_sandbox_os runs them)."""

import dataclasses
import os
from pathlib import Path

import pytest

from agent_dev.adapters import gate_sandbox as G
from agent_dev.adapters import sandbox_cli_home as H


def test_a_session_folder_is_named_like_claude_names_it(tmp_path):
    work = tmp_path / "w.t" / "T-1" / "src"
    work.mkdir(parents=True)
    name = H.session_name(work)
    assert name == "".join(c if c.isalnum() and c.isascii() else "-" for c in os.path.realpath(work))
    assert H.session_folder(tmp_path / "home", work) == os.path.join(str(tmp_path / "home"), "projects", name)
    deep = tmp_path / ("x" * 210)
    deep.mkdir()
    assert H.session_folder(tmp_path / "home", deep) == ""  # shortened by Claude its own way: not known


def test_two_worktrees_that_would_share_a_session_folder_are_found(tmp_path):
    root = tmp_path / "worktrees"
    mine, theirs, other = root / "A" / "1-r", root / "A-1" / "r", root / "B" / "r"
    for folder in (mine, theirs, other):
        folder.mkdir(parents=True)
    assert H.same_name(mine, root) == str(theirs)
    assert H.same_name(other, root) == "" and H.same_name(mine, tmp_path / "none") == ""


@pytest.mark.skipif(os.name == "nt", reason="links")
def test_preparing_makes_the_hidden_places_and_refuses_links(tmp_path):
    home = tmp_path / "claude"
    home.mkdir()
    own = H.session_folder(home, tmp_path)
    assert H.prepare(home, own) == ""
    assert all((home / name).is_dir() for name in H.HIDDEN) and (home / "history.jsonl").is_file()
    assert os.path.isdir(own) and (os.stat(own).st_mode & 0o777) == 0o700
    os.rmdir(own)
    os.symlink(tmp_path, own)
    assert "링크" in H.prepare(home, own)
    (home / "history.jsonl").unlink()
    (home / "history.jsonl").symlink_to(tmp_path / "elsewhere")
    os.unlink(own)
    assert "링크" in H.prepare(home, own)


@pytest.mark.skipif(os.name == "nt", reason="hard links")
def test_a_hidden_file_that_is_a_hard_link_of_another_is_refused(tmp_path):
    """Written outside isolation, a hard-linked history.jsonl or CLAUDE.md would change the other
    file too (T-150)."""
    home = tmp_path / "claude"
    home.mkdir()
    own = H.session_folder(home, tmp_path)
    assert H.prepare(home, own) == ""
    assert H.hidden(home, own)[1] == ""
    for name in H.HIDDEN_FILES:
        os.link(home / name, tmp_path / f"{name}.elsewhere")
        assert "하드 링크" in H.hidden(home, own)[1]
        os.unlink(tmp_path / f"{name}.elsewhere")


def test_the_places_are_checked_before_they_are_opened(tmp_path):
    home = tmp_path / "claude"
    (home / "keep").mkdir(parents=True)
    (home / "backups").mkdir()
    own = H.session_folder(home, tmp_path)
    app = str(home.resolve())
    assert "세션 폴더" in H.places(home, app, own)[2]  # nothing prepared yet
    os.makedirs(own)
    assert "준비되지 않았" in H.places(home, app, own)[2]  # the hidden places are not there
    assert H.prepare(home, own) == ""
    found, hidden, why = H.places(home, app, own)
    assert why == "" and found == os.path.join(app, "projects", os.path.basename(own))
    assert os.path.join(app, "keep") in hidden and os.path.join(app, "backups") not in hidden
    assert os.path.join(app, "history.jsonl") in hidden and found not in hidden
    assert "바로 아래" in H.places(home, app, str(home / "todos" / "x"))[2]


def spec_with(tmp_path, **extra):
    home = tmp_path / "mgmt" / "cli" / "claude"
    home.mkdir(parents=True)
    own = H.session_folder(home, tmp_path)
    assert H.prepare(home, own) == ""
    made = G.spec_for({"verification": {"sandbox": "require"}}, bindings={}, locations=None, home=tmp_path / "h",
                      management=tmp_path / "mgmt", default_home=tmp_path / "d", kind="cli", app_home=home,
                      app_own=own, **extra)  # fmt: skip
    assert not made.refused, made.refused
    return made


def test_macos_rules_write_only_the_login_and_the_session_folder(tmp_path):
    spec = spec_with(tmp_path)
    profile, params = G.darwin_profile(spec)
    lines = profile.splitlines()
    read = next(i for i, line in enumerate(lines) if line.startswith("(allow file-read* file-read-data (subpath (param \"A0\")"))
    write = next(i for i, line in enumerate(lines) if "(regex (param \"AW0\"))" in line)
    hide = next(i for i, line in enumerate(lines) if line.startswith("(deny file-read* file-read-data file-write* (subpath (param \"AH0\")"))
    own = next(i for i, line in enumerate(lines) if "(subpath (param \"AO0\"))" in line)
    assert read < write < hide < own  # later rules win
    assert not any(line.startswith("(allow file-read* file-read-data file-write* (subpath (param \"A0\")") for line in lines)
    assert "(?:" not in params["AW0"] and params["AW0"].endswith(r"/(backups/)?\.(credentials|claude)\.json[^/]*$")
    assert params["AO0"] == spec.app_own and spec.app_own in params.values()
    plain = dataclasses.replace(spec, app_own="", app_hidden=())  # the whole home, as in 1a
    assert "(allow file-read* file-read-data file-write* (subpath (param \"A0\")))" in G.darwin_profile(plain)[0]


def test_linux_binds_hide_the_other_places_and_bring_the_session_folder_back(tmp_path):
    spec = spec_with(tmp_path)
    args = G.bwrap_args(spec, environ={}, uid=None)
    joined = [tuple(args[i : i + 3]) for i in range(len(args) - 2)]
    assert ("--bind", spec.app_home, spec.app_home) in joined and ("--bind", spec.app_own, spec.app_own) in joined
    projects = os.path.dirname(spec.app_own)
    assert ("--tmpfs", projects, "--bind") in joined or args[args.index(projects) - 1] == "--tmpfs"
    history = os.path.join(spec.app_home, "history.jsonl")
    assert args[args.index(history) - 2 : args.index(history)] == ["--dev-bind", "/dev/null"]
    order = [p for p in args if p in (spec.app_home, projects, spec.app_own)]
    assert order.index(spec.app_home) < order.index(projects) < order.index(spec.app_own)  # shallower first


@pytest.mark.skipif(os.name == "nt", reason="links")
def test_the_settings_file_is_read_again_only_as_that_real_file(tmp_path):
    folder = tmp_path / "mgmt" / "cli" / "claude-settings"
    folder.mkdir(parents=True)
    settings = folder / "abc.json"
    settings.write_text("{}", encoding="utf-8")
    spec = spec_with(tmp_path, readable=[settings])
    assert spec.readable == (str(settings.resolve()),)
    link = folder / "link.json"
    link.symlink_to(settings)
    made = G.spec_for({}, bindings={}, locations=None, home=tmp_path / "h", management=tmp_path / "mgmt",
                      default_home=tmp_path / "d", kind="cli", readable=[link])  # fmt: skip
    assert "실제 파일이 아님" in made.refused
    other = tmp_path / "mgmt" / "cli" / "codex"
    other.mkdir()
    made = G.spec_for({}, bindings={}, locations=None, home=tmp_path / "h", management=tmp_path / "mgmt",
                      default_home=tmp_path / "d", kind="cli", readable=[other])  # fmt: skip
    assert "보호 위치와 겹침" in made.refused  # only Claude's settings file comes back


def test_a_kept_file_inside_a_hidden_place_is_refused(tmp_path):
    """Linux binds a kept file's folders again: over a hidden tmpfs they would open it again."""
    home = tmp_path / "mgmt" / "cli" / "claude"
    (home / ".gemini").mkdir(parents=True)
    (home / ".gemini" / "DEVROSTER-a.md").write_text("RULES", encoding="utf-8")
    (home / "top.md").write_text("RULES", encoding="utf-8")
    own = H.session_folder(home, tmp_path)
    assert H.prepare(home, own) == ""
    other = os.path.join(home, "projects", "other")
    os.makedirs(other)
    (tmp_path / "x").mkdir()
    for kept in (home / ".gemini" / "DEVROSTER-a.md", os.path.join(other, "a.md"), os.path.join(own, "a.md")):
        if not os.path.exists(kept):
            open(kept, "w").close()
        made = G.spec_for({}, bindings={}, locations=None, home=tmp_path / "h", management=tmp_path / "mgmt",
                          default_home=tmp_path / "d", kind="cli", app_home=home, app_own=own, app_kept=[kept])  # fmt: skip
        assert "가린 위치" in made.refused, kept
    made = G.spec_for({}, bindings={}, locations=None, home=tmp_path / "h", management=tmp_path / "mgmt",
                      default_home=tmp_path / "d", kind="cli", app_home=home, app_own=own, app_kept=[home / "top.md"])  # fmt: skip
    assert not made.refused and made.app_kept


def test_a_session_folder_that_cannot_be_named_refuses_instead_of_opening_the_whole_home(tmp_path):
    home = tmp_path / "mgmt" / "cli" / "claude"
    home.mkdir(parents=True)
    deep = tmp_path / ("L" * 210)
    deep.mkdir()
    own = H.session_folder(home, deep)
    assert own == "" and H.prepare(home, H.session_folder(home, tmp_path)) == ""
    made = G.spec_for({}, bindings={}, locations=None, home=tmp_path / "h", management=tmp_path / "mgmt",
                      default_home=tmp_path / "d", kind="cli", app_home=home, app_own=own)  # fmt: skip
    assert "세션 폴더" in made.refused and made.app_hidden == ()
    whole = G.spec_for({}, bindings={}, locations=None, home=tmp_path / "h", management=tmp_path / "mgmt",
                       default_home=tmp_path / "d", kind="cli", app_home=home)  # fmt: skip
    assert not whole.refused and whole.app_own == ""  # not asked for: the whole home, as in 1a


def gemini_home(tmp_path):
    home = tmp_path / "mgmt" / "cli" / "gemini"
    (home / ".gemini").mkdir(parents=True)
    for rel in ("system-settings.json", ".gemini/settings.json", ".gemini/oauth_creds.json",
                ".gemini/DEVROSTER-" + "a" * 20 + ".md"):  # fmt: skip
        (home / rel).write_text("x", encoding="utf-8")
    (home / ".gemini" / "tmp").mkdir()
    (home / "context-file-name").write_text("DEVROSTER-" + "a" * 20 + ".md\n", encoding="utf-8")
    (home / ".gemini" / ("DEVROSTER-" + "b" * 20 + ".md")).write_text("old note", encoding="utf-8")
    return home


def gemini_spec(tmp_path, home, **extra):
    return G.spec_for({"verification": {"sandbox": "require"}}, bindings={}, locations=None, home=tmp_path / "h",
                      management=tmp_path / "mgmt", default_home=tmp_path / "d", kind="cli", app_home=home,
                      app_tool="gemini", **extra)  # fmt: skip


def test_gemini_reads_only_its_own_files_and_writes_nothing_in_its_home(tmp_path):
    home = gemini_home(tmp_path)
    spec = gemini_spec(tmp_path, home)
    app = str(home.resolve())
    assert not spec.refused, spec.refused
    assert spec.app_tool == "gemini" and spec.app_own == "" and spec.app_hidden == ()
    assert os.path.join(app, ".gemini/oauth_creds.json") in spec.app_read
    assert os.path.join(app, "system-settings.json") not in spec.app_read  # DevRoster's, the run reads its call's file
    assert os.path.join(app, ".gemini/DEVROSTER-" + "a" * 20 + ".md") in spec.app_read
    assert os.path.join(app, ".gemini/DEVROSTER-" + "b" * 20 + ".md") not in spec.app_read  # only the named note
    assert not any(Path(os.path.relpath(p, app)).as_posix().startswith(".gemini/tmp") for p in spec.app_read)
    profile, params = G.darwin_profile(spec)
    assert "(allow file-read* file-read-data (literal (param \"GR0\"))" in profile
    assert not [k for k in params if k.startswith(("AW", "AO", "AH"))]  # no write rule, no session folder, no hidden list
    assert "file-write*" not in "\n".join(line for line in profile.splitlines() if "GR" in line or "GM" in line)
    args = G.bwrap_args(spec, environ={}, uid=None)
    assert args[args.index(app) - 1] == "--tmpfs"  # writes in the home are thrown away
    oauth = os.path.join(app, ".gemini/oauth_creds.json")
    assert args[args.index(oauth) - 1] == "--ro-bind" and args.index(app) < args.index(oauth)


@pytest.mark.skipif(os.name == "nt", reason="links")
def test_a_gemini_file_that_is_a_link_or_shared_is_refused(tmp_path):
    home = gemini_home(tmp_path)
    (home / ".gemini" / "google_accounts.json").symlink_to(tmp_path / "elsewhere")
    assert "일반 파일이 아님" in gemini_spec(tmp_path, home).refused
    (home / ".gemini" / "google_accounts.json").unlink()
    os.link(home / ".gemini" / "settings.json", tmp_path / "hard")
    assert "일반 파일이 아님" in gemini_spec(tmp_path, home).refused
    assert "모르는 AI CLI" in G.spec_for({}, bindings={}, locations=None, home=tmp_path / "h", management=tmp_path / "mgmt",
                                         default_home=tmp_path / "d", kind="cli", app_home=home, app_tool="codex").refused


def test_a_gemini_call_s_input_files_are_read_again_as_exact_real_files(tmp_path):
    home = gemini_home(tmp_path)
    call = tmp_path / "mgmt" / "cli" / "gemini-run" / ("0123456789abcdef")
    call.mkdir(parents=True)
    policy = call / "policy.toml"
    policy.write_text("rules", encoding="utf-8")
    spec = gemini_spec(tmp_path, home, readable=[policy])
    assert not spec.refused and str(policy.resolve()) in spec.readable
    odd = tmp_path / "mgmt" / "cli" / "gemini-run" / "not-a-call"
    odd.mkdir()
    (odd / "policy.toml").write_text("x", encoding="utf-8")
    assert "보호 위치와 겹침" in gemini_spec(tmp_path, home, readable=[odd / "policy.toml"]).refused
    if os.name != "nt":
        os.link(policy, tmp_path / "hard")
        assert "실제 파일이 아님" in gemini_spec(tmp_path, home, readable=[policy]).refused


CLAUDE_DARWIN = [
    "(allow file-read* file-read-data (subpath A0))",
    "(allow file-write* (regex AW0))",
    "(deny file-read* file-read-data file-write* " + " ".join(f"(subpath AH{i})" for i in range(12))
    + " (literal AF0) (literal AF1))",
    "(allow file-read-metadata (literal AS0))",
    "(allow file-read* file-read-data file-write* (subpath AO0))",
    "(deny file-link (subpath AX0))",
    "(deny file-write-create (require-all (subpath AY0) (vnode-type SYMLINK)))",
    "(deny PIN " + " ".join(f"(literal AL{i})" for i in range(16)) + ")",
    "(allow file-read* file-read-data (subpath RD0))",
    "(deny file-write* (subpath RW0))",
    "(deny PIN (literal RP...))",
]
CLAUDE_LINUX = [("--bind", "."), ("--dev-bind", "CLAUDE.md"), ("--tmpfs", "agents"), ("--tmpfs", "commands"),
                ("--tmpfs", "debug"), ("--tmpfs", "file-history"), ("--dev-bind", "history.jsonl"), ("--tmpfs", "output-styles"),
                ("--tmpfs", "plans"), ("--tmpfs", "projects"), ("--tmpfs", "session-env"), ("--tmpfs", "shell-snapshots"),
                ("--tmpfs", "skills"), ("--tmpfs", "statsig"), ("--tmpfs", "todos"), ("--bind", "projects/<own>"),
                ("--ro-bind", "../claude-settings/abc.json")]  # fmt: skip


def test_claude_s_narrowed_rules_keep_their_shape(tmp_path):
    """T-73 1c-1: the Gemini rules came in beside Claude's; Claude's (1b-2) stay exactly as they were."""
    import re

    from agent_dev.adapters import sandbox_ipc

    root = tmp_path.resolve()
    settings = root / "mgmt" / "cli" / "claude-settings" / "abc.json"
    settings.parent.mkdir(parents=True)
    settings.write_text("{}", encoding="utf-8")
    spec = spec_with(tmp_path, readable=[settings])

    def group(prefix, paths, kind="subpath"):
        return " ".join(f"{prefix}{i}" if kind == "param-only" else f"({kind} {prefix}{i})" for i in range(len(paths)))

    lines = [line.replace(sandbox_ipc.PIN_OPS, "PIN") for line in H.darwin(spec, group)]
    lines[-1] = re.sub(r"(\(literal RP\d+\) ?)+", "(literal RP...)", lines[-1])  # as deep as the temporary folder
    assert lines == CLAUDE_DARWIN
    mounts, again = {}, []
    H.linux(spec, mounts, again)
    own = Path(os.path.relpath(spec.app_own, spec.app_home)).as_posix()
    binds = [(mounts[p][0], Path(os.path.relpath(p, spec.app_home)).as_posix().replace(own, "projects/<own>")) for p in again]
    assert binds == CLAUDE_LINUX


@pytest.mark.skipif(os.name == "nt", reason="links")
def test_what_runs_later_in_a_gemini_home_is_kept_from_being_written_and_runs(tmp_path):
    """Gemini's home is read-only in the run (Codex PR② verify 1·2, P3): an editor's settings there
    are kept from being written like anywhere else, and no write-again overlap refuses the run."""
    home = gemini_home(tmp_path)
    (tmp_path / "h").mkdir()
    (tmp_path / "h" / ".vimrc").symlink_to(home / ".gemini" / "settings.json")
    spec = gemini_spec(tmp_path, home)
    settings = str((home / ".gemini" / "settings.json").resolve())
    assert not spec.refused and settings in spec.protected_write, spec.refused
    args = G.bwrap_args(spec, environ={}, uid=None)
    assert args[args.index(str(home.resolve())) - 1] == "--tmpfs"
