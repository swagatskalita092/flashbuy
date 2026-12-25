"""One place in the queue buys one unit, and nobody can walk around the queue.

Found on 2026-12-25 by attacking the running API. All 53 tests passed at that
time: they checked one use of a token, never two at once.
"""

import asyncio
from pathlib import Path

import pytest
from sqlalchemy import func, select, text

from app.db import apply_schema
from app.models import Order
from app.rate_limit import JOIN_LIMIT_PER_IP_PER_MINUTE
from app.redis_client import get_redis
from app.reservations import expire_reservations
from app.routes import checkout as checkout_module
from tests.conftest import TEST_BYPASS_HEADER, order_token, unique_key
from tests.test_waiting_room import _admit, _create_product

pytestmark = pytest.mark.asyncio


async def _admitted(client, product_id: str, buyer_id: str) -> str:
    join = await client.post(
        "/waiting-room/join", json={"product_id": product_id, "buyer_id": buyer_id}
    )
    await _admit(await get_redis(), batch_size=20)
    status = await client.get(f"/waiting-room/status/{join.json()['ticket_id']}")
    return status.json()["admission_token"]


def _purchase(product_id: str, buyer_id: str, token: str | None, key: str | None = None) -> dict:
    return {
        "product_id": product_id,
        "buyer_id": buyer_id,
        "idempotency_key": key or unique_key(),
        "admission_token": token,
    }


async def _stock(client, product_id: str) -> int:
    return (await client.get(f"/products/{product_id}")).json()["stock"]


# --- one token, one unit ------------------------------------------------------


async def test_one_token_used_in_parallel_buys_one_unit(public_client, session_factory):
    """The original attack. It bought all 10 units with one token."""
    product = await _create_product(public_client, stock=10)
    token = await _admitted(public_client, product["id"], "greedy")

    responses = await asyncio.gather(
        *[
            public_client.post("/checkout", json=_purchase(product["id"], "greedy", token))
            for _ in range(10)
        ]
    )

    assert sorted(r.status_code for r in responses) == [201] + [403] * 9
    assert await _stock(public_client, product["id"]) == 9
    async with session_factory() as session:
        assert await session.scalar(select(func.count()).select_from(Order)) == 1


async def test_database_refuses_a_second_use_even_without_the_check(public_client, monkeypatch):
    """The unique column has to hold on its own, so the check in front is removed."""

    async def never_used(db, token):
        return False

    product = await _create_product(public_client, stock=10)
    token = await _admitted(public_client, product["id"], "greedy")
    monkeypatch.setattr(checkout_module, "_admission_token_used", never_used)

    responses = await asyncio.gather(
        *[
            public_client.post("/checkout", json=_purchase(product["id"], "greedy", token))
            for _ in range(10)
        ]
    )

    assert [r.status_code for r in responses].count(201) == 1
    assert await _stock(public_client, product["id"]) == 9


async def test_token_stays_used_when_redis_cannot_delete_it(public_client, monkeypatch):
    async def fail(redis, token):
        raise ConnectionError("redis is down")

    monkeypatch.setattr(checkout_module, "consume_admission_token", fail)
    product = await _create_product(public_client, stock=5)
    token = await _admitted(public_client, product["id"], "buyer")

    first = await public_client.post("/checkout", json=_purchase(product["id"], "buyer", token))
    second = await public_client.post("/checkout", json=_purchase(product["id"], "buyer", token))

    assert (first.status_code, second.status_code) == (201, 403)
    assert second.json()["detail"] == "admission token was already used"


async def test_parallel_retries_with_one_key_all_get_the_same_order(public_client):
    """A real retry must still work: same key, same token, same order."""
    product = await _create_product(public_client, stock=10)
    token = await _admitted(public_client, product["id"], "buyer")
    body = _purchase(product["id"], "buyer", token)

    responses = await asyncio.gather(
        *[public_client.post("/checkout", json=body) for _ in range(8)]
    )

    assert {r.status_code for r in responses} == {201}
    assert len({r.json()["id"] for r in responses}) == 1
    assert await _stock(public_client, product["id"]) == 9


# --- no way around the queue --------------------------------------------------


async def test_bypass_header_does_nothing_unless_the_server_allows_it(public_client, monkeypatch):
    product = await _create_product(public_client, stock=1)
    body = _purchase(product["id"], "sneaky", None)
    header = {TEST_BYPASS_HEADER: "1"}

    for setting in (None, "0", ""):
        if setting is None:
            monkeypatch.delenv("FLASHBUY_ALLOW_TEST_BYPASS")
        else:
            monkeypatch.setenv("FLASHBUY_ALLOW_TEST_BYPASS", setting)
        response = await public_client.post("/checkout", json=body, headers=header)
        assert response.status_code == 403
    assert await _stock(public_client, product["id"]) == 1


async def _join_with_claimed_addresses(client, product_id: str) -> list[int]:
    codes = []
    for i in range(JOIN_LIMIT_PER_IP_PER_MINUTE + 10):
        response = await client.post(
            "/waiting-room/join",
            json={"product_id": product_id, "buyer_id": f"fake-{i}"},
            headers={"X-Forwarded-For": f"203.0.113.{i}"},
        )
        codes.append(response.status_code)
    return codes


