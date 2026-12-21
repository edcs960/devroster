"""The stop report (T-170): what each try of a stopped finding did, from rules only.

Built when the task is read, never stored, and never sent to an AI. Only a stop bound to the
transition that blocked the task counts (``ExecutionBlockLinked`` with the task's current
version, application/blocking): a late stop of a run that lost its lease, an old record or a
stop without a finding gives no report. One row per ``FindingDetected`` of that finding, up to
the stop; each row is the try of the reentry target that ran just before it. Check output, gate
evidence and root causes are not copied: names, counts and hash comparisons only.
"""

import json
import re
from typing import Any, cast

from agent_dev.domain.content import redact
from agent_dev.domain.failure_repeat import (
    ESCAPED_WORD,
    escaped_deeper,
    mask_home,
    note_retry,
    same_failure,
    unescape,
)
from agent_dev.domain.resume_note import SNAPSHOT_CHANGED, human_retry, phases, refusal

ROWS = 10  # the latest rows of the stopped finding
FILES = 20  # file names shown per row
REPORT_CHARS = 1000  # the AI's own report of the note retry (summary), shown to the person only
NAME_CHARS = 300
NOTE_CHARS = 2000  # a person's note (T-176), kept on its lines
# The earlier tries handed to the "another approach" retry (T-176, D10): each name, each row and
# the whole list have a cap, so one long file name an AI chose cannot empty the history.
HISTORY_NAME_CHARS, HISTORY_ROW_CHARS, HISTORY_CHARS = 120, 1500, 6000
_HISTORY_KEYS = (
    "generation", "attempt_no", "files_known", "files_scope", "streak", "same_failure", "source_changed",
    "verdict", "outcome", "repeat_note", "human_note",
)  # fmt: skip
_LINE_BREAK = re.compile("[\r\n\v\f\x1c-\x1e\x85\u2028\u2029]+")  # what str.splitlines breaks at
_HISTORY_LISTS = ("applied_files", "files", "failed_checks")  # emptied from the end in this order

Event = dict[str, Any]
Row = dict[str, Any]


def text(value: Any, limit: int = NAME_CHARS, secrets: tuple[str, ...] = ()) -> str:
    """A shown text: the home folder masked, on one line, secrets masked, then cut.

    Secrets are masked on the very text shown, after the home folder is decoded, before lines are
    joined (a secret written on two lines) and again before the cut, so no cut leaves part of one.
    A word whose percent escapes hide a secret is shown decoded and masked, a word escaped deeper
    than ``unescape`` decodes is not shown, and other words keep their escapes."""
    # A value written over lines is masked before any key format can mask only its first part;
    # within one line, redact masks it (and a key format holding it) as before.
    shown = ESCAPED_WORD.sub(lambda m: _hidden(m.group(0), secrets), redact(_folded(mask_home(str(value)), secrets), secrets))
    line = redact(" / ".join(part.strip() for part in shown.splitlines() if part.strip()), secrets)
    return line if len(line) <= limit else line[: limit - 1] + "…"


def note_text(value: Any, limit: int = NOTE_CHARS, secrets: tuple[str, ...] = ()) -> str:
    """``text`` for a note a person wrote: the same masking, but its lines are kept. A registered
    value written across lines (spaces or tabs around the break, or broken where it had a space)
    is masked in every part before key formats are (one could mask only the first part); within
    a line, redact masks it as everywhere."""
    folded = _folded(mask_home(str(value)), secrets)
    shown = str(redact(ESCAPED_WORD.sub(lambda m: _hidden(m.group(0), secrets), redact(folded, secrets)), secrets))
    return shown if len(shown) <= limit else shown[: limit - 1] + "…"


