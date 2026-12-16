"""HubManager — thin composition root assembling repositories, vendor plugins, and application services.

All business rules live in focused application services (`SessionIndexService`, `MigrationService`,
`ConfigAssetService`, `SystemService`, `RealtimeSyncHandler`, `CommandBus`, `JobRunner`).
Framework code here never imports a concrete vendor adapter.
"""

from __future__ import annotations

import logging
import uuid
from collections.abc import Iterable
from pathlib import Path
from typing import Any

from app.application.audit import AuditLog
from app.application.commands import CommandBus, CommandEnvelope
from app.application.config_assets import ConfigAssetService
from app.application.jobs import JobInfo, JobRunner
from app.application.migration import MigrationService
from app.application.mutation import MutationRecorder
from app.application.realtime import RealtimeSyncHandler
from app.application.session_index import ReindexReport, SessionIndexService
from app.application.system import SystemService
from app.cloud.seams import (
    CloudSyncTransport,
    EntitlementProvider,
    LocalFreeEntitlementProvider,
    NoopCloudSyncTransport,
)
from app.core.logging_system import get_logger, log_event
from app.infra.event_broker import RealtimeEventBroker
from app.infra.fs_watcher import VendorDirectoryWatcher
from app.infra.hub_db import HubDatabase
from app.infra.platform import OSPlatform, get_current_platform, get_or_create_device_id
from app.infra.self_write_guard import SelfWriteGuard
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
)
from app.vendors.builtin import builtin_plugins
from app.vendors.contract import VendorDescriptor, VendorPlugin
from app.vendors.registry import VendorRegistry


