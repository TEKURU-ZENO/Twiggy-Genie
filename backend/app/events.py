"""Per-user asyncio pub/sub broker powering live SSE order updates."""

from __future__ import annotations

import asyncio
from collections import defaultdict
from typing import Any, AsyncGenerator, Dict, List


class OrderEventBroker:
    def __init__(self) -> None:
        self._subscribers: Dict[str, List[asyncio.Queue[Dict[str, Any]]]] = defaultdict(list)

    async def publish(self, user_id: str, payload: Dict[str, Any]) -> None:
        queues = list(self._subscribers.get(user_id, []))
        for q in queues:
            try:
                q.put_nowait(payload)
            except asyncio.QueueFull:
                pass

    async def subscribe(self, user_id: str) -> AsyncGenerator[Dict[str, Any], None]:
        q: asyncio.Queue[Dict[str, Any]] = asyncio.Queue(maxsize=64)
        self._subscribers[user_id].append(q)
        try:
            while True:
                event = await q.get()
                yield event
        finally:
            try:
                self._subscribers[user_id].remove(q)
            except ValueError:
                pass
            if not self._subscribers[user_id]:
                self._subscribers.pop(user_id, None)


broker = OrderEventBroker()
