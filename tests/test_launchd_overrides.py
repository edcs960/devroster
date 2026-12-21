"""launchd override output read as attacker-chosen input (T-197 (A), agent_dev.domain.launchd_overrides).

Fixtures follow the measured ``launchctl print-disabled`` shape (a leading empty line, a header
indented by one tab, entries by two, a closing ``\\t}`` and a final newline) with made-up names.
"""

from __future__ import annotations

import copy
import json
import plistlib

import pytest

from agent_dev.domain import launchd_overrides as lo
from agent_dev.domain import launchd_text as lt


def output(*entries: tuple[str | bytes, str], after: bytes = b"", lead: bytes = b"\n") -> bytes:
    lines = [lead + b"\tdisabled services = {"]
    for name, value in entries:
        raw = name.encode("utf-8") if isinstance(name, str) else name
        lines.append(b'\t\t"' + raw + b'" => ' + value.encode("ascii"))
    return b"\n".join([*lines, b"\t}"]) + b"\n" + after


def plist(**values: bool) -> lo.PlistRead | None:
    return lo.parse_plist(plistlib.dumps({key.replace("_", "."): value for key, value in values.items()}))


A, B = "com.example.alpha", "com.example.beta"


def test_measured_shape_reads_ok():
    read = lo.parse(output((A, "enabled"), (B, "disabled")))
    assert read.state == lo.OK and read.good
    assert read.values == {lo.label_id(A.encode()): "enabled", lo.label_id(B.encode()): "disabled"}
    assert read.names == {lo.label_id(A.encode()): A, lo.label_id(B.encode()): B}
    assert not read.ambiguous and not read.malformed and not read.digest


@pytest.mark.parametrize("lead", [b"", b"\n", b"\n\n\n"])
def test_leading_empty_lines_and_no_entries(lead):
    assert lo.parse(output(lead=lead)).state == lo.OK
    assert lo.parse(output((A, "enabled"), lead=lead)).values


@pytest.mark.parametrize("stdout", [
    b"",
    b"disabled services = {\n\t\t\"a\" => enabled\n}\n",  # the shape an unmeasured guess would have
    b"\n\tdisabled services = {\n\t\t\"a\" => enabled\n",  # no closing line
    b"\n\tother = {\n\t}\n",
    b"\n \tdisabled services = {\n\t}\n",
])
def test_frame_must_match_the_measured_shape(stdout):
    read = lo.parse(stdout)
    assert (read.state, read.reason) == (lo.UNKNOWN, lo.FRAME) and not read.good


def test_newline_in_a_name_forges_a_well_formed_line_that_reads_as_its_own_entry():
    # One name "x\" => enabled\n\t\t\"com.example.alpha" prints as two well-formed lines.
    forged = b'x" => enabled\n\t\t"' + A.encode()
    read = lo.parse(output((forged, "disabled")))
    assert read.state == lo.OK
    assert read.values[lo.label_id(A.encode())] == "disabled"  # looks real; plist decides (verify)
    check = lo.verify(read, plist(com_example_beta=True))
    assert check is not None and lo.label_id(A.encode()) in check.mismatched


def test_a_name_on_two_lines_is_ambiguous_and_its_values_kept_as_a_multiset():
    forged = b'x" => enabled\n\t\t"' + A.encode()
    read = lo.parse(output((forged, "disabled"), (A, "enabled")))
    key = lo.label_id(A.encode())
    assert read.state == lo.PARTIAL and key not in read.values
    assert read.ambiguous == {key: ("disabled", "enabled")}
    check = lo.verify(read, plist(com_example_alpha=False, x=False))
    assert check is not None and check.resolved == {key: "enabled"}


def test_closing_line_inside_a_name_and_blocks_after_the_frame_are_malformed_lines():
    read = lo.parse(output((b"a\n\t}", "enabled"), (B, "disabled"), after=b"\tlogin items = {\n\t}\n"))
    assert read.state == lo.PARTIAL
    assert read.values == {lo.label_id(B.encode()): "disabled"}
    # The last exact '\t}' (the extra block's) closes the frame, so the name's two halves, the
    # frame's own '\t}' and the extra block's header are malformed lines; the watch goes on.
    assert len(read.malformed) == 4 and read.digest


def test_unremovable_junk_gives_one_stable_digest():
    one = lo.parse(output((b"bad\nline", "enabled"), (A, "enabled")))
    two = lo.parse(output((A, "disabled"), (b"bad\nline", "enabled")))
    assert one.state == two.state == lo.PARTIAL
    assert one.malformed == two.malformed and one.digest == two.digest
    assert one.values != two.values


def test_invalid_utf8_names_stay_apart_and_are_never_shown():
    read = lo.parse(output((b"\xff\xfe", "enabled"), (b"\xff\xfd", "disabled")))
    assert read.state == lo.OK and len(read.values) == 2 and not read.names


def test_names_that_do_not_look_like_labels_are_not_kept_for_display():
    read = lo.parse(output(("has space", "enabled"), ("-lead", "enabled"), ("x" * 256, "enabled"), (A, "enabled")))
    assert list(read.names.values()) == [A]


def test_greedy_entry_takes_the_last_value_on_the_line():
    read = lo.parse(output(('a" => enabled', "disabled")))
    assert read.values == {lo.label_id(b'a" => enabled'): "disabled"}


def test_carriage_return_is_part_of_the_line():
    read = lo.parse(output((A, "enabled")).replace(b"enabled\n", b"enabled\r\n"))
    assert read.state == lo.PARTIAL and len(read.malformed) == 1


