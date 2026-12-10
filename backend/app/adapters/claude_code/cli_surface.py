"""Claude Code CLI surface driver (`~/.claude/projects/<encoded-cwd>/<uuid>.jsonl` + `history.jsonl`)."""

from __future__ import annotations

import json
import time
from pathlib import Path

from app.adapters.base import BaseSessionSurface, SurfaceKind
from app.adapters.claude_code.core import (
    PreparedClaudeMigration,
    encode_claude_project_dir,
)
from app.adapters.common import atomic_write_bytes
from app.models.ir import Vendor


class ClaudeCliSurface(BaseSessionSurface):
    """Owns Claude Code CLI project JSONL files and `history.jsonl` index."""

    vendor = Vendor.CLAUDE
    surface = SurfaceKind.CLI

    def __init__(self, home: Path) -> None:
        self.home = home

    def iter_session_files(self) -> list[Path]:
        projects_dir = self.home / "projects"
        if not projects_dir.is_dir():
            return []
        result: list[Path] = []
        for proj_dir in sorted(projects_dir.iterdir()):
            if not proj_dir.is_dir():
                continue
            for f in sorted(proj_dir.glob("*.jsonl")):
                if f.is_file():
                    result.append(f)
        return result

    def write_session_file(self, target_home: Path, prepared: PreparedClaudeMigration) -> Path:
        proj_dir_name = encode_claude_project_dir(prepared.target_cwd)
        out_path = target_home / "projects" / proj_dir_name / f"{prepared.target_id}.jsonl"
        atomic_write_bytes(out_path, prepared.jsonl_bytes)
        return out_path

    def append_cli_history(self, target_home: Path, prepared: PreparedClaudeMigration) -> None:
        try:
            hist_path = target_home / "history.jsonl"
            hist_path.parent.mkdir(parents=True, exist_ok=True)
            hist_entry = (
                json.dumps(
                    {
                        "display": prepared.title,
                        "pastedContents": {},
                        "timestamp": int(time.time() * 1000),
                        "project": str(prepared.target_cwd.resolve()),
                        "sessionId": prepared.target_id,
                    },
                    ensure_ascii=False,
                )
                + "\n"
            )
            with open(hist_path, "a", encoding="utf-8") as fp:
                fp.write(hist_entry)
        except Exception as exc:
            prepared.warnings.append(f"history.jsonl 索引追加告警: {exc}")

    def write_session_and_history(self, target_home: Path, prepared: PreparedClaudeMigration) -> Path:
        out_path = self.write_session_file(target_home, prepared)
        self.append_cli_history(target_home, prepared)
        return out_path
