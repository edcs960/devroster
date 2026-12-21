"""Coverage floors (T-42): scripts/coverage_floor.py and its place in CI and ci_local."""

import importlib.util
import json
import ntpath
import os
import shlex
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]


def _load(name):
    spec = importlib.util.spec_from_file_location(name, ROOT / "scripts" / f"{name}.py")
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


floor = _load("coverage_floor")
ci_local = _load("ci_local")


def _floors(total=80, **files):
    values = {name: 80 for name in floor.PROTECTED}
    values.update(files)
    return {"total": total, "files": values}


def _measured(total=85.0, **files):
    values = {name: 85.0 for name in floor.PROTECTED}
    values.update(files)
    return {"total": total, "files": values}


def test_ratio_weights_lines_and_branches_by_count():
    assert floor.ratio(90, 100, 10, 20) == pytest.approx(100 * 100 / 120)
    assert floor.ratio(0, 0, 0, 0) is None
    for bad in [(-1, 1, 0, 0), (2, 1, 0, 0), (1, 1, 3, 2), (True, 1, 0, 0), (1.0, 1, 0, 0)]:
        with pytest.raises(floor.FloorError):
            floor.ratio(*bad)


def test_relative_name_resolves_links_and_rejects_outside(tmp_path):
    real = tmp_path / "real"
    (real / "agent_dev").mkdir(parents=True)
    (real / "agent_dev" / "x.py").write_text("", encoding="utf-8")
    alias = tmp_path / "alias"
    try:
        alias.symlink_to(real, target_is_directory=True)
    except OSError:
        pytest.skip("symbolic links unavailable")
    # Measured through the link, compared with the real root (macOS /var -> /private/var).
    assert floor.relative_name(str(alias / "agent_dev" / "x.py"), str(real)) == "agent_dev/x.py"
    assert floor.relative_name("agent_dev/x.py", str(real)) == "agent_dev/x.py"
    assert floor.relative_name(str(tmp_path / "other.py"), str(real)) is None


def test_relative_name_windows_paths_case_and_drive():
    assert floor.relative_name(r"C:\Repo\agent_dev\ui\session.py", r"c:\repo", ntpath) == "agent_dev/ui/session.py"
    assert floor.relative_name(r"D:\Repo\agent_dev\x.py", r"C:\Repo", ntpath) is None
    assert floor.relative_name(r"C:\Other\x.py", r"C:\Repo", ntpath) is None


def test_validate_rejects_bad_values_and_missing_protected_files():
    assert floor.validate(_floors()) == _floors()
    with pytest.raises(floor.FloorError):
        floor.validate({"total": 80})
    with pytest.raises(floor.FloorError):
        floor.validate(dict(_floors(), extra=1))
    for bad in (101, -1, True, 80.5, "80"):
        with pytest.raises(floor.FloorError):
            floor.validate(_floors(total=bad))
    missing = _floors()
    del missing["files"][floor.PROTECTED[0]]
    with pytest.raises(floor.FloorError, match="빠졌습니다"):
        floor.validate(missing)


def test_check_reports_drops_and_missing_files_only():
    assert floor.check(_measured(), _floors()) == []
    name = floor.PROTECTED[0]
    failures = floor.check(_measured(total=79.99, **{name: 79.0}), _floors())
    assert len(failures) == 2 and "전체" in failures[0] and name in failures[1]
    gone = _measured()
    del gone["files"][name]
    assert any("측정 결과에 없습니다" in line for line in floor.check(gone, _floors()))
    # A drop inside the same whole percentage passes (documented limit).
    assert floor.check(_measured(total=80.0), _floors(total=80)) == []


def test_raise_and_update_keep_the_margin_and_never_lower():
    name = floor.PROTECTED[1]
    measured = _measured(total=90.9, **{name: 50.0})
    floors = _floors(total=80, **{name: 80})
    higher = floor.raised(measured, floors)
    assert higher["total"] == 90 - floor.MARGIN_TOTAL
    assert name not in higher  # Below its floor: reported by check(), never lowered.
    new = floor.updated(measured, floors)
    assert new["files"][name] == 80
    assert set(new["files"]) == set(floors["files"])
    assert floor.updated(measured, new) == new  # Repeating --update changes nothing.
    # Within the margin nothing is suggested.
    close = _measured(total=81.5, **{n: 82.9 for n in floor.PROTECTED})
    assert floor.raised(close, _floors(total=80)) == {}


