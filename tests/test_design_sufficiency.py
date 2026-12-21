"""T-173: a design is approved only when its scope, acceptance and constraints have text under
them; acceptance criteria are read as items numbered DC-01, DC-02 ... (list, table, paragraph)."""

import json
from pathlib import Path

import pytest
from test_quick_fix import runtime  # noqa: F401  (fixture)

from agent_dev.adapters import quick_fix, secrets
from agent_dev.adapters.command_line import execute
from agent_dev.adapters.state.sqlite import store as store_module
from agent_dev.adapters.state.sqlite.database import Database
from agent_dev.adapters.state.sqlite.store import WorkflowRepository
from agent_dev.adapters.workspace import initialize
from agent_dev.application.design import DesignAssessment, SufficiencyResult
from agent_dev.domain import design_criteria
from agent_dev.domain.errors import DomainError, ErrorCode

SCOPE, CONSTRAINTS = "## 범위\n로그인 화면\n", "## 제약\n기존 API 유지\n"


def doc(acceptance, scope=SCOPE, constraints=CONSTRAINTS):
    return f"{scope}## 수용 기준\n{acceptance}\n{constraints}"


def texts(content):
    return [c["text"] for c in DesignAssessment().assess(content).criteria]


def test_three_sections_with_text_pass_and_criteria_are_numbered_in_order():
    result = DesignAssessment().assess(doc("\n".join(f"- 기준 {n}" for n in range(1, 101))))
    assert result.sufficient and result.missing == () and result.question == ""
    ids = [c["id"] for c in result.criteria]
    assert ids[:3] == ["DC-01", "DC-02", "DC-03"] and ids[9] == "DC-10" and ids[-1] == "DC-100"
    assert [c["text"] for c in result.criteria][:2] == ["기준 1", "기준 2"]


@pytest.mark.parametrize(
    "name,content,question",
    [
        ("scope", doc("- a", scope="## 범위\n\n"), "범위 제목 아래가 비어 있습니다. 구현할 범위와 범위 밖 항목을 적어주세요."),
        ("acceptance", doc(""), "수용 기준 제목 아래가 비어 있습니다. 성공을 확인할 기준을 목록(- 항목)으로 적어주세요."),
        ("constraints", doc("- a", constraints="## 제약\n"), "제약 제목 아래가 비어 있습니다. 구현 시 지켜야 할 제약과 정책을 적어주세요."),
    ],
)
def test_a_heading_with_nothing_under_it_is_missing(name, content, question):
    result = DesignAssessment().assess(content)
    assert not result.sufficient
    assert result.missing == (name,) and result.empty == (name,) and result.question == question


@pytest.mark.parametrize(
    "body",
    [
        "\n\n",
        "<!-- 나중에 적기 -->",
        "<!--\n여러 줄 주석\n-->",
        "- \n* \n1. ",
        "- [ ]\n- [x]",
        "### 세부\n",
        "| 번호 | 기준 |\n|---|---|",
        "```\n```",
    ],
)
def test_text_that_is_only_markers_is_not_a_body(body):
    result = DesignAssessment().assess(doc(body))
    assert result.missing == ("acceptance",) and result.empty == ("acceptance",)
    assert result.criteria == () and design_criteria.extract(doc(body)) == []


@pytest.mark.parametrize("name", ["scope", "constraints"])
def test_scope_and_constraints_use_the_same_normalisation(name):
    empty = {"scope": "## 범위\n- [ ]\n", "constraints": "## 제약\n<!-- x -->\n| a |\n|---|\n"}[name]
    kwargs = {name: empty}
    assert DesignAssessment().assess(doc("- a", **kwargs)).empty == (name,)


def test_a_second_heading_of_the_same_category_with_text_passes():
    content = "## 범위\n\n## 수용 기준\n- a\n## 제약\n규칙\n## Scope (detail)\n상세 범위\n"
    assert DesignAssessment().assess(content).sufficient


def test_a_heading_inside_a_code_fence_is_not_a_heading():
    content = SCOPE + "```\n# 수용 기준\n- 코드 안\n```\n" + CONSTRAINTS
    result = DesignAssessment().assess(content)
    assert result.missing == ("acceptance",) and result.empty == ()
    assert result.question == "성공을 확인할 수용 기준을 설계 문서에 적어주세요."  # the old text


def test_list_items_take_nested_and_continued_lines_and_drop_markers():
    body = (
        "아래 기준을 모두 만족해야 한다.\n\n"
        "- [ ] 로그인 버튼이 보인다\n  다음 줄로 이어짐\n  - 자식 항목\n"
        "- [x] 오류 문구가 한국어다\n"
        "1. 번호 목록\n"
        "2) 괄호 번호\n\n"
        "목록 뒤 설명은 기준이 아니다."
    )
    assert texts(doc(body)) == [
        "로그인 버튼이 보인다 다음 줄로 이어짐 자식 항목",
        "오류 문구가 한국어다",
        "번호 목록",
        "괄호 번호",
    ]


def test_without_a_list_table_rows_then_paragraphs_are_criteria():
    table = "| 번호 | 기준 |\n|:--|--:|\n| 1 | 로그인 된다 |\n| 2 | 로그아웃 된다 |"
    assert texts(doc(table)) == ["1 | 로그인 된다", "2 | 로그아웃 된다"]
    paragraphs = "첫 문단\n이어지는 줄\n\n```\n코드 한 줄\n\n코드 둘째 줄\n```\n\n셋째 문단"
    assert texts(doc(paragraphs)) == ["첫 문단 이어지는 줄", "코드 한 줄 코드 둘째 줄", "셋째 문단"]


