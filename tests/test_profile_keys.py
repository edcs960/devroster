from agent_dev.adapters.workflow_runtime import PROFILE_KEYS
from agent_dev.domain.profile_keys import unknown_keys_problem


def test_unknown_profile_and_override_keys_are_named():
    known = min(PROFILE_KEYS)
    assert unknown_keys_problem({known: 1}, {}, PROFILE_KEYS) is None
    assert unknown_keys_problem({known: 1}, {known: 2}, PROFILE_KEYS) is None
    problem = unknown_keys_problem({known: 1, "zz_profile": 1}, {"yy_override": 2}, PROFILE_KEYS)
    assert problem is not None and "(yy_override, zz_profile)" in problem and "DevRoster 버전" in problem
    problem = unknown_keys_problem({}, {"k" * 500: 1}, PROFILE_KEYS)
    assert problem is not None and "k" * 200 in problem and "k" * 201 not in problem


def test_an_override_that_is_not_an_object_says_so():
    for override in ("x", [1], 3):
        problem = unknown_keys_problem({}, override, PROFILE_KEYS)
        assert problem == "작업의 config_override는 항목 이름과 값을 짝지은 객체여야 합니다."
