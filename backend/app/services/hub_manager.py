"""Modular HubManager wired with VendorRegistry, OSPlatformAdapter, SchemaDrift, and Cloud/CommandBus seams."""

from __future__ import annotations

import logging
import sys
import threading
import time
import uuid
from pathlib import Path
from typing import Any

from app.adapters.antigravity import AntigravityAdapter
from app.adapters.claude_code import ClaudeCodeAdapter
from app.adapters.codex import CodexAdapter
from app.adapters.common import utc_now_iso
from app.cloud.seams import (
    ActionCommandBus,
    CloudSyncTransport,
    EntitlementProvider,
    LocalFreeEntitlementProvider,
    NoopCloudSyncTransport,
    RemoteCommandEnvelope,
)
from app.core.logging_system import LOG_MANAGER, bind_trace_id, get_logger, log_event
from app.core.schema_tolerant import DRIFT_REGISTRY
from app.db.hub_db import HubDatabase
from app.models.ir import (
    IRMcpServer,
    IRMemoryItem,
    IRPlugin,
    IRSession,
    IRSessionSummary,
    IRSkill,
    IRVendorPreferences,
    MigrationRequest,
    MigrationResult,
    Vendor,
)
from app.platform.os_adapter import (
    OSPlatformAdapter,
    WorkspacePathMapper,
    get_current_platform,
    get_or_create_device_id,
)
from app.services.realtime_sync import (
    RealtimeEventBroker,
    SelfWriteGuard,
    VendorDirectoryWatcher,
)
from app.services.tool_translator import reload_tool_mapping_spec
from app.vendors.registry import VendorPluginBundle, VendorRegistry


