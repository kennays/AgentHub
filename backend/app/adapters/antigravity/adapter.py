"""Antigravity layered coordinator composing AntigravityCliSurface, AntigravityDesktopSurface, and AntigravityConfigStore."""

from __future__ import annotations

import logging
from pathlib import Path
from typing import Any

from app.adapters.antigravity.cli_surface import AntigravityCliSurface
from app.core.logging_system import get_logger, log_event

_logger = get_logger("adapter.antigravity")
from app.adapters.antigravity.config_store import AntigravityConfigStore
from app.adapters.antigravity.core import (
    TRAJECTORY_SOURCE_CLI,
    TRAJECTORY_SOURCE_DESKTOP,
    prepare_antigravity_migration_payload,
)
from app.adapters.antigravity.desktop_surface import AntigravityDesktopSurface
from app.adapters.antigravity.tool_codec import AntigravityToolCodec
from app.adapters.base import ComposedAgentAdapter
from app.adapters.common import readonly_sqlite_conn
from app.models.ir import (
    IRSession,
    MigrationRequest,
    MigrationResult,
    TargetSurface,
    Vendor,
)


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
        self.tool_codec = AntigravityToolCodec()

    def _discover_conversation_ids(self) -> list[str]:
        ids = (
            self.desktop_surface.discover_brain_conversation_ids()
            | self.cli_surface.discover_db_conversation_ids()
        )
        return sorted(ids)

    @staticmethod
    def _stat_sig(path: Path) -> str:
        try:
            st = path.stat()
            return f"{st.st_mtime_ns}:{st.st_size}"
        except OSError:
            return "-"

    def _probe_summary_db_watermarks(self) -> dict[str, str]:
        sum_db = self.agy_home / "conversation_summaries.db"
        if not sum_db.is_file():
            return {}
        try:
            with readonly_sqlite_conn(sum_db) as conn:
                rows = conn.execute(
                    "SELECT conversation_id, title, step_count, last_modified_time FROM conversation_summaries"
                ).fetchall()
                return {
                    str(r[0]): f"{r[1]}:{r[2]}:{r[3]}"
                    for r in rows
                    if r[0]
                }
        except Exception:
            return {}

    def probe_session_fingerprints(self) -> dict[str, str]:
        summary_marks = self._probe_summary_db_watermarks()
        fps: dict[str, str] = {}
        for cid in self._discover_conversation_ids():
            brain_logs = self.agy_home / "brain" / cid / ".system_generated" / "logs"
            tf_sig = self._stat_sig(brain_logs / "transcript_full.jsonl")
            t_sig = self._stat_sig(brain_logs / "transcript.jsonl")
            pb_sig = self._stat_sig(self.agy_home / "annotations" / f"{cid}.pbtxt")
            db_sig = self._stat_sig(self.agy_home / "conversations" / f"{cid}.db")
            wal_sig = self._stat_sig(self.agy_home / "conversations" / f"{cid}.db-wal")
            sum_sig = summary_marks.get(cid, "-")
            fps[cid] = f"tf={tf_sig}|t={t_sig}|pb={pb_sig}|db={db_sig}|wal={wal_sig}|s={sum_sig}"
        return fps

    def _load_one(self, conv_id: str, *, known_projects: list[str]) -> IRSession | None:
        sess = self.desktop_surface.parse_conversation(conv_id, known_projects=known_projects)
        if sess is not None:
            return sess
        return self.cli_surface.parse_conversation_db(conv_id)

    def load_all_sessions(self) -> list[IRSession]:
        known_projects = self.desktop_surface.known_project_paths()
        sessions: list[IRSession] = []
        for cid in self._discover_conversation_ids():
            try:
                sess = self._load_one(cid, known_projects=known_projects)
                if sess and sess.event_count > 0:
                    sessions.append(sess)
            except Exception as exc:
                log_event(
                    _logger,
                    logging.WARNING,
                    f"跳过解析异常的 Antigravity 会话 {cid}: {exc}",
                    event="adapter.session_parse_skipped",
                    vendor="antigravity",
                    context={"session_id": cid, "error": str(exc)},
                )
                continue
        sessions.sort(key=lambda s: s.updated_at or s.created_at or "", reverse=True)
        return sessions

    def load_session(self, session_id: str) -> IRSession | None:
        return self._load_one(
            session_id, known_projects=self.desktop_surface.known_project_paths()
        )

    def load_sessions_by_ids(self, session_ids: set[str]) -> dict[str, IRSession]:
        if not session_ids:
            return {}
        known_projects = self.desktop_surface.known_project_paths()
        out: dict[str, IRSession] = {}
        for cid in sorted(session_ids):
            try:
                sess = self._load_one(cid, known_projects=known_projects)
                if sess and sess.event_count > 0:
                    out[sess.id] = sess
            except Exception as exc:
                log_event(
                    _logger,
                    logging.WARNING,
                    f"跳过解析异常的 Antigravity 会话 {cid}: {exc}",
                    event="adapter.session_parse_skipped",
                    vendor="antigravity",
                    context={"session_id": cid, "error": str(exc)},
                )
        return out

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

        is_cli_only = request.target_surface == TargetSurface.CLI
        traj_src = TRAJECTORY_SOURCE_CLI if is_cli_only else TRAJECTORY_SOURCE_DESKTOP
        conv_db_path = self.cli_surface.write_conversation_db(
            target_agy_home, prepared, trajectory_source=traj_src
        )

        synced: list[str] = []
        if request.target_surface in (TargetSurface.BOTH, TargetSurface.DESKTOP):
            self.desktop_surface.write_desktop_sidecars_and_index(target_agy_home, prepared)
            synced.append("desktop")
        if request.target_surface in (TargetSurface.BOTH, TargetSurface.CLI):
            synced.append("cli")

        log_event(
            _logger,
            logging.INFO,
            f"Antigravity 端面分发写入完成: {prepared.target_id[:12]} -> {synced} (project_id={prepared.project_id})",
            event="adapter.surface_write_done",
            vendor="antigravity",
            surface=request.target_surface.value,
            context={
                "target_id": prepared.target_id,
                "synced": synced,
                "project_id": prepared.project_id,
                "db_path": str(conv_db_path),
            },
        )

        return MigrationResult(
            source_vendor=source_session.vendor,
            source_session_id=source_session.id,
            target_vendor=Vendor.ANTIGRAVITY,
            target_surface=request.target_surface,
            synced_surfaces=synced,
            target_session_id=prepared.target_id,
            target_path=str(conv_db_path),
            resume_command=self.platform.build_resume_command(
                "antigravity", prepared.target_id, prepared.target_cwd, prepared.title
            ),
            events_migrated=len(prepared.db_rows),
            thinking_blocks_migrated=prepared.thinking_migrated,
            tool_calls_translated=prepared.tools_translated,
            media_migrated=prepared.media_migrated,
            external_outputs_relocated=prepared.external_outputs_relocated,
            compaction_applied=prepared.compaction_applied,
            warnings=prepared.warnings,
        )
