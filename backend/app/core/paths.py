"""Path-boundary helpers.

All "is this path inside an allowed root?" checks go through here. String-prefix checks
(`str(p).startswith(str(root))`) are unsafe because `~/.codex-evil` starts with `~/.codex`;
these helpers compare resolved path components instead.
"""

from __future__ import annotations

from collections.abc import Iterable
from pathlib import Path

from app.core.errors import AccessDeniedError


def _resolve(path: Path | str) -> Path:
    p = Path(path).expanduser()
    try:
        return p.resolve()
    except OSError:
        return p.absolute()


def is_within(path: Path | str, root: Path | str) -> bool:
    """True when `path` is `root` itself or lives underneath it (after resolving symlinks / `..`)."""
    return _resolve(path).is_relative_to(_resolve(root))


def is_within_any(path: Path | str, roots: Iterable[Path | str]) -> bool:
    return any(is_within(path, r) for r in roots)


def resolve_within(path: Path | str, root: Path | str, *, what: str = "路径") -> Path:
    """Resolve `path` and assert it stays under `root`; raises `AccessDeniedError` otherwise."""
    resolved = _resolve(path)
    if not resolved.is_relative_to(_resolve(root)):
        raise AccessDeniedError(f"安全限制：{what} 必须位于 {_resolve(root)} 之内（收到 {resolved}）")
    return resolved
