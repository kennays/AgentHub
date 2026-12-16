"""Vendor plugin contract — the ONLY surface through which the framework talks to a vendor.

A vendor (Codex, Claude Code, Antigravity, ...) is integrated by subclassing `VendorPlugin`
inside its own package under `app/vendors/<name>/`. The framework (application services,
API, file watcher) never imports a concrete vendor and never branches on a vendor id; every
piece of vendor knowledge it needs is obtained through the hooks below:

| Framework concern            | Plugin hook                                           |
| :--------------------------- | :---------------------------------------------------- |
| UI label / colour / surfaces | `descriptor`                                          |
| Session discovery & parsing  | `load_session` / `load_all_sessions` / fingerprints   |
| Cross-vendor migration       | `write_migrated_session` (template method + 3 hooks)  |
| Memories / skills / MCP ...  | `config` (`VendorConfigStore`)                        |
| Tool-call translation        | `tool_codec`                                          |
| Real-time file watching      | `watch_specs()` + `classify_fs_change()`              |
| Safe local file serving      | `readable_roots()`                                    |
| "Resume in native client"    | `resume_command()`                                    |
"""

from __future__ import annotations

import logging
from abc import ABC, abstractmethod
from collections.abc import Iterable
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path
from typing import Any, ClassVar, Protocol

from pydantic import BaseModel, Field

from app.core.logging_system import get_logger, log_event
from app.infra.platform import OSPlatform, get_current_platform
from app.models.ir import (
    IRMcpServer,
    IRMemoryItem,
    IRPlugin,
    IRSession,
    IRSkill,
    IRVendorPreferences,
    MigrationRequest,
    MigrationResult,
    TargetSurface,
    ensure_cross_vendor,
)
from app.vendors.tool_codec import BaseVendorToolCodec

_logger = get_logger("vendors.contract")

#: File-name suffixes produced by editors / SQLite / atomic writers that never carry meaning.
IGNORED_FS_SUFFIXES = (".tmp", ".lock", "-journal", "-shm", ".dropped.jsonl", ".swp", "~", ".pyc")


# ---------------------------------------------------------------------------
# Value objects
# ---------------------------------------------------------------------------


class VendorDescriptor(BaseModel):
    """Static, serialisable self-description of a vendor (served by `GET /api/vendors`)."""

    id: str
    display_name: str
    short_name: str
    accent_color: str = "#8b8b8b"
    #: File name of the vendor's global instructions file (AGENTS.md, CLAUDE.md, ...).
    instructions_file: str = ""
    surfaces: list[str] = Field(default_factory=lambda: ["cli", "desktop"])


class SurfaceKind(StrEnum):
    CLI = "cli"
    DESKTOP = "desktop"


class SyncKind(StrEnum):
    SESSION_SINGLE = "session_single"
    SESSION_CATALOG = "session_catalog"
    CONFIG = "config"


class ConfigCategory(StrEnum):
    MEMORIES = "memories"
    EXTENSIONS = "extensions"
    PREFERENCES = "preferences"


@dataclass(frozen=True, slots=True)
class SyncTask:
    """A unit of incremental sync work derived from a file-system change."""

    kind: SyncKind
    vendor: str
    #: session id (SESSION_SINGLE), "" (SESSION_CATALOG) or a `ConfigCategory` value (CONFIG)
    target: str = ""


@dataclass(frozen=True, slots=True)
class WatchSpec:
    """A directory (or a single file inside it) the watcher should observe for a vendor."""

    root: Path
    recursive: bool = True
    #: When set, only events for this exact file name directly inside `root` are relevant.
    single_file: str = ""

    @property
    def label(self) -> str:
        return str(self.root / self.single_file) if self.single_file else str(self.root)


