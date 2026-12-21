"""Deterministic ETA formula and opening-hours edge cases (including past midnight)."""

from __future__ import annotations

import math
from datetime import datetime
from backend.app.eta import (
    IST,
    compute_eta_min,
    compute_meal_slot,
    haversine_km,
    is_restaurant_open,
    median_prep_min,
    simulator_stage_offsets,
)


def test_eta_formula_exact_calculation():
    # Same coordinate -> travel = 0, ETA = max(prep) + 5
    eta_zero = compute_eta_min(
        prep_times_min=[12, 18, 10],
        restaurant_lat=12.9784,
        restaurant_lng=77.6408,
        user_lat=12.9784,
        user_lng=77.6408,
        city="bengaluru",
    )
    assert eta_zero == 23

    # Distinct points in Bengaluru (18 km/h) vs Delhi (22 km/h)
    dist = haversine_km(12.9784, 77.6408, 12.9352, 77.6245)
    expected_blr = 20 + 5 + math.ceil(60 * (1.3 * dist) / 18.0)
    actual_blr = compute_eta_min(
        prep_times_min=[15, 20],
        restaurant_lat=12.9784,
        restaurant_lng=77.6408,
        user_lat=12.9352,
        user_lng=77.6245,
        city="bengaluru",
    )
    assert actual_blr == expected_blr

    expected_del = 20 + 5 + math.ceil(60 * (1.3 * dist) / 22.0)
    actual_del = compute_eta_min(
        prep_times_min=[15, 20],
        restaurant_lat=12.9784,
        restaurant_lng=77.6408,
        user_lat=12.9352,
        user_lng=77.6245,
        city="delhi",
    )
    assert actual_del == expected_del
    assert actual_del <= actual_blr


def test_median_prep_min():
    assert median_prep_min([10, 20, 30]) == 20
    assert median_prep_min([10, 15, 20, 25]) == 18
    assert median_prep_min([]) == 15


def test_opening_hours_including_past_midnight():
    # Manual closed flag always wins
    assert is_restaurant_open(is_open_flag=False, opens_at="00:00", closes_at="00:00") is False
    # 24-hour restaurant
    assert is_restaurant_open(is_open_flag=True, opens_at="00:00", closes_at="00:00") is True
    # Normal daytime window
    assert is_restaurant_open(
        is_open_flag=True, opens_at="09:00", closes_at="22:00",
        at_time=datetime(2026, 12, 21, 14, 0, tzinfo=IST),
    ) is True
    assert is_restaurant_open(
        is_open_flag=True, opens_at="09:00", closes_at="22:00",
        at_time=datetime(2026, 12, 21, 23, 0, tzinfo=IST),
    ) is False
    # Past-midnight window: 18:00 -> 02:00
    assert is_restaurant_open(
        is_open_flag=True, opens_at="18:00", closes_at="02:00",
        at_time=datetime(2026, 12, 21, 23, 30, tzinfo=IST),
    ) is True
    assert is_restaurant_open(
        is_open_flag=True, opens_at="18:00", closes_at="02:00",
        at_time=datetime(2026, 12, 22, 1, 15, tzinfo=IST),
    ) is True
    assert is_restaurant_open(
        is_open_flag=True, opens_at="18:00", closes_at="02:00",
        at_time=datetime(2026, 12, 22, 3, 0, tzinfo=IST),
    ) is False


def test_meal_slots_and_simulator_offsets():
    assert compute_meal_slot(datetime(2026, 12, 21, 8, 30, tzinfo=IST)) == "breakfast"
    assert compute_meal_slot(datetime(2026, 12, 21, 13, 0, tzinfo=IST)) == "lunch"
    assert compute_meal_slot(datetime(2026, 12, 21, 17, 0, tzinfo=IST)) == "snacks"
    assert compute_meal_slot(datetime(2026, 12, 21, 21, 0, tzinfo=IST)) == "dinner"

    offsets = simulator_stage_offsets(30)
    assert offsets["ACCEPTED"] < offsets["PREPARING"] < offsets["OUT_FOR_DELIVERY"] < offsets["DELIVERED"]
    assert offsets["DELIVERED"] == 30
