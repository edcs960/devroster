"""T-22 1/2: wording edits change display text only and re-confirm what stayed valid."""

import copy
import json
import os
import re
import shutil
import sqlite3
import subprocess
from pathlib import Path

import pytest
from conftest import browser_timeout

from agent_dev.adapters import studio_handoff as sh
from agent_dev.adapters.workspace_locator import workspace_locations
from agent_dev.domain import wording
from agent_dev.domain.content import digest
from agent_dev.domain.studio import StudioError, skipped_document
from tests.test_studio import BRIEF, http_studio, mockup, request, seed, specifications, studio  # noqa: F401


def run(items, spec=None, mock=None):
    spec = specifications() if spec is None else spec
    mock = mockup() if mock is None else mock
    return wording.plan(spec, mock, wording.pairs(items), BRIEF)


# Domain ---------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("items", "message"),
    [
        ([], "1~20쌍"),
        ([{"old": "a", "new": "b"}] * 21, "1~20쌍"),
        ([{"old": " ", "new": "b"}], "비울 수 없고"),
        ([{"old": "a" * 201, "new": "b"}], "200자"),
        ([{"old": "a", "new": "b\nc"}], "줄바꿈"),
        ([{"old": "a", "new": "a"}], "같습니다"),
        ([{"old": "a", "new": "b"}, {"old": "a", "new": "c"}], "두 번"),
        ([{"old": "a"}], "형식"),
        ([{"old": "a", "new": 1}], "형식"),
    ],
)
def test_pairs_are_bounded_single_line_and_unique(items, message):
    with pytest.raises(StudioError, match=message):
        wording.pairs(items)


def test_only_display_text_changes_and_values_are_reported_as_left_alone():
    mock = mockup()
    form = mock["screens"][1]["elements"]
    form[1]["text"] = "메모 제목 기본값"  # an input's text is its initial value
    form[1]["placeholder"] = "메모 제목을 입력"
    mock["screens"][0]["elements"][3]["columns"] = ["메모 제목", "작성일"]
    result = run([{"old": "메모", "new": "노트"}], mock=mock)
    spec, new_mock = result["spec"], result["mock"]
    assert spec["requirements"][0]["title"] == "노트 저장"
    assert spec["screens"][0]["title"] == "노트 목록"
    assert new_mock["screens"][0]["title"] == "노트 목록"
    assert new_mock["screens"][1]["elements"][1]["label"] == "노트 제목"
    assert new_mock["screens"][1]["elements"][1]["text"] == "메모 제목 기본값"
    assert new_mock["screens"][1]["elements"][1]["placeholder"] == "메모 제목을 입력"
    assert new_mock["screens"][0]["elements"][3]["columns"] == ["메모 제목", "작성일"]
    assert new_mock["screens"][0]["elements"][3]["rows"] == mockup()["screens"][0]["elements"][3]["rows"]
    left = {(x["where"], x["id"], x["field"]): x["reason"] for x in result["excluded"]}
    assert left[("element", "title-input", "text")] == "입력 초기값·값"
    assert left[("element", "title-input", "placeholder")] == "입력 안내 문구"
    assert left[("element", "memo-table", "columns")] == "선택지·표 열"
    for name in wording.EXCLUDED_DOCUMENTS:
        assert spec["documents"][name] == specifications()["documents"][name]
        assert ("document", name, "") in left
    assert spec["documents"]["사용자요구사항정의서"] != specifications()["documents"]["사용자요구사항정의서"]


def test_display_kinds_change_their_text():
    result = run([{"old": "한눈에", "new": "한 번에"}])
    assert result["mock"]["screens"][0]["elements"][0]["text"] == "팀의 할 일을 한 번에 확인하세요."
    assert result["spec"] is None  # nothing in the spec matched


def test_replacement_is_simultaneous_longest_first_and_never_chains():
    spec = specifications()
    spec["requirements"][0]["description"] = "메모 목록과 메모"
    result = run([{"old": "메모", "new": "목록"}, {"old": "목록", "new": "리스트"}, {"old": "메모 목록", "new": "노트함"}], spec=spec)
    assert result["spec"]["requirements"][0]["description"] == "노트함과 목록"


def test_source_quotes_questions_and_brief_are_never_changed():
    spec = specifications(questions=[{"id": "Q1", "question": "메모 보관 기간은?", "answer": "메모는 1년"}])
    result = run([{"old": "제목과 내용을 입력", "new": "제목·내용 입력"}], spec=spec)
    assert result["spec"]["requirements"][0]["source_quote"] == "제목과 내용을 입력"
    assert result["spec"]["questions"] == spec["questions"]
    left = {(x["where"], x["field"]) for x in result["excluded"]}
    assert ("requirement", "source_quote") in left
    result = run([{"old": "메모", "new": "노트"}], spec=spec)
    assert result["spec"]["questions"] == spec["questions"]


@pytest.mark.parametrize(
    ("items", "message"),
    [
        ([{"old": "REQ", "new": "R"}], "REQ-001"),
        ([{"old": "SCR-list", "new": "화면"}], "SCR-list"),
        ([{"old": "메모", "new": "REQ-009 노트"}], "REQ-009"),
        ([{"old": "메모", "new": "REQ-001:AC-01"}], "REQ-001:AC-01"),
        ([{"old": "메모", "new": "노트 save"}], "save"),
    ],
)
def test_identifiers_are_never_touched_or_invented(items, message):
    spec = specifications()
    with pytest.raises(StudioError, match=message):
        run(items, spec=spec)


@pytest.mark.parametrize(
    ("extra", "items"),
    [
        ("REQ-001 뒤의 문구\n", [{"old": " 뒤의", "new": "9 뒤의"}]),  # joins onto an id: REQ-0019
        ("요구-001 항목\n", [{"old": "요구", "new": "REQ"}]),  # makes a new id with the text after it
        ("SCR-list 화면\n", [{"old": " 화면", "new": "s 화면"}]),  # SCR-lists
        ("버튼 save 설명\n", [{"old": "버튼 ", "new": "버튼x"}]),  # glues onto an element id: xsave
    ],
)
def test_ids_cannot_change_through_the_text_around_them(extra, items):
    spec = specifications()
    spec["documents"]["정책정의서"] = "# 정책정의서\n\nREQ-001 REQ-002 SCR-list SCR-form 설명 문단\n\n" + extra
    with pytest.raises(StudioError, match="ID"):
        run(items, spec=spec)