def test_floors_file_is_valid_and_names_real_modules():
    floors = floor.read_floors()
    assert set(floors["files"]) >= set(floor.PROTECTED)
    for name in floors["files"]:
        assert name.startswith("agent_dev/") and (ROOT / name).is_file(), name


def _quality_test_lines():
    """Every quality-job command that runs the tests or reads coverage, in order."""
    commands = ci_local.quality_commands(
        (ROOT / ".github" / "workflows" / "refactor-quality.yml").read_text(encoding="utf-8")
    )
    return [c for c in commands if "pytest" in c or "coverage" in c]


def _normalized_workflow(lines):
    return [[a for a in shlex.split(line) if not a.startswith("--junitxml")] for line in lines]


def test_ci_local_tests_step_matches_the_workflow():
    local = ci_local.test_commands(Path("/venv/bin/python"))
    # Allowed differences only: the interpreter path and the JUnit report CI uploads.
    normalized = [["python", *command[1:]] for command in local]
    # Whole list: an extra, missing or reordered test/coverage command fails.
    assert normalized == _normalized_workflow(_quality_test_lines())
    assert local[0][1:3] == ["-m", "pytest"] and local[1][-1] == "scripts/coverage_floor.py"
    for command in (local[0][1:], _normalized_workflow(_quality_test_lines())[0][1:]):
        assert ci_command_problem(command) is None, command


def ci_command_problem(argv):
    """The CI test command must run in parallel AND measure coverage (T-91): a run that drops both
    (`python -m pytest -q`) is measured by nothing, and a serial one is slow again."""
    workers = _worker_values(argv)
    if not workers or any(value not in ("auto", "logical") and not (value.isdigit() and int(value) > 0) for value in workers):
        return "the CI test command must run in parallel (-n auto, logical or a positive number)"
    if "--cov" not in argv and not any(a.startswith("--cov=") for a in argv):
        return "the CI test command must measure coverage (--cov)"
    if "--no-cov" in argv or "--no-cov-on-fail" in argv:
        return "the CI test command must not turn coverage off"
    return coverage_command_problem(argv)


def _worker_values(argv):
    values = []
    for i, a in enumerate(argv):
        if a in ("-n", "--numprocesses"):
            values.append(argv[i + 1] if i + 1 < len(argv) else "")
        elif a.startswith(("-n=", "--numprocesses=")):
            values.append(a.split("=", 1)[1])
        elif a.startswith("-n") and a[2:]:
            values.append(a[2:])
    return values


def test_ci_command_problem_requires_parallel_and_coverage():
    for line in ("-m pytest -q", "-m coverage run -m pytest -q", "-m pytest -q -n auto", "-m pytest -q --cov --cov-report=",
                 "-m pytest -q -n 0 --cov", "-m pytest -q -n0 --cov", "-m pytest -q --numprocesses=0 --cov",
                 "-m pytest -q -n auto --cov --no-cov", "-m pytest -q -n auto --cov --no-cov-on-fail"):
        assert ci_command_problem(line.split()) is not None, line
    assert ci_command_problem(["-m", "pytest", "-q", "-n", "auto", "--dist", "loadgroup", "--cov", "--cov-report="]) is None


def coverage_command_problem(argv):
    """Why a test command would measure coverage wrongly in parallel, or None (T-91).

    Parallel workers (pytest-xdist) must be measured by pytest-cov (`--cov`): wrapping them in
    `coverage run` measures only the controller, and no `--cov` at all measures nothing.
    """
    parallel = any(a in ("-n", "--numprocesses") or a.startswith(("-n=", "--numprocesses=")) or (a.startswith("-n") and a[2:].isdigit()) for a in argv)
    wrapped = argv[:3] == ["-m", "coverage", "run"]
    if parallel and wrapped:
        return "parallel workers under `coverage run` are not measured"
    if parallel and "--cov" not in argv and not any(a.startswith("--cov=") for a in argv):
        return "parallel run without --cov measures no coverage"
    return None


