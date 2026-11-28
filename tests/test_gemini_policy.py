"""Gemini CLI admin policy and ignore file (T-30 part 2).

The policy decision is reproduced here: tool arguments as Gemini's stable JSON (sorted keys, each
top-level pair wrapped in NUL), every rule's argsPattern searched with Python ``re`` (the patterns
use only syntax RE2 and ``re`` share), the highest matching priority wins. The real engine (RE2,
size limit) and the tools themselves are checked by scripts/verify_gemini_policy.mjs.
"""

import json
import os
import re
from pathlib import Path

import pytest
from cli_fakes import route_runs

from agent_dev.domain import sensitive_paths as S
from agent_dev.runners import gemini_policy as G

TOOLS = G.READ_TOOLS + G.EDIT_TOOLS
# Gemini CLI 0.71.1 policy/utils.js NESTED_QUANTIFIER: such a rule is dropped as a possible ReDoS.
NESTED_QUANTIFIER = re.compile(r"\([^)]*[*+?{][^\n\r\u2028\u2029]*\)[*+?{]")


def stable(args: dict) -> str:
    """Gemini's stableStringify for a flat or nested argument object."""
    def value(item):
        if isinstance(item, dict):
            return "{" + ",".join(json.dumps(k, ensure_ascii=False) + ":" + value(item[k]) for k in sorted(item)) + "}"
        return json.dumps(item, ensure_ascii=False)

    return "{" + ",".join("\0" + json.dumps(k, ensure_ascii=False) + ":" + value(args[k]) + "\0" for k in sorted(args)) + "}"


def decide(rules, tool: str, args: dict) -> str:
    text = stable(args)
    best = None
    for rule in rules:
        names = rule["toolName"] if isinstance(rule["toolName"], list) else [rule["toolName"]]
        if "*" not in names and tool not in names:
            continue
        pattern = rule.get("argsPattern")
        if pattern is not None and not re.search(pattern, text):
            continue
        if best is None or rule["priority"] > best["priority"]:
            best = rule
    return best["decision"] if best else "deny"


@pytest.fixture
def work(tmp_path):
    root = tmp_path / "secrets" / "proj"  # a parent named "secrets" must not block the work folder
    (root / "src").mkdir(parents=True)
    return root


def rules_for(work, extra=(), nt=None):
    # nt=None: the rules this system makes (Windows forms on Windows, T-100).
    return G.policy_rules(TOOLS, G.work_roots(work, extra), nt=nt)


def test_edits_are_allowed_only_for_absolute_paths_under_a_work_root(work, tmp_path):
    extra = tmp_path / "shared"
    extra.mkdir()
    rules = rules_for(work, [extra])
    for root in G.work_roots(work, [extra]):
        for name in ("src/main.py", "src/secret_santa.py", "README.md"):
            for tool in G.EDIT_TOOLS:
                assert decide(rules, tool, {"file_path": f"{root}/{name}", "content": "x"}) == "allow", (root, name)
    for path in ("src/main.py", "main.py", "@src/main.py", "@/src/main.py", "file:///x/main.py", "~/main.py",
                 str(tmp_path / "elsewhere" / "main.py"), "", "./src/main.py"):
        assert decide(rules, "write_file", {"file_path": path, "content": "x"}) == "deny", path


@pytest.mark.parametrize(
    "suffix",
    ["/src/./main.py", "/src/../src/main.py", "/src//main.py", "/src/m%61in.py", "/src/main.py/", "/src/ma\u0000in.py",
     "/secrets/x.py", "/a/Credentials/key.txt", "/.ssh/config", "/.env", "/config/.ENV.local", "/k/server.PEM",
     "/x/id_rsa", "/x/credentials.json", '/a"b/../secrets/x.py', '/src/a"b.py'],
)
def test_edits_refuse_secret_and_non_canonical_paths(work, suffix):
    rules = rules_for(work)
    for root in G.work_roots(work):
        assert decide(rules, "replace", {"file_path": root + suffix, "old_string": "a", "new_string": "b"}) == "deny", suffix