@pytest.mark.parametrize(
    ("extra", "items"),
    [
        ("주소 https://example.com/ 도움말\n", [{"old": " 도움말", "new": "도움말"}]),  # the URL swallows the word
        ("주소 www.example.com 안내\n", [{"old": " 안내", "new": "/안내"}]),
        ("메일 help@example.com 문의\n", [{"old": " 문의", "new": "x 문의"}]),
        ("링크 example 설명\n", [{"old": " 설명", "new": ":설명"}]),  # a new scheme: address
    ],
)
def test_addresses_cannot_change_through_the_text_around_them(extra, items):
    spec = specifications()
    spec["documents"]["정책정의서"] = "# 정책정의서\n\nREQ-001 REQ-002 SCR-list SCR-form 설명 문단\n\n" + extra
    try:  # refused, or the text touching the address is left as it was
        after = run(items, spec=spec)["spec"]["documents"]["정책정의서"]
    except StudioError as error:
        assert re.search("주소|경계|찾지 못했습니다", str(error))
    else:
        assert after.endswith(extra)
    spec = specifications()
    spec["requirements"][0]["description"] = extra.strip()
    with pytest.raises(StudioError, match="주소"):
        run(items, spec=spec)


def test_ids_cannot_change_in_fields_either():
    spec = specifications()
    spec["requirements"][0]["description"] = "REQ-002 뒤의 동작"
    with pytest.raises(StudioError, match="ID"):
        run([{"old": " 뒤의", "new": "9 뒤의"}], spec=spec)


def test_new_text_with_plain_words_is_fine():
    assert run([{"old": "메모", "new": "Memo REQ"}])["replaced"]


def test_documents_keep_code_diagrams_links_and_quotes():
    spec = specifications()
    body = (
        "# 사용자인터페이스설계서\n\n메모 화면은 목록과 등록으로 나뉜다. REQ-001 REQ-002 SCR-list SCR-form\n\n"
        "```mermaid\nflowchart LR\n  메모목록 --> 메모등록\n```\n\n"
        "~~~\n메모 코드\n~~~\n\n"
        "인라인 `메모Store` 이름과 [메모 안내](https://example.com/메모) 링크.\n\n"
        "> 기획서: 메모를 저장한다\n\n<span>메모</span>\n"
    )
    spec["documents"]["사용자인터페이스설계서"] = body
    result = run([{"old": "메모", "new": "노트"}], spec=spec)
    after = result["spec"]["documents"]["사용자인터페이스설계서"]
    assert "노트 화면은 목록과 등록으로" in after
    assert "메모목록 --> 메모등록" in after and "메모 코드" in after
    # A block with inline Markdown (code, link) is left whole, its link text included.
    assert "인라인 `메모Store` 이름과 [메모 안내](https://example.com/메모) 링크." in after
    assert "> 기획서: 메모를 저장한다" in after and "<span>메모</span>" in after
    left = [x for x in result["excluded"] if x["id"] == "사용자인터페이스설계서"]
    assert left and left[0]["reason"] == "코드·다이어그램·인용·링크" and left[0]["count"] == 8
    doc = next(d for d in result["documents"] if d["name"] == "사용자인터페이스설계서")
    assert doc["count"] == 1 and doc["samples"][0]["before"] != doc["samples"][0]["after"]


def test_documents_keep_indented_code_reference_links_and_unclosed_targets():
    spec = specifications()
    body = (
        "# 사용자인터페이스설계서\n\n메모 화면. REQ-001 REQ-002 SCR-list SCR-form\n\n"
        "    메모Store.delete_all()\n\t메모 탭 코드\n\n"
        "[여러 줄 링크](docs/\n메모.md) 와 [닫히지 않은 링크](docs/메모\n\n"
        "[안내][메모] 와 [메모] 와 [메모][] 를 본다.\n\n[메모]: https://example.com/a\n\n"
        "<!-- 메모\n주석 -->\n<div\n title=\"메모\">본문</div>\n"
    )
    spec["documents"]["사용자인터페이스설계서"] = body
    after = run([{"old": "메모", "new": "노트"}], spec=spec)["spec"]["documents"]["사용자인터페이스설계서"]
    assert "노트 화면." in after
    for kept in ("    메모Store.delete_all()", "\t메모 탭 코드", "(docs/\n메모.md)", "(docs/메모", "[안내][메모]", "[메모] 와 [메모][]",
                 "[메모]: https", "<!-- 메모\n주석 -->", 'title="메모"'):
        assert kept in after, kept
    assert "[여러 줄 링크]" in after and "본문" in after


def test_documents_keep_nested_link_targets_html_code_and_lazy_quote_lines():
    spec = specifications()
    body = (
        "# 사용자인터페이스설계서\n\n메모 화면. REQ-001 REQ-002 SCR-list SCR-form\n\n"
        "[열기](docs/(v1)/메모.md) 다음 메모\n\n"
        "<pre>메모Store.delete_all()\n메모</pre>\n\n"
        "설명 <code>메모Api</code> 끝\n\n"
        "> 기획서 원문\n메모를 반드시 삭제한다.\n\n"
        "[이스케이프](docs/\\)메모.md) 뒤\n"
    )
    spec["documents"]["사용자인터페이스설계서"] = body
    after = run([{"old": "메모", "new": "노트"}], spec=spec)["spec"]["documents"]["사용자인터페이스설계서"]
    assert "노트 화면." in after and "[열기](docs/(v1)/메모.md) 다음 메모" in after
    for kept in ("(docs/(v1)/메모.md)", "<pre>메모Store.delete_all()\n메모</pre>", "<code>메모Api</code>", "메모를 반드시 삭제한다.",
                 "(docs/\\)메모.md)"):
        assert kept in after, kept


def test_documents_keep_code_across_blank_lines_in_lists_and_multiline_definitions():
    spec = specifications()
    body = (
        "# 사용자인터페이스설계서\n\n메모 화면. REQ-001 REQ-002 SCR-list SCR-form\n\n"
        "<pre>\n\n메모Store.delete_all()\n\n</pre>\n\n"
        "- 목록 항목 메모\n- ~~~python\n  메모Store.delete_all()\n\n  메모 더\n  ~~~\n\n"
        "> 1. 인용 목록\n>    ```\n>    메모 인용 코드\n>    ```\n\n"
        "<SCRIPT>\n\nvar 메모 = 1;\n\n</script>\n\n"
        "[안내][메모]\n\n[메모]:\n  docs/메모.md\n  \"메모 제목\"\n\n"
        "마지막 메모\n"
    )
    spec["documents"]["사용자인터페이스설계서"] = body
    result = run([{"old": "메모", "new": "노트"}], spec=spec)
    after = result["spec"]["documents"]["사용자인터페이스설계서"]
    # Everything from the first <pre> to the end is left alone, the list item too.
    assert "노트 화면." in after and "- 목록 항목 메모" in after and "마지막 메모" in after
    for kept in ("<pre>\n\n메모Store.delete_all()\n\n</pre>", "  메모Store.delete_all()\n\n  메모 더\n  ~~~",
                 ">    메모 인용 코드", "var 메모 = 1;", "[안내][메모]", "[메모]:\n  docs/메모.md\n  \"메모 제목\""):
        assert kept in after, kept


