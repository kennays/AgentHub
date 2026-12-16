"""Vendor-agnostic time and identifier helpers shared by every layer."""

from __future__ import annotations

import os
import time
import uuid
from datetime import UTC, datetime
from typing import Any


def utc_now_iso() -> str:
    return datetime.now(UTC).isoformat().replace("+00:00", "Z")


def epoch_to_iso(ts: int | float | None) -> str | None:
    if ts is None:
        return None
    try:
        val = float(ts)
        # Heuristic: > 1e12 is milliseconds
        if val > 1_000_000_000_000:
            val /= 1000.0
        if val <= 0:
            return None
        return datetime.fromtimestamp(val, tz=UTC).isoformat().replace("+00:00", "Z")
    except (OverflowError, OSError, ValueError, TypeError):
        return None


def valid_rfc3339(value: Any) -> str | None:
    if not isinstance(value, str) or "T" not in value:
        return None
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        return parsed.replace(tzinfo=UTC).isoformat().replace("+00:00", "Z")
    return value


def generate_uuid7(ts_ms: int | None = None) -> str:
    """Generate an RFC 9562 time-ordered UUIDv7."""
    ms = ts_ms if ts_ms is not None else int(time.time() * 1000)
    rand_a = int.from_bytes(os.urandom(2), "big") & 0x0FFF
    rand_b = int.from_bytes(os.urandom(8), "big") & 0x3FFFFFFFFFFFFFFF
    val = ((ms & 0xFFFFFFFFFFFF) << 80) | (0x7 << 76) | (rand_a << 64) | (0x2 << 62) | rand_b
    return str(uuid.UUID(int=val))
