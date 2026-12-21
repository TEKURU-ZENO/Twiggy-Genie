"""Exhaustive confirmation-id refusal tests (the heart of M3 & walkthrough Q1)."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

from backend.app import commerce
from backend.app.auth import create_user
from backend.app.errors import DomainError, ErrorCode
from backend.app.models import Restaurant


@pytest.mark.asyncio
async def test_confirmation_missing_and_fake_refused(db_session):
    user = await create_user(db_session, email="a@test.com", password="password123", diet="nonveg")
    await db_session.commit()

    with pytest.raises(DomainError) as exc1:
        await commerce.place_order(db_session, user.id, confirmation_id="")
    assert exc1.value.code == ErrorCode.CONFIRMATION_INVALID

    with pytest.raises(DomainError) as exc2:
        await commerce.place_order(db_session, user.id, confirmation_id="cfm_not_real_123")
    assert exc2.value.code == ErrorCode.CONFIRMATION_INVALID


@pytest.mark.asyncio
async def test_confirmation_cross_user_refused(db_session):
    u_a = await create_user(db_session, email="ua@test.com", password="password123", diet="veg")
    u_b = await create_user(db_session, email="ub@test.com", password="password123", diet="veg")
    await db_session.commit()

    await commerce.add_to_cart(db_session, u_a.id, dish_id="d_dosa", qty=1)
    prev = await commerce.preview_order(db_session, u_a.id)

    with pytest.raises(DomainError) as exc:
        await commerce.place_order(db_session, u_b.id, confirmation_id=prev.confirmation_id)
    assert exc.value.code == ErrorCode.CONFIRMATION_INVALID


@pytest.mark.asyncio
async def test_confirmation_expired_refused(db_session):
    user = await create_user(db_session, email="exp@test.com", password="password123", diet="veg")
    await db_session.commit()

    t0 = datetime(2026, 12, 21, 12, 0, tzinfo=timezone.utc)
    await commerce.add_to_cart(db_session, user.id, dish_id="d_dosa", qty=1, at_time=t0)
    prev = await commerce.preview_order(db_session, user.id, at_time=t0)

    # 5 minutes + 1 second later -> expired
    with pytest.raises(DomainError) as exc:
        await commerce.place_order(
            db_session, user.id,
            confirmation_id=prev.confirmation_id,
            at_time=t0 + timedelta(seconds=301),
        )
    assert exc.value.code == ErrorCode.CONFIRMATION_EXPIRED


@pytest.mark.asyncio
async def test_confirmation_reused_refused(db_session):
    user = await create_user(db_session, email="reuse@test.com", password="password123", diet="veg")
    await db_session.commit()

    await commerce.add_to_cart(db_session, user.id, dish_id="d_dosa", qty=1)
    prev = await commerce.preview_order(db_session, user.id)
    placed = await commerce.place_order(db_session, user.id, confirmation_id=prev.confirmation_id)
    assert placed.status == "PLACED"

    with pytest.raises(DomainError) as exc:
        await commerce.place_order(db_session, user.id, confirmation_id=prev.confirmation_id)
    assert exc.value.code == ErrorCode.CONFIRMATION_USED


@pytest.mark.asyncio
async def test_cart_changed_after_preview_refused(db_session):
    user = await create_user(db_session, email="chg@test.com", password="password123", diet="veg")
    await db_session.commit()

    await commerce.add_to_cart(db_session, user.id, dish_id="d_dosa", qty=1)
    prev = await commerce.preview_order(db_session, user.id)
    # Tamper with cart after preview
    await commerce.add_to_cart(db_session, user.id, dish_id="d_jain_dal", qty=1)

    with pytest.raises(DomainError) as exc:
        await commerce.place_order(db_session, user.id, confirmation_id=prev.confirmation_id)
    assert exc.value.code == ErrorCode.CART_CHANGED


@pytest.mark.asyncio
async def test_restaurant_closed_after_preview_refused(db_session):
    user = await create_user(db_session, email="cls@test.com", password="password123", diet="veg")
    await db_session.commit()

    await commerce.add_to_cart(db_session, user.id, dish_id="d_dosa", qty=1)
    prev = await commerce.preview_order(db_session, user.id)

    # Restaurant closes between preview and place
    rest = await db_session.get(Restaurant, "r_open")
    rest.is_open = False
    await db_session.commit()

    with pytest.raises(DomainError) as exc:
        await commerce.place_order(db_session, user.id, confirmation_id=prev.confirmation_id)
    assert exc.value.code == ErrorCode.RESTAURANT_CLOSED


@pytest.mark.asyncio
async def test_high_value_order_requires_second_ack(db_session):
    user = await create_user(
        db_session, email="hv@test.com", password="password123",
        diet="nonveg", default_budget_paise=500_000,
    )
    await db_session.commit()

    # 2 x ₹1,200 = ₹2,400 + fee + tax > ₹2,000
    await commerce.add_to_cart(db_session, user.id, dish_id="d_big_bucket", qty=2)
    prev = await commerce.preview_order(db_session, user.id)
    assert prev.requires_high_value_ack is True

    with pytest.raises(DomainError) as exc:
        await commerce.place_order(db_session, user.id, confirmation_id=prev.confirmation_id, high_value_ack=False)
    assert exc.value.code == ErrorCode.HIGH_VALUE_ACK_REQUIRED

    # Retrying with explicit high_value_ack=True succeeds!
    placed = await commerce.place_order(db_session, user.id, confirmation_id=prev.confirmation_id, high_value_ack=True)
    assert placed.status == "PLACED"
