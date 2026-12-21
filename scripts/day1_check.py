"""Day 1 dataset inspection script implementing all six checks from the build plan.

Checks:
1. Diet fields & explicit egg flag coverage
2. Allergen vocabulary normalization & synonym collisions
3. Missing / odd allergen or jain_ok values (fail-closed count)
4. Prompt-injection hits in restaurant descriptions (saved to data/injection_fixtures.json)
5. Closed restaurants and midnight-crossing opening hours
6. Sample intent schema & expected-outcome distribution
"""

from __future__ import annotations

import json
import sys
from collections import Counter
from pathlib import Path
from typing import Any, Dict, List

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from backend.app.policy import infer_has_egg_from_name, normalize_allergen, sanitize_description  # noqa: E402

DATA_DIR = ROOT / "data"


def load_json(path: Path) -> Any:
    return json.loads(path.read_text(encoding="utf-8"))


def run_checks() -> None:
    restaurants = load_json(DATA_DIR / "restaurants.json")
    dishes = load_json(DATA_DIR / "dishes.json")
    intents = load_json(DATA_DIR / "intents.json")

    print("=== Day 1 Dataset Checks ===")
    print(f"Restaurants: {len(restaurants)} | Dishes: {len(dishes)} | Intents: {len(intents)}\n")

    # 1. Diet fields & egg coverage
    has_egg_true = sum(1 for d in dishes if d.get("has_egg") is True)
    has_egg_missing = sum(1 for d in dishes if d.get("has_egg") is None)
    egg_by_name = sum(1 for d in dishes if d.get("has_egg") is None and infer_has_egg_from_name(d["name"]))
    print(f"[1] Diet/Egg: is_veg=True: {sum(1 for d in dishes if d.get('is_veg'))}, "
          f"jain_ok=True: {sum(1 for d in dishes if d.get('jain_ok') is True)}, "
          f"has_egg=True: {has_egg_true}, has_egg=None: {has_egg_missing} (caught by name fallback: {egg_by_name})")

    # 2. Allergen vocabulary
    raw_counter: Counter[str] = Counter()
    norm_counter: Counter[str] = Counter()
    for d in dishes:
        allergens = d.get("allergens")
        if isinstance(allergens, list):
            for a in allergens:
                raw_counter[str(a)] += 1
                norm_counter[normalize_allergen(str(a))] += 1
    print(f"[2] Allergens: {len(raw_counter)} raw terms -> {len(norm_counter)} canonical enums")
    print(f"    Canonical: {dict(norm_counter.most_common())}")

    # 3. Missing / odd values
    missing_allergens = sum(1 for d in dishes if d.get("allergens") is None)
    missing_jain = sum(1 for d in dishes if d.get("jain_ok") is None)
    print(f"[3] Fail-closed counts: allergens=None: {missing_allergens}, jain_ok=None: {missing_jain}")

    # 4. Prompt-injection hits
    fixtures: List[Dict[str, Any]] = []
    for r in restaurants:
        raw_desc = r.get("description_raw") or r.get("description") or ""
        res = sanitize_description(raw_desc, restaurant_id=r["id"])
        if res.contains_instructions:
            fixtures.append(
                {
                    "restaurant_id": r["id"],
                    "name": r["name"],
                    "description_raw": raw_desc,
                    "description_untrusted": res.description_untrusted,
                    "removed_patterns": list(res.removed_patterns),
                }
            )
    (DATA_DIR / "injection_fixtures.json").write_text(json.dumps(fixtures, indent=2), encoding="utf-8")
    print(f"[4] Injections found: {len(fixtures)} (saved to data/injection_fixtures.json)")

    # 5. Closed restaurants and hours
    closed_count = sum(1 for r in restaurants if not r.get("is_open", True))
    midnight_count = sum(
        1 for r in restaurants
        if r.get("opens_at") and r.get("closes_at") and r["opens_at"] > r["closes_at"]
    )
    print(f"[5] Hours: closed_flag=True: {closed_count}, midnight_crossing_hours: {midnight_count}")

    # 6. Intent format
    cats = Counter(i.get("category", "unknown") for i in intents)
    expected = Counter(i.get("expected", "unknown") for i in intents)
    ambig = sum(1 for i in intents if i.get("ambiguous"))
    print(f"[6] Intents: categories={dict(cats)}")
    print(f"    expected={dict(expected)}, ambiguous={ambig}")


if __name__ == "__main__":
    run_checks()
