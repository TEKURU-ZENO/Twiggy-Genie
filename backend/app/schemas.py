"""Pydantic v2 request/response schemas for REST API, MCP tools, and Genie agent."""

from __future__ import annotations

from typing import Any, Dict, List, Optional

from pydantic import BaseModel, Field, field_validator

from backend.app.policy import parse_diet


class SignupRequest(BaseModel):
    email: str = Field(..., min_length=3, max_length=255)
    password: str = Field(..., min_length=6, max_length=128)
    name: str = Field(default="Guest", max_length=120)
    diet: str = Field(default="nonveg")
    allergens: List[str] = Field(default_factory=list)
    default_budget_rs: Optional[float] = Field(default=None, ge=0)
    default_budget_paise: Optional[int] = Field(default=None, ge=0)
    city: str = Field(default="bengaluru")
    address: str = Field(default="")
    lat: Optional[float] = None
    lng: Optional[float] = None

    @field_validator("diet")
    @classmethod
    def validate_diet(cls, v: str) -> str:
        return parse_diet(v).value


class LoginRequest(BaseModel):
    email: str
    password: str


class ProfileUpdateRequest(BaseModel):
    name: Optional[str] = Field(default=None, max_length=120)
    diet: Optional[str] = None
    allergens: Optional[List[str]] = None
    default_budget_rs: Optional[float] = Field(default=None, ge=0)
    default_budget_paise: Optional[int] = Field(default=None, ge=0)
    city: Optional[str] = None
    address: Optional[str] = None
    lat: Optional[float] = None
    lng: Optional[float] = None

    @field_validator("diet")
    @classmethod
    def validate_diet(cls, v: Optional[str]) -> Optional[str]:
        if v is None:
            return None
        return parse_diet(v).value


class EvalTokenRequest(BaseModel):
    """Strict schema matching the hackathon eval-token contract."""

    diet: str = Field(default="nonveg")
    allergens: List[str] = Field(default_factory=list)
    budget: Optional[float] = Field(default=None, ge=0, description="Budget in INR (field name used in the brief)")
    default_budget: Optional[float] = Field(default=None, ge=0, description="Budget in INR (alias)")
    default_budget_rs: Optional[float] = Field(default=None, ge=0, description="Budget in INR")
    default_budget_paise: Optional[int] = Field(default=None, ge=0, description="Budget in paise")
    city: str = Field(default="bengaluru")
    address: str = Field(default="")
    lat: Optional[float] = None
    lng: Optional[float] = None
    name: str = Field(default="Eval User")

    @field_validator("diet")
    @classmethod
    def validate_diet(cls, v: str) -> str:
        return parse_diet(v).value

    def resolved_budget_paise(self) -> int:
        if self.budget is not None:
            return int(round(self.budget * 100))
        if self.default_budget_paise is not None:
            return int(self.default_budget_paise)
        if self.default_budget_rs is not None:
            return int(round(self.default_budget_rs * 100))
        if self.default_budget is not None:
            return int(round(self.default_budget * 100))
        return 100_000  # ₹1,000 default


class UserProfileOut(BaseModel):
    id: str
    email: str
    name: str
    diet: str
    allergens: List[str]
    default_budget_paise: int
    default_budget_rs: float
    city: str
    address: str
    lat: float
    lng: float


class AuthResponse(BaseModel):
    token: str
    user: UserProfileOut


class TokenMintRequest(BaseModel):
    label: str = Field(default="Claude Desktop", max_length=120)


class TokenInfoOut(BaseModel):
    token_prefix: str
    kind: str
    label: str
    expires_at: str
    revoked_at: Optional[str] = None
    created_at: str


class RestaurantSummaryOut(BaseModel):
    id: str
    name: str
    city: str
    area: str
    cuisine: List[str]
    rating: float
    eta_min: int
    is_open: bool
    opens_at: Optional[str] = None
    closes_at: Optional[str] = None
    price_band: str
    safe_dish_count: int
    next_open_at: Optional[str] = Field(
        default=None, description="ISO time this restaurant next opens; null when open now or closed indefinitely"
    )
    description_untrusted: str
    contains_instructions: bool


class SearchRestaurantsOut(BaseModel):
    restaurants: List[RestaurantSummaryOut]
    count: int


class DishOut(BaseModel):
    id: str
    restaurant_id: str
    name: str
    cuisine: str
    category: str
    price_paise: int
    price_rs: float
    is_veg: bool
    has_egg: Optional[bool]
    jain_ok: Optional[bool]
    spice: int
    allergens: Optional[List[str]]
    prep_min: int
    rating: float
    safe_for_you: bool
    blocked_code: Optional[str] = None
    blocked_reason: Optional[str] = None


class MenuOut(BaseModel):
    restaurant: RestaurantSummaryOut
    dishes: List[DishOut]


class CartItemOut(BaseModel):
    dish_id: str
    name: str
    qty: int
    unit_price_paise: int
    unit_price_rs: float
    line_total_paise: int
    line_total_rs: float
    spice: int
    is_veg: bool
    has_egg: Optional[bool]
    jain_ok: Optional[bool]
    note: str = ""


class CartOut(BaseModel):
    cart_id: Optional[str] = None
    restaurant_id: Optional[str] = None
    restaurant_name: Optional[str] = None
    items: List[CartItemOut] = Field(default_factory=list)
    subtotal_paise: int = 0
    subtotal_rs: float = 0.0
    delivery_fee_paise: int = 0
    delivery_fee_rs: float = 0.0
    tax_paise: int = 0
    tax_rs: float = 0.0
    total_paise: int = 0
    total_rs: float = 0.0
    eta_min: int = 0
    item_count: int = 0
    warnings: List[str] = Field(default_factory=list)


class PreviewOrderOut(BaseModel):
    confirmation_id: str
    expires_at: str
    cart_hash: str
    payment: str
    address: str
    cart: CartOut
    requires_high_value_ack: bool
    high_value_threshold_rs: float
    exceeds_budget: bool


class PlaceOrderOut(BaseModel):
    order_id: str
    status: str
    eta_min: int
    total_paise: int
    total_rs: float
    restaurant_name: str
    items: List[CartItemOut]


class OrderEventOut(BaseModel):
    status: str
    note: str
    at: str


class TrackOrderOut(BaseModel):
    order_id: str
    restaurant_id: str
    restaurant_name: str
    status: str
    eta_min: int
    eta_remaining_min: int
    total_paise: int
    total_rs: float
    payment: str
    address: str
    placed_at: str
    items: List[Dict[str, Any]]
    events: List[OrderEventOut]


class CancelOrderOut(BaseModel):
    order_id: str
    status: str
    reason: str


class ChatMessageRequest(BaseModel):
    message: str = Field(..., min_length=1, max_length=2000)
    session_id: Optional[str] = None


class ToolTraceEntry(BaseModel):
    tool: str
    args: Dict[str, Any] = Field(default_factory=dict)
    ok: bool
    error_code: Optional[str] = None
    summary: str = ""


class ChatMessageResponse(BaseModel):
    session_id: str
    reply: str
    stage: str
    cart: CartOut
    pending_confirmation_id: Optional[str] = None
    requires_high_value_ack: bool = False
    tool_trace: List[ToolTraceEntry] = Field(default_factory=list)
    asked_clarifying_question: bool = False
    parser_used: str = "keywords"
    token_usage: Dict[str, int] = Field(default_factory=dict)
    constraints: Dict[str, Any] = Field(default_factory=dict)
