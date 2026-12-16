"""System status, overview aggregation, schema drift health, path mappings, and safe media resolution."""

from __future__ import annotations

import sys
from pathlib import Path
from typing import Any

from app.application.audit import AuditLog
from app.application.config_assets import ConfigAssetService
from app.application.session_index import SessionIndexService
from app.cloud.seams import CloudSyncTransport, EntitlementProvider
from app.core.errors import AccessDeniedError, NotFoundError
from app.core.logging_system import LOG_MANAGER
from app.core.paths import is_within_any
from app.core.schema_tolerant import DRIFT_REGISTRY
from app.infra.event_broker import RealtimeEventBroker
from app.infra.hub_db import HubDatabase
from app.infra.platform import OSPlatform
from app.vendors.registry import VendorRegistry
from app.vendors.tool_translator import reload_tool_mapping_spec

_SAFE_MEDIA_SUFFIXES = frozenset({".png", ".jpg", ".jpeg", ".gif", ".webp", ".bmp", ".svg"})


class SystemService:
    def __init__(
        self,
        *,
        device_id: str,
        platform: OSPlatform,
        registry: VendorRegistry,
        db: HubDatabase,
        sessions: SessionIndexService,
        config: ConfigAssetService,
        entitlements: EntitlementProvider,
        sync_transport: CloudSyncTransport,
        broker: RealtimeEventBroker,
        audit: AuditLog,
    ) -> None:
        self._device_id = device_id
        self._platform = platform
        self._registry = registry
        self._db = db
        self._sessions = sessions
        self._config = config
        self._entitlements = entitlements
        self._sync_transport = sync_transport
        self._broker = broker
        self._audit = audit

    def get_overview(self) -> dict[str, Any]:
        agg = self._sessions.overview_aggregates()
        by_vendor: dict[str, int] = {v: 0 for v in self._registry.vendors()}
        for v, count in (agg.get("sessions_by_vendor") or {}).items():
            by_vendor[v] = int(count)
        return {
            **agg,
            "sessions_by_vendor": by_vendor,
            **self._config.asset_counts(),
        }

    def get_status(self, *, watching: bool, watched_roots: list[str]) -> dict[str, Any]:
        detected_paths: dict[str, str] = {}
        for plugin in self._registry.plugins():
            detected_paths.update(plugin.detected_paths())

        return {
            "os": self._platform.os_name,
            "python_executable": sys.executable,
            "python_version": sys.version.split()[0],
            "device_id": self._device_id,
            "account": self._entitlements.get_status().model_dump(),
            "cloud_sync_connected": self._sync_transport.is_connected(),
            "registered_vendors": self._registry.vendors(),
            "detected_paths": detected_paths,
            "realtime": {
                "watching": watching,
                "watched_roots": watched_roots,
                "event_seq": self._broker.current_seq,
            },
            "path_mappings": self._db.list_path_mappings(),
            "media_store": self._db.media_store.get_stats(),
            "recycle_bin_count": self._sessions.recycle_bin_count(),
            "recent_commands": self._audit.recent(20),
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
        with self._audit.track("system.reload_tool_specs"):
            reload_tool_mapping_spec()
        return {"ok": True}

    def list_path_mappings(self) -> list[dict[str, Any]]:
        return self._db.list_path_mappings()

    def save_path_mappings(self, mappings: list[dict[str, str]]) -> list[dict[str, Any]]:
        with self._audit.track("system.save_path_mappings"):
            return self._db.save_path_mappings(mappings)

    @property
    def media_root(self) -> Path:
        return self._db.media_store.media_root

    def get_media_asset(self, asset_id: str) -> tuple[Path, str]:
        resolved = self._db.get_media_asset(asset_id)
        if resolved is None:
            raise NotFoundError("Media asset not found")
        return resolved

    def allowed_media_roots(self) -> list[Path]:
        roots = [self._db.media_store.media_root]
        for plugin in self._registry.plugins():
            roots.extend(plugin.readable_roots())
        return roots

    def resolve_local_media(self, raw_path: str) -> Path:
        """Validate that `raw_path` is an existing image strictly inside allowed vendor/CAS roots."""
        target = Path(raw_path).expanduser()
        if not is_within_any(target, self.allowed_media_roots()):
            raise AccessDeniedError("Access denied outside agent directories")
        resolved = target.resolve()
        if resolved.suffix.lower() not in _SAFE_MEDIA_SUFFIXES:
            raise AccessDeniedError("Only image attachments may be served via /api/local-media")
        if not resolved.is_file():
            raise NotFoundError("Source image file no longer exists on disk")
        return resolved
