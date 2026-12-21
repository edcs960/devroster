"""T-192: a registered value the design criteria read joined (over list marks, checkboxes, table
cells, a fence inside an item, comments) is masked whole where it is written, in every place the
design itself goes: ``design refine``, the approval of a direct-design plan, quick fixes, Studio
handoffs, the role context and what is sent."""

import json
import random
import time
import tracemalloc
from typing import Any, cast

import pytest
from test_design_criteria_links import DESIGN, approve, automation_context, plan, snapshot_rows
from test_project_journey import workspace as journey_workspace
from test_quick_fix import runtime  # noqa: F401  (fixture)
from test_reusable_workspace import workspace  # noqa: F401  (fixture)

from agent_dev.adapters import quick_fix, secrets, studio_handoff
from agent_dev.adapters.cli_runner import CliRunnerAdapter
from agent_dev.adapters.command_line import execute
from agent_dev.adapters.studio_store import StudioStore
from agent_dev.application.design import DesignAssessment
from agent_dev.domain import design_criteria
from agent_dev.domain.content import digest, holds_value
from agent_dev.domain.errors import ErrorCode

HEAD = "# 설계\n\n## 범위\n- 범위 글\n\n## 제약\n- 제약 글\n\n## 수용 기준\n"

CASES = [
    ("하위 목록", "- alpha-one\n  - beta-two\n", ("alpha-one beta-two",), "- ****\n"),
    ("체크박스", "- [ ] alpha-one\n  - [x] beta-two\n", ("alpha-one beta-two",), "- [ ] ****\n"),
    ("빈 칸", "| a | b | c |\n|---|---|---|\n| fixture-head |  | fixture-tail |\n", ("fixture-head | fixture-tail",), "| a | b | c |\n|---|---|---|\n| **** |\n"),
    ("파이프 표기", "| a |\n|---|\n| key\\|part |\n", ("key|part",), "| a |\n|---|\n| **** |\n"),
    ("항목 안 울타리", "- alpha-one\n  ```\n  beta-two\n  ```\n", ("alpha-one beta-two",), "- ****\n"),
    ("주석과 빈 칸", "| a | b | c |\n|---|---|---|\n| fixture-<!-- 메모 -->head | | fixture-tail |\n", ("fixture-head", "fixture-head | fixture-tail"), "| a | b | c |\n|---|---|---|\n| **** |\n"),
    ("구분선 너머", "alpha-one\n***\nbeta-two\n", ("alpha-one beta-two",), "****\n"),
    ("구분 행 너머", "alpha-one\n| --- |\nbeta-two\n", ("alpha-one beta-two",), "****\n"),
    ("빈 표 너머", "- alpha-one\n  | memo |\n  | --- |\n  beta-two\n", ("alpha-one beta-two",), "- ****\n"),
    ("칸 공백", "| a | b |\n|---|---|\n| fx-a  |fx-b |\n", ("fx-a | fx-b",), "| a | b |\n|---|---|\n| **** |\n"),
    ("구분 행만", "- alpha-one\n  | --- |\n  beta-two\n", ("alpha-one beta-two",), "- ****\n"),
    ("날짜 숫자", "- fx-a\n  - fx-x\n    2. fx-y\n", ("fx-a fx-x 2. fx-y",), "- ****\n"),
    ("낱말 안 주석", "- alpha\n  - fix<!--c-->ture-x\n", ("alpha fixture",), "- ****-x\n"),
    ("낱말 안 주석 끝", "- alpha-one\n  - beta-<!-- x -->two\n", ("alpha-one beta-two",), "- ****\n"),
    ("낱말 안 주석 시작", "- fixture-<!--c-->head\n  - tail\n", ("head tail",), "- fixture-<!--c-->****\n"),
    ("울타리 표시", "- 앞 항목\n- ```\n  fx-a\n  ```\n  fx-b\n", ("fx-a fx-b",), "- 앞 항목\n- ****\n"),
    ("앞뒤 공백 값", "- 설정 fx-token\n  - 다음 단계\n", ("fx-token ", " fx-token"), "- 설정****\n  - 다음 단계\n"),
    ("줄 끝 CRLF", "- alpha-one\r\n  - beta-two\r\n", ("alpha-one beta-two",), "- ****\n"),
    ("표 안 코드 파이프", "| h |\n|---|\n| `a|b` |\n", ("a | b",), "| h |\n|---|\n| `****` |\n"),
]


