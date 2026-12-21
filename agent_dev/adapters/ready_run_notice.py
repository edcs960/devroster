"""The Slack summary of a ready run that ended (T-172 plan 3.13): one message per run that is
finished, stopped or interrupted, after the listener's task state notices.

The listener's state keeps the runs already told (``ready_runs``) among the latest ``KEEP`` runs
started, so it never grows and an older run is never told again. The first poll only records, as
the task notices do. A run told while interrupted keeps that mark while it is resumed, is told
once more when it ends, and is not told again when the next run only closes it as interrupted."""

from __future__ import annotations

import json
import time
from collections import Counter
from contextlib import closing

from agent_dev.adapters.secrets import strict_secrets
from agent_dev.adapters.state.sqlite.database import Database
from agent_dev.adapters.workspace_locator import workspace_locations
from agent_dev.domain import ready_run
from agent_dev.domain.content import redact
from agent_dev.domain.errors import DomainError

KEEP = 50
LINES = 20  # the whole message, head and tail included
ENDED = frozenset({"finished", "stopped", "interrupted"})
HEADS = {"finished": "끝", "stopped": "멈춤", "interrupted": "중단됨"}
ORDER = (
    "pr_ready", "blocked", "step_approval", "capacity", "skipped", "busy", "failed", "running", "not_started", "queued",
)  # fmt: skip


def post(listener, slack, settings, state):
    """Tell each run that ended since the last poll. Each message is sent before it is recorded,
    so a Slack failure tells it at the next poll; the ones sent before stay recorded."""
    if not settings["notify"]:
        state.pop("ready_runs", None)
        return
    known = state.get("ready_runs")
    runs = latest(listener.root, {run_id for run_id, mark in (known or {}).items() if mark == "ended"})
    if known is None:
        state["ready_runs"] = {run_id: _mark(run) for run_id, run in runs if run and run["state"] in ENDED}
        return
    told = {run_id: known[run_id] for run_id, _ in runs if run_id in known}
    state["ready_runs"] = told
    pending = []
    for run_id, run in reversed(runs):  # oldest first
        before = told.get(run_id)
        if run is None or run["state"] not in ENDED or before == "ended" or before == _mark(run):
            continue
        if before == "interrupted" and run["stop"] == "INTERRUPTED":
            told[run_id] = "ended"  # closed by the next run: nothing new to tell
            continue
        pending.append(run)
    if not pending:
        return
    try:
        secrets = strict_secrets(listener.root)
    except DomainError:
        return  # a registered value cannot be read: told at a later poll, never unmasked
    for run in pending:
        # Each shown value is masked as it is and again as one line, before the Slack escaping (a
        # value with ``&`` or a line break would slip past a mask of the finished text), then the
        # whole text again. Posted here with that list: the listener's ``_post`` would read the
        # values a second time and, failing, send a fixed notice this would record as told.
        text = redact(summary(run, secrets), secrets)
        slack.post(settings["channel_id"], text, thread_ts=None)
        told[run["run_id"]] = _mark(run)
        state["recent"].append(
            {"ts": "", "author": "DevRoster", "kind": "ready_run", "reply": text[:200], "at": listener.clock()}
        )
        listener._save(state)


def _mark(run) -> str:
    return "interrupted" if run["state"] == "interrupted" else "ended"


def latest(root, done: set[str] | frozenset[str] = frozenset()) -> list[tuple[str, dict | None]]:
    """The latest ``KEEP`` runs started, newest first: each run ID with its status and its tasks'
    titles, or None for a run in ``done`` (already told as ended: not read again).

    The time is taken first and the lease and events are read in one snapshot, so a lease
    renewed meanwhile is never judged by its older expiry."""
    path = workspace_locations(root).state_db
    if not path.is_file():
        return []
    now = time.time()
    with closing(Database(path, read_only=True).connect()) as connection:
        connection.execute("BEGIN")

        def rows(sql, parameters):
            return [dict(row) for row in connection.execute(sql, parameters)]

        starts = rows(
            "SELECT aggregate_id,payload_json FROM events WHERE kind=? ORDER BY rowid DESC LIMIT ?",
            (ready_run.STARTED, KEEP),
        )
        leases = rows("SELECT holder,expires_at FROM leases WHERE resource=?", (ready_run.LEASE,))
        lease = leases[0] if leases else None
        plans, found = {}, []
        for row in starts:
            run_id = str(json.loads(row["payload_json"]).get("run_id") or "")
            if run_id in done:
                found.append((run_id, None))
                continue
            plan = row["aggregate_id"]
            if plan not in plans:
                events = rows(
                    "SELECT kind,payload_json,created_at FROM events WHERE aggregate_id=? ORDER BY version", (plan,)
                )
                titles = rows("SELECT id,title FROM tasks WHERE plan_id=?", (plan,))
                plans[plan] = (
                    [{"kind": e["kind"], "payload": json.loads(e["payload_json"]), "created_at": e["created_at"]}
                     for e in events],
                    {t["id"]: t["title"] for t in titles},
                )  # fmt: skip
            status = ready_run.status(plans[plan][0], lease, now, run_id)
            found.append((run_id, dict(status, plan_id=plan, titles=plans[plan][1]) if status else None))
    return found


def summary(run, secrets=()) -> str:
    """At most ``LINES`` lines: counts, why it stopped, one line per task, where to look. Only
    the plan ID, task IDs and titles come from the workspace; they are masked with ``secrets``."""
    def show(value):
        # Raw first (a value that holds a line break), then the one line (a value it completes).
        return esc(redact(" ".join(str(redact(str(value), secrets)).split()), secrets))

    rows = run["rows"]
    counts = Counter(row["state"] for row in rows)
    shown = [f"{ready_run.label(state)} {counts[state]}" for state in ORDER if counts[state]]
    head = f"🧾 차례 실행 {show(run['plan_id'])} {HEADS[run['state']]}"
    lines = [f"{head} — {' · '.join(shown)}" if shown else head]
    if run["stop"] and run["stop"] != "DONE":
        lines.append(f"멈춘 이유: {ready_run.label(run['stop'])}")
    room = LINES - len(lines) - 1
    items = [_line(row, run["titles"], show) for row in rows]
    if len(items) > room:
        items = [*items[: room - 1], f"… 외 {len(items) - room + 1}개"]
    lines += items
    lines.append("작업실에서 결과를 확인하세요.")
    return "\n".join(lines)


def _line(row, titles, show) -> str:
    title = show(titles.get(row["task_id"], ""))
    text = f"• *{show(row['task_id'])}* {title}".rstrip() + f" — {ready_run.label(row['state'])}"
    if row.get("drift"):
        text += "(드리프트 확인 필요)"
    reason = ready_run.label(row["code"]) if row.get("code") not in {None, "", "BLOCKED"} else ""
    if reason and reason != ready_run.label(row["state"]):
        text += f": {reason}"
    return text


def esc(value) -> str:
    """One line of Slack mrkdwn text (the listener's own rule): ``<``, ``>``, ``&`` would form
    mentions or links, and a line break in a title would pass the line limit."""
    text = " ".join(str(value).split())
    return text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
