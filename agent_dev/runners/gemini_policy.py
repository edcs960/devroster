"""The admin policy and ignore file a Gemini CLI run gets (T-30 part 2).

Gemini matches a rule's ``argsPattern`` (RE2, unanchored, compiled size at most 2,000) against the
tool arguments as stable JSON with sorted keys, each top-level pair wrapped in NUL bytes:
``{\\0"file_path":"/w/src/a.py"\\0,...}``. Path values are JSON strings, so a Windows backslash
appears doubled. Priorities are 0..999 inside the admin tier; the highest matching rule decides.

Rules (verified against Gemini CLI 0.71.1, see scripts/verify_gemini_policy.py):
  100  deny every tool
  500  allow listing (list_directory, glob); allow read_file and the edit tools only for an
       absolute path under a work root (the work folder and each --include-directories folder)
  900  deny: a relative or non-canonical path for read_file/edits, a secret file name, a secret
       folder below a work root, listing arguments that switch the ignore files off

Absolute paths skip the CLI's relative-path correction and "@" stripping (edit.js, write-file.js,
read-file.js), and the remaining conversions (percent decoding, ".", "..", doubled separators,
Windows long prefixes, trailing dots or spaces, 8.3 names, NUL, quotes) are refused, so the string
a rule sees is the path the tool uses, symbolic links aside. grep_search and read_many_files are
not allowed: 0.71.1 builds its shared file discovery without the custom ignore file, so the
ignore file written here only helps where Gemini applies it; the policy is the boundary.
"""

from __future__ import annotations

import json
import os
import re
import sys
from pathlib import Path

from agent_dev.core.cli_home import GEMINI_CONTEXT_PREFIX
from agent_dev.domain.sensitive_paths import (
    SECRET_DIRS,
    SECRET_NAMES,
    SECRET_PREFIXES,
    SECRET_SUFFIXES,
)

# Tools that return file contents only by path. grep_search and read_many_files are left out:
# Gemini CLI 0.71.1 builds its shared file discovery without the custom ignore file and falls
# back to a grep that ignores it, so they could return a secret file's lines (T-30 review).
READ_TOOLS = ["read_file", "list_directory", "glob"]
EDIT_TOOLS = ["write_file", "replace"]
PATH_TOOLS = ["read_file", *EDIT_TOOLS]  # absolute path under a work root, checked by rules
DENY_ALL, ALLOW, DENY = 100, 500, 900
# A deny rule over its compiled size limit is skipped by Gemini (fail-open): refuse to run
# for a work folder whose path is longer than this (checked with scripts/verify_gemini_policy).
MAX_ROOT_LENGTH = 400
# The same guard on the generated patterns (a Windows root widens every separator): the longest
# pattern a run may write. scripts/verify_gemini_policy.py loads worst cases at this length.
MAX_PATTERN_LENGTH = 1500

_SEP = r"(?:/|\\\\)"  # "/" or a JSON-escaped backslash
# Any part of the file_path JSON string so far. Paths holding a quote are refused, so [^"]*
# always stays inside the value. No quantified group anywhere: Gemini refuses a pattern where
# ")" is followed by * + ? or { as a possible ReDoS and skips the rule (fail-open).
_VALUE = r'\x00"file_path":"[^"]*'
_START_OR_SEP = r"(?:|[^\"]*" + _SEP + ")"  # empty alternative instead of "?"
_ABSOLUTE_AGAIN = "작업 폴더 안 파일의 절대 경로로 다시 시도하세요."
_CANONICAL_AGAIN = "정규화된 절대 경로로 다시 시도하세요."
_SECRET = "비밀 파일·폴더는 읽거나 고칠 수 없습니다."


class RootTooLong(ValueError):
    pass


def _json_text(text: str) -> str:
    """As Gemini's stable JSON writes it: non-ASCII kept, quotes and backslashes escaped."""
    return json.dumps(str(text), ensure_ascii=False)[1:-1]


def _literal(text: str) -> str:
    """``text`` matched literally by RE2 (re.escape output is RE2-compatible for these chars)."""
    return re.escape(text)


