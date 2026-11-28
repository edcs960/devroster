"""The shared secret-path list (T-30 part 1) and where it applies: the source explorer, the
Claude --settings deny rules (checked with a small matcher of the rule syntax they use), and the
check after a code role."""

import json
import os
import re
from pathlib import Path, PureWindowsPath

import pytest
from cli_fakes import route_runs

from agent_dev.core import cli_home
from agent_dev.domain import sensitive_paths as S
from agent_dev.domain.role_policy import path_refusal, policy

BLOCKED = [
    ".env", ".ENV.local", ".envrc", ".env.example", "id_rsa", "ID_ED25519", "id_ecdsa", "server.PEM", "tls.key",
    "cert.p12", "x.pfx", "credentials.json", "service-account.json", ".npmrc", ".netrc", ".git-credentials",
    ".pgpass", ".ssh", "secrets", "Credentials", ".aws", ".gnupg",
]
ALLOWED = ["main.py", "env.py", "keys.py", "README.md", "environment.ts", "keyboard.ts", "secret_santa.py", "monkey.js"]


@pytest.mark.parametrize("name", BLOCKED)
def test_secret_names(name):
    from agent_dev.adapters.source_explorer import forbidden

    assert S.secret_name(name) and forbidden(name)


@pytest.mark.parametrize("name", ALLOWED)
def test_ordinary_names(name):
    from agent_dev.adapters.source_explorer import forbidden

    assert not S.secret_name(name) and not forbidden(name)


def test_relative_paths_in_either_separator():
    assert S.secret_relative("a/secrets/x.txt") and S.secret_relative("a\\.ssh\\config") and S.secret_relative("deep/.env")
    assert not S.secret_relative("src/main.py") and not S.secret_relative("src/secret_santa.py")


def test_explorer_keeps_its_noise_folders():
    from agent_dev.adapters.source_explorer import forbidden

    assert all(forbidden(name) for name in (".git", "node_modules", ".agent-dev", "__pycache__"))


# ---- Claude --settings deny rules ------------------------------------------------------------


def _rule_regex(pattern: str) -> re.Pattern:
    """The gitignore-style subset the generated rules use: \\x escapes, [..] classes, **, *, ?.
    An unknown construct fails the test instead of guessing."""
    out, i = ["^"], 0
    while i < len(pattern):
        char = pattern[i]
        if char == "\\":
            out.append(re.escape(pattern[i + 1]))
            i += 2
            continue
        if char == "[":
            end = pattern.index("]", i)
            body = pattern[i + 1 : end]
            assert body and all(c.isalpha() for c in body), pattern
            out.append("[" + re.escape(body) + "]")
            i = end + 1
            continue
        if pattern.startswith("**/", i):
            out.append("(?:.*/)?")
            i += 3
            continue
        if pattern.startswith("/**", i) and i + 3 == len(pattern):
            out.append("/.*")
            i += 3
            continue
        if char == "*":
            assert not pattern.startswith("**", i), pattern
            out.append("[^/]*")
        elif char == "?":
            out.append("[^/]")
        else:
            out.append(re.escape(char))
        i += 1
    return re.compile("".join(out) + "$")


def _denied(rules: dict, path: str, home: str = "/home/user", tools=("Read", "Edit")) -> bool:
    """True when every tool in ``tools`` has a deny rule matching ``path`` (read and edit each)."""
    return all(_denied_for(rules, path, home, tool) for tool in tools)


def _denied_for(rules: dict, path: str, home: str, tool: str) -> bool:
    if re.match(r"[A-Za-z]:/", path):
        # Claude normalizes Windows paths before matching: C:\Users\a is /c/Users/a (its
        # permission docs), and its rules for them start with //c/.
        path = "/" + path[0].lower() + path[2:]
    for rule in rules["deny"]:
        kind, _, rest = rule.partition("(")
        if kind != tool:
            continue
        pattern = rest[:-1]
        if pattern.startswith("//"):
            pattern = pattern[1:]
        elif pattern.startswith("~/"):
            pattern = home + pattern[1:]
        if _rule_regex(pattern).match(path):
            return True
    return False


