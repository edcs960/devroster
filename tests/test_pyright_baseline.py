"""Pyright baseline (T-41): scripts/pyright_baseline.py, its settings and its place in CI and ci_local.

pyright itself is not run here (node, ~10 s per platform): the script's pure parts are tested
with pyright-shaped JSON, and the real runs are recorded in the pull request.
"""

import importlib.util
import json
import ntpath
import os
import shlex
import subprocess
import sys
import tomllib
from collections import Counter
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tests"))

import audit_scan


def _load(name):
    spec = importlib.util.spec_from_file_location(name, ROOT / "scripts" / f"{name}.py")
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


baseline = _load("pyright_baseline")
ci_local = _load("ci_local")
VERSION = "1.1.414"

# Line-end suppressions that exist today, by (file, code before the comment, the comment), each
# exactly once. Moving one to another line, copying a line, widening its rule (a bare
# ``# pyright: ignore``) or adding one fails: a suppression is a reviewed exception, not a free pass.
KNOWN_TYPE_SUPPRESSIONS = Counter([
    ("agent_dev/adapters/diagnostics.py",
     "return tuple(int(part) for part in found.groups()) if result.returncode == 0 and found else None",
     "# type: ignore[return-value]"),
    ("agent_dev/adapters/process_group.py", 'kernel = ctypes.WinDLL("kernel32", use_last_error=True)',
     "# type: ignore[attr-defined]"),
    ("agent_dev/adapters/process_guard.py", "from process_group import (", "# type: ignore[no-redef]"),
    ("agent_dev/adapters/process_guard.py", "from windows_launch import windows_command", "# type: ignore[no-redef]"),
    ("agent_dev/adapters/role_execution.py", "__hash__ = None", "# type: ignore[assignment]"),
    ("agent_dev/runners/process.py", "remembered.stderr = stderr_text", "# pyright: ignore[reportAttributeAccessIssue]"),
    ("agent_dev/storage/process_registry.py", 'kernel = ctypes.WinDLL("kernel32", use_last_error=True)',
     "# type: ignore[attr-defined]"),
    ("agent_dev/storage/process_registry.py", "return GONE if ctypes.get_last_error() in (5, 87) else None",
     "# pyright: ignore[reportAttributeAccessIssue]  # Windows-only API; access denied / no such PID"),
])


def _diagnostic(root, name, rule="reportAttributeAccessIssue", severity="error", line=3, message="문제"):
    item = {"file": str(root / name), "severity": severity, "message": message,
            "range": {"start": {"line": line, "character": 0}, "end": {"line": line, "character": 1}}}
    if rule is not None:
        item["rule"] = rule
    return item


def _report(diagnostics, files=2, version=VERSION):
    return {"version": version, "generalDiagnostics": diagnostics,
            "summary": {"filesAnalyzed": files, "errorCount": len(diagnostics)}}


PYPROJECT = '[tool.pyright]\npythonVersion = "3.11"\ninclude = ["agent_dev"]\n'


def _project(tmp_path, names=("agent_dev/a.py", "agent_dev/b.py"), pyproject=PYPROJECT):
    for name in names:
        path = tmp_path / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("x = 1\n", encoding="utf-8")
    (tmp_path / "pyproject.toml").write_text(pyproject, encoding="utf-8")
    return tmp_path


def _runner(per_platform, code=1, calls=None):
    def run(command, **kwargs):
        if calls is not None:
            calls.append((command, kwargs))
        if command[-1] == "--version":
            assert kwargs["env"]["PYRIGHT_PYTHON_IGNORE_WARNINGS"] == "1"
            return subprocess.CompletedProcess(command, 0, stdout=f"pyright {VERSION}\n", stderr="")
        platform = command[command.index("--pythonplatform") + 1]
        report = per_platform.get(platform, _report([]))
        stdout = report if isinstance(report, str) else json.dumps(report)
        return subprocess.CompletedProcess(command, code, stdout=stdout, stderr="")
    return run


