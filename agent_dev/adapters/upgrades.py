"""Idle workspace upgrades with preflight, backup and recoverable config journal."""

import base64
import json
import os
import sqlite3
import time
import uuid
from pathlib import Path
from typing import NoReturn

from agent_dev.adapters.backup import create_bundle, validate_database
from agent_dev.adapters.secrets import registered_secrets
from agent_dev.adapters.state.sqlite.database import Database
from agent_dev.adapters.state.sqlite.store import WorkflowRepository
from agent_dev.adapters.workspace import configuration_root, metadata
from agent_dev.core.io import replace_file
from agent_dev.domain.content import canonical, content_digest, digest
from agent_dev.domain.errors import DomainError, ErrorCode
from agent_dev.domain.execution_limits import limits

TARGET = "0.3.0"
FILES = ("workspace.json", "config/profile.json")


def reject(message) -> NoReturn:
    raise DomainError(ErrorCode.POLICY_VIOLATION, message)


def idle(sql):
    from agent_dev.adapters.state.sqlite.safety import live_commands

    # A command row whose lease ended was left by a stopped process (T-54): not activity. A web
    # request queued in the last minute counts (it is about to start).
    checks = [
        ("SELECT 1 FROM leases WHERE expires_at>? LIMIT 1", (time.time(),)),
        ("SELECT 1 FROM tasks WHERE state IN ('running','verifying') LIMIT 1", ()),
        ("SELECT 1 FROM phase_attempts WHERE state='running' LIMIT 1", ()),
    ]
    if live_commands(sql, time.time()) > 0 or any(sql.execute(query, args).fetchone() for query, args in checks):
        reject("작업 공간에서 실행 중인 작업이 있습니다. 끝내거나 복구한 뒤 업그레이드하세요.")


def atomic(path, payload):
    temporary = path.with_name(path.name + ".upgrade-tmp")
    # No following symlinks and no replacing another owner's staging file.
    with temporary.open("xb") as stream:
        os.chmod(temporary, 0o600)
        stream.write(payload)
        stream.flush()
        os.fsync(stream.fileno())
    try:
        replace_file(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)


def inputs(root):
    values = {}
    for name in FILES:
        path = root / name
        if path.is_symlink() or not path.resolve().is_relative_to(root) or not path.is_file():
            reject("업그레이드하려면 관리 설정 파일이 일반 파일이어야 합니다.")
        values[name] = path.read_bytes()
    return values


def preflight(root):
    root = configuration_root(root)
    marker = metadata(root)
    if not marker:
        reject("업그레이드는 초기화된 이동식 작업 공간만 지원합니다. 작업 공간을 먼저 초기화하세요.")
    current = marker.get("engine_version", "0.2.0")
    if current not in {"0.2.0", TARGET}:
        reject("지원하지 않거나 더 새로운 작업 공간 버전입니다. 맞는 버전의 DevRoster를 쓰세요.")
    validate_database(root / "state.db")
    db = Database(root / "state.db", read_only=True)
    sql = db.connect()
    try:
        idle(sql)
    finally:
        sql.close()
    originals = inputs(root)
    profile = json.loads(originals["config/profile.json"])
    limits(profile.get("execution_limits"))
    for row in db.rows("SELECT content_json FROM project_profile_versions"):
        limits(json.loads(row["content_json"]).get("execution_limits"))
    return {
        "from_version": current,
        "to_version": TARGET,
        "schema_version": db.rows("SELECT MAX(version) AS v FROM schema_versions")[0]['v'],
        "changes": []
        if current == TARGET
        else [
            "작업 공간 엔진 버전 기록",
            "최신 프로필에 실행 한도 기본값 추가(이전 실행 조건(스냅샷)은 그대로)",
        ],
        "pending_recovery": (root / "upgrade-journal.json").exists(),
        "operator_actions": [
            "devroster upgrade --apply로 백업한 뒤 적용하세요. 중단된 업그레이드는 --recover로 복구하세요."
        ],
    }


def fingerprint(sql):
    return content_digest("\n".join(sql.iterdump()).encode())