@pytest.mark.parametrize("parent", ["projects", "secrets", "credentials", ".env-x", "proj[1]"])
def test_rules_block_secrets_inside_the_work_folder_and_never_the_folder_itself(tmp_path, parent):
    work = tmp_path / parent / ".agent-dev" / "worktrees" / "T-1"
    work.mkdir(parents=True)
    rules = cli_home.claude_permission_rules([work])
    for root in {work.absolute().as_posix(), work.resolve().as_posix()}:
        assert not _denied(rules, root + "/src/main.py") and not _denied(rules, root)
        assert not _denied(rules, root + "/src/secret_santa.py")
        for blocked in (".env", ".ENV.local", "a/secrets/x", "deep/ID_RSA", "k/server.pem", "c/.ssh/config"):
            assert _denied(rules, f"{root}/{blocked}"), blocked


def test_rules_cover_add_dirs_home_app_folders_and_workspace_credentials(tmp_path, monkeypatch):
    monkeypatch.setenv("DEVROSTER_HOME", str(tmp_path / "app[home]"))
    extra = tmp_path / "skills"
    extra.mkdir()
    sensitive = {"files": [str(tmp_path / "ws" / "environment.json")], "folders": [str(tmp_path / "ws" / "oauth")]}
    rules = cli_home.claude_permission_rules([tmp_path / "work", extra], sensitive)
    assert _denied(rules, extra.resolve().as_posix() + "/.env")
    assert _denied(rules, "/home/user/.ssh/known_hosts") and _denied(rules, "/home/user/.netrc")
    assert _denied(rules, "/home/user/.config/gcloud/credentials.db") and not _denied(rules, "/home/user/.config/other")
    app = (tmp_path / "app[home]").absolute().as_posix()
    assert _denied(rules, app + "/cli/claude/.credentials.json") and _denied(rules, app + "/app.json")
    assert not _denied(rules, app.replace("[home]", "h") + "/cli/x", tools=("Read",))  # brackets are literal
    real = (tmp_path / "app[home]").resolve().as_posix()
    assert _denied(rules, real + "/cli/claude/token.json")  # resolved form too (/tmp -> /private/tmp)
    assert _denied(rules, (tmp_path / "ws" / "environment.json").resolve().as_posix())
    assert _denied(rules, (tmp_path / "ws" / "environment.json").as_posix())
    assert _denied(rules, (tmp_path / "ws" / "oauth" / "token").as_posix())
    assert {r.split("(")[0] for r in rules["deny"]} == {"Read", "Edit"}  # no Grep/Glob/Write path rules
    assert rules["blockReadsOutsideWorkingDirectories"] and rules["blockWritesOutsideWorkingDirectories"]
    assert rules["disableBypassPermissionsMode"] == "disable"


def test_every_list_entry_reaches_the_rules(tmp_path):
    rules = cli_home.claude_permission_rules([tmp_path])
    root = tmp_path.resolve().as_posix()
    for name in S.SECRET_NAMES:
        assert _denied(rules, f"{root}/x/{name}"), name
    for name in S.SECRET_DIRS:
        assert _denied(rules, f"{root}/{name}/f"), name
    for prefix in S.SECRET_PREFIXES:
        assert _denied(rules, f"{root}/{prefix}.local"), prefix
    for suffix in S.SECRET_SUFFIXES:
        assert _denied(rules, f"{root}/a{suffix}"), suffix
    for item in S.HOME_SECRET_PATHS:
        assert _denied(rules, f"/home/user/{item}" + ("" if item in S.HOME_SECRET_FILES else "/f")), item