def test_more_than_one_hundred_criteria_are_refused_and_text_is_cut():
    hundred = "\n".join(f"- 기준 {n}" for n in range(100))
    assert DesignAssessment().assess(doc(hundred)).sufficient
    result = DesignAssessment().assess(doc(hundred + "\n- 하나 더"))
    assert not result.sufficient and result.missing == () and len(result.criteria) == 100
    assert result.question == "수용 기준이 100개를 넘습니다. 작업을 나누거나 기준을 합쳐 100개 이하로 적어주세요."
    assert len(design_criteria.extract(doc(hundred + "\n- 하나 더"))) == 101
    assert texts(doc("- " + "가" * 1500)) == ["가" * 1000]


@pytest.mark.parametrize(
    "content",
    [
        "# Scope\nx\n# ACCEPTANCE\n- a\n# Constraints\ny",
        "## 범위\nx\n## 기대 동작\n- a\n## 정책\ny",
        "## 범위\nx\n## 검증 기준\n- a\n## 안전 경계\ny",
    ],
)
def test_korean_and_any_case_english_words_name_categories(content):
    assert DesignAssessment().assess(content).sufficient


def test_a_nested_acceptance_heading_keeps_parent_and_child_items_in_order():
    body = "- 부모 기준\n### 보안 수용 기준\n- 자식 기준\n### 제약 메모\n- 제약은 기준이 아님\n### 메모\n- 분류 없는 하위"
    assert texts(doc(body)) == ["부모 기준", "자식 기준", "분류 없는 하위"]


@pytest.mark.parametrize(
    "content,expected",
    [
        ("# 수용 기준 정리\n머리말\n## 범위\nx\n## 수용 기준\n- 안쪽\n## 제약\ny", ["안쪽"]),
        ("# 범위\n범위 글\n## 수용 기준\n- a\n## 제약\ny", ["a"]),
        ("# 제약\n제약 글\n## 범위\nx\n## 수용 기준\n- a", ["a"]),
        ("# 수용 기준\n- 제목 하나뿐\n## 범위\nx\n## 제약\ny", ["제목 하나뿐"]),
    ],
)
def test_the_document_title_gives_up_only_categories_with_their_own_heading(content, expected):
    result = DesignAssessment().assess(content)
    assert result.sufficient and [c["text"] for c in result.criteria] == expected


def test_scope_and_constraints_keep_their_subsections_and_acceptance_leaves_them_out():
    content = "## 범위\n### 수용 기준\n- 범위 안 기준\n### 제약\n범위 안 제약\n## 제약\n바깥 제약"
    result = DesignAssessment().assess(content)
    assert result.sufficient and [c["text"] for c in result.criteria] == ["범위 안 기준"]
    both = doc("- 부모\n### 수용 기준 및 제약\n- 둘 다인 하위")
    assert texts(both) == ["부모"]  # a subsection about constraints too is not read as criteria


def test_each_block_picks_its_own_kind_of_items():
    content = SCOPE + "## 수용 기준\n- A\n## Acceptance (more)\n  - B\n## 검증 기준\n| 번호 | 기준 |\n|---|---|\n| 1 | C |\n" + CONSTRAINTS
    assert texts(content) == ["A", "B", "1 | C"]
    assert texts(doc("- 목록\n### 하위\n문단 기준")) == ["목록", "문단 기준"]


def test_tables_without_outer_pipes_are_tables():
    assert texts(doc("항목 | 기준\n--- | ---\n1 | 로그인\n2 | 로그아웃")) == ["1 | 로그인", "2 | 로그아웃"]
    result = DesignAssessment().assess(doc("항목 | 기준\n--- | ---"))
    assert result.empty == ("acceptance",) and result.criteria == ()


def test_fences_close_with_the_same_mark_and_an_unclosed_fence_hides_nothing():
    four = SCOPE + "````\n```\n# 수용 기준\n- 코드 안\n```\n````\n" + CONSTRAINTS
    assert DesignAssessment().assess(four).missing == ("acceptance",)
    unclosed = "## 범위\n설명\n```\n붙여 넣은 코드\n## 수용 기준\n- 기준\n## 제약\n규칙"
    assert DesignAssessment().assess(unclosed).sufficient
    assert texts(doc("~~~\n코드\n```\n아직 코드\n~~~")) == ["코드 ``` 아직 코드"]


def test_each_fence_keeps_its_own_edges_and_code_keeps_a_literal_comment_mark():
    assert texts(doc("```\n첫 코드\n```\n```\n둘째 코드\n```")) == ["첫 코드", "둘째 코드"]
    in_list = doc("- 예시를 따른다\n\n    ```\n    ## 제약\n    ```\n- 둘째 기준")
    assert texts(in_list) == ["예시를 따른다 ## 제약", "둘째 기준"]  # the example is code of the item
    literal = SCOPE + "## 수용 기준\n```\n<!-- 코드 안 표시\n```\n- 기준\n<!-- 실제 주석 -->\n" + CONSTRAINTS
    result = DesignAssessment().assess(literal)
    assert result.sufficient and [c["text"] for c in result.criteria][-1] == "기준"


def test_a_fence_inside_a_comment_is_comment_and_an_unclosed_comment_hides_nothing():
    result = DesignAssessment().assess(doc("<!--\n```\n주석 속 코드\n```\n-->"))
    assert result.empty == ("acceptance",) and result.criteria == ()
    assert DesignAssessment().assess("## 범위\n설명 <!-- 닫히지 않음\n## 수용 기준\n- 기준\n## 제약\n규칙").sufficient


def test_a_table_under_a_list_item_is_part_of_that_item():
    body = "- 결제 수단은 아래 표를 따른다\n\n  | 수단 | 기대 동작 |\n  |---|---|\n  | 카드 | 승인 |\n- 다음 기준"
    assert texts(doc(body)) == ["결제 수단은 아래 표를 따른다 | 수단 | 기대 동작 | | 카드 | 승인 |", "다음 기준"]


def test_an_empty_checkbox_over_a_table_without_data_is_empty_and_code_keeps_its_dashes():
    result = DesignAssessment().assess(doc("- [ ]\n  | 수단 | 기대 |\n  |---|---|"))
    assert result.empty == ("acceptance",) and result.criteria == ()
    assert texts(doc("```text\n-\n```")) == ["-"]