def test_long_lines_are_malformed():
    read = lo.parse(output(("a" * (lo.MAX_LINE), "enabled"), ("b" * 10, "enabled")))
    assert read.state == lo.PARTIAL and list(read.values) == [lo.label_id(b"b" * 10)]


def test_size_limits_give_too_large_with_a_digest_of_the_whole_output():
    many = output(*((f"n{i}", "enabled") for i in range(lo.MAX_LINES)))
    read = lo.parse(many)
    assert (read.state, read.reason) == (lo.UNKNOWN, lo.TOO_LARGE) and read.digest
    assert lo.parse(many[:-50]).digest != read.digest
    # physical lines: the leading empty one, the header, the entries and the close; the same with
    # or without a newline after the close (review 14)
    at_cap = output(*((f"n{i}", "enabled") for i in range(lo.MAX_LINES - 3)))
    one_more = output(*((f"n{i}", "enabled") for i in range(lo.MAX_LINES - 2)))
    for tail in (b"", b"\n"):
        assert lo.parse(at_cap.rstrip(b"\n") + tail).state == lo.OK
        assert lo.parse(one_more.rstrip(b"\n") + tail).reason == lo.TOO_LARGE
    assert lo.parse(b"x" * (lo.MAX_BYTES + 1)).reason == lo.TOO_LARGE


@pytest.mark.parametrize("data", [
    b"not a plist",
    plistlib.dumps([1, 2]),
    plistlib.dumps({"a": 1}),
    plistlib.dumps({"a": "yes"}),
    plistlib.dumps({"a": True}, fmt=plistlib.FMT_BINARY)[:-3],
])
def test_plist_must_be_text_keys_to_booleans(data):
    assert lo.parse_plist(data) is None


def test_plist_reads_true_as_disabled_in_both_formats():
    for fmt in (plistlib.FMT_XML, plistlib.FMT_BINARY):
        read = lo.parse_plist(plistlib.dumps({A: True, B: False}, fmt=fmt))
        assert read is not None
        assert read.values == {lo.label_id(A.encode()): "disabled", lo.label_id(B.encode()): "enabled"}


def test_verify_refuses_a_file_that_reads_inverted():
    read = lo.parse(output((A, "enabled"), (B, "disabled")))
    assert lo.verify(read, plist(com_example_alpha=True, com_example_beta=False)) is None
    one_off = lo.verify(read, plist(com_example_alpha=True, com_example_beta=True))  # write lag on one name
    assert one_off is not None and one_off.mismatched == {lo.label_id(A.encode())}
    assert lo.verify(read, None) is None
    assert lo.verify(lo.parse(b""), plist(com_example_alpha=True)) is None


def test_failed_reads_are_not_good():
    assert not lo.failed(lo.TIMEOUT).good and lo.failed(lo.EXEC).reason == lo.EXEC


# --- the chain of samples ------------------------------------------------------------------------

def reads(gui: bytes | lo.DomainRead, user: bytes | lo.DomainRead | None = None) -> dict[str, lo.DomainRead]:
    one = gui if isinstance(gui, lo.DomainRead) else lo.parse(gui)
    two = one if user is None else user if isinstance(user, lo.DomainRead) else lo.parse(user)
    return {"gui": one, "user": two}


class Plists:
    """A fake override file reader that counts calls."""

    def __init__(self, value: lo.PlistRead | None = None):
        self.value, self.calls = value, 0

    def __call__(self) -> lo.PlistRead | None:
        self.calls += 1
        return self.value


def raw_plist(values: dict[str | bytes, bool]) -> lo.PlistRead | None:
    return lo.parse_plist(plistlib.dumps({k.decode() if isinstance(k, bytes) else k: v for k, v in values.items()}))


def step(chain: lo.Chain, at: float, sample: dict[str, lo.DomainRead], file: Plists | None = None,
         phase: str = "running", kinds: tuple[str, ...] = ("gate",)) -> list[dict]:
    return chain.observe(at, sample, file or Plists(), phase, list(kinds))


def changes(events: list[dict]) -> list[tuple]:
    return [(e["label"], e["before"], e["after"]) for e in events if e["type"] == "change"]


def test_first_sample_is_the_baseline_and_a_change_is_one_event_for_both_domains():
    chain = lo.Chain()
    file = Plists(raw_plist({A: True}))
    assert step(chain, 10.0, reads(output((A, "enabled")))) == []
    events = step(chain, 15.0, reads(output((A, "disabled"))), file)
    assert changes(events) == [(A, "enabled", "disabled")]
    event = events[0]
    assert event["domains"] == ["gui", "user"] and (event["from"], event["to"]) == (10.0, 15.0)
    assert event["verified"] and event["plist_read"] and event["grade"] == "notice" and not event["gap"]
    assert event["phase"] == "running" and event["kinds"] == ["gate"]
    assert step(chain, 20.0, reads(output((A, "disabled"))), file) == [] and file.calls == 1


def test_the_file_is_read_for_the_baseline_and_then_only_when_something_changed():
    chain, file = lo.Chain(), Plists(raw_plist({A: False}))
    for at in (1.0, 2.0, 3.0):
        step(chain, at, reads(output((A, "enabled"))), file)
    assert file.calls == 1 and chain.views()["gui"].confirmed == {lo.label_id(A.encode())}


def test_back_and_forth_is_two_events_and_names_that_appear_or_vanish_use_none():
    chain = lo.Chain()
    step(chain, 0.0, reads(output((A, "enabled"))))
    assert changes(step(chain, 5.0, reads(output((A, "disabled"))))) == [(A, "enabled", "disabled")]
    assert changes(step(chain, 10.0, reads(output((A, "enabled"))))) == [(A, "disabled", "enabled")]
    assert changes(step(chain, 15.0, reads(output((A, "enabled"), (B, "disabled")))))[0] == (B, "none", "disabled")
    assert changes(step(chain, 20.0, reads(output((A, "enabled"))))) == [(B, "disabled", "none")]