def _folded(value: str, secrets: tuple[str, ...]) -> str:
    """``value`` with each registered value that is found only once line breaks (and the blanks
    around them) are taken out, or made one space, masked where it stands in every line it was
    cut over. A value within one line is left as it is."""
    cuts: set[int] = set()
    for m in _LINE_BREAK.finditer(value):  # the break, then the blanks on each side of it
        begin, end = m.start(), m.end()
        while begin and value[begin - 1] in " \t":
            begin -= 1
        while end < len(value) and value[end] in " \t":
            end += 1
        cuts.update(range(begin, end))
    if not cuts:
        return value
    kept = [i for i in range(len(value)) if i not in cuts]
    spaced: list[int] = []  # each break as one space (-1): a passphrase broken where its space was
    for i in range(len(value)):
        if i not in cuts:
            spaced.append(i)
        elif i - 1 not in cuts:
            spaced.append(-1)
    hidden: set[int] = set()
    values = [s for s in secrets if s.strip("*") and len(s) > 1]
    for positions in (kept, spaced):
        joined = "".join(value[i] if i >= 0 else " " for i in positions)
        # breaks[k]: the breaks among the first k + 1 characters (a gap before one, or a -1)
        breaks: list[int] = []
        count, last = 0, -2
        for i in positions:
            count += i < 0 or (last >= 0 and i - last > 1)
            breaks.append(count)
            last = i
        for secret in values:
            covered, start = 0, joined.find(secret)
            while start >= 0:  # overlapping finds add only what is new: linear in the text
                # Only a find over a break: one inside a line is left to redact, which masks a
                # key format holding a value whole (T-153); masking the value first would not.
                if breaks[start + len(secret) - 1] != breaks[start] or positions[start] < 0:
                    hidden.update(i for i in positions[max(start, covered) : start + len(secret)] if i >= 0)
                    covered = start + len(secret)
                start = joined.find(secret, start + 1)
    parts: list[str] = []
    for i, char in enumerate(value):
        if i not in hidden:
            parts.append(char)
        elif i - 1 not in hidden:  # one mark per masked run in a line
            parts.append("****")
    return "".join(parts)


def _hidden(word: str, secrets: tuple[str, ...]) -> str:
    decoded = unescape(word)
    if escaped_deeper(decoded):
        return "<escaped>"
    masked = str(redact(decoded, secrets))
    return masked if masked != decoded else word


def _list(value: Any) -> list[Any]:
    return cast(list[Any], value) if isinstance(value, list) else []


def _dict(value: Any) -> dict[str, Any]:
    return cast(dict[str, Any], value) if isinstance(value, dict) else {}


def _names(values: Any, secrets: tuple[str, ...]) -> list[str]:
    return [text(v, secrets=secrets) for v in _list(values) if isinstance(v, str)]


def _not_relative(path: str) -> bool:
    parts = path.replace("\\", "/").split("/")
    uri = re.match(r"[A-Za-z][\w+.-]*:", path)  # a URI or a drive letter: not relative
    return path.startswith(("/", "\\", "~")) or bool(uri) or ".." in parts or "\n" in path or "\r" in path


def declared(values: Any, secrets: tuple[str, ...] = ()) -> tuple[list[str], int]:
    """An AI's declared paths: relative ones only; absolute, parent or multi-line ones are counted."""
    shown: list[str] = []
    hidden = 0
    for value in _list(values):
        raw = str(value)
        if any(_not_relative(form) for form in (raw, unescape(raw))):  # escaped too: %2e%2e, %2F
            hidden += 1
        else:
            shown.append(text(raw, secrets=secrets))
    return shown, hidden


def bound_stop(task: dict[str, Any], events: list[Event]) -> Event | None:
    """The stop recorded with the transition that blocked the task now, if it named a finding."""
    if task.get("state") != "blocked":
        return None
    links = [
        e for e in events
        if e["kind"] == "ExecutionBlockLinked" and e["payload"].get("task_version") == task.get("version")
    ]  # fmt: skip
    if not links:
        return None
    wanted = links[-1]["payload"].get("event_id")
    stop = next((e for e in events if e["kind"] == "ExecutionBlocked" and e.get("id") == wanted), None)
    if stop is None or not stop["payload"].get("fingerprint"):
        return None
    return stop if stop["payload"].get("generation") == task.get("generation") else None


