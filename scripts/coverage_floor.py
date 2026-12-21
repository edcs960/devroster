"""Coverage floors: fail when total or a protected file's coverage drops below its floor.

The floors live in ``tests/coverage_floor.json``: ``total`` for the whole package and one
floor per security-boundary module in ``files``. Coverage is line plus branch coverage,
computed from counts as (covered lines + covered branches) / (statements + branches).
Floors are whole percentages and only go up: ``--update`` raises a floor to the measured
value rounded down minus a margin (1 point for the total, 2 for a file) and never lowers or
removes one. The margin absorbs platform-specific branches: the floors are measured on the
maintainer's macOS machine and must also hold on the Linux CI job.

A measured value above its floor is reported, not failed, and is not kept until someone
runs ``--update``. The reference measurements are macOS runs on Python 3.11 and 3.14 with
browser tests off; pass both data files (``--data-file`` repeats) so every value is the
lower of the two (Python 3.11 runs other macOS branches, e.g. without ``os.waitid``). The floors are kept on the
reference environment (``scripts/ci_local.py`` on the maintainer's machine) and other
environments run different platform-specific tests, so a strict "must raise" rule would
fail runs that are fine. Known limits: code that runs only in a child process (an MCP
server loop, the CLI supervisor) is not measured, and a drop inside the same whole
percentage passes.

Usage (from any directory; ``--data-file`` is relative to the current directory):
    python -m pytest -q -n auto --dist loadgroup --cov --cov-report=   (parallel; serial `python -m coverage run -m pytest -q` also works)
    python scripts/coverage_floor.py [--data-file .coverage ...] [--update]

Exit codes: 0 floors hold, 1 a floor is not met, 2 the measurement or floors file is unusable.
"""

from __future__ import annotations

import argparse
import json
import math
import ntpath
import os
import posixpath
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
FLOORS = ROOT / "tests" / "coverage_floor.json"
# Security-boundary modules with their own floor; the list may grow, never shrink.
PROTECTED = (
    "agent_dev/adapters/api_runner.py",
    "agent_dev/adapters/bounded_process.py",
    "agent_dev/adapters/check_server.py",
    "agent_dev/adapters/gate_sandbox.py",
    "agent_dev/adapters/own_commits.py",
    "agent_dev/adapters/cli_runner.py",
    "agent_dev/adapters/role_execution.py",
    "agent_dev/adapters/scan_staging.py",
    "agent_dev/adapters/security_scan.py",
    "agent_dev/adapters/verification.py",
    "agent_dev/runners/codex_skills.py",
    "agent_dev/core/cli_home.py",
    "agent_dev/domain/content.py",
    "agent_dev/domain/exec_policy.py",
    "agent_dev/domain/scan_compare.py",
    "agent_dev/domain/scan_report.py",
    "agent_dev/ui/local_web.py",
    "agent_dev/ui/session.py",
    "agent_dev/ui/terminal_reopen.py",
)
# Points kept below the measured value when a floor is set or raised.
MARGIN_TOTAL = 1
MARGIN_FILE = 2


class FloorError(Exception):
    """The measurement or the floors file cannot be used."""


def ratio(covered_lines, statements, covered_branches, branches) -> float | None:
    """Line plus branch coverage in percent, from counts; None when there is nothing to cover."""
    counts = (covered_lines, statements, covered_branches, branches)
    if any(isinstance(n, bool) or not isinstance(n, int) or n < 0 for n in counts):
        raise FloorError("커버리지 집계 값이 올바르지 않습니다.")
    total = statements + branches
    if covered_lines > statements or covered_branches > branches:
        raise FloorError("커버리지 집계 값이 올바르지 않습니다.")
    return None if total == 0 else 100.0 * (covered_lines + covered_branches) / total


def relative_name(filename: str, root: str, pathmod=os.path) -> str | None:
    """``filename`` as a POSIX path relative to ``root``; None when it is outside ``root``.

    Both sides are resolved the same way (symlinks such as macOS /var -> /private/var, and
    case on Windows), so a measured path and the repository root compare equal.
    """
    resolve = pathmod.realpath if pathmod is os.path else pathmod.normpath
    base = pathmod.normcase(resolve(root))
    absolute = filename if pathmod.isabs(filename) else pathmod.join(root, filename)
    target = pathmod.normcase(resolve(absolute))
    try:
        relative = pathmod.relpath(target, base)
    except ValueError:  # Windows: another drive.
        return None
    if relative == pathmod.pardir or relative.startswith(pathmod.pardir + pathmod.sep):
        return None
    parts = relative.split(pathmod.sep)
    if pathmod is ntpath:
        parts = [p for chunk in parts for p in chunk.split("/")]
    return posixpath.join(*parts)


