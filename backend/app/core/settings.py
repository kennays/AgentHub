"""Typed runtime settings resolved from environment variables (single source of truth)."""

from __future__ import annotations

import os
import secrets
import tempfile
from dataclasses import dataclass, field
from pathlib import Path

from app.core.logging_system import _is_running_under_pytest

PROJECT_ROOT = Path(__file__).resolve().parents[3]
FRONTEND_DIST_DIR = PROJECT_ROOT / "frontend" / "dist"
DEFAULT_DATA_DIR = PROJECT_ROOT / "data"
DEFAULT_DEV_ORIGINS = ("http://127.0.0.1:5173", "http://localhost:5173")


def _env_bool(name: str, default: bool) -> bool:
    raw = os.environ.get(name, "").strip().lower()
    if not raw:
        return default
    return raw not in ("0", "false", "no", "off")


def _env_int(name: str, default: int, *, minimum: int, maximum: int) -> int:
    raw = os.environ.get(name, "").strip()
    if not raw:
        return default
    try:
        return max(minimum, min(int(raw), maximum))
    except ValueError:
        return default


def _env_list(name: str) -> list[str]:
    raw = os.environ.get(name, "")
    return [p.strip().rstrip("/") for p in raw.split(",") if p.strip()]


def _default_data_dir() -> Path:
    raw = os.environ.get("AGENTHUB_DATA_DIR", "").strip()
    if not raw:
        if _is_running_under_pytest():
            return Path(tempfile.gettempdir()) / "agenthub_pytest_data"
        return DEFAULT_DATA_DIR
    p = Path(raw).expanduser()
    return p if p.is_absolute() else (PROJECT_ROOT / p)


@dataclass(frozen=True)
class SecuritySettings:
    """Local-API hardening knobs (see `app.api.security`)."""

    #: Extra browser origins allowed to call the API (the Vite dev server by default).
    allowed_origins: tuple[str, ...] = DEFAULT_DEV_ORIGINS
    #: Shared secret for non-browser clients (scripts, tests). Random per process unless pinned.
    api_token: str = field(default_factory=lambda: secrets.token_urlsafe(24))


@dataclass(frozen=True)
class AppSettings:
    data_dir: Path
    auto_index_on_startup: bool
    realtime_watch: bool
    watch_debounce_ms: int
    watch_max_wait_ms: int
    security: SecuritySettings

    @property
    def db_path(self) -> Path:
        return self.data_dir / "agenthub.sqlite"

    @classmethod
    def from_env(cls) -> AppSettings:
        under_pytest = _is_running_under_pytest()
        origins = _env_list("AGENTHUB_ALLOWED_ORIGINS") or list(DEFAULT_DEV_ORIGINS)
        token = os.environ.get("AGENTHUB_API_TOKEN", "").strip()
        security = SecuritySettings(
            allowed_origins=tuple(origins),
            **({"api_token": token} if token else {}),
        )
        return cls(
            data_dir=_default_data_dir(),
            auto_index_on_startup=_env_bool("AGENTHUB_AUTO_INDEX_ON_STARTUP", not under_pytest),
            realtime_watch=_env_bool("AGENTHUB_REALTIME_WATCH", not under_pytest),
            watch_debounce_ms=_env_int("AGENTHUB_WATCH_DEBOUNCE_MS", 1200, minimum=50, maximum=30_000),
            watch_max_wait_ms=_env_int("AGENTHUB_WATCH_MAX_WAIT_MS", 5000, minimum=100, maximum=60_000),
            security=security,
        )