def _between(events: list[Event], kind: str, start: int, end: int) -> list[Event]:
    return [e for e in events if e["kind"] == kind and start < e["version"] < end]


def _try_of(
    target: str, generation: int, before: int, started: dict[Any, int], attempts: list[dict[str, Any]]
) -> tuple[dict[str, Any], int]:
    """The try of ``target`` in ``generation`` started last before ``before``, and the earlier ones.

    A try copied into a new generation without running (no PhaseStarted) is not a try, and a try
    of an older generation is not this row's: then the row's try is unknown."""
    runs = sorted(
        ((started[a["id"]], a) for a in attempts
         if a.get("phase_id") == target and a.get("generation") == generation and started.get(a["id"], before) < before),
        key=lambda pair: pair[0],
    )  # fmt: skip
    if not runs:
        return {}, 0
    return runs[-1][1], len(runs) - 1


def _owner(target: str, ids: set[Any], before: int, events: list[Event]) -> Event | None:
    """The session baseline whose members hold ``target``, saved by a try in ``ids``, last before."""
    found = [
        e for e in events
        if e["kind"] == "AttemptBaselineSaved" and e["version"] < before and e["payload"].get("attempt_id") in ids
        and str(e["payload"].get("baseline", "")).endswith("-session") and target in (e["payload"].get("members") or [])
    ]  # fmt: skip
    return found[-1] if found else None


def _files(keys: list[str], checked: dict[Any, Event], structured: bool, secrets: tuple[str, ...]) -> dict[str, Any]:
    """What the row's tries changed, as the role's change check saw it (before hooks run)."""
    seen = [checked[k]["payload"] for k in keys if k in checked and "changed" in checked[k]["payload"]]
    if structured or not seen:  # structured edits are applied after the check: not observed
        return {"files": [], "files_known": False, "count": 0, "count_exact": False}
    names = sorted({n for payload in seen for n in _names(payload.get("changed"), secrets)})
    counts = [int(payload.get("changed_count", 0)) for payload in seen]
    exact = len(seen) == 1  # two cut lists cannot give their union
    return {"files": names[:FILES], "files_known": True, "count": counts[0] if exact else max(*counts, len(names)), "count_exact": exact}


