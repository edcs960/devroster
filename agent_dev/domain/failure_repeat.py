"""The same deterministic check failing again, or a retry that changed nothing (T-45).

A required verification gate, the red check or an after_edit hook fails with an output. That
output is normalized (only noise that differs between runs of the same failure is removed:
times, durations, the work folder, temporary folders, line numbers, addresses, ports) and
hashed. When the same failure comes back ``limit`` times in a row, or the work folder did not
change between two failures, the next retry gets one fixed note asking for another approach;
after that the task stops for a person. Rules only: no model is asked (D-34). Only hashes are
kept, never the output itself. Nothing here raises an approved limit: it only stops earlier.

T-200: the key is computed from the command's own output (masked) before DevRoster adds its
isolation lines and hints, and whether that output was cut comes from the collection itself.
Rows without such a basis (older rows, T-107's fixed English texts) are measured as before.
"""

from __future__ import annotations

import json
import re
from collections.abc import Collection
from pathlib import Path
from typing import Any
from urllib.parse import unquote

from agent_dev.domain.content import digest

KEY_VERSION = "failure-evidence-v1"
LINES = 400  # the last normalized lines (the whole kept tail in practice): progress above stays seen
LINE_WIDTH = 500
REPEAT_NOTE = (
    "같은 실패 반복, 다른 접근 시도: 직전 수정 뒤에도 같은 검증 실패가 다시 나왔거나 작업 폴더가 "
    "바뀌지 않았습니다. 같은 방법을 되풀이하지 말고 실패 원인을 처음부터 다시 확인해 다른 방법으로 고치세요. "
    "그래도 고치지 못하면 Harness Control의 summary에 '막힌 이유:', '시도한 것:', '다른 방법 후보:' 세 줄을 "
    "남기세요. 사람이 멈춘 이유를 판단하는 데만 쓰입니다."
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
    lone = False  # nothing but the cut line (one long line, T-200 D13): its end, never where the cut fell
    if cut and lines:
        rest = lines[1:]
        lines, lone = (rest, False) if any(line.strip() for line in rest) else (lines[:1], True)
    names = sorted({str(r) for r in roots if r} | {str(r).replace("/", "\\") for r in roots if r}, key=len, reverse=True)
    kept = []
    for line in lines:
        for name in names:
            line = line.replace(name, "<worktree>")
        line = _HOME.sub("<home>", _TEMP.sub("<tmp>", line))
        for pattern, value in _VALUE_RULES if _ASSERTION.search(line) else _RULES:
            line = pattern.sub(value, line)
        if line.strip():
            kept.append(line[-LINE_WIDTH:] if lone else line[:LINE_WIDTH])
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


def _kept_key(kept, shown, places, tail, *, measure_bytes):
    """T-200: a row's basis (``{"text", "cut"}``) is the command's own output, masked, before
    DevRoster's lines, and whether its collection was cut. Without one (an older row) or with a
    string (T-107's fixed English) the shown text is measured as before."""
    if isinstance(kept, dict):
        return evidence_key(str(kept.get("text") or ""), places, cut=kept.get("cut") is True)
    return _key(shown if kept is None else kept, places, tail, measure_bytes=measure_bytes)


def shown_tail(text, size, isolation=None) -> str:
    """The last ``size`` characters of a result, keeping the isolation lines DevRoster put
    first (first line, cache line, notes; T-200 D7): a long output never cuts them off. The
    number of lines comes from the row's ``isolation`` record, never from the text itself: each of
    its reason, cache and notes is one line, as sandbox_evidence writes them."""
    text, isolation = str(text or ""), isolation or {}
    state = isolation.get("state")
    if state == "isolated":
        head = 1 + bool(isolation.get("cache")) + len(isolation.get("notes") or ())
    else:
        head = 1 if state == "unavailable" else 0
    if not head or len(text) <= size:
        return text[-size:]
    lines = text.split("\n")
    first, rest = "\n".join(lines[:head])[:600], "\n".join(lines[head:])
    return first + "\n" + rest[-size:]


def gate_items(gates, places, *, basis=None, required_only=True) -> list:
    """(name, exit code, evidence key) of the failing required gates (a missing gate row has no
    ``required`` key: required, like the pass rule); the red check passes every gate.

    ``basis`` (phase_catalog's ``repeat_basis``: row index -> value): a text replaces the evidence
    of a row DevRoster wrote itself by the text it wrote before T-107, before the key's size is
    measured, so the key is the one stored before the upgrade (D18); a ``{"text", "cut"}`` is the
    command's own output (T-200). A row without one is keyed from its evidence as before."""
    basis = basis or {}
    return [
        (g.get("gate"), g.get("exit_code"), _kept_key(basis.get(i), g.get("evidence", ""), places, GATE_TAIL, measure_bytes=True))
        for i, g in enumerate(gates)
        if not required_only or (not g.get("passed") and g.get("required", True))
    ]


def hook_items(failed, places) -> list:
    """``repeat_basis``: ai_hooks.run puts it on a failed after_edit row (T-200 D4)."""
    key = _kept_key(failed.get("repeat_basis"), failed.get("output", ""), places, HOOK_TAIL, measure_bytes=False)
    return [(failed.get("name"), failed.get("exit_code"), key)]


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


def note_retry(latest_reentry: dict[str, Any], generation: int, nodes: Collection[str]) -> bool:
    """The "another approach" retry (T-45) of this generation starts at one of ``nodes``: that
    node gets the note and, in a session, a fresh conversation (T-169)."""
    return bool(
        latest_reentry.get("repeat_note")
        and latest_reentry.get("generation") == generation
        and (latest_reentry.get("phases") or [""])[0] in nodes
    )


def same_failure(previous_key: str, key: str) -> bool:
    """Two checks failed the same way: equal keys that are comparable (a timeout never is)."""
    return bool(previous_key) and previous_key == key and not key.startswith(UNCOMPARABLE)


# Shown text only (T-170): also inside file URIs (file:///Users/x, file:///C:/Users/x,
# file://localhost/home/x, vscode://file/Users/x), which the check-output rule above leaves alone on purpose.
# A user folder name in a shown text: any first character, then a closing bracket only inside it.
_NAME = r"[^/\\\s'\"()<>,;](?:[^/\\\s'\"()<>,;\]]|\]+(?=[^/\\\s'\"()<>,;\]]))*"
_SHOWN_HOME = re.compile(
    # Not after an ASCII word or file name: a path glued to a Korean or accented word is still a home
    # (경로는/Users/x), and so is one right after a JSON or repr escape (err\n/home/x). A localhost or
    # vscode link may be upper-case or numeric (T-177).
    r"(?:(?<=(?i:file://localhost))|(?<=file://127\.0\.0\.1)|(?<=(?i:://file))|(?<=\\[ntr])|(?<![A-Za-z0-9_.-]))(?:"
    # Separators may be doubled or escaped as written in JSON or a repr: C:\\Users\\x, \/Users\/x,
    # \/home\/x (a Linux home takes / only: C:\home\x is a folder). A run of separators starts only at
    # its first one: tried once (linear), and src//home/x is not a home. A name may start with any
    # character; a closing bracket ends it unless the name goes on after it ([/home/x], /home/x]y).
    rf"(?<![\\/])(?i:[\\/]+Users[\\/]+){_NAME}|(?<![\\/])(?:\\?/)+home(?:\\?/)+{_NAME}"
    # A Windows share (\\server\Users\x, \\server\share\Users\x, \\wsl$\Ubuntu\home\x, JSON-escaped; not
    # after a drive: C:\\proj\\home\\x is a folder written in JSON)
    # or profile folder may hold spaces: up to the next separator.
    r"|(?<![\\/])(?<!(?<![A-Za-z0-9_])[A-Za-z]:)\\{2,}[^\\/\s'\"<>]+[\\/]+(?:[^\\/\s'\"<>]+[\\/]+)?(?i:Users|home)[\\/]+[^\\/\r\n'\"<>]+"
    r"|(?i:[A-Za-z]:[\\/]+Users[\\/]+)[^\\/\r\n'\"<>]+)"
)


# An escaped home is a whole word (a link): once decoded, its user folder runs to the next separator.
# Anchored at a word start: a long word without an escape costs one pass, not one per position.
ESCAPED_WORD = re.compile(r"(?<![^\s'\"<>])[^\s'\"<>]*%[0-9A-Fa-f]{2}[^\s'\"<>]*")
_ESCAPED_HOME = re.compile(
    r"(?:(?<=(?i:file://localhost))|(?<=file://127\.0\.0\.1)|(?<=(?i:://file))|(?<![A-Za-z0-9_.-]))"
    r"(?i:[a-z]:)?[/\\](?i:users|home)[/\\][^/\\]+"
)


def unescape(text: str) -> str:
    """Percent escapes decoded (``file:///%55sers/x``), a few rounds for an escape written twice
    (``escaped_deeper`` tells whether more were left)."""
    shown = str(text)
    for _ in range(3):
        if "%" not in shown or unquote(shown) == shown:
            break
        shown = unquote(shown)
    return shown


def escaped_deeper(decoded: str) -> bool:
    """Whether ``unescape``'s result still decodes: an escape deeper than it decodes."""
    return "%" in decoded and unquote(decoded) != decoded


def mask_home(text: str) -> str:
    """A user's home folder in a shown text becomes ``<home>`` (T-170). A word with percent escapes
    is decoded only when it hides a home folder; other text keeps its escapes as written."""

    def word(match: re.Match[str]) -> str:
        raw = match.group(0)
        decoded = unescape(raw)
        masked = _SHOWN_HOME.sub("<home>", _ESCAPED_HOME.sub("<home>", decoded))
        return masked if masked != decoded else raw

    return _SHOWN_HOME.sub("<home>", ESCAPED_WORD.sub(word, str(text)))


def blocked_fields(fingerprint: str, check_node: str, target: str, cause: str, guard=None) -> dict:
    """What ties a stop to its finding (T-170): kept on ExecutionBlocked with the generation."""
    event = (guard or {}).get("event") or {}
    # The repeat state goes with it (hashes, names, counts): a person's note keeps it (T-176).
    kept = {"repeat_state": guard["state"]} if guard and guard.get("state") else {}
    return {"fingerprint": fingerprint, "check_node": check_node, "target": target, "cause": cause,
            "gates": [str(g) for g in event.get("gates", [])], "streak": int(event.get("streak", 0)), **kept}  # fmt: skip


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
