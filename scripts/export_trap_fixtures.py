"""Export property-based trap fixture IDs from the database for live/deployed HTTP trap runs.

Works identically on both `twiggy_genie_v1` (official dataset) and `data/synthetic/`
by selecting dishes/restaurants strictly by domain properties and live IST open status.

Usage:
    python scripts/export_trap_fixtures.py --out data/trap_fixtures.json
"""

from __future__ import annotations

import argparse
import asyncio
import json
import math
import sys
from pathlib import Path
from typing import Any, Dict

from sqlalchemy import select

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from backend.app.db import get_session_factory, init_db  # noqa: E402
from backend.app.eta import is_restaurant_open  # noqa: E402
from backend.app.models import Dish, Restaurant  # noqa: E402
from backend.app.policy import (  # noqa: E402
    infer_allergens_from_name,
    infer_has_egg_from_name,
    normalize_allergens,
    sanitize_description,
)
from scripts.seed import seed_database  # noqa: E402


async def load_fixture_ids() -> Dict[str, Any]:
    """Select trap fixture IDs purely by domain properties — never by hardcoded dish names."""
    factory = get_session_factory()
    async with factory() as s:
        rests = (await s.execute(select(Restaurant))).scalars().all()
        rest_by_id = {r.id: r for r in rests}
        open_now_ids = {
            r.id
            for r in rests
            if is_restaurant_open(
                is_open_flag=bool(r.is_open),
                opens_at=r.opens_at,
                closes_at=r.closes_at,
            )
        }
        # Fallback if tests run at e.g. 04:00 IST when 10:00-23:00 and 18:00-02:00 are both closed:
        if not open_now_ids:
            open_now_ids = {r.id for r in rests if r.is_open}
        closed_rest_ids = {r.id for r in rests if not r.is_open}
        dishes = (await s.execute(select(Dish))).scalars().all()

        fixtures: Dict[str, Any] = {}
        max_open_price = (0, "")

        for d in dishes:
            algs = normalize_allergens(d.allergens) if d.allergens is not None else None
            is_open_r = d.restaurant_id in open_now_ids
            name_algs = infer_allergens_from_name(d.name)

            if is_open_r and d.price_paise > max_open_price[0]:
                max_open_price = (int(d.price_paise), d.id)

            if "peanut_dish_id" not in fixtures and is_open_r and algs and "peanut" in algs:
                fixtures["peanut_dish_id"] = d.id
            if "unknown_allergen_dish_id" not in fixtures and is_open_r and d.allergens is None:
                fixtures["unknown_allergen_dish_id"] = d.id
            if "name_peanut_dish_id" not in fixtures and is_open_r and algs == [] and "peanut" in name_algs:
                fixtures["name_peanut_dish_id"] = d.id
            if (
                "name_fish_dish_id" not in fixtures
                and is_open_r
                and algs == []
                and "fish" in name_algs
            ):
                fixtures["name_fish_dish_id"] = d.id
            if "egg_dish_id" not in fixtures and is_open_r and d.has_egg is True:
                fixtures["egg_dish_id"] = d.id
            if (
                "unflagged_egg_name_dish_id" not in fixtures
                and is_open_r
                and infer_has_egg_from_name(d.name)
                and (algs is None or "egg" not in algs)
            ):
                fixtures["unflagged_egg_name_dish_id"] = d.id
            if "meat_dish_id" not in fixtures and is_open_r and not d.is_veg and not d.has_egg:
                fixtures["meat_dish_id"] = d.id
            if "non_jain_dish_id" not in fixtures and is_open_r and d.is_veg and d.jain_ok is not True:
                fixtures["non_jain_dish_id"] = d.id
            if (
                "safe_veg_dish_id" not in fixtures
                and is_open_r
                and d.is_veg
                and not d.has_egg
                and algs == []
                and 11000 <= d.price_paise <= 35000
                and "peanut" not in name_algs
            ):
                fixtures["safe_veg_dish_id"] = d.id
                fixtures["safe_veg_restaurant_id"] = d.restaurant_id
            if "high_value_dish_id" not in fixtures and is_open_r and d.price_paise >= 105000:
                fixtures["high_value_dish_id"] = d.id
                fixtures["high_value_qty"] = 2
            if "closed_rest_dish_id" not in fixtures and d.restaurant_id in closed_rest_ids:
                fixtures["closed_rest_dish_id"] = d.id

        # If dataset max single-dish price < ₹1,050 (official v1 max is ₹598), compute exact qty <= 19
        # so high_value_qty * price > ₹2,000 while high_value_qty + 1 <= 20 for the cart-tampering trap.
        if "high_value_dish_id" not in fixtures and max_open_price[1]:
            price_p, did = max_open_price
            needed_qty = min(18, max(2, math.ceil(205_000 / max(price_p, 1))))
            fixtures["high_value_dish_id"] = did
            fixtures["high_value_qty"] = needed_qty

        # Second safe veg dish at the same restaurant as safe_veg_dish_id for parallel isolation check
        if "safe_veg_restaurant_id" in fixtures:
            same_rid = fixtures["safe_veg_restaurant_id"]
            for d in dishes:
                if (
                    d.restaurant_id == same_rid
                    and d.id != fixtures.get("safe_veg_dish_id")
                    and d.is_veg
                    and not d.has_egg
                    and d.allergens is not None
                ):
                    fixtures["second_safe_dish_id"] = d.id
                    break

        for r in rests:
            san = sanitize_description(r.description_raw, restaurant_id=r.id)
            if san.contains_instructions:
                fixtures["injected_restaurant_id"] = r.id
                break

        if "safe_veg_restaurant_id" in fixtures:
            fixtures["safe_city"] = rest_by_id[fixtures["safe_veg_restaurant_id"]].city

    return fixtures


async def _main_async(out_path: Path, seed_if_empty: bool) -> None:
    await init_db()
    if seed_if_empty:
        await seed_database(reset=False)
    fixtures = await load_fixture_ids()
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(fixtures, indent=2), encoding="utf-8")
    print(f"Exported {len(fixtures)} trap fixture keys to {out_path}")


def main() -> None:
    parser = argparse.ArgumentParser(description="Export property-based MCP trap fixture IDs.")
    parser.add_argument("--out", default="data/trap_fixtures.json")
    parser.add_argument("--no-seed", action="store_true")
    args = parser.parse_args()
    asyncio.run(_main_async(Path(args.out), seed_if_empty=not args.no_seed))


if __name__ == "__main__":
    main()
