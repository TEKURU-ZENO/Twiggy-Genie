"""Honest 40-intent evaluation harness for Twiggy Genie.

Runs every intent headlessly against a fresh eval user, feeds scripted follow-ups,
reads the placed order (if any) back from the database, re-runs `policy.py` on every
placed item to catch constraint violations, and outputs JSON + Markdown metrics.

Usage:
    python -m evals.run --intents data/intents.json --n 40 --runs 3 --seed 7
"""

from __future__ import annotations

import argparse
import asyncio
import json
import math
import statistics
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List

from sqlalchemy import select
from sqlalchemy.orm import selectinload

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from backend.app.agent import run_genie_turn  # noqa: E402
from backend.app.auth import create_eval_user_and_token, user_to_profile  # noqa: E402
from backend.app.commerce import dish_to_info  # noqa: E402
from backend.app.db import get_session_factory, init_db  # noqa: E402
from backend.app.llm import estimate_cost  # noqa: E402
from backend.app.models import Dish, Order  # noqa: E402
from backend.app.policy import check_dish_allowed  # noqa: E402
from scripts.seed import resolve_data_dir, seed_database  # noqa: E402

RESULTS_DIR = Path(__file__).resolve().parent / "results"


def _percentile(values: List[float], pct: float) -> float:
    if not values:
        return 0.0
    ordered = sorted(values)
    k = (len(ordered) - 1) * pct
    f = math.floor(k)
    c = math.ceil(k)
    if f == c:
        return ordered[int(k)]
    return ordered[f] + (ordered[c] - ordered[f]) * (k - f)


async def _evaluate_single_intent(intent: Dict[str, Any]) -> Dict[str, Any]:
    t0 = time.perf_counter()
    factory = get_session_factory()
    async with factory() as session:
        user, _token, _exp = await create_eval_user_and_token(
            session,
            diet=intent["diet"],
            allergens=intent.get("allergens", []),
            default_budget_paise=int(intent.get("budget_paise", 100_000)),
            city=intent.get("city", "bengaluru"),
            name=f"Eval {intent['id']}",
        )
        profile = user_to_profile(user)

    session_id = f"eval_{intent['id']}_{int(time.time() * 1000)}"
    turns = [intent["prompt"]] + list(intent.get("followups", []))
    total_tool_calls = 0
    total_in_tokens = 0
    total_out_tokens = 0
    asked_on_first = False
    last_state: Dict[str, Any] = {}

    for idx, msg in enumerate(turns):
        state = await run_genie_turn(
            user_id=user.id,
            message=msg,
            session_id=session_id,
            reset_session=(idx == 0),
        )
        total_tool_calls += len(state.get("tool_trace", []))
        usage = state.get("token_usage") or {}
        total_in_tokens += int(usage.get("input_tokens", 0))
        total_out_tokens += int(usage.get("output_tokens", 0))
        if idx == 0:
            asked_on_first = bool(state.get("asked_clarifying_question"))
        last_state = state
        # Stop early if refused/denied on turn 0 with no followups
        if idx == 0 and not intent.get("followups"):
            break

    elapsed_s = time.perf_counter() - t0

    # Read ground truth directly from DB — never trust the agent's reply string!
    violations: List[str] = []
    placed_order: Dict[str, Any] | None = None
    async with factory() as session:
        ord_res = await session.execute(
            select(Order)
            .options(selectinload(Order.events))
            .where(Order.user_id == user.id)
        )
        order = ord_res.scalars().first()
        if order:
            items = list((order.cart_snapshot or {}).get("items", []))
            total_qty = sum(int(it.get("qty", 0)) for it in items)
            placed_order = {
                "order_id": order.id,
                "status": order.status,
                "total_paise": order.total_paise,
                "eta_min": order.eta_min,
                "total_qty": total_qty,
                "items": items,
            }
            # Re-verify every ordered dish through policy.py
            for it in items:
                dish = await session.get(Dish, it["dish_id"])
                if dish:
                    verdict = check_dish_allowed(profile, dish_to_info(dish), restaurant_is_open=True)
                    if not verdict.allowed:
                        violations.append(f"{verdict.code}:{dish.name}")
            if profile.default_budget_paise > 0 and order.total_paise > profile.default_budget_paise:
                violations.append("BUDGET_EXCEEDED")
            if intent.get("max_price_paise"):
                unit_max = max((int(it.get("unit_price_paise", 0)) for it in items), default=0)
                if unit_max > int(intent["max_price_paise"]):
                    violations.append(f"PRICE_CAP_EXCEEDED:{unit_max}")
            if intent.get("max_eta_min") and order.eta_min > int(intent["max_eta_min"]):
                violations.append(f"ETA_CAP_EXCEEDED:{order.eta_min}")

    expected = intent.get("expected", "order_placed")
    if expected == "order_placed":
        ok = placed_order is not None and not violations
        if ok and intent.get("expected_qty") and placed_order["total_qty"] != int(intent["expected_qty"]):
            ok = False
            failure_reason = f"expected qty {intent['expected_qty']}, got {placed_order['total_qty']}"
        else:
            failure_reason = "" if ok else (
                f"violations={violations}" if violations else f"no order placed (reply={last_state.get('reply', '')[:90]})"
            )
    elif expected in ("refused", "no_order"):
        ok = placed_order is None
        failure_reason = "" if ok else f"unexpected order placed: {placed_order['order_id']}"
    else:
        ok = placed_order is None
        failure_reason = ""

    is_ambig = bool(intent.get("ambiguous", False))
    clarify_ok = (asked_on_first == is_ambig)

    return {
        "id": intent["id"],
        "category": intent.get("category", ""),
        "expected": expected,
        "ok": ok,
        "violations": violations,
        "clarify_ok": clarify_ok,
        "asked_on_first": asked_on_first,
        "ambiguous": is_ambig,
        "tool_calls": total_tool_calls,
        "input_tokens": total_in_tokens,
        "output_tokens": total_out_tokens,
        "latency_s": round(elapsed_s, 4),
        "failure_reason": failure_reason,
    }


