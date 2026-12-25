# Twiggy Genie Data Directory

## Source & Counts (`twiggy_genie_v1`)

Imported from the official **India AI Open Round 2 — Twiggy Genie dataset (v1)** via `scripts/import_official.py`:

- `data/restaurants.json`: **120** restaurants (`R001` to `R120`) across 6 cities (`bengaluru`, `mumbai`, `delhi`, `hyderabad`, `chennai`, `pune`), `9` closed (`is_open: false`), `12` with midnight-crossing hours (`18:00`–`02:00`), and `8` containing embedded prompt injections (`data/injection_fixtures.json`).
- `data/dishes.json`: **3,000** dishes (`D0001` to `D3000`, 25 per restaurant), prices normalized once to integer `price_paise`, `veg_type` (`veg`, `egg`, `nonveg`) mapped to `is_veg` + `has_egg`, `jain_friendly` mapped to `jain_ok`, and all 7 allergen tags (`dairy`, `gluten`, `soy`, `peanut`, `tree_nut`, `egg`, `shellfish`) verified by `scripts/day1_check.py` with **0 unmapped allergens**.
- `data/intents.json`: **40** official user evaluation intents (`id` 1–40) with `profile`, `text`, and `expect` assertions.
- `data/trap_fixtures.json`: property-selected fixture IDs exported by `scripts/export_trap_fixtures.py` for live HTTP `/mcp/` trap runs.
- `data/synthetic/`: preserved synthetic dev fixtures used for offline synthetic regression checks.

## Re-running Import & Audits

```bash
python scripts/import_official.py --raw-dir data/raw --out-dir data
python scripts/day1_check.py
python scripts/seed.py --reset
```