def test_documents_keep_mixed_backtick_code_multiline_labels_and_addresses():
    spec = specifications()
    body = (
        "# 사용자인터페이스설계서\n\n메모 화면. REQ-001 REQ-002 SCR-list SCR-form\n\n"
        "설명 ` alpha ``` beta `` 메모Store.delete_all() `\n\n"
        "[안내][doc label]\n\n[doc\n label]: docs/메모.md\n\n"
        "[안내][a\\]b]\n\n[a\\]b]: docs/메모2.md\n\n"
        "주소 mailto:메모@example.com 과 www.example.com/메모 와 ftp://host/메모 그리고 메모@example.kr\n"
    )
    spec["documents"]["사용자인터페이스설계서"] = body
    after = run([{"old": "메모", "new": "노트"}], spec=spec)["spec"]["documents"]["사용자인터페이스설계서"]
    assert "노트 화면." in after
    for kept in ("`` 메모Store.delete_all() `", "docs/메모.md", "docs/메모2.md", "mailto:메모@example.com", "www.example.com/메모",
                 "ftp://host/메모", "메모@example.kr"):
        assert kept in after, kept


def _doc_with(extra):
    spec = specifications()
    spec["documents"]["사용자인터페이스설계서"] = "# 사용자인터페이스설계서\n\n메모 화면. REQ-001 REQ-002 SCR-list SCR-form\n\n" + extra
    return spec


@pytest.mark.parametrize(
    "extra",
    [
        "~~~python\nprint(\"\"\"\n    ~~~\n\"\"\")\n\n메모Store.delete_all()\n~~~\n",  # indented fence inside code
        "- ~~~\n  code\n- 메모Store.delete_all()\n  ~~~\n",  # list-item fence closed only at its column
        "> ```\n```\n메모Store.delete_all()\n> ```\n",  # a close outside the quote is not a close
        "<pre>first</pre><pre>\n\n메모Store.delete_all()\n\n</pre>\n",
        '<pre title="</pre>">\n\n메모Store.delete_all()\n\n</pre>\n',
        "</pre>\n\n<pre>\n\n메모Store.delete_all()\n",  # unclosed: to the end
        '<pre title="</pre>">\n\n메모Store.delete_all()\n',  # a close only inside an attribute
        "<code>a</code> 설명\n\n메모Store.delete_all()\n",  # after the first tag nothing is trusted
        "<!--\n~~~\n-->\n\n~~~\n\n메모Store.delete_all()\n\n~~~\n",  # a fence inside a comment
        "<div>\n~~~\n</div>\n\n~~~\n\n메모Store.delete_all()\n\n~~~\n",  # a fence-like line inside HTML
        "```a`b\n\n```\n\n메모Store.delete_all()\n\n```\n",  # an invalid opener (backtick in its info)
        "[a]: /url \"title\n~~~\n\"\n\n~~~\n\n메모Store.delete_all()\n\n~~~\n",  # a fence-like line in a definition
        "    ~~~\n\n~~~\n\n메모Store.delete_all()\n\n~~~\n",  # a fence-like line in indented code
        "\t```\n\n```\n\n메모Store.delete_all()\n\n```\n",  # the same with a tab
        "- ~~~\n  old code\n\n목록 끝\n\n  ~~~\n\n메모Store.delete_all()\n\n  ~~~\n",  # list fence left open
        "~~~\ncode\n  ~~~\n\n~~~\n\n메모Store.delete_all()\n\n~~~\n",  # a close at 2 spaces is ambiguous
        " ~~~python\nx = 1\n    ~~~\ny = 2\n\n메모Store.delete_all()\n ~~~\n",  # opener at 1, fake close at 4
        "   ```\nx = 1\n      ```\n\n메모Store.delete_all()\n\n```\n",  # opener at 3, fake close at 6
        "- ~~~\n  a\n      ~~~\n\n  메모Store.delete_all()\n  ~~~\n",  # list item: fake close 4 past its column
        " \t메모Store.delete_all()\n",  # a space then a tab: indented code
        "- 항목\n\n      메모Store.delete_all()\n",  # indented code inside a list item
        "> \t\t메모Store.delete_all()\n",  # indented code inside a quote
    ],
)
def test_code_regions_hold_against_fake_closes_and_reopened_tags(extra):
    after = run([{"old": "메모", "new": "노트"}], spec=_doc_with(extra))["spec"]["documents"]["사용자인터페이스설계서"]
    assert "노트 화면." in after and "메모Store.delete_all()" in after


@pytest.mark.parametrize("new", ["$5", "메모&amp;", "메모|노트", "[메모](https://example.com/new)", "<b>노트</b>", "**노트**", "노트_1", "`노트`", "# 노트"])
def test_markdown_characters_are_never_added_or_removed(new):
    with pytest.raises(StudioError, match="Markdown 기호"):
        wording.pairs([{"old": "메모", "new": new}])
    with pytest.raises(StudioError, match="Markdown 기호"):
        wording.pairs([{"old": new, "new": "메모"}])


@pytest.mark.parametrize(
    ("extra", "items"),
    [
        ("메모 - 항목\n", [{"old": "메모 ", "new": ""}]),  # would start a list
        ("메모 1. 항목\n", [{"old": "메모 ", "new": ""}]),  # an ordered list
        ("첫 줄\n메모 ---\n", [{"old": "메모 ", "new": ""}]),  # a setext heading / rule
        ("첫 줄\n메모\n둘째 줄\n", [{"old": "메모", "new": " "}]),  # a blank line splitting the paragraph
        ("| 이름 | 값 |\n| --- | --- |\n| 메모 | 1 |\n", [{"old": "---", "new": "—"}]),  # a table rule
        ("메모 설명 문단\n", [{"old": "메모", "new": "    노트"}]),  # indentation that makes code
        ("메모 줄 끝  \n다음 줄\n", [{"old": "끝  ", "new": "끝"}]),  # a hard line break
        ("항목 | 설명 |비고\n--- | ---\n값 | 뜻\n", [{"old": "비고", "new": ""}]),  # a paragraph becoming a table
        ("항목 | 설명 |비고\n--- | ---\n값 | 뜻\n", [{"old": "비고", "new": " "}]),
        ("- 주의 - 항목\n", [{"old": "주의 ", "new": ""}]),  # a nested list inside a list item
        ("- 주의    설명\n", [{"old": "주의", "new": ""}]),  # code inside a list item
    ],
)
def test_document_structure_must_stay_the_same(extra, items):
    with pytest.raises(StudioError, match="문서 구조"):
        run(items, spec=_doc_with(extra))


