"""Price book and budget alerts (CO-01).

Prices are data the project owner types in. An API model the owner did not enter is
priced from the automatic price list (domain/price_catalog.py) when one is attached
with ``with_auto_prices``; the owner's own row always wins. That list is in USD: a
project that counts in another currency shows those costs through the exchange rate its
owner typed in (``exchange_rate``), and its own price book is never converted. Nothing
here fetches prices or exchange rates, or reads subscription balances. Absent measurements stay
unknown (never zero), cached input is charged once according to how each
provider reports it, and budget alerts are estimates. Stopping is opt-in: with
``pause_at_budget`` a task pauses before its next AI call once the estimate reaches the
budget, and continues only when the user resumes it (each resume allows one more budget).
"""

from __future__ import annotations

import math
import re
from datetime import UTC, date, datetime

from agent_dev.domain import price_catalog
from agent_dev.domain.errors import DomainError, ErrorCode

CURRENCIES = {"USD", "KRW"}
POLICY_KEYS = {
    "currency", "alert_thresholds", "estimated_budget", "pause_at_budget", "price_book", "exchange_rate", "billing",
    "daily_cap",
}
# Upper bound of the daily cap on pay-per-use cost (T-72); above it the value is a typo.
MAX_DAILY_CAP = 1_000_000_000
# How a tool is paid (D-15): a subscription (monthly plan; its calls are shown at API prices but
# never counted in budgets) or pay-per-use (each call is money, counted in budgets).
BILLING_KINDS = {"subscription", "metered"}
# Upper bound of "1 USD in the project's currency"; above it the value is a typo.
MAX_EXCHANGE_RATE = 1_000_000
RATE_KEYS = ("input_per_million", "cached_input_per_million", "output_per_million")
# Providers whose input_tokens already include cached_input_tokens (OpenAI style).
CACHED_INSIDE_INPUT = {
    "codex_cli", "openai_api", "xai_api", "exaone_api", "compatible_api", "gemini_cli", "gemini_api"
}
# Providers that report cached reads separately from input_tokens (Anthropic style).
CACHED_SEPARATE = {"claude_cli", "anthropic_api"}


def _fail(message):
    raise DomainError(ErrorCode.INVALID_INPUT, message)


def _rate(value, label):
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value) or value < 0:
        _fail(f"{label}은 0 이상의 숫자여야 합니다.")
    return float(value)


