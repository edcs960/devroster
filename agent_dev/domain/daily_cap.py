"""The daily cap on pay-per-use AI cost (T-72, D-30): today's spend against the project's cap.

A cap counts pay-per-use calls only (and the calls of tasks priced before billing kinds existed,
"previous", as their budgets did). Subscription calls never count, priced or not. Costs in
another currency go through USD: the rate of the policy that priced them, then the cap's rate
(1 USD in that currency); a cost with no rate is counted as "unconverted", never as zero.
"""

from __future__ import annotations

from decimal import ROUND_HALF_UP, Decimal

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


def money(value, currency) -> str:
    """The way /usage shows an amount (usage.js): KRW whole won, else dollars with two places
    (up to four under one); halves round away from zero like the browser's formatting."""
    amount = Decimal(str(value))
    if currency == "KRW":
        return f"₩{int(amount.quantize(Decimal(1), ROUND_HALF_UP)):,}"
    places = 4 if abs(amount) < 1 else 2
    text = f"{amount.quantize(Decimal(1).scaleb(-places), ROUND_HALF_UP):,.{places}f}"
    whole, _, cents = text.partition(".")
    return f"${whole}.{cents.rstrip('0').ljust(2, '0')}"


def guard_line(view) -> dict:
    """The approval screen's line about the daily cap (T-116): {"text", "warn"}. The cap is read
    from the current settings when each call starts, not fixed by the approval (ADR 0011)."""
    state = (view or {}).get("state")
    if state == "none":
        return {"text": "하루 상한 없음 — 프로젝트 설정 → 예상 비용에서 정하면 이미 승인한 작업에도 바로 적용됩니다.",
                "warn": False}  # fmt: skip
    if state != "set":
        return {"text": "하루 상한 설정이나 오늘 사용량을 확인하지 못했습니다. 승인에는 영향이 없지만 이대로면 "
                        "실행이 AI 호출 전에 멈춥니다.", "warn": True}  # fmt: skip
    currency = view.get("currency") or USD
    cap, spent = money(view["cap"], currency), money(view["spent"], currency)
    counts = (("비용 모름", view.get("unknown_calls"), "회"), ("환산 못 한 통화", view.get("unconverted_calls"), "회"),
              ("읽지 못한 작업", view.get("unreadable_tasks"), "개"))  # fmt: skip
    left = [f"{label} {count}{unit}" for label, count, unit in counts if count]
    outside = (" · " + ", ".join(left) + " 제외") if left else ""
    if view.get("project_id"):  # several projects: the smallest cap applies, name whose it is
        outside += f" · 기준 프로젝트 {view['project_id']}"
    if view.get("reached"):
        return {"text": f"오늘 종량제 {spent}로 하루 상한 {cap}에 이미 닿았습니다{outside and '(' + outside[3:] + ')'}. "
                        "승인은 되지만 실행은 첫 AI 호출 전에 멈춥니다. 프로젝트 설정 → 예상 비용에서 올리거나 "
                        "내일 이어서 실행하세요.", "warn": True}  # fmt: skip
    return {"text": f"하루 상한 {cap}, 오늘 종량제 {spent} 사용(이 컴퓨터 시간 자정부터, 구독형 제외{outside}). "
                    "상한은 승인 기록에 고정되지 않고 현재 설정을 따릅니다. 승인 뒤 바꾸면 이 작업에도 바로 "
                    "적용됩니다.", "warn": False}  # fmt: skip
