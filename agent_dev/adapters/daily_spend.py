"""Today's pay-per-use AI cost of a workspace against its daily cap (T-72, D-30).

The cap is ``usage_policy.daily_cap`` of the workspace's project, read from the current settings
at every check (it applies to tasks approved before it was set, U2). Today runs from local
midnight. Every task of the workspace's state DB and every Studio job count, each priced the
way the /usage dashboard prices it (a task by its approved snapshot, a Studio job by what it
recorded), so the screen and the check never disagree. Only pay-per-use calls count.

A check that cannot read the cap setting or the DB stops instead of letting calls through; one
task whose snapshot cannot be read only counts its calls as "cost not known" (as /usage does).
"""

from __future__ import annotations

import json
import sqlite3
import time
from datetime import date, datetime
from datetime import time as dtime
from pathlib import Path

from agent_dev.adapters import price_catalog, workspace_locator
from agent_dev.adapters.execution_cost import task_basis, task_policy
from agent_dev.adapters.state.sqlite.database import Database
from agent_dev.adapters.state.sqlite.store import WorkflowRepository
from agent_dev.adapters.usage_events import report_calls, task_rows
from agent_dev.domain import daily_cap
from agent_dev.domain.errors import DomainError
from agent_dev.domain.usage_policy import normalize_policy
from agent_dev.domain.usage_report import report

REACHED = (
    "오늘 종량제 추정 비용이 하루 상한에 도달해 새 AI 호출을 하지 않았습니다. 프로젝트 설정 → 예상 비용에서 "
    "상한을 올리거나 내일 다시 시도하세요."
)
UNREADABLE = (
    "하루 상한 설정이나 오늘 사용량을 읽지 못해 안전하게 멈췄습니다. 프로젝트 설정 → 예상 비용에서 하루 상한을 "
    "다시 저장한 뒤 이어서 실행하세요."
)
READY_RUN = "준비된 작업 차례 실행의 관문(실행 한도·멈춤 요청·비용 설정 변경 등)이 이 AI 호출을 막았습니다."
DB_UNREADABLE = (
    "작업 공간 DB를 읽지 못해 오늘 사용량을 하루 상한과 비교할 수 없어 멈췄습니다. 앱을 다시 시작하고, 계속되면 "
    "백업에서 작업 공간을 복구한 뒤 다시 시도하세요."
)
# Studio calls carry the cost computed with the price book frozen when the job was queued.
STUDIO_POLICY = "studio"


class DailyCapReached(Exception):
    """A Studio, deliverable or drift call refused before it starts. Not a StudioError or a
    DomainError, so the per-call retries and excepts never swallow it (like OutboundRefused)."""

    def __init__(self, message=REACHED):
        super().__init__(message)


class DailyCapUnreadable(Exception):
    """The cap setting or today's usage could not be read: the check stops instead of passing."""


def local_midnight(now):
    return datetime.combine(date.fromtimestamp(now), dtime.min).timestamp()


def _profiles(db):
    """{project id: latest profile content} of every project, one read."""
    rows = db.rows(
        "SELECT p.project_id,p.content_json FROM project_profile_versions p JOIN ("
        "SELECT project_id,MAX(version) AS v FROM project_profile_versions GROUP BY project_id) m "
        "ON m.project_id=p.project_id AND m.v=p.version"
    )
    return {row["project_id"]: row["content_json"] for row in rows}


def _setting_project(db):
    if not db.rows("SELECT name FROM sqlite_master WHERE name='workspace_settings'"):
        return None
    rows = db.rows("SELECT settings_json FROM workspace_settings WHERE id=1")
    if not rows:
        return None
    try:  # which project's cap applies cannot be told: never read as "no cap" (T-116)
        return json.loads(rows[0]["settings_json"]).get("project_id")
    except (ValueError, AttributeError, TypeError) as exc:
        raise DailyCapUnreadable(str(exc)) from exc


def cap_setting(db, marker_project=None):
    """{"cap", "currency", "exchange_rate", "project_id"} or None when no cap is set.

    The project is the one the settings screen edits: the workspace marker's, then the
    workspace setting's; without either, the only project, or the smallest cap among several
    (the safe side). A ``daily_cap`` that does not parse raises DailyCapUnreadable.
    """
    profiles = _profiles(db)
    chosen = marker_project or _setting_project(db)
    if chosen:
        candidates = [chosen] if chosen in profiles else []
    else:
        candidates = list(profiles)
    found = []
    for project_id in candidates:
        try:
            raw = json.loads(profiles[project_id]).get("usage_policy")
        except (ValueError, AttributeError) as exc:
            raise DailyCapUnreadable(str(exc)) from exc
        if not isinstance(raw, dict) or raw.get("daily_cap") is None:
            continue  # no cap, or ``daily_cap: null`` (the CLI's way to clear it)
        try:
            policy = normalize_policy(raw)
        except DomainError as exc:
            raise DailyCapUnreadable(str(exc)) from exc
        if policy is None or policy.get("daily_cap") is None:
            continue
        found.append({"cap": policy["daily_cap"], "currency": policy["currency"],
                      "exchange_rate": policy.get("exchange_rate"), "project_id": project_id})  # fmt: skip
    return min(found, key=_cap_in_usd) if found else None


