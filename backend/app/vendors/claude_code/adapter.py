"""Claude Code vendor plugin: composes ClaudeCliSurface, ClaudeDesktopSurface, ClaudeConfigStore and ClaudeToolCodec."""

from __future__ import annotations

import logging
from pathlib import Path

from app.core.logging_system import get_logger, log_event
from app.infra.platform import OSPlatform
from app.models.ir import IRSession, MigrationRequest
from app.vendors.claude_code.cli_surface import ClaudeCliSurface
from app.vendors.claude_code.config_store import ClaudeConfigStore
from app.vendors.claude_code.core import (
    PreparedClaudeMigration,
    parse_claude_jsonl_session,
    prepare_claude_migration_payload,
)
from app.vendors.claude_code.desktop_surface import ClaudeDesktopSurface
from app.vendors.claude_code.tool_codec import ClaudeToolCodec
from app.vendors.common import iter_jsonl_safe
from app.vendors.contract import (
    ConfigCategory,
    FsChange,
    SyncTask,
    VendorDescriptor,
    VendorPlugin,
    WatchSpec,
)
from app.vendors.ids import BuiltinVendor

_logger = get_logger("adapter.claude")

_C = ConfigCategory
_SKIP_DIRS = ("statsig", "telemetry", "shell-snapshots", "todos", "ide", "debug", "cache", ".git", "node_modules")


class ClaudeCodeAdapter(VendorPlugin):
    """Claude Code (Desktop & CLI) plugin."""

    descriptor = VendorDescriptor(
        id=BuiltinVendor.CLAUDE.value,
        display_name="Claude Code",
        short_name="Claude",
        accent_color="#e8875a",
        instructions_file="CLAUDE.md",
    )

    def __init__(
        self,
        claude_home: Path | None = None,
        claude_json_path: Path | None = None,
        platform_adapter: OSPlatform | None = None,
    ) -> None:
        super().__init__(platform_adapter)
        home_default = self.platform.env_path("CLAUDE_CONFIG_DIR", self.platform.home() / ".claude")
        self.home = (claude_home or home_default).expanduser()
        self.claude_json = (claude_json_path or (self.platform.home() / ".claude.json")).expanduser()

        self.cli_surface = ClaudeCliSurface(self.home)
        self.desktop_surface = ClaudeDesktopSurface(self.home)
        self.config = ClaudeConfigStore(self.home, self.claude_json)
        self.tool_codec = ClaudeToolCodec()
        self._file_sid_cache: dict[tuple[str, int, int], str] = {}

    # ------------------------------------------------------------------ sessions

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

    @staticmethod
    def _file_fingerprint(path: Path, st_mtime_ns: int, st_size: int) -> str:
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
        return f"{st_mtime_ns}:{st_size}|ct={ct_sig}|sub={sub_sig}"

    def probe_session_fingerprints(self) -> dict[str, str]:
        fps: dict[str, str] = {}
        for path in self.cli_surface.iter_session_files():
            try:
                st = path.stat()
            except OSError:
                continue
            sid = self._resolve_file_session_id(path, st.st_mtime_ns, st.st_size)
            fps[sid] = self._file_fingerprint(path, st.st_mtime_ns, st.st_size)
        return fps

    def probe_session_fingerprint(self, session_id: str) -> str:
        """O(1) fast path: Claude stores one `<session-id>.jsonl` per session."""
        for path in self.cli_surface.iter_session_files():
            if path.stem != session_id:
                continue
            try:
                st = path.stat()
            except OSError:
                return ""
            if self._resolve_file_session_id(path, st.st_mtime_ns, st.st_size) == session_id:
                return self._file_fingerprint(path, st.st_mtime_ns, st.st_size)
        return super().probe_session_fingerprint(session_id)

    def _parse_one(self, path: Path) -> IRSession | None:
        custom_title, subagent_ids = self.desktop_surface.read_companion_metadata(path)
        return parse_claude_jsonl_session(
            path,
            companion_custom_title=custom_title,
            companion_subagent_ids=subagent_ids,
        )

    def _parse_safe(self, path: Path) -> IRSession | None:
        try:
            return self._parse_one(path)
        except Exception as exc:
            log_event(
                _logger,
                logging.WARNING,
                f"跳过解析异常的 Claude 会话文件 {path.name}: {exc}",
                event="adapter.session_parse_skipped",
                vendor=self.vendor,
                context={"file": str(path), "error": str(exc)},
            )
            return None

    def load_all_sessions(self) -> list[IRSession]:
        sessions = [s for s in (self._parse_safe(p) for p in self.cli_surface.iter_session_files()) if s is not None]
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
            sess = self._parse_safe(path)
            if sess is not None and sess.event_count > 0:
                out[sess.id] = sess
        return out

    # ------------------------------------------------------------------ migration hooks

    def default_migration_home(self) -> Path:
        return self.home

    def _prepare_migration(self, source: IRSession, request: MigrationRequest, target_home: Path) -> PreparedClaudeMigration:
        return prepare_claude_migration_payload(source, request, target_home=target_home)

    def _write_primary(self, target_home: Path, prepared: PreparedClaudeMigration, request: MigrationRequest) -> Path:
        return self.cli_surface.write_session_file(target_home, prepared)

    def _register_desktop(self, target_home: Path, primary_path: Path, prepared: PreparedClaudeMigration) -> None:
        self.desktop_surface.write_companion_metadata(primary_path, prepared)

    def _register_cli(self, target_home: Path, primary_path: Path, prepared: PreparedClaudeMigration) -> None:
        self.cli_surface.append_cli_history(target_home, prepared)

    # ------------------------------------------------------------------ integration hooks

    def watch_specs(self) -> list[WatchSpec]:
        specs = [WatchSpec(self.home)]
        if self.claude_json.parent.is_dir():
            specs.append(WatchSpec(self.claude_json.parent, recursive=False, single_file=self.claude_json.name))
        return specs

    def _classify(self, change: FsChange, spec: WatchSpec) -> list[SyncTask]:
        if spec.single_file:  # ~/.claude.json carries MCP servers + preferences
            return self._config_tasks(_C.EXTENSIONS, _C.PREFERENCES)
        head, rel, name, parts = change.head, change.rel_low, change.name_low, change.parts
        if head in _SKIP_DIRS:
            return []
        if rel == "claude.md":
            return self._config_tasks(_C.MEMORIES, _C.PREFERENCES)
        if rel in ("settings.json", "settings.local.json"):
            return self._config_tasks(_C.EXTENSIONS, _C.PREFERENCES)
        if head in ("skills", "commands", "plugins"):
            return self._config_tasks(_C.EXTENSIONS)
        if rel == "history.jsonl":
            return self._catalog_task()
        if head == "projects":
            if len(parts) >= 4 and change.parts_low[2] == "memory" and name.endswith(".md"):
                return self._config_tasks(_C.MEMORIES)
            if len(parts) == 3 and name.endswith(".jsonl"):
                return self._session_task(Path(parts[2]).stem)
            if len(parts) >= 4 and change.parts_low[3] in ("custom-title.json", "subagents"):
                return self._session_task(parts[2])
        return []

    def readable_roots(self) -> list[Path]:
        return [self.home]

    def resume_command(self, session_id: str, cwd: Path, title: str = "") -> str:
        return self.platform.cd_and_run(cwd, f"claude --resume {session_id}")

    def detected_paths(self) -> dict[str, str]:
        return {"claude_home": str(self.home), "claude_json": str(self.claude_json)}
