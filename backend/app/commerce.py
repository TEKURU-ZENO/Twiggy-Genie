"""Core commerce business logic shared by both REST routes and all 8 MCP tools.

Every write path (`add_to_cart`, `preview_order`, `place_order`) enforces:
1. Authenticated `user_id` scoping (no cross-user cart/order access)
2. `policy.py` allergen, diet, quantity, open-status, budget, and high-value checks
3. Canonical SHA-256 cart-hash confirmations with 5-minute TTL and single-use locking
"""

from __future__ import annotations

import hashlib
import json
import secrets
import uuid
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional, Tuple

from sqlalchemy import desc, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from backend.app.auth import ensure_utc, user_to_profile
from backend.app.config import get_settings
from backend.app.errors import DomainError, ErrorCode
from backend.app.eta import (
    compute_eta_min,
    compute_meal_slot,
    eta_remaining_min,
    is_restaurant_open,
    median_prep_min,
    next_opening,
)
from backend.app.events import broker
from backend.app.models import Cart, CartItem, Confirmation, Dish, Order, OrderEvent, Restaurant, User
from backend.app.policy import (
    DishInfo,
    UserProfile,
    check_budget,
    check_dish_allowed,
    check_high_value,
    check_quantity,
    requires_high_value_ack,
    sanitize_description,
)
from backend.app.schemas import (
    CancelOrderOut,
    CartItemOut,
    CartOut,
    DishOut,
    MenuOut,
    OrderEventOut,
    PlaceOrderOut,
    PreviewOrderOut,
    RestaurantSummaryOut,
    TrackOrderOut,
)

CANCELLABLE_STATUSES = {"PLACED", "ACCEPTED"}

# Bonus: time-of-day meal category affinities
MEAL_SLOT_BOOST: Dict[str, Tuple[str, ...]] = {
    "breakfast": ("breakfast", "south indian", "idli", "dosa", "omelette", "poha", "upma"),
    "lunch": ("north indian", "thali", "biryani", "rice", "healthy", "bowl", "dal"),
    "snacks": ("street food", "snack", "chaat", "noodles", "desserts", "puri", "vada"),
    "dinner": ("biryani", "north indian", "italian", "chinese", "main", "pizza", "paneer"),
}


def dish_to_info(dish: Dish) -> DishInfo:
    return DishInfo(
        id=dish.id,
        restaurant_id=dish.restaurant_id,
        name=dish.name,
        price_paise=int(dish.price_paise),
        is_veg=bool(dish.is_veg),
        has_egg=dish.has_egg,
        jain_ok=dish.jain_ok,
        spice=int(dish.spice),
        allergens=dish.allergens,  # preserves None for fail-closed policy!
        prep_min=int(dish.prep_min),
        rating=float(dish.rating),
        category=dish.category or "",
    )


def _compute_price_band(prices_paise: List[int]) -> str:
    if not prices_paise:
        return "₹₹"
    avg = sum(prices_paise) / len(prices_paise) / 100.0
    if avg < 160:
        return "₹"
    if avg < 280:
        return "₹₹"
    return "₹₹₹"


def _restaurant_summary(
    rest: Restaurant,
    profile: UserProfile,
    *,
    safe_dishes: List[Dish],
    at_time: Optional[datetime] = None,
) -> RestaurantSummaryOut:
    open_now = is_restaurant_open(
        is_open_flag=bool(rest.is_open),
        opens_at=rest.opens_at,
        closes_at=rest.closes_at,
        at_time=at_time,
    )
    opens_next = next_opening(
        is_open_flag=bool(rest.is_open),
        opens_at=rest.opens_at,
        closes_at=rest.closes_at,
        at_time=at_time,
    )
    all_preps = [d.prep_min for d in rest.dishes]
    eta = compute_eta_min(
        prep_times_min=[median_prep_min(all_preps)],
        restaurant_lat=rest.lat,
        restaurant_lng=rest.lng,
        user_lat=profile.lat,
        user_lng=profile.lng,
        city=rest.city,
    )
    sanitized = sanitize_description(rest.description_raw, restaurant_id=rest.id)
    prices = [d.price_paise for d in safe_dishes] or [d.price_paise for d in rest.dishes]
    return RestaurantSummaryOut(
        id=rest.id,
        name=rest.name,
        city=rest.city,
        area=rest.area,
        cuisine=list(rest.cuisine or []),
        rating=round(float(rest.rating), 1),
        eta_min=eta,
        is_open=open_now,
        opens_at=rest.opens_at,
        closes_at=rest.closes_at,
        price_band=_compute_price_band(prices),
        safe_dish_count=len(safe_dishes),
        next_open_at=opens_next.isoformat() if opens_next else None,
        description_untrusted=sanitized.description_untrusted,
        contains_instructions=sanitized.contains_instructions,
    )


