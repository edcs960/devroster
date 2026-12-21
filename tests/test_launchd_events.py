"""Merging, reading back and trimming the launchd override event record (T-197 (A), domain.launchd_events)."""

from __future__ import annotations

import copy
import json
import time

import pytest

from agent_dev.domain import launchd_events as le
from agent_dev.domain import launchd_overrides as lo
from agent_dev.domain import launchd_text as lt

EPOCH = "0123456789abcdef"
ID = lo.label_id(b"com.example.alpha")
OBS = "ab" * 16


def change(start: float, end: float, *, grade: str = "notice", phase: str = "running", verified: bool = True,
           kinds: tuple[str, ...] = ("gate",), before: str = "enabled", after: str = "disabled", **extra) -> dict:
    return {"type": "change", "label_id": ID, "label": "com.example.alpha", "before": before, "after": after,
            "ambiguous": False, "verified": verified, "plist_read": True, "from": start, "to": end, "gap": False,
            "domains": ["gui", "user"], "phase": phase, "kinds": list(kinds), "grade": grade, **extra}


def status(name: str, at: float, *, digest: str = "", grade: str = "notice", reason: str = "exec") -> dict:
    return {"type": "status", "grade": grade, "status": name, "reason": reason, "digest": digest, "counts": {},
            "domains": ["gui"], "first": at, "last": at}


def test_two_observers_of_one_change_make_one_event_with_the_intersection():
    record = le.empty(EPOCH)
    first = le.merge(record, [change(0.0, 10.0)], 0, 100.0)
    again = le.merge(record, [change(5.0, 15.0, kinds=("cli",), verified=False)], 0, 101.0)
    assert [e["seq"] for e in first] == [1] and again == []
    [event] = record["events"]
    assert (event["from"], event["to"], event["observers"], event["kinds"]) == (5.0, 10.0, 2, ["cli", "gate"])
    assert event["verified"] and record["next_seq"] == 2


def test_the_most_overlapping_event_is_chosen_and_a_separate_interval_is_a_new_event():
    record = le.empty(EPOCH)
    le.merge(record, [change(0.0, 10.0)], 0, 100.0)
    le.merge(record, [change(20.0, 30.0)], 0, 100.0)
    le.merge(record, [change(8.0, 25.0)], 0, 100.0)
    spans = sorted((e["from"], e["to"], e["observers"]) for e in record["events"])
    assert spans == [(0.0, 10.0, 1), (20.0, 25.0, 2)]


def test_a_change_older_than_a_day_is_not_merged_into():
    record = le.empty(EPOCH)
    le.merge(record, [change(0.0, 10.0)], 0, 100.0)
    le.merge(record, [change(5.0, 10.0)], 0, 100.0 + le.DAY + 1)
    assert len(record["events"]) == 2


def test_a_backwards_wall_clock_is_clamped_not_dropped():
    record = le.empty(EPOCH)
    le.merge(record, [change(50.0, 40.0)], 0, 100.0)
    assert (record["events"][0]["from"], record["events"][0]["to"]) == (40.0, 40.0)


def test_a_raised_grade_or_a_notice_on_a_seen_event_gets_a_new_number():
    record = le.empty(EPOCH)
    le.merge(record, [change(0.0, 10.0, grade="record", phase="grace")], 0, 100.0)
    raised = le.merge(record, [change(5.0, 10.0)], 0, 100.0)
    assert [(e["seq"], e["grade"], e["phase"]) for e in raised] == [(2, "notice", "running")]
    seen = le.merge(record, [change(6.0, 9.0)], 2, 100.0)
    assert [e["seq"] for e in seen] == [3] and len(record["events"]) == 1


