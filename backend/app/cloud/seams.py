"""Cloud Sync, Paid Entitlements, and Remote Mobile Command Bus Seams.

Provides clean extension contracts for future evolution:
1. Paid Tier / Entitlements (`EntitlementProvider` - Free vs Pro/Team cloud capabilities)
2. Multi-Device Cloud Sync (`CloudSyncTransport` - push/pull encrypted IR deltas across Win/Mac)
3. Unified Serializable Command Bus (`ActionCommandBus` - allows local desktop UI today AND
   future cloud-relayed mobile app commands tomorrow to execute through one audited pipeline).
"""

from __future__ import annotations

import logging
import threading
import time
from abc import ABC, abstractmethod
from datetime import UTC, datetime
from enum import StrEnum
from typing import Any, Callable
from pydantic import BaseModel, Field

from app.core.logging_system import get_logger, log_event

_cmd_logger = get_logger("command_bus")


class PlanTier(StrEnum):
    LOCAL_FREE = "local_free"
    CLOUD_PRO = "cloud_pro"
    CLOUD_TEAM = "cloud_team"


class CloudFeature(StrEnum):
    CLOUD_SESSION_SYNC = "cloud_session_sync"
    CLOUD_ASSET_SYNC = "cloud_asset_sync"
    CROSS_DEVICE_PATH_MAP = "cross_device_path_map"
    REMOTE_MOBILE_DISPATCH = "remote_mobile_dispatch"


class AccountStatus(BaseModel):
    authenticated: bool = False
    user_id: str | None = None
    email: str | None = None
    tier: PlanTier = PlanTier.LOCAL_FREE
    device_id: str = ""
    device_name: str = ""
    os_name: str = "windows"
    enabled_cloud_features: list[CloudFeature] = Field(default_factory=list)
    cloud_endpoint: str | None = None


class EntitlementProvider(ABC):
    """Extension seam for future account login & paid subscription entitlements."""

    @abstractmethod
    def get_status(self) -> AccountStatus: ...

    @abstractmethod
    def has_feature(self, feature: CloudFeature) -> bool: ...


class SyncDeltaBatch(BaseModel):
    device_id: str
    cursor: str = ""
    entity_type: str  # "session_ir" | "memory" | "skill" | "mcp" | "preferences" | "media_manifest"
    items: list[dict[str, Any]] = Field(default_factory=list)


class MediaAssetManifest(BaseModel):
    """Metadata descriptor for content-addressed binary media synced via object storage (OSS/S3/R2)."""

    asset_id: str  # SHA-256 hex digest
    media_type: str
    ext: str
    size_bytes: int
    cloud_object_key: str = ""


class CloudSyncTransport(ABC):
    """Extension seam for future multi-machine encrypted cloud sync (Win <-> Win / Win <-> Mac)."""

    @abstractmethod
    def is_connected(self) -> bool: ...

    @abstractmethod
    def push_deltas(self, batch: SyncDeltaBatch) -> dict[str, Any]: ...

    @abstractmethod
    def pull_deltas(self, entity_type: str, since_cursor: str = "") -> SyncDeltaBatch: ...

    def check_missing_media_assets(self, asset_ids: list[str]) -> list[str]:
        """Deduplication pre-check against cloud object storage before uploading binary files."""
        raise PermissionError("云端媒体对象存储同步尚未启用（需登录并开启 Cloud Pro 协同服务）。")

    def upload_media_asset(self, manifest: MediaAssetManifest, raw_bytes: bytes) -> str:
        """Upload binary image once to cloud object storage (OSS/S3/R2) keyed by SHA-256."""
        raise PermissionError("云端媒体对象存储同步尚未启用（需登录并开启 Cloud Pro 协同服务）。")

    def download_media_asset(self, asset_id: str) -> bytes:
        """On-demand lazy pull of a SHA-256 media asset into local `data/media/` cache."""
        raise PermissionError("云端媒体对象存储同步尚未启用（需登录并开启 Cloud Pro 协同服务）。")