def test_coverage_command_problem_rejects_unmeasured_parallel_runs():
    rejected = [
        "-m coverage run -m pytest -q -n auto",
        "-m coverage run -m pytest -q -n 4",
        "-m coverage run -m pytest -q -n4",
        "-m coverage run -m pytest -q --numprocesses=auto",
        "-m pytest -q -n auto",
        "-m pytest -q -n auto --dist loadgroup --cov-report=",
    ]
    for line in rejected:
        assert coverage_command_problem(line.split()) is not None, line
    accepted = [
        "-m pytest -q -n auto --dist loadgroup --cov --cov-report=",
        "-m pytest -q -n auto --cov=agent_dev",
        "-m coverage run -m pytest -q",  # the serial form: only the combination is judged here
    ]
    for line in accepted:
        assert coverage_command_problem(line.split()) is None, line


def test_workflow_comparison_catches_added_or_reordered_commands():
    lines = _quality_test_lines()
    local = [["python", *c[1:]] for c in ci_local.test_commands(Path("python"))]
    for changed in (
        [*lines, "python -m pytest -q tests/test_extra.py"],
        [*lines, "python scripts/coverage_floor.py"],
        list(reversed(lines)),
        lines[:1],
    ):
        assert local != _normalized_workflow(changed)


def test_ci_local_stops_before_the_floor_check_when_tests_fail(monkeypatch, capsys):
    calls = []

    def fake_run(command, **kwargs):
        calls.append(command)
        if "-c" in command:
            return subprocess.CompletedProcess(command, 0, stdout="3.11.0\n", stderr="")
        return subprocess.CompletedProcess(command, 1 if "pytest" in command else 0)

    monkeypatch.setattr(ci_local.subprocess, "run", fake_run)
    assert ci_local.main(["--step", "tests"]) == 1
    assert not any("scripts/coverage_floor.py" in c for c in calls)
    assert "tests: FAIL" in capsys.readouterr().out


def _measure_sample(tmp_path, branch=True):
    """A tiny package measured in a child process (no nested tracing in this process)."""
    package = tmp_path / "proj" / "agent_dev"
    package.mkdir(parents=True)
    (package / "__init__.py").write_text("", encoding="utf-8")
    (package / "sample.py").write_text(
        "def pick(flag):\n    if flag:\n        return 1\n    return 2\n", encoding="utf-8"
    )
    run = tmp_path / "proj" / "run.py"
    run.write_text("from agent_dev.sample import pick\npick(True)\n", encoding="utf-8")
    data = tmp_path / "data" / ".coverage"
    data.parent.mkdir()
    command = [sys.executable, "-m", "coverage", "run", f"--data-file={data}", "--source=agent_dev"]
    if branch:
        command.append("--branch")
    env = {k: v for k, v in os.environ.items() if not k.startswith("COVERAGE")}
    subprocess.run([*command, str(run)], cwd=tmp_path / "proj", check=True, env=env,
                   capture_output=True, timeout=120)
    return data, tmp_path / "proj"


def test_measure_reads_real_coverage_data_from_another_directory(tmp_path, monkeypatch):
    data, root = _measure_sample(tmp_path)
    monkeypatch.chdir(tmp_path)
    measured = floor.measure(data, root)
    # 3 of 4 statements, 1 of 2 branches -> 4 of 6, for the file and (only file) the total.
    assert measured["files"]["agent_dev/sample.py"] == pytest.approx(100 * 4 / 6)
    assert measured["total"] == pytest.approx(100 * 4 / 6)
    assert set(measured["files"]) == {"agent_dev/sample.py"}  # Empty __init__ is skipped.


def test_measure_refuses_missing_corrupt_and_line_only_data(tmp_path):
    with pytest.raises(floor.FloorError, match="없습니다"):
        floor.measure(tmp_path / "missing", tmp_path)
    corrupt = tmp_path / "corrupt"
    corrupt.write_bytes(b"not a database")
    with pytest.raises(floor.FloorError):
        floor.measure(corrupt, tmp_path)
    data, root = _measure_sample(tmp_path / "lines", branch=False)
    with pytest.raises(floor.FloorError, match="분기"):
        floor.measure(data, root)


def test_main_exits_2_without_data(tmp_path, capsys):
    assert floor.main(["--data-file", str(tmp_path / "none")]) == 2
    assert "커버리지 하한 검사를 할 수 없습니다" in capsys.readouterr().err


