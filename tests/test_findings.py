"""T-34 (audit #8): one retry budget key for the linear and the DAG path."""

import inspect
import re
from pathlib import Path

from agent_dev.domain.content import digest
from agent_dev.domain.findings import (
    ISSUE_TYPE_RULE,
    ISSUE_TYPES,
    issue_category,
    retry_fingerprint,
)


def test_issue_types_are_a_fixed_list_and_anything_else_is_other():
    assert ISSUE_TYPES == ("implementation", "verification", "design", "requirements", "tests", "security",
                           "documentation", "other")  # fmt: skip
    for value in ISSUE_TYPES:
        assert issue_category(value) == value
    assert issue_category(" Implementation \n") == "implementation"
    for value in ("code", "bug", "none", "", None, 3, ["implementation"], "implementation" * 1000, "İmplementation"):
        assert issue_category(value) == "other", value
    assert all(value in ISSUE_TYPE_RULE for value in ISSUE_TYPES)


def test_the_key_is_task_node_target_and_category_never_the_wording():
    key = retry_fingerprint("T", "qa", "developer", "implementation")
    assert key == retry_fingerprint("T", "qa", "developer", "  IMPLEMENTATION ")
    assert len({key, retry_fingerprint("U", "qa", "developer", "implementation"),
                retry_fingerprint("T", "reviewer", "developer", "implementation"),
                retry_fingerprint("T", "qa", "architect", "implementation"),
                retry_fingerprint("T", "qa", "developer", "design")}) == 5  # fmt: skip
    assert retry_fingerprint("T", "qa", "developer", "code") == retry_fingerprint("T", "qa", "developer", "code-quality")
    assert list(inspect.signature(retry_fingerprint).parameters) == ["task_id", "node_id", "target", "issue_type"]


def test_keys_of_listed_types_are_the_ones_the_dag_path_already_stored():
    for value in ("implementation", "verification"):  # open findings keep their budget after the update
        assert retry_fingerprint("T", "n", "t", value) == digest(["T", "n", "t", value])
    assert retry_fingerprint("T", "red-check", "test-automation", "verification") == digest(
        ["T", "red-check", "test-automation", "verification"]
    )


def test_every_retry_budget_key_comes_from_the_shared_function():
    root = Path(__file__).resolve().parents[1] / "agent_dev" / "application"
    for path in root.rglob("*.py"):
        text = path.read_text(encoding="utf-8")
        assert not re.search(r"fingerprint\s*=\s*digest\(", text), path
        for match in re.finditer(r"fingerprint\s*=\s*(\w+)\(", text):
            assert match.group(1) == "retry_fingerprint", (path, match.group(0))
    calls = sum(path.read_text(encoding="utf-8").count("retry_fingerprint(") for path in root.rglob("*.py"))
    reentries = sum(path.read_text(encoding="utf-8").count(".reenter(") for path in root.rglob("*.py"))
    assert calls == reentries == 4  # linear, red check, required verification, role node