def test_a_list_keeps_a_line_a_mismatched_delimiter_follows_and_empty_rows_add_nothing():
    assert texts(doc("- A | B\n--- | --- | ---\n- C")) == ["A | B", "C"]
    assert texts(doc("- A | B\n--- | ---\n- C")) == ["A | B", "C"]  # a list line is no table header
    result = DesignAssessment().assess(doc("- [ ]\n  | 수단 | 기대 |\n  |---|---|\n  |   |   |"))
    assert result.empty == ("acceptance",) and result.criteria == ()
    assert texts(doc("- 기준\n  | 수단 | 기대 |\n  |---|---|\n  |   |   |\n  | 카드 | 승인 |")) == ["기준 | 수단 | 기대 | | 카드 | 승인 |"]


def test_inline_code_is_no_fence_and_an_empty_fence_still_parts_two_criteria():
    scope = "## 범위\n```run``` 명령을 쓴다.\n"
    constraints = "## 제약\n```\n기존 API 유지\n```\n"
    assert DesignAssessment().assess(doc("- 기준", scope=scope, constraints=constraints)).sufficient
    assert texts(doc("첫째\n```\n```\n둘째")) == ["첫째", "둘째"]


def test_comment_marks_in_inline_code_or_after_text_hide_no_section():
    scope = "## 범위\n`<!--` 표식을 쓴다\n"
    result = DesignAssessment().assess(doc("- `-->` 닫힘", scope=scope))
    assert result.sufficient and [c["text"] for c in result.criteria] == ["`-->` 닫힘"]
    scope = "## 범위\n로그인 <!-- 메모\n"
    result = DesignAssessment().assess(doc("- 기준 -->", scope=scope))
    assert result.sufficient and [c["text"] for c in result.criteria] == ["기준 -->"]
    assert texts(doc("- 앞 <!-- 숨김 --> 뒤")) == ["앞 뒤"]
    assert texts(doc("- `<!--` 와 `-->` 표식")) == ["`<!--` 와 `-->` 표식"]


def test_a_backtick_in_a_comment_pairs_with_nothing():
    result = DesignAssessment().assess(doc("<!-- 앞 ` --> <!-- 뒤 ` -->"))
    assert result.empty == ("acceptance",) and result.criteria == ()


def test_only_markdown_line_ends_part_lines_and_tabs_reach_the_next_stop():
    assert texts(doc("- 첫 기준\u2028## 메모\n- 둘째 기준")) == ["첫 기준 ## 메모", "둘째 기준"]
    assert texts(doc("  - 첫째\n\t- 하위\n  - 둘째")) == ["첫째 하위", "둘째"]


def test_marks_in_a_row_alone_are_empty_and_a_taken_line_carries_the_item_on():
    assert DesignAssessment().assess(doc("- - [ ]")).empty == ("acceptance",)
    assert texts(doc("- 첫 기준\n\n  추가 문단\n응답은 2초 이내")) == ["첫 기준 추가 문단 응답은 2초 이내"]
    assert texts(doc("- 첫 기준\n\n  추가 문단\n\n끝 문단")) == ["첫 기준 추가 문단"]


def test_deep_named_headings_cost_no_more_than_shallow_ones():
    import time

    def took(depth):
        body = "\n".join("#" * min(k, depth) + "범위" for k in range(1, 601)) + "\n" + "본문\n" * 30000
        started = time.process_time()
        design_criteria.check(doc(body))
        return time.process_time() - started

    took(1)  # warm up
    assert took(600) < 3 * took(1) + 0.2  # a heading counts as level 6 at most


def test_a_hash_without_a_space_is_text_unless_it_names_a_section():
    assert texts(doc("#123 이슈가 재현되지 않는다")) == ["#123 이슈가 재현되지 않는다"]
    assert DesignAssessment().assess(doc("- a", scope="## 범위\n#결제 #정산 화면\n")).sufficient
    assert texts(doc("- 설치가 된다\n\n      # 설치\n      pip install x\n\n- 로그인이 된다")) == [
        "설치가 된다 # 설치 pip install x",
        "로그인이 된다",
    ]
    assert texts("##범위\n로그인\n##수용 기준\n- 기준\n##제약\n유지") == ["기준"]  # still a section name


def test_a_date_under_a_paragraph_is_no_list_and_a_break_ends_the_list():
    assert texts(doc("배포 후 동작 확인\n2026. 12. 13. 까지 배포")) == ["배포 후 동작 확인 2026. 12. 13. 까지 배포"]
    assert texts(doc("배포 순서\n1. 빌드\n2. 배포")) == ["빌드", "배포"]
    assert texts(doc("- a\n---\n다른 글")) == ["a"]
    assert texts(doc("1. 로그인\n***\n5. 로그아웃")) == ["로그인", "로그아웃"]  # any number after a break
    assert texts(doc("- - -\n5. 로그인\n6. 로그아웃")) == ["로그인", "로그아웃"]  # a spaced break is no list mark
    assert texts(doc("1. a\n* * *\n5. b")) == ["a", "b"]
    assert texts(doc("- 로그인 성공\n- - -\n  - 잠긴 계정은 거부")) == ["로그인 성공", "잠긴 계정은 거부"]  # each part its own column
    assert texts(doc("1. 로그인\n---\n\n일정 안내\n2. 14. 배포 예정")) == ["로그인"]  # no numbering goes on past a break
    assert texts(doc("배포 순서\n***\n3. 빌드\n4. 배포")) == ["빌드", "배포"]


