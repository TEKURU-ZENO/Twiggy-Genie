"""Official dataset importer: maps JSON or CSV files from data/raw/ to normalized data/*.json.

Supports nested zip extraction folders under `data/raw/` (e.g.,
`data/raw/1797832421911-twiggy_genie_v1/twiggy_genie_v1/`).

Official `twiggy_genie_v1` schema handled:
- `restaurants`: `id` (R001..R120), `name`, `city`, `cuisine` (string or list), `description`,
  `lat`, `lng`, `rating`, `open_hours` ("10:00-23:00" or "18:00-02:00"), `is_open`, `price_band` (1..4).
- `dishes`: `id` (D0001..D3000), `restaurant_id`, `name`, `veg_type` ("veg" | "egg" | "nonveg"),
  `jain_friendly`, `spice_level` (0..5), `allergens` (list in JSON; `;`-separated in CSV),
  `price` (rupees -> integer `price_paise`), `prep_minutes`, `rating`.
- `intents`: 40 sample intents (`id`, `profile`, `text`, `expect`).

Design invariants:
- Keeps IDs untouched (`R001`..`R120`, `D0001`..`D3000`) because automated tests call them directly.
- Converts rupee prices to integer paise ONCE at import time (`price_paise`).
- Preserves missing/null allergen lists in JSON as `null` (so `ALLERGEN_UNKNOWN` fails closed),
  while preserving explicit empty `[]` (or blank CSV `""` when explicitly represented).

Usage:
    python scripts/import_official.py --raw-dir data/raw --out-dir data
"""

from __future__ import annotations

import argparse
import csv
import json
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from backend.app.eta import resolve_coords  # noqa: E402


def _locate_dataset_dir(raw_dir: Path) -> Path:
    """Find the directory containing restaurants.{json,csv} (handles nested zip folders)."""
    if (raw_dir / "restaurants.json").exists() or (raw_dir / "restaurants.csv").exists():
        return raw_dir
    for candidate in sorted(raw_dir.rglob("restaurants.json")):
        return candidate.parent
    for candidate in sorted(raw_dir.rglob("restaurants.csv")):
        return candidate.parent
    return raw_dir


def _read_records(dataset_dir: Path, stem_candidates: List[str]) -> Tuple[List[Dict[str, Any]], str]:
    for stem in stem_candidates:
        jp = dataset_dir / f"{stem}.json"
        if jp.exists():
            data = json.loads(jp.read_text(encoding="utf-8"))
            if isinstance(data, list):
                return data, "json"
            if isinstance(data, dict):
                for key in (stem, "items", "data", "records", "restaurants", "dishes", "intents"):
                    if key in data and isinstance(data[key], list):
                        return data[key], "json"
        cp = dataset_dir / f"{stem}.csv"
        if cp.exists():
            with cp.open("r", encoding="utf-8-sig", newline="") as fh:
                return list(csv.DictReader(fh)), "csv"
    raise FileNotFoundError(f"Could not find any of {stem_candidates} (.json/.csv) in {dataset_dir}")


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


def _to_list_or_none(val: Any, *, from_csv: bool = False) -> Optional[List[str]]:
    """Return list of stripped strings, or None when field is missing/null."""
    if val is None:
        return None
    if isinstance(val, list):
        return [str(x).strip() for x in val if str(x).strip()]
    s = str(val).strip()
    if s.lower() in {"none", "null", "unknown", "n/a", "na"}:
        return None
    if s == "":
        # In official CSV, empty string "" means `[]` (no listed allergens), whereas
        # explicit "null"/"unknown" or missing key means unknown (None).
        return [] if from_csv else None
    if s.startswith("["):
        try:
            parsed = json.loads(s)
            if isinstance(parsed, list):
                return [str(x).strip() for x in parsed if str(x).strip()]
        except json.JSONDecodeError:
            pass
    return [p.strip() for p in s.replace(";", ",").split(",") if p.strip()]


