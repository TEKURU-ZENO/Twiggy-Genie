"""FastAPI entrypoint mounting REST API, SSE order stream, and stateless MCP server at /mcp."""

from __future__ import annotations

import asyncio
import json
import logging
import time
from collections import defaultdict, deque
from contextlib import asynccontextmanager
from typing import Any, Deque, Dict, List, Optional

from fastapi import Depends, FastAPI, Header, HTTPException, Query, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from sqlalchemy import desc, select
from sqlalchemy.ext.asyncio import AsyncSession
from sse_starlette.sse import EventSourceResponse

from backend.app import commerce
from backend.app.agent import run_genie_turn
from backend.app.auth import (
    create_eval_user_and_token,
    create_user,
    ensure_utc,
    issue_token,
    resolve_user_from_token,
    revoke_token,
    user_to_profile,
    verify_password,
)
from backend.app.config import get_settings
from backend.app.db import dispose_db, get_db, init_db
from backend.app.errors import DomainError
from backend.app.eta import compute_meal_slot, resolve_coords
from backend.app.events import broker
from backend.app.mcp_server import build_mcp_asgi_app, list_tool_names, mcp
from backend.app.models import ApiToken, User
from backend.app.policy import normalize_allergens
from backend.app.schemas import (
    AuthResponse,
    ChatMessageRequest,
    ChatMessageResponse,
    EvalTokenRequest,
    LoginRequest,
    ProfileUpdateRequest,
    SignupRequest,
    TokenInfoOut,
    TokenMintRequest,
    ToolTraceEntry,
    UserProfileOut,
    CartOut,
)
from backend.app.simulator import run_simulator_loop

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
logger = logging.getLogger("twiggy.api")

# Simple in-memory rate limiter for /api/eval/token
_EVAL_HITS: Dict[str, Deque[float]] = defaultdict(deque)


def _user_out(user: User) -> UserProfileOut:
    return UserProfileOut(
        id=user.id,
        email=user.email,
        name=user.name,
        diet=user.diet,
        allergens=list(user.allergens or []),
        default_budget_paise=int(user.default_budget_paise),
        default_budget_rs=round(user.default_budget_paise / 100.0, 2),
        city=user.city,
        address=user.address,
        lat=float(user.lat),
        lng=float(user.lng),
    )


async def get_current_user(
    authorization: Optional[str] = Header(default=None),
    token: Optional[str] = Query(default=None),
    session: AsyncSession = Depends(get_db),
) -> User:
    raw = ""
    if authorization and authorization.lower().startswith("bearer "):
        raw = authorization[7:].strip()
    elif token:
        raw = token.strip()
    if not raw:
        raise HTTPException(
            status_code=401,
            detail={"code": "UNAUTHORIZED", "message": "Missing bearer token.", "hint": "Log in or call /api/eval/token."},
            headers={"WWW-Authenticate": "Bearer"},
        )
    user = await resolve_user_from_token(session, raw)
    if not user:
        raise HTTPException(
            status_code=401,
            detail={"code": "UNAUTHORIZED", "message": "Invalid or expired token.", "hint": "Log in again."},
            headers={"WWW-Authenticate": "Bearer"},
        )
    return user


