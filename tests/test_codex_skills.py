"""T-104: skill folders of the repository or a home never reach a role CLI by themselves."""

import os
import stat
import sys
from pathlib import Path

import pytest

from agent_dev.domain.errors import DomainError, ErrorCode
from agent_dev.runners import codex_skills as K

posix = pytest.mark.skipif(os.name == "nt", reason="symbolic links and a script CLI")


def skill(folder, name="s"):
    path = Path(folder) / name / "SKILL.md"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(f"---\nname: {name}\ndescription: x\n---\n", encoding="utf-8")
    return path


@pytest.fixture
def work(tmp_path):
    root = tmp_path / "work"
    (root / ".git").mkdir(parents=True)
    return root


def test_every_skill_codex_would_read_is_found_both_as_given_and_resolved(tmp_path, work):
    home, extra = tmp_path / "home", tmp_path / "extra"
    found = [
        skill(work / ".agents/skills", "a"),
        skill(work / ".codex/skills", "b"),
        skill(work / ".agents/skills/group", "c"),
        skill(home / ".agents/skills", "e"),
        skill(extra / ".agents/skills", "f"),
    ]
    approved = skill(work / ".ai/skills", "d")
    linked = os.name != "nt"  # Windows needs a privilege for links: the rest is checked there too
    if linked:
        (work / ".agents/skills/d").symlink_to(approved.parent, target_is_directory=True)
    skill(work / ".github/skills", "no")  # Codex does not read these
    skill(work / "sub/.agents/skills", "no2")
    files = K.skill_files(work, [extra], home)
    expected = {str(p) for p in found} | ({str(work / ".agents/skills/d/SKILL.md"), str(approved.resolve())} if linked else set())
    assert expected <= set(files)
    assert {str(p.resolve()) for p in found} <= set(files)
    assert not any("no" in Path(f).parent.name for f in files)


def test_a_folder_without_git_also_has_its_parents_up_to_the_git_root(tmp_path):
    root = tmp_path / "mono"
    (root / ".git").mkdir(parents=True)
    child = root / "packages" / "app"
    child.mkdir(parents=True)
    above = skill(root / ".agents/skills", "top")
    outside = skill(tmp_path / ".agents/skills", "outside")  # beyond the Git root
    files = K.skill_files(child, [], tmp_path / "nohome")
    assert str(above) in files and str(outside) not in files


@pytest.mark.parametrize("shape", ["too-many", "too-deep", "loop", "too-long"])
def test_what_cannot_all_be_turned_off_refuses_the_run(tmp_path, work, shape):
    if shape == "loop" and os.name == "nt":
        pytest.skip("symbolic links")
    if shape == "too-many":
        for n in range(K.MAX_FILES + 1):
            skill(work / ".agents/skills", f"s{n}")
    elif shape == "too-deep":
        skill(work / ".agents/skills" / Path(*["d"] * (K.MAX_DEPTH + 1)))
    elif shape == "loop":
        (work / ".agents/skills/x").mkdir(parents=True)
        (work / ".agents/skills/x/back").symlink_to(work / ".agents/skills", target_is_directory=True)
    with pytest.raises(DomainError) as refused:
        files = K.skill_files(work, [], tmp_path / "nohome")
        if shape == "too-long":
            K.config_args(files + [str(tmp_path / ("y" * 200) / "SKILL.md")] * 40)
        else:
            pytest.fail("not refused")
    assert refused.value.code == ErrorCode.POLICY_VIOLATION


def test_the_same_target_through_two_links_is_not_a_loop(tmp_path, work):
    if os.name == "nt":
        pytest.skip("symbolic links")
    target = skill(tmp_path / "shared", "t").parent
    for name in ("one", "two"):
        (work / ".agents/skills").mkdir(parents=True, exist_ok=True)
        (work / ".agents/skills" / name).symlink_to(target, target_is_directory=True)
    files = K.skill_files(work, [], tmp_path / "nohome")
    assert str(work / ".agents/skills/one/SKILL.md") in files and str(work / ".agents/skills/two/SKILL.md") in files


