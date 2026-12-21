"""Official dataset importer: maps JSON or CSV files from data/raw/ to normalized data/*.json.

Design invariants:
- Converts rupee prices to integer paise ONCE at import time (`price_paise`).
- Preserves missing allergen lists as JSON `null` (never `[]`) so `ALLERGEN_UNKNOWN`
  always fails closed for allergic users.
- Preserves missing `jain_ok` as `null` (fails closed for Jain users).
- Derives `has_egg` as `null` when absent so `day1_check.py` and `seed.py` can report
  keyword-fallback coverage transparently.

Usage:
    python scripts/import_official.py --raw-dir data/raw --out-dir data
"""

from __future__ import annotations

import argparse
import csv
import json
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from backend.app.eta import resolve_coords  # noqa: E402


def _read_records(raw_dir: Path, stem_candidates: List[str]) -> List[Dict[str, Any]]:
    for stem in stem_candidates:
        jp = raw_dir / f"{stem}.json"
        if jp.exists():
            data = json.loads(jp.read_text(encoding="utf-8"))
            if isinstance(data, list):
                return data
            if isinstance(data, dict):
                for key in (stem, "items", "data", "records", "restaurants", "dishes", "intents"):
                    if key in data and isinstance(data[key], list):
                        return data[key]
        cp = raw_dir / f"{stem}.csv"
        if cp.exists():
            with cp.open("r", encoding="utf-8-sig", newline="") as fh:
                return list(csv.DictReader(fh))
    raise FileNotFoundError(f"Could not find any of {stem_candidates} (.json/.csv) in {raw_dir}")


def _to_bool(val: Any, default: Optional[bool] = None) -> Optional[bool]:
    if val is None or val == "":
        return default
    if isinstance(val, bool):
        return val
    s = str(val).strip().lower()
    if s in {"true", "1", "yes", "y", "veg", "open"}:
        return True
    if s in {"false", "0", "no", "n", "nonveg", "non-veg", "closed"}:
        return False
    return default


def _to_list_or_none(val: Any) -> Optional[List[str]]:
    """Return list of stripped strings, or None when field is missing/null/blank."""
    if val is None:
        return None
    if isinstance(val, list):
        return [str(x).strip() for x in val if str(x).strip()]
    s = str(val).strip()
    if s == "" or s.lower() in {"none", "null", "unknown", "n/a", "na"}:
        return None
    if s.startswith("["):
        try:
            parsed = json.loads(s)
            if isinstance(parsed, list):
                return [str(x).strip() for x in parsed if str(x).strip()]
        except json.JSONDecodeError:
            pass
    return [p.strip() for p in s.replace(";", ",").split(",") if p.strip()]


def _to_paise(row: Dict[str, Any]) -> int:
    if row.get("price_paise") not in (None, ""):
        return int(float(row["price_paise"]))
    for key in ("price", "price_inr", "price_rs", "amount"):
        if row.get(key) not in (None, ""):
            raw = str(row[key]).replace("₹", "").replace(",", "").strip()
            return int(round(float(raw) * 100))
    return 15_000


def _map_restaurant(r: Dict[str, Any], idx: int) -> Dict[str, Any]:
    rid = str(r.get("id") or r.get("restaurant_id") or f"rest_{idx:03d}")
    city = str(r.get("city") or "bengaluru").strip().lower()
    area = str(r.get("area") or r.get("locality") or r.get("neighborhood") or "").strip()
    raw_lat = r.get("lat") if r.get("lat") not in (None, "") else r.get("latitude")
    raw_lng = r.get("lng") if r.get("lng") not in (None, "") else r.get("longitude")
    lat, lng = resolve_coords(
        city,
        area=area or None,
        lat=float(raw_lat) if raw_lat not in (None, "") else None,
        lng=float(raw_lng) if raw_lng not in (None, "") else None,
    )
    cuisines = _to_list_or_none(r.get("cuisine") or r.get("cuisines")) or []
    is_open = _to_bool(r.get("is_open") if "is_open" in r else r.get("open"), default=True)
    if str(r.get("status", "")).strip().lower() == "closed":
        is_open = False
    return {
        "id": rid,
        "name": str(r.get("name") or r.get("restaurant_name") or rid).strip(),
        "city": city,
        "area": area,
        "cuisine": cuisines,
        "lat": round(lat, 6),
        "lng": round(lng, 6),
        "rating": round(float(r.get("rating") or 4.0), 1),
        "is_open": bool(is_open),
        "opens_at": str(r.get("opens_at") or r.get("open_time") or "").strip() or None,
        "closes_at": str(r.get("closes_at") or r.get("close_time") or "").strip() or None,
        "description_raw": str(r.get("description_raw") or r.get("description") or "").strip(),
    }