@pytest.mark.parametrize("name,body,values,expected", CASES, ids=[case[0] for case in CASES])
def test_a_value_read_joined_is_masked_whole_where_it_is_written(name, body, values, expected):
    text = HEAD + body
    assert design_criteria.holds(text, values)
    masked = design_criteria.masked(text, values)
    assert masked == HEAD + expected
    assert not design_criteria.holds(masked, values) and design_criteria.masked(masked, values) == masked
    assert design_criteria.shown(text, values) == masked


@pytest.mark.parametrize(
    "body,values",
    [
        ("```\n- alpha-one\n- beta-two\n```\n", ("alpha-one beta-two",)),  # code: no list
        ("`a|b` 글\n", ("a | b",)),  # inline code in a paragraph is not split
        ("- alpha-one 다른\n", ("alpha-one beta-two",)),  # one word of the value only
        ("- * 목록\n- **굵게** ****\n", ("*", "**", "  ", "\t")),  # values of only marks or spaces
        ("- alpha-one\n```\nbeta-two\n```\n", ("alpha-one beta-two",)),  # a fence at the margin ends the item
    ],
)
def test_nothing_is_masked_where_the_criteria_never_join_the_value(body, values):
    text = HEAD + body
    assert not design_criteria.holds(text, values)
    assert design_criteria.masked(text, values) == text
    assert design_criteria.shown(text, values) is text


def test_a_text_without_values_is_shown_unchanged():
    text = (HEAD + "- 첫 기준\n").replace("\n", "\r\n")
    assert not design_criteria.holds(text, ())
    assert design_criteria.shown(text, ("없는 값",)) is text


def test_a_criterion_made_only_of_the_value_drops_out_and_the_design_falls_short():
    text = HEAD + "alpha-one\n***\nbeta-two\n"
    masked = design_criteria.masked(text, ("alpha-one beta-two",))
    assert design_criteria.check(masked).missing == ("acceptance",)  # "****" reads as a break
    assert not DesignAssessment().assess(masked).sufficient


def test_values_that_join_one_another_are_masked_within_the_rounds(monkeypatch):
    # Masking one place makes the next: each round finds one more, all within 4 + values rounds.
    values = ("qa qb", "**** qc", "**** qd", "**** qe", "**** qf")
    text = HEAD + "- qa\n  - qb\n  - qc\n  - qd\n  - qe\n  - qf\n"
    monkeypatch.setattr(design_criteria, "_by_line", lambda *a: pytest.fail("rounds ran out"))
    masked = design_criteria.masked(text, values)
    assert not design_criteria.holds(masked, values) and "q" not in masked[len(HEAD):]


# A document generator for the properties below: value words are made of letters no other text
# uses (q, z and digits) with three-letter pieces no two words share, so a piece left anywhere
# is a piece of a value.
TEMPLATES = [
    "- {}", "  - {}", "- [ ] {}", "  - [x] {}", "1. {}", "    2. {}", "{}", "{} {}", "- {} {}", "***", "| --- |",
    "<!-- 메모 -->", "  ```", "```", "- ```", "  | memo |", "", "| H | K |\n|---|---|\n| {} |  | {} |",
    "| H |\n|---|\n| {}\\|{} |", "  {}", "~~~", "- {} <!-- x --> {}",
]
FILL = ["가나", "ABC", "다라마", "DEF"]


def generated(rng):
    grams: set[str] = set()
    values = []
    for _ in range(rng.randint(1, 2)):
        words = []
        while len(words) < rng.randint(1, 3):
            word = "".join(rng.choice("qz0123456789") for _ in range(5))
            pieces = {word[i : i + 3] for i in range(3)}
            if not pieces & grams:
                grams |= pieces
                words.append(word)
        values.append((words, rng.choice([" ", " ", "\n", " | "]).join(words)))
    order = [word for words, _ in values for word in words]
    lines, k = [], 0
    for _ in range(rng.randint(2, 7)):
        template, parts = rng.choice(TEMPLATES), []
        for _ in range(template.count("{}")):
            if k < len(order) and rng.random() < 0.75:
                word, k = order[k], k + 1
                if rng.random() < 0.15:  # a comment inside a value word
                    cut = rng.randint(1, len(word) - 1)
                    word = word[:cut] + "<!--c-->" + word[cut:]
                parts.append(word)
            else:
                parts.append(rng.choice(FILL))
        lines.append(template.format(*parts))
    lines += [rng.choice(["  {}", "- {}", "{}"]).format(word) for word in order[k:]]
    text = HEAD + "\n".join(lines) + "\n"
    return (text.replace("\n", "\r\n") if rng.random() < 0.1 else text), values


