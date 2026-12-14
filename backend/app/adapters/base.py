"""Abstract base contracts for AgentHub vendor adapters, forked CLI/Desktop surfaces, and config stores."""

from __future__ import annotations

from abc import ABC, abstractmethod
from enum import Enum
from pathlib import Path
from typing import Any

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


class SurfaceKind(str, Enum):
    """Execution & storage surface within a vendor."""

    CLI = "cli"
    DESKTOP = "desktop"


class BaseSessionSurface(ABC):
    """Isolated per-surface (CLI or Desktop) session storage & index driver.

    Keeping CLI and Desktop surfaces in separate classes prevents UI-cache SQLite schema
    churn in Desktop Electron releases from coupling with or breaking CLI JSONL/DB logic.
    """

    vendor: Vendor
    surface: SurfaceKind


class BaseVendorConfigStore(ABC):
    """Shared per-vendor store for Memories, Extensions (Skills/Plugins/MCP), and Preferences."""

    vendor: Vendor

    # --- Pillar 3: Local Memories ---
    @abstractmethod
    def list_memories(self) -> list[IRMemoryItem]:
        """List all local memory files/items for this vendor."""

    @abstractmethod
    def save_memory(self, file_path: str, content: str) -> IRMemoryItem:
        """Create or update a local memory file safely."""

    @abstractmethod
    def delete_memory(self, file_path: str) -> bool:
        """Delete a user-managed memory file."""

    # --- Pillar 4: Extensions (Skills, Plugins, MCP) ---
    @abstractmethod
    def list_skills(self) -> list[IRSkill]:
        """List all global and known project skills for this vendor."""

    @abstractmethod
    def save_skill(self, name: str, content: str, *, scope: str = "global", project_path: str = "") -> IRSkill:
        """Create or update a SKILL.md for this vendor."""

    @abstractmethod
    def delete_skill(self, skill_md_path: str) -> bool:
        """Delete a user skill directory."""

    @abstractmethod
    def list_plugins(self) -> list[IRPlugin]:
        """List installed plugins and their enablement status."""

    @abstractmethod
    def toggle_plugin(self, plugin_name: str, enabled: bool) -> bool:
        """Enable or disable a plugin."""

    @abstractmethod
    def list_mcp_servers(self) -> list[IRMcpServer]:
        """List configured MCP servers (with secret values redacted in summary fields)."""

    @abstractmethod
    def upsert_mcp_server(self, name: str, config: dict[str, Any]) -> IRMcpServer:
        """Add or update an MCP server in this vendor's global MCP config."""

    @abstractmethod
    def delete_mcp_server(self, name: str) -> bool:
        """Remove an MCP server from this vendor's global MCP config."""

    # --- Pillar 5: Personal Preferences ---
    @abstractmethod
    def get_preferences(self) -> IRVendorPreferences:
        """Read personal preferences and global instructions."""

    @abstractmethod
    def update_preferences(self, updates: dict[str, Any]) -> IRVendorPreferences:
        """Update personal preferences and/or global instructions."""