def _write_baseline(path, platforms=None, version=VERSION, not_strict=()):
    data = {"_comment": "기준선", "pyright": version, "not_strict": list(not_strict),
            "platforms": platforms or {"Linux": {}, "Darwin": {}, "Windows": {}}}
    path.write_text(json.dumps(data), encoding="utf-8")
    return path


# S1 counting


def test_counts_errors_and_warnings_per_file_and_rule_only(tmp_path):
    root = _project(tmp_path)
    report = _report([
        _diagnostic(root, "agent_dev/a.py"),
        _diagnostic(root, "agent_dev/a.py", line=40),  # another line, same key
        _diagnostic(root, "agent_dev/a.py", severity="warning", rule="reportUnusedVariable"),
        _diagnostic(root, "agent_dev/a.py", severity="information"),
        _diagnostic(root, "agent_dev/b.py", rule=None),
    ])
    found, shown = baseline.counts(report, root)
    assert found == {"agent_dev/a.py": {"reportAttributeAccessIssue": 2, "reportUnusedVariable": 1},
                     "agent_dev/b.py": {"-": 1}}
    assert shown[("agent_dev/a.py", "reportAttributeAccessIssue")] == ["agent_dev/a.py:4: 문제", "agent_dev/a.py:41: 문제"]


def test_counts_refuse_files_outside_the_repository(tmp_path):
    root = _project(tmp_path / "repo")
    with pytest.raises(baseline.BaselineError):
        baseline.counts(_report([_diagnostic(tmp_path, "elsewhere.py")]), root)


def test_relative_name_resolves_links_and_windows_paths(tmp_path):
    real = _project(tmp_path / "real")
    link = tmp_path / "link"
    link.symlink_to(real, target_is_directory=True)
    assert baseline.relative_name(str(link / "agent_dev" / "a.py"), str(real)) == "agent_dev/a.py"
    # Case is compared as Windows does but kept as written, so a key is the same on every host.
    assert baseline.relative_name(r"C:\Repo\Agent_Dev\A.py", r"c:\repo", ntpath) == "Agent_Dev/A.py"
    assert baseline.relative_name(r"D:\repo\agent_dev\a.py", r"C:\repo", ntpath) is None


# S2 comparison and S3 lowering


def test_compare_new_keys_and_increases_regress_decreases_need_lowering():
    before = {"Windows": {"agent_dev/a.py": {"r1": 2, "r2": 1}}, "Linux": {}}
    now = {"Windows": {"agent_dev/a.py": {"r1": 1}, "agent_dev/b.py": {"r3": 1}}, "Linux": {"agent_dev/a.py": {"r1": 1}}}
    regressions, lowered = baseline.compare(now, before)
    assert regressions == [("Linux", "agent_dev/a.py", "r1", 0, 1), ("Windows", "agent_dev/b.py", "r3", 0, 1)]
    assert lowered == [("Windows", "agent_dev/a.py", "r1", 2, 1), ("Windows", "agent_dev/a.py", "r2", 1, 0)]


def test_compare_moving_an_error_to_another_file_fails():
    regressions, _ = baseline.compare({"Linux": {"agent_dev/b.py": {"r": 1}}}, {"Linux": {"agent_dev/a.py": {"r": 1}}})
    assert regressions == [("Linux", "agent_dev/b.py", "r", 0, 1)]


def test_updated_only_lowers_and_drops_zero_keys():
    before = {"Linux": {}, "Darwin": {"agent_dev/a.py": {"r": 3}}, "Windows": {"agent_dev/a.py": {"r": 2, "s": 1}}}
    now = {"Linux": {}, "Darwin": {"agent_dev/a.py": {"r": 1}}, "Windows": {}}
    assert baseline.updated(now, before) == {"Linux": {}, "Darwin": {"agent_dev/a.py": {"r": 1}}, "Windows": {}}


# S4 baseline file


