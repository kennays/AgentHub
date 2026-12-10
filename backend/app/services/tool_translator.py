"""Config-driven Cross-Vendor Tool Name & Argument Schema Translator.

Loads tool alias definitions dynamically from `vendors/tool_spec/tool_mappings.json`
so future vendor tool additions only require editing JSON config rather than Python logic.
Unknown/new tools are preserved losslessly with all original arguments intact.
"""

from __future__ import annotations

import json
from functools import lru_cache
from pathlib import Path
from typing import Any

from app.core.schema_tolerant import DRIFT_REGISTRY
from app.models.ir import Vendor

_SPEC_PATH = Path(__file__).resolve().parents[1] / "vendors" / "tool_spec" / "tool_mappings.json"


@lru_cache(maxsize=1)
def load_tool_mapping_spec() -> tuple[dict[str, str], dict[str, dict[str, str]]]:
    doc = json.loads(_SPEC_PATH.read_text(encoding="utf-8"))
    raw_to_canon: dict[str, str] = {}
    for canon, aliases in (doc.get("canonical_aliases") or {}).items():
        for name in aliases:
            raw_to_canon[name] = canon
    target_names: dict[str, dict[str, str]] = doc.get("target_native_names") or {}
    return raw_to_canon, target_names


def reload_tool_mapping_spec() -> None:
    load_tool_mapping_spec.cache_clear()


def canonicalize_tool_name(raw_name: str | None, *, source_vendor: str | None = None) -> str:
    if not raw_name:
        return "Custom"
    if raw_name.startswith("mcp__") or raw_name.startswith("mcp_"):
        return "MCP"
    raw_to_canon, _ = load_tool_mapping_spec()
    canon = raw_to_canon.get(raw_name)
    if canon:
        return canon
    if source_vendor:
        DRIFT_REGISTRY.record(
            vendor=source_vendor,
            component="tool_spec",
            kind="unmapped_tool_name",
            identifier=raw_name,
        )
    return "Custom"


def _first_present(d: dict[str, Any], keys: list[str], default: Any = None) -> Any:
    for k in keys:
        if k in d and d[k] is not None:
            return d[k]
    return default


def _preserve_extra_args(source: dict[str, Any], consumed_keys: set[str]) -> dict[str, Any]:
    """Keep any newly added vendor tool parameters under `_extra_args` or pass-through."""
    return {k: v for k, v in source.items() if k not in consumed_keys and v is not None}


