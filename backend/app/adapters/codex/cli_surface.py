"""Codex CLI surface driver (isolated from Codex Desktop SQLite databases).

Owns ~/.codex/sessions/**/*.jsonl, ~/.codex/archived_sessions/**/*.jsonl,
and ~/.codex/session_index.jsonl for `codex resume` CLI discovery and persistence.
"""

from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path
from typing import Any

from app.adapters.base import BaseSessionSurface, SurfaceKind
from app.adapters.codex.core import (
    ROLLOUT_UUID_RE,
    PreparedCodexMigration,
    parse_rollout_files,
    parse_rollout_jsonl,
)
from app.adapters.common import atomic_write_bytes, iter_jsonl_safe, valid_rfc3339
from app.models.ir import Vendor


class CodexCliSurface(BaseSessionSurface):
    """Codex CLI storage layer (`sessions/*.jsonl` + `session_index.jsonl`)."""

    vendor = Vendor.CODEX
    surface = SurfaceKind.CLI

    def __init__(self, home: Path) -> None:
        self.home = home
        self._rollout_tid_cache: dict[tuple[str, int, int], str] = {}

    def read_index_catalog(self) -> dict[str, dict[str, Any]]:
        """Read thread titles and timestamps from CLI session_index.jsonl."""
        catalog: dict[str, dict[str, Any]] = {}
        sidx_path = self.home / "session_index.jsonl"
        for _, obj in iter_jsonl_safe(sidx_path):
            tid = obj.get("id")
            if isinstance(tid, str) and tid:
                entry = catalog.setdefault(tid, {})
                if isinstance(obj.get("thread_name"), str) and obj["thread_name"].strip():
                    entry["title"] = obj["thread_name"].strip()
                if isinstance(obj.get("updated_at"), str):
                    entry["updated_at"] = valid_rfc3339(obj["updated_at"])
        return catalog

    def discover_rollout_files(self) -> dict[str, list[Path]]:
        """Map thread_id -> list of rollout JSONL files sorted oldest to newest."""
        mapping: dict[str, list[Path]] = {}
        for sub in ("sessions", "archived_sessions"):
            root = self.home / sub
            if not root.is_dir():
                continue
            for f in sorted(root.rglob("*.jsonl")):
                if not f.is_file() or f.name.endswith(".dropped.jsonl"):
                    continue
                try:
                    st = f.stat()
                except OSError:
                    continue
                cache_key = (str(f), st.st_mtime_ns, st.st_size)
                tid: str | None = self._rollout_tid_cache.get(cache_key)
                if not tid:
                    for _, first_obj in iter_jsonl_safe(f):
                        if first_obj.get("type") == "session_meta":
                            pl = first_obj.get("payload") or {}
                            tid = pl.get("session_id") or pl.get("id")
                        break
                    if not tid:
                        uuids = ROLLOUT_UUID_RE.findall(f.stem)
                        if uuids:
                            tid = uuids[0]
                    if tid:
                        self._rollout_tid_cache[cache_key] = tid
                if tid:
                    mapping.setdefault(tid, []).append(f)
        for files in mapping.values():
            files.sort(key=lambda p: p.stat().st_mtime)
        return mapping

    def parse_rollout(self, path: Path) -> dict[str, Any]:
        return parse_rollout_jsonl(path)

    def parse_rollouts(self, paths: list[Path]) -> dict[str, Any] | None:
        return parse_rollout_files(paths)

    def write_rollout_file(self, target_home: Path, prepared: PreparedCodexMigration) -> Path:
        """Persist canonical rollout JSONL file to sessions/YYYY/MM/DD/."""
        dt_local = prepared.rollout_dt
        fname = f"rollout-{dt_local.strftime('%Y-%m-%dT%H-%M-%S')}-{prepared.target_id}.jsonl"
        out_path = (
            target_home
            / "sessions"
            / dt_local.strftime("%Y")
            / dt_local.strftime("%m")
            / dt_local.strftime("%d")
            / fname
        )
        atomic_write_bytes(out_path, prepared.jsonl_bytes)
        return out_path

    def append_cli_index(self, target_home: Path, prepared: PreparedCodexMigration) -> None:
        """Register session in session_index.jsonl for `codex resume` CLI discovery."""
        sidx_path = target_home / "session_index.jsonl"
        sidx_path.parent.mkdir(parents=True, exist_ok=True)
        idx_entry = (
            json.dumps(
                {"id": prepared.target_id, "thread_name": prepared.title, "updated_at": prepared.now_iso},
                ensure_ascii=False,
            )
            + "\n"
        )
        with open(sidx_path, "a", encoding="utf-8") as fp:
            fp.write(idx_entry)

    def write_rollout_and_index(self, target_home: Path, prepared: PreparedCodexMigration) -> Path:
        out_path = self.write_rollout_file(target_home, prepared)
        self.append_cli_index(target_home, prepared)
        return out_path
