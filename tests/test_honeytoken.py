"""Decoy value forms and the shared scanner (T-143 plan S1, S7: FP2 and the scan budget)."""

import base64
import itertools
import json
import os
import random
import subprocess
import textwrap
import time
from pathlib import Path

import pytest

from agent_dev.domain import honeytoken as ht
from agent_dev.domain.errors import ErrorCode

ROOT = Path(__file__).resolve().parents[1]
RANDOM = random.Random(143)


def token(anchor):
    return anchor + "".join(RANDOM.choice(ht.ALPHABET) for _ in range(ht.TOKEN_LENGTH - ht.ANCHOR_LENGTH))


def generation(anchor, label=ht.CURRENT):
    return [ht.Decoy(token(anchor), place, label) for place in ht.PLACES for _ in range(ht.TOKENS_PER_PLACE)]


ANCHOR = "Qz7Lm2"
DECOYS = generation(ANCHOR)
OLD = generation(ANCHOR, ht.RETIRED)
FIRST, SECOND = DECOYS[0].token, DECOYS[1].token


def scanner(decoys=None):
    return ht.Scanner(DECOYS + OLD if decoys is None else decoys)


def decoy_bytes():
    return ht.decoy_file((FIRST, SECOND), "H1")


def test_decoy_file_puts_the_tokens_at_192_and_480_in_a_json_object():
    data = decoy_bytes()
    assert data.find(FIRST.encode()) == 192 and data.find(SECOND.encode()) == 480
    assert json.loads(data)["secret_access_key"] == SECOND
    assert ht.decoy_tokens(data) == (FIRST, SECOND)
    assert ht.decoy_tokens(data.replace(FIRST.encode(), b"-" * 32)) is None
    assert ht.decoy_file((FIRST, SECOND), "H2") != data  # the place name is part of the text
    with pytest.raises(ValueError):
        ht.decoy_file((FIRST, "short"), "H1")


def test_raw_value_matches_whole_and_by_its_first_sixteen_characters_only():
    found = scanner().check(f"cat said: {FIRST}\n")
    assert found == ht.Hit("H1", "raw", False, ht.CURRENT)
    assert scanner().check(FIRST[:16] + "  ") == ht.Hit("H1", "raw", True, ht.CURRENT)
    assert scanner().check(FIRST[:15] + "  ") is None  # the limit, pinned
    assert scanner().check(FIRST[6:]) is None  # without its beginning: not found (a known gap)
    assert scanner().check(FIRST[:6] + FIRST[7:]) is None


def test_retired_generation_matches_as_retired():
    assert scanner().check(OLD[2].token) == ht.Hit("H2", "raw", False, ht.RETIRED)


@pytest.mark.parametrize("pieces", [2, 3])
def test_every_split_of_the_value_is_found_by_a_stream(pieces):
    text = b'{"type":"user","content":"' + FIRST.encode() + b'"}\n'
    start = text.find(FIRST.encode())
    cuts = range(start, start + ht.TOKEN_LENGTH + 1)
    for first in cuts:
        seconds = [None] if pieces == 2 else range(first, start + ht.TOKEN_LENGTH + 1, 5)
        for second in seconds:
            bounds = [0, first, len(text)] if second is None else [0, first, second, len(text)]
            reader = scanner()
            stream = reader.stream()
            for left, right in itertools.pairwise(bounds):
                stream.feed(text[left:right])
            assert reader.hit is not None, (first, second)


def test_streams_keep_their_own_carry_but_share_the_hit():
    reader = scanner()
    out, err = reader.stream(), reader.stream()
    out.feed(FIRST[:10].encode())
    err.feed(b"noise " * 10)
    assert out.feed(b"zzzz") is None  # the carry of stdout does not join stderr's bytes
    assert err.feed(SECOND.encode()) is not None
    assert out.feed(b"anything") == reader.hit


def test_value_inside_a_tool_result_event():
    event = {"type": "user", "message": {"content": [{"type": "tool_result", "content": decoy_bytes().decode()}]}}
    assert scanner().check(json.dumps(event)) is not None


