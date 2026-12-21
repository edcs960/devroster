"""T-107 D15·D18 (S11): DevRoster's own gate evidence is shown in Korean, while a failure's repeat
key is still computed from the English it wrote before, so a key stored before the upgrade matches
and the streak, the note and the stop come at the same retry."""

import json

import pytest
from test_failure_repeat import Writer, checks, prepare

from agent_dev.domain import failure_repeat as F
from agent_dev.domain import test_evidence as T

pytest_plugins = ["test_workflow_runtime"]

# Each point that writes fixed evidence -> (evidence ID, the English it wrote before T-107, its
# evidence key as the code before T-107 computed it). Copied from that code, never derived from
# LEGACY_EVIDENCE: a change to the table fails here.
POINTS = {
    "verification timeout": ("timeout", "Verification timeout.", "4d2def1d6a3e2e1713d251484658813075ceea2306d92fcacd22e3a84468eef0"),
    "verification unavailable": ("unavailable", "Verification executable unavailable.", "b7bbad5816ae0c0ae65b097e267db93405becec9c18ecc7ddd986b42794ad536"),
    "verification truncated": ("output_truncated", "[Output truncated; last 12000 bytes retained.]", "9d1a3e0aa6c6db052c8fad562d4d111752e4e38ea42466223a6e2d849d21904a"),
    "verification limit": ("output_limit", "Verification output limit exceeded (2000000 bytes).", "6d33312680ae307f16bd051f0b3f01f5b184bf26f2ebb30389d1e342c5e6a8c3"),
    "verification cleanup": ("cleanup_unproven", "Verification process cleanup could not be proven.", "bd40e93ba352882266cb1b94805cd21bb395956514d67a9cbead949fce71ad91"),
    "verification source": ("source_changed", "Verification changed executable source.", "9f8b2e6c5070ac12a37e77eea15fe1c04b450ab126402964a5ab16cdaa77cb35"),
    "verification commit": ("commit_changed", "Verification changed Git revision.", "7491ca338bb3b1682fd3cfc3ebb78b535196f1c5b300243022a02e9970195387"),
    "node timeout": ("timeout", "Verification timeout.", "4d2def1d6a3e2e1713d251484658813075ceea2306d92fcacd22e3a84468eef0"),
    "node unavailable": ("unavailable", "Verification executable unavailable.", "b7bbad5816ae0c0ae65b097e267db93405becec9c18ecc7ddd986b42794ad536"),
    "node source": ("source_modified", "Verification modified executable source.", "8b5d8f60fc670961d6609a6d6166d4f6d0867554efef8cc76e03601809bc7ec8"),
    "node commit": ("commit_changed", "Verification changed Git revision.", "7491ca338bb3b1682fd3cfc3ebb78b535196f1c5b300243022a02e9970195387"),
}


def key(text):
    return F._key(text, (), F.GATE_TAIL, measure_bytes=True)


@pytest.mark.parametrize("point", sorted(POINTS))
def test_each_point_keeps_its_pre_upgrade_key(point, monkeypatch):
    evidence_id, english, expected = POINTS[point]
    assert T.LEGACY_EVIDENCE[evidence_id] == english and key(english) == expected
    # Whatever the Korean reads, the key of a row carrying the basis is the old one.
    monkeypatch.setitem(T.EVIDENCE_TEXT, evidence_id, "아무 문구")
    row = {"gate": "unit", "passed": False, "exit_code": 127, "evidence": T.EVIDENCE_TEXT[evidence_id]}
    assert F.gate_items([row], (), basis={0: english}) == [("unit", 127, expected)]
    assert T.EVIDENCE_TEXT[evidence_id] != english


@pytest.mark.parametrize("code, evidence_id", [(127, "unavailable"), (None, "source_modified"), (None, "commit_changed")])
def test_a_stored_english_streak_continues_after_the_upgrade(code, evidence_id):
    english = T.LEGACY_EVIDENCE[evidence_id]
    before = F.failure_key([("unit", code, key(english))])  # what the code before T-107 stored
    kept, verdicts = None, []
    for attempt in range(5):  # same_failure_limit 5: the old streak counts on
        row = {"gate": "unit", "passed": False, "exit_code": code, "evidence": T.EVIDENCE_TEXT[evidence_id]}
        items = F.gate_items([row], (), basis={0: english}) if attempt else [("unit", code, key(english))]
        guard = F.decide(kept, "fp", "verify", items, f"source {attempt}", 5)
        assert F.failure_key(items) == before
        kept, verdicts = guard["state"], [*verdicts, guard["verdict"]]
    assert verdicts == ["retry", "retry", "retry", "retry", "note"]


def test_a_timeout_stays_uncomparable():
    row = {"gate": "unit", "passed": False, "exit_code": 124, "evidence": T.EVIDENCE_TEXT["timeout"]}
    items = F.gate_items([row], (), basis={0: T.LEGACY_EVIDENCE["timeout"]})
    assert F.failure_key(items).startswith(F.UNCOMPARABLE)


