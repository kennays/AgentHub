"""Claude Code Desktop surface driver.

Claude Code Desktop embeds `claude.exe` and shares `~/.claude/projects/<encoded-cwd>/<uuid>.jsonl`
with CLI, while adding companion session metadata folders (`<session-id>/custom-title.json` and
`<session-id>/subagents/*.jsonl`) and Desktop appdata session wrappers.
Isolating Desktop metadata handling here keeps future Claude Desktop Electron changes out of CLI.
"""

from __future__ import annotations

import json
from pathlib import Path

from app.adapters.base import BaseSessionSurface, SurfaceKind
from app.adapters.claude_code.core import PreparedClaudeMigration
from app.adapters.common import atomic_write_bytes
from app.models.ir import Vendor


class ClaudeDesktopSurface(BaseSessionSurface):
    """Owns Claude Code Desktop companion session folders and UI metadata."""

    vendor = Vendor.CLAUDE
    surface = SurfaceKind.DESKTOP

    def __init__(self, home: Path) -> None:
        self.home = home

    def read_companion_metadata(self, session_jsonl_path: Path) -> tuple[str | None, list[str]]:
        """Read `<session-id>/custom-title.json` and `<session-id>/subagents/*.jsonl` if present."""
        companion_dir = session_jsonl_path.parent / session_jsonl_path.stem
        custom_title: str | None = None
        subagent_ids: list[str] = []
        if not companion_dir.is_dir():
            return None, []

        ct_file = companion_dir / "custom-title.json"
        if ct_file.is_file():
            try:
                ct_obj = json.loads(ct_file.read_text(encoding="utf-8", errors="replace"))
                if isinstance(ct_obj, dict):
                    raw_t = ct_obj.get("customTitle") or ct_obj.get("title")
                    if isinstance(raw_t, str) and raw_t.strip():
                        custom_title = raw_t.strip()
            except Exception:
                pass

        sub_dir = companion_dir / "subagents"
        if sub_dir.is_dir():
            for sf in sorted(sub_dir.glob("*.jsonl")):
                subagent_ids.append(sf.stem)

        return custom_title, subagent_ids

    def write_companion_metadata(self, session_jsonl_path: Path, prepared: PreparedClaudeMigration) -> None:
        """Persist Desktop companion `<session-id>/custom-title.json` metadata."""
        try:
            ct_file = session_jsonl_path.parent / prepared.target_id / "custom-title.json"
            payload = json.dumps(
                {"customTitle": prepared.title, "sessionId": prepared.target_id},
                ensure_ascii=False,
                indent=2,
            ) + "\n"
            atomic_write_bytes(ct_file, payload.encode("utf-8"))
        except Exception as exc:
            prepared.warnings.append(f"Claude Desktop 伴生标题元数据写入告警: {exc}")