class HubManager:
    def __init__(
        self,
        db_path: Path,
        *,
        platform_adapter: OSPlatformAdapter | None = None,
        registry: VendorRegistry | None = None,
        entitlements: EntitlementProvider | None = None,
        sync_transport: CloudSyncTransport | None = None,
        codex_adapter: CodexAdapter | None = None,
        claude_adapter: ClaudeCodeAdapter | None = None,
        antigravity_adapter: AntigravityAdapter | None = None,
    ) -> None:
        self.platform = platform_adapter or get_current_platform()
        self.device_id = get_or_create_device_id(db_path.parent)
        self.db = HubDatabase(db_path, device_id=self.device_id)

        self.entitlements = entitlements or LocalFreeEntitlementProvider(
            device_id=self.device_id,
            os_name=self.platform.os_name,
        )
        self.sync_transport = sync_transport or NoopCloudSyncTransport()
        self.command_bus = ActionCommandBus(self.entitlements)

        self.registry = registry or VendorRegistry()
        if not self.registry.vendors():
            self.registry.register(
                VendorPluginBundle.from_unified_adapter(
                    codex_adapter or CodexAdapter(platform_adapter=self.platform)
                )
            )
            self.registry.register(
                VendorPluginBundle.from_unified_adapter(
                    claude_adapter or ClaudeCodeAdapter(platform_adapter=self.platform)
                )
            )
            self.registry.register(
                VendorPluginBundle.from_unified_adapter(
                    antigravity_adapter or AntigravityAdapter(platform_adapter=self.platform)
                )
            )

        self._logger = get_logger("hub")
        self.event_broker = RealtimeEventBroker()
        self.self_write_guard = SelfWriteGuard()
        self.watcher: VendorDirectoryWatcher | None = None
        self._index_lock = threading.RLock()
        self._asset_counts_lock = threading.Lock()
        self._asset_counts_cache: dict[str, int] | None = None
        self.last_recycled_counts: dict[str, int] = {}
        self._register_commands()
        log_event(
            self._logger,
            logging.INFO,
            "HubManager 核心管理器已就绪",
            event="hub.initialized",
            context={
                "os": self.platform.os_name,
                "device_id": self.device_id,
                "db_path": str(db_path),
                "vendors": [v.value for v in self.registry.vendors()],
            },
        )

    def _register_commands(self) -> None:
        """Register all mutations on the unified Command Bus (local UI today + remote/mobile cloud relay later)."""
        self.command_bus.register(
            "session.reindex",
            lambda p: self.reindex_all([Vendor(p["vendor"])] if p.get("vendor") else None),
        )
        self.command_bus.register(
            "session.purge",
            lambda p: self.purge_session(Vendor(p["vendor"]), p["session_id"]),
        )
        self.command_bus.register(
            "session.empty_recycle_bin",
            lambda p: self.empty_recycle_bin(Vendor(p["vendor"]) if p.get("vendor") else None),
        )
        self.command_bus.register(
            "session.migrate",
            lambda p: self.migrate_session(MigrationRequest.model_validate(p)).model_dump(),
        )
        self.command_bus.register(
            "skill.distribute",
            lambda p: [
                s.model_dump()
                for s in self.save_or_distribute_skill(
                    p["name"],
                    p["content"],
                    [Vendor(v) for v in p["target_vendors"]],
                    scope=p.get("scope", "global"),
                    project_path=p.get("project_path", ""),
                )
            ],
        )
        self.command_bus.register(
            "mcp.distribute",
            lambda p: [
                m.model_dump()
                for m in self.distribute_mcp_server(
                    p["name"], p["config"], [Vendor(v) for v in p["target_vendors"]]
                )
            ],
        )
        self.command_bus.register(
            "preferences.broadcast_instructions",
            lambda p: {
                k: v.model_dump()
                for k, v in self.broadcast_global_instructions(
                    p["content"], [Vendor(v) for v in p["target_vendors"]]
                ).items()
            },
        )

    def dispatch_command(self, action: str, payload: dict[str, Any], *, origin: str = "local_ui") -> Any:
        env = RemoteCommandEnvelope(
            command_id=str(uuid.uuid4()),
            action=action,
            payload=payload,
            origin=origin,
        )
        return self.command_bus.dispatch(env)

    def start_realtime_watcher(self, *, debounce_ms: int = 1200, max_wait_ms: int = 5000) -> None:
        if self.watcher is not None and self.watcher.is_running:
            return
        self.watcher = VendorDirectoryWatcher(
            self,
            debounce_ms=debounce_ms,
            max_wait_ms=max_wait_ms,
        )
        self.watcher.start()

    def stop_realtime_watcher(self) -> None:
        if self.watcher is not None:
            self.watcher.stop()
            self.watcher = None
        else:
            self.event_broker.close_all_streams()

    def get_system_status(self) -> dict[str, Any]:
        return {
            "os": self.platform.os_name,
            "python_executable": sys.executable,
            "python_version": sys.version.split()[0],
            "device_id": self.device_id,
            "account": self.entitlements.get_status().model_dump(),
            "cloud_sync_connected": self.sync_transport.is_connected(),
            "registered_vendors": [v.value for v in self.registry.vendors()],
            "detected_paths": {
                "codex_home": str(self.platform.codex_home()),
                "claude_home": str(self.platform.claude_home()),
                "gemini_home": str(self.platform.gemini_home()),
            },
            "realtime": {
                "watching": bool(self.watcher and self.watcher.is_running),
                "watched_roots": self.watcher.watched_roots if self.watcher else [],
                "event_seq": self.event_broker.current_seq,
            },
            "path_mappings": self.db.list_path_mappings(),
            "media_store": self.db.media_store.get_stats(),
            "recycle_bin_count": self.db.count_recycle_bin_sessions(),
            "recent_commands": self.command_bus.recent_audit_log()[:20],
            "logging": LOG_MANAGER.get_stats(),
        }

    def get_schema_health(self) -> dict[str, Any]:
        notices = DRIFT_REGISTRY.list_notices()
        return {
            "drift_count": len(notices),
            "forward_compat_mode": "tolerant_passthrough",
            "notices": notices,
        }

    def reload_tool_specs(self) -> dict[str, Any]:
        reload_tool_mapping_spec()
        return {"ok": True}

    # =====================================================================
    # Pillar 1: Sessions & FTS5 Indexing
    # =====================================================================

    def invalidate_asset_counts_cache(self) -> None:
        with self._asset_counts_lock:
            self._asset_counts_cache = None

    def _get_cached_asset_counts(self) -> dict[str, int]:
        with self._asset_counts_lock:
            if self._asset_counts_cache is not None:
                return dict(self._asset_counts_cache)
        computed = {
            "memories_count": len(self.list_all_memories()),
            "skills_count": len(self.list_all_skills()),
            "plugins_count": len(self.list_all_plugins()),
            "mcp_count": len(self.list_all_mcp_servers()),
        }
        with self._asset_counts_lock:
            self._asset_counts_cache = computed
        return dict(computed)

    def get_overview_stats(self) -> dict[str, Any]:
        """Fast O(1) overview combining SQLite GROUP BY session aggregates + cached config asset counts."""
        agg = self.db.get_session_overview_aggregates()
        assets = self._get_cached_asset_counts()
        return {**agg, **assets}

    def reindex_all(self, vendors: list[Vendor] | None = None, *, force: bool = False) -> dict[str, int]:
        t0 = time.perf_counter()
        counts: dict[str, int] = {}
        recycled_counts: dict[str, int] = {}
        targets = vendors or self.registry.vendors()

        with self._index_lock:
            for v in targets:
                vt0 = time.perf_counter()
                bundle = self.registry.get(v)
                live_fps = None if force else bundle.reader.probe_session_fingerprints()

                if live_fps is not None and not force:
                    known_fps, empty_ids = self.db.get_known_fingerprints(v)
                    changed_ids = {
                        sid
                        for sid, fp in live_fps.items()
                        if known_fps.get(sid) != fp
                    }
                    skipped_unchanged = max(0, len(live_fps) - len(changed_ids))
                    parsed_count = 0
                    fp_updates: list[tuple[str, str, bool]] = []

                    if changed_ids:
                        loaded_map = bundle.reader.load_sessions_by_ids(changed_ids)
                        for sid in sorted(changed_ids):
                            fp = live_fps[sid]
                            sess = loaded_map.get(sid)
                            if sess is not None and sess.event_count > 0:
                                self.db.upsert_session(sess, source_fingerprint=fp)
                                empty_ids.discard(sid)
                                fp_updates.append((sess.id, fp, False))
                                if sid != sess.id:
                                    fp_updates.append((sid, fp, False))
                                parsed_count += 1
                            else:
                                empty_ids.add(sid)
                                fp_updates.append((sid, fp, True))
                                self.db.recycle_single_session(v, sid)

                    self.db.save_known_fingerprints(
                        v,
                        fp_updates,
                        prune_live_ids=set(live_fps.keys()),
                    )
                    valid_live_ids = set(live_fps.keys()) - empty_ids
                    moved_to_recycle = self.db.reconcile_vendor_sessions(v, valid_live_ids)
                    active_cnt = len(self.db.get_active_fingerprints(v))
                    counts[v.value] = active_cnt
                    recycled_counts[v.value] = moved_to_recycle
                    log_event(
                        self._logger,
                        logging.INFO,
                        f"完成 {v.value} 增量会话对账: 活跃 {active_cnt} 条（增量解析 {parsed_count} 条，指纹跳过 {skipped_unchanged} 条，移入回收站 {moved_to_recycle} 条）",
                        event="index.vendor_completed",
                        vendor=v.value,
                        duration_ms=(time.perf_counter() - vt0) * 1000.0,
                        context={
                            "indexed_count": active_cnt,
                            "parsed_count": parsed_count,
                            "skipped_unchanged": skipped_unchanged,
                            "moved_to_recycle_bin": moved_to_recycle,
                        },
                    )
                    continue

                # Forced full scan (`force=True`) or future adapter without fingerprint probing
                probe_map = bundle.reader.probe_session_fingerprints() or {}
                full_sessions = bundle.reader.load_all_sessions()
                live_ids: set[str] = set()
                fp_records: list[tuple[str, str, bool]] = []
                for full in full_sessions:
                    live_ids.add(full.id)
                    fp = probe_map.get(full.id, "")
                    self.db.upsert_session(full, source_fingerprint=fp)
                    if fp:
                        fp_records.append((full.id, fp, False))
                for sid, fp in probe_map.items():
                    if sid not in live_ids and fp:
                        fp_records.append((sid, fp, True))
                if probe_map:
                    self.db.save_known_fingerprints(v, fp_records, prune_live_ids=set(probe_map.keys()))
                moved_to_recycle = self.db.reconcile_vendor_sessions(v, live_ids)
                counts[v.value] = len(full_sessions)
                recycled_counts[v.value] = moved_to_recycle
                log_event(
                    self._logger,
                    logging.INFO,
                    f"完成 {v.value} 全量强制扫描，共索引 {len(full_sessions)} 条活跃会话（移入回收站 {moved_to_recycle} 条）",
                    event="index.vendor_completed",
                    vendor=v.value,
                    duration_ms=(time.perf_counter() - vt0) * 1000.0,
                    context={"indexed_count": len(full_sessions), "moved_to_recycle_bin": moved_to_recycle},
                )

        self.last_recycled_counts = recycled_counts
        log_event(
            self._logger,
            logging.INFO,
            f"会话扫描与源端对账完成: active={counts}, moved_to_recycle_bin={recycled_counts}",
            event="index.all_completed",
            duration_ms=(time.perf_counter() - t0) * 1000.0,
            context={"counts": counts, "moved_to_recycle_bin": recycled_counts},
        )
        self.event_broker.publish(
            "index.completed",
            {"counts": counts, "moved_to_recycle_bin": recycled_counts},
        )
        return counts

    def sync_single_session(self, vendor: Vendor, session_id: str) -> bool:
        """Incremental O(1) single-session sync triggered by file watcher."""
        with self._index_lock:
            bundle = self.registry.get(vendor)
            probe_map = bundle.reader.probe_session_fingerprints() or {}
            fp = probe_map.get(session_id, "")
            if fp:
                known_fps, _ = self.db.get_known_fingerprints(vendor)
                if known_fps.get(session_id) == fp:
                    return False

            sess = bundle.reader.load_session(session_id)
            if sess and sess.event_count > 0:
                effective_fp = probe_map.get(sess.id, fp)
                summary, changed = self.db.upsert_session(sess, source_fingerprint=effective_fp)
                if effective_fp:
                    self.db.save_known_fingerprints(vendor, [(sess.id, effective_fp, False)])
                if changed:
                    log_event(
                        self._logger,
                        logging.INFO,
                        f"实时增量同步会话: {vendor.value}:{sess.id[:12]} ({sess.title[:36]})",
                        event="realtime.session_upserted",
                        vendor=vendor.value,
                        context={"session_id": sess.id, "event_count": sess.event_count},
                    )
                    self.event_broker.publish(
                        "session.upserted",
                        {
                            "vendor": vendor.value,
                            "session_id": sess.id,
                            "summary": summary.model_dump(),
                        },
                    )
                return changed

            if fp:
                self.db.save_known_fingerprints(vendor, [(session_id, fp, True)])
            recycled = self.db.recycle_single_session(vendor, session_id)
            if recycled is not None:
                log_event(
                    self._logger,
                    logging.INFO,
                    f"检测到源端会话已删除，自动移入回收站: {vendor.value}:{session_id[:12]}",
                    event="realtime.session_recycled",
                    vendor=vendor.value,
                    context={"session_id": session_id},
                )
                self.event_broker.publish(
                    "session.recycled",
                    {
                        "vendor": vendor.value,
                        "session_id": session_id,
                        "summary": recycled.model_dump(),
                    },
                )
                return True
            return False

    def sync_vendor_incremental(self, vendor: Vendor) -> int:
        """Fast fingerprint-diff sync for shared catalog SQLite updates (Codex/Antigravity/Claude index)."""
        with self._index_lock:
            bundle = self.registry.get(vendor)
            live_fps = bundle.reader.probe_session_fingerprints()
            if live_fps is None:
                self.reindex_all([vendor])
                return 1

            known_fps, empty_ids = self.db.get_known_fingerprints(vendor)
            changed_ids = {
                sid
                for sid, fp in live_fps.items()
                if known_fps.get(sid) != fp
            }

            mutations = 0
            fp_updates: list[tuple[str, str, bool]] = []
            if changed_ids:
                loaded_map = bundle.reader.load_sessions_by_ids(changed_ids)
                for sid in sorted(changed_ids):
                    fp = live_fps[sid]
                    sess = loaded_map.get(sid)
                    if sess is not None and sess.event_count > 0:
                        summary, changed = self.db.upsert_session(sess, source_fingerprint=fp)
                        empty_ids.discard(sid)
                        fp_updates.append((sess.id, fp, False))
                        if changed:
                            mutations += 1
                            log_event(
                                self._logger,
                                logging.INFO,
                                f"实时目录对账更新会话: {vendor.value}:{sess.id[:12]} ({sess.title[:36]})",
                                event="realtime.session_upserted",
                                vendor=vendor.value,
                                context={"session_id": sess.id, "event_count": sess.event_count},
                            )
                            self.event_broker.publish(
                                "session.upserted",
                                {
                                    "vendor": vendor.value,
                                    "session_id": sess.id,
                                    "summary": summary.model_dump(),
                                },
                            )
                    else:
                        empty_ids.add(sid)
                        fp_updates.append((sid, fp, True))

            self.db.save_known_fingerprints(
                vendor,
                fp_updates,
                prune_live_ids=set(live_fps.keys()),
            )
            valid_live_ids = set(live_fps.keys()) - empty_ids
            recycled_list = self.db.reconcile_vendor_sessions_detailed(vendor, valid_live_ids)
            for rec_sum in recycled_list:
                mutations += 1
                log_event(
                    self._logger,
                    logging.INFO,
                    f"实时目录对账检测到源端删除，移入回收站: {vendor.value}:{rec_sum.id[:12]}",
                    event="realtime.session_recycled",
                    vendor=vendor.value,
                    context={"session_id": rec_sum.id},
                )
                self.event_broker.publish(
                    "session.recycled",
                    {
                        "vendor": vendor.value,
                        "session_id": rec_sum.id,
                        "summary": rec_sum.model_dump(),
                    },
                )
            return mutations

    def search_sessions(
        self,
        *,
        vendor: str | None = None,
        project: str | None = None,
        search: str | None = None,
        include_subagents: bool = False,
        scope: str = "active",
    ) -> list[IRSessionSummary]:
        return self.db.query_sessions(
            vendor=vendor,
            project=project,
            search=search,
            include_subagents=include_subagents,
            scope=scope,
        )

    def get_session(self, vendor: Vendor, session_id: str, *, refresh: bool = False) -> IRSession | None:
        if not refresh:
            cached = self.db.get_cached_session(vendor, session_id)
            if cached:
                return cached
        bundle = self.registry.get(vendor)
        fresh = bundle.reader.load_session(session_id)
        if fresh:
            probe_map = bundle.reader.probe_session_fingerprints() or {}
            self.db.upsert_session(fresh, source_fingerprint=probe_map.get(fresh.id, ""))
            return fresh
        # Fallback to local Recycle Bin snapshot if source file was deleted in vendor client!
        return self.db.get_cached_session(vendor, session_id)

    def purge_session(self, vendor: Vendor, session_id: str) -> dict[str, int]:
        stats = self.db.purge_session(vendor, session_id)
        log_event(
            self._logger,
            logging.INFO,
            f"彻底删除会话快照: {vendor.value}:{session_id[:12]} (回收无引用图片 {stats['reclaimed_media_assets']} 张)",
            event="session.purged",
            vendor=vendor.value,
            context={"session_id": session_id, **stats},
        )
        if stats.get("purged_sessions", 0) > 0:
            self.event_broker.publish(
                "session.purged",
                {"vendor": vendor.value, "session_id": session_id},
            )
        return stats

    def empty_recycle_bin(self, vendor: Vendor | None = None) -> dict[str, int]:
        stats = self.db.empty_recycle_bin(vendor=vendor)
        log_event(
            self._logger,
            logging.INFO,
            f"清空会话回收站: 彻底移除 {stats['purged_sessions']} 条已删快照，回收无引用图片 {stats['reclaimed_media_assets']} 张",
            event="session.recycle_bin_emptied",
            vendor=vendor.value if vendor else "",
            context=stats,
        )
        if stats.get("purged_sessions", 0) > 0:
            self.event_broker.publish(
                "recycle_bin.emptied",
                {"vendor": vendor.value if vendor else "all", "purged_sessions": stats["purged_sessions"]},
            )
        return stats

    # =====================================================================
    # Pillar 2: Strictly Cross-Vendor Context Migration
    # =====================================================================

    def migrate_session(
        self,
        request: MigrationRequest,
        *,
        target_home_override: Path | None = None,
    ) -> MigrationResult:
        t0 = time.perf_counter()
        if request.source_vendor == request.target_vendor:
            log_event(
                self._logger,
                logging.WARNING,
                f"拦截同厂商迁移请求: {request.source_vendor.value} -> {request.target_vendor.value}",
                event="migration.rejected_same_vendor",
                vendor=request.source_vendor.value,
                context={"session_id": request.source_session_id},
            )
            raise ValueError(
                f"禁止同厂商迁移（{request.source_vendor.value} -> {request.target_vendor.value}）：原生客户端已自带续聊与同步能力，AgentHub 仅做跨厂商对话上下文迁移。"
            )

        source_sess = self.get_session(request.source_vendor, request.source_session_id, refresh=True)
        if source_sess is None:
            log_event(
                self._logger,
                logging.WARNING,
                f"迁移源会话不存在: {request.source_vendor.value}:{request.source_session_id}",
                event="migration.source_not_found",
                vendor=request.source_vendor.value,
            )
            raise ValueError(f"未找到源会话: {request.source_vendor.value}:{request.source_session_id}")

        # Apply multi-device workspace path mapping if target_cwd wasn't manually overridden
        if not request.target_cwd and source_sess.project_path:
            mapper = WorkspacePathMapper(self.db.list_path_mappings())
            request.target_cwd = mapper.to_local(source_sess.project_path)

        log_event(
            self._logger,
            logging.INFO,
            f"开始跨厂商迁移: {request.source_vendor.value}:{source_sess.id[:8]} -> {request.target_vendor.value} (surface={request.target_surface.value})",
            event="migration.started",
            vendor=request.target_vendor.value,
            surface=request.target_surface.value,
            context={
                "source_vendor": request.source_vendor.value,
                "source_session_id": source_sess.id,
                "source_title": source_sess.title,
                "target_cwd": request.target_cwd,
                "preserve_thinking": request.preserve_thinking,
                "translate_tools": request.translate_tools,
            },
        )

        if target_home_override is None:
            self.self_write_guard.suppress_scope("session_catalog", request.target_vendor.value, "")
            self.self_write_guard.suppress_scope("session_single", request.target_vendor.value, "")

        target_bundle = self.registry.get(request.target_vendor)
        result = target_bundle.writer.write_migrated_session(
            source_sess,
            request,
            target_home_override=target_home_override,
        )
        self.db.record_migration(utc_now_iso(), result.model_dump())

        if target_home_override is None:
            self.self_write_guard.suppress_path(result.target_path)
            self.self_write_guard.suppress_scope("session_single", request.target_vendor.value, result.target_session_id)
            migrated_loaded = target_bundle.reader.load_session(result.target_session_id)
            if migrated_loaded:
                probe_map = target_bundle.reader.probe_session_fingerprints() or {}
                mig_summary, _ = self.db.upsert_session(
                    migrated_loaded,
                    source_fingerprint=probe_map.get(migrated_loaded.id, ""),
                )
                self.event_broker.publish(
                    "session.upserted",
                    {
                        "vendor": request.target_vendor.value,
                        "session_id": migrated_loaded.id,
                        "summary": mig_summary.model_dump(),
                    },
                )

        lvl = logging.WARNING if result.warnings else logging.INFO
        log_event(
            self._logger,
            lvl,
            f"跨厂商迁移完成: {request.source_vendor.value} -> {request.target_vendor.value}:{result.target_session_id[:12]} (端面={','.join(result.synced_surfaces)})",
            event="migration.completed",
            vendor=request.target_vendor.value,
            surface=request.target_surface.value,
            duration_ms=(time.perf_counter() - t0) * 1000.0,
            context={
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
            },
        )
        return result

    # =====================================================================
    # Pillar 3: Local Memories
    # =====================================================================

    def list_all_memories(self, vendor: Vendor | None = None) -> list[IRMemoryItem]:
        targets = [vendor] if vendor else self.registry.vendors()
        items: list[IRMemoryItem] = []
        for v in targets:
            items.extend(self.registry.get(v).memories.list_memories())
        items.sort(key=lambda m: m.updated_at or "", reverse=True)
        return items

    def save_memory(self, vendor: Vendor, file_path: str, content: str) -> IRMemoryItem:
        self.self_write_guard.suppress_path(file_path)
        self.self_write_guard.suppress_scope("config", vendor.value, "memories")
        item = self.registry.get(vendor).memories.save_memory(file_path, content)
        log_event(
            self._logger,
            logging.INFO,
            f"保存本地记忆文件: {file_path}",
            event="memory.saved",
            vendor=vendor.value,
            context={"file_path": file_path, "size_bytes": item.size_bytes},
        )
        self.invalidate_asset_counts_cache()
        self.event_broker.publish("config.changed", {"vendor": vendor.value, "categories": ["memories"]})
        return item

    def delete_memory(self, vendor: Vendor, file_path: str) -> bool:
        self.self_write_guard.suppress_path(file_path)
        self.self_write_guard.suppress_scope("config", vendor.value, "memories")
        ok = self.registry.get(vendor).memories.delete_memory(file_path)
        log_event(
            self._logger,
            logging.INFO if ok else logging.WARNING,
            f"删除本地记忆文件{'成功' if ok else '未生效'}: {file_path}",
            event="memory.deleted",
            vendor=vendor.value,
            context={"file_path": file_path, "ok": ok},
        )
        if ok:
            self.invalidate_asset_counts_cache()
            self.event_broker.publish("config.changed", {"vendor": vendor.value, "categories": ["memories"]})
        return ok

    # =====================================================================
    # Pillar 4: Skills, Plugins & MCP Servers
    # =====================================================================

    def list_all_skills(self, vendor: Vendor | None = None) -> list[IRSkill]:
        targets = [vendor] if vendor else self.registry.vendors()
        out: list[IRSkill] = []
        for v in targets:
            out.extend(self.registry.get(v).extensions.list_skills())
        return out

    def save_or_distribute_skill(
        self,
        name: str,
        content: str,
        target_vendors: list[Vendor],
        *,
        scope: str = "global",
        project_path: str = "",
    ) -> list[IRSkill]:
        for v in target_vendors:
            self.self_write_guard.suppress_scope("config", v.value, "extensions")
        saved = [
            self.registry.get(v).extensions.save_skill(name, content, scope=scope, project_path=project_path)
            for v in target_vendors
        ]
        log_event(
            self._logger,
            logging.INFO,
            f"分发/保存 Skill '{name}' 至 {[v.value for v in target_vendors]}",
            event="skill.distributed",
            context={"name": name, "targets": [v.value for v in target_vendors], "scope": scope},
        )
        self.invalidate_asset_counts_cache()
        for v in target_vendors:
            self.event_broker.publish("config.changed", {"vendor": v.value, "categories": ["extensions"]})
        return saved

    def delete_skill(self, vendor: Vendor, skill_md_path: str) -> bool:
        self.self_write_guard.suppress_path(skill_md_path)
        self.self_write_guard.suppress_scope("config", vendor.value, "extensions")
        ok = self.registry.get(vendor).extensions.delete_skill(skill_md_path)
        log_event(
            self._logger,
            logging.INFO if ok else logging.WARNING,
            f"删除 Skill {'成功' if ok else '被拒绝'}: {skill_md_path}",
            event="skill.deleted",
            vendor=vendor.value,
            context={"path": skill_md_path, "ok": ok},
        )
        if ok:
            self.invalidate_asset_counts_cache()
            self.event_broker.publish("config.changed", {"vendor": vendor.value, "categories": ["extensions"]})
        return ok

    def list_all_plugins(self, vendor: Vendor | None = None) -> list[IRPlugin]:
        targets = [vendor] if vendor else self.registry.vendors()
        out: list[IRPlugin] = []
        for v in targets:
            out.extend(self.registry.get(v).extensions.list_plugins())
        return out

    def toggle_plugin(self, vendor: Vendor, plugin_name: str, enabled: bool) -> bool:
        self.self_write_guard.suppress_scope("config", vendor.value, "extensions")
        ok = self.registry.get(vendor).extensions.toggle_plugin(plugin_name, enabled)
        log_event(
            self._logger,
            logging.INFO,
            f"切换插件状态 {vendor.value}:{plugin_name} -> {'启用' if enabled else '禁用'}",
            event="plugin.toggled",
            vendor=vendor.value,
            context={"plugin": plugin_name, "enabled": enabled, "ok": ok},
        )
        if ok:
            self.invalidate_asset_counts_cache()
            self.event_broker.publish("config.changed", {"vendor": vendor.value, "categories": ["extensions"]})
        return ok

    def list_all_mcp_servers(self, vendor: Vendor | None = None) -> list[IRMcpServer]:
        targets = [vendor] if vendor else self.registry.vendors()
        out: list[IRMcpServer] = []
        for v in targets:
            out.extend(self.registry.get(v).extensions.list_mcp_servers())
        return out

    def distribute_mcp_server(self, name: str, config: dict[str, Any], target_vendors: list[Vendor]) -> list[IRMcpServer]:
        for v in target_vendors:
            self.self_write_guard.suppress_scope("config", v.value, "extensions")
        saved = [self.registry.get(v).extensions.upsert_mcp_server(name, config) for v in target_vendors]
        log_event(
            self._logger,
            logging.INFO,
            f"分发 MCP Server '{name}' 至 {[v.value for v in target_vendors]}",
            event="mcp.distributed",
            context={"name": name, "targets": [v.value for v in target_vendors], "config": config},
        )
        self.invalidate_asset_counts_cache()
        for v in target_vendors:
            self.event_broker.publish("config.changed", {"vendor": v.value, "categories": ["extensions"]})
        return saved

    def delete_mcp_server(self, vendor: Vendor, name: str) -> bool:
        self.self_write_guard.suppress_scope("config", vendor.value, "extensions")
        ok = self.registry.get(vendor).extensions.delete_mcp_server(name)
        log_event(
            self._logger,
            logging.INFO if ok else logging.WARNING,
            f"移除 MCP Server {vendor.value}:{name} ({'成功' if ok else '未找到'})",
            event="mcp.deleted",
            vendor=vendor.value,
            context={"name": name, "ok": ok},
        )
        if ok:
            self.invalidate_asset_counts_cache()
            self.event_broker.publish("config.changed", {"vendor": vendor.value, "categories": ["extensions"]})
        return ok

    # =====================================================================
    # Pillar 5: Personal Preferences & Global Instructions Sync
    # =====================================================================

    def get_all_preferences(self) -> dict[str, IRVendorPreferences]:
        return {v.value: self.registry.get(v).preferences.get_preferences() for v in self.registry.vendors()}

    def update_vendor_preferences(self, vendor: Vendor, updates: dict[str, Any]) -> IRVendorPreferences:
        self.self_write_guard.suppress_scope("config", vendor.value, "preferences")
        self.self_write_guard.suppress_scope("config", vendor.value, "memories")
        res = self.registry.get(vendor).preferences.update_preferences(updates)
        log_event(
            self._logger,
            logging.INFO,
            f"更新 {vendor.value} 个人偏好配置",
            event="preferences.updated",
            vendor=vendor.value,
            context={"updated_fields": sorted(updates.keys())},
        )
        cats = ["preferences", "memories"] if "instructions_content" in updates else ["preferences"]
        self.event_broker.publish("config.changed", {"vendor": vendor.value, "categories": cats})
        return res

    def broadcast_global_instructions(self, content: str, target_vendors: list[Vendor]) -> dict[str, IRVendorPreferences]:
        for v in target_vendors:
            self.self_write_guard.suppress_scope("config", v.value, "preferences")
            self.self_write_guard.suppress_scope("config", v.value, "memories")
        res = {
            v.value: self.registry.get(v).preferences.update_preferences({"instructions_content": content})
            for v in target_vendors
        }
        log_event(
            self._logger,
            logging.INFO,
            f"一键广播全局指令至 {[v.value for v in target_vendors]} ({len(content)} 字符)",
            event="preferences.instructions_broadcast",
            context={"targets": [v.value for v in target_vendors], "char_len": len(content)},
        )
        self.invalidate_asset_counts_cache()
        for v in target_vendors:
            self.event_broker.publish(
                "config.changed",
                {"vendor": v.value, "categories": ["preferences", "memories"]},
            )
        return res
