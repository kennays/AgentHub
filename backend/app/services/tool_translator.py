"""Config-driven Cross-Vendor Tool Name & Argument Schema Translator.

Loads tool alias definitions dynamically from `vendors/tool_spec/tool_mappings.json`
so future vendor tool additions only require editing JSON config rather than Python logic.
Covers bidirectional argument translation across all 14 canonical tool categories
(including Codex V4A `apply_patch` / SQLite `fileChange` <-> Claude `Edit`/`MultiEdit` <-> Antigravity `edit_file`).
Unknown/new tools and extra fields are preserved losslessly.
"""

from __future__ import annotations

import json
import re
from functools import lru_cache
from pathlib import Path
from typing import Any

from app.core.schema_tolerant import DRIFT_REGISTRY
from app.models.ir import Vendor

_SPEC_PATH = Path(__file__).resolve().parents[1] / "vendors" / "tool_spec" / "tool_mappings.json"
_V4A_HEADER_RE = re.compile(r"^\*\*\*\s+(Update|Add|Delete)\s+File:\s*(.+)$")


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
    """Keep any newly added vendor tool parameters pass-through."""
    return {k: v for k, v in source.items() if k not in consumed_keys and v is not None}


def _parse_unified_diff_hunks(diff_text: str) -> list[tuple[str, str]]:
    """Parse unified diff / V4A `@@` hunks into `(old_text, new_text)` replacement pairs."""
    hunks: list[tuple[str, str]] = []
    in_hunk = False
    old_lines: list[str] = []
    new_lines: list[str] = []

    def flush_hunk() -> None:
        nonlocal old_lines, new_lines
        if old_lines or new_lines:
            o_txt = "\n".join(old_lines)
            n_txt = "\n".join(new_lines)
            if o_txt != n_txt or o_txt or n_txt:
                hunks.append((o_txt, n_txt))
        old_lines = []
        new_lines = []

    for raw_ln in diff_text.splitlines():
        ln = raw_ln.rstrip("\r")
        if ln.startswith("*** End Patch") or ln.startswith("*** Update File:") or ln.startswith("*** Add File:") or ln.startswith("*** Delete File:"):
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


def _parse_v4a_patch(patch_text: str) -> tuple[str, list[tuple[str, str]], str]:
    """Parse Codex V4A `*** Begin Patch` string into `(file_path, hunks, op_kind)`."""
    fpath = ""
    op_kind = "update"
    body_lines: list[str] = []
    found_file = False

    for raw_ln in patch_text.splitlines():
        ln = raw_ln.rstrip("\r")
        m = _V4A_HEADER_RE.match(ln.strip())
        if m:
            if found_file:
                # Stop after first file block so primary file path & hunks stay aligned
                break
            found_file = True
            op_kind = m.group(1).lower()
            fpath = m.group(2).strip()
            continue
        if ln.strip() in ("*** Begin Patch", "*** End Patch"):
            continue
        if ln.strip().startswith("*** Move to:"):
            continue
        if found_file:
            body_lines.append(ln)

    if not fpath:
        return "", [], "update"

    if op_kind == "add":
        added = "\n".join(ln[1:] if ln.startswith("+") else ln for ln in body_lines)
        return fpath, [("", added)], "add"
    if op_kind == "delete":
        deleted = "\n".join(ln[1:] if ln.startswith("-") else ln for ln in body_lines)
        return fpath, [(deleted, "")], "delete"

    hunks = _parse_unified_diff_hunks("\n".join(body_lines))
    return fpath, hunks, "update"