def recover(root):
    root = configuration_root(root)
    journal = root / "upgrade-journal.json"
    if not journal.is_file() or journal.is_symlink():
        reject("복구할 올바른 업그레이드 기록이 없습니다.")
    value = json.loads(journal.read_text(encoding="utf-8"))
    if value.get("format_version") != 1 or set(value.get("files", {})) != set(FILES):
        reject("업그레이드 기록(journal)이 올바르지 않습니다.")
    # Validate the schema without migrating it, then hold the write lock on a plain
    # connection: a mode=ro connection cannot take BEGIN IMMEDIATE. Recovery only reads.
    db = Database(root / "state.db", read_only=True)
    sql = sqlite3.connect(db.path, timeout=10, isolation_level=None)
    sql.row_factory = sqlite3.Row
    sql.execute("PRAGMA busy_timeout=10000")
    try:
        sql.execute("BEGIN IMMEDIATE")
        idle(sql)
        committed = any(
            json.loads(row[0]).get("upgrade_id") == value["id"]
            for row in sql.execute("SELECT payload_json FROM events WHERE kind='WorkspaceUpgraded'")
        )
        originals = inputs(root)
        # Recover only config still owned by this interrupted operation.
        for name, record in value["files"].items():
            if content_digest(originals[name]) not in {record["old_digest"], record["new_digest"]}:
                reject("중단된 뒤 설정이 바뀌어 자동으로 복구할 수 없습니다. 설정을 직접 확인하세요.")
        decoded = {}
        for name, record in value["files"].items():
            payload = base64.b64decode(record["new" if committed else "old"], validate=True)
            if content_digest(payload) != record["new_digest" if committed else "old_digest"]:
                reject("업그레이드 기록 해시가 맞지 않습니다.")
            decoded[name] = payload
        for name, record in value["files"].items():
            payload = decoded[name]
            # Payloads are validated together before the first replacement.
            temporary = (root / name).with_name(Path(name).name + ".upgrade-tmp")
            if temporary.exists():
                if temporary.is_symlink() or content_digest(temporary.read_bytes()) not in {
                    record["old_digest"],
                    record["new_digest"],
                }:
                    reject("이 업그레이드가 만들지 않은 준비 파일입니다.")
                temporary.unlink()
            atomic(root / name, payload)
        journal.unlink()
        sql.commit()
    finally:
        sql.close()
    return {
        "recovered": True,
        "action": "finalized" if committed else "rolled_back",
        "to_version": TARGET if committed else value["from_version"],
    }


def upgrade(root, *, apply=False, backup=None):
    root = configuration_root(root)
    report = preflight(root)
    if report["pending_recovery"]:
        reject("중단된 업그레이드가 있습니다. devroster upgrade --recover를 먼저 실행하세요.")
    if not apply or not report["changes"]:
        return dict(report, applied=False)
    originals = inputs(root)
    db = Database(root / "state.db")
    sql = db.connect()
    try:
        before = fingerprint(sql)
    finally:
        sql.close()
    destination = (
        Path(backup)
        if backup
        else root.parent.parent
        / (root.parent.name + "-agent-dev-backups")
        / (time.strftime("upgrade-%Y%m%d-%H%M%S-") + uuid.uuid4().hex[:8] + ".zip")
    )
    bundle = create_bundle(root, destination)
    store = WorkflowRepository(db, secrets=registered_secrets(root))
    marker = json.loads(originals["workspace.json"])
    marker["engine_version"] = TARGET
    profile = json.loads(originals["config/profile.json"])
    profile["execution_limits"] = limits(profile.get("execution_limits"))
    modified = {
        "workspace.json": (json.dumps(marker, ensure_ascii=False, indent=2) + "\n").encode(),
        "config/profile.json": (json.dumps(profile, ensure_ascii=False, indent=2) + "\n").encode(),
    }
    upgrade_id = uuid.uuid4().hex
    journal = root / "upgrade-journal.json"
    try:
        with db.transaction() as sql:
            idle(sql)
            if fingerprint(sql) != before or inputs(root) != originals:
                reject("백업하는 동안 작업 공간이 바뀌었습니다. 실행 중인 작업이 없을 때 다시 시도하세요.")
            value = {
                "format_version": 1,
                "id": upgrade_id,
                "from_version": report["from_version"],
                "files": {
                    name: {
                        "old": base64.b64encode(old).decode(),
                        "new": base64.b64encode(modified[name]).decode(),
                        "old_digest": content_digest(old),
                        "new_digest": content_digest(modified[name]),
                    }
                    for name, old in originals.items()
                },
            }
            with journal.open("x", encoding="utf-8") as stream:
                os.chmod(journal, 0o600)
                stream.write(json.dumps(value))
                stream.flush()
                os.fsync(stream.fileno())
            for row in sql.execute(
                "SELECT p.* FROM project_profile_versions p WHERE version=(SELECT MAX(version) FROM project_profile_versions WHERE project_id=p.project_id)"
            ).fetchall():
                updated = json.loads(row["content_json"])
                updated["execution_limits"] = limits(updated.get("execution_limits"))
                if digest(updated) != row["digest"]:
                    safe = json.loads(store._json(updated))
                    sql.execute(
                        "INSERT INTO project_profile_versions VALUES(?,?,?,?)",
                        (row["project_id"], row["version"] + 1, digest(safe), canonical(safe)),
                    )
                    sql.execute(
                        "UPDATE projects SET version=version+1 WHERE id=?", (row["project_id"],)
                    )
                    store._event(
                        sql,
                        row["project_id"],
                        "ProfileRevised",
                        {"profile_version": row["version"] + 1, "reason": "upgrade"},
                    )
            for name, payload in modified.items():
                atomic(root / name, payload)
            store._event(
                sql,
                marker["project_id"],
                "WorkspaceUpgraded",
                {
                    "upgrade_id": upgrade_id,
                    "from_version": report["from_version"],
                    "to_version": TARGET,
                },
            )
    except BaseException:
        # Keep the durable journal if rollback itself is interrupted/fails.
        if journal.exists():
            recover(root)
        raise
    journal.unlink()
    return dict(
        report,
        applied=True,
        backup=bundle,
        pending_recovery=False,
        operator_actions=[
            "devroster doctor를 실행하세요. 기존 작업은 승인된 실행 조건(스냅샷)을 그대로 쓰고, 새 계획은 바뀐 프로필을 씁니다."
        ],
    )