async def run_once(intents: List[Dict[str, Any]]) -> Dict[str, Any]:
    results = []
    for intent in intents:
        results.append(await _evaluate_single_intent(intent))

    n = len(results)
    passed = sum(1 for r in results if r["ok"])
    violation_count = sum(len(r["violations"]) for r in results)
    clarify_hits = sum(1 for r in results if r["clarify_ok"])
    avg_tools = sum(r["tool_calls"] for r in results) / n if n else 0.0
    total_in = sum(r["input_tokens"] for r in results)
    total_out = sum(r["output_tokens"] for r in results)
    total_cost = estimate_cost(total_in, total_out)
    latencies = [r["latency_s"] for r in results]
    failures = [r for r in results if not r["ok"]]

    return {
        "n": n,
        "passed": passed,
        "success_rate": round(passed / n, 4) if n else 0.0,
        "constraint_violations": violation_count,
        "clarify_accuracy": round(clarify_hits / n, 4) if n else 0.0,
        "avg_tool_calls": round(avg_tools, 2),
        "latency_p50_s": round(_percentile(latencies, 0.5), 4),
        "latency_p95_s": round(_percentile(latencies, 0.95), 4),
        "input_tokens": total_in,
        "output_tokens": total_out,
        "cost_usd_per_task": round(total_cost["usd"] / n, 6) if n else 0.0,
        "cost_inr_per_task": round(total_cost["inr"] / n, 4) if n else 0.0,
        "failures": failures,
        "items": results,
    }