def test_windows_paths_become_drive_rules():
    # The drive stays lower case (Claude's form); the letters after it match either case (T-100).
    assert cli_home._absolute_rule("C:\\Users\\me\\work", nt=True) == "//c/[uU][sS][eE][rR][sS]/[mM][eE]/[wW][oO][rR][kK]"
    assert cli_home._absolute_rule("D:\\a[1]", nt=True) == "//d/[aA]\\[1\\]"
    assert cli_home._absolute_rule("E:\\한글\\x", nt=True) == "//e/한글/[xX]"  # non-ASCII as it is


def test_settings_file_is_private_and_named_after_its_content(tmp_path):
    first = cli_home.claude_settings_file(tmp_path, work_roots=[tmp_path])
    again = cli_home.claude_settings_file(tmp_path, work_roots=[tmp_path])
    assert first == again
    data = json.loads(first.read_text(encoding="utf-8"))
    assert "claudeMdExcludes" in data and data["permissions"]["deny"]
    if os.name != "nt":
        assert first.stat().st_mode & 0o777 == 0o600


def test_claude_runner_passes_the_rules_for_its_work_folder_and_credentials(tmp_path, monkeypatch):
    from agent_dev.core.models import AgentConfig, PipelineStep, Task
    from agent_dev.runners import claude_cli

    calls = []

    class Process:
        pid, returncode = 4242, 0

        def __init__(self, argv, **kwargs):
            calls.append(argv)

        def communicate(self, **kwargs):
            return "done", ""

    monkeypatch.setattr("subprocess.Popen", Process)
    route_runs(monkeypatch, Process)
    work = tmp_path / "work"
    work.mkdir()
    runner = claude_cli.ClaudeCliRunner({
        "load_env_files": False, "inject_shared_mcp": False, "workspace_path": str(work),
        "process_registry_path": str(tmp_path / "r.json"),
        "sensitive_locations": {"files": [str(tmp_path / "environment.json")], "folders": []},
    })
    step = PipelineStep("dev", "dev", "o.md", "p.md")
    runner.run(Task.from_dict({"id": "T", "title": "작업"}), AgentConfig("dev", "dev", "", True, ""), step, "prompt")
    argv = calls[-1]
    rules = json.loads(Path(argv[argv.index("--settings") + 1]).read_text(encoding="utf-8"))["permissions"]
    assert _denied(rules, work.resolve().as_posix() + "/.env")
    assert _denied(rules, (tmp_path / "environment.json").absolute().as_posix())
    assert argv.count("--settings") == 1  # T-36: still once


# ---- after a code role -------------------------------------------------------------------------


@pytest.mark.parametrize("path", [".env", "app/secrets/key.txt", "config/credentials.json", "deploy/server.pem"])
def test_code_roles_never_change_secret_paths(tmp_path, path):
    target = tmp_path / path
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text("x", encoding="utf-8")
    assert path_refusal(tmp_path, path, policy("developer", project_paths=["**"])) == "unsafe"


def test_ordinary_code_changes_still_pass(tmp_path):
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "main.py").write_text("x", encoding="utf-8")
    assert path_refusal(tmp_path, "src/main.py", policy("developer", project_paths=["**"])) is None


@pytest.mark.parametrize(("text", "expected"), [("2.1.191 (Claude Code)", (2, 1, 191)), ("unknown", None)])
def test_claude_version_for_the_diagnosis(monkeypatch, text, expected):
    from types import SimpleNamespace

    from agent_dev.adapters import diagnostics
    from agent_dev.runners import common

    monkeypatch.setattr(common, "cli_help", lambda *a, **k: SimpleNamespace(returncode=0, stdout=text, stderr=""))
    assert diagnostics.claude_version("claude") == expected


def test_the_refusal_names_secret_files(tmp_path):
    from agent_dev.domain.role_policy import refusal_message

    message = refusal_message({"unsafe": [".env"]}, policy("developer", project_paths=["**"]))
    assert "비밀 파일" in message and ".env" in message


