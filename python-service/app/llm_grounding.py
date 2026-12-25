"""Let a language model choose sentences, never write them.

The first version let the model write free text and checked only its digits.
"You will be admitted in 41 minutes" passed, because 41 was the buyer's
position, and so did "only two people ahead of you", because "two" is not a
digit. No check of free text catches every false sentence.

So the program now writes every sentence from the real values, and the model
only answers with the keys of the ones it finds most important. Whatever it
answers, a reader can only see sentences the program wrote. The model can
still choose badly, which is why the caller also returns all values.
"""

from __future__ import annotations

import json
import logging
import os
import re
from collections.abc import Callable, Mapping
from dataclasses import dataclass

Generator = Callable[[str, str], str]
log = logging.getLogger(__name__)

SYSTEM_PROMPT = (
    "You help an on-call engineer. You get a JSON object of facts about a "
    "flash-sale system. Choose the facts that need attention first. Answer only "
    "with a JSON list of their keys, most important first, at most {limit}. "
    "Write nothing else."
)
_FENCE = re.compile(r"^```(?:json)?\s*(.*?)\s*```$", re.S)


class LLMNotConfigured(Exception):
    """No API key is set. This is a normal way to run the project."""


def _real_generate(system_prompt: str, user_prompt: str) -> str:
    api_key = os.getenv("ANTHROPIC_API_KEY")
    if not api_key:
        raise LLMNotConfigured("ANTHROPIC_API_KEY is not set")
    import anthropic  # only needed when a key is set

    client = anthropic.Anthropic(api_key=api_key, timeout=10, max_retries=0)
    response = client.messages.create(
        model=os.getenv("ANTHROPIC_MODEL", "claude-haiku-4-5"),
        max_tokens=300,
        system=system_prompt,
        messages=[{"role": "user", "content": user_prompt}],
    )
    return "".join(
        block.text for block in response.content if getattr(block, "type", None) == "text"
    )


@dataclass(frozen=True)
class Selection:
    keys: list[str]
    chosen_by_ai: bool
    llm_available: bool


def parse_choice(answer: str, allowed: Mapping[str, str], limit: int) -> list[str] | None:
    """The chosen keys, or None if the answer is anything but a clean list."""
    try:
        keys = json.loads(_FENCE.sub(r"\1", answer.strip()))
    except (ValueError, AttributeError, RecursionError):
        return None
    if not isinstance(keys, list) or not 1 <= len(keys) <= limit:
        return None
    if not all(isinstance(key, str) and key in allowed for key in keys):
        return None
    return keys if len(set(keys)) == len(keys) else None


def choose_statements(
    statements: Mapping[str, str], *, limit: int = 3, generate: Generator | None = None
) -> Selection:
    """Ask the model for an order. Any problem means: show everything."""
    everything = list(statements)
    try:
        answer = (generate or _real_generate)(
            SYSTEM_PROMPT.format(limit=limit), json.dumps(statements)
        )
    except LLMNotConfigured:
        return Selection(everything, chosen_by_ai=False, llm_available=False)
    except Exception as exc:  # timeout, rate limit, outage: the briefing must still work
        log.warning("language model failed: %s", type(exc).__name__)
        return Selection(everything, chosen_by_ai=False, llm_available=False)

    keys = parse_choice(answer, statements, limit)
    if keys is None:
        log.warning("language model answer was not a list of known keys")
        return Selection(everything, chosen_by_ai=False, llm_available=True)
    return Selection(keys, chosen_by_ai=True, llm_available=True)
