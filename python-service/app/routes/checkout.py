"""Checkout: reserve one unit under a row lock, without double-charging retries."""

from datetime import datetime, timedelta, timezone
import os
import secrets

from fastapi import APIRouter, Depends, HTTPException, Request, status
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.capacity import is_transient_backend_error, service_unavailable
from app.db import get_db, order_persisted
from app.metrics import (
    checkout_latency_seconds,
    observe_latency,
    record_rejection,
    record_success,
    set_stock,
)
from app.models import Order, Product
from app.redis_client import get_redis
from app.schemas import CheckoutRequest, ReservationOut
from app.waiting_room import consume_admission_token, peek_admission_token

router = APIRouter(tags=["checkout"])

# Five minutes is long enough to tap through a fake payment, short enough that
# abandoned holds recycle during a real flash window. Tests can shrink this.
RESERVATION_TTL_SECONDS = int(os.getenv("RESERVATION_TTL_SECONDS", "300"))


TEST_BYPASS_HEADER = "X-FlashBuy-Test-Bypass"


def _allows_test_bypass(request: Request) -> bool:
    """Internal-only shortcut around the waiting room.

    Used by pytest and scripts/prove_race_condition.py so correctness tests
    can hit checkout without standing in line. The header alone does nothing:
    the server must also be started with FLASHBUY_ALLOW_TEST_BYPASS=1, which is
    off by default. Until 2026-12-25 the header was enough, so anyone could
    skip the queue.
    """
    return (
        os.getenv("FLASHBUY_ALLOW_TEST_BYPASS") == "1"
        and request.headers.get(TEST_BYPASS_HEADER) == "1"
    )


async def _get_order_by_idempotency_key(
    db: AsyncSession, idempotency_key: str
) -> Order | None:
    """Find an existing attempt so we can replay it instead of buying twice."""
    result = await db.execute(
        select(Order).where(Order.idempotency_key == idempotency_key)
    )
    return result.scalar_one_or_none()


def _replay(order: Order, payload: CheckoutRequest) -> Order:
    """Return an earlier attempt, but only to the buyer who made it."""
    if order.buyer_id != payload.buyer_id or order.product_id != payload.product_id:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="idempotency key was already used for a different checkout",
        )
    return order


async def _admission_token_used(db: AsyncSession, token: str) -> bool:
    result = await db.execute(select(Order.id).where(Order.admission_token == token))
    return result.scalar_one_or_none() is not None


def _token_already_used() -> HTTPException:
    return HTTPException(
        status_code=status.HTTP_403_FORBIDDEN,
        detail="admission token was already used",
    )


async def _require_admission(payload: CheckoutRequest, request: Request) -> None:
    """Reject checkout unless this buyer was drip-fed a still-valid token.

    Replay of an existing idempotency_key skips this: the first attempt already
    paid the waiting-room cost. New attempts without a token would let everyone
    bypass the valve and stampede Postgres again.
    """
    if _allows_test_bypass(request):
        return
    if not payload.admission_token:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="admission token required; join the waiting room first",
        )
    redis = await get_redis()
    grant = await peek_admission_token(redis, payload.admission_token)
    if grant is None:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="admission token missing or expired",
        )
    if grant["product_id"] != str(payload.product_id) or grant["buyer_id"] != payload.buyer_id:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="admission token does not match this checkout",
        )


@router.post("/checkout", response_model=ReservationOut, status_code=status.HTTP_201_CREATED)
async def checkout(
    payload: CheckoutRequest,
    request: Request,
    db: AsyncSession = Depends(get_db),
) -> Order:
    """Reserve one unit if stock remains.

    Why idempotency: a buyer's client may retry after a timeout without knowing
    whether the first request already reserved a unit. Without a unique key we
    would decrement stock again and they would double-purchase.

    Why SELECT FOR UPDATE: Phase 1 read stock, then wrote an order and
    decremented, with no lock. Two transactions both saw stock=1 and both
    succeeded. `FOR UPDATE` locks the product row so the second concurrent
    transaction waits until the first commits or rolls back. It then reads
    the *new* stock, not the stale snapshot, so only one of them can take
    the last unit.

    Why the waiting room token: row locks make checkout *correct*, not *cheap*.
    Tokens cap how many lock-taking transactions start per second.
    """
    with observe_latency(checkout_latency_seconds):
        try:
            return await _checkout_body(payload, request, db)
        except HTTPException as exc:
            if exc.status_code == 409:
                reason = (
                    "checkout_conflict"
                    if exc.detail == "checkout conflict"
                    else "out_of_stock"
                )
                record_rejection(reason)
            elif exc.status_code == 403:
                record_rejection("missing_or_expired_admission_token")
            raise
        except Exception as exc:
            if is_transient_backend_error(exc):
                raise service_unavailable(exc) from exc
            raise


async def _checkout_body(
    payload: CheckoutRequest,
    request: Request,
    db: AsyncSession,
) -> Order:
    """Inner checkout: 201 only after COMMIT and a second connection sees the order row."""
    existing = await _get_order_by_idempotency_key(db, payload.idempotency_key)
    if existing is not None:
        return _replay(existing, payload)

    await _require_admission(payload, request)

    product_result = await db.execute(
        select(Product).where(Product.id == payload.product_id).with_for_update()
    )
    product = product_result.scalar_one_or_none()
    if product is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="product not found")

    # Re-check after the lock: a twin retry may have committed while we waited.
    existing = await _get_order_by_idempotency_key(db, payload.idempotency_key)
    if existing is not None:
        return _replay(existing, payload)

    # The Redis check above can pass for many parallel requests with one token.
    # Under the row lock only the first of them finds the token unused.
    admission_token = None if _allows_test_bypass(request) else payload.admission_token
    if admission_token and await _admission_token_used(db, admission_token):
        raise _token_already_used()

    if product.stock <= 0:
        set_stock(str(product.id), 0)
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="out of stock")

    now = datetime.now(timezone.utc)
    order = Order(
        product_id=product.id,
        buyer_id=payload.buyer_id,
        status="reserved",
        idempotency_key=payload.idempotency_key,
        admission_token=admission_token,
        confirmation_token=secrets.token_urlsafe(32),
        expires_at=now + timedelta(seconds=RESERVATION_TTL_SECONDS),
    )
    db.add(order)
    product.stock -= 1
    try:
        await db.commit()
    except IntegrityError:
        # Lost a race on a unique constraint. Roll back the extra decrement (it
        # never committed). Same key: return the winner's order.
        await db.rollback()
        replay = await _get_order_by_idempotency_key(db, payload.idempotency_key)
        if replay is None:
            if admission_token and await _admission_token_used(db, admission_token):
                raise _token_already_used()
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="checkout conflict",
            )
        return _replay(replay, payload)
    except Exception:
        # Any other commit failure (pool, disconnect) must not become 201.
        await db.rollback()
        raise

    # 201 only after COMMIT, and only if a second connection can see the order.
    # Do not compare remaining stock to this request's expected value: the next
    # buyer may already have committed a further decrement. Redis errors after
    # this point (token cleanup) must not rewrite success as 503.
    if not await order_persisted(order.id, db.bind):
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="order did not persist after commit",
        )

    await db.refresh(order)
    set_stock(str(product.id), product.stock)
    record_success()
    if admission_token:
        # Tidying up only. The unique column is what makes the token single-use.
        try:
            redis = await get_redis()
            await consume_admission_token(redis, admission_token)
        except Exception:
            pass
    return order