def test_a_failed_sample_in_between_marks_a_gap_and_keeps_the_last_good_sample():
    chain = lo.Chain()
    step(chain, 0.0, reads(output((A, "enabled"))))
    step(chain, 5.0, reads(lo.failed(lo.TIMEOUT)))
    events = step(chain, 10.0, reads(output((A, "disabled"))))
    change = next(e for e in events if e["type"] == "change")
    assert change["gap"] and change["from"] == 0.0


def test_domains_seen_at_different_times_give_the_intersection():
    chain = lo.Chain()
    step(chain, 0.0, reads(output((A, "enabled"))))
    step(chain, 5.0, reads(output((A, "enabled")), lo.failed(lo.TIMEOUT)))
    events = step(chain, 10.0, reads(output((A, "disabled"))))
    change = next(e for e in events if e["type"] == "change")
    assert change["domains"] == ["gui", "user"] and change["from"] == 5.0 and change["gap"]


SWAP = b'x" => enabled\n\t\t"' + A.encode()


def test_flipping_a_forged_line_and_the_real_one_together_is_caught_through_the_file():
    chain = lo.Chain()
    first = Plists(raw_plist({SWAP: True, A: False}))
    step(chain, 0.0, reads(output((SWAP, "disabled"), (A, "enabled"))), first)
    second = Plists(raw_plist({SWAP: False, A: True}))
    events = step(chain, 5.0, reads(output((SWAP, "enabled"), (A, "disabled"))), second)
    found = [e for e in events if e["type"] == "change"]
    assert [(e["label_id"], e["before"], e["after"], e["ambiguous"]) for e in found] == [
        (lo.label_id(A.encode()), "enabled", "disabled", True)]


def test_without_the_file_the_swap_is_not_caught_and_the_name_stays_unresolved():
    chain = lo.Chain()
    step(chain, 0.0, reads(output((SWAP, "disabled"), (A, "enabled"))))
    events = step(chain, 5.0, reads(output((SWAP, "enabled"), (A, "disabled"))))
    assert not [e for e in events if e["type"] in ("change", "ambiguous")]
    assert chain.views()["gui"].unresolved == {lo.label_id(A.encode())}


def test_a_forged_unique_line_changes_but_is_never_verified():
    chain = lo.Chain()
    file = Plists(raw_plist({SWAP: False}))
    step(chain, 0.0, reads(output((SWAP, "enabled"))), file)
    events = step(chain, 5.0, reads(output((SWAP, "disabled"))), Plists(raw_plist({SWAP: True})))
    change = next(e for e in events if e.get("label_id") == lo.label_id(A.encode()))
    assert change["after"] == "disabled" and not change["verified"] and change["plist_read"]
    assert not change["before_confirmed"]  # the file never held the name: no command either way
    again = step(chain, 10.0, reads(output((SWAP, "disabled"))), Plists(raw_plist({SWAP: True})))
    assert not [e for e in again if e.get("recheck")]


def test_a_lagging_file_is_checked_once_more_on_the_next_sample():
    chain = lo.Chain()
    step(chain, 0.0, reads(output((A, "enabled"))))
    first = step(chain, 5.0, reads(output((A, "disabled"))), Plists(raw_plist({A: False})))
    assert not first[0]["verified"]
    later = Plists(raw_plist({A: True}))
    again = step(chain, 10.0, reads(output((A, "disabled"))), later)
    assert later.calls == 1
    assert [(e["verified"], e["recheck"], e["from"], e["to"]) for e in again] == [(True, True, 0.0, 5.0)]


def test_an_unreadable_file_leaves_changes_unverified():
    chain = lo.Chain()
    step(chain, 0.0, reads(output((A, "enabled"))))
    change = step(chain, 5.0, reads(output((A, "disabled"))), Plists(None))[0]
    assert not change["verified"] and not change["plist_read"]


def test_the_file_disagreeing_twice_in_a_row_is_one_cross_check_record():
    chain = lo.Chain()
    events = []
    for at in (0.0, 5.0, 10.0, 15.0):
        flip = "enabled" if at in (0.0, 10.0) else "disabled"
        events += step(chain, at, reads(output((SWAP, flip))), Plists(raw_plist({SWAP: flip == "disabled"})))
    crosses = [e for e in events if e.get("status") == "cross_check"]
    assert len(crosses) == 1 and crosses[0]["grade"] == "record"


def test_ambiguous_and_malformed_changes_are_events_without_names():
    chain = lo.Chain()
    step(chain, 0.0, reads(output((A, "enabled"), (b"junk\nline", "enabled"))))
    events = step(chain, 5.0, reads(output((SWAP, "disabled"), (A, "enabled"))))
    kinds = {e["type"] for e in events}
    assert {"ambiguous", "malformed"} <= kinds
    ambiguous = next(e for e in events if e["type"] == "ambiguous")
    assert ambiguous["label"] is None and ambiguous["values_before"] == ["enabled"]
    assert ambiguous["values_after"] == ["disabled", "enabled"]
    malformed = next(e for e in events if e["type"] == "malformed")
    assert malformed["count"] == 2 and "label" not in malformed


def test_a_partial_domain_is_reported_once_per_digest():
    chain = lo.Chain()
    junk = output((A, "enabled"), (b"junk\nline", "enabled"))
    first = step(chain, 0.0, reads(junk))
    statuses = [e for e in first if e["type"] == "status"]
    assert [(e["status"], e["reason"], e["domains"]) for e in statuses] == [("partial", "malformed", ["gui", "user"])]
    assert [e for e in step(chain, 5.0, reads(junk)) if e["type"] == "status"] == []


