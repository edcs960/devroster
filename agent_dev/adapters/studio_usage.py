"""Usage records of Studio, deliverable and drift AI calls (moved from studio_generation, T-72).

Studio jobs are not workflow tasks: ``record_usage`` writes one job.usage event per AI call into
the Studio DB, priced with the price book captured when the job was queued. The secret stores are
reached through their modules, so a test or a caller replacing them is seen here too.
"""

import inspect
import time

from agent_dev.adapters import gemini_login
from agent_dev.adapters import secrets as secret_store
from agent_dev.domain.content import redact
from agent_dev.domain.execution_limits import safe_usage
from agent_dev.domain.studio import serialize
from agent_dev.domain.usage_policy import billing_kind, price_call
from agent_dev.domain.usage_record import valid as valid_detail


def report_usage(sink, provider, model, usage, detail, failed=False):
    """Call a usage sink once per AI call, with the keywords it accepts (older sinks take three)."""
    if not sink:
        return
    for keywords in ({"detail": detail, "failed": failed}, {"detail": detail}, {}):
        try:
            inspect.signature(sink).bind(provider, model, usage, **keywords)
        except (TypeError, ValueError):
            continue
        sink(provider, model, usage, **keywords)
        return
    sink(provider, model, usage)


AUTH_KEYS = frozenset({"OPENAI_API_KEY", "CODEX_API_KEY", "ANTHROPIC_API_KEY", "GEMINI_API_KEY", "GOOGLE_API_KEY"})


def credential_values(config):
    """The credential values a queued job resolved: masked in its records for as long as it runs,
    even if the shared settings stop naming them as credentials meanwhile (T-27)."""
    env = (config or {}).get("process_env") or {}
    keys = AUTH_KEYS | {(config or {}).get("credential_ref") or ""}
    values = {env[key] for key in keys if key and isinstance(env.get(key), str) and env[key]}
    # What Gemini CLI may read from the app's own Gemini home .env (masking more is harmless).
    return values | gemini_login.app_home_secrets()


def masking_values(config_root):
    """Registered secret values for masking a usage record; None when they cannot be read."""
    if not config_root:
        return ()
    try:
        return secret_store.registered_secrets(config_root)
    except Exception:  # noqa: BLE001 -- A usage record is never lost because masking data is missing.
        return None


def record_usage(store, job_id, project_id, step, reports, seconds, policy=None, secrets=(), config=None):
    """One job.usage event per AI call, kept even when the job later fails.

    Studio jobs are not workflow tasks, so this is the only record of what planning
    cost; the usage dashboard links it to the tasks a handoff of this project made.
    The cost is computed now with the price book captured when the job was queued,
    like a task's approved snapshot, so later price edits never reprice it.
    """
    if not reports:
        return
    # The credential values the job resolved when it was queued are masked whether or not the
    # current list could be read (T-27): the job keeps sending them after the settings change.
    pinned = credential_values(config)
    if secrets is not None:
        secrets = tuple({*secrets, *pinned})
    now = time.time()
    with store.transaction() as db:
        for used_provider, used_model, usage, *rest in reports:
            clean = safe_usage(usage)
            # Provider metadata (model names, session ids) is stored masked like other Studio text;
            # without the list of registered values (secrets is None) only the legacy counters are kept.
            detail = redact(valid_detail(rest[0]), secrets) if rest and secrets is not None else {}
            failed = bool(rest[1]) if len(rest) > 1 else False
            # Cost basis 2 (T-16): the detailed record priced part by part, CLIs at their vendor's
            # API prices; the billing kind is frozen with it, so later settings never reclassify it.
            parts = (
                price_call(
                    policy,
                    {"provider": used_provider, "model": used_model or "", "usage": clean, "created_at": now,
                     "usage_detail": detail},
                    2,
                )
                if policy
                else []
            )  # fmt: skip
            known = [p["cost"] for p in parts if p["cost"] is not None]
            cost = sum(known) if parts and len(known) == len(parts) else None
            reason = (
                "price_book_missing" if not parts
                else next((p["reason"] for p in parts if p["cost"] is None), parts[0]["reason"])
            )  # fmt: skip
            db.execute(
                "INSERT INTO events(project_id,kind,payload,created) VALUES(?,?,?,?)",
                (
                    project_id,
                    "job.usage",
                    serialize(
                        # Every string (model names included) masked before it is stored; numbers
                        # and the structure stay. Without the registered list, patterns still apply.
                        redact({
                            "id": job_id,
                            "step": step,
                            "provider": used_provider,
                            "model": str(used_model or "")[:200],
                            "usage": clean,
                            "runner_seconds": round(seconds / len(reports), 3),
                            "cost": None if cost is None else round(cost, 6),
                            "currency": policy["currency"] if policy else None,
                            # The rate it was priced with, so a cap in another currency converts it (T-72).
                            **({"exchange_rate": policy["exchange_rate"]} if policy and policy.get("exchange_rate") else {}),
                            "cost_reason": reason,
                            "failed": failed,
                            "cost_basis": 2,
                            "billing": billing_kind(policy, used_provider),
                            # Each priced part, so a partly unknown call keeps its known share.
                            "parts": [
                                {k: p[k] for k in ("kind", "provider", "model", "reason", "flags")}
                                | {"cost": None if p["cost"] is None else round(p["cost"], 9)}
                                for p in parts  # bounded by the record (calls x parts)
                            ],
                            **({"usage_detail": detail} if detail else {}),
                        }, secrets if secrets is not None else tuple(pinned))
                    ),
                    now,
                ),
            )
