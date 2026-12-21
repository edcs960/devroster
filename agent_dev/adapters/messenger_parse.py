"""Slack command parsing: which DevRoster command a channel message asks for (moved out of
messenger.py so the listener has room for the ready run summary, T-172 PR⑤)."""

import re

IDENTIFIER = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.:-]{0,99}")
MENTION = re.compile(r"^(<@[A-Z0-9]+>\s*)+")

WORDS = {
    "도움말": "help", "help": "help", "?": "help",
    "요청": "request", "request": "request",
    "상태": "status", "status": "status",
    "실행": "run", "run": "run", "재개": "resume", "resume": "resume",
    "검증": "verify", "verify": "verify",
    "승인": "approve", "approve": "approve",
}
TARGETS = {"설계": "design", "design": "design", "계획": "plan", "plan": "plan", "단계": "step", "step": "step"}


def parse(text, prefix=""):
    """``{"kind": ..., ...}`` for one message, or None when it is not addressed to DevRoster."""
    text = MENTION.sub("", (text or "").strip())
    if prefix:
        if not text.lower().startswith(prefix.lower()):
            return None
        text = text[len(prefix):].strip()
    if not text:
        return None
    first, _, rest = text.partition("\n")
    words = first.split()
    kind = WORDS.get(words[0].lower())
    if kind is None:
        return {"kind": "unknown"}
    args = words[1:]
    ids_ok = all(IDENTIFIER.fullmatch(a) for a in args)
    if kind == "help":
        return {"kind": "help"}
    if kind == "request":
        title = first.split(None, 1)[1].strip() if len(words) > 1 else ""
        if not title:
            return {"kind": "invalid", "reason": "요청 제목이 필요합니다. 예: 요청 회원 탈퇴 기능"}
        return {"kind": "request", "title": title[:120], "brief": (rest.strip() or title)[:20000]}
    if kind == "status":
        if len(args) > 1 or not ids_ok:
            return {"kind": "invalid", "reason": "예: 상태 또는 상태 TASK-001"}
        return {"kind": "status", "task_id": args[0] if args else ""}
    if kind in {"run", "resume", "verify"}:
        if len(args) != 1 or not ids_ok:
            return {"kind": "invalid", "reason": f"예: {words[0]} TASK-001"}
        return {"kind": "run", "action": kind, "task_id": args[0]}
    target = TARGETS.get(args[0].lower()) if args else None
    if not ids_ok and target is None:
        return {"kind": "invalid", "reason": "승인 대상 ID를 확인해주세요."}
    if target == "design" and len(args) == 3 and args[2].isdigit() and IDENTIFIER.fullmatch(args[1]):
        return {"kind": "approve", "target": "design", "id": args[1], "version": int(args[2])}
    if target == "plan" and len(args) == 2 and IDENTIFIER.fullmatch(args[1]):
        return {"kind": "approve", "target": "plan", "id": args[1]}
    if target == "step" and len(args) == 3 and all(IDENTIFIER.fullmatch(a) for a in args[1:]):
        return {"kind": "approve", "target": "step", "task_id": args[1], "node_id": args[2]}
    return {
        "kind": "invalid",
        "reason": "예: 승인 설계 DESIGN-1 1 / 승인 계획 PLAN-1 / 승인 단계 TASK-001 approve-analysis",
    }
