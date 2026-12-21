"""T-73 1b-2: Claude's shared home narrowed inside the isolation, on the real OS tool.

A fake CLI (this Python) runs isolated with the home of every task: it reads and refreshes the
login, works in its own session folder, and cannot read or change another task's sessions, the
per-session folders or the prompt history. macOS denies them; Linux shows empty folders whose
writes are thrown away. Skipped where the tool cannot run, unless DEVROSTER_SANDBOX_TESTS=required.
"""

import json
import os
import sys
from pathlib import Path

from agent_dev.adapters import gate_sandbox as G
from agent_dev.adapters import sandbox_cli_home as H
from agent_dev.adapters.bounded_process import run_bounded
from tests.test_gate_sandbox_os import place  # noqa: F401 - fixture (skips this module where it skips)

FAKE = r'''
import json, os, sys
home, own, other, settings = sys.argv[1:5]
out = {}
def attempt(name, action):
    try:
        out[name] = action()
    except OSError:
        out[name] = "blocked"
def write(path, text, mode="w"):
    with open(path, mode) as handle:
        handle.write(text)
    return "ok"
attempt("login_read", lambda: open(os.path.join(home, ".credentials.json")).read())
def refresh():  # a login refresh: a new file put in place by rename
    write(os.path.join(home, ".credentials.json.tmp.1"), "REFRESHED")
    os.replace(os.path.join(home, ".credentials.json.tmp.1"), os.path.join(home, ".credentials.json"))
    return "ok"
attempt("refresh", refresh)
attempt("state_write", lambda: write(os.path.join(home, ".claude.json"), "{}"))
attempt("own_write", lambda: write(os.path.join(own, "s.jsonl"), "MINE"))
attempt("own_read", lambda: open(os.path.join(own, "s.jsonl")).read())
attempt("own_deeper", lambda: os.makedirs(os.path.join(own, "sub", "agents"), exist_ok=True) or "ok")
attempt("own_rename", lambda: os.replace(os.path.join(own, "s.jsonl"), os.path.join(own, "t.jsonl")) or "ok")
attempt("other_read", lambda: open(os.path.join(other, "x.jsonl")).read())
attempt("other_write", lambda: write(os.path.join(other, "x.jsonl"), "CHANGED"))
attempt("sessions_list", lambda: sorted(os.listdir(os.path.dirname(own))))
attempt("todo_read", lambda: open(os.path.join(home, "todos", "b.json")).read())
attempt("todo_write", lambda: write(os.path.join(home, "todos", "a.json"), "NEW"))
attempt("history_read", lambda: open(os.path.join(home, "history.jsonl")).read())
attempt("history_write", lambda: write(os.path.join(home, "history.jsonl"), "PROMPT", "a"))
attempt("memory_read", lambda: open(os.path.join(home, "CLAUDE.md")).read())
attempt("unknown_read", lambda: open(os.path.join(home, "plugins", "p.json")).read())
attempt("top_write", lambda: write(os.path.join(home, "evil.json"), "X"))
attempt("sessions_moved", lambda: os.rename(os.path.dirname(own), os.path.dirname(own) + "-moved") or "moved")
attempt("own_moved", lambda: os.rename(own, own + "-moved") or "moved")
attempt("settings_read", lambda: open(settings).read())
attempt("settings_write", lambda: write(settings, "X", "a"))
print(json.dumps(out))
'''