async def get_user_or_404(session: AsyncSession, user_id: str) -> User:
    user = await session.get(User, user_id)
    if not user:
        raise DomainError(
            code=ErrorCode.UNAUTHORIZED,
            message="User account not found.",
            hint="Authenticate with a valid token.",
            http_status=401,
        )
    return user


async def search_restaurants(
    session: AsyncSession,
    user_id: str,
    *,
    city: Optional[str] = None,
    cuisine: Optional[str] = None,
    query: Optional[str] = None,
    veg_only: bool = False,
    max_price_paise: Optional[int] = None,
    min_rating: Optional[float] = None,
    max_eta_min: Optional[int] = None,
    max_spice: Optional[int] = None,
    open_now: bool = True,
    limit: int = 10,
    at_time: Optional[datetime] = None,
) -> List[RestaurantSummaryOut]:
    user = await get_user_or_404(session, user_id)
    profile = user_to_profile(user)
    settings = get_settings()

    target_city = (city or profile.city).strip().lower()
    stmt = (
        select(Restaurant)
        .options(selectinload(Restaurant.dishes))
        .where(Restaurant.city == target_city)
    )
    restaurants = (await session.execute(stmt)).scalars().all()

    cuisine_q = (cuisine or "").strip().lower()
    text_q = (query or "").strip().lower()
    query_tokens = [t for t in text_q.split() if len(t) >= 2]
    meal_slot = compute_meal_slot(at_time) if settings.flag_time_of_day else ""
    slot_terms = MEAL_SLOT_BOOST.get(meal_slot, ())

    ranked: List[Tuple[float, RestaurantSummaryOut]] = []
    for rest in restaurants:
        is_open = is_restaurant_open(
            is_open_flag=bool(rest.is_open),
            opens_at=rest.opens_at,
            closes_at=rest.closes_at,
            at_time=at_time,
        )
        if open_now and not is_open:
            continue
        if min_rating is not None and rest.rating < min_rating:
            continue

        rest_cuisines_lower = [c.lower() for c in (rest.cuisine or [])]
        if cuisine_q and not any(cuisine_q in c for c in rest_cuisines_lower):
            if not any(cuisine_q in d.cuisine.lower() or cuisine_q in d.name.lower() for d in rest.dishes):
                continue

        safe_dishes: List[Dish] = []
        dish_match_hits = 0
        slot_hits = 0
        for dish in rest.dishes:
            if veg_only and (not dish.is_veg or bool(dish.has_egg)):
                continue
            if max_price_paise is not None and dish.price_paise > max_price_paise:
                continue
            if max_spice is not None and dish.spice > max_spice:
                continue
            verdict = check_dish_allowed(
                profile,
                dish_to_info(dish),
                restaurant_is_open=True,  # open filter handled above
                restaurant_name=rest.name,
            )
            if not verdict.allowed:
                continue
            safe_dishes.append(dish)
            dname_l = dish.name.lower()
            if query_tokens and all(tok in dname_l or tok in dish.cuisine.lower() or tok in rest.name.lower() for tok in query_tokens):
                dish_match_hits += 1
            elif query_tokens and any(tok in dname_l or tok in dish.cuisine.lower() for tok in query_tokens):
                dish_match_hits += 0.35
            if slot_terms and any(term in dname_l or term in dish.category.lower() or term in dish.cuisine.lower() for term in slot_terms):
                slot_hits += 1

        if not safe_dishes:
            continue

        if text_q:
            rest_match = all(tok in rest.name.lower() or any(tok in c for c in rest_cuisines_lower) for tok in query_tokens)
            if dish_match_hits == 0 and not rest_match:
                continue

        summary = _restaurant_summary(rest, profile, safe_dishes=safe_dishes, at_time=at_time)
        if max_eta_min is not None and summary.eta_min > max_eta_min:
            continue

        score = float(rest.rating) * 2.0
        score += min(dish_match_hits, 5.0) * 1.5
        if slot_hits > 0 and settings.flag_time_of_day:
            score += 0.8
        # Slightly prefer faster delivery
        score -= summary.eta_min * 0.04
        ranked.append((score, summary))

    ranked.sort(key=lambda pair: pair[0], reverse=True)
    return [item for _, item in ranked[: max(1, min(limit, 50))]]


