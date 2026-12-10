"""Vendor Schema Evolution & Forward-Compatibility Engine.

Protects AgentHub when Codex, Claude Code, or Antigravity upgrade versions and introduce:
1. New fields on existing JSONL/JSON records -> captured losslessly into `extra_fields`
2. New content block types / step types / SQLite item_types -> preserved as `EventKind.EXTENSION`
3. New or renamed SQLite columns -> dynamically introspected via `PRAGMA table_info`
4. Drift telemetry -> surfaced in `/api/system/schema-health` so developers see new vendor fields immediately.
"""

from __future__ import annotations

import json
import logging
import sqlite3
import threading
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

from app.core.logging_system import get_logger, log_event

_drift_logger = get_logger("schema_drift")


@dataclass
class SchemaDriftNotice:
    vendor: str
    component: str          # e.g., "claude.jsonl", "codex.sqlite.thread_items", "antigravity.transcript"
    kind: str               # "unknown_record_type" | "unknown_block_type" | "unknown_fields" | "new_sqlite_column"
    identifier: str         # e.g., block type name or table.column
    sample_keys: list[str] = field(default_factory=list)
    source_hint: str = ""
    count: int = 1
    first_seen_at: str = field(
        default_factory=lambda: datetime.now(UTC).isoformat().replace("+00:00", "Z")
    )

    def to_dict(self) -> dict[str, Any]:
        return {
            "vendor": self.vendor,
            "component": self.component,
            "kind": self.kind,
            "identifier": self.identifier,
            "sample_keys": self.sample_keys,
            "source_hint": self.source_hint,
            "count": self.count,
            "first_seen_at": self.first_seen_at,
        }


class SchemaDriftRegistry:
    """Thread-safe collector for non-breaking vendor schema evolution notices."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._notices: dict[tuple[str, str, str, str], SchemaDriftNotice] = {}

    def record(
        self,
        *,
        vendor: str,
        component: str,
        kind: str,
        identifier: str,
        sample_keys: list[str] | None = None,
        source_hint: str = "",
    ) -> None:
        key = (vendor, component, kind, identifier)
        is_new = False
        with self._lock:
            existing = self._notices.get(key)
            if existing is not None:
                existing.count += 1
                if sample_keys:
                    merged = sorted(set(existing.sample_keys) | set(sample_keys))[:20]
                    existing.sample_keys = merged
            else:
                is_new = True
                self._notices[key] = SchemaDriftNotice(
                    vendor=vendor,
                    component=component,
                    kind=kind,
                    identifier=identifier,
                    sample_keys=sorted(set(sample_keys or []))[:20],
                    source_hint=source_hint,
                )
        if is_new:
            log_event(
                _drift_logger,
                logging.INFO,
                f"观测到厂商新增/扩展字段特征 [{vendor}] {component} -> {kind}:{identifier} (已无损透传保留)",
                event="schema.drift_detected",
                vendor=vendor,
                context={
                    "component": component,
                    "kind": kind,
                    "identifier": identifier,
                    "sample_keys": sorted(set(sample_keys or []))[:20],
                    "source_hint": source_hint,
                },
            )

    def list_notices(self, vendor: str | None = None) -> list[dict[str, Any]]:
        with self._lock:
            vals = list(self._notices.values())
        if vendor:
            vals = [v for v in vals if v.vendor == vendor]
        vals.sort(key=lambda x: (x.vendor, -x.count, x.identifier))
        return [v.to_dict() for v in vals]

    def clear(self) -> None:
        with self._lock:
            self._notices.clear()


# Singleton registry shared across vendor readers
DRIFT_REGISTRY = SchemaDriftRegistry()


def capture_unknown_fields(
    raw: dict[str, Any],
    known_keys: set[str] | frozenset[str],
    *,
    vendor: str,
    component: str,
    record_label: str,
    report_drift: bool = True,
) -> dict[str, Any]:
    """Return all newly added/unrecognized keys from a vendor dict without failing."""
    unknown = {k: v for k, v in raw.items() if k not in known_keys}
    if unknown and report_drift:
        DRIFT_REGISTRY.record(
            vendor=vendor,
            component=component,
            kind="unknown_fields",
            identifier=record_label,
            sample_keys=list(unknown.keys()),
        )
    return unknown


def heuristic_text_from_unknown(payload: Any, label: str = "extension") -> str:
    """Extract readable fallback text when a vendor introduces a new block/item type."""
    if isinstance(payload, str):
        return payload
    if isinstance(payload, dict):
        for candidate in ("text", "content", "summary", "message", "title", "output", "description"):
            val = payload.get(candidate)
            if isinstance(val, str) and val.strip():
                return f"[{label}] {val.strip()}"
            if isinstance(val, list):
                parts = [
                    x.get("text", "") if isinstance(x, dict) else (x if isinstance(x, str) else "")
                    for x in val
                ]
                joined = "\n".join(p for p in parts if p).strip()
                if joined:
                    return f"[{label}] {joined}"
        try:
            preview = json.dumps(payload, ensure_ascii=False)[:600]
            return f"[{label}] {preview}"
        except Exception:
            pass
    return f"[{label}]"


def introspect_sqlite_table(
    conn: sqlite3.Connection,
    table_name: str,
    known_columns: set[str] | frozenset[str],
    *,
    vendor: str,
    db_label: str,
) -> set[str]:
    """Return actual columns present in a SQLite table and record any newly added vendor columns."""
    rows = conn.execute(f"PRAGMA table_info('{table_name}')").fetchall()
    actual = {str(r[1]) for r in rows}
    new_cols = actual - set(known_columns)
    if new_cols:
        DRIFT_REGISTRY.record(
            vendor=vendor,
            component=f"{db_label}.{table_name}",
            kind="new_sqlite_column",
            identifier=",".join(sorted(new_cols)),
            sample_keys=sorted(actual),
        )
    return actual
