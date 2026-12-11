"""Hub-and-Spoke Cross-Vendor Tool Translator & Dynamic Vendor ToolCodec Registry.

Architecture:
1. Read Time (`normalize_source_tool_call`):
   Dispatches strictly to the source vendor's isolated `BaseVendorToolCodec.parse_to_canonical(...)`
   and runs `validate_canonical_tool_input(...)` (mandatory-field integrity gate + `DRIFT_REGISTRY`
   `unmapped_tool_param` alerting). No cross-vendor field-guessing lists exist here.
2. Write Time (`emit_target_tool_call` / `translate_tool_call`):
   Consumes the pre-normalized `CanonicalToolInput` from `IREvent.canonical_input` (or normalizes
   on-the-fly via the owner vendor's codec for standalone/legacy calls). If `canonical_input.valid`
   is `False` or the category is `Custom`/`MCP`, falls back gracefully to raw `(tool_name, tool_input)`
   passthrough instead of emitting broken empty parameters.
3. Zero-Touch Extensibility (`register_tool_codec`):
   Adding a 4th vendor (e.g. Cursor, Windsurf, Cline) only requires registering its `BaseVendorToolCodec`
   and declarative aliases — zero edits to existing vendor codecs or central dispatch logic.
"""

from __future__ import annotations

import json
from functools import lru_cache
from pathlib import Path
from typing import Any

from app.core.schema_tolerant import DRIFT_REGISTRY
from app.models.ir import Vendor
from app.models.tool_ir import CanonicalToolInput, validate_canonical_tool_input
from app.vendors.tool_codec import BaseVendorToolCodec

_SPEC_PATH = Path(__file__).resolve().parents[1] / "vendors" / "tool_spec" / "tool_mappings.json"

_CODECS: dict[str, BaseVendorToolCodec] = {}
_DYNAMIC_VENDOR_ALIASES: dict[str, dict[str, str]] = {}
_DYNAMIC_TARGET_NAMES: dict[str, dict[str, str]] = {}
_DYNAMIC_TOOL_OWNERS: dict[str, set[str]] = {}
_BUILTIN_CODECS_LOADED = False


def _vendor_key(vendor: Vendor | str | None) -> str:
    if vendor is None:
        return ""
    return vendor.value if isinstance(vendor, Vendor) else str(vendor).strip().lower()


def _coerce_input_dict(raw_input: dict[str, Any] | str | None) -> dict[str, Any]:
    if isinstance(raw_input, dict):
        return dict(raw_input)
    if isinstance(raw_input, str):
        return {"raw_input": raw_input} if raw_input else {}
    return {}


def _ensure_builtin_codecs() -> None:
    """Lazily register built-in vendor codecs at runtime to prevent circular module imports."""
    global _BUILTIN_CODECS_LOADED
    if _BUILTIN_CODECS_LOADED:
        return
    from app.adapters.antigravity.tool_codec import AntigravityToolCodec
    from app.adapters.claude_code.tool_codec import ClaudeToolCodec
    from app.adapters.codex.tool_codec import CodexToolCodec

    _CODECS.setdefault("claude", ClaudeToolCodec())
    _CODECS.setdefault("codex", CodexToolCodec())
    _CODECS.setdefault("antigravity", AntigravityToolCodec())
    _BUILTIN_CODECS_LOADED = True


def register_tool_codec(
    vendor: Vendor | str,
    codec: BaseVendorToolCodec,
    *,
    tool_aliases: dict[str, list[str]] | None = None,
    target_names: dict[str, str] | None = None,
) -> None:
    """Register (or hot-swap) an isolated vendor `ToolCodec` and optional declarative tool mappings."""
    _ensure_builtin_codecs()
    v_key = _vendor_key(vendor)
    if not v_key:
        raise ValueError("vendor key must not be empty")
    _CODECS[v_key] = codec
    if tool_aliases:
        alias_map = _DYNAMIC_VENDOR_ALIASES.setdefault(v_key, {})
        owned = _DYNAMIC_TOOL_OWNERS.setdefault(v_key, set())
        for canon_kind, names in tool_aliases.items():
            for raw_n in names:
                alias_map[raw_n] = canon_kind
                owned.add(raw_n)
    if target_names:
        t_map = _DYNAMIC_TARGET_NAMES.setdefault(v_key, {})
        t_map.update(target_names)


def unregister_tool_codec(vendor: Vendor | str) -> None:
    """Remove a dynamically registered vendor `ToolCodec` (used by plugin unload / tests)."""
    v_key = _vendor_key(vendor)
    _CODECS.pop(v_key, None)
    _DYNAMIC_VENDOR_ALIASES.pop(v_key, None)
    _DYNAMIC_TARGET_NAMES.pop(v_key, None)
    _DYNAMIC_TOOL_OWNERS.pop(v_key, None)


