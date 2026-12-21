"""Pyright baseline: type errors in agent_dev may only go down (T-41, audit #9).

pyright checks the whole ``agent_dev`` package (``include`` in pyproject.toml) once per
platform in ``PLATFORMS``: branches for another OS are unreachable to pyright and are never
checked, so the Windows and macOS branches need their own runs. The errors and warnings it
reports are counted per (platform, file, rule) and compared with ``tests/pyright_baseline.json``:

- a new key, or a count above the baseline, fails (the new diagnostics are shown);
- a count below the baseline, or a key that is gone, also fails until ``--update`` lowers the
  baseline, so a fixed error cannot come back unnoticed;
- equal counts pass.

``--update`` only lowers counts and drops keys that reached 0; it never writes when a count
went up. Raising the baseline is a hand edit whose reason goes in the pull request. When pyright
itself is upgraded (the pinned version in ``pyproject.toml`` ``ci``), or files are renamed,
``--show`` prints the measured counts in the baseline's own format (it does not need the old
baseline to be readable): replace the file with it and review the diff in the pull request.
Entries of a removed file count as lowered, so ``--update`` drops them; a renamed file with
errors shows up under its new name as an increase, so a rename needs ``--show``.

Usage:
    python scripts/pyright_baseline.py                 # all platforms, compare
    python scripts/pyright_baseline.py --update        # lower the baseline to the measured counts
    python scripts/pyright_baseline.py --show          # print the measured counts as baseline JSON
    python scripts/pyright_baseline.py --platform Windows

Before pyright runs, the settings that decide what it checks are checked here too (T-41 stage 2),
so the script run on its own cannot pass with errors hidden: ``[tool.pyright]`` may only hold
``pythonVersion = "3.11"``, ``include = ["agent_dev"]`` and ``strict``; no ``pyrightconfig.json``;
no file-level ``# pyright:`` comment, no ``# type: ignore`` on a line of its own, no comment holding
U+FEFF and no ``no_type_check`` anywhere in the package. Line-end ignores are allowed here; their
reviewed list is a test (``KNOWN_TYPE_SUPPRESSIONS``). Stubs elsewhere in the repository (outside
the package and the root folders ``layout_problems`` checks) are left to the tests.

Strict files (T-41 stage 2): every ``.py`` under ``agent_dev/domain`` and ``agent_dev/ports``
(sub-folders included) is either in pyproject ``strict`` or in the baseline's ``not_strict``, never
both, each entry spelled exactly as the file's own name. A new file must go to ``strict``; a file
cannot leave ``strict`` and errors of a strict file cannot be carried by the baseline.
``not_strict`` only shrinks: ``--show`` keeps the old list (narrowed to files that still exist) and
never adds a name; a file is promoted by moving it to ``strict`` by hand.

Exit codes: 0 matches the baseline, 1 differs from it, 2 pyright, the settings or the baseline is
unusable.
Known limits: a new error under a key whose old error was fixed in the same change passes;
code pyright finds unreachable is not checked, including branches for another Python version
(``pythonVersion`` is fixed at 3.11, so a ``sys.version_info >= (3, 12)`` branch is never checked);
strict does not stop an explicit ``Any`` or ``cast``, nor code moved out of domain and ports.
"""

from __future__ import annotations

import argparse
import ast
import io
import json
import ntpath
import os
import posixpath
import re
import subprocess
import sys
import tokenize
import tomllib
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
BASELINE = ROOT / "tests" / "pyright_baseline.json"
PACKAGE = "agent_dev"
PLATFORMS = ("Linux", "Darwin", "Windows")
SEVERITIES = ("error", "warning")
TIMEOUT = 600  # seconds per pyright run; a hung run must not hold CI
NO_RULE = "-"
STRICT_SCOPE = ("agent_dev/domain", "agent_dev/ports")
SETTINGS = {"pythonVersion": "3.11", "include": ["agent_dev"]}
COMMENT = (
    "pyright 오류 기준선(T-41): (플랫폼, 파일, 규칙)별 개수. 줄어들기만 한다. scripts/pyright_baseline.py가 "
    "비교하고, --update로 낮추고, pyright를 올리거나 파일을 옮길 때는 --show 출력으로 바꾼 뒤 PR에서 검토한다. "
    "not_strict는 아직 strict가 아닌 domain·ports 파일로 줄어들기만 한다(새 파일은 pyproject strict에 넣는다)."
)


