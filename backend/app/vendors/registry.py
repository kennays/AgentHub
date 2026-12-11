"""Decoupled Vendor Capability Protocols & Plugin Registry.

Separates Session Reading, Cross-Vendor Session Writing, Memory Storage,
Extension (Skill/Plugin/MCP) Storage, and Preference Storage so individual
capabilities can be upgraded independently when a vendor releases a breaking update.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any, Protocol, runtime_checkable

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


@runtime_checkable
class SessionReaderCapability(Protocol):
    def list_sessions(self) -> list[IRSessionSummary]: ...
    def load_all_sessions(self) -> list[IRSession]: ...
    def load_session(self, session_id: str) -> IRSession | None: ...


@runtime_checkable
class SessionWriterCapability(Protocol):
    def write_migrated_session(
        self,
        source_session: IRSession,
        request: MigrationRequest,
        *,
        target_home_override: Path | None = None,
    ) -> MigrationResult: ...


@runtime_checkable
class MemoryCapability(Protocol):
    def list_memories(self) -> list[IRMemoryItem]: ...
    def save_memory(self, file_path: str, content: str) -> IRMemoryItem: ...
    def delete_memory(self, file_path: str) -> bool: ...


@runtime_checkable
class ExtensionCapability(Protocol):
    def list_skills(self) -> list[IRSkill]: ...
    def save_skill(self, name: str, content: str, *, scope: str = "global", project_path: str = "") -> IRSkill: ...
    def delete_skill(self, skill_md_path: str) -> bool: ...
    def list_plugins(self) -> list[IRPlugin]: ...
    def toggle_plugin(self, plugin_name: str, enabled: bool) -> bool: ...
    def list_mcp_servers(self) -> list[IRMcpServer]: ...
    def upsert_mcp_server(self, name: str, config: dict[str, Any]) -> IRMcpServer: ...
    def delete_mcp_server(self, name: str) -> bool: ...


@runtime_checkable
class PreferenceCapability(Protocol):
    def get_preferences(self) -> IRVendorPreferences: ...
    def update_preferences(self, updates: dict[str, Any]) -> IRVendorPreferences: ...


class VendorPluginBundle:
    """Composable vendor bundle allowing any single capability or CLI/Desktop surface to be swapped."""

    def __init__(
        self,
        vendor: Vendor,
        *,
        reader: SessionReaderCapability,
        writer: SessionWriterCapability,
        memories: MemoryCapability,
        extensions: ExtensionCapability,
        preferences: PreferenceCapability,
        cli_surface: Any | None = None,
        desktop_surface: Any | None = None,
        tool_codec: Any | None = None,
    ) -> None:
        self.vendor = vendor
        self.reader = reader
        self.writer = writer
        self.memories = memories
        self.extensions = extensions
        self.preferences = preferences
        self.cli_surface = cli_surface
        self.desktop_surface = desktop_surface
        self.tool_codec = tool_codec

    @classmethod
    def from_unified_adapter(cls, adapter: Any) -> "VendorPluginBundle":
        cfg_store = getattr(adapter, "config_store", adapter)
        return cls(
            adapter.vendor,
            reader=adapter,
            writer=adapter,
            memories=cfg_store,
            extensions=cfg_store,
            preferences=cfg_store,
            cli_surface=getattr(adapter, "cli_surface", None),
            desktop_surface=getattr(adapter, "desktop_surface", None),
            tool_codec=getattr(adapter, "tool_codec", None),
        )


class VendorRegistry:
    """Dynamic registry of vendor bundles."""

    def __init__(self) -> None:
        self._bundles: dict[Vendor, VendorPluginBundle] = {}

    def register(self, bundle: VendorPluginBundle) -> None:
        self._bundles[bundle.vendor] = bundle

    def get(self, vendor: Vendor) -> VendorPluginBundle:
        if vendor not in self._bundles:
            raise KeyError(f"Vendor not registered: {vendor}")
        return self._bundles[vendor]

    def vendors(self) -> list[Vendor]:
        return list(self._bundles.keys())