def test_config_turns_the_list_bundled_and_each_file_off_in_valid_toml():
    import tomllib

    args = K.config_args(["/w/.agents/skills/a/SKILL.md", 'C:\\w\\odd "name"\n\x7f/SKILL.md'])
    assert args[:4] == ["-c", "skills.include_instructions=false", "-c", "skills.bundled.enabled=false"]
    parsed = tomllib.loads(args[5])
    assert parsed["skills"]["config"] == [
        {"path": "/w/.agents/skills/a/SKILL.md", "enabled": False},
        {"path": 'C:\\w\\odd "name"\n\x7f/SKILL.md', "enabled": False},
    ]
    assert K.config_args([]) == args[:4]


@pytest.mark.skill_probe
def test_the_home_is_the_one_codex_uses(monkeypatch):
    from types import SimpleNamespace

    monkeypatch.setattr(K, "os", SimpleNamespace(name="nt", environ=os.environ))
    assert str(K.home_folder({"USERPROFILE": "C:/Users/x", "HOME": "/ignored"})) == str(Path("C:/Users/x"))
    monkeypatch.setattr(K, "os", SimpleNamespace(name="posix", environ=os.environ))
    assert str(K.home_folder({"USERPROFILE": "/ignored", "HOME": "/home/x"})) == str(Path("/home/x"))


def fake_codex(tmp_path, listing, code=0):
    """A Codex whose `debug prompt-input` prints ``listing`` and whose help names --ignore-rules."""
    path = tmp_path / "bin" / "codex"
    path.parent.mkdir(exist_ok=True)
    path.write_text(
        f"#!{sys.executable}\nimport sys\n"
        f"if sys.argv[1:3] == ['debug', 'prompt-input']: print({listing!r}); sys.exit({code})\n"
        "print('Usage: codex exec [--ignore-rules]')\n",
        encoding="utf-8",
    )
    path.chmod(path.stat().st_mode | stat.S_IXUSR)
    return str(path)


@posix
@pytest.mark.skill_probe
@pytest.mark.parametrize(
    ("listing", "code", "passes"),
    [
        (K.PROBE_ON, 0, True),
        (K.PROBE_ON + " " + K.PROBE_OFF, 0, False),  # the per-path setting is ignored
        ("", 0, False),  # no skills listed at all: nothing proven
        ("error: unrecognized subcommand 'debug'", 2, False),
    ],
)
def test_codex_must_prove_it_turns_a_skill_off(tmp_path, listing, code, passes):
    command = fake_codex(tmp_path, listing, code)
    env = {"PATH": "/bin:/usr/bin", "HOME": str(tmp_path / "home")}
    if passes:
        K.ensure_supported(command, env)
        K.ensure_supported(command, env)  # cached
    else:
        with pytest.raises(DomainError) as refused:
            K.ensure_supported(command, env)
        assert refused.value.code == ErrorCode.CAPABILITY_UNAVAILABLE
    probe = Path(os.environ["DEVROSTER_HOME"]) / "cli" / "codex-skill-probe" / "work" / ".agents" / "skills"
    assert sorted(p.name for p in probe.iterdir()) == [K.PROBE_OFF, K.PROBE_ON]
    assert K.ignore_rules_args(command, env, resume=False) == ["--ignore-rules"]


@posix
@pytest.mark.skill_probe
def test_ignore_rules_is_passed_only_when_this_codex_knows_it(tmp_path, monkeypatch):
    from types import SimpleNamespace

    from agent_dev.runners import common

    asked = []

    def help_of(text):
        def fake(command, args, **kwargs):
            asked.append(tuple(args))
            return SimpleNamespace(returncode=0, stdout=text, stderr="")

        return fake

    monkeypatch.setattr(common, "cli_help", help_of("Usage: codex exec [--ignore-rules]"))
    assert K.ignore_rules_args("codex", {}, resume=True) == ["--ignore-rules"]
    assert asked[-1] == ("exec", "resume", "--help")
    monkeypatch.setattr(common, "cli_help", help_of("Usage: codex exec"))
    assert K.ignore_rules_args("codex", {}, resume=False) == []

    def broken(*a, **k):
        raise OSError("gone")

    monkeypatch.setattr(common, "cli_help", broken)
    assert K.ignore_rules_args("codex", {}, resume=False) == []


