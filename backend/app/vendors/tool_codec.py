"""Abstract contract and shared pure utilities for isolated per-vendor ToolCodecs.

Each vendor owns its own `ToolCodec` (`parse_to_canonical` + `emit_from_canonical`).
Adding a new vendor (e.g. Cursor, Windsurf, Cline) only requires implementing a new
`BaseVendorToolCodec` subclass without modifying other vendors or central heuristics.
"""

from __future__ import annotations

import importlib
import threading
from abc import ABC, abstractmethod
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


class ToolCodecRegistry:
    """The single process-wide registry of vendor ToolCodecs and declarative tool aliases.

    Codecs are stateless, so one registry serves every `HubManager`. Registration paths:
    - `VendorRegistry.register(plugin)` registers `plugin.tool_codec` automatically;
    - built-in codecs are bootstrapped lazily from `BUILTIN_CODEC_LOADER` so pure helpers
      such as `translate_tool_call(...)` work even before any plugin instance exists.
    """

    #: "module:function" returning `dict[vendor_id, BaseVendorToolCodec]`; resolved lazily to avoid import cycles.
    BUILTIN_CODEC_LOADER = "app.vendors.builtin:builtin_tool_codecs"

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._codecs: dict[str, BaseVendorToolCodec] = {}
        self._aliases: dict[str, dict[str, str]] = {}
        self._target_names: dict[str, dict[str, str]] = {}
        self._owned_tools: dict[str, set[str]] = {}
        self._bootstrapped = False

    def _ensure_bootstrapped(self) -> None:
        if self._bootstrapped:
            return
        with self._lock:
            if self._bootstrapped:
                return
            self._bootstrapped = True
            mod_name, _, fn_name = self.BUILTIN_CODEC_LOADER.partition(":")
            loader = getattr(importlib.import_module(mod_name), fn_name)
            for vendor_id, codec in loader().items():
                self._codecs.setdefault(vendor_id, codec)

    def register(
        self,
        vendor: str,
        codec: BaseVendorToolCodec,
        *,
        tool_aliases: dict[str, list[str]] | None = None,
        target_names: dict[str, str] | None = None,
    ) -> None:
        key = str(vendor).strip().lower()
        if not key:
            raise ValueError("vendor key must not be empty")
        self._ensure_bootstrapped()
        with self._lock:
            self._codecs[key] = codec
            if tool_aliases:
                alias_map = self._aliases.setdefault(key, {})
                owned = self._owned_tools.setdefault(key, set())
                for canon_kind, names in tool_aliases.items():
                    for raw_n in names:
                        alias_map[raw_n] = canon_kind
                        owned.add(raw_n)
            if target_names:
                self._target_names.setdefault(key, {}).update(target_names)

    def unregister(self, vendor: str) -> None:
        key = str(vendor).strip().lower()
        with self._lock:
            self._codecs.pop(key, None)
            self._aliases.pop(key, None)
            self._target_names.pop(key, None)
            self._owned_tools.pop(key, None)

    def get(self, vendor: str) -> BaseVendorToolCodec | None:
        self._ensure_bootstrapped()
        return self._codecs.get(str(vendor).strip().lower())

    def vendors(self) -> list[str]:
        self._ensure_bootstrapped()
        return list(self._codecs)

    def alias_for(self, vendor: str, raw_name: str) -> str | None:
        return self._aliases.get(vendor, {}).get(raw_name)

    def alias_any(self, raw_name: str) -> str | None:
        for alias_map in self._aliases.values():
            if raw_name in alias_map:
                return alias_map[raw_name]
        return None

    def target_name(self, vendor: str, canonical_kind: str) -> str | None:
        return self._target_names.get(vendor, {}).get(canonical_kind)

    def owners_of(self, raw_name: str) -> list[str]:
        return [v for v, owned in self._owned_tools.items() if raw_name in owned]


TOOL_CODECS = ToolCodecRegistry()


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
