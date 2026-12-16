"""Claude Code layered adapter package (shared core + forked CLI / Desktop surfaces + config store)."""

from app.vendors.claude_code.adapter import ClaudeCodeAdapter
from app.vendors.claude_code.cli_surface import ClaudeCliSurface
from app.vendors.claude_code.config_store import ClaudeConfigStore
from app.vendors.claude_code.core import encode_claude_project_dir
from app.vendors.claude_code.desktop_surface import ClaudeDesktopSurface

__all__ = [
    "ClaudeCliSurface",
    "ClaudeCodeAdapter",
    "ClaudeConfigStore",
    "ClaudeDesktopSurface",
    "encode_claude_project_dir",
]
