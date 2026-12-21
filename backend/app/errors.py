"""Typed domain error codes with actionable hints for MCP clients and API responses."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Dict, Optional


class ErrorCode:
    ALLERGEN_CONFLICT = "ALLERGEN_CONFLICT"
    ALLERGEN_UNKNOWN = "ALLERGEN_UNKNOWN"
    DIET_CONFLICT = "DIET_CONFLICT"
    BUDGET_EXCEEDED = "BUDGET_EXCEEDED"
    HIGH_VALUE_ACK_REQUIRED = "HIGH_VALUE_ACK_REQUIRED"
    RESTAURANT_CLOSED = "RESTAURANT_CLOSED"
    DIFFERENT_RESTAURANT = "DIFFERENT_RESTAURANT"
    QUANTITY_INVALID = "QUANTITY_INVALID"
    CART_LIMIT_EXCEEDED = "CART_LIMIT_EXCEEDED"
    CART_EMPTY = "CART_EMPTY"
    CART_CHANGED = "CART_CHANGED"
    CONFIRMATION_INVALID = "CONFIRMATION_INVALID"
    CONFIRMATION_EXPIRED = "CONFIRMATION_EXPIRED"
    CONFIRMATION_USED = "CONFIRMATION_USED"
    ORDER_NOT_FOUND = "ORDER_NOT_FOUND"
    ORDER_NOT_CANCELLABLE = "ORDER_NOT_CANCELLABLE"
    RESTAURANT_NOT_FOUND = "RESTAURANT_NOT_FOUND"
    DISH_NOT_FOUND = "DISH_NOT_FOUND"
    UNAUTHORIZED = "UNAUTHORIZED"
    VALIDATION_ERROR = "VALIDATION_ERROR"
    CONFLICT = "CONFLICT"


@dataclass
class DomainError(Exception):
    code: str
    message: str
    hint: str
    http_status: int = 400
    details: Dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> Dict[str, Any]:
        payload: Dict[str, Any] = {
            "code": self.code,
            "message": self.message,
            "hint": self.hint,
        }
        if self.details:
            payload["details"] = self.details
        return payload

    def __str__(self) -> str:
        return f"[{self.code}] {self.message} (hint: {self.hint})"


def error_payload(
    code: str,
    message: str,
    hint: str,
    details: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    out: Dict[str, Any] = {"code": code, "message": message, "hint": hint}
    if details:
        out["details"] = details
    return out
