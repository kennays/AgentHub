"""Cloud Sync, Paid Entitlements, and Remote Mobile Command Bus Seams.

Provides clean extension contracts for future evolution:
1. Paid Tier / Entitlements (`EntitlementProvider` - Free vs Pro/Team cloud capabilities)
2. Multi-Device Cloud Sync (`CloudSyncTransport` - push/pull encrypted IR deltas across Win/Mac)
(The serializable command bus lives in `app.application.commands`.)
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from enum import StrEnum
from typing import Any

from pydantic import BaseModel, Field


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