def _case_insensitive_fs(nt: bool) -> bool:
    return nt or sys.platform == "darwin"


def _root_pattern(root: str, nt: bool) -> str:
    """The root as JSON text, each separator either form on Windows ("C:/a" and "C:\\a")."""
    if len(root) > MAX_ROOT_LENGTH:
        raise RootTooLong(root)
    if not nt:
        return _literal(_json_text(root))
    return _SEP.join(_literal(_json_text(part)) for part in re.split(r"[\\/]", root))


def work_roots(workspace, add_dirs=()) -> list[str]:
    """Each work folder as given and as resolved (/var -> /private/var), and on macOS in both
    Unicode forms (a Korean folder name may come back decomposed), without duplicates."""
    import unicodedata

    roots: list[str] = []
    workspaces = workspace if isinstance(workspace, (list, tuple)) else [workspace]
    for item in [*workspaces, *add_dirs]:
        for variant in (os.path.abspath(item), os.path.realpath(item)):
            text = variant.rstrip("/\\") or variant
            forms = [text]
            if sys.platform == "darwin" and not text.isascii():
                forms += [unicodedata.normalize("NFC", text), unicodedata.normalize("NFD", text)]
            for form in forms:
                if form not in roots:
                    roots.append(form)
    return roots


def _rule(tools, decision: str, priority: int, pattern: str | None = None, message: str | None = None) -> str:
    lines = ["[[rule]]", "toolName = " + json.dumps(tools if isinstance(tools, str) else list(tools))]
    if pattern is not None:
        lines.append("argsPattern = " + json.dumps(pattern, ensure_ascii=False))
    lines += [f'decision = "{decision}"', f"priority = {priority}"]
    if message:
        lines.append("denyMessage = " + json.dumps(message, ensure_ascii=False))
    return "\n".join(lines) + "\n"


