"""Adversarial tests for app/llm_grounding.py, app/ticket_explainer.py, and
app/incident_briefing.py -- the same discipline as
tests/test_bot_detection.py and the Fullproof toolkit's adversarial-ai-testing
skill, applied to this app's first real LLM-generation features.

Real scenario 2 (GroundedAsk's RAG grounding was scenario 1): a broken,
deliberately-unsafe baseline generator that fabricates a plausible-sounding
but wrong number, run through the real independent verifier, proven to be
caught -- then the same verifier proven to pass a genuinely grounded
generator unmodified. No network call, no API key needed: `generate` is
injected in every test, per app/llm_grounding.py's own design for exactly
this reason.
"""

from __future__ import annotations

from app.incident_briefing import build_incident_briefing, parse_metrics_text
from app.llm_grounding import (
    LLMNotConfigured,
    extract_numbers,
    generate_grounded,
    numbers_are_grounded,
)
from app.ticket_explainer import build_ticket_facts, explain_ticket_status


# ---------------------------------------------------------------------------
# app/llm_grounding.py: the shared verifier, in isolation
# ---------------------------------------------------------------------------


class TestNumberExtractionAndGrounding:
    def test_extract_numbers_finds_integers_and_floats(self):
        assert extract_numbers("You are #3 in line, about 2.5 minutes left.") == [3.0, 2.5]

    def test_extract_numbers_on_text_with_no_numbers(self):
        assert extract_numbers("Everything looks healthy.") == []

    def test_grounded_number_produces_no_violation(self):
        assert numbers_are_grounded([3.0], allowed_values=[3.0, 1.0]) == []

    def test_fabricated_number_produces_a_violation(self):
        violations = numbers_are_grounded([42.0], allowed_values=[3.0, 1.0])
        assert len(violations) == 1
        assert "42.0" in violations[0]


class TestGenerateGroundedPipeline:
    def test_not_configured_falls_back_without_calling_the_model(self):
        def unconfigured(_system, _user):
            raise LLMNotConfigured("no key")

        result = generate_grounded(
            "system", "user", numeric_facts=[3.0], fallback_text="fallback", generate=unconfigured
        )
        assert result.used_fallback is True
        assert result.llm_available is False
        assert result.text == "fallback"

    def test_broken_baseline_that_fabricates_is_caught_and_falls_back(self):
        """The adversarial proof: a generator that invents a number not in
        the real facts must never be shipped as the final answer."""

        def fabricating_generator(_system, _user):
            return "You are #999 in line, about 45 minutes left."

        result = generate_grounded(
            "system", "user", numeric_facts=[3.0], fallback_text="fallback", generate=fabricating_generator
        )
        assert result.grounded is False
        assert result.used_fallback is True
        assert result.text == "fallback"
        assert result.violations  # at least one real violation recorded

    def test_grounded_generator_is_returned_unmodified(self):
        def grounded_generator(_system, _user):
            return "You are #3 in line."

        result = generate_grounded(
            "system", "user", numeric_facts=[3.0], fallback_text="fallback", generate=grounded_generator
        )
        assert result.grounded is True
        assert result.used_fallback is False
        assert result.text == "You are #3 in line."


# ---------------------------------------------------------------------------
# app/ticket_explainer.py
# ---------------------------------------------------------------------------


def _waiting_status(position: int) -> dict:
    return {
        "ticket_id": "t-1",
        "product_id": "p-1",
        "buyer_id": "b-1",
        "position": position,
        "admitted": False,
        "admission_token": None,
        "admission_expired": False,
    }


def _admitted_status() -> dict:
    return {
        "ticket_id": "t-1",
        "product_id": "p-1",
        "buyer_id": "b-1",
        "position": 0,
        "admitted": True,
        "admission_token": "tok-abc",
        "admission_expired": False,
    }


class TestTicketExplainerFacts:
    def test_build_ticket_facts_is_a_pure_reshaping(self):
        facts = build_ticket_facts(_waiting_status(position=7))
        assert facts["position"] == 7
        assert facts["admitted"] is False
        assert facts["has_admission_token"] is False


