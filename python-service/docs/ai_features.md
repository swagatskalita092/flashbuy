# AI-generated, independently verified: ticket explainer + incident briefing

Added **2026-12-17**. Two LLM-powered features, sharing one grounding
pipeline (`app/llm_grounding.py`). Both are the kind of feature
the Fullproof Project Toolkit's `adversarial-ai-testing` skill was written for: a
generation step whose failure mode is a confident, well-formatted answer
that is simply wrong, not a crash or a 500.

## The two features

**`GET /waiting-room/explain/{ticket_id}`** (`app/ticket_explainer.py`) --
turns the exact dict `get_ticket_status()` already returns (position,
admitted, has a valid token, expired) into one or two plain-English
sentences for a buyer or an on-call engineer.

**`GET /ops/incident-briefing`** (`app/incident_briefing.py`) -- parses the
real numbers out of the same text `GET /metrics` already serves (queue
depth, stock remaining, outstanding admission tokens, open SSE connections,
succeeded/rejected checkouts by reason) and narrates a short on-call
briefing from them.

## The shared risk, and the one thing that catches it

Neither feature's hard part is calling an LLM. It's that the model can
invent a number -- a position, an ETA, a percentage, a root cause -- that
sounds exactly as confident as a real one, and nothing about the response's
shape (valid JSON, a clean 200, readable prose) would ever reveal that.

`app/llm_grounding.py`'s `generate_grounded()` is the independent check:
every standalone number the model's output contains is extracted
(`extract_numbers`) and must equal one of the real facts the caller actually
supplied (`numbers_are_grounded`). If it doesn't, the generated text is
**never returned** -- the caller gets a deterministic, templated fallback
built directly from the same real facts instead. The verifier does not ask
the model to double-check itself; it re-derives grounding from the real
source data, independent of whatever produced the candidate text, exactly
the discipline `adversarial-ai-testing` names as the common way to get this
wrong (wiring the check into the generation step itself, where it only ever
sees that one engine's own reasoning).

## The adversarial proof (tests/test_ai_features.py)

For both features: a deliberately broken "generator" (a plain Python
function, not a real model call) that fabricates a specific wrong number --
an invented queue position, an invented wait time, an invented percentage
for a root cause. Run through the real `generate_grounded()` path, proven to
be caught (`grounded=False`, the fallback is returned, the fabricated number
never reaches the caller). Then a genuinely grounded fake generator, proven
to pass through unmodified. No network call and no API key in any test --
the real third-party call (`_real_generate` in `app/llm_grounding.py`) is a
thin, separately-reviewable adapter behind the same `generate` parameter
the tests inject fakes into.

## Known limitations (recorded honestly)

- **A cause stated in prose with no number attached is not caught.**
  `"Rejections are rising because of a Redis timeout"` contains no
  standalone number for the verifier to check, so a plausible-but-unverified
  *claim* (not a number) can still slip through ungrounded. The verifier
  catches fabricated quantities, not fabricated reasoning.
- **No API key configured** (`ANTHROPIC_API_KEY` unset) means every call to
  either feature returns the deterministic fallback, `llm_available: false`
  in the response -- this is treated as the expected, honest behavior for a
  portfolio deployment with no live key, not a bug to hide.
- **`/ops/incident-briefing` has no authentication.** Documented, not
  silently assumed: `GET /metrics` itself is also unauthenticated in this
  repo, and a real deployment would need to put both behind the same
  internal-only access control before exposing either outside the cluster.
- **The verifier's number extraction is a regex, not an NLP parser.** A
  number embedded in an identifier (e.g. a SKU like `sku42`) is not
  excluded; this is a known, accepted imprecision, not a claim of perfect
  parsing.

## What ships

- `app/llm_grounding.py` -- `generate_grounded()`, `extract_numbers()`,
  `numbers_are_grounded()`, the `LLMNotConfigured` fallback path, the lazy
  `anthropic` import (not required unless a real call actually happens).
- `app/ticket_explainer.py`, `app/incident_briefing.py` -- the two features,
  each: real facts in, strict system prompt, grounding check, deterministic
  fallback.
- `app/routes/waiting_room.py` -- `GET /explain/{ticket_id}`.
- `app/routes/ops.py` (new router, registered in `app/main.py`) --
  `GET /ops/incident-briefing`.
- `requirements.txt` -- `anthropic==2.22.0` (only imported on the real call
  path; every test injects a fake and needs neither the package's network
  calls nor a key).
- `tests/test_ai_features.py` -- the adversarial proof for both features
  plus the shared verifier, `parse_metrics_text`'s label-aggregation
  correctness, and the fallback text's correctness independent of the model.

## Not yet done

Neither endpoint has been exercised against a real Anthropic API call in
this repo (no `ANTHROPIC_API_KEY` was configured for a live run) --
everything above is proven against injected fakes, which is deliberate (see
"The adversarial proof"), but the real `_real_generate` adapter itself has
not been run end-to-end. Recorded here as a known gap, not a silent one.