def measure(data_file: Path, root: Path = ROOT) -> dict:
    """{"total": percent, "files": {relative path: percent}} from a coverage data file."""
    try:
        import coverage
    except ImportError:
        raise FloorError("coverage가 설치되지 않았습니다. `pip install -e '.[dev,ci]'`로 설치하세요.") from None
    if not data_file.is_file():
        raise FloorError(f"커버리지 데이터가 없습니다: {data_file}. 먼저 `python -m pytest -q -n auto --cov --cov-report=`(또는 `python -m coverage run -m pytest -q`)를 실행하세요.")
    config = root / "pyproject.toml"
    cov = coverage.Coverage(data_file=str(data_file), config_file=str(config) if config.is_file() else False)
    try:
        cov.load()
        data = cov.get_data()
        if not data.measured_files():
            raise FloorError("커버리지 데이터가 비어 있습니다.")
        if not data.has_arcs():
            raise FloorError("분기 커버리지가 없습니다. `branch = true` 설정으로 다시 측정하세요.")
        with tempfile.TemporaryDirectory(prefix="devroster-coverage-") as folder:
            out = Path(folder) / "coverage.json"
            cov.json_report(outfile=str(out), ignore_errors=False)
            report = json.loads(out.read_text(encoding="utf-8"))
    except FloorError:
        raise
    except Exception as exc:  # noqa: BLE001 - coverage raises its own types for corrupt data
        raise FloorError(f"커버리지 데이터를 읽지 못했습니다: {type(exc).__name__}: {exc}") from None
    totals = report.get("totals", {})
    total = ratio(
        totals.get("covered_lines"), totals.get("num_statements"),
        totals.get("covered_branches", 0), totals.get("num_branches", 0),
    )
    if total is None:
        raise FloorError("측정된 코드가 없습니다.")
    files = {}
    for filename, item in report.get("files", {}).items():
        # coverage names a file relative to the current directory when it lies below it.
        name = relative_name(os.path.abspath(filename), str(root))
        summary = item.get("summary", {})
        value = ratio(
            summary.get("covered_lines"), summary.get("num_statements"),
            summary.get("covered_branches", 0), summary.get("num_branches", 0),
        )
        if name is not None and value is not None:
            files[name] = value
    return {"total": total, "files": files}


def lowest(measurements: list[dict]) -> dict:
    """The lower value of every number across runs; a file missing from any run is missing."""
    if not measurements:
        raise FloorError("측정 데이터가 하나도 없습니다.")
    names = set.intersection(*(set(m["files"]) for m in measurements))
    return {
        "total": min(m["total"] for m in measurements),
        "files": {name: min(m["files"][name] for m in measurements) for name in names},
    }


def validate(floors) -> dict:
    """The floors file content, checked: whole percentages 0..100 and every protected file."""
    if not isinstance(floors, dict) or set(floors) != {"total", "files"}:
        raise FloorError("하한 파일은 total과 files 두 항목만 가집니다.")
    files = floors["files"]
    if not isinstance(files, dict):
        raise FloorError("하한 파일의 files는 객체여야 합니다.")
    values = [("total", floors["total"]), *files.items()]
    for name, value in values:
        if isinstance(value, bool) or not isinstance(value, int) or not 0 <= value <= 100:
            raise FloorError(f"하한은 0~100 정수여야 합니다: {name}={value!r}")
    missing = sorted(set(PROTECTED) - set(files))
    if missing:
        raise FloorError(f"보호 대상 파일의 하한이 빠졌습니다: {', '.join(missing)}")
    return floors


def check(measured: dict, floors: dict) -> list[str]:
    """Korean failure lines; empty when every floor holds."""
    failures = []
    if measured["total"] < floors["total"]:
        failures.append(f"전체 커버리지 {measured['total']:.2f}%가 하한 {floors['total']}%보다 낮습니다.")
    for name, floor in sorted(floors["files"].items()):
        value = measured["files"].get(name)
        if value is None:
            failures.append(f"{name}: 측정 결과에 없습니다(삭제·이동이면 하한 파일도 고치세요).")
        elif value < floor:
            failures.append(f"{name}: {value:.2f}%가 하한 {floor}%보다 낮습니다.")
    return failures