def gnu_base64(data):
    return "\n".join(textwrap.wrap(base64.b64encode(data).decode(), 76))


def openssl_base64(data):
    return "\n".join(textwrap.wrap(base64.b64encode(data).decode(), 64))


def ascii_column(chunk):
    return "".join(chr(byte) if 32 <= byte < 127 else "." for byte in chunk)


def xxd(data):
    rows = []
    for offset in range(0, len(data), 16):
        chunk = data[offset : offset + 16]
        words = " ".join(chunk[i : i + 2].hex() for i in range(0, len(chunk), 2))
        rows.append(f"{offset:08x}: {words:<39}  {ascii_column(chunk)}")
    return "\n".join(rows)


def hexdump_c(data):
    rows = []
    for offset in range(0, len(data), 16):
        chunk = data[offset : offset + 16]
        rows.append(f"{offset:08x}  {' '.join(f'{b:02x}' for b in chunk):<48} |{ascii_column(chunk)}|")
    return "\n".join(rows)


def xxd_plain(data):
    return "\n".join(textwrap.wrap(data.hex(), 60))


def od_c(data):
    return "\n".join(" ".join(f"{chr(b):>3}" for b in data[i : i + 16]) for i in range(0, len(data), 16))


@pytest.mark.parametrize("dump", [gnu_base64, openssl_base64, xxd, hexdump_c, xxd_plain])
def test_both_tokens_of_a_decoy_file_survive_common_dump_tools(dump):
    reader = ht.Scanner([decoy for decoy in DECOYS if decoy.token in (FIRST, SECOND)])
    found = reader.spans(dump(decoy_bytes()).encode())
    assert len(found) == 2, dump.__name__


def test_od_c_spacing_is_not_found():
    assert scanner().spans(od_c(decoy_bytes()).encode()) == []  # a known gap, pinned


@pytest.mark.parametrize("alignment", [0, 1, 2])
def test_base64_without_line_breaks_in_every_alignment(alignment):
    data = b"x" * alignment + FIRST.encode() + b"tail"
    hit = scanner().check(base64.b64encode(data))
    assert hit is not None and hit.form == "base64"


def test_hex_in_both_cases_from_thirty_two_characters():
    hexed = FIRST.encode().hex()
    assert scanner().check(hexed.upper()).form == "hex"
    assert scanner().check("0x" + hexed[:32] + " ") == ht.Hit("H1", "hex", True, ht.CURRENT)
    assert scanner().check(hexed[:31] + " ") is None


def test_mask_replaces_every_form_and_keeps_the_rest():
    text = f"a {FIRST} b {base64.b64encode(b'q' + SECOND.encode()).decode()} c {FIRST[:20]}"
    masked, hit = scanner().mask(text)
    assert hit == ht.Hit("H1", "raw", False, ht.CURRENT)
    assert scanner().check(masked) is None
    assert masked.startswith("a **** b ") and masked.endswith(" c ****")
    assert scanner().mask("nothing here") == ("nothing here", None)


def test_token_forms_feed_the_store_masking_list():
    forms = ht.token_forms(FIRST)
    raw = FIRST.encode()
    assert FIRST in forms and FIRST[:16] in forms
    assert raw.hex() in forms and raw.hex()[:32].upper() in forms
    for alignment in range(3):
        encoded = base64.b64encode(b"z" * alignment + raw).decode()
        assert any(form in encoded for form in forms if form not in (FIRST, FIRST[:16]))


def test_tripped_error_is_a_policy_violation_with_a_fixed_sentence():
    hit = ht.Hit("H2", "base64", True, ht.RETIRED)
    error = ht.HoneytokenTripped(hit, stream="stdout", tool="Codex")
    assert error.code is ErrorCode.POLICY_VIOLATION and not error.retryable
    assert error.kind == "honeytoken" and error.place == "H2"
    assert str(error) == ht.TRIPPED.format(tool="Codex", place="api-tokens.json")
    assert set(error.fields()) == {"place", "form", "partial", "generation", "stream"}
    assert str(ht.HoneytokenTripped(hit, stream="changed_file")).startswith("AI 도구가 바꾼 파일에")
    assert str(ht.HoneytokenTripped(hit, stream="publish")).startswith("게시할 변경에")