class _Report:
    def __init__(self, events: list[Event], attempts: list[dict[str, Any]], fingerprint: str, target: str,
                 secrets: tuple[str, ...]):  # fmt: skip
        self.events, self.attempts, self.fingerprint, self.target = events, attempts, fingerprint, target
        self.secrets = secrets
        self.started: dict[Any, int] = {e["payload"].get("attempt_id"): e["version"] for e in events if e["kind"] == "PhaseStarted"}
        self.checked: dict[Any, Event] = {e["payload"].get("baseline"): e for e in events if e["kind"] == "AttemptChangesChecked"}
        self.results: dict[Any, dict[str, Any]] = {
            e["payload"].get("attempt_id"): _dict(e["payload"].get("result"))
            for e in events if e["kind"] == "WorkflowRoleResult"
        }  # fmt: skip

    def keys(self, ids: set[Any], before: int) -> list[str]:
        return [
            str(e["payload"].get("baseline")) for e in self.events
            if e["kind"] == "AttemptBaselineSaved" and e["version"] < before and e["payload"].get("attempt_id") in ids
            and not str(e["payload"].get("baseline", "")).endswith("-repair")
        ]  # fmt: skip

    def row(self, detected: Event, after: int, end: int, previous_key: str) -> tuple[Row, str]:
        at: int = detected["version"]
        check = _dict(next((
            e["payload"] for e in self.events
            if e["kind"] == "FailureRepeatChecked" and at < e["version"] < end and e["payload"].get("fingerprint") == self.fingerprint
        ), None))  # fmt: skip
        # The generation the finding was seen in: the store changes it only on a reentry.
        reentries = [e for e in self.events if e["kind"] == "FindingReentry" and e["version"] < at]
        latest = _dict(reentries[-1]["payload"]) if reentries else {}
        generation = int(latest.get("generation", 0) or 0)
        # The note went to this try only if the reentry that made its generation carried it.
        note = latest.get("fingerprint") == self.fingerprint and note_retry(latest, generation, [self.target])
        human = latest.get("fingerprint") == self.fingerprint and human_retry(latest, generation, [self.target])
        others = sorted({
            str(e["payload"].get("fingerprint", ""))[:8] for e in _between(self.events, "FindingReentry", after, at)
            if e["payload"].get("fingerprint") != self.fingerprint
        })  # fmt: skip
        attempt, earlier = _try_of(self.target, generation, at, self.started, self.attempts)
        attempt_id = attempt.get("id")
        same_generation = {a["id"] for a in self.attempts if a.get("generation") == generation and a["id"] in self.started}
        owner = _owner(self.target, same_generation, at, self.events) if attempt else None
        owner_id = owner["payload"].get("attempt_id") if owner else None
        keys = self.keys({i for i in (attempt_id, owner_id) if i}, at)
        result = self.results.get(attempt_id)
        began = self.started.get(attempt_id, at)
        applied = [
            p for e in _between(self.events, "StructuredRoleEditsApplied", began, at)
            if e["payload"].get("node_id") == self.target and e["payload"].get("generation") == generation
            for p in _list(e["payload"].get("paths"))
        ]  # fmt: skip
        found = result or {}
        changes = _dict(found.get("session_changes"))  # what this node said it changed in the session
        shown, hidden = declared(changes.get("changed_paths"), self.secrets)
        key = str(check.get("evidence_key", ""))
        decision = _dict(detected["payload"].get("decision"))
        # Without the role's result (a linear run records none) whether hooks ran is not known.
        scope = "unknown" if result is None else "before_hooks" if found.get("hooks") else "role"
        row: Row = {
            "finding_version": at, "generation": generation, "attempt_id": attempt_id,
            "attempt_no": attempt.get("attempt_no"), "owner_attempt": owner_id,
            "earlier_attempts_in_generation": earlier, "baselines": keys, "baseline_seen": bool(keys),
            **_files(keys, self.checked, bool(applied), self.secrets),
            "applied_files": [text(p, secrets=self.secrets) for p in applied][:FILES], "applied_count": len(applied),
            "files_scope": scope,
            "declared_files": shown[:FILES], "declared_count": len(shown), "declared_hidden": hidden,
            "failed_checks": [text(g, secrets=self.secrets) for g in _list(check.get("gates"))],
            "issue_type": "" if check else text(decision.get("issue_type", ""), secrets=self.secrets),
            "streak": check.get("streak"), "verdict": check.get("verdict", ""), "outcome": check.get("outcome", ""),
            "source_changed": check.get("source_changed"),
            "same_failure": same_failure(previous_key, key) if check and previous_key else None,  # nothing to compare first
            "repeat_note": note, "human_note": human, "other_reentries": others,
            "ai_report": text(_dict(found.get("decision")).get("summary") or found.get("role_summary") or "", REPORT_CHARS, self.secrets) if note else "",
        }  # fmt: skip
        return row, key


def rows(
    events: list[Event], attempts: list[dict[str, Any]], fingerprint: str, target: str, before: int, end: int,
    secrets: tuple[str, ...] = (),
) -> list[Row]:
    """One row per ``FindingDetected`` of ``fingerprint`` before version ``before``; the last
    row's check is looked for up to ``end`` (a stop records it before, a reentry right after)."""
    found = [
        e for e in events
        if e["kind"] == "FindingDetected" and e["payload"].get("fingerprint") == fingerprint and e["version"] < before
    ]  # fmt: skip
    report = _Report(events, attempts, fingerprint, target, secrets)
    result: list[Row] = []
    key, after = "", 0
    for index, detected in enumerate(found):
        row, key = report.row(detected, after, found[index + 1]["version"] if index + 1 < len(found) else end, key)
        result.append(row)
        after = detected["version"]
    return result