def _map_dish(d: Dict[str, Any], idx: int) -> Dict[str, Any]:
    did = str(d.get("id") or d.get("dish_id") or f"dish_{idx:04d}")
    rid = str(d.get("restaurant_id") or d.get("rest_id") or "")
    is_veg_raw = d.get("is_veg") if "is_veg" in d else d.get("veg")
    diet_tag = str(d.get("diet") or d.get("food_type") or "").strip().lower()
    if is_veg_raw not in (None, ""):
        is_veg = bool(_to_bool(is_veg_raw, default=True))
    elif diet_tag in {"nonveg", "non-veg", "non_veg", "meat"}:
        is_veg = False
    else:
        is_veg = True

    has_egg_raw = d.get("has_egg") if "has_egg" in d else d.get("contains_egg")
    has_egg = _to_bool(has_egg_raw, default=None)
    if has_egg is None and diet_tag in {"egg", "eggetarian"}:
        has_egg = True

    jain_raw = d.get("jain_ok") if "jain_ok" in d else (d.get("is_jain") if "is_jain" in d else d.get("jain_friendly"))
    jain_ok = _to_bool(jain_raw, default=None)

    raw_allergens = d.get("allergens") if "allergens" in d else d.get("allergen_list")
    allergens = _to_list_or_none(raw_allergens)

    spice_val = d.get("spice") if d.get("spice") not in (None, "") else d.get("spice_level")
    if isinstance(spice_val, str):
        s_map = {"none": 0, "mild": 0, "low": 1, "medium": 1, "med": 1, "spicy": 2, "hot": 3, "extra spicy": 3}
        spice = s_map.get(spice_val.strip().lower(), int(spice_val) if spice_val.strip().isdigit() else 1)
    else:
        spice = int(spice_val) if spice_val not in (None, "") else 1

    prep_val = d.get("prep_min") if d.get("prep_min") not in (None, "") else d.get("prep_time_min")
    if prep_val in (None, ""):
        prep_val = d.get("prep_time") or 15

    return {
        "id": did,
        "restaurant_id": rid,
        "name": str(d.get("name") or d.get("dish_name") or did).strip(),
        "cuisine": str(d.get("cuisine") or "").strip(),
        "category": str(d.get("category") or "main").strip(),
        "price_paise": _to_paise(d),
        "is_veg": is_veg,
        "has_egg": has_egg,
        "jain_ok": jain_ok,
        "spice": max(0, min(3, spice)),
        "allergens": allergens,  # None preserved strictly!
        "prep_min": max(1, int(float(prep_val))),
        "rating": round(float(d.get("rating") or 4.0), 1),
    }


def import_official(raw_dir: Path, out_dir: Path) -> None:
    out_dir.mkdir(parents=True, exist_ok=True)
    raw_rests = _read_records(raw_dir, ["restaurants", "restaurant"])
    raw_dishes = _read_records(raw_dir, ["dishes", "dish", "menu", "menu_items"])

    restaurants = [_map_restaurant(r, i) for i, r in enumerate(raw_rests, 1)]
    dishes = [_map_dish(d, i) for i, d in enumerate(raw_dishes, 1)]

    (out_dir / "restaurants.json").write_text(json.dumps(restaurants, indent=2), encoding="utf-8")
    (out_dir / "dishes.json").write_text(json.dumps(dishes, indent=2), encoding="utf-8")

    intents_out = 0
    try:
        raw_intents = _read_records(raw_dir, ["intents", "sample_intents", "eval_intents"])
        (out_dir / "intents.json").write_text(json.dumps(raw_intents, indent=2), encoding="utf-8")
        intents_out = len(raw_intents)
    except FileNotFoundError:
        print("WARN: no intents file found in raw_dir; keeping existing intents if present.")

    print(f"Imported {len(restaurants)} restaurants, {len(dishes)} dishes, {intents_out} intents -> {out_dir}")


def main() -> None:
    parser = argparse.ArgumentParser(description="Import official Twiggy dataset into normalized JSON.")
    parser.add_argument("--raw-dir", default="data/raw")
    parser.add_argument("--out-dir", default="data")
    args = parser.parse_args()
    import_official(Path(args.raw_dir), Path(args.out_dir))


if __name__ == "__main__":
    main()
