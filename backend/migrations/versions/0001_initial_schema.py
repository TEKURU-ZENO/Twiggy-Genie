"""Initial schema for Twiggy Genie (all 8 core tables + GIN/city indexes).

Revision ID: 0001_initial_schema
Revises:
Create Date: 2026-12-21
"""

from __future__ import annotations

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision = "0001_initial_schema"
down_revision = None
branch_labels = None
depends_on = None


def _string_array_type(dialect_name: str):
    if dialect_name == "postgresql":
        return postgresql.ARRAY(sa.Text())
    return sa.Text()


def upgrade() -> None:
    bind = op.get_bind()
    arr_t = _string_array_type(bind.dialect.name)

    op.create_table(
        "users",
        sa.Column("id", sa.String(64), primary_key=True),
        sa.Column("email", sa.String(255), nullable=False, unique=True),
        sa.Column("name", sa.String(120), nullable=False, server_default="Guest"),
        sa.Column("password_hash", sa.String(255), nullable=False),
        sa.Column("diet", sa.String(32), nullable=False, server_default="nonveg"),
        sa.Column("allergens", arr_t, nullable=False),
        sa.Column("default_budget_paise", sa.Integer(), nullable=False, server_default="100000"),
        sa.Column("city", sa.String(64), nullable=False, server_default="bengaluru"),
        sa.Column("address", sa.Text(), nullable=False),
        sa.Column("lat", sa.Float(), nullable=False),
        sa.Column("lng", sa.Float(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_index("ix_users_email", "users", ["email"], unique=True)

    op.create_table(
        "api_tokens",
        sa.Column("token_hash", sa.String(64), primary_key=True),
        sa.Column("user_id", sa.String(64), sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False),
        sa.Column("kind", sa.String(24), nullable=False),
        sa.Column("label", sa.String(120), nullable=False, server_default=""),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("revoked_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_index("ix_api_tokens_user_id", "api_tokens", ["user_id"])

    op.create_table(
        "restaurants",
        sa.Column("id", sa.String(64), primary_key=True),
        sa.Column("name", sa.String(200), nullable=False),
        sa.Column("city", sa.String(64), nullable=False),
        sa.Column("area", sa.String(120), nullable=False, server_default=""),
        sa.Column("cuisine", arr_t, nullable=False),
        sa.Column("lat", sa.Float(), nullable=False),
        sa.Column("lng", sa.Float(), nullable=False),
        sa.Column("rating", sa.Float(), nullable=False),
        sa.Column("is_open", sa.Boolean(), nullable=False, server_default=sa.true()),
        sa.Column("opens_at", sa.String(10), nullable=True),
        sa.Column("closes_at", sa.String(10), nullable=True),
        sa.Column("description_raw", sa.Text(), nullable=False, server_default=""),
    )
    op.create_index("ix_restaurants_city", "restaurants", ["city"])
    op.create_index("ix_restaurants_city_open", "restaurants", ["city", "is_open"])

    op.create_table(
        "dishes",
        sa.Column("id", sa.String(64), primary_key=True),
        sa.Column("restaurant_id", sa.String(64), sa.ForeignKey("restaurants.id", ondelete="CASCADE"), nullable=False),
        sa.Column("name", sa.String(200), nullable=False),
        sa.Column("cuisine", sa.String(64), nullable=False, server_default=""),
        sa.Column("category", sa.String(64), nullable=False, server_default="main"),
        sa.Column("price_paise", sa.Integer(), nullable=False),
        sa.Column("is_veg", sa.Boolean(), nullable=False),
        sa.Column("has_egg", sa.Boolean(), nullable=True),
        sa.Column("jain_ok", sa.Boolean(), nullable=True),
        sa.Column("spice", sa.Integer(), nullable=False, server_default="1"),
        sa.Column("allergens", arr_t, nullable=True),
        sa.Column("prep_min", sa.Integer(), nullable=False, server_default="15"),
        sa.Column("rating", sa.Float(), nullable=False, server_default="4.0"),
    )
    op.create_index("ix_dishes_restaurant_id", "dishes", ["restaurant_id"])
    if bind.dialect.name == "postgresql":
        op.create_index("ix_dishes_allergens_gin", "dishes", ["allergens"], postgresql_using="gin")

    op.create_table(
        "carts",
        sa.Column("id", sa.String(64), primary_key=True),
        sa.Column("user_id", sa.String(64), sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False),
        sa.Column("restaurant_id", sa.String(64), sa.ForeignKey("restaurants.id", ondelete="SET NULL"), nullable=True),
        sa.Column("status", sa.String(24), nullable=False, server_default="open"),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_index("ix_carts_user_status", "carts", ["user_id", "status"])

    op.create_table(
        "cart_items",
        sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
        sa.Column("cart_id", sa.String(64), sa.ForeignKey("carts.id", ondelete="CASCADE"), nullable=False),
        sa.Column("dish_id", sa.String(64), sa.ForeignKey("dishes.id", ondelete="CASCADE"), nullable=False),
        sa.Column("qty", sa.Integer(), nullable=False),
        sa.Column("note", sa.String(240), nullable=False, server_default=""),
        sa.UniqueConstraint("cart_id", "dish_id", name="uq_cart_dish"),
    )
    op.create_index("ix_cart_items_cart_id", "cart_items", ["cart_id"])

    op.create_table(
        "confirmations",
        sa.Column("id", sa.String(64), primary_key=True),
        sa.Column("user_id", sa.String(64), sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False),
        sa.Column("cart_id", sa.String(64), sa.ForeignKey("carts.id", ondelete="CASCADE"), nullable=False),
        sa.Column("cart_hash", sa.String(64), nullable=False),
        sa.Column("total_paise", sa.Integer(), nullable=False),
        sa.Column("payment", sa.String(24), nullable=False, server_default="cod"),
        sa.Column("address", sa.Text(), nullable=False, server_default=""),
        sa.Column("budget_ack", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("used_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_index("ix_confirmations_user_id", "confirmations", ["user_id"])

    op.create_table(
        "orders",
        sa.Column("id", sa.String(64), primary_key=True),
        sa.Column("user_id", sa.String(64), sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False),
        sa.Column("restaurant_id", sa.String(64), sa.ForeignKey("restaurants.id", ondelete="RESTRICT"), nullable=False),
        sa.Column("confirmation_id", sa.String(64), sa.ForeignKey("confirmations.id", ondelete="RESTRICT"), nullable=False, unique=True),
        sa.Column("cart_snapshot", sa.JSON(), nullable=False),
        sa.Column("subtotal_paise", sa.Integer(), nullable=False),
        sa.Column("delivery_fee_paise", sa.Integer(), nullable=False),
        sa.Column("tax_paise", sa.Integer(), nullable=False),
        sa.Column("total_paise", sa.Integer(), nullable=False),
        sa.Column("payment", sa.String(24), nullable=False, server_default="cod"),
        sa.Column("address", sa.Text(), nullable=False, server_default=""),
        sa.Column("status", sa.String(32), nullable=False, server_default="PLACED"),
        sa.Column("eta_min", sa.Integer(), nullable=False),
        sa.Column("cancel_reason", sa.Text(), nullable=True),
        sa.Column("placed_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_index("ix_orders_user_created", "orders", ["user_id", "created_at"])
    op.create_index("ix_orders_status", "orders", ["status"])

    op.create_table(
        "order_events",
        sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
        sa.Column("order_id", sa.String(64), sa.ForeignKey("orders.id", ondelete="CASCADE"), nullable=False),
        sa.Column("status", sa.String(32), nullable=False),
        sa.Column("note", sa.String(240), nullable=False, server_default=""),
        sa.Column("at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_index("ix_order_events_order_id", "order_events", ["order_id"])


def downgrade() -> None:
    for table in (
        "order_events",
        "orders",
        "confirmations",
        "cart_items",
        "carts",
        "dishes",
        "restaurants",
        "api_tokens",
        "users",
    ):
        op.drop_table(table)