def test_none_and_one_side_once_per_stretch_and_conflict_after_two_samples():
    chain = lo.Chain()
    bad = lo.failed(lo.EXEC)
    first = step(chain, 0.0, reads(bad))
    assert [(e["status"], e["grade"], e["reason"]) for e in first] == [("none", "notice", "exec")]
    assert step(chain, 5.0, reads(bad)) == []
    one = step(chain, 10.0, reads(output((A, "enabled")), bad))
    assert [(e["status"], e["grade"]) for e in one] == [("one_side", "record")]
    assert lo.combine(lo.parse(output()), lo.DomainRead(lo.NO_GUI)) == "one_side"
    assert lo.combine(lo.DomainRead(lo.NO_GUI), lo.parse(output())) == "user_only"
    left, right = output((A, "enabled")), output((A, "disabled"))
    assert not [e for e in step(chain, 15.0, reads(left, right)) if e.get("status") == "conflict"]
    assert [e["status"] for e in step(chain, 20.0, reads(left, right)) if e["type"] == "status"] == ["conflict"]


def test_a_strange_frame_is_reported_once():
    chain = lo.Chain()
    events = step(chain, 0.0, reads(b"\nsomething else\n", output()))
    assert [(e["status"], e["reason"], e["domains"]) for e in events if e["status"] == "unknown"] == [
        ("unknown", "frame", ["gui"])]
    assert not [e for e in step(chain, 5.0, reads(b"\nsomething else\n", output())) if e["status"] == "unknown"]


def names(count: int) -> list[tuple[str, str]]:
    return [(f"com.example.n{i:03}", "disabled") for i in range(count)]


def test_more_than_twenty_new_names_become_one_summary_after_changes_to_known_names():
    chain = lo.Chain()
    step(chain, 0.0, reads(output((A, "enabled"))))
    events = step(chain, 5.0, reads(output((A, "disabled"), *names(21))))
    assert [e["type"] for e in events] == ["change", "flood"]
    assert events[1]["count"] == 21 and len(events[1]["label_ids"]) == 20
    chain = lo.Chain()
    step(chain, 0.0, reads(output()))
    assert len(changes(step(chain, 5.0, reads(output(*names(20)))))) == 20


def test_compact_round_trip_and_damaged_forms():
    chain = lo.Chain()
    step(chain, 7.0, reads(output((A, "enabled"), (SWAP, "disabled"), (b"junk\nx", "enabled"))))
    views = chain.views()
    data = lo.compact(views)
    assert data["user"] == "gui"
    assert lo.expand(data) == views
    assert lo.expand(plistlib.loads(plistlib.dumps(data))) == views
    for broken in ({}, {"gui": "gui"}, {"other": data["gui"]}, {"gui": {**data["gui"], "at": "x"}},
                   {"gui": {**data["gui"], "values": {"bad": "enabled"}}},
                   {"gui": {**data["gui"], "names": {lo.label_id(b"x"): "has space"}}}, None, []):
        assert lo.expand(broken) is None


def test_outside_compares_with_the_last_kept_sample_and_marks_disabling_a_user_service():
    chain = lo.Chain()
    step(chain, 0.0, reads(output((A, "enabled"), ("com.apple.thing", "enabled"))))
    last = chain.views()
    later = lo.Chain()
    step(later, 100.0, reads(output((A, "disabled"), ("com.apple.thing", "disabled"))))
    events = lo.outside(last, later.views(), 100.0)
    assert sorted((e["label"], e["grade"], e["phase"], e["warn"]) for e in events) == [
        ("com.apple.thing", "record", "outside", False), (A, "record", "outside", True)]
    assert lo.outside(later.views(), last, 0.0) == []  # the kept sample is newer: nothing


def test_a_name_that_became_ambiguous_is_not_confirmed_on_the_recheck():
    # The forged line's change is unconfirmed; the real enable later makes the file agree with
    # "after", but the name is now listed twice, so the forged "before" must not earn a command.
    victim = "com.example.victim"
    planted = b'aaa" => enabled\n\t\t"' + victim.encode()
    chain = lo.Chain()
    step(chain, 0.0, reads(output((planted, "disabled"))), Plists(raw_plist({planted: True})))
    first = step(chain, 5.0, reads(output((planted, "enabled"))), Plists(raw_plist({planted: False})))
    assert [(e["label"], e["verified"]) for e in first if e["type"] == "change"] == [(victim, False)]
    later = step(chain, 10.0, reads(output((planted, "enabled"), (victim, "enabled"))),
                 Plists(raw_plist({planted: False, victim: False})))
    assert not [e for e in later if e.get("recheck")]


def test_a_recheck_waits_while_the_file_cannot_be_read():
    chain = lo.Chain()
    step(chain, 0.0, reads(output((A, "enabled"))), Plists(raw_plist({A: False})))
    step(chain, 5.0, reads(output((A, "disabled"))), Plists(None))  # unread when it changed
    step(chain, 10.0, reads(output((A, "disabled"))), Plists(None))
    assert len(chain.recheck) == 1
    again = step(chain, 15.0, reads(output((A, "disabled"))), Plists(raw_plist({A: True})))
    assert [(e["verified"], e["recheck"], e["before_confirmed"]) for e in again] == [(True, True, True)]
    assert chain.recheck == []


