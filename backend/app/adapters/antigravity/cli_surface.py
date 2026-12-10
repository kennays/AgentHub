"""Antigravity CLI surface driver (`conversations/<id>.db` native trajectory DB store)."""

from __future__ import annotations

from pathlib import Path

from app.adapters.antigravity.core import (
    TRAJECTORY_SOURCE_DESKTOP,
    PreparedAntigravityMigration,
    build_antigravity_sqlite_bytes,
)
from app.adapters.base import BaseSessionSurface, SurfaceKind
from app.adapters.common import atomic_write_bytes
from app.models.ir import Vendor


class AntigravityCliSurface(BaseSessionSurface):
    """Owns standalone Antigravity conversation SQLite databases (`conversations/<id>.db`)."""

    vendor = Vendor.ANTIGRAVITY
    surface = SurfaceKind.CLI

    def __init__(self, agy_home: Path) -> None:
        self.agy_home = agy_home

    def discover_db_conversation_ids(self) -> set[str]:
        conv_dir = self.agy_home / "conversations"
        if not conv_dir.is_dir():
            return set()
        return {f.stem for f in conv_dir.glob("*.db") if f.is_file()}

    def write_conversation_db(
        self,
        target_agy_home: Path,
        prepared: PreparedAntigravityMigration,
        *,
        trajectory_source: int = TRAJECTORY_SOURCE_DESKTOP,
    ) -> Path:
        db_bytes = build_antigravity_sqlite_bytes(
            prepared.db_rows,
            conversation_id=prepared.target_id,
            trajectory_id=prepared.trajectory_id,
            started_at=prepared.started_at,
            cwd=prepared.target_cwd,
            has_workspace=prepared.has_explicit_cwd,
            project_id=prepared.project_id,
            traj_meta_pb=prepared.traj_meta_pb,
            trajectory_source=trajectory_source,
        )
        conv_db_path = target_agy_home / "conversations" / f"{prepared.target_id}.db"
        atomic_write_bytes(conv_db_path, db_bytes)
        return conv_db_path