def translate_tool_call(
    raw_name: str | None,
    raw_input: dict[str, Any] | str | None,
    target_vendor: Vendor,
) -> tuple[str, dict[str, Any]]:
    """Translate a source tool name & input dictionary into target vendor's native idiom."""
    name = raw_name or "unknown_tool"
    if isinstance(raw_input, dict):
        inp = dict(raw_input)
    elif isinstance(raw_input, str):
        inp = {"raw_input": raw_input} if raw_input else {}
    else:
        inp = {}

    canonical = canonicalize_tool_name(name)
    if canonical in ("Custom", "MCP"):
        return name, inp

    _, target_names = load_tool_mapping_spec()
    target_name = target_names.get(target_vendor.value, {}).get(canonical, name)

    if canonical == "Bash":
        consumed = {"command", "cmd", "CommandLine", "script", "chars", "description", "toolSummary", "summary", "cwd", "workdir", "Cwd", "WaitMsBeforeAsync"}
        cmd = _first_present(inp, ["command", "cmd", "CommandLine", "script", "chars"], "")
        desc = _first_present(inp, ["description", "toolSummary", "summary"], "")
        cwd = _first_present(inp, ["cwd", "workdir", "Cwd"])
        extras = _preserve_extra_args(inp, consumed)
        if target_vendor == Vendor.CLAUDE:
            out: dict[str, Any] = {"command": cmd, **extras}
            if desc:
                out["description"] = desc
            return target_name, out
        if target_vendor == Vendor.CODEX:
            out = {"cmd": cmd, **extras}
            if cwd:
                out["workdir"] = cwd
            return target_name, out
        if target_vendor == Vendor.ANTIGRAVITY:
            return target_name, {
                "CommandLine": cmd,
                "toolSummary": desc or "Command execution",
                "WaitMsBeforeAsync": 5000,
                **extras,
            }

    if canonical == "Read":
        consumed = {"file_path", "filePath", "path", "Path", "AbsolutePath", "TargetFile", "offset", "StartLine", "start_line", "limit", "EndLine", "end_line"}
        fpath = _first_present(inp, ["file_path", "filePath", "path", "Path", "AbsolutePath", "TargetFile"], "")
        start = _first_present(inp, ["offset", "StartLine", "start_line"])
        limit = _first_present(inp, ["limit"])
        end = _first_present(inp, ["EndLine", "end_line"])
        extras = _preserve_extra_args(inp, consumed)
        if target_vendor == Vendor.CLAUDE:
            out = {"file_path": fpath, **extras}
            if isinstance(start, int):
                out["offset"] = start
            if isinstance(limit, int):
                out["limit"] = limit
            elif isinstance(start, int) and isinstance(end, int) and end >= start:
                out["limit"] = end - start + 1
            return target_name, out
        if target_vendor == Vendor.ANTIGRAVITY:
            out = {"Path": fpath, **extras}
            if isinstance(start, int):
                out["StartLine"] = start
            if isinstance(end, int):
                out["EndLine"] = end
            elif isinstance(start, int) and isinstance(limit, int):
                out["EndLine"] = start + limit - 1
            return target_name, out
        if target_vendor == Vendor.CODEX:
            out = {"path": fpath, **extras}
            if isinstance(start, int):
                out["offset"] = start
            if isinstance(limit, int):
                out["limit"] = limit
            return target_name, out

    if canonical == "Write":
        consumed = {"file_path", "filePath", "path", "Path", "TargetFile", "content", "Content", "CodeContent", "Overwrite"}
        fpath = _first_present(inp, ["file_path", "filePath", "path", "Path", "TargetFile"], "")
        content = _first_present(inp, ["content", "Content", "CodeContent"], "")
        extras = _preserve_extra_args(inp, consumed)
        if target_vendor == Vendor.CLAUDE:
            return target_name, {"file_path": fpath, "content": content, **extras}
        if target_vendor == Vendor.ANTIGRAVITY:
            return target_name, {"Path": fpath, "Content": content, "Overwrite": True, **extras}
        if target_vendor == Vendor.CODEX:
            return target_name, {"path": fpath, "content": content, **extras}

    if canonical == "Edit":
        fpath = _first_present(inp, ["file_path", "filePath", "path", "Path", "TargetFile"], "")
        old_s = _first_present(inp, ["old_string", "Target", "old_str", "TargetContent"])
        new_s = _first_present(inp, ["new_string", "Replacement", "new_str", "ReplacementContent"])
        patch_s = _first_present(inp, ["patch", "input", "raw_input"])
        if target_vendor == Vendor.CLAUDE and fpath and old_s is not None and new_s is not None:
            return target_name, {"file_path": fpath, "old_string": old_s, "new_string": new_s}
        if target_vendor == Vendor.ANTIGRAVITY and fpath and old_s is not None and new_s is not None:
            return target_name, {"Path": fpath, "Target": old_s, "Replacement": new_s}
        if target_vendor == Vendor.CODEX:
            if patch_s and not fpath:
                return "apply_patch", {"patch": patch_s}
            if fpath and old_s is not None and new_s is not None:
                pseudo_patch = (
                    f"*** Begin Patch\n*** Update File: {fpath}\n@@\n"
                    + "\n".join(f"-{line}" for line in str(old_s).splitlines())
                    + "\n"
                    + "\n".join(f"+{line}" for line in str(new_s).splitlines())
                    + "\n*** End Patch"
                )
                return "apply_patch", {"patch": pseudo_patch}

    if canonical == "WebSearch":
        q = _first_present(inp, ["query", "Query", "q"], "")
        return target_name, ({"query": q} if q else inp)

    if canonical == "WebFetch":
        u = _first_present(inp, ["url", "Url"], "")
        return target_name, ({"url": u} if u else inp)

    return target_name, inp