class HubManager:
    """Application composition root and ergonomic service facade."""

    def __init__(
        self,
        db_path: Path,
        *,
        platform_adapter: OSPlatform | None = None,
        registry: VendorRegistry | None = None,
        plugins: Iterable[VendorPlugin] | None = None,
        entitlements: EntitlementProvider | None = None,
        sync_transport: CloudSyncTransport | None = None,
    ) -> None:
        self.platform = platform_adapter or get_current_platform()
        self.device_id = get_or_create_device_id(db_path.parent)
        self.db = HubDatabase(db_path, device_id=self.device_id)

        self.entitlements = entitlements or LocalFreeEntitlementProvider(
            device_id=self.device_id,
            os_name=self.platform.os_name,
        )
        self.sync_transport = sync_transport or NoopCloudSyncTransport()

        self.registry = registry or VendorRegistry()
        if plugins is not None:
            for p in plugins:
                self.registry.register(p)
        elif not self.registry.vendors():
            for p in builtin_plugins(self.platform):
                self.registry.register(p)

        self._logger = get_logger("hub")
        self.audit = AuditLog()
        self.event_broker = RealtimeEventBroker()
        self.self_write_guard = SelfWriteGuard()
        self.mutations = MutationRecorder(self.self_write_guard, self.event_broker, self.audit)

        self.sessions = SessionIndexService(
            self.registry,
            self.db,
            self.event_broker,
            self.mutations,
            self.audit,
        )
        self.migrations = MigrationService(
            self.registry,
            self.db,
            self.sessions,
            self.mutations,
            self.self_write_guard,
        )
        self.config = ConfigAssetService(self.registry, self.mutations)
        self.system = SystemService(
            device_id=self.device_id,
            platform=self.platform,
            registry=self.registry,
            db=self.db,
            sessions=self.sessions,
            config=self.config,
            entitlements=self.entitlements,
            sync_transport=self.sync_transport,
            broker=self.event_broker,
            audit=self.audit,
        )
        self.realtime_handler = RealtimeSyncHandler(self.sessions, self.mutations, self.event_broker)
        self.jobs = JobRunner(self.event_broker)
        self.command_bus = CommandBus(self.entitlements, self.audit)
        self.watcher: VendorDirectoryWatcher | None = None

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
                "vendors": self.registry.vendors(),
            },
        )

    def _register_commands(self) -> None:
        self.command_bus.register(
            "session.reindex",
            lambda p: self.reindex_all([str(p["vendor"])] if p.get("vendor") else None, force=bool(p.get("force"))),
        )
        self.command_bus.register(
            "session.purge",
            lambda p: self.sessions.purge_session(str(p["vendor"]), str(p["session_id"])),
        )
        self.command_bus.register(
            "session.empty_recycle_bin",
            lambda p: self.sessions.empty_recycle_bin(str(p["vendor"]) if p.get("vendor") else None),
        )
        self.command_bus.register(
            "session.migrate",
            lambda p: self.migrations.migrate(MigrationRequest.model_validate(p)).model_dump(),
        )
        self.command_bus.register(
            "skill.distribute",
            lambda p: [
                s.model_dump()
                for s in self.config.distribute_skill(
                    p["name"],
                    p["content"],
                    [str(v) for v in p["target_vendors"]],
                    scope=p.get("scope", "global"),
                    project_path=p.get("project_path", ""),
                )
            ],
        )
        self.command_bus.register(
            "mcp.distribute",
            lambda p: [
                m.model_dump()
                for m in self.config.distribute_mcp_server(
                    p["name"], p["config"], [str(v) for v in p["target_vendors"]]
                )
            ],
        )
        self.command_bus.register(
            "preferences.broadcast_instructions",
            lambda p: {
                k: v.model_dump()
                for k, v in self.config.broadcast_instructions(
                    p["content"], [str(v) for v in p["target_vendors"]]
                ).items()
            },
        )

    # ------------------------------------------------------------------ lifecycle & commands

    def dispatch_command(self, action: str, payload: dict[str, Any], *, origin: str = "local_ui") -> Any:
        return self.command_bus.dispatch(
            CommandEnvelope(command_id=str(uuid.uuid4()), action=action, payload=payload, origin=origin)
        )

    def start_realtime_watcher(self, *, debounce_ms: int = 1200, max_wait_ms: int = 5000) -> None:
        if self.watcher is not None and self.watcher.is_running:
            return
        self.watcher = VendorDirectoryWatcher(
            self.registry.plugins,
            self.realtime_handler,
            self.self_write_guard,
            debounce_ms=debounce_ms,
            max_wait_ms=max_wait_ms,
            on_stop=self.event_broker.close_all_streams,
        )
        self.watcher.start()

    def stop_realtime_watcher(self) -> None:
        if self.watcher is not None:
            self.watcher.stop()
            self.watcher = None
        else:
            self.event_broker.close_all_streams()

    def submit_reindex_job(self, vendors: list[str] | None = None, *, force: bool = False) -> JobInfo:
        kind = f"reindex:{','.join(vendors) if vendors else 'all'}"
        return self.jobs.submit(
            kind,
            lambda: {
                **(rep := self.sessions.reindex(vendors, force=force)).__dict__,
                "recycle_bin_count": self.sessions.recycle_bin_count(),
            },
        )

    # ------------------------------------------------------------------ delegating facade

    def list_vendors(self) -> list[VendorDescriptor]:
        return self.registry.descriptors()

    def get_overview_stats(self) -> dict[str, Any]:
        return self.system.get_overview()

    def get_system_status(self) -> dict[str, Any]:
        return self.system.get_status(
            watching=bool(self.watcher and self.watcher.is_running),
            watched_roots=self.watcher.watched_roots if self.watcher else [],
        )

    def get_schema_health(self) -> dict[str, Any]:
        return self.system.get_schema_health()

    def reload_tool_specs(self) -> dict[str, Any]:
        return self.system.reload_tool_specs()

    def reindex_report(self, vendors: list[str] | None = None, *, force: bool = False) -> ReindexReport:
        return self.sessions.reindex([str(v) for v in vendors] if vendors else None, force=force)

    def reindex_all(self, vendors: list[str] | None = None, *, force: bool = False) -> dict[str, int]:
        return self.reindex_report(vendors, force=force).indexed

    def sync_single_session(self, vendor: str, session_id: str) -> bool:
        return self.sessions.sync_session(str(vendor), session_id)

    def sync_vendor_incremental(self, vendor: str) -> int:
        return self.sessions.sync_vendor(str(vendor))

    def search_sessions(
        self,
        *,
        vendor: str | None = None,
        project: str | None = None,
        search: str | None = None,
        include_subagents: bool = False,
        scope: str = "active",
    ) -> list[IRSessionSummary]:
        return self.sessions.search(
            vendor=str(vendor) if vendor else None,
            project=project,
            search=search,
            include_subagents=include_subagents,
            scope=scope,
        )

    def get_session(self, vendor: str, session_id: str, *, refresh: bool = False) -> IRSession | None:
        return self.sessions.get_session(str(vendor), session_id, refresh=refresh)

    def purge_session(self, vendor: str, session_id: str) -> dict[str, int]:
        return self.sessions.purge_session(str(vendor), session_id)

    def empty_recycle_bin(self, vendor: str | None = None) -> dict[str, int]:
        return self.sessions.empty_recycle_bin(str(vendor) if vendor else None)

    def migrate_session(
        self,
        request: MigrationRequest,
        *,
        target_home_override: Path | None = None,
    ) -> MigrationResult:
        return self.migrations.migrate(request, target_home_override=target_home_override)

    def list_all_memories(self, vendor: str | None = None) -> list[IRMemoryItem]:
        return self.config.list_memories(str(vendor) if vendor else None)

    def save_memory(self, vendor: str, file_path: str, content: str) -> IRMemoryItem:
        return self.config.save_memory(str(vendor), file_path, content)

    def delete_memory(self, vendor: str, file_path: str) -> bool:
        return self.config.delete_memory(str(vendor), file_path)

    def list_all_skills(self, vendor: str | None = None) -> list[IRSkill]:
        return self.config.list_skills(str(vendor) if vendor else None)

    def save_or_distribute_skill(
        self,
        name: str,
        content: str,
        target_vendors: list[str],
        *,
        scope: str = "global",
        project_path: str = "",
    ) -> list[IRSkill]:
        return self.config.distribute_skill(
            name, content, [str(v) for v in target_vendors], scope=scope, project_path=project_path
        )

    def delete_skill(self, vendor: str, skill_md_path: str) -> bool:
        return self.config.delete_skill(str(vendor), skill_md_path)

    def list_all_plugins(self, vendor: str | None = None) -> list[IRPlugin]:
        return self.config.list_plugins(str(vendor) if vendor else None)

    def toggle_plugin(self, vendor: str, plugin_name: str, enabled: bool) -> bool:
        return self.config.toggle_plugin(str(vendor), plugin_name, enabled)

    def list_all_mcp_servers(self, vendor: str | None = None) -> list[IRMcpServer]:
        return self.config.list_mcp_servers(str(vendor) if vendor else None)

    def distribute_mcp_server(self, name: str, config: dict[str, Any], target_vendors: list[str]) -> list[IRMcpServer]:
        return self.config.distribute_mcp_server(name, config, [str(v) for v in target_vendors])

    def delete_mcp_server(self, vendor: str, name: str) -> bool:
        return self.config.delete_mcp_server(str(vendor), name)

    def get_all_preferences(self) -> dict[str, IRVendorPreferences]:
        return self.config.get_all_preferences()

    def update_vendor_preferences(self, vendor: str, updates: dict[str, Any]) -> IRVendorPreferences:
        return self.config.update_preferences(str(vendor), updates)

    def broadcast_global_instructions(self, content: str, target_vendors: list[str]) -> dict[str, IRVendorPreferences]:
        return self.config.broadcast_instructions(content, [str(v) for v in target_vendors])