class BaselineError(Exception):
    """pyright's result, its settings or the baseline file cannot be used."""


# ---- settings and comments that change what pyright reports (T-41 stage 2) ----------------

# pyright trims the comment with JavaScript's trimStart, which also removes U+FEFF; Python's \s
# does not match it, so it is listed here and any comment holding it is refused outright.
_PYRIGHT_COMMENT = re.compile(r"#[\s﻿]*pyright[\s﻿]*:[\s﻿]*([A-Za-z]*)")
_TYPE_IGNORE = re.compile(r"#\s*type\s*:\s*ignore\b")


def type_suppressions(source: str) -> list[tuple[str, int, str, str]]:
    """Type-check suppression comments (T-41) as (kind, line, code before the comment, comment).

    Kinds: ``ignore`` = a ``# type: ignore`` or ``# pyright: ignore`` at the end of a code line;
    ``config`` = any other ``# pyright:`` comment (basic, strict, standard, report...=), which
    changes the checking of the whole file wherever it stands; ``file`` = a ``# type: ignore``
    on a line of its own (before the first statement it turns checking off for the whole file;
    it is refused anywhere, which is stricter than pyright); ``hidden`` = a comment holding
    U+FEFF, an invisible character pyright skips. Only comment tokens are read, so the same
    words inside strings are not counted. The code is read from the token's own physical line
    (``str.splitlines`` also breaks at form feeds and the like and would shift the lines).
    """
    found = []
    for token in tokenize.generate_tokens(io.StringIO(source).readline):
        if token.type != tokenize.COMMENT:
            continue
        row, column = token.start
        physical = token.line.rstrip("\r\n").split("\n")[-1]
        code = physical[:column].strip()
        if "﻿" in token.string:
            found.append(("hidden", row, code, token.string.strip()))
        for match in _PYRIGHT_COMMENT.finditer(token.string):
            kind = "ignore" if match.group(1) == "ignore" and code else "config"
            found.append((kind, row, code, token.string.strip()))
        for _ in _TYPE_IGNORE.finditer(token.string):
            found.append(("ignore" if code else "file", row, code, token.string.strip()))
    return found


def no_type_check_uses(source: str) -> list[int]:
    """Lines naming ``no_type_check`` (``@typing.no_type_check``, an import of it, an alias):
    pyright reports nothing inside such a function, with no comment to count (T-41)."""
    found = []
    for node in ast.walk(ast.parse(source)):
        if (
            (isinstance(node, ast.Name) and node.id == "no_type_check")
            or (isinstance(node, ast.Attribute) and node.attr == "no_type_check")
            or (isinstance(node, ast.alias) and node.name.split(".")[-1] == "no_type_check")
        ):
            found.append(node.lineno)
    return sorted(set(found))


def comment_problems(root: Path = ROOT) -> list[str]:
    """``file:line kind`` for every comment or decorator in the package that hides errors."""
    problems = []
    for path in sorted((root / PACKAGE).rglob("*.py")):
        name = path.relative_to(root).as_posix()
        try:
            source = path.read_text(encoding="utf-8-sig")  # a leading BOM is valid Python; one in a comment is not
            found = [(row, kind) for kind, row, _, _ in type_suppressions(source) if kind != "ignore"]
            found += [(row, "no_type_check") for row in no_type_check_uses(source)]
        except (OSError, UnicodeDecodeError, SyntaxError, tokenize.TokenError, ValueError) as exc:
            raise BaselineError(f"{name}을 읽거나 해석하지 못해 주석을 검사할 수 없습니다: {exc}") from None
        problems += [f"{name}:{row} {kind}" for row, kind in sorted(found)]
    return problems


