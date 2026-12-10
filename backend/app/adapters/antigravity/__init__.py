"""Antigravity layered adapter package (shared core + forked CLI / Desktop surfaces + config store)."""

from app.adapters.antigravity.adapter import AntigravityAdapter
from app.adapters.antigravity.cli_surface import AntigravityCliSurface
from app.adapters.antigravity.config_store import AntigravityConfigStore
from app.adapters.antigravity.desktop_surface import AntigravityDesktopSurface

__all__ = [
    "AntigravityAdapter",
    "AntigravityCliSurface",
    "AntigravityConfigStore",
    "AntigravityDesktopSurface",
]
