"""What DevRoster keeps of a safe-anything 1.1 report (T-63).

The tool's ``snippet`` and ``message`` can carry the scanned text itself (a token another rule
did not mask, HTML from an argument), so only six fields survive: rule, family, severity, CWE,
path and line. Wording on screen comes from the tool's fixed rule table (``--list-rules``), never
from a finding. Anything that does not match the contract is a failed scan, never "no findings".
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field

STATES = ("완료", "부분 검사", "실패", "미실행")
SEVERITIES = ("low", "medium", "high", "critical")
FAMILIES = ("code", "secret", "agent", "mobile", "config", "dependency")
MAX_FINDINGS = 5000
_RULE = re.compile(r"[a-z0-9][a-z0-9.\-]{0,99}")
_CWE = re.compile(r"CWE-[0-9]{1,6}")
_CONTROL = re.compile(r"[\x00-\x1f\x7f]")


@dataclass(frozen=True)
class Report:
    state: str
    findings: tuple = ()
    files: int = 0
    reason: str = ""  # Korean, fixed wording (never tool output)
    excluded: dict = field(default_factory=dict)

    def to_json(self) -> dict:
        return {
            "state": self.state, "findings": [dict(item) for item in self.findings], "files": self.files,
            "reason": self.reason, "excluded": dict(self.excluded),
        }  # fmt: skip


def failed(reason: str) -> Report:
    return Report("실패", reason=reason)


def not_run(reason: str) -> Report:
    return Report("미실행", reason=reason)


def rule_table(stdout: bytes) -> dict:
    """``{rule id: {family, severity, message, fix, cwe}}`` from ``--list-rules --json``; {} if odd."""
    try:
        rows = json.loads(stdout.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        return {}
    table = {}
    if not isinstance(rows, list):
        return {}
    for row in rows:
        if not isinstance(row, dict):
            return {}
        rule = row.get("id")
        if not isinstance(rule, str) or not _RULE.fullmatch(rule) or row.get("family") not in FAMILIES:
            return {}
        if row.get("severity") not in SEVERITIES:
            return {}
        table[rule] = {key: row.get(key) if isinstance(row.get(key), str) else "" for key in ("family", "severity", "message", "fix", "cwe")}
    return table


def _path(value) -> str | None:
    if not isinstance(value, str) or not value or len(value) > 1000 or _CONTROL.search(value):
        return None
    normal = value.replace("\\", "/")
    if normal.startswith("/") or re.match(r"[A-Za-z]:", normal) or ".." in normal.split("/"):
        return None
    return normal


def _finding(item, rules) -> dict | None:
    if not isinstance(item, dict):
        return None
    rule, family, severity = item.get("rule"), item.get("family"), item.get("severity")
    if not isinstance(rule, str) or rule not in rules or family not in FAMILIES or severity not in SEVERITIES:
        return None
    line = item.get("line")
    if not isinstance(line, int) or isinstance(line, bool) or line < 1:
        return None
    path = _path(item.get("path"))
    if path is None:
        return None
    cwe = item.get("cwe")
    cwe = cwe if isinstance(cwe, str) and _CWE.fullmatch(cwe) else ""
    return {"rule": rule, "family": family, "severity": severity, "cwe": cwe, "path": path, "line": line}


def parse(stdout: bytes, rules: dict, *, excluded=None) -> Report:
    """The kept fields of one report; ``excluded`` (counts from staging) makes it partial."""
    if not rules:
        return failed("검사 도구의 규칙 목록을 읽지 못했습니다.")
    try:
        data = json.loads(stdout.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        return failed("검사 결과 형식이 올바르지 않습니다.")
    if not isinstance(data, dict) or not isinstance(data.get("findings"), list):
        return failed("검사 결과 형식이 올바르지 않습니다.")
    files = data.get("files_scanned")
    if not isinstance(files, int) or isinstance(files, bool) or files < 0:
        return failed("검사 결과 형식이 올바르지 않습니다.")
    if len(data["findings"]) > MAX_FINDINGS:
        return failed("검사 결과가 너무 많아 읽지 않았습니다.")
    kept = []
    for item in data["findings"]:
        finding = _finding(item, rules)
        if finding is None:
            return failed("검사 결과 형식이 올바르지 않습니다.")
        kept.append(finding)
    excluded = {key: value for key, value in (excluded or {}).items() if value}
    return Report("부분 검사" if excluded else "완료", tuple(kept), files, "", excluded)