def test_case_rules_follow_the_file_system(work):
    rules = rules_for(work)
    upper = G.work_roots(work)[0].upper() + "/src/main.py"
    expected = "allow" if G._case_insensitive_fs(os.name == "nt") else "deny"
    assert decide(rules, "write_file", {"file_path": upper, "content": "x"}) == expected


@pytest.mark.parametrize(
    "path",
    [r"C:\work\proj\src\main.py", r"c:\work\proj\src\main.py", "C:/work/proj/src/main.py", r"C:/work\proj/src\main.py"],
)
def test_windows_absolute_paths_are_allowed(path):
    rules = G.policy_rules(TOOLS, [r"C:\work\proj"], nt=True)
    assert decide(rules, "write_file", {"file_path": path, "content": "x"}) == "allow"


@pytest.mark.parametrize(
    "path",
    [r"src\main.py", r"\work\proj\src\main.py", r"\\?\C:\work\proj\src\main.py", r"C:\work\proj\src\main.py:stream",
     r"C:\work\proj\secrets.\x.py", r"C:\work\proj\SECRET~1\x.py", r"C:\work\proj\src\main.py ", r"C:\work\proj\src\..\x.py",
     r"C:\work\proj\Secrets\x.py", r"D:\elsewhere\x.py", "C:/work/proj/src//x.py", "C:/work/proj/secrets/x.py"],
)
def test_windows_forms_are_refused(path):
    rules = G.policy_rules(TOOLS, [r"C:\work\proj"], nt=True)
    assert decide(rules, "write_file", {"file_path": path, "content": "x"}) == "deny", path


def test_reads_are_absolute_under_a_work_root_and_refuse_secrets(work, tmp_path):
    extra = tmp_path / "shared"
    (extra / "secrets").mkdir(parents=True)
    rules = rules_for(work, [extra])
    root, shared = G.work_roots(work)[0], G.work_roots(extra)[0]
    for path in (f"{root}/src/main.py", f"{root}/src/env.py", f"{root}/keys.py", f"{shared}/src/secret_santa.py"):
        assert decide(rules, "read_file", {"file_path": path}) == "allow", path
    for path in (f"{root}/.env", f"{root}/.ENV.local", f"{root}/a/b/id_ed25519", f"{shared}/tls.key",
                 f"{shared}/secrets/config.json",  # an added folder: no ignore filter there in 0.71.1
                 f"{root}/a/Secrets/config.json", f"{root}/src/../secrets/config.json", f"{root}/%73ecrets/x",
                 "src/main.py", "@src/main.py", ".npmrc", str(tmp_path / "elsewhere" / "a.py")):
        assert decide(rules, "read_file", {"file_path": path}) == "deny", path


def test_tools_returning_contents_by_pattern_are_not_allowed(work):
    """grep_search and read_many_files could return a secret file's lines (0.71.1 builds its
    shared file discovery without the custom ignore file)."""
    rules = rules_for(work)
    assert decide(rules, "grep_search", {"pattern": "x"}) == "deny"
    assert decide(rules, "read_many_files", {"include": ["**/.env"]}) == "deny"


def test_ignore_bypassing_arguments_are_refused(work):
    rules = rules_for(work)
    for tool in ("glob", "list_directory"):
        nested = {"pattern": "*", "file_filtering_options": {"respect_git_ignore": False}}
        assert decide(rules, tool, nested) == "deny", tool
        assert decide(rules, tool, {"pattern": "*", "respect_gemini_ignore": False}) == "deny", tool
        assert decide(rules, tool, {"pattern": "*"}) == "allow", tool


