"""The daily cap on pay-per-use AI cost (T-72, D-30): today's spend against the project's cap.

A cap counts pay-per-use calls only (and the calls of tasks priced before billing kinds existed,
"previous", as their budgets did). Subscription calls never count, priced or not. Costs in
another currency go through USD: the rate of the policy that priced them, then the cap's rate
(1 USD in that currency); a cost with no rate is counted as "unconverted", never as zero.
"""

from __future__ import annotations

COUNTED = ("metered", "previous")
USD = "USD"


def convert(cost, currency, target, rate):
    """``cost`` in ``target`` currency, or None when it cannot be converted."""
    if currency == target:
        return cost
    if not rate or rate <= 0:
        return None
    if currency == USD:
        return cost * rate
    if target == USD:
        return cost / rate
    return None


def to_cap(cost, currency, cap, rates):
    """``cost`` in the cap's currency, or None. Through USD when the currencies differ: a cost
    recorded in another currency uses the rate of the policy that priced it (``rates``)."""
    target, cap_rate = cap["currency"], cap.get("exchange_rate")
    if currency == target:
        return cost
    usd = cost if currency == USD else convert(cost, currency, USD, (rates or {}).get(currency))
    return None if usd is None else convert(usd, USD, target, cap_rate)


def rates_of(policies):
    """{currency: rate} from the day's price policies (1 USD in that currency). When two
    policies disagree, the smaller rate wins: it counts more, the safe side for a cap."""
    rates = {}
    for policy in policies:
        if not isinstance(policy, dict):
            continue
        currency, rate = policy.get("currency"), policy.get("exchange_rate")
        if currency and currency != USD and isinstance(rate, (int, float)) and rate > 0:
            rates[currency] = min(rate, rates.get(currency, rate))
    return rates


def total(kinds, unknown, cap, rates=None):
    """{"spent", "unconverted_calls", "unknown_calls", "reached"} for one day.

    kinds: {kind: {currency: cost}} of the day's priced parts; unknown: {kind: count} of parts
    whose cost is not known; cap: {"cap", "currency", "exchange_rate"}; rates: {currency: rate}
    of the policies that priced the day's calls.
    """
    spent, unconverted = 0.0, 0
    for kind in COUNTED:
        for currency, cost in (kinds.get(kind) or {}).items():
            value = to_cap(cost, currency, cap, rates)
            if value is None:
                unconverted += 1
            else:
                spent += value
    return {
        "spent": round(spent, 6),
        "unknown_calls": sum(int(unknown.get(kind) or 0) for kind in COUNTED),
        "unconverted_calls": unconverted,
        "reached": spent >= cap["cap"],
    }
