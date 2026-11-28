"""Wording-only requirement changes after a handoff (T-22 2/2, D-23).

A Studio project that was handed off and afterwards edited only with "문구 빠르게 고치기" can reach
the development side as a requirement change of kind ``wording``. This module proves that, and reads
what such a change recorded. It sits below ``requirement_changes`` and ``deliverable_drafts`` and
imports neither.

The proof compares the payloads the import was made from with the current confirmed ones: only the
text a wording edit may change may differ (``wording.check_*_shape``). The Studio ``wording.edited``
events must also lead from the imported revisions to the current ones without a gap, each with the
user's confirmation that the meaning is unchanged; they supply the find→replace pairs.
"""

from __future__ import annotations

import contextlib
import json
import sqlite3
from pathlib import Path
from typing import NoReturn

from agent_dev.domain import wording
from agent_dev.domain.content import redact
from agent_dev.domain.errors import DomainError, ErrorCode
from agent_dev.domain.studio import StudioError

KIND = "wording"
MAX_FIELDS = 200
NOT_WORDING = (
    "인계한 Studio 버전 뒤의 버전이 모두 ‘문구 빠르게 고치기’로 만든 것이 아닙니다. 일반 요구사항 변경으로 진행해주세요."
)
NOTHING = "인계한 버전과 비교해 바뀐 요구사항·화면 문구가 없습니다. 일반 요구사항 변경으로 진행해주세요."
UNKNOWN_SOURCE = (
    "이 인계가 어느 Studio 버전에서 왔는지 기록이 없어 문구 수정으로 반영할 수 없습니다. 일반 요구사항 변경으로 진행해주세요."
)
WORDING_RULE = (
    "Only the user-visible texts below changed in Studio (the user confirmed the meaning is unchanged). "
    "Change these texts in code, tests and documents; keep ids, behaviour, data and layout. Parts not "
    "implemented yet follow the specification above. A task without UI work re-runs its verification."
)


def fail(message, code=ErrorCode.POLICY_VIOLATION) -> NoReturn:
    raise DomainError(code, message)


def import_revisions(conn, imported):
    """The Studio (spec, mock) revisions an import was made from, from its import event."""
    for (payload,) in conn.execute(
        "SELECT payload_json FROM events WHERE aggregate_id=? AND kind='StudioHandoffImported'",
        (imported["project_id"],),
    ):
        value = json.loads(payload)
        if value.get("import_id") != imported["id"]:
            continue
        source = value.get("source") or {}
        spec, mock = source.get("spec_revision"), source.get("mock_revision")
        if type(spec) is int and type(mock) is int:
            return spec, mock
    fail(UNKNOWN_SOURCE)


def _payload(studio, table, studio_id, revision, expected):
    from agent_dev.domain.content import digest

    row = studio.execute(
        f"SELECT payload,digest FROM {table} WHERE project_id=? AND revision=?",
        (studio_id, revision),
    ).fetchone()
    if row is None:
        fail(UNKNOWN_SOURCE)
    payload = json.loads(row[0])
    if digest(payload) != row[1] or row[1] != expected:
        fail("Studio 버전의 해시가 인계 기록과 다릅니다. 일반 요구사항 변경으로 진행해주세요.", ErrorCode.STALE_VERSION)
    return payload


def chain(studio, studio_id, start, end):
    """The ``wording.edited`` steps from ``start`` to ``end`` (spec, mock), or refuse."""
    position, steps = start, []
    for (payload,) in studio.execute(
        "SELECT payload FROM events WHERE project_id=? AND kind='wording.edited' ORDER BY id", (studio_id,)
    ):
        if position == end:
            break
        value = json.loads(payload)
        before = (value["from"]["spec"], value["from"]["mock"])
        if before != position or value.get("meaning_confirmed") is not True:
            continue
        position = (value["to"]["spec"], value["to"]["mock"])
        steps.append({"from": list(before), "to": list(position), "pairs": value["pairs"]})
    if position != end or not steps:
        fail(NOT_WORDING)
    return steps


