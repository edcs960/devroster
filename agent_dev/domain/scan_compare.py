"""Which safe-anything findings a task's change brought, kept or removed (T-63 stage 2).

Pure: the caller scans the task's base commit and its work tree, reads the git diff between them
and gives each finding a line key (a keyed hash of its stripped line text, made for one comparison
only and never stored). Findings are matched as a multiset on (rule, path after renames, line key):

- a work finding on an unchanged line pairs with a base finding first; one on an added line pairs
  only with a base finding on a deleted line (the line moved) — copying an old line elsewhere never
  hides a new one;
- a pair is ``기존`` when its line holds all a rule matches: the token rules in ``LINE_RULES``
  (the token itself is on the line, so the same line key is the same token). Any other rule may
  report one line of a multi-line construct (a private key its BEGIN line, an MCP secret its key
  line, a command its closing line) whose other lines the file can put anywhere, so its pair is
  ``기존`` only when the file did not change at all (no added work line, no deleted base line),
  and ``비교 확인 필요`` otherwise;
- a file moved without a rename git saw (an uncommitted ``mv``) pairs new-file with deleted-file
  findings by (rule, line key) as ``비교 확인 필요`` — never ``기존``: a line key alone cannot tell
  the same file from another one that shares a line;
- an unmatched work finding on an added line or in a new file is ``신규``, an unmatched base finding
  on a deleted line or in a deleted file is ``해소``; anything else, and every unmatched finding when
  the comparison cannot be trusted, is ``비교 확인 필요`` — never guessed.
"""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass, field

EXISTING, NEW, RESOLVED, UNSURE = "기존", "신규", "해소", "비교 확인 필요"
CLASSES = (NEW, RESOLVED, UNSURE, EXISTING)
# safe-anything 1.1 rules whose whole match is the token on the reported line. A rule not listed
# (a new one included) is treated as possibly multi-line: safe by default.
LINE_RULES = frozenset({
    "secret.aws-access-key", "secret.aws-secret-key", "secret.github-token", "secret.gitlab-token",
    "secret.slack-token", "secret.slack-webhook", "secret.discord-webhook", "secret.stripe-live-key",
    "secret.shopify-token", "secret.npm-token", "secret.pypi-token", "secret.huggingface-token",
    "secret.anthropic-key", "secret.openai-key", "secret.groq-key", "secret.google-api-key",
    "secret.google-oauth-secret", "secret.mailgun-key", "secret.sendgrid-key", "secret.telegram-bot-token",
    "secret.digitalocean-token", "secret.twilio-api-key",
})  # fmt: skip


@dataclass
class Changes:
    """The diff from the base commit to the work tree of one module."""

    renames: dict = field(default_factory=dict)  # base path -> work path
    added: dict = field(default_factory=dict)  # work path -> set of added line numbers
    deleted: dict = field(default_factory=dict)  # base path -> set of deleted line numbers
    new_files: set = field(default_factory=set)  # work paths
    deleted_files: set = field(default_factory=set)  # base paths

    def touched(self) -> set:
        return {*self.added, *self.deleted, *self.new_files, *self.deleted_files, *self.renames, *self.renames.values()}


def _item(finding, cls, side):
    return {
        "class": cls, "side": side, "rule": finding["rule"], "family": finding.get("family", ""),
        "severity": finding.get("severity", ""), "path": finding["path"], "line": finding["line"],
    }  # fmt: skip


def _touched(work, base, changes) -> bool:
    """Could what a kept pair reports have changed while its line did not?"""
    if work["rule"] in LINE_RULES:
        return False  # the same line key is the same token
    return bool(changes.added.get(work["path"]) or changes.deleted.get(base["path"]))