class RemoteCommandEnvelope(BaseModel):
    """Serializable action envelope usable by Local UI, REST API, or future Mobile Remote Relay."""

    command_id: str
    action: str               # e.g. "session.migrate", "skill.distribute", "session.reindex"
    payload: dict[str, Any] = Field(default_factory=dict)
    origin: str = "local_ui"  # "local_ui" | "rest_api" | "remote_mobile" | "cloud_job"
    requested_at: str = Field(
        default_factory=lambda: datetime.now(UTC).isoformat().replace("+00:00", "Z")
    )


class LocalFreeEntitlementProvider(EntitlementProvider):
    """Default offline provider: all local features active; cloud features reserved for future login."""

    def __init__(self, device_id: str, os_name: str, device_name: str = "") -> None:
        self._status = AccountStatus(
            authenticated=False,
            tier=PlanTier.LOCAL_FREE,
            device_id=device_id,
            device_name=device_name or device_id,
            os_name=os_name,
            enabled_cloud_features=[],
        )

    def get_status(self) -> AccountStatus:
        return self._status

    def has_feature(self, feature: CloudFeature) -> bool:
        return feature in self._status.enabled_cloud_features


class NoopCloudSyncTransport(CloudSyncTransport):
    """Default local offline sync transport placeholder until cloud backend is plugged in."""

    def is_connected(self) -> bool:
        return False

    def push_deltas(self, batch: SyncDeltaBatch) -> dict[str, Any]:
        raise PermissionError("云端多机同步尚未启用（需登录并开启 Cloud Pro 协同服务）。")

    def pull_deltas(self, entity_type: str, since_cursor: str = "") -> SyncDeltaBatch:
        raise PermissionError("云端多机同步尚未启用（需登录并开启 Cloud Pro 协同服务）。")


class ActionCommandBus:
    """Decoupled command dispatcher so local desktop UI and future mobile remote triggers share 1 pipeline."""

    def __init__(self, entitlements: EntitlementProvider) -> None:
        self.entitlements = entitlements
        self._handlers: dict[str, Callable[[dict[str, Any]], Any]] = {}
        self._audit_log: list[dict[str, Any]] = []
        self._lock = threading.Lock()

    def register(self, action: str, handler: Callable[[dict[str, Any]], Any]) -> None:
        self._handlers[action] = handler

    def dispatch(self, envelope: RemoteCommandEnvelope) -> Any:
        t0 = time.perf_counter()
        if envelope.origin == "remote_mobile" and not self.entitlements.has_feature(
            CloudFeature.REMOTE_MOBILE_DISPATCH
        ):
            log_event(
                _cmd_logger,
                logging.WARNING,
                f"拦截未授权的移动端远程指令: {envelope.action}",
                event="command_bus.blocked_entitlement",
                context={"command_id": envelope.command_id, "action": envelope.action, "origin": envelope.origin},
            )
            raise PermissionError("远程移动端操控需要启用云协同订阅权限 (REMOTE_MOBILE_DISPATCH)。")

        handler = self._handlers.get(envelope.action)
        if handler is None:
            log_event(
                _cmd_logger,
                logging.WARNING,
                f"收到未知指令动作: {envelope.action}",
                event="command_bus.unknown_action",
                context={"command_id": envelope.command_id, "origin": envelope.origin},
            )
            raise ValueError(f"未知的指令动作: {envelope.action}")

        result = handler(envelope.payload)
        elapsed_ms = (time.perf_counter() - t0) * 1000.0
        log_event(
            _cmd_logger,
            logging.INFO,
            f"指令执行成功: {envelope.action} (origin={envelope.origin})",
            event="command_bus.executed",
            duration_ms=elapsed_ms,
            context={"command_id": envelope.command_id, "action": envelope.action, "origin": envelope.origin},
        )
        with self._lock:
            self._audit_log.append(
                {
                    "command_id": envelope.command_id,
                    "action": envelope.action,
                    "origin": envelope.origin,
                    "requested_at": envelope.requested_at,
                    "duration_ms": round(elapsed_ms, 2),
                    "status": "ok",
                }
            )
            if len(self._audit_log) > 200:
                self._audit_log = self._audit_log[-200:]
        return result

    def recent_audit_log(self) -> list[dict[str, Any]]:
        with self._lock:
            return list(reversed(self._audit_log))