def test_validate_rejects_bad_shapes():
    good = {"_comment": "c", "pyright": VERSION, "platforms": {"Linux": {}, "Darwin": {}, "Windows": {}},
            "not_strict": ["agent_dev/domain/a.py", "agent_dev/domain/b.py"]}
    assert baseline.validate(good) is good
    # A file that no longer exists is still a valid entry: it shows as lowered until --update.
    gone = {**good, "platforms": {**good["platforms"], "Linux": {"agent_dev/gone.py": {"r": 1}}}}
    assert baseline.validate(gone) is gone
    bad = [
        {**good, "extra": 1},
        {**good, "pyright": ""},
        {**good, "platforms": {"Linux": {}, "Darwin": {}}},
        {**good, "platforms": {**good["platforms"], "FreeBSD": {}}},
        {**good, "platforms": {**good["platforms"], "Linux": {"agent_dev/a.py": {"r": 0}}}},
        {**good, "platforms": {**good["platforms"], "Linux": {"agent_dev/a.py": {"r": True}}}},
        {**good, "platforms": {**good["platforms"], "Linux": {"agent_dev/a.py": {"r": 1.0}}}},
        {**good, "platforms": {**good["platforms"], "Linux": {"agent_dev/a.py": {}}}},
        {**good, "platforms": {**good["platforms"], "Linux": {"scripts/x.py": {"r": 1}}}},
        {**good, "platforms": {**good["platforms"], "Linux": {"agent_dev/../x.py": {"r": 1}}}},
        {**good, "platforms": {**good["platforms"], "Linux": {"agent_dev\\a.py": {"r": 1}}}},
        {**good, "platforms": {**good["platforms"], "Linux": {"agent_dev/a.txt": {"r": 1}}}},
        {k: v for k, v in good.items() if k != "not_strict"},
        {**good, "not_strict": "agent_dev/domain/a.py"},
        {**good, "not_strict": ["agent_dev/domain/b.py", "agent_dev/domain/a.py"]},
        {**good, "not_strict": ["agent_dev/domain/a.py", "agent_dev/domain/a.py"]},
        {**good, "not_strict": ["scripts/a.py"]},
        {**good, "not_strict": ["agent_dev/domain/a.pyi"]},
        {**good, "not_strict": ["agent_dev\\domain\\a.py"]},
        {**good, "not_strict": ["agent_dev/../a.py"]},
        {**good, "not_strict": [1]},
        [],
    ]
    for data in bad:
        with pytest.raises(baseline.BaselineError):
            baseline.validate(data)


def test_write_is_sorted_deterministic_and_keeps_the_file_on_failure(tmp_path, monkeypatch):
    _project(tmp_path)
    path = tmp_path / "b.json"
    data = {"pyright": VERSION, "_comment": "c", "not_strict": [],
            "platforms": {"Windows": {"agent_dev/b.py": {"z": 1, "a": 2}}, "Linux": {}, "Darwin": {}}}
    baseline.write_baseline(data, path)
    first = path.read_bytes()
    baseline.write_baseline(json.loads(first), path)
    assert path.read_bytes() == first and first.endswith(b"}\n")
    assert list(json.loads(first)) == ["_comment", "not_strict", "platforms", "pyright"]

    def fail(*args):
        raise OSError("disk full")
    monkeypatch.setattr(baseline.os, "replace", fail)
    with pytest.raises(baseline.BaselineError):
        baseline.write_baseline({**data, "_comment": "다른"}, path)
    assert path.read_bytes() == first and not (tmp_path / "b.json.tmp").exists()


# S5 unusable runs and S6 how pyright is run


_VALID = json.dumps(_report([]))


# A valid report with a wrong exit code is still refused: 2+ means pyright itself failed.
@pytest.mark.parametrize("code, stdout", [(2, _VALID), (3, _VALID), (4, _VALID), (-9, _VALID), (1, ""), (1, "not json"),
                                          (1, "[]"), (1, '{"generalDiagnostics": []}'),
                                          (1, '{"generalDiagnostics": [], "summary": {}}')])
def test_unusable_pyright_results_are_refused(tmp_path, code, stdout):
    root = _project(tmp_path)

    def run(command, **kwargs):
        return subprocess.CompletedProcess(command, code, stdout=stdout, stderr="오류")
    with pytest.raises(baseline.BaselineError):
        baseline.run("python", "Linux", root, run)


