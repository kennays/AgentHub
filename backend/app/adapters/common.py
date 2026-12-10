"""Shared JSONL, SQLite, timestamp, path, and media helpers for vendor adapters.

Portions adapted from session-migrate (MIT License, Copyright (c) 2026 xhluca).
"""

from __future__ import annotations

import base64
import json
import mimetypes
import os
import re
import sqlite3
import tempfile
import time
import uuid
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Iterator

from app.models.ir import MediaBlock

PORTABLE_IMAGE_MEDIA_TYPES = {
    "image/gif",
    "image/jpeg",
    "image/png",
    "image/webp",
}
_BASE64_RE = re.compile(r"^[A-Za-z0-9+/]+={0,2}$")
_WIN_EXTENDED_PREFIX = "\\\\?\\"


def strip_win_extended_prefix(path_str: str) -> str:
    """Strip Windows \\\\?\\ extended-length prefix from Codex SQLite paths."""
    if path_str.startswith(_WIN_EXTENDED_PREFIX):
        return path_str[len(_WIN_EXTENDED_PREFIX) :]
    return path_str


def normalize_path_str(path_str: str | Path | None) -> str:
    if not path_str:
        return ""
    s = strip_win_extended_prefix(str(path_str)).strip()
    if s.startswith("file:///"):
        s = s[len("file:///") :]
    elif s.startswith("file://"):
        s = s[len("file://") :]
    return s.replace("\\", "/").rstrip("/") if ":" in s or s.startswith("/") else s


def project_name_from_path(path_str: str | None) -> str:
    norm = normalize_path_str(path_str)
    if not norm:
        return "未绑定目录"
    parts = [p for p in norm.replace("\\", "/").split("/") if p]
    if "/documents/codex/" in norm.lower() and parts and len(parts[-1]) <= 12:
        return "Codex 临时空间"
    return parts[-1] if parts else norm


def utc_now_iso() -> str:
    return datetime.now(UTC).isoformat().replace("+00:00", "Z")


def generate_uuid7(ts_ms: int | None = None) -> str:
    """Generate RFC 9562 time-ordered UUIDv7 (required by Codex Desktop recency/cursor indexing)."""
    ms = ts_ms if ts_ms is not None else int(time.time() * 1000)
    rand_a = int.from_bytes(os.urandom(2), "big") & 0x0FFF
    rand_b = int.from_bytes(os.urandom(8), "big") & 0x3FFFFFFFFFFFFFFF
    val = ((ms & 0xFFFFFFFFFFFF) << 80) | (0x7 << 76) | (rand_a << 64) | (0x2 << 62) | rand_b
    return str(uuid.UUID(int=val))


def epoch_to_iso(ts: int | float | None) -> str | None:
    if ts is None:
        return None
    try:
        val = float(ts)
        # Heuristic: > 1e12 is milliseconds
        if val > 1_000_000_000_000:
            val /= 1000.0
        if val <= 0:
            return None
        return datetime.fromtimestamp(val, tz=UTC).isoformat().replace("+00:00", "Z")
    except (OverflowError, OSError, ValueError, TypeError):
        return None


def valid_rfc3339(value: Any) -> str | None:
    if not isinstance(value, str) or "T" not in value:
        return None
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        return parsed.replace(tzinfo=UTC).isoformat().replace("+00:00", "Z")
    return value


def extract_text(content: Any) -> str:
    """Extract plain text from string or list of content blocks."""
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts: list[str] = []
        for item in content:
            if isinstance(item, str):
                parts.append(item)
            elif isinstance(item, dict):
                txt = item.get("text")
                if isinstance(txt, str) and txt:
                    parts.append(txt)
        return "\n".join(p for p in parts if p)
    return ""


def iter_jsonl_safe(path: Path) -> Iterator[tuple[int, dict[str, Any]]]:
    """Yield (line_index, dict) from a JSONL file without failing on trailing partial writes."""
    if not path.is_file():
        return
    with open(path, "r", encoding="utf-8", errors="replace") as fp:
        for idx, line in enumerate(fp):
            s = line.strip()
            if not s:
                continue
            try:
                obj = json.loads(s)
            except json.JSONDecodeError:
                continue
            if isinstance(obj, dict):
                yield idx, obj


def encode_jsonl(records: list[dict[str, Any]]) -> bytes:
    lines = [json.dumps(r, ensure_ascii=False, separators=(",", ":")) for r in records]
    return ("\n".join(lines) + ("\n" if lines else "")).encode("utf-8")


def atomic_write_bytes(target: Path, data: bytes) -> None:
    """Atomically write bytes on Windows via temp file + os.replace."""
    target.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=f".{target.name}.", suffix=".tmp", dir=str(target.parent))
    try:
        with os.fdopen(fd, "wb") as fp:
            fp.write(data)
            fp.flush()
            os.fsync(fp.fileno())
        os.replace(tmp_name, target)
    except BaseException:
        try:
            if os.path.exists(tmp_name):
                os.unlink(tmp_name)
        except OSError:
            pass
        raise


