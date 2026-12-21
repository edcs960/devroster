"""safe-anything offline checks shown before something is trusted or approved (T-63).

Warnings only: a result never enters an approval digest and never blocks (D10). The scanner is
found by DevRoster alone (absolute PATH entries and ~/.cargo/bin, never inside a project), must be
1.1.x, reads only a staged copy (scan_staging), runs offline under a read-only, network-closed
isolation (gate_sandbox, D5) with its error output discarded, and only six fields of each finding
are kept (domain.scan_report). Results live in the management folder only (D8): a cloned
configuration folder could otherwise carry a forged "clean" result.
"""

from __future__ import annotations

import dataclasses
import hashlib
import json
import os
import re
import subprocess
import threading
from pathlib import Path

from agent_dev.adapters import launchd_watch, sandbox_ipc
from agent_dev.core.cli_home import run_folder
from agent_dev.domain import scan_report
from agent_dev.domain.scan_report import Report

ARGS = ("--offline", "--json", "--fail-on", "never", "--include-tests")  # a test-like name hides nothing
VERSION = re.compile(r"safe-anything 1\.1\.[0-9]+")
OUTPUT_LIMIT = 16 * 1024 * 1024
TIMEOUT = 120
NOTE = "오프라인 검사 · 의존성 취약점 조회 미실행"
# How DevRoster stages and runs a scan; a stored result from another method is not reused.
METHOD = "4"  # 4: more skill text files as instructions (3: NUL before defusing, tool version kept)
MISSING = "safe-anything 1.1이 설치되어 있지 않아 검사하지 않았습니다."
NOT_PARTIAL = frozenset({"무력화한 검사 회피 표시(주석·NUL)", "검사 제외 설정 파일"})
_lock = threading.Lock()
_known: dict = {}  # (real path, mtime, size) -> (version text, rule table)


def _home() -> Path:
    value = os.environ.get("USERPROFILE") if os.name == "nt" else None
    return Path(value or Path.home())


def _candidates():
    name = "safe-anything.exe" if os.name == "nt" else "safe-anything"
    folders = [entry for entry in os.environ.get("PATH", "").split(os.pathsep) if entry and Path(entry).is_absolute()]
    folders.append(str(_home() / ".cargo" / "bin"))  # a desktop app's PATH may not have it
    for folder in dict.fromkeys(folders):
        yield Path(folder) / name


def _inside(path: Path, roots) -> bool:
    for root in roots:
        if not root:
            continue
        for candidate in {Path(root), Path(root).resolve()}:
            for form in {path, path.resolve()}:
                if form == candidate or candidate in form.parents:
                    return True
    return False


def _minimal_env(home: Path) -> dict:
    env = {"PATH": "/usr/bin:/bin", "HOME": str(home), "LANG": "C.UTF-8", "NO_COLOR": "1"}
    if os.name == "nt":
        env.update(USERPROFILE=str(home), SYSTEMROOT=os.environ.get("SYSTEMROOT", r"C:\Windows"), PATH=os.environ.get("PATH", ""))
    return env


def _quick(argv, home) -> bytes | None:
    from agent_dev.adapters.bounded_process import run_bounded

    try:
        result = run_bounded(argv, cwd=home, env=_minimal_env(home), timeout=30, limit=4 * 1024 * 1024,
                             stderr=subprocess.DEVNULL)  # fmt: skip
    except (OSError, subprocess.SubprocessError):
        return None
    return None if result.returncode or result.truncated or result.overflow else result.output


def scanner(home: Path, forbidden=()) -> tuple[str, dict, str] | None:
    """(absolute path, rule table, version text) of a supported safe-anything outside ``forbidden``."""
    for path in _candidates():
        try:
            info = path.stat()
        except OSError:
            continue
        if not path.is_file() or not os.access(path, os.X_OK) or _inside(path, forbidden):
            continue
        key = (str(path.resolve()), info.st_mtime_ns, info.st_size)
        with _lock:
            known = _known.get(key)
        if known is None:
            version = _quick([str(path), "--version"], home) or b""
            if not VERSION.fullmatch(version.decode("utf-8", "replace").strip()):
                return None  # the first one found is the one used: an unsupported version is not skipped
            rules = scan_report.rule_table(_quick([str(path), "--list-rules", "--json"], home) or b"")
            if not rules:
                return None
            known = (version.decode().strip(), rules)
            with _lock:
                _known[key] = known
        return str(path), known[1], known[0]
    return None


def current_tool(forbidden=()) -> str | None:
    """The version text of the scanner a scan would use now, or None (none, or not usable)."""
    # An empty home in DevRoster's CLI folder, not the temporary one a role may write (T-159).
    if sandbox_ipc.required_now():  # T-182 D31: its --version is not run either
        return None
    with run_folder("scan-home") as home:
        found = scanner(home, forbidden)
    return found[2] if found else None


