"""Shared grounded-generation pipeline: the same discipline codified in
Fullproof Project Toolkit's adversarial-ai-testing skill, applied here for real.

Two FlashBuy features (app/ticket_explainer.py, app/incident_briefing.py)
turn real system state into a plain-English narrative with an LLM. Both have
the exact failure class ordinary testing doesn't cover: a confident,
well-formatted answer that invents a number, a cause, or an ETA nobody gave
it. This module is the part that makes that failure visible and catches it,
rather than trusting the model's own tone.

The independent check here is deliberately dumb: every standalone number in
the generated text must equal one of the real numbers the caller actually
supplied as facts. It cannot catch an invented *cause* stated in prose with
no number attached (documented as a known limitation -- see
docs/ai_features.md), but it catches the most common and most dangerous
failure mode outright: a fabricated count, position, percentage, or
timestamp presented with the same confidence as a real one.
"""

from __future__ import annotations

import os
import re
from dataclasses import dataclass
from typing import Callable

Generator = Callable[[str, str], str]

_NUMBER_RE = re.compile(r"-?\d+\.?\d*")


class LLMNotConfigured(Exception):
    """Raised when no API key is configured. Callers must catch this and fall
    back to a deterministic, templated answer -- never crash the request."""


def _real_generate(system_prompt: str, user_prompt: str) -> str:
    """The real call, isolated behind a lazy import so this module (and
    anything that imports it) never requires the anthropic package or an API
    key unless this exact function actually runs."""
    api_key = os.getenv("ANTHROPIC_API_KEY")
    if not api_key:
        raise LLMNotConfigured("ANTHROPIC_API_KEY is not set")
    import anthropic  # lazy: only needed on the real call path

    model = os.getenv("ANTHROPIC_MODEL", "claude-haiku-4-5")
    client = anthropic.Anthropic(api_key=api_key)
    response = client.messages.create(
        model=model,
        max_tokens=300,
        system=system_prompt,
        messages=[{"role": "user", "content": user_prompt}],
    )
    return "".join(
        block.text for block in response.content if getattr(block, "type", None) == "text"
    )


def extract_numbers(text: str) -> list[float]:
    """Every standalone number mentioned in generated prose, as floats.

    Deliberately simple regex, not an NLP parser: the point is to catch a
    fabricated count/position/percentage, not to parse arbitrary numeric
    expressions. A number inside a word (an ID like "sku42") is a known
    non-goal -- see docs/ai_features.md.
    """
    return [float(m) for m in _NUMBER_RE.findall(text)]


def numbers_are_grounded(
    numbers: list[float], allowed_values: list[float], tol: float = 1e-6
) -> list[str]:
    """Return one violation string per number in `numbers` that does not
    match any value in `allowed_values` (within `tol`). Empty list = grounded."""
    violations = []
    for n in numbers:
        if not any(abs(n - allowed) <= tol for allowed in allowed_values):
            violations.append(f"mentions {n!r}, which is not one of the real supplied facts")
    return violations


@dataclass
class GroundedResult:
    text: str
    grounded: bool
    violations: list[str]
    used_fallback: bool
    llm_available: bool


def generate_grounded(
    system_prompt: str,
    user_prompt: str,
    *,
    numeric_facts: list[float],
    fallback_text: str,
    generate: Generator | None = None,
) -> GroundedResult:
    """Call the model, verify every number it produced against the real
    facts, and fall back to a deterministic templated answer if it invented
    one -- the generated text is never returned ungrounded.

    `generate` is the injection point: tests pass a fake (a "broken
    baseline" that fabricates, or a grounded one that doesn't) instead of
    calling a real API. Production code omits it and gets `_real_generate`.
    """
    call = generate or _real_generate
    try:
        raw = call(system_prompt, user_prompt)
    except LLMNotConfigured:
        return GroundedResult(
            text=fallback_text, grounded=False, violations=[], used_fallback=True, llm_available=False
        )

    violations = numbers_are_grounded(extract_numbers(raw), numeric_facts)
    if violations:
        return GroundedResult(
            text=fallback_text, grounded=False, violations=violations, used_fallback=True, llm_available=True
        )
    return GroundedResult(text=raw, grounded=True, violations=[], used_fallback=False, llm_available=True)
