"""Forward-compatible Unified Intermediate Representation (IR) across vendors.

Every model enables `extra="allow"` and provides `extra_fields` so newly added fields
from future Codex, Claude Code, or Antigravity updates are preserved without breaking parsing.
Includes reserved Cloud Sync metadata (`device_id`, `sync_revision`, `content_hash`).
"""

from __future__ import annotations

from enum import StrEnum
from typing import Annotated, Any

from pydantic import BaseModel, ConfigDict, Field, StringConstraints

from app.core.errors import InvalidRequestError
from app.models.tool_ir import CanonicalToolInput

#: Open vendor identifier (e.g. "codex", "claude", "cursor").
#: The domain deliberately does NOT enumerate vendors: validity is decided by the runtime
#: `VendorRegistry`, so adding a vendor never requires touching the domain model.
VendorId = Annotated[str, StringConstraints(pattern=r"^[a-z][a-z0-9_-]{0,31}$")]


class TargetSurface(StrEnum):
    BOTH = "both"
    DESKTOP = "desktop"
    CLI = "cli"


class Role(StrEnum):
    USER = "user"
    ASSISTANT = "assistant"
    SYSTEM = "system"
    TOOL = "tool"


class EventKind(StrEnum):
    MESSAGE = "message"
    THINKING = "thinking"
    TOOL_CALL = "tool_call"
    TOOL_RESULT = "tool_result"
    COMPACTION = "compaction"
    SUBAGENT = "subagent"
    SYSTEM = "system"
    EXTENSION = "extension"  # Forward-compatibility bucket for new vendor block/step types!


class FlexibleIRModel(BaseModel):
    """Base model that never crashes on unexpected fields from future vendor versions."""

    model_config = ConfigDict(extra="allow")


class MediaBlock(FlexibleIRModel):
    asset_id: str | None = None
    media_type: str = "image/png"
    size_bytes: int = 0
    data_url: str | None = None
    remote_url: str | None = None
    local_path: str | None = None
    filename: str | None = None


class IREvent(FlexibleIRModel):
    index: int = 0
    kind: EventKind
    role: Role = Role.ASSISTANT
    timestamp: str | None = None
    text: str | None = None

    tool_name: str | None = None
    canonical_tool: str | None = None
    tool_call_id: str | None = None
    tool_input: dict[str, Any] | str | None = None
    canonical_input: CanonicalToolInput | None = None
    is_error: bool = False

    media: list[MediaBlock] = Field(default_factory=list)
    compaction_meta: dict[str, Any] = Field(default_factory=dict)
    provenance: dict[str, Any] = Field(default_factory=dict)
    # Captures any newly introduced fields or unknown block payloads from vendor upgrades
    extra_fields: dict[str, Any] = Field(default_factory=dict)


class TokenUsage(FlexibleIRModel):
    input_tokens: int = 0
    output_tokens: int = 0
    cache_read_tokens: int = 0
    cache_write_tokens: int = 0
    total_cost_usd: float | None = None


class IRSessionSummary(FlexibleIRModel):
    id: str
    vendor: VendorId
    title: str
    project_path: str = ""
    project_name: str = ""
    git_branch: str = ""
    model: str = ""
    created_at: str | None = None
    updated_at: str | None = None
    event_count: int = 0
    message_count: int = 0
    tool_call_count: int = 0
    thinking_count: int = 0
    compaction_count: int = 0
    extension_count: int = 0
    has_media: bool = False
    is_subagent: bool = False
    is_archived: bool = False
    is_source_deleted: bool = False
    source_deleted_at: str | None = None
    parent_session_id: str | None = None
    source_path: str = ""
    storage_channel: str = ""
    snippet: str = ""

    # Cloud sync & multi-device reservation fields
    device_id: str = ""
    sync_revision: int = 0
    content_hash: str = ""


class IRSession(IRSessionSummary):
    cli_version: str = ""
    token_usage: TokenUsage = Field(default_factory=TokenUsage)
    subagent_ids: list[str] = Field(default_factory=list)
    artifacts: list[str] = Field(default_factory=list)
    events: list[IREvent] = Field(default_factory=list)
    extra_fields: dict[str, Any] = Field(default_factory=dict)


class IRMemoryItem(FlexibleIRModel):
    id: str
    vendor: VendorId
    scope: str
    project_path: str = ""
    title: str
    file_path: str
    content: str
    updated_at: str | None = None
    size_bytes: int = 0
    writable: bool = True
    device_id: str = ""


class IRSkill(FlexibleIRModel):
    id: str
    name: str
    vendor: VendorId
    scope: str
    description: str = ""
    dir_path: str
    skill_md_path: str
    content: str = ""
    supporting_files: list[str] = Field(default_factory=list)
    enabled: bool = True
    writable: bool = True


class IRPlugin(FlexibleIRModel):
    id: str
    name: str
    vendor: VendorId
    display_name: str = ""
    version: str = ""
    description: str = ""
    enabled: bool = True
    path: str = ""
    capabilities: list[str] = Field(default_factory=list)
    extra_fields: dict[str, Any] = Field(default_factory=dict)


class IRMcpServer(FlexibleIRModel):
    id: str
    name: str
    vendor: VendorId
    scope: str = "global"
    transport: str = "stdio"
    command: str | None = None
    args: list[str] = Field(default_factory=list)
    url: str | None = None
    cwd: str | None = None
    env_keys: list[str] = Field(default_factory=list)
    header_keys: list[str] = Field(default_factory=list)
    enabled: bool = True
    source_path: str = ""
    raw_config: dict[str, Any] = Field(default_factory=dict)


class IRVendorPreferences(FlexibleIRModel):
    vendor: VendorId
    config_path: str
    instructions_path: str = ""
    instructions_content: str = ""
    model: str = ""
    reasoning_effort: str = ""
    theme: str = ""
    auto_compact: bool | None = None
    sandbox_mode: str = ""
    approval_policy: str = ""
    raw_settings: dict[str, Any] = Field(default_factory=dict)


class MigrationRequest(FlexibleIRModel):
    source_vendor: VendorId
    source_session_id: str
    target_vendor: VendorId
    target_surface: TargetSurface = TargetSurface.BOTH
    target_cwd: str | None = None
    preserve_thinking: bool = True
    translate_tools: bool = True
    custom_title: str | None = None


class MigrationResult(FlexibleIRModel):
    source_vendor: VendorId
    source_session_id: str
    target_vendor: VendorId
    target_surface: TargetSurface = TargetSurface.BOTH
    synced_surfaces: list[str] = Field(default_factory=lambda: ["desktop", "cli"])
    target_session_id: str
    target_path: str
    resume_command: str
    events_migrated: int
    thinking_blocks_migrated: int
    tool_calls_translated: int
    media_migrated: int = 0
    external_outputs_relocated: int = 0
    compaction_applied: bool
    warnings: list[str] = Field(default_factory=list)


class SameVendorMigrationError(InvalidRequestError):
    """Raised when a migration targets the vendor it came from (the native client already handles that)."""


def ensure_cross_vendor(source_vendor: str, target_vendor: str) -> None:
    """Domain rule: AgentHub only migrates context *across* vendors."""
    if str(source_vendor) == str(target_vendor):
        raise SameVendorMigrationError(
            f"禁止同厂商迁移（{source_vendor} -> {target_vendor}）：原生客户端已自带续聊与同步能力，"
            "AgentHub 仅做跨厂商对话上下文迁移。"
        )