def normalize_policy(value):
    """Validated usage_policy profile data (or None when not configured).

    ``exchange_rate`` (1 USD in the project's currency) is kept only for a project that
    does not count in USD, and only when set, so a policy without it reads as before.
    """
    if value in (None, {}):
        return None
    if not isinstance(value, dict) or set(value) - POLICY_KEYS:
        _fail("비용 설정 항목을 확인해주세요.")
    currency = value.get("currency", "USD")
    if currency not in CURRENCIES:
        _fail("통화는 USD 또는 KRW만 사용할 수 있습니다.")
    exchange = _rate(value.get("exchange_rate"), "환율")
    if exchange is not None and not 0 < exchange <= MAX_EXCHANGE_RATE:
        _fail("환율은 0보다 크고 1,000,000 이하인 숫자여야 합니다.")
    cap = _rate(value.get("daily_cap"), "하루 상한")
    if cap is not None and not 0 < cap <= MAX_DAILY_CAP:
        _fail("하루 상한은 0보다 크고 1,000,000,000 이하인 숫자여야 합니다.")
    if cap is not None and currency != price_catalog.CURRENCY and exchange is None:
        # The automatic price list is in USD: without a rate most calls would not count.
        _fail("하루 상한을 쓰려면 환율을 입력해주세요. 자동 가격표(USD)로 계산한 비용을 상한과 비교하는 데 씁니다.")
    thresholds = value.get("alert_thresholds", [])
    if not isinstance(thresholds, list) or len(thresholds) > 10:
        _fail("예산 알림 비율을 확인해주세요.")
    clean = []
    for item in thresholds:
        rate = _rate(item, "예산 알림 비율")
        if rate is None or not 0 < rate <= 1:
            _fail("예산 알림 비율은 0보다 크고 1 이하여야 합니다.")
        clean.append(rate)
    budget = _rate(value.get("estimated_budget"), "예상 예산")
    if clean and budget is None:
        _fail("예산 알림을 쓰려면 예상 예산을 입력해주세요.")
    pause = value.get("pause_at_budget", False)
    if not isinstance(pause, bool):
        _fail("예산 도달 시 일시정지 설정을 확인해주세요.")
    if pause and not budget:
        _fail("예산 도달 시 일시정지를 쓰려면 0보다 큰 예상 예산을 입력해주세요.")
    book = value.get("price_book", [])
    if not isinstance(book, list) or len(book) > 100:
        _fail("가격표는 100개까지 등록할 수 있습니다.")
    rows, seen = [], set()
    for row in book:
        if not isinstance(row, dict) or set(row) - {"provider", "model", "valid_from", *RATE_KEYS, *price_catalog.WRITE_RATES}:
            _fail("가격표 항목을 확인해주세요.")
        provider, model, valid_from = row.get("provider"), row.get("model"), row.get("valid_from", "1970-01-01")
        if not isinstance(provider, str) or not re.fullmatch(r"[a-z][a-z0-9_]{1,40}", provider):
            _fail("가격표의 AI 도구 이름을 확인해주세요.")
        if not isinstance(model, str) or not 1 <= len(model) <= 120:
            _fail("가격표의 모델 이름을 확인해주세요.")
        try:
            date.fromisoformat(valid_from)
        except (TypeError, ValueError):
            _fail("가격 적용 시작일은 YYYY-MM-DD 형식이어야 합니다.")
        key = (provider, model, valid_from)
        if key in seen:
            _fail(f"같은 모델·적용일의 가격이 중복되었습니다: {provider} {model} {valid_from}")
        seen.add(key)
        rates = {k: _rate(row.get(k), "단가") for k in RATE_KEYS}
        if rates["input_per_million"] is None or rates["output_per_million"] is None:
            _fail(f"{model}의 입력·출력 단가를 입력해주세요.")
        # Cache-write prices are optional and kept only when given, so older profiles read the same.
        rates.update({k: _rate(row[k], "캐시 생성 단가") for k in price_catalog.WRITE_RATES if k in row})
        rows.append({"provider": provider, "model": model, "valid_from": valid_from, **rates})
    billing = value.get("billing", {})
    if not isinstance(billing, dict) or len(billing) > 30:
        _fail("구독형·종량제 설정을 확인해주세요.")
    for provider, kind in billing.items():
        if not isinstance(provider, str) or not re.fullmatch(r"[a-z][a-z0-9_]{1,40}", provider) or kind not in BILLING_KINDS:
            _fail("구독형·종량제 설정을 확인해주세요.")
    policy = {
        "currency": currency,
        "alert_thresholds": sorted(set(clean)),
        "estimated_budget": budget,
        "pause_at_budget": pause,
        "price_book": sorted(rows, key=lambda r: (r["provider"], r["model"], r["valid_from"])),
    }
    if exchange is not None and currency != price_catalog.CURRENCY:
        policy["exchange_rate"] = exchange
    if billing:  # Only explicit choices are stored, so older profiles read the same.
        policy["billing"] = dict(sorted(billing.items()))
    if cap is not None:  # Stored only when set, so profiles without a cap keep their bytes.
        policy["daily_cap"] = cap
    return policy


def without_daily_cap(policy):
    """The usage_policy an approved snapshot keeps: the daily cap is read from the current
    settings at each call (T-72), never from a snapshot. A policy that had nothing but the cap
    (its other keys at their defaults) is left out whole, so the task still reads as "no cost
    settings"."""
    if not isinstance(policy, dict) or "daily_cap" not in policy:
        return policy
    kept = {key: value for key, value in policy.items() if key != "daily_cap"}
    defaults = {"currency": "USD", "alert_thresholds": [], "estimated_budget": None, "pause_at_budget": False,
                "price_book": []}  # fmt: skip
    return None if kept == defaults or not kept else kept