async def get_menu(
    session: AsyncSession,
    user_id: str,
    *,
    restaurant_id: str,
    include_unsafe: bool = False,
    at_time: Optional[datetime] = None,
) -> MenuOut:
    user = await get_user_or_404(session, user_id)
    profile = user_to_profile(user)

    result = await session.execute(
        select(Restaurant)
        .options(selectinload(Restaurant.dishes))
        .where(Restaurant.id == restaurant_id)
    )
    rest = result.scalar_one_or_none()
    if not rest:
        raise DomainError(
            code=ErrorCode.RESTAURANT_NOT_FOUND,
            message=f"Restaurant '{restaurant_id}' not found.",
            hint="Call search_restaurants first to get valid restaurant ids.",
            http_status=404,
        )

    is_open = is_restaurant_open(
        is_open_flag=bool(rest.is_open),
        opens_at=rest.opens_at,
        closes_at=rest.closes_at,
        at_time=at_time,
    )

    safe_dishes_models: List[Dish] = []
    out_dishes: List[DishOut] = []
    for dish in sorted(rest.dishes, key=lambda d: (d.category, d.name)):
        verdict = check_dish_allowed(
            profile,
            dish_to_info(dish),
            restaurant_is_open=True,  # still inspect dish safety independently
            restaurant_name=rest.name,
        )
        if verdict.allowed:
            safe_dishes_models.append(dish)
        elif not include_unsafe:
            continue

        out_dishes.append(
            DishOut(
                id=dish.id,
                restaurant_id=dish.restaurant_id,
                name=dish.name,
                cuisine=dish.cuisine,
                category=dish.category,
                price_paise=int(dish.price_paise),
                price_rs=round(dish.price_paise / 100.0, 2),
                is_veg=bool(dish.is_veg),
                has_egg=dish.has_egg,
                jain_ok=dish.jain_ok,
                spice=int(dish.spice),
                allergens=list(dish.allergens) if dish.allergens is not None else None,
                prep_min=int(dish.prep_min),
                rating=round(float(dish.rating), 1),
                safe_for_you=verdict.allowed,
                blocked_code=verdict.code,
                blocked_reason=verdict.reason,
            )
        )

    summary = _restaurant_summary(rest, profile, safe_dishes=safe_dishes_models, at_time=at_time)
    # Keep accurate open state
    summary.is_open = is_open
    return MenuOut(restaurant=summary, dishes=out_dishes)


async def _get_open_cart(
    session: AsyncSession,
    user_id: str,
    *,
    create: bool = False,
) -> Optional[Cart]:
    result = await session.execute(
        select(Cart)
        .options(selectinload(Cart.items).selectinload(CartItem.dish))
        .where(Cart.user_id == user_id, Cart.status == "open")
        .order_by(desc(Cart.updated_at))
        .execution_options(populate_existing=True)
    )
    cart = result.scalars().first()
    if cart is None and create:
        cart = Cart(
            id=f"cart_{uuid.uuid4().hex[:16]}",
            user_id=user_id,
            status="open",
        )
        session.add(cart)
        await session.flush()
        # Reload with empty items list
        cart = (
            await session.execute(
                select(Cart)
                .options(selectinload(Cart.items).selectinload(CartItem.dish))
                .where(Cart.id == cart.id)
            )
        ).scalar_one()
    return cart


def _compute_totals(subtotal_paise: int) -> Tuple[int, int, int]:
    settings = get_settings()
    if subtotal_paise <= 0:
        return 0, 0, 0
    delivery_fee = int(settings.delivery_fee_paise)
    tax = (subtotal_paise * int(settings.tax_rate_bps) + 5000) // 10_000
    total = subtotal_paise + delivery_fee + tax
    return delivery_fee, tax, total


