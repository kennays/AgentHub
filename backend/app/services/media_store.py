"""Content-Addressed Media Asset Store (`data/media/<ab>/<sha256>.<ext>`).

Architectural role:
1. Keeps raw images on disk as deduplicated binary files keyed by SHA-256 (`asset_id`)
   instead of stuffing multi-megabyte `base64` strings into `agenthub.sqlite`.
2. Protects against source-vendor temp file cleanup (e.g. `C:\\Temp\\codex-clipboard-*.png`).
3. Provides on-the-fly ("last-mile") conversion to `base64` ONLY when writing to a target
   vendor format that mandates inline base64 (e.g. Claude `.jsonl` or Codex wire `input_image`),
   and binary file export for file-based target formats (Codex Desktop `localImage`, Antigravity).
4. Aligns 1:1 with future Cloud Object Storage (OSS / COS / S3 / R2) SHA-256 deduplicated sync.
"""

from __future__ import annotations

import base64
import hashlib
import mimetypes
import os
import tempfile
import uuid
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Callable

from app.models.ir import IRSession, MediaBlock

PORTABLE_IMAGE_MEDIA_TYPES = {
    "image/gif",
    "image/jpeg",
    "image/png",
    "image/webp",
}


def _utc_now_iso() -> str:
    return datetime.now(UTC).isoformat().replace("+00:00", "Z")


def _atomic_write_bytes(target: Path, data: bytes) -> None:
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

MAX_INGEST_MEDIA_BYTES = 32 * 1024 * 1024  # 32 MB per image asset cap

_MIME_TO_EXT = {
    "image/png": ".png",
    "image/jpeg": ".jpg",
    "image/jpg": ".jpg",
    "image/gif": ".gif",
    "image/webp": ".webp",
    "image/svg+xml": ".svg",
    "image/bmp": ".bmp",
}
_EXT_TO_MIME = {
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".gif": "image/gif",
    ".webp": "image/webp",
    ".svg": "image/svg+xml",
    ".bmp": "image/bmp",
}


def ext_for_media_type(media_type: str | None, fallback_name: str | None = None) -> str:
    if media_type and media_type.lower() in _MIME_TO_EXT:
        return _MIME_TO_EXT[media_type.lower()]
    if fallback_name:
        suf = Path(fallback_name).suffix.lower()
        if suf in _EXT_TO_MIME:
            return suf
    guessed = mimetypes.guess_extension(media_type or "") if media_type else None
    return guessed or ".png"


def mime_for_path(path: Path, fallback: str = "image/png") -> str:
    suf = path.suffix.lower()
    if suf in _EXT_TO_MIME:
        return _EXT_TO_MIME[suf]
    mime, _ = mimetypes.guess_type(str(path))
    return mime or fallback


def decode_data_url(data_url: str) -> tuple[str, bytes] | None:
    """Decode `data:<mime>;base64,<payload>` into `(mime_type, raw_bytes)`."""
    if not data_url.startswith("data:") or "," not in data_url:
        return None
    header, _, payload = data_url.partition(",")
    if not header.endswith(";base64") or not payload:
        return None
    mtype = header[len("data:") : -len(";base64")].strip() or "image/png"
    try:
        raw = base64.b64decode(payload, validate=False)
    except Exception:
        return None
    if not raw:
        return None
    return mtype, raw


def resolve_media_bytes(
    media: MediaBlock,
    *,
    media_root: Path | None = None,
) -> tuple[bytes, str, str] | None:
    """Resolve `(raw_bytes, media_type, filename)` from CAS `asset_id`, `local_path`, or transient `data_url`."""
    # 1. Check CAS store by `asset_id` if `media_root` is provided
    if media.asset_id and media_root is not None:
        sub = media_root / media.asset_id[:2]
        if sub.is_dir():
            for cand in sub.glob(f"{media.asset_id}.*"):
                if cand.is_file():
                    try:
                        raw = cand.read_bytes()
                        mtype = media.media_type or mime_for_path(cand)
                        return raw, mtype, media.filename or cand.name
                    except OSError:
                        break

    # 2. Check `local_path` (either CAS path stored on MediaBlock or original vendor disk path)
    if media.local_path:
        p = Path(media.local_path)
        if p.is_file():
            try:
                size = p.stat().st_size
                if 0 < size <= MAX_INGEST_MEDIA_BYTES:
                    raw = p.read_bytes()
                    mtype = media.media_type if media.media_type != "application/octet-stream" else mime_for_path(p)
                    return raw, mtype or mime_for_path(p), media.filename or p.name
            except OSError:
                pass

    # 3. Check transient `data_url` (e.g. direct un-indexed Claude/Codex parse in unit tests)
    if media.data_url:
        decoded = decode_data_url(media.data_url)
        if decoded is not None:
            mtype, raw = decoded
            ext = ext_for_media_type(mtype, media.filename)
            fname = media.filename or f"image_{hashlib.sha256(raw).hexdigest()[:12]}{ext}"
            return raw, mtype, fname

    return None


def resolve_media_to_data_url(
    media: MediaBlock,
    *,
    media_root: Path | None = None,
) -> str | None:
    """On-the-fly base64 encoder strictly for last-mile target export (never persisted in Hub SQLite)."""
    if media.data_url and media.data_url.startswith("data:") and ";base64," in media.data_url:
        return media.data_url
    resolved = resolve_media_bytes(media, media_root=media_root)
    if resolved is None:
        return None
    raw, mtype, _ = resolved
    norm_mime = mtype if mtype in PORTABLE_IMAGE_MEDIA_TYPES else "image/png"
    b64 = base64.b64encode(raw).decode("ascii")
    return f"data:{norm_mime};base64,{b64}"


