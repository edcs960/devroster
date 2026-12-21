"""Decoy values where content is kept (T-143 plan ⑥(e)(e'), 13①, S6(d)(e), S5 D19): the store
masks them like secrets, the live log leaves them to the output scanner, and a backup warns
about one instead of refusing."""

import json
import re
import sqlite3
import time
from pathlib import Path
from zipfile import ZipFile

import pytest
from test_workflow_dag import prepare
from test_workflow_runtime import runtime  # noqa: F401  (pytest fixture)
from test_workflow_session_execution import graph

from agent_dev.adapters import backup, honeytokens, live_log, secrets
from agent_dev.adapters.state.sqlite.database import Database
from agent_dev.adapters.state.sqlite.store import WorkflowRepository
from agent_dev.adapters.workflow_runtime import WorkflowRuntime
from agent_dev.adapters.workspace import initialize
from agent_dev.domain import honeytoken as ht
from agent_dev.domain.content import holds_value, redact

pytestmark = pytest.mark.honeytoken_trip  # these tests put decoy values in content on purpose


@pytest.fixture
def planted():
    """The registry and its decoys exist before anything reads the mask list."""
    honeytokens.ensure()
    data = json.loads(honeytokens._paths().registry.read_text())
    row = next(row for row in data["generations"] if row["id"] == data["current"])
    return row["tokens"]["H1"][0]


def scan(data: bytes):
    return honeytokens.scanner().check(data)


def test_the_store_mask_list_holds_every_decoy_form(planted, tmp_path):
    forms = set(honeytokens.mask_values())
    assert planted in forms and len(forms) > 1
    assert forms <= set(secrets.redaction(tmp_path)[0]) and forms <= set(secrets.require_readable(tmp_path))
    assert forms <= set(secrets.strict_secrets(tmp_path)) and forms <= set(secrets.registered_secrets(tmp_path))
    assert not forms & set(secrets.redaction(tmp_path, decoys=False)[0])
    assert not forms & set(secrets.strict_secrets(tmp_path, decoys=False))


@pytest.mark.parametrize("damage", ["garbage", "removed", "link", "huge"])
def test_a_decoy_record_that_cannot_be_read_never_stops_storing(planted, tmp_path, monkeypatch, damage):
    monkeypatch.setattr(honeytokens, "_suspect", False)
    path = honeytokens._paths().registry
    path.unlink()
    if damage == "garbage":
        path.write_text("{not json")
    elif damage == "link":
        path.symlink_to(tmp_path / "elsewhere.json")
    elif damage == "huge":
        path.write_text(" " * (honeytokens.REGISTRY_LIMIT + 1))
    honeytokens._cache.clear()
    assert secrets.require_readable(tmp_path) == secrets.require_readable(tmp_path, decoys=False)  # D19


def test_the_live_log_leaves_decoy_values_to_the_output_scanner(planted, tmp_path, monkeypatch):
    monkeypatch.setattr(live_log, "log_path", lambda bindings, attempt: tmp_path / f"{attempt}.log")
    real = "run-checked-value-123"
    mixed = (real, *honeytokens.mask_values())
    assert live_log.for_attempt("claude_cli", {"x": 1}, "A1", mixed).secrets == (real,)
    monkeypatch.setattr(secrets, "registered_secrets", lambda root: mixed)
    assert live_log.for_attempt("claude_cli", {"x": 1}, "A2").secrets == (real,)


def test_a_registered_value_equal_to_a_decoy_form_still_masks_the_live_log(planted, tmp_path, monkeypatch):
    monkeypatch.setattr(live_log, "log_path", lambda bindings, attempt: tmp_path / f"{attempt}.log")
    same = str(planted)  # a plain string: registered by the user, not added as a decoy
    monkeypatch.setattr(secrets, "_collect", lambda root, env_file, shared_dir: ((same,), [], ()))
    values = secrets.redaction(tmp_path)[0]
    assert planted in values and len(values) == len(honeytokens.mask_values())
    log = live_log.for_attempt("claude_cli", {"x": 1}, "A1", values)
    assert log.secrets == (same,)
    log.write("stdout", "said " + same + "\n")
    assert same not in (tmp_path / "A1.log").read_text()


def test_joining_mask_lists_keeps_a_registered_value_whichever_list_came_first(planted):
    decoy = next(value for value in honeytokens.mask_values() if value == planted)
    assert isinstance(decoy, ht.DecoyText)
    for lists in [((decoy,), (str(planted),)), ((str(planted),), (decoy,))]:
        (value,) = secrets.merged(*lists)
        assert type(value) is ht.RegisteredDecoy and value == planted
        assert secrets.merged((value,), (decoy,)) == (value,) and type(secrets.merged((value,), (decoy,))[0]) is ht.RegisteredDecoy


