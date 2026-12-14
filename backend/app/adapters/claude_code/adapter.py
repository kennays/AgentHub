"""Claude Code layered coordinator composing ClaudeCliSurface, ClaudeDesktopSurface, and ClaudeConfigStore."""

from __future__ import annotations

import logging
from pathlib import Path
from typing import Any

from app.adapters.base import ComposedAgentAdapter
from app.core.logging_system import get_logger, log_event

_logger = get_logger("adapter.claude")
from app.adapters.claude_code.cli_surface import ClaudeCliSurface
from app.adapters.claude_code.config_store import ClaudeConfigStore
from app.adapters.claude_code.core import (
    parse_claude_jsonl_session,
    prepare_claude_migration_payload,
)
from app.adapters.claude_code.desktop_surface import ClaudeDesktopSurface
from app.adapters.claude_code.tool_codec import ClaudeToolCodec
from app.adapters.common import iter_jsonl_safe
from app.models.ir import (
    IRSession,
    MigrationRequest,
    MigrationResult,
    TargetSurface,
    Vendor,
)


class ClaudeCodeAdapter(ComposedAgentAdapter):
    """Thin coordinator uniting Claude Code CLI surface, Desktop surface, and ClaudeConfigStore."""

    vendor = Vendor.CLAUDE

    def __init__(
        self,
        claude_home: Path | None = None,
        claude_json_path: Path | None = None,
        platform_adapter: Any | None = None,
    ) -> None:
        from app.platform.os_adapter import get_current_platform

        self.platform = platform_adapter or get_current_platform()
        self.home = (claude_home or self.platform.claude_home()).expanduser()
        self.claude_json = (claude_json_path or self.platform.claude_json_path()).expanduser()

        self.cli_surface = ClaudeCliSurface(self.home)
        self.desktop_surface = ClaudeDesktopSurface(self.home)
        self.config_store = ClaudeConfigStore(self.home, self.claude_json)
        self.tool_codec = ClaudeToolCodec()
        self._file_sid_cache: dict[tuple[str, int, int], str] = {}

    def _resolve_file_session_id(self, path: Path, st_mtime_ns: int, st_size: int) -> str:
        cache_key = (str(path), st_mtime_ns, st_size)
        cached = self._file_sid_cache.get(cache_key)
        if cached:
            return cached
        sid = path.stem
        for _, rec in iter_jsonl_safe(path):
            raw_sid = rec.get("sessionId")
            if isinstance(raw_sid, str) and raw_sid.strip():
                sid = raw_sid.strip()
                break
        self._file_sid_cache[cache_key] = sid
        return sid

    def probe_session_fingerprints(self) -> dict[str, str]:
        fps: dict[str, str] = {}
        for path in self.cli_surface.iter_session_files():
            try:
                st = path.stat()
            except OSError:
                continue
            sid = self._resolve_file_session_id(path, st.st_mtime_ns, st.st_size)
            companion_dir = path.parent / path.stem
            ct_sig = "-"
            ct_file = companion_dir / "custom-title.json"
            if ct_file.is_file():
                try:
                    cst = ct_file.stat()
                    ct_sig = f"{cst.st_mtime_ns}:{cst.st_size}"
                except OSError:
                    pass
            sub_sig = "0:0"
            sub_dir = companion_dir / "subagents"
            if sub_dir.is_dir():
                try:
                    sub_files = list(sub_dir.glob("*.jsonl"))
                    max_sub_m = max((sf.stat().st_mtime_ns for sf in sub_files), default=0)
                    sub_sig = f"{len(sub_files)}:{max_sub_m}"
                except OSError:
                    pass
            fps[sid] = f"{st.st_mtime_ns}:{st.st_size}|ct={ct_sig}|sub={sub_sig}"
        return fps

    def _parse_one(self, path: Path) -> IRSession | None:
        custom_title, subagent_ids = self.desktop_surface.read_companion_metadata(path)
        return parse_claude_jsonl_session(
            path,
            companion_custom_title=custom_title,
            companion_subagent_ids=subagent_ids,
        )

    def load_all_sessions(self) -> list[IRSession]:
        sessions: list[IRSession] = []
        for path in self.cli_surface.iter_session_files():
            try:
                sess = self._parse_one(path)
                if sess is not None:
                    sessions.append(sess)
            except Exception as exc:
                log_event(
                    _logger,
                    logging.WARNING,
                    f"跳过解析异常的 Claude 会话文件 {path.name}: {exc}",
                    event="adapter.session_parse_skipped",
                    vendor="claude",
                    context={"file": str(path), "error": str(exc)},
                )
                continue
        sessions.sort(key=lambda s: s.updated_at or s.created_at or "", reverse=True)
        return sessions

    def load_session(self, session_id: str) -> IRSession | None:
        files = self.cli_surface.iter_session_files()
        for path in files:
            if path.stem == session_id:
                return self._parse_one(path)
        for path in files:
            try:
                st = path.stat()
            except OSError:
                continue
            if self._resolve_file_session_id(path, st.st_mtime_ns, st.st_size) == session_id:
                return self._parse_one(path)
        return None

    def load_sessions_by_ids(self, session_ids: set[str]) -> dict[str, IRSession]:
        if not session_ids:
            return {}
        out: dict[str, IRSession] = {}
        for path in self.cli_surface.iter_session_files():
            try:
                st = path.stat()
            except OSError:
                continue
            sid = self._resolve_file_session_id(path, st.st_mtime_ns, st.st_size)
            if sid not in session_ids and path.stem not in session_ids:
                continue
            try:
                sess = self._parse_one(path)
                if sess is not None and sess.event_count > 0:
                    out[sess.id] = sess
            except Exception as exc:
                log_event(
                    _logger,
                    logging.WARNING,
                    f"跳过解析异常的 Claude 会话文件 {path.name}: {exc}",
                    event="adapter.session_parse_skipped",
                    vendor="claude",
                    context={"file": str(path), "error": str(exc)},
                )
        return out

    def write_migrated_session(
        self,
        source_session: IRSession,
        request: MigrationRequest,
        *,
        target_home_override: Path | None = None,
    ) -> MigrationResult:
        if source_session.vendor == Vendor.CLAUDE:
            raise ValueError("不支持同厂商迁移（Claude Code -> Claude Code），请直接使用原生平台能力。")

        target_home = (target_home_override or self.home).expanduser().resolve()
        prepared = prepare_claude_migration_payload(source_session, request, target_home=target_home)
        out_path = self.cli_surface.write_session_file(target_home, prepared)

        synced: list[str] = []
        if request.target_surface in (TargetSurface.BOTH, TargetSurface.DESKTOP):
            self.desktop_surface.write_companion_metadata(out_path, prepared)
            synced.append("desktop")
        if request.target_surface in (TargetSurface.BOTH, TargetSurface.CLI):
            self.cli_surface.append_cli_history(target_home, prepared)
            synced.append("cli")

        log_event(
            _logger,
            logging.INFO,
            f"Claude Code 端面分发写入完成: {prepared.target_id[:12]} -> {synced}",
            event="adapter.surface_write_done",
            vendor="claude",
            surface=request.target_surface.value,
            context={"target_id": prepared.target_id, "synced": synced, "out_path": str(out_path)},
        )

        return MigrationResult(
            source_vendor=source_session.vendor,
            source_session_id=source_session.id,
            target_vendor=Vendor.CLAUDE,
            target_surface=request.target_surface,
            synced_surfaces=synced,
            target_session_id=prepared.target_id,
            target_path=str(out_path),
            resume_command=self.platform.build_resume_command(
                "claude", prepared.target_id, prepared.target_cwd, prepared.title
            ),
            events_migrated=len(prepared.records),
            thinking_blocks_migrated=prepared.thinking_migrated,
            tool_calls_translated=prepared.tools_translated,
            media_migrated=prepared.media_migrated,
            external_outputs_relocated=prepared.external_outputs_relocated,
            compaction_applied=prepared.compaction_applied,
            warnings=prepared.warnings,
        )