def test_a_numbered_list_goes_on_over_blank_lines_and_a_date_under_a_bullet_keeps_its_year():
    assert texts(doc("1. 로그인한다\n\n   결과가 보인다\n2. 로그아웃한다\n3. 다시 로그인")) == [
        "로그인한다 결과가 보인다",
        "로그아웃한다",
        "다시 로그인",
    ]
    assert texts(doc("1. 설치\n\n       pip install x\n2. 실행")) == ["설치 pip install x", "실행"]
    assert texts(doc("- 배포 일정\n2026. 12. 13. 까지")) == ["배포 일정 2026. 12. 13. 까지"]
    assert texts(doc("1. a\n\n문단\n2026. 12. 13.")) == ["a"]  # text at the margin ended the list


def test_numbering_carried_on_after_a_note_stays_a_list_and_both_readers_end_the_list_alike():
    # The next number under a note between items carries the list on; any other number does not.
    assert texts(doc("1. a\n2. b\n\n중간 설명\n3. c")) == ["a", "b", "c"]
    assert texts(doc("1. a\n2. b\n\n중간 설명\n5. c")) == ["a", "b"]
    # Only in the list's own column: a date paragraph under an indented list stays a paragraph.
    assert texts(doc("  1. 로그인\n  2. 로그아웃\n\n출시 메모\n3. 14. 배포 예정")) == ["로그인", "로그아웃"]
    assert texts(doc("1. a\n" + "9" * 5000 + ". 긴 번호")) == ["a", "긴 번호"]  # no int() of a huge number
    assert texts(doc("1. a\n\n중간\n" + "9" * 5000 + ". 긴 번호")) == ["a"]
    # Text a column short of the item's words ends the item, in the marks and the items alike.
    assert texts(doc("1. a\n\n 계속\n2. b")) == ["a 계속", "b"]  # past the list's column: still the item's
    assert texts(doc("- 결제 성공\n\n 영수증 발급\n- 환불 성공")) == ["결제 성공 영수증 발급", "환불 성공"]  # as on main
    assert texts(doc("- a\n\n  계속\n- b")) == ["a 계속", "b"]
    assert texts(doc("  - a\n\n  계속\n  - b")) == ["a", "b"]  # back at the list's own column
    # A mark further out moves the list's column (the line before the outer list is left out, as before).
    assert texts(doc("  - 소개\n- 결제\n\n  중복 승인 방지\n- 환불")) == ["결제 중복 승인 방지", "환불"]


def test_an_item_ends_and_its_numbering_ends_by_separate_rules():
    # A line a column in ends the 100th item's words but not the numbering, as on main; the date
    # under it is no 101st item (its number does not carry the list on).
    many = "\n".join(f"{n}. 항목 {n}" for n in range(1, 101))
    found = texts(doc(many + "\n\n 배포 일정\n2026. 12. 13. 까지"))
    assert len(found) == 100 and found[-1] == "항목 100 배포 일정 2026. 12. 13. 까지"
    # A note under an indented list, at that list's column, ends the item but not the numbering.
    assert texts(doc("  1. 접수\n\n  안내문\n  5. 승인\n  6. 환불")) == ["접수", "승인", "환불"]


def test_a_nested_list_under_a_note_keeps_the_outer_items_column():
    acceptance = "- 로그인하면 홈으로 이동\n\n 참고: 관리자도 해당\n  - 권한 확인\n\n  정지 계정은 거부\n- 로그아웃하면 세션 폐기"
    assert texts(doc(acceptance)) == ["로그인하면 홈으로 이동 참고: 관리자도 해당 권한 확인 정지 계정은 거부", "로그아웃하면 세션 폐기"]
    # After a break the list's column starts afresh: text back at that part's own column ends an item.
    assert texts(doc("- a\n- - -\n  - b\n\n  계속\n  - c")) == ["a", "b", "c"]


def test_an_empty_table_stands_between_a_list_and_a_date_below_it():
    table = "\n\n| 열1 | 열2 |\n| --- | --- |\n|     |     |\n2026. 12. 13. 점검 예정\n- 둘째 기준"
    assert texts(doc("- 첫 기준" + table)) == ["첫 기준", "둘째 기준"]
    many = "\n".join(f"- 기준 {n}" for n in range(1, 100))
    found = texts(doc(many + table))
    assert len(found) == 100 and found[-2:] == ["기준 99", "둘째 기준"]  # the date adds no criterion
    numbered = "\n".join(f"{n}. 기준 {n}" for n in range(1, 100))
    for empty in ("\n\n| 열1 | 열2 |\n| --- | --- |\n|     |     |\n", "\n\n| 열1 | 열2 |\n|     |     |\n"):
        found = texts(doc(numbered + empty + "2026. 12. 13. 점검 예정"))
        assert len(found) == 99 and found[-1] == "기준 99"  # a table back at the margin ends the numbering
    table = "\n\n| a | b |\n| --- | --- |\n|   |   |\n"
    # A date whose first number is the next one is no criterion either, as on main; a blank line
    # after the table starts a list again.
    assert texts(doc("23. 승인" + table + "24. 12. 13. 점검 예정")) == ["승인"]
    assert texts(doc("23. 승인" + table + "\n24. 환불")) == ["승인", "환불"]
    # A delimiter row alone, or a header and an empty row with no delimiter, does the same.
    rule = "\n\n| --- | --- |\n"
    assert texts(doc("  - 결제 승인" + rule + "24. 12. 13. 점검 예정")) == ["결제 승인"]
    found = texts(doc("\n".join(f"{n}. 기준 {n}" for n in range(1, 100)) + rule + "100. 12. 13. 점검 예정"))
    assert len(found) == 99 and found[-1] == "기준 99"
    assert texts(doc("23. 승인\n\n| a | b |\n|   |   |\n24. 12. 13. 점검 예정")) == ["승인"]
    # Only a table line right after the blank line ends the numbering: an indented header there
    # leaves the list going on under its delimiter row.
    assert texts(doc("1. 결제 승인\n\n  | 항목 | 값 |\n| --- | --- |\n2. 환불 승인")) == ["결제 승인", "환불 승인"]
    # A note under an indented empty table ends the item, not the numbering (as on main).
    noted = "1. 결제 승인\n\n  | 항목 | 값 |\n  | --- | --- |\n참고 문장\n5. 환불 승인"
    assert texts(doc(noted)) == ["결제 승인", "환불 승인"]
    # A table without outer pipes ends it too, so a date under it is no criterion.
    bare = "\n\n항목 | 값\n--- | ---\n일정 | 점검\n"
    assert texts(doc("23. 결제 승인" + bare + "24. 12. 13. 점검 예정")) == ["결제 승인"]
    found = texts(doc("\n".join(f"{n}. 기준 {n}" for n in range(1, 100)) + bare + "100. 12. 13. 점검 예정"))
    assert len(found) == 99 and found[-1] == "기준 99"


