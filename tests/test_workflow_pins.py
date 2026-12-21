"""GitHub Actions run with the repository's token, so every action is pinned to a full commit.

A tag such as ``v4`` can be moved to other code; a 40-digit commit hash cannot. The release a
hash belongs to is written beside it, so an update shows which version it moves to.
"""
import re
import shlex
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
WORKFLOWS = sorted((ROOT / ".github" / "workflows").glob("*.y*ml"))
USES = re.compile(r"^\s*(?:-\s*)?[\"']?uses[\"']?\s*:\s*(.+?)\s*$")
# Checked against the release tags of the official repositories on 2026-12-21. To update one, look up
# the commit of the new release tag, change it here and in the workflow, and say so in the PR.
PINS = {
    "actions/checkout": ("11d5960a326750d5838078e36cf38b85af677262", "v4.4.0"),
    "actions/setup-python": ("a26af69be951a213d495a4c3e4e4022e16d87065", "v5.6.0"),
    "actions/upload-artifact": ("ea165f8d65b6e75b540449e92b4886f43607fa02", "v4.6.2"),
}


def used():
    return [
        (path.name, number, found[1])
        for path in WORKFLOWS
        for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1)
        if (found := USES.match(line))
    ]


def test_every_written_action_is_seen():
    """A form the line pattern does not read (an inline mapping, say) would escape the checks below."""
    written = [line for path in WORKFLOWS for line in path.read_text(encoding="utf-8").splitlines()
               if re.search(r"^\s*(?:-\s*)?(?:\{(?:.*,)?\s*)?[\"']?uses[\"']?\s*:", line.split("#")[0])]
    assert len(written) == len(used())


def test_the_workflows_use_actions():
    assert WORKFLOWS and used()


def test_every_action_is_pinned_to_the_commit_of_its_release():
    known = {f"{name}@{commit} # {release}" for name, (commit, release) in PINS.items()}
    assert all(re.fullmatch(r"[0-9a-f]{40}", commit) for commit, _ in PINS.values())
    assert [entry for entry in used() if entry[2] not in known] == []


def test_every_real_isolation_test_runs_on_the_three_systems():
    """A module missing from the portable list never meets a real macOS or Linux sandbox in public CI."""
    lines = (ROOT / ".github/workflows/refactor-quality.yml").read_text(encoding="utf-8").splitlines()
    [portable] = [shlex.split(line.strip().removeprefix("run: "), comments=True) for line in lines if "junitxml=portable-results.xml" in line]
    assert portable[:3] == ["python", "-m", "pytest"] and not {"-k", "-m", "--deselect", "--ignore"} & set(portable[3:])
    names = sorted(path.name for path in Path(__file__).parent.glob("test_*sandbox_os.py"))
    assert names and [name for name in [*names, "test_hard_links.py"] if f"tests/{name}" not in portable] == []
