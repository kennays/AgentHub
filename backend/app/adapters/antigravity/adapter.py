"""Antigravity layered coordinator composing AntigravityCliSurface, AntigravityDesktopSurface, and AntigravityConfigStore."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from app.adapters.antigravity.cli_surface import AntigravityCliSurface
from app.adapters.antigravity.config_store import AntigravityConfigStore
from app.adapters.antigravity.core import prepare_antigravity_migration_payload
from app.adapters.antigravity.desktop_surface import AntigravityDesktopSurface
from app.adapters.base import ComposedAgentAdapter
from app.models.ir import IRSession, MigrationRequest, MigrationResult, Vendor


class AntigravityAdapter(ComposedAgentAdapter):
    """Thin coordinator uniting Antigravity CLI surface, Desktop surface, and AntigravityConfigStore."""

    vendor = Vendor.ANTIGRAVITY

    def __init__(self, gemini_home: Path | None = None, platform_adapter: Any | None = None) -> None:
        from app.platform.os_adapter import get_current_platform

        self.platform = platform_adapter or get_current_platform()
        self.gemini_home = (gemini_home or self.platform.gemini_home()).expanduser()
        desktop_dir = self.gemini_home / "antigravity"
        cli_dir = self.gemini_home / "antigravity-cli"
        self.agy_home = desktop_dir if desktop_dir.exists() or not cli_dir.exists() else cli_dir
        self.config_home = self.gemini_home / "config"

        self.cli_surface = AntigravityCliSurface(self.agy_home)
        self.desktop_surface = AntigravityDesktopSurface(self.agy_home, self.config_home)
        self.config_store = AntigravityConfigStore(self.gemini_home, self.config_home)

    def _discover_conversation_ids(self) -> list[str]:
        ids = (
            self.desktop_surface.discover_brain_conversation_ids()
            | self.cli_surface.discover_db_conversation_ids()
        )
        return sorted(ids)

    def load_all_sessions(self) -> list[IRSession]:
        known_projects = self.desktop_surface.known_project_paths()
        sessions: list[IRSession] = []
        for cid in self._discover_conversation_ids():
            try:
                sess = self.desktop_surface.parse_conversation(cid, known_projects=known_projects)
                if sess and sess.event_count > 0:
                    sessions.append(sess)
            except Exception:
                continue
        sessions.sort(key=lambda s: s.updated_at or s.created_at or "", reverse=True)
        return sessions

    def load_session(self, session_id: str) -> IRSession | None:
        return self.desktop_surface.parse_conversation(
            session_id, known_projects=self.desktop_surface.known_project_paths()
        )

    def write_migrated_session(
        self,
        source_session: IRSession,
        request: MigrationRequest,
        *,
        target_home_override: Path | None = None,
    ) -> MigrationResult:
        if source_session.vendor == Vendor.ANTIGRAVITY:
            raise ValueError("不支持同厂商迁移（Antigravity -> Antigravity），请直接使用原生平台能力。")

        target_agy_home = (target_home_override or self.agy_home).expanduser().resolve()
        effective_cfg_home = self.config_home if target_home_override is None else (target_agy_home.parent / "config")
        prepared = prepare_antigravity_migration_payload(
            source_session,
            request,
            target_agy_home=target_agy_home,
            config_home=effective_cfg_home,
        )

        # Forked distribution: 1) Core SQLite conversation DB, 2) Desktop sidecars + summary/FTS5 index
        conv_db_path = self.cli_surface.write_conversation_db(target_agy_home, prepared)
        self.desktop_surface.write_desktop_sidecars_and_index(target_agy_home, prepared)

        return MigrationResult(
            source_vendor=source_session.vendor,
            source_session_id=source_session.id,
            target_vendor=Vendor.ANTIGRAVITY,
            target_session_id=prepared.target_id,
            target_path=str(conv_db_path),
            resume_command=self.platform.build_resume_command(
                "antigravity", prepared.target_id, prepared.target_cwd, prepared.title
            ),
            events_migrated=len(prepared.db_rows),
            thinking_blocks_migrated=prepared.thinking_migrated,
            tool_calls_translated=prepared.tools_translated,
            compaction_applied=prepared.compaction_applied,
            warnings=prepared.warnings,
        )
