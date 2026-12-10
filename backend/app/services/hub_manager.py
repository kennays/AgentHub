"""Modular HubManager wired with VendorRegistry, OSPlatformAdapter, SchemaDrift, and Cloud/CommandBus seams."""

from __future__ import annotations

import logging
import sys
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

    def reindex_all(self, vendors: list[Vendor] | None = None) -> dict[str, int]:
        t0 = time.perf_counter()
        counts: dict[str, int] = {}
        recycled_counts: dict[str, int] = {}
        targets = vendors or self.registry.vendors()
        for v in targets:
            vt0 = time.perf_counter()
            bundle = self.registry.get(v)
            full_sessions = bundle.reader.load_all_sessions()
            live_ids: set[str] = set()
            for full in full_sessions:
                live_ids.add(full.id)
                self.db.upsert_session(full)
            moved_to_recycle = self.db.reconcile_vendor_sessions(v, live_ids)
            counts[v.value] = len(full_sessions)
            recycled_counts[v.value] = moved_to_recycle
            log_event(
                self._logger,
                logging.INFO,
                f"完成 {v.value} 本地会话扫描，共索引 {len(full_sessions)} 条活跃会话（移入回收站 {moved_to_recycle} 条）",
                event="index.vendor_completed",
                vendor=v.value,
                duration_ms=(time.perf_counter() - vt0) * 1000.0,
                context={"indexed_count": len(full_sessions), "moved_to_recycle_bin": moved_to_recycle},
            )
        self.last_recycled_counts = recycled_counts
        log_event(
            self._logger,
            logging.INFO,
            f"全量会话扫描与源端对账完成: active={counts}, moved_to_recycle_bin={recycled_counts}",
            event="index.all_completed",
            duration_ms=(time.perf_counter() - t0) * 1000.0,
            context={"counts": counts, "moved_to_recycle_bin": recycled_counts},
        )
        return counts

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
        fresh = self.registry.get(vendor).reader.load_session(session_id)
        if fresh:
            self.db.upsert_session(fresh)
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

        target_bundle = self.registry.get(request.target_vendor)
        result = target_bundle.writer.write_migrated_session(
            source_sess,
            request,
            target_home_override=target_home_override,
        )
        self.db.record_migration(utc_now_iso(), result.model_dump())

        if target_home_override is None:
            migrated_loaded = target_bundle.reader.load_session(result.target_session_id)
            if migrated_loaded:
                self.db.upsert_session(migrated_loaded)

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
        item = self.registry.get(vendor).memories.save_memory(file_path, content)
        log_event(
            self._logger,
            logging.INFO,
            f"保存本地记忆文件: {file_path}",
            event="memory.saved",
            vendor=vendor.value,
            context={"file_path": file_path, "size_bytes": item.size_bytes},
        )
        return item

    def delete_memory(self, vendor: Vendor, file_path: str) -> bool:
        ok = self.registry.get(vendor).memories.delete_memory(file_path)
        log_event(
            self._logger,
            logging.INFO if ok else logging.WARNING,
            f"删除本地记忆文件{'成功' if ok else '未生效'}: {file_path}",
            event="memory.deleted",
            vendor=vendor.value,
            context={"file_path": file_path, "ok": ok},
        )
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
        return saved

    def delete_skill(self, vendor: Vendor, skill_md_path: str) -> bool:
        ok = self.registry.get(vendor).extensions.delete_skill(skill_md_path)
        log_event(
            self._logger,
            logging.INFO if ok else logging.WARNING,
            f"删除 Skill {'成功' if ok else '被拒绝'}: {skill_md_path}",
            event="skill.deleted",
            vendor=vendor.value,
            context={"path": skill_md_path, "ok": ok},
        )
        return ok

    def list_all_plugins(self, vendor: Vendor | None = None) -> list[IRPlugin]:
        targets = [vendor] if vendor else self.registry.vendors()
        out: list[IRPlugin] = []
        for v in targets:
            out.extend(self.registry.get(v).extensions.list_plugins())
        return out

    def toggle_plugin(self, vendor: Vendor, plugin_name: str, enabled: bool) -> bool:
        ok = self.registry.get(vendor).extensions.toggle_plugin(plugin_name, enabled)
        log_event(
            self._logger,
            logging.INFO,
            f"切换插件状态 {vendor.value}:{plugin_name} -> {'启用' if enabled else '禁用'}",
            event="plugin.toggled",
            vendor=vendor.value,
            context={"plugin": plugin_name, "enabled": enabled, "ok": ok},
        )
        return ok

    def list_all_mcp_servers(self, vendor: Vendor | None = None) -> list[IRMcpServer]:
        targets = [vendor] if vendor else self.registry.vendors()
        out: list[IRMcpServer] = []
        for v in targets:
            out.extend(self.registry.get(v).extensions.list_mcp_servers())
        return out

    def distribute_mcp_server(self, name: str, config: dict[str, Any], target_vendors: list[Vendor]) -> list[IRMcpServer]:
        saved = [self.registry.get(v).extensions.upsert_mcp_server(name, config) for v in target_vendors]
        log_event(
            self._logger,
            logging.INFO,
            f"分发 MCP Server '{name}' 至 {[v.value for v in target_vendors]}",
            event="mcp.distributed",
            context={"name": name, "targets": [v.value for v in target_vendors], "config": config},
        )
        return saved

    def delete_mcp_server(self, vendor: Vendor, name: str) -> bool:
        ok = self.registry.get(vendor).extensions.delete_mcp_server(name)
        log_event(
            self._logger,
            logging.INFO if ok else logging.WARNING,
            f"移除 MCP Server {vendor.value}:{name} ({'成功' if ok else '未找到'})",
            event="mcp.deleted",
            vendor=vendor.value,
            context={"name": name, "ok": ok},
        )
        return ok

    # =====================================================================
    # Pillar 5: Personal Preferences & Global Instructions Sync
    # =====================================================================

    def get_all_preferences(self) -> dict[str, IRVendorPreferences]:
        return {v.value: self.registry.get(v).preferences.get_preferences() for v in self.registry.vendors()}

    def update_vendor_preferences(self, vendor: Vendor, updates: dict[str, Any]) -> IRVendorPreferences:
        res = self.registry.get(vendor).preferences.update_preferences(updates)
        log_event(
            self._logger,
            logging.INFO,
            f"更新 {vendor.value} 个人偏好配置",
            event="preferences.updated",
            vendor=vendor.value,
            context={"updated_fields": sorted(updates.keys())},
        )
        return res

    def broadcast_global_instructions(self, content: str, target_vendors: list[Vendor]) -> dict[str, IRVendorPreferences]:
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
        return res
