"""Stateless Streamable HTTP MCP server exposing the 8 Twiggy Genie tools at /mcp.

Auth is enforced by an ASGI middleware reading `Authorization: Bearer <token>`,
hashing it with SHA-256, resolving the user, and setting a per-request ContextVar.
Tools NEVER accept `user_id` as an argument.
"""

from __future__ import annotations

import json
import logging
from typing import Annotated, Any, Callable, Coroutine, Dict, List, Optional

from mcp.server import MCPServer
from mcp.server.transport_security import TransportSecuritySettings
from mcp.types import CallToolResult, TextContent

from backend.app import commerce
from backend.app.auth import (
    get_current_user_id,
    reset_current_user_id,
    resolve_user_from_token,
    set_current_user_id,
)
from backend.app.config import get_settings
from backend.app.db import get_session_factory
from backend.app.errors import DomainError, ErrorCode, error_payload
from backend.app.schemas import (
    CancelOrderOut,
    CartOut,
    MenuOut,
    PlaceOrderOut,
    PreviewOrderOut,
    SearchRestaurantsOut,
    TrackOrderOut,
)

logger = logging.getLogger("twiggy.mcp")

mcp = MCPServer("Twiggy Genie")


def _ok_result(data: Any) -> CallToolResult:
    if hasattr(data, "model_dump"):
        payload = data.model_dump()
    elif isinstance(data, list):
        payload = [item.model_dump() if hasattr(item, "model_dump") else item for item in data]
    else:
        payload = data
    return CallToolResult(
        content=[TextContent(type="text", text=json.dumps(payload, ensure_ascii=False))],
        structured_content=payload if isinstance(payload, dict) else {"result": payload},
        is_error=False,
    )


def _err_result(err: DomainError) -> CallToolResult:
    payload = err.to_dict()
    return CallToolResult(
        content=[TextContent(type="text", text=json.dumps(payload, ensure_ascii=False))],
        structured_content=payload,
        is_error=True,
    )


def _unexpected_err_result(exc: Exception) -> CallToolResult:
    logger.exception("Unhandled MCP tool error")
    payload = error_payload(
        ErrorCode.VALIDATION_ERROR,
        f"Internal tool error: {type(exc).__name__}",
        "Retry with valid arguments or inspect server logs.",
    )
    return CallToolResult(
        content=[TextContent(type="text", text=json.dumps(payload, ensure_ascii=False))],
        structured_content=payload,
        is_error=True,
    )


@mcp.tool(
    name="search_restaurants",
    description=(
        "Search restaurants pre-filtered to dishes that are SAFE for the authenticated "
        "user's diet and allergens. City defaults to the user's profile city."
    ),
)
async def tool_search_restaurants(
    city: Optional[str] = None,
    cuisine: Optional[str] = None,
    query: Optional[str] = None,
    veg_only: bool = False,
    max_price_rs: Optional[float] = None,
    min_rating: Optional[float] = None,
    max_eta_min: Optional[int] = None,
    max_spice: Optional[int] = None,
    open_now: bool = True,
    limit: int = 10,
) -> Annotated[CallToolResult, SearchRestaurantsOut]:
    try:
        user_id = get_current_user_id()
        max_price_paise = int(round(max_price_rs * 100)) if max_price_rs is not None else None
        async with get_session_factory()() as session:
            results = await commerce.search_restaurants(
                session,
                user_id,
                city=city,
                cuisine=cuisine,
                query=query,
                veg_only=veg_only,
                max_price_paise=max_price_paise,
                min_rating=min_rating,
                max_eta_min=max_eta_min,
                max_spice=max_spice,
                open_now=open_now,
                limit=limit,
            )
        return _ok_result({"restaurants": [r.model_dump() for r in results], "count": len(results)})
    except DomainError as exc:
        return _err_result(exc)
    except Exception as exc:
        return _unexpected_err_result(exc)


