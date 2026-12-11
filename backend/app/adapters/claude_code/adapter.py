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
            sess = self._parse_one(path)
            if sess and sess.id == session_id:
                return sess
        return None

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
