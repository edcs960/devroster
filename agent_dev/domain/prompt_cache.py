"""Prompt order for provider prompt caching: what repeats across calls comes first.

Providers reuse a prompt by prefix: only the text identical to an earlier call, from the
first character on, is read from their cache. Prompt builders therefore put what repeats
first and open the per-call part with ``CALL_SECTION``. OpenAI, xAI and Gemini find the
shared prefix on their own; Anthropic reuses it only when the request marks where it ends
(adapters/api_runner.py). Order and markers never change what the model is asked.

A workflow step's context is one line of JSON; before an API call ``cacheable`` splits it into
the keys every step of the task repeats and the rest, with ``CALL_SECTION`` between (T-32).
Anthropic then caches the first part across the steps of a task — only between steps that use
the same model and effort, since its cache is kept per model and an effort change discards it.
"""

import json

# Opens the per-call part of a prompt. Untrusted data before it is serialized as one line of
# JSON, where a line break is always escaped, so data cannot contain this line.
CALL_SECTION = "\nTHIS CALL:\n"

# Workflow context keys that are the same for every phase of a task, most widely shared
# first: the project's rules, then the approved design, then the task itself.
STABLE_CONTEXT_KEYS = (
    "operating_rules",
    "project_rules",
    "project_rules_rule",
    "rule",
    "context_policy",
    "output_language_rule",
    "issue_type_rule",
    "commit_message_rule",
    "approved_design",
    "knowledge_verified_data",
    "task",
    "snapshot_digest",
    "write_scope",
    "repositories",
    "tool_preparation_warnings",
)


def stable_first(payload):
    """``payload`` with the keys every phase of the task repeats moved to the front."""
    head = {key: payload[key] for key in STABLE_CONTEXT_KEYS if key in payload}
    return {**head, **{key: value for key, value in payload.items() if key not in head}}


# Opens a split workflow context: what follows up to CALL_SECTION is the same for every step.
HEAD_LABEL = "TASK CONTEXT (JSON, the same for every step of this task):\n"


def cacheable(context):
    """``context`` (a workflow step's JSON) as the repeated keys, ``CALL_SECTION`` and the rest.

    Each part is one line of JSON, so data cannot form ``CALL_SECTION``; joined, the two parts
    hold exactly the original keys and values. Anything else — not JSON, not an object, no
    ``operating_rules`` (not a workflow step), or nothing step-specific — is returned unchanged.
    """
    try:
        payload = json.loads(context)
    except (TypeError, ValueError):
        return context
    if not isinstance(payload, dict) or "operating_rules" not in payload:
        return context
    head = {key: payload[key] for key in STABLE_CONTEXT_KEYS if key in payload}
    tail = {key: value for key, value in payload.items() if key not in head}
    if not tail:
        return context
    return (HEAD_LABEL + json.dumps(head, ensure_ascii=False) + CALL_SECTION
            + json.dumps(tail, ensure_ascii=False))


def stable_length(prompt):
    """Leading characters of ``prompt`` that later calls repeat; 0 without a per-call part."""
    index = prompt.find(CALL_SECTION) if isinstance(prompt, str) else -1
    end = index + len(CALL_SECTION)
    return end if index > 0 and end < len(prompt) else 0
