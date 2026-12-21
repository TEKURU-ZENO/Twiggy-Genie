"""SQLAlchemy 2 ORM models for Twiggy Genie (all 8 core tables + event log)."""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

from sqlalchemy import (
    Boolean,
    DateTime,
    Float,
    ForeignKey,
    Index,
    Integer,
    JSON,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from backend.app.db import Base, StringArray


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


class User(Base):
    __tablename__ = "users"

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    email: Mapped[str] = mapped_column(String(255), unique=True, index=True, nullable=False)
    name: Mapped[str] = mapped_column(String(120), default="Guest", nullable=False)
    password_hash: Mapped[str] = mapped_column(String(255), nullable=False)
    diet: Mapped[str] = mapped_column(String(32), default="nonveg", nullable=False)
    allergens: Mapped[Optional[List[str]]] = mapped_column(StringArray, default=list, nullable=False)
    default_budget_paise: Mapped[int] = mapped_column(Integer, default=100_000, nullable=False)
    city: Mapped[str] = mapped_column(String(64), default="bengaluru", nullable=False)
    address: Mapped[str] = mapped_column(Text, default="Indiranagar, Bengaluru", nullable=False)
    lat: Mapped[float] = mapped_column(Float, default=12.9784, nullable=False)
    lng: Mapped[float] = mapped_column(Float, default=77.6408, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)


class ApiToken(Base):
    __tablename__ = "api_tokens"

    token_hash: Mapped[str] = mapped_column(String(64), primary_key=True)
    user_id: Mapped[str] = mapped_column(String(64), ForeignKey("users.id", ondelete="CASCADE"), index=True, nullable=False)
    kind: Mapped[str] = mapped_column(String(24), nullable=False)  # session | mcp | eval
    label: Mapped[str] = mapped_column(String(120), default="", nullable=False)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    revoked_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)


class Restaurant(Base):
    __tablename__ = "restaurants"
    __table_args__ = (
        Index("ix_restaurants_city_open", "city", "is_open"),
    )

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    name: Mapped[str] = mapped_column(String(200), nullable=False)
    city: Mapped[str] = mapped_column(String(64), index=True, nullable=False)
    area: Mapped[str] = mapped_column(String(120), default="", nullable=False)
    cuisine: Mapped[List[str]] = mapped_column(StringArray, default=list, nullable=False)
    lat: Mapped[float] = mapped_column(Float, nullable=False)
    lng: Mapped[float] = mapped_column(Float, nullable=False)
    rating: Mapped[float] = mapped_column(Float, default=4.0, nullable=False)
    is_open: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    opens_at: Mapped[Optional[str]] = mapped_column(String(10), nullable=True)
    closes_at: Mapped[Optional[str]] = mapped_column(String(10), nullable=True)
    description_raw: Mapped[str] = mapped_column(Text, default="", nullable=False)

    dishes: Mapped[List["Dish"]] = relationship(
        "Dish", back_populates="restaurant", cascade="all, delete-orphan"
    )


class Dish(Base):
    __tablename__ = "dishes"
    __table_args__ = (
        Index("ix_dishes_restaurant_id", "restaurant_id"),
        Index(
            "ix_dishes_allergens_gin",
            "allergens",
            postgresql_using="gin",
        ),
    )

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    restaurant_id: Mapped[str] = mapped_column(
        String(64), ForeignKey("restaurants.id", ondelete="CASCADE"), nullable=False
    )
    name: Mapped[str] = mapped_column(String(200), nullable=False)
    cuisine: Mapped[str] = mapped_column(String(64), default="", nullable=False)
    category: Mapped[str] = mapped_column(String(64), default="main", nullable=False)
    price_paise: Mapped[int] = mapped_column(Integer, nullable=False)
    is_veg: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    has_egg: Mapped[Optional[bool]] = mapped_column(Boolean, nullable=True)
    jain_ok: Mapped[Optional[bool]] = mapped_column(Boolean, nullable=True)
    spice: Mapped[int] = mapped_column(Integer, default=1, nullable=False)
    # SQL NULL preserves "UNKNOWN allergens" (fail-closed) distinct from [] (verified none).
    allergens: Mapped[Optional[List[str]]] = mapped_column(StringArray, nullable=True)
    prep_min: Mapped[int] = mapped_column(Integer, default=15, nullable=False)
    rating: Mapped[float] = mapped_column(Float, default=4.0, nullable=False)

    restaurant: Mapped[Restaurant] = relationship("Restaurant", back_populates="dishes")