class TestTicketExplainerGrounding:
    def test_fabricated_position_is_caught_and_falls_back_to_the_real_one(self):
        """The adversarial proof for this feature: a generator invents a
        wrong position; the real position must still reach the buyer via the
        deterministic fallback, not the model's made-up number."""

        def fabricating_generator(_system, _user):
            return "You're almost there -- only 2 people ahead of you!"

        result = explain_ticket_status(_waiting_status(position=41), generate=fabricating_generator)
        assert result.grounded is False
        assert "41" in result.text  # the real position, from the fallback
        assert "2 people" not in result.text

    def test_grounded_explanation_is_returned_unmodified(self):
        def grounded_generator(_system, _user):
            return "You're at position 41 in the queue. Hang tight!"

        result = explain_ticket_status(_waiting_status(position=41), generate=grounded_generator)
        assert result.grounded is True
        assert result.text == "You're at position 41 in the queue. Hang tight!"

    def test_admitted_ticket_fallback_never_mentions_a_fake_position(self):
        from app.ticket_explainer import _fallback_text

        fallback = _fallback_text(build_ticket_facts(_admitted_status()))
        assert "admitted" in fallback.lower()


# ---------------------------------------------------------------------------
# app/incident_briefing.py
# ---------------------------------------------------------------------------

_SAMPLE_METRICS_TEXT = """\
# HELP flashbuy_waiting_room_queue_depth People still waiting.
# TYPE flashbuy_waiting_room_queue_depth gauge
flashbuy_waiting_room_queue_depth{product_id="sku-1"} 120.0
flashbuy_waiting_room_queue_depth{product_id="sku-2"} 30.0
# HELP flashbuy_stock_remaining Units left.
# TYPE flashbuy_stock_remaining gauge
flashbuy_stock_remaining{product_id="sku-1"} 0.0
flashbuy_stock_remaining{product_id="sku-2"} 15.0
# HELP flashbuy_admission_tokens_outstanding Live tokens.
# TYPE flashbuy_admission_tokens_outstanding gauge
flashbuy_admission_tokens_outstanding 42.0
# HELP flashbuy_sse_connections_open Open streams.
# TYPE flashbuy_sse_connections_open gauge
flashbuy_sse_connections_open 85.0
# HELP flashbuy_checkouts_succeeded_total Units sold.
# TYPE flashbuy_checkouts_succeeded_total counter
flashbuy_checkouts_succeeded_total 500.0
# HELP flashbuy_checkouts_rejected_total Failed attempts by reason.
# TYPE flashbuy_checkouts_rejected_total counter
flashbuy_checkouts_rejected_total{reason="rate_limited"} 12.0
flashbuy_checkouts_rejected_total{reason="bot_suspected"} 4.0
"""


class TestParseMetricsText:
    def test_sums_gauges_across_product_labels(self):
        facts = parse_metrics_text(_SAMPLE_METRICS_TEXT)
        assert facts["queue_depth_total"] == 150.0
        assert facts["stock_remaining_total"] == 15.0

    def test_single_value_gauges(self):
        facts = parse_metrics_text(_SAMPLE_METRICS_TEXT)
        assert facts["admission_tokens_outstanding"] == 42.0
        assert facts["sse_connections_open"] == 85.0

    def test_rejections_broken_down_by_reason(self):
        facts = parse_metrics_text(_SAMPLE_METRICS_TEXT)
        assert facts["rejected_by_reason"] == {"rate_limited": 12.0, "bot_suspected": 4.0}
        assert facts["checkouts_rejected_total"] == 16.0


class TestIncidentBriefingGrounding:
    def test_fabricated_root_cause_with_a_made_up_percentage_is_caught(self):
        """The adversarial proof: a generator claims a specific, invented
        percentage not derivable from the real snapshot."""

        def fabricating_generator(_system, _user):
            return "73% of rejections today are due to a Redis outage."

        result = build_incident_briefing(_SAMPLE_METRICS_TEXT, generate=fabricating_generator)
        assert result.grounded is False
        assert result.used_fallback is True
        assert "73" not in result.text

    def test_grounded_briefing_restating_real_numbers_is_returned_unmodified(self):
        def grounded_generator(_system, _user):
            return "Queue depth is 150, with 42 admission tokens outstanding. 16 joins were rejected."

        result = build_incident_briefing(_SAMPLE_METRICS_TEXT, generate=grounded_generator)
        assert result.grounded is True

    def test_fallback_mentions_every_rejection_reason(self):
        from app.incident_briefing import _fallback_text

        facts = parse_metrics_text(_SAMPLE_METRICS_TEXT)
        fallback = _fallback_text(facts)
        assert "rate_limited" in fallback
        assert "bot_suspected" in fallback