def _cap_in_usd(item):
    """Caps in different currencies compare in USD (a non-USD cap always has its rate)."""
    usd = daily_cap.convert(item["cap"], item["currency"], daily_cap.USD, item["exchange_rate"])
    return (usd if usd is not None else 0.0, item["project_id"])  # unconvertible: the safe side


def current_policy(db):
    """usage_policy of the latest saved project profile; Studio jobs have no snapshot."""
    row = db.rows("SELECT content_json FROM project_profile_versions ORDER BY rowid DESC LIMIT 1")
    if not row:
        return price_catalog.resolve(None)
    try:
        return price_catalog.resolve(json.loads(row[0]["content_json"]).get("usage_policy"))
    except (DomainError, ValueError, AttributeError):
        return price_catalog.resolve(None)


def _present(path):
    """True when ``path`` exists. Only a real absence is False: ``Path.is_file()`` also says
    False on a permission error, which would count a day's records as none."""
    try:
        Path(path).stat()
    except FileNotFoundError:
        return False
    return True


def studio_usage(path, since):
    """(calls, {studio id: title}) from the Studio DB; empty when there is none yet."""
    if not path or not _present(path):
        return [], {}
    studio = Database(Path(path), read_only=True)
    titles = {row["id"]: row["title"] for row in studio.rows("SELECT id,title FROM projects")}
    calls = []
    for row in studio.rows(
        "SELECT id,project_id,payload,created FROM events WHERE kind='job.usage' AND created>=? ORDER BY created,id",
        (since or 0,),
    ):
        try:
            data = json.loads(row["payload"])
        except ValueError:
            continue
        if not isinstance(data, dict):
            continue
        priced = (
            {"cost": data.get("cost"), "currency": data.get("currency"), "reason": data.get("cost_reason"),
             "basis": data.get("cost_basis", 1), "billing": data.get("billing"), "parts": data.get("parts"),
             "exchange_rate": data.get("exchange_rate")}
            if "cost_reason" in data
            else None
        )  # fmt: skip
        calls.append(
            {
                "studio_id": row["project_id"],
                "policy_key": STUDIO_POLICY,
                "priced": priced,
                "created_at": row["created"],
                "payload": {
                    "attempt_id": f"studio-{row['id']}",
                    "phase_id": "studio:" + str(data.get("step") or ""),
                    "provider": data.get("provider") or "",
                    "usage": data.get("usage"),
                    "usage_detail": data.get("usage_detail"),
                    "selection": {"model": data.get("model") or ""},
                    "runner_seconds": data.get("runner_seconds"),
                    "failed": data.get("failed") is True,
                    "purpose": "studio",
                },
            }
        )
    return calls, titles


def _pending(task_id, records):
    """Call records of ``task_id`` not saved yet, in the report's shape."""
    rows = []
    for record in records or ():
        if not isinstance(record, dict):
            continue
        payload = {key: record.get(key) for key in ("call_id", "attempt_id", "phase_id", "provider", "usage",
                                                     "usage_detail", "failed", "purpose")}  # fmt: skip
        payload["selection"] = {"model": record.get("model") or ""}
        rows.append({"task_id": task_id, "payload": payload, "created_at": record.get("recorded_at") or time.time()})
    return rows


