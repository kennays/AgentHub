"""Shared JSONL, SQLite, timestamp, path, and media helpers for vendor adapters.

Portions adapted from session-migrate (MIT License, Copyright (c) 2026 xhluca).
"""

from __future__ import annotations

import base64
import json
import mimetypes
import os
import re
import shutil
import sqlite3
import tempfile
import time
import uuid
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Iterator

from app.models.ir import EventKind, IREvent, MediaBlock

_EMPTY_COMPACTION_MARKERS = {
    "",
    "context compaction checkpoint",
    "context compaction boundary",
    "codex context compacted",
    "antigravity checkpoint",
    "context compacted",
}
_PERSISTED_OUTPUT_PATH_RE = re.compile(
    r"(<persisted-output>.*?Full output saved to:\s*)([^\r\n]+)",
    re.DOTALL,
)
_TAGGED_IMAGE_LINE_RE = re.compile(r"\n?\[(?:Tool|Uploaded|Assistant) Image:\s*([^\]]+)\]")
_MD_LOCAL_IMG_RE = re.compile(r"!\[[^\]]*\]\(((?:[A-Za-z]:/|[A-Za-z]:\\|/)[^)\r\n]+)\)")
_IMG_SUFFIXES = {".png", ".jpg", ".jpeg", ".gif", ".webp", ".bmp", ".svg"}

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


def media_from_local_file(file_path: Path) -> MediaBlock:
    """Construct lightweight MediaBlock pointer to a local file without base64 bloat.

    Marks `extra_fields={"missing_on_disk": True}` if the source client's temporary file
    (e.g. `C:\\Temp\\codex-clipboard-*.png`) was already purged by OS temp cleanup.
    """
    mime, _ = mimetypes.guess_type(str(file_path))
    mtype = mime or "image/png"
    size_b = 0
    exists = file_path.is_file()
    if exists:
        try:
            size_b = file_path.stat().st_size
        except OSError:
            size_b = 0
    return MediaBlock(
        media_type=mtype,
        size_bytes=size_b,
        data_url=None,
        local_path=str(file_path),
        filename=file_path.name,
        extra_fields={} if exists else {"missing_on_disk": True},
    )


def media_to_claude_source(media: MediaBlock, *, media_root: Path | None = None) -> dict[str, str] | None:
    from app.services.media_store import resolve_media_to_data_url

    data_url = resolve_media_to_data_url(media, media_root=media_root)
    if data_url and data_url.startswith("data:"):
        header, sep, data = data_url.partition(",")
        if sep and header.endswith(";base64") and data:
            mtype = header[len("data:") : -len(";base64")]
            if mtype in PORTABLE_IMAGE_MEDIA_TYPES and _BASE64_RE.match(data):
                return {"type": "base64", "media_type": mtype, "data": data}
    if media.remote_url and media.remote_url.startswith(("http://", "https://")):
        return {"type": "url", "url": media.remote_url}
    return None


def media_to_codex_url(media: MediaBlock, *, media_root: Path | None = None) -> str | None:
    from app.services.media_store import resolve_media_to_data_url

    data_url = resolve_media_to_data_url(media, media_root=media_root)
    if data_url:
        return data_url
    if media.remote_url:
        return media.remote_url
    return None


def extract_tagged_media_from_text(text: str | None) -> tuple[str, list[MediaBlock]]:
    """Extract `[Tool Image: <path>]` / `[Uploaded Image: <path>]` markers back into MediaBlocks."""
    if not text or " Image:" not in text:
        return text or "", []
    found: list[MediaBlock] = []
    for raw_p in _TAGGED_IMAGE_LINE_RE.findall(text):
        p = Path(raw_p.strip())
        if p.is_file():
            found.append(media_from_local_file(p))
    if not found:
        return text, []
    cleaned = _TAGGED_IMAGE_LINE_RE.sub("", text).strip()
    return cleaned, found


def extract_markdown_local_media(text: str | None) -> list[MediaBlock]:
    """Extract local disk image files referenced via Markdown `![alt](<local_path>)` in Assistant replies."""
    if not text or "![" not in text:
        return []
    found: list[MediaBlock] = []
    seen: set[str] = set()
    for raw_p in _MD_LOCAL_IMG_RE.findall(text):
        cand = Path(raw_p.strip())
        if cand.suffix.lower() in _IMG_SUFFIXES and cand.is_file():
            key = str(cand.resolve()).lower()
            if key not in seen:
                seen.add(key)
                found.append(media_from_local_file(cand))
    return found


def has_meaningful_compaction_summary(ev: IREvent) -> bool:
    """Return True only when a COMPACTION event actually carries replacement summary text."""
    if ev.kind != EventKind.COMPACTION:
        return False
    txt = (ev.text or "").strip()
    if not txt or txt.lower() in _EMPTY_COMPACTION_MARKERS:
        return False
    return True


def slice_active_compaction_window(events: list[IREvent]) -> tuple[list[IREvent], bool]:
    """Slice events from the latest summary-bearing compaction checkpoint.

    Empty compaction markers (e.g. Codex SQLite's summary-less `contextCompaction` row when
    pre-compaction items are still present in `thread_items`) are skipped as cut points so
    prior conversation context is never discarded without a replacement summary.
    """
    last_summary_idx = max(
        (i for i, ev in enumerate(events) if has_meaningful_compaction_summary(ev)),
        default=-1,
    )
    if last_summary_idx > 0:
        return list(events[last_summary_idx:]), True
    if last_summary_idx == 0:
        return list(events), True
    return [ev for ev in events if ev.kind != EventKind.COMPACTION or has_meaningful_compaction_summary(ev)], False


def extract_persisted_output_path(text: str | None) -> str | None:
    """Detect Claude-style `<persisted-output>` external tool-result file pointer without reading file into context."""
    if not text or "<persisted-output>" not in text:
        return None
    m = _PERSISTED_OUTPUT_PATH_RE.search(text)
    if not m:
        return None
    candidate = m.group(2).strip()
    return candidate or None


def relocate_external_tool_output(
    text: str | None,
    extra_fields: dict[str, Any] | None,
    target_sidecar_dir: Path,
    *,
    fallback_stem: str = "tool_output",
) -> tuple[str, Path | None]:
    """Copy an externalized large tool output file to target sidecar directory and rewrite path pointer in text.

    Keeps the conversation context lean (only the short preview + updated file pointer stays in context).
    """
    raw_text = text or ""
    src_str = (extra_fields or {}).get("external_output_path") if isinstance(extra_fields, dict) else None
    if not isinstance(src_str, str) or not src_str.strip():
        src_str = extract_persisted_output_path(raw_text)
    if not src_str:
        return raw_text, None

    src_path = Path(src_str.strip())
    if not src_path.is_file():
        return raw_text, None

    target_sidecar_dir.mkdir(parents=True, exist_ok=True)
    dst_name = src_path.name or f"{fallback_stem}.txt"
    dst_path = target_sidecar_dir / dst_name
    if dst_path.resolve() != src_path.resolve():
        if dst_path.exists():
            dst_path = target_sidecar_dir / f"{src_path.stem}_{uuid.uuid4().hex[:6]}{src_path.suffix or '.txt'}"
        shutil.copy2(src_path, dst_path)

    if "<persisted-output>" in raw_text and _PERSISTED_OUTPUT_PATH_RE.search(raw_text):
        updated_text = _PERSISTED_OUTPUT_PATH_RE.sub(
            lambda m: f"{m.group(1)}{dst_path}",
            raw_text,
            count=1,
        )
    else:
        updated_text = raw_text
    return updated_text, dst_path