def _spec(locations, staged_folder):
    """Read-only isolation; the staged folder (``cli/scan/<16 hex>``, inside the protected CLI
    folder) read again, never written (T-159)."""
    from agent_dev.adapters import gate_sandbox

    spec = gate_sandbox.spec_for({"verification": {"sandbox": "prefer"}}, bindings={}, locations=locations,
                                 kind="scan", network=False, readable=(str(staged_folder),))  # fmt: skip
    # Other refusals are about a task's folders, none of which a scan opens; one about the staged
    # folder stays (read without it, the copy would be unreadable and the scan silently empty).
    refused = "" if spec.readable else spec.refused
    return dataclasses.replace(spec, read_only=True, writable=(), protected_write=(), pinned=(), refused=refused,
                               cpu_seconds=None)  # fmt: skip


def run(staged, home: Path, *, locations=None, forbidden=()) -> dict:
    """Scan one staged copy; the result as stored and shown (never raises)."""
    from agent_dev.adapters import gate_sandbox
    from agent_dev.adapters.bounded_process import run_bounded

    why = sandbox_ipc.required_now()  # T-182 D31: nothing of the scanner runs, its --version included
    if why:
        return _shown(scan_report.failed(gate_sandbox.REFUSED_GUARD.format(reason=why)), staged, {"state": "off"})
    found = scanner(home, forbidden)
    if found is None:
        return _shown(scan_report.not_run(MISSING), staged, {"state": "off"})
    path, rules, version = found
    env = _minimal_env(home)
    try:
        wrapped = gate_sandbox.wrap([path, str(staged.root), *ARGS], _spec(locations, staged.root.parent), env=env,
                                    cwd=staged.root)  # fmt: skip
        with launchd_watch.watched(wrapped, "scan"):  # nothing held to release; the launchd watch ends (T-197)
            result = run_bounded(wrapped.argv, cwd=staged.root, env=env, timeout=TIMEOUT, limit=OUTPUT_LIMIT,
                                 stderr=subprocess.DEVNULL)  # fmt: skip
    except subprocess.TimeoutExpired:
        return _shown(scan_report.failed("검사가 제한 시간을 넘겨 중단했습니다."), staged, {"state": "off"})
    except gate_sandbox.SandboxUnavailable as exc:
        return _shown(scan_report.failed(f"검사 사본을 격리 안에서 읽게 하지 못해 검사하지 않았습니다({exc})."), staged,
                      {"state": "off"})  # fmt: skip
    except (OSError, subprocess.SubprocessError):
        return _shown(scan_report.failed("검사 도구를 실행하지 못했습니다."), staged, {"state": "off"})
    if result.truncated or result.overflow:
        return _shown(scan_report.failed("검사 결과가 너무 커서 읽지 않았습니다."), staged, wrapped.isolation)
    if result.returncode:
        return _shown(scan_report.failed(f"검사 도구가 실패했습니다(종료 코드 {result.returncode})."), staged, wrapped.isolation)
    excluded = dict(staged.excluded)
    if staged.defused:
        excluded["무력화한 검사 회피 표시(주석·NUL)"] = staged.defused
    # Leaving out the tool's own suppressions loses nothing to scan; any other exclusion is partial.
    partial = {k: v for k, v in excluded.items() if k not in NOT_PARTIAL}
    report = scan_report.parse(result.output, rules, excluded=partial)
    if report.state != "실패" and report.files < len(staged.mapping):  # files the tool skipped silently
        partial["검사 도구가 읽지 않은 파일"] = len(staged.mapping) - report.files
        excluded["검사 도구가 읽지 않은 파일"] = partial["검사 도구가 읽지 않은 파일"]
        report = dataclasses.replace(report, state="부분 검사", excluded=partial)
    findings = []
    for finding in report.findings:
        shown = staged.shown(finding["path"])
        if shown is None:  # the tool named a file DevRoster did not stage
            return _shown(scan_report.failed("검사 결과 형식이 올바르지 않습니다."), staged, wrapped.isolation)
        findings.append(dict(finding, path=shown, **_wording(rules, finding["rule"])))
    unique = {json.dumps(item, sort_keys=True): item for item in findings}  # a renamed copy repeats
    report = dataclasses.replace(report, findings=tuple(unique.values()))
    return dict(_shown(report, staged, wrapped.isolation, excluded), tool=version)