def billing_kind(policy, provider):
    """"subscription" or "metered" for ``provider`` under ``policy`` (never changes ``policy``).

    An explicit choice wins. Otherwise an API is pay-per-use, and a CLI is a subscription unless
    the owner's own price book prices it: a CLI priced by hand was meant to count in budgets
    (D-15 1). Anything unknown is pay-per-use (money), which never makes a cost known by itself.
    """
    explicit = ((policy or {}).get("billing") or {}).get(provider)
    if explicit in BILLING_KINDS:
        return explicit
    if isinstance(provider, str) and provider.endswith("_cli"):
        book = (policy or {}).get("price_book") or []
        return "metered" if any(row.get("provider") == provider for row in book) else "subscription"
    return "metered"


def with_auto_prices(policy, rows):
    """``policy`` with the automatic price list behind its own price book.

    A project without cost settings gets a bare USD policy, so its API calls are priced
    without setup. The list is in USD, so a project that counts in another currency gets it
    only with its own ``exchange_rate``; without one it keeps only its own price book.
    """
    if (
        policy is not None
        and (policy.get("billing") or policy.get("daily_cap"))
        and policy["currency"] == price_catalog.CURRENCY
        and not policy["price_book"] and not policy["alert_thresholds"]
        and policy["estimated_budget"] is None and not policy["pause_at_budget"]
    ):  # fmt: skip
        # Only a billing choice or a daily cap was saved: still "no cost settings", as before.
        policy = dict(policy, automatic_only=True)
    if not rows:
        return policy
    if policy is None:
        policy = {
            "currency": price_catalog.CURRENCY,
            "alert_thresholds": [],
            "estimated_budget": None,
            "pause_at_budget": False,
            "price_book": [],
            "automatic_only": True,
        }
    if policy["currency"] != price_catalog.CURRENCY and not policy.get("exchange_rate"):
        return policy
    return dict(policy, auto_prices=rows)


def _rate_text(rate):
    return f"{rate:,.4f}".rstrip("0").rstrip(".")


def _owner_price(policy, provider, model, when):
    day = datetime.fromtimestamp(when, UTC).date().isoformat() if isinstance(when, (int, float)) else None
    candidates = [
        row for row in policy["price_book"]
        if row["provider"] == provider and row["model"] == model and (day is None or row["valid_from"] <= day)
    ]
    return candidates[-1] if candidates else None


def _price(policy, provider, model, when):
    """(price row, True when it comes from the automatic list); the owner's row wins."""
    owned = _owner_price(policy, provider, model, when)
    if owned is not None:
        return owned, False
    return price_catalog.price(policy.get("auto_prices") or (), provider, model, when), True


def call_cost(policy, call):
    """(cost or None, reason) for one recorded call; never treats missing as 0.

    The reason of a known cost is "estimated", or "estimated_auto" when the price came
    from the automatic list instead of the owner's price book. The automatic list is in
    USD; its cost is shown in the project's currency through the project's exchange rate.
    """
    usage = call.get("usage") if isinstance(call.get("usage"), dict) else {}
    provider, model = call.get("provider") or "", call.get("model") or ""
    if not provider or not model:
        return None, "model_unknown"
    price, automatic = _price(policy, provider, model, call.get("created_at"))
    if price is None:
        return None, "price_book_missing" if policy.get("automatic_only") else "price_missing"
    if "input_tokens" not in usage or "output_tokens" not in usage:
        return None, "usage_unknown"
    cached = usage.get("cached_input_tokens")
    if provider in CACHED_INSIDE_INPUT:
        cached = cached or 0
        uncached = max(0, usage["input_tokens"] - cached)
    elif provider in CACHED_SEPARATE:
        uncached = usage["input_tokens"]
        if cached is None:
            cached = 0  # Cached reads were not reported; cost covers reported tokens only.
    else:
        return None, "provider_cache_contract_unknown"
    cached_rate = price["cached_input_per_million"]
    if cached and cached_rate is None:
        return None, "cached_price_missing"
    cost = (
        uncached * price["input_per_million"]
        + (cached or 0) * (cached_rate or 0)
        + usage["output_tokens"] * price["output_per_million"]
    ) / 1_000_000
    if automatic:
        return cost * (policy.get("exchange_rate") or 1), "estimated_auto"
    return cost, "estimated"


def _unconfigured(unknown):
    return {"configured": False, "currency": None, "known_cost": None, "known_calls": 0, "unknown_calls": unknown, "reasons": {}, "by_model": []}