def read_texts(text):
    plain = text.replace("\r\n", "\n").replace("\r", "\n")
    return [found for found, _ in design_criteria._sourced(design_criteria._document(plain)[3])]


def properties(text, values):
    sent = tuple(value for _, value in values)
    looked_for = design_criteria._values(sent)
    held = design_criteria.holds(text, sent)
    whole = read_texts(text)
    for name in design_criteria.LABELS:  # 1. every category's criteria are read with the document
        assert all(found in whole for found in design_criteria.items(design_criteria.section_lines(text)[name]))
    assert held or not any(holds_value(found, looked_for) for found in whole)  # 2
    masked = design_criteria.masked(text, sent)
    assert not any(holds_value(found, looked_for) for found in read_texts(masked))  # 3
    assert design_criteria.masked(masked, sent) == masked and not design_criteria.holds(masked, sent)  # 4
    assert held or not holds_value(text, looked_for)  # 5
    for words, value in values:  # 6. no piece of a value is left once it is found
        if design_criteria.holds(text, (value,)):
            assert not [word[i : i + 3] for word in words for i in range(3) if word[i : i + 3] in masked], (text, value)
    return held


@pytest.mark.parametrize("seed", [7, 11])
def test_masking_keeps_its_properties_over_generated_documents(monkeypatch, seed):
    # 7. the documents need neither the wide way nor masking whole lines.
    monkeypatch.setattr(design_criteria, "_wide", lambda *a: pytest.fail("wide way"))
    monkeypatch.setattr(design_criteria, "_by_line", lambda *a: pytest.fail("whole lines"))
    rng = random.Random(seed)
    held = sum(properties(*generated(rng)) for _ in range(1500))
    assert held > 600  # most documents hold a value somewhere


@pytest.mark.parametrize("forced", ["wide", "line"])
def test_the_fallbacks_keep_the_same_properties(monkeypatch, forced):
    # 8. pieces never placed (every criterion takes the wide way), or no rounds before whole lines.
    if forced == "wide":
        monkeypatch.setattr(design_criteria, "_segments", lambda *a: None)
    else:
        monkeypatch.setattr(design_criteria, "_ROUNDS", -(10**6))
    rng = random.Random(3)
    for _ in range(800):
        properties(*generated(rng))
    text = HEAD + "  - 설정 alpha-one\n    - beta-two\n"
    assert design_criteria.masked(text, ("alpha-one beta-two",)).startswith(HEAD + "  - ")  # mark and indent stay


DOCUMENTS = [
    "- qa\n  - qb\n" * 20000,
    "| h | k |\n|---|---|\n" + "| qa |  | qb |\n" * 40000,
    "qa\n***\nqb\n" * 13333,
]


@pytest.mark.parametrize("body", DOCUMENTS, ids=["list", "table", "breaks"])
def test_long_documents_are_masked_in_time_and_memory(body, time_budget):
    text = "## 수용 기준\n" + body
    values = ("qa qb", "qa | qb")
    started = time.process_time()
    masked = design_criteria.masked(text, values)
    assert time.process_time() - started < time_budget(5)
    assert "qa" not in masked and "qb" not in masked
    design_criteria._found.cache_clear()
    tracemalloc.start()
    try:
        design_criteria.check(text)
        reading = tracemalloc.get_traced_memory()[1]
    finally:
        tracemalloc.stop()
    tracemalloc.start()
    try:
        design_criteria.masked(text, values)
        peak = tracemalloc.get_traced_memory()[1]
    finally:
        tracemalloc.stop()
    assert peak <= reading * 1.5 + 2 * 2**20, (peak, reading)


