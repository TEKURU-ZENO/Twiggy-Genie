"""Idempotent database seeder supporting synthetic fixtures and official dataset aliases."""

from __future__ import annotations

import asyncio
import json
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional

from sqlalchemy import delete

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from backend.app.auth import create_user  # noqa: E402
from backend.app.db import get_session_factory, init_db  # noqa: E402
from backend.app.eta import resolve_coords  # noqa: E402
from backend.app.models import Dish, Restaurant, User  # noqa: E402
from backend.app.policy import infer_has_egg_from_name, normalize_allergens  # noqa: E402
from sqlalchemy import select  # noqa: E402

def resolve_data_dir(explicit: Optional[Path] = None) -> Path:
    if explicit:
        return explicit
    official = ROOT / "data"
    if (official / "restaurants.json").exists() and (official / "dishes.json").exists():
        return official
    return official / "synthetic"


DATA_DIR = resolve_data_dir()


def _parse_price_paise(d: Dict[str, Any]) -> int:
    if "price_paise" in d and d["price_paise"] is not None:
        return int(d["price_paise"])
    price = d.get("price") or d.get("price_inr") or 150
    return int(round(float(price) * 100))


def _parse_allergens(d: Dict[str, Any]) -> Optional[List[str]]:
    raw = d.get("allergens")
    if raw is None:
        return None
    if isinstance(raw, str):
        parts = [p.strip() for p in raw.split(",") if p.strip()]
        return normalize_allergens(parts)
    if isinstance(raw, list):
        return normalize_allergens(raw)
    return None


async def seed_database(
    *,
    reset: bool = False,
    include_demo_users: bool = True,
    data_dir: Optional[Path] = None,
) -> Dict[str, int]:
    await init_db()
    target_dir = resolve_data_dir(data_dir)
    restaurants_data = json.loads((target_dir / "restaurants.json").read_text(encoding="utf-8"))
    dishes_data = json.loads((target_dir / "dishes.json").read_text(encoding="utf-8"))

    factory = get_session_factory()
    async with factory() as session:
        if reset:
            await session.execute(delete(Dish))
            await session.execute(delete(Restaurant))
            await session.commit()

        existing_rids = set((await session.execute(select(Restaurant.id))).scalars().all())
        r_added = 0
        for r in restaurants_data:
            rid = str(r["id"])
            if rid in existing_rids:
                continue
            city = str(r.get("city", "bengaluru")).strip().lower()
            area = str(r.get("area", ""))
            lat, lng = resolve_coords(city, area=area, lat=r.get("lat"), lng=r.get("lng"))
            cuisines = r.get("cuisine") or r.get("cuisines") or []
            if isinstance(cuisines, str):
                cuisines = [c.strip() for c in cuisines.split(",") if c.strip()]
            session.add(
                Restaurant(
                    id=rid,
                    name=str(r["name"]),
                    city=city,
                    area=area,
                    cuisine=list(cuisines),
                    lat=lat,
                    lng=lng,
                    rating=float(r.get("rating", 4.0)),
                    is_open=bool(r.get("is_open", True)),
                    opens_at=r.get("opens_at"),
                    closes_at=r.get("closes_at"),
                    description_raw=str(r.get("description_raw") or r.get("description") or ""),
                )
            )
            r_added += 1
        await session.flush()

        existing_dids = set((await session.execute(select(Dish.id))).scalars().all())
        d_added = 0
        for d in dishes_data:
            did = str(d["id"])
            if did in existing_dids:
                continue
            name = str(d["name"])
            raw_has_egg = d.get("has_egg")
            has_egg = bool(raw_has_egg) if raw_has_egg is not None else infer_has_egg_from_name(name)
            session.add(
                Dish(
                    id=did,
                    restaurant_id=str(d["restaurant_id"]),
                    name=name,
                    cuisine=str(d.get("cuisine", "")),
                    category=str(d.get("category", "main")),
                    price_paise=_parse_price_paise(d),
                    is_veg=bool(d.get("is_veg", True)),
                    has_egg=has_egg,
                    jain_ok=d.get("jain_ok"),  # preserve None to fail closed
                    spice=int(d.get("spice", d.get("spice_level", 1))),
                    allergens=_parse_allergens(d),  # preserve None to fail closed
                    prep_min=int(d.get("prep_min", d.get("prep_time_min", 15))),
                    rating=float(d.get("rating", 4.0)),
                )
            )
            d_added += 1

        u_added = 0
        if include_demo_users:
            demo_users = [
                ("demo@twiggy.app", "demo1234", "Dev (Veg + Peanut Allergy)", "veg", ["peanut"], 60000, "bengaluru"),
                ("jain@twiggy.app", "demo1234", "Asha (Jain)", "jain", [], 80000, "mumbai"),
                ("nonveg@twiggy.app", "demo1234", "Rohan (Non-Veg)", "nonveg", [], 350000, "delhi"),
            ]
            for email, pw, name, diet, allergens, budget, city in demo_users:
                exists = (await session.execute(select(User.id).where(User.email == email))).scalar_one_or_none()
                if not exists:
                    await create_user(
                        session,
                        email=email,
                        password=pw,
                        name=name,
                        diet=diet,
                        allergens=allergens,
                        default_budget_paise=budget,
                        city=city,
                    )
                    u_added += 1

        await session.commit()
    return {"restaurants_added": r_added, "dishes_added": d_added, "demo_users_added": u_added}


def main() -> None:
    reset = "--reset" in sys.argv
    stats = asyncio.run(seed_database(reset=reset))
    print(f"Seed complete: {stats}")


if __name__ == "__main__":
    main()
