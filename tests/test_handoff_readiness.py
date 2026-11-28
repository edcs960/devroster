"""T-24 K15: one source-readiness rule for the Studio screen, the final ZIP and the registration."""

import sqlite3
import time

import pytest
from test_studio import seed, studio  # noqa: F401 -- pytest fixture

from agent_dev.domain import handoff_readiness
from agent_dev.domain.studio import StudioError


def _approve_all(studio, pid):  # noqa: F811
    data = studio.store.detail(pid)
    for screen in [s["id"] for s in data["mock"]["payload"]["screens"]]:
        data = studio.approve_screen(pid, data["project"]["version"], data["mock"]["revision"], screen)
    return data


def _finding(studio, pid, lens, severity, state):  # noqa: F811
    spec_revision = studio.store.detail(pid)["spec"]["revision"]
    with sqlite3.connect(studio.store.path) as db:
        db.execute("INSERT OR IGNORE INTO reviews VALUES('R1',?,?,'[]','[]',1,0,?)", (pid, spec_revision, time.time()))
        db.execute(
            "INSERT INTO findings(id,review_id,project_id,spec_revision,lens,severity,anchor_kind,anchor_id,title,detail,"
            "suggestion,reviewers,agreement,state,created) VALUES(?, 'R1',?,?,?,?,'screen','SCR-list','t','d','s','[]',1,?,?)",
            (f"F-{lens}-{severity}-{state}", pid, spec_revision, lens, severity, state, time.time()),
        )


def _keys(data):
    return {row["key"]: row["ok"] for row in data["handoff_readiness"]}


def test_detail_reports_each_condition_and_never_raises_when_unready(studio):  # noqa: F811
    data = seed(studio)
    pid = data["project"]["id"]
    keys = _keys(studio.store.detail(pid))
    assert keys["screens_approved"] is False and keys["latest"] is True and keys["review"] is True
    assert all({"key", "label", "ok", "detail"} == set(row) for row in studio.store.detail(pid)["handoff_readiness"])
    _approve_all(studio, pid)
    assert all(_keys(studio.store.detail(pid)).values())
    studio.bundle(pid, True)  # ready: the final ZIP is built


def test_open_high_finding_of_any_lens_blocks_zip_and_screen_but_not_spec_zip(studio):  # noqa: F811
    data = seed(studio)
    pid = data["project"]["id"]
    _approve_all(studio, pid)
    for state in ("accepted", "rebutted", "resolved"):
        _finding(studio, pid, "mockup", "high", state)
    _finding(studio, pid, "scope", "medium", "open")
    assert _keys(studio.store.detail(pid))["review"] is True  # decided or medium findings pass
    studio.bundle(pid, True)
    _finding(studio, pid, "scope", "high", "open")
    assert _keys(studio.store.detail(pid))["review"] is False
    with pytest.raises(StudioError, match="심각한 지적 1건"):
        studio.bundle(pid, True)  # re-checked at download time, not trusted from the screen
    studio.bundle(pid, False)  # the plain specifications ZIP is not a handoff


def test_domain_order_matches_the_registration_errors():
    project = {"spec_revision": 1, "mock_revision": 1}
    rows = handoff_readiness.conditions(project=project, latest_spec=2, latest_mock=1, spec=None, mock=None,
                                        approvals=[], comments=[], running=True)  # fmt: skip
    failed = handoff_readiness.first_failure(rows)
    assert failed["key"] == "latest" and failed["code"] == "STALE_VERSION"
    assert "review" not in {row["key"] for row in rows}  # traceability reads the source without it