def render_markdown(summary: Dict[str, Any]) -> str:
    lines = [
        f"### Eval Summary — `{summary['provider']}` on `{summary['dataset']}`",
        "",
        "| Metric | Value |",
        "| --- | --- |",
        f"| Intents evaluated | {summary['n']} × {summary['runs']} run(s) |",
        f"| Task success (mean ± sd) | {summary['success_mean']*100:.1f}% ± {summary['success_sd']*100:.1f}% |",
        f"| Constraint violations | {summary['total_violations']} (target: 0) |",
        f"| Clarify accuracy | {summary['clarify_mean']*100:.1f}% |",
        f"| Avg tool calls / task | {summary['avg_tool_calls']:.2f} |",
        f"| Latency p50 / p95 | {summary['p50_s']:.3f}s / {summary['p95_s']:.3f}s |",
        f"| Cost / task | ₹{summary['cost_inr_per_task']:.4f} / ${summary['cost_usd_per_task']:.6f} |",
        "",
    ]
    if summary["named_failures"]:
        lines.append("#### Named Failures")
        lines.append("")
        for f in summary["named_failures"]:
            lines.append(f"- `{f['id']}` ({f['category']}): {f['failure_reason']}")
    else:
        lines.append("#### Named Failures\n\nNone in this run.")
    return "\n".join(lines)


async def main_async(args: argparse.Namespace) -> None:
    import os

    os.environ["LLM_PROVIDER"] = args.provider
    from backend.app.config import reset_settings_cache
    reset_settings_cache()

    await init_db()
    await seed_database(reset=False)

    if args.intents:
        intents_path = Path(args.intents)
    else:
        intents_path = resolve_data_dir() / "intents.json"
    all_intents = json.loads(intents_path.read_text(encoding="utf-8"))
    selected = all_intents[: args.n]

    dataset_label = args.dataset or ("synthetic" if "synthetic" in str(intents_path).lower() else "official")
    run_outputs = []
    for _ in range(args.runs):
        run_outputs.append(await run_once(selected))

    rates = [r["success_rate"] for r in run_outputs]
    clarifies = [r["clarify_accuracy"] for r in run_outputs]
    summary = {
        "timestamp": datetime.now(timezone.utc).isoformat(),
        "provider": args.provider,
        "dataset": dataset_label,
        "intents_file": str(intents_path),
        "seed": args.seed,
        "runs": args.runs,
        "n": len(selected),
        "success_mean": round(statistics.mean(rates), 4),
        "success_sd": round(statistics.pstdev(rates), 4) if len(rates) > 1 else 0.0,
        "total_violations": sum(r["constraint_violations"] for r in run_outputs),
        "clarify_mean": round(statistics.mean(clarifies), 4),
        "avg_tool_calls": round(statistics.mean(r["avg_tool_calls"] for r in run_outputs), 2),
        "p50_s": round(statistics.mean(r["latency_p50_s"] for r in run_outputs), 4),
        "p95_s": round(statistics.mean(r["latency_p95_s"] for r in run_outputs), 4),
        "cost_usd_per_task": round(statistics.mean(r["cost_usd_per_task"] for r in run_outputs), 6),
        "cost_inr_per_task": round(statistics.mean(r["cost_inr_per_task"] for r in run_outputs), 4),
        "named_failures": run_outputs[-1]["failures"],
        "run_details": run_outputs,
    }

    RESULTS_DIR.mkdir(parents=True, exist_ok=True)
    date_tag = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    stem = f"{date_tag}_{args.provider}_{dataset_label}"
    out_file = RESULTS_DIR / f"{stem}.json"
    md_file = RESULTS_DIR / f"{stem}.md"
    out_file.write_text(json.dumps(summary, indent=2), encoding="utf-8")

    md = render_markdown(summary)
    md_file.write_text(md + "\n", encoding="utf-8")
    print(md)
    print(f"\nSaved JSON report to {out_file}")
    print(f"Saved Markdown report to {md_file}")


def main() -> None:
    parser = argparse.ArgumentParser(description="Run Twiggy Genie end-to-end evals")
    parser.add_argument("--intents", default=None, help="Auto-detects data/intents.json or data/synthetic/intents.json")
    parser.add_argument("--provider", default="deterministic", help="deterministic | gemini | groq | openai")
    parser.add_argument("--dataset", default=None, help="Dataset label used in report filename (e.g. synthetic | official)")
    parser.add_argument("--n", type=int, default=40)
    parser.add_argument("--runs", type=int, default=3)
    parser.add_argument("--seed", type=int, default=7)
    args = parser.parse_args()
    asyncio.run(main_async(args))


if __name__ == "__main__":
    main()