def get_tool_codec(vendor: Vendor | str) -> BaseVendorToolCodec | None:
    _ensure_builtin_codecs()
    return _CODECS.get(_vendor_key(vendor))


@lru_cache(maxsize=1)
def _load_full_spec() -> tuple[dict[str, str], dict[str, dict[str, str]], dict[str, list[str]]]:
    doc = json.loads(_SPEC_PATH.read_text(encoding="utf-8"))
    raw_to_canon: dict[str, str] = {}
    for canon, aliases in (doc.get("canonical_aliases") or {}).items():
        for name in aliases:
            raw_to_canon[name] = canon

    target_names: dict[str, dict[str, str]] = doc.get("target_native_names") or {}

    tool_to_owners: dict[str, list[str]] = {}
    for v_name, tool_list in (doc.get("vendor_tool_owners") or {}).items():
        v_norm = str(v_name).strip().lower()
        for tname in tool_list or []:
            owners = tool_to_owners.setdefault(str(tname), [])
            if v_norm not in owners:
                owners.append(v_norm)

    return raw_to_canon, target_names, tool_to_owners


def load_tool_mapping_spec() -> tuple[dict[str, str], dict[str, dict[str, str]]]:
    raw_to_canon, target_names, _ = _load_full_spec()
    return raw_to_canon, target_names


def reload_tool_mapping_spec() -> None:
    _load_full_spec.cache_clear()


def canonicalize_tool_name(raw_name: str | None, *, source_vendor: Vendor | str | None = None) -> str:
    if not raw_name:
        return "Custom"
    if raw_name.startswith("mcp__") or raw_name.startswith("mcp_"):
        return "MCP"

    v_key = _vendor_key(source_vendor)
    if v_key and v_key in _DYNAMIC_VENDOR_ALIASES:
        dyn_canon = _DYNAMIC_VENDOR_ALIASES[v_key].get(raw_name)
        if dyn_canon:
            return dyn_canon

    for alias_map in _DYNAMIC_VENDOR_ALIASES.values():
        if raw_name in alias_map:
            return alias_map[raw_name]

    raw_to_canon, _, _ = _load_full_spec()
    canon = raw_to_canon.get(raw_name)
    if canon:
        return canon

    if v_key:
        DRIFT_REGISTRY.record(
            vendor=v_key,
            component="tool_spec",
            kind="unmapped_tool_name",
            identifier=raw_name,
        )
    return "Custom"


def _resolve_target_native_name(target_key: str, canonical_kind: str, fallback_name: str) -> str:
    if target_key in _DYNAMIC_TARGET_NAMES and canonical_kind in _DYNAMIC_TARGET_NAMES[target_key]:
        return _DYNAMIC_TARGET_NAMES[target_key][canonical_kind]
    _, target_names, _ = _load_full_spec()
    return target_names.get(target_key, {}).get(canonical_kind, fallback_name)


def _candidate_owner_vendors(raw_name: str, *, exclude_last: str = "") -> list[str]:
    _ensure_builtin_codecs()
    _, _, spec_owners = _load_full_spec()
    candidates: list[str] = []
    for dyn_v, owned_names in _DYNAMIC_TOOL_OWNERS.items():
        if raw_name in owned_names and dyn_v not in candidates:
            candidates.append(dyn_v)
    for spec_v in spec_owners.get(raw_name, []):
        if spec_v not in candidates:
            candidates.append(spec_v)
    for reg_v in _CODECS:
        if reg_v not in candidates:
            candidates.append(reg_v)
    if exclude_last and exclude_last in candidates and len(candidates) > 1:
        candidates = [v for v in candidates if v != exclude_last] + [exclude_last]
    return candidates


def normalize_source_tool_call(
    source_vendor: Vendor | str,
    raw_name: str | None,
    raw_input: dict[str, Any] | str | None,
    *,
    cwd: str = "",
    record_drift: bool = True,
) -> tuple[str, CanonicalToolInput]:
    """Normalize a vendor's native tool call into `(canonical_kind, CanonicalToolInput)` AT READ TIME."""
    _ensure_builtin_codecs()
    v_key = _vendor_key(source_vendor)
    name = raw_name or "unknown_tool"
    inp = _coerce_input_dict(raw_input)
    canonical_kind = canonicalize_tool_name(name, source_vendor=v_key or None)

    if canonical_kind in ("Custom", "MCP"):
        return canonical_kind, CanonicalToolInput(
            tool_kind=canonical_kind,
            valid=True,
            extra_args=inp,
        )

    codec = _CODECS.get(v_key)
    if codec is not None:
        canonical = codec.parse_to_canonical(canonical_kind, name, inp, cwd=cwd)
    else:
        canonical = CanonicalToolInput(tool_kind=canonical_kind, extra_args=inp)

    validate_canonical_tool_input(
        canonical,
        source_vendor=v_key,
        raw_tool_name=name,
        raw_input=inp,
        record_drift=record_drift,
    )
    return canonical_kind, canonical


