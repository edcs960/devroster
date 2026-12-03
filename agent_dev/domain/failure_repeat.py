"""The same deterministic check failing again, or a retry that changed nothing (T-45).

A required verification gate, the red check or an after_edit hook fails with an output. That
output is normalized (only noise that differs between runs of the same failure is removed:
times, durations, the work folder, temporary folders, line numbers, addresses, ports) and
hashed. When the same failure comes back ``limit`` times in a row, or the work folder did not
change between two failures, the next retry gets one fixed note asking for another approach;
after that the task stops for a person. Rules only: no model is asked (D-34). Only hashes are
kept, never the output itself. Nothing here raises an approved limit: it only stops earlier.
"""

from __future__ import annotations

import json
import re
from pathlib import Path

from agent_dev.domain.content import digest

KEY_VERSION = "failure-evidence-v1"
LINES = 400  # the last normalized lines (the whole kept tail in practice): progress above stays seen
LINE_WIDTH = 500
REPEAT_NOTE = (
    "같은 실패 반복, 다른 접근 시도: 직전 수정 뒤에도 같은 검증 실패가 다시 나왔거나 작업 폴더가 "
    "바뀌지 않았습니다. 같은 방법을 되풀이하지 말고 실패 원인을 처음부터 다시 확인해 다른 방법으로 고치세요."
)

_ANSI = re.compile(r"\x1b\[[0-9;?]*[ -/]*[@-~]")
# Absolute paths only: a project folder named home/ or tmp/ (tests/home/test_a.py) is kept.
_START = r"(?<![\w.~\\/-])"
_TEMP = re.compile(
    _START + r"(?:(?:/private)?/var/folders/[^\s'\"()<>,;]*|(?:/private)?/tmp/[^\s'\"()<>,;]*|"
    r"[A-Za-z]:\\Users\\[^\\\s]+\\AppData\\Local\\Temp\\[^\s'\"()<>,;]*)|"
    r"(?<![\w-])pytest-of-[^\s/\\]+[/\\]pytest-\d+[^\s'\"()<>,;]*"
)
_HOME = re.compile(_START + r"(?:/Users/[^/\s'\"()<>,;]+|/home/[^/\s'\"()<>,;]+|[A-Za-z]:\\Users\\[^\\\s'\"()<>,;]+)")
_RULES = (
    (re.compile(r"\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}(?::\d{2}(?:[.,]\d+)?)?(?:Z|[+-]\d{2}:?\d{2})?"), "<time>"),
    (re.compile(r"\b\d{2}:\d{2}:\d{2}(?:[.,]\d+)?\b"), "<time>"),
    (re.compile(r"\b1\d{9}\.\d{1,9}\b"), "<time>"),  # epoch seconds with a fraction (time.time())
    (re.compile(r"\b\d+(?:\.\d+)?\s?(?:ms|µs|us|ns|sec|secs|seconds|s|min)\b"), "<dur>"),
    (re.compile(r"(\.[A-Za-z0-9]{1,8}):\d+(?::\d+)?"), r"\1:<n>"),
    (re.compile(r"\bline \d+"), "line <n>"),
    (re.compile(r"\b(at|object at|address) 0x[0-9a-fA-F]{4,}"), r"\1 <addr>"),
    (re.compile(r"\b[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}\b"), "<uuid>"),
    (re.compile(r"\b(?=[0-9a-f]*[a-f])[0-9a-f]{12,}\b"), "<hex>"),  # needs a letter: numbers stay
    (re.compile(r"\bpid[ =:]\d+"), "pid <n>"),
    (re.compile(r"\b(127\.0\.0\.1|localhost|0\.0\.0\.0):\d+"), r"\1:<port>"),
    (re.compile(r"\b(random(?:ly)?[-_ ]?seed[=: ]+)\d+", re.IGNORECASE), r"\1<n>"),
)
# A line stating what was expected and what came instead keeps its times, durations, line
# numbers and hashes: they may be the very values a fix changes (p95 700ms -> 300ms).
_ASSERTION = re.compile(r"^\s*(?:E\s|>\s)|assert|expected|received|\bgot\b|differ", re.IGNORECASE)
_VALUE_RULES = _RULES[6:8] + _RULES[9:]  # addresses, uuids, pids, ports, seeds only
UNCOMPARABLE = "uncomparable"  # a timeout's fixed text says nothing about which test hung


def normalize(text, roots=(), *, cut=False) -> list[str]:
    """The last ``LINES`` lines of ``text`` with run-to-run noise removed. ``cut``: the text is
    the end of a longer output, so its first line may be partial and is dropped."""
    text = _ANSI.sub("", str(text or "")).replace("\r\n", "\n")
    lines = [line.rsplit("\r", 1)[-1].rstrip() for line in text.split("\n")]
    if cut and len(lines) > 1:
        lines = lines[1:]
    names = sorted({str(r) for r in roots if r} | {str(r).replace("/", "\\") for r in roots if r}, key=len, reverse=True)
    kept = []
    for line in lines:
        for name in names:
            line = line.replace(name, "<worktree>")
        line = _HOME.sub("<home>", _TEMP.sub("<tmp>", line))
        for pattern, value in _VALUE_RULES if _ASSERTION.search(line) else _RULES:
            line = pattern.sub(value, line)
        if line.strip():
            kept.append(line[:LINE_WIDTH])
    return kept[-LINES:]