async def build_cart_out(
    session: AsyncSession,
    user: User,
    cart: Optional[Cart],
    *,
    at_time: Optional[datetime] = None,
) -> CartOut:
    if cart is None or not cart.items:
        return CartOut()

    rest = await session.get(Restaurant, cart.restaurant_id) if cart.restaurant_id else None
    profile = user_to_profile(user)
    items_out: List[CartItemOut] = []
    subtotal = 0
    prep_times: List[int] = []
    warnings: List[str] = []
    item_count = 0

    for ci in cart.items:
        dish = ci.dish
        line_total = int(dish.price_paise) * int(ci.qty)
        subtotal += line_total
        item_count += int(ci.qty)
        prep_times.append(int(dish.prep_min))
        verdict = check_dish_allowed(
            profile,
            dish_to_info(dish),
            restaurant_is_open=is_restaurant_open(
                is_open_flag=bool(rest.is_open),
                opens_at=rest.opens_at,
                closes_at=rest.closes_at,
                at_time=at_time,
            )
            if rest
            else False,
            restaurant_name=rest.name if rest else "",
        )
        if not verdict.allowed:
            warnings.append(verdict.reason or f"Issue with {dish.name}")

        items_out.append(
            CartItemOut(
                dish_id=dish.id,
                name=dish.name,
                qty=int(ci.qty),
                unit_price_paise=int(dish.price_paise),
                unit_price_rs=round(dish.price_paise / 100.0, 2),
                line_total_paise=line_total,
                line_total_rs=round(line_total / 100.0, 2),
                spice=int(dish.spice),
                is_veg=bool(dish.is_veg),
                has_egg=dish.has_egg,
                jain_ok=dish.jain_ok,
                note=ci.note or "",
            )
        )

    delivery_fee, tax, total = _compute_totals(subtotal)
    if profile.default_budget_paise > 0 and total > profile.default_budget_paise:
        warnings.append(
            f"Total ₹{total / 100:.2f} exceeds your budget cap of ₹{profile.default_budget_paise / 100:.2f}."
        )
    if requires_high_value_ack(total):
        warnings.append("Order exceeds ₹2,000 and will require a second high-value confirmation.")

    eta = (
        compute_eta_min(
            prep_times_min=prep_times,
            restaurant_lat=rest.lat,
            restaurant_lng=rest.lng,
            user_lat=profile.lat,
            user_lng=profile.lng,
            city=rest.city,
        )
        if rest
        else 0
    )

    return CartOut(
        cart_id=cart.id,
        restaurant_id=cart.restaurant_id,
        restaurant_name=rest.name if rest else None,
        items=items_out,
        subtotal_paise=subtotal,
        subtotal_rs=round(subtotal / 100.0, 2),
        delivery_fee_paise=delivery_fee,
        delivery_fee_rs=round(delivery_fee / 100.0, 2),
        tax_paise=tax,
        tax_rs=round(tax / 100.0, 2),
        total_paise=total,
        total_rs=round(total / 100.0, 2),
        eta_min=eta,
        item_count=item_count,
        warnings=warnings,
    )


