"""Grounded natural-language explanation of one waiting-room ticket's status.

GET /waiting-room/explain/{ticket_id} takes the exact same dict
get_ticket_status() already returns (position, admitted, admission_token
presence, admission_expired) and asks an LLM to explain it in plain English
for a buyer or an on-call engineer. The one new risk this introduces: the
model inventing a position, an ETA, or a reason that was never actually in
the ticket's real state. app/llm_grounding.py's generate_grounded() is what
catches that, not the model's own tone.
"""

from __future__ import annotations

from app.llm_grounding import Generator, GroundedResult, generate_grounded

_SYSTEM_PROMPT = (
    "You explain one buyer's place in a flash-sale waiting room, in one or "
    "two short sentences, in plain English. You are given a fixed set of "
    "facts below. Use ONLY those facts. Never invent a position, a wait "
    "time, a reason, or any number that is not explicitly given. If the "
    "facts don't support a detail the buyer might want (like an ETA), say "
    "it is not available -- do not estimate one."
)


def build_ticket_facts(status: dict) -> dict:
    """The exact, already-trusted fields from get_ticket_status(). No new
    data is invented here -- this is a pure reshaping of what the waiting
    room already knows to be true."""
    return {
        "ticket_id": status["ticket_id"],
        "product_id": status["product_id"],
        "position": status.get("position"),
        "admitted": bool(status.get("admitted")),
        "has_admission_token": bool(status.get("admission_token")),
        "admission_expired": bool(status.get("admission_expired", False)),
    }


def _numeric_facts(facts: dict) -> list[float]:
    """Every number the model is allowed to mention: just the position, if
    there is one. Booleans and IDs are not numbers the verifier checks for
    (a UUID can contain digit substrings; see docs/ai_features.md)."""
    numbers = []
    if facts.get("position") is not None:
        numbers.append(float(facts["position"]))
    return numbers


def _fallback_text(facts: dict) -> str:
    """Deterministic, templated, always-correct-by-construction explanation.
    Shipped when the model can't be verified grounded, or isn't configured
    at all -- the buyer still gets a real answer, just not a generated one."""
    if facts["admitted"] and facts["has_admission_token"]:
        if facts["admission_expired"]:
            return "This ticket was admitted, but its checkout window has expired. Rejoin the waiting room to get a new position."
        return "This ticket has been admitted. It has a valid checkout token -- proceed to checkout."
    if facts["position"] is not None:
        return f"This ticket is still waiting, at position {facts['position']} in the queue."
    return "This ticket's status could not be determined from the current queue state."


def explain_ticket_status(status: dict, generate: Generator | None = None) -> GroundedResult:
    facts = build_ticket_facts(status)
    user_prompt = (
        "Facts:\n"
        f"- position in queue: {facts['position']!r}\n"
        f"- admitted: {facts['admitted']}\n"
        f"- has a valid checkout token: {facts['has_admission_token']}\n"
        f"- checkout token expired: {facts['admission_expired']}\n\n"
        "Explain this buyer's status in one or two sentences."
    )
    return generate_grounded(
        _SYSTEM_PROMPT,
        user_prompt,
        numeric_facts=_numeric_facts(facts),
        fallback_text=_fallback_text(facts),
        generate=generate,
    )
