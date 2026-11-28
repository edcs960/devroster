"""Parse only bounded usage fields from provider machine-readable results."""

import json

from agent_dev.domain.execution_limits import safe_usage
from agent_dev.domain.session_ids import valid as valid_session


def codex_usage(stdout):
    totals = {}
    for line in stdout.splitlines():
        try:
            event = json.loads(line)
        except ValueError:
            continue
        if isinstance(event, dict) and event.get("type") == "turn.completed":
            for key, count in safe_usage(event.get("usage")).items():
                totals[key] = totals.get(key, 0) + count
    return totals


def codex_session(stdout):
    """Thread id from a Codex ``exec --json`` event stream, or an empty string."""
    for line in stdout.splitlines():
        try:
            event = json.loads(line)
        except ValueError:
            continue
        if isinstance(event, dict) and event.get("type") == "thread.started":
            value = event.get("thread_id")
            return value if isinstance(value, str) and valid_session(value) else ""
    return ""


def _claude_final(stdout):
    """The result object of ``--output-format json``, or the last ``result`` event of
    ``stream-json`` (one JSON event per line); None when there is neither."""
    try:
        result = json.loads(stdout)
    except ValueError:
        result = None
    if isinstance(result, dict):
        return result
    for line in reversed(stdout.splitlines()):
        try:
            event = json.loads(line)
        except ValueError:
            continue
        if isinstance(event, dict) and event.get("type") == "result":
            return event
    return None


def claude_session(stdout):
    """Session id from a Claude json result or stream, or an empty string."""
    result = _claude_final(stdout)
    value = result.get("session_id") if result else None
    return value if isinstance(value, str) and valid_session(value) else ""


def claude_usage(usage):
    """Claude reports cache reads and writes beside input_tokens; keep them.

    Cache reads become cached_input_tokens (Anthropic style: not inside input_tokens, priced
    at the cached rate). Cache writes are input the model processed, so they join
    input_tokens and are priced at the input rate (Anthropic bills them a little higher).
    """
    if not isinstance(usage, dict):
        return {}
    mapped = dict(usage)
    read, written = usage.get("cache_read_input_tokens"), usage.get("cache_creation_input_tokens")
    if type(read) is int and read >= 0:
        mapped["cached_input_tokens"] = read
    if type(written) is int and written >= 0 and type(usage.get("input_tokens")) is int:
        mapped["input_tokens"] = usage["input_tokens"] + written
    return safe_usage(mapped)


def claude_result(stdout):
    result = _claude_final(stdout)
    if result is None:
        return stdout, {}
    return str(result.get("result", "")), claude_usage(result.get("usage"))


# Detailed record (schema 2, domain/usage_record.py). The legacy counters above stay as they are.


def _mapping(value) -> dict:
    return value if isinstance(value, dict) else {}