def test_a_hung_pyright_run_is_refused(tmp_path):
    def run(command, **kwargs):
        assert kwargs["timeout"] == baseline.TIMEOUT
        raise subprocess.TimeoutExpired(command, kwargs["timeout"])
    with pytest.raises(baseline.BaselineError, match="초 안에"):
        baseline.run("python", "Linux", _project(tmp_path), run)
    with pytest.raises(baseline.BaselineError, match="초 안에"):
        baseline.prepare("python", tmp_path, run)


def test_pyright_is_prepared_once_before_the_parallel_runs(tmp_path):
    root = _project(tmp_path)
    calls = []
    baseline.measure("py", baseline.PLATFORMS, root, _runner({}, calls=calls))
    assert calls[0][0] == ["py", "-m", "pyright", "--version"] and len(calls) == 4

    def broken(command, **kwargs):
        return subprocess.CompletedProcess(command, 1, stdout="node 설치 실패", stderr="")
    with pytest.raises(baseline.BaselineError, match="준비"):
        baseline.measure("py", baseline.PLATFORMS, root, broken)


def test_missing_pyright_is_refused(tmp_path):
    def run(command, **kwargs):
        raise FileNotFoundError(2, "없음")
    with pytest.raises(baseline.BaselineError):
        baseline.run("python", "Linux", _project(tmp_path), run)


def test_each_platform_runs_once_with_its_platform_json_and_project(tmp_path):
    root = _project(tmp_path)
    calls = []
    measured, _, version = baseline.measure("py", baseline.PLATFORMS, root, _runner({}, calls=calls))
    assert version == VERSION and set(measured) == {"Linux", "Darwin", "Windows"}
    calls = calls[1:]  # after the one preparing run
    platforms = sorted(c[c.index("--pythonplatform") + 1] for c, _ in calls)
    assert platforms == ["Darwin", "Linux", "Windows"]
    for command, kwargs in calls:
        assert command[:3] == ["py", "-m", "pyright"] and "--outputjson" in command
        assert command[command.index("-p") + 1] == str(root) and kwargs["cwd"] == root
        assert command[command.index("--pythonpath") + 1] == "py" and kwargs["timeout"] == baseline.TIMEOUT


def test_files_analyzed_must_equal_every_py_and_pyi_file(tmp_path):
    root = _project(tmp_path)
    with pytest.raises(baseline.BaselineError, match="파일 수"):
        baseline.measure("py", ("Linux",), root, _runner({"Linux": _report([], files=1)}))
    # A stub, or a module in a hidden folder pyright skips, is counted and refused by name.
    (root / "agent_dev" / "a.pyi").write_text("x: int\n", encoding="utf-8")
    (root / "agent_dev" / ".hidden").mkdir()
    (root / "agent_dev" / ".hidden" / "h.py").write_text("x = 1\n", encoding="utf-8")
    assert baseline.source_count(root) == 4
    with pytest.raises(baseline.BaselineError, match="스텁"):
        baseline.measure("py", ("Linux",), root, _runner({"Linux": _report([], files=4)}))


def test_layout_problems_name_stubs_and_files_pyright_skips(tmp_path):
    root = _project(tmp_path)
    assert baseline.layout_problems(root) == []
    for name in ("agent_dev/.pad.py", "agent_dev/node_modules/real.py", "agent_dev/__pycache__/x.py",
                 "agent_dev/core/t.pyi", "agent_dev-stubs/core/t.pyi", "typings/signal.pyi",
                 "agent_dev/__pycache__/x.cpython-311.pyc", ".typing-aid/agent_dev/__init__.pyi"):
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("x = 1\n", encoding="utf-8")
    (root / "src").symlink_to(root / ".typing-aid", target_is_directory=True)
    assert baseline.layout_problems(root) == [
        "typings", "src", "agent_dev-stubs", "agent_dev/.pad.py", "agent_dev/__pycache__/x.py",
        "agent_dev/core/t.pyi", "agent_dev/node_modules/real.py",
    ]
    (root / "src").unlink()
    (root / "src").symlink_to(root / "missing")  # a dangling link is refused as well
    assert "src" in baseline.layout_problems(root)


