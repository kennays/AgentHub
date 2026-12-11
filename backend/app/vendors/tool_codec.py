"""Abstract contract and shared pure utilities for isolated per-vendor ToolCodecs.

Each vendor owns its own `ToolCodec` (`parse_to_canonical` + `emit_from_canonical`).
Adding a new vendor (e.g. Cursor, Windsurf, Cline) only requires implementing a new
`BaseVendorToolCodec` subclass without modifying other vendors or central heuristics.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from pathlib import Path
from typing import Any

from app.models.tool_ir import CanonicalEditHunk, CanonicalToolInput


class BaseVendorToolCodec(ABC):
    """Per-vendor bidirectional adapter between native tool arguments and `CanonicalToolInput`."""

    vendor: str

    @abstractmethod
    def parse_to_canonical(
        self,
        canonical_kind: str,
        raw_name: str,
        inp: dict[str, Any],
        *,
        cwd: str = "",
    ) -> CanonicalToolInput:
        """Parse THIS vendor's native tool parameters into vendor-agnostic `CanonicalToolInput`."""

    @abstractmethod
    def emit_from_canonical(
        self,
        canonical: CanonicalToolInput,
        *,
        default_target_name: str,
    ) -> tuple[str, dict[str, Any]]:
        """Emit THIS vendor's native `(tool_name, tool_input_dict)` from `CanonicalToolInput`."""


def collect_extra_args(inp: dict[str, Any], consumed_keys: set[str]) -> dict[str, Any]:
    """Preserve unconsumed vendor-specific parameters so new vendor fields are never dropped."""
    return {k: v for k, v in inp.items() if k not in consumed_keys and v is not None}


def resolve_against_cwd(path_val: str | None, cwd: str = "") -> str | None:
    """Resolve a workspace-relative path against `cwd` when `cwd` is an absolute path."""
    if not isinstance(path_val, str):
        return None
    cleaned = path_val.strip()
    if not cleaned:
        return None
    # Already absolute (Windows drive, UNC, or POSIX root)
    if (len(cleaned) >= 2 and cleaned[1] == ":") or cleaned.startswith(("/", "\\\\")):
        return cleaned
    if cwd and ((len(cwd) >= 2 and cwd[1] == ":") or cwd.startswith(("/", "\\\\"))):
        sep = "\\" if ("\\" in cwd and "/" not in cwd) else "/"
        base = cwd.rstrip("/\\")
        rel = cleaned
        while rel.startswith(("./", ".\\")):
            rel = rel[2:]
        if rel in ("", "."):
            return base
        rel_norm = rel.replace("/", "\\") if sep == "\\" else rel.replace("\\", "/")
        return f"{base}{sep}{rel_norm}"
    return cleaned


def parse_unified_diff_hunks(diff_text: str) -> list[CanonicalEditHunk]:
    """Parse standard unified diff / V4A `@@` hunks into `CanonicalEditHunk` pairs."""
    hunks: list[CanonicalEditHunk] = []
    in_hunk = False
    old_lines: list[str] = []
    new_lines: list[str] = []

    def flush_hunk() -> None:
        nonlocal old_lines, new_lines
        if old_lines or new_lines:
            o_txt = "\n".join(old_lines)
            n_txt = "\n".join(new_lines)
            if o_txt != n_txt or o_txt or n_txt:
                hunks.append(CanonicalEditHunk(old_string=o_txt, new_string=n_txt))
        old_lines = []
        new_lines = []

    for raw_ln in diff_text.splitlines():
        ln = raw_ln.rstrip("\r")
        if ln.startswith(("*** End Patch", "*** Update File:", "*** Add File:", "*** Delete File:")):
            if in_hunk:
                flush_hunk()
                in_hunk = False
            continue
        if ln.startswith("@@"):
            if in_hunk:
                flush_hunk()
            in_hunk = True
            continue
        if not in_hunk:
            if ln.startswith(("--- ", "+++ ", "diff --git ", "index ")):
                continue
            if ln.startswith(("-", "+")):
                in_hunk = True
            else:
                continue

        if ln.startswith("\\ No newline at end of file"):
            continue
        if ln.startswith("-"):
            old_lines.append(ln[1:])
        elif ln.startswith("+"):
            new_lines.append(ln[1:])
        elif ln.startswith(" "):
            old_lines.append(ln[1:])
            new_lines.append(ln[1:])
        elif ln == "":
            old_lines.append("")
            new_lines.append("")

    if in_hunk:
        flush_hunk()
    return hunks
