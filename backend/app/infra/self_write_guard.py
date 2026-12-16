"""Suppresses watchdog echoes caused by AgentHub's own writes (path- and scope-based, time-boxed)."""

from __future__ import annotations

import os
import threading
import time
from pathlib import Path


def _norm_key_path(path: Path | str) -> str:
    try:
        p = Path(path).resolve()
    except OSError:
        p = Path(path)
    s = str(p).replace("\\", "/")
    return s.lower() if os.name == "nt" else s


class SelfWriteGuard:
    """Suppresses redundant watchdog echoes caused by AgentHub's own writes."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._suppressed_paths: dict[str, float] = {}
        self._suppressed_scopes: dict[tuple[str, str, str], float] = {}

    def suppress_path(self, path: Path | str, duration_sec: float = 2.2) -> None:
        exp = time.monotonic() + duration_sec
        key = _norm_key_path(path)
        with self._lock:
            self._suppressed_paths[key] = exp

    def suppress_scope(self, kind: str, vendor: str, target: str = "", duration_sec: float = 2.2) -> None:
        exp = time.monotonic() + duration_sec
        with self._lock:
            self._suppressed_scopes[(kind, vendor, target.lower())] = exp

    def clear_scope(self, kind: str, vendor: str, target: str = "") -> None:
        with self._lock:
            self._suppressed_scopes.pop((kind, vendor, target.lower()), None)

    def is_path_suppressed(self, path: Path | str) -> bool:
        now = time.monotonic()
        key = _norm_key_path(path)
        with self._lock:
            self._prune_unlocked(now)
            for p_prefix, exp in self._suppressed_paths.items():
                if exp > now and (key == p_prefix or key.startswith(p_prefix + "/")):
                    return True
            return False

    def is_scope_suppressed(self, kind: str, vendor: str, target: str = "") -> bool:
        now = time.monotonic()
        t_low = target.lower()
        with self._lock:
            self._prune_unlocked(now)
            if self._suppressed_scopes.get((kind, vendor, t_low), 0.0) > now:
                return True
            if t_low and self._suppressed_scopes.get((kind, vendor, ""), 0.0) > now:
                return True
            return False

    def _prune_unlocked(self, now: float) -> None:
        if len(self._suppressed_paths) > 64:
            self._suppressed_paths = {k: v for k, v in self._suppressed_paths.items() if v > now}
        if len(self._suppressed_scopes) > 64:
            self._suppressed_scopes = {k: v for k, v in self._suppressed_scopes.items() if v > now}