def strict_entries(root: Path = ROOT) -> list[str]:
    """pyproject ``[tool.pyright]`` checked against ``SETTINGS``; its ``strict`` list (may be empty)."""
    config = root / "pyrightconfig.json"
    if config.exists() or config.is_symlink():
        raise BaselineError("pyrightconfig.json이 있으면 pyright가 pyproject.toml 대신 읽습니다. 지우세요.")
    try:
        data = tomllib.loads((root / "pyproject.toml").read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, tomllib.TOMLDecodeError) as exc:
        raise BaselineError(f"pyproject.toml을 읽지 못했습니다: {exc}") from None
    settings = data.get("tool", {}).get("pyright") if isinstance(data.get("tool"), dict) else None
    if not isinstance(settings, dict):
        raise BaselineError("pyproject.toml에 [tool.pyright]가 없습니다.")
    extra = sorted(set(settings) - {*SETTINGS, "strict"})
    if extra:
        raise BaselineError(f"[tool.pyright]에 허용하지 않는 설정이 있습니다: {', '.join(extra)}")
    for key, value in SETTINGS.items():
        if settings.get(key) != value:
            raise BaselineError(f"[tool.pyright] {key}는 {json.dumps(value)}여야 합니다.")
    strict = settings.get("strict", [])
    if not isinstance(strict, list) or not all(isinstance(item, str) for item in strict):
        raise BaselineError("[tool.pyright] strict는 파일 경로 문자열 목록이어야 합니다.")
    return strict


def check_settings(root: Path = ROOT) -> list[str]:
    """Refuse settings or comments that hide errors (exit 2); the ``strict`` entries otherwise."""
    strict = strict_entries(root)
    problems = comment_problems(root)
    if problems:
        raise BaselineError(
            "오류를 숨기는 주석이 있습니다(파일 단위 # pyright: 설정, 한 줄짜리 # type: ignore, "
            "U+FEFF가 든 주석, no_type_check): " + ", ".join(problems[:10])
        )
    return strict


def strict_scope(root: Path = ROOT) -> list[str]:
    """Every ``.py`` under domain and ports (sub-folders included), by its own name."""
    names = []
    for folder in STRICT_SCOPE:
        base = root / folder
        if base.is_dir():
            names += [p.relative_to(root).as_posix() for p in base.rglob("*.py") if p.is_file()]
    return sorted(names)


def strict_problems(root: Path, strict: list[str], not_strict: list[str], platforms: dict) -> list[str]:
    """The strict ratchet. Entries that are not a file of the scope by its exact name, or a strict
    file carried by the baseline, are unusable (exit 2); the returned list differs (exit 1)."""
    scope = set(strict_scope(root))
    for entry in strict:
        if entry not in scope:
            raise BaselineError(
                f"pyproject strict 항목 {entry!r}이 {', '.join(STRICT_SCOPE)} 안 .py 파일의 실제 이름이 아닙니다"
                "(폴더·glob·./·대소문자 다른 이름은 쓸 수 없음)."
            )
    if len(set(strict)) != len(strict):
        raise BaselineError("pyproject strict에 같은 파일이 두 번 있습니다.")
    carried = sorted({name for files in platforms.values() for name in files} & set(strict))
    if carried:
        raise BaselineError("strict 파일의 오류는 기준선에 둘 수 없습니다: " + ", ".join(carried))
    problems = []
    both = sorted(set(strict) & set(not_strict))
    if both:
        problems.append("strict 파일이 not_strict에도 있습니다. not_strict에서 지우세요: " + ", ".join(both))
    gone = sorted(set(not_strict) - scope)
    if gone:
        problems.append("없어진 파일이 not_strict에 남아 있습니다. 지우세요: " + ", ".join(gone))
    missing = sorted(scope - set(strict) - set(not_strict))
    if missing:
        problems.append(
            "strict에도 not_strict에도 없는 파일이 있습니다. 새 파일은 pyproject strict에 넣으세요"
            "(strict에서 뺀 것이라면 되돌리세요): " + ", ".join(missing)
        )
    return problems


def relative_name(filename: str, root: str, pathmod=os.path) -> str | None:
    """``filename`` as a POSIX path relative to ``root``; None when it is outside ``root``.

    Both sides are resolved the same way (macOS /tmp -> /private/tmp). The name keeps the
    file's own case: ``ntpath.relpath`` already compares case-insensitively, so a baseline key
    is the same on every host.
    """
    resolve = pathmod.realpath if pathmod is os.path else pathmod.normpath
    base = resolve(root)
    absolute = filename if pathmod.isabs(filename) else pathmod.join(root, filename)
    target = resolve(absolute)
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