@dataclass(frozen=True, slots=True)
class FsChange:
    """Pre-normalised view of a changed path relative to its `WatchSpec.root`."""

    path: Path
    name_low: str
    rel_posix: str
    rel_low: str
    parts: tuple[str, ...]
    parts_low: tuple[str, ...]

    @property
    def head(self) -> str:
        """First relative path component, lower-cased ("" for the root itself)."""
        return self.parts_low[0] if self.parts_low else ""

    @classmethod
    def build(cls, spec: WatchSpec, path: Path) -> FsChange | None:
        name_low = path.name.lower()
        if any(name_low.endswith(sfx) for sfx in IGNORED_FS_SUFFIXES):
            return None
        if spec.single_file:
            if name_low != spec.single_file.lower():
                return None
            return cls(path, name_low, path.name, name_low, (path.name,), (name_low,))
        try:
            rel_posix = path.resolve().relative_to(spec.root.resolve()).as_posix()
        except (OSError, ValueError):
            try:
                rel_posix = path.relative_to(spec.root).as_posix()
            except ValueError:
                return None
        parts = tuple(p for p in rel_posix.split("/") if p and p != ".")
        if not parts:
            return None
        return cls(path, name_low, rel_posix, rel_posix.lower(), parts, tuple(p.lower() for p in parts))


class PreparedMigration(Protocol):
    """Minimal shape every vendor's prepared migration payload exposes to the template method."""

    target_id: str
    target_cwd: Path
    title: str
    thinking_migrated: int
    tools_translated: int
    media_migrated: int
    external_outputs_relocated: int
    compaction_applied: bool
    warnings: list[str]


# ---------------------------------------------------------------------------
# Config store contract (memories, extensions, preferences)
# ---------------------------------------------------------------------------


class VendorConfigStore(ABC):
    """Per-vendor store for Memories, Extensions (Skills / Plugins / MCP) and Preferences."""

    vendor: str

    # --- Memories ---
    @abstractmethod
    def list_memories(self) -> list[IRMemoryItem]: ...

    @abstractmethod
    def save_memory(self, file_path: str, content: str) -> IRMemoryItem: ...

    @abstractmethod
    def delete_memory(self, file_path: str) -> bool: ...

    # --- Extensions ---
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

    # --- Preferences ---
    @abstractmethod
    def get_preferences(self) -> IRVendorPreferences: ...

    @abstractmethod
    def update_preferences(self, updates: dict[str, Any]) -> IRVendorPreferences: ...


# ---------------------------------------------------------------------------
# The plugin
# ---------------------------------------------------------------------------