def cached_scan(workspace: str, kind: str, target_id: str, target_digest: str, build, *, locations=None,
                forbidden=()) -> dict:  # fmt: skip
    """The stored result for this target, or a new scan of what ``build(staged)`` stages. Never
    raises: a scan is a warning and must not break the screen that shows it. Only complete or
    partial results are stored; a failure is scanned again next time."""
    from agent_dev.adapters import scan_staging
    from agent_dev.domain.errors import DomainError

    try:
        stored = latest(workspace, kind, target_id, target_digest)
    except (OSError, DomainError):
        stored = None
    if stored is not None:
        try:
            if stored.get("tool") != current_tool(forbidden):
                stored = None  # another (or no) scanner version may have other rules: scan again
        except Exception:  # noqa: BLE001 -- unknown version: scan again (failures stay a result)
            stored = None
    if stored is not None and not stored["stale"] and stored.get("state") in ("완료", "부분 검사"):
        return stored
    try:
        with scan_staging.staging() as (staged, home):
            build(staged)
            result = run(staged, home, locations=locations, forbidden=forbidden)
    except Exception as exc:  # noqa: BLE001 -- a warning never breaks the screen that shows it
        return dict(failed_result(f"검사를 준비하지 못했습니다({type(exc).__name__})."), stale=False)
    if result["state"] in ("완료", "부분 검사"):
        try:
            record(workspace, kind, target_id, target_digest, result)
        except (OSError, DomainError):
            pass  # shown now, scanned again next time
    return dict(result, stale=False)


def boundary(root):
    """(locations, forbidden) of a workspace for a scan: its secrets protected, and a scanner
    inside its project or configuration folder never used (an untrusted clone may ship one)."""
    from agent_dev.adapters import workspace_trust

    try:
        locations = workspace_trust.locations_for(root)
    except Exception:  # noqa: BLE001 -- a warning's boundary never breaks the screen; stay strict
        return None, (Path(root),)
    return locations, (locations.source_root, locations.config_root, Path(root))


def add_mcp(staged, rows) -> None:
    """MCP connections as the tool reads them (``.mcp.json``): commands, arguments and environment
    names only, never values. Copy paths are numbered: a name from a database is only shown."""
    from agent_dev.adapters import scan_staging

    for index, row in enumerate(rows):
        name = str(row.get("name") or row.get("id") or index)
        if row.get("transport") == "stdio":
            command = row.get("command")
            argv = [str(part) for part in command] if isinstance(command, list) else [str(command or "")]
            keys = row.get("environment_keys") if isinstance(row.get("environment_keys"), list) else []
            entry = {"command": argv[0] if argv else "", "args": argv[1:],
                     "env": {str(key): "${" + str(key) + "}" for key in keys}}  # fmt: skip
        else:
            entry = {"url": str(row.get("endpoint") or "")}
        data = json.dumps({"mcpServers": {name: entry}}, ensure_ascii=False, indent=2).encode("utf-8")
        scan_staging.add(staged, f"MCP 연결 {name}/.mcp.json", data, copy=f"mcp/{index}/.mcp.json")


def not_run_result(reason: str) -> dict:
    value = scan_report.not_run(reason).to_json()
    value.update(note=NOTE, isolated=False)
    return value


def failed_result(reason: str) -> dict:
    """A failure shown like a scan result (for callers that could not even stage)."""
    value = scan_report.failed(reason).to_json()
    value.update(note=NOTE, isolated=False)
    return value


def _wording(rules, rule) -> dict:
    row = rules.get(rule, {})
    return {"message": row.get("message", ""), "fix": row.get("fix", "")}  # the tool's fixed rule text


def _shown(report: Report, staged, isolation, excluded=None) -> dict:
    value = report.to_json()
    value["excluded"] = {k: v for k, v in (excluded if excluded is not None else staged.excluded).items() if v}
    value["note"] = NOTE
    value["isolated"] = (isolation or {}).get("state") == "isolated"
    return value


# ---- stored results (management folder only) ---------------------------------------------------


def _record_path(workspace_id: str, kind: str, target_id: str) -> Path:
    from agent_dev.core.storage_locations import management_root

    name = hashlib.sha256(f"{kind}\0{target_id}".encode()).hexdigest()
    safe = hashlib.sha256(str(workspace_id).encode()).hexdigest()[:32]
    return management_root() / "security-scans" / safe / kind / f"{name}.json"


def record(workspace_id: str, kind: str, target_id: str, target_digest: str, result: dict) -> None:
    from agent_dev.core.io import atomic_json, private_directory

    path = _record_path(workspace_id, kind, target_id)
    private_directory(path.parent)
    atomic_json(path, {"target_digest": target_digest, "method": METHOD, "result": result})


def latest(workspace_id: str, kind: str, target_id: str, target_digest: str) -> dict | None:
    """The stored result, marked ``stale`` when it was for another version of the target."""
    path = _record_path(workspace_id, kind, target_id)
    try:
        stored = json.loads(path.read_text(encoding="utf-8"))
        result = dict(stored["result"])
    except (OSError, ValueError, KeyError, TypeError):
        return None
    if stored.get("method") != METHOD:
        return None  # staged or run another way: scan again
    result["stale"] = stored.get("target_digest") != target_digest
    return result
