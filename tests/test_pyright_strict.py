"""T-41 stage 2: the strict file list of agent_dev/domain and agent_dev/ports.

Every .py there is in pyproject ``strict`` or in the baseline's ``not_strict``. ``not_strict``
only shrinks: it equals ``KNOWN_NOT_STRICT`` below, so adding a name (or putting back a file
that was promoted) means editing this constant too, which shows in review. pyright itself is not
run here; the gate is driven with pyright-shaped JSON as in test_pyright_baseline.py.
"""

import importlib.util
import json
import subprocess
import tomllib
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
VERSION = "1.1.414"

# The files that were not strict when the ratchet started (T-41 stage 2). Promote one by moving it
# to pyproject strict and removing it from the baseline and from here.
KNOWN_NOT_STRICT = frozenset(
    [
        "agent_dev/domain/api_retry.py",
        "agent_dev/domain/console_text.py",
        "agent_dev/domain/content.py",
        "agent_dev/domain/context_policy.py",
        "agent_dev/domain/contracts.py",
        "agent_dev/domain/criteria_tests.py",
        "agent_dev/domain/daily_cap.py",
        "agent_dev/domain/deliverables.py",
        "agent_dev/domain/design_reference.py",
        "agent_dev/domain/drift.py",
        "agent_dev/domain/exec_policy.py",
        "agent_dev/domain/execution_limits.py",
        "agent_dev/domain/failure_repeat.py",
        "agent_dev/domain/findings.py",
        "agent_dev/domain/handoff_readiness.py",
        "agent_dev/domain/integration_binding.py",
        "agent_dev/domain/json_schema.py",
        "agent_dev/domain/launch_grammar.py",
        "agent_dev/domain/launch_policy.py",
        "agent_dev/domain/legacy.py",
        "agent_dev/domain/live_log.py",
        "agent_dev/domain/markdown_print.py",
        "agent_dev/domain/mcp_protocol.py",
        "agent_dev/domain/model_routing.py",
        "agent_dev/domain/output_language.py",
        "agent_dev/domain/price_catalog.py",
        "agent_dev/domain/project_roles.py",
        "agent_dev/domain/prompt_cache.py",
        "agent_dev/domain/review_scorecard.py",
        "agent_dev/domain/role_policy.py",
        "agent_dev/domain/runner_failure.py",
        "agent_dev/domain/scan_compare.py",
        "agent_dev/domain/scan_report.py",
        "agent_dev/domain/session_ids.py",
        "agent_dev/domain/session_output.py",
        "agent_dev/domain/settings_resolution.py",
        "agent_dev/domain/skill_frontmatter.py",
        "agent_dev/domain/skill_selection.py",
        "agent_dev/domain/spec_review.py",
        "agent_dev/domain/studio.py",
        "agent_dev/domain/test_evidence.py",
        "agent_dev/domain/transitions.py",
        "agent_dev/domain/usage_policy.py",
        "agent_dev/domain/usage_record.py",
        "agent_dev/domain/usage_report.py",
        "agent_dev/domain/weakening_signals.py",
        "agent_dev/domain/wording.py",
        "agent_dev/domain/workflow_graph.py",
        "agent_dev/ports/workflow.py",
    ]
)


def _load():
    spec = importlib.util.spec_from_file_location(
        "pyright_baseline_strict", ROOT / "scripts" / "pyright_baseline.py"
    )
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


baseline = _load()

DOMAIN = (
    "agent_dev/domain/__init__.py",
    "agent_dev/domain/a.py",
    "agent_dev/domain/b.py",
    "agent_dev/ports/__init__.py",
    "agent_dev/core/io.py",
)


def _project(tmp_path, strict, names=DOMAIN):
    for name in names:
        path = tmp_path / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("x = 1\n", encoding="utf-8")
    entries = "".join(f"    {json.dumps(item)},\n" for item in strict)
    (tmp_path / "pyproject.toml").write_text(
        f'[tool.pyright]\npythonVersion = "3.11"\ninclude = ["agent_dev"]\nstrict = [\n{entries}]\n',
        encoding="utf-8",
    )
    return tmp_path


def _runner(root, calls):
    files = baseline.source_count(root)

    def run(command, **kwargs):
        calls.append(command)
        if command[-1] == "--version":
            return subprocess.CompletedProcess(command, 0, stdout=f"pyright {VERSION}\n", stderr="")
        report = {"version": VERSION, "generalDiagnostics": [], "summary": {"filesAnalyzed": files}}
        return subprocess.CompletedProcess(command, 0, stdout=json.dumps(report), stderr="")

    return run


def _main(tmp_path, strict, not_strict, argv=(), platforms=None, names=DOMAIN):
    root = _project(tmp_path, strict, names)
    path = tmp_path / "baseline.json"
    path.write_text(
        json.dumps(
            {
                "_comment": "c",
                "pyright": VERSION,
                "not_strict": list(not_strict),
                "platforms": platforms or {"Linux": {}, "Darwin": {}, "Windows": {}},
            }
        ),
        encoding="utf-8",
    )
    calls = []
    return baseline.main(list(argv), _runner(root, calls), root, path), path, calls