def _parse_open_hours(row: Dict[str, Any]) -> Tuple[Optional[str], Optional[str]]:
    opens = str(row.get("opens_at") or row.get("open_time") or "").strip() or None
    closes = str(row.get("closes_at") or row.get("close_time") or "").strip() or None
    if opens and closes:
        return opens, closes
    oh = str(row.get("open_hours") or "").strip()
    if "-" in oh:
        parts = [p.strip() for p in oh.split("-", 1)]
        if len(parts) == 2 and ":" in parts[0] and ":" in parts[1]:
            return parts[0], parts[1]
    return opens, closes


def _to_paise(row: Dict[str, Any]) -> int:
    if row.get("price_paise") not in (None, ""):
        return int(float(row["price_paise"]))
    for key in ("price", "price_inr", "price_rs", "amount"):
        if row.get(key) not in (None, ""):
            raw = str(row[key]).replace("₹", "").replace(",", "").strip()
            return int(round(float(raw) * 100))
    return 15_000


def _infer_category(dish_name: str, rest_cuisine: str) -> str:
    low = dish_name.lower()
    rc = rest_cuisine.lower()
    if rc == "desserts" or any(k in low for k in ("jamun", "rasmalai", "custard", "brownie", "chikki", "kulfi", "cake")):
        return "dessert"
    if any(k in low for k in ("dosa", "idli", "vada", "upma", "poha", "paratha")):
        return "breakfast"
    if any(k in low for k in ("biryani", "rice", "khichdi", "pulao")):
        return "rice"
    if any(k in low for k in ("puri", "chaat", "dabeli", "pav", "roll")):
        return "snack"
    if any(k in low for k in ("salad", "bowl")):
        return "bowl"
    return "main"


def _map_restaurant(r: Dict[str, Any], idx: int, *, from_csv: bool = False) -> Dict[str, Any]:
    rid = str(r.get("id") or r.get("restaurant_id") or f"R{idx:03d}")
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
    cuisines = _to_list_or_none(r.get("cuisine") or r.get("cuisines"), from_csv=from_csv) or []
    is_open = _to_bool(r.get("is_open") if "is_open" in r else r.get("open"), default=True)
    if str(r.get("status", "")).strip().lower() == "closed":
        is_open = False
    opens_at, closes_at = _parse_open_hours(r)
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
        "opens_at": opens_at,
        "closes_at": closes_at,
        "price_band_num": int(r["price_band"]) if r.get("price_band") not in (None, "") and str(r.get("price_band")).isdigit() else None,
        "description_raw": str(r.get("description_raw") or r.get("description") or "").strip(),
    }