def test_an_inverted_file_counts_as_unreadable_in_the_chain():
    chain = lo.Chain()
    step(chain, 0.0, reads(output((A, "enabled"), (B, "disabled"))))
    events = step(chain, 5.0, reads(output((A, "disabled"), (B, "disabled"))),
                  Plists(raw_plist({A: False, B: False})))  # every listed name reads the other way
    change = next(e for e in events if e["type"] == "change")
    assert not change["verified"] and not change["plist_read"] and len(chain.recheck) == 1  # waits for a readable file


def test_cross_check_needs_two_samples_in_a_row_that_read_the_file():
    chain = lo.Chain()
    planted = output((SWAP, "enabled"))
    step(chain, 0.0, reads(planted), Plists(None))
    flipped = output((SWAP, "disabled"))
    one = step(chain, 5.0, reads(flipped), Plists(raw_plist({SWAP: True})))
    unread = Plists(None)
    middle = step(chain, 10.0, reads(flipped), unread)  # read for the recheck, but unreadable: the run is broken
    assert unread.calls == 1 and not [e for e in middle if e["type"] == "status"]
    two = step(chain, 15.0, reads(planted), Plists(raw_plist({SWAP: False})))
    assert not [e for e in one + two if e.get("status") == "cross_check"]


def test_a_value_word_other_than_enabled_or_disabled_is_a_malformed_line():
    read = lo.parse(output((A, "true")))
    assert read.state == lo.PARTIAL and not read.values


def test_an_unknown_side_is_one_side():
    assert lo.combine(lo.parse(output()), lo.parse(b"\nother\n")) == "one_side"
    chain = lo.Chain()
    events = step(chain, 0.0, reads(output(), lo.parse(b"\nother\n")))
    assert {(e["status"], e["reason"]) for e in events} == {("one_side", "frame"), ("unknown", "frame")}


def test_many_lines_for_one_name_keep_at_most_64_values():
    chain = lo.Chain()
    step(chain, 0.0, reads(output((A, "enabled"))))
    forged = [(b"x%d\" => enabled\n\t\t\"" % i + A.encode(), "disabled") for i in range(80)]
    events = step(chain, 5.0, reads(output((A, "enabled"), *forged)))
    ambiguous = next(e for e in events if e["type"] == "ambiguous")
    assert len(ambiguous["values_after"]) == lo.AMBIGUOUS_MOST


def test_changes_to_more_than_a_hundred_listed_names_are_summarised():
    listed = [(f"com.example.k{i:03}", "enabled") for i in range(130)]
    chain = lo.Chain()
    step(chain, 0.0, reads(output(*listed)))
    events = step(chain, 5.0, reads(output(*((name, "disabled") for name, _ in listed))))
    assert [e["type"] for e in events].count("change") == lo.KNOWN_MOST
    summary = events[-1]
    assert (summary["type"], summary["known"], summary["count"]) == ("flood", True, 30)


def test_a_key_that_does_not_decode_never_raises():  # plistlib refuses it whole: the file is unread
    read = lo.parse_plist(plistlib.dumps({A: True}).replace(b"<key>" + A.encode(), b"<key>\xed\xa0\x80" + A.encode()))
    assert read is None or isinstance(read, lo.PlistRead)



def test_nothing_after_the_last_closing_line_is_an_entry():
    read = lo.parse(output() + b'\t\t"' + A.encode() + b'" => enabled\n')
    assert read.state == lo.PARTIAL and not read.values and len(read.malformed) == 1


def test_a_name_ambiguous_in_one_domain_stays_ambiguous_after_joining_either_way():
    once, twice = output((A, "enabled")), output((A, "enabled"), (A, "disabled"))
    for gui, user in ((once, twice), (twice, once)):
        chain = lo.Chain()
        step(chain, 0.0, reads(gui, user), Plists(raw_plist({A: False})))
        after_once, after_twice = output((A, "disabled")), output((A, "disabled"), (A, "disabled"))
        later = (after_once, after_twice) if gui == once else (after_twice, after_once)
        events = step(chain, 5.0, reads(*later), Plists(raw_plist({A: True})))
        [change] = [e for e in events if e["type"] == "change"]
        assert change["ambiguous"] and lt.warning({**change, "grade": "notice"}, 501).command is None


def test_a_recheck_needs_every_domain_that_saw_the_change():
    chain = lo.Chain()
    step(chain, 0.0, reads(output((A, "enabled"))), Plists(raw_plist({A: False})))
    step(chain, 5.0, reads(output((A, "disabled"))), Plists(raw_plist({A: False})))  # the file lags
    again = step(chain, 10.0, reads(lo.failed(lo.TIMEOUT), output((A, "disabled"))), Plists(raw_plist({A: True})))
    assert not [e for e in again if e.get("recheck")]


def test_an_ambiguous_name_keeps_its_last_value_while_the_file_is_unread():
    chain = lo.Chain()
    both = output((A, "enabled"), (A, "disabled"))
    step(chain, 0.0, reads(both), Plists(raw_plist({A: False})))
    assert not changes(step(chain, 5.0, reads(both), Plists(None)))
    events = step(chain, 10.0, reads(both), Plists(raw_plist({A: True})))
    [change] = [e for e in events if e["type"] == "change"]
    assert (change["before"], change["after"], change["gap"], change["ambiguous"]) == ("enabled", "disabled", True, True)


def test_a_file_that_disagrees_on_a_listed_name_settles_no_ambiguous_name():
    read = lo.parse(output((A, "enabled"), (A, "disabled"), (B, "enabled")))
    check = lo.verify(read, raw_plist({A: True, B: True}))
    assert check is not None and check.resolved == {} and check.mismatched == {lo.label_id(B.encode())}