STRICT = ["agent_dev/domain/__init__.py", "agent_dev/domain/a.py", "agent_dev/ports/__init__.py"]
NOT_STRICT = ["agent_dev/domain/b.py"]


def test_the_split_passes(tmp_path):
    code, _, calls = _main(tmp_path, STRICT, NOT_STRICT)
    assert code == 0 and len(calls) == 4


@pytest.mark.parametrize(
    "new", ["agent_dev/domain/c.py", "agent_dev/domain/sub/d.py", "agent_dev/ports/e.py"]
)
def test_a_new_file_must_be_strict(tmp_path, capsys, new):  # S1
    code, _, calls = _main(tmp_path, STRICT, NOT_STRICT, names=(*DOMAIN, new))
    err = capsys.readouterr().err
    assert code == 1 and calls == [] and new in err and "pyproject strict에 넣으세요" in err


def test_a_file_cannot_leave_strict(tmp_path, capsys):  # S2
    code, _, _ = _main(tmp_path, [n for n in STRICT if not n.endswith("a.py")], NOT_STRICT)
    assert code == 1 and "agent_dev/domain/a.py" in capsys.readouterr().err


def test_a_file_in_both_lists_fails(tmp_path, capsys):  # S3
    code, _, _ = _main(tmp_path, STRICT, sorted([*NOT_STRICT, "agent_dev/domain/a.py"]))
    assert code == 1 and "not_strict에서 지우세요" in capsys.readouterr().err


def test_a_removed_file_left_in_not_strict_fails(tmp_path, capsys):  # S4
    code, _, _ = _main(tmp_path, STRICT, sorted([*NOT_STRICT, "agent_dev/domain/gone.py"]))
    assert code == 1 and "agent_dev/domain/gone.py" in capsys.readouterr().err


def test_errors_of_a_strict_file_cannot_sit_in_the_baseline(tmp_path, capsys):  # S5
    platforms = {"Linux": {}, "Darwin": {}, "Windows": {"agent_dev/domain/a.py": {"r": 1}}}
    code, _, calls = _main(tmp_path, STRICT, NOT_STRICT, platforms=platforms)
    assert code == 2 and calls == [] and "agent_dev/domain/a.py" in capsys.readouterr().err


@pytest.mark.parametrize(
    "entry",
    [
        "agent_dev/domain",
        "agent_dev/domain/*.py",
        "agent_dev/domain/missing.py",
        "agent_dev/core/io.py",
        "./agent_dev/domain/a.py",
        "agent_dev/domain/A.py",
        "agent_dev/domain/a.py ",
    ],
)
def test_strict_entries_are_exact_file_names_of_the_scope(tmp_path, capsys, entry):  # S6
    code, _, calls = _main(tmp_path, [*STRICT, entry], NOT_STRICT)
    assert code == 2 and calls == [] and "실제 이름이 아닙니다" in capsys.readouterr().err


def test_a_strict_entry_twice_is_refused(tmp_path):
    code, _, _ = _main(tmp_path, [*STRICT, STRICT[0]], NOT_STRICT)
    assert code == 2


def test_a_badly_shaped_not_strict_is_refused(tmp_path):  # S7
    code, _, calls = _main(tmp_path, STRICT, ["agent_dev/domain/b.py", "agent_dev/domain/a.py"])
    assert code == 2 and calls == []


def test_show_keeps_the_old_list_and_never_adds_a_name(tmp_path, capsys):  # S8
    names = (*DOMAIN, "agent_dev/domain/new.py")
    old = ["agent_dev/domain/b.py", "agent_dev/domain/gone.py"]
    code, path, _ = _main(tmp_path, STRICT, old, ["--show"], names=names)
    shown = json.loads(capsys.readouterr().out)
    assert code == 0 and shown["not_strict"] == [
        "agent_dev/domain/b.py"
    ]  # gone dropped, new not added
    path.write_text("<<<<<<< HEAD\n", encoding="utf-8")
    assert baseline.main(["--show"], _runner(tmp_path, []), tmp_path, path) == 0
    assert json.loads(capsys.readouterr().out)["not_strict"] == []  # filled by hand next time


def test_update_keeps_not_strict(tmp_path):
    platforms = {"Linux": {}, "Darwin": {}, "Windows": {"agent_dev/core/io.py": {"r": 1}}}
    code, path, _ = _main(tmp_path, STRICT, NOT_STRICT, platforms=platforms)
    assert code == 1  # lowered
    assert baseline.main(["--update"], _runner(tmp_path, []), tmp_path, path) == 0
    assert json.loads(path.read_text(encoding="utf-8"))["not_strict"] == NOT_STRICT


def test_the_repository_split_matches_the_known_list():  # S9
    strict = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))["tool"][
        "pyright"
    ]["strict"]
    not_strict = baseline.read_baseline()["not_strict"]
    assert set(not_strict) == KNOWN_NOT_STRICT, (
        "not_strict는 줄기만 한다: 승격한 파일은 KNOWN_NOT_STRICT에서도 지우세요"
    )
    assert not set(strict) & set(not_strict)
    assert sorted([*strict, *not_strict]) == baseline.strict_scope()
    assert strict == sorted(strict)
    assert (
        baseline.strict_problems(ROOT, strict, not_strict, baseline.read_baseline()["platforms"])
        == []
    )