def test_bullets_in_a_numbered_lists_column_end_its_numbering():
    assert texts(doc("1. 승인 요청\n- 배포 일정\n2. 14. 배포 예정")) == ["승인 요청", "배포 일정 2. 14. 배포 예정"]
    many = "\n".join(f"- 기준 {n}" for n in range(1, 99))
    found = texts(doc(many + "\n1. 승인 요청\n- 배포 일정\n2. 14. 배포 예정"))
    assert len(found) == 100 and found[-1] == "배포 일정 2. 14. 배포 예정"  # the date is no 101st criterion
    assert texts(doc("1. a\n  - 메모\n2. b")) == ["a 메모", "b"]  # a nested bullet leaves the numbering on
    # ...but a date under it ("2. 14.") reads as text, as in main: no 101st criterion.
    found = texts(doc(many + "\n- 기준 99\n1. 승인 요청\n  - 배포 공지 확인\n2. 14. 배포 예정"))
    assert len(found) == 100 and found[-1] == "승인 요청 배포 공지 확인 2. 14. 배포 예정"
    assert texts(doc("1. 승인 요청\n  - 배포 공지 확인\n2. 환불 승인")) == ["승인 요청 배포 공지 확인", "환불 승인"]
    restored = "1. 승인 요청\n  - 배포 공지 확인\n2. 환불 승인\n"
    found = texts(doc(many + "\n" + restored + "2026. 12. 14. 배포 예정"))  # 98 + 2 criteria
    assert len(found) == 100 and found[-1] == "환불 승인 2026. 12. 14. 배포 예정"
    assert texts(doc(restored + "3. 취소 승인")) == ["승인 요청 배포 공지 확인", "환불 승인", "취소 승인"]
    assert texts(doc("1. 승인 요청\n  - 공지\n2. **환불 승인**")) == ["승인 요청 공지", "**환불 승인**"]
    for date in ("2. 14(금) 배포 예정", "2. 14일 배포", "2. 2026-12-14 배포", "2. **14일** 배포 예정", "2. (14일) 배포",
                 "2. <strong>14일</strong> 배포 예정", "2. &nbsp;14일 배포", "2. &#49;&#52;일 배포 예정",
                 '2. <time title="KST > UTC">14일</time> 배포 예정', "2. " + "<b>" * 60 + "14일 배포",
                 '2. <time title="' + "가" * 3990 + '">14일</time> 배포 예정'):
        found = texts(doc(many + "\n- 기준 99\n1. 승인 요청\n  - 배포 공지 확인\n" + date))
        assert len(found) == 100 and found[-1].startswith("승인 요청 배포 공지 확인 2. ")  # the date is in it


def test_a_full_width_one_under_a_criterion_is_no_list_start():
    hundred = "\n".join(f"- 기준 {n}" for n in range(1, 101))
    found = texts(doc(hundred + "\n１. １２. 배포 예정"))
    assert len(found) == 100 and found[-1] == "기준 100 １. １２. 배포 예정"  # as main reads it


def test_an_indented_empty_table_leaves_the_blank_line_above_it_counting():
    table = "\n\n  | a | b |\n  | --- | --- |\n  |   |   |\n"
    assert texts(doc("- 첫 기준" + table + "참고: 다음 분기에 재검토")) == ["첫 기준"]
    assert texts(doc("- 첫" + table + "2026. 12. 13. 점검\n- 둘")) == ["첫", "둘"]  # and the date is no item


def test_reading_past_comments_keeps_no_place_per_character():
    import tracemalloc

    text = "<!-- 메모 -->\n" + "본문 글 줄입니다 " * 40000
    # A value of more than one word reads the whole document as the criteria are read (T-192):
    # no more than that reading itself, so nothing is kept per character.
    tracemalloc.start()
    try:
        design_criteria.items(design_criteria.section_lines("## 수용 기준\n" + text)["acceptance"])
        reading = tracemalloc.get_traced_memory()[1]
    finally:
        tracemalloc.stop()
    for values, limit in (((), 0.5 * 2**20), (("t173 값 하나",), reading * 1.3 + 2**20)):
        tracemalloc.start()
        try:
            assert design_criteria.masked(text, values).startswith("<!-- 메모 -->")
            peak = tracemalloc.get_traced_memory()[1]
        finally:
            tracemalloc.stop()
        assert peak < limit, (values, peak)
    # Matches that overlap across one long comment copy it once, not once per match.
    text = "- " + "가" * 63 + "<!--" + "x" * 50000 + "-->" + "가" * 63 + "\n"
    tracemalloc.start()
    try:
        assert "가" not in design_criteria.masked(text, ("가" * 64,))
        peak = tracemalloc.get_traced_memory()[1]
    finally:
        tracemalloc.stop()
    assert peak < 4 * 2**20, peak


def test_code_fenced_at_the_margin_after_a_blank_line_is_no_part_of_the_item_above():
    assert texts(doc("- 접수\n\n```\n예시\n```\n- 승인")) == ["접수", "승인"]
    assert texts(doc("- 접수\n\n```\n    예시\n```\n- 승인")) == ["접수", "승인"]  # by the fence, not its code
    assert texts(doc("- 접수\n\n  ```\n  예시\n  ```\n- 승인")) == ["접수 예시", "승인"]  # fenced in the item
    assert texts(doc("1. 다\n\n- ```\n  코드\n  ```")) == ["다", "코드"]  # a fence after a mark opens past it