def source_count(root: Path = ROOT) -> int:
    """Every ``.py`` and ``.pyi`` file under the package, hidden folders included.

    pyright skips folders whose name starts with a dot and also checks ``.pyi`` stubs, so a
    file moved out of its sight or a stub added next to a module changes this count and the
    run is refused instead of passing on fewer files.
    """
    package = root / PACKAGE
    return sum(1 for path in package.rglob("*") if path.suffix in (".py", ".pyi") and path.is_file())


SKIPPED_PARTS = ("node_modules", "__pycache__")


def layout_problems(root: Path = ROOT) -> list[str]:
    """Files that change what pyright reports without a diff it would show.

    A ``typings`` folder, an ``agent_dev-stubs`` package or a ``src`` folder at the root (pyright
    adds ``src`` to the import paths by itself, and its stubs win over the real modules; a link
    named ``src`` counts too) replaces the types of agent_dev modules for their callers; a ``.pyi`` stub in the package does the same; and a
    module under a folder or file name pyright excludes by default (a leading dot,
    ``node_modules``, ``__pycache__``) or under a linked folder (pyright does not walk into
    links) is never checked yet still imported. Any link in the package is refused.
    """
    problems = []
    for name in ("typings", "src"):
        if (root / name).exists() or (root / name).is_symlink():
            problems.append(name)
    problems += sorted(p.name for p in root.iterdir() if p.name.endswith("-stubs"))
    package = root / PACKAGE
    for path in sorted(package.rglob("*")):
        parts = path.relative_to(root).parts
        if path.is_symlink():
            problems.append("/".join(parts))
            continue
        if path.suffix not in (".py", ".pyi"):
            continue
        if path.suffix == ".pyi" or any(part.startswith(".") or part in SKIPPED_PARTS for part in parts):
            problems.append("/".join(parts))
    return problems


def command(python: str, platform: str, root: Path = ROOT) -> list[str]:
    return [
        python, "-m", "pyright", "-p", str(root), "--pythonpath", python,
        "--pythonplatform", platform, "--outputjson",
    ]


def run(python: str, platform: str, root: Path = ROOT, runner=subprocess.run) -> dict:
    """pyright's JSON report for one platform. Exit 0 (clean) and 1 (diagnostics) are results."""
    try:
        result = runner(
            command(python, platform, root), cwd=root, capture_output=True,
            text=True, encoding="utf-8", errors="replace", check=False, timeout=TIMEOUT,
        )
    except subprocess.TimeoutExpired:
        raise BaselineError(f"pyright가 {TIMEOUT}초 안에 끝나지 않았습니다({platform}).") from None
    except OSError as exc:
        raise BaselineError(f"pyright를 실행하지 못했습니다({platform}): {exc.strerror or exc}") from None
    if result.returncode not in (0, 1):
        detail = (result.stderr or result.stdout or "").strip().splitlines()[-1:] or ["출력 없음"]
        raise BaselineError(f"pyright가 종료 코드 {result.returncode}로 끝났습니다({platform}): {detail[0]}")
    try:
        report = json.loads(result.stdout)
    except ValueError:
        raise BaselineError(f"pyright 출력이 JSON이 아닙니다({platform}).") from None
    if not isinstance(report, dict) or not isinstance(report.get("generalDiagnostics"), list):
        raise BaselineError(f"pyright 출력에 진단 목록이 없습니다({platform}).")
    summary = report.get("summary")
    if not isinstance(summary, dict) or not isinstance(report.get("version"), str):
        raise BaselineError(f"pyright 출력에 요약이나 버전이 없습니다({platform}).")
    return report