@pytest.mark.parametrize("odd", ["\x0c", "\x0b", "\x1c", "\x85", "\u2028", "\u2029", "\u3000", "\u00a0", "\u200b", "\r"])
def test_documents_with_odd_line_or_space_characters_are_left_alone_from_there(odd):
    tails = [
        "```\nx" + odd + "```\n\nSECRETKEY = 메모 코드\n\n```\n",  # a fence that does not end where Python splits
        "> 인용 시작\n" + odd + "\n메모 인용 계속\n",  # a blank-looking line that is not blank
        "설명 줄" + odd + "메모. 항목\n",  # a line break Markdown may not see
    ]
    if odd == "\r":
        tails.pop(1)  # "\n\r\n" is a real blank line (CRLF) in Markdown too
    for tail in tails:
        spec = _doc_with(tail)
        after = run([{"old": "메모", "new": "노트"}], spec=spec)["spec"]["documents"]["사용자인터페이스설계서"]
        assert "노트 화면." in after
        assert after.endswith(tail), repr(tail)


@pytest.mark.parametrize("odd", ["\u2028", "\u202e", "\u200b", "\x00", "\x0c", "\t", "\u3000", "\u00a0", "\ufeff"])
def test_pairs_refuse_control_invisible_and_special_space_characters(odd):
    with pytest.raises(StudioError, match="특수 공백"):
        wording.pairs([{"old": "메모", "new": "노" + odd + "트"}])
    with pytest.raises(StudioError, match="특수 공백"):
        wording.pairs([{"old": "메" + odd + "모", "new": "노트"}])


def test_pairs_that_cancel_out_change_nothing_and_are_refused():
    with pytest.raises(StudioError, match="찾지 못했습니다"):
        run([{"old": "메", "new": "메모"}, {"old": "모", "new": ""}])


def test_long_unbroken_text_is_analysed_quickly():
    import time

    spec = specifications()
    spec["documents"]["정책정의서"] += "\n\n메모 그림 ![화면](data:image/png;base64," + "A" * 35000 + ")\n\n" + "x@" * 10000 + "\n"
    started = time.process_time()
    run([{"old": "메모", "new": "노트"}], spec=spec)
    assert time.process_time() - started < 3