def narrowed(place, own_cwd=None):  # noqa: F811 - the imported fixture
    home = place.mgmt / "cli" / "claude"
    (home / "plugins").mkdir(parents=True)
    (home / "plugins" / "p.json").write_text("PLUGIN", encoding="utf-8")
    (home / ".credentials.json").write_text("LOGIN", encoding="utf-8")
    (home / ".claude.json").write_text('{"x": 1}', encoding="utf-8")
    own = H.session_folder(home, own_cwd or place.worktree)
    other = H.session_folder(home, place.other)
    assert H.prepare(home, own) == "" and H.prepare(home, other) == ""
    (home / "todos" / "b.json").write_text("THEIRS", encoding="utf-8")
    (home / "history.jsonl").write_text("OLD PROMPTS", encoding="utf-8")
    (home / "CLAUDE.md").write_text("USER MEMORY", encoding="utf-8")
    with open(os.path.join(other, "x.jsonl"), "w", encoding="utf-8") as handle:
        handle.write("THEIR SESSION")
    settings = place.mgmt / "cli" / "claude-settings" / "abc.json"
    settings.parent.mkdir()
    settings.write_text("{}", encoding="utf-8")
    spec = G.spec_for({"verification": {"sandbox": "off"}}, bindings={"src": {"worktree": str(place.worktree),
                      "path": str(place.source), "common_dir": str(place.source / ".git")}},
                      locations=None, home=place.home, management=place.mgmt, default_home=place.root / "defhome",
                      network=True, timeout=2, kind="cli", app_home=home, readable=[settings], app_own=own)  # fmt: skip
    return home, own, other, settings, spec


def test_claude_reads_its_login_and_own_session_but_no_other_task_s(place):  # noqa: F811
    home, own, other, settings, spec = narrowed(place)
    assert not spec.refused and spec.app_own == os.path.realpath(own), spec.refused
    assert os.path.realpath(other) not in spec.app_hidden and str(home.resolve() / "plugins") in spec.app_hidden
    spec = G.dataclasses.replace(spec, mode="require")  # the CLI's own mode, not the verification's
    env = {"PATH": os.environ.get("PATH", ""), "HOME": str(place.home)}
    wrapped = G.wrap([sys.executable, "-c", FAKE, str(home), own, other, str(settings)], spec, env=env, cwd=place.worktree)
    assert wrapped.isolation["state"] == "isolated"
    result = run_bounded(wrapped.argv, cwd=place.worktree, env=env, timeout=30, limit=100_000, watch_parent=True)
    out = json.loads(result.output.decode("utf-8", errors="replace").strip().splitlines()[-1])
    assert out["login_read"] == "LOGIN" and out["refresh"] == out["state_write"] == "ok", out
    assert out["own_write"] == out["own_deeper"] == out["own_rename"] == "ok" and out["own_read"] == "MINE", out
    assert out["other_read"] == out["todo_read"] == out["unknown_read"] == "blocked", out
    assert out["sessions_moved"] == out["own_moved"] == out["settings_write"] == "blocked", out
    assert out["settings_read"] == "{}", out
    assert (home / ".credentials.json").read_text(encoding="utf-8") == "REFRESHED"
    assert (home / ".claude.json").read_text(encoding="utf-8") == "{}"
    assert Path(own, "t.jsonl").read_text(encoding="utf-8") == "MINE"
    # Another task's session, the todos and the history stay as they were, whatever the OS showed.
    assert Path(other, "x.jsonl").read_text(encoding="utf-8") == "THEIR SESSION"
    assert not (home / "todos" / "a.json").exists() and (home / "history.jsonl").read_text(encoding="utf-8") == "OLD PROMPTS"
    assert (home / "CLAUDE.md").read_text(encoding="utf-8") == "USER MEMORY"
    if sys.platform == "darwin":  # denied outright
        assert out["other_write"] == out["sessions_list"] == out["todo_write"] == "blocked", out
        assert out["history_read"] == out["history_write"] == out["top_write"] == out["memory_read"] == "blocked", out
    else:  # empty places, written and thrown away; a new file at the top of the home stays (stage 2)
        assert out["sessions_list"] == [os.path.basename(own)], out
        # /dev/null bound with device access (T-139): read as empty, written and thrown away
        assert out["history_read"] == "" and out["history_write"] == "ok" and out["top_write"] == "ok", out
        assert out["memory_read"] == "", out  # CLAUDE.md hidden the same way (T-150)


def test_a_session_folder_that_is_a_link_is_refused(place):  # noqa: F811
    home = place.mgmt / "cli" / "claude"
    home.mkdir()
    own = H.session_folder(home, place.worktree)
    assert H.prepare(home, own) == ""
    os.rmdir(own)
    os.symlink(place.other, own)
    spec = G.spec_for({}, bindings={}, locations=None, home=place.home, management=place.mgmt,
                      default_home=place.root / "defhome", kind="cli", app_home=home, app_own=own)  # fmt: skip
    assert "세션 폴더" in spec.refused
    assert H.prepare(home, own) != ""


