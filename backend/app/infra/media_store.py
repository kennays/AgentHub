"""Content-Addressed Media Asset Store (`data/media/<ab>/<sha256>.<ext>`).

Architectural role:
1. Keeps raw images on disk as deduplicated binary files keyed by SHA-256 (`asset_id`)
   instead of stuffing multi-megabyte `base64` strings into `agenthub.sqlite`.
2. Protects against source-vendor temp file cleanup (e.g. clipboard images in the temp dir).
3. Aligns 1:1 with future Cloud Object Storage (OSS / COS / S3 / R2) SHA-256 deduplicated sync.

Pure encode/decode helpers live in `app.models.media`.
"""

from __future__ import annotations

import hashlib
from collections.abc import Callable
from pathlib import Path
from typing import Any

from app.core.fsutil import atomic_write_bytes
from app.core.timeutil import utc_now_iso
from app.models.ir import IRSession, MediaBlock
from app.models.media import ext_for_media_type, resolve_media_bytes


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
            atomic_write_bytes(cas_path, raw)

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
                    "created_at": utc_now_iso(),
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