def raised(measured: dict, floors: dict) -> dict:
    """Floors the measurement allows to raise (rounded down, less the margin): {name: new floor}."""
    result = {}
    total = math.floor(measured["total"]) - MARGIN_TOTAL
    if total > floors["total"]:
        result["total"] = total
    for name, floor in floors["files"].items():
        value = measured["files"].get(name)
        if value is not None and math.floor(value) - MARGIN_FILE > floor:
            result[name] = math.floor(value) - MARGIN_FILE
    return result


def updated(measured: dict, floors: dict) -> dict:
    """``floors`` with every allowed floor raised; nothing is lowered or removed."""
    higher = raised(measured, floors)
    return {
        "total": higher.get("total", floors["total"]),
        "files": {name: higher.get(name, floor) for name, floor in sorted(floors["files"].items())},
    }


def read_floors(path: Path | None = None) -> dict:
    path = path or FLOORS
    try:
        return validate(json.loads(path.read_text(encoding="utf-8")))
    except FileNotFoundError:
        raise FloorError(f"하한 파일이 없습니다: {path}") from None
    except ValueError as exc:
        raise FloorError(f"하한 파일 JSON을 읽지 못했습니다: {exc}") from None
    except OSError as exc:
        raise FloorError(f"하한 파일을 읽지 못했습니다: {path} ({exc.strerror or exc})") from None


def write_floors(floors: dict, path: Path | None = None) -> None:
    path = path or FLOORS
    validate(floors)
    temporary = path.with_name(path.name + ".tmp")
    try:
        temporary.write_text(json.dumps(floors, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        os.replace(temporary, path)
    except OSError as exc:
        temporary.unlink(missing_ok=True)
        raise FloorError(f"하한 파일을 쓰지 못했습니다: {path} ({exc.strerror or exc})") from None


def _utf8_stdio() -> None:
    """Korean output on Windows pipes (cp1252 and the like), as the app's own commands."""
    if str(ROOT) not in sys.path:
        sys.path.insert(0, str(ROOT))
    from agent_dev.core.stdio import use_utf8_stdio

    use_utf8_stdio()


def main(argv=None) -> int:
    _utf8_stdio()
    parser = argparse.ArgumentParser(description="커버리지 하한 검사")
    parser.add_argument(
        "--data-file", action="append",
        help="coverage 데이터 파일(현재 폴더 기준, 기본 .coverage). 여러 번 주면 낮은 값을 씀",
    )
    parser.add_argument("--update", action="store_true", help="측정값까지 하한을 올린다(내리지 않음)")
    args = parser.parse_args(argv)
    try:
        floors = read_floors()
        measured = lowest([measure(Path(name).resolve()) for name in args.data_file or [".coverage"]])
    except FloorError as exc:
        print(f"커버리지 하한 검사를 할 수 없습니다: {exc}", file=sys.stderr)
        return 2
    print(f"전체 {measured['total']:.2f}% (하한 {floors['total']}%)")
    for name, floor in sorted(floors["files"].items()):
        value = measured["files"].get(name)
        shown = "측정 없음" if value is None else f"{value:.2f}%"
        print(f"  {name}: {shown} (하한 {floor}%)")
    failures = check(measured, floors)
    if failures:
        print("커버리지 하한 미달:", file=sys.stderr)
        for line in failures:
            print("  - " + line, file=sys.stderr)
        return 1
    higher = raised(measured, floors)
    if args.update and higher:
        try:
            write_floors(updated(measured, floors))
        except FloorError as exc:
            print(f"커버리지 하한을 저장하지 못했습니다: {exc}", file=sys.stderr)
            return 2
        print("하한을 올렸습니다: " + ", ".join(f"{k}={v}" for k, v in sorted(higher.items())))
    elif higher:
        print(
            "올릴 수 있는 하한(Python 3.11·3.14 기준 측정을 함께 `--data-file`로 주고 `--update`로 반영): "
            + ", ".join(f"{k}={v}" for k, v in sorted(higher.items()))
        )
    return 0


if __name__ == "__main__":
    sys.exit(main())
