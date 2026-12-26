"""Contract details from the brief: eval-token JSON, typed MCP outputs, private chats, next opening time."""

from __future__ import annotations

from datetime import datetime

import pytest
from httpx import ASGITransport, AsyncClient

from backend.app.agent import run_genie_turn
from backend.app.auth import create_user
from backend.app.eta import IST, next_opening
from backend.app.main import create_app
from backend.app.mcp_server import list_tool_names, mcp


@pytest.mark.asyncio
async def test_brief_budget_field_is_enforced(db_session):
    async with AsyncClient(transport=ASGITransport(app=create_app()), base_url="http://test") as client:
        res = await client.post(
            "/api/eval/token", json={"diet": "nonveg", "allergens": [], "city": "bengaluru", "budget": 500}
        )
        assert res.status_code == 200
        assert res.json()["profile"]["default_budget_paise"] == 50_000
        headers = {"Authorization": f"Bearer {res.json()['token']}"}

        added = await client.post("/api/cart/items", json={"dish_id": "d_chicken", "qty": 2}, headers=headers)
        assert added.status_code == 200
        blocked = await client.post("/api/orders/preview", json={}, headers=headers)
        assert blocked.json()["code"] == "BUDGET_EXCEEDED"


@pytest.mark.asyncio
async def test_every_tool_publishes_an_output_schema():
    tools = {t.name: t for t in await mcp.list_tools()}
    assert set(tools) == set(list_tool_names())
    for name, tool in tools.items():
        assert tool.output_schema and tool.output_schema.get("properties"), name


@pytest.mark.asyncio
async def test_same_session_id_is_separate_for_each_user(db_session):
    a = await create_user(db_session, email="a@test.com", password="password123", diet="veg")
    b = await create_user(db_session, email="b@test.com", password="password123", diet="veg")
    await db_session.commit()

    first = await run_genie_turn(user_id=a.id, message="Order masala dosa", session_id="shared")
    assert first["pending_confirmation_id"]

    other = await run_genie_turn(user_id=b.id, message="yes", session_id="shared")
    assert other["pending_confirmation_id"] is None
    assert other["last_order_id"] is None
    assert len(other["messages"]) == 2

    again = await run_genie_turn(user_id=a.id, message="yes", session_id="shared")
    assert again["stage"] == "ordered"


def test_next_opening():
    late = datetime(2026, 12, 26, 23, 40, tzinfo=IST)
    hours = {"opens_at": "10:00", "closes_at": "23:00"}
    assert next_opening(is_open_flag=True, **hours, at_time=late) == datetime(2026, 12, 27, 10, 0, tzinfo=IST)
    assert next_opening(is_open_flag=True, **hours, at_time=late.replace(hour=8)).day == 26
    assert next_opening(is_open_flag=True, **hours, at_time=late.replace(hour=12)) is None
    assert next_opening(is_open_flag=False, **hours, at_time=late) is None
