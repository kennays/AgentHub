"""Antigravity layered adapter package (shared core + forked CLI / Desktop surfaces + config store)."""

from app.vendors.antigravity.adapter import AntigravityAdapter
from app.vendors.antigravity.cli_surface import AntigravityCliSurface
from app.vendors.antigravity.config_store import AntigravityConfigStore
from app.vendors.antigravity.desktop_surface import AntigravityDesktopSurface

__all__ = [
    "AntigravityAdapter",
    "AntigravityCliSurface",
    "AntigravityConfigStore",
    "AntigravityDesktopSurface",
]
