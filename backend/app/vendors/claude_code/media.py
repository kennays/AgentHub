"""Claude Code wire-format <-> `MediaBlock` converters."""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

from app.models.ir import MediaBlock
from app.models.media import PORTABLE_IMAGE_MEDIA_TYPES, resolve_media_to_data_url

_BASE64_RE = re.compile(r"^[A-Za-z0-9+/]+={0,2}$")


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


def media_to_claude_source(media: MediaBlock, *, media_root: Path | None = None) -> dict[str, str] | None:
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
