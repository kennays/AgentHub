"""Codex wire-format <-> `MediaBlock` converters."""

from __future__ import annotations

from pathlib import Path

from app.models.ir import MediaBlock
from app.models.media import resolve_media_to_data_url


def media_to_codex_url(media: MediaBlock, *, media_root: Path | None = None) -> str | None:
    data_url = resolve_media_to_data_url(media, media_root=media_root)
    if data_url:
        return data_url
    if media.remote_url:
        return media.remote_url
    return None
