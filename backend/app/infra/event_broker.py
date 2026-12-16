"""Thread-safe pub/sub broker fanning out structured events to async SSE subscribers."""

from __future__ import annotations

import asyncio
import contextlib
import threading
from collections.abc import Callable
from typing import Any

from app.core.timeutil import utc_now_iso


class RealtimeEventBroker:
    """Thread-safe pub/sub broker fanning out structured events to async SSE subscribers."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._seq = 0
        self._subscribers: list[tuple[asyncio.AbstractEventLoop, asyncio.Queue[dict[str, Any] | None]]] = []
        self._local_listeners: list[Callable[[dict[str, Any]], None]] = []

    @property
    def current_seq(self) -> int:
        with self._lock:
            return self._seq

    def subscribe_async(
        self, loop: asyncio.AbstractEventLoop
    ) -> tuple[asyncio.Queue[dict[str, Any] | None], Callable[[], None]]:
        q: asyncio.Queue[dict[str, Any] | None] = asyncio.Queue(maxsize=256)
        entry = (loop, q)
        with self._lock:
            self._subscribers.append(entry)

        def _unsubscribe() -> None:
            with self._lock:
                with contextlib.suppress(ValueError):
                    self._subscribers.remove(entry)

        return q, _unsubscribe

    def add_listener(self, fn: Callable[[dict[str, Any]], None]) -> Callable[[], None]:
        """Synchronous listener hook (useful for unit tests and local telemetry)."""
        with self._lock:
            self._local_listeners.append(fn)

        def _remove() -> None:
            with self._lock:
                with contextlib.suppress(ValueError):
                    self._local_listeners.remove(fn)

        return _remove

    def publish(self, event_type: str, payload: dict[str, Any]) -> dict[str, Any]:
        with self._lock:
            self._seq += 1
            envelope: dict[str, Any] = {
                "seq": self._seq,
                "type": event_type,
                "timestamp": utc_now_iso(),
                "payload": payload,
            }
            subs = list(self._subscribers)
            listeners = list(self._local_listeners)

        for fn in listeners:
            with contextlib.suppress(Exception):
                fn(envelope)

        for loop, q in subs:
            if loop.is_closed():
                continue
            with contextlib.suppress(RuntimeError):
                loop.call_soon_threadsafe(self._enqueue_safe, q, envelope)

        return envelope

    @staticmethod
    def _enqueue_safe(q: asyncio.Queue[dict[str, Any] | None], item: dict[str, Any] | None) -> None:
        if q.full():
            with contextlib.suppress(asyncio.QueueEmpty):
                q.get_nowait()
        with contextlib.suppress(asyncio.QueueFull):
            q.put_nowait(item)

    def close_all_streams(self) -> None:
        """Push None sentinel to wake and terminate all open SSE HTTP generators immediately."""
        with self._lock:
            subs = list(self._subscribers)
        for loop, q in subs:
            if not loop.is_closed():
                with contextlib.suppress(RuntimeError):
                    loop.call_soon_threadsafe(self._enqueue_safe, q, None)

