"""Internal operator-facing endpoints. Not part of the buyer-facing API."""

import asyncio

from fastapi import APIRouter
from prometheus_client import generate_latest

from app.incident_briefing import build_incident_briefing

router = APIRouter(prefix="/ops", tags=["ops"])


@router.get("/incident-briefing")
async def incident_briefing() -> dict:
    """A short on-call briefing from the numbers GET /metrics serves.

    Every sentence is written by the program. If ANTHROPIC_API_KEY is set, a
    model chooses which three to show, so `facts` always holds all values.

    Not authenticated, like /metrics itself. A real deployment would keep both
    behind internal-only access.
    """
    metrics_text = generate_latest().decode("utf-8")
    # In a thread: a slow model must not stop this server from selling.
    result = await asyncio.to_thread(build_incident_briefing, metrics_text)
    return {
        "briefing": result.text,
        "chosen_by_ai": result.chosen_by_ai,
        "llm_available": result.llm_available,
        "facts": result.facts,
    }
