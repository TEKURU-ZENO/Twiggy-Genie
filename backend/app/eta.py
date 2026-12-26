"""Deterministic ETA calculation and opening-hours evaluation (including past-midnight)."""

from __future__ import annotations

import math
from datetime import datetime, time, timedelta, timezone
from typing import Iterable, Optional, Sequence, Tuple
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from backend.app.config import AREA_CENTROIDS, CITY_CENTROIDS, CITY_SPEED_KMPH, get_settings

try:
    IST = ZoneInfo("Asia/Kolkata")
except ZoneInfoNotFoundError:
    # IST has no daylight saving time, so UTC+05:30 is exact everywhere (incl. Windows without tzdata).
    IST = timezone(timedelta(hours=5, minutes=30), name="IST")


def now_ist() -> datetime:
    """Current IST time, or today at FIXED_CLOCK_IST for reproducible evals (never in production)."""
    now = datetime.now(IST)
    settings = get_settings()
    fixed = _parse_hhmm(settings.fixed_clock_ist)
    if fixed is None or settings.env.strip().lower() == "production":
        return now
    return now.replace(hour=fixed.hour, minute=fixed.minute, second=0, microsecond=0)


def haversine_km(lat1: float, lng1: float, lat2: float, lng2: float) -> float:
    """Great-circle distance in kilometers."""
    r = 6371.0
    phi1 = math.radians(lat1)
    phi2 = math.radians(lat2)
    d_phi = math.radians(lat2 - lat1)
    d_lambda = math.radians(lng2 - lng1)
    a = (
        math.sin(d_phi / 2.0) ** 2
        + math.cos(phi1) * math.cos(phi2) * math.sin(d_lambda / 2.0) ** 2
    )
    c = 2.0 * math.atan2(math.sqrt(a), math.sqrt(max(0.0, 1.0 - a)))
    return r * c


def resolve_coords(
    city: str,
    area: Optional[str] = None,
    lat: Optional[float] = None,
    lng: Optional[float] = None,
) -> Tuple[float, float]:
    if lat is not None and lng is not None:
        return float(lat), float(lng)
    city_key = (city or "bengaluru").strip().lower()
    if area:
        area_key = area.strip().lower()
        if (city_key, area_key) in AREA_CENTROIDS:
            return AREA_CENTROIDS[(city_key, area_key)]
    return CITY_CENTROIDS.get(city_key, CITY_CENTROIDS["bengaluru"])


def city_speed_kmph(city: str) -> float:
    settings = get_settings()
    return CITY_SPEED_KMPH.get((city or "").strip().lower(), settings.eta_default_city_speed_kmph)


def compute_eta_min(
    *,
    prep_times_min: Sequence[int],
    restaurant_lat: float,
    restaurant_lng: float,
    user_lat: float,
    user_lng: float,
    city: str,
) -> int:
    """Compute delivery ETA in whole minutes:

    ETA = max(prep_d) + pickup_min + ceil(60 * (road_factor * haversine_km) / city_speed_kmph)
    """
    settings = get_settings()
    prep_min = max(prep_times_min) if prep_times_min else 15
    straight_km = haversine_km(restaurant_lat, restaurant_lng, user_lat, user_lng)
    road_km = settings.eta_road_factor * straight_km
    speed = city_speed_kmph(city)
    travel_min = math.ceil(60.0 * road_km / speed) if road_km > 0 else 0
    return int(prep_min + settings.eta_pickup_min + travel_min)


def median_prep_min(prep_times: Iterable[int], default: int = 15) -> int:
    vals = sorted(int(p) for p in prep_times if p is not None and p >= 0)
    if not vals:
        return default
    mid = len(vals) // 2
    if len(vals) % 2 == 1:
        return vals[mid]
    return math.ceil((vals[mid - 1] + vals[mid]) / 2)


def _parse_hhmm(value: str) -> Optional[time]:
    if not value or ":" not in value:
        return None
    try:
        parts = value.strip().split(":")
        return time(hour=int(parts[0]) % 24, minute=int(parts[1]) % 60)
    except (ValueError, IndexError):
        return None