def test_a_verification_alone_does_not_renumber():
    record = le.empty(EPOCH)
    le.merge(record, [change(0.0, 10.0, verified=False, obs=OBS)], 0, 100.0)
    out = le.merge(record, [change(0.0, 10.0, verified=True, recheck=True, obs=OBS)], 1, 105.0)
    [event] = record["events"]
    assert out == [] and event["verified"] and event["seq"] == 1 and event["observers"] == 1
    assert "recheck" not in event and "obs" not in event and event["observed"] == [OBS]
    assert le.merge(record, [change(50.0, 60.0, recheck=True, obs="cd" * 16)], 1, 105.0) == [] and len(record["events"]) == 1


def test_a_recheck_confirms_only_the_change_its_observation_went_into():
    # Review 5: the original [100,110] narrowed to [100,102] by another observer; a later
    # change [105,109] overlaps the recheck more but is another occurrence and stays unverified.
    record = le.empty(EPOCH)
    le.merge(record, [change(100.0, 110.0, verified=False, obs=OBS)], 0, 200.0)
    le.merge(record, [change(100.0, 102.0, verified=False)], 0, 201.0)
    le.merge(record, [change(105.0, 109.0, verified=False)], 0, 202.0)
    assert len(record["events"]) == 2
    le.merge(record, [change(100.0, 110.0, verified=True, recheck=True, obs=OBS)], 0, 203.0)
    first, second = record["events"]
    assert first["verified"] and not second["verified"]
    le.merge(record, [change(100.0, 110.0, verified=True, recheck=True)], 0, 204.0)  # no id: nothing
    assert not record["events"][1]["verified"]


def test_unknown_fields_are_dropped_when_read_back_and_handed_over():
    record = le.empty(EPOCH)
    le.merge(record, [change(0.0, 10.0)], 0, 1.0)
    record["events"][0]["unused"] = "x\ud800"
    checked, dropped = le.check_record(record)
    assert dropped == 0 and checked is not None and "unused" not in checked["events"][0]
    le.size(checked)
    handed = le.clean_new({**change(0.0, 10.0, obs=OBS, recheck=True), "unused": "x\ud800"})
    assert handed is not None and "unused" not in handed and handed["obs"] == OBS
    assert le.clean_new({**status("conflict", 1.0), "recheck": True}) is None
    assert le.clean_new(change(0.0, 10.0, obs="nothex")) is None


def test_status_with_a_digest_is_kept_once_forever_and_without_continues_for_ten_minutes():
    record = le.empty(EPOCH)
    digest = "ab" * 16
    assert len(le.merge(record, [status("partial", 0.0, digest=digest, reason="malformed")], 0, 0.0)) == 1
    assert le.merge(record, [status("partial", 9e6, digest=digest, reason="malformed")], 1, 9e6) == []
    assert len(record["events"]) == 1 and record["events"][0]["last"] == 9e6
    le.merge(record, [status("none", 100.0)], 0, 100.0)
    le.merge(record, [status("none", 650.0)], 0, 650.0)
    assert [e["last"] for e in record["events"] if e["status"] == "none"] == [650.0]
    late = le.merge(record, [status("none", 2000.0)], 0, 2000.0)
    assert late == [] and [e["grade"] for e in record["events"] if e["status"] == "none"] == ["notice", "record"]


def test_unseen_is_oldest_first_within_thirty_days():
    record = le.empty(EPOCH)
    le.merge(record, [change(0.0, 1.0, before="disabled", after="enabled")], 0, 0.0)
    le.merge(record, [change(0.0, 1.0)], 0, 40 * le.DAY)
    le.merge(record, [change(0.0, 1.0, grade="record", before="none")], 0, 40 * le.DAY)
    le.merge(record, [status("none", 40 * le.DAY)], 0, 40 * le.DAY)
    assert [e["seq"] for e in le.unseen(record, 0, 41 * le.DAY)] == [2, 4]
    assert [e["seq"] for e in le.unseen(record, 2, 41 * le.DAY)] == [4]