def test_layout_problems_refuse_links_inside_the_package(tmp_path):
    # pyright does not walk into a linked folder, yet imports through it: its modules go unchecked.
    root = _project(tmp_path)
    (root / "ext").mkdir()
    (root / "ext" / "mod.py").write_text("def bad() -> int:\n    return 'x'\n", encoding="utf-8")
    (root / "agent_dev" / "zlink").symlink_to(root / "ext", target_is_directory=True)
    (root / "agent_dev" / "c.py").symlink_to(root / "agent_dev" / "a.py")
    assert baseline.layout_problems(root) == ["agent_dev/c.py", "agent_dev/zlink"]


def test_platforms_must_report_one_version(tmp_path):
    root = _project(tmp_path)
    runner = _runner({"Linux": _report([]), "Darwin": _report([], version="1.1.999")})
    with pytest.raises(baseline.BaselineError, match="버전"):
        baseline.measure("py", ("Linux", "Darwin"), root, runner)


# S10 main


def _main(tmp_path, argv, per_platform, platforms=None, version=VERSION):
    root = _project(tmp_path)
    path = _write_baseline(tmp_path / "baseline.json", platforms, version)
    return baseline.main(argv, _runner(per_platform), root, path), path


def test_main_passes_when_equal(tmp_path, capsys):
    code, _ = _main(tmp_path, [], {})
    assert code == 0 and "기준선과 같습니다" in capsys.readouterr().out


def test_main_fails_on_a_new_error_and_shows_it(tmp_path, capsys):
    root = tmp_path
    code, _ = _main(tmp_path, [], {"Windows": _report([_diagnostic(root, "agent_dev/a.py", message="새 오류\n자세히")])})
    err = capsys.readouterr().err
    assert code == 1 and "Windows agent_dev/a.py reportAttributeAccessIssue: 기준선 0 → 측정 1" in err
    assert "agent_dev/a.py:4: 새 오류" in err and "자세히" not in err


def test_main_fails_until_a_fixed_error_is_lowered(tmp_path, capsys):
    platforms = {"Linux": {}, "Darwin": {}, "Windows": {"agent_dev/a.py": {"reportAttributeAccessIssue": 2}}}
    code, path = _main(tmp_path, [], {"Windows": _report([_diagnostic(tmp_path, "agent_dev/a.py")])}, platforms)
    assert code == 1 and "--update" in capsys.readouterr().err
    code = baseline.main(["--update"], _runner({"Windows": _report([_diagnostic(tmp_path, "agent_dev/a.py")])}), tmp_path, path)
    assert code == 0
    assert json.loads(path.read_text(encoding="utf-8"))["platforms"]["Windows"] == {"agent_dev/a.py": {"reportAttributeAccessIssue": 1}}


def test_update_never_writes_when_a_count_went_up(tmp_path):
    platforms = {"Linux": {}, "Darwin": {"agent_dev/a.py": {"r": 2}}, "Windows": {}}
    root = _project(tmp_path)
    path = _write_baseline(tmp_path / "baseline.json", platforms)
    before = path.read_bytes()
    runner = _runner({"Windows": _report([_diagnostic(root, "agent_dev/b.py")])})
    assert baseline.main(["--update"], runner, root, path) == 1
    assert path.read_bytes() == before


def test_main_refuses_another_pyright_version_and_bad_flag_mixes(tmp_path, capsys):
    code, _ = _main(tmp_path, [], {}, version="1.1.400")
    assert code == 2 and "--show" in capsys.readouterr().err
    for argv in (["--platform", "Linux", "--update"], ["--platform", "Linux", "--show"], ["--update", "--show"]):
        assert baseline.main(argv, _runner({}), tmp_path, tmp_path / "baseline.json") == 2