@contextmanager
def readonly_sqlite_conn(db_path: Path) -> Iterator[sqlite3.Connection]:
    """Fast WAL-friendly read-only SQLite connection; falls back to temp backup only if locked."""
    conn: sqlite3.Connection | None = None
    try:
        uri = db_path.resolve().as_uri() + "?mode=ro"
        conn = sqlite3.connect(uri, uri=True, timeout=3.0)
        conn.row_factory = sqlite3.Row
        yield conn
    except sqlite3.OperationalError:
        if conn is not None:
            try:
                conn.close()
            except Exception:
                pass
            conn = None
        with readonly_sqlite_snapshot(db_path) as snap_conn:
            yield snap_conn
    finally:
        if conn is not None:
            try:
                conn.close()
            except Exception:
                pass


@contextmanager
def readonly_sqlite_snapshot(db_path: Path) -> Iterator[sqlite3.Connection]:
    """Windows-safe consistent SQLite snapshot (explicitly closes connections before unlink!)."""
    tmp_dir = tempfile.mkdtemp(prefix="agenthub-sqlite-snap-")
    snap_path = Path(tmp_dir) / "snapshot.db"
    src_conn: sqlite3.Connection | None = None
    dst_conn: sqlite3.Connection | None = None
    read_conn: sqlite3.Connection | None = None
    try:
        # Use URI read-only connection and backup API so live WAL state is captured without locking writer
        uri = db_path.resolve().as_uri() + "?mode=ro"
        src_conn = sqlite3.connect(uri, uri=True, timeout=5.0)
        dst_conn = sqlite3.connect(str(snap_path), timeout=5.0)
        src_conn.backup(dst_conn)
        dst_conn.close()
        dst_conn = None
        src_conn.close()
        src_conn = None

        read_conn = sqlite3.connect(str(snap_path), timeout=5.0)
        read_conn.row_factory = sqlite3.Row
        yield read_conn
    finally:
        for c in (read_conn, dst_conn, src_conn):
            if c is not None:
                try:
                    c.close()
                except Exception:
                    pass
        try:
            if snap_path.exists():
                snap_path.unlink()
            os.rmdir(tmp_dir)
        except OSError:
            pass


def media_from_claude_source(source: Any) -> MediaBlock | None:
    if not isinstance(source, dict):
        return None
    stype = source.get("type")
    if stype == "base64":
        mtype = source.get("media_type") or "image/png"
        data = source.get("data")
        if isinstance(data, str) and data:
            return MediaBlock(media_type=mtype, data_url=f"data:{mtype};base64,{data}")
    elif stype == "url":
        url = source.get("url")
        if isinstance(url, str) and url:
            return MediaBlock(media_type="image/png", remote_url=url)
    return None


def media_from_data_or_url(url_value: Any) -> MediaBlock | None:
    if not isinstance(url_value, str) or not url_value:
        return None
    if url_value.startswith("data:"):
        header, sep, _ = url_value.partition(",")
        mtype = "image/png"
        if sep and header.endswith(";base64"):
            mtype = header[len("data:") : -len(";base64")] or "image/png"
        return MediaBlock(media_type=mtype, data_url=url_value)
    if url_value.startswith(("http://", "https://")):
        return MediaBlock(media_type="image/png", remote_url=url_value)
    # Local path fallback
    return media_from_local_file(Path(url_value))


def media_from_local_file(file_path: Path, *, inline_limit_bytes: int = 8 * 1024 * 1024) -> MediaBlock:
    mime, _ = mimetypes.guess_type(str(file_path))
    mtype = mime or "application/octet-stream"
    data_url: str | None = None
    if mtype in PORTABLE_IMAGE_MEDIA_TYPES and file_path.is_file():
        try:
            size = file_path.stat().st_size
            if 0 < size <= inline_limit_bytes:
                b64 = base64.b64encode(file_path.read_bytes()).decode("ascii")
                data_url = f"data:{mtype};base64,{b64}"
        except OSError:
            pass
    return MediaBlock(
        media_type=mtype,
        data_url=data_url,
        local_path=str(file_path),
        filename=file_path.name,
    )


def media_to_claude_source(media: MediaBlock) -> dict[str, str] | None:
    data_url = media.data_url
    if not data_url and media.local_path:
        hydrated = media_from_local_file(Path(media.local_path))
        data_url = hydrated.data_url
    if data_url and data_url.startswith("data:"):
        header, sep, data = data_url.partition(",")
        if sep and header.endswith(";base64") and data:
            mtype = header[len("data:") : -len(";base64")]
            if mtype in PORTABLE_IMAGE_MEDIA_TYPES and _BASE64_RE.match(data):
                return {"type": "base64", "media_type": mtype, "data": data}
    if media.remote_url and media.remote_url.startswith(("http://", "https://")):
        return {"type": "url", "url": media.remote_url}
    return None


def media_to_codex_url(media: MediaBlock) -> str | None:
    if media.data_url:
        return media.data_url
    if media.local_path:
        hydrated = media_from_local_file(Path(media.local_path))
        if hydrated.data_url:
            return hydrated.data_url
    if media.remote_url:
        return media.remote_url
    return None
