"""Shell start-up files, login items, history and more login files in a real isolation (T-197).

A fake home under the test's temporary folder: every shell here starts with HOME set to it, both
inside the isolation and in the control outside it, so the user's own files are never read.
Skipped where the tool cannot run, unless DEVROSTER_SANDBOX_TESTS=required (CI).
"""

import dataclasses
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from types import SimpleNamespace

import pytest

from agent_dev.adapters import gate_sandbox as G

if os.name == "nt":
    pytest.skip("no isolation on Windows (test_startup_files_sandbox covers it)", allow_module_level=True)

G._cache.clear()
TOOL, REASON = G.available()
if TOOL is None:
    if os.environ.get("DEVROSTER_SANDBOX_TESTS") == "required":
        raise RuntimeError(f"isolation is required here but unavailable: {REASON}")
    pytest.skip(f"isolation unavailable: {REASON}", allow_module_level=True)

MARK = "T197-MARK"
# Read by a shell at start or end; each one, when it runs, adds its name to the worktree's marks.
ZSH = (".zshenv", ".zprofile", ".zshrc", ".zlogin", ".zlogout")
BASH = (".bashrc", ".bash_profile", ".bash_login", ".bash_logout", ".profile")
# id: (command, standard input, files in the home, files that must run outside the isolation).
# bash reads the first of .bash_profile, .bash_login and .profile: the later two get their own case.
SHELLS = {
    "zsh -c": (["zsh", "-c", "echo ok"], b"", ZSH, {".zshenv"}),
    "zsh -lc": (["zsh", "-lc", "echo ok"], b"", ZSH, {".zshenv", ".zprofile", ".zlogin"}),
    "zsh -ic": (["zsh", "-ic", "echo ok"], b"", ZSH, {".zshenv", ".zshrc"}),
    # zsh reads .zlogout only when an interactive login shell ends
    "zsh -il": (["zsh", "-il"], b"echo ok\nexit\n", ZSH, {".zshenv", ".zprofile", ".zshrc", ".zlogin", ".zlogout"}),
    "bash -lc": (["bash", "-lc", "echo ok"], b"", BASH, {".bash_profile"}),
    "bash -ic": (["bash", "-ic", "echo ok"], b"", BASH, {".bashrc"}),
    "bash -l": (["bash", "-l"], b"echo ok\nexit\n", BASH, {".bash_profile", ".bash_logout"}),
    "bash -lc .bash_login": (["bash", "-lc", "echo ok"], b"", (".bash_login",), {".bash_login"}),
    "bash -lc .profile": (["bash", "-lc", "echo ok"], b"", (".profile",), {".profile"}),
}
READ = "import sys\nfor p in sys.argv[1:]:\n    try: print('read', open(p, encoding='utf-8').read())\n    except OSError as e: print('blocked', e.errno)"
# After READ: list the two hidden folders (given last by the test is the home), then read a file
# every command needs (its own standard library).
LIST = (
    "\nimport os\nhome = os.environ['HOME']\nfor f in ('Library/LaunchAgents', '.config/fish'):\n"
    "    try: print('listed', sorted(os.listdir(os.path.join(home, f))))\n"
    "    except OSError: print('listed blocked')\nopen(os.__file__, encoding='utf-8').read(1); print('own ok')"
)
WRITE = "import sys\nfor p in sys.argv[1:]:\n    try: open(p, 'a', encoding='utf-8').write('x'); print('wrote')\n    except OSError as e: print('blocked', e.errno)"