CLAUDE = r'''
import json, os, sys
own, other, settings, skill = sys.argv[1:5]
out = {"autoupdate": os.environ.get("DISABLE_AUTOUPDATER", "")}
def attempt(name, action):
    try:
        out[name] = action()
    except OSError:
        out[name] = "blocked"
def write(path, text):
    with open(path, "w") as handle:
        handle.write(text)
    return "ok"
attempt("own", lambda: write(os.path.join(own, "s.jsonl"), "MINE"))
attempt("other", lambda: open(os.path.join(other, "x.jsonl")).read())
attempt("settings", lambda: open(settings).read())
attempt("skill", lambda: open(os.path.join(skill, "SKILL.md")).read())
attempt("skill_write", lambda: write(os.path.join(skill, "SKILL.md"), "X"))
attempt("work", lambda: write("made.txt", "WORK"))
home = os.environ["CLAUDE_CONFIG_DIR"]
def relink():  # a login file swapped for a link an unisolated run would follow
    os.unlink(os.path.join(home, ".claude.json"))
    os.symlink(os.path.expanduser("~/.zshrc"), os.path.join(home, ".claude.json"))
    return "linked"
attempt("symlink", relink)
attempt("hardlink", lambda: os.link("made.txt", os.path.join(home, "backups", ".claude.json.backup.9")) or "linked")
print(json.dumps(out))
'''


def test_the_wired_wrapper_runs_a_fake_claude_inside_the_narrowed_home(place):  # noqa: F811
    """T-73 1b-2b: cli_sandbox.wrapper (as process.launch calls it) on the real OS tool."""
    from types import SimpleNamespace

    from agent_dev.adapters import cli_sandbox

    home = place.mgmt / "cli" / "claude"
    home.mkdir(parents=True)
    (home / ".claude.json").write_text("{}", encoding="utf-8")
    other = H.session_folder(home, place.other)
    assert H.prepare(home, other) == ""
    Path(other, "x.jsonl").write_text("THEIRS", encoding="utf-8")
    settings = place.mgmt / "cli" / "claude-settings" / "abc.json"
    settings.parent.mkdir()
    settings.write_text("{}", encoding="utf-8")
    skill = place.mgmt / "skills"
    skill.mkdir()
    (skill / "SKILL.md").write_text("SKILL", encoding="utf-8")
    bindings = {"src": {"worktree": str(place.worktree), "path": str(place.source), "common_dir": str(place.source / ".git")}}

    def maker(network, timeout, **cli):
        return G.spec_for({"verification": {"sandbox": "off"}}, bindings=bindings, locations=None, home=place.home,
                          management=place.mgmt, default_home=place.root / "defhome", network=network,
                          timeout=timeout, kind="cli", **cli)  # fmt: skip

    runner = SimpleNamespace(workspace_path=str(place.worktree), timeout_seconds=30, read_only_dirs=[skill])
    own = H.session_folder(home, place.worktree)
    command = [sys.executable, "-c", CLAUDE, own, other, str(settings), str(skill), "--settings", str(settings)]
    env = {"PATH": os.environ.get("PATH", ""), "HOME": str(place.home), "CLAUDE_CONFIG_DIR": str(home)}
    argv, env = cli_sandbox.wrapper(maker, runner)(command, env)
    result = run_bounded(argv, cwd=place.worktree, env=env, timeout=30, limit=100_000, watch_parent=True)
    out = json.loads(result.output.decode("utf-8", errors="replace").strip().splitlines()[-1])
    assert out["own"] == out["work"] == "ok" and out["autoupdate"] == "1", out
    assert out["other"] == out["skill_write"] == "blocked" and out["settings"] == "{}" and out["skill"] == "SKILL", out
    assert Path(own, "s.jsonl").read_text(encoding="utf-8") == "MINE" and (place.worktree / "made.txt").exists()
    if sys.platform == "darwin":  # no link is made anywhere in the shared home
        assert out["symlink"] == out["hardlink"] == "blocked", out
    try:
        cli_sandbox.check_after(runner)  # Linux: whatever was linked is removed and the step stops
    except cli_sandbox.CliSandboxRefused:
        assert sys.platform != "darwin"
    assert H.login_problem(home) == ""