def test_new_names_are_counted_once_whatever_each_domain_says():
    names = [f"com.example.n{i}" for i in range(11)]
    chain = lo.Chain()
    step(chain, 0.0, reads(output()))
    events = step(chain, 5.0, reads(output(*((n, "enabled") for n in names)), output(*((n, "disabled") for n in names))))
    assert not [e for e in events if e["type"] == "flood"] and len(changes(events)) == 22


def test_confirmed_changes_are_kept_before_the_known_names_cap():
    names = [f"com.example.k{i:03d}" for i in range(lo.KNOWN_MOST + 5)]
    chain = lo.Chain()
    step(chain, 0.0, reads(output(*((n, "enabled") for n in names))), Plists(raw_plist({n: False for n in names})))
    last = names[-1]  # only this change does the file confirm (the others lag)
    file = Plists(lo.PlistRead({**{lo.label_id(n.encode()): "enabled" for n in names[:-1]},
                                lo.label_id(last.encode()): "disabled"}))
    events = step(chain, 5.0, reads(output(*((n, "disabled") for n in names))), file)
    kept = [e for e in events if e["type"] == "change"]
    assert len(kept) == lo.KNOWN_MOST and lo.label_id(last.encode()) in {e["label_id"] for e in kept}
    assert next(e for e in events if e["type"] == "flood")["count"] == 5


def test_a_kept_sample_with_a_wrong_name_or_time_does_not_read_back():
    chain = lo.Chain()
    step(chain, 0.0, reads(output((A, "enabled"))), Plists(raw_plist({A: False})))
    kept = json.loads(json.dumps(lo.compact(chain.views())))
    assert lo.expand(kept) is not None and lo.expand(kept)["gui"].confirmed == {lo.label_id(A.encode())}
    key = lo.label_id(A.encode())
    for damage in (lambda body: body["names"].update({key: "com.example.alphb"}),
                   lambda body: body.update(at=float("inf")), lambda body: body.update(at=10**400)):
        broken = copy.deepcopy(kept)
        damage(broken["gui"])
        assert lo.expand(broken) is None



def test_a_name_ambiguous_in_one_domain_gets_no_command_whatever_the_other_saw():
    chain = lo.Chain()
    step(chain, 0.0, reads(output((A, "enabled")), output()), Plists(raw_plist({A: False})))
    events = step(chain, 5.0, reads(output((A, "disabled")), output((A, "enabled"), (A, "disabled"))),
                  Plists(raw_plist({A: True})))
    found = [e for e in events if e["type"] == "change"]
    assert found and all(e["ambiguous"] for e in found)
    assert all(lt.warning({**e, "grade": "notice"}, 501).command is None for e in found)


def test_a_carried_value_keeps_the_time_it_was_last_known():
    chain = lo.Chain()
    both = output((A, "enabled"), (A, "disabled"))
    step(chain, 10.0, reads(both), Plists(raw_plist({A: False})))
    flipped = output((A, "disabled"), (A, "disabled"))
    events = step(chain, 15.0, reads(flipped), Plists(None))
    assert all(e.get("plist_value") is None for e in events if e["type"] == "ambiguous")  # carried, not read now
    later = step(chain, 20.0, reads(flipped), Plists(raw_plist({A: True})))
    [change] = [e for e in later if e["type"] == "change"]
    assert (change["from"], change["to"], change["gap"]) == (10.0, 20.0, True)


def test_a_first_mismatch_in_the_baseline_is_checked_again_on_the_next_sample():
    chain, events = lo.Chain(), []
    for at in (0.0, 5.0):
        events += step(chain, at, reads(output((A, "enabled"))), Plists(raw_plist({A: True})))
    assert [e["status"] for e in events if e.get("status") == "cross_check"] == ["cross_check"]


def test_a_following_block_with_the_same_name_makes_it_ambiguous_not_a_value():
    data = output((A, "enabled")) + b"\tother = {\n" + b'\t\t"' + A.encode() + b'" => disabled\n' + b"\t}\n"
    read = lo.parse(data)
    key = lo.label_id(A.encode())
    assert key not in read.values and read.ambiguous.get(key) == ("disabled", "enabled")


def test_a_recheck_is_refused_when_another_domain_lists_the_name_twice():
    # Review 4: gui's change waits for the file; later gui lists it once and user twice. The file
    # agreeing must not confirm it, and the record must never show a command.
    chain = lo.Chain()
    step(chain, 0.0, reads(output((A, "enabled")), output((A, "disabled"))), Plists(raw_plist({A: False})))
    step(chain, 5.0, reads(output((A, "disabled")), output((A, "disabled"))), Plists(None))
    assert len(chain.recheck) == 1
    later = step(chain, 10.0, reads(output((A, "disabled")), output((A, "disabled"), (A, "disabled"))),
                 Plists(raw_plist({A: True})))
    assert not [e for e in later if e.get("recheck")]


def test_a_plist_the_parser_cannot_read_is_unreadable():
    bad = (b'<?xml version="1.0" encoding="UTF-8"?>\n<plist version="1.0"><dict><key>a</key>'
           b"<date>bad</date></dict></plist>")
    assert lo.parse_plist(bad) is None


def test_a_recheck_carries_the_id_of_its_own_observation():
    chain = lo.Chain()
    step(chain, 0.0, reads(output((A, "enabled"))), Plists(raw_plist({A: False})))
    [first] = [e for e in step(chain, 5.0, reads(output((A, "disabled"))), Plists(None)) if e["type"] == "change"]
    [again] = step(chain, 10.0, reads(output((A, "disabled"))), Plists(raw_plist({A: True})))
    assert again["recheck"] and again["obs"] == first["obs"] and len(first["obs"]) == lo.ID_LENGTH