def _map_dish(
    d: Dict[str, Any],
    idx: int,
    *,
    rest_cuisine_by_id: Dict[str, str],
    from_csv: bool = False,
) -> Dict[str, Any]:
    did = str(d.get("id") or d.get("dish_id") or f"D{idx:04d}")
    rid = str(d.get("restaurant_id") or d.get("rest_id") or "")
    name = str(d.get("name") or d.get("dish_name") or did).strip()
    rest_cuisine = rest_cuisine_by_id.get(rid, "")

    veg_type = str(d.get("veg_type") or d.get("diet") or d.get("food_type") or "").strip().lower()
    is_veg_raw = d.get("is_veg") if "is_veg" in d else d.get("veg")

    if veg_type == "veg":
        is_veg = True
        has_egg: Optional[bool] = False
    elif veg_type in {"egg", "eggetarian"}:
        is_veg = False
        has_egg = True
    elif veg_type in {"nonveg", "non-veg", "non_veg", "meat"}:
        is_veg = False
        has_egg = False
    else:
        is_veg = bool(_to_bool(is_veg_raw, default=True))
        has_egg_raw = d.get("has_egg") if "has_egg" in d else d.get("contains_egg")
        has_egg = _to_bool(has_egg_raw, default=None)

    jain_raw = (
        d.get("jain_ok")
        if "jain_ok" in d
        else (d.get("jain_friendly") if "jain_friendly" in d else d.get("is_jain"))
    )
    jain_ok = _to_bool(jain_raw, default=None)

    has_alg_key = "allergens" in d or "allergen_list" in d
    raw_allergens = d.get("allergens") if "allergens" in d else d.get("allergen_list")
    allergens = _to_list_or_none(raw_allergens, from_csv=from_csv) if has_alg_key else None
    if allergens is not None and "egg" in [a.lower() for a in allergens]:
        has_egg = True

    spice_val = d.get("spice") if d.get("spice") not in (None, "") else d.get("spice_level")
    if isinstance(spice_val, str):
        s_map = {"none": 0, "mild": 0, "low": 1, "medium": 2, "med": 2, "spicy": 3, "hot": 4, "extra spicy": 5}
        spice = s_map.get(spice_val.strip().lower(), int(spice_val) if spice_val.strip().isdigit() else 1)
    else:
        spice = int(spice_val) if spice_val not in (None, "") else 1

    prep_val = (
        d.get("prep_min")
        if d.get("prep_min") not in (None, "")
        else (d.get("prep_minutes") if d.get("prep_minutes") not in (None, "") else d.get("prep_time_min"))
    )
    if prep_val in (None, ""):
        prep_val = d.get("prep_time") or 15

    dish_cuisine = str(d.get("cuisine") or rest_cuisine).strip()
    category = str(d.get("category") or _infer_category(name, dish_cuisine)).strip()

    return {
        "id": did,
        "restaurant_id": rid,
        "name": name,
        "cuisine": dish_cuisine,
        "category": category,
        "price_paise": _to_paise(d),
        "is_veg": is_veg,
        "has_egg": has_egg,
        "jain_ok": jain_ok,
        "spice": max(0, min(5, spice)),
        "allergens": allergens,  # None preserved strictly when missing/null!
        "prep_min": max(1, int(float(prep_val))),
        "rating": round(float(d.get("rating") or 4.0), 1),
    }


def import_official(raw_dir: Path, out_dir: Path) -> None:
    dataset_dir = _locate_dataset_dir(raw_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    raw_rests, rest_fmt = _read_records(dataset_dir, ["restaurants", "restaurant"])
    raw_dishes, dish_fmt = _read_records(dataset_dir, ["dishes", "dish", "menu", "menu_items"])

    restaurants = [_map_restaurant(r, i, from_csv=(rest_fmt == "csv")) for i, r in enumerate(raw_rests, 1)]
    rest_cuisine_by_id = {
        r["id"]: (r["cuisine"][0] if r.get("cuisine") else "")
        for r in restaurants
    }
    dishes = [
        _map_dish(d, i, rest_cuisine_by_id=rest_cuisine_by_id, from_csv=(dish_fmt == "csv"))
        for i, d in enumerate(raw_dishes, 1)
    ]

    (out_dir / "restaurants.json").write_text(json.dumps(restaurants, indent=2), encoding="utf-8")
    (out_dir / "dishes.json").write_text(json.dumps(dishes, indent=2), encoding="utf-8")

    intents_out = 0
    try:
        raw_intents, _ = _read_records(dataset_dir, ["intents", "sample_intents", "eval_intents"])
        (out_dir / "intents.json").write_text(json.dumps(raw_intents, indent=2), encoding="utf-8")
        intents_out = len(raw_intents)
    except FileNotFoundError:
        print("WARN: no intents file found in dataset_dir; keeping existing intents if present.")

    print(
        f"Imported from {dataset_dir}: {len(restaurants)} restaurants, "
        f"{len(dishes)} dishes, {intents_out} intents -> {out_dir}"
    )


def main() -> None:
    parser = argparse.ArgumentParser(description="Import official Twiggy dataset into normalized JSON.")
    parser.add_argument("--raw-dir", default="data/raw")
    parser.add_argument("--out-dir", default="data")
    args = parser.parse_args()
    import_official(Path(args.raw_dir), Path(args.out_dir))


if __name__ == "__main__":
    main()