class DailySpend:
    """Today's spend of one workspace; the store calls ``today`` before every new AI call."""

    def __init__(self, db, studio_db=None, marker_project=None, clock=time.time):
        self.db, self.studio_db, self.marker_project, self.clock = db, studio_db, marker_project, clock

    def setting(self):
        """The cap setting, read twice before giving up (a busy DB is not a missing cap, N4)."""
        for attempt in (1, 2):
            try:
                return cap_setting(self.db, self.marker_project)
            except sqlite3.Error as exc:
                if attempt == 2:
                    raise DailyCapUnreadable(str(exc)) from exc
        return None

    def today(self, task_id=None, pending=()):
        """None without a cap; else the day's figures with ``reached``. Raises DailyCapUnreadable."""
        setting = self.setting()
        if setting is None:
            return None
        try:
            figures = self.spent(setting, task_id, pending)
        except (sqlite3.Error, OSError) as exc:
            raise DailyCapUnreadable(str(exc)) from exc
        return dict(setting, **figures)

    def spent(self, setting, task_id=None, pending=(), since=None):
        """The figures from ``since`` (default: local midnight; a ready run passes its start, T-172)."""
        now = self.clock()
        since = local_midnight(now) if since is None else since
        ids = [row["aggregate_id"] for row in self.db.rows(
            "SELECT DISTINCT aggregate_id FROM events WHERE kind IN ('RunnerUsage','AICallUsage') AND created_at>=?",
            (since,),
        )]  # fmt: skip
        calls = [call for call in report_calls(task_rows(self.db, ids)) if call["created_at"] >= since]
        # Saved calls first: the report counts one call_id once, so a pending copy adds nothing.
        calls += _pending(task_id, pending)
        repository = WorkflowRepository(self.db)
        task_ids = {call["task_id"] for call in calls}
        policies, bases, unreadable = {}, {}, []
        for item in sorted(task_ids):
            try:
                repository.snapshot(item)
            except (DomainError, ValueError):
                unreadable.append(item)  # its calls count as "cost not known"; the others still count
                policies[item], bases[item] = None, 1
                continue
            policies[item], bases[item] = task_policy(repository, item), task_basis(repository, item)
        planning, _titles = studio_usage(self.studio_db, since)
        if any(call["priced"] is None for call in planning):
            policies[STUDIO_POLICY] = current_policy(self.db)  # older Studio records: as /usage prices them
        result = report([], calls + planning, policies, since=since, bases=bases)
        unknown = {kind: counts.get("unknown_calls", 0) for kind, counts in result["cost"]["kinds"].items()}
        # A KRW-priced call counts against a USD cap: the rate of the policy that priced it; a
        # Studio record keeps its own (older ones without it use the current price book's).
        recorded = [call["priced"] for call in planning if call["priced"]]
        rates = daily_cap.rates_of([*policies.values(), *recorded, current_policy(self.db)])
        figures = daily_cap.total(result["totals"]["kinds"], unknown, setting, rates)
        return dict(figures, day=date.fromtimestamp(now).isoformat(), unreadable_tasks=unreadable)


def for_workspace(config_root, clock=time.time):
    """The DailySpend of the workspace at ``config_root`` (its state DB, Studio DB and marker)."""
    locations = workspace_locator.workspace_locations(Path(config_root))
    try:
        marker = workspace_locator.metadata(Path(config_root))
    except (DomainError, ValueError, OSError):
        marker = None
    if not _present(locations.state_db):
        if (marker or {}).get("project_id"):
            # The marker names a registered project, so its state DB existed: moved or lost, the
            # cap cannot be read (a workspace before its first project has no DB and no cap).
            raise DailyCapUnreadable("state DB missing")
        return None
    try:
        db = Database(locations.state_db, read_only=True)
    except (DomainError, sqlite3.Error, OSError) as exc:  # a DB that exists but cannot be read
        raise DailyCapUnreadable(str(exc)) from exc
    return DailySpend(db, locations.studio_db, (marker or {}).get("project_id"), clock)


def today_view(root, now=None):
    """Today's pay-per-use spend against the daily cap (T-72): the same figures the check stops on."""
    try:
        spend = for_workspace(root, (lambda: now) if now else time.time)
        day = spend.today() if spend is not None else None
    except (DailyCapUnreadable, sqlite3.Error, OSError):
        return {"state": "unreadable"}
    except (DomainError, ValueError):
        return {"state": "none"}
    if day is None:
        return {"state": "none"}
    return dict(day, state="set", unreadable_tasks=len(day["unreadable_tasks"]))


def studio_gate(config_root, clock=time.time, extra=None):
    """A check to run right before each Studio, deliverable or drift AI call: raises
    DailyCapReached when today's spend reached the cap or cannot be read with a cap set.
    ``extra`` (no arguments) runs after it: a ready run's guard, its refusal raised as
    DailyCapReached so a drift check records it as stopped before its call (T-172 D46). When
    the cap itself refuses, ``extra`` still runs so the guard keeps why the run stops; the call
    stays refused with the cap's own reason."""

    def gate():
        try:
            cap()
        except DailyCapReached:
            if extra is not None:
                try:
                    extra()
                except DomainError:
                    pass  # the guard noted its stop; the cap's refusal is the one raised
            raise
        if extra is not None:
            try:
                extra()
            except DomainError as exc:
                raise DailyCapReached(READY_RUN) from exc

    def cap():
        try:
            spend = for_workspace(config_root, clock)
        except (DomainError, DailyCapUnreadable, sqlite3.Error, OSError) as exc:
            # A workspace whose marker or DB cannot be read: the cap cannot be checked, so no call.
            raise DailyCapReached(DB_UNREADABLE) from exc
        if spend is None:
            return  # no state DB yet: nothing was spent, no cap can be set
        try:
            day = spend.today()
        except Exception as exc:
            database = isinstance(exc.__cause__ or exc, (sqlite3.Error, OSError))
            raise DailyCapReached(DB_UNREADABLE if database else UNREADABLE) from exc
        if day is not None and day["reached"]:
            raise DailyCapReached()

    return gate
