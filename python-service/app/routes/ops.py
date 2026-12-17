"""Internal operator-facing endpoints. Not part of the buyer-facing API."""

from fastapi import APIRouter
from prometheus_client import generate_latest

from app.incident_briefing import build_incident_briefing

router = APIRouter(prefix="/ops", tags=["ops"])


@router.get("/incident-briefing")
async def incident_briefing() -> dict:
    """A plain-English on-call briefing built from the same numbers GET
    /metrics already serves (app/incident_briefing.py). An LLM call if
    ANTHROPIC_API_KEY is configured; a deterministic templated summary
    otherwise or if the model's narrative can't be verified grounded against
    the real snapshot -- never a fabricated root cause or trend.

    Not authenticated. In a real deployment this would sit behind the same
    internal-only access control as /metrics itself (this repo does not add
    auth to /metrics either) -- documented here rather than silently assumed.
    """
    metrics_text = generate_latest().decode("utf-8")
    result = build_incident_briefing(metrics_text)
    return {
        "briefing": result.text,
        "ai_generated": result.grounded,
        "llm_available": result.llm_available,
    }