def test_platform_option_checks_only_that_platform(tmp_path):
    platforms = {"Linux": {}, "Darwin": {"agent_dev/a.py": {"r": 1}}, "Windows": {}}
    code, _ = _main(tmp_path, ["--platform", "Linux"], {}, platforms)
    assert code == 0


def test_show_prints_a_valid_baseline_with_the_running_version(tmp_path, capsys):
    root = tmp_path
    code, _ = _main(tmp_path, ["--show"], {"Windows": _report([_diagnostic(root, "agent_dev/b.py", rule="x")], version="1.1.500"),
                                           "Linux": _report([], version="1.1.500"), "Darwin": _report([], version="1.1.500")})
    shown = json.loads(capsys.readouterr().out)
    assert code == 0 and shown["pyright"] == "1.1.500"
    assert baseline.validate(shown)["platforms"]["Windows"] == {"agent_dev/b.py": {"x": 1}}


def test_a_removed_file_is_lowered_and_dropped_by_update(tmp_path, capsys):
    platforms = {"Linux": {}, "Darwin": {}, "Windows": {"agent_dev/old.py": {"r": 2}}}
    code, path = _main(tmp_path, [], {}, platforms)
    assert code == 1 and "agent_dev/old.py r: 기준선 2 → 측정 0" in capsys.readouterr().err
    assert baseline.main(["--update"], _runner({}), tmp_path, path) == 0
    assert json.loads(path.read_text(encoding="utf-8"))["platforms"]["Windows"] == {}


def test_show_works_without_a_readable_baseline(tmp_path, capsys):
    root = _project(tmp_path)
    path = tmp_path / "baseline.json"
    path.write_text("<<<<<<< HEAD\n", encoding="utf-8")  # a merge conflict left in the file
    assert baseline.main(["--show"], _runner({}), root, path) == 0
    shown = json.loads(capsys.readouterr().out)
    assert shown["_comment"] == baseline.COMMENT and baseline.validate(shown)
    assert baseline.main([], _runner({}), root, path) == 2


# S7 settings that decide what pyright checks


def test_pyright_settings_check_all_of_agent_dev_and_nothing_hides_files():
    settings = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))["tool"]["pyright"]
    assert set(settings) <= {"pythonVersion", "include", "strict"}
    assert settings["include"] == ["agent_dev"] and settings["pythonVersion"] == "3.11"
    # Other config files or stub folders would change what pyright reports without a diff here.
    assert not (ROOT / "pyrightconfig.json").exists()
    assert baseline.layout_problems() == []
    # No stub anywhere in the repository (virtual environments and tool folders aside).
    stubs, seen = [], set()
    for folder, dirs, files in os.walk(ROOT, followlinks=True):  # a linked folder is searched too
        if os.path.realpath(folder) in seen:
            dirs[:] = []
            continue
        seen.add(os.path.realpath(folder))
        dirs[:] = [d for d in dirs if not d.startswith(".") and d not in ("node_modules", "venv", "build", "dist")]
        stubs += [os.path.join(folder, d) for d in dirs if d.endswith("-stubs")]
        stubs += [os.path.join(folder, f) for f in files if f.endswith(".pyi")]
    assert stubs == []


def test_baseline_file_is_valid_pinned_and_every_platform_stays_clean():
    data = baseline.read_baseline()
    pins = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))["project"]["optional-dependencies"]["ci"]
    assert f"pyright=={data['pyright']}" in pins
    # T-41 stage 2: no platform keeps known errors; a regression anywhere is a new error.
    assert data["platforms"] == {"Linux": {}, "Darwin": {}, "Windows": {}}
    assert data["_comment"] == baseline.COMMENT
    assert all((ROOT / name).is_file() for files in data["platforms"].values() for name in files)
    assert (ROOT / "tests" / "pyright_baseline.json").read_text(encoding="utf-8") == baseline.render(data)


# S8 suppression comments


