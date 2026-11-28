"""The shared `.env` parser gives what Gemini CLI's bundled dotenv gives (T-58, D12).

tests/fixtures/dotenv_golden.json was written by scripts/verify_gemini_env.py from the real
dotenv inside the Gemini CLI bundle (version in its "source"); no Node is needed here."""

import json
from pathlib import Path

import pytest

from agent_dev.domain import dotenv_format

GOLDEN = json.loads((Path(__file__).parent / "fixtures" / "dotenv_golden.json").read_text(encoding="utf-8"))


def test_golden_names_the_dotenv_it_came_from():
    assert "dotenv 17.1.0" in GOLDEN["source"] and "gemini-cli 0.71.1" in GOLDEN["source"]


@pytest.mark.parametrize("case", GOLDEN["cases"], ids=lambda case: case["input"][:24])
def test_parse_matches_dotenv(case):
    assert dotenv_format.parse(case["input"]) == case["output"]


def test_parse_bytes_keeps_going_past_invalid_utf8_like_node():
    assert dotenv_format.parse_bytes(b"\xef\xbb\xbfA=1\nB=\xff\nC=3") == {"A": "1", "B": "\ufffd", "C": "3"}


def test_javascript_meanings_python_would_change():
    # \w is ASCII in JavaScript: a non-ASCII name is not a name
    assert dotenv_format.parse("이름=1\nA=2") == {"A": "2"}
    # JavaScript trim and \s include no-break space and U+FEFF
    assert dotenv_format.parse("A=\u00a0x\u00a0") == {"A": "x"}
    # a JavaScript object ignores __proto__
    assert dotenv_format.parse("__proto__=x\nB=1") == {"B": "1"}


def test_names_anywhere_is_a_superset_of_parse():
    text = 'A="one\nINNER=two"\n  export B: 3\nC :4\n# D=5\nE'
    names = dotenv_format.names_anywhere(text)
    assert set(dotenv_format.parse(text)) <= set(names)
    assert {"A", "INNER", "B", "C"} <= set(names) and "D" not in names and "E" not in names
    for case in GOLDEN["cases"]:
        assert set(case["output"]) <= set(dotenv_format.names_anywhere(case["input"]))
