"""Authentication, password hashing (PBKDF2-SHA256), SHA-256 token storage, and context isolation."""

from __future__ import annotations

import hashlib
import hmac
import secrets
import uuid
from contextvars import ContextVar, Token
from datetime import datetime, timedelta, timezone
from typing import List, Optional, Tuple

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from backend.app.config import get_settings
from backend.app.errors import DomainError, ErrorCode
from backend.app.eta import resolve_coords
from backend.app.models import ApiToken, User
from backend.app.policy import UserProfile, normalize_allergens, parse_diet

# Per-request authenticated user id set by HTTP/MCP auth middleware.
# Tools NEVER accept user_id as an argument — they read it exclusively from here.
_current_user_id: ContextVar[Optional[str]] = ContextVar("twiggy_current_user_id", default=None)


def set_current_user_id(user_id: Optional[str]) -> Token[Optional[str]]:
    return _current_user_id.set(user_id)


def reset_current_user_id(token: Token[Optional[str]]) -> None:
    _current_user_id.reset(token)


def get_current_user_id() -> str:
    uid = _current_user_id.get()
    if not uid:
        raise DomainError(
            code=ErrorCode.UNAUTHORIZED,
            message="Authentication required.",
            hint="Provide a valid Authorization: Bearer <token> header.",
            http_status=401,
        )
    return uid


def hash_password(password: str) -> str:
    settings = get_settings()
    salt = secrets.token_hex(16)
    dk = hashlib.pbkdf2_hmac(
        "sha256",
        password.encode("utf-8"),
        salt.encode("utf-8"),
        settings.password_hash_iterations,
    )
    return f"pbkdf2_sha256${settings.password_hash_iterations}${salt}${dk.hex()}"


def verify_password(password: str, stored_hash: str) -> bool:
    try:
        scheme, iters_str, salt, expected_hex = stored_hash.split("$", 3)
        if scheme != "pbkdf2_sha256":
            return False
        dk = hashlib.pbkdf2_hmac(
            "sha256",
            password.encode("utf-8"),
            salt.encode("utf-8"),
            int(iters_str),
        )
        return hmac.compare_digest(dk.hex(), expected_hex)
    except Exception:
        return False


def hash_token(raw_token: str) -> str:
    return hashlib.sha256(raw_token.encode("utf-8")).hexdigest()


def ensure_utc(dt: datetime) -> datetime:
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def user_to_profile(user: User) -> UserProfile:
    norm_allergens = normalize_allergens(user.allergens or []) or []
    return UserProfile(
        user_id=user.id,
        diet=parse_diet(user.diet),
        allergens=tuple(norm_allergens),
        default_budget_paise=int(user.default_budget_paise),
        city=user.city.strip().lower(),
        lat=float(user.lat),
        lng=float(user.lng),
    )


async def issue_token(
    session: AsyncSession,
    user_id: str,
    *,
    kind: str = "session",
    label: str = "",
    ttl_hours: Optional[int] = None,
) -> Tuple[str, ApiToken]:
    settings = get_settings()
    if ttl_hours is None:
        if kind == "mcp":
            ttl_hours = settings.mcp_token_ttl_days * 24
        elif kind == "eval":
            ttl_hours = settings.eval_token_ttl_hours
        else:
            ttl_hours = settings.session_token_ttl_hours

    raw = f"tg_{kind}_{secrets.token_urlsafe(32)}"
    tok = ApiToken(
        token_hash=hash_token(raw),
        user_id=user_id,
        kind=kind,
        label=label,
        expires_at=datetime.now(timezone.utc) + timedelta(hours=ttl_hours),
    )
    session.add(tok)
    await session.flush()
    return raw, tok


async def resolve_user_from_token(session: AsyncSession, raw_token: str) -> Optional[User]:
    if not raw_token:
        return None
    digest = hash_token(raw_token.strip())
    result = await session.execute(
        select(ApiToken, User)
        .join(User, User.id == ApiToken.user_id)
        .where(ApiToken.token_hash == digest)
    )
    row = result.first()
    if not row:
        return None
    api_tok, user = row
    if api_tok.revoked_at is not None:
        return None
    if ensure_utc(api_tok.expires_at) <= datetime.now(timezone.utc):
        return None
    return user


async def revoke_token(session: AsyncSession, user_id: str, token_prefix_or_hash: str) -> bool:
    result = await session.execute(
        select(ApiToken).where(
            ApiToken.user_id == user_id,
            ApiToken.revoked_at.is_(None),
        )
    )
    now = datetime.now(timezone.utc)
    revoked = False
    for tok in result.scalars().all():
        if tok.token_hash == token_prefix_or_hash or tok.token_hash.startswith(token_prefix_or_hash):
            tok.revoked_at = now
            revoked = True
    if revoked:
        await session.flush()
    return revoked


async def create_user(
    session: AsyncSession,
    *,
    email: str,
    password: str,
    name: str = "Guest",
    diet: str = "nonveg",
    allergens: Optional[List[str]] = None,
    default_budget_paise: int = 100_000,
    city: str = "bengaluru",
    address: str = "",
    lat: Optional[float] = None,
    lng: Optional[float] = None,
) -> User:
    norm_email = email.strip().lower()
    existing = await session.execute(select(User).where(User.email == norm_email))
    if existing.scalar_one_or_none() is not None:
        raise DomainError(
            code=ErrorCode.CONFLICT,
            message="An account with this email already exists.",
            hint="Try logging in instead.",
            http_status=409,
        )

    parsed_diet = parse_diet(diet)
    norm_allergens = normalize_allergens(allergens or []) or []
    resolved_lat, resolved_lng = resolve_coords(city, lat=lat, lng=lng)
    user = User(
        id=f"usr_{uuid.uuid4().hex[:16]}",
        email=norm_email,
        name=name.strip() or "Guest",
        password_hash=hash_password(password),
        diet=parsed_diet.value,
        allergens=norm_allergens,
        default_budget_paise=max(0, int(default_budget_paise)),
        city=city.strip().lower() or "bengaluru",
        address=address.strip() or f"{city.title()} Central",
        lat=resolved_lat,
        lng=resolved_lng,
    )
    session.add(user)
    await session.flush()
    return user


async def create_eval_user_and_token(
    session: AsyncSession,
    *,
    diet: str = "nonveg",
    allergens: Optional[List[str]] = None,
    default_budget_paise: int = 100_000,
    city: str = "bengaluru",
    address: str = "",
    lat: Optional[float] = None,
    lng: Optional[float] = None,
    name: str = "Eval User",
) -> Tuple[User, str, datetime]:
    rand_id = uuid.uuid4().hex[:12]
    email = f"eval-{rand_id}@twiggy.local"
    user = await create_user(
        session,
        email=email,
        password=secrets.token_urlsafe(24),
        name=name,
        diet=diet,
        allergens=allergens,
        default_budget_paise=default_budget_paise,
        city=city,
        address=address or f"{city.title()} Eval Address",
        lat=lat,
        lng=lng,
    )
    raw_token, tok = await issue_token(session, user.id, kind="eval", label=f"eval-{rand_id}")
    await session.commit()
    return user, raw_token, ensure_utc(tok.expires_at)