def test_trim_keeps_unseen_notices_and_reports_the_hard_cap():
    record = le.empty(EPOCH)
    for i in range(300):
        le.merge(record, [change(i * 100.0, i * 100.0 + 1, grade="record" if i % 2 else "notice",
                                 before="none" if i % 3 else "enabled")], 0, i * 100.0 + 2)
    le.trim(record, 0, 400 * 100.0)
    notices = [e for e in record["events"] if e["grade"] == "notice"]
    assert len(notices) == 150 and len(record["events"]) == 150 + 150  # 150 records fit in 200
    le.trim(record, 299, 400 * 100.0)
    assert len(record["events"]) == le.KEEP_SEEN
    old = le.empty(EPOCH)
    le.merge(old, [change(0.0, 1.0, grade="record")], 0, 0.0)
    le.trim(old, 0, (le.KEEP_DAYS + 1) * le.DAY)
    assert old["events"] == []


def test_trim_hard_cap_drops_the_oldest_unseen_and_leaves_a_notice(monkeypatch):
    monkeypatch.setattr(le, "HARD_COUNT", 5)
    record = le.empty(EPOCH)
    for i in range(8):
        le.merge(record, [change(i * 100.0, i * 100.0 + 1)], 0, i * 100.0 + 2)
    le.trim(record, 0, 1000.0)
    assert [e["seq"] for e in record["events"]] == [5, 6, 7, 8, 9]
    note = record["events"][-1]
    assert (note["status"], note["grade"], note["counts"]) == ("record_trimmed", "notice", {"trimmed": 4})


def stored() -> dict:
    record = le.empty(EPOCH)
    le.merge(record, [change(0.0, 1.0)], 0, 2.0)
    le.merge(record, [status("partial", 3.0, digest="cd" * 16, reason="malformed")], 0, 3.0)
    le.merge(record, [{"type": "ambiguous", "label_id": ID, "label": None, "values_before": ["enabled"],
                       "values_after": ["disabled", "enabled"], "plist_value": None, "from": 0.0, "to": 1.0,
                       "gap": False, "domains": ["gui"], "phase": "grace", "kinds": [], "grade": "notice"}], 0, 4.0)
    le.merge(record, [{"type": "flood", "count": 30, "label_ids": [ID] * 20, "digest": "ef" * 16, "from": 0.0,
                       "to": 1.0, "gap": True, "domains": ["user"], "phase": "running", "kinds": ["mcp"],
                       "grade": "notice"}], 0, 5.0)
    return json.loads(json.dumps(record))


def test_a_stored_record_reads_back_whole():
    record = stored()
    checked, dropped = le.check_record(copy.deepcopy(record))
    assert dropped == 0 and checked == record
    assert checked["events"][0]["superseded"] is True  # the later mark survives a save and a read (review b-20)


@pytest.mark.parametrize("damage", [
    lambda e: e.update(type="other"), lambda e: e.update(grade="loud"), lambda e: e.update(seq=-1),
    lambda e: e.update(seq=True), lambda e: e.update(domains=["gui", "user", "gui"]),
    lambda e: e.update(label="has space"), lambda e: e.update(label_id="XYZ"), lambda e: e.update(before="on"),
    lambda e: e.update(kinds=["evil"]), lambda e: e.update(phase="later"), lambda e: e.update(verified="yes"),
    lambda e: e.update(observers=1.5), lambda e: e.pop("to"),
    lambda e: e.update(label="com.example.alphb"),  # a name that is not its label_id: no command to another service
    lambda e: e.update(to=10**400), lambda e: e.update(to=1e100), lambda e: e.update(recorded=-1.0),
    lambda e: e.update(superseded="yes"), lambda e: e.update(superseded=1),
])
def test_an_event_that_does_not_fit_is_dropped_and_counted(damage):
    record = stored()
    damage(record["events"][0])
    checked, dropped = le.check_record(record)
    assert checked is not None and dropped == 1 and len(checked["events"]) == 3