@pytest.mark.parametrize("first", [True, False])
def test_a_decoy_form_also_registered_masks_both_the_live_log_and_object_keys(planted, tmp_path, monkeypatch, first):
    monkeypatch.setattr(live_log, "log_path", lambda bindings, attempt: tmp_path / f"{attempt}.log")
    head = str(planted[:16])  # a decoy form (the prefix) registered by the user as well
    decoys = honeytokens.mask_values()
    assert head in decoys
    values = secrets.merged((head,), decoys) if first else secrets.merged(decoys, (head,))
    assert live_log.for_attempt("claude_cli", {"x": 1}, "A1", values).secrets == (head,)
    stored = WorkflowRepository(Database(tmp_path / "state.db"), secrets=values)._json({"evidence": {head: "seen"}})
    assert head not in stored and scan(stored.encode()) is None
    assert secrets.merged(("a", "b"), ("b", "c")) == ("a", "b", "c")


def test_a_running_project_joins_its_lists_keeping_registered_values():
    sources = {name: Path(f"agent_dev/adapters/{name}.py").read_text() for name in
               ("workflow_runtime", "publishing", "drift_check", "source_jobs")}
    assert not [name for name, text in sources.items() if "set(require_readable" in text or "| pinned" in text]
    assert all("merged(" in text for text in sources.values())


def test_stored_work_never_keeps_a_decoy_value_and_approvals_hold(planted, runtime):  # noqa: F811
    forms = [planted, ht.token_forms(planted)[2], planted[:16]]
    prepare(runtime, graph(), metadata={"description": "read " + " ".join(forms)})  # snapshot: digests agree
    runtime.store.event("DAG", "FindingDetected", {"gate_output_tail": "failed: " + planted})
    runtime.store.event("DAG", "WorkflowRoleResult", {"result": {"root_cause": "hook said " + planted}})
    runtime.store.event("DAG", "FindingDetected", {"evidence": {planted: "seen", "x" + planted: "also"}})
    data = Path(runtime.store.db.path).read_bytes()
    assert scan(data) is None and b"****" in data


def test_a_task_title_is_stored_masked(planted, tmp_path):
    repository = WorkflowRepository(Database(tmp_path / "state.db"), secrets=secrets.registered_secrets(tmp_path))
    repository.register_project("P", "Project", {})
    repository.design("P", "D", "## Scope\nS\n## Acceptance\nA\n## Constraints\nC")
    repository.approve("design", "D", 1, "user")
    repository.create_plan("P", "PLAN", "D", 1, [{"id": "T", "title": "read " + planted}])
    repository.approve("plan", "PLAN", 1, "user")
    with sqlite3.connect(tmp_path / "state.db") as db:
        assert db.execute("SELECT title FROM tasks WHERE id='T'").fetchone()[0] == "read ****"
    assert scan((tmp_path / "state.db").read_bytes()) is None


def test_keys_that_mask_to_the_same_name_are_both_kept(planted):
    masked = redact({planted: 1, "****": 2, "x" + planted: 3}, honeytokens.mask_values())
    assert masked == {"****": 1, "*****": 2, "x****": 3}
    assert redact(masked, honeytokens.mask_values()) == masked  # masking again changes nothing
    with_short = (*honeytokens.mask_values(), "2")  # a short registered value
    once = redact({planted: "first", "****": "second"}, with_short)
    assert set(once) == {"****", "*****"} and redact(once, with_short) == once


def test_registered_values_never_mask_the_field_names(planted):
    assert redact({"id": "T", "title": "an id"}, ("id",)) == {"id": "T", "title": "an ****"}


def test_a_backup_of_masked_work_is_clean_and_so_is_its_restore(planted, tmp_path):
    root = tmp_path / "project"
    initialize(root, name="미끼")
    store = WorkflowRuntime(root).store
    store.event("T", "FindingDetected", {"gate_output_tail": "failed: " + planted})
    archive = tmp_path / "bundle.zip"
    result = backup.create_bundle(root, archive)
    assert result["decoy_check"] == "clean" and "warning" not in result
    with ZipFile(archive) as bundle:
        assert all(scan(bundle.read(name)) is None for name in bundle.namelist())
    restored = tmp_path / "restored"
    backup.restore_bundle(archive, restored)
    assert all(scan(path.read_bytes()) is None for path in restored.rglob("*") if path.is_file())