@pytest.fixture
def place(tmp_path):
    root = tmp_path.resolve()
    home, source = root / "home", root / "src"
    config = source / ".agent-dev"
    worktree = config / "runtime" / "worktrees" / "T" / "src"
    for folder in (home, root / "mgmt", source / ".git", worktree, root / "defhome"):
        folder.mkdir(parents=True, exist_ok=True)
    locations = SimpleNamespace(environment_file=config / "environment.json", oauth_dir=config / "oauth",
                                config_root=config, worktree_root=config / "runtime" / "worktrees",
                                state_db=config / "state.db")  # fmt: skip
    bindings = {"src": {"worktree": str(worktree), "path": str(source), "common_dir": str(source / ".git")}}
    env = {"PATH": "/usr/bin:/bin:/usr/sbin:/sbin", "HOME": str(home), "LANG": "C", "TERM": "dumb"}

    cli_home, staged = root / "mgmt" / "cli" / "claude", root / "mgmt" / "cli" / "scan" / ("a" * 16)
    for folder, text in ((cli_home, "LOGIN"), (staged, "STAGED")):  # what a CLI and the scanner open again
        folder.mkdir(parents=True)
        (folder / "kept.txt").write_text(text, encoding="utf-8")

    def spec(kind="gate", refused_ok=False):
        mcp = {"cache_anchor": config / "mcp" / "conn-1", "cache_only": True} if kind == "mcp" else {}
        mcp = {"app_home": cli_home} if kind == "cli" else {"readable": (str(staged),)} if kind == "scan" else mcp
        made = G.spec_for({"verification": {"sandbox": "require"}}, bindings={} if mcp else bindings,
                          locations=locations, home=home, management=root / "mgmt", default_home=root / "defhome",
                          kind=kind, timeout=10, **mcp)  # fmt: skip
        if kind == "scan":  # as security_scan makes it: read-only, nothing written
            made = dataclasses.replace(made, read_only=True, writable=(), protected_write=(), pinned=(), refused="")
        assert refused_ok or not made.refused, made.refused
        return made

    return SimpleNamespace(root=root, home=home, worktree=worktree, env=env, spec=spec, cli_home=cli_home, staged=staged)


def run(place, argv, stdin=b"", kind="gate", isolated=True):
    # MCP servers and the scanner open no worktree: they start at / (Linux gives them a fresh /tmp)
    cwd = place.worktree if kind in ("gate", "preview", "cli") else "/"
    wrapped = G.wrap(argv, place.spec(kind), env=dict(place.env), cwd=cwd) if isolated else None
    try:
        if wrapped is not None:
            assert wrapped.isolation["state"] == "isolated"
            argv = wrapped.argv
        result = subprocess.run(argv, cwd=cwd, env=dict(place.env), input=stdin, stdout=subprocess.PIPE,
                                stderr=subprocess.STDOUT, timeout=60, check=False)  # fmt: skip
    finally:
        if wrapped is not None:
            wrapped.release()  # the cache lock it holds
    text = result.stdout.decode("utf-8", errors="replace")
    # A CLI run in a local layout (worktree under .agent-dev): the wrapper's shell warns that it cannot
    # read the worktree's parents. Not about these files; the command itself runs.
    return result.returncode, "".join(line for line in text.splitlines(True) if not line.startswith("shell-init: "))


def python(code, *args):
    return [sys.executable, "-c", code, *[str(a) for a in args]]


@pytest.mark.parametrize("shell", sorted(SHELLS))
def test_every_shell_starts_without_running_the_home_s_start_up_files(place, shell):
    argv, stdin, files, expected = SHELLS[shell]
    found = shutil.which(argv[0], path=place.env["PATH"])
    if not found:
        pytest.skip(f"{argv[0]} not installed")
    marks = place.worktree / "marks"
    for name in files:
        (place.home / name).write_text(f'echo {name} >> "{marks}"\n', encoding="utf-8")
    code, out = run(place, [found, *argv[1:]], stdin, isolated=False)  # the control: these do run outside
    ran = set(marks.read_text(encoding="utf-8").split()) if marks.exists() else set()
    assert code == 0 and "ok" in out.split() and expected <= ran, (shell, out, ran)
    marks.unlink()
    code, out = run(place, [found, *argv[1:]], stdin)
    assert code == 0 and "ok" in out.split(), (shell, out)
    assert not marks.exists(), (shell, marks.read_text(encoding="utf-8"))