def test_a_long_design_is_judged_in_time_and_once(time_budget):
    text = HEAD + "".join(f"- 기준 {n} 설명 글\n  - 하위 {n}\n" for n in range(9000))
    values = tuple(f"t192-{n:03d}" + (" 하위" if n % 3 == 0 else "") for n in range(300))
    design_criteria._found.cache_clear()
    started = time.process_time()
    assert not design_criteria.holds(text, values)
    assert time.process_time() - started < time_budget(2)
    started = time.process_time()
    assert not design_criteria.holds(text, values)
    assert time.process_time() - started < time_budget(0.1)  # read once
    context = json.dumps({"approved_design": text, "nodes": [{"approved_design": text}] * 4}, ensure_ascii=False)
    started = time.process_time()
    assert design_criteria.withheld_in(context, values, values) is context
    assert time.process_time() - started < time_budget(4)


def test_sending_masks_the_design_and_withholds_the_criteria():
    design = HEAD + "- alpha-one\n  - beta-two\n"
    criteria = [{"id": "DC-01", "text": "alpha-one beta-two"}]
    context = json.dumps({"approved_design": design, "nodes": [{"approved_design": design, "acceptance_criteria": criteria}]}, ensure_ascii=False)
    sent = json.loads(design_criteria.withheld_in(context, ("alpha-one beta-two",), ("alpha-one beta-two",)))
    assert sent["approved_design"] == sent["nodes"][0]["approved_design"] == HEAD + "- ****\n"
    assert sent["nodes"][0]["acceptance_criteria"] == [{"id": "DC-01", "text": design_criteria.WITHHELD}]
    only = json.dumps({"approved_design": design}, ensure_ascii=False)  # no criteria: still masked
    assert "beta-two" not in design_criteria.withheld_in(only, ("alpha-one beta-two",), ("alpha-one beta-two",))
    decoy = json.loads(design_criteria.withheld_in(context, ("alpha-one beta-two",), ()))  # decoy forms only
    assert decoy["approved_design"] == design and decoy["nodes"][0]["acceptance_criteria"][0]["text"] == design_criteria.WITHHELD
    assert design_criteria.withheld_in(context, ("없는 값",), ("없는 값",)) is context


VALUE = "t192-alpha-one t192-beta-two"
JOINED = "- t192-alpha-one\n  - t192-beta-two"


def test_a_direct_plan_holding_a_value_is_refused_before_the_approval(workspace, monkeypatch):  # noqa: F811
    monkeypatch.setattr(secrets, "redaction", lambda root, **_: ((), []))
    project = plan(workspace, design=DESIGN.replace("- 셋째 기준", JOINED))
    monkeypatch.setattr(secrets, "redaction", lambda root, **_: ((VALUE,), []))
    envelope, rejected = approve(workspace)
    assert rejected and envelope["error"]["code"] == ErrorCode.POLICY_VIOLATION.value
    assert envelope["error"]["message"] == design_criteria.REFUSED
    assert project.store.db.rows("SELECT * FROM approvals WHERE target_type='plan'") == []
    assert snapshot_rows(project) == [] and not list(workspace.glob("**/worktrees/T"))
    # The way out the message gives: refine, approve the design, a new plan, approve it.
    source = workspace.parent / "design.md"
    source.write_text(DESIGN.replace("- 셋째 기준", JOINED), encoding="utf-8")
    _args, envelope, rejected = execute(["design", "refine", "EXAMPLE", "D", str(source), "--root", str(workspace)])
    assert not rejected, envelope
    version = envelope["result"]["version"]
    assert "t192-" not in json.dumps(envelope, ensure_ascii=False)
    assert not execute(["design", "approve", "D", str(version), "--root", str(workspace), "--actor", "user"])[2]
    project.store.create_plan("EXAMPLE", "PLAN2", "D", version, [{"id": "T2", "title": "Task", "system_name": "Example"}])
    _args, envelope, rejected = execute(["plan", "approve", "PLAN2", "--root", str(workspace), "--actor", "user", "--json"])
    assert not rejected, envelope
    assert all("t192-" not in row["resolved_json"] for row in snapshot_rows(project))


def test_a_plain_value_is_refused_before_the_approval_too(workspace, monkeypatch):  # noqa: F811
    monkeypatch.setattr(secrets, "redaction", lambda root, **_: ((), []))
    project = plan(workspace, design=DESIGN.replace("- 셋째 기준", "- 셋째 t192-plain-value"))
    monkeypatch.setattr(secrets, "redaction", lambda root, **_: (("t192-plain-value",), []))
    envelope, rejected = approve(workspace)
    assert rejected and envelope["error"]["message"] == design_criteria.REFUSED
    assert project.store.db.rows("SELECT * FROM approvals WHERE target_type='plan'") == []