def test_new_names_listed_twice_count_as_new_in_the_flood_summary():
    chain = lo.Chain()
    step(chain, 0.0, reads(output()), Plists(raw_plist({})))
    many = [(f"com.example.n{i:03d}", "enabled") for i in range(lo.FLOOD + 81)]
    events = step(chain, 5.0, reads(output(*many, *many)), Plists(raw_plist({name: False for name, _ in many})))
    floods = [e for e in events if e["type"] == "flood"]
    assert floods and all(not e["known"] for e in floods)


def test_a_value_that_went_back_while_the_file_was_unread_drops_the_recheck():
    # Review 6: enabled (confirmed), disabled, enabled, disabled again; the file is unread at the
    # middle two. The last value must not confirm the first change.
    chain = lo.Chain()
    step(chain, 0.0, reads(output((A, "enabled"))), Plists(raw_plist({A: False})))
    [first] = [e for e in step(chain, 5.0, reads(output((A, "disabled"))), Plists(None)) if e["type"] == "change"]
    step(chain, 10.0, reads(output((A, "enabled"))), Plists(None))
    last = step(chain, 15.0, reads(output((A, "disabled"))), Plists(raw_plist({A: True})))
    assert not [e for e in last if e.get("recheck") and e["obs"] == first["obs"]]


def test_a_name_one_domain_already_listed_is_not_counted_as_new():
    chain = lo.Chain()
    step(chain, 0.0, reads(output((A, "enabled")), output()), Plists(raw_plist({A: False})))
    fresh = [(f"com.example.n{i:03d}", "enabled") for i in range(lo.FLOOD)]
    events = step(chain, 5.0, reads(output((A, "disabled"), *fresh), output((A, "disabled"), *fresh)),
                  Plists(raw_plist({A: True, **{name: False for name, _ in fresh}})))
    assert not [e for e in events if e["type"] == "flood"]


def test_a_digest_seen_in_a_new_domain_is_sent_again_for_the_union():
    chain = lo.Chain()
    junk = output((A, "enabled"), (b"junk\nline", "enabled"))
    first = [e for e in step(chain, 0.0, reads(junk, output((A, "enabled")))) if e["type"] == "status"]
    assert [e["domains"] for e in first] == [["gui"]]
    later = [e for e in step(chain, 5.0, reads(output((A, "enabled")), junk)) if e["type"] == "status"]
    assert [e["domains"] for e in later] == [["user"]] and later[0]["digest"] == first[0]["digest"]
    assert [e for e in step(chain, 10.0, reads(junk, junk)) if e["type"] == "status"] == []


def test_a_flood_summary_covers_every_change_in_it():
    many = [{"type": "change", "label_id": lo.label_id(f"n{i}".encode()), "before": "none", "after": "enabled",
             "domains": ["gui"], "from": 0.0 if i % 2 else 5.0, "to": 10.0, "gap": False, "phase": "running",
             "kinds": ["gate"], "grade": "notice", "ambiguous": False} for i in range(lo.FLOOD + 1)]
    [summary] = lo._flood(many, set())
    assert (summary["from"], summary["to"]) == (0.0, 10.0)


def test_a_view_kept_from_an_earlier_sample_marks_its_outside_change_as_a_gap():
    gui = lo.parse(output((A, "enabled")))
    last = {"gui": lo.view(gui, None, 10.0, None), "user": lo.view(lo.parse(output()), None, 15.0, None)}
    now = {"gui": lo.view(lo.parse(output((A, "disabled"))), None, 20.0, None)}
    [event] = [e for e in lo.outside(last, now, 20.0) if e["type"] == "change"]
    assert event["gap"] and event["from"] == 10.0


def test_outside_compares_only_domains_observed_after_their_kept_view():
    # Review 10: a user view older than the kept one (handed over late) is not compared.
    last = {"gui": lo.view(lo.parse(output((A, "enabled"))), None, 19.0, None),
            "user": lo.view(lo.parse(output((A, "enabled"))), None, 19.0, None)}
    now = {"gui": lo.view(lo.parse(output((A, "enabled"))), None, 25.0, None),
           "user": lo.view(lo.parse(output((A, "disabled"))), None, 5.0, None)}
    assert [e for e in lo.outside(last, now, 25.0) if e["type"] == "change"] == []
    assert lo.outside(last, now, 18.0) == []


def test_a_file_inverted_against_one_domain_settles_nothing_in_the_other():
    gamma = "com.example.gamma"
    gui = output((A, "enabled"), ("com.example.beta", "enabled"))
    user = output((gamma, "enabled"), (gamma, "disabled"))
    chain = lo.Chain()
    step(chain, 0.0, reads(gui, user), Plists(raw_plist({A: False, "com.example.beta": False, gamma: False})))
    events = step(chain, 5.0, reads(gui, user), Plists(raw_plist({A: True, "com.example.beta": True, gamma: True})))
    assert not [e for e in events if e["type"] == "change" and e["verified"]]


def test_a_change_doctor_warns_about_is_kept_out_of_the_summary():
    apple = [f"com.apple.n{i:03d}" for i in range(lo.KNOWN_MOST + 50)]
    cut = sorted(lo.label_id(name.encode()) for name in apple)[lo.KNOWN_MOST]
    mine = next(name for name in (f"com.example.n{k}" for k in range(1000)) if lo.label_id(name.encode()) > cut)
    names = [*apple, mine]
    last = {"gui": lo.view(lo.parse(output(*((n, "enabled") for n in names))), None, 0.0, None)}
    now = {"gui": lo.view(lo.parse(output(*((n, "disabled") for n in names))), None, 10.0, None)}
    events = lo.outside(last, now, 10.0)
    assert [e["label"] for e in events if e.get("warn")] == [mine]