def compare(base, work, changes: Changes, key, *, trusted=True) -> list[dict]:
    """Classify ``base`` and ``work`` findings; ``key(side, path, line)`` gives a line key."""
    deleted = changes.deleted
    added = changes.added
    waiting = defaultdict(list)
    for finding in base:
        path = changes.renames.get(finding["path"], finding["path"])
        waiting[(finding["rule"], path, key("base", finding["path"], finding["line"]))].append(finding)

    def on_added(finding):
        return finding["line"] in added.get(finding["path"], ())

    result, left = [], []
    for finding in sorted(work, key=on_added):  # unchanged lines first
        candidates = waiting.get((finding["rule"], finding["path"], key("work", finding["path"], finding["line"])), [])
        moved = on_added(finding)
        usable = [i for i, f in enumerate(candidates)
                  if (f["line"] in deleted.get(f["path"], ())) == moved]  # fmt: skip
        if not usable:
            left.append(finding)
            continue
        paired = candidates.pop(usable[-1])
        result.append(_item(finding, UNSURE if _touched(finding, paired, changes) else EXISTING, "work"))
    # A file moved without a rename git saw: new-file findings against deleted-file findings.
    gone = defaultdict(list)
    for findings in waiting.values():
        for finding in findings:
            if finding["path"] in changes.deleted_files:
                gone[(finding["rule"], key("base", finding["path"], finding["line"]))].append(finding)
    rest = []
    for finding in left:
        match = gone.get((finding["rule"], key("work", finding["path"], finding["line"])))
        if finding["path"] in changes.new_files and match:
            moved_from = match.pop()
            waiting[(moved_from["rule"], changes.renames.get(moved_from["path"], moved_from["path"]),
                     key("base", moved_from["path"], moved_from["line"]))].remove(moved_from)  # fmt: skip
            result.append(_item(finding, UNSURE, "work"))
        else:
            rest.append(finding)
    for finding in rest:
        new = finding["path"] in changes.new_files or on_added(finding)
        result.append(_item(finding, NEW if trusted and new else UNSURE, "work"))
    for findings in waiting.values():
        for finding in findings:
            removed = finding["path"] in changes.deleted_files or finding["line"] in deleted.get(finding["path"], ())
            result.append(_item(finding, RESOLVED if trusted and removed else UNSURE, "base"))
    order = {cls: index for index, cls in enumerate(CLASSES)}
    return sorted(result, key=lambda item: (order[item["class"]], item["path"], item["line"], item["rule"]))


def counts(items) -> dict:
    found = dict.fromkeys(CLASSES, 0)
    for item in items:
        found[item["class"]] += 1
    return found


def parse_name_status(raw: bytes) -> Changes:
    """Renames, added and deleted files from ``git diff --name-status -z -M``."""
    changes = Changes()
    fields = raw[: raw.rfind(b"\0") + 1].split(b"\0")
    index = 0
    while index < len(fields) and fields[index]:
        status = fields[index].decode("ascii", "replace")[:1]
        width = 3 if status in {"R", "C"} else 2
        if index + width > len(fields) or not all(fields[index + 1 : index + width]):
            break
        names = [part.decode("utf-8", "replace") for part in fields[index + 1 : index + width]]
        if status == "R":
            changes.renames[names[0]] = names[1]
        elif status == "A" or status == "C":
            changes.new_files.add(names[-1])
        elif status == "D":
            changes.deleted_files.add(names[0])
        index += width
    return changes


def _path(raw: bytes, prefix: bytes) -> str | None:
    text = raw.rstrip(b"\t")  # git ends a name with a space by a tab
    if text == b"/dev/null":
        return None
    if text.startswith(b'"') and text.endswith(b'"'):
        text = text[1:-1].decode("unicode_escape").encode("latin-1")  # git's C quoting, octal bytes
    return text.removeprefix(prefix).decode("utf-8", "replace")


def parse_diff(patch: bytes, files: Changes | None = None) -> Changes:
    """Added and deleted line numbers from ``git diff -M -U0``; files from name-status.

    Header lines (``---``/``+++``) are read only between ``diff --git`` and the first hunk, so
    content lines that look like headers (``-- x``, ``++ y``) are never taken for one."""
    import re

    changes = files if files is not None else Changes()
    hunk = re.compile(rb"^@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@")
    old = new = None
    in_header = False
    for raw in patch.split(b"\n"):
        if raw.startswith(b"diff --git "):
            old = new = None
            in_header = True
        elif in_header and raw.startswith(b"--- "):
            old = _path(raw[4:], b"a/")
        elif in_header and raw.startswith(b"+++ "):
            new = _path(raw[4:], b"b/")
        else:
            match = hunk.match(raw)
            if match:
                in_header = False
                start_old, count_old = int(match.group(1)), int(match.group(2) or 1)
                start_new, count_new = int(match.group(3)), int(match.group(4) or 1)
                if old and count_old:
                    changes.deleted.setdefault(old, set()).update(range(start_old, start_old + count_old))
                if new and count_new:
                    changes.added.setdefault(new, set()).update(range(start_new, start_new + count_new))
    return changes
