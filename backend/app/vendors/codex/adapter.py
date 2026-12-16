"""Codex vendor plugin: composes CodexCliSurface, CodexDesktopSurface, CodexConfigStore and CodexToolCodec."""

from __future__ import annotations

import logging
import time
from pathlib import Path
from typing import Any

from app.core.logging_system import get_logger, log_event
from app.core.timeutil import generate_uuid7
from app.infra.platform import OSPlatform
from app.models.ir import IRSession, MigrationRequest
from app.vendors.codex.cli_surface import CodexCliSurface
from app.vendors.codex.config_store import CodexConfigStore
from app.vendors.codex.core import (
    ROLLOUT_UUID_RE,
    PreparedCodexMigration,
    assemble_codex_ir_session,
    prepare_codex_migration_payload,
    resolve_codex_target_cwd,
)
from app.vendors.codex.desktop_surface import CodexDesktopSurface
from app.vendors.codex.tool_codec import CodexToolCodec
from app.vendors.contract import (
    ConfigCategory,
    FsChange,
    SyncTask,
    VendorDescriptor,
    VendorPlugin,
    WatchSpec,
)
from app.vendors.ids import BuiltinVendor

_logger = get_logger("adapter.codex")

_C = ConfigCategory
_SKIP_DIRS = ("log", "logs", "tmp", ".git", "node_modules", "__pycache__")


class CodexAdapter(VendorPlugin):
    """Codex (Desktop & CLI) plugin."""

    descriptor = VendorDescriptor(
        id=BuiltinVendor.CODEX.value,
        display_name="OpenAI Codex",
        short_name="Codex",
        accent_color="#10b981",
        instructions_file="AGENTS.md",
    )

    def __init__(self, codex_home: Path | None = None, platform_adapter: OSPlatform | None = None) -> None:
        super().__init__(platform_adapter)
        self.home = (codex_home or self.platform.env_path("CODEX_HOME", self.platform.home() / ".codex")).expanduser()
        self.cli_surface = CodexCliSurface(self.home)
        self.desktop_surface = CodexDesktopSurface(self.home, self.platform)
        self.config = CodexConfigStore(self.home)
        self.tool_codec = CodexToolCodec()

    # ------------------------------------------------------------------ sessions

    def _merged_catalog(self) -> dict[str, dict[str, Any]]:
        catalog = self.cli_surface.read_index_catalog()
        return self.desktop_surface.merge_desktop_catalog(catalog)

    @staticmethod
    def _is_ghost(tmeta: dict[str, Any], tid: str, jsonl_map: dict[str, list[Path]]) -> bool:
        # Codex Desktop flags threads as `missing_candidate` when neither rollout JSONL nor state row exists
        return bool(tmeta.get("missing_candidate")) and tid not in jsonl_map and not tmeta.get("in_state_db")

    def probe_session_fingerprints(self) -> dict[str, str]:
        catalog = self._merged_catalog()
        jsonl_map = self.cli_surface.discover_rollout_files()
        sqlite_watermarks = self.desktop_surface.probe_sqlite_thread_watermarks()
        all_ids = set(jsonl_map.keys()) | set(sqlite_watermarks.keys())
        fps: dict[str, str] = {}
        for tid in sorted(all_ids):
            tmeta = catalog.get(tid, {})
            if self._is_ghost(tmeta, tid, jsonl_map):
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

    def _load_many(self, ids: set[str] | None) -> dict[str, IRSession]:
        catalog = self._merged_catalog()
        jsonl_map = self.cli_surface.discover_rollout_files()
        sqlite_ids = self.desktop_surface.discover_sqlite_thread_ids()
        candidates = (set(jsonl_map.keys()) | sqlite_ids) if ids is None else ids
        out: dict[str, IRSession] = {}
        for tid in sorted(candidates):
            if tid not in jsonl_map and tid not in sqlite_ids:
                continue
            if ids is None and self._is_ghost(catalog.get(tid, {}), tid, jsonl_map):
                continue
            try:
                sess = self._load_one(tid, catalog=catalog, jsonl_map=jsonl_map, sqlite_ids=sqlite_ids)
            except Exception as exc:
                log_event(
                    _logger,
                    logging.WARNING,
                    f"跳过解析异常的 Codex 会话 {tid}: {exc}",
                    event="adapter.session_parse_skipped",
                    vendor=self.vendor,
                    context={"session_id": tid, "error": str(exc)},
                )
                continue
            if sess and sess.event_count > 0:
                out[sess.id] = sess
        return out

    def load_all_sessions(self) -> list[IRSession]:
        out = list(self._load_many(None).values())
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
        return self._load_many(set(session_ids)) if session_ids else {}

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

    # ------------------------------------------------------------------ migration hooks

    def default_migration_home(self) -> Path:
        return self.home

    def _prepare_migration(self, source: IRSession, request: MigrationRequest, target_home: Path) -> PreparedCodexMigration:
        target_id = generate_uuid7(int(time.time() * 1000))
        target_cwd = resolve_codex_target_cwd(source, request, target_id)
        desktop_meta = self.desktop_surface.probe_identity_and_project(target_home, target_cwd)
        return prepare_codex_migration_payload(
            source,
            request,
            target_id=target_id,
            target_cwd=target_cwd,
            desktop_meta=desktop_meta,
            target_home=target_home,
        )

    def _write_primary(self, target_home: Path, prepared: PreparedCodexMigration, request: MigrationRequest) -> Path:
        # Rollout JSONL is the backing store referenced by both CLI and Desktop
        return self.cli_surface.write_rollout_file(target_home, prepared)

    def _register_desktop(self, target_home: Path, primary_path: Path, prepared: PreparedCodexMigration) -> None:
        self.desktop_surface.register_thread(target_home, primary_path, prepared)

    def _register_cli(self, target_home: Path, primary_path: Path, prepared: PreparedCodexMigration) -> None:
        self.cli_surface.append_cli_index(target_home, prepared)

    # ------------------------------------------------------------------ integration hooks

    def watch_specs(self) -> list[WatchSpec]:
        return [WatchSpec(self.home)]

    def _classify(self, change: FsChange, spec: WatchSpec) -> list[SyncTask]:
        head, rel, name = change.head, change.rel_low, change.name_low
        if head in _SKIP_DIRS:
            return []
        if head in ("sessions", "archived_sessions") and name.endswith(".jsonl"):
            uuids = ROLLOUT_UUID_RE.findall(change.path.stem)
            return self._session_task(uuids[-1]) if uuids else self._catalog_task()
        if (
            rel == "session_index.jsonl"
            or name.startswith("state_5.sqlite")
            or name.startswith("thread_history_1.sqlite")
            or name.startswith("codex.db")
        ):
            return self._catalog_task()
        if rel == "agents.md":
            return self._config_tasks(_C.MEMORIES, _C.PREFERENCES)
        if head == "memories" and name.endswith(".md"):
            return self._config_tasks(_C.MEMORIES)
        if head in ("skills", "plugins"):
            return self._config_tasks(_C.EXTENSIONS)
        if rel == "config.toml":
            return self._config_tasks(_C.EXTENSIONS, _C.PREFERENCES)
        return []

    def readable_roots(self) -> list[Path]:
        return [self.home]

    def resume_command(self, session_id: str, cwd: Path, title: str = "") -> str:
        return self.platform.cd_and_run(cwd, f"codex resume {session_id}")

    def detected_paths(self) -> dict[str, str]:
        return {"codex_home": str(self.home)}