def test_type_suppressions_finds_every_form_and_ignores_strings():
    lines = [
        "# pyright: basic",
        "#pyright:strict",
        "# pyright: reportAttributeAccessIssue=false",
        "x = 1  # pyright: reportGeneralTypeIssues=false",
        "# type: ignore",
        "def f():",
        "    # type: ignore[attr-defined]",
        "    return 1",
        "y = 2  # type: ignore[assignment]",
        "z = 3  # noqa  # pyright: ignore[reportCallIssue]",
        "s = '# type: ignore'",
        't = """# pyright: basic"""',
        "w = 4  # pyright: ignoreall",
        "#\ufeffpyright: reportAttributeAccessIssue=false",
        "# \ufeff note",
        "# form feed in a note\x0c",
        "v = 5  # type: ignore[assignment]",
        "",
    ]
    source = "\n".join(lines)
    assert audit_scan.type_suppressions(source) == [
        ("config", 1, "", "# pyright: basic"), ("config", 2, "", "#pyright:strict"),
        ("config", 3, "", "# pyright: reportAttributeAccessIssue=false"),
        ("config", 4, "x = 1", "# pyright: reportGeneralTypeIssues=false"),
        ("file", 5, "", "# type: ignore"), ("file", 7, "", "# type: ignore[attr-defined]"),
        ("ignore", 9, "y = 2", "# type: ignore[assignment]"),
        ("ignore", 10, "z = 3", "# noqa  # pyright: ignore[reportCallIssue]"),
        ("config", 13, "w = 4", "# pyright: ignoreall"),
        ("hidden", 14, "", "#\ufeffpyright: reportAttributeAccessIssue=false"),
        ("config", 14, "", "#\ufeffpyright: reportAttributeAccessIssue=false"),
        ("hidden", 15, "", "# \ufeff note"),
        ("ignore", 17, "v = 5", "# type: ignore[assignment]"),
    ]


def test_no_type_check_is_found_in_every_spelling():
    lines = [
        "import typing",
        "from typing import no_type_check",
        "from typing import no_type_check as skip",
        "import typing as t",
        "@typing.no_type_check",
        "def a(): ...",
        "@t.no_type_check",
        "def b(): ...",
        "text = 'no_type_check'",
        "@no_type_check",
        "def c(): ...",
        "",
    ]
    source = "\n".join(lines)
    assert audit_scan.no_type_check_uses(source) == [2, 3, 5, 7, 10]


def test_suppression_comments_are_only_the_known_line_end_ones():
    found = [(name, *entry) for name, source in audit_scan.modules()
             for entry in audit_scan.type_suppressions(source)]
    assert [entry for entry in found if entry[1] != "ignore"] == []
    assert Counter((name, code, comment) for name, _, _, code, comment in found) == KNOWN_TYPE_SUPPRESSIONS


def test_no_function_turns_type_checking_off():
    # @no_type_check hides every error in a function with no comment to count.
    assert {name: lines for name, source in audit_scan.modules()
            if (lines := audit_scan.no_type_check_uses(source))} == {}


# S9 CI and ci_local run the same command


def _typing_lines():
    commands = ci_local.quality_commands(
        (ROOT / ".github" / "workflows" / "refactor-quality.yml").read_text(encoding="utf-8")
    )
    return [shlex.split(c) for c in commands if "pyright" in c]


def test_ci_local_typing_step_matches_the_workflow():
    local = ci_local.typing_commands(Path("/venv/bin/python"))
    assert [["python", *command[1:]] for command in local] == _typing_lines() == [["python", "scripts/pyright_baseline.py"]]


def test_ci_local_runs_the_typing_step(monkeypatch):
    seen = []

    def fake_run(command, **kwargs):
        seen.append(command)
        return subprocess.CompletedProcess(command, 0, stdout="3.11.0\n", stderr="")
    monkeypatch.setattr(ci_local.subprocess, "run", fake_run)
    assert ci_local.main(["--step", "typing"]) == 0
    assert seen[-1] == [sys.executable, "scripts/pyright_baseline.py"]


# S11 the gate run on its own refuses settings and comments that hide errors (T-41 stage 2)


def _gate(tmp_path, argv=(), pyproject=PYPROJECT):
    root = _project(tmp_path, pyproject=pyproject)
    path = _write_baseline(tmp_path / "baseline.json")
    calls = []
    return root, path, calls, lambda: baseline.main(list(argv), _runner({}, calls=calls), root, path)