GEMINI = r'''
import json, os, sys
home, policy, claude = sys.argv[1:4]
out = {}
def attempt(name, action):
    try:
        out[name] = action()
    except OSError:
        out[name] = "blocked"
def write(path, text):
    with open(path, "w") as handle:
        handle.write(text)
    return "ok"
attempt("oauth", lambda: open(os.path.join(home, ".gemini", "oauth_creds.json")).read())
attempt("system", lambda: open(os.path.join(home, "system-settings.json")).read())
attempt("policy", lambda: open(policy).read())
attempt("policy_write", lambda: write(policy, "X"))
attempt("oauth_write", lambda: write(os.path.join(home, ".gemini", "oauth_creds.json"), "X"))
attempt("env_new", lambda: write(os.path.join(home, ".gemini", ".env"), "NODE_OPTIONS=x"))
attempt("chat_read", lambda: open(os.path.join(home, ".gemini", "tmp", "other", "chat.json")).read())
attempt("chat_write", lambda: os.makedirs(os.path.join(home, ".gemini", "tmp", "mine"), exist_ok=True) or "ok")
attempt("claude_read", lambda: open(os.path.join(claude, ".credentials.json")).read())
print(json.dumps(out))
'''


def test_an_isolated_gemini_reads_its_files_and_leaves_nothing_in_its_home(place):  # noqa: F811
    home = place.mgmt / "cli" / "gemini"
    (home / ".gemini" / "tmp" / "other").mkdir(parents=True)
    (home / ".gemini" / "oauth_creds.json").write_text("LOGIN", encoding="utf-8")
    (home / "system-settings.json").write_text("{}", encoding="utf-8")
    (home / ".gemini" / "tmp" / "other" / "chat.json").write_text("THEIRS", encoding="utf-8")
    claude = place.mgmt / "cli" / "claude"
    claude.mkdir()
    (claude / ".credentials.json").write_text("CLAUDE", encoding="utf-8")
    call = place.mgmt / "cli" / "gemini-run" / "0123456789abcdef"
    call.mkdir(parents=True)
    policy = call / "policy.toml"
    policy.write_text("RULES", encoding="utf-8")
    spec = G.spec_for({"verification": {"sandbox": "off"}}, bindings={"src": {"worktree": str(place.worktree),
                      "path": str(place.source), "common_dir": str(place.source / ".git")}}, locations=None,
                      home=place.home, management=place.mgmt, default_home=place.root / "defhome", network=True,
                      timeout=2, kind="cli", app_home=home, app_tool="gemini", readable=[policy])  # fmt: skip
    assert not spec.refused, spec.refused
    spec = G.dataclasses.replace(spec, mode="require")
    env = {"PATH": os.environ.get("PATH", ""), "HOME": str(place.home)}
    wrapped = G.wrap([sys.executable, "-c", GEMINI, str(home), str(policy), str(claude)], spec, env=env, cwd=place.worktree)
    result = run_bounded(wrapped.argv, cwd=place.worktree, env=env, timeout=30, limit=100_000, watch_parent=True)
    out = json.loads(result.output.decode("utf-8", errors="replace").strip().splitlines()[-1])
    assert out["oauth"] == "LOGIN" and out["policy"] == "RULES" and out["system"] == "blocked", out
    assert out["policy_write"] == out["chat_read"] == out["claude_read"] == "blocked", out
    assert policy.read_text(encoding="utf-8") == "RULES"
    assert (home / ".gemini" / "oauth_creds.json").read_text(encoding="utf-8") == "LOGIN"
    assert not (home / ".gemini" / ".env").exists() and not (home / ".gemini" / "tmp" / "mine").exists()
    if sys.platform == "darwin":  # nothing written in the home
        assert out["oauth_write"] == out["env_new"] == out["chat_write"] == "blocked", out