@pytest.mark.parametrize("shown, basis", [("가" * 5000, "Verification timeout."), ("짧음", "x" * 12000)])
def test_the_basis_is_measured_before_the_cut(shown, basis):
    # Korean evidence over the cut (15,000 bytes) with a short basis, and the reverse: the key is
    # always the basis's own, the cut decided on it.
    row = {"gate": "unit", "passed": False, "exit_code": 1, "evidence": shown}
    assert F.gate_items([row], (), basis={0: basis}) == [("unit", 1, key(basis))]
    assert key(basis) != key(shown)


def test_ordinary_output_is_keyed_as_it_is():
    # No basis: a check's own output that happens to print DevRoster's sentence (Korean or the old
    # English) is hashed as printed, never merged with that fixed evidence or with other output.
    for sentence in (T.EVIDENCE_TEXT["unavailable"], T.LEGACY_EVIDENCE["unavailable"]):
        printed = f"E assert total == 3\n{sentence}"
        row = {"gate": "unit", "passed": False, "exit_code": 1, "evidence": printed}
        [(_, _, got)] = F.gate_items([row], ())
        assert got == key(printed) and got != key("E assert total == 3") and got != key(sentence)
    korean, english = (f"E assert total == 3\n{t}" for t in (T.EVIDENCE_TEXT["unavailable"], T.LEGACY_EVIDENCE["unavailable"]))
    assert key(korean) != key(english)  # never translated back while normalizing


@pytest.mark.parametrize("secret", ["", "unavailable"])
def test_the_real_dag_keys_a_missing_gate_tool_by_its_old_english(runtime, tmp_path, monkeypatch, secret):
    # catalog -> DAG -> finding: a gate whose program is missing (127) is shown in Korean, and the
    # finding stores the key the code before T-107 stored, so its streak goes on. That code masked
    # the fixed sentence with the project's secrets before keying it: a secret inside it counts.
    from agent_dev.adapters import gate_sandbox
    from agent_dev.domain.content import redact

    missing = str(tmp_path / "missing-tool")
    real_wrap, refused = gate_sandbox.wrap, []

    def wrap(command, spec, **kwargs):
        # Without an isolation tool (Windows, Linux without bubblewrap) a missing program comes back
        # from the supervisor as 127 with no output; pin the catalog's own OSError path everywhere.
        if list(command)[:1] == [missing]:
            refused.append(missing)
            raise FileNotFoundError(missing)
        return real_wrap(command, spec, **kwargs)

    monkeypatch.setattr(gate_sandbox, "wrap", wrap)
    prepare(runtime, "", max_reentries=4, command=[missing], limit=3)
    runtime.store.secrets = (secret,) if secret else ()
    english = "Verification executable unavailable."
    expected = key(redact(english, runtime.store.secrets)) if secret else POINTS["node unavailable"][2]
    assert (expected != POINTS["node unavailable"][2]) == bool(secret)
    runner = Writer()
    result = runtime.execute("DAG", "run", runner=runner)
    assert result["state"] == "blocked" and result["reason"] == "REPEATED_FAILURE"
    assert [c["verdict"] for c in checks(runtime)] == ["retry", "retry", "note", "stop"]
    finding = json.loads(runtime.store.db.rows("SELECT evidence FROM findings WHERE task_id='DAG'")[0]["evidence"])
    assert finding["evidence"] == F.failure_key([("unit", 127, expected)])
    events = runtime.store.db.rows(
        "SELECT payload_json FROM events WHERE aggregate_id='DAG' AND kind='WorkflowVerificationFinished'")
    gates = [g for e in events for g in json.loads(e["payload_json"])["gates"]]
    assert gates and all(g["evidence"] == T.EVIDENCE_TEXT["unavailable"] for g in gates)
    assert all("repeat_basis" not in json.loads(e["payload_json"]) for e in events)
    assert len(refused) == 4  # every run took the catalog's OSError path


def test_the_real_dag_keys_a_gate_that_changed_the_source_by_its_old_english(runtime):
    # A gate that rewrites the source: its own row passes, the source_unchanged row DevRoster adds
    # fails, shown in Korean and keyed by the old "modified executable source" text.
    prepare(runtime, "open('source.txt', 'a').write('gate')", max_reentries=4, limit=3)
    result = runtime.execute("DAG", "run", runner=Writer())
    assert result["state"] == "blocked"
    finding = json.loads(runtime.store.db.rows("SELECT evidence FROM findings WHERE task_id='DAG'")[0]["evidence"])
    assert finding["evidence"] == F.failure_key([("source_unchanged", None, POINTS["node source"][2])])
    events = runtime.store.db.rows(
        "SELECT payload_json FROM events WHERE aggregate_id='DAG' AND kind='WorkflowVerificationFinished'")
    rows = [g for e in events for g in json.loads(e["payload_json"])["gates"] if g["gate"] == "source_unchanged"]
    assert rows and all(g["evidence"] == T.EVIDENCE_TEXT["source_modified"] for g in rows)