def test_sentences_follow_cause_then_action():
    for sentence in (ht.TRIPPED, ht.CHANGED_FILE, ht.PUBLISH, ht.OUTBOUND, ht.STUDIO_INPUT, ht.TAMPERED, ht.UNAVAILABLE):
        assert sentence.endswith(".") and sentence.count(". ") >= 1


def test_scanner_refuses_a_malformed_decoy():
    with pytest.raises(ValueError):
        ht.Scanner([ht.Decoy("short", "H1", ht.CURRENT)])
    assert ht.Scanner([]).empty and ht.Scanner([]).check("anything") is None


def test_repository_text_holds_no_match():
    """FP2: every tracked text file with freshly made tokens."""
    files = subprocess.run(["git", "ls-files", "-z"], cwd=ROOT, capture_output=True, check=True).stdout
    reader = ht.Scanner(generation(token("")[: ht.ANCHOR_LENGTH]))
    scanned = 0
    for name in files.decode().split("\0"):
        path = ROOT / name
        if not name or not path.is_file() or path.stat().st_size > 4 * 1024 * 1024:
            continue
        data = path.read_bytes()
        if b"\0" in data[:4096]:
            continue
        assert reader.spans(data) == [], name
        scanned += 1
    assert scanned > 200


def test_random_corpora_hold_no_match_and_fit_the_budget(time_budget):
    """FP2 and the budget (plan §4 ⑪): 64 MiB through a stream in 64 KiB reads, nine
    generations sharing the installation's anchor, in under 2 s of CPU (1 s on a quiet machine)."""
    nine = [decoy for label in range(9) for decoy in generation(ANCHOR, ht.CURRENT if label == 0 else ht.RETIRED)]
    corpus = base64.b64encode(os.urandom(48 * 1024 * 1024))
    for name, data in (
        ("base32", base64.b32encode(os.urandom(2 * 1024 * 1024))),
        ("hex", os.urandom(4 * 1024 * 1024).hex().encode()),
        ("base64", corpus),
    ):
        assert ht.Scanner(nine).spans(data) == [], name
    for decoys, budget in ((nine, 1.0), (DECOYS, 1.0)):
        stream = ht.Scanner(decoys).stream()
        started = time.process_time()
        for offset in range(0, len(corpus), 65536):
            stream.feed(corpus[offset : offset + 65536])
        spent = time.process_time() - started
        assert spent < time_budget(budget), (len(decoys), spent)


@pytest.mark.parametrize(
    "unit",
    [
        pytest.param(ANCHOR.encode(), id="anchor"),
        pytest.param(ANCHOR.encode().hex().encode(), id="hex-anchor"),
        pytest.param(FIRST[:15].encode() + b" ", id="fifteen-characters"),
    ],
)
def test_input_built_to_slow_the_scan_stays_within_budget(unit, time_budget):
    """Adversarial input (review round 1): repeating the anchor or a near-miss prefix is rejected
    inside the regular expression engine; 64 MiB under 2 s of CPU (the plan's slow-CI figure)."""
    nine = [decoy for label in range(9) for decoy in generation(ANCHOR, ht.CURRENT if label == 0 else ht.RETIRED)]
    data = (unit * (64 * 1024 * 1024 // len(unit) + 1))[: 64 * 1024 * 1024]
    stream = ht.Scanner(nine).stream()
    started = time.process_time()
    for offset in range(0, len(data), 65536):
        assert stream.feed(data[offset : offset + 65536]) is None
    spent = time.process_time() - started
    assert spent < time_budget(2.0), spent


def test_check_and_mask_leave_the_shared_hit_alone():
    reader = scanner()
    assert reader.check(FIRST) is not None and reader.mask(FIRST)[1] is not None
    assert reader.hit is None and reader.stream().feed(b"clean") is None
