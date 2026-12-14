"""Codex layered coordinator composing CodexCliSurface, CodexDesktopSurface, and CodexConfigStore."""

from __future__ import annotations

import logging
import time
from pathlib import Path
from typing import Any

from app.adapters.base import ComposedAgentAdapter
from app.core.logging_system import get_logger, log_event

_logger = get_logger("adapter.codex")
from app.adapters.codex.cli_surface import CodexCliSurface
from app.adapters.codex.config_store import CodexConfigStore
from app.adapters.codex.core import (
    assemble_codex_ir_session,
    prepare_codex_migration_payload,
    resolve_codex_target_cwd,
)
from app.adapters.codex.desktop_surface import CodexDesktopSurface
from app.adapters.codex.tool_codec import CodexToolCodec
from app.adapters.common import generate_uuid7
from app.models.ir import (
    IRSession,
    MigrationRequest,
    MigrationResult,
    TargetSurface,
    Vendor,
)


class CodexAdapter(ComposedAgentAdapter):
    """Thin coordinator uniting Codex CLI surface, Codex Desktop surface, and CodexConfigStore."""

    vendor = Vendor.CODEX

    def __init__(self, codex_home: Path | None = None, platform_adapter: Any | None = None) -> None:
        from app.platform.os_adapter import get_current_platform

        self.platform = platform_adapter or get_current_platform()
        self.home = (codex_home or self.platform.codex_home()).expanduser()
        self.cli_surface = CodexCliSurface(self.home)
        self.desktop_surface = CodexDesktopSurface(self.home, self.platform)
        self.config_store = CodexConfigStore(self.home)
        self.tool_codec = CodexToolCodec()

    def _merged_catalog(self) -> dict[str, dict[str, Any]]:
        catalog = self.cli_surface.read_index_catalog()
        return self.desktop_surface.merge_desktop_catalog(catalog)

    def probe_session_fingerprints(self) -> dict[str, str]:
        catalog = self._merged_catalog()
        jsonl_map = self.cli_surface.discover_rollout_files()
        sqlite_watermarks = self.desktop_surface.probe_sqlite_thread_watermarks()
        all_ids = set(jsonl_map.keys()) | set(sqlite_watermarks.keys())
        fps: dict[str, str] = {}
        for tid in sorted(all_ids):
            tmeta = catalog.get(tid, {})
            if tmeta.get("missing_candidate") and tid not in jsonl_map and not tmeta.get("in_state_db"):
                continue
            file_sigs: list[str] = []
            for rf in jsonl_map.get(tid, []):
                try:
                    st = rf.stat()
                    file_sigs.append(f"{rf.name}:{st.st_mtime_ns}:{st.st_size}")
                except OSError:
                    continue
            cat_sig = (
                f"{tmeta.get('title', '')}|"
                f"{tmeta.get('updated_at', '')}|"
                f"{int(bool(tmeta.get('is_archived')))}|"
                f"{tmeta.get('cwd', '')}"
            )
            sq_sig = sqlite_watermarks.get(tid, "-")
            fps[tid] = f"f={'~'.join(file_sigs)};c={cat_sig};s={sq_sig}"
        return fps

    def load_all_sessions(self) -> list[IRSession]:
        catalog = self._merged_catalog()
        jsonl_map = self.cli_surface.discover_rollout_files()
        sqlite_ids = self.desktop_surface.discover_sqlite_thread_ids()
        all_ids = set(jsonl_map.keys()) | sqlite_ids
        out: list[IRSession] = []
        for tid in sorted(all_ids):
            tmeta = catalog.get(tid, {})
            # Skip ghost entries flagged as missing_candidate by Codex Desktop when neither rollout JSONL nor state_5 row exists
            if tmeta.get("missing_candidate") and tid not in jsonl_map and not tmeta.get("in_state_db"):
                continue
            try:
                sess = self._load_one(tid, catalog=catalog, jsonl_map=jsonl_map, sqlite_ids=sqlite_ids)
                if sess and sess.event_count > 0:
                    out.append(sess)
            except Exception as exc:
                log_event(
                    _logger,
                    logging.WARNING,
                    f"跳过解析异常的 Codex 会话 {tid}: {exc}",
                    event="adapter.session_parse_skipped",
                    vendor="codex",
                    context={"session_id": tid, "error": str(exc)},
                )
                continue
        out.sort(key=lambda s: s.updated_at or s.created_at or "", reverse=True)
        return out

    def load_session(self, session_id: str) -> IRSession | None:
        catalog = self._merged_catalog()
        jsonl_map = self.cli_surface.discover_rollout_files()
        sqlite_ids = self.desktop_surface.discover_sqlite_thread_ids()
        if session_id not in jsonl_map and session_id not in sqlite_ids:
            return None
        return self._load_one(session_id, catalog=catalog, jsonl_map=jsonl_map, sqlite_ids=sqlite_ids)

    def load_sessions_by_ids(self, session_ids: set[str]) -> dict[str, IRSession]:
        if not session_ids:
            return {}
        catalog = self._merged_catalog()
        jsonl_map = self.cli_surface.discover_rollout_files()
        sqlite_ids = self.desktop_surface.discover_sqlite_thread_ids()
        out: dict[str, IRSession] = {}
        for tid in sorted(session_ids):
            if tid not in jsonl_map and tid not in sqlite_ids:
                continue
            try:
                sess = self._load_one(tid, catalog=catalog, jsonl_map=jsonl_map, sqlite_ids=sqlite_ids)
                if sess and sess.event_count > 0:
                    out[sess.id] = sess
            except Exception as exc:
                log_event(
                    _logger,
                    logging.WARNING,
                    f"跳过解析异常的 Codex 会话 {tid}: {exc}",
                    event="adapter.session_parse_skipped",
                    vendor="codex",
                    context={"session_id": tid, "error": str(exc)},
                )
        return out

    def _load_one(
        self,
        session_id: str,
        *,
        catalog: dict[str, dict[str, Any]],
        jsonl_map: dict[str, list[Path]],
        sqlite_ids: set[str],
    ) -> IRSession:
        jsonl_files = jsonl_map.get(session_id, [])
        sqlite_events = self.desktop_surface.parse_sqlite_thread_items(session_id) if session_id in sqlite_ids else []
        jsonl_sess = self.cli_surface.parse_rollouts(jsonl_files) if jsonl_files else None
        return assemble_codex_ir_session(
            session_id,
            meta=catalog.get(session_id, {}),
            jsonl_files=jsonl_files,
            jsonl_sess=jsonl_sess,
            sqlite_events=sqlite_events,
            default_sqlite_source_path=str(self.home / "thread_history_1.sqlite"),
        )

    def write_migrated_session(
        self,
        source_session: IRSession,
        request: MigrationRequest,
        *,
        target_home_override: Path | None = None,
    ) -> MigrationResult:
        if source_session.vendor == Vendor.CODEX:
            raise ValueError("不支持同厂商迁移（Codex -> Codex），请直接使用原生平台能力。")

        target_home = (target_home_override or self.home).expanduser().resolve()
        target_id = generate_uuid7(int(time.time() * 1000))
        target_cwd = resolve_codex_target_cwd(source_session, request, target_id)
        desktop_meta = self.desktop_surface.probe_identity_and_project(target_home, target_cwd)

        prepared = prepare_codex_migration_payload(
            source_session,
            request,
            target_id=target_id,
            target_cwd=target_cwd,
            desktop_meta=desktop_meta,
            target_home=target_home,
        )

        # Rollout JSONL is the backing store referenced by both CLI and Desktop
        out_path = self.cli_surface.write_rollout_file(target_home, prepared)
        synced: list[str] = []

        if request.target_surface in (TargetSurface.BOTH, TargetSurface.DESKTOP):
            self.desktop_surface.register_thread(target_home, out_path, prepared)
            synced.append("desktop")
        if request.target_surface in (TargetSurface.BOTH, TargetSurface.CLI):
            self.cli_surface.append_cli_index(target_home, prepared)
            synced.append("cli")

        log_event(
            _logger,
            logging.INFO,
            f"Codex 端面分发写入完成: {prepared.target_id[:12]} -> {synced}",
            event="adapter.surface_write_done",
            vendor="codex",
            surface=request.target_surface.value,
            context={"target_id": prepared.target_id, "synced": synced, "out_path": str(out_path)},
        )

        return MigrationResult(
            source_vendor=source_session.vendor,
            source_session_id=source_session.id,
            target_vendor=Vendor.CODEX,
            target_surface=request.target_surface,
            synced_surfaces=synced,
            target_session_id=prepared.target_id,
            target_path=str(out_path),
            resume_command=self.platform.build_resume_command("codex", prepared.target_id, prepared.target_cwd, prepared.title),
            events_migrated=len(prepared.records),
            thinking_blocks_migrated=prepared.thinking_migrated,
            tool_calls_translated=prepared.tools_translated,
            media_migrated=prepared.media_migrated,
            external_outputs_relocated=prepared.external_outputs_relocated,
            compaction_applied=prepared.compaction_applied,
            warnings=prepared.warnings,
        )
