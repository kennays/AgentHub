"""Pure media helpers shared by vendors, exporters and the media store.

Decode / encode `MediaBlock` payloads (CAS asset, local file or transient data URL) without any
dependency on the Hub database. `app.infra.media_store.MediaAssetStore` builds on top of these.
"""

from __future__ import annotations

import base64
import hashlib
import mimetypes
import uuid
from pathlib import Path

from app.core.fsutil import atomic_write_bytes
from app.models.ir import MediaBlock

PORTABLE_IMAGE_MEDIA_TYPES = {
    "image/gif",
    "image/jpeg",
    "image/png",
    "image/webp",
}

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

    atomic_write_bytes(dst, raw)
    return dst

