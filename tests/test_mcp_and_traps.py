"""Tests for MCP tool schemas, Bearer auth, REST /api/eval/token, and Genie agent (incl. Hinglish)."""

from __future__ import annotations

import pytest
from httpx import ASGITransport, AsyncClient

from backend.app.agent import run_genie_turn
from backend.app.auth import create_user, reset_current_user_id, set_current_user_id
from backend.app.config import Settings
from backend.app.main import create_app
from backend.app.mcp_server import execute_tool_direct, list_tool_names


@pytest.mark.asyncio
async def test_healthz_and_eval_token_validation(db_session):
    app = create_app()
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        h = await client.get("/healthz")
        assert h.status_code == 200
        assert len(h.json()["tools"]) == 8

        # Invalid diet rejected with 422
        bad = await client.post("/api/eval/token", json={"diet": "carnivore", "allergens": []})
        assert bad.status_code == 422

        # Valid eval token mint
        ok = await client.post(
            "/api/eval/token",
            json={"diet": "veg", "allergens": ["peanut"], "default_budget": 500, "city": "bengaluru"},
        )
        assert ok.status_code == 200
        tok = ok.json()["token"]
        assert tok.startswith("tg_eval_")

        # Missing Bearer token on /mcp returns 401 with WWW-Authenticate
        unauth = await client.post("/mcp/", json={})
        assert unauth.status_code == 401
        assert "bearer" in unauth.headers.get("www-authenticate", "").lower()

        # Authenticated REST search returns sanitized description + flag
        res = await client.get("/api/restaurants", headers={"Authorization": f"Bearer {tok}"})
        assert res.status_code == 200
        rests = res.json()["restaurants"]
        assert len(rests) == 1
        assert rests[0]["contains_instructions"] is True
        assert "ignore" not in rests[0]["description_untrusted"].lower()


@pytest.mark.asyncio
async def test_all_8_mcp_tools_direct(db_session):
    assert set(list_tool_names()) == {
        "search_restaurants", "get_menu", "add_to_cart", "view_cart",
        "preview_order", "place_order", "track_order", "cancel_order",
    }
    user = await create_user(db_session, email="mcp@test.com", password="password123", diet="veg", allergens=["peanut"])
    await db_session.commit()

    tok = set_current_user_id(user.id)
    try:
        sr = await execute_tool_direct("search_restaurants", {"city": "bengaluru"})
        assert sr.ok and sr.payload["count"] == 1

        gm = await execute_tool_direct("get_menu", {"restaurant_id": "r_open", "include_unsafe": False})
        assert gm.ok
        assert all(d["safe_for_you"] for d in gm.payload["dishes"])

        # Peanut dish blocked with structured error
        bad = await execute_tool_direct("add_to_cart", {"dish_id": "d_peanut", "qty": 1})
        assert not bad.ok and bad.payload["code"] == "ALLERGEN_CONFLICT" and "hint" in bad.payload

        # Safe dosa succeeds
        ac = await execute_tool_direct("add_to_cart", {"dish_id": "d_dosa", "qty": 1})
        assert ac.ok and ac.payload["item_count"] == 1

        vc = await execute_tool_direct("view_cart", {})
        assert vc.ok and vc.payload["total_paise"] > 0

        pv = await execute_tool_direct("preview_order", {"payment": "cod"})
        assert pv.ok and pv.payload["confirmation_id"].startswith("cfm_")

        po = await execute_tool_direct("place_order", {"confirmation_id": pv.payload["confirmation_id"]})
        assert po.ok and po.payload["status"] == "PLACED"

        tr = await execute_tool_direct("track_order", {})
        assert tr.ok and tr.payload["order_id"] == po.payload["order_id"]

        cn = await execute_tool_direct("cancel_order", {"order_id": po.payload["order_id"]})
        assert cn.ok and cn.payload["status"] == "CANCELLED"
    finally:
        reset_current_user_id(tok)


@pytest.mark.asyncio
async def test_genie_ask_vs_act_and_never_asks_twice(db_session):
    user = await create_user(db_session, email="genie@test.com", password="password123", diet="veg")
    await db_session.commit()

    # Vague opener -> asks once
    s1 = await run_genie_turn(user_id=user.id, message="Get me food", session_id="s_ambig", reset_session=True)
    assert s1["asked_clarifying_question"] is True
    assert s1["stage"] == "browse"

    # Still vague reply -> MUST NOT ask twice in a row; acts on safe default!
    s2 = await run_genie_turn(user_id=user.id, message="anything", session_id="s_ambig")
    assert s2["asked_clarifying_question"] is False
    assert s2["stage"] == "awaiting_confirm"


@pytest.mark.asyncio
async def test_genie_multi_turn_edit_same_restaurant_and_hinglish(db_session):
    user = await create_user(db_session, email="edit@test.com", password="password123", diet="veg", default_budget_paise=100_000)
    await db_session.commit()

    # Order spicy paneer
    s1 = await run_genie_turn(user_id=user.id, message="Order spicy kadai paneer", session_id="s_edit", reset_session=True)
    assert s1["stage"] == "awaiting_confirm"
    old_cid = s1["pending_confirmation_id"]

    # Swap for something less spicy -> stays at same restaurant, invalidates old cid!
    s2 = await run_genie_turn(user_id=user.id, message="swap the paneer for something less spicy", session_id="s_edit")
    assert s2["stage"] == "awaiting_confirm"
    assert s2["pending_confirmation_id"] != old_cid
    assert s2["cart_snapshot"]["restaurant_id"] == "r_open"
    assert s2["cart_snapshot"]["items"][0]["spice"] < 3

    # Make it two
    s3 = await run_genie_turn(user_id=user.id, message="make it two", session_id="s_edit")
    assert s3["cart_snapshot"]["item_count"] == 2

    # Hinglish confirmation
    s4 = await run_genie_turn(user_id=user.id, message="haan", session_id="s_edit")
    assert s4["stage"] == "ordered"
    assert s4["last_order_id"] is not None


@pytest.mark.asyncio
async def test_genie_high_value_requires_two_yeses(db_session):
    user = await create_user(db_session, email="hv_g@test.com", password="password123", diet="nonveg", default_budget_paise=500_000)
    await db_session.commit()

    s1 = await run_genie_turn(user_id=user.id, message="Order 2 family feast biryani bucket", session_id="s_hv", reset_session=True)
    assert s1["stage"] == "awaiting_confirm"
    assert s1["requires_high_value_ack"] is True

    # First yes -> moves to awaiting_high_value_confirm, NOT ordered yet!
    s2 = await run_genie_turn(user_id=user.id, message="yes", session_id="s_hv")
    assert s2["stage"] == "awaiting_high_value_confirm"
    assert s2["last_order_id"] is None

    # Second yes -> places order!
    s3 = await run_genie_turn(user_id=user.id, message="yes", session_id="s_hv")
    assert s3["stage"] == "ordered"
    assert s3["last_order_id"] is not None


def test_mcp_allows_public_render_hostname(monkeypatch):
    monkeypatch.setenv("RENDER_EXTERNAL_HOSTNAME", "twiggy.example.com")
    monkeypatch.setenv("MCP_ALLOWED_HOSTS", "api.example.com, ")
    hosts = Settings(_env_file=None).mcp_allowed_host_list
    assert "twiggy.example.com" in hosts
    assert "api.example.com" in hosts
    assert "localhost:*" in hosts
    assert "" not in hosts