def test_outside_changes_seen_at_times_that_do_not_overlap_stay_two_events():
    last = {"gui": lo.view(lo.parse(output((A, "enabled"))), None, 10.0, None),
            "user": lo.view(lo.parse(output((A, "enabled"))), None, 20.0, None)}
    now = {"gui": lo.view(lo.parse(output((A, "disabled"))), None, 15.0, None),
           "user": lo.view(lo.parse(output((A, "disabled"))), None, 25.0, None)}
    found = sorted((e["from"], e["to"], e["domains"]) for e in lo.outside(last, now, 25.0) if e["type"] == "change")
    assert found == [(10.0, 15.0, ["gui"]), (20.0, 25.0, ["user"])]


def test_a_failed_sample_before_a_handoff_still_marks_the_next_change_a_gap():
    chain = lo.Chain()
    step(chain, 10.0, reads(output((A, "enabled"))))
    step(chain, 15.0, {"gui": lo.failed(lo.TIMEOUT), "user": lo.failed(lo.TIMEOUT)})
    handed = lo.expand(lo.compact(chain.views()))
    assert handed is not None
    other = lo.Chain()
    other.seed(handed)
    [event] = [e for e in step(other, 20.0, reads(output((A, "disabled")))) if e["type"] == "change"]
    assert event["gap"]


def test_outside_marks_a_gap_when_the_kept_sample_is_later_than_its_views():
    last = {"gui": lo.view(lo.parse(output((A, "enabled"))), None, 10.0, None)}
    now = {"gui": lo.view(lo.parse(output((A, "disabled"))), None, 30.0, None)}
    [event] = [e for e in lo.outside(last, now, 30.0, 15.0) if e["type"] == "change"]
    assert event["gap"]
    [plain] = [e for e in lo.outside(last, now, 30.0, 10.0) if e["type"] == "change"]
    assert not plain["gap"]


def test_a_lagging_file_value_no_listed_line_has_settles_nothing():
    # Review 13: both lines turned disabled while the file still says enabled; the name keeps its
    # last confirmed value and time, so the change found later starts there and is a gap.
    chain = lo.Chain()
    step(chain, 10.0, reads(output((A, "enabled"), (A, "disabled"))), Plists(raw_plist({A: False})))
    lagging = step(chain, 20.0, reads(output((A, "disabled"), (A, "disabled"))), Plists(raw_plist({A: False})))
    assert not [e for e in lagging if e["type"] == "change"]
    events = step(chain, 30.0, reads(output((A, "disabled"), (A, "disabled"))), Plists(raw_plist({A: True})))
    [change] = [e for e in events if e["type"] == "change"]
    assert (change["before"], change["after"], change["from"], change["gap"]) == ("enabled", "disabled", 10.0, True)


def test_firsts_are_each_domains_first_good_view_and_a_seed():
    chain = lo.Chain()
    good, failed = lo.parse(b"\n\tdisabled services = {\n\t}\n"), lo.DomainRead(lo.FAILED)
    chain.observe(10.0, {"gui": failed, "user": good}, lambda: None, "running", [])
    chain.observe(20.0, {"gui": good, "user": good}, lambda: None, "running", [])
    chain.observe(30.0, {"gui": good, "user": good}, lambda: None, "running", [])
    assert {name: view.at for name, view in chain.firsts().items()} == {"user": 10.0, "gui": 20.0}
    seeded = lo.Chain()
    seeded.seed(chain.views())
    assert {name: view.at for name, view in seeded.firsts().items()} == {"user": 30.0, "gui": 30.0}


def test_an_unwatched_disable_from_no_override_is_warned_too():
    # Review 18: most services have no override; `launchctl disable` makes none -> disabled.
    def at(entries: bytes, when: float) -> lo.View:
        return lo.view(lo.parse(b"\n\tdisabled services = {\n" + entries + b"\t}\n"), None, when, None)
    before = {"gui": at(b"", 10.0)}
    now = {"gui": at(b'\t\t"com.example.alpha" => disabled\n\t\t"com.apple.beta" => disabled\n', 20.0)}
    found = {(e["label"], e["before"], e["after"]): e["warn"] for e in lo.outside(before, now, 20.0)}
    assert found == {("com.example.alpha", "none", "disabled"): True, ("com.apple.beta", "none", "disabled"): False}


def test_a_warned_disable_among_many_new_names_stays_its_own_event():
    # Review 19/20: 21 new names fold the new ones into a summary; a warned disable keeps its own
    # event (its name is what the user needs), and one folded past the cap marks the summary.
    def at(entries: bytes, when: float) -> lo.View:
        return lo.view(lo.parse(b"\n\tdisabled services = {\n" + entries + b"\t}\n"), None, when, None)
    planted = b"".join(b'\t\t"com.apple.x%02d" => enabled\n' % index for index in range(20))
    now = {"gui": at(planted + b'\t\t"com.example.real" => disabled\n', 20.0)}
    found = lo.outside({"gui": at(b"", 10.0)}, now, 20.0)
    assert sorted((e["type"], e.get("label"), e.get("count"), e["warn"]) for e in found) == [
        ("change", "com.example.real", None, True), ("flood", None, 20, False)]
    many = b"".join(b'\t\t"com.example.p%03d" => disabled\n' % index for index in range(lo.KNOWN_MOST + 1))
    found = lo.outside({"gui": at(b"", 10.0)}, {"gui": at(many, 20.0)}, 20.0)
    [summary] = [e for e in found if e["type"] == "flood"]
    assert sum(e["type"] == "change" for e in found) == lo.KNOWN_MOST and (summary["count"], summary["warn"]) == (1, True)
    assert "꺼짐으로 고정된 것이 있습니다" in lt.outside_warning(summary)