def evidence_key(text, roots=(), *, cut=False) -> str:
    return digest(normalize(text, roots, cut=cut))


def failure_key(items) -> str:
    """One key for a failure: (check name, exit code, evidence key) per failing check, in name
    order. No task id: the same failure can be compared across tasks (T-69). A timed-out check
    (exit 124: a fixed text, whichever test hung) makes the failure uncomparable: only "nothing
    changed" can still stop it."""
    key = digest([KEY_VERSION, sorted([str(n), code, str(e)] for n, code, e in items)])
    return f"{UNCOMPARABLE}:{key}" if any(code == 124 for _, code, _ in items) else key


def judge(previous, evidence: str, source: str, limit: int, check: str):
    """(verdict, state) for a failure: ``retry``, ``note`` (retry once with REPEAT_NOTE) or
    ``stop``; ``state`` is what to keep for the next failure of the same finding.

    ``previous`` is the kept state (None or anything unreadable: a first failure)."""
    previous = previous if isinstance(previous, dict) and previous.get("v") == 1 else None
    kept = previous or {}
    same = bool(previous) and kept.get("evidence") == evidence and not evidence.startswith(UNCOMPARABLE)
    unchanged = bool(previous) and bool(source) and kept.get("source") == source
    streak = int(kept.get("streak", 0)) + 1 if same else 1
    noted = bool(kept.get("noted"))
    state = {"v": 1, "evidence": evidence, "source": source, "streak": streak, "noted": noted, "check": check}
    if not previous or not (unchanged or streak >= limit):
        return "retry", state
    if not noted:
        return "note", dict(state, noted=True)
    return "stop", state


def stop_reason(previous, source: str) -> str:
    unchanged = isinstance(previous, dict) and bool(source) and previous.get("source") == source
    return "UNCHANGED_RETRY" if unchanged else "REPEATED_FAILURE"


def work_folders(resolved) -> list:
    """The work folders as a check output may print them: as given and resolved."""
    found = []
    for binding in (resolved or {}).get("repositories", {}).values():
        if (binding or {}).get("worktree"):
            found += [str(binding["worktree"]), str(Path(binding["worktree"]).resolve())]
    return found


GATE_TAIL = 12000  # guarded_verification keeps this many bytes of a gate's output
HOOK_TAIL = 4000  # ai_hooks.OUTPUT_TAIL


ISOLATION_LINE = "[격리 실행"  # gate_sandbox.with_evidence puts this line before a gate's output


def _key(text, places, tail, *, measure_bytes):
    text = str(text or "")
    if text.startswith(ISOLATION_LINE):  # judge the gate's own output, not DevRoster's notice
        text = text.split("\n", 1)[1] if "\n" in text else ""
    size = len(text.encode("utf-8", "replace")) if measure_bytes else len(text)
    return evidence_key(text, places, cut=size >= tail - 64)


def gate_items(gates, places, *, required_only=True) -> list:
    """(name, exit code, evidence key) of the failing required gates (a missing gate row has no
    ``required`` key: required, like the pass rule); the red check passes every gate."""
    return [
        (g.get("gate"), g.get("exit_code"), _key(g.get("evidence", ""), places, GATE_TAIL, measure_bytes=True))
        for g in gates
        if not required_only or (not g.get("passed") and g.get("required", True))
    ]


def hook_items(failed, places) -> list:
    return [(failed.get("name"), failed.get("exit_code"), _key(failed.get("output", ""), places, HOOK_TAIL, measure_bytes=False))]


def decide(kept, fingerprint, node_id, items, source, limit) -> dict:
    """The verdict for a failure from the finding's kept state (``kept``: the stored text).

    ``state`` goes to ``store.reenter`` with the retry; ``event`` is the FailureRepeatChecked
    record (hashes and names only)."""
    try:
        previous = json.loads(kept) if kept else None
    except (TypeError, ValueError):
        previous = None
    key = failure_key(items)
    source = source or ""
    verdict, state = judge(previous, key, source, limit, node_id)
    reason = stop_reason(previous, source) if verdict == "stop" else ""
    changed = not (isinstance(previous, dict) and source and previous.get("source") == source)
    event = {"fingerprint": fingerprint, "node_id": node_id, "evidence_key": key, "verdict": verdict,
             "source_changed": changed, "streak": state["streak"], "reason": reason,
             "gates": sorted(str(name) for name, _, _ in items)}  # fmt: skip
    return {"verdict": verdict, "state": json.dumps(state, sort_keys=True), "reason": reason, "event": event}


def reentry(guard) -> dict:
    """Keyword arguments for ``store.reenter`` (none for an AI issue: its state is kept). The
    store records the check with what really happened: reentered or budget_exhausted."""
    if not guard:
        return {}
    return {"evidence": guard["state"], "note": guard["verdict"] == "note", "repeat_event": guard["event"]}


def summary(evidence) -> str:
    """What a person reads for a finding's kept state (never the raw JSON)."""
    try:
        state = json.loads(evidence) if evidence else None
    except (TypeError, ValueError):
        return str(evidence or "")
    if not isinstance(state, dict) or state.get("v") != 1:
        return str(evidence or "")
    text = f"같은 검사 실패 {int(state.get('streak', 1))}회째"
    return text + (" · 다른 접근 메모를 줌" if state.get("noted") else "")
