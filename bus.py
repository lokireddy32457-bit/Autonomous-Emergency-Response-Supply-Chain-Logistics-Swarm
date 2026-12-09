import asyncio
from datetime import datetime, timezone
from typing import Any


MAX_SSE_SUBSCRIBERS = 32


class MessageBus:
    """In-memory pub/sub message bus with SSE subscriber queues."""

    def __init__(self) -> None:
        self.events: list[dict[str, Any]] = []
        self._subscribers: set[asyncio.Queue[dict[str, Any]]] = set()
        self._seq: int = 0

    def publish(
        self,
        agent: str,
        to: str,
        type: str,
        text: str,
        data: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        self._seq += 1
        event = {
            "id": self._seq,
            "timestamp": datetime.now(timezone.utc).isoformat(),
            "agent": agent,
            "to": to,
            "type": type,
            "text": text,
            "data": data or {},
        }
        # Keep vehicle_position out of unbounded history if needed, or cap total events
        if type != "vehicle_position":
            self.events.append(event)
            if len(self.events) > 500:
                self.events = self.events[-500:]

        for q in list(self._subscribers):
            try:
                q.put_nowait(event)
            except asyncio.QueueFull:
                pass
        return event

    def subscribe(self) -> asyncio.Queue[dict[str, Any]] | None:
        if len(self._subscribers) >= MAX_SSE_SUBSCRIBERS:
            return None
        q: asyncio.Queue[dict[str, Any]] = asyncio.Queue(maxsize=256)
        self._subscribers.add(q)
        return q

    def unsubscribe(self, q: asyncio.Queue[dict[str, Any]]) -> None:
        self._subscribers.discard(q)

    def clear(self) -> None:
        self.events.clear()
        self._seq = 0


bus = MessageBus()