def emit_target_tool_call(
    target_vendor: Vendor | str,
    raw_name: str | None,
    raw_input: dict[str, Any] | str | None,
    *,
    canonical_input: CanonicalToolInput | None = None,
    source_vendor: Vendor | str | None = None,
    cwd: str = "",
) -> tuple[str, dict[str, Any], CanonicalToolInput]:
    """Emit `(target_tool_name, target_input_dict, resolved_canonical)` for `target_vendor`.

    Enforces the Mandatory-Field Integrity Gate: if `canonical_input.valid` is `False` (or the
    tool is `Custom`/`MCP`), preserves `(raw_name, raw_input_dict)` via lossless passthrough
    rather than emitting broken empty argument dictionaries.
    """
    _ensure_builtin_codecs()
    target_key = _vendor_key(target_vendor)
    src_key = _vendor_key(source_vendor)
    name = raw_name or "unknown_tool"
    inp = _coerce_input_dict(raw_input)

    if canonical_input is not None:
        canon = canonical_input.model_copy(deep=True)
        # Re-verify integrity in case an unvalidated CanonicalToolInput was constructed manually
        validate_canonical_tool_input(
            canon,
            source_vendor=src_key,
            raw_tool_name=name,
            raw_input=inp,
            record_drift=bool(src_key and canonical_input.valid),
        )
    elif src_key:
        _, canon = normalize_source_tool_call(
            src_key,
            name,
            raw_input,
            cwd=cwd,
            record_drift=True,
        )
    else:
        canon_kind = canonicalize_tool_name(name)
        if canon_kind in ("Custom", "MCP"):
            canon = CanonicalToolInput(tool_kind=canon_kind, valid=True, extra_args=inp)
        else:
            candidates = _candidate_owner_vendors(name, exclude_last=target_key)
            first_invalid: CanonicalToolInput | None = None
            chosen: CanonicalToolInput | None = None
            for cand_v in candidates:
                _, cand_canon = normalize_source_tool_call(
                    cand_v,
                    name,
                    raw_input,
                    cwd=cwd,
                    record_drift=False,
                )
                if cand_canon.valid:
                    chosen = cand_canon
                    break
                if first_invalid is None:
                    first_invalid = cand_canon
            canon = chosen or first_invalid or CanonicalToolInput(
                tool_kind=canon_kind,
                valid=False,
                missing_fields=["unmapped_vendor"],
                extra_args=inp,
            )

    if canon.tool_kind in ("Custom", "MCP") or not canon.valid:
        return name, inp, canon

    target_codec = _CODECS.get(target_key)
    if target_codec is None:
        return name, inp, canon

    default_target_name = _resolve_target_native_name(target_key, canon.tool_kind, name)
    tname, tinp = target_codec.emit_from_canonical(canon, default_target_name=default_target_name)
    return tname, tinp, canon


def translate_tool_call(
    raw_name: str | None,
    raw_input: dict[str, Any] | str | None,
    target_vendor: Vendor | str,
    *,
    canonical_input: CanonicalToolInput | None = None,
    source_vendor: Vendor | str | None = None,
    cwd: str = "",
) -> tuple[str, dict[str, Any]]:
    """Translate a tool call into `target_vendor`'s native `(tool_name, tool_input)` idiom."""
    tname, tinp, _ = emit_target_tool_call(
        target_vendor,
        raw_name,
        raw_input,
        canonical_input=canonical_input,
        source_vendor=source_vendor,
        cwd=cwd,
    )
    return tname, tinp


def build_codex_file_changes(
    raw_name: str | None,
    inp: dict[str, Any] | str | None,
    *,
    canonical_input: CanonicalToolInput | None = None,
    source_vendor: Vendor | str | None = None,
    cwd: str = "",
) -> list[dict[str, Any]]:
    """Project `CanonicalToolInput` (or raw Edit/Write input) into Codex Desktop `fileChange.changes`."""
    if isinstance(inp, dict) and isinstance(inp.get("changes"), list) and inp["changes"]:
        return list(inp["changes"])
    from app.adapters.codex.tool_codec import build_file_changes_from_canonical

    if canonical_input is not None and canonical_input.valid:
        return build_file_changes_from_canonical(canonical_input)
    _, _, canon = emit_target_tool_call(
        Vendor.CODEX,
        raw_name,
        inp,
        canonical_input=canonical_input,
        source_vendor=source_vendor,
        cwd=cwd,
    )
    return build_file_changes_from_canonical(canon)