def _extract_edit_operations(inp: dict[str, Any]) -> tuple[str, list[tuple[str, str]], str]:
    """Extract normalized `(file_path, [(old_str, new_str), ...], op_kind)` from any vendor's edit input."""
    fpath = str(_first_present(inp, ["file_path", "filePath", "path", "Path", "TargetFile"], "") or "")
    old_s = _first_present(inp, ["old_string", "Target", "old_str", "TargetContent"])
    new_s = _first_present(inp, ["new_string", "Replacement", "new_str", "ReplacementContent"])
    if fpath and old_s is not None and new_s is not None:
        return fpath, [(str(old_s), str(new_s))], "update"

    # Multi-edit lists (Claude `edits` or Antigravity `Edits` / `ReplacementChunks`)
    edits_list = _first_present(inp, ["edits", "Edits", "ReplacementChunks"])
    if fpath and isinstance(edits_list, list) and edits_list:
        hunks: list[tuple[str, str]] = []
        for item in edits_list:
            if isinstance(item, dict):
                o_val = _first_present(item, ["old_string", "Target", "old_str", "TargetContent"])
                n_val = _first_present(item, ["new_string", "Replacement", "new_str", "ReplacementContent"])
                if o_val is not None and n_val is not None:
                    hunks.append((str(o_val), str(n_val)))
        if hunks:
            return fpath, hunks, "update"

    # Codex SQLite `fileChange`: `{"changes": [{"path": "...", "kind": {"type": "update"|"add"|"delete"}, "diff": "..."}]}`
    changes = inp.get("changes")
    if isinstance(changes, list) and changes:
        first = next((c for c in changes if isinstance(c, dict) and c.get("path")), None)
        if first:
            c_path = str(first.get("path") or "")
            raw_kind = first.get("kind")
            if isinstance(raw_kind, dict):
                k_type = str(raw_kind.get("type") or "update").lower()
            elif isinstance(raw_kind, str):
                k_type = raw_kind.lower()
            else:
                k_type = "update"
            diff_str = str(first.get("diff") or "")
            if k_type == "add":
                return c_path, [("", diff_str)], "add"
            if k_type == "delete":
                return c_path, [(diff_str, "")], "delete"
            parsed_hunks = _parse_unified_diff_hunks(diff_str)
            if parsed_hunks:
                return c_path, parsed_hunks, "update"
            return c_path, [("", diff_str)], "update"

    # Codex V4A `apply_patch` string (`patch`, `input`, or `raw_input`)
    patch_s = _first_present(inp, ["patch", "input", "raw_input"])
    if isinstance(patch_s, str) and "*** " in patch_s:
        return _parse_v4a_patch(patch_s)
    if isinstance(patch_s, str) and fpath and "@@" in patch_s:
        return fpath, _parse_unified_diff_hunks(patch_s), "update"

    return fpath, [], "update"


def _format_v4a_patch(fpath: str, hunks: list[tuple[str, str]], op_kind: str = "update") -> str:
    if op_kind == "add":
        content = hunks[0][1] if hunks else ""
        plus_lines = "\n".join(f"+{ln}" for ln in content.splitlines())
        return f"*** Begin Patch\n*** Add File: {fpath}\n{plus_lines}\n*** End Patch"
    if op_kind == "delete":
        return f"*** Begin Patch\n*** Delete File: {fpath}\n*** End Patch"
    hunk_blocks: list[str] = []
    for old_s, new_s in hunks:
        minus_part = "\n".join(f"-{ln}" for ln in old_s.splitlines())
        plus_part = "\n".join(f"+{ln}" for ln in new_s.splitlines())
        parts = ["@@"]
        if minus_part:
            parts.append(minus_part)
        if plus_part:
            parts.append(plus_part)
        hunk_blocks.append("\n".join(parts))
    joined = "\n".join(hunk_blocks) or "@@"
    return f"*** Begin Patch\n*** Update File: {fpath}\n{joined}\n*** End Patch"


def build_codex_file_changes(raw_name: str | None, inp: dict[str, Any]) -> list[dict[str, Any]]:
    """Build Codex Desktop `thread_items` `fileChange.changes` list from any Edit or Write tool input."""
    if isinstance(inp.get("changes"), list) and inp["changes"]:
        return list(inp["changes"])
    canon = canonicalize_tool_name(raw_name)
    if canon == "Write":
        fpath = str(_first_present(inp, ["path", "file_path", "Path", "TargetFile"], "") or "")
        content = str(_first_present(inp, ["content", "Content", "CodeContent"], "") or "")
        if fpath:
            return [{"path": fpath, "kind": {"type": "add"}, "diff": content}]
    fpath, hunks, op_kind = _extract_edit_operations(inp)
    if not fpath:
        return []
    if op_kind == "add":
        return [{"path": fpath, "kind": {"type": "add"}, "diff": hunks[0][1] if hunks else ""}]
    if op_kind == "delete":
        return [{"path": fpath, "kind": {"type": "delete"}, "diff": hunks[0][0] if hunks else ""}]
    diff_chunks: list[str] = []
    for old_s, new_s in hunks:
        o_lines = [f"-{ln}" for ln in old_s.splitlines()]
        n_lines = [f"+{ln}" for ln in new_s.splitlines()]
        diff_chunks.append("@@\n" + "\n".join(o_lines + n_lines))
    return [
        {
            "path": fpath,
            "kind": {"type": "update", "move_path": None},
            "diff": "\n".join(diff_chunks),
        }
    ]