def proof(conn, studio, imported, bundle, secrets=()):
    """What changed between an import's Studio revisions and the current confirmed ones.

    ``conn`` is the canonical connection, ``studio`` a Studio connection in the same read as
    ``bundle``. Returns ``{source_import_id, steps, pairs, fields, field_count, affected}``,
    masked with ``secrets``. Refuses when the change is not wording only, or is empty.
    """
    studio_id = imported["source_studio_id"]
    old = import_revisions(conn, imported)
    end = (bundle["spec"]["revision"], bundle["mock"]["revision"])
    if (bundle["spec"]["digest"], bundle["mock"]["digest"]) == (imported["spec_digest"], imported["mock_digest"]):
        fail(NOTHING)
    old_spec = _payload(studio, "specs", studio_id, old[0], imported["spec_digest"])
    old_mock = _payload(studio, "mocks", studio_id, old[1], imported["mock_digest"])
    new_spec = _payload(studio, "specs", studio_id, end[0], bundle["spec"]["digest"])
    new_mock = _payload(studio, "mocks", studio_id, end[1], bundle["mock"]["digest"])
    try:
        wording.check_spec_shape(old_spec, new_spec)
        wording.check_mock_shape(old_mock, new_mock)
    except StudioError:
        fail(NOT_WORDING)
    steps = chain(studio, studio_id, old, end)
    changes = wording.field_changes(old_spec, new_spec, old_mock, new_mock)
    hit = wording.affected(new_spec, changes)
    if not hit:
        fail(NOTHING)
    pairs = [pair for step in steps for pair in step["pairs"]]
    return redact(
        {
            "source_import_id": imported["id"],
            "steps": steps,
            "pairs": pairs,
            "fields": changes[:MAX_FIELDS],
            "field_count": len(changes),
            "affected": hit,
            "known_ids": sorted(wording.known_ids(new_spec, new_mock)),
        },
        secrets,
    )


def summary(pairs, limit=3):
    """"'저장'→'등록' 외 N건" for titles and reasons."""
    shown = ", ".join(f"‘{p['old']}’→‘{p['new']}’" for p in pairs[:limit])
    return shown + (f" 외 {len(pairs) - limit}건" if len(pairs) > limit else "")


def _canonical(root):
    from agent_dev.adapters.workspace_locator import workspace_locations

    path = workspace_locations(Path(root)).state_db
    if not path.is_file():
        return None
    conn = sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True, timeout=10)
    conn.row_factory = sqlite3.Row
    return conn


def _wording_record(conn, target):
    """``(change row, wording record)`` of the applied wording change that made ``target``."""
    row = conn.execute(
        "SELECT id,source_import_id,proposal_json FROM requirement_changes WHERE target_import_id=? AND state='applied'",
        (target,),
    ).fetchone()
    if row is None:
        return None, None
    proposal = json.loads(row["proposal_json"])
    if proposal.get("intent", {}).get("kind") != KIND or not proposal.get("wording"):
        return row, None
    return row, proposal["wording"]


def change_for_target(root, import_id):
    """The applied wording change that created ``import_id`` and the imports before it.

    Returns ``{change_id, source_import_id, steps, pairs, known_ids, earlier}``, or None when
    ``import_id`` was not made by a wording change. ``earlier`` lists the import rows from the
    source import backwards (nearest first) while every step back is itself a wording change;
    each row carries ``steps``: every wording step from that import up to ``import_id``, in
    order. A normal change ends the walk, so nothing written for an older spec is carried.
    Read-only.
    """
    conn = _canonical(root)
    if conn is None:
        return None
    with contextlib.closing(conn):
        conn.execute("BEGIN")
        row, record = _wording_record(conn, import_id)
        if row is None or record is None:
            return None
        earlier, seen = [], {import_id}
        current, steps = row["source_import_id"], list(record["steps"])
        while current and current not in seen:
            seen.add(current)
            found = conn.execute("SELECT * FROM handoff_imports WHERE id=?", (current,)).fetchone()
            if found is None:
                break
            earlier.append(dict(found, steps=steps))
            change, back = _wording_record(conn, current)
            if change is None or back is None:
                break
            steps = list(back["steps"]) + steps
            current = change["source_import_id"]
        return {
            "change_id": row["id"],
            "source_import_id": row["source_import_id"],
            "steps": record["steps"],
            "pairs": record["pairs"],
            "known_ids": record.get("known_ids", []),
            "earlier": earlier,
        }