def test_values_of_only_marks_never_refuse_an_approval(workspace, monkeypatch):  # noqa: F811
    monkeypatch.setattr(secrets, "redaction", lambda root, **_: ((), []))
    plan(workspace, design=DESIGN.replace("- 셋째 기준", "- **셋째** 기준 *"))
    monkeypatch.setattr(secrets, "redaction", lambda root, **_: (("*", "**"), []))
    envelope, rejected = approve(workspace)
    assert not rejected, envelope


def test_a_quick_fix_stores_its_design_with_joined_values_masked(runtime):  # noqa: F811
    created = quick_fix.create(runtime, "source", "하위 목록 값", JOINED, "local-web-user", masks=(VALUE,))
    design = runtime.store.db.rows("SELECT content FROM design_documents WHERE id=?", (created["design_id"],))[0]
    assert "t192-" not in design["content"]
    assert "t192-" not in json.dumps(runtime.store.snapshot(created["task_id"])["resolved"], ensure_ascii=False)


def test_the_role_context_masks_a_value_registered_after_the_snapshot(workspace, monkeypatch):  # noqa: F811
    monkeypatch.setattr(secrets, "redaction", lambda root, **_: ((), []))
    project = plan(workspace, design=DESIGN.replace("- 셋째 기준", JOINED))
    assert not approve(workspace)[1]
    before = automation_context(project, "T")
    assert "t192-beta-two" in before["approved_design"]
    monkeypatch.setattr(project.store, "secrets", (*project.store.secrets, VALUE))
    context = automation_context(project, "T")
    assert "t192-" not in context["approved_design"] and "- ****" in context["approved_design"]
    assert {c["text"] for c in context["acceptance_criteria"]} == {design_criteria.WITHHELD}
    monkeypatch.setattr(project.store, "secrets", ())
    assert automation_context(project, "T") == before  # nothing registered: the same context


def test_a_runner_sends_the_design_with_a_joined_value_masked(tmp_path):
    context = json.dumps({"approved_design": HEAD + JOINED + "\n"}, ensure_ascii=False)
    adapter = CliRunnerAdapter("codex_cli", {"mask_secrets": lambda: (VALUE,)}, tmp_path)
    sent = json.loads(adapter._outbound(context))
    assert "t192-" not in sent["approved_design"]


def test_a_studio_handoff_stores_its_design_with_values_across_comments_masked(tmp_path, monkeypatch):
    root, repo, _source, _target = cast(Any, journey_workspace).__wrapped__(tmp_path)
    mock = {"tone": "indigo", "screens": [{"id": "SCR-001", "title": "t192-fix<!--c-->ture 목록", "elements": []}]}
    with StudioStore(root).transaction() as db:
        db.execute("UPDATE mocks SET payload=?, digest=? WHERE project_id=?", (json.dumps(mock, sort_keys=True), digest(mock), "STUDIO-001"))
        (spec,) = db.execute("SELECT digest FROM specs WHERE project_id=?", ("STUDIO-001",)).fetchall()
        bound = digest({"mock": digest(mock), "spec": spec[0], "screen": "SCR-001"})  # the screen confirmed again
        db.execute("UPDATE approvals SET digest=? WHERE project_id=?", (bound, "STUDIO-001"))
    monkeypatch.setattr(secrets, "strict_secrets", lambda *a: ("t192-fixture",))
    first = studio_handoff.preview(repo.db, root, {"project_id": "P1", "source_studio_id": "STUDIO-001"})
    result = studio_handoff.commit(repo.db, root, dict(first["selection"], preview_digest=first["preview_digest"], request_id="IMPORT-T192"))
    (row,) = repo.db.rows("SELECT content FROM design_documents WHERE id=?", (result["design_id"],))
    assert "t192-fix" not in row["content"] and '"title":"**** 목록"' in row["content"]


def test_key_formats_and_line_ends_alone_are_no_value():
    text = HEAD + "- 예시 sk-t192fakekeyt192fakekey\n"
    assert not design_criteria.holds(text, ("없는 값",)) and design_criteria.shown(text, ("없는 값",)) is text
    assert "t192fakekey" not in design_criteria.masked(text, ("없는 값",))  # masking still takes key formats