def test_a_data_row_of_delimiter_marks_is_no_criterion():
    assert texts(doc("| 기준 |\n| --- |\n| --- |\n| 실제 기준 |")) == ["실제 기준"]
    assert DesignAssessment().assess(doc("| 기준 |\n| --- |\n| :---: |")).empty == ("acceptance",)
    # A stray delimiter row is no criterion; as on main, a number right under it starts no list
    # (it may be a date), one after a blank line does.
    assert texts(doc("1. a\n\n| --- |\n5. b")) == ["a"]
    assert texts(doc("1. a\n\n| --- |\n\n5. b")) == ["a", "b"]


def test_a_hash_line_naming_a_section_with_its_own_heading_is_text():
    assert texts(doc("- A\n#123 정책 위반 수정 확인\n- B")) == ["A #123 정책 위반 수정 확인", "B"]
    assert DesignAssessment().assess(doc("- a", constraints="## 제약\n#정책 문서 참고\n")).sufficient
    titled = "# 결제 수용 기준 정리\n## 배경\n배경 설명\n## 범위\nx\n## 수용 기준\n- a\n## 제약\n기존 API\n"
    assert texts(titled) == texts(titled + "#정책 문서 참고\n") == ["a"]
    loose = titled.replace("## 제약", "#제약")  # its own name, but no title for the document
    assert texts(loose) == ["a"]
    assert DesignAssessment().assess("#범위\n로그인\n## 수용 기준\n- a\n## 제약\nb").sufficient  # still a name
    assert DesignAssessment().assess(doc("---")).empty == ("acceptance",)


def test_a_fence_right_after_a_list_mark_is_that_items_code():
    assert texts(doc("- ```text\n  코드 줄\n  ```\n- 둘째")) == ["코드 줄", "둘째"]


def test_long_runs_and_many_unclosed_fences_are_read_in_time(time_budget):
    import time

    started = time.process_time()
    for acceptance in (
        " " * 50000 + "| 응답 기준",
        "\\" * 50000 + "|x",
        "\n".join(["~~~x"] * 5000),
        "\n".join(["<!-- a"] * 5000),
        "`<!--` " * 10000,
        "` `` ``` " * 5000,
        "<!-- a --> " * 40000,
        "`x` <!-- a --> " * 20000,
        "```\n```\n" * 40000,
        "\n".join("#" * k + " 단계" for k in range(1, 601)) + "\n" + "본문\n" * 20000,
    ):
        design_criteria.check(doc(acceptance), ("t173 value",))
    design_criteria.masked("<!-- a --> 기준 t173\n" * 20000, ("t173 value", "t173", "a b c"))  # across comments
    assert time.process_time() - started < time_budget(5)


def test_many_breaks_and_comments_are_read_in_one_pass(time_budget):
    import time

    started = time.process_time()
    design_criteria.check(doc("- 기준\n---\n" * 12000))  # every part between breaks, read once
    assert time.process_time() - started < time_budget(1)


def test_a_list_line_is_never_a_table_header():
    assert texts(doc("- 기준 A | B\n--- | ---\n  | 수단 | 기대 |\n  |---|---|")) == ["기준 A | B"]


def test_a_pipe_after_an_even_run_of_backslashes_splits_cells():
    assert texts(doc("| 경로 | 결과 |\n|---|---|\n| a\\\\| 통과 |\n| b\\| c | 실패 |")) == ["a\\\\ | 통과", "b| c | 실패"]


def test_a_table_needs_matching_widths_and_escaped_pipes_stay_in_a_cell():
    assert texts(doc("a | b\n--- | --- | ---\n본문 기준")) == ["a | b 본문 기준"]  # a stray delimiter row is marks only
    assert DesignAssessment().assess(doc("|---|---|")).empty == ("acceptance",)
    assert texts(doc("| 번호 | 기준 |\n|---|---|\n| 1 | A\\|B 둘 다 |")) == ["1 | A|B 둘 다"]


def test_a_value_split_over_two_lines_is_masked_after_the_lines_are_joined():
    content = doc("- 앞부분 t173-split\n  value 뒷부분")
    assert [c["text"] for c in DesignAssessment().assess(content, ("t173-split value",)).criteria] == ["앞부분 **** 뒷부분"]


def test_a_quick_fix_description_with_its_own_headings_and_fence_still_runs(runtime):  # noqa: F811
    description = "## 재현 방법\n1. 버튼을 누른다\n```\n열린 울타리 <!-- 닫히지 않은 주석"
    created = quick_fix.create(runtime, "source", "제목이 있는 설명", description, "local-web-user")
    assert runtime.store.snapshot(created["task_id"])["resolved"]["allowed_paths"] == ["source.txt"]


@pytest.mark.parametrize("passed", [True, False])  # read by the caller, or already in the store's list
def test_a_quick_fix_masks_a_multiline_value_before_quoting(runtime, monkeypatch, passed):  # noqa: F811
    value = "t173-qf-first\nt173-qf-second"
    if not passed:
        monkeypatch.setattr(runtime.store, "secrets", (*runtime.store.secrets, value))
    masks = (value,) if passed else None
    created = quick_fix.create(runtime, "source", "여러 줄 값", "앞\n" + value + "\n뒤", "local-web-user", masks=masks)
    design = runtime.store.db.rows("SELECT content FROM design_documents WHERE id=?", (created["design_id"],))[0]
    assert "t173-qf" not in design["content"]
    assert "t173-qf" not in json.dumps(runtime.store.snapshot(created["task_id"])["resolved"], ensure_ascii=False)


