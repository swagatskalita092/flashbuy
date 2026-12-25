"""The model may choose sentences. It can never put its own words in front of a reader."""

import json
import re

import pytest

from app.incident_briefing import build_incident_briefing, build_statements, parse_metrics_text
from app.llm_grounding import LLMNotConfigured, choose_statements, parse_choice
from app.ticket_explainer import explain_ticket_status

METRICS = """\
# TYPE flashbuy_waiting_room_queue_depth gauge
flashbuy_waiting_room_queue_depth{product_id="sku-1"} 120.0
flashbuy_waiting_room_queue_depth{product_id="sku-2"} 30.0
flashbuy_stock_remaining{product_id="sku-1"} 0.0
flashbuy_stock_remaining{product_id="sku-2"} 15.0
flashbuy_admission_tokens_outstanding 42.0
flashbuy_sse_connections_open 85.0
flashbuy_checkouts_succeeded_total 500.0
flashbuy_checkouts_rejected_total{reason="rate_limited"} 12.0
flashbuy_checkouts_rejected_total{reason="bot_suspected"} 4.0
"""
TRUE_SENTENCES = build_statements(parse_metrics_text(METRICS))

# The first five were accepted by the old check, which compared digits only.
FALSE_ANSWERS = [
    "You will be admitted in 42 minutes.",
    "Only two people are waiting, about ten minutes left.",
    "Rejections are rising because of a Redis outage.",
    "Everything is fine, 150 buyers were served.",
    "Stock is 500.",
    "73% of rejections are due to a Redis outage.",
    '["queue", "The database is down."]',
    '{"queue": "The database is down."}',
    '["queue", "queue"]',
    '["queue", "stock", "tokens", "connections"]',
    '["queue"] The database is down.',
    '"queue"',
    "[]",
    "[null]",
    "[[\"queue\"]]",
    "",
    "[" * 100_000,
]


def old_check_accepts(text: str) -> bool:
    """The check this project used before, kept to show what it let through."""
    facts = parse_metrics_text(METRICS)
    allowed = [v for v in facts.values() if not isinstance(v, dict)]
    allowed += facts["rejected_by_reason"].values()
    return all(float(n) in allowed for n in re.findall(r"-?\d+\.?\d*", text))


@pytest.mark.parametrize("answer", FALSE_ANSWERS[:5])
def test_the_old_check_let_false_sentences_through(answer):
    assert old_check_accepts(answer)


@pytest.mark.parametrize("answer", FALSE_ANSWERS)
def test_a_reader_never_sees_the_models_own_words(answer):
    result = build_incident_briefing(METRICS, generate=lambda system, user: answer)
    assert result.text == " ".join(TRUE_SENTENCES.values())
    assert result.llm_available and not result.chosen_by_ai


@pytest.mark.parametrize("wrapper", ["{}", "  {}\n", "```json\n{}\n```", "```\n{}\n```"])
def test_the_model_decides_the_order(wrapper):
    answer = wrapper.replace("{}", '["stock", "refused_bot_suspected"]')
    result = build_incident_briefing(METRICS, generate=lambda system, user: answer)
    assert result.chosen_by_ai
    assert result.text == (
        "Stock this server last saw: 15 units. "
        "Requests this server refused since it started, reason bot_suspected: 4."
    )
    # What it left out is still there for the caller.
    assert result.facts["queue_depth_total"] == 150


@pytest.mark.parametrize("error", [LLMNotConfigured("no key"), TimeoutError("slow"), RuntimeError("529")])
def test_the_briefing_works_without_the_model(error):
    def fail(system, user):
        raise error

    result = build_incident_briefing(METRICS, generate=fail)
    assert result.text == " ".join(TRUE_SENTENCES.values())
    assert not result.llm_available and not result.chosen_by_ai


def test_the_model_only_gets_the_true_sentences():
    seen = []
    choose_statements(TRUE_SENTENCES, generate=lambda system, user: seen.append((system, user)) or '["queue"]')
    system, user = seen[0]
    assert json.loads(user) == TRUE_SENTENCES
    assert "at most 3" in system


def test_an_answer_that_is_not_text_is_refused():
    assert parse_choice(None, TRUE_SENTENCES, 3) is None


# --- the numbers behind the sentences ----------------------------------------


def test_values_are_added_up_over_products_and_reasons():
    facts = parse_metrics_text(METRICS)
    assert (facts["queue_depth_total"], facts["stock_remaining_total"]) == (150, 15)
    assert facts["rejected_by_reason"] == {"rate_limited": 12, "bot_suspected": 4}
    assert facts["checkouts_rejected_total"] == 16


def test_large_values_are_read():
    """Prometheus writes a million as 1e+06. It used to be skipped and shown as 0."""
    facts = parse_metrics_text("flashbuy_sse_connections_open 1e+06\n")
    assert facts["sse_connections_open"] == 1_000_000


# --- tickets -----------------------------------------------------------------


@pytest.mark.parametrize(
    "status, sentence",
    [
        ({"position": 41, "admitted": False}, "You are waiting at position 41. A waiting time is not available."),
        ({"position": None, "admitted": True, "admission_token": "t"}, "You can check out now."),
        (
            {"position": None, "admitted": False, "admission_token": None, "admission_expired": True},
            "Your time to check out has run out. Join the waiting room again to get a new place.",
        ),
        ({"position": None, "admitted": False}, "The status of this ticket could not be determined."),
    ],
)
def test_each_ticket_state_has_one_sentence(status, sentence):
    assert explain_ticket_status(status) == sentence


# --- through the API ---------------------------------------------------------


async def test_an_expired_ticket_is_explained_by_the_real_endpoint(public_client):
    """The old text said "could not be determined" here."""
    from app.redis_client import get_redis
    from app.waiting_room import consume_admission_token
    from tests.test_waiting_room import _admit, _create_product

    product = await _create_product(public_client)
    join = await public_client.post(
        "/waiting-room/join", json={"product_id": product["id"], "buyer_id": "slow"}
    )
    ticket = join.json()["ticket_id"]
    url = f"/waiting-room/explain/{ticket}"
    assert "position 1" in (await public_client.get(url)).json()["explanation"]

    redis = await get_redis()
    await _admit(redis, batch_size=1)
    assert (await public_client.get(url)).json()["explanation"] == "You can check out now."

    token = (await public_client.get(f"/waiting-room/status/{ticket}")).json()["admission_token"]
    await consume_admission_token(redis, token)  # same effect in Redis as running out of time
    assert "run out" in (await public_client.get(url)).json()["explanation"]


async def test_a_slow_model_does_not_stop_the_server(public_client, monkeypatch):
    import asyncio
    import time

    from app import llm_grounding

    def slow(system, user):
        time.sleep(1.0)
        return '["queue"]'

    monkeypatch.setattr(llm_grounding, "_real_generate", slow)
    # Start the clock first: a blocked server also delays the sleep below.
    start = time.perf_counter()
    briefing = asyncio.create_task(public_client.get("/ops/incident-briefing"))
    await asyncio.sleep(0.1)
    assert (await public_client.get("/metrics")).status_code == 200
    assert time.perf_counter() - start < 0.8
    body = (await briefing).json()
    assert body["chosen_by_ai"] and body["briefing"].startswith("Queue length")
    assert "stock_remaining_total" in body["facts"]