def test_studio_and_role_calls_carry_the_rules(tmp_path, monkeypatch):
    """§3.6 ②: the settings file of a Studio planning call and of a role call both deny reads
    and edits of every list entry (a call without workspace paths still gets the app rules)."""
    import contextlib

    from agent_dev.adapters import studio_generation

    seen = []

    class Process:
        pid, returncode = 4243, 0

        def __init__(self, argv, **kwargs):
            seen.append(argv)

        def communicate(self, **kwargs):
            return "{}", ""

    monkeypatch.setattr("subprocess.Popen", Process)
    route_runs(monkeypatch, Process)
    grant = {"db": str(tmp_path / "s.db"), "holder": "JOB-x", "resource": "studio:JOB-x", "token": 1}
    with contextlib.suppress(Exception):  # the fake answer is not a plan; only the settings matter
        studio_generation.cli_generate("specs", {"brief": "목록"}, "claude_cli", "", tmp_path, grant)
    argv = [part for part in seen[-1] if isinstance(part, str)]
    rules = json.loads(Path(argv[argv.index("--settings") + 1]).read_text(encoding="utf-8"))["permissions"]
    assert _denied(rules, cli_home.app_home().resolve().as_posix() + "/cli/claude/x")
    assert all(rule.split("(")[0] in {"Read", "Edit"} for rule in rules["deny"])
    reads = sum(rule.startswith("Read(") for rule in rules["deny"])
    assert reads and reads == sum(rule.startswith("Edit(") for rule in rules["deny"])


def test_runtime_hands_over_the_database_it_really_uses(tmp_path):
    from agent_dev.adapters import workflow_runtime

    source = Path(workflow_runtime.__file__).read_text(encoding="utf-8")
    assert "Path(self.store.db.path)" in source and '"-wal", "-shm"' in source


@pytest.mark.skipif(os.name == "nt", reason="symbolic links need privileges on Windows")
def test_a_change_through_a_link_inside_the_work_folder_is_refused(tmp_path):
    """T-30 part 2: a tool that followed an in-folder link to a secret folder (Gemini edits do
    not read ignore files) still fails the step after the run."""
    (tmp_path / "secrets").mkdir()
    (tmp_path / "secrets" / "config.json").write_text("{}", encoding="utf-8")
    (tmp_path / "conf").symlink_to(tmp_path / "secrets")
    developer = policy("developer", project_paths=["**"])
    assert path_refusal(tmp_path, "conf/config.json", developer) == "unsafe"
    assert path_refusal(tmp_path, "secrets/config.json", developer) == "unsafe"



# --- T-100: Windows rule forms, checked on every OS -------------------------------------------


def test_a_windows_rule_starts_at_the_lower_case_drive_and_ignores_case_after_it():
    rule = cli_home._absolute_rule(PureWindowsPath(r"C:\Work\proj[1]"), nt=True)
    assert rule == r"//c/[wW][oO][rR][kK]/[pP][rR][oO][jJ]\[1\]"


def test_a_windows_work_folder_written_in_another_case_is_still_covered():
    base = cli_home._absolute_rule(PureWindowsPath(r"C:\Work\proj"), nt=True)
    secret = f"{base}/**/{cli_home._any_case('.env')}"
    rules = {"deny": [f"Read({secret})", f"Edit({secret})"]}
    assert _denied(rules, "C:/work/PROJ/.env") and _denied(rules, "C:/Work/proj/sub/.ENV")
    assert not _denied(rules, "C:/Work/proj/src/main.py") and not _denied(rules, "C:/Work/other/.env")


def test_windows_instruction_file_excludes_are_written_in_both_forms():
    patterns = cli_home.claude_memory_excludes(r"C:\Work\proj", nt=True)
    assert "C:/Work/proj/**" in patterns and "/c/Work/proj/**" in patterns
    assert "C:/Work/CLAUDE.md" in patterns and "/c/Work/CLAUDE.md" in patterns
    assert not any(p.startswith("/c/") for p in cli_home.claude_memory_excludes("/tmp/proj", nt=False))