def history(found: list[Row], secrets: tuple[str, ...] = ()) -> list[Row]:
    """The rows an AI may see on its retry (T-176): no AI report, no declared files, names cut,
    each row and the whole list capped. The latest row always stays."""
    shown: list[Row] = []
    for row in found:
        item: Row = {key: row.get(key) for key in _HISTORY_KEYS}
        totals = {"files": int(row.get("count") or 0), "applied_files": int(row.get("applied_count") or 0)}
        for name in _HISTORY_LISTS:
            values = _list(row.get(name))
            item[name] = [text(v, HISTORY_NAME_CHARS, secrets) for v in values[:FILES]]
            item[name + "_more"] = max(totals.get(name, 0), len(values)) - len(item[name])
        for name in _HISTORY_LISTS:
            while item[name] and _size(item) > HISTORY_ROW_CHARS:
                item[name].pop()
                item[name + "_more"] += 1
        shown.append(item)
    sizes = [_size(item) for item in shown]
    while len(shown) > 1 and sum(sizes) + 2 * len(sizes) > HISTORY_CHARS:  # as one JSON list (", " and [])
        shown.pop(0)
        sizes.pop(0)
    return shown


def _size(value: Any) -> int:
    return len(json.dumps(value, ensure_ascii=False))


def build(
    task: dict[str, Any], events: list[Event], attempts: list[dict[str, Any]], secrets: tuple[str, ...] = (),
    resolved: dict[str, Any] | None = None, snapshot_ok: bool = True, retries: dict[str, int] | None = None,
    max_reentries: int = 1,
) -> dict[str, Any] | None:
    """The report of the stop that blocked ``task``, or None (see the module text).

    ``events`` are the task's events in version order (id, version, kind, payload) and
    ``attempts`` its phase_attempts rows (id, phase_id, attempt_no, generation); ``secrets`` are
    masked in every shown text. With the approved ``resolved`` run conditions the head also says
    whether a person's note can answer the stop (T-176): ``note_target`` and ``note_phases``
    when it can, ``note_refusal`` when it cannot (``snapshot_ok`` False: their hash changed).
    ``retries`` (open findings' retries by fingerprint) against ``max_reentries`` gives ``note_beyond_limit``: a note now
    would go past the reentry budget, the same test the note itself records as ``beyond_limit``."""
    stop = bound_stop(task, events)
    if stop is None:
        return None
    cause = stop["payload"]
    fingerprint, target = str(cause["fingerprint"]), str(cause.get("target", ""))
    found = rows(events, attempts, fingerprint, target, stop["version"], stop["version"] + 1, secrets)
    if not found:
        return None
    return {
        "reason": text(cause.get("reason", ""), secrets=secrets), "cause": str(cause.get("cause", "")), "fingerprint": fingerprint,
        "generation": cause.get("generation"), "check_node": text(cause.get("check_node", ""), secrets=secrets), "target": text(target, secrets=secrets),
        "finding_version": found[-1]["finding_version"], "block_version": stop["version"],
        "gates": [text(g, secrets=secrets) for g in _list(cause.get("gates"))], "streak": cause.get("streak"),
        "rows": found[-ROWS:], "rows_total": len(found), "task_version": task.get("version"),
        **(_note_head(cause, target, resolved, snapshot_ok, (retries or {}).get(fingerprint, 0) >= max_reentries) if resolved is not None else {}),
    }  # fmt: skip


def _note_head(cause: dict[str, Any], target: str, resolved: dict[str, Any], snapshot_ok: bool, beyond: bool) -> dict[str, Any]:
    refused = refusal(cause, resolved) if snapshot_ok else SNAPSHOT_CHANGED
    if refused:
        return {"note_target": "", "note_refusal": refused, "note_phases": [], "note_beyond_limit": False}
    return {"note_target": target, "note_refusal": "", "note_phases": phases(cast(dict[str, Any], resolved["workflow_graph"]), target),
            "note_beyond_limit": beyond}  # fmt: skip
