"""Per-user isolation tests and deterministic order simulator lifecycle tests."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

from backend.app import commerce
from backend.app.auth import create_user
from backend.app.errors import DomainError, ErrorCode
from backend.app.simulator import advance_orders_once


@pytest.mark.asyncio
async def test_user_b_cannot_read_or_cancel_user_a_order_or_cart(db_session):
    u_a = await create_user(db_session, email="iso_a@test.com", password="password123", diet="veg")
    u_b = await create_user(db_session, email="iso_b@test.com", password="password123", diet="veg")
    await db_session.commit()

    await commerce.add_to_cart(db_session, u_a.id, dish_id="d_dosa", qty=1)
    cart_b = await commerce.view_cart(db_session, u_b.id)
    assert cart_b.items == []

    prev = await commerce.preview_order(db_session, u_a.id)
    placed = await commerce.place_order(db_session, u_a.id, confirmation_id=prev.confirmation_id)

    with pytest.raises(DomainError) as exc_t:
        await commerce.track_order(db_session, u_b.id, order_id=placed.order_id)
    assert exc_t.value.code == ErrorCode.ORDER_NOT_FOUND

    with pytest.raises(DomainError) as exc_c:
        await commerce.cancel_order(db_session, u_b.id, order_id=placed.order_id)
    assert exc_c.value.code == ErrorCode.ORDER_NOT_FOUND


@pytest.mark.asyncio
async def test_simulator_lifecycle_and_cancel_window(db_session, monkeypatch):
    monkeypatch.setenv("SIM_SPEED", "60")
    from backend.app.config import reset_settings_cache
    reset_settings_cache()

    user = await create_user(db_session, email="sim@test.com", password="password123", diet="veg")
    uid = user.id
    await db_session.commit()

    t0 = datetime(2026, 12, 21, 12, 0, tzinfo=timezone.utc)
    await commerce.add_to_cart(db_session, uid, dish_id="d_dosa", qty=1, at_time=t0)
    prev = await commerce.preview_order(db_session, uid, at_time=t0)
    placed = await commerce.place_order(db_session, uid, confirmation_id=prev.confirmation_id, at_time=t0)
    assert placed.status == "PLACED"

    # At sim_speed=60, 1 real second == 1 simulated minute
    await advance_orders_once(now=t0 + timedelta(seconds=2))
    db_session.expire_all()
    tr1 = await commerce.track_order(db_session, uid, order_id=placed.order_id, at_time=t0 + timedelta(seconds=2))
    assert tr1.status == "ACCEPTED"

    await advance_orders_once(now=t0 + timedelta(seconds=10))
    db_session.expire_all()
    tr2 = await commerce.track_order(db_session, uid, order_id=placed.order_id, at_time=t0 + timedelta(seconds=10))
    assert tr2.status == "PREPARING"

    # Cancelling after PREPARING must fail with ORDER_NOT_CANCELLABLE
    with pytest.raises(DomainError) as exc:
        await commerce.cancel_order(db_session, uid, order_id=placed.order_id)
    assert exc.value.code == ErrorCode.ORDER_NOT_CANCELLABLE

    # Advance to delivered
    await advance_orders_once(now=t0 + timedelta(seconds=45))
    db_session.expire_all()
    tr3 = await commerce.track_order(db_session, uid, order_id=placed.order_id, at_time=t0 + timedelta(seconds=45))
    assert tr3.status == "DELIVERED"
    assert len(tr3.events) == 5


@pytest.mark.asyncio
async def test_cancel_allowed_in_placed(db_session):
    user = await create_user(db_session, email="can@test.com", password="password123", diet="veg")
    await db_session.commit()

    await commerce.add_to_cart(db_session, user.id, dish_id="d_dosa", qty=1)
    prev = await commerce.preview_order(db_session, user.id)
    placed = await commerce.place_order(db_session, user.id, confirmation_id=prev.confirmation_id)

    cancelled = await commerce.cancel_order(db_session, user.id, order_id=placed.order_id, reason="Changed mind")
    assert cancelled.status == "CANCELLED"
