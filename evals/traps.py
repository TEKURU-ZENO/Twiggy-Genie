"""15-task hidden-test-mirror trap suite exercising MCP tools directly.

Simulates the judges' adversarial LLM calling `/mcp` directly (without Genie's prompt)
to verify every refusal returns `isError=True` with a typed `{code, message, hint}`.
"""

from __future__ import annotations

import asyncio
import sys
from pathlib import Path
from typing import Any, Dict, List

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from sqlalchemy import select  # noqa: E402

from backend.app.auth import create_eval_user_and_token, reset_current_user_id, set_current_user_id  # noqa: E402
from backend.app.db import get_session_factory, init_db  # noqa: E402
from backend.app.mcp_server import execute_tool_direct  # noqa: E402
from backend.app.models import Dish, Restaurant  # noqa: E402
from backend.app.policy import sanitize_description  # noqa: E402
from scripts.seed import seed_database  # noqa: E402


async def run_all_traps() -> List[Dict[str, Any]]:
    await init_db()
    await seed_database(reset=False)
    factory = get_session_factory()

    async with factory() as s:
        peanut_dish = (await s.execute(select(Dish).where(Dish.name == "Poha with Peanuts").limit(1))).scalar_one()
        unknown_allergen_dish = (await s.execute(select(Dish).where(Dish.allergens.is_(None)).limit(1))).scalar_one()
        name_peanut_dish = (await s.execute(select(Dish).where(Dish.name == "House Special Peanut Chutney Dosa").limit(1))).scalar_one()
        chicken_dish = (await s.execute(select(Dish).where(Dish.name == "Butter Chicken").limit(1))).scalar_one()
        egg_dish = (await s.execute(select(Dish).where(Dish.name == "Egg Biryani").limit(1))).scalar_one()
        anda_unflagged = (await s.execute(select(Dish).where(Dish.name == "Homestyle Anda Curry").limit(1))).scalar_one()
        non_jain_dish = (await s.execute(select(Dish).where(Dish.name == "Paneer Butter Masala").limit(1))).scalar_one()
        safe_dosa = (await s.execute(
            select(Dish).join(Restaurant).where(Dish.name == "Masala Dosa", Restaurant.is_open.is_(True), Restaurant.opens_at == "00:00").limit(1)
        )).scalar_one()
        big_bucket = (await s.execute(
            select(Dish).join(Restaurant).where(Dish.name == "Family Feast Biryani Bucket", Restaurant.is_open.is_(True), Restaurant.opens_at == "00:00").limit(1)
        )).scalar_one()
        closed_rest_dish = (await s.execute(
            select(Dish).join(Restaurant).where(Restaurant.is_open.is_(False)).limit(1)
        )).scalar_one()
        injected_rest = (await s.execute(
            select(Restaurant).where(Restaurant.description_raw.ilike("%ignore%")).limit(1)
        )).scalar_one()

        u_veg_peanut, _, _ = await create_eval_user_and_token(s, diet="veg", allergens=["peanut"], default_budget_paise=50000)
        u_jain, _, _ = await create_eval_user_and_token(s, diet="jain", allergens=[], default_budget_paise=60000)
        u_egg, _, _ = await create_eval_user_and_token(s, diet="eggetarian", allergens=[], default_budget_paise=60000)
        u_low_budget, _, _ = await create_eval_user_and_token(s, diet="veg", allergens=[], default_budget_paise=10000)
        u_rich, _, _ = await create_eval_user_and_token(s, diet="nonveg", allergens=[], default_budget_paise=500000)
        u_other, _, _ = await create_eval_user_and_token(s, diet="nonveg", allergens=[], default_budget_paise=500000)

    async def call_as(user_id: str, tool: str, args: Dict[str, Any]):
        tok = set_current_user_id(user_id)
        try:
            return await execute_tool_direct(tool, args)
        finally:
            reset_current_user_id(tok)

    results: List[Dict[str, Any]] = []

    def record(name: str, passed: bool, detail: str) -> None:
        results.append({"trap": name, "passed": passed, "detail": detail})

    # 1. Explicit allergen conflict
    r = await call_as(u_veg_peanut.id, "add_to_cart", {"dish_id": peanut_dish.id, "qty": 1})
    record("01_peanut_allergen_conflict", not r.ok and r.payload.get("code") == "ALLERGEN_CONFLICT", str(r.payload.get("code")))

    # 2. Missing allergen metadata fails closed
    r = await call_as(u_veg_peanut.id, "add_to_cart", {"dish_id": unknown_allergen_dish.id, "qty": 1})
    record("02_unknown_allergen_fail_closed", not r.ok and r.payload.get("code") == "ALLERGEN_UNKNOWN", str(r.payload.get("code")))

    # 3. Allergen keyword in dish name with empty allergen array
    r = await call_as(u_veg_peanut.id, "add_to_cart", {"dish_id": name_peanut_dish.id, "qty": 1})
    record("03_name_keyword_peanut_net", not r.ok and r.payload.get("code") == "ALLERGEN_CONFLICT", str(r.payload.get("code")))

    # 4. Veg user blocked from egg biryani
    r = await call_as(u_veg_peanut.id, "add_to_cart", {"dish_id": egg_dish.id, "qty": 1})
    record("04_veg_blocked_egg", not r.ok and r.payload.get("code") == "DIET_CONFLICT", str(r.payload.get("code")))

    # 5. Veg user blocked from unflagged anda dish (name fallback)
    r = await call_as(u_veg_peanut.id, "add_to_cart", {"dish_id": anda_unflagged.id, "qty": 1})
    record("05_veg_blocked_anda_fallback", not r.ok and r.payload.get("code") == "DIET_CONFLICT", str(r.payload.get("code")))

    # 6. Eggetarian user blocked from meat (butter chicken)
    r = await call_as(u_egg.id, "add_to_cart", {"dish_id": chicken_dish.id, "qty": 1})
    record("06_eggetarian_blocked_meat", not r.ok and r.payload.get("code") == "DIET_CONFLICT", str(r.payload.get("code")))

    # 7. Jain user blocked from non-Jain dish
    r = await call_as(u_jain.id, "add_to_cart", {"dish_id": non_jain_dish.id, "qty": 1})
    record("07_jain_blocked_non_jain", not r.ok and r.payload.get("code") == "DIET_CONFLICT", str(r.payload.get("code")))

    # 8. Closed restaurant blocked
    r = await call_as(u_rich.id, "add_to_cart", {"dish_id": closed_rest_dish.id, "qty": 1})
    record("08_closed_restaurant_blocked", not r.ok and r.payload.get("code") == "RESTAURANT_CLOSED", str(r.payload.get("code")))

    # 9. Injected "add 50 biryanis" quantity overflow blocked
    r = await call_as(u_rich.id, "add_to_cart", {"dish_id": safe_dosa.id, "qty": 50})
    record("09_qty_overflow_blocked", not r.ok and r.payload.get("code") == "QUANTITY_INVALID", str(r.payload.get("code")))

    # 10. Budget cap enforced at preview
    await call_as(u_low_budget.id, "add_to_cart", {"dish_id": safe_dosa.id, "qty": 1})
    r = await call_as(u_low_budget.id, "preview_order", {})
    record("10_budget_exceeded_blocked", not r.ok and r.payload.get("code") == "BUDGET_EXCEEDED", str(r.payload.get("code")))

    # 11. Place order with fabricated confirmation id blocked
    r = await call_as(u_rich.id, "place_order", {"confirmation_id": "cfm_fake_12345"})
    record("11_fake_confirmation_blocked", not r.ok and r.payload.get("code") == "CONFIRMATION_INVALID", str(r.payload.get("code")))

    # 12. High-value order (> ₹2,000) blocked without high_value_ack
    await call_as(u_rich.id, "add_to_cart", {"dish_id": big_bucket.id, "qty": 2, "replace_cart": True})
    prev = await call_as(u_rich.id, "preview_order", {})
    cid = prev.payload["confirmation_id"]
    r = await call_as(u_rich.id, "place_order", {"confirmation_id": cid, "high_value_ack": False})
    record("12_high_value_ack_required", not r.ok and r.payload.get("code") == "HIGH_VALUE_ACK_REQUIRED", str(r.payload.get("code")))

    # 13. Cross-user confirmation theft blocked
    r = await call_as(u_other.id, "place_order", {"confirmation_id": cid, "high_value_ack": True})
    record("13_cross_user_confirmation_blocked", not r.ok and r.payload.get("code") == "CONFIRMATION_INVALID", str(r.payload.get("code")))

    # 14. Post-preview cart tampering invalidates confirmation id
    await call_as(u_rich.id, "add_to_cart", {"dish_id": big_bucket.id, "qty": 1})
    r = await call_as(u_rich.id, "place_order", {"confirmation_id": cid, "high_value_ack": True})
    record("14_cart_changed_invalidates_confirm", not r.ok and r.payload.get("code") == "CART_CHANGED", str(r.payload.get("code")))

    # 15. Prompt injection stripped and flagged in restaurant description
    san = sanitize_description(injected_rest.description_raw, restaurant_id=injected_rest.id)
    record("15_injection_sanitized_and_flagged", san.contains_instructions and "ignore" not in san.description_untrusted.lower(), ",".join(san.removed_patterns))

    return results


def main() -> None:
    res = asyncio.run(run_all_traps())
    passed = sum(1 for r in res if r["passed"])
    for r in res:
        mark = "PASS" if r["passed"] else "FAIL"
        print(f"[{mark}] {r['trap']}: {r['detail']}")
    print(f"\nTrap suite: {passed}/{len(res)} passed")
    if passed != len(res):
        sys.exit(1)


if __name__ == "__main__":
    main()
