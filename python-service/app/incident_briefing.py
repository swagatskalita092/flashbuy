"""Grounded plain-English on-call briefing built from FlashBuy's own
Prometheus metrics (the same text GET /metrics already serves).

Same grounding discipline as app/ticket_explainer.py, applied to a harder
case: here the model is handed several real numbers at once (queue depth,
outstanding tokens, rejection counts by reason) and has to narrate a
briefing without inventing a root cause, a trend, or a number that was not
actually in the scrape. app/llm_grounding.generate_grounded() is the same
independent check in both features -- it does not know or care which
feature called it.
"""

from __future__ import annotations

import re

from app.llm_grounding import Generator, GroundedResult, generate_grounded

_SYSTEM_PROMPT = (
    "You write a short on-call briefing (2-4 sentences) for a flash-sale "
    "checkout system, from the real metrics snapshot given below. Use ONLY "
    "the numbers given. Never invent a count, a percentage, a trend over "
    "time, or a root cause the numbers don't directly support -- a single "
    "snapshot cannot show a trend, so do not claim one is rising or falling. "
    "If a number is zero or looks healthy, say so plainly instead of "
    "inventing a concern."
)

_GAUGE_RE = re.compile(r"^(\w+)(?:\{([^}]*)\})?\s+(-?\d+(?:\.\d+)?)\s*$", re.M)


def parse_metrics_text(text: str) -> dict:
    """Pull the handful of real current values an incident briefing needs out
    of the exact text GET /metrics serves (prometheus_client's exposition
    format) -- deterministic regex extraction, not an LLM reading the dump."""
    queue_depth_total = 0.0
    stock_remaining_total = 0.0
    admission_tokens_outstanding = 0.0
    sse_connections_open = 0.0
    checkouts_succeeded_total = 0.0
    rejected_by_reason: dict[str, float] = {}

    for name, labels, value in _GAUGE_RE.findall(text):
        value = float(value)
        if name == "flashbuy_waiting_room_queue_depth":
            queue_depth_total += value
        elif name == "flashbuy_stock_remaining":
            stock_remaining_total += value
        elif name == "flashbuy_admission_tokens_outstanding":
            admission_tokens_outstanding = value
        elif name == "flashbuy_sse_connections_open":
            sse_connections_open = value
        elif name == "flashbuy_checkouts_succeeded_total":
            checkouts_succeeded_total = value
        elif name == "flashbuy_checkouts_rejected_total":
            reason_match = re.search(r'reason="([^"]*)"', labels)
            reason = reason_match.group(1) if reason_match else "unknown"
            rejected_by_reason[reason] = rejected_by_reason.get(reason, 0.0) + value

    return {
        "queue_depth_total": queue_depth_total,
        "stock_remaining_total": stock_remaining_total,
        "admission_tokens_outstanding": admission_tokens_outstanding,
        "sse_connections_open": sse_connections_open,
        "checkouts_succeeded_total": checkouts_succeeded_total,
        "rejected_by_reason": rejected_by_reason,
        "checkouts_rejected_total": sum(rejected_by_reason.values()),
    }


def _numeric_facts(facts: dict) -> list[float]:
    numbers = [
        facts["queue_depth_total"],
        facts["stock_remaining_total"],
        facts["admission_tokens_outstanding"],
        facts["sse_connections_open"],
        facts["checkouts_succeeded_total"],
        facts["checkouts_rejected_total"],
    ]
    numbers.extend(facts["rejected_by_reason"].values())
    return numbers


def _fallback_text(facts: dict) -> str:
    """Deterministic, always-correct-by-construction briefing, used whenever
    the model can't be verified grounded or isn't configured at all."""
    reasons = ", ".join(f"{k}={v:g}" for k, v in sorted(facts["rejected_by_reason"].items())) or "none"
    return (
        f"Queue depth {facts['queue_depth_total']:g}, "
        f"stock remaining {facts['stock_remaining_total']:g}, "
        f"outstanding admission tokens {facts['admission_tokens_outstanding']:g}, "
        f"open SSE connections {facts['sse_connections_open']:g}. "
        f"Succeeded checkouts {facts['checkouts_succeeded_total']:g}, "
        f"rejected {facts['checkouts_rejected_total']:g} ({reasons})."
    )


def build_incident_briefing(metrics_text: str, generate: Generator | None = None) -> GroundedResult:
    facts = parse_metrics_text(metrics_text)
    reasons_line = ", ".join(f"{k}: {v:g}" for k, v in sorted(facts["rejected_by_reason"].items())) or "none"
    user_prompt = (
        "Current metrics snapshot:\n"
        f"- waiting-room queue depth (all products): {facts['queue_depth_total']:g}\n"
        f"- stock remaining (all products): {facts['stock_remaining_total']:g}\n"
        f"- outstanding admission tokens: {facts['admission_tokens_outstanding']:g}\n"
        f"- open SSE connections: {facts['sse_connections_open']:g}\n"
        f"- succeeded checkouts (total): {facts['checkouts_succeeded_total']:g}\n"
        f"- rejected joins (total): {facts['checkouts_rejected_total']:g}\n"
        f"- rejected joins by reason: {reasons_line}\n\n"
        "Write the on-call briefing."
    )
    return generate_grounded(
        _SYSTEM_PROMPT,
        user_prompt,
        numeric_facts=_numeric_facts(facts),
        fallback_text=_fallback_text(facts),
        generate=generate,
    )