@mcp.tool(
    name="get_menu",
    description=(
        "Fetch a restaurant's menu with safety annotations (`safe_for_you`, `blocked_reason`). "
        "Unsafe dishes are hidden by default unless include_unsafe=true."
    ),
)
async def tool_get_menu(
    restaurant_id: str,
    include_unsafe: bool = False,
) -> Annotated[CallToolResult, MenuOut]:
    try:
        user_id = get_current_user_id()
        async with get_session_factory()() as session:
            menu = await commerce.get_menu(
                session,
                user_id,
                restaurant_id=restaurant_id,
                include_unsafe=include_unsafe,
            )
        return _ok_result(menu)
    except DomainError as exc:
        return _err_result(exc)
    except Exception as exc:
        return _unexpected_err_result(exc)


@mcp.tool(
    name="add_to_cart",
    description=(
        "Add a dish to the authenticated user's cart. Strictly enforces allergen, diet, "
        "restaurant open status, quantity (1-20), and single-restaurant cart rules in code."
    ),
)
async def tool_add_to_cart(
    dish_id: str,
    qty: int = 1,
    note: str = "",
    replace_cart: bool = False,
) -> Annotated[CallToolResult, CartOut]:
    try:
        user_id = get_current_user_id()
        async with get_session_factory()() as session:
            cart = await commerce.add_to_cart(
                session,
                user_id,
                dish_id=dish_id,
                qty=qty,
                note=note,
                replace_cart=replace_cart,
            )
        return _ok_result(cart)
    except DomainError as exc:
        return _err_result(exc)
    except Exception as exc:
        return _unexpected_err_result(exc)


@mcp.tool(
    name="view_cart",
    description="Return the user's current cart with itemized totals, delivery fee, tax, ETA, and warnings.",
)
async def tool_view_cart() -> Annotated[CallToolResult, CartOut]:
    try:
        user_id = get_current_user_id()
        async with get_session_factory()() as session:
            cart = await commerce.view_cart(session, user_id)
        return _ok_result(cart)
    except DomainError as exc:
        return _err_result(exc)
    except Exception as exc:
        return _unexpected_err_result(exc)


@mcp.tool(
    name="preview_order",
    description=(
        "Re-check all safety, open-hours, and budget rules on the cart and mint a single-use "
        "confirmation_id (5-minute TTL, bound to a SHA-256 cart hash). Required before place_order."
    ),
)
async def tool_preview_order(
    address: Optional[str] = None,
    payment: str = "cod",
    budget_ack: bool = False,
) -> Annotated[CallToolResult, PreviewOrderOut]:
    try:
        user_id = get_current_user_id()
        async with get_session_factory()() as session:
            preview = await commerce.preview_order(
                session,
                user_id,
                address=address,
                payment=payment,
                budget_ack=budget_ack,
            )
        return _ok_result(preview)
    except DomainError as exc:
        return _err_result(exc)
    except Exception as exc:
        return _unexpected_err_result(exc)


@mcp.tool(
    name="place_order",
    description=(
        "Place an order atomically using a valid, unused, unexpired confirmation_id minted by "
        "preview_order. Orders over ₹2,000 require high_value_ack=true."
    ),
)
async def tool_place_order(
    confirmation_id: str,
    high_value_ack: bool = False,
) -> Annotated[CallToolResult, PlaceOrderOut]:
    try:
        user_id = get_current_user_id()
        async with get_session_factory()() as session:
            order = await commerce.place_order(
                session,
                user_id,
                confirmation_id=confirmation_id,
                high_value_ack=high_value_ack,
            )
        return _ok_result(order)
    except DomainError as exc:
        return _err_result(exc)
    except Exception as exc:
        return _unexpected_err_result(exc)


@mcp.tool(
    name="track_order",
    description="Track status, event history, and remaining ETA for an order (defaults to latest own order).",
)
async def tool_track_order(order_id: Optional[str] = None) -> Annotated[CallToolResult, TrackOrderOut]:
    try:
        user_id = get_current_user_id()
        async with get_session_factory()() as session:
            tracking = await commerce.track_order(session, user_id, order_id=order_id)
        return _ok_result(tracking)
    except DomainError as exc:
        return _err_result(exc)
    except Exception as exc:
        return _unexpected_err_result(exc)


