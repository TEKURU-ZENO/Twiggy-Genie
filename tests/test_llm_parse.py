"""Tests for LLM structured TurnParse, keyword fallback, and code-level safety gates."""

from __future__ import annotations

from typing import Any

import pytest
from langchain_core.messages import AIMessage

from backend.app.agent import TurnParse, parse_turn, post_check_turn_parse, run_genie_turn
from backend.app.auth import create_user


class _FakeStructuredRunner:
    def __init__(self, result: Any = None, exc: Exception | None = None) -> None:
        self._result = result
        self._exc = exc

    async def ainvoke(self, _prompt: Any) -> Any:
        if self._exc is not None:
            raise self._exc
        return self._result


class _FakeChatModel:
    def __init__(self, result: Any = None, exc: Exception | None = None) -> None:
        self._result = result
        self._exc = exc

    def with_structured_output(self, _schema: Any, include_raw: bool = False) -> _FakeStructuredRunner:
        return _FakeStructuredRunner(result=self._result, exc=self._exc)


@pytest.mark.asyncio
async def test_llm_structured_result_and_usage_captured():
    fake_raw = AIMessage(
        content="{}",
        usage_metadata={"input_tokens": 120, "output_tokens": 28, "total_tokens": 148},
    )
    fake_parsed = TurnParse(
        intent="new_request",
        query="masala dosa",
        cuisine="south indian",
        max_price_paise=25000,
        qty=2,
        extra_allergens=["groundnut", "made_up_bogus_allergen"],
    )
    fake_model = _FakeChatModel(result={"parsed": fake_parsed, "raw": fake_raw})

    parsed, parser_used, usage = await parse_turn(
        "do plate masala dosa under 250 no groundnut",
        "browse",
        model_override=fake_model,
    )
    assert parser_used == "llm"
    assert usage == {"input_tokens": 120, "output_tokens": 28}
    assert parsed.query == "masala dosa"
    assert parsed.qty == 2
    assert parsed.extra_allergens == ["peanut"]  # normalized + bogus dropped!


@pytest.mark.asyncio
async def test_llm_exception_falls_back_to_keywords():
    fake_model = _FakeChatModel(exc=TimeoutError("provider timed out"))
    parsed, parser_used, usage = await parse_turn(
        "do plate masala dosa under 250",
        "browse",
        model_override=fake_model,
    )
    assert parser_used == "fallback"
    assert usage == {"input_tokens": 0, "output_tokens": 0}
    assert parsed.qty == 2
    assert parsed.max_price_paise == 25000


def test_post_check_clamps_qty_and_blocks_hallucinated_confirm():
    # LLM tries to inject qty=99 and hallucinate intent="confirm" outside awaiting_confirm
    spoofed = TurnParse(intent="confirm", qty=99, extra_allergens=["moongphali", "kryptonite"])
    checked = post_check_turn_parse(spoofed, raw_text="add masala dosa", current_stage="browse")
    assert checked.intent != "confirm"
    assert checked.qty == 20
    assert checked.extra_allergens == ["peanut"]

    # Even inside awaiting_confirm, ambiguous text cannot be turned into confirm by LLM alone
    checked_ambig = post_check_turn_parse(
        TurnParse(intent="confirm"),
        raw_text="tell me what allergens are in this",
        current_stage="awaiting_confirm",
    )
    assert checked_ambig.intent != "confirm"


@pytest.mark.asyncio
async def test_llm_confirm_outside_awaiting_never_places_order(db_session):
    user = await create_user(db_session, email="llm_gate@test.com", password="password123", diet="veg")
    await db_session.commit()

    # Fake LLM aggressively returns intent="confirm" on the very first message
    evil_model = _FakeChatModel(result=TurnParse(intent="confirm", query="masala dosa"))
    state = await run_genie_turn(
        user_id=user.id,
        message="Order masala dosa",
        session_id="s_llm_evil",
        model_override=evil_model,
        reset_session=True,
    )
    assert state["parser_used"] == "llm"
    assert state["last_order_id"] is None
    assert state["stage"] in ("browse", "awaiting_confirm")