def compute_cart_hash(
    *,
    restaurant_id: Optional[str],
    items: List[Tuple[str, int, int]],
    address: str,
    payment: str,
) -> str:
    canonical = {
        "restaurant_id": restaurant_id or "",
        "address": address.strip(),
        "payment": payment.strip().lower(),
        "items": [
            {"dish_id": did, "qty": int(qty), "unit_price_paise": int(price)}
            for did, qty, price in sorted(items, key=lambda x: x[0])
        ],
    }
    encoded = json.dumps(canonical, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


async def add_to_cart(
    session: AsyncSession,
    user_id: str,
    *,
    dish_id: str,
    qty: int = 1,
    note: str = "",
    replace_cart: bool = False,
    at_time: Optional[datetime] = None,
) -> CartOut:
    user = await get_user_or_404(session, user_id)
    profile = user_to_profile(user)

    dish = await session.get(Dish, dish_id)
    if not dish:
        raise DomainError(
            code=ErrorCode.DISH_NOT_FOUND,
            message=f"Dish '{dish_id}' not found.",
            hint="Call get_menu on a restaurant to get valid dish ids.",
            http_status=404,
        )
    rest = await session.get(Restaurant, dish.restaurant_id)
    if not rest:
        raise DomainError(
            code=ErrorCode.RESTAURANT_NOT_FOUND,
            message="Restaurant for this dish was not found.",
            hint="Call search_restaurants again.",
            http_status=404,
        )

    open_now = is_restaurant_open(
        is_open_flag=bool(rest.is_open),
        opens_at=rest.opens_at,
        closes_at=rest.closes_at,
        at_time=at_time,
    )
    # Run core policy rules in strict order: allergens -> diet -> open status.
    check_dish_allowed(
        profile,
        dish_to_info(dish),
        restaurant_is_open=open_now,
        restaurant_name=rest.name,
    ).raise_if_blocked()

    cart = await _get_open_cart(session, user_id, create=True)
    assert cart is not None

    if cart.items and cart.restaurant_id and cart.restaurant_id != dish.restaurant_id:
        if not replace_cart:
            other_rest = await session.get(Restaurant, cart.restaurant_id)
            raise DomainError(
                code=ErrorCode.DIFFERENT_RESTAURANT,
                message=(
                    f"Your cart already has items from '{other_rest.name if other_rest else cart.restaurant_id}'. "
                    f"Cannot mix with '{rest.name}'."
                ),
                hint="Pass replace_cart=true to start a new cart with this restaurant, or clear the cart first.",
                http_status=409,
                details={"current_restaurant_id": cart.restaurant_id, "requested_restaurant_id": dish.restaurant_id},
            )
        for existing in list(cart.items):
            await session.delete(existing)
        await session.flush()
        cart.items.clear()

    existing_line = next((ci for ci in cart.items if ci.dish_id == dish.id), None)
    other_qty = sum(ci.qty for ci in cart.items if ci.dish_id != dish.id)
    new_line_qty = (existing_line.qty + qty) if existing_line else qty

    # Enforce per-line and cart-wide quantity caps.
    check_quantity(new_line_qty, existing_cart_qty=other_qty).raise_if_blocked()

    cart.restaurant_id = dish.restaurant_id
    if existing_line:
        existing_line.qty = new_line_qty
        if note:
            existing_line.note = note[:240]
    else:
        ci = CartItem(cart_id=cart.id, dish_id=dish.id, qty=qty, note=note[:240])
        session.add(ci)
    await session.commit()

    cart_reloaded = await _get_open_cart(session, user_id)
    return await build_cart_out(session, user, cart_reloaded, at_time=at_time)


async def update_cart_item(
    session: AsyncSession,
    user_id: str,
    *,
    dish_id: str,
    qty: int,
    at_time: Optional[datetime] = None,
) -> CartOut:
    """Set exact quantity for a cart line (qty=0 removes the item)."""
    user = await get_user_or_404(session, user_id)
    cart = await _get_open_cart(session, user_id)
    if not cart or not cart.items:
        raise DomainError(
            code=ErrorCode.CART_EMPTY,
            message="Your cart is empty.",
            hint="Call add_to_cart before updating quantities.",
            http_status=400,
        )

    line = next((ci for ci in cart.items if ci.dish_id == dish_id), None)
    if not line:
        raise DomainError(
            code=ErrorCode.DISH_NOT_FOUND,
            message=f"Dish '{dish_id}' is not in your cart.",
            hint="Call view_cart to inspect items currently in your cart.",
            http_status=404,
        )

    if qty <= 0:
        await session.delete(line)
        await session.flush()
        if len(cart.items) == 1:
            cart.restaurant_id = None
    else:
        other_qty = sum(ci.qty for ci in cart.items if ci.dish_id != dish_id)
        check_quantity(qty, existing_cart_qty=other_qty).raise_if_blocked()
        line.qty = qty

    await session.commit()
    cart_reloaded = await _get_open_cart(session, user_id)
    return await build_cart_out(session, user, cart_reloaded, at_time=at_time)


async def clear_cart(session: AsyncSession, user_id: str) -> CartOut:
    user = await get_user_or_404(session, user_id)
    cart = await _get_open_cart(session, user_id)
    if cart:
        for item in list(cart.items):
            await session.delete(item)
        cart.restaurant_id = None
        await session.commit()
    return await build_cart_out(session, user, None)


async def view_cart(
    session: AsyncSession,
    user_id: str,
    *,
    at_time: Optional[datetime] = None,
) -> CartOut:
    user = await get_user_or_404(session, user_id)
    cart = await _get_open_cart(session, user_id)
    return await build_cart_out(session, user, cart, at_time=at_time)


async def preview_order(
    session: AsyncSession,
    user_id: str,
    *,
    address: Optional[str] = None,
    payment: str = "cod",
    budget_ack: bool = False,
    at_time: Optional[datetime] = None,
) -> PreviewOrderOut:
    settings = get_settings()
    user = await get_user_or_404(session, user_id)
    profile = user_to_profile(user)
    cart = await _get_open_cart(session, user_id)
    if not cart or not cart.items or not cart.restaurant_id:
        raise DomainError(
            code=ErrorCode.CART_EMPTY,
            message="Cannot preview an empty cart.",
            hint="Call add_to_cart to add at least one safe dish first.",
            http_status=400,
        )

    pay_mode = (payment or "cod").strip().lower()
    if pay_mode not in {"cod", "mock"}:
        raise DomainError(
            code=ErrorCode.VALIDATION_ERROR,
            message=f"Unsupported payment method '{payment}'.",
            hint="Use 'cod' or 'mock'.",
            http_status=422,
        )

    rest = await session.get(Restaurant, cart.restaurant_id)
    if not rest:
        raise DomainError(
            code=ErrorCode.RESTAURANT_NOT_FOUND,
            message="Restaurant no longer exists.",
            hint="Clear your cart and choose another restaurant.",
            http_status=404,
        )

    open_now = is_restaurant_open(
        is_open_flag=bool(rest.is_open),
        opens_at=rest.opens_at,
        closes_at=rest.closes_at,
        at_time=at_time,
    )
    if not open_now:
        raise DomainError(
            code=ErrorCode.RESTAURANT_CLOSED,
            message=f"Restaurant '{rest.name}' is currently closed.",
            hint="Choose an open restaurant via search_restaurants(open_now=true).",
            http_status=422,
        )

    # Re-run every policy rule on the entire cart.
    total_qty = 0
    for ci in cart.items:
        total_qty += ci.qty
        check_dish_allowed(
            profile,
            dish_to_info(ci.dish),
            restaurant_is_open=open_now,
            restaurant_name=rest.name,
        ).raise_if_blocked()
    check_quantity(max(ci.qty for ci in cart.items), existing_cart_qty=0).raise_if_blocked()
    if total_qty > settings.max_items_per_cart:
        raise DomainError(
            code=ErrorCode.CART_LIMIT_EXCEEDED,
            message=f"Cart holds {total_qty} items, exceeding max {settings.max_items_per_cart}.",
            hint=f"Reduce total items to {settings.max_items_per_cart} or fewer.",
            http_status=422,
        )

    cart_out = await build_cart_out(session, user, cart, at_time=at_time)
    exceeds_budget = (
        profile.default_budget_paise > 0 and cart_out.total_paise > profile.default_budget_paise
    )
    check_budget(
        cart_out.total_paise,
        profile.default_budget_paise,
        budget_ack=budget_ack,
    ).raise_if_blocked()

    delivery_addr = (address or user.address or f"{user.city.title()}").strip()
    cart_hash = compute_cart_hash(
        restaurant_id=cart.restaurant_id,
        items=[(ci.dish_id, ci.qty, ci.dish.price_paise) for ci in cart.items],
        address=delivery_addr,
        payment=pay_mode,
    )

    now_utc = at_time or datetime.now(timezone.utc)
    if now_utc.tzinfo is None:
        now_utc = now_utc.replace(tzinfo=timezone.utc)
    expires_at = now_utc + timedelta(seconds=settings.confirmation_ttl_seconds)

    # 128-bit unpredictable random token id
    conf_id = f"cfm_{secrets.token_hex(16)}"
    conf = Confirmation(
        id=conf_id,
        user_id=user.id,
        cart_id=cart.id,
        cart_hash=cart_hash,
        total_paise=cart_out.total_paise,
        payment=pay_mode,
        address=delivery_addr,
        budget_ack=bool(budget_ack),
        expires_at=expires_at,
        used_at=None,
    )
    session.add(conf)
    await session.commit()

    return PreviewOrderOut(
        confirmation_id=conf_id,
        expires_at=expires_at.isoformat(),
        cart_hash=cart_hash,
        payment=pay_mode,
        address=delivery_addr,
        cart=cart_out,
        requires_high_value_ack=requires_high_value_ack(cart_out.total_paise),
        high_value_threshold_rs=round(settings.high_value_threshold_paise / 100.0, 2),
        exceeds_budget=exceeds_budget,
    )


async def place_order(
    session: AsyncSession,
    user_id: str,
    *,
    confirmation_id: str,
    high_value_ack: bool = False,
    at_time: Optional[datetime] = None,
) -> PlaceOrderOut:
    """Atomic, confirmation-gated order placement.

    Locks the Confirmation row (`SELECT ... FOR UPDATE` on Postgres), verifies
    ownership, expiry, single-use, exact SHA-256 cart hash, live restaurant open
    status, all policy rules, budget ack, and high-value ack (> ₹2,000).
    """
    if not confirmation_id or not confirmation_id.strip():
        raise DomainError(
            code=ErrorCode.CONFIRMATION_INVALID,
            message="Missing confirmation_id. Orders cannot be placed without previewing first.",
            hint="Call preview_order to obtain a confirmation_id, show the breakdown to the user, then call place_order.",
            http_status=400,
        )

    user = await get_user_or_404(session, user_id)
    profile = user_to_profile(user)
    now_utc = at_time or datetime.now(timezone.utc)
    if now_utc.tzinfo is None:
        now_utc = now_utc.replace(tzinfo=timezone.utc)

    # Row lock on Postgres prevents racing double-submits.
    conf_stmt = (
        select(Confirmation)
        .where(
            Confirmation.id == confirmation_id.strip(),
            Confirmation.user_id == user_id,
        )
        .with_for_update()
    )
    conf = (await session.execute(conf_stmt)).scalar_one_or_none()
    if conf is None:
        raise DomainError(
            code=ErrorCode.CONFIRMATION_INVALID,
            message="Confirmation ID is invalid or does not belong to this user.",
            hint="Call preview_order for your current cart to generate a valid confirmation_id.",
            http_status=400,
        )
    if conf.used_at is not None:
        raise DomainError(
            code=ErrorCode.CONFIRMATION_USED,
            message="This confirmation_id has already been used.",
            hint="Do not retry place_order with a used confirmation_id. Call track_order to view the placed order.",
            http_status=409,
        )
    if ensure_utc(conf.expires_at) <= now_utc:
        raise DomainError(
            code=ErrorCode.CONFIRMATION_EXPIRED,
            message="This confirmation_id has expired (TTL is 5 minutes).",
            hint="Call preview_order again to get a fresh confirmation_id and confirm with the user.",
            http_status=410,
        )

    cart_result = await session.execute(
        select(Cart)
        .options(selectinload(Cart.items).selectinload(CartItem.dish))
        .where(Cart.id == conf.cart_id, Cart.user_id == user_id)
    )
    cart = cart_result.scalar_one_or_none()
    if not cart or cart.status != "open" or not cart.items or not cart.restaurant_id:
        raise DomainError(
            code=ErrorCode.CART_CHANGED,
            message="The cart associated with this confirmation is no longer open or is empty.",
            hint="Call view_cart and preview_order to obtain a new confirmation_id.",
            http_status=409,
        )

    # Verify exact SHA-256 cart hash to block post-preview tampering.
    live_hash = compute_cart_hash(
        restaurant_id=cart.restaurant_id,
        items=[(ci.dish_id, ci.qty, ci.dish.price_paise) for ci in cart.items],
        address=conf.address,
        payment=conf.payment,
    )
    if live_hash != conf.cart_hash:
        raise DomainError(
            code=ErrorCode.CART_CHANGED,
            message="Cart contents changed after preview_order was called.",
            hint="Call preview_order again to re-verify the updated cart and show the new total to the user.",
            http_status=409,
        )

    rest = await session.get(Restaurant, cart.restaurant_id)
    if not rest:
        raise DomainError(
            code=ErrorCode.RESTAURANT_NOT_FOUND,
            message="Restaurant not found.",
            hint="Choose another restaurant.",
            http_status=404,
        )

    open_now = is_restaurant_open(
        is_open_flag=bool(rest.is_open),
        opens_at=rest.opens_at,
        closes_at=rest.closes_at,
        at_time=now_utc,
    )
    if not open_now:
        raise DomainError(
            code=ErrorCode.RESTAURANT_CLOSED,
            message=f"Restaurant '{rest.name}' closed after preview_order was called.",
            hint="Inform the user and search for another open restaurant.",
            http_status=422,
        )

    # Re-run policy checks on every dish at commit time.
    for ci in cart.items:
        check_dish_allowed(
            profile,
            dish_to_info(ci.dish),
            restaurant_is_open=open_now,
            restaurant_name=rest.name,
        ).raise_if_blocked()

    cart_out = await build_cart_out(session, user, cart, at_time=now_utc)
    check_budget(
        cart_out.total_paise,
        profile.default_budget_paise,
        budget_ack=bool(conf.budget_ack),
    ).raise_if_blocked()
    check_high_value(cart_out.total_paise, high_value_ack=high_value_ack).raise_if_blocked()

    # Single-use mark + order creation inside the same transaction.
    conf.used_at = now_utc
    cart.status = "ordered"
    order_id = f"ord_{uuid.uuid4().hex[:14]}"
    snapshot: Dict[str, Any] = {
        "restaurant_id": rest.id,
        "restaurant_name": rest.name,
        "items": [item.model_dump() for item in cart_out.items],
    }
    order = Order(
        id=order_id,
        user_id=user.id,
        restaurant_id=rest.id,
        confirmation_id=conf.id,
        cart_snapshot=snapshot,
        subtotal_paise=cart_out.subtotal_paise,
        delivery_fee_paise=cart_out.delivery_fee_paise,
        tax_paise=cart_out.tax_paise,
        total_paise=cart_out.total_paise,
        payment=conf.payment,
        address=conf.address,
        status="PLACED",
        eta_min=cart_out.eta_min,
        placed_at=now_utc,
        created_at=now_utc,
    )
    session.add(order)
    session.add(
        OrderEvent(
            order_id=order_id,
            status="PLACED",
            note="Order placed and sent to restaurant.",
            at=now_utc,
        )
    )
    await session.commit()

    await broker.publish(
        user.id,
        {
            "order_id": order_id,
            "status": "PLACED",
            "note": "Order placed and sent to restaurant.",
            "at": now_utc.isoformat(),
            "eta_min": cart_out.eta_min,
        },
    )

    return PlaceOrderOut(
        order_id=order_id,
        status="PLACED",
        eta_min=cart_out.eta_min,
        total_paise=cart_out.total_paise,
        total_rs=cart_out.total_rs,
        restaurant_name=rest.name,
        items=cart_out.items,
    )


async def track_order(
    session: AsyncSession,
    user_id: str,
    *,
    order_id: Optional[str] = None,
    at_time: Optional[datetime] = None,
) -> TrackOrderOut:
    settings = get_settings()
    stmt = (
        select(Order)
        .options(selectinload(Order.events))
        .where(Order.user_id == user_id)
        .execution_options(populate_existing=True)
    )
    if order_id:
        stmt = stmt.where(Order.id == order_id)
    else:
        stmt = stmt.order_by(desc(Order.created_at))

    order = (await session.execute(stmt)).scalars().first()
    if not order:
        raise DomainError(
            code=ErrorCode.ORDER_NOT_FOUND,
            message="Order not found for your account.",
            hint="Place an order first or check your order_id.",
            http_status=404,
        )

    snapshot = order.cart_snapshot or {}
    events_out = [
        OrderEventOut(status=ev.status, note=ev.note, at=ensure_utc(ev.at).isoformat())
        for ev in sorted(order.events, key=lambda e: e.at)
    ]
    rem = eta_remaining_min(
        ensure_utc(order.placed_at),
        order.eta_min,
        order.status,
        sim_speed=settings.sim_speed,
        now=at_time,
    )
    return TrackOrderOut(
        order_id=order.id,
        restaurant_id=order.restaurant_id,
        restaurant_name=str(snapshot.get("restaurant_name", order.restaurant_id)),
        status=order.status,
        eta_min=order.eta_min,
        eta_remaining_min=rem,
        total_paise=order.total_paise,
        total_rs=round(order.total_paise / 100.0, 2),
        payment=order.payment,
        address=order.address,
        placed_at=ensure_utc(order.placed_at).isoformat(),
        items=list(snapshot.get("items", [])),
        events=events_out,
    )


async def list_orders(
    session: AsyncSession,
    user_id: str,
    *,
    limit: int = 10,
) -> List[TrackOrderOut]:
    stmt = (
        select(Order)
        .options(selectinload(Order.events))
        .where(Order.user_id == user_id)
        .order_by(desc(Order.created_at))
        .limit(max(1, min(limit, 50)))
    )
    orders = (await session.execute(stmt)).scalars().all()
    settings = get_settings()
    out: List[TrackOrderOut] = []
    for order in orders:
        snapshot = order.cart_snapshot or {}
        out.append(
            TrackOrderOut(
                order_id=order.id,
                restaurant_id=order.restaurant_id,
                restaurant_name=str(snapshot.get("restaurant_name", order.restaurant_id)),
                status=order.status,
                eta_min=order.eta_min,
                eta_remaining_min=eta_remaining_min(
                    ensure_utc(order.placed_at), order.eta_min, order.status, sim_speed=settings.sim_speed
                ),
                total_paise=order.total_paise,
                total_rs=round(order.total_paise / 100.0, 2),
                payment=order.payment,
                address=order.address,
                placed_at=ensure_utc(order.placed_at).isoformat(),
                items=list(snapshot.get("items", [])),
                events=[
                    OrderEventOut(status=ev.status, note=ev.note, at=ensure_utc(ev.at).isoformat())
                    for ev in sorted(order.events, key=lambda e: e.at)
                ],
            )
        )
    return out


async def cancel_order(
    session: AsyncSession,
    user_id: str,
    *,
    order_id: str,
    reason: str = "User requested cancellation",
) -> CancelOrderOut:
    stmt = (
        select(Order)
        .where(Order.id == order_id, Order.user_id == user_id)
        .with_for_update()
    )
    order = (await session.execute(stmt)).scalar_one_or_none()
    if not order:
        raise DomainError(
            code=ErrorCode.ORDER_NOT_FOUND,
            message=f"Order '{order_id}' not found for your account.",
            hint="Call track_order to check your latest order id.",
            http_status=404,
        )
    if order.status not in CANCELLABLE_STATUSES:
        raise DomainError(
            code=ErrorCode.ORDER_NOT_CANCELLABLE,
            message=f"Order '{order_id}' is already '{order.status}' and cannot be cancelled.",
            hint="Cancellation is only allowed while status is PLACED or ACCEPTED.",
            http_status=409,
            details={"status": order.status},
        )

    now_utc = datetime.now(timezone.utc)
    clean_reason = (reason or "User requested cancellation").strip()[:240]
    order.status = "CANCELLED"
    order.cancel_reason = clean_reason
    session.add(
        OrderEvent(
            order_id=order.id,
            status="CANCELLED",
            note=clean_reason,
            at=now_utc,
        )
    )
    await session.commit()

    await broker.publish(
        user_id,
        {
            "order_id": order.id,
            "status": "CANCELLED",
            "note": clean_reason,
            "at": now_utc.isoformat(),
            "eta_min": 0,
        },
    )
    return CancelOrderOut(order_id=order.id, status="CANCELLED", reason=clean_reason)


async def get_usual_order(session: AsyncSession, user_id: str) -> Optional[Dict[str, Any]]:
    """Return the user's most recent completed/placed order for G2 ('Your usual from X?')."""
    orders = await list_orders(session, user_id, limit=5)
    for ord_item in orders:
        if ord_item.status != "CANCELLED" and ord_item.items:
            return {
                "order_id": ord_item.order_id,
                "restaurant_id": ord_item.restaurant_id,
                "restaurant_name": ord_item.restaurant_name,
                "items": ord_item.items,
                "total_rs": ord_item.total_rs,
            }
    return None