def call_counts(calls):
    """Failed calls and calls by purpose, each call_id once, whether or not a price applies (T-26)."""
    seen, failed, purposes = set(), 0, {}
    for call in calls:
        call_id = call.get("call_id")
        if call_id:
            if call_id in seen:
                continue
            seen.add(call_id)
        failed += call.get("failed") is True
        purpose = call.get("purpose") or "phase"
        purposes[purpose] = purposes.get(purpose, 0) + 1
    return {"failed_calls": failed, "purposes": dict(sorted(purposes.items()))}


def estimate(policy, calls, basis=1):
    """Known subtotal plus unknown call count; duplicate call IDs counted once.

    ``known_cost`` keeps its meaning (every priced call). From cost basis 2 the parts are also
    split by kind (pay-per-use, subscription) and only pay-per-use counts as ``budget_cost``;
    under basis 1 every priced call is ``budget_cost``, as before (kind "previous").
    A failed call is priced like any other from what it reported; ``failed_calls`` counts them.
    """
    calls = list(calls)
    return dict(_estimate(policy, calls, basis), **call_counts(calls))


def _estimate(policy, calls, basis):
    if policy is None:
        return _unconfigured(len(calls))
    seen, known, unknown, reasons, models = set(), 0.0, 0, {}, {}
    known_calls = auto_calls = 0
    kinds = {kind: {"cost": 0.0, "known_calls": 0, "unknown_calls": 0} for kind in KINDS}
    flags = {}
    for call in calls:
        call_id = call.get("call_id")
        if call_id:
            if call_id in seen:
                continue
            seen.add(call_id)
        for part in price_call(policy, call, basis):
            bucket = kinds[part["kind"]]
            for flag in part["flags"]:
                flags[flag] = flags.get(flag, 0) + 1
            if part["cost"] is None:
                unknown += 1
                bucket["unknown_calls"] += 1
                reasons[part["reason"]] = reasons.get(part["reason"], 0) + 1
                continue
            known += part["cost"]
            known_calls += 1
            bucket["known_calls"] += 1
            bucket["cost"] += part["cost"]
            auto_calls += part["reason"] == "estimated_auto"
            key = (part["provider"], part["model"], call.get("source", "canonical"))
            models[key] = models.get(key, 0.0) + part["cost"]
    if policy.get("automatic_only") and not known_calls:
        # No cost settings and nothing the automatic list prices: still "not configured".
        return _unconfigured(unknown)
    budget = policy["estimated_budget"]
    budget_cost = kinds["metered"]["cost"] if basis == 2 else known
    exchange = policy.get("exchange_rate")
    converted = (
        f" USD 단가를 프로젝트 환율(1 USD = {_rate_text(exchange)} {policy['currency']})로 바꿨습니다."
        if exchange
        else ""
    )
    return {
        "configured": True,
        "currency": policy["currency"],
        "cost_basis": basis,
        "known_cost": round(known, 6),
        "known_calls": known_calls,
        "auto_calls": auto_calls,
        "unknown_calls": unknown,
        "reasons": reasons,
        "kinds": {k: dict(v, cost=round(v["cost"], 6)) for k, v in kinds.items() if v["known_calls"] or v["unknown_calls"]},
        "flags": flags,
        "budget": budget,
        "budget_cost": round(budget_cost, 6),
        "budget_ratio": round(budget_cost / budget, 6) if budget else None,
        "by_model": [
            {"provider": p, "model": m, "source": s, "cost": round(c, 6)} for (p, m, s), c in sorted(models.items(), key=lambda x: (str(x[0][0]), str(x[0][1]), str(x[0][2])))
        ],
        "note": (
            f"가격표로 계산한 추정치입니다. {auto_calls}회는 직접 입력한 가격이 없어 자동 가격표"
            f"({price_catalog.SOURCE_NAME} 공개 단가)로 계산했습니다.{converted} 실제 청구액·구독 잔여량이 아닙니다."
            if auto_calls
            else "사용자가 입력한 가격표로 계산한 추정치입니다. 실제 청구액·구독 잔여량이 아닙니다."
        ),
    }


def crossed_thresholds(policy, summary):
    if policy is None or not policy["estimated_budget"] or summary.get("budget_ratio") is None:
        return []
    return [t for t in policy["alert_thresholds"] if summary["budget_ratio"] >= t]


