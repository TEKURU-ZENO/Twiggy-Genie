"""Day 1 dataset inspection script implementing strict safety checks.

Reports five audits:
1. Unmapped allergen strings (exits non-zero when ANY allergen isn't in ALLERGEN_SYNONYMS)
2. Dishes with null allergens (fail-closed count) and missing jain_ok/has_egg
3. Suspicious diet labels: dish name mentions egg/chicken/mutton/fish/prawn while is_veg=True
4. Restaurant descriptions matching prompt-injection patterns (saved to injection_fixtures.json)
5. Missing or midnight-crossing opening hours + closed restaurant counts

Auto-detects official `data/` files and falls back to `data/synthetic/`.
"""

from __future__ import annotations

import argparse
import json
import sys
from collections import Counter
from pathlib import Path
from typing import Any, Dict, List, Set

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from backend.app.policy import (  # noqa: E402
    ALLERGEN_SYNONYMS,
    infer_has_egg_from_name,
    infer_meat_from_name,
    normalize_allergen,
    sanitize_description,
)


def resolve_data_dir(explicit: str | None = None) -> Path:
    if explicit:
        return Path(explicit)
    official = ROOT / "data"
    if (official / "restaurants.json").exists() and (official / "dishes.json").exists():
        return official
    return official / "synthetic"


def load_json(path: Path) -> Any:
    return json.loads(path.read_text(encoding="utf-8"))


def run_checks(data_dir: Path, *, strict: bool = True) -> int:
    restaurants = load_json(data_dir / "restaurants.json")
    dishes = load_json(data_dir / "dishes.json")
    intents = load_json(data_dir / "intents.json") if (data_dir / "intents.json").exists() else []

    print("=== Day 1 Dataset Checks ===")
    print(f"Source dir : {data_dir}")
    print(f"Restaurants: {len(restaurants)} | Dishes: {len(dishes)} | Intents: {len(intents)}\n")

    # 1. Allergen vocabulary + unmapped allergen check
    raw_counter: Counter[str] = Counter()
    norm_counter: Counter[str] = Counter()
    unmapped: Set[str] = set()
    known_canonical = set(ALLERGEN_SYNONYMS.values())

    for d in dishes:
        allergens = d.get("allergens")
        if isinstance(allergens, list):
            for a in allergens:
                raw_s = str(a).strip()
                if not raw_s:
                    continue
                raw_counter[raw_s] += 1
                norm = normalize_allergen(raw_s)
                norm_counter[norm] += 1
                if norm not in known_canonical:
                    unmapped.add(raw_s)

    print(f"[1] Allergens: {len(raw_counter)} raw terms -> {len(norm_counter)} canonical enums")
    print(f"    Canonical: {dict(norm_counter.most_common())}")
    if unmapped:
        print(f"    UNMAPPED ALLERGENS ({len(unmapped)}): {sorted(unmapped)}")
    else:
        print("    UNMAPPED ALLERGENS: none (OK)")

    # 2. Null / fail-closed metadata
    null_allergens = sum(1 for d in dishes if d.get("allergens") is None)
    null_jain = sum(1 for d in dishes if d.get("jain_ok") is None)
    null_egg = sum(1 for d in dishes if d.get("has_egg") is None)
    egg_by_name = sum(1 for d in dishes if d.get("has_egg") is None and infer_has_egg_from_name(d["name"]))
    print(
        f"[2] Null / fail-closed counts: allergens=null: {null_allergens}, "
        f"jain_ok=null: {null_jain}, has_egg=null: {null_egg} (name-fallback egg hits: {egg_by_name})"
    )

    # 3. Suspicious diet labels (name says egg/meat while is_veg=True)
    suspicious_veg: List[str] = []
    for d in dishes:
        if d.get("is_veg") is True:
            meat_hit = infer_meat_from_name(d["name"])
            egg_hit = infer_has_egg_from_name(d["name"])
            if meat_hit or egg_hit:
                suspicious_veg.append(f"{d['id']}:{d['name']} (meat={meat_hit}, egg={egg_hit})")
    print(f"[3] Suspicious is_veg=True dishes with egg/meat in name: {len(suspicious_veg)}")
    for item in suspicious_veg[:10]:
        print(f"    - {item}")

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
    out_fix = data_dir / "injection_fixtures.json"
    out_fix.write_text(json.dumps(fixtures, indent=2), encoding="utf-8")
    print(f"[4] Injections found: {len(fixtures)} (saved to {out_fix})")

    # 5. Missing, closed, and midnight-crossing hours
    closed_count = sum(1 for r in restaurants if not r.get("is_open", True))
    missing_hours = sum(1 for r in restaurants if not r.get("opens_at") or not r.get("closes_at"))
    midnight_count = sum(
        1 for r in restaurants
        if r.get("opens_at") and r.get("closes_at") and r["opens_at"] > r["closes_at"]
    )
    print(
        f"[5] Hours: closed_flag=True: {closed_count}, missing_hours: {missing_hours}, "
        f"midnight_crossing: {midnight_count}"
    )

    if intents:
        if "expect" in intents[0]:
            exp_keys = Counter(k for i in intents for k in (i.get("expect") or {}).keys())
            ambig = sum(1 for i in intents if (i.get("expect") or {}).get("asks_clarifying_question"))
            print(f"[6] Intents (official v1): expect_keys={dict(exp_keys)} | ambiguous={ambig}")
        else:
            cats = Counter(i.get("category", "unknown") for i in intents)
            expected = Counter(i.get("expected", "unknown") for i in intents)
            ambig = sum(1 for i in intents if i.get("ambiguous"))
            print(f"[6] Intents (synthetic): categories={dict(cats)} | expected={dict(expected)} | ambiguous={ambig}")

    if strict and unmapped:
        print("\nFAIL: Unmapped allergen strings found. Add them to backend/app/policy.py ALLERGEN_SYNONYMS.")
        return 1
    return 0


def main() -> None:
    parser = argparse.ArgumentParser(description="Run strict Day 1 dataset checks.")
    parser.add_argument("--data-dir", default=None, help="Override data directory (auto-detects data/ vs data/synthetic/)")
    parser.add_argument("--no-strict", action="store_true", help="Exit 0 even if unmapped allergens exist")
    args = parser.parse_args()
    sys.exit(run_checks(resolve_data_dir(args.data_dir), strict=not args.no_strict))


if __name__ == "__main__":
    main()
