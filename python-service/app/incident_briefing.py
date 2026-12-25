"""A short on-call briefing from the numbers GET /metrics serves.

The program writes every sentence (`build_statements`). A language model, if
one is configured, only chooses which come first. See app/llm_grounding.py.

The numbers belong to the one replica that answers, not to all three, and the
sentences say so.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

from app.llm_grounding import Generator, choose_statements

_GAUGE_RE = re.compile(r"^(\w+)(?:\{([^}]*)\})?\s+(-?\d+(?:\.\d+)?(?:e[+-]?\d+)?)\s*$", re.M)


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


def build_statements(facts: dict) -> dict[str, str]:
    """One true sentence per value. No causes and no trends: one snapshot
    cannot show either."""
    statements = {
        "queue": f"Queue length this server last saw: {facts['queue_depth_total']:.0f}.",
        "stock": f"Stock this server last saw: {facts['stock_remaining_total']:.0f} units.",
        "tokens": f"Unused checkout tokens this server last counted: {facts['admission_tokens_outstanding']:.0f}.",
        "connections": f"Open live connections on this server: {facts['sse_connections_open']:.0f}.",
        "reserved": f"Units reserved through this server since it started: {facts['checkouts_succeeded_total']:.0f}.",
    }
    for reason, count in sorted(facts["rejected_by_reason"].items()):
        statements[f"refused_{reason}"] = (
            f"Requests this server refused since it started, reason {reason}: {count:.0f}."
        )
    return statements


@dataclass(frozen=True)
class Briefing:
    text: str
    chosen_by_ai: bool
    llm_available: bool
    facts: dict


def build_incident_briefing(metrics_text: str, generate: Generator | None = None) -> Briefing:
    facts = parse_metrics_text(metrics_text)
    statements = build_statements(facts)
    selection = choose_statements(statements, generate=generate)
    return Briefing(
        text=" ".join(statements[key] for key in selection.keys),
        chosen_by_ai=selection.chosen_by_ai,
        llm_available=selection.llm_available,
        facts=facts,
    )