def budget_pause_due(policy, summary, approved_cost=None):
    """True when the next AI call must wait for the user (opt-in pause at budget).

    The first pause comes when the known estimate reaches the budget; a resume approves
    the cost so far, and the next pause comes one more budget later. Calls without a price
    stay unknown and do not count.
    """
    if policy is None or not policy.get("pause_at_budget") or not policy.get("estimated_budget"):
        return False
    known = summary.get("budget_cost", summary.get("known_cost")) or 0
    return known >= (approved_cost or 0) + policy["estimated_budget"]


def _graph(workflow):
    if not isinstance(workflow, dict):
        return {}
    graph = workflow.get("document", workflow)
    return graph if isinstance(graph, dict) else {}


def api_models(runners, workflow=None, *, include_cli=False):
    """(provider, model) pairs a run can call through an API, sorted.

    Every enabled ``*_api`` runner with its fixed model, or every model of its automatic
    routing profiles, plus each role-node model of the workflow: the runner registry applies a
    node's model to whichever runner runs that node, unless the node pins another provider. A
    node that sets only an effort also switches that runner to fixed routing, so the runner's own
    model is called even when it routes automatically. An empty model is kept as "" (it cannot
    be priced).
    """

    def chosen(node, key):
        value = node.get(key)
        return isinstance(value, str) and value.strip() not in {"", "auto"}

    roles = [
        node for node in _graph(workflow).get("nodes") or [] if isinstance(node, dict) and node.get("kind") == "role"
    ]
    nodes = [node for node in roles if chosen(node, "model")]
    pairs = set()
    for runner in runners or []:
        provider = str((runner or {}).get("provider") or "")
        if not runner.get("enabled") or not (provider.endswith("_api") or include_cli and provider.endswith("_cli")):
            continue
        config = runner.get("config") if isinstance(runner.get("config"), dict) else runner
        routing = config.get("routing") if isinstance(config.get("routing"), dict) else {}
        if routing.get("mode") == "auto":
            models = {str((row or {}).get("model") or "") for row in (routing.get("profiles") or {}).values()}
            if any(
                chosen(node, "effort") and not chosen(node, "model") and node.get("provider") in (None, "", provider)
                for node in roles
            ):
                models.add(str(config.get("model") or ""))
        else:
            models = {str(config.get("model") or "")}
        models |= {node["model"].strip() for node in nodes if node.get("provider") in (None, "", provider)}
        pairs |= {(provider, model.strip()) for model in models}
    return sorted(pairs)


def unpriced(policy, pairs, when):
    """The pairs no cost can be estimated for at ``when``, by the same lookup as ``call_cost``.

    The owner's price book first, then the automatic list when the policy carries it (a project
    counting in another currency has it only with an exchange rate). No policy prices nothing.
    """
    return [
        {"provider": provider, "model": model}
        for provider, model in sorted(set(pairs))
        if not model or policy is None or _price(policy, provider, model, when)[0] is None
    ]


def price_warning(rows):
    """The approval note for unpriced API models, or "" when every model has a price."""
    if not rows:
        return ""
    names = ", ".join(f"{row['provider']} · {row['model'] or '모델 미지정'}" for row in rows)
    return (
        f"비용을 추정할 수 없는 종량제 AI 모델: {names}. 직접 입력한 가격표와 자동 가격표에 없습니다. "
        "승인은 할 수 있지만 이 모델의 호출은 사용량 화면의 비용, 예산 알림과 예산 일시정지 계산에서 빠집니다. "
        "프로젝트 설정 → 예상 비용에서 가격을 입력하면 추정됩니다."
    )


# Pricing a detailed record (domain/usage_record.py, schema 2). Used from cost basis 2 on (T-16);
# ``call_cost`` above keeps pricing the legacy counters, unchanged.

# Subscription CLIs priced from the automatic list of their vendor's API (only with ``cli_list``).
CLI_LIST_PROVIDER = {"claude_cli": "anthropic_api", "codex_cli": "openai_api", "gemini_cli": "gemini_api"}
# Providers whose input may hide unreported cache writes (usage_record.WRITES_REPORTED).
WRITES_MAY_HIDE = {"codex_cli", "openai_api"}
_DATED = re.compile(r"(.+)[-@](\d{4})(\d{2})(\d{2})")


