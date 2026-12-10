"""AgentHub vendor adapters package (unified IR -> shared vendor core -> forked CLI & Desktop surfaces)."""

from app.adapters.antigravity import (
    AntigravityAdapter,
    AntigravityCliSurface,
    AntigravityConfigStore,
    AntigravityDesktopSurface,
)
from app.adapters.base import (
    BaseAgentAdapter,
    BaseSessionSurface,
    BaseVendorConfigStore,
    ComposedAgentAdapter,
    SurfaceKind,
)
from app.adapters.claude_code import (
    ClaudeCliSurface,
    ClaudeCodeAdapter,
    ClaudeConfigStore,
    ClaudeDesktopSurface,
)
from app.adapters.codex import (
    CodexAdapter,
    CodexCliSurface,
    CodexConfigStore,
    CodexDesktopSurface,
)

__all__ = [
    "AntigravityAdapter",
    "AntigravityCliSurface",
    "AntigravityConfigStore",
    "AntigravityDesktopSurface",
    "BaseAgentAdapter",
    "BaseSessionSurface",
    "BaseVendorConfigStore",
    "ClaudeCliSurface",
    "ClaudeCodeAdapter",
    "ClaudeConfigStore",
    "ClaudeDesktopSurface",
    "CodexAdapter",
    "CodexCliSurface",
    "CodexConfigStore",
    "CodexDesktopSurface",
    "ComposedAgentAdapter",
    "SurfaceKind",
]
