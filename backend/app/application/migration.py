"""Strictly cross-vendor context migration use case."""

from __future__ import annotations

import logging
import time
from pathlib import Path

from app.application.mutation import MutationRecorder
from app.application.session_index import SessionIndexService
from app.core.errors import NotFoundError
from app.core.logging_system import get_logger, log_event
from app.core.timeutil import utc_now_iso
from app.infra.hub_db import HubDatabase
from app.infra.platform import WorkspacePathMapper
from app.infra.self_write_guard import SelfWriteGuard
from app.models.ir import MigrationRequest, MigrationResult, SameVendorMigrationError, ensure_cross_vendor
from app.vendors.contract import SyncKind
from app.vendors.registry import VendorRegistry

_logger = get_logger("hub")


class MigrationService:
    def __init__(
        self,
        registry: VendorRegistry,
        db: HubDatabase,
        sessions: SessionIndexService,
        mutations: MutationRecorder,
        guard: SelfWriteGuard,
    ) -> None:
        self._registry = registry
        self._db = db
        self._sessions = sessions
        self._mutations = mutations
        self._guard = guard

    def migrate(self, request: MigrationRequest, *, target_home_override: Path | None = None) -> MigrationResult:
        src_v, tgt_v = request.source_vendor, request.target_vendor
        try:
            ensure_cross_vendor(src_v, tgt_v)
        except SameVendorMigrationError:
            log_event(
                _logger,
                logging.WARNING,
                f"拦截同厂商迁移请求: {src_v} -> {tgt_v}",
                event="migration.rejected_same_vendor",
                vendor=src_v,
                context={"session_id": request.source_session_id},
            )
            raise
        target = self._registry.get(tgt_v)
        self._registry.get(src_v)

        source = self._sessions.get_session(src_v, request.source_session_id, refresh=True)
        if source is None:
            log_event(
                _logger,
                logging.WARNING,
                f"迁移源会话不存在: {src_v}:{request.source_session_id}",
                event="migration.source_not_found",
                vendor=src_v,
            )
            raise NotFoundError(f"未找到源会话: {src_v}:{request.source_session_id}")

        # Multi-device workspace path mapping unless the caller pinned target_cwd
        if not request.target_cwd and source.project_path:
            request.target_cwd = WorkspacePathMapper(self._db.list_path_mappings()).to_local(source.project_path)

        log_event(
            _logger,
            logging.INFO,
            f"开始跨厂商迁移: {src_v}:{source.id[:8]} -> {tgt_v} (surface={request.target_surface.value})",
            event="migration.started",
            vendor=tgt_v,
            surface=request.target_surface.value,
            context={
                "source_vendor": src_v,
                "source_session_id": source.id,
                "source_title": source.title,
                "target_cwd": request.target_cwd,
                "preserve_thinking": request.preserve_thinking,
                "translate_tools": request.translate_tools,
            },
        )

        writes_live_home = target_home_override is None
        suppress = (
            [(SyncKind.SESSION_CATALOG, tgt_v, ""), (SyncKind.SESSION_SINGLE, tgt_v, "")] if writes_live_home else []
        )
        t0 = time.perf_counter()
        with self._mutations.run("migration.completed", vendors=[tgt_v], suppress_sessions=suppress) as m:
            result = target.write_migrated_session(source, request, target_home_override=target_home_override)
            self._db.record_migration(utc_now_iso(), result.model_dump())

            if writes_live_home:
                self._guard.suppress_path(result.target_path)
                self._guard.suppress_scope(SyncKind.SESSION_SINGLE.value, tgt_v, result.target_session_id)
                self._guard.clear_scope(SyncKind.SESSION_SINGLE.value, tgt_v, "")
                self._sessions.ingest_loaded(target, result.target_session_id)

            m.level = logging.WARNING if result.warnings else logging.INFO
            m.message = (
                f"跨厂商迁移完成: {src_v} -> {tgt_v}:{result.target_session_id[:12]} "
                f"(端面={','.join(result.synced_surfaces)})"
            )
            m.context.update(
                {
                    "source_vendor": src_v,
                    "target_session_id": result.target_session_id,
                    "target_path": result.target_path,
                    "synced_surfaces": result.synced_surfaces,
                    "events_migrated": result.events_migrated,
                    "thinking_blocks_migrated": result.thinking_blocks_migrated,
                    "tool_calls_translated": result.tool_calls_translated,
                    "media_migrated": result.media_migrated,
                    "external_outputs_relocated": result.external_outputs_relocated,
                    "compaction_applied": result.compaction_applied,
                    "warnings": result.warnings,
                    "total_duration_ms": round((time.perf_counter() - t0) * 1000.0, 2),
                }
            )
        return result

    def history(self, limit: int = 50) -> list[dict]:
        return self._db.list_migrations(limit)
