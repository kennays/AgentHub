"""SQLite FTS5 central index & cache with multi-device / cloud-sync schema reservations."""

from __future__ import annotations

import hashlib
import json
import sqlite3
import threading
from pathlib import Path
from typing import Any

from app.adapters.common import utc_now_iso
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
                    source_deleted INTEGER NOT NULL DEFAULT 0,
                    source_deleted_at TEXT,
                    tombstone INTEGER NOT NULL DEFAULT 0,
                    source_fingerprint TEXT NOT NULL DEFAULT '',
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

                CREATE TABLE IF NOT EXISTS source_fingerprints (
                    vendor TEXT NOT NULL,
                    session_id TEXT NOT NULL,
                    fingerprint TEXT NOT NULL,
                    is_empty INTEGER NOT NULL DEFAULT 0,
                    PRIMARY KEY (vendor, session_id)
                );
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
                ("source_deleted", "INTEGER NOT NULL DEFAULT 0"),
                ("source_deleted_at", "TEXT"),
                ("tombstone", "INTEGER NOT NULL DEFAULT 0"),
                ("source_fingerprint", "TEXT NOT NULL DEFAULT ''"),
            ]:
                if col_name not in existing_cols:
                    conn.execute(f"ALTER TABLE sessions ADD COLUMN {col_name} {col_ddl}")
            conn.execute("CREATE INDEX IF NOT EXISTS idx_sessions_lifecycle ON sessions(tombstone, source_deleted)")

            mig_cols = {r[1] for r in conn.execute("PRAGMA table_info('migration_history')").fetchall()}
            if "device_id" not in mig_cols:
                conn.execute("ALTER TABLE migration_history ADD COLUMN device_id TEXT NOT NULL DEFAULT ''")

            # Backfill persistent source_fingerprints from existing sessions rows on upgrade
            conn.execute(
                """
                INSERT OR IGNORE INTO source_fingerprints(vendor, session_id, fingerprint, is_empty)
                SELECT vendor, id, source_fingerprint, 0
                FROM sessions
                WHERE tombstone = 0 AND source_deleted = 0 AND source_fingerprint != ''
                """
            )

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

    def has_any_cached_sessions(self) -> bool:
        """Fast O(1) check whether local SQLite cache already holds active indexed sessions."""
        with self._connect() as conn:
            row = conn.execute(
                "SELECT 1 FROM sessions WHERE tombstone = 0 AND source_deleted = 0 LIMIT 1"
            ).fetchone()
            return row is not None

    def get_session_overview_aggregates(self) -> dict[str, Any]:
        """Sub-millisecond SQL GROUP BY aggregation for `/api/overview` (zero JSON deserialization)."""
        by_vendor: dict[str, int] = {"codex": 0, "claude": 0, "antigravity": 0}
        projects: set[str] = set()
        total = 0
        with self._connect() as conn:
            rows = conn.execute(
                """
                SELECT vendor, project_name, COUNT(*) AS cnt
                FROM sessions
                WHERE tombstone = 0 AND source_deleted = 0 AND is_subagent = 0
                GROUP BY vendor, project_name
                """
            ).fetchall()
            for r in rows:
                v_str = str(r["vendor"])
                c_val = int(r["cnt"])
                by_vendor[v_str] = by_vendor.get(v_str, 0) + c_val
                total += c_val
                pname = str(r["project_name"] or "")
                if pname and pname != "未绑定目录":
                    projects.add(pname)

            rec_row = conn.execute(
                "SELECT COUNT(*) FROM sessions WHERE tombstone = 0 AND source_deleted = 1"
            ).fetchone()
            recycle_cnt = int(rec_row[0]) if rec_row else 0

        return {
            "total_sessions": total,
            "sessions_by_vendor": by_vendor,
            "recycle_bin_count": recycle_cnt,
            "projects": sorted(projects),
        }

    def get_known_fingerprints(self, vendor: Vendor) -> tuple[dict[str, str], set[str]]:
        """Return `(fingerprint_map, empty_session_ids)` persisted across app restarts."""
        fp_map = self.get_active_fingerprints(vendor)
        empty_ids: set[str] = set()
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT session_id, fingerprint, is_empty FROM source_fingerprints WHERE vendor = ?",
                (vendor.value,),
            ).fetchall()
            for r in rows:
                sid = str(r["session_id"])
                fp = str(r["fingerprint"])
                if int(r["is_empty"] or 0) == 1:
                    empty_ids.add(sid)
                    fp_map[sid] = fp
                elif sid not in fp_map and fp:
                    # Do not treat a missing/purged session row as cached active unless present in active_fingerprints
                    pass
        return fp_map, empty_ids

    def save_known_fingerprints(
        self,
        vendor: Vendor,
        entries: list[tuple[str, str, bool]],
        *,
        prune_live_ids: set[str] | None = None,
    ) -> None:
        """Persist file fingerprints (including 0-event empty/meta files) so warm startups skip them in O(1)."""
        with self._lock, self._connect() as conn:
            if entries:
                conn.executemany(
                    """
                    INSERT INTO source_fingerprints(vendor, session_id, fingerprint, is_empty)
                    VALUES (?,?,?,?)
                    ON CONFLICT(vendor, session_id) DO UPDATE SET
                        fingerprint=excluded.fingerprint,
                        is_empty=excluded.is_empty
                    """,
                    [(vendor.value, sid, fp, 1 if is_emp else 0) for sid, fp, is_emp in entries if fp],
                )
            if prune_live_ids is not None:
                existing = {
                    str(r[0])
                    for r in conn.execute(
                        "SELECT session_id FROM source_fingerprints WHERE vendor = ?",
                        (vendor.value,),
                    ).fetchall()
                }
                stale = existing - prune_live_ids
                if stale:
                    conn.executemany(
                        "DELETE FROM source_fingerprints WHERE vendor = ? AND session_id = ?",
                        [(vendor.value, sid) for sid in stale],
                    )

    def get_active_fingerprints(self, vendor: Vendor) -> dict[str, str]:
        """Return `{session_id: source_fingerprint}` for active local sessions that already have cached full_json."""
        with self._connect() as conn:
            rows = conn.execute(
                """
                SELECT id, source_fingerprint
                FROM sessions
                WHERE vendor = ?
                  AND tombstone = 0
                  AND source_deleted = 0
                  AND source_fingerprint != ''
                  AND full_json IS NOT NULL
                  AND (device_id = ? OR device_id = '')
                """,
                (vendor.value, self.device_id),
            ).fetchall()
            return {str(r["id"]): str(r["source_fingerprint"]) for r in rows}

    def upsert_session(self, session: IRSession, *, source_fingerprint: str = "") -> tuple[IRSessionSummary, bool]:
        pending_assets: list[dict[str, Any]] = []
        self.media_store.ingest_session(session, on_registered=pending_assets.append)

        key = f"{session.vendor.value}:{session.id}"
        session.device_id = session.device_id or self.device_id
        # Session was just observed live on source platform -> ensure active status
        session.is_source_deleted = False
        session.source_deleted_at = None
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
            prev = conn.execute(
                "SELECT content_hash, sync_revision, source_deleted, tombstone, source_fingerprint FROM sessions WHERE key = ?",
                (key,),
            ).fetchone()
            was_inactive = bool(prev and (prev["source_deleted"] or prev["tombstone"]))
            is_unchanged = bool(prev and prev["content_hash"] == chash and not was_inactive)
            rev = (
                int(prev["sync_revision"])
                if is_unchanged
                else (int(prev["sync_revision"]) + 1 if prev else 1)
            )
            session.sync_revision = rev
            summary.sync_revision = rev
            effective_fp = source_fingerprint or (str(prev["source_fingerprint"]) if prev else "")

            if is_unchanged:
                if source_fingerprint and str(prev["source_fingerprint"] or "") != source_fingerprint:
                    conn.execute(
                        "UPDATE sessions SET source_fingerprint = ? WHERE key = ?",
                        (source_fingerprint, key),
                    )
                    conn.execute(
                        """
                        INSERT INTO source_fingerprints(vendor, session_id, fingerprint, is_empty)
                        VALUES (?,?,?,0)
                        ON CONFLICT(vendor, session_id) DO UPDATE SET fingerprint=excluded.fingerprint, is_empty=0
                        """,
                        (session.vendor.value, session.id, source_fingerprint),
                    )
                return summary, False

            conn.execute(
                """
                INSERT INTO sessions(
                    key, id, vendor, title, project_path, project_name, git_branch, model,
                    created_at, updated_at, event_count, message_count, tool_call_count,
                    thinking_count, compaction_count, extension_count, has_media, is_subagent,
                    parent_session_id, source_path, storage_channel, snippet,
                    device_id, sync_revision, content_hash, source_deleted, source_deleted_at,
                    tombstone, source_fingerprint, summary_json, full_json
                ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,0,NULL,0,?,?,?)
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
                    source_deleted=0,
                    source_deleted_at=NULL,
                    tombstone=0,
                    source_fingerprint=excluded.source_fingerprint,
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
                    effective_fp,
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
            if effective_fp:
                conn.execute(
                    """
                    INSERT INTO source_fingerprints(vendor, session_id, fingerprint, is_empty)
                    VALUES (?,?,?,0)
                    ON CONFLICT(vendor, session_id) DO UPDATE SET fingerprint=excluded.fingerprint, is_empty=0
                    """,
                    (session.vendor.value, session.id, effective_fp),
                )
            return summary, True

    def _mark_row_recycled_Unlocked(
        self,
        conn: sqlite3.Connection,
        row: sqlite3.Row,
        deleted_at: str,
    ) -> IRSessionSummary | None:
        next_rev = int(row["sync_revision"] or 0) + 1
        updated_summary = row["summary_json"]
        updated_full = row["full_json"]
        parsed_summary: IRSessionSummary | None = None
        try:
            s_obj = json.loads(updated_summary)
            s_obj["is_source_deleted"] = True
            s_obj["source_deleted_at"] = deleted_at
            s_obj["sync_revision"] = next_rev
            updated_summary = json.dumps(s_obj, ensure_ascii=False)
            parsed_summary = IRSessionSummary.model_validate(s_obj)
        except Exception:
            pass
        if updated_full:
            try:
                f_obj = json.loads(updated_full)
                f_obj["is_source_deleted"] = True
                f_obj["source_deleted_at"] = deleted_at
                f_obj["sync_revision"] = next_rev
                updated_full = json.dumps(f_obj, ensure_ascii=False)
            except Exception:
                pass

        conn.execute(
            """
            UPDATE sessions
            SET source_deleted = 1,
                source_deleted_at = ?,
                sync_revision = ?,
                source_fingerprint = '',
                summary_json = ?,
                full_json = ?
            WHERE key = ?
            """,
            (deleted_at, next_rev, updated_summary, updated_full, row["key"]),
        )
        v_prefix = str(row["key"]).split(":", 1)[0]
        conn.execute(
            "DELETE FROM source_fingerprints WHERE vendor = ? AND session_id = ?",
            (v_prefix, str(row["id"])),
        )
        return parsed_summary

    def recycle_single_session(self, vendor: Vendor, session_id: str) -> IRSessionSummary | None:
        """Move a single local active session into the Recycle Bin when its source file disappears."""
        key = f"{vendor.value}:{session_id}"
        deleted_at = utc_now_iso()
        with self._lock, self._connect() as conn:
            row = conn.execute(
                """
                SELECT key, id, sync_revision, summary_json, full_json
                FROM sessions
                WHERE key = ?
                  AND tombstone = 0
                  AND source_deleted = 0
                  AND (device_id = ? OR device_id = '')
                """,
                (key, self.device_id),
            ).fetchone()
            if not row:
                return None
            return self._mark_row_recycled_Unlocked(conn, row, deleted_at)

    def reconcile_vendor_sessions_detailed(self, vendor: Vendor, live_session_ids: set[str]) -> list[IRSessionSummary]:
        """Move local sessions missing from the vendor's live scan into the Recycle Bin and return recycled summaries."""
        deleted_at = utc_now_iso()
        recycled: list[IRSessionSummary] = []
        with self._lock, self._connect() as conn:
            rows = conn.execute(
                """
                SELECT key, id, sync_revision, summary_json, full_json
                FROM sessions
                WHERE vendor = ?
                  AND tombstone = 0
                  AND source_deleted = 0
                  AND (device_id = ? OR device_id = '')
                """,
                (vendor.value, self.device_id),
            ).fetchall()

            for r in rows:
                if r["id"] in live_session_ids:
                    continue
                summary = self._mark_row_recycled_Unlocked(conn, r, deleted_at)
                if summary is not None:
                    recycled.append(summary)
        return recycled

    def reconcile_vendor_sessions(self, vendor: Vendor, live_session_ids: set[str]) -> int:
        """Move local sessions missing from the vendor's live scan into the Recycle Bin (`source_deleted=1`).

        Multi-device / Cloud Sync safety guard:
        Strictly scopes reconciliation to rows belonging to `self.device_id` (or legacy empty `device_id`),
        never touching sessions synced from other computers (`device_id != self.device_id`).
        """
        return len(self.reconcile_vendor_sessions_detailed(vendor, live_session_ids))

    def count_recycle_bin_sessions(self, *, vendor: str | None = None) -> int:
        with self._connect() as conn:
            if vendor and vendor != "all":
                row = conn.execute(
                    "SELECT COUNT(*) FROM sessions WHERE tombstone = 0 AND source_deleted = 1 AND vendor = ?",
                    (vendor,),
                ).fetchone()
            else:
                row = conn.execute(
                    "SELECT COUNT(*) FROM sessions WHERE tombstone = 0 AND source_deleted = 1"
                ).fetchone()
            return int(row[0]) if row else 0

    @staticmethod
    def _extract_asset_ids_from_full_json(full_json: str | None) -> set[str]:
        if not full_json:
            return set()
        out: set[str] = set()
        try:
            doc = json.loads(full_json)
            for ev in doc.get("events") or []:
                for mb in ev.get("media") or []:
                    aid = mb.get("asset_id")
                    if isinstance(aid, str) and aid:
                        out.add(aid)
        except Exception:
            pass
        return out

    def _gc_unreferenced_media_Unlocked(
        self,
        conn: sqlite3.Connection,
        candidate_asset_ids: set[str] | None = None,
    ) -> tuple[int, int]:
        """Garbage-collect CAS media assets with zero remaining non-tombstoned session references."""
        if candidate_asset_ids is not None and not candidate_asset_ids:
            return 0, 0

        referenced: set[str] = set()
        live_media_rows = conn.execute(
            "SELECT full_json FROM sessions WHERE tombstone = 0 AND has_media = 1 AND full_json IS NOT NULL"
        ).fetchall()
        for r in live_media_rows:
            referenced.update(self._extract_asset_ids_from_full_json(r["full_json"]))

        if candidate_asset_ids is not None:
            targets = candidate_asset_ids - referenced
        else:
            all_assets = {r[0] for r in conn.execute("SELECT asset_id FROM media_assets").fetchall()}
            targets = all_assets - referenced

        reclaimed_files = 0
        reclaimed_bytes = 0
        for aid in targets:
            row = conn.execute("SELECT sync_status FROM media_assets WHERE asset_id = ?", (aid,)).fetchone()
            freed = self.media_store.delete_asset_file(aid)
            reclaimed_bytes += freed
            if freed > 0 or row is not None:
                reclaimed_files += 1
            # Remove local_only rows immediately; keep cloud-synced manifest tombstoned if already uploaded
            if row and row["sync_status"] == "synced":
                conn.execute("UPDATE media_assets SET sync_status = 'deleted_local' WHERE asset_id = ?", (aid,))
            else:
                conn.execute("DELETE FROM media_assets WHERE asset_id = ?", (aid,))
        return reclaimed_files, reclaimed_bytes

    def purge_session(self, vendor: Vendor, session_id: str) -> dict[str, int]:
        """Permanently purge a session from AgentHub (`tombstone=1`, clear payload, and GC unreferenced media)."""
        key = f"{vendor.value}:{session_id}"
        with self._lock, self._connect() as conn:
            row = conn.execute(
                "SELECT sync_revision, full_json FROM sessions WHERE key = ? AND tombstone = 0",
                (key,),
            ).fetchone()
            if not row:
                return {"purged_sessions": 0, "reclaimed_media_assets": 0, "reclaimed_media_bytes": 0}
            candidate_assets = self._extract_asset_ids_from_full_json(row["full_json"])
            next_rev = int(row["sync_revision"] or 0) + 1
            conn.execute(
                """
                UPDATE sessions
                SET tombstone = 1,
                    source_deleted = 1,
                    sync_revision = ?,
                    summary_json = '{}',
                    full_json = NULL
                WHERE key = ?
                """,
                (next_rev, key),
            )
            conn.execute("DELETE FROM sessions_fts WHERE key = ?", (key,))
            rec_files, rec_bytes = self._gc_unreferenced_media_Unlocked(conn, candidate_assets)
            return {
                "purged_sessions": 1,
                "reclaimed_media_assets": rec_files,
                "reclaimed_media_bytes": rec_bytes,
            }

    def empty_recycle_bin(self, *, vendor: Vendor | None = None) -> dict[str, int]:
        """Permanently purge all sessions currently in the Recycle Bin (`source_deleted=1`) and GC media."""
        with self._lock, self._connect() as conn:
            if vendor is not None:
                rows = conn.execute(
                    "SELECT key, sync_revision, full_json FROM sessions WHERE tombstone = 0 AND source_deleted = 1 AND vendor = ?",
                    (vendor.value,),
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT key, sync_revision, full_json FROM sessions WHERE tombstone = 0 AND source_deleted = 1"
                ).fetchall()
            if not rows:
                return {"purged_sessions": 0, "reclaimed_media_assets": 0, "reclaimed_media_bytes": 0}

            candidate_assets: set[str] = set()
            for r in rows:
                candidate_assets.update(self._extract_asset_ids_from_full_json(r["full_json"]))
                next_rev = int(r["sync_revision"] or 0) + 1
                conn.execute(
                    """
                    UPDATE sessions
                    SET tombstone = 1,
                        source_deleted = 1,
                        sync_revision = ?,
                        summary_json = '{}',
                        full_json = NULL
                    WHERE key = ?
                    """,
                    (next_rev, r["key"]),
                )
                conn.execute("DELETE FROM sessions_fts WHERE key = ?", (r["key"],))

            rec_files, rec_bytes = self._gc_unreferenced_media_Unlocked(conn, candidate_assets)
            return {
                "purged_sessions": len(rows),
                "reclaimed_media_assets": rec_files,
                "reclaimed_media_bytes": rec_bytes,
            }

    def query_sessions(
        self,
        *,
        vendor: str | None = None,
        project: str | None = None,
        search: str | None = None,
        include_subagents: bool = False,
        scope: str = "active",
    ) -> list[IRSessionSummary]:
        with self._connect() as conn:
            if scope == "recycle_bin":
                lifecycle_clause = "s.tombstone = 0 AND s.source_deleted = 1"
                lifecycle_clause_plain = "tombstone = 0 AND source_deleted = 1"
                order_clause = "ORDER BY COALESCE(s.source_deleted_at, s.updated_at) DESC"
                order_clause_plain = "ORDER BY COALESCE(source_deleted_at, updated_at) DESC"
            elif scope == "all":
                lifecycle_clause = "s.tombstone = 0"
                lifecycle_clause_plain = "tombstone = 0"
                order_clause = "ORDER BY s.updated_at DESC"
                order_clause_plain = "ORDER BY updated_at DESC"
            else:
                lifecycle_clause = "s.tombstone = 0 AND s.source_deleted = 0"
                lifecycle_clause_plain = "tombstone = 0 AND source_deleted = 0"
                order_clause = "ORDER BY s.updated_at DESC"
                order_clause_plain = "ORDER BY updated_at DESC"

            if search and search.strip():
                q = search.strip()
                fts_escaped = '"' + q.replace('"', '""') + '"'
                like_pat = f"%{q}%"
                sql = f"""
                    SELECT DISTINCT s.summary_json, s.updated_at, s.source_deleted_at
                    FROM sessions s
                    LEFT JOIN sessions_fts f ON s.key = f.key
                    WHERE {lifecycle_clause} AND (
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
                if not include_subagents and scope != "recycle_bin":
                    sql += " AND s.is_subagent = 0"
                sql += f" {order_clause}"
                rows = conn.execute(sql, params).fetchall()
            else:
                sql = f"SELECT summary_json FROM sessions WHERE {lifecycle_clause_plain}"
                params = []
                if vendor and vendor != "all":
                    sql += " AND vendor = ?"
                    params.append(vendor)
                if project:
                    sql += " AND project_name = ?"
                    params.append(project)
                if not include_subagents and scope != "recycle_bin":
                    sql += " AND is_subagent = 0"
                sql += f" {order_clause_plain}"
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
