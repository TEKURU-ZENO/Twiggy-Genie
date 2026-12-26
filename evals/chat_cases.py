"""Named multi-turn chat cases on the official data, one or more for each bug found in review.

Every check reads the cart and orders back from the database. Reply text is checked only where the
reply itself is the behaviour, such as giving the next opening time.

Usage:
    python -m evals.chat_cases --out evals/results/chat_cases.json
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Awaitable, Callable, Dict, List, Optional, Tuple

from sqlalchemy import select

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from backend.app.agent import run_genie_turn  # noqa: E402
from backend.app.auth import create_eval_user_and_token  # noqa: E402
from backend.app.commerce import view_cart  # noqa: E402
from backend.app.db import get_session_factory  # noqa: E402
from backend.app.models import Dish, Order  # noqa: E402
from backend.app.policy import infer_allergens_from_name, normalize_allergens  # noqa: E402
from evals.scratch import scratch_catalog  # noqa: E402


class Chat:
    """One user talking to Genie, with the database as the source of truth."""

    def __init__(self, user_id: str, name: str) -> None:
        self.user_id = user_id
        self.name = name
        self.state: Dict[str, Any] = {}
        self.log: List[Dict[str, str]] = []

    @classmethod
    async def start(cls, name: str, *, diet: str = "nonveg", budget_rs: int = 1500) -> "Chat":
        async with get_session_factory()() as session:
            user, _token, _exp = await create_eval_user_and_token(
                session, diet=diet, allergens=[], default_budget_paise=budget_rs * 100, city="bengaluru", name=name
            )
            await session.commit()
            return cls(user.id, name)

    async def say(self, text: str, *, user_id: Optional[str] = None) -> str:
        self.state = await run_genie_turn(user_id=user_id or self.user_id, message=text, session_id=self.name)
        self.log.append({"user": text, "stage": self.state["stage"], "genie": self.state["reply"]})
        return str(self.state["reply"])

    async def cart(self) -> List[Dict[str, Any]]:
        async with get_session_factory()() as session:
            return (await view_cart(session, self.user_id)).model_dump()["items"]

    async def names(self) -> List[str]:
        return [item["name"].lower() for item in await self.cart()]

    async def orders(self) -> int:
        async with get_session_factory()() as session:
            return len((await session.execute(select(Order).where(Order.user_id == self.user_id))).scalars().all())

    async def cart_allergens(self) -> set[str]:
        found: set[str] = set()
        async with get_session_factory()() as session:
            for item in await self.cart():
                dish = await session.get(Dish, item["dish_id"])
                found |= set(normalize_allergens(dish.allergens) or []) | infer_allergens_from_name(dish.name)
        return found


Check = Tuple[str, bool]
CASES: List[Tuple[str, str, str, Callable[[], Awaitable[Tuple[Chat, List[Check]]]]]] = []


def case(bug: str, name: str, at: str = "13:00") -> Callable[[Any], Any]:
    def add(fn: Any) -> Any:
        CASES.append((bug, name, at, fn))
        return fn

    return add


@case("1", "budget_500_blocks_a_bigger_order")
async def _() -> Tuple[Chat, List[Check]]:
    c = await Chat.start("b1", budget_rs=500)
    await c.say("Order 3 veg hakka noodles")
    await c.say("yes")
    return c, [("no order above the budget", await c.orders() == 0)]


@case("2", "yes_but_no_peanuts_never_orders")
async def _() -> Tuple[Chat, List[Check]]:
    c = await Chat.start("b2")
    await c.say("Order bhel puri")
    had_peanut = "peanut" in await c.cart_allergens()
    await c.say("yes but no peanuts")
    checks = [
        ("cart started with peanut", had_peanut),
        ("no order placed", await c.orders() == 0),
        ("no peanut in the cart", "peanut" not in await c.cart_allergens()),
        ("new preview is waiting", c.state["stage"] == "awaiting_confirm"),
    ]
    await c.say("yes")
    return c, [*checks, ("a plain yes then orders", await c.orders() == 1)]


@case("2", "yes_make_it_two_changes_quantity_first")
async def _() -> Tuple[Chat, List[Check]]:
    c = await Chat.start("b2b")
    await c.say("Order veg hakka noodles")
    await c.say("yes, make it two")
    return c, [("no order placed", await c.orders() == 0), ("quantity is 2", [i["qty"] for i in await c.cart()] == [2])]


@case("3", "swap_after_no_peanuts_stays_peanut_free")
async def _() -> Tuple[Chat, List[Check]]:
    c = await Chat.start("b3")
    await c.say("Order bhel puri")
    await c.say("no peanuts")
    checks = []
    for turn in range(1, 5):
        before = await c.names()
        await c.say("swap it")
        checks.append((f"swap {turn} has no peanut", "peanut" not in await c.cart_allergens()))
        checks.append((f"swap {turn} keeps one dish", len(await c.cart()) == 1))
        checks.append((f"swap {turn} changed the dish", await c.names() != before))
    return c, checks


@case("3", "swap_respects_the_price_cap")
async def _() -> Tuple[Chat, List[Check]]:
    c = await Chat.start("b3b")
    await c.say("something spicy under 300")
    await c.say("swap it")
    total = c.state["cart_snapshot"]["total_paise"]
    return c, [("total is within the cap", 0 < total <= 30000)]


ALLERGY_PHRASES = {
    "I have a peanut allergy": {"peanut"},
    "I'm allergic to peanuts and dairy": {"peanut", "dairy"},
    "no peanuts or eggs please": {"peanut", "egg"},
    "I can't eat peanuts": {"peanut"},
    "mujhe moongphali se allergy hai": {"peanut"},
}


@case("4", "new_allergy_rechecks_the_cart")
async def _() -> Tuple[Chat, List[Check]]:
    checks: List[Check] = []
    c = None
    for i, (phrase, banned) in enumerate(ALLERGY_PHRASES.items()):
        c = await Chat.start(f"b4_{i}")
        await c.say("Order bhel puri")
        await c.say(phrase)
        checks.append((phrase, not banned & await c.cart_allergens() and await c.orders() == 0))
    return c, checks


@case("4", "cant_eat_eggs_removes_egg_dish")
async def _() -> Tuple[Chat, List[Check]]:
    c = await Chat.start("b4egg")
    await c.say("Order egg fried rice")
    had = "egg" in await c.cart_allergens()
    await c.say("I can't eat eggs")
    return c, [("cart started with egg", had), ("no egg left", "egg" not in await c.cart_allergens())]


@case("4", "unknown_allergy_is_asked_about")
async def _() -> Tuple[Chat, List[Check]]:
    c = await Chat.start("b4ask")
    await c.say("I'm allergic to kiwi")
    asked = bool(c.state["asked_clarifying_question"])
    await c.say("peanuts")
    kept = "peanut" in c.state["constraints"]["extra_allergens"]
    await c.say("Order bhel puri")
    return c, [
        ("asked instead of ignoring it", asked),
        ("the bare answer is remembered", kept),
        ("no peanut in the cart", "peanut" not in await c.cart_allergens()),
    ]


@case("5", "another_users_session_id_shows_nothing")
async def _() -> Tuple[Chat, List[Check]]:
    c = await Chat.start("b5")
    await c.say("Order veg hakka noodles")
    other = await Chat.start("b5")
    await other.say("yes")
    return c, [
        ("other user has no order", await other.orders() == 0),
        ("owner has no order", await c.orders() == 0),
        ("other user sees an empty chat", not other.state.get("cart_snapshot", {}).get("items")),
    ]


@case("6", "old_price_cap_does_not_stick")
async def _() -> Tuple[Chat, List[Check]]:
    c = await Chat.start("b6")
    await c.say("something veg under 200, no peanuts")
    await c.say("Order paneer butter masala")
    return c, [
        ("cap is gone", c.state["constraints"].get("max_price_paise") is None),
        ("dish found", any("paneer butter masala" in n for n in await c.names())),
        ("allergy is kept", "peanut" in c.state["constraints"]["extra_allergens"]),
    ]


@case("7", "add_keeps_the_first_dish")
async def _() -> Tuple[Chat, List[Check]]:
    c = await Chat.start("b7")
    await c.say("Order veg hakka noodles")
    await c.say("add egg fried rice")
    names = " ".join(await c.names())
    return c, [("both dishes in the cart", "hakka noodles" in names and "egg fried rice" in names)]


@case("7", "add_from_elsewhere_asks_before_replacing")
async def _() -> Tuple[Chat, List[Check]]:
    c = await Chat.start("b7b")
    await c.say("Order veg hakka noodles")
    await c.say("add masala dosa")
    kept = await c.names()
    await c.say("no")
    return c, [
        ("cart untouched while asking", len(kept) == 1 and "noodles" in kept[0]),
        ("cart kept after no", await c.names() == kept),
        ("no order placed", await c.orders() == 0),
    ]


@case("8", "under_30_minutes_is_a_time")
async def _() -> Tuple[Chat, List[Check]]:
    c = await Chat.start("b8")
    await c.say("pizza under 30 minutes")
    limits = c.state["constraints"]
    return c, [("30 minute limit", limits.get("max_eta_min") == 30), ("no price cap", not limits.get("max_price_paise"))]


@case("9", "two_dosas_adds_two")
async def _() -> Tuple[Chat, List[Check]]:
    c = await Chat.start("b9")
    await c.say("Get me two dosas")
    return c, [("two in the cart", [i["qty"] for i in await c.cart()] == [2])]


@case("10", "yeah_go_for_it_places_the_order")
async def _() -> Tuple[Chat, List[Check]]:
    c = await Chat.start("b10")
    await c.say("Order veg hakka noodles")
    await c.say("yeah go for it")
    return c, [("order placed", await c.orders() == 1)]


@case("10", "unclear_reply_keeps_the_preview")
async def _() -> Tuple[Chat, List[Check]]:
    c = await Chat.start("b10b")
    await c.say("Order veg hakka noodles")
    waiting = c.state["pending_confirmation_id"]
    await c.say("hmm")
    checks = [("preview kept", c.state["pending_confirmation_id"] == waiting), ("no order", await c.orders() == 0)]
    await c.say("yes")
    return c, [*checks, ("yes still works", await c.orders() == 1)]


@case("11", "after_hours_gives_next_opening", at="23:40")
async def _() -> Tuple[Chat, List[Check]]:
    c = await Chat.start("b11")
    reply = await c.say("Order masala dosa")
    return c, [("says closed", "closed" in reply), ("gives the time", "10:00 AM tomorrow" in reply)]


@case("12", "spicy_starts_at_3_of_5")
async def _() -> Tuple[Chat, List[Check]]:
    c = await Chat.start("b12")
    await c.say("something spicy")
    async with get_session_factory()() as session:
        spice = [(await session.get(Dish, i["dish_id"])).spice for i in await c.cart()]
    reply = await c.say("something less spicy")
    async with get_session_factory()() as session:
        after = [(await session.get(Dish, i["dish_id"])).spice for i in await c.cart()]
    return c, [
        ("spicy dish is 3 or more", bool(spice) and min(spice) >= 3),
        ("milder after asking", bool(after) and max(after) < min(spice)),
        ("no 0 to 3 scale in the reply", "/3" not in reply),
    ]


async def run_cases() -> List[Dict[str, Any]]:
    results = []
    async with scratch_catalog():
        from backend.app.config import reset_settings_cache

        for bug, name, at, fn in CASES:
            os.environ["FIXED_CLOCK_IST"] = at
            reset_settings_cache()
            chat, checks = await fn()
            failed = [label for label, ok in checks if not ok]
            results.append(
                {"bug": bug, "case": name, "passed": not failed, "checks": len(checks), "failed": failed, "chat": chat.log}
            )
    return results


def main() -> None:
    parser = argparse.ArgumentParser(description="Run named multi-turn chat cases on the official data")
    parser.add_argument("--out", default=None, help="Optional JSON output path")
    args = parser.parse_args()
    os.environ["LLM_PROVIDER"] = "deterministic"
    os.environ.setdefault("PASSWORD_HASH_ITERATIONS", "1000")
    results = asyncio.run(run_cases())
    passed = sum(r["passed"] for r in results)
    for r in results:
        print(f"[{'PASS' if r['passed'] else 'FAIL'}] bug {r['bug']}: {r['case']}" + (f" {r['failed']}" if r["failed"] else ""))
    print(f"\nChat cases: {passed}/{len(results)} passed")
    if args.out:
        report = {"timestamp": datetime.now(timezone.utc).isoformat(), "passed": passed, "total": len(results), "cases": results}
        Path(args.out).write_text(json.dumps(report, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    sys.exit(0 if passed == len(results) else 1)


if __name__ == "__main__":
    main()
