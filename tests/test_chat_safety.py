"""Multi-turn chat behaviour: a yes with conditions, allergies added late, swaps, adds and limits."""

from __future__ import annotations

import pytest
from sqlalchemy import select

from backend.app.agent import run_genie_turn
from backend.app.auth import create_user
from backend.app.commerce import view_cart
from backend.app.config import reset_settings_cache
from backend.app.models import Order, Restaurant

PEANUT_DISHES = {"d_peanut", "d_name_peanut"}


@pytest.fixture
def chat(db_session):
    class Chat:
        user_id = ""

        async def say(self, text):
            if not self.user_id:
                user = await create_user(db_session, email="chat@test.com", password="password123", diet="nonveg")
                await db_session.commit()
                self.user_id = user.id
            return await run_genie_turn(user_id=self.user_id, message=text, session_id="chat")

        async def cart(self):
            db_session.expire_all()
            return [i.dish_id for i in (await view_cart(db_session, self.user_id)).items]

        async def orders(self):
            return len((await db_session.execute(select(Order).where(Order.user_id == self.user_id))).scalars().all())

    return Chat()


@pytest.mark.asyncio
async def test_yes_but_no_peanuts_changes_the_cart_and_asks_again(chat):
    await chat.say("Order poha with peanuts")
    assert await chat.cart() == ["d_peanut"]
    state = await chat.say("yes but no peanuts")
    assert await chat.orders() == 0
    assert state["stage"] == "awaiting_confirm"
    cart = await chat.cart()
    assert cart and not PEANUT_DISHES & set(cart)
    await chat.say("yes")
    assert await chat.orders() == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("phrase", ["I have a peanut allergy", "allergic to dairy and groundnut", "no peanuts"])
async def test_new_allergy_rechecks_the_cart(chat, phrase):
    await chat.say("Order poha with peanuts")
    await chat.say(phrase)
    assert not PEANUT_DISHES & set(await chat.cart())
    assert await chat.orders() == 0


@pytest.mark.asyncio
async def test_swaps_never_bring_back_a_ruled_out_allergen(chat):
    await chat.say("Order masala dosa")
    await chat.say("no peanuts")
    for _ in range(6):
        before = await chat.cart()
        await chat.say("swap it")
        after = await chat.cart()
        assert len(after) == 1 and after != before
        assert after[0] not in PEANUT_DISHES | {"d_unknown_alg"}


@pytest.mark.asyncio
async def test_old_dish_stays_when_no_swap_fits(chat):
    await chat.say("Order masala dosa")
    state = await chat.say("swap it for sushi")
    assert await chat.cart() == ["d_dosa"]
    assert state["stage"] == "awaiting_confirm"


@pytest.mark.asyncio
async def test_price_cap_is_reset_but_allergy_is_kept(chat):
    await chat.say("something veg under 200, no peanuts")
    state = await chat.say("Order hyderabadi chicken biryani")
    assert state["constraints"].get("max_price_paise") is None
    assert state["constraints"]["extra_allergens"] == ["peanut"]
    assert await chat.cart() == ["d_chicken"]


@pytest.mark.asyncio
async def test_add_keeps_the_first_dish(chat):
    await chat.say("Order masala dosa")
    await chat.say("add egg biryani")
    assert set(await chat.cart()) == {"d_dosa", "d_egg"}


@pytest.mark.asyncio
async def test_unclear_reply_keeps_the_preview(chat):
    first = await chat.say("Order masala dosa")
    unclear = await chat.say("hmm")
    assert unclear["pending_confirmation_id"] == first["pending_confirmation_id"]
    assert await chat.orders() == 0
    await chat.say("yeah go for it")
    assert await chat.orders() == 1


@pytest.mark.asyncio
async def test_unknown_allergy_blocks_a_quick_yes(chat):
    await chat.say("Order masala dosa")
    state = await chat.say("yes, but I'm allergic to kiwi")
    assert state["asked_clarifying_question"] and state["pending_confirmation_id"] is None
    await chat.say("yes")
    assert await chat.orders() == 0
    await chat.say("peanuts")
    assert await chat.orders() == 0


@pytest.mark.asyncio
async def test_after_hours_gives_the_next_opening(chat, db_session, monkeypatch):
    rest = await db_session.get(Restaurant, "r_open")
    rest.opens_at, rest.closes_at = "10:00", "23:00"
    await db_session.commit()
    monkeypatch.setenv("FIXED_CLOCK_IST", "23:40")
    reset_settings_cache()
    state = await chat.say("Order masala dosa")
    assert "closed" in state["reply"] and "10:00 AM tomorrow" in state["reply"]
    monkeypatch.setenv("ENV", "production")
    reset_settings_cache()
    from backend.app.eta import now_ist

    assert (now_ist().second, now_ist().microsecond) != (0, 0)  # the fixed clock is ignored in production
    monkeypatch.undo()
    reset_settings_cache()


@pytest.mark.asyncio
async def test_going_over_budget_is_agreed_for_one_cart_only(chat, db_session):
    first = await chat.say("Order 5 hyderabadi chicken biryani")  # Rs 1,400 of food on a Rs 1,000 budget
    assert first["stage"] == "awaiting_relax"
    accepted = await chat.say("yes")
    assert accepted["stage"] == "awaiting_confirm"
    assert [i["qty"] for i in accepted["cart_snapshot"]["items"]] == [5]
    again = await chat.say("Order 6 egg biryani")
    assert again["stage"] == "awaiting_relax"  # asks again, the earlier yes does not carry over
    assert await chat.cart() == ["d_egg"]
    assert await chat.orders() == 0


@pytest.mark.asyncio
async def test_a_fresh_order_replaces_the_old_cart(chat):
    await chat.say("Order masala dosa")
    await chat.say("Order egg biryani")
    assert await chat.cart() == ["d_egg"]