def test_unknown_tools_stay_denied_and_read_roles_get_no_edit_allow(work):
    read_only = G.policy_rules(G.READ_TOOLS, G.work_roots(work))
    assert decide(read_only, "run_shell_command", {"command": "ls"}) == "deny"
    root = G.work_roots(work)[0]
    assert decide(read_only, "write_file", {"file_path": root + "/src/main.py", "content": "x"}) == "deny"
    assert G.policy_rules([], G.work_roots(work)) == [{"toolName": "*", "decision": "deny", "priority": G.DENY_ALL}]


def test_patterns_use_only_shared_regex_syntax_and_priorities_stay_in_range(work):
    rules = G.policy_rules(TOOLS, G.work_roots(work), nt=False) + G.policy_rules(TOOLS, [r"C:\w"], nt=True)
    for rule in rules:
        assert 0 <= rule["priority"] <= 999
        pattern = rule.get("argsPattern")
        if pattern is None:
            continue
        assert not re.search(r"\(\?[=!<]", pattern), pattern  # no lookaround
        escapes = re.findall(r"\\(.)", pattern)  # each regex escape, left to right
        assert not [e for e in escapes if e.isdigit() and e != "0" or e == "u"], pattern  # no backrefs, no \u
        # Gemini skips a rule whose pattern has a quantified group (its ReDoS guard, utils.js).
        assert not NESTED_QUANTIFIER.search(pattern), pattern
        re.compile(pattern)
    denies = [r["priority"] for r in rules if r["decision"] == "deny" and r.get("argsPattern")]
    allows = [r["priority"] for r in rules if r["decision"] == "allow"]
    assert min(denies) > max(allows) > G.DENY_ALL
    for tool in G.PATH_TOOLS:  # path tools never in a pathless allow
        assert all(isinstance(r["toolName"], str) or tool not in r["toolName"] or r.get("argsPattern")
                   for r in rules if r["decision"] == "allow"), tool


def test_ignore_file_lists_every_entry():
    text = G.ignore_text()
    for name in S.SECRET_NAMES:
        assert name in text.splitlines()
    for prefix in S.SECRET_PREFIXES:
        assert prefix + "*" in text.splitlines()
    for suffix in S.SECRET_SUFFIXES:
        assert "*" + suffix in text.splitlines()
    for folder in S.SECRET_DIRS:
        assert folder + "/" in text.splitlines()


# ---- the runner ---------------------------------------------------------------------------------


def _run(tmp_path, monkeypatch, *, code=True, no_tools=False, relpath=None, workspace=None):
    from types import SimpleNamespace

    from agent_dev.core.models import AgentConfig, PipelineStep, Task
    from agent_dev.runners import gemini_cli

    work = workspace or tmp_path / "work"
    work.mkdir(exist_ok=True)
    captured = []

    class Process:
        pid, returncode = 991055, 0

        def __init__(self, argv, **kwargs):
            folder = Path(argv[argv.index("--admin-policy") + 1]).parent
            settings = json.loads((folder / "settings.json").read_text(encoding="utf-8"))
            relative = settings["context"]["fileFiltering"]["customIgnoreFilePaths"][0]
            captured.append({
                "env": kwargs.get("env", {}),
                "policy": (folder / "policy.toml").read_text(encoding="utf-8"),
                "settings": settings,
                "ignore": Path(os.path.normpath(os.path.join(str(work), relative))).read_text(encoding="utf-8"),
            })

        def communicate(self, **kwargs):
            return json.dumps({"response": "ok"}), ""

    monkeypatch.setattr(gemini_cli.subprocess, "Popen", Process)
    route_runs(monkeypatch, Process)
    monkeypatch.setattr(gemini_cli.GeminiCliRunner, "preflight", lambda self: None)
    if relpath is not None:
        monkeypatch.setattr(G, "relative_ignore_path", relpath)
    runner = gemini_cli.GeminiCliRunner({"workspace_path": str(work), "process_registry_path": str(tmp_path / "p.json"),
                                         "no_tools": no_tools, "process_env": {"PATH": "/bin", "GEMINI_CLI_IDE_SERVER_PORT": "5555"}})
    step = PipelineStep("dev", "dev", "o", "p")
    runner.run(Task.from_dict({"id": "T", "title": "작업"}), AgentConfig("dev", "dev", "", code, ""), step, "prompt")
    return captured, SimpleNamespace(work=work)