def test_a_backup_warns_about_a_decoy_value_stored_before_masking_and_is_still_made(planted, tmp_path):
    root = tmp_path / "project"
    initialize(root, name="미끼")
    path = WorkflowRuntime(root).store.db.path
    WorkflowRepository(Database(path), secrets=()).event("T", "FindingDetected", {"tail": "old " + planted})
    archive = tmp_path / "bundle.zip"
    result = backup.create_bundle(root, archive)
    assert archive.exists() and result["decoy_check"] == "found" and result["warning"] == ht.BACKUP_FOUND
    with sqlite3.connect(path) as db:  # the value is there, the backup said so instead of refusing
        assert any(planted in str(row) for row in db.execute("SELECT payload_json FROM events"))


def test_the_backup_warning_names_no_internal_task_number():
    assert "미끼 값 감지가 생기기 전에 저장한 기록" in ht.BACKUP_FOUND
    assert re.search(r"[A-Z]-\d", ht.BACKUP_FOUND) is None


@pytest.mark.parametrize("state", [{"readable": False}, {"enabled": False}])
def test_a_backup_says_when_it_could_not_check(planted, tmp_path, monkeypatch, state):
    root = tmp_path / "project"
    initialize(root, name="미끼")
    monkeypatch.setattr(honeytokens, "status", lambda: {"exists": True, "readable": True, "enabled": True, **state})
    result = backup.create_bundle(root, tmp_path / "bundle.zip")
    assert result["decoy_check"] == "unchecked" and result["warning"] == ht.BACKUP_UNCHECKED


@pytest.mark.honeytoken_state
def test_a_backup_without_any_decoy_says_nothing(tmp_path):
    root = tmp_path / "project"
    initialize(root, name="미끼")
    result = backup.create_bundle(root, tmp_path / "bundle.zip")
    assert "decoy_check" not in result and "warning" not in result


def test_the_mask_list_reads_the_decoy_record_once_while_it_is_unchanged(planted, tmp_path, monkeypatch):
    honeytokens._cache.clear()
    reads = []
    real = honeytokens._read_registry
    monkeypatch.setattr(honeytokens, "_read_registry", lambda paths: reads.append(1) or real(paths))
    for _ in range(100):
        secrets.redaction(tmp_path)
    assert len(reads) == 1


@pytest.mark.parametrize(
    "filler",
    [
        "log line with \\u0041 escapes and words ",
        '"\\u0041" ',  # many short escaped JSON strings
        '"\\u0041bcdefghijklmnopqrstuvwxyz0123456789ABCDEFGHIJKLMNOP" ',  # long ones
    ],
)
def test_masking_with_nine_generations_stays_within_its_budget(planted, filler, time_budget):
    for _ in range(8):
        honeytokens.rotate()
    masks = honeytokens.mask_values()
    assert len(masks) >= 9 * 4 * 9 - 9  # every form of every token of nine generations
    text = (filler * (64 * 1024 // len(filler) + 1))[: 64 * 1024 - len(planted)] + planted
    assert len(text) == 64 * 1024
    best = min(_timed(redact, text, masks) for _ in range(5))
    assert best <= time_budget(0.05 * 2)  # plan ⑪: 50ms (measured 34~53ms); twice that on a busy runner


def _timed(function, *args):
    started = time.process_time()
    assert "****" in function(*args)
    return time.process_time() - started


def test_checking_a_value_full_of_decoys_keeps_only_the_first_match(planted, monkeypatch):
    scanner = honeytokens.scanner()
    forms = ht.token_forms(planted)
    data = b"".join(b"x" * n + form.encode() for n, form in enumerate(forms * 40))
    first = scanner.spans(data)[0][2]
    monkeypatch.setattr(ht.Scanner, "spans", lambda self, data: pytest.fail("every match collected"))
    assert scanner.check(data) == first and scanner.check(data.decode()) == first
    assert scanner.check(b"x" * 4096) is None


def test_the_shortest_value_spelled_with_an_escape_in_a_json_string_is_masked(planted):
    masks = honeytokens.mask_values()
    shortest = min(masks, key=len)
    literal = f'"\\u{ord(shortest[0]):04x}{shortest[1:]}"'  # decodes to exactly the value
    masked = redact("got " + literal + " and " + literal[:-2] + '"', masks)
    assert not holds_value(masked, masks) and masked.endswith(literal[:-2] + '"')
