"""The single template every state-changing operation goes through.

    with mutations.run("mcp.deleted", vendors=[v], categories=[ConfigCategory.EXTENSIONS]) as m:
        m.ok = store.delete_mcp_server(name)
        m.message = f"移除 MCP Server {v}:{name}"

`run()` takes care of the cross-cutting concerns that used to be copy-pasted ~10 times:
1. suppress watcher echoes of our own writes (paths + scopes) *before* writing;
2. audit success / no-op / failure with the caller's origin;
3. emit one structured log line;
4. publish `config.changed` for the touched categories and any extra events, only on success;
5. invalidate derived caches via `on_config_changed` hooks.
"""

from __future__ import annotations

import logging
import time
from collections.abc import Callable, Iterable, Iterator, Sequence
from contextlib import contextmanager
from dataclasses import dataclass, field
from typing import Any

from app.application.audit import AuditLog
from app.core.logging_system import get_logger, log_event
from app.infra.event_broker import RealtimeEventBroker
from app.infra.self_write_guard import SelfWriteGuard
from app.vendors.contract import ConfigCategory, SyncKind

_logger = get_logger("hub")


@dataclass
class Mutation:
    """Handle yielded by `MutationRecorder.run` for the body to report its outcome."""

    ok: bool = True
    message: str = ""
    level: int | None = None
    context: dict[str, Any] = field(default_factory=dict)
    #: Overrides the categories announced in `config.changed` (defaults to the suppressed ones).
    publish_categories: Sequence[ConfigCategory] | None = None
    events: list[tuple[str, dict[str, Any]]] = field(default_factory=list)

    def emit(self, event_type: str, payload: dict[str, Any]) -> None:
        self.events.append((event_type, payload))


class MutationRecorder:
    def __init__(self, guard: SelfWriteGuard, broker: RealtimeEventBroker, audit: AuditLog) -> None:
        self._guard = guard
        self._broker = broker
        self._audit = audit
        self._config_hooks: list[Callable[[], None]] = []

    def on_config_changed(self, hook: Callable[[], None]) -> None:
        self._config_hooks.append(hook)

    def notify_config_changed(self) -> None:
        for hook in self._config_hooks:
            hook()

    @contextmanager
    def run(
        self,
        action: str,
        *,
        vendors: Iterable[str] = (),
        categories: Sequence[ConfigCategory] = (),
        paths: Iterable[str] = (),
        suppress_sessions: Iterable[tuple[SyncKind, str, str]] = (),
        context: dict[str, Any] | None = None,
    ) -> Iterator[Mutation]:
        vendor_list = [str(v) for v in vendors]
        for p in paths:
            if p:
                self._guard.suppress_path(p)
        for v in vendor_list:
            for cat in categories:
                self._guard.suppress_scope(SyncKind.CONFIG.value, v, cat.value)
        for kind, v, target in suppress_sessions:
            self._guard.suppress_scope(str(kind), v, target)

        m = Mutation(context=dict(context or {}))
        log_vendor = vendor_list[0] if len(vendor_list) == 1 else ""
        t0 = time.perf_counter()
        try:
            yield m
        except Exception as exc:
            elapsed = (time.perf_counter() - t0) * 1000.0
            self._audit.record(action, status="error", duration_ms=elapsed, error=str(exc))
            log_event(
                _logger,
                logging.WARNING,
                f"操作失败 {action}: {exc}",
                event=f"{action}.failed",
                vendor=log_vendor,
                duration_ms=elapsed,
                context={**m.context, "targets": vendor_list, "error": str(exc)},
            )
            raise

        elapsed = (time.perf_counter() - t0) * 1000.0
        self._audit.record(action, status="ok" if m.ok else "noop", duration_ms=elapsed)
        log_event(
            _logger,
            m.level if m.level is not None else (logging.INFO if m.ok else logging.WARNING),
            m.message or action,
            event=action,
            vendor=log_vendor,
            duration_ms=elapsed,
            context={**m.context, "targets": vendor_list, "ok": m.ok},
        )
        if not m.ok:
            return
        cats = list(m.publish_categories if m.publish_categories is not None else categories)
        if cats:
            self.notify_config_changed()
            for v in vendor_list:
                self._broker.publish("config.changed", {"vendor": v, "categories": [c.value for c in cats]})
        for event_type, payload in m.events:
            self._broker.publish(event_type, payload)