def is_restaurant_open(
    *,
    is_open_flag: bool,
    opens_at: Optional[str] = None,
    closes_at: Optional[str] = None,
    at_time: Optional[datetime] = None,
) -> bool:
    """Evaluate restaurant availability including midnight-crossing hours (e.g., 18:00 -> 02:00).

    Explicit `is_open_flag=False` always wins (manual closure / outage).
    If opening hours are missing, fall back to `is_open_flag`.
    """
    if not is_open_flag:
        return False
    if not opens_at or not closes_at:
        return True

    t_open = _parse_hhmm(opens_at)
    t_close = _parse_hhmm(closes_at)
    if t_open is None or t_close is None:
        return True

    # 24-hour restaurant
    if t_open == t_close:
        return True

    now_local = at_time.astimezone(IST) if at_time and at_time.tzinfo else (at_time or now_ist())
    current = now_local.time().replace(tzinfo=None)

    if t_open < t_close:
        return t_open <= current < t_close
    # Midnight-crossing window, e.g., 18:00 to 02:00
    return current >= t_open or current < t_close


def next_opening(
    *,
    is_open_flag: bool,
    opens_at: Optional[str] = None,
    closes_at: Optional[str] = None,
    at_time: Optional[datetime] = None,
) -> Optional[datetime]:
    """When a restaurant that is shut by its hours opens next (IST); None if open or closed indefinitely."""
    if not is_open_flag or is_restaurant_open(
        is_open_flag=is_open_flag, opens_at=opens_at, closes_at=closes_at, at_time=at_time
    ):
        return None
    t_open = _parse_hhmm(opens_at or "")
    if t_open is None:
        return None
    now_local = at_time or now_ist()
    now_local = now_local.astimezone(IST) if now_local.tzinfo else now_local.replace(tzinfo=IST)
    opening = now_local.replace(hour=t_open.hour, minute=t_open.minute, second=0, microsecond=0)
    return opening if opening > now_local else opening + timedelta(days=1)


def compute_meal_slot(at_time: Optional[datetime] = None) -> str:
    """Time-of-day meal slot for bonus ranking boost."""
    now_local = at_time or now_ist()
    if now_local.tzinfo is not None:
        now_local = now_local.astimezone(IST)
    hour = now_local.hour
    if 6 <= hour < 11:
        return "breakfast"
    if 11 <= hour < 15:
        return "lunch"
    if 15 <= hour < 19:
        return "snacks"
    return "dinner"


def simulator_stage_offsets(eta_min: int) -> dict[str, int]:
    """Return simulated elapsed-minute offsets for each order transition."""
    eta = max(eta_min, 10)
    accepted = max(1, round(eta * 0.02))
    preparing = max(accepted + 1, round(eta * 0.08))
    out_for_delivery = max(preparing + 1, round(eta * 0.60))
    delivered = max(out_for_delivery + 1, eta)
    return {
        "ACCEPTED": accepted,
        "PREPARING": preparing,
        "OUT_FOR_DELIVERY": out_for_delivery,
        "DELIVERED": delivered,
    }


def eta_remaining_min(
    placed_at: datetime,
    eta_min: int,
    status: str,
    *,
    sim_speed: float = 1.0,
    now: Optional[datetime] = None,
) -> int:
    if status in {"DELIVERED", "CANCELLED"}:
        return 0
    ref = now or datetime.now(placed_at.tzinfo)
    elapsed_sec = max(0.0, (ref - placed_at).total_seconds())
    simulated_min = (elapsed_sec / 60.0) * max(sim_speed, 0.001)
    return max(0, math.ceil(eta_min - simulated_min))


def utc_plus(seconds: int, base: Optional[datetime] = None) -> datetime:
    from datetime import timezone
    ref = base or datetime.now(timezone.utc)
    return ref + timedelta(seconds=seconds)
