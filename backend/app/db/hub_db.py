"""SQLite FTS5 central index & cache with multi-device / cloud-sync schema reservations."""

from __future__ import annotations

import hashlib
import json
import sqlite3
import threading
from pathlib import Path
from typing import Any

from app.models.ir import EventKind, IRSession, IRSessionSummary, Vendor
from app.services.media_store import MediaAssetStore


class HubDatabase:
    def __init__(self, db_path: Path, *, device_id: str = "local", media_dir: Path | None = None) -> None:
        self.db_path = db_path
        self.device_id = device_id
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self.media_store = MediaAssetStore(media_dir or (self.db_path.parent / "media"))
        self._lock = threading.Lock()
        self._init_schema()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(str(self.db_path), timeout=10.0)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA synchronous=NORMAL")
        return conn

    def _init_schema(self) -> None:
        with self._lock, self._connect() as conn:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS sessions (
                    key TEXT PRIMARY KEY,
                    id TEXT NOT NULL,
                    vendor TEXT NOT NULL,
                    title TEXT NOT NULL,
                    project_path TEXT NOT NULL DEFAULT '',
                    project_name TEXT NOT NULL DEFAULT '',
                    git_branch TEXT NOT NULL DEFAULT '',
                    model TEXT NOT NULL DEFAULT '',
                    created_at TEXT,
                    updated_at TEXT,
                    event_count INTEGER NOT NULL DEFAULT 0,
                    message_count INTEGER NOT NULL DEFAULT 0,
                    tool_call_count INTEGER NOT NULL DEFAULT 0,
                    thinking_count INTEGER NOT NULL DEFAULT 0,
                    compaction_count INTEGER NOT NULL DEFAULT 0,
                    extension_count INTEGER NOT NULL DEFAULT 0,
                    has_media INTEGER NOT NULL DEFAULT 0,
                    is_subagent INTEGER NOT NULL DEFAULT 0,
                    parent_session_id TEXT,
                    source_path TEXT NOT NULL DEFAULT '',
                    storage_channel TEXT NOT NULL DEFAULT '',
                    snippet TEXT NOT NULL DEFAULT '',
                    device_id TEXT NOT NULL DEFAULT '',
                    sync_revision INTEGER NOT NULL DEFAULT 0,
                    content_hash TEXT NOT NULL DEFAULT '',
                    synced_at TEXT,
                    tombstone INTEGER NOT NULL DEFAULT 0,
                    summary_json TEXT NOT NULL,
                    full_json TEXT
                );

                CREATE INDEX IF NOT EXISTS idx_sessions_vendor ON sessions(vendor);
                CREATE INDEX IF NOT EXISTS idx_sessions_updated ON sessions(updated_at DESC);

                CREATE VIRTUAL TABLE IF NOT EXISTS sessions_fts USING fts5(
                    key UNINDEXED,
                    vendor UNINDEXED,
                    title,
                    project_path,
                    messages_text,
                    thinking_text,
                    tools_text,
                    tokenize = 'unicode61'
                );

                CREATE TABLE IF NOT EXISTS migration_history (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    created_at TEXT NOT NULL,
                    device_id TEXT NOT NULL DEFAULT '',
                    source_vendor TEXT NOT NULL,
                    source_session_id TEXT NOT NULL,
                    target_vendor TEXT NOT NULL,
                    target_session_id TEXT NOT NULL,
                    target_path TEXT NOT NULL,
                    resume_command TEXT NOT NULL,
                    result_json TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS workspace_path_mappings (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    label TEXT NOT NULL DEFAULT '',
                    remote_prefix TEXT NOT NULL,
                    local_prefix TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS media_assets (
                    asset_id TEXT PRIMARY KEY,
                    media_type TEXT NOT NULL,
                    ext TEXT NOT NULL,
                    size_bytes INTEGER NOT NULL DEFAULT 0,
                    original_filename TEXT NOT NULL DEFAULT '',
                    local_rel_path TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    device_id TEXT NOT NULL DEFAULT '',
                    cloud_object_key TEXT NOT NULL DEFAULT '',
                    sync_status TEXT NOT NULL DEFAULT 'local_only',
                    synced_at TEXT
                );
                CREATE INDEX IF NOT EXISTS idx_media_sync_status ON media_assets(sync_status);
                """
            )
            # Forward-migrate older local SQLite tables if created before cloud columns existed
            existing_cols = {r[1] for r in conn.execute("PRAGMA table_info('sessions')").fetchall()}
            for col_name, col_ddl in [
                ("extension_count", "INTEGER NOT NULL DEFAULT 0"),
                ("device_id", "TEXT NOT NULL DEFAULT ''"),
                ("sync_revision", "INTEGER NOT NULL DEFAULT 0"),
                ("content_hash", "TEXT NOT NULL DEFAULT ''"),
                ("synced_at", "TEXT"),
                ("tombstone", "INTEGER NOT NULL DEFAULT 0"),
            ]:
                if col_name not in existing_cols:
                    conn.execute(f"ALTER TABLE sessions ADD COLUMN {col_name} {col_ddl}")

            mig_cols = {r[1] for r in conn.execute("PRAGMA table_info('migration_history')").fetchall()}
            if "device_id" not in mig_cols:
                conn.execute("ALTER TABLE migration_history ADD COLUMN device_id TEXT NOT NULL DEFAULT ''")

    def upsert_media_asset(self, meta: dict[str, Any]) -> None:
        with self._lock, self._connect() as conn:
            self._upsert_media_asset_Unlocked(conn, meta)

    def _upsert_media_asset_Unlocked(self, conn: sqlite3.Connection, meta: dict[str, Any]) -> None:
        conn.execute(
            """
            INSERT INTO media_assets(
                asset_id, media_type, ext, size_bytes, original_filename,
                local_rel_path, created_at, device_id, cloud_object_key, sync_status
            ) VALUES (?,?,?,?,?,?,?,?, '', 'local_only')
            ON CONFLICT(asset_id) DO UPDATE SET
                media_type=excluded.media_type,
                size_bytes=excluded.size_bytes,
                local_rel_path=excluded.local_rel_path
            """,
            (
                meta["asset_id"],
                meta["media_type"],
                meta["ext"],
                meta["size_bytes"],
                meta.get("original_filename", ""),
                meta["local_rel_path"],
                meta["created_at"],
                self.device_id,
            ),
        )

    def get_media_asset(self, asset_id: str) -> tuple[Path, str] | None:
        """Resolve `(absolute_file_path, media_type)` for a content-addressed `asset_id`."""
        with self._connect() as conn:
            row = conn.execute(
                "SELECT local_rel_path, media_type FROM media_assets WHERE asset_id = ?",
                (asset_id,),
            ).fetchone()
            if row:
                candidate = self.media_store.media_root / row["local_rel_path"]
                if candidate.is_file():
                    return candidate, str(row["media_type"])
        found = self.media_store.find_asset_file(asset_id)
        if found is not None:
            from app.services.media_store import mime_for_path

            return found, mime_for_path(found)
        return None

    def list_unsynced_media_assets(self, limit: int = 100) -> list[dict[str, Any]]:
        """Query local media assets pending upload to cloud object storage."""
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT * FROM media_assets WHERE sync_status != 'synced' ORDER BY created_at ASC LIMIT ?",
                (limit,),
            ).fetchall()
            return [dict(r) for r in rows]

    def vacuum(self) -> None:
        """Compact SQLite file pages (reclaims space from legacy inline-base64 rows)."""
        with self._lock:
            conn = sqlite3.connect(str(self.db_path), timeout=30.0)
            try:
                conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
                conn.execute("VACUUM")
            finally:
                conn.close()

    def upsert_session(self, session: IRSession) -> None:
        pending_assets: list[dict[str, Any]] = []
        self.media_store.ingest_session(session, on_registered=pending_assets.append)

        key = f"{session.vendor.value}:{session.id}"
        session.device_id = session.device_id or self.device_id
        full_json = session.model_dump_json()
        chash = hashlib.sha256(full_json.encode("utf-8")).hexdigest()[:16]
        session.content_hash = chash

        summary = IRSessionSummary(
            **session.model_dump(
                exclude={"cli_version", "token_usage", "subagent_ids", "artifacts", "events", "extra_fields"}
            )
        )
        msgs_txt = "\n".join(e.text for e in session.events if e.kind in (EventKind.MESSAGE, EventKind.EXTENSION) and e.text)
        think_txt = "\n".join(e.text for e in session.events if e.kind == EventKind.THINKING and e.text)
        tools_txt = "\n".join(
            f"{e.tool_name or ''} {json.dumps(e.tool_input, ensure_ascii=False) if e.tool_input else ''} {e.text or ''}"
            for e in session.events
            if e.kind in (EventKind.TOOL_CALL, EventKind.TOOL_RESULT)
        )

        with self._lock, self._connect() as conn:
            for asset_meta in pending_assets:
                self._upsert_media_asset_Unlocked(conn, asset_meta)
            prev = conn.execute("SELECT content_hash, sync_revision FROM sessions WHERE key = ?", (key,)).fetchone()
            rev = int(prev["sync_revision"]) if (prev and prev["content_hash"] == chash) else (int(prev["sync_revision"]) + 1 if prev else 1)
            session.sync_revision = rev
            summary.sync_revision = rev

            conn.execute(
                """
                INSERT INTO sessions(
                    key, id, vendor, title, project_path, project_name, git_branch, model,
                    created_at, updated_at, event_count, message_count, tool_call_count,
                    thinking_count, compaction_count, extension_count, has_media, is_subagent,
                    parent_session_id, source_path, storage_channel, snippet,
                    device_id, sync_revision, content_hash, tombstone, summary_json, full_json
                ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,0,?,?)
                ON CONFLICT(key) DO UPDATE SET
                    title=excluded.title,
                    project_path=excluded.project_path,
                    project_name=excluded.project_name,
                    git_branch=excluded.git_branch,
                    model=excluded.model,
                    created_at=excluded.created_at,
                    updated_at=excluded.updated_at,
                    event_count=excluded.event_count,
                    message_count=excluded.message_count,
                    tool_call_count=excluded.tool_call_count,
                    thinking_count=excluded.thinking_count,
                    compaction_count=excluded.compaction_count,
                    extension_count=excluded.extension_count,
                    has_media=excluded.has_media,
                    is_subagent=excluded.is_subagent,
                    parent_session_id=excluded.parent_session_id,
                    source_path=excluded.source_path,
                    storage_channel=excluded.storage_channel,
                    snippet=excluded.snippet,
                    device_id=excluded.device_id,
                    sync_revision=excluded.sync_revision,
                    content_hash=excluded.content_hash,
                    tombstone=0,
                    summary_json=excluded.summary_json,
                    full_json=excluded.full_json
                """,
                (
                    key,
                    session.id,
                    session.vendor.value,
                    session.title,
                    session.project_path,
                    session.project_name,
                    session.git_branch,
                    session.model,
                    session.created_at,
                    session.updated_at,
                    session.event_count,
                    session.message_count,
                    session.tool_call_count,
                    session.thinking_count,
                    session.compaction_count,
                    session.extension_count,
                    1 if session.has_media else 0,
                    1 if session.is_subagent else 0,
                    session.parent_session_id,
                    session.source_path,
                    session.storage_channel,
                    session.snippet,
                    session.device_id,
                    rev,
                    chash,
                    summary.model_dump_json(),
                    session.model_dump_json(),
                ),
            )
            conn.execute("DELETE FROM sessions_fts WHERE key = ?", (key,))
            conn.execute(
                "INSERT INTO sessions_fts(key, vendor, title, project_path, messages_text, thinking_text, tools_text) "
                "VALUES (?,?,?,?,?,?,?)",
                (key, session.vendor.value, session.title, session.project_path, msgs_txt, think_txt, tools_txt),
            )

    def query_sessions(
        self,
        *,
        vendor: str | None = None,
        project: str | None = None,
        search: str | None = None,
        include_subagents: bool = False,
    ) -> list[IRSessionSummary]:
        with self._connect() as conn:
            if search and search.strip():
                q = search.strip()
                fts_escaped = '"' + q.replace('"', '""') + '"'
                like_pat = f"%{q}%"
                sql = """
                    SELECT DISTINCT s.summary_json, s.updated_at
                    FROM sessions s
                    LEFT JOIN sessions_fts f ON s.key = f.key
                    WHERE s.tombstone = 0 AND (
                        s.key IN (SELECT key FROM sessions_fts WHERE sessions_fts MATCH ?)
                        OR s.title LIKE ?
                        OR s.project_path LIKE ?
                        OR f.messages_text LIKE ?
                        OR f.thinking_text LIKE ?
                        OR f.tools_text LIKE ?
                    )
                """
                params: list[Any] = [fts_escaped, like_pat, like_pat, like_pat, like_pat, like_pat]
                if vendor and vendor != "all":
                    sql += " AND s.vendor = ?"
                    params.append(vendor)
                if project:
                    sql += " AND s.project_name = ?"
                    params.append(project)
                if not include_subagents:
                    sql += " AND s.is_subagent = 0"
                sql += " ORDER BY s.updated_at DESC"
                rows = conn.execute(sql, params).fetchall()
            else:
                sql = "SELECT summary_json FROM sessions WHERE tombstone = 0"
                params = []
                if vendor and vendor != "all":
                    sql += " AND vendor = ?"
                    params.append(vendor)
                if project:
                    sql += " AND project_name = ?"
                    params.append(project)
                if not include_subagents:
                    sql += " AND is_subagent = 0"
                sql += " ORDER BY updated_at DESC"
                rows = conn.execute(sql, params).fetchall()

            return [IRSessionSummary.model_validate_json(r["summary_json"]) for r in rows]

    def get_cached_session(self, vendor: Vendor, session_id: str) -> IRSession | None:
        key = f"{vendor.value}:{session_id}"
        with self._connect() as conn:
            row = conn.execute("SELECT full_json FROM sessions WHERE key = ? AND tombstone = 0", (key,)).fetchone()
            if row and row["full_json"]:
                return IRSession.model_validate_json(row["full_json"])
        return None

    def record_migration(self, created_at: str, result_dict: dict[str, Any]) -> None:
        with self._lock, self._connect() as conn:
            conn.execute(
                """
                INSERT INTO migration_history(
                    created_at, device_id, source_vendor, source_session_id,
                    target_vendor, target_session_id, target_path,
                    resume_command, result_json
                ) VALUES (?,?,?,?,?,?,?,?,?)
                """,
                (
                    created_at,
                    self.device_id,
                    result_dict["source_vendor"],
                    result_dict["source_session_id"],
                    result_dict["target_vendor"],
                    result_dict["target_session_id"],
                    result_dict["target_path"],
                    result_dict["resume_command"],
                    json.dumps(result_dict, ensure_ascii=False),
                ),
            )

    def list_migrations(self, limit: int = 50) -> list[dict[str, Any]]:
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT created_at, device_id, result_json FROM migration_history ORDER BY id DESC LIMIT ?",
                (limit,),
            ).fetchall()
            out: list[dict[str, Any]] = []
            for r in rows:
                d = json.loads(r["result_json"])
                d["created_at"] = r["created_at"]
                d["device_id"] = r["device_id"]
                out.append(d)
            return out

    def list_path_mappings(self) -> list[dict[str, Any]]:
        with self._connect() as conn:
            rows = conn.execute("SELECT id, label, remote_prefix, local_prefix FROM workspace_path_mappings ORDER BY id").fetchall()
            return [dict(r) for r in rows]

    def save_path_mappings(self, mappings: list[dict[str, str]]) -> list[dict[str, Any]]:
        with self._lock, self._connect() as conn:
            conn.execute("DELETE FROM workspace_path_mappings")
            for m in mappings:
                if m.get("remote_prefix") and m.get("local_prefix"):
                    conn.execute(
                        "INSERT INTO workspace_path_mappings(label, remote_prefix, local_prefix) VALUES (?,?,?)",
                        (m.get("label", ""), m["remote_prefix"], m["local_prefix"]),
                    )
        return self.list_path_mappings()