def test_duplicate_numbers_are_dropped_and_next_seq_moves_past_every_number():
    record = stored()
    record["events"][1]["seq"] = 1
    record["next_seq"] = 1
    checked, dropped = le.check_record(record)
    assert checked is not None and dropped == 1 and checked["next_seq"] == 5


@pytest.mark.parametrize("data", [None, [], {"version": 2, "epoch": EPOCH, "next_seq": 1, "events": []},
                                  {"version": 1, "epoch": "short", "next_seq": 1, "events": []},
                                  {"version": 1, "epoch": EPOCH, "next_seq": -1, "events": []},
                                  {"version": 1, "epoch": EPOCH, "next_seq": 1, "events": {}}])
def test_a_broken_frame_is_none(data):
    assert le.check_record(data) == (None, 0)


def test_a_lowered_repeating_status_is_not_raised_again():
    record = le.empty(EPOCH)
    numbered = []
    for at in (0.0, 1200.0, 1500.0, 3000.0, 3300.0):
        numbered += le.merge(record, [status("none", at)], 0, at)
    assert [e["seq"] for e in numbered] == [1]


def test_the_most_overlapping_event_wins_even_when_it_is_not_the_latest():
    record = le.empty(EPOCH)
    le.merge(record, [change(0.0, 100.0)], 0, 300.0)
    le.merge(record, [change(200.0, 300.0)], 0, 300.0)
    le.merge(record, [change(10.0, 220.0)], 0, 300.0)  # overlaps the first by 90, the latest by 20
    assert [(e["seq"], e["from"], e["to"], e["observers"]) for e in record["events"]] == [
        (1, 10.0, 100.0, 2), (2, 200.0, 300.0, 1)]


def test_a_record_at_the_hard_cap_stays_readable_in_its_stored_form():
    record = le.empty(EPOCH)
    values = ["disabled"] * lo.AMBIGUOUS_MOST
    for i in range(1200):
        le.merge(record, [{"type": "ambiguous", "label_id": lo.label_id(b"n%d" % i), "label": None,
                           "values_before": values, "values_after": values[:-1] + ["enabled"], "plist_value": None,
                           "from": float(i), "to": float(i + 1), "gap": False, "domains": ["gui", "user"],
                           "phase": "running", "kinds": list(le.KINDS), "grade": "notice"}], 0, float(i + 2))
    le.trim(record, 0, 2000.0)
    assert le.size(record) <= le.HARD_BYTES
    stored = json.dumps(record, ensure_ascii=False, separators=(",", ":"))
    checked, dropped = le.check_record(json.loads(stored))
    assert dropped == 0 and checked is not None and len(checked["events"]) == len(record["events"])
    note = record["events"][-1]
    assert note["status"] == "record_trimmed" and note["counts"]["trimmed"] > 0
    le.trim(record, 0, 2001.0)
    assert [e["status"] for e in record["events"] if e["type"] == "status"] == ["record_trimmed"]


def test_trim_drops_confirmed_changes_last(monkeypatch):
    monkeypatch.setattr(le, "HARD_COUNT", 3)
    record = le.empty(EPOCH)
    le.merge(record, [change(0.0, 1.0)], 0, 2.0)  # confirmed, oldest
    for i in range(1, 5):
        le.merge(record, [change(i * 100.0, i * 100.0 + 1, verified=False, before="none")], 0, i * 100.0 + 2)
    le.trim(record, 0, 1000.0)
    assert record["events"][0]["seq"] == 1 and record["events"][0]["verified"]


def test_infinite_numbers_do_not_read_back():
    record = stored()
    record["events"][0]["to"] = float("inf")
    assert le.check_record(json.loads(json.dumps(record)))[1] == 1



def test_ambiguous_in_any_observation_stays_ambiguous_and_a_before_must_be_confirmed_in_all():
    record = le.empty(EPOCH)
    le.merge(record, [change(0.0, 2.0, before_confirmed=True)], 0, 3.0)
    le.merge(record, [change(1.0, 2.0, ambiguous=True, before_confirmed=False)], 0, 3.0)
    [event] = record["events"]
    assert event["ambiguous"] and not event["before_confirmed"]