def test_a_quick_fix_without_a_list_reads_it_after_trust_and_before_storing(runtime, monkeypatch):  # noqa: F811
    from agent_dev.adapters import workspace_trust

    def count():
        return len(runtime.store.db.rows("SELECT id FROM design_documents WHERE id LIKE 'QF-%'"))

    read = []
    monkeypatch.setattr(secrets, "redaction", lambda root, **_: read.append(root) or ((), ["DATABASE_URL"]))
    with pytest.raises(DomainError) as locked:
        quick_fix.create(runtime, "source", "잠긴 목록", "설명", "local-web-user")
    assert locked.value.code == ErrorCode.AUTH_REQUIRED and read and count() == 0
    read.clear()
    monkeypatch.setattr(workspace_trust, "status", lambda root: {"trusted": False})
    with pytest.raises(DomainError) as untrusted:
        quick_fix.create(runtime, "source", "신뢰 안 됨", "설명", "local-web-user")
    assert untrusted.value.code == ErrorCode.APPROVAL_REQUIRED and read == [] and count() == 0  # trust first


@pytest.mark.parametrize(
    "text,values,expected",
    [
        ("앞 앞부분<!--메모-->뒷부분 끝", ("앞부분", "앞부분뒷부분"), "앞 **** 끝"),  # the shorter one inside
        ("t173-a<!-- x -->\n  t173-b 끝", ("t173-a t173-b",), "**** 끝"),  # words of a value, across lines
        ("<!-- 먼저 -->ab<!-- 사이 -->cd", ("abcd",), "<!-- 먼저 -->****"),
        ("`a<!-- 코드 -->b`", ("ab",), "`a<!-- 코드 -->b`"),  # inside inline code it is no comment
        ("a<!-- 닫히지 않음 b", ("ab",), "a<!-- 닫히지 않음 b"),
    ],
)
def test_a_value_found_once_comments_are_read_out_is_masked_whole(text, values, expected):
    assert design_criteria.masked(text, values) == expected


@pytest.mark.parametrize("value", ["t173-title-value-0123", "t173-title-value-0123 "])  # ends in a space too
def test_a_quick_fix_title_is_masked_with_the_list_read_for_it(runtime, value):  # noqa: F811
    created = quick_fix.create(runtime, "source", f"제목 {value}", "설명", "local-web-user", masks=(value,))
    design = runtime.store.db.rows("SELECT content FROM design_documents WHERE id=?", (created["design_id"],))[0]
    task = runtime.store.db.rows("SELECT title, definition_json FROM tasks WHERE id=?", (created["task_id"],))[0]
    value = value.strip()
    assert value not in design["content"] and value not in task["title"] and value not in task["definition_json"]


def test_a_quick_fix_masks_a_value_at_the_edge_of_the_description(runtime):  # noqa: F811
    value = "\nt173-edge-value"
    created = quick_fix.create(runtime, "source", "가장자리 값", value + " 설명", "local-web-user", masks=(value,))
    design = runtime.store.db.rows("SELECT content FROM design_documents WHERE id=?", (created["design_id"],))[0]
    assert "t173-edge" not in design["content"]
    assert "t173-edge" not in json.dumps(runtime.store.snapshot(created["task_id"])["resolved"], ensure_ascii=False)


def test_existing_design_shapes_still_pass(runtime):  # noqa: F811
    studio = '## Scope\n제목\n### Original brief\n기획\n## Acceptance\n{"requirements":[]}\n## Constraints\n승인 경로'
    assert texts(studio) == ['{"requirements":[]}']
    preview = quick_fix.preview(runtime.store, "source", "로그인 버튼 오류", "버튼을 눌러도 반응이 없다.")
    assert texts(preview["design"]) == [
        "설명한 문제가 더 이상 재현되지 않는다.",
        "프로젝트의 필수 검증 명령이 모두 통과한다.",
    ]
    starter = Path(design_criteria.__file__).parents[1] / "templates" / "design.md"
    assert [c["id"] for c in DesignAssessment().assess(starter.read_text(encoding="utf-8")).criteria] == [
        "DC-01",
        "DC-02",
    ]
    assert DesignAssessment().assess("Only a title").missing == ("scope", "acceptance", "constraints")


def test_the_result_keeps_its_old_fields_first():
    assert SufficiencyResult(True, (), "") == SufficiencyResult(True, (), "", (), ())


@pytest.fixture
def repository(tmp_path):
    repo = WorkflowRepository(Database(tmp_path / "state.db"))
    repo.register_project("p", "Project", {})
    return repo


def test_approval_of_a_new_version_with_an_empty_section_is_refused(repository):
    repository.design("p", "d", doc(""))
    with pytest.raises(DomainError) as refused:
        repository.approve("design", "d", 1, "user")
    assert refused.value.code is ErrorCode.APPROVAL_REQUIRED
    assert "수용 기준 제목 아래가 비어 있습니다" in str(refused.value)


def test_a_version_approved_under_the_old_rules_stays_approved(repository, monkeypatch):
    class Old:
        def assess(self, content):
            return SufficiencyResult(True, (), "")

    repository.design("p", "d", doc(""))
    with monkeypatch.context() as patch:
        patch.setattr(store_module, "DesignAssessment", Old)
        repository.approve("design", "d", 1, "first")
    repository.approve("design", "d", 1, "second")  # already approved: not checked again
    repository.create_plan("p", "plan", "d", 1, [{"id": "T1", "title": "Implement"}])
    repository.approve("plan", "plan", 1, "second")
    repository.design("p", "d", doc(""))  # a new version meets the new rules
    with pytest.raises(DomainError):
        repository.approve("design", "d", 2, "second")


SECRET = "t173-registered-fixture-value-0123456789"


@pytest.fixture
def workspace(tmp_path, monkeypatch):
    root = tmp_path / "project"
    initialize(root)
    profile = tmp_path / "profile.json"
    profile.write_text("{}", encoding="utf-8")
    assert not execute(["project", "register", "P", str(profile), "--root", str(root)])[2]
    monkeypatch.setattr(secrets, "redaction", lambda root, **_: ((SECRET,), []))
    return root