def _normalize_plan_items(inp: dict[str, Any]) -> list[tuple[str, str]]:
    """Normalize TodoWrite / update_plan / update_steps / update_focus items into `[(title, status)]`."""
    items_raw = _first_present(inp, ["todos", "plan", "steps"])
    normalized: list[tuple[str, str]] = []
    if isinstance(items_raw, list):
        for it in items_raw:
            if isinstance(it, dict):
                label = str(_first_present(it, ["content", "step", "title", "description", "text"], "") or "").strip()
                raw_st = str(it.get("status") or "pending").lower()
                if raw_st in ("done", "completed", "complete"):
                    st = "completed"
                elif raw_st in ("in_progress", "active", "running"):
                    st = "in_progress"
                elif raw_st in ("skipped", "failed"):
                    st = raw_st
                else:
                    st = "pending"
                if label:
                    normalized.append((label, st))
            elif isinstance(it, str) and it.strip():
                normalized.append((it.strip(), "pending"))
    elif isinstance(inp.get("focus"), str) and inp["focus"].strip():
        normalized.append((inp["focus"].strip(), "in_progress"))
    return normalized


def _normalize_questions(inp: dict[str, Any]) -> list[dict[str, Any]]:
    """Normalize AskUserQuestion / request_user_input / ask_question payloads."""
    q_list = inp.get("questions")
    raw_items: list[dict[str, Any]] = []
    if isinstance(q_list, list):
        raw_items = [q for q in q_list if isinstance(q, dict)]
    elif isinstance(_first_present(inp, ["question", "prompt"]), str):
        raw_items = [inp]

    normalized: list[dict[str, Any]] = []
    for idx, q in enumerate(raw_items):
        q_text = str(_first_present(q, ["question", "prompt", "text"], "") or "").strip()
        if not q_text:
            continue
        header = str(_first_present(q, ["header", "title", "id"], f"Q{idx + 1}") or f"Q{idx + 1}")[:24]
        multi = bool(_first_present(q, ["multiSelect", "is_multi_select", "multi_select"], False))
        opts_raw = q.get("options") if isinstance(q.get("options"), list) else []
        opts: list[tuple[str, str]] = []
        for opt in opts_raw:
            if isinstance(opt, dict):
                lbl = str(_first_present(opt, ["label", "value", "title", "text"], "") or "").strip()
                desc = str(opt.get("description") or "").strip()
                if lbl:
                    opts.append((lbl, desc))
            elif isinstance(opt, str) and opt.strip():
                opts.append((opt.strip(), ""))
        normalized.append(
            {
                "id": str(q.get("id") or f"q_{idx + 1}"),
                "header": header,
                "question": q_text,
                "multi": multi,
                "options": opts,
            }
        )
    return normalized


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

    # 1. Bash / Shell execution
    if canonical == "Bash":
        consumed = {
            "command", "cmd", "CommandLine", "script", "chars",
            "description", "toolSummary", "summary",
            "cwd", "workdir", "Cwd", "WaitMsBeforeAsync",
        }
        cmd = _first_present(inp, ["command", "cmd", "CommandLine", "script", "chars"], "")
        desc = _first_present(inp, ["description", "toolSummary", "summary"], "")
        cwd = _first_present(inp, ["cwd", "workdir", "Cwd"])
        wait_ms = _first_present(inp, ["WaitMsBeforeAsync"], 5000)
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
                "WaitMsBeforeAsync": wait_ms if isinstance(wait_ms, int) else 5000,
                **extras,
            }

    # 2. Read file
    if canonical == "Read":
        consumed = {
            "file_path", "filePath", "path", "Path", "AbsolutePath", "TargetFile",
            "offset", "StartLine", "start_line", "limit", "EndLine", "end_line",
        }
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
            elif isinstance(start, int) and isinstance(end, int) and end >= start:
                out["limit"] = end - start + 1
            return target_name, out

    # 3. Write / Create file
    if canonical == "Write":
        consumed = {
            "file_path", "filePath", "path", "Path", "TargetFile",
            "content", "Content", "CodeContent", "Overwrite",
        }
        fpath = _first_present(inp, ["file_path", "filePath", "path", "Path", "TargetFile"], "")
        content = _first_present(inp, ["content", "Content", "CodeContent"], "")
        extras = _preserve_extra_args(inp, consumed)
        if target_vendor == Vendor.CLAUDE:
            return target_name, {"file_path": fpath, "content": content, **extras}
        if target_vendor == Vendor.ANTIGRAVITY:
            return target_name, {"Path": fpath, "Content": content, "Overwrite": True, **extras}
        if target_vendor == Vendor.CODEX:
            return target_name, {"path": fpath, "content": content, **extras}

    # 4. Edit / Patch file (bidirectional across Edit, MultiEdit, edit_file, apply_patch, and SQLite fileChange)
    if canonical == "Edit":
        raw_patch = _first_present(inp, ["patch", "input", "raw_input"])
        if target_vendor == Vendor.CODEX and isinstance(raw_patch, str) and "*** Begin Patch" in raw_patch:
            return "apply_patch", {"patch": raw_patch}

        fpath, hunks, op_kind = _extract_edit_operations(inp)
        if target_vendor == Vendor.CODEX:
            if fpath and (hunks or op_kind == "delete"):
                return "apply_patch", {"patch": _format_v4a_patch(fpath, hunks, op_kind)}
            if isinstance(raw_patch, str) and raw_patch:
                return "apply_patch", {"patch": raw_patch}

        if target_vendor == Vendor.CLAUDE and fpath:
            if op_kind == "add" and hunks:
                return "Write", {"file_path": fpath, "content": hunks[0][1]}
            if len(hunks) == 1:
                return target_name, {"file_path": fpath, "old_string": hunks[0][0], "new_string": hunks[0][1]}
            if len(hunks) > 1:
                return "MultiEdit", {
                    "file_path": fpath,
                    "edits": [{"old_string": o, "new_string": n} for o, n in hunks],
                }

        if target_vendor == Vendor.ANTIGRAVITY and fpath:
            if op_kind == "add" and hunks:
                return "write_file", {"Path": fpath, "Content": hunks[0][1], "Overwrite": True}
            if len(hunks) == 1:
                return target_name, {"Path": fpath, "Target": hunks[0][0], "Replacement": hunks[0][1]}
            if len(hunks) > 1:
                return target_name, {
                    "Path": fpath,
                    "Edits": [{"Target": o, "Replacement": n} for o, n in hunks],
                }

    # 5. Grep / Content search
    if canonical == "Grep":
        consumed = {
            "pattern", "Query", "query", "regex",
            "path", "SearchPath", "dir", "directory",
            "glob", "include", "Includes",
            "-i", "CaseInsensitive", "case_insensitive",
            "FixedStrings", "IsRegex", "MatchPerLine",
        }
        pat = _first_present(inp, ["pattern", "Query", "query", "regex"], "")
        spath = _first_present(inp, ["path", "SearchPath", "dir", "directory"])
        inc = _first_present(inp, ["glob", "include", "Includes"])
        ci = _first_present(inp, ["-i", "CaseInsensitive", "case_insensitive"])
        extras = _preserve_extra_args(inp, consumed)
        inc_first = inc[0] if isinstance(inc, list) and inc else (inc if isinstance(inc, str) else None)
        inc_list = inc if isinstance(inc, list) else ([inc] if isinstance(inc, str) and inc else None)

        if target_vendor == Vendor.CLAUDE:
            out = {"pattern": pat, **extras}
            if spath:
                out["path"] = spath
            if inc_first:
                out["glob"] = inc_first
            if ci:
                out["-i"] = True
            return target_name, out
        if target_vendor == Vendor.CODEX:
            out = {"pattern": pat, **extras}
            if spath:
                out["path"] = spath
            if inc_first:
                out["include"] = inc_first
            return target_name, out
        if target_vendor == Vendor.ANTIGRAVITY:
            out = {"Query": pat, "SearchPath": spath or ".", **extras}
            if inc_list:
                out["Includes"] = inc_list
            if ci is not None:
                out["CaseInsensitive"] = bool(ci)
            return target_name, out

    # 6. Glob / File & directory discovery
    if canonical == "Glob":
        consumed = {
            "pattern", "Pattern", "glob", "query",
            "path", "SearchDirectory", "dir", "directory", "FolderPath",
            "Extensions", "MaxDepth", "FullPath",
        }
        pat = _first_present(inp, ["pattern", "Pattern", "glob", "query"])
        spath = _first_present(inp, ["path", "SearchDirectory", "dir", "directory", "FolderPath"])
        exts = inp.get("Extensions")
        if not pat and isinstance(exts, list) and exts:
            pat = f"*.{exts[0]}" if len(exts) == 1 else f"*.{{{','.join(str(e) for e in exts)}}}"
        extras = _preserve_extra_args(inp, consumed)

        if target_vendor == Vendor.CLAUDE:
            out = {"pattern": pat or "*", **extras}
            if spath:
                out["path"] = spath
            return target_name, out
        if target_vendor == Vendor.CODEX:
            out = {"path": spath or ".", **extras}
            if pat:
                out["pattern"] = pat
            return target_name, out
        if target_vendor == Vendor.ANTIGRAVITY:
            return target_name, {
                "SearchDirectory": spath or ".",
                "Pattern": pat or "*",
                **extras,
            }

    # 7. WebSearch
    if canonical == "WebSearch":
        consumed = {"query", "Query", "q", "domain", "allowed_domains"}
        q = _first_present(inp, ["query", "Query", "q"], "")
        dom = _first_present(inp, ["domain", "allowed_domains"])
        extras = _preserve_extra_args(inp, consumed)
        if not q:
            return target_name, inp
        if target_vendor == Vendor.CLAUDE:
            out = {"query": q, **extras}
            if dom:
                out["allowed_domains"] = dom if isinstance(dom, list) else [str(dom)]
            return target_name, out
        if target_vendor == Vendor.CODEX:
            return target_name, {"query": q, **extras}
        if target_vendor == Vendor.ANTIGRAVITY:
            out = {"query": q, **extras}
            if dom:
                out["domain"] = str(dom[0]) if isinstance(dom, list) and dom else str(dom)
            return target_name, out

    # 8. WebFetch
    if canonical == "WebFetch":
        consumed = {"url", "Url", "prompt", "Prompt"}
        u = _first_present(inp, ["url", "Url"], "")
        pr = _first_present(inp, ["prompt", "Prompt"])
        extras = _preserve_extra_args(inp, consumed)
        if not u:
            return target_name, inp
        if target_vendor == Vendor.CLAUDE:
            out = {"url": u, **extras}
            if pr:
                out["prompt"] = pr
            return target_name, out
        if target_vendor == Vendor.CODEX:
            return target_name, {"url": u, **extras}
        if target_vendor == Vendor.ANTIGRAVITY:
            return target_name, {"Url": u, **extras}

    # 9. Agent / Subagent invocation
    if canonical == "Agent":
        consumed = {
            "prompt", "Prompt", "message", "task", "instruction",
            "description", "Role", "role", "name",
            "subagent_type", "TypeName", "agent_type", "type",
        }
        prompt = _first_present(inp, ["prompt", "Prompt", "message", "task", "instruction"], "")
        role = _first_present(inp, ["description", "Role", "role", "name"], "")
        atype = _first_present(inp, ["subagent_type", "TypeName", "agent_type", "type"], "")
        extras = _preserve_extra_args(inp, consumed)
        if target_vendor == Vendor.CLAUDE:
            return target_name, {
                "description": role or "Subagent task",
                "prompt": prompt,
                "subagent_type": atype or "general-purpose",
                **extras,
            }
        if target_vendor == Vendor.CODEX:
            out = {"message": prompt, **extras}
            if atype:
                out["agent_type"] = atype
            return target_name, out
        if target_vendor == Vendor.ANTIGRAVITY:
            return target_name, {
                "TypeName": atype or "self",
                "Role": role or "Subagent Worker",
                "Prompt": prompt,
                **extras,
            }

    # 10. SendMessage (inter-agent messaging)
    if canonical == "SendMessage":
        consumed = {"to", "Recipient", "id", "agent_id", "target", "message", "Message", "content", "input"}
        recipient = _first_present(inp, ["to", "Recipient", "id", "agent_id", "target"], "")
        msg = _first_present(inp, ["message", "Message", "content", "input"], "")
        extras = _preserve_extra_args(inp, consumed)
        if target_vendor == Vendor.CLAUDE:
            return target_name, {"to": recipient, "message": msg, **extras}
        if target_vendor == Vendor.CODEX:
            return target_name, {"id": recipient, "message": msg, **extras}
        if target_vendor == Vendor.ANTIGRAVITY:
            return target_name, {"Recipient": recipient, "Message": msg, **extras}

    # 11. Plan / Todo / Steps checklist
    if canonical == "Plan":
        consumed = {"todos", "plan", "steps", "focus", "explanation"}
        plan_items = _normalize_plan_items(inp)
        explanation = inp.get("explanation")
        extras = _preserve_extra_args(inp, consumed)
        if not plan_items:
            return target_name, inp
        if target_vendor == Vendor.CLAUDE:
            return target_name, {
                "todos": [
                    {
                        "content": title,
                        "status": "pending" if st in ("skipped", "failed") else st,
                        "activeForm": title,
                    }
                    for title, st in plan_items
                ],
                **extras,
            }
        if target_vendor == Vendor.CODEX:
            out = {
                "plan": [
                    {
                        "step": title,
                        "status": "pending" if st in ("skipped", "failed") else st,
                    }
                    for title, st in plan_items
                ],
                **extras,
            }
            if isinstance(explanation, str) and explanation:
                out["explanation"] = explanation
            return target_name, out
        if target_vendor == Vendor.ANTIGRAVITY:
            return target_name, {
                "steps": [
                    {
                        "title": title,
                        "status": "done" if st == "completed" else st,
                    }
                    for title, st in plan_items
                ],
                **extras,
            }

    # 12. AskUserQuestion
    if canonical == "AskUserQuestion":
        consumed = {"questions", "question", "prompt", "options", "header", "multiSelect", "is_multi_select"}
        q_norm = _normalize_questions(inp)
        extras = _preserve_extra_args(inp, consumed)
        if not q_norm:
            return target_name, inp
        if target_vendor == Vendor.CLAUDE:
            return target_name, {
                "questions": [
                    {
                        "question": q["question"],
                        "header": q["header"][:12],
                        "multiSelect": q["multi"],
                        "options": [{"label": lbl, "description": desc} for lbl, desc in q["options"]],
                    }
                    for q in q_norm
                ],
                **extras,
            }
        if target_vendor == Vendor.CODEX:
            return target_name, {
                "questions": [
                    {
                        "id": q["id"],
                        "header": q["header"],
                        "question": q["question"],
                        "options": [{"label": lbl, "description": desc} for lbl, desc in q["options"]],
                    }
                    for q in q_norm
                ],
                **extras,
            }
        if target_vendor == Vendor.ANTIGRAVITY:
            return target_name, {
                "questions": [
                    {
                        "question": q["question"],
                        "is_multi_select": q["multi"],
                        "options": [lbl for lbl, _ in q["options"]],
                    }
                    for q in q_norm
                ],
                **extras,
            }

    # 13. ReadMediaFile / Image viewer
    if canonical == "ReadMediaFile":
        consumed = {"file_path", "filePath", "path", "Path", "image_path"}
        fpath = _first_present(inp, ["file_path", "filePath", "path", "Path", "image_path"], "")
        extras = _preserve_extra_args(inp, consumed)
        if target_vendor == Vendor.CLAUDE:
            return target_name, {"file_path": fpath, **extras}
        if target_vendor == Vendor.CODEX:
            return target_name, {"path": fpath, **extras}
        if target_vendor == Vendor.ANTIGRAVITY:
            return target_name, {"Path": fpath, **extras}

    # 14. Skill invocation
    if canonical == "Skill":
        consumed = {"skill", "name", "Skill", "args", "arguments"}
        sname = _first_present(inp, ["skill", "name", "Skill"], "")
        sargs = _first_present(inp, ["args", "arguments"])
        extras = _preserve_extra_args(inp, consumed)
        out = {"skill": sname, **extras} if sname else dict(inp)
        if sargs is not None and sname:
            out["args"] = sargs
        return target_name, out

    return target_name, inp
