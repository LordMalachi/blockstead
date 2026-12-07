"""In-process dashboard event broker for push WebSocket updates."""

import asyncio
import threading
from collections.abc import Awaitable, Callable
from dataclasses import dataclass


@dataclass(frozen=True)
class DashboardEvent:
    type: str
    payload: dict[str, object]


def _enqueue_bounded(queue: asyncio.Queue[DashboardEvent], event: DashboardEvent) -> None:
    if queue.full():
        try:
            queue.get_nowait()
        except asyncio.QueueEmpty:
            pass
    try:
        queue.put_nowait(event)
    except asyncio.QueueFull:
        pass


class EventBroker:
    """Broadcast bounded dashboard state changes to connected WebSocket clients."""

    def __init__(self, max_queue_size: int = 128) -> None:
        self._max_queue_size = max_queue_size
        self._lock = threading.Lock()
        self._subscribers: set[tuple[asyncio.AbstractEventLoop, asyncio.Queue[DashboardEvent]]] = (
            set()
        )

    def publish(self, event_type: str, payload: dict[str, object]) -> None:
        event = DashboardEvent(type=event_type, payload=payload)
        try:
            current_loop: asyncio.AbstractEventLoop | None = asyncio.get_running_loop()
        except RuntimeError:
            current_loop = None
        with self._lock:
            subscribers = tuple(self._subscribers)
        for loop, queue in subscribers:
            if loop is current_loop:
                _enqueue_bounded(queue, event)
            else:
                try:
                    loop.call_soon_threadsafe(_enqueue_bounded, queue, event)
                except RuntimeError:
                    pass

    async def subscribe(
        self, callback: Callable[[DashboardEvent], Awaitable[None]]
    ) -> None:
        loop = asyncio.get_running_loop()
        queue: asyncio.Queue[DashboardEvent] = asyncio.Queue(maxsize=self._max_queue_size)
        entry = (loop, queue)
        with self._lock:
            self._subscribers.add(entry)
        try:
            while True:
                await callback(await queue.get())
        finally:
            with self._lock:
                self._subscribers.discard(entry)
