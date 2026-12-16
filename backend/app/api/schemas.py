"""Typed Pydantic API contracts (`response_model` & request bodies).

Every HTTP endpoint declares an explicit schema here so FastAPI's OpenAPI specification is complete
and the TypeScript client types can be verified/generated directly from it without drift.
"""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, Field

from app.cloud.seams import AccountStatus
from app.models.ir import VendorId

# ---------------------------------------------------------------------------
# Request Bodies
# ---------------------------------------------------------------------------


class SaveMemoryBody(BaseModel):
    vendor: VendorId
    file_path: str
    content: str


class DistributeSkillBody(BaseModel):
    name: str
    content: str
    target_vendors: list[VendorId] = Field(min_length=1)
    scope: str = "global"
    project_path: str = ""


class TogglePluginBody(BaseModel):
    vendor: VendorId
    plugin_name: str
    enabled: bool


class DistributeMcpBody(BaseModel):
    name: str
    config: dict[str, Any]
    target_vendors: list[VendorId] = Field(min_length=1)


class UpdatePreferencesBody(BaseModel):
    updates: dict[str, Any]


class BroadcastInstructionsBody(BaseModel):
    content: str
    target_vendors: list[VendorId] = Field(min_length=1)


class PathMappingInput(BaseModel):
    label: str = ""
    remote_prefix: str
    local_prefix: str


class CommandDispatchBody(BaseModel):
    action: str
    payload: dict[str, Any] = Field(default_factory=dict)
    origin: str = "rest_api"


class SetLogLevelBody(BaseModel):
    level: str


class ClientLogBody(BaseModel):
    level: str = "ERROR"
    event: str = "frontend.error"
    message: str
    stack: str = ""
    context: dict[str, Any] = Field(default_factory=dict)


# ---------------------------------------------------------------------------
# Response Models
# ---------------------------------------------------------------------------


class HealthResponse(BaseModel):
    ok: bool = True
    status: str = "ready"


class OkResponse(BaseModel):
    ok: bool = True


class OverviewStatsResponse(BaseModel):
    total_sessions: int
    sessions_by_vendor: dict[str, int]
    recycle_bin_count: int = 0
    projects: list[str]
    memories_count: int
    skills_count: int
    plugins_count: int
    mcp_count: int


class ReindexResponse(BaseModel):
    ok: bool = True
    indexed: dict[str, int]
    moved_to_recycle_bin: dict[str, int] = Field(default_factory=dict)
    recycle_bin_count: int = 0


class PurgeStatsResponse(BaseModel):
    ok: bool = True
    purged_sessions: int
    reclaimed_media_assets: int
    reclaimed_media_bytes: int
    recycle_bin_count: int


class MigrationHistoryEntry(BaseModel):
    id: int | None = None
    created_at: str
    device_id: str = ""
    source_vendor: str
    source_session_id: str
    target_vendor: str
    target_surface: str | None = None
    synced_surfaces: list[str] = Field(default_factory=list)
    target_session_id: str
    target_path: str
    resume_command: str
    events_migrated: int = 0
    thinking_blocks_migrated: int = 0
    tool_calls_translated: int = 0
    media_migrated: int = 0
    external_outputs_relocated: int = 0
    compaction_applied: bool = False
    warnings: list[str] = Field(default_factory=list)


class RealtimeStatusInfo(BaseModel):
    watching: bool
    watched_roots: list[str]
    event_seq: int


class PathMappingItem(BaseModel):
    id: int | None = None
    label: str = ""
    remote_prefix: str
    local_prefix: str


class MediaStoreStats(BaseModel):
    media_dir: str
    asset_count: int
    total_bytes: int


class AuditEntryInfo(BaseModel):
    command_id: str
    action: str
    origin: str
    requested_at: str
    duration_ms: float = 0.0
    status: str
    error: str | None = None


class LogFileMetaResponse(BaseModel):
    name: str
    path: str
    size_bytes: int
    updated_at: str


class LogStatsResponse(BaseModel):
    level: Literal["DEBUG", "INFO", "WARNING", "ERROR"] | str
    log_dir: str
    counts: dict[str, int]
    files: list[LogFileMetaResponse]


class SystemStatusResponse(BaseModel):
    os: str
    python_executable: str
    python_version: str
    device_id: str
    account: AccountStatus
    cloud_sync_connected: bool
    registered_vendors: list[str]
    detected_paths: dict[str, str]
    realtime: RealtimeStatusInfo
    path_mappings: list[PathMappingItem]
    media_store: MediaStoreStats
    recycle_bin_count: int
    recent_commands: list[AuditEntryInfo]
    logging: LogStatsResponse


class SchemaDriftNoticeResponse(BaseModel):
    vendor: str
    component: str
    kind: str
    identifier: str
    sample_keys: list[str] = Field(default_factory=list)
    source_hint: str = ""
    count: int
    first_seen_at: str


class SchemaHealthResponse(BaseModel):
    drift_count: int
    forward_compat_mode: str
    notices: list[SchemaDriftNoticeResponse]


class LogEntryResponse(BaseModel):
    seq: int | None = None
    timestamp: str
    level: str
    logger: str
    event: str
    message: str
    trace_id: str
    vendor: str = ""
    surface: str = ""
    duration_ms: float | None = None
    module: str = ""
    context: dict[str, Any] = Field(default_factory=dict)
    exception: str | None = None


class LogQueryResponse(BaseModel):
    stats: LogStatsResponse
    entries: list[LogEntryResponse]


class LogLevelUpdateResponse(BaseModel):
    ok: bool = True
    level: str
    stats: LogStatsResponse


class LogClearResponse(BaseModel):
    ok: bool = True
    stats: LogStatsResponse
