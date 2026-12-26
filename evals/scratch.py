"""A throwaway, freshly seeded database for evals, so they never touch twiggy.db."""

from __future__ import annotations

import os
import tempfile
from contextlib import asynccontextmanager
from pathlib import Path
from typing import AsyncIterator, Optional

from sqlalchemy.ext.asyncio import create_async_engine

from backend.app.config import reset_settings_cache
from backend.app.db import configure_engine, dispose_db, init_db
from scripts.seed import seed_database


@asynccontextmanager
async def scratch_catalog(*, at: str = "13:00", data_dir: Optional[Path] = None) -> AsyncIterator[None]:
    """Seed a temporary SQLite database and pin the clock to `at` (IST) while the block runs."""
    overrides = {
        "ENV": "development",
        "ENABLE_SIMULATOR": "false",
        "FIXED_CLOCK_IST": at,
        "PASSWORD_HASH_ITERATIONS": "1000",  # throwaway users; real hashing would swamp the latency numbers
    }
    before = {key: os.environ.get(key) for key in overrides}
    os.environ.update(overrides)
    reset_settings_cache()
    with tempfile.TemporaryDirectory(prefix="twiggy_eval_", ignore_cleanup_errors=True) as tmp:
        engine = create_async_engine(f"sqlite+aiosqlite:///{(Path(tmp) / 'eval.db').as_posix()}", future=True)
        configure_engine(engine)
        try:
            await init_db(engine)
            await seed_database(reset=False, data_dir=data_dir)
            yield
        finally:
            await dispose_db()
            await engine.dispose()
            for key, value in before.items():
                if value is None:
                    os.environ.pop(key, None)
                else:
                    os.environ[key] = value
            reset_settings_cache()