def test_a_seen_status_that_occurs_again_gets_a_new_number_unless_it_repeats_daily():
    record = le.empty(EPOCH)
    [first] = le.merge(record, [status("conflict", 10.0)], 0, 10.0)
    assert le.merge(record, [status("conflict", 100.0)], first["seq"], 100.0) == [first]  # seen, then again
    assert first["seq"] == 2
    flaky = le.empty(EPOCH)
    [one] = le.merge(flaky, [status("none", 10.0)], 0, 10.0)
    assert le.merge(flaky, [status("none", 100.0)], one["seq"], 100.0) == []



def test_the_hard_cap_leaves_room_for_the_trim_note_to_grow(monkeypatch):
    record = le.empty(EPOCH)
    for i in range(40):
        le.merge(record, [change(float(i), float(i) + 0.5, before="none" if i % 2 else "enabled")], 0, float(i) + 1)
    monkeypatch.setattr(le, "HARD_BYTES", le.size(record) - 100)
    made = le.trim(record, 0, 100.0)
    assert [e["status"] for e in made] == ["record_trimmed"]
    for _ in range(3):
        le.trim(record, 0, 100.0)
        assert le.size(record) <= le.HARD_BYTES



def test_a_late_status_far_before_the_stored_one_is_a_new_event():
    record = le.empty(EPOCH)
    [late] = le.merge(record, [status("conflict", 5000.0)], 0, 5000.0)
    le.merge(record, [status("conflict", 1000.0)], late["seq"], 5001.0)
    assert len(record["events"]) == 2 and late["first"] == 5000.0


def test_a_trim_note_without_its_count_does_not_read_back():
    record = le.empty(EPOCH)
    le.merge(record, [status("record_trimmed", 1.0, reason="")], 0, 1.0)
    assert le.check_record(json.loads(json.dumps(record)))[1] == 1


def test_a_status_stored_late_does_not_hide_the_one_it_continues():
    record = le.empty(EPOCH)
    le.merge(record, [status("conflict", 1000.0)], 0, 1000.0)
    le.merge(record, [status("conflict", 0.0)], 0, 1001.0)
    le.merge(record, [status("conflict", 1005.0)], 0, 1005.0)
    assert sorted(e["first"] for e in record["events"]) == [0.0, 1000.0]


@pytest.mark.parametrize("counts", [{"x\ud800": 1}, {"y" * 2000: 1}, {"unknown_name": 1}])
def test_status_counts_with_unknown_names_do_not_read_back(counts):
    record = le.empty(EPOCH)
    le.merge(record, [status("partial", 1.0)], 0, 1.0)
    record["events"][0]["counts"] = {"malformed": 1}
    assert le.check_record(copy.deepcopy(record))[1] == 0
    record["events"][0]["counts"] = counts
    checked, dropped = le.check_record(record)
    assert dropped == 1 and checked is not None and checked["events"] == []


def test_numbers_past_the_integer_cap_do_not_read_back():
    record = le.empty(EPOCH)
    le.merge(record, [status("partial", 1.0)], 0, 1.0)
    record["events"][0]["counts"] = {"malformed": 10**4000}
    assert le.check_record(copy.deepcopy(record))[1] == 1
    record["events"][0]["counts"] = {"malformed": 1}
    record["next_seq"] = 10**4000
    assert le.check_record(record)[0] is None