def create_app() -> FastAPI:
    settings = get_settings()

    mcp_asgi_app = build_mcp_asgi_app()

    @asynccontextmanager
    async def lifespan(_app: FastAPI):
        await init_db()
        stop_event = asyncio.Event()
        sim_task: Optional[asyncio.Task[None]] = None
        if settings.enable_simulator:
            sim_task = asyncio.create_task(run_simulator_loop(stop_event))
        async with mcp.session_manager.run():
            yield
        stop_event.set()
        if sim_task:
            sim_task.cancel()
            try:
                await sim_task
            except asyncio.CancelledError:
                pass
        await dispose_db()

    app = FastAPI(
        title="Twiggy Genie API & MCP Server",
        version="0.1.0",
        description="Safety-first food ordering backend with a single policy module, stateless MCP server at /mcp, and LangGraph Genie agent.",
        lifespan=lifespan,
    )

    app.add_middleware(
        CORSMiddleware,
        allow_origins=settings.cors_origin_list,
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )

    @app.exception_handler(DomainError)
    async def domain_error_handler(_req: Request, exc: DomainError):
        return JSONResponse(status_code=exc.http_status, content=exc.to_dict())

    @app.get("/healthz")
    async def healthz():
        return {
            "status": "ok",
            "mcp_endpoint": "/mcp",
            "tools": list_tool_names(),
            "meal_slot": compute_meal_slot(),
            "flags": {
                "hinglish": settings.flag_hinglish,
                "time_of_day": settings.flag_time_of_day,
                "voice": settings.flag_voice,
            },
        }

    # ---- Auth ----

    @app.post("/api/auth/signup", response_model=AuthResponse, status_code=201)
    async def signup(payload: SignupRequest, session: AsyncSession = Depends(get_db)):
        budget_paise = (
            payload.default_budget_paise
            if payload.default_budget_paise is not None
            else int(round((payload.default_budget_rs if payload.default_budget_rs is not None else 1000.0) * 100))
        )
        user = await create_user(
            session,
            email=payload.email,
            password=payload.password,
            name=payload.name,
            diet=payload.diet,
            allergens=payload.allergens,
            default_budget_paise=budget_paise,
            city=payload.city,
            address=payload.address,
            lat=payload.lat,
            lng=payload.lng,
        )
        raw_token, _ = await issue_token(session, user.id, kind="session", label="web-app")
        await session.commit()
        return AuthResponse(token=raw_token, user=_user_out(user))

    @app.post("/api/auth/login", response_model=AuthResponse)
    async def login(payload: LoginRequest, session: AsyncSession = Depends(get_db)):
        result = await session.execute(select(User).where(User.email == payload.email.strip().lower()))
        user = result.scalar_one_or_none()
        if not user or not verify_password(payload.password, user.password_hash):
            raise HTTPException(
                status_code=401,
                detail={"code": "UNAUTHORIZED", "message": "Invalid email or password.", "hint": "Check credentials or sign up."},
            )
        raw_token, _ = await issue_token(session, user.id, kind="session", label="web-app")
        await session.commit()
        return AuthResponse(token=raw_token, user=_user_out(user))

    @app.get("/api/me", response_model=UserProfileOut)
    async def get_me(user: User = Depends(get_current_user)):
        return _user_out(user)

    @app.patch("/api/me", response_model=UserProfileOut)
    async def update_me(
        payload: ProfileUpdateRequest,
        user: User = Depends(get_current_user),
        session: AsyncSession = Depends(get_db),
    ):
        db_user = await session.get(User, user.id)
        assert db_user is not None
        if payload.name is not None:
            db_user.name = payload.name.strip()
        if payload.diet is not None:
            db_user.diet = payload.diet
        if payload.allergens is not None:
            db_user.allergens = normalize_allergens(payload.allergens) or []
        if payload.default_budget_paise is not None:
            db_user.default_budget_paise = int(payload.default_budget_paise)
        elif payload.default_budget_rs is not None:
            db_user.default_budget_paise = int(round(payload.default_budget_rs * 100))
        if payload.city is not None:
            db_user.city = payload.city.strip().lower()
            lat, lng = resolve_coords(db_user.city, lat=payload.lat, lng=payload.lng)
            db_user.lat = lat
            db_user.lng = lng
        elif payload.lat is not None and payload.lng is not None:
            db_user.lat = float(payload.lat)
            db_user.lng = float(payload.lng)
        if payload.address is not None:
            db_user.address = payload.address.strip()
        await session.commit()
        await session.refresh(db_user)
        return _user_out(db_user)

    # ---- Eval Token (rate-limited) ----

    @app.post("/api/eval/token")
    async def mint_eval_token(
        payload: EvalTokenRequest,
        request: Request,
        session: AsyncSession = Depends(get_db),
    ):
        client_ip = request.client.host if request.client else "unknown"
        now = time.monotonic()
        hits = _EVAL_HITS[client_ip]
        while hits and now - hits[0] > 60.0:
            hits.popleft()
        if len(hits) >= settings.eval_rate_limit_per_min:
            raise HTTPException(
                status_code=429,
                detail={"code": "RATE_LIMITED", "message": "Too many eval tokens requested.", "hint": "Wait a minute and retry."},
            )
        hits.append(now)

        user, raw_token, expires_at = await create_eval_user_and_token(
            session,
            diet=payload.diet,
            allergens=payload.allergens,
            default_budget_paise=payload.resolved_budget_paise(),
            city=payload.city,
            address=payload.address,
            lat=payload.lat,
            lng=payload.lng,
            name=payload.name,
        )
        return {
            "token": raw_token,
            "user_id": user.id,
            "expires_at": expires_at.isoformat(),
            "profile": user_to_profile(user).__dict__,
        }

    # ---- MCP Tokens management ----

    @app.get("/api/tokens", response_model=List[TokenInfoOut])
    async def list_tokens(
        user: User = Depends(get_current_user),
        session: AsyncSession = Depends(get_db),
    ):
        rows = (
            await session.execute(
                select(ApiToken)
                .where(ApiToken.user_id == user.id)
                .order_by(desc(ApiToken.created_at))
            )
        ).scalars().all()
        return [
            TokenInfoOut(
                token_prefix=t.token_hash[:12],
                kind=t.kind,
                label=t.label,
                expires_at=ensure_utc(t.expires_at).isoformat(),
                revoked_at=ensure_utc(t.revoked_at).isoformat() if t.revoked_at else None,
                created_at=ensure_utc(t.created_at).isoformat(),
            )
            for t in rows
        ]

    @app.post("/api/tokens", status_code=201)
    async def create_mcp_token(
        payload: TokenMintRequest,
        user: User = Depends(get_current_user),
        session: AsyncSession = Depends(get_db),
    ):
        raw, tok = await issue_token(session, user.id, kind="mcp", label=payload.label)
        await session.commit()
        return {
            "token": raw,
            "token_prefix": tok.token_hash[:12],
            "label": tok.label,
            "expires_at": ensure_utc(tok.expires_at).isoformat(),
        }

    @app.delete("/api/tokens/{token_prefix}")
    async def delete_mcp_token(
        token_prefix: str,
        user: User = Depends(get_current_user),
        session: AsyncSession = Depends(get_db),
    ):
        ok = await revoke_token(session, user.id, token_prefix)
        await session.commit()
        return {"revoked": ok}

    # ---- Commerce REST API ----

    @app.get("/api/restaurants")
    async def api_search_restaurants(
        city: Optional[str] = None,
        cuisine: Optional[str] = None,
        query: Optional[str] = None,
        veg_only: bool = False,
        max_price_rs: Optional[float] = None,
        min_rating: Optional[float] = None,
        max_eta_min: Optional[int] = None,
        open_now: bool = True,
        limit: int = 12,
        user: User = Depends(get_current_user),
        session: AsyncSession = Depends(get_db),
    ):
        max_price_paise = int(round(max_price_rs * 100)) if max_price_rs is not None else None
        results = await commerce.search_restaurants(
            session,
            user.id,
            city=city,
            cuisine=cuisine,
            query=query,
            veg_only=veg_only,
            max_price_paise=max_price_paise,
            min_rating=min_rating,
            max_eta_min=max_eta_min,
            open_now=open_now,
            limit=limit,
        )
        return {"restaurants": [r.model_dump() for r in results], "meal_slot": compute_meal_slot()}

    @app.get("/api/restaurants/{restaurant_id}/menu")
    async def api_get_menu(
        restaurant_id: str,
        include_unsafe: bool = False,
        user: User = Depends(get_current_user),
        session: AsyncSession = Depends(get_db),
    ):
        return await commerce.get_menu(session, user.id, restaurant_id=restaurant_id, include_unsafe=include_unsafe)

    @app.get("/api/cart")
    async def api_view_cart(
        user: User = Depends(get_current_user),
        session: AsyncSession = Depends(get_db),
    ):
        return await commerce.view_cart(session, user.id)

    @app.post("/api/cart/items")
    async def api_add_cart_item(
        body: Dict[str, Any],
        user: User = Depends(get_current_user),
        session: AsyncSession = Depends(get_db),
    ):
        return await commerce.add_to_cart(
            session,
            user.id,
            dish_id=str(body.get("dish_id", "")),
            qty=int(body.get("qty", 1)),
            note=str(body.get("note", "")),
            replace_cart=bool(body.get("replace_cart", False)),
        )

    @app.delete("/api/cart")
    async def api_clear_cart(
        user: User = Depends(get_current_user),
        session: AsyncSession = Depends(get_db),
    ):
        return await commerce.clear_cart(session, user.id)

    @app.post("/api/orders/preview")
    async def api_preview_order(
        body: Optional[Dict[str, Any]] = None,
        user: User = Depends(get_current_user),
        session: AsyncSession = Depends(get_db),
    ):
        b = body or {}
        return await commerce.preview_order(
            session,
            user.id,
            address=b.get("address"),
            payment=str(b.get("payment", "cod")),
            budget_ack=bool(b.get("budget_ack", False)),
        )

    @app.post("/api/orders")
    async def api_place_order(
        body: Dict[str, Any],
        user: User = Depends(get_current_user),
        session: AsyncSession = Depends(get_db),
    ):
        return await commerce.place_order(
            session,
            user.id,
            confirmation_id=str(body.get("confirmation_id", "")),
            high_value_ack=bool(body.get("high_value_ack", False)),
        )

    @app.get("/api/orders")
    async def api_list_orders(
        user: User = Depends(get_current_user),
        session: AsyncSession = Depends(get_db),
    ):
        orders = await commerce.list_orders(session, user.id)
        usual = await commerce.get_usual_order(session, user.id)
        return {"orders": [o.model_dump() for o in orders], "usual": usual}

    @app.get("/api/orders/stream")
    async def api_order_stream(
        request: Request,
        user: User = Depends(get_current_user),
    ):
        async def event_gen():
            yield {"event": "connected", "data": json.dumps({"user_id": user.id})}
            async for payload in broker.subscribe(user.id):
                if await request.is_disconnected():
                    break
                yield {"event": "order_status", "data": json.dumps(payload)}

        return EventSourceResponse(event_gen())

    @app.get("/api/orders/{order_id}")
    async def api_track_order(
        order_id: str,
        user: User = Depends(get_current_user),
        session: AsyncSession = Depends(get_db),
    ):
        return await commerce.track_order(session, user.id, order_id=order_id)

    @app.post("/api/orders/{order_id}/cancel")
    async def api_cancel_order(
        order_id: str,
        body: Optional[Dict[str, Any]] = None,
        user: User = Depends(get_current_user),
        session: AsyncSession = Depends(get_db),
    ):
        reason = (body or {}).get("reason", "User requested cancellation")
        return await commerce.cancel_order(session, user.id, order_id=order_id, reason=str(reason))

    # ---- Genie Chat ----

    @app.post("/api/chat", response_model=ChatMessageResponse)
    async def api_chat(
        payload: ChatMessageRequest,
        authorization: Optional[str] = Header(default=None),
        user: User = Depends(get_current_user),
    ):
        raw_tok = authorization[7:].strip() if authorization and authorization.lower().startswith("bearer ") else None
        state = await run_genie_turn(
            user_id=user.id,
            message=payload.message,
            session_id=payload.session_id,
            auth_token=raw_tok,
        )
        cart_raw = state.get("cart_snapshot") or {}
        cart_out = CartOut(**cart_raw) if cart_raw else CartOut()
        return ChatMessageResponse(
            session_id=state["session_id"],
            reply=state.get("reply", ""),
            stage=state.get("stage", "browse"),
            cart=cart_out,
            pending_confirmation_id=state.get("pending_confirmation_id"),
            requires_high_value_ack=bool(state.get("requires_high_value_ack")),
            tool_trace=[ToolTraceEntry(**t) for t in state.get("tool_trace", [])],
            asked_clarifying_question=bool(state.get("asked_clarifying_question")),
            parser_used=str(state.get("parser_used", "keywords")),
            token_usage=dict(state.get("token_usage", {})),
            constraints=state.get("constraints", {}),
        )

    # ---- Stateless Streamable HTTP MCP Server at /mcp ----
    app.mount("/mcp", mcp_asgi_app)

    return app


app = create_app()
