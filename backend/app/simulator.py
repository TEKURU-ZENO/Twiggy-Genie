"""Async order lifecycle simulator: PLACED -> ACCEPTED -> PREPARING -> OUT_FOR_DELIVERY -> DELIVERED."""

from __future__ import annotations

import asyncio
import logging
from datetime import datetime, timezone
from typing import Optional

from sqlalchemy import select
from sqlalchemy.orm import selectinload

from backend.app.auth import ensure_utc
from backend.app.config import get_settings
from backend.app.db import get_session_factory
from backend.app.eta import simulator_stage_offsets
from backend.app.events import broker
from backend.app.models import Order, OrderEvent

logger = logging.getLogger("twiggy.simulator")

STAGE_SEQUENCE = ("ACCEPTED", "PREPARING", "OUT_FOR_DELIVERY", "DELIVERED")
STAGE_NOTES = {
    "ACCEPTED": "Restaurant accepted your order.",
    "PREPARING": "Kitchen is preparing your dishes.",
    "OUT_FOR_DELIVERY": "Delivery partner picked up your order.",
    "DELIVERED": "Order delivered. Enjoy your meal!",
}
ACTIVE_STATUSES = ("PLACED", "ACCEPTED", "PREPARING", "OUT_FOR_DELIVERY")


async def advance_orders_once(now: Optional[datetime] = None) -> int:
    """Advance any active orders whose simulated elapsed time reached the next stage.

    Returns the number of state transitions written. Callable directly in tests
    with a synthetic `now` timestamp for deterministic verification.
    """
    settings = get_settings()
    sim_speed = max(float(settings.sim_speed), 0.001)
    ref_now = now or datetime.now(timezone.utc)
    transitions = 0
    published: list[tuple[str, dict]] = []

    factory = get_session_factory()
    async with factory() as session:
        result = await session.execute(
            select(Order)
            .options(selectinload(Order.events))
            .where(Order.status.in_(ACTIVE_STATUSES))
        )
        orders = result.scalars().all()

        for order in orders:
            placed_at = ensure_utc(order.placed_at)
            elapsed_sec = max(0.0, (ref_now - placed_at).total_seconds())
            sim_elapsed_min = (elapsed_sec / 60.0) * sim_speed
            offsets = simulator_stage_offsets(order.eta_min)

            seen_statuses = {ev.status for ev in order.events}
            for stage in STAGE_SEQUENCE:
                if stage in seen_statuses:
                    continue
                if sim_elapsed_min >= offsets[stage]:
                    ev_time = ref_now
                    order.status = stage
                    session.add(
                        OrderEvent(
                            order_id=order.id,
                            status=stage,
                            note=STAGE_NOTES[stage],
                            at=ev_time,
                        )
                    )
                    transitions += 1
                    published.append(
                        (
                            order.user_id,
                            {
                                "order_id": order.id,
                                "status": stage,
                                "note": STAGE_NOTES[stage],
                                "at": ev_time.isoformat(),
                                "eta_min": order.eta_min,
                            },
                        )
                    )
                else:
                    break

        if transitions > 0:
            await session.commit()

    for user_id, payload in published:
        await broker.publish(user_id, payload)
    return transitions


async def run_simulator_loop(stop_event: asyncio.Event) -> None:
    settings = get_settings()
    interval = max(0.2, float(settings.sim_poll_interval_seconds))
    logger.info("Order simulator started (sim_speed=%s, interval=%.2fs)", settings.sim_speed, interval)
    while not stop_event.is_set():
        try:
            await advance_orders_once()
        except Exception:
            logger.exception("Order simulator tick failed")
        try:
            await asyncio.wait_for(stop_event.wait(), timeout=interval)
        except asyncio.TimeoutError:
            pass
    logger.info("Order simulator stopped")