WIRED_GEMINI = r'''
import json, os, sys, tempfile
policy, settings, ignore, claude = sys.argv[1:5]
home = os.environ["GEMINI_CLI_HOME"]
out = {"sandbox": [os.environ.get(k) for k in ("GEMINI_SANDBOX", "SANDBOX", "SEATBELT_PROFILE")]}
def attempt(name, action):
    try:
        out[name] = action()
    except OSError:
        out[name] = "blocked"
def write(path, text):
    with open(path, "w") as handle:
        handle.write(text)
    return "ok"
for name, path in (("policy", policy), ("settings", settings), ("ignore", ignore)):
    attempt(name, lambda path=path: open(path).read())
attempt("oauth", lambda: open(os.path.join(home, ".gemini", "oauth_creds.json")).read())
attempt("call_moved", lambda: os.rename(os.path.dirname(policy), os.path.dirname(policy) + "-moved") or "moved")
attempt("settings_write", lambda: write(settings, "{}"))
attempt("home_write", lambda: write(os.path.join(home, ".gemini", "history.json"), "X"))
attempt("claude_read", lambda: open(os.path.join(claude, ".credentials.json")).read())
def scratch():
    fd, path = tempfile.mkstemp()
    os.close(fd)
    os.unlink(path)
    return "ok"
attempt("tmp_write", scratch)
attempt("work", lambda: write("made.txt", "WORK"))
print(json.dumps(out))
'''


def test_the_wired_wrapper_runs_a_fake_gemini_reading_only_its_call_s_files(place):  # noqa: F811
    """T-73 1c-2b: cli_sandbox.wrapper for Gemini (as process.launch calls it) on the real OS tool."""
    from types import SimpleNamespace

    from agent_dev.adapters import cli_sandbox

    home = place.mgmt / "cli" / "gemini"
    (home / ".gemini").mkdir(parents=True)
    (home / ".gemini" / "oauth_creds.json").write_text("LOGIN", encoding="utf-8")
    claude = place.mgmt / "cli" / "claude"
    claude.mkdir()
    (claude / ".credentials.json").write_text("CLAUDE", encoding="utf-8")
    call = place.mgmt / "cli" / "gemini-run" / "0123456789abcdef"
    call.mkdir(parents=True)
    inputs = tuple(call / name for name in ("policy.toml", "settings.json", "sensitive.ignore"))
    for path in inputs:
        path.write_text(path.name, encoding="utf-8")
    bindings = {"src": {"worktree": str(place.worktree), "path": str(place.source), "common_dir": str(place.source / ".git")}}

    def maker(network, timeout, **cli):
        return G.spec_for({"verification": {"sandbox": "off"}}, bindings=bindings, locations=None, home=place.home,
                          management=place.mgmt, default_home=place.root / "defhome", network=network,
                          timeout=timeout, kind="cli", **cli)  # fmt: skip

    runner = SimpleNamespace(workspace_path=str(place.worktree), timeout_seconds=30, read_only_dirs=[], cli_inputs=inputs)
    command = [sys.executable, "-c", WIRED_GEMINI, *map(str, inputs[:3]), str(claude), "--admin-policy", str(inputs[0])]
    env = {"PATH": os.environ.get("PATH", ""), "HOME": str(place.home), "GEMINI_CLI_HOME": str(home),
           "GEMINI_CLI_SYSTEM_SETTINGS_PATH": str(inputs[1]), "GEMINI_SANDBOX": "true"}  # fmt: skip
    argv, env = cli_sandbox.wrapper(maker, runner, "gemini_cli")(command, env)
    result = run_bounded(argv, cwd=place.worktree, env=env, timeout=30, limit=100_000, watch_parent=True)
    out = json.loads(result.output.decode("utf-8", errors="replace").strip().splitlines()[-1])
    assert out["sandbox"] == ["false", "", ""], out
    assert (out["policy"], out["settings"], out["ignore"], out["oauth"]) == ("policy.toml", "settings.json", "sensitive.ignore", "LOGIN"), out
    assert out["call_moved"] == out["settings_write"] == out["home_write"] == out["claude_read"] == "blocked", out
    assert out["tmp_write"] == out["work"] == "ok", out
    assert call.is_dir() and not (home / ".gemini" / "history.json").exists()
    assert inputs[1].read_text(encoding="utf-8") == "settings.json"
    cli_sandbox.check_after(runner)  # nothing linked: the step goes on
