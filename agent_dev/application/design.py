"""Design sufficiency is explicit; an incomplete document cannot enable implementation."""

from dataclasses import dataclass
from typing import ClassVar

from agent_dev.domain import design_criteria


@dataclass(frozen=True)
class SufficiencyResult:
    sufficient: bool
    missing: tuple[str, ...]
    question: str
    empty: tuple[str, ...] = ()  # T-173: a heading with nothing under it (also in ``missing``)
    criteria: tuple[dict[str, str], ...] = ()  # ``DC-01`` ... read from the acceptance section


class DesignAssessment:
    # Labels accept existing Korean and English deliverable conventions.
    required: ClassVar[dict[str, tuple[str, ...]]] = design_criteria.LABELS
    questions: ClassVar[dict[str, str]] = {
        "scope": "구현할 범위와 범위 밖 항목을 설계 문서에 적어주세요.",
        "acceptance": "성공을 확인할 수용 기준을 설계 문서에 적어주세요.",
        "constraints": "구현 시 지켜야 할 제약과 정책을 설계 문서에 적어주세요.",
    }
    empty_questions: ClassVar[dict[str, str]] = {
        "scope": "범위 제목 아래가 비어 있습니다. 구현할 범위와 범위 밖 항목을 적어주세요.",
        "acceptance": "수용 기준 제목 아래가 비어 있습니다. 성공을 확인할 기준을 목록(- 항목)으로 적어주세요.",
        "constraints": "제약 제목 아래가 비어 있습니다. 구현 시 지켜야 할 제약과 정책을 적어주세요.",
    }
    too_many = (
        f"수용 기준이 {design_criteria.MAX_CRITERIA}개를 넘습니다. "
        f"작업을 나누거나 기준을 합쳐 {design_criteria.MAX_CRITERIA}개 이하로 적어주세요."
    )

    def assess(self, content: str, secrets: tuple[str, ...] = ()) -> SufficiencyResult:
        found = design_criteria.check(content, tuple(secrets))
        if found.missing:
            first = found.missing[0]
            texts = self.empty_questions if first in found.empty else self.questions
            question = texts[first]
        else:
            question = self.too_many if found.too_many else ""
        return SufficiencyResult(
            not found.missing and not found.too_many,
            found.missing,
            question,
            found.empty,
            found.criteria,
        )
