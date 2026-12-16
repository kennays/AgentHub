"""Audit trail of every state-changing operation, regardless of entry point (REST, command bus, jobs)."""

from __future__ import annotations

import contextvars
import threading
import time
import uuid
from collections import deque
from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any

from app.core.timeutil import utc_now_iso

#: Who triggered the current operation ("local_ui", "rest_api", "remote_mobile", "watcher", "job", ...).
_origin: contextvars.ContextVar[str] = contextvars.ContextVar("agenthub_origin", default="local_ui")


def current_origin() -> str:
    return _origin.get()


@contextmanager
def bind_origin(origin: str) -> Iterator[None]:
    token = _origin.set(origin or "local_ui")
    try:
        yield
    finally:
        _origin.reset(token)


class AuditLog:
    """Bounded in-memory audit ring (newest first when read)."""

    def __init__(self, capacity: int = 200) -> None:
        self._lock = threading.Lock()
        self._entries: deque[dict[str, Any]] = deque(maxlen=capacity)

    def record(
        self,
        action: str,
        *,
        status: str,
        duration_ms: float = 0.0,
        error: str = "",
        command_id: str | None = None,
    ) -> dict[str, Any]:
        entry = {
            "command_id": command_id or uuid.uuid4().hex,
            "action": action,
            "origin": current_origin(),
            "requested_at": utc_now_iso(),
            "duration_ms": round(duration_ms, 2),
            "status": status,
        }
        if error:
            entry["error"] = error[:500]
        with self._lock:
            self._entries.append(entry)
        return entry

    @contextmanager
    def track(self, action: str) -> Iterator[None]:
        """Record `ok` / `error` for the wrapped block (re-raises errors)."""
        t0 = time.perf_counter()
        try:
            yield
        except Exception as exc:
            self.record(action, status="error", duration_ms=(time.perf_counter() - t0) * 1000.0, error=str(exc))
            raise
        self.record(action, status="ok", duration_ms=(time.perf_counter() - t0) * 1000.0)

    def recent(self, limit: int = 50) -> list[dict[str, Any]]:
        with self._lock:
            items = list(self._entries)
        return list(reversed(items))[:limit]