def counts(report: dict, root: Path = ROOT) -> tuple[dict, dict]:
    """({file: {rule: count}}, {(file, rule): ["file:line: message", ...]}) for errors and warnings."""
    found: dict[str, dict[str, int]] = {}
    shown: dict[tuple[str, str], list[str]] = {}
    for item in report["generalDiagnostics"]:
        if not isinstance(item, dict) or item.get("severity") not in SEVERITIES:
            continue
        filename = item.get("file")
        name = relative_name(filename, str(root)) if isinstance(filename, str) else None
        if name is None:
            raise BaselineError(f"저장소 밖 파일의 진단입니다: {filename}")
        named = item.get("rule")
        rule = named if isinstance(named, str) and named else NO_RULE
        found.setdefault(name, {})
        found[name][rule] = found[name].get(rule, 0) + 1
        where_range = item.get("range")
        start = where_range.get("start") if isinstance(where_range, dict) else None
        line = start.get("line") if isinstance(start, dict) else None
        message = str(item.get("message", "")).strip().splitlines()[:1] or [""]
        where = f"{name}:{line + 1}" if isinstance(line, int) else name
        shown.setdefault((name, rule), []).append(f"{where}: {message[0]}")
    return found, shown


def prepare(python: str, root: Path = ROOT, runner=subprocess.run) -> None:
    """Run pyright once before the parallel runs: on a machine without node its wrapper installs
    one on first use, and three first runs at once would install into the same folder."""
    try:
        result = runner(
            [python, "-m", "pyright", "--version"], cwd=root, capture_output=True,
            text=True, encoding="utf-8", errors="replace", check=False, timeout=TIMEOUT,
            # without --outputjson the wrapper would ask PyPI for a newer version on every run
            env={**os.environ, "PYRIGHT_PYTHON_IGNORE_WARNINGS": "1"},
        )
    except subprocess.TimeoutExpired:
        raise BaselineError(f"pyright 준비가 {TIMEOUT}초 안에 끝나지 않았습니다.") from None
    except OSError as exc:
        raise BaselineError(f"pyright를 실행하지 못했습니다: {exc.strerror or exc}") from None
    if result.returncode != 0:
        raise BaselineError(f"pyright를 준비하지 못했습니다(종료 코드 {result.returncode}). `pip install -e '.[dev,ci]'`로 설치하세요.")


def measure(python: str, platforms, root: Path = ROOT, runner=subprocess.run, *, settings_checked=False):
    """({platform: counts}, {(platform, file, rule): lines}, pyright version), platforms run at once.

    The layout, the settings and the comments are checked first, before pyright runs
    (``settings_checked`` when the caller already ran ``check_settings``)."""
    problems = layout_problems(root)
    if problems:
        raise BaselineError(
            "pyright 결과를 바꾸는 스텁이나 검사에서 빠지는 파일이 있습니다: " + ", ".join(problems[:10])
        )
    if not settings_checked:
        check_settings(root)
    expected = source_count(root)
    prepare(python, root, runner)
    with ThreadPoolExecutor(max_workers=len(platforms)) as pool:
        reports = list(pool.map(lambda p: run(python, p, root, runner), platforms))
    measured, details, versions = {}, {}, set()
    for platform, report in zip(platforms, reports):
        analyzed = report["summary"].get("filesAnalyzed")
        if analyzed != expected:
            raise BaselineError(
                f"pyright가 검사한 파일 수({analyzed})가 {PACKAGE}의 .py·.pyi 파일 수({expected})와 "
                f"다릅니다({platform}). 점으로 시작하는 폴더나 include·exclude 설정을 확인하세요."
            )
        versions.add(report["version"])
        measured[platform], shown = counts(report, root)
        details.update({(platform, *key): lines for key, lines in shown.items()})
    if len(versions) != 1:
        raise BaselineError("플랫폼마다 pyright 버전이 다릅니다.")
    return measured, details, versions.pop()


def compare(measured: dict, baseline: dict) -> tuple[list, list]:
    """(regressions, lowered) as (platform, file, rule, baseline count, measured count)."""
    regressions, lowered = [], []
    for platform in sorted(measured):
        now, before = measured[platform], baseline.get(platform, {})
        for name in sorted(set(now) | set(before)):
            for rule in sorted(set(now.get(name, {})) | set(before.get(name, {}))):
                old, new = before.get(name, {}).get(rule, 0), now.get(name, {}).get(rule, 0)
                if new > old:
                    regressions.append((platform, name, rule, old, new))
                elif new < old:
                    lowered.append((platform, name, rule, old, new))
    return regressions, lowered