class Cart(Base):
    __tablename__ = "carts"
    __table_args__ = (
        Index("ix_carts_user_status", "user_id", "status"),
    )

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    user_id: Mapped[str] = mapped_column(String(64), ForeignKey("users.id", ondelete="CASCADE"), nullable=False)
    restaurant_id: Mapped[Optional[str]] = mapped_column(
        String(64), ForeignKey("restaurants.id", ondelete="SET NULL"), nullable=True
    )
    status: Mapped[str] = mapped_column(String(24), default="open", nullable=False)  # open | locked | ordered
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, onupdate=utcnow, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)

    items: Mapped[List["CartItem"]] = relationship(
        "CartItem", back_populates="cart", cascade="all, delete-orphan", order_by="CartItem.id"
    )


class CartItem(Base):
    __tablename__ = "cart_items"
    __table_args__ = (
        UniqueConstraint("cart_id", "dish_id", name="uq_cart_dish"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    cart_id: Mapped[str] = mapped_column(String(64), ForeignKey("carts.id", ondelete="CASCADE"), index=True, nullable=False)
    dish_id: Mapped[str] = mapped_column(String(64), ForeignKey("dishes.id", ondelete="CASCADE"), nullable=False)
    qty: Mapped[int] = mapped_column(Integer, nullable=False)
    note: Mapped[str] = mapped_column(String(240), default="", nullable=False)

    cart: Mapped[Cart] = relationship("Cart", back_populates="items")
    dish: Mapped[Dish] = relationship("Dish")


class Confirmation(Base):
    __tablename__ = "confirmations"
    __table_args__ = (
        Index("ix_confirmations_user_id", "user_id"),
    )

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    user_id: Mapped[str] = mapped_column(String(64), ForeignKey("users.id", ondelete="CASCADE"), nullable=False)
    cart_id: Mapped[str] = mapped_column(String(64), ForeignKey("carts.id", ondelete="CASCADE"), nullable=False)
    cart_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    total_paise: Mapped[int] = mapped_column(Integer, nullable=False)
    payment: Mapped[str] = mapped_column(String(24), default="cod", nullable=False)
    address: Mapped[str] = mapped_column(Text, default="", nullable=False)
    budget_ack: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    used_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)


class Order(Base):
    __tablename__ = "orders"
    __table_args__ = (
        Index("ix_orders_user_created", "user_id", "created_at"),
        Index("ix_orders_status", "status"),
    )

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    user_id: Mapped[str] = mapped_column(String(64), ForeignKey("users.id", ondelete="CASCADE"), nullable=False)
    restaurant_id: Mapped[str] = mapped_column(String(64), ForeignKey("restaurants.id", ondelete="RESTRICT"), nullable=False)
    confirmation_id: Mapped[str] = mapped_column(String(64), ForeignKey("confirmations.id", ondelete="RESTRICT"), unique=True, nullable=False)
    cart_snapshot: Mapped[Dict[str, Any]] = mapped_column(JSON, nullable=False)
    subtotal_paise: Mapped[int] = mapped_column(Integer, nullable=False)
    delivery_fee_paise: Mapped[int] = mapped_column(Integer, nullable=False)
    tax_paise: Mapped[int] = mapped_column(Integer, nullable=False)
    total_paise: Mapped[int] = mapped_column(Integer, nullable=False)
    payment: Mapped[str] = mapped_column(String(24), default="cod", nullable=False)
    address: Mapped[str] = mapped_column(Text, default="", nullable=False)
    status: Mapped[str] = mapped_column(String(32), default="PLACED", nullable=False)
    eta_min: Mapped[int] = mapped_column(Integer, nullable=False)
    cancel_reason: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    placed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)

    events: Mapped[List["OrderEvent"]] = relationship(
        "OrderEvent", back_populates="order", cascade="all, delete-orphan", order_by="OrderEvent.at"
    )


class OrderEvent(Base):
    __tablename__ = "order_events"
    __table_args__ = (
        Index("ix_order_events_order_id", "order_id"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    order_id: Mapped[str] = mapped_column(String(64), ForeignKey("orders.id", ondelete="CASCADE"), nullable=False)
    status: Mapped[str] = mapped_column(String(32), nullable=False)
    note: Mapped[str] = mapped_column(String(240), default="", nullable=False)
    at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)

    order: Mapped[Order] = relationship("Order", back_populates="events")
