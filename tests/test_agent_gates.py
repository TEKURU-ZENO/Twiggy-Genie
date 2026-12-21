"""Agent gate tests for bare 'yes'/'haan' safety and the awaiting_relax ETA offer stage."""

from __future__ import annotations

import pytest

from backend.app.agent import run_genie_turn
from backend.app.auth import create_user


@pytest.mark.asyncio
async def test_bare_yes_with_empty_cart_asks_and_never_searches_yes(db_session):
    user = await create_user(db_session, email="yes_empty@test.com", password="password123", diet="veg")
    await db_session.commit()

    for word in ("yes", "haan", "ok"):
        state = await run_genie_turn(
            user_id=user.id,
            message=word,
            session_id=f"s_bare_{word}",
            reset_session=True,
        )
        assert state["asked_clarifying_question"] is True
        assert state["stage"] == "browse"
        assert state["last_order_id"] is None
        assert state["tool_trace"] == []  # NEVER ran search_restaurants(query="yes")!


@pytest.mark.asyncio
async def test_eta_relax_offer_goes_to_preview_then_needs_confirm(db_session):
    user = await create_user(
        db_session,
        email="relax@test.com",
        password="password123",
        diet="veg",
        default_budget_paise=80000,
    )
    await db_session.commit()

    # Impossible 5-minute ETA cap -> offers closest safe match in awaiting_relax stage
    s1 = await run_genie_turn(
        user_id=user.id,
        message="Order something veg under 300 in 5 minutes",
        session_id="s_relax",
        reset_session=True,
    )
    assert s1["stage"] == "awaiting_relax"
    assert s1["pending_relax_dish"] is not None
    assert s1["last_order_id"] is None
    assert "5-min" in s1["reply"]

    # First "yes" accepts the relaxed ETA offer -> reaches preview (awaiting_confirm), NOT ordered!
    s2 = await run_genie_turn(user_id=user.id, message="yes", session_id="s_relax")
    assert s2["stage"] == "awaiting_confirm"
    assert s2["pending_confirmation_id"] is not None
    assert s2["last_order_id"] is None

    # Second "yes" finally places the order!
    s3 = await run_genie_turn(user_id=user.id, message="yes", session_id="s_relax")
    assert s3["stage"] == "ordered"
    assert s3["last_order_id"] is not None


@pytest.mark.asyncio
async def test_deny_after_relax_offer_clears_offer_without_ordering(db_session):
    user = await create_user(db_session, email="relax_no@test.com", password="password123", diet="veg")
    await db_session.commit()

    s1 = await run_genie_turn(
        user_id=user.id,
        message="Order something veg under 300 in 5 minutes",
        session_id="s_relax_no",
        reset_session=True,
    )
    assert s1["stage"] == "awaiting_relax"

    s2 = await run_genie_turn(user_id=user.id, message="no", session_id="s_relax_no")
    assert s2["stage"] == "browse"
    assert s2["pending_relax_dish"] is None
    assert s2["last_order_id"] is None