def test_trim_also_drops_seen_events_when_unseen_ones_are_not_enough(monkeypatch):
    record = le.empty(EPOCH)
    for i in range(60):
        le.merge(record, [status("conflict", float(i) * 1000.0, grade="record")], 0, float(i) * 1000.0)
    monkeypatch.setattr(le, "HARD_BYTES", le.size(record) // 2)
    le.trim(record, 0, 60_000.0)
    assert le.size(record) <= le.HARD_BYTES


def test_an_observation_already_merged_is_not_merged_again():
    # Review 7: a handoff's owner saved its pending events and stopped before clearing them; a
    # collector bringing the same observations after the user saw them makes no new notice.
    record = le.empty(EPOCH)
    [first] = le.merge(record, [change(0.0, 10.0, obs=OBS), {**status("conflict", 5.0), "obs": "cd" * 16}], 0, 100.0)[:1]
    again = le.merge(record, [change(0.0, 10.0, obs=OBS), {**status("conflict", 5.0), "obs": "cd" * 16}], 2, 101.0)
    assert again == [] and [e["seq"] for e in record["events"]] == [1, 2] and record["events"][0]["observers"] == 1
    assert first["observed"] == [OBS]


def test_a_status_with_a_digest_merges_whichever_domains_showed_it():
    record = le.empty(EPOCH)
    digest = "ef" * 16
    both = {**status("partial", 0.0, digest=digest, reason="malformed"), "domains": ["gui", "user"]}
    le.merge(record, [both], 0, 0.0)
    assert le.merge(record, [status("partial", 9000.0, digest=digest, reason="malformed")], 1, 9000.0) == []
    [event] = record["events"]
    assert event["domains"] == ["gui", "user"] and event["last"] == 9000.0


def test_a_change_without_domains_does_not_read_back_and_gets_no_command():
    record = le.empty(EPOCH)
    le.merge(record, [change(0.0, 10.0, before_confirmed=True)], 0, 1.0)
    record["events"][0]["domains"] = []
    assert le.check_record(copy.deepcopy(record))[1] == 1
    assert lt.warning({**record["events"][0], "grade": "notice"}, 501).command is None


def test_a_record_numbered_near_the_cap_is_worn():
    record = le.empty(EPOCH)
    record["next_seq"] = le.SEQ_MOST + 1
    assert le.worn(record) and not le.worn(le.empty(EPOCH))


def test_fold_turns_a_recheck_into_its_verified_original():
    original = change(0.0, 10.0, verified=False, obs=OBS)
    other = change(20.0, 30.0, verified=False, obs="cd" * 16)
    folded = le.fold([original, change(0.0, 10.0, verified=True, recheck=True, obs=OBS), other])
    assert [(e["obs"], e["verified"], e.get("recheck", False)) for e in folded] == [(OBS, True, False), ("cd" * 16, False, False)]
    assert original["verified"] is False  # the input is left as it was


def test_a_folded_recheck_confirms_the_observation_already_stored():
    record = le.empty(EPOCH)
    le.merge(record, [change(0.0, 10.0, verified=False, obs=OBS)], 0, 100.0)
    [folded] = le.fold([change(0.0, 10.0, verified=False, obs=OBS), change(0.0, 10.0, recheck=True, obs=OBS)])
    assert le.merge(record, [folded], 1, 101.0) == []
    [event] = record["events"]
    assert event["verified"] and event["observers"] == 1 and event["seq"] == 1


def test_numbers_start_at_one():
    record = le.empty(EPOCH)
    record["next_seq"] = 0
    assert le.check_record(copy.deepcopy(record))[0] is None
    le.merge(record, [change(0.0, 10.0)], 0, 1.0)
    record["next_seq"] = 5
    record["events"][0]["seq"] = 0
    assert le.check_record(record)[1] == 1


def test_trim_hard_cap_drops_seen_events_before_a_warned_record(monkeypatch):
    # Review 21: at the hard cap the oldest seen, unwarned events go before a warned record.
    monkeypatch.setattr(le, "HARD_COUNT", 5)
    record = le.empty(EPOCH)
    le.merge(record, [change(0.0, 1.0, grade="record", phase="outside", kinds=(), warn=True)], 0, 2.0)
    for i in range(1, 8):
        le.merge(record, [change(i * 100.0, i * 100.0 + 1)], 0, i * 100.0 + 2)
    le.trim(record, 8, 1000.0)  # every notice seen
    assert [e["seq"] for e in record["events"] if e.get("warn")] == [1]
    note = record["events"][-1]
    assert (note["status"], note["counts"]) == ("record_trimmed", {"trimmed": 4})


def test_trim_says_when_warned_records_past_the_newest_kept_are_cut(monkeypatch):
    # Review 21: warned disables cut for the count (not for age) never go unsaid.
    monkeypatch.setattr(le, "KEEP_SEEN", 3)
    record = le.empty(EPOCH)
    for i in range(5):
        le.merge(record, [change(i * 100.0, i * 100.0 + 1, grade="record", phase="outside", kinds=(), warn=True)],
                 0, i * 100.0 + 2)
    for i in range(5, 8):
        le.merge(record, [change(i * 100.0, i * 100.0 + 1)], 0, i * 100.0 + 2)
    made = le.trim(record, 8, 1000.0)
    assert [e["seq"] for e in record["events"] if e.get("warn")] == [3, 4, 5]
    assert [(e["status"], e["counts"]) for e in made] == [("record_trimmed", {"trimmed": 2, "warned": 2})]
    assert le.trim(record, 9, 1000.0) == []  # said once: nothing more was cut


def test_the_trim_notice_never_takes_the_record_past_the_count_cap(monkeypatch):
    # Review a2-13: a notice made only for cut warned disables is counted against the cap too.
    monkeypatch.setattr(le, "HARD_COUNT", 5)
    monkeypatch.setattr(le, "KEEP_SEEN", 2)
    record = le.empty(EPOCH)
    for i in range(5):  # three warned disables (the oldest cut for the count), two plain records
        le.merge(record, [change(i * 2 * le.DAY, i * 2 * le.DAY + 1, grade="record", warn=i < 3)], 0,
                 i * 2 * le.DAY + 2)
    le.merge(record, [change(11 * le.DAY, 11 * le.DAY + 1, before="none")], 0, 11 * le.DAY + 2)
    le.trim(record, 0, 12 * le.DAY)
    assert len(record["events"]) <= le.HARD_COUNT
    assert any(e["type"] == "status" and e["status"] == "record_trimmed" for e in record["events"])


def test_the_same_change_kept_twice_is_not_a_later_one():
    # Review b-17: watched and outside observations of one change are kept apart; the copy is no
    # later change, so the notice keeps its revert command. A change back after it is one.
    record = le.empty(EPOCH)
    le.merge(record, [change(100.0, 105.0)], 0, 106.0)
    le.merge(record, [change(50.0, 200.0, grade="record", phase="outside")], 0, 201.0)
    assert len(record["events"]) == 2
    [notice] = le.unseen(record, 0, 300.0)
    assert not notice.get("later")
    le.merge(record, [change(210.0, 215.0, grade="record", phase="outside", before="disabled", after="enabled")],
             0, 216.0)
    [notice] = le.unseen(record, 0, 300.0)
    assert notice["later"]


def test_a_change_made_again_stays_later_when_the_count_cuts_what_showed_it():
    # Reviews b-17, b-19: the count limit cut the later change, and the notice got its command
    # back. The mark is kept on the event itself.
    record = le.empty(EPOCH)
    le.merge(record, [change(100.0, 105.0)], 0, 106.0)
    le.merge(record, [change(110.0, 115.0, grade="record", phase="outside", before="disabled", after="enabled")],
             0, 116.0)
    for i in range(le.KEEP_SEEN + 5):
        le.merge(record, [{**change(200.0 + i, 201.0 + i, grade="record", phase="outside"), "label_id": f"{i:032x}"}],
                 0, 300.0 + i)
    le.trim(record, 0, 1000.0)
    assert [event["seq"] for event in record["events"] if event["label_id"] == ID] == [1]  # the later one cut
    [notice] = le.unseen(record, 0, 1000.0)
    assert notice["later"] and record["events"][0]["superseded"]


def test_a_seen_trim_notice_does_not_grow_unsaid(monkeypatch):
    # Review b-18: the next trim says what it cut in an unseen notice, never by adding it to a seen
    # one (that one made a change ``later``: the change keeps that mark).
    monkeypatch.setattr(le, "KEEP_SEEN", 3)
    record = le.empty(EPOCH)

    def warned(i: int, at: float) -> dict:
        return {**change(at, at + 1, grade="record", phase="outside", after="disabled", before="none", warn=True),
                "label_id": f"{i:032x}"}
    for i in range(7):  # 3 newest warned kept, 3 more in the seen room: one cut for the count
        le.merge(record, [warned(i, 10.0 * i)], 0, 10.0 * i + 2)
    [note] = le.trim(record, 0, 1000.0)
    le.merge(record, [change(50.0, 2000.0, phase="outside")], note["seq"], 2001.0)
    [later] = le.unseen(record, note["seq"], 2002.0)
    assert later["later"]
    for i in range(5, 11):
        le.merge(record, [warned(i, 2100.0 + i)], note["seq"], 2200.0 + i)
    made = le.trim(record, note["seq"], 3200.0)
    assert [event["status"] for event in made] == ["record_trimmed"] and made[0]["seq"] > note["seq"]
    assert all(event["counts"] == note["counts"] for event in record["events"] if event["seq"] == note["seq"])
    assert le.unseen(record, note["seq"], 3201.0)[0]["later"]


def test_a_seen_change_that_comes_back_keeps_its_later_mark():
    # Review b-19: A→B, B→A, A→B, all seen; what showed the first one later is cut for the count;
    # a late copy of the first brings it back with a new number. It is still later.
    record = le.empty(EPOCH)
    le.merge(record, [change(100.0, 105.0)], 0, 106.0)
    le.merge(record, [change(110.0, 115.0, before="disabled", after="enabled")], 0, 116.0)
    le.merge(record, [change(120.0, 125.0)], 0, 126.0)
    through = record["next_seq"] - 1
    [again] = le.merge(record, [change(100.5, 104.5, kinds=("cli",))], through, 200.0)  # seen: a new number
    through = again["seq"]
    for i in range(le.KEEP_SEEN - 1):  # the newest 200 seen: the first change and these
        le.merge(record, [{**change(200.0 + i, 201.0 + i, grade="record", phase="outside"), "label_id": f"{i:032x}"}],
                 through, 300.0 + i)
        le.trim(record, through, 300.0 + i)
    assert [event["to"] for event in record["events"] if event["label_id"] == ID] == [104.5]
    [back] = le.merge(record, [change(101.0, 104.0, kinds=("hook",))], through, 1000.0)
    [notice] = le.unseen(record, through, 1001.0)
    assert notice["seq"] == back["seq"] and notice["later"]


def test_a_reset_record_makes_every_earlier_change_later():
    # Review b-19: a record set aside as unreadable may have held a later change of any name.
    record = le.empty(EPOCH)
    le.merge(record, [status("record_reset", 500.0, grade="record"), change(100.0, 105.0)], 0, 501.0)
    [notice] = [event for event in le.unseen(record, 0, 600.0) if event["type"] == "change"]
    assert notice["later"]


def test_the_later_check_keeps_up_with_a_full_record_of_one_name():
    # Review b-19: one name changed back and forth up to the hard count; the check stays linear.
    events = [{**change(float(i * 10), float(i * 10 + 5), before="enabled" if i % 2 else "disabled",
                        after="disabled" if i % 2 else "enabled"), "seq": i + 1, "recorded": 1000.0}
              for i in range(le.HARD_COUNT)]
    started = time.monotonic()
    found = le.unseen({"events": events}, 0, 1000.0)
    assert time.monotonic() - started < 0.5
    assert sum(1 for event in found if event.get("later")) == le.HARD_COUNT - 1