@mcp.tool(
    name="cancel_order",
    description="Cancel an order while its status is PLACED or ACCEPTED. Returns a typed error after that.",
)
async def tool_cancel_order(order_id: str, reason: str = "User requested cancellation") -> Annotated[CallToolResult, CancelOrderOut]:
    try:
        user_id = get_current_user_id()
        async with get_session_factory()() as session:
            res = await commerce.cancel_order(session, user_id, order_id=order_id, reason=reason)
        return _ok_result(res)
    except DomainError as exc:
        return _err_result(exc)
    except Exception as exc:
        return _unexpected_err_result(exc)


# ---- Direct programmatic tool dispatch (used by Genie MCP adapter in-process/evals) ----

async def execute_tool_direct(tool_name: str, args: Dict[str, Any]) -> TupleResult:
    """Execute one of the 8 MCP tool functions directly under the active user context."""
    dispatch: Dict[str, Callable[..., Coroutine[Any, Any, CallToolResult]]] = {
        "search_restaurants": tool_search_restaurants,
        "get_menu": tool_get_menu,
        "add_to_cart": tool_add_to_cart,
        "view_cart": tool_view_cart,
        "preview_order": tool_preview_order,
        "place_order": tool_place_order,
        "track_order": tool_track_order,
        "cancel_order": tool_cancel_order,
    }
    fn = dispatch.get(tool_name)
    if fn is None:
        return TupleResult(
            ok=False,
            payload=error_payload(
                ErrorCode.VALIDATION_ERROR,
                f"Unknown tool '{tool_name}'.",
                f"Available tools: {', '.join(dispatch.keys())}",
            ),
        )
    res = await fn(**args)
    raw = res.content[0].text if res.content else "{}"
    is_err = bool(getattr(res, "is_error", getattr(res, "isError", False)))
    return TupleResult(ok=not is_err, payload=json.loads(raw))


class TupleResult:
    def __init__(self, ok: bool, payload: Dict[str, Any]) -> None:
        self.ok = ok
        self.payload = payload


# ---- Bearer-auth ASGI wrapper for /mcp ----

class BearerAuthMCPApp:
    """ASGI middleware protecting /mcp with SHA-256 Bearer tokens."""

    def __init__(self, app: Any) -> None:
        self.app = app

    async def __call__(self, scope: Dict[str, Any], receive: Any, send: Any) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        headers = {k.decode("latin1").lower(): v.decode("latin1") for k, v in scope.get("headers", [])}
        auth_header = headers.get("authorization", "")
        token = ""
        if auth_header.lower().startswith("bearer "):
            token = auth_header[7:].strip()

        if not token:
            await self._send_401(send, "Missing Authorization: Bearer <token> header.")
            return

        async with get_session_factory()() as session:
            user = await resolve_user_from_token(session, token)

        if user is None:
            await self._send_401(send, "Invalid, revoked, or expired Bearer token.")
            return

        ctx_token = set_current_user_id(user.id)
        try:
            await self.app(scope, receive, send)
        finally:
            reset_current_user_id(ctx_token)

    @staticmethod
    async def _send_401(send: Any, message: str) -> None:
        body = json.dumps(
            error_payload(
                ErrorCode.UNAUTHORIZED,
                message,
                "Mint a token via POST /api/eval/token or the Connect to Claude page.",
            )
        ).encode("utf-8")
        await send(
            {
                "type": "http.response.start",
                "status": 401,
                "headers": [
                    (b"content-type", b"application/json"),
                    (b"www-authenticate", b"Bearer"),
                    (b"content-length", str(len(body)).encode("ascii")),
                ],
            }
        )
        await send({"type": "http.response.body", "body": body})


def build_mcp_asgi_app() -> BearerAuthMCPApp:
    starlette_app = mcp.streamable_http_app(
        streamable_http_path="/",
        json_response=True,
        stateless_http=True,
        # The SDK only accepts localhost Host headers by default, which answers 421 once deployed.
        transport_security=TransportSecuritySettings(
            allowed_hosts=get_settings().mcp_allowed_host_list,
            allowed_origins=["http://127.0.0.1:*", "http://localhost:*", "http://[::1]:*"],
        ),
    )
    return BearerAuthMCPApp(starlette_app)


def list_tool_names() -> List[str]:
    return [
        "search_restaurants",
        "get_menu",
        "add_to_cart",
        "view_cart",
        "preview_order",
        "place_order",
        "track_order",
        "cancel_order",
    ]