def updated(measured: dict, baseline: dict) -> dict:
    """The baseline with every measured platform lowered to the measured counts (0 drops the key)."""
    result = {platform: {name: dict(rules) for name, rules in files.items()} for platform, files in baseline.items()}
    for platform, now in measured.items():
        files = {}
        for name, rules in result.get(platform, {}).items():
            kept = {rule: min(count, now.get(name, {}).get(rule, 0)) for rule, count in rules.items()}
            kept = {rule: count for rule, count in kept.items() if count > 0}
            if kept:
                files[name] = kept
        result[platform] = files
    return result


def validate(data) -> dict:
    """The baseline's shape. Files are not required to exist: a file that was renamed or removed
    keeps its entries until ``--update`` drops them (measured 0), so the change shows as lowered."""
    if not isinstance(data, dict) or set(data) != {"_comment", "pyright", "platforms", "not_strict"}:
        raise BaselineError("기준선 파일의 키는 _comment, pyright, platforms, not_strict 네 개여야 합니다.")
    not_strict = data["not_strict"]
    if (
        not isinstance(not_strict, list) or not all(isinstance(n, str) for n in not_strict)
        or not_strict != sorted(set(not_strict))
        or not all(n.startswith(PACKAGE + "/") and n.endswith(".py") and "\\" not in n
                   and ".." not in n.split("/") for n in not_strict)
    ):
        raise BaselineError("기준선 not_strict는 정렬되고 겹치지 않는 agent_dev 안 .py 경로 목록이어야 합니다.")
    if not isinstance(data["pyright"], str) or not data["pyright"]:
        raise BaselineError("기준선 파일의 pyright 버전이 올바르지 않습니다.")
    platforms = data["platforms"]
    if not isinstance(platforms, dict) or set(platforms) != set(PLATFORMS):
        raise BaselineError(f"기준선 파일의 플랫폼은 정확히 {', '.join(PLATFORMS)}여야 합니다.")
    for platform, files in platforms.items():
        if not isinstance(files, dict):
            raise BaselineError(f"기준선 {platform} 항목이 올바르지 않습니다.")
        for name, rules in files.items():
            if (
                not isinstance(name, str) or not name.startswith(PACKAGE + "/") or "\\" in name
                or ".." in name.split("/") or posixpath.splitext(name)[1] not in (".py", ".pyi")
            ):
                raise BaselineError(f"기준선의 파일 이름이 {PACKAGE} 안의 .py 경로가 아닙니다: {name}")
            if not isinstance(rules, dict) or not rules:
                raise BaselineError(f"기준선 {platform} {name} 항목이 비어 있거나 올바르지 않습니다.")
            for rule, count in rules.items():
                if not isinstance(rule, str) or not rule or isinstance(count, bool) or not isinstance(count, int) or count < 1:
                    raise BaselineError(f"기준선 {platform} {name} {rule} 개수가 1 이상 정수가 아닙니다.")
    return data


def render(data: dict) -> str:
    return json.dumps(data, ensure_ascii=False, indent=2, sort_keys=True) + "\n"


def read_baseline(path: Path | None = None) -> dict:
    path = path or BASELINE
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise BaselineError(f"기준선 파일을 읽지 못했습니다: {path} ({exc})") from None
    return validate(data)


def write_baseline(data: dict, path: Path | None = None) -> None:
    path = path or BASELINE
    validate(data)
    temporary = path.with_name(path.name + ".tmp")
    try:
        temporary.write_text(render(data), encoding="utf-8")
        os.replace(temporary, path)
    except OSError as exc:
        temporary.unlink(missing_ok=True)
        raise BaselineError(f"기준선 파일을 쓰지 못했습니다: {path} ({exc.strerror or exc})") from None


def _utf8_stdio() -> None:
    """Korean output on Windows pipes (cp1252 and the like), as the app's own commands."""
    if str(ROOT) not in sys.path:
        sys.path.insert(0, str(ROOT))
    from agent_dev.core.stdio import use_utf8_stdio

    use_utf8_stdio()