def export_media_to_file(
    media: MediaBlock,
    target_dir: Path,
    stem: str,
    *,
    media_root: Path | None = None,
) -> Path | None:
    """Materialize a MediaBlock as a concrete image file inside a target vendor's session media directory."""
    resolved = resolve_media_bytes(media, media_root=media_root)
    if resolved is None:
        return None
    raw, mtype, orig_name = resolved
    ext = ext_for_media_type(mtype, orig_name)
    safe_name = Path(orig_name).name if orig_name else f"{stem}{ext}"
    if not Path(safe_name).suffix:
        safe_name = f"{safe_name}{ext}"

    target_dir.mkdir(parents=True, exist_ok=True)
    dst = target_dir / safe_name
    if dst.exists():
        try:
            if dst.stat().st_size == len(raw) and hashlib.sha256(dst.read_bytes()).hexdigest() == hashlib.sha256(raw).hexdigest():
                return dst
        except OSError:
            pass
        dst = target_dir / f"{Path(safe_name).stem}_{uuid.uuid4().hex[:6]}{Path(safe_name).suffix or ext}"

    _atomic_write_bytes(dst, raw)
    return dst


class MediaAssetStore:
    """Local SHA-256 content-addressed binary media store (`data/media/<ab>/<sha256>.<ext>`)."""

    def __init__(self, media_root: Path) -> None:
        self.media_root = media_root
        self.media_root.mkdir(parents=True, exist_ok=True)

    def asset_path(self, asset_id: str, ext: str) -> Path:
        norm_ext = ext if ext.startswith(".") else f".{ext}"
        return self.media_root / asset_id[:2] / f"{asset_id}{norm_ext}"

    def find_asset_file(self, asset_id: str) -> Path | None:
        if not asset_id or len(asset_id) < 8:
            return None
        sub = self.media_root / asset_id[:2]
        if not sub.is_dir():
            return None
        for f in sub.glob(f"{asset_id}.*"):
            if f.is_file():
                return f
        return None

    def ingest_block(
        self,
        media: MediaBlock,
        *,
        on_registered: Callable[[dict[str, Any]], None] | None = None,
    ) -> MediaBlock:
        """Store raw image bytes once under SHA-256 and strip `data_url` so SQLite stays tiny."""
        # Fast path: already ingested into CAS and file exists on disk
        if media.asset_id and not media.data_url:
            existing = self.find_asset_file(media.asset_id)
            if existing is not None:
                size_b = media.size_bytes or existing.stat().st_size
                return media.model_copy(
                    update={
                        "local_path": str(existing),
                        "size_bytes": size_b,
                        "data_url": None,
                    }
                )

        resolved = resolve_media_bytes(media, media_root=self.media_root)
        if resolved is None:
            # Remote-only URL (`https://...`) without local bytes: keep remote_url metadata, strip data_url
            return media.model_copy(update={"data_url": None})

        raw, mtype, orig_name = resolved
        asset_id = hashlib.sha256(raw).hexdigest()
        ext = ext_for_media_type(mtype, orig_name)
        cas_path = self.asset_path(asset_id, ext)
        if not cas_path.is_file():
            _atomic_write_bytes(cas_path, raw)

        rel_path = f"{asset_id[:2]}/{cas_path.name}"
        if on_registered is not None:
            on_registered(
                {
                    "asset_id": asset_id,
                    "media_type": mtype,
                    "ext": ext,
                    "size_bytes": len(raw),
                    "original_filename": orig_name,
                    "local_rel_path": rel_path,
                    "created_at": _utc_now_iso(),
                }
            )

        return MediaBlock(
            asset_id=asset_id,
            media_type=mtype,
            size_bytes=len(raw),
            data_url=None,  # Stripped! Never store base64 in SQLite!
            remote_url=media.remote_url,
            local_path=str(cas_path),
            filename=media.filename or orig_name,
        )

    def ingest_session(
        self,
        session: IRSession,
        *,
        on_registered: Callable[[dict[str, Any]], None] | None = None,
    ) -> IRSession:
        """Ingest all media blocks across a session's events into CAS and strip inline base64."""
        has_any = False
        for ev in session.events:
            if ev.media:
                ev.media = [self.ingest_block(mb, on_registered=on_registered) for mb in ev.media]
                has_any = True
        if has_any:
            session.has_media = True
        return session

    def delete_asset_file(self, asset_id: str) -> int:
        """Delete physical binary file for an unreferenced `asset_id` and return reclaimed byte count."""
        fpath = self.find_asset_file(asset_id)
        if fpath is None:
            return 0
        reclaimed = 0
        try:
            reclaimed = fpath.stat().st_size
            fpath.unlink()
            parent = fpath.parent
            if parent != self.media_root and parent.is_dir() and not any(parent.iterdir()):
                parent.rmdir()
        except OSError:
            pass
        return reclaimed

    def get_stats(self) -> dict[str, Any]:
        total_files = 0
        total_bytes = 0
        if self.media_root.is_dir():
            for f in self.media_root.rglob("*"):
                if f.is_file():
                    total_files += 1
                    try:
                        total_bytes += f.stat().st_size
                    except OSError:
                        pass
        return {
            "media_dir": str(self.media_root),
            "asset_count": total_files,
            "total_bytes": total_bytes,
        }