def _list_price(policy, provider, model, when, cli_list):
    """The automatic list's row for ``model``; Anthropic dated names also match the undated one."""
    rows = policy.get("auto_prices") or ()
    lookup = provider
    if provider in CLI_LIST_PROVIDER:
        if not cli_list:
            return None
        lookup = CLI_LIST_PROVIDER[provider]
    row = price_catalog.price(rows, lookup, model, when)
    dated = _DATED.fullmatch(model) if row is None and lookup == "anthropic_api" else None
    if dated:
        try:
            date(int(dated.group(2)), int(dated.group(3)), int(dated.group(4)))
        except ValueError:
            return None
        row = price_catalog.price(rows, lookup, dated.group(1), when)
    return row


def _write_cost(part, call, price, flags):
    """Cost of the part's cache writes per million-token rates, or None when it cannot be known."""
    written = part["cache_write"] or 0
    if not written:
        return 0.0
    base, hourly, fallback = price.get("cache_write_per_million"), price.get("cache_write_1h_per_million"), price["input_per_million"]
    five, hour = part.get("cache_write_5m"), part.get("cache_write_1h")
    ttl = call.get("cache_write_ttl")
    if five is None and len(call["parts"]) == 1 and isinstance(ttl, dict) and ttl.get("5m", 0) + ttl.get("1h", 0) == written:
        five, hour = ttl["5m"], ttl["1h"]
    if five is None or hour is None:
        flags.append("cache_write_ttl_assumed")  # D-15 6: unknown lifetime priced as the base write.
        five, hour = written, 0
    if (five and base is None) or (hour and hourly is None):
        flags.append("cache_write_rate_fallback")
    rate5 = base if base is not None else fallback
    rate1 = hourly if hourly is not None else fallback
    return five * rate5 + hour * rate1


def _part_cost(policy, provider, part, call, when, cli_list):
    """(cost or None, reason, flags, price row, source) of one model's counters."""
    flags = []
    model = part.get("model") or ""
    if not provider or not model:
        return None, "model_unknown", flags, None, ""
    owned = _owner_price(policy, provider, model, when)
    price = owned if owned is not None else _list_price(policy, provider, model, when, cli_list)
    if price is None:
        return None, ("price_book_missing" if policy.get("automatic_only") else "price_missing"), flags, None, ""
    source = "owner" if owned is not None else "auto"
    fresh, read, output = part["input"], part["cache_read"], part["output"]
    written = part["cache_write"]
    if provider in CACHED_SEPARATE:
        # Counted beside the input: a cache count the provider did not report adds nothing,
        # as in call_cost; flagged so the screen can say the cache split was not reported.
        five, hour = part.get("cache_write_5m"), part.get("cache_write_1h")
        if written is None and isinstance(five, int) and isinstance(hour, int):
            written = five + hour  # Only the lifetime split was reported: that is the total.
        if written is None or read is None:
            flags.append("cache_counts_missing")
            written, read = written or 0, read or 0
    elif provider in WRITES_MAY_HIDE:
        if fresh is None and part.get("reported_input") is not None and read is not None:
            rate = price.get("cache_write_per_million")
            if rate is not None and rate != price["input_per_million"]:
                return None, "cache_write_unmeasured", flags, price, source
            # Writes priced like input: unreported ones inside the input cost the same either way.
            fresh, written = part["reported_input"] - read, 0
            flags.append("cache_write_unmeasured")
    elif provider in CACHED_INSIDE_INPUT:
        written = written or 0  # These providers report no cache writes.
    else:
        return None, "provider_cache_contract_unknown", flags, price, source
    if fresh is None or read is None or output is None or fresh < 0:
        return None, "usage_unknown", flags, price, source
    if read and price["cached_input_per_million"] is None:
        return None, "cached_price_missing", flags, price, source
    writes = _write_cost(dict(part, cache_write=written), call, price, flags)
    cost = (
        fresh * price["input_per_million"]
        + read * (price["cached_input_per_million"] or 0)
        + output * price["output_per_million"]
        + writes
    ) / 1_000_000
    if source == "auto":
        cost *= policy.get("exchange_rate") or 1
    return cost, "estimated_auto" if source == "auto" else "estimated", flags, price, source