class BaseAgentAdapter(ABC):
    """Unified adapter contract across Codex, Claude Code, and Antigravity."""

    vendor: Vendor

    # --- Pillar 1: Sessions (Read) ---
    @abstractmethod
    def list_sessions(self) -> list[IRSessionSummary]:
        """Discover all local sessions for this vendor."""

    def load_all_sessions(self) -> list[IRSession]:
        """Load all full sessions in a single batch pass (adapters may override for bulk SQLite speed)."""
        out: list[IRSession] = []
        for s in self.list_sessions():
            full = self.load_session(s.id)
            if full:
                out.append(full)
        return out

    @abstractmethod
    def load_session(self, session_id: str) -> IRSession | None:
        """Load full normalized IRSession by session_id."""

    def load_sessions_by_ids(self, session_ids: set[str]) -> dict[str, IRSession]:
        """Load a subset of sessions efficiently (adapters override to share a single catalog read)."""
        out: dict[str, IRSession] = {}
        for sid in session_ids:
            sess = self.load_session(sid)
            if sess and sess.event_count > 0:
                out[sess.id] = sess
        return out

    def probe_session_fingerprints(self) -> dict[str, str] | None:
        """Fast metadata-only stat probe returning `{session_id: fingerprint}` without parsing transcripts.

        Returning `None` signals that incremental fingerprinting is not implemented for this vendor,
        falling back cleanly to `load_all_sessions()`.
        """
        return None

    # --- Pillar 2: Cross-Vendor Migration (Write) ---
    @abstractmethod
    def write_migrated_session(
        self,
        source_session: IRSession,
        request: MigrationRequest,
        *,
        target_home_override: Path | None = None,
    ) -> MigrationResult:
        """Write a cross-vendor migrated session into this vendor's native format."""

    # --- Pillar 3: Local Memories ---
    @abstractmethod
    def list_memories(self) -> list[IRMemoryItem]: ...

    @abstractmethod
    def save_memory(self, file_path: str, content: str) -> IRMemoryItem: ...

    @abstractmethod
    def delete_memory(self, file_path: str) -> bool: ...

    # --- Pillar 4: Extensions (Skills, Plugins, MCP) ---
    @abstractmethod
    def list_skills(self) -> list[IRSkill]: ...

    @abstractmethod
    def save_skill(self, name: str, content: str, *, scope: str = "global", project_path: str = "") -> IRSkill: ...

    @abstractmethod
    def delete_skill(self, skill_md_path: str) -> bool: ...

    @abstractmethod
    def list_plugins(self) -> list[IRPlugin]: ...

    @abstractmethod
    def toggle_plugin(self, plugin_name: str, enabled: bool) -> bool: ...

    @abstractmethod
    def list_mcp_servers(self) -> list[IRMcpServer]: ...

    @abstractmethod
    def upsert_mcp_server(self, name: str, config: dict[str, Any]) -> IRMcpServer: ...

    @abstractmethod
    def delete_mcp_server(self, name: str) -> bool: ...

    # --- Pillar 5: Personal Preferences ---
    @abstractmethod
    def get_preferences(self) -> IRVendorPreferences: ...

    @abstractmethod
    def update_preferences(self, updates: dict[str, Any]) -> IRVendorPreferences: ...


class ComposedAgentAdapter(BaseAgentAdapter):
    """Layered vendor facade composing forked CLI & Desktop surfaces, isolated ToolCodec, and VendorConfigStore."""

    cli_surface: BaseSessionSurface
    desktop_surface: BaseSessionSurface
    config_store: BaseVendorConfigStore
    tool_codec: Any | None = None

    def list_sessions(self) -> list[IRSessionSummary]:
        return [
            IRSessionSummary(
                **s.model_dump(exclude={"cli_version", "token_usage", "subagent_ids", "artifacts", "events"})
            )
            for s in self.load_all_sessions()
        ]

    # Delegate Pillars 3, 4, 5 to the decoupled VendorConfigStore
    def list_memories(self) -> list[IRMemoryItem]:
        return self.config_store.list_memories()

    def save_memory(self, file_path: str, content: str) -> IRMemoryItem:
        return self.config_store.save_memory(file_path, content)

    def delete_memory(self, file_path: str) -> bool:
        return self.config_store.delete_memory(file_path)

    def list_skills(self) -> list[IRSkill]:
        return self.config_store.list_skills()

    def save_skill(self, name: str, content: str, *, scope: str = "global", project_path: str = "") -> IRSkill:
        return self.config_store.save_skill(name, content, scope=scope, project_path=project_path)

    def delete_skill(self, skill_md_path: str) -> bool:
        return self.config_store.delete_skill(skill_md_path)

    def list_plugins(self) -> list[IRPlugin]:
        return self.config_store.list_plugins()

    def toggle_plugin(self, plugin_name: str, enabled: bool) -> bool:
        return self.config_store.toggle_plugin(plugin_name, enabled)

    def list_mcp_servers(self) -> list[IRMcpServer]:
        return self.config_store.list_mcp_servers()

    def upsert_mcp_server(self, name: str, config: dict[str, Any]) -> IRMcpServer:
        return self.config_store.upsert_mcp_server(name, config)

    def delete_mcp_server(self, name: str) -> bool:
        return self.config_store.delete_mcp_server(name)

    def get_preferences(self) -> IRVendorPreferences:
        return self.config_store.get_preferences()

    def update_preferences(self, updates: dict[str, Any]) -> IRVendorPreferences:
        return self.config_store.update_preferences(updates)
