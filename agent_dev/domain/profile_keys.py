"""Which keys of a saved profile and of a task's ``config_override`` this DevRoster does not know
(T-107): named in the refusal, so the user can delete them or use a version that knows them."""

from collections.abc import Iterable, Mapping
from typing import cast


def unknown_keys_problem(profile: Mapping[str, object], override: object, known: Iterable[str]) -> str | None:
    """The refusal sentence, or None when every key is known."""
    if not isinstance(override, Mapping):
        return "작업의 config_override는 항목 이름과 값을 짝지은 객체여야 합니다."
    keys: set[object] = set(profile) | set(cast("Mapping[object, object]", override))
    unknown = keys - set(known)
    if not unknown:
        return None
    names = ", ".join(sorted(map(str, unknown)))[:200]
    return f"알 수 없는 프로필·작업 설정 항목이 있습니다({names}). 그 항목을 지우거나 이 항목을 아는 DevRoster 버전을 쓰세요."