@pytest.mark.parametrize(
    "unit",
    ["`", "~", " ", "BT", ">", "[", "]", "|", "-", ":", "<", "<!--", "](", "a:", "x@", "*", "1. ", "- ", "> ", "[a]: b", "-|", " |"],
)
def test_pathological_documents_are_analysed_quickly(unit):
    import time

    unit = unit.replace("BT", chr(92) + "t")
    spec = specifications()
    body = "# 정책정의서" + chr(10) + chr(10) + "REQ-001 REQ-002 SCR-list SCR-form 메모 문단" + chr(10) + chr(10)
    spec["documents"]["정책정의서"] = body + unit * (20000 // len(unit)) + chr(10) + chr(10) + "메모 끝" + chr(10)
    started = time.process_time()
    run([{"old": "메모", "new": "노트"}], spec=spec)
    assert time.process_time() - started < 3, unit


def test_many_definitions_and_fences_are_analysed_quickly():
    import time

    spec = specifications()
    blocks = ("[a]: b" + chr(10) + chr(10) + "~~~" + chr(10) + "x" + chr(10) + "~~~" + chr(10) + chr(10)) * 1500
    spec["documents"]["정책정의서"] = "# 정책정의서" + chr(10) + chr(10) + "REQ-001 REQ-002 SCR-list SCR-form 메모" + chr(10) + chr(10) + blocks
    started = time.process_time()
    run([{"old": "메모", "new": "노트"}], spec=spec)
    assert time.process_time() - started < 3


def test_crlf_documents_cannot_gain_a_hard_break():
    spec = _doc_with("첫 줄 로그인 " + chr(13) + chr(10) + "둘째 줄" + chr(13) + chr(10))
    with pytest.raises(StudioError, match="문서 구조"):
        run([{"old": "로그인", "new": "로그인 "}], spec=spec)


@pytest.mark.parametrize("odd", [chr(92) + "u061c", chr(92) + "u0600", chr(92) + "u06dd", chr(92) + "U000e0001", chr(92) + "ue000"])
def test_documents_protect_from_any_format_or_private_character(odd):
    import ast

    char = ast.literal_eval(chr(34) + odd + chr(34))
    tail = "설명 " + char + " 메모 끝" + chr(10)
    after = run([{"old": "메모", "new": "노트"}], spec=_doc_with(tail))["spec"]["documents"]["사용자인터페이스설계서"]
    assert after.endswith(tail)


@pytest.mark.parametrize("unit", ["-@T@", "- ", "1. ", "> - "])
def test_lines_full_of_list_marks_are_analysed_quickly(unit):
    import time

    unit = unit.replace("@T@", chr(9))
    spec = specifications()
    for name in ("정책정의서", "유스케이스명세서", "시험시나리오"):
        spec["documents"][name] = "# " + name + chr(10) + unit * (55000 // len(unit)) + chr(0x1F600) + chr(10) + chr(10) + "REQ-001 REQ-002 SCR-list SCR-form 가나다" + chr(10)
    started = time.process_time()
    run([{"old": "가나다", "new": "다나가"}], spec=spec)
    assert time.process_time() - started < 3


def test_many_ids_are_matched_quickly():
    import time

    spec = specifications()
    spec["requirements"] = [
        dict(spec["requirements"][0], id=f"REQ-{i:03d}", acceptance=[f"기준 {j}" for j in range(30)]) for i in range(1, 201)
    ]
    spec["screens"][0]["requirement_ids"] = ["REQ-002"]
    spec["screens"][1]["requirement_ids"] = ["REQ-001"]
    ids = " ".join(r["id"] for r in spec["requirements"]) + " SCR-list SCR-form"
    for name in ("정책정의서", "유스케이스명세서", "시험시나리오", "요구사항추적표"):
        spec["documents"][name] = "# " + name + chr(10) + chr(10) + ids + " 마바" + chr(10) + chr(10) + "가 " * 25000 + chr(10)
    started = time.process_time()
    run([{"old": "마바", "new": "바마"}], spec=spec)
    assert time.process_time() - started < 5


@pytest.mark.parametrize("line", ["===가", "***가", "___가", "#가", "1.가", "+가", "1)가", "=== 가", "-가", "---가"])
def test_emptying_a_line_down_to_its_marks_is_refused(line):
    spec = specifications()
    spec["documents"]["사용자요구사항정의서"] += chr(10) + chr(10) + "문단 제목 줄입니다" + chr(10) + line + chr(10)
    try:  # refused, or (a block with emphasis marks) left as it was
        result = run([{"old": "가", "new": ""}], spec=spec)
    except StudioError:
        return
    assert result["spec"]["documents"]["사용자요구사항정의서"] == spec["documents"]["사용자요구사항정의서"]


@pytest.mark.parametrize(
    ("tail", "items"),
    [
        ("문서 주소 https://example.com/a" + chr(10), [{"old": "주소 ", "new": "주소"}]),
        ("문서 주소https://example.com/a" + chr(10), [{"old": "주소", "new": "주소 "}]),
        ("사이트 www.example.com" + chr(10), [{"old": "사이트 ", "new": "사이트"}]),
        ("*강조 * 문장" + chr(10), [{"old": "강조 ", "new": "강조"}]),
        ("**중요**합니다" + chr(10), [{"old": "중요", "new": "중요 "}]),
        ("~~옛말~~ 문장" + chr(10), [{"old": "옛말", "new": "옛말 "}]),
        ("밑줄 _강조_ 문장" + chr(10), [{"old": "밑줄 ", "new": "밑줄"}]),
        ("# 제목 #" + chr(10), [{"old": "제목 ", "new": "제목"}]),
        ("# 제목 #" + chr(13) + chr(10), [{"old": "제목 ", "new": "제목"}]),
        ("## 단계 ##" + chr(13) + chr(10), [{"old": "단계 ", "new": "단계"}]),
        ("&copy가 끝" + chr(10), [{"old": "가 끝", "new": "; 끝"}]),
    ],
)
def test_autolinks_emphasis_and_closing_hashes_do_not_change(tail, items):
    spec = _doc_with(tail)
    try:
        result = run(items, spec=spec)
    except StudioError:
        return
    after = (result["spec"] or spec)["documents"]["사용자인터페이스설계서"]
    assert after.endswith(tail)


def test_crlf_heading_hash_cannot_become_visible_or_hidden():
    spec = _doc_with("# 제목가#" + chr(13) + chr(10))
    try:
        result = run([{"old": "가", "new": " "}], spec=spec)
    except StudioError:
        return
    assert (result["spec"] or spec)["documents"]["사용자인터페이스설계서"].endswith("# 제목가#" + chr(13) + chr(10))


def test_too_many_spots_stop_early():
    import time

    spec = specifications()
    for name in ("정책정의서", "유스케이스명세서", "시험시나리오"):
        spec["documents"][name] = "# " + name + chr(10) + chr(10) + "REQ-001 REQ-002 SCR-list SCR-form" + chr(10) + chr(10) + ("가" + chr(10)) * 28000
    started = time.process_time()
    with pytest.raises(StudioError, match="너무 많습니다"):
        run([{"old": "가", "new": "나"}], spec=spec)
    assert time.process_time() - started < 3


@pytest.mark.parametrize("unit", [chr(10), "a" + chr(10), ">" + chr(10), "---" + chr(10), chr(13) + chr(10), "[a]:" + chr(10)])
def test_documents_with_very_many_lines_are_analysed_quickly(unit, time_budget):
    import time

    spec = specifications()
    for name in ("정책정의서", "유스케이스명세서", "시험시나리오", "용어사전", "산출물목록", "프로그램목록"):
        spec["documents"][name] = (
            "# " + name + chr(10) + chr(10) + "REQ-001 REQ-002 SCR-list SCR-form 메모 문서의 내용을 충분히 길게 적은 일반 문단입니다." + chr(10) + chr(10)
            + unit * (50000 // len(unit))
        )
    started = time.process_time()
    run([{"old": "메모", "new": "노트"}], spec=spec)
    assert time.process_time() - started < time_budget(3)


def test_document_samples_cover_every_spot_as_finally_written():
    spec = specifications()
    lines = "".join(f"메모 삭제 {i}번째 줄\n" for i in range(8))
    spec["documents"]["정책정의서"] = "# 정책정의서\n\nREQ-001 REQ-002 SCR-list SCR-form\n\n" + lines
    result = run([{"old": "메모", "new": "노트"}, {"old": "삭제", "new": "보존"}], spec=spec)
    doc = next(d for d in result["documents"] if d["name"] == "정책정의서")
    assert doc["count"] == 16 and len(doc["samples"]) == 16
    for sample in doc["samples"]:
        assert "노트 보존" in sample["after"] and "메모" not in sample["after"] and "삭제" not in sample["after"]
        assert "메모 삭제" in sample["before"]
    assert result["spec"]["documents"]["정책정의서"].count("노트 보존") == 8


def test_stand_in_documents_stay_stand_ins():
    spec = specifications()
    spec["skipped_documents"] = ["용어사전"]
    spec["documents"]["용어사전"] = skipped_document("용어사전")
    spec["failed_documents"] = ["시험시나리오"]
    result = run([{"old": "문서", "new": "자료"}, {"old": "메모", "new": "노트"}], spec=spec)
    assert result["spec"]["documents"]["용어사전"] == spec["documents"]["용어사전"]
    assert result["spec"]["documents"]["시험시나리오"] == spec["documents"]["시험시나리오"]
    assert result["spec"]["skipped_documents"] == ["용어사전"]
    left = {x["id"]: x["reason"] for x in result["excluded"] if x["where"] == "document"}
    assert left.get("시험시나리오") == "작성하지 않았거나 생성에 실패한 문서"


def test_no_hit_too_many_hits_and_invalid_results_refuse(monkeypatch):
    with pytest.raises(StudioError, match="찾지 못했습니다"):
        run([{"old": "없는 문구", "new": "x"}])
    with pytest.raises(StudioError, match="SCR-list"):  # an option-only hit is not a change either
        run([{"old": "SCR-list", "new": "x"}])
    monkeypatch.setattr(wording, "MAX_REPLACED", 3)
    with pytest.raises(StudioError, match="너무 많습니다"):
        run([{"old": "메모", "new": "노트"}])
    monkeypatch.undo()
    with pytest.raises(StudioError, match="요소 이름"):  # an emptied required label
        run([{"old": "저장", "new": ""}], spec=_without("저장"))


def _without(word):
    spec = specifications()
    for requirement in spec["requirements"]:
        requirement["title"] = requirement["title"].replace(word, "보관")
        requirement["description"] = requirement["description"].replace(word, "보관")
    spec["documents"] = {k: v.replace(word, "보관") for k, v in spec["documents"].items()}
    return spec


@pytest.mark.parametrize(
    ("path", "value"),
    [
        (("requirements", 0, "priority"), "could"),
        (("requirements", 0, "source_quote"), "x"),
        (("screens", 0, "requirement_ids", 0), "REQ-001"),
        (("documents", "인터페이스설계서"), "# x"),
        (("questions",), [{"id": "Q", "question": "q"}]),
    ],
)
def test_shape_check_rejects_anything_but_allowed_text(path, value):
    old = specifications()
    new = copy.deepcopy(old)
    target = new
    for key in path[:-1]:
        target = target[key]
    target[path[-1]] = value
    with pytest.raises(StudioError):
        wording.check_shape(old, new, wording._spec_allowed)


@pytest.mark.parametrize(("kind", "field", "allowed"), [("button", "text", True), ("input", "text", False), ("input", "label", True), ("input", "placeholder", False), ("select", "options", False)])
def test_shape_check_on_mock_fields(kind, field, allowed):
    old = mockup()
    element = old["screens"][1]["elements"][1]
    element["kind"], element["text"], element["options"] = kind, "a", ["a"]
    new = copy.deepcopy(old)
    new["screens"][1]["elements"][1][field] = ["b"] if field == "options" else "b"
    if allowed:
        wording.check_shape(old, new, wording._mock_allowed)
    else:
        with pytest.raises(StudioError):
            wording.check_shape(old, new, wording._mock_allowed)


# Application ----------------------------------------------------------------------------


def approved_project(studio):  # noqa: F811
    data = seed(studio)
    pid = data["project"]["id"]
    for screen in ("SCR-list", "SCR-form"):
        data = studio.approve_screen(pid, data["project"]["version"], 1, screen, "확정 메모")
    return pid, data


def apply(studio, pid, data, items):  # noqa: F811
    version = data["project"]["version"]
    preview = studio.wording_preview(pid, version, items)
    return preview, studio.wording_apply(pid, version, items, preview["digest"], True)


def test_apply_makes_confirmed_revisions_and_restamps_valid_screens(studio):  # noqa: F811
    pid, data = approved_project(studio)
    old_spec, old_mock = data["spec"], data["mock"]
    preview, after = apply(studio, pid, data, [{"old": "메모", "new": "노트"}])
    assert preview["spec_changed"] and preview["mock_changed"]
    assert [s["restamp"] for s in preview["screens"]] == [True, True]
    assert after["spec"]["revision"] == 2 and after["spec"]["approved"]
    assert after["mock"]["revision"] == 2 and after["mock"]["spec_revision"] == 2
    assert after["spec"]["payload"]["requirements"][0]["title"] == "노트 저장"
    for approval in after["approvals"]:
        assert approval["digest"] == digest(
            {"mock": after["mock"]["digest"], "spec": after["spec"]["digest"], "screen": approval["screen_id"]}
        )
        assert approval["note"] == "확정 메모"
    # Old revisions and their approvals are untouched.
    old = studio.store.detail(pid, mock_revision=1)
    assert old["spec"]["digest"] == old_spec["digest"] and old["mock"]["digest"] == old_mock["digest"]
    assert len(old["approvals"]) == 2
    # The handoff reader accepts the new revisions without another click.
    conn = sqlite3.connect(studio.store.path)
    conn.row_factory = sqlite3.Row
    bundle = sh._read_bundle(conn, pid)
    assert bundle["spec"]["revision"] == 2 and bundle["mock"]["revision"] == 2
    studio.bundle(pid, True)
    events = [e["kind"] for e in after["events"]]
    assert "wording.edited" in events
    edited = next(e for e in after["events"] if e["kind"] == "wording.edited")
    payload = edited["payload"] if isinstance(edited["payload"], dict) else json.loads(edited["payload"])
    assert payload["meaning_confirmed"] is True and payload["restamped"] == ["SCR-list", "SCR-form"]
    assert payload["from"] == {"spec": 1, "mock": 1} and payload["to"] == {"spec": 2, "mock": 2}


def test_protected_document_content_reaches_the_handoff_zip_unchanged(studio):  # noqa: F811
    import io
    from zipfile import ZipFile

    data = studio.create("팀 메모", BRIEF)
    pid = data["project"]["id"]
    spec = specifications()
    code = "```python\n메모Store.delete_all()\n```"
    spec["documents"]["사용자인터페이스설계서"] += "\n\n메모 설명\n\n" + code + "\n"
    with studio.store.transaction() as db:
        studio.store.insert_revision(db, "specs", pid, spec, BRIEF)
    data = studio.approve_specs(pid, studio.store.detail(pid)["project"]["version"])
    with studio.store.transaction() as db:
        studio.store.insert_revision(db, "mocks", pid, mockup(), 1)
    data = studio.store.detail(pid)
    for screen in ("SCR-list", "SCR-form"):
        data = studio.approve_screen(pid, data["project"]["version"], 1, screen)
    apply(studio, pid, data, [{"old": "메모", "new": "노트"}])
    with ZipFile(io.BytesIO(studio.bundle(pid, True))) as archive:
        document = archive.read("documents/사용자인터페이스설계서.md").decode("utf-8")
    assert code in document and "노트 설명" in document


def test_mock_only_change_keeps_the_spec_revision(studio):  # noqa: F811
    pid, data = approved_project(studio)
    _, after = apply(studio, pid, data, [{"old": "한눈에", "new": "한 번에"}])
    assert after["spec"]["revision"] == 1 and after["mock"]["revision"] == 2
    assert {a["screen_id"] for a in after["approvals"]} == {"SCR-list", "SCR-form"}


def test_spec_only_change_still_rebinds_the_mock(studio):  # noqa: F811
    pid, data = approved_project(studio)
    _, after = apply(studio, pid, data, [{"old": "등록한 메모를", "new": "저장한 메모를"}])
    assert after["spec"]["revision"] == 2 and after["mock"]["revision"] == 2
    assert after["mock"]["payload"] == data["mock"]["payload"]
    studio.bundle(pid, True)


def test_screens_with_open_change_requests_or_no_approval_need_approval_again(studio):  # noqa: F811
    data = seed(studio)
    pid = data["project"]["id"]
    data = studio.approve_screen(pid, data["project"]["version"], 1, "SCR-list")
    data = studio.add_comment(pid, data["project"]["version"], 1, "SCR-form", "save", "버튼 색", "note")
    preview, after = apply(studio, pid, data, [{"old": "메모", "new": "노트"}])
    assert {s["id"]: s["reason"] for s in preview["screens"] if not s["restamp"]} == {"SCR-form": "확정 전 화면"}
    assert [a["screen_id"] for a in after["approvals"]] == ["SCR-list"]
    # The note travelled to the new revision.
    assert [c["body"] for c in after["comments"]] == ["버튼 색"]


def test_all_comments_including_resolved_carry_with_their_state(studio):  # noqa: F811
    data = seed(studio)
    pid = data["project"]["id"]
    data = studio.add_comment(pid, data["project"]["version"], 1, "SCR-form", "save", "이름을 바꿔주세요")
    comment = data["comments"][0]["id"]
    data = studio.process_comment(pid, data["project"]["version"], 1, comment, "resolved", "반영함")
    data = studio.add_comment(pid, data["project"]["version"], 1, "SCR-list", "search", "참고만", "note")
    data = studio.approve_screen(pid, data["project"]["version"], 1, "SCR-form")
    data = studio.add_comment(pid, data["project"]["version"], 1, "SCR-list", "search", "넓혀주세요")
    preview, after = apply(studio, pid, data, [{"old": "메모", "new": "노트"}])
    assert {s["id"]: s["restamp"] for s in preview["screens"]} == {"SCR-list": False, "SCR-form": True}
    rows = {(c["body"], c["state"], c["kind"], c["resolution"]) for c in after["comments"]}
    assert rows == {
        ("이름을 바꿔주세요", "resolved", "change", "반영함"),
        ("참고만", "open", "note", ""),
        ("넓혀주세요", "open", "change", ""),
    }
    assert all(c["origin_id"] for c in after["comments"])


def test_spec_without_mock_gets_only_a_new_confirmed_spec(studio):  # noqa: F811
    data = studio.create("팀 메모", BRIEF)
    pid = data["project"]["id"]
    with studio.store.transaction() as db:
        studio.store.insert_revision(db, "specs", pid, specifications(), BRIEF)
        studio.store.bump(db, pid, "spec.generated", {})
    data = studio.approve_specs(pid, studio.store.detail(pid)["project"]["version"])
    preview, after = apply(studio, pid, data, [{"old": "메모", "new": "노트"}])
    assert preview["screens"] == [] and not preview["mock_changed"]
    assert after["spec"]["revision"] == 2 and after["spec"]["approved"] and after["mock"] is None


@pytest.mark.parametrize("case", ["unconfirmed", "unanswered", "blocking", "history"])
def test_refusals_follow_the_confirmation_rules(studio, case):  # noqa: F811
    pid, data = approved_project(studio)
    items = [{"old": "메모", "new": "노트"}]
    handed_off = None
    if case == "unconfirmed":
        payload = copy.deepcopy(data["spec"]["payload"])
        payload["requirements"][0]["title"] = "메모 저장하기"
        data = studio.save_specs(pid, data["project"]["version"], payload)
    elif case == "unanswered":
        with studio.store.transaction() as db:
            payload = specifications(questions=[{"id": "Q1", "question": "보관 기간은?", "answer": ""}])
            db.execute("UPDATE specs SET payload=?,digest=? WHERE project_id=?", (json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":")), digest(payload), pid))
    elif case == "blocking":
        with studio.store.transaction() as db:
            db.execute("INSERT INTO reviews VALUES('R',?,1,'[]','[]',1,0,0)", (pid,))
            db.execute(
                "INSERT INTO findings VALUES('F','R',?,1,'scope','high','requirement','REQ-001','t','d','s','[]',1,'open','',0)",
                (pid,),
            )
    elif case == "history":
        apply(studio, pid, data, [{"old": "한눈에", "new": "한 번에"}])
        with studio.store.transaction() as db:
            db.execute("UPDATE projects SET mock_revision=1 WHERE id=?", (pid,))
        data = studio.store.detail(pid)
    version = studio.store.detail(pid)["project"]["version"]
    with pytest.raises(StudioError) as error:
        studio.wording_preview(pid, version, items, handed_off)
    assert error.value.status == 409


def test_a_handoff_committed_while_the_edit_waits_for_the_studio_lock_is_seen(studio, tmp_path):  # noqa: F811
    import threading
    import time

    pid, data = approved_project(studio)
    items = [{"old": "메모", "new": "노트"}]
    version = data["project"]["version"]
    preview = studio.wording_preview(pid, version, items, lambda: False)
    canonical = tmp_path / "canonical.db"
    with sqlite3.connect(canonical) as db:
        db.execute("CREATE TABLE handoff_imports(id TEXT, source_studio_id TEXT)")

    def handed_off():
        with sqlite3.connect(canonical) as db:
            return db.execute("SELECT 1 FROM handoff_imports WHERE source_studio_id=?", (pid,)).fetchone() is not None

    locked, done = threading.Event(), threading.Event()

    def handoff():  # like studio_handoff.commit: Studio write lock held through the canonical commit
        conn = sqlite3.connect(studio.store.path, timeout=10)
        conn.execute("BEGIN IMMEDIATE")
        locked.set()
        time.sleep(0.2)
        with sqlite3.connect(canonical) as db:
            db.execute("INSERT INTO handoff_imports VALUES('I',?)", (pid,))
        conn.rollback()
        conn.close()
        done.set()

    thread = threading.Thread(target=handoff)
    thread.start()
    locked.wait(5)
    assert not handed_off()  # a check made before the lock would have said "not handed off"
    # Since T-22 2/2 a handed-off project may be edited, but not with a preview made before.
    with pytest.raises(StudioError, match="미리보기"):
        studio.wording_apply(pid, version, items, preview["digest"], True, handed_off)
    thread.join(5)
    assert done.is_set()
    assert studio.store.detail(pid)["spec"]["revision"] == 1


def test_handoff_gate_findings_are_shown_not_blocking(studio):  # noqa: F811
    pid, data = approved_project(studio)
    with studio.store.transaction() as db:
        db.execute("INSERT INTO reviews VALUES('R',?,1,'[]','[]',1,0,0)", (pid,))
        db.execute(
            "INSERT INTO findings VALUES('F','R',?,1,'mockup','high','screen','SCR-list','화면 불일치','d','s','[]',1,'open','',0)",
            (pid,),
        )
    preview = studio.wording_preview(pid, data["project"]["version"], [{"old": "메모", "new": "노트"}])
    assert [f["title"] for f in preview["handoff_findings"]] == ["화면 불일치"]


def test_preview_takes_no_write_lock_and_apply_rechecks_after_the_analysis(studio, monkeypatch):  # noqa: F811
    pid, data = approved_project(studio)
    items = [{"old": "메모", "new": "노트"}]
    version = data["project"]["version"]
    original = studio.store.transaction

    def forbidden():
        raise AssertionError("preview must not take the write lock")

    monkeypatch.setattr(studio.store, "transaction", forbidden)
    preview = studio.wording_preview(pid, version, items)
    monkeypatch.setattr(studio.store, "transaction", original)
    # A change saved while the (lock-free) analysis runs makes the apply refuse.
    analyse = wording.plan

    def plan_and_change(*args):
        result = analyse(*args)
        studio.add_comment(pid, version, 1, "SCR-form", "save", "분석 중에 남긴 의견")
        return result

    monkeypatch.setattr(wording, "plan", plan_and_change)
    with pytest.raises(StudioError) as error:
        studio.wording_apply(pid, version, items, preview["digest"], True)
    assert error.value.status == 409
    assert studio.store.detail(pid)["spec"]["revision"] == 1


def test_stale_or_unconfirmed_apply_writes_nothing(studio):  # noqa: F811
    pid, data = approved_project(studio)
    items = [{"old": "메모", "new": "노트"}]
    version = data["project"]["version"]
    preview = studio.wording_preview(pid, version, items)
    with pytest.raises(StudioError, match="확인해주세요"):
        studio.wording_apply(pid, version, items, preview["digest"], "yes")
    with pytest.raises(StudioError, match="다시 미리보기"):
        studio.wording_apply(pid, version, [{"old": "메모", "new": "노트북"}], preview["digest"], True)
    other = studio.create("다른 프로젝트", BRIEF)["project"]["id"]
    with pytest.raises(StudioError):
        studio.wording_apply(other, version, items, preview["digest"], True)
    assert studio.store.detail(pid)["project"]["version"] == version


def test_failure_mid_apply_rolls_everything_back(studio, monkeypatch):  # noqa: F811
    pid, data = approved_project(studio)
    items = [{"old": "메모", "new": "노트"}]
    version = data["project"]["version"]
    preview = studio.wording_preview(pid, version, items)
    original = studio.store.bump

    def bump(db, project_id, kind, payload):
        if kind == "wording.edited":
            raise RuntimeError("disk full")
        return original(db, project_id, kind, payload)

    monkeypatch.setattr(studio.store, "bump", bump)
    with pytest.raises(RuntimeError):
        studio.wording_apply(pid, version, items, preview["digest"], True)
    after = studio.store.detail(pid)
    assert after["project"]["version"] == version
    assert after["spec"]["revision"] == 1 and after["mock"]["revision"] == 1
    with studio.store.transaction() as db:
        assert db.execute("SELECT COUNT(*) FROM approvals").fetchone()[0] == 2
        assert db.execute("SELECT COUNT(*) FROM specs").fetchone()[0] == 1


# Adapter and HTTP -----------------------------------------------------------------------


def test_handed_off_reads_the_dev_workspace(tmp_path):
    assert sh.handed_off(tmp_path, "STUDIO-1") is False  # no canonical DB
    path = workspace_locations(tmp_path).state_db
    path.parent.mkdir(parents=True, exist_ok=True)
    with sqlite3.connect(path) as db:
        db.execute("CREATE TABLE other(x)")
    assert sh.handed_off(tmp_path, "STUDIO-1") is False  # no import table
    with sqlite3.connect(path) as db:
        db.execute("CREATE TABLE handoff_imports(id TEXT, project_id TEXT, source_studio_id TEXT, created_at REAL)")
        db.execute("INSERT INTO handoff_imports VALUES('I','P1','STUDIO-1',1)")
        db.execute("INSERT INTO handoff_imports VALUES('J','P2','STUDIO-1',2)")
        db.execute("INSERT INTO handoff_imports VALUES('K','P1','STUDIO-1',3)")
    assert sh.handoff_targets(tmp_path, "STUDIO-1") == [("P1", "K"), ("P2", "J")]
    assert sh.handed_off(tmp_path, "STUDIO-1") is True
    assert sh.handed_off(tmp_path, "STUDIO-2") is False
    assert sh.handoff_target(tmp_path, "STUDIO-1") == ("P1", "K")
    assert sh.handoff_target(tmp_path, "STUDIO-2") is None


def _post(server, action, payload, token):
    return request(
        server,
        "/api/studio/" + action,
        payload,
        {"Content-Type": "application/json", "X-Studio-Token": token, "Origin": f"http://127.0.0.1:{server.server_port}"},
    )


def test_http_preview_and_apply(http_studio):  # noqa: F811
    pid, data = approved_project(http_studio.studio.studio)
    items = [{"old": "메모", "new": "노트"}]
    # Taken before the test writes a bare canonical DB below (the bootstrap reads profiles).
    token = json.loads(request(http_studio, "/api/studio/bootstrap")[1])["token"]
    status, body, _ = _post(http_studio, "wording-preview", {"id": pid, "version": data["project"]["version"], "pairs": items}, token)
    assert status == 200, body
    preview = json.loads(body)["preview"]
    status, body, _ = _post(
        http_studio,
        "wording-apply",
        {"id": pid, "version": data["project"]["version"] + 1, "pairs": items, "preview": preview["digest"], "confirmed": True},
        token,
    )
    assert status == 409
    status, body, _ = _post(
        http_studio,
        "wording-apply",
        {"id": pid, "version": data["project"]["version"], "pairs": items, "preview": preview["digest"], "confirmed": True},
        token,
    )
    assert status == 200, body
    assert json.loads(body)["spec"]["revision"] == 2
    assert "wording_followup" not in json.loads(body)
    # Once handed off (T-22 2/2) the edit still works and links to the requirement change.
    path = workspace_locations(Path(http_studio.studio.root)).state_db
    path.parent.mkdir(parents=True, exist_ok=True)
    with sqlite3.connect(path) as db:
        db.execute("CREATE TABLE IF NOT EXISTS handoff_imports(id TEXT, project_id TEXT, source_studio_id TEXT, created_at REAL)")
        db.execute("INSERT INTO handoff_imports VALUES('I','P1',?,1)", (pid,))
    version = json.loads(body)["project"]["version"]
    items = [{"old": "노트", "new": "메모"}]
    status, body, _ = _post(http_studio, "wording-preview", {"id": pid, "version": version, "pairs": items}, token)
    assert status == 200, body
    preview = json.loads(body)["preview"]
    assert preview["handed_off"] is True
    status, body, _ = _post(
        http_studio,
        "wording-apply",
        {"id": pid, "version": version, "pairs": items, "preview": preview["digest"], "confirmed": True},
        token,
    )
    assert status == 200, body
    assert json.loads(body)["wording_followup"] == [{"project_id": "P1", "href": f"/changes?project_id=P1&wording={pid}"}]


def test_the_wording_panel_previews_confirms_and_applies(http_studio):  # noqa: F811
    module = os.environ.get("AGENT_DEV_TEST_PLAYWRIGHT_MODULE")
    executable = os.environ.get("AGENT_DEV_TEST_BROWSER_EXECUTABLE")
    if not module or not executable or not shutil.which("node"):
        pytest.skip("Opt in to installed Playwright/browser; no installation.")
    pid, _ = approved_project(http_studio.studio.studio)
    other = seed(http_studio.studio.studio)["project"]["id"]
    result = subprocess.run(
        ["node", str(Path(__file__).with_name("wording_edit_browser.cjs")), module, executable,
         f"http://127.0.0.1:{http_studio.server_port}", pid, other],
        capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=browser_timeout(180), check=False,
    )  # fmt: skip
    assert result.returncode == 0, result.stdout + result.stderr
