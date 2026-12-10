"""Modular HubManager wired with VendorRegistry, OSPlatformAdapter, SchemaDrift, and Cloud/CommandBus seams."""

from __future__ import annotations

import sys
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

        self._register_commands()

    def _register_commands(self) -> None:
        """Register all mutations on the unified Command Bus (local UI today + remote/mobile cloud relay later)."""
        self.command_bus.register(
            "session.reindex",
            lambda p: self.reindex_all([Vendor(p["vendor"])] if p.get("vendor") else None),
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
            "recent_commands": self.command_bus.recent_audit_log()[:20],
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
        counts: dict[str, int] = {}
        targets = vendors or self.registry.vendors()
        for v in targets:
            bundle = self.registry.get(v)
            full_sessions = bundle.reader.load_all_sessions()
            for full in full_sessions:
                self.db.upsert_session(full)
            counts[v.value] = len(full_sessions)
        return counts

    def search_sessions(
        self,
        *,
        vendor: str | None = None,
        project: str | None = None,
        search: str | None = None,
        include_subagents: bool = False,
    ) -> list[IRSessionSummary]:
        return self.db.query_sessions(
            vendor=vendor,
            project=project,
            search=search,
            include_subagents=include_subagents,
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

    # =====================================================================
    # Pillar 2: Strictly Cross-Vendor Context Migration
    # =====================================================================

    def migrate_session(
        self,
        request: MigrationRequest,
        *,
        target_home_override: Path | None = None,
    ) -> MigrationResult:
        if request.source_vendor == request.target_vendor:
            raise ValueError(
                f"禁止同厂商迁移（{request.source_vendor.value} -> {request.target_vendor.value}）：原生客户端已自带续聊与同步能力，AgentHub 仅做跨厂商对话上下文迁移。"
            )

        source_sess = self.get_session(request.source_vendor, request.source_session_id, refresh=True)
        if source_sess is None:
            raise ValueError(f"未找到源会话: {request.source_vendor.value}:{request.source_session_id}")

        # Apply multi-device workspace path mapping if target_cwd wasn't manually overridden
        if not request.target_cwd and source_sess.project_path:
            mapper = WorkspacePathMapper(self.db.list_path_mappings())
            request.target_cwd = mapper.to_local(source_sess.project_path)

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
        return self.registry.get(vendor).memories.save_memory(file_path, content)

    def delete_memory(self, vendor: Vendor, file_path: str) -> bool:
        return self.registry.get(vendor).memories.delete_memory(file_path)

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
        return [
            self.registry.get(v).extensions.save_skill(name, content, scope=scope, project_path=project_path)
            for v in target_vendors
        ]

    def delete_skill(self, vendor: Vendor, skill_md_path: str) -> bool:
        return self.registry.get(vendor).extensions.delete_skill(skill_md_path)

    def list_all_plugins(self, vendor: Vendor | None = None) -> list[IRPlugin]:
        targets = [vendor] if vendor else self.registry.vendors()
        out: list[IRPlugin] = []
        for v in targets:
            out.extend(self.registry.get(v).extensions.list_plugins())
        return out

    def toggle_plugin(self, vendor: Vendor, plugin_name: str, enabled: bool) -> bool:
        return self.registry.get(vendor).extensions.toggle_plugin(plugin_name, enabled)

    def list_all_mcp_servers(self, vendor: Vendor | None = None) -> list[IRMcpServer]:
        targets = [vendor] if vendor else self.registry.vendors()
        out: list[IRMcpServer] = []
        for v in targets:
            out.extend(self.registry.get(v).extensions.list_mcp_servers())
        return out

    def distribute_mcp_server(self, name: str, config: dict[str, Any], target_vendors: list[Vendor]) -> list[IRMcpServer]:
        return [self.registry.get(v).extensions.upsert_mcp_server(name, config) for v in target_vendors]

    def delete_mcp_server(self, vendor: Vendor, name: str) -> bool:
        return self.registry.get(vendor).extensions.delete_mcp_server(name)

    # =====================================================================
    # Pillar 5: Personal Preferences & Global Instructions Sync
    # =====================================================================

    def get_all_preferences(self) -> dict[str, IRVendorPreferences]:
        return {v.value: self.registry.get(v).preferences.get_preferences() for v in self.registry.vendors()}

    def update_vendor_preferences(self, vendor: Vendor, updates: dict[str, Any]) -> IRVendorPreferences:
        return self.registry.get(vendor).preferences.update_preferences(updates)

    def broadcast_global_instructions(self, content: str, target_vendors: list[Vendor]) -> dict[str, IRVendorPreferences]:
        return {
            v.value: self.registry.get(v).preferences.update_preferences({"instructions_content": content})
            for v in target_vendors
        }