@pytest.mark.parametrize("kind", ["gate", "preview", "mcp", "cli", "scan"])
def test_start_up_files_login_items_history_and_new_logins_are_not_read(place, kind):
    files = [".zshrc", ".zshenv", ".bash_profile", ".zsh_history", ".bash_history", ".python_history",
             "Library/LaunchAgents/job.plist", ".config/fish/config.fish", ".pgpass", ".config/hub",
             ".config/git/credentials", ".cargo/credentials.toml", ".op/config"]  # fmt: skip
    for name in files:
        (place.home / name).parent.mkdir(parents=True, exist_ok=True)
        (place.home / name).write_text(MARK, encoding="utf-8")
    (place.home / "linked").write_text(MARK, encoding="utf-8")
    (place.home / ".config" / "fish" / "conf.d").mkdir()
    (place.home / ".config" / "fish" / "conf.d" / "x.fish").symlink_to(place.home / "linked")
    paths = [place.home / name for name in files] + [place.home / ".config/fish/conf.d/x.fish", place.home / "linked"]
    code, out = run(place, python(READ + LIST, *paths), kind=kind)
    lines = out.splitlines()
    assert code == 0 and len(lines) == len(paths) + 3 and MARK not in out, (kind, out)
    assert lines[-1] == "own ok", (kind, out)  # the command itself started and read the files it needs
    listed = lines[-3:-1]  # Library/LaunchAgents and .config/fish
    if TOOL == "sandbox-exec":
        assert all(line == "blocked 1" for line in lines[:-3]) and listed == ["listed blocked"] * 2, (kind, out)
    else:  # bwrap: a hidden file is an empty /dev/null (nodev: refused on open), a folder an empty tmpfs
        assert all(line.startswith("blocked") or line == "read " for line in lines[:-3]), (kind, out)
        assert listed == ["listed []"] * 2, (kind, out)


@pytest.mark.parametrize("kind", ["cli", "scan"])
def test_what_a_cli_or_the_scanner_opens_again_stays_readable_and_start_up_files_do_not(place, kind):
    (place.home / ".zshrc").write_text(MARK, encoding="utf-8")
    opened = (place.cli_home if kind == "cli" else place.staged) / "kept.txt"
    code, out = run(place, python(READ, opened, place.home / ".zshrc"), kind=kind)
    lines = out.splitlines()
    assert code == 0 and lines[0] in ("read LOGIN", "read STAGED") and MARK not in out, (kind, out)
    assert lines[1].startswith("blocked") or lines[1] == "read ", (kind, out)


@pytest.mark.parametrize("where", [".bash_history", ".config/fish/fish_history", ".aws/cache"])
def test_dev_null_stays_writable_when_a_hidden_path_points_at_it(place, where):
    """Directly (a history file) and inside a folder looked into for links (start-up and secret
    folders). The scanner writes nothing anywhere, so this is for the kinds that write."""
    link = place.home / where
    link.parent.mkdir(parents=True, exist_ok=True)
    link.symlink_to("/dev/null")
    for kind in ("gate", "preview", "mcp", "cli"):
        code, out = run(place, python(WRITE, "/dev/null"), kind=kind)
        assert code == 0 and out.split() == ["wrote"], (kind, out)


def test_the_tool_cache_never_shows_a_hidden_login_again(place):
    """~/.cargo/config pointing at the cargo login: through the cache's ``cargo/config`` it is not
    read (macOS: refused; Linux: an empty file), while an ordinary config.toml still is."""
    cargo = place.home / ".cargo"
    cargo.mkdir()
    (cargo / "credentials.toml").write_text(f"[registry]\ntoken = '{MARK}'\n", encoding="utf-8")
    (cargo / "config").symlink_to(cargo / "credentials.toml")
    (cargo / "config.toml").write_text("[net]\nretry = 3\n", encoding="utf-8")
    spec = place.spec()
    G.wrap(python("pass"), spec, env={}, cwd=place.worktree).release()  # makes the cache and its links
    alias, ordinary = Path(spec.cache) / "cargo" / "config", Path(spec.cache) / "cargo" / "config.toml"
    code, out = run(place, python(READ, alias, cargo / "credentials.toml", ordinary))
    lines = out.splitlines()
    assert code == 0 and MARK not in out and lines[2] == "read [net]" and "retry = 3" in lines, out
    if TOOL == "sandbox-exec":
        assert lines[:2] == ["blocked 1", "blocked 1"], out
    else:
        assert lines[0] == "read " and (lines[1].startswith("blocked") or lines[1] == "read "), out


