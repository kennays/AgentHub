"""Antigravity vendor plugin: composes AntigravityCliSurface, AntigravityDesktopSurface, AntigravityConfigStore and AntigravityToolCodec."""

from __future__ import annotations

import logging
from pathlib import Path
from typing import Any

from app.core.logging_system import get_logger, log_event
from app.infra.platform import OSPlatform
from app.models.ir import IRSession, MigrationRequest, TargetSurface
from app.vendors.antigravity.cli_surface import AntigravityCliSurface
from app.vendors.antigravity.config_store import AntigravityConfigStore
from app.vendors.antigravity.core import (
    TRAJECTORY_SOURCE_CLI,
    TRAJECTORY_SOURCE_DESKTOP,
    PreparedAntigravityMigration,
    prepare_antigravity_migration_payload,
)
from app.vendors.antigravity.desktop_surface import AntigravityDesktopSurface
from app.vendors.antigravity.tool_codec import AntigravityToolCodec
from app.vendors.common import readonly_sqlite_conn
from app.vendors.contract import (
    ConfigCategory,
    FsChange,
    SyncTask,
    VendorDescriptor,
    VendorPlugin,
    WatchSpec,
)
from app.vendors.ids import BuiltinVendor

_logger = get_logger("adapter.antigravity")

_C = ConfigCategory
_SKIP_DIRS = (".git", "node_modules", "__pycache__", "tmp")
_SKIP_AGY_SUBDIRS = ("browser_recordings", "code_tracker", "implicit")
_BRAIN_MEDIA_SUFFIXES = (".md", ".png", ".jpg", ".jpeg", ".webp")


