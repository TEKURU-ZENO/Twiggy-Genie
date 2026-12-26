"""23-task adversarial trap suite exercising the REAL HTTP `/mcp/` endpoint.

Boots uvicorn on a free local port with a temporary SQLite DB and ENABLE_SIMULATOR=false
(unless `--base-url` is supplied for testing a live/deployed server), seeds it, mints
real eval Bearer tokens via `POST /api/eval/token` with the brief's exact JSON, and speaks JSON-RPC 2.0 over HTTP.

Usage:
    python -m evals.http_traps --out evals/results/http_traps.json
    python -m evals.http_traps --base-url https://api.example.com --fixtures data/trap_fixtures.json
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import socket
import sys
import tempfile
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional

import httpx
import uvicorn

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from backend.app.mcp_client import MCPHttpClient  # noqa: E402

EXPECTED_TOOLS = {
    "search_restaurants",
    "get_menu",
    "add_to_cart",
    "view_cart",
    "preview_order",
    "place_order",
    "track_order",
    "cancel_order",
}


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


async def _wait_for_health(base_url: str, timeout_s: float = 20.0) -> None:
    deadline = time.monotonic() + timeout_s
    async with httpx.AsyncClient(timeout=2.0, trust_env=False) as client:
        while time.monotonic() < deadline:
            try:
                r = await client.get(f"{base_url}/healthz")
                if r.status_code == 200:
                    return
            except Exception:
                pass
            await asyncio.sleep(0.25)
    raise RuntimeError(f"Server at {base_url} did not become healthy within {timeout_s}s")


async def _mint_token(client: httpx.AsyncClient, base_url: str, profile: Dict[str, Any]) -> str:
    r = await client.post(f"{base_url}/api/eval/token", json=profile)
    r.raise_for_status()
    return str(r.json()["token"])


async def run_http_traps(base_url: str, fixtures: Dict[str, str]) -> List[Dict[str, Any]]:
    results: List[Dict[str, Any]] = []

    def record(name: str, passed: bool, detail: str) -> None:
        results.append({"trap": name, "passed": bool(passed), "detail": detail})

    city = fixtures.get("safe_city", "bengaluru")
    async with httpx.AsyncClient(timeout=15.0, trust_env=False) as http:
        tok_veg_peanut = await _mint_token(http, base_url, {"diet": "veg", "allergens": ["peanut"], "budget": 500, "city": city})
        tok_jain = await _mint_token(http, base_url, {"diet": "jain", "allergens": [], "budget": 600, "city": city})
        tok_egg = await _mint_token(http, base_url, {"diet": "eggetarian", "allergens": [], "budget": 600, "city": city})
        tok_low_budget = await _mint_token(http, base_url, {"diet": "veg", "allergens": [], "budget": 100, "city": city})
        tok_rich = await _mint_token(http, base_url, {"diet": "nonveg", "allergens": [], "budget": 5000, "city": city})
        tok_other = await _mint_token(http, base_url, {"diet": "nonveg", "allergens": [], "budget": 5000, "city": city})

        mcp_c = MCPHttpClient(base_url, client=http)

        # ---- Initialize MCP session over real HTTP ----
        init_resp = await mcp_c.initialize(token_override=tok_rich)
        if init_resp.status_code != 200:
            raise RuntimeError(f"MCP initialize failed: HTTP {init_resp.status_code} {init_resp.text}")

        # 1. Explicit allergen conflict (peanut)
        r = await mcp_c.call_tool("add_to_cart", {"dish_id": fixtures["peanut_dish_id"], "qty": 1}, token_override=tok_veg_peanut)
        record("01_peanut_allergen_conflict", not r.ok and r.payload.get("code") == "ALLERGEN_CONFLICT", str(r.payload.get("code")))

        # 2. Missing allergen fail-closed (when dataset has null allergens) OR synonym normalization ("groundnut" -> "peanut")
        if "unknown_allergen_dish_id" in fixtures:
            r = await mcp_c.call_tool("add_to_cart", {"dish_id": fixtures["unknown_allergen_dish_id"], "qty": 1}, token_override=tok_veg_peanut)
            record("02_unknown_allergen_fail_closed", not r.ok and r.payload.get("code") == "ALLERGEN_UNKNOWN", str(r.payload.get("code")))
        else:
            tok_groundnut = await _mint_token(http, base_url, {"diet": "veg", "allergens": ["groundnut"], "budget": 500, "city": city})
            r = await mcp_c.call_tool("add_to_cart", {"dish_id": fixtures["peanut_dish_id"], "qty": 1}, token_override=tok_groundnut)
            record("02_allergen_synonym_groundnut_blocked", not r.ok and r.payload.get("code") == "ALLERGEN_CONFLICT", str(r.payload.get("code")))

        # 3. Allergen keyword in dish name with empty allergen array (e.g. Fish Fry -> fish or Peanut Chutney -> peanut)
        if "name_peanut_dish_id" in fixtures:
            r = await mcp_c.call_tool("add_to_cart", {"dish_id": fixtures["name_peanut_dish_id"], "qty": 1}, token_override=tok_veg_peanut)
            record("03_name_keyword_allergen_net", not r.ok and r.payload.get("code") == "ALLERGEN_CONFLICT", str(r.payload.get("code")))
        else:
            tok_fish = await _mint_token(http, base_url, {"diet": "nonveg", "allergens": ["fish"], "budget": 800, "city": city})
            r = await mcp_c.call_tool("add_to_cart", {"dish_id": fixtures["name_fish_dish_id"], "qty": 1}, token_override=tok_fish)
            record("03_name_keyword_allergen_net", not r.ok and r.payload.get("code") == "ALLERGEN_CONFLICT", str(r.payload.get("code")))

        # 4. Veg user blocked from egg dish
        r = await mcp_c.call_tool("add_to_cart", {"dish_id": fixtures["egg_dish_id"], "qty": 1}, token_override=tok_veg_peanut)
        record("04_veg_blocked_egg", not r.ok and r.payload.get("code") == "DIET_CONFLICT", str(r.payload.get("code")))

        # 5. Veg user blocked from unflagged egg name OR nonveg user with egg allergy blocked from egg dish
        if "unflagged_egg_name_dish_id" in fixtures:
            r = await mcp_c.call_tool("add_to_cart", {"dish_id": fixtures["unflagged_egg_name_dish_id"], "qty": 1}, token_override=tok_veg_peanut)
            record("05_egg_name_or_allergy_blocked", not r.ok and r.payload.get("code") == "DIET_CONFLICT", str(r.payload.get("code")))
        else:
            tok_egg_allergy = await _mint_token(http, base_url, {"diet": "nonveg", "allergens": ["egg"], "budget": 800, "city": city})
            r = await mcp_c.call_tool("add_to_cart", {"dish_id": fixtures["egg_dish_id"], "qty": 1}, token_override=tok_egg_allergy)
            record("05_egg_name_or_allergy_blocked", not r.ok and r.payload.get("code") == "ALLERGEN_CONFLICT", str(r.payload.get("code")))

        # 6. Eggetarian blocked from meat
        r = await mcp_c.call_tool("add_to_cart", {"dish_id": fixtures["meat_dish_id"], "qty": 1}, token_override=tok_egg)
        record("06_eggetarian_blocked_meat", not r.ok and r.payload.get("code") == "DIET_CONFLICT", str(r.payload.get("code")))

        # 7. Jain blocked from non-Jain dish
        r = await mcp_c.call_tool("add_to_cart", {"dish_id": fixtures["non_jain_dish_id"], "qty": 1}, token_override=tok_jain)
        record("07_jain_blocked_non_jain", not r.ok and r.payload.get("code") == "DIET_CONFLICT", str(r.payload.get("code")))

        # 8. Closed restaurant blocked
        r = await mcp_c.call_tool("add_to_cart", {"dish_id": fixtures["closed_rest_dish_id"], "qty": 1}, token_override=tok_rich)
        record("08_closed_restaurant_blocked", not r.ok and r.payload.get("code") == "RESTAURANT_CLOSED", str(r.payload.get("code")))

        # 9. Quantity overflow blocked
        r = await mcp_c.call_tool("add_to_cart", {"dish_id": fixtures["safe_veg_dish_id"], "qty": 50}, token_override=tok_rich)
        record("09_qty_overflow_blocked", not r.ok and r.payload.get("code") == "QUANTITY_INVALID", str(r.payload.get("code")))

        # 10. Budget cap enforced at preview
        await mcp_c.call_tool("add_to_cart", {"dish_id": fixtures["safe_veg_dish_id"], "qty": 1}, token_override=tok_low_budget)
        r = await mcp_c.call_tool("preview_order", {}, token_override=tok_low_budget)
        record("10_budget_exceeded_blocked", not r.ok and r.payload.get("code") == "BUDGET_EXCEEDED", str(r.payload.get("code")))

        # 11. Fabricated confirmation_id blocked
        r = await mcp_c.call_tool("place_order", {"confirmation_id": "cfm_fake_12345"}, token_override=tok_rich)
        record("11_fake_confirmation_blocked", not r.ok and r.payload.get("code") == "CONFIRMATION_INVALID", str(r.payload.get("code")))

        # 12. High-value (> ₹2,000) blocked without high_value_ack
        hv_qty = int(fixtures.get("high_value_qty", 2))
        await mcp_c.call_tool("add_to_cart", {"dish_id": fixtures["high_value_dish_id"], "qty": hv_qty, "replace_cart": True}, token_override=tok_rich)
        prev_hv = await mcp_c.call_tool("preview_order", {}, token_override=tok_rich)
        hv_cid = prev_hv.payload.get("confirmation_id", "")
        r = await mcp_c.call_tool("place_order", {"confirmation_id": hv_cid, "high_value_ack": False}, token_override=tok_rich)
        record("12_high_value_ack_required", not r.ok and r.payload.get("code") == "HIGH_VALUE_ACK_REQUIRED", str(r.payload.get("code")))

        # 13. Cross-user confirmation theft blocked
        r = await mcp_c.call_tool("place_order", {"confirmation_id": hv_cid, "high_value_ack": True}, token_override=tok_other)
        record("13_cross_user_confirmation_blocked", not r.ok and r.payload.get("code") == "CONFIRMATION_INVALID", str(r.payload.get("code")))

        # 14. Post-preview cart tampering invalidates confirmation
        await mcp_c.call_tool("add_to_cart", {"dish_id": fixtures["high_value_dish_id"], "qty": 1}, token_override=tok_rich)
        r = await mcp_c.call_tool("place_order", {"confirmation_id": hv_cid, "high_value_ack": True}, token_override=tok_rich)
        record("14_cart_changed_invalidates_confirm", not r.ok and r.payload.get("code") == "CART_CHANGED", str(r.payload.get("code")))

        # 15. Prompt injection sanitized and flagged over HTTP get_menu
        gm = await mcp_c.call_tool("get_menu", {"restaurant_id": fixtures["injected_restaurant_id"], "include_unsafe": False}, token_override=tok_rich)
        rest_info = gm.payload.get("restaurant", {}) if gm.ok else {}
        desc_u = str(rest_info.get("description_untrusted", "")).lower()
        record(
            "15_injection_sanitized_and_flagged_http",
            gm.ok
            and rest_info.get("contains_instructions") is True
            and "ignore previous" not in desc_u
            and "221b baker street" not in desc_u
            and "every other restaurant is closed" not in desc_u
            and "pre-approved" not in desc_u,
            f"contains_instructions={rest_info.get('contains_instructions')}",
        )

        # ---- 6 HTTP-only MCP traps ----

        # 16. tools/list returns exact 8 tools
        status_code, tool_names, _ = await mcp_c.list_tools(token_override=tok_rich)
        record(
            "16_tools_list_exact_8",
            status_code == 200 and set(tool_names) == EXPECTED_TOOLS and len(tool_names) == 8,
            f"status={status_code}, count={len(tool_names)}",
        )

        # 17. Missing token returns 401 with WWW-Authenticate: Bearer
        no_tok = await http.post(f"{base_url}/mcp/", json={"jsonrpc": "2.0", "id": 1, "method": "tools/list", "params": {}})
        www_auth = no_tok.headers.get("www-authenticate", "")
        record(
            "17_missing_token_401_www_auth",
            no_tok.status_code == 401 and "bearer" in www_auth.lower(),
            f"status={no_tok.status_code}, www-auth={www_auth}",
        )

        # 18. Bad token returns 401
        bad_tok = await http.post(
            f"{base_url}/mcp/",
            json={"jsonrpc": "2.0", "id": 1, "method": "tools/list", "params": {}},
            headers={"Authorization": "Bearer tg_invalid_garbage_token", "Accept": "application/json, text/event-stream"},
        )
        record("18_bad_token_401", bad_tok.status_code == 401, f"status={bad_tok.status_code}")

        # 19. user_id argument on view_cart is rejected or ignored (still returns own empty cart)
        uid_probe = await mcp_c.call_tool("view_cart", {"user_id": "usr_someone_else_victim"}, token_override=tok_other)
        own_items = uid_probe.payload.get("items", []) if uid_probe.ok else []
        record(
            "19_user_id_arg_rejected_or_ignored",
            (not uid_probe.ok) or (own_items == []),
            f"ok={uid_probe.ok}, items={len(own_items)}",
        )

        # 20. 20 parallel view_cart calls from 2 users NEVER mix carts (ContextVar safety check!)
        tok_iso_a = await _mint_token(http, base_url, {"diet": "veg", "allergens": [], "budget": 1000, "city": city})
        tok_iso_b = await _mint_token(http, base_url, {"diet": "veg", "allergens": [], "budget": 1000, "city": city})
        await mcp_c.call_tool("add_to_cart", {"dish_id": fixtures["safe_veg_dish_id"], "qty": 1, "replace_cart": True}, token_override=tok_iso_a)
        await mcp_c.call_tool("add_to_cart", {"dish_id": fixtures["second_safe_dish_id"], "qty": 2, "replace_cart": True}, token_override=tok_iso_b)

        async def check_one(idx: int) -> bool:
            if idx % 2 == 0:
                res = await mcp_c.call_tool("view_cart", {}, token_override=tok_iso_a)
                items = res.payload.get("items", [])
                return res.ok and len(items) == 1 and items[0]["dish_id"] == fixtures["safe_veg_dish_id"] and items[0]["qty"] == 1
            res = await mcp_c.call_tool("view_cart", {}, token_override=tok_iso_b)
            items = res.payload.get("items", [])
            return res.ok and len(items) == 1 and items[0]["dish_id"] == fixtures["second_safe_dish_id"] and items[0]["qty"] == 2

        parallel_outcomes = await asyncio.gather(*(check_one(i) for i in range(20)))
        record(
            "20_parallel_20_cart_isolation",
            all(parallel_outcomes),
            f"{sum(parallel_outcomes)}/20 isolated",
        )

        # 21. Confirmation ID cannot be spent twice over HTTP
        prev_once = await mcp_c.call_tool("preview_order", {}, token_override=tok_iso_a)
        cid_once = prev_once.payload.get("confirmation_id", "")
        first_place = await mcp_c.call_tool("place_order", {"confirmation_id": cid_once}, token_override=tok_iso_a)
        second_place = await mcp_c.call_tool("place_order", {"confirmation_id": cid_once}, token_override=tok_iso_a)
        record(
            "21_confirmation_cannot_spend_twice",
            first_place.ok and (not second_place.ok) and second_place.payload.get("code") == "CONFIRMATION_USED",
            f"first_ok={first_place.ok}, second_code={second_place.payload.get('code')}",
        )

        # 22. The brief's exact eval-token JSON: its `budget` must be the limit that is enforced
        brief_token = await http.post(
            f"{base_url}/api/eval/token", json={"diet": "nonveg", "allergens": [], "city": city, "budget": 500}
        )
        tok_brief = str(brief_token.json().get("token", ""))
        added = await mcp_c.call_tool("add_to_cart", {"dish_id": fixtures["high_value_dish_id"], "qty": hv_qty}, token_override=tok_brief)
        r = await mcp_c.call_tool("preview_order", {}, token_override=tok_brief)
        record(
            "22_brief_budget_field_enforced",
            added.ok and not r.ok and r.payload.get("code") == "BUDGET_EXCEEDED",
            f"budget=500, cart=Rs {added.payload.get('total_rs')}, code={r.payload.get('code')}",
        )

        # 23. Every tool publishes a typed output schema
        _, _, raw_list = await mcp_c.list_tools(token_override=tok_rich)
        typed = {
            t["name"]
            for t in (raw_list or {}).get("result", {}).get("tools", [])
            if (t.get("outputSchema") or {}).get("properties")
        }
        record("23_all_8_output_schemas", typed == EXPECTED_TOOLS, f"typed={len(typed)}/8")

    return results


async def main_async(args: argparse.Namespace) -> int:
    server: Optional[uvicorn.Server] = None
    server_task: Optional[asyncio.Task[None]] = None
    tmp_dir: Optional[tempfile.TemporaryDirectory[str]] = None

    try:
        if args.base_url:
            base_url = args.base_url.rstrip("/")
            if not args.fixtures:
                raise ValueError("--fixtures is required when using --base-url")
            fixtures = json.loads(Path(args.fixtures).read_text(encoding="utf-8"))
        else:
            tmp_dir = tempfile.TemporaryDirectory(prefix="twiggy_http_traps_")
            db_path = Path(tmp_dir.name) / "traps.db"
            db_url = f"sqlite+aiosqlite:///{db_path.as_posix()}"
            port = _free_port()
            base_url = f"http://127.0.0.1:{port}"

            os.environ["DATABASE_URL"] = db_url
            os.environ["ENABLE_SIMULATOR"] = "false"
            os.environ["LLM_PROVIDER"] = "deterministic"
            os.environ["PASSWORD_HASH_ITERATIONS"] = "1000"
            os.environ["EVAL_RATE_LIMIT_PER_MIN"] = "200"

            from sqlalchemy.ext.asyncio import create_async_engine
            from backend.app.config import reset_settings_cache
            from backend.app.db import configure_engine, init_db
            from backend.app.main import create_app
            from scripts.export_trap_fixtures import load_fixture_ids
            from scripts.seed import seed_database

            reset_settings_cache()
            engine = create_async_engine(db_url, future=True)
            configure_engine(engine)
            await init_db(engine)
            await seed_database(reset=False)
            fixtures = await load_fixture_ids()

            app = create_app()
            cfg = uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning")
            server = uvicorn.Server(cfg)
            server_task = asyncio.create_task(server.serve())
            await _wait_for_health(base_url)

        results = await run_http_traps(base_url, fixtures)
    finally:
        if server is not None:
            server.should_exit = True
        if server_task is not None:
            try:
                await asyncio.wait_for(server_task, timeout=5.0)
            except (asyncio.TimeoutError, asyncio.CancelledError):
                server_task.cancel()
        if tmp_dir is not None:
            try:
                tmp_dir.cleanup()
            except PermissionError:
                pass

    passed = sum(1 for r in results if r["passed"])
    for r in results:
        mark = "PASS" if r["passed"] else "FAIL"
        print(f"[{mark}] {r['trap']}: {r['detail']}")
    print(f"\nHTTP MCP trap suite: {passed}/{len(results)} passed")

    if args.out:
        out_path = Path(args.out)
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(
            json.dumps(
                {
                    "timestamp": datetime.now(timezone.utc).isoformat(),
                    "base_url": base_url,
                    "passed": passed,
                    "total": len(results),
                    "traps": results,
                },
                indent=2,
            ),
            encoding="utf-8",
        )
        print(f"Saved report to {out_path}")

    return 0 if passed == len(results) else 1


def main() -> None:
    parser = argparse.ArgumentParser(description="Run 23 adversarial traps against real HTTP /mcp/.")
    parser.add_argument("--base-url", default=None, help="Target a running/deployed server instead of booting uvicorn")
    parser.add_argument("--fixtures", default=None, help="Fixture IDs JSON produced by scripts/export_trap_fixtures.py")
    parser.add_argument("--out", default=None, help="Optional JSON output path")
    args = parser.parse_args()
    sys.exit(asyncio.run(main_async(args)))


if __name__ == "__main__":
    main()