def refine(root, content, *extra):
    source = root.parent / "design.md"
    source.write_text(content, encoding="utf-8")
    _args, envelope, rejected = execute(["design", "refine", "P", "D", str(source), "--root", str(root), *extra])
    return envelope, rejected


def designs(root):
    from agent_dev.adapters.workspace_locator import workspace_locations

    return Database(workspace_locations(root).state_db).rows("SELECT content FROM design_documents")


def commands(root):
    from agent_dev.adapters.workspace_locator import workspace_locations

    return Database(workspace_locations(root).state_db).rows("SELECT * FROM commands")


def test_refine_saves_an_empty_section_and_reports_it(workspace):
    envelope, rejected = refine(workspace, doc(""))
    result = envelope["result"]
    assert not rejected and result["version"] == 1 and result["sufficient"] is False
    assert result["missing"] == ["acceptance"] and result["criteria"] == []
    assert result["question"].startswith("수용 기준 제목 아래가 비어 있습니다")
    envelope, _ = refine(workspace, doc("- 하나\n- 둘"))
    assert envelope["result"]["criteria"] == [{"id": "DC-01", "text": "하나"}, {"id": "DC-02", "text": "둘"}]


def test_a_value_across_the_cut_leaves_no_piece(workspace):
    content = doc("- " + "가" * 990 + SECRET)
    for _ in range(2):  # the same request id again returns the recorded envelope
        envelope, rejected = refine(workspace, content, "--request-id", "t173-request")
        text = json.dumps(envelope, ensure_ascii=False)
        assert not rejected and SECRET[:8] not in text
        assert len(envelope["result"]["criteria"][0]["text"]) <= design_criteria.TEXT_LIMIT
    assert all(SECRET[:8] not in row["content"] for row in designs(workspace))
    assert len(designs(workspace)) == 1  # the second call replayed the first
    assert all(SECRET[:8] not in json.dumps(row, ensure_ascii=False) for row in commands(workspace))


def test_a_value_holding_crlf_is_masked_before_line_ends_are_normalised(workspace, monkeypatch):
    value = "t173-crlf-first\r\nt173-crlf-second"
    monkeypatch.setattr(secrets, "redaction", lambda root, **_: ((value,), []))
    source = workspace.parent / "design.md"
    source.write_bytes(doc("- 앞 " + value + " 뒤").replace("\n", "\r\n").encode("utf-8").replace(b"\r\r\n", b"\r\n"))
    _args, envelope, rejected = execute(["design", "refine", "P", "D", str(source), "--root", str(workspace)])
    text = json.dumps(envelope, ensure_ascii=False)
    assert not rejected and "t173-crlf" not in text
    assert all("t173-crlf" not in row["content"] and "\r" not in row["content"] for row in designs(workspace))
    assert all("t173-crlf" not in json.dumps(row, ensure_ascii=False) for row in commands(workspace))


@pytest.mark.parametrize(
    "values,written,ends",
    [
        (("t173-lf-first\n\nt173-lf-second",), "t173-lf-first\n\nt173-lf-second", "\r\n"),  # LF value, CRLF file
        (("t173-lf-first\rt173-lf-second",), "t173-lf-first\nt173-lf-second", "\n"),  # lone CR value, LF file
        (("t173-lf-first\r\nt173-lf-second", "t173-lf-first"), "t173-lf-first\nt173-lf-second", "\n"),  # a part is a value too
        (("t173-lf-first", "t173-lf-first\nt173-lf-second"), "t173-lf-first\n   t173-lf-second", "\n"),  # indented
        (("t173-lf-first", "t173-lf-first/t173-lf-second"), "t173-lf-first%2Ft173-lf-second", "\n"),  # URL form
        (("t173-lf-k t173-lf-k",), "t173-lf-k\nt173-lf-k\tt173-lf-k", "\n"),  # two places that overlap
        (("t173-lf-a t173-lf-b", "t173-lf-b/t173-lf-c"), "t173-lf-a\nt173-lf-b%2Ft173-lf-c", "\n"),  # both spellings
    ],
)
def test_a_value_is_found_whole_whatever_its_line_ends(workspace, monkeypatch, values, written, ends):
    monkeypatch.setattr(secrets, "redaction", lambda root, **_: (values, []))
    source = workspace.parent / "design.md"
    source.write_bytes(doc("가" * 990 + written + " 뒤").replace("\n", ends).encode("utf-8"))
    for _ in range(2):  # the same request id replays the recorded result
        _args, envelope, rejected = execute(
            ["design", "refine", "P", "D", str(source), "--root", str(workspace), "--request-id", "crlf-request"]
        )
        assert not rejected and "t173-lf" not in json.dumps(envelope, ensure_ascii=False)
    assert all("t173-lf" not in row["content"] for row in designs(workspace))
    assert all("t173-lf" not in json.dumps(row, ensure_ascii=False) for row in commands(workspace))


def test_refine_waits_while_a_registered_value_cannot_be_read(workspace, monkeypatch):
    content = doc("- " + "가" * 990 + SECRET)
    monkeypatch.setattr(secrets, "redaction", lambda root, **_: ((), ["DATABASE_URL"]))
    envelope, rejected = refine(workspace, content, "--request-id", "t173-locked")
    assert rejected and envelope["error"]["code"] == ErrorCode.AUTH_REQUIRED.value
    assert designs(workspace) == []
    monkeypatch.setattr(secrets, "redaction", lambda root, **_: ((SECRET,), []))
    envelope, rejected = refine(workspace, content, "--request-id", "t173-locked")  # the same id
    assert not rejected, envelope
    assert len(designs(workspace)) == 1 and SECRET[:8] not in designs(workspace)[0]["content"]
    assert all(SECRET[:8] not in json.dumps(row, ensure_ascii=False) for row in commands(workspace))
