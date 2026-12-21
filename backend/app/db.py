"""Async SQLAlchemy 2 engine, session lifecycle, and dialect-portable types."""

from __future__ import annotations

import json
from typing import Any, AsyncGenerator, List, Optional

from sqlalchemy import Index, JSON, Text
from sqlalchemy.dialects.postgresql import ARRAY as PG_ARRAY
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.orm import DeclarativeBase
from sqlalchemy.types import TypeDecorator

from backend.app.config import get_settings


class Base(DeclarativeBase):
    pass


class StringArray(TypeDecorator):
    """Stores a list of strings as native Postgres TEXT[] and SQLite JSON text.

    Preserves SQL NULL distinctly from an empty list `[]` so missing allergen
    metadata stays `None` (fail-closed) rather than silently becoming `[]` (safe).
    """

    impl = Text
    cache_ok = True

    def load_dialect_impl(self, dialect: Any) -> Any:
        if dialect.name == "postgresql":
            return dialect.type_descriptor(PG_ARRAY(Text()))
        return dialect.type_descriptor(Text())

    def process_bind_param(self, value: Optional[List[str]], dialect: Any) -> Any:
        if value is None:
            return None
        if dialect.name == "postgresql":
            return list(value)
        return json.dumps(list(value))

    def process_result_value(self, value: Any, dialect: Any) -> Optional[List[str]]:
        if value is None:
            return None
        if dialect.name == "postgresql":
            return list(value)
        if isinstance(value, list):
            return value
        return list(json.loads(value))


_engine: Optional[AsyncEngine] = None
_session_factory: Optional[async_sessionmaker[AsyncSession]] = None


def get_engine() -> AsyncEngine:
    global _engine
    if _engine is None:
        settings = get_settings()
        connect_args = {}
        if settings.database_url.startswith("sqlite"):
            connect_args["check_same_thread"] = False
        _engine = create_async_engine(
            settings.database_url,
            echo=False,
            future=True,
            pool_pre_ping=True,
            connect_args=connect_args,
        )
    return _engine


def get_session_factory() -> async_sessionmaker[AsyncSession]:
    global _session_factory
    if _session_factory is None:
        _session_factory = async_sessionmaker(
            bind=get_engine(),
            class_=AsyncSession,
            expire_on_commit=False,
        )
    return _session_factory


async def init_db(engine: Optional[AsyncEngine] = None) -> None:
    target = engine or get_engine()
    async with target.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)


async def dispose_db() -> None:
    global _engine, _session_factory
    if _engine is not None:
        await _engine.dispose()
    _engine = None
    _session_factory = None


def configure_engine(engine: AsyncEngine) -> None:
    """Allow tests to inject an isolated engine/session factory."""
    global _engine, _session_factory
    _engine = engine
    _session_factory = async_sessionmaker(
        bind=engine,
        class_=AsyncSession,
        expire_on_commit=False,
    )


async def get_db() -> AsyncGenerator[AsyncSession, None]:
    factory = get_session_factory()
    async with factory() as session:
        yield session


def make_gin_index_if_pg(name: str, column: Any) -> Index:
    return Index(
        name,
        column,
        postgresql_using="gin",
    )


__all__ = [
    "Base",
    "JSON",
    "StringArray",
    "configure_engine",
    "dispose_db",
    "get_db",
    "get_engine",
    "get_session_factory",
    "init_db",
    "make_gin_index_if_pg",
]