def test_runner_writes_the_policy_ignore_file_and_relative_setting(tmp_path, monkeypatch):
    import tomllib

    captured, ctx = _run(tmp_path, monkeypatch)
    (run,) = captured
    rules = tomllib.loads(run["policy"])["rule"]
    root = G.work_roots(ctx.work)[0]
    assert decide(rules, "write_file", {"file_path": root + "/src/a.py", "content": "x"}) == "allow"
    assert decide(rules, "write_file", {"file_path": root + "/.env", "content": "x"}) == "deny"
    assert decide(rules, "write_file", {"file_path": "src/a.py", "content": "x"}) == "deny"
    assert run["ignore"] == G.ignore_text()
    assert run["settings"]["ide"] == {"enabled": False}  # open files and selections stay out
    assert not [k for k in run["env"] if k.startswith("GEMINI_CLI_IDE_")]
    filtering = run["settings"]["context"]["fileFiltering"]
    assert filtering["respectGitIgnore"] and filtering["respectGeminiIgnore"]
    assert not os.path.isabs(filtering["customIgnoreFilePaths"][0])


def test_runner_without_tools_keeps_the_deny_rule_and_ignore_file(tmp_path, monkeypatch):
    import tomllib

    captured, _ = _run(tmp_path, monkeypatch, no_tools=True)
    rules = tomllib.loads(captured[0]["policy"])["rule"]
    assert rules == [{"toolName": "*", "decision": "deny", "priority": G.DENY_ALL}]
    assert captured[0]["ignore"] == G.ignore_text()


def test_runner_refuses_when_the_ignore_file_cannot_be_relative(tmp_path, monkeypatch):
    from agent_dev.domain.errors import DomainError, ErrorCode

    with pytest.raises(DomainError) as raised:
        _run(tmp_path, monkeypatch, relpath=lambda *a: None)
    assert raised.value.code == ErrorCode.POLICY_VIOLATION


@pytest.mark.parametrize("name", ["한글 프로젝트", "émoji-😀", "proj"])
def test_non_ascii_roots_keep_ordinary_edits(tmp_path, name):
    work = tmp_path / name
    (work / "src").mkdir(parents=True)
    rules = rules_for(work)
    for root in G.work_roots(work):
        assert decide(rules, "write_file", {"file_path": f"{root}/src/main.py", "content": "x"}) == "allow"
        assert decide(rules, "write_file", {"file_path": f"{root}/secrets/x", "content": "x"}) == "deny"


def test_a_root_too_long_for_the_rules_is_refused(tmp_path, monkeypatch):
    from agent_dev.domain.errors import DomainError, ErrorCode

    with pytest.raises(G.RootTooLong):
        G.policy_rules(TOOLS, ["/" + "a" * G.MAX_ROOT_LENGTH])
    monkeypatch.setattr(G, "MAX_ROOT_LENGTH", 5)
    with pytest.raises(DomainError) as raised:
        _run(tmp_path, monkeypatch)
    assert raised.value.code == ErrorCode.POLICY_VIOLATION


def test_windows_roots_are_limited_by_the_generated_pattern_length():
    """Every Windows separator widens the patterns: many short folders under the root length
    limit could still push a deny rule over Gemini's size limit."""
    root = "C:" + "\\a" * 190  # 382 characters
    assert len(root) < G.MAX_ROOT_LENGTH
    with pytest.raises(G.RootTooLong):
        G.policy_rules(TOOLS, [root], nt=True)