async def test_claimed_addresses_do_not_dodge_the_ip_limit(public_client, monkeypatch):
    monkeypatch.delenv("TRUST_PROXY_HEADERS")
    product = await _create_product(public_client)
    codes = await _join_with_claimed_addresses(public_client, product["id"])
    assert 429 in codes


async def test_addresses_from_a_trusted_proxy_are_counted_separately(public_client):
    product = await _create_product(public_client)
    codes = await _join_with_claimed_addresses(public_client, product["id"])
    assert set(codes) == {200}


async def test_caddy_does_not_pass_on_the_senders_own_header():
    """Behind Caddy the protection is in the Caddyfile, so guard that too."""
    caddyfile = (Path(__file__).parent.parent / "Caddyfile").read_text()
    assert "header_up X-Forwarded-For" not in caddyfile
    assert "{$LOADTEST_TRUSTED_PROXIES:127.0.0.1/32}" in caddyfile


# --- only the buyer can confirm -----------------------------------------------


async def test_an_order_id_is_not_enough_to_confirm(client):
    product = await _create_product(client, stock=1)
    checkout = await client.post("/checkout", json=_purchase(product["id"], "buyer", None))
    url = f"/orders/{checkout.json()['id']}/confirm"

    for headers in ({}, {"X-Order-Token": ""}, {"X-Order-Token": "guess"}):
        assert (await client.post(url, headers=headers)).status_code == 403

    confirmed = await client.post(url, headers=order_token(checkout))
    assert confirmed.status_code == 200
    assert "confirmation_token" not in confirmed.json()


async def test_an_order_without_a_token_cannot_be_confirmed(client, session_factory):
    """Reservations from before the upgrade have no token. They expire."""
    product = await _create_product(client, stock=1)
    checkout = await client.post("/checkout", json=_purchase(product["id"], "buyer", None))
    async with session_factory() as session:
        await session.execute(text("UPDATE orders SET confirmation_token = NULL"))
        await session.commit()
    url = f"/orders/{checkout.json()['id']}/confirm"
    assert (await client.post(url)).status_code == 403


async def test_someone_elses_idempotency_key_does_not_return_their_order(client):
    """The checkout answer now holds the confirmation token, so a replay must
    only go to the buyer who made the order."""
    product = await _create_product(client, stock=5)
    body = _purchase(product["id"], "buyer", None, key="known-key")
    assert (await client.post("/checkout", json=body)).status_code == 201

    stolen = await client.post("/checkout", json={**body, "buyer_id": "thief"})
    assert stolen.status_code == 409
    assert "confirmation_token" not in stolen.text


# --- upgrade ------------------------------------------------------------------


async def test_old_database_gets_the_new_columns(db_engine):
    """`docker compose up` on an existing volume must also be protected."""
    async with db_engine.begin() as conn:
        await conn.execute(text("ALTER TABLE orders DROP COLUMN admission_token"))
        await conn.execute(text("ALTER TABLE orders DROP COLUMN confirmation_token"))
    await apply_schema(db_engine)
    await apply_schema(db_engine)
    async with db_engine.connect() as conn:
        unique = await conn.scalar(
            text(
                "SELECT count(*) FROM pg_indexes WHERE tablename = 'orders' "
                "AND indexdef LIKE 'CREATE UNIQUE INDEX%(admission_token)'"
            )
        )
    assert unique == 1


async def _make_overdue(session_factory) -> None:
    async with session_factory() as session:
        await session.execute(text("UPDATE orders SET expires_at = now() - interval '1 second'"))
        await session.commit()


async def test_an_overdue_reservation_cannot_be_confirmed(client, session_factory):
    """The sweeper has not run yet. This returned 200 before."""
    product = await _create_product(client, stock=1)
    checkout = await client.post("/checkout", json=_purchase(product["id"], "late", None))
    await _make_overdue(session_factory)

    late = await client.post(f"/orders/{checkout.json()['id']}/confirm", headers=order_token(checkout))
    assert late.status_code == 409
    assert late.json()["detail"] == "reservation expired"

    async with session_factory() as session:
        assert await session.scalar(text("SELECT count(*) FROM outbox_events")) == 0
        assert await expire_reservations(session) == 1
    assert await _stock(client, product["id"]) == 1


async def test_a_confirmed_order_stays_confirmed_after_the_time(client, session_factory):
    product = await _create_product(client, stock=1)
    checkout = await client.post("/checkout", json=_purchase(product["id"], "buyer", None))
    url = f"/orders/{checkout.json()['id']}/confirm"
    assert (await client.post(url, headers=order_token(checkout))).status_code == 200
    await _make_overdue(session_factory)

    async with session_factory() as session:
        assert await expire_reservations(session) == 0
    assert (await client.post(url, headers=order_token(checkout))).status_code == 200


async def test_time_spent_waiting_for_the_lock_counts(client, session_factory):
    """The request starts in time, but gets the row only after the deadline."""
    product = await _create_product(client, stock=1)
    checkout = await client.post("/checkout", json=_purchase(product["id"], "buyer", None))
    async with session_factory() as other:
        await other.execute(text("UPDATE orders SET expires_at = now() + interval '0.5 seconds'"))
        confirm = asyncio.create_task(
            client.post(f"/orders/{checkout.json()['id']}/confirm", headers=order_token(checkout))
        )
        await asyncio.sleep(1.0)
        await other.commit()
    assert (await confirm).status_code == 409