def detail_cost(policy, record, when, *, cli_list=False):
    """Cost of a detailed record: every part priced, or None for the call when any part is not.

    ``known_subtotal`` adds the parts that could be priced, so a partly unknown call is never
    shown as complete. ``cli_list`` prices subscription CLIs from their vendor's list (cost basis 2).
    """
    from agent_dev.domain.usage_record import valid

    record = valid(record)
    parts, total, complete = [], 0.0, bool(record)
    reasons = {}
    for item in record.get("calls", []):
        provider = item.get("provider") or ""
        for part in item.get("parts") or []:
            if policy is None:
                cost, reason, flags, price, source = None, "price_book_missing", [], None, ""
            else:
                cost, reason, flags, price, source = _part_cost(policy, provider, part, item, when, cli_list)
            parts.append({
                "provider": provider, "model": part.get("model") or "",
                "matched_model": price["model"] if price else "", "price_source": source,
                "cost": None if cost is None else round(cost, 9), "reason": reason, "flags": flags,
            })  # fmt: skip
            reasons[reason] = reasons.get(reason, 0) + 1
            if cost is None:
                complete = False
            else:
                total += cost
    return {
        "cost": round(total, 9) if complete and parts else None,
        "known_subtotal": round(total, 9),
        "parts": parts,
        "reasons": reasons,
    }


# Cost basis (T-16): which rules price a task's or Studio job's calls. Basis 1 = before T-16
# (legacy counters, CLIs only with an owner price, every priced call in the budget); basis 2 =
# detailed records, subscription vs pay-per-use, only pay-per-use in the budget.
KINDS = ("metered", "subscription", "previous")


def cost_basis(resolved):
    """The basis a snapshot (or a Studio usage event) was priced with; missing = 1."""
    value = (resolved or {}).get("cost_basis", 1)
    if type(value) is not int or value not in (1, 2):
        raise DomainError(ErrorCode.INVALID_INPUT, "비용 계산 기준을 확인할 수 없습니다.")
    return value


def price_call(policy, call, basis):
    """The priced parts of one recorded call: [{"kind","provider","model","cost","reason","flags"}].

    Basis 1 prices the legacy counters exactly as before (kind "previous"). Basis 2 prices the
    detailed record part by part, each with the kind of the tool that answered it (a repair may
    have switched tools); a call without a detailed record falls back to its legacy counters.
    """
    from agent_dev.domain.usage_record import valid

    provider, model = call.get("provider") or "", call.get("model") or ""
    if basis != 2:
        cost, reason = call_cost(policy, call) if policy is not None else (None, "price_book_missing")
        return [{"kind": "previous", "provider": provider, "model": model, "cost": cost, "reason": reason, "flags": []}]
    detail = valid(call.get("usage_detail"))
    if detail:
        priced = detail_cost(policy, detail, call.get("created_at"), cli_list=True)
        return [
            {"kind": billing_kind(policy, part["provider"]), "provider": part["provider"], "model": part["model"],
             "cost": part["cost"], "reason": part["reason"], "flags": part["flags"]}
            for part in priced["parts"]
        ]  # fmt: skip
    cost, reason = call_cost(policy, call) if policy is not None else (None, "price_book_missing")
    return [{"kind": billing_kind(policy, provider), "provider": provider, "model": model, "cost": cost,
             "reason": reason, "flags": ["legacy_record"]}]  # fmt: skip


def unpriced_metered(policy, pairs, when):
    """Cost basis 2: the pay-per-use (provider, model) pairs no price can be found for.

    Same lookup as ``detail_cost`` (owner price book, then the list incl. CLI vendors and the
    Anthropic dated alias). Subscription tools are left out: they never count in budgets.
    """
    rows = []
    for provider, model in sorted(set(pairs)):
        if billing_kind(policy, provider) != "metered":
            continue
        priced = bool(model) and policy is not None and (
            _owner_price(policy, provider, model, when) is not None or _list_price(policy, provider, model, when, True) is not None
        )
        if not priced:
            rows.append({"provider": provider, "model": model})
    return rows