def test_a_value_with_other_line_ends_is_found_by_both():
    text = HEAD + "- alpha-x\n  beta-y\n"
    assert design_criteria.holds(text, ("alpha-x\r\nbeta-y",))
    assert "alpha-x" not in design_criteria.masked(text, ("alpha-x\r\nbeta-y",))


def test_masking_a_fenced_item_keeps_the_sections_as_they_were_read():
    text = HEAD + "- ```\n  fx-a\n  ```\n  fx-b\n"
    masked = design_criteria.masked(text, ("fx-a fx-b",))
    assert masked == HEAD + "- ****\n"
    assert design_criteria.check(masked).missing == design_criteria.check(text).missing == ()


def test_a_decoy_form_is_withheld_on_sending_but_left_in_the_role_context(workspace, monkeypatch):  # noqa: F811
    from agent_dev.domain.honeytoken import DecoyText

    monkeypatch.setattr(secrets, "redaction", lambda root, **_: ((), []))
    project = plan(workspace, design=DESIGN.replace("- 셋째 기준", JOINED))
    assert not approve(workspace)[1]
    monkeypatch.setattr(project.store, "secrets", (DecoyText(VALUE),))
    context = automation_context(project, "T")
    assert "t192-beta-two" in context["approved_design"]  # decoy forms are not masked in the context
    assert design_criteria.WITHHELD not in {c["text"] for c in context["acceptance_criteria"]}
    raw = json.dumps(context, ensure_ascii=False)
    sent = json.loads(design_criteria.withheld_in(raw, (VALUE,), ()))  # sending: decoys withhold only
    assert {c["text"] for c in sent["acceptance_criteria"]} == {design_criteria.WITHHELD}
    assert sent["approved_design"] == context["approved_design"]


def test_a_quick_fix_masks_a_value_its_own_template_joins(runtime):  # noqa: F811
    # The description is masked before it is quoted; quoting puts "> " between its lines, which
    # the criteria reading keeps, so a value spelled with it is only found in the whole design.
    value = "t192-quote-a > t192-quote-b"
    created = quick_fix.create(runtime, "source", "인용으로 이어지는 값", "t192-quote-a\nt192-quote-b", "local-web-user", masks=(value,))
    design = runtime.store.db.rows("SELECT content FROM design_documents WHERE id=?", (created["design_id"],))[0]
    assert "t192-quote" not in design["content"]


def test_pieces_placed_wrongly_take_the_wide_way(monkeypatch):
    # The piece check is what keeps a wrong place from masking the wrong text.
    original = design_criteria.markdown_read.pieces

    def shifted(text, kept, mode):
        return [[[(read, a + 1, b + 1) for read, a, b in word] for word in words] for words in original(text, kept, mode)]

    monkeypatch.setattr(design_criteria.markdown_read, "pieces", shifted)
    text = HEAD + "- alpha-one\n  - beta-two\n"
    masked = design_criteria.masked(text, ("alpha-one beta-two",))
    assert masked == HEAD + "- ****\n" and not design_criteria.holds(masked, ("alpha-one beta-two",))


def test_the_api_runner_sends_the_design_with_a_joined_value_masked(monkeypatch):
    from types import SimpleNamespace

    from test_multi_ai import api_config

    from agent_dev.adapters.api_runner import ApiRunnerAdapter

    context = json.dumps({"approved_design": HEAD + JOINED + "\n"}, ensure_ascii=False)
    seen = []

    def stop(prompt, *args, **kwargs):
        seen.append(prompt)  # what would be sent, after the last masking
        raise RuntimeError("stop")

    adapter = ApiRunnerAdapter("compatible_api", dict(api_config("compatible_api", "http://127.0.0.1:9"), mask_secrets=lambda: (VALUE,)))
    monkeypatch.setattr(adapter, "generate", stop)
    monkeypatch.setattr(adapter, "design_images", lambda context: None)
    with pytest.raises(RuntimeError):
        adapter.execute(SimpleNamespace(capabilities=frozenset({"text.generate"}), context=context, task=SimpleNamespace(definition={}), phase_id="test", timeout_seconds=1))
    assert seen and "t192-" not in str(seen[0])