def test_instruction_file_name_is_random_per_app_home(tmp_path, monkeypatch):
    """Gemini loads files of this name from folders a tool touches (and their @imports): a fixed
    name let a repository add its own (T-30 review, T-49 D4)."""
    from agent_dev.core import cli_home

    first = cli_home.gemini_context_file()
    assert first.startswith(cli_home.GEMINI_CONTEXT_PREFIX) and first != "DEVROSTER.md"
    assert cli_home.gemini_context_file() == first  # stable for this app home
    monkeypatch.setenv("DEVROSTER_HOME", str(tmp_path / "other-home"))
    assert cli_home.gemini_context_file() != first


def test_files_named_like_the_instruction_file_are_refused(work):
    """The random instruction file name is visible in the model's loaded context; a file of that
    name written or read in the work folder would bring its @imports along."""
    from agent_dev.core import cli_home

    rules = rules_for(work)
    root = G.work_roots(work)[0]
    name = cli_home.gemini_context_file()
    for path in (f"{root}/sub/{name}", f"{root}/{name.upper()}", f"{root}/devroster-other.md"):
        for tool in G.PATH_TOOLS:
            assert decide(rules, tool, {"file_path": path, "content": "@../.env"}) == "deny", (tool, path)


@pytest.mark.parametrize("name", ["a+b", "x[1]", "(a+)+", "dollar$", "brace{2}", pytest.param(
    "q?uestion", marks=pytest.mark.skipif(os.name == "nt", reason="Windows names cannot hold ?"))])
def test_regex_characters_in_a_root_stay_literal(tmp_path, name):
    work = tmp_path / name
    (work / "src").mkdir(parents=True)
    rules = rules_for(work)
    for rule in rules:
        assert not NESTED_QUANTIFIER.search(rule.get("argsPattern", "")), rule
        re.compile(rule.get("argsPattern", ""))
    root = G.work_roots(work)[0]
    assert decide(rules, "write_file", {"file_path": f"{root}/src/a.py", "content": "x"}) == "allow"
    assert decide(rules, "write_file", {"file_path": f"{root}x/src/a.py", "content": "x"}) == "deny"


@pytest.mark.skipif(os.name == "nt", reason="symbolic links need privileges on Windows")
def test_runner_allows_the_work_folder_by_the_name_it_was_given(tmp_path, monkeypatch):
    """A work folder reached through a link (/var -> /private/var on macOS) keeps both forms."""
    import tomllib

    real = tmp_path / "real"
    real.mkdir()
    (tmp_path / "link").symlink_to(real)
    captured, _ = _run(tmp_path, monkeypatch, workspace=tmp_path / "link")
    rules = tomllib.loads(captured[0]["policy"])["rule"]
    for base in (str(tmp_path / "link"), os.path.realpath(real)):
        assert decide(rules, "write_file", {"file_path": base + "/src/a.py", "content": "x"}) == "allow", base


@pytest.mark.parametrize("path", ["/work/proj/src/a.py", "C:src/a.py", r"\work\proj\a.py"])
def test_windows_relative_forms_get_the_absolute_hint(path):
    rules = G.policy_rules(TOOLS, [r"C:\work\proj"], nt=True)
    matched = [r for r in rules if r["decision"] == "deny" and r.get("argsPattern") and re.search(r["argsPattern"], stable({"file_path": path}))]
    assert any(r.get("denyMessage") == G._ABSOLUTE_AGAIN for r in matched), path


@pytest.mark.skipif(os.name == "nt", reason="the macOS rule on a POSIX path; macOS runs it")
def test_decomposed_korean_root_is_allowed_on_macos(tmp_path, monkeypatch):
    import unicodedata

    monkeypatch.setattr(G.sys, "platform", "darwin")
    root = unicodedata.normalize("NFC", str(tmp_path / "한글"))
    rules = G.policy_rules(TOOLS, G.work_roots(root), nt=False)
    decomposed = unicodedata.normalize("NFD", root)
    assert decide(rules, "write_file", {"file_path": decomposed + "/src/a.py", "content": "x"}) == "allow"