def _label(entry) -> str:
    platform, name, rule, old, new = entry
    return f"{platform} {name} {rule}: 기준선 {old} → 측정 {new}"


def main(argv=None, runner=subprocess.run, root: Path = ROOT, path: Path | None = None) -> int:
    _utf8_stdio()
    parser = argparse.ArgumentParser(description="pyright 기준선 검사")
    parser.add_argument("--update", action="store_true", help="측정값까지 기준선을 낮춘다(올리지 않음)")
    parser.add_argument("--show", action="store_true", help="측정값을 기준선 JSON 형식으로 출력한다")
    parser.add_argument("--platform", action="append", choices=PLATFORMS, help="이 플랫폼만 검사한다")
    args = parser.parse_args(argv)
    if args.platform and (args.update or args.show):
        print("--platform은 --update·--show와 함께 쓸 수 없습니다(세 플랫폼을 모두 재야 함).", file=sys.stderr)
        return 2
    if args.update and args.show:
        print("--update와 --show는 함께 쓸 수 없습니다.", file=sys.stderr)
        return 2
    platforms = tuple(p for p in PLATFORMS if p in (args.platform or PLATFORMS))
    if args.show:  # works without a usable baseline: it is how a broken one is rebuilt
        try:
            measured, _, version = measure(sys.executable, platforms, root, runner)
        except BaselineError as exc:
            print(f"pyright 기준선 검사를 할 수 없습니다: {exc}", file=sys.stderr)
            return 2
        try:  # the old list, narrowed to files that still exist; never a new name
            kept = sorted(set(read_baseline(path)["not_strict"]) & set(strict_scope(root)))
        except BaselineError:
            kept = []  # the next run fails the ratchet and the list is filled by hand
        sys.stdout.write(render({"_comment": COMMENT, "pyright": version, "platforms": measured, "not_strict": kept}))
        return 0
    try:
        baseline = read_baseline(path)
        strict = check_settings(root)
        problems = strict_problems(root, strict, baseline["not_strict"], baseline["platforms"])
        if problems:
            print("strict 파일 목록이 맞지 않습니다:", file=sys.stderr)
            for problem in problems:
                print("  - " + problem, file=sys.stderr)
            return 1
        measured, details, version = measure(sys.executable, platforms, root, runner, settings_checked=True)
    except BaselineError as exc:
        print(f"pyright 기준선 검사를 할 수 없습니다: {exc}", file=sys.stderr)
        return 2
    if version != baseline["pyright"]:
        print(
            f"pyright 기준선 검사를 할 수 없습니다: 기준선은 pyright {baseline['pyright']}로 만들었는데 "
            f"{version}이 실행됐습니다. `--show` 출력으로 기준선을 다시 만들고 PR에서 차이를 검토하세요.",
            file=sys.stderr,
        )
        return 2
    regressions, lowered = compare(measured, baseline["platforms"])
    total = {p: sum(sum(rules.values()) for rules in measured[p].values()) for p in platforms}
    print("pyright " + version + ": " + ", ".join(f"{p} {total[p]}건" for p in platforms))
    if regressions:
        print("pyright 오류가 기준선보다 늘었습니다:", file=sys.stderr)
        for entry in regressions:
            print("  - " + _label(entry), file=sys.stderr)
            for line in details.get(entry[:3], [])[:20]:
                print("      " + line, file=sys.stderr)
        return 1
    if lowered and args.update:
        try:
            write_baseline({**baseline, "platforms": updated(measured, baseline["platforms"])}, path)
        except BaselineError as exc:
            print(f"pyright 기준선을 저장하지 못했습니다: {exc}", file=sys.stderr)
            return 2
        print("기준선을 낮췄습니다: " + "; ".join(_label(entry) for entry in lowered))
        return 0
    if lowered:
        print("pyright 오류가 줄었습니다. `python scripts/pyright_baseline.py --update`로 기준선을 낮추세요:", file=sys.stderr)
        for entry in lowered:
            print("  - " + _label(entry), file=sys.stderr)
        return 1
    print("기준선과 같습니다.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