class VendorPlugin(ABC):
    """Base class every vendor integration derives from."""

    descriptor: ClassVar[VendorDescriptor]

    config: VendorConfigStore
    tool_codec: BaseVendorToolCodec
    platform: OSPlatform

    def __init__(self, platform: OSPlatform | None = None) -> None:
        self.platform = platform or get_current_platform()

    @property
    def vendor(self) -> str:
        return self.descriptor.id

    # ------------------------------------------------------------------ sessions

    @abstractmethod
    def load_session(self, session_id: str) -> IRSession | None:
        """Load one full normalised `IRSession` (None if the source no longer exists)."""

    @abstractmethod
    def load_all_sessions(self) -> list[IRSession]:
        """Load every non-empty session in one batch pass."""

    def load_sessions_by_ids(self, session_ids: set[str]) -> dict[str, IRSession]:
        """Load a subset of sessions; override to share one catalogue read across ids."""
        out: dict[str, IRSession] = {}
        for sid in session_ids:
            sess = self.load_session(sid)
            if sess and sess.event_count > 0:
                out[sess.id] = sess
        return out

    def probe_session_fingerprints(self) -> dict[str, str] | None:
        """Cheap metadata-only `{session_id: fingerprint}` probe; `None` disables incremental indexing."""
        return None

    def probe_session_fingerprint(self, session_id: str) -> str:
        """Fingerprint of ONE session. Override when it can be computed without a full probe."""
        return (self.probe_session_fingerprints() or {}).get(session_id, "")

    # ------------------------------------------------------------------ migration (template method)

    @abstractmethod
    def default_migration_home(self) -> Path:
        """Root directory migrated sessions are written under when no override is given."""

    @abstractmethod
    def _prepare_migration(self, source: IRSession, request: MigrationRequest, target_home: Path) -> PreparedMigration:
        """Translate the source IR into this vendor's native records (pure, no writes)."""

    @abstractmethod
    def _write_primary(self, target_home: Path, prepared: Any, request: MigrationRequest) -> Path:
        """Write the backing store shared by every surface; returns its path."""

    def _register_desktop(self, target_home: Path, primary_path: Path, prepared: Any) -> None:  # noqa: B027
        """Register the migrated session with the desktop client's catalogue (optional)."""

    def _register_cli(self, target_home: Path, primary_path: Path, prepared: Any) -> None:  # noqa: B027
        """Register the migrated session with the CLI's index (optional)."""

    def _migrated_event_count(self, prepared: Any) -> int:
        return len(getattr(prepared, "records", ()) or ())

    def _migration_log_context(self, prepared: Any) -> dict[str, Any]:
        return {}

    def write_migrated_session(
        self,
        source_session: IRSession,
        request: MigrationRequest,
        *,
        target_home_override: Path | None = None,
    ) -> MigrationResult:
        """Template method shared by all vendors: guard → prepare → write → register surfaces → result."""
        ensure_cross_vendor(source_session.vendor, self.vendor)
        target_home = (target_home_override or self.default_migration_home()).expanduser().resolve()
        prepared = self._prepare_migration(source_session, request, target_home)
        primary_path = self._write_primary(target_home, prepared, request)

        synced: list[str] = []
        if request.target_surface in (TargetSurface.BOTH, TargetSurface.DESKTOP):
            self._register_desktop(target_home, primary_path, prepared)
            synced.append(SurfaceKind.DESKTOP.value)
        if request.target_surface in (TargetSurface.BOTH, TargetSurface.CLI):
            self._register_cli(target_home, primary_path, prepared)
            synced.append(SurfaceKind.CLI.value)

        log_event(
            _logger,
            logging.INFO,
            f"{self.descriptor.display_name} 端面分发写入完成: {prepared.target_id[:12]} -> {synced}",
            event="adapter.surface_write_done",
            vendor=self.vendor,
            surface=request.target_surface.value,
            context={
                "target_id": prepared.target_id,
                "synced": synced,
                "out_path": str(primary_path),
                **self._migration_log_context(prepared),
            },
        )

        return MigrationResult(
            source_vendor=source_session.vendor,
            source_session_id=source_session.id,
            target_vendor=self.vendor,
            target_surface=request.target_surface,
            synced_surfaces=synced,
            target_session_id=prepared.target_id,
            target_path=str(primary_path),
            resume_command=self.resume_command(prepared.target_id, prepared.target_cwd, prepared.title),
            events_migrated=self._migrated_event_count(prepared),
            thinking_blocks_migrated=prepared.thinking_migrated,
            tool_calls_translated=prepared.tools_translated,
            media_migrated=prepared.media_migrated,
            external_outputs_relocated=prepared.external_outputs_relocated,
            compaction_applied=prepared.compaction_applied,
            warnings=prepared.warnings,
        )

    # ------------------------------------------------------------------ integration hooks

    @abstractmethod
    def watch_specs(self) -> list[WatchSpec]:
        """Directories / files the real-time watcher should observe for this vendor."""

    def classify_fs_change(self, spec: WatchSpec, path: Path) -> list[SyncTask]:
        """Map a changed path to sync tasks (common normalisation here, vendor rules in `_classify`)."""
        change = FsChange.build(spec, path)
        if change is None:
            return []
        return self._classify(change, spec)

    @abstractmethod
    def _classify(self, change: FsChange, spec: WatchSpec) -> list[SyncTask]:
        """Vendor-specific path → `SyncTask` rules."""

    @abstractmethod
    def readable_roots(self) -> list[Path]:
        """Directories whose image attachments the UI may display via `/api/local-media`."""

    @abstractmethod
    def resume_command(self, session_id: str, cwd: Path, title: str = "") -> str:
        """Shell command (or hint) that resumes `session_id` in the vendor's native client."""

    def detected_paths(self) -> dict[str, str]:
        """Human-readable map of the vendor directories in use (shown on the System page)."""
        return {}

    # ------------------------------------------------------------------ helpers for subclasses

    def _session_task(self, session_id: str) -> list[SyncTask]:
        return [SyncTask(SyncKind.SESSION_SINGLE, self.vendor, session_id)]

    def _catalog_task(self) -> list[SyncTask]:
        return [SyncTask(SyncKind.SESSION_CATALOG, self.vendor, "")]

    def _config_tasks(self, *categories: ConfigCategory) -> list[SyncTask]:
        return [SyncTask(SyncKind.CONFIG, self.vendor, c.value) for c in categories]


def plugins_by_id(plugins: Iterable[VendorPlugin]) -> dict[str, VendorPlugin]:
    return {p.vendor: p for p in plugins}