def test_main_update_writes_only_higher_floors(tmp_path, monkeypatch):
    target = tmp_path / "floors.json"
    target.write_text(json.dumps(_floors(total=50)), encoding="utf-8")
    monkeypatch.setattr(floor, "FLOORS", target)
    monkeypatch.setattr(floor, "measure", lambda data_file, root=ROOT: _measured(total=70.0))
    assert floor.main(["--update"]) == 0
    saved = json.loads(target.read_text(encoding="utf-8"))
    assert saved["total"] == 69 and all(v == 83 for v in saved["files"].values())


def test_read_floors_reports_bad_json_and_unreadable_paths(tmp_path):
    bad = tmp_path / "floors.json"
    bad.write_text("{not json", encoding="utf-8")
    with pytest.raises(floor.FloorError, match="JSON"):
        floor.read_floors(bad)
    with pytest.raises(floor.FloorError):
        floor.read_floors(tmp_path)  # A folder, not a file.
    with pytest.raises(floor.FloorError, match="없습니다"):
        floor.read_floors(tmp_path / "missing.json")


def test_main_exits_1_below_a_floor(tmp_path, monkeypatch, capsys):
    target = tmp_path / "floors.json"
    target.write_text(json.dumps(_floors(total=90)), encoding="utf-8")
    monkeypatch.setattr(floor, "FLOORS", target)
    monkeypatch.setattr(floor, "measure", lambda data_file, root=ROOT: _measured(total=85.0))
    assert floor.main(["--update"]) == 1
    assert "하한 미달" in capsys.readouterr().err
    assert json.loads(target.read_text(encoding="utf-8"))["total"] == 90  # Untouched.


def test_failed_update_keeps_the_floors_file(tmp_path, monkeypatch):
    target = tmp_path / "floors.json"
    original = json.dumps(_floors(total=50))
    target.write_text(original, encoding="utf-8")
    monkeypatch.setattr(floor, "FLOORS", target)
    monkeypatch.setattr(floor, "measure", lambda data_file, root=ROOT: _measured(total=70.0))

    def broken(*args, **kwargs):
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(floor.os, "replace", broken)
    assert floor.main(["--update"]) == 2
    assert target.read_text(encoding="utf-8") == original
    assert not (tmp_path / "floors.json.tmp").exists()


def test_korean_output_survives_a_non_utf8_pipe(tmp_path):
    env = dict(os.environ, PYTHONIOENCODING="cp1252")
    env.pop("PYTHONUTF8", None)
    result = subprocess.run(
        [sys.executable, str(ROOT / "scripts" / "coverage_floor.py"), "--data-file", str(tmp_path / "none")],
        check=False, capture_output=True, env=env, timeout=120,
    )
    assert result.returncode == 2
    assert "커버리지 하한 검사를 할 수 없습니다" in result.stderr.decode("utf-8")


def test_lowest_takes_the_lower_value_per_file_and_drops_partial_files():
    a = {"total": 85.0, "files": {"x.py": 90.0, "y.py": 70.0}}
    b = {"total": 84.0, "files": {"x.py": 88.0}}
    assert floor.lowest([a, b]) == {"total": 84.0, "files": {"x.py": 88.0}}
    with pytest.raises(floor.FloorError):
        floor.lowest([])


def test_main_uses_the_lowest_of_several_data_files(tmp_path, monkeypatch, capsys):
    target = tmp_path / "floors.json"
    target.write_text(json.dumps(_floors(total=80)), encoding="utf-8")
    monkeypatch.setattr(floor, "FLOORS", target)
    runs = {"a": _measured(total=90.0), "b": _measured(total=79.5)}
    monkeypatch.setattr(floor, "measure", lambda data_file, root=ROOT: runs[data_file.name])
    assert floor.main(["--data-file", str(tmp_path / "a"), "--data-file", str(tmp_path / "b")]) == 1
    assert "79.50%" in capsys.readouterr().err


def test_ci_local_writes_the_junit_report_only_when_asked():
    plain = ci_local.test_commands(Path("python"))
    asked = ci_local.test_commands(Path("python"), "out.xml")
    assert asked[0] == [*plain[0], "--junitxml=out.xml"] and asked[1:] == plain[1:]