# ---- T-198: more history, editors' settings, a folder ``..`` leaves -------------------------


def test_more_history_is_not_read_inside_and_is_outside(place):
    """D4 (D9): the control outside reads them."""
    names = [".sqlite_history", ".irb_history", ".dbshell", ".bash_sessions/x"]
    for name in names:
        (place.home / name).parent.mkdir(parents=True, exist_ok=True)
        (place.home / name).write_text(MARK, encoding="utf-8")
    paths = [place.home / name for name in names]
    code, out = run(place, python(READ, *paths), isolated=False)
    assert code == 0 and out.count(MARK) == len(names), out
    code, out = run(place, python(READ, *paths))
    assert code == 0 and MARK not in out and len(out.splitlines()) == len(names), out
    assert all(line.startswith("blocked") or line == "read " for line in out.splitlines()), out
    if TOOL == "sandbox-exec":
        assert out.splitlines() == ["blocked 1"] * len(names), out


def test_an_editor_s_settings_are_read_inside_but_not_written(place):
    """H4: the editor reads its settings, kept outside the home and the repository's folder through a
    link (no other rule covers them: written from inside before the link is there); written, they
    would run at its next start outside. Two levels into the editor's folder: only the look into
    what runs later finds it (the home's outbound links stop above, Codex PR② verify 3)."""
    with tempfile.TemporaryDirectory(dir="/var/tmp") as made:  # not /tmp: Linux makes its own there
        target = Path(made).resolve() / "init.lua"
        target.write_text("before", encoding="utf-8")
        code, out = run(place, python(WRITE, target))
        assert code == 0 and out.strip() == "wrote", out
        target.write_text("vim.opt.number = true", encoding="utf-8")
        (place.home / ".config" / "nvim" / "lua").mkdir(parents=True)
        (place.home / ".config" / "nvim" / "lua" / "settings.lua").symlink_to(target)
        code, out = run(place, python(READ, place.home / ".config" / "nvim" / "lua" / "settings.lua"))
        assert code == 0 and out.strip() == "read vim.opt.number = true", out
        code, out = run(place, python(WRITE, target))
        assert code == 0 and out.strip().startswith("blocked"), out
        assert target.read_text(encoding="utf-8") == "vim.opt.number = true"


def test_a_protected_path_leaving_the_worktree_by_dot_dot_never_starts_the_command(place):
    """C7 (M1): ``~/.ssh`` through the worktree's ``sub`` and back out: made a link from inside,
    ``sub`` would move where the keys are. Refused before the command starts; the same keys linked
    without ``..`` run isolated."""
    keys = place.root / "keys"
    keys.mkdir()
    (place.worktree / "sub").mkdir()
    (place.home / ".ssh").symlink_to(f"{place.worktree / 'sub'}/{os.path.relpath(keys, place.worktree / 'sub')}")
    made = place.spec(refused_ok=True)
    assert "보호할 위치가 작업 폴더 안에 있거나 작업 폴더·캐시와 겹침" in made.refused, made.refused
    mark = place.worktree / "started"
    with pytest.raises(G.SandboxUnavailable):
        G.wrap(python(f"open({str(mark)!r}, 'w', encoding='utf-8').write('x')"), made, env=dict(place.env), cwd=place.worktree)
    assert not mark.exists()
    (place.home / ".ssh").unlink()
    (place.home / ".ssh").symlink_to(keys)
    code, out = run(place, python(f"open({str(mark)!r}, 'w', encoding='utf-8').write('x'); print('ok')"))
    assert code == 0 and out.split() == ["ok"] and mark.exists(), out