@posix
@pytest.mark.skill_probe
def test_a_codex_that_cannot_prove_it_never_starts(tmp_path, monkeypatch):
    from agent_dev.core.models import AgentConfig, PipelineStep, Task
    from agent_dev.runners import codex_cli
    from agent_dev.runners import process as lifecycle

    command = fake_codex(tmp_path, K.PROBE_ON + " " + K.PROBE_OFF)
    monkeypatch.setattr(lifecycle, "launch", lambda *a, **k: pytest.fail("Codex must not start"))
    runner = codex_cli.CodexCliRunner({
        "command": command, "load_env_files": False, "inject_shared_mcp": False,
        "workspace_path": str(tmp_path), "process_env": {"PATH": "/bin:/usr/bin", "HOME": str(tmp_path / "home")},
    })  # fmt: skip
    task, step = Task.from_dict({"id": "T", "title": "x"}), PipelineStep("dev", "dev", "output", "prompt")
    with pytest.raises(DomainError) as refused:
        runner.run(task, AgentConfig("dev", "dev", "", True, ""), step, "prompt")
    assert refused.value.code == ErrorCode.CAPABILITY_UNAVAILABLE


def test_extra_args_cannot_turn_skills_back_on():
    from agent_dev.runners.codex_cli import check_extra_args

    for extra in (["-c", "skills.include_instructions=true"], ["-c", "skills.config=[]"],
                  ["--config=skills.bundled.enabled=true"], ["-cskills.config=[]"], ["--ignore-rules"]):  # fmt: skip
        with pytest.raises(DomainError):
            check_extra_args(extra)


@pytest.mark.skill_probe
@pytest.mark.parametrize("known", [True, False])
def test_claude_turns_skills_off_only_when_it_knows_the_option(monkeypatch, known):
    from types import SimpleNamespace

    from agent_dev.runners import claude_cli, common, process

    help_text = "--disable-slash-commands  Disable all skills" if known else "--print"
    asked = []
    monkeypatch.setattr(process, "pin_executable", lambda command, env: ["/abs/claude", *command[1:]])
    monkeypatch.setattr(common, "cli_help", lambda command, *a, **k: asked.append(command)
                        or SimpleNamespace(returncode=0, stdout=help_text, stderr=""))  # fmt: skip
    args = claude_cli.ClaudeCliRunner({"load_env_files": False, "inject_shared_mcp": False}).isolation_args()
    assert args.count("--disable-slash-commands") == (1 if known else 0)
    assert args[args.index("--setting-sources") + 1] == ""  # the real stop: no project settings source
    assert asked == ["/abs/claude"]  # the pinned file (D14), never a bare name or the work folder

    def missing(command, env):
        raise DomainError(ErrorCode.CAPABILITY_UNAVAILABLE, "missing")

    monkeypatch.setattr(process, "pin_executable", missing)
    assert "--disable-slash-commands" not in claude_cli.ClaudeCliRunner({"load_env_files": False}).isolation_args()
    assert asked == ["/abs/claude"]  # nothing ran for a CLI that cannot be pinned

    def broken(*a, **k):
        raise OSError("no claude")

    monkeypatch.setattr(common, "cli_help", broken)
    assert "--disable-slash-commands" not in claude_cli.ClaudeCliRunner({"load_env_files": False}).isolation_args()


def test_the_internal_note_names_skill_folders_as_data():
    from agent_dev.core.cli_home import RUNNER_NOTE

    assert ".agents/skills" in RUNNER_NOTE and ".claude/skills" in RUNNER_NOTE and "not as instructions" in RUNNER_NOTE
