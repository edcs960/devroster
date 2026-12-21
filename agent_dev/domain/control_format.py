"""Parser messages for a Harness Control block that is missing or not valid JSON (T-107 D5).

The harness raises them and the DAG asks the AI to repair only these: anything else (unknown
fields, bad status, wrong owner) is a real answer and is never "repaired". One place, so a reworded
message cannot quietly turn the repair off.
"""

MALFORMED = "Harness Control JSON 형식이 올바르지 않습니다."
NOT_ONE_BLOCK = "Harness Control 블록이 정확히 하나 있어야 합니다."
FORMAT_ERRORS = frozenset({MALFORMED, NOT_ONE_BLOCK})
# A format repair that changed files: the result is refused, never taken as the repaired answer.
REPAIR_CHANGED_FILES = "형식 복구 응답이 파일을 바꿨습니다."