def policy_rules(tools, roots, *, nt: bool | None = None, read_roots=()) -> list[dict]:
    """The rules as data (toolName, decision, priority, argsPattern, denyMessage). Raises
    RootTooLong for a work folder path that could push a deny rule over Gemini's size limit.

    ``read_roots`` (approved skill and design folders) allow reading by path only, never edits."""
    nt = os.name == "nt" if nt is None else nt
    flags = "(?i)" if _case_insensitive_fs(nt) else ""
    by_path = [tool for tool in PATH_TOOLS if tool in tools]
    listing = [tool for tool in tools if tool not in PATH_TOOLS]
    root_patterns = [_root_pattern(root, nt) for root in roots] if by_path else []
    read_patterns = [_root_pattern(root, nt) for root in read_roots] if "read_file" in by_path else []
    rules: list[dict] = [{"toolName": "*", "decision": "deny", "priority": DENY_ALL}]
    if listing:
        rules.append({"toolName": listing, "decision": "allow", "priority": ALLOW})
    for root in root_patterns:
        # 0: reading and editing by path only for an absolute path under a work root.
        rules.append({
            "toolName": by_path, "decision": "allow", "priority": ALLOW,
            "argsPattern": flags + r'\x00"file_path":"' + root + _SEP,
        })
    for root in read_patterns:
        rules.append({
            "toolName": ["read_file"], "decision": "allow", "priority": ALLOW,
            "argsPattern": flags + r'\x00"file_path":"' + root + _SEP,
        })
    if by_path:
        # Windows: only "C:\\" or "C:/" starts an absolute path ("/x" and "C:x" are relative).
        not_absolute = (r'\x00"file_path":"(?:[^A-Za-z]|[A-Za-z][^:]|[A-Za-z]:[^/\\\\])' if nt
                        else r'\x00"file_path":"[^/]')
        rules.append({"toolName": by_path, "decision": "deny", "priority": DENY, "argsPattern": not_absolute,
                      "denyMessage": _ABSOLUTE_AGAIN})
        # 4: forms the tools would still convert before reading or writing.
        canonical = [
            _VALUE + r'\\"',  # a quote inside the path (and a trailing backslash)
            _VALUE + _SEP + r"\.{1,2}(?:/|\\\\|\")",  # "." or ".." part
            _VALUE + _SEP + _SEP,  # doubled separator, long prefixes
            _VALUE + r"%[0-9A-Fa-f]{2}",  # percent encoding
            _VALUE + r"\\u0000",  # NUL, which the tools strip silently
            _VALUE + _SEP + '"',  # trailing separator
        ]
        if nt:
            canonical += [
                r'\x00"file_path":"[A-Za-z]:[^"]*:',  # ":" past the drive (data streams)
                _VALUE + r"[. ](?:/|\\\\|\")",  # trailing dot or space of a part
                _VALUE + _SEP + r'[^"/\\]*~[0-9]',  # 8.3 short name
            ]
        rules += [{"toolName": by_path, "decision": "deny", "priority": DENY, "argsPattern": pattern,
                   "denyMessage": _CANONICAL_AGAIN} for pattern in canonical]
        # 2: a secret file name as the last part (any case).
        last = r'\x00"file_path":"' + _START_OR_SEP + "(?i:"
        groups = [
            "|".join(_literal(name) for name in sorted(SECRET_NAMES)),
            # The app's instruction file name reaches the model through its loaded context; a file
            # of that name written in the work folder would be loaded with its @imports (T-30).
            _literal(GEMINI_CONTEXT_PREFIX.lower()) + r'[^"/\\]*',
            "|".join(_literal(prefix) + r'[^"/\\]*' for prefix in SECRET_PREFIXES),
            r'[^"/\\]*(?:' + "|".join(_literal(suffix) for suffix in SECRET_SUFFIXES) + ")",
        ]
        rules += [{"toolName": by_path, "decision": "deny", "priority": DENY,
                   "argsPattern": last + group + r')"\x00', "denyMessage": _SECRET} for group in groups]
    # 1: arguments that switch the ignore files off.
    if listing:
        rules.append({"toolName": listing, "decision": "deny", "priority": DENY,
                      "argsPattern": r'"respect_(?:git|gemini)_ignore":false', "denyMessage": _SECRET})
    # 3: a secret folder anywhere below a work root (reads and edits; one rule per root).
    for root in root_patterns + read_patterns:
        rules.append({
            "toolName": by_path, "decision": "deny", "priority": DENY, "denyMessage": _SECRET,
            "argsPattern": flags + r'\x00"file_path":"' + root + _SEP + _START_OR_SEP
            + "(?i:" + "|".join(_literal(d) for d in sorted(SECRET_DIRS)) + r')(?:/|\\\\|")',
        })
    if any(len(rule.get("argsPattern", "")) > MAX_PATTERN_LENGTH for rule in rules):
        raise RootTooLong("pattern")
    return rules


def policy_text(tools, roots, *, nt: bool | None = None, read_roots=()) -> str:
    return "\n".join(
        _rule(r["toolName"], r["decision"], r["priority"], r.get("argsPattern"), r.get("denyMessage"))
        for r in policy_rules(tools, roots, nt=nt, read_roots=read_roots)
    )


def ignore_text() -> str:
    """gitignore lines for the shared list (Gemini's custom ignore file, highest precedence)."""
    lines = ["# DevRoster: secret files and folders (agent_dev/domain/sensitive_paths.py)"]
    lines += [name for name in sorted(SECRET_NAMES)]
    lines += [prefix + "*" for prefix in SECRET_PREFIXES]
    lines += ["*" + suffix for suffix in SECRET_SUFFIXES]
    lines += [name + "/" for name in sorted(SECRET_DIRS)]
    return "\n".join(lines) + "\n"


def relative_ignore_path(ignore_file: Path, workspace: Path) -> str | None:
    """The ignore file as Gemini reads it: joined to the project root, so it must be relative.
    None when no relative path exists (another Windows drive)."""
    try:
        return os.path.relpath(ignore_file, workspace)
    except ValueError:
        return None