class AntigravityAdapter(VendorPlugin):
    """Antigravity (Desktop & CLI) plugin."""

    descriptor = VendorDescriptor(
        id=BuiltinVendor.ANTIGRAVITY.value,
        display_name="Antigravity",
        short_name="Antigravity",
        accent_color="#818cf8",
        instructions_file="GEMINI.md",
    )

    def __init__(self, gemini_home: Path | None = None, platform_adapter: OSPlatform | None = None) -> None:
        super().__init__(platform_adapter)
        self.gemini_home = (gemini_home or (self.platform.home() / ".gemini")).expanduser()
        desktop_dir = self.gemini_home / "antigravity"
        cli_dir = self.gemini_home / "antigravity-cli"
        self.agy_home = desktop_dir if desktop_dir.exists() or not cli_dir.exists() else cli_dir
        self.config_home = self.gemini_home / "config"

        self.cli_surface = AntigravityCliSurface(self.agy_home)
        self.desktop_surface = AntigravityDesktopSurface(self.agy_home, self.config_home)
        self.config = AntigravityConfigStore(self.gemini_home, self.config_home)
        self.tool_codec = AntigravityToolCodec()

    # ------------------------------------------------------------------ sessions

    def _discover_conversation_ids(self) -> list[str]:
        ids = self.desktop_surface.discover_brain_conversation_ids() | self.cli_surface.discover_db_conversation_ids()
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
                return {str(r[0]): f"{r[1]}:{r[2]}:{r[3]}" for r in rows if r[0]}
        except Exception:
            return {}

    def _conversation_fingerprint(self, cid: str, summary_marks: dict[str, str]) -> str:
        brain_logs = self.agy_home / "brain" / cid / ".system_generated" / "logs"
        tf_sig = self._stat_sig(brain_logs / "transcript_full.jsonl")
        t_sig = self._stat_sig(brain_logs / "transcript.jsonl")
        pb_sig = self._stat_sig(self.agy_home / "annotations" / f"{cid}.pbtxt")
        db_sig = self._stat_sig(self.agy_home / "conversations" / f"{cid}.db")
        wal_sig = self._stat_sig(self.agy_home / "conversations" / f"{cid}.db-wal")
        sum_sig = summary_marks.get(cid, "-")
        return f"tf={tf_sig}|t={t_sig}|pb={pb_sig}|db={db_sig}|wal={wal_sig}|s={sum_sig}"

    def probe_session_fingerprints(self) -> dict[str, str]:
        summary_marks = self._probe_summary_db_watermarks()
        return {cid: self._conversation_fingerprint(cid, summary_marks) for cid in self._discover_conversation_ids()}

    def probe_session_fingerprint(self, session_id: str) -> str:
        """Single-conversation probe: stats only this conversation's files (no directory scan)."""
        if session_id not in self._discover_conversation_ids():
            return ""
        return self._conversation_fingerprint(session_id, self._probe_summary_db_watermarks())

    def _load_one(self, conv_id: str, *, known_projects: list[str]) -> IRSession | None:
        sess = self.desktop_surface.parse_conversation(conv_id, known_projects=known_projects)
        if sess is not None:
            return sess
        return self.cli_surface.parse_conversation_db(conv_id)

    def _load_many(self, ids: list[str]) -> dict[str, IRSession]:
        known_projects = self.desktop_surface.known_project_paths()
        out: dict[str, IRSession] = {}
        for cid in ids:
            try:
                sess = self._load_one(cid, known_projects=known_projects)
            except Exception as exc:
                log_event(
                    _logger,
                    logging.WARNING,
                    f"跳过解析异常的 Antigravity 会话 {cid}: {exc}",
                    event="adapter.session_parse_skipped",
                    vendor=self.vendor,
                    context={"session_id": cid, "error": str(exc)},
                )
                continue
            if sess and sess.event_count > 0:
                out[sess.id] = sess
        return out

    def load_all_sessions(self) -> list[IRSession]:
        sessions = list(self._load_many(self._discover_conversation_ids()).values())
        sessions.sort(key=lambda s: s.updated_at or s.created_at or "", reverse=True)
        return sessions

    def load_session(self, session_id: str) -> IRSession | None:
        return self._load_one(session_id, known_projects=self.desktop_surface.known_project_paths())

    def load_sessions_by_ids(self, session_ids: set[str]) -> dict[str, IRSession]:
        return self._load_many(sorted(session_ids)) if session_ids else {}

    # ------------------------------------------------------------------ migration hooks

    def default_migration_home(self) -> Path:
        return self.agy_home

    def _prepare_migration(
        self, source: IRSession, request: MigrationRequest, target_home: Path
    ) -> PreparedAntigravityMigration:
        is_default_home = target_home == self.agy_home.expanduser().resolve()
        cfg_home = self.config_home if is_default_home else (target_home.parent / "config")
        return prepare_antigravity_migration_payload(
            source,
            request,
            target_agy_home=target_home,
            config_home=cfg_home,
        )

    def _write_primary(self, target_home: Path, prepared: PreparedAntigravityMigration, request: MigrationRequest) -> Path:
        traj_src = TRAJECTORY_SOURCE_CLI if request.target_surface == TargetSurface.CLI else TRAJECTORY_SOURCE_DESKTOP
        return self.cli_surface.write_conversation_db(target_home, prepared, trajectory_source=traj_src)

    def _register_desktop(self, target_home: Path, primary_path: Path, prepared: PreparedAntigravityMigration) -> None:
        self.desktop_surface.write_desktop_sidecars_and_index(target_home, prepared)

    # CLI reads the conversation DB directly: nothing extra to register.

    def _migrated_event_count(self, prepared: PreparedAntigravityMigration) -> int:
        return len(prepared.db_rows)

    def _migration_log_context(self, prepared: PreparedAntigravityMigration) -> dict[str, Any]:
        return {"project_id": prepared.project_id}

    # ------------------------------------------------------------------ integration hooks

    def watch_specs(self) -> list[WatchSpec]:
        return [WatchSpec(self.gemini_home)]

    def _classify(self, change: FsChange, spec: WatchSpec) -> list[SyncTask]:
        head, rel, name = change.head, change.rel_low, change.name_low
        parts, parts_low = change.parts, change.parts_low
        if head in _SKIP_DIRS:
            return []
        if rel == "gemini.md":
            return self._config_tasks(_C.MEMORIES, _C.PREFERENCES)
        if head == "config":
            sub = parts_low[1] if len(parts_low) >= 2 else ""
            if sub == "rules" and name.endswith(".md"):
                return self._config_tasks(_C.MEMORIES)
            if sub in ("skills", "plugins"):
                return self._config_tasks(_C.EXTENSIONS)
            if name.startswith("mcp") and name.endswith(".json"):
                return self._config_tasks(_C.EXTENSIONS)
            if name == "settings.json":
                return self._config_tasks(_C.PREFERENCES)
            return []
        if head in ("antigravity", "antigravity-cli") and len(parts) >= 2:
            sub = parts_low[1]
            if sub in _SKIP_AGY_SUBDIRS:
                return []
            if sub == "mcp_config.json":
                return self._config_tasks(_C.EXTENSIONS)
            if sub.startswith("user_settings.pb"):
                return self._config_tasks(_C.PREFERENCES)
            if sub.startswith("conversation_summaries.db") or sub == "agyhub_summaries_proto.pb":
                return self._catalog_task()
            if sub == "conversations" and len(parts) >= 3:
                raw_name = parts[2]
                for ext in (".db-wal", ".db"):
                    if raw_name.lower().endswith(ext) and raw_name[: -len(ext)]:
                        return self._session_task(raw_name[: -len(ext)])
            if sub == "annotations" and len(parts) >= 3 and name.endswith(".pbtxt"):
                return self._session_task(Path(parts[2]).stem)
            if sub == "brain" and len(parts) >= 3:
                if (
                    len(parts) == 3
                    or name in ("transcript.jsonl", "transcript_full.jsonl")
                    or name.endswith(_BRAIN_MEDIA_SUFFIXES)
                ):
                    return self._session_task(parts[2])
        return []

    def readable_roots(self) -> list[Path]:
        return [self.gemini_home]

    def resume_command(self, session_id: str, cwd: Path, title: str = "") -> str:
        hint = f'或在 Antigravity 桌面端打开 "{title}"' if title else "或在 Antigravity 桌面端打开该会话"
        return f"agy --conversation {session_id}{self.platform.comment(hint)}"

    def detected_paths(self) -> dict[str, str]:
        return {"gemini_home": str(self.gemini_home), "antigravity_home": str(self.agy_home)}
