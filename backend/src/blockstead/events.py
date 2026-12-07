"""In-process dashboard event broker for push WebSocket updates."""

import asyncio
from collections.abc import Awaitable, Callable
from dataclasses import dataclass


@dataclass(frozen=True)
class DashboardEvent:
    type: str
    payload: dict[str, object]


class EventBroker:
    """Broadcast bounded dashboard state changes to connected WebSocket clients."""

    def __init__(self, max_queue_size: int = 128) -> None:
        self._max_queue_size = max_queue_size
        self._subscribers: set[asyncio.Queue[DashboardEvent]] = set()

    def publish(self, event_type: str, payload: dict[str, object]) -> None:
        event = DashboardEvent(type=event_type, payload=payload)
        for queue in tuple(self._subscribers):
            if queue.full():
                try:
                    queue.get_nowait()
                except asyncio.QueueEmpty:
                    pass
            try:
                queue.put_nowait(event)
            except asyncio.QueueFull:
                pass

    async def subscribe(
        self, callback: Callable[[DashboardEvent], Awaitable[None]]
    ) -> None:
        queue: asyncio.Queue[DashboardEvent] = asyncio.Queue(maxsize=self._max_queue_size)
        self._subscribers.add(queue)
        try:
            while True:
                await callback(await queue.get())
        finally:
            self._subscribers.discard(queue)
