"""Routes coalesced file-watcher `SyncTask`s to the application services."""

from __future__ import annotations

import logging

from app.application.audit import bind_origin
from app.application.mutation import MutationRecorder
from app.application.session_index import SessionIndexService
from app.core.logging_system import get_logger, log_event
from app.infra.event_broker import RealtimeEventBroker
from app.vendors.contract import SyncKind, SyncTask

_logger = get_logger("realtime")


class RealtimeSyncHandler:
    def __init__(self, sessions: SessionIndexService, mutations: MutationRecorder, broker: RealtimeEventBroker) -> None:
        self._sessions = sessions
        self._mutations = mutations
        self._broker = broker

    def __call__(self, tasks: list[SyncTask]) -> None:
        catalog_vendors: set[str] = set()
        singles: list[tuple[str, str]] = []
        config_changes: dict[str, set[str]] = {}
        for t in tasks:
            if t.kind == SyncKind.SESSION_CATALOG:
                catalog_vendors.add(t.vendor)
            elif t.kind == SyncKind.SESSION_SINGLE and t.target:
                singles.append((t.vendor, t.target))
            elif t.kind == SyncKind.CONFIG and t.target:
                config_changes.setdefault(t.vendor, set()).add(t.target)

        with bind_origin("watcher"):
            for v in sorted(catalog_vendors):
                try:
                    self._sessions.sync_vendor(v)
                except Exception as exc:
                    log_event(
                        _logger,
                        logging.WARNING,
                        f"增量同步厂商会话目录失败 ({v}): {exc}",
                        event="realtime.sync_catalog_failed",
                        vendor=v,
                        context={"error": str(exc)},
                    )

            seen: set[tuple[str, str]] = set()
            for v, sid in singles:
                if v in catalog_vendors or (v, sid) in seen:
                    continue
                seen.add((v, sid))
                try:
                    self._sessions.sync_session(v, sid)
                except Exception as exc:
                    log_event(
                        _logger,
                        logging.WARNING,
                        f"实时同步单条会话失败 ({v}:{sid[:12]}): {exc}",
                        event="realtime.sync_session_failed",
                        vendor=v,
                        context={"session_id": sid, "error": str(exc)},
                    )

        if config_changes:
            self._mutations.notify_config_changed()
        for v, cats in config_changes.items():
            sorted_cats = sorted(cats)
            log_event(
                _logger,
                logging.INFO,
                f"检测到 {v} 本地配置更新: {sorted_cats}",
                event="realtime.config_changed",
                vendor=v,
                context={"categories": sorted_cats},
            )
            self._broker.publish("config.changed", {"vendor": v, "categories": sorted_cats})