def claude_detail(stdout, selected_model="", resumed=False, session=""):
    """Claude's final result as a usage record: one part per model of ``modelUsage``.

    Without ``modelUsage`` the top-level ``usage`` is one part of the selected model (not
    observed). The cache-write lifetime split of ``usage.cache_creation`` goes into the part whose
    counters are exactly the top-level ``usage`` (the main model; Claude CLI also reports its own
    side calls, e.g. a small model, in ``modelUsage``), otherwise to the call. Neither count is
    used to correct the other.
    """
    from agent_dev.domain import usage_record as record

    result = _claude_final(stdout)
    if not isinstance(result, dict):
        return {}
    usage = _mapping(result.get("usage"))
    creation = _mapping(usage.get("cache_creation"))
    ttl = (
        {"5m": creation.get("ephemeral_5m_input_tokens"), "1h": creation.get("ephemeral_1h_input_tokens")}
        if creation
        else None
    )
    models = _mapping(result.get("modelUsage"))
    if models:
        rows = [(name, row) for name, row in list(models.items())[: record.MAX_PARTS] if isinstance(row, dict)]
        # ``usage`` and ``modelUsage`` may count different things (a resumed session, subagents):
        # the lifetime split goes into the part only when both agree on the cache writes.
        five, hour = (record.count(ttl["5m"]), record.count(ttl["1h"])) if ttl else (None, None)
        top = [record.count(usage.get(key)) for key in ("input_tokens", "output_tokens", "cache_read_input_tokens")]

        def main(row):  # The model the top-level usage reports.
            counts = [record.count(row.get(key)) for key in ("inputTokens", "outputTokens", "cacheReadInputTokens")]
            written = record.count(row.get("cacheCreationInputTokens"))
            return written is not None and five is not None and hour is not None and five + hour == written and (
                len(rows) == 1 or (None not in top and counts == top)
            )

        matches = [index for index, (_name, row) in enumerate(rows) if main(row)]
        target = matches[0] if len(matches) == 1 else None
        same = target is not None
        parts = [
            record.part(
                "claude_cli", name, observed=True,
                input_reported=row.get("inputTokens"), output=row.get("outputTokens"),
                cache_read=row.get("cacheReadInputTokens"), cache_write=row.get("cacheCreationInputTokens"),
                ttl=ttl if index == target else None,
            )
            for index, (name, row) in enumerate(rows)
        ]  # fmt: skip
        entry = record.call("claude_cli", "model_usage", parts, resumed=resumed, session=session,
                            ttl=None if same else ttl, ttl_scope="usage")  # fmt: skip
    elif usage:
        parts = [
            record.part(
                "claude_cli", selected_model, observed=False,
                input_reported=usage.get("input_tokens"), output=usage.get("output_tokens"),
                cache_read=usage.get("cache_read_input_tokens"), cache_write=usage.get("cache_creation_input_tokens"),
                ttl=ttl,
            )
        ]  # fmt: skip
        entry = record.call("claude_cli", "usage", parts, resumed=resumed, session=session)
    else:
        return {}
    return record.detail(entry)


def codex_detail(stdout, selected_model=""):
    """Codex ``exec --json``: the sums of every ``turn.completed`` usage as one part.

    Codex does not report its model, so the part carries the selected model, not observed.
    """
    from agent_dev.domain import usage_record as record

    totals, seen, consistent = {}, False, True
    for line in stdout.splitlines():
        try:
            event = json.loads(line)
        except ValueError:
            continue
        if not (isinstance(event, dict) and event.get("type") == "turn.completed" and isinstance(event.get("usage"), dict)):
            continue
        seen = True
        turn = {k: record.count(event["usage"].get(k)) for k in ("input_tokens", "cached_input_tokens", "cache_write_input_tokens")}
        if turn["input_tokens"] is not None and (turn["cached_input_tokens"] or 0) + (turn["cache_write_input_tokens"] or 0) > turn["input_tokens"]:
            consistent = False  # Checked per turn: another turn's input must not hide it.
        for key in ("input_tokens", "cached_input_tokens", "cache_write_input_tokens", "output_tokens"):
            value = record.count(event["usage"].get(key))
            # A counter missing from any turn is unknown for the whole call.
            totals[key] = None if value is None or totals.get(key, 0) is None else totals.get(key, 0) + value
    if not seen:
        return {}
    if not consistent:
        totals["cached_input_tokens"] = totals["cache_write_input_tokens"] = None
    entry = record.call(
        "codex_cli", "turns",
        [record.part("codex_cli", selected_model, observed=False,
                     input_reported=totals.get("input_tokens"), output=totals.get("output_tokens"),
                     cache_read=totals.get("cached_input_tokens"), cache_write=totals.get("cache_write_input_tokens"))],
    )  # fmt: skip
    return record.detail(entry)


def gemini_detail(data):
    """Gemini CLI ``-o json``: one part per model of ``stats.models`` (prompt includes cached)."""
    from agent_dev.domain import usage_record as record

    stats = _mapping(data.get("stats")) if isinstance(data, dict) else {}
    models = _mapping(stats.get("models"))
    parts = []
    for name, row in list(models.items())[: record.MAX_PARTS]:
        tokens = _mapping(row.get("tokens")) if isinstance(row, dict) else {}
        if not tokens:
            continue
        candidates, thoughts = record.count(tokens.get("candidates")), record.count(tokens.get("thoughts", 0))
        output = candidates + thoughts if candidates is not None and thoughts is not None else None
        parts.append(
            record.part("gemini_cli", name, observed=True, input_reported=tokens.get("prompt"),
                        output=output, cache_read=tokens.get("cached"))
        )  # fmt: skip
    return record.detail(record.call("gemini_cli", "stats", parts)) if parts else {}