@pytest.mark.parametrize("argv", [[], ["--show"]])
@pytest.mark.parametrize(
    "pyproject",
    [
        PYPROJECT + "reportAttributeAccessIssue = false\n",  # V1 a key outside the allowed three
        PYPROJECT + 'exclude = ["agent_dev/x"]\n',  # V3
        PYPROJECT.replace('["agent_dev"]', '["agent_dev", "tests"]'),  # V3
        PYPROJECT.replace('"3.11"', '"3.12"'),  # V4
        '[tool.other]\nx = 1\n',  # V5 no [tool.pyright]
        "[tool.pyright\n",  # V5 broken file
        PYPROJECT + 'strict = "agent_dev/domain"\n',  # strict must be a list of paths
    ],
)
def test_settings_that_hide_errors_stop_the_gate_before_pyright(tmp_path, capsys, argv, pyproject):
    _, _, calls, main = _gate(tmp_path, argv, pyproject)
    assert main() == 2 and calls == []  # V6: pyright never ran
    assert "pyright 기준선 검사를 할 수 없습니다" in capsys.readouterr().err


@pytest.mark.parametrize("argv", [[], ["--show"]])
@pytest.mark.parametrize("link", [False, True])
def test_a_pyrightconfig_file_or_link_stops_the_gate(tmp_path, capsys, argv, link):
    root, _, calls, main = _gate(tmp_path, argv)
    if link:
        (root / "pyrightconfig.json").symlink_to(root / "missing.json")
    else:
        (root / "pyrightconfig.json").write_text("{}", encoding="utf-8")
    assert main() == 2 and calls == [] and "pyrightconfig.json" in capsys.readouterr().err


@pytest.mark.parametrize("argv", [[], ["--show"]])
@pytest.mark.parametrize(
    "source",
    [
        "# pyright: basic\nx = 1\n",
        "x = 1  # pyright: strict\n",
        "# type: ignore\nx = 1\n",
        "def f():\n    # type: ignore[attr-defined]\n    return 1\n",
        "#﻿ note\nx = 1\n",
        "import typing\n\n\n@typing.no_type_check\ndef f(): ...\n",
        "def f(:\n",  # a file that cannot be read is refused, not skipped
    ],
)
def test_comments_that_hide_errors_stop_the_gate_before_pyright(tmp_path, capsys, argv, source):
    root, _, calls, main = _gate(tmp_path, argv)
    (root / "agent_dev" / "sub").mkdir()
    (root / "agent_dev" / "sub" / "c.py").write_text(source, encoding="utf-8")
    assert main() == 2 and calls == []
    assert "agent_dev/sub/c.py" in capsys.readouterr().err


def test_line_end_ignores_pass_the_gate_their_list_is_a_test(tmp_path):
    root, _, calls, main = _gate(tmp_path)
    (root / "agent_dev" / "a.py").write_text(  # files analyzed stay 2
        "x = 1  # type: ignore[assignment]\ny = 2  # pyright: ignore[reportCallIssue]\n", encoding="utf-8"
    )
    assert baseline.comment_problems(root) == []
    assert main() == 0 and len(calls) == 4


def test_the_repository_passes_its_own_settings_check():
    assert baseline.check_settings() == tomllib.loads(
        (ROOT / "pyproject.toml").read_text(encoding="utf-8")
    )["tool"]["pyright"]["strict"]


def test_a_file_starting_with_a_utf8_bom_passes_but_a_bom_in_a_comment_does_not(tmp_path):
    root = _project(tmp_path)
    (root / "agent_dev" / "a.py").write_bytes("\ufeffx = 1\n".encode("utf-8"))
    assert baseline.comment_problems(root) == []
    (root / "agent_dev" / "b.py").write_bytes("\ufeff# \ufeff note\nx = 1\n".encode("utf-8"))
    assert baseline.comment_problems(root) == ["agent_dev/b.py:1 hidden"]
