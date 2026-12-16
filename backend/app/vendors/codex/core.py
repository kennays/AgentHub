"""Codex shared protocol core (shared across Codex CLI and Codex Desktop surfaces).

Owns Codex rollout JSONL message/tool/thinking/compaction codecs, unified IR assembly,
multi-turn conversation segmentation, semantic Desktop item projection (`fileChange`,
`mcpToolCall`, `webSearch`, `commandExecution`), and sidecar large-output relocation.
"""

from __future__ import annotations

import json
import re
import time
import uuid
from collections import deque
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from app.core.schema_tolerant import DRIFT_REGISTRY, heuristic_text_from_unknown
from app.models.ir import (
    EventKind,
    IREvent,
    IRSession,
    MediaBlock,
    MigrationRequest,
    Role,
    TargetSurface,
    TokenUsage,
)
from app.models.media import export_media_to_file
from app.models.tool_ir import CanonicalToolInput
from app.vendors.codex.media import media_to_codex_url
from app.vendors.codex.tool_codec import build_codex_file_changes
from app.vendors.common import (
    extract_markdown_local_media,
    extract_persisted_output_path,
    extract_tagged_media_from_text,
    extract_text,
    generate_uuid7,
    iter_jsonl_safe,
    media_from_data_or_url,
    normalize_path_str,
    project_name_from_path,
    relocate_external_tool_output,
    slice_active_compaction_window,
    valid_rfc3339,
)
from app.vendors.ids import BuiltinVendor
from app.vendors.tool_translator import (
    canonicalize_tool_name,
    emit_target_tool_call,
    normalize_source_tool_call,
)

PINNED_CODEX_VERSION = "0.148.0"
ROLLOUT_UUID_RE = re.compile(
    r"([0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12})", re.IGNORECASE
)
_KNOWN_NON_CONTENT_RESPONSE_ITEMS = {
    "additional_tools",
    "configuration_update",
    "token_count",
    "ghost_snapshot",
}


@dataclass(slots=True)
class PreparedCodexTurn:
    """Metadata for a single User->Assistant turn inside a migrated Codex thread."""

    turn_id: str
    rollout_ordinal: int
    rollout_end_ordinal: int
    rollout_byte_offset: int
    rollout_end_byte_offset: int
    started_at: int
    completed_at: int
    first_user_item_id: str | None = None
    final_agent_item_id: str | None = None


@dataclass(slots=True)
class PreparedCodexMigration:
    """Canonical prepared Codex migration bundle consumed independently by CLI and Desktop surfaces."""

    target_id: str
    turn_id: str
    turns: list[PreparedCodexTurn]
    target_cwd: Path
    title: str
    first_user_text: str
    git_branch: str | None
    now_sec: int
    now_ms: int
    now_iso: str
    rollout_dt: datetime
    desktop_meta: dict[str, Any]
    records: list[dict[str, Any]]
    jsonl_bytes: bytes
    # (turn_id, item_id, rollout_ordinal, created_at_ms, item_type, item_obj)
    projected_items: list[tuple[str, str, int, int, str, dict[str, Any]]]
    first_user_item_id: str | None
    final_agent_item_id: str | None
    thinking_migrated: int
    tools_translated: int
    media_migrated: int
    external_outputs_relocated: int
    compaction_applied: bool
    warnings: list[str] = field(default_factory=list)


def _materialize_codex_media_file(media: MediaBlock, media_dir: Path | None, stem: str) -> Path | None:
    """Resolve or materialize a local image file on disk for Codex Desktop's `localImage` / `local_image` items."""
    if media_dir is not None:
        return export_media_to_file(media, media_dir, stem)
    if media.local_path and Path(media.local_path).is_file():
        return Path(media.local_path)
    return None
def _extract_replacement_history_summary(rep_hist: Any) -> str:
    """Extract summary text from Codex `compacted.replacement_history` when `message` is empty."""
    if not isinstance(rep_hist, list):
        return ""
    parts: list[str] = []
    for item in rep_hist:
        if isinstance(item, dict):
            txt = extract_text(item.get("content") or item.get("text") or "")
            if txt.strip():
                parts.append(txt.strip())
        elif isinstance(item, str) and item.strip():
            parts.append(item.strip())
    return "\n\n".join(parts)


def parse_rollout_jsonl(path: Path) -> dict[str, Any]:
    """Parse a Codex rollout JSONL file (supports legacy, paginated, and history_base modes)."""
    records = list(iter_jsonl_safe(path))
    history_mode = "legacy"
    has_history_base = False
    cwd = ""
    cli_version = ""
    model = ""
    title = ""
    created_at: str | None = None
    updated_at: str | None = None
    usage = TokenUsage()

    for _, val in records:
        if val.get("type") == "session_meta":
            pl = val.get("payload") or {}
            if isinstance(pl, dict):
                history_mode = pl.get("history_mode") or history_mode
                if pl.get("history_base") is not None:
                    has_history_base = True
                cwd = cwd or str(pl.get("cwd") or "")
                cli_version = cli_version or str(pl.get("cli_version") or "")
                created_at = created_at or valid_rfc3339(pl.get("timestamp"))

    events: list[IREvent] = []
    # Rescue buffer for paginated rollouts where `C:\Temp\codex-clipboard-*.png` was deleted by OS
    # temp cleanup, while the adjacent `response_item` wire message still holds the inline `data:image/...`!
    wire_image_by_path: dict[str, str] = {}
    recent_wire_images: deque[str] = deque(maxlen=16)
    _wire_img_path_re = re.compile(r'<image\b[^>]*\bpath="([^"]+)"')

    for idx, val in records:
        rtype = val.get("type")
        ts = valid_rfc3339(val.get("timestamp"))
        if ts:
            if not created_at:
                created_at = ts
            updated_at = ts
        pl = val.get("payload") if isinstance(val.get("payload"), dict) else {}
        prov = {"record_index": idx, "record_type": rtype, "file": path.name}

        if rtype == "turn_context":
            model = model or str(pl.get("model") or "")
        elif rtype == "token_usage_record":
            tu = pl.get("total_token_usage") or pl.get("last_token_usage") or {}
            if isinstance(tu, dict) and tu.get("input_tokens"):
                usage.input_tokens = max(usage.input_tokens, int(tu.get("input_tokens") or 0))
                usage.output_tokens = max(usage.output_tokens, int(tu.get("output_tokens") or 0))
                usage.cache_read_tokens = max(usage.cache_read_tokens, int(tu.get("cached_input_tokens") or 0))
        elif rtype == "compacted":
            raw_msg = pl.get("message") if isinstance(pl.get("message"), str) else ""
            rep_txt = _extract_replacement_history_summary(pl.get("replacement_history"))
            msg_txt = raw_msg.strip() or rep_txt or "Codex context compacted"
            events.append(
                IREvent(
                    kind=EventKind.COMPACTION,
                    role=Role.SYSTEM,
                    timestamp=ts,
                    text=msg_txt,
                    compaction_meta={
                        "window_number": pl.get("window_number"),
                        "window_id": pl.get("window_id"),
                        "has_replacement_history": isinstance(pl.get("replacement_history"), list),
                    },
                    provenance=prov,
                )
            )
        elif rtype == "event_msg":
            etype = pl.get("type")
            if etype == "task_started" and isinstance(pl.get("model"), str):
                model = model or pl["model"]
            elif etype == "thread_name_updated":
                title = str(pl.get("thread_name") or pl.get("name") or title)
            elif etype == "item_completed" and history_mode == "paginated":
                item = pl.get("item") if isinstance(pl.get("item"), dict) else {}
                itype = item.get("type")
                if itype == "UserMessage":
                    tparts: list[str] = []
                    mlist: list[MediaBlock] = []
                    for blk in item.get("content") or []:
                        if isinstance(blk, dict):
                            bt = blk.get("type")
                            if bt == "text" and isinstance(blk.get("text"), str):
                                tparts.append(blk["text"])
                            elif bt in ("local_image", "localImage") and isinstance(blk.get("path"), str):
                                raw_lp = blk["path"]
                                lp_obj = Path(raw_lp)
                                if lp_obj.is_file():
                                    mb = media_from_data_or_url(raw_lp)
                                else:
                                    rescued_url = wire_image_by_path.pop(raw_lp.lower(), None) or (
                                        recent_wire_images.popleft() if recent_wire_images else None
                                    )
                                    if rescued_url:
                                        mb = media_from_data_or_url(rescued_url)
                                        if mb:
                                            mb.filename = lp_obj.name
                                    else:
                                        mb = media_from_data_or_url(raw_lp)
                                if mb:
                                    mlist.append(mb)
                            elif bt == "image":
                                mb = media_from_data_or_url(blk.get("url") or blk.get("image_url"))
                                if mb:
                                    mlist.append(mb)
                    txt = "\n".join(p for p in tparts if p).strip()
                    if txt or mlist:
                        events.append(
                            IREvent(
                                kind=EventKind.MESSAGE,
                                role=Role.USER,
                                timestamp=ts,
                                text=txt or "[Image]",
                                media=mlist,
                                provenance=prov,
                            )
                        )
                elif itype == "AgentMessage":
                    txt = extract_text(item.get("content"))
                    if txt.strip():
                        md_media = extract_markdown_local_media(txt)
                        events.append(
                            IREvent(
                                kind=EventKind.MESSAGE,
                                role=Role.ASSISTANT,
                                timestamp=ts,
                                text=txt,
                                media=md_media,
                                provenance=prov,
                            )
                        )
        elif rtype == "response_item":
            itype = pl.get("type")
            if itype == "message":
                rname = pl.get("role")
                if rname not in ("user", "assistant"):
                    continue
                role = Role.ASSISTANT if rname == "assistant" else Role.USER
                tparts = []
                mlist = []
                last_seen_wire_img_path: str | None = None
                for blk in pl.get("content") or []:
                    if isinstance(blk, dict):
                        bt = blk.get("type")
                        if bt in ("input_text", "output_text", "text") and isinstance(blk.get("text"), str):
                            tparts.append(blk["text"])
                            if role == Role.USER and "<image" in blk["text"]:
                                pm = _wire_img_path_re.search(blk["text"])
                                if pm:
                                    last_seen_wire_img_path = pm.group(1).strip().lower()
                        elif bt in ("input_image", "image"):
                            raw_iu = blk.get("image_url") or blk.get("url")
                            if role == Role.USER and isinstance(raw_iu, str) and raw_iu.startswith("data:"):
                                if last_seen_wire_img_path:
                                    wire_image_by_path[last_seen_wire_img_path] = raw_iu
                                    last_seen_wire_img_path = None
                                else:
                                    recent_wire_images.append(raw_iu)
                            mb = media_from_data_or_url(raw_iu)
                            if mb:
                                mlist.append(mb)
                txt = "\n".join(p for p in tparts if p).strip()
                if (
                    role == Role.ASSISTANT
                    and not mlist
                    and txt.startswith("<thinking>")
                    and txt.endswith("</thinking>")
                ):
                    inner_think = txt[len("<thinking>") : -len("</thinking>")].strip()
                    if inner_think:
                        events.append(
                            IREvent(
                                kind=EventKind.THINKING,
                                role=Role.ASSISTANT,
                                timestamp=ts,
                                text=inner_think,
                                provenance=prov,
                            )
                        )
                    continue
                if history_mode == "paginated":
                    continue
                if role == Role.ASSISTANT and txt:
                    for mm in extract_markdown_local_media(txt):
                        mlist.append(mm)
                if txt or mlist:
                    events.append(
                        IREvent(
                            kind=EventKind.MESSAGE,
                            role=role,
                            timestamp=ts,
                            text=txt or "[Image]",
                            media=mlist,
                            provenance=prov,
                        )
                    )
            elif itype == "reasoning":
                parts: list[str] = []
                for key in ("summary", "content"):
                    val = pl.get(key)
                    if isinstance(val, str) and val.strip():
                        parts.append(val.strip())
                    elif isinstance(val, list):
                        for s in val:
                            if isinstance(s, str) and s.strip():
                                parts.append(s.strip())
                            elif isinstance(s, dict) and isinstance(s.get("text"), str) and s["text"].strip():
                                parts.append(s["text"].strip())
                think_txt = "\n\n".join(parts)
                if think_txt:
                    events.append(
                        IREvent(
                            kind=EventKind.THINKING,
                            role=Role.ASSISTANT,
                            timestamp=ts,
                            text=think_txt,
                            provenance=prov,
                        )
                    )
            elif itype in ("function_call", "custom_tool_call"):
                tname = str(pl.get("name") or "unknown_tool")
                args_raw = pl.get("arguments", pl.get("input", {}))
                if isinstance(args_raw, str):
                    try:
                        args_parsed: dict[str, Any] | str = json.loads(args_raw)
                    except Exception:
                        args_parsed = args_raw
                else:
                    args_parsed = args_raw if isinstance(args_raw, dict) else {}
                canon_kind, canon_inp = normalize_source_tool_call(
                    "codex",
                    tname,
                    args_parsed,
                    cwd=cwd,
                )
                events.append(
                    IREvent(
                        kind=EventKind.TOOL_CALL,
                        role=Role.ASSISTANT,
                        timestamp=ts,
                        tool_name=tname,
                        canonical_tool=canon_kind,
                        canonical_input=canon_inp,
                        tool_call_id=str(pl.get("call_id") or pl.get("id") or ""),
                        tool_input=args_parsed,
                        provenance=prov,
                    )
                )
            elif itype in ("function_call_output", "custom_tool_call_output"):
                raw_call_id = pl.get("call_id")
                out_val = pl.get("output")
                res_text = extract_text(out_val)
                # Filter out Codex Desktop internal ambient UI state (e.g. in-app browser tab state)
                # which carries no `call_id` and is not an actual tool call result.
                if not raw_call_id and (
                    pl.get("namespace") == "agent"
                    or "internal_chat_message_metadata_passthrough" in pl
                    or "<in-app-browser-context" in res_text
                ):
                    continue
                res_media: list[MediaBlock] = []
                if isinstance(out_val, list):
                    for b in out_val:
                        if isinstance(b, dict) and b.get("type") in ("input_image", "image"):
                            mb = media_from_data_or_url(b.get("image_url") or b.get("url"))
                            if mb:
                                res_media.append(mb)
                res_text, tagged_media = extract_tagged_media_from_text(res_text)
                if tagged_media and not res_media:
                    res_media.extend(tagged_media)
                ext_out = extract_persisted_output_path(res_text)
                res_extra = {"external_output_path": ext_out} if ext_out else {}
                events.append(
                    IREvent(
                        kind=EventKind.TOOL_RESULT,
                        role=Role.TOOL,
                        timestamp=ts,
                        text=res_text,
                        tool_call_id=str(raw_call_id or ""),
                        media=res_media,
                        provenance=prov,
                        extra_fields=res_extra,
                    )
                )
            elif itype == "web_search_call":
                cid = str(pl.get("id") or f"ws_{idx}")
                action = pl.get("action") if isinstance(pl.get("action"), dict) else {}
                q_str = str(pl.get("query") or action.get("query") or action.get("url") or "")
                ws_inp = {"query": q_str}
                ws_kind, ws_canon = normalize_source_tool_call("codex", "web_search", ws_inp, cwd=cwd)
                events.append(
                    IREvent(
                        kind=EventKind.TOOL_CALL,
                        role=Role.ASSISTANT,
                        timestamp=ts,
                        tool_name="web_search",
                        canonical_tool=ws_kind,
                        canonical_input=ws_canon,
                        tool_call_id=cid,
                        tool_input=ws_inp,
                        provenance=prov,
                    )
                )
                events.append(
                    IREvent(
                        kind=EventKind.TOOL_RESULT,
                        role=Role.TOOL,
                        timestamp=ts,
                        tool_name="web_search",
                        canonical_tool="WebSearch",
                        tool_call_id=cid,
                        text=str(pl.get("status") or "completed"),
                        provenance=prov,
                    )
                )
            elif itype and itype not in _KNOWN_NON_CONTENT_RESPONSE_ITEMS:
                DRIFT_REGISTRY.record(
                    vendor="codex",
                    component="codex.jsonl.response_item",
                    kind="unknown_block_type",
                    identifier=str(itype),
                    sample_keys=list(pl.keys()),
                    source_hint=path.name,
                )
                events.append(
                    IREvent(
                        kind=EventKind.EXTENSION,
                        role=Role.ASSISTANT,
                        timestamp=ts,
                        text=heuristic_text_from_unknown(pl, f"codex:{itype}"),
                        provenance=prov,
                        extra_fields={"raw_payload": pl},
                    )
                )

    return {
        "events": events,
        "has_history_base": has_history_base,
        "model": model,
        "cli_version": cli_version,
        "cwd": cwd,
        "title": title,
        "created_at": created_at,
        "updated_at": updated_at,
        "usage": usage,
    }


def parse_rollout_files(paths: list[Path]) -> dict[str, Any] | None:
    """Parse and chronologically merge one or more rollout JSONL segments for a Codex thread."""
    if not paths:
        return None
    if len(paths) == 1:
        return parse_rollout_jsonl(paths[0])

    parsed_segments = [parse_rollout_jsonl(p) for p in paths]
    latest = parsed_segments[-1]
    # If the newest rollout is not a delta (`has_history_base`) and already has >= events of earlier segments,
    # Codex rewrote a full snapshot; otherwise merge chronological segments avoiding duplicate call_ids/messages.
    total_earlier = sum(len(seg["events"]) for seg in parsed_segments[:-1])
    if not latest.get("has_history_base") and len(latest["events"]) >= total_earlier:
        return latest

    merged_events: list[IREvent] = []
    seen_sigs: set[tuple[str, str, str, str]] = set()
    usage = TokenUsage()
    created_at: str | None = None
    updated_at: str | None = None
    model = ""
    cli_version = ""
    cwd = ""
    title = ""

    for seg in parsed_segments:
        created_at = created_at or seg.get("created_at")
        updated_at = seg.get("updated_at") or updated_at
        model = seg.get("model") or model
        cli_version = seg.get("cli_version") or cli_version
        cwd = seg.get("cwd") or cwd
        title = seg.get("title") or title
        seg_u: TokenUsage = seg["usage"]
        usage.input_tokens = max(usage.input_tokens, seg_u.input_tokens)
        usage.output_tokens = max(usage.output_tokens, seg_u.output_tokens)
        usage.cache_read_tokens = max(usage.cache_read_tokens, seg_u.cache_read_tokens)
        for ev in seg["events"]:
            sig = (ev.kind.value, ev.role.value, ev.tool_call_id or "", (ev.text or "")[:120])
            if sig in seen_sigs and (ev.tool_call_id or ev.text):
                continue
            seen_sigs.add(sig)
            merged_events.append(ev)

    return {
        "events": merged_events,
        "has_history_base": any(s.get("has_history_base") for s in parsed_segments),
        "model": model,
        "cli_version": cli_version,
        "cwd": cwd,
        "title": title,
        "created_at": created_at,
        "updated_at": updated_at,
        "usage": usage,
    }


def assemble_codex_ir_session(
    session_id: str,
    *,
    meta: dict[str, Any],
    jsonl_files: list[Path],
    jsonl_sess: dict[str, Any] | None,
    sqlite_events: list[IREvent],
    default_sqlite_source_path: str,
) -> IRSession:
    """Reconcile CLI JSONL rollout stream and Desktop SQLite history projection into a single IRSession."""
    events: list[IREvent] = []
    storage_channel = "sqlite"
    source_path = default_sqlite_source_path
    model = ""
    cli_version = ""
    cwd = meta.get("cwd") or ""
    title = meta.get("title") or ""
    created_at = meta.get("created_at")
    updated_at = meta.get("updated_at")
    usage = TokenUsage()

    if jsonl_sess and sqlite_events:
        j_events: list[IREvent] = jsonl_sess["events"]
        j_msgs = sum(1 for e in j_events if e.kind == EventKind.MESSAGE)
        s_msgs = sum(1 for e in sqlite_events if e.kind == EventKind.MESSAGE)
        events = sqlite_events if (jsonl_sess.get("has_history_base") and s_msgs > j_msgs) else j_events
        storage_channel = "sqlite+jsonl"
        source_path = str(jsonl_files[-1])
    elif jsonl_sess:
        events = jsonl_sess["events"]
        storage_channel = "jsonl"
        source_path = str(jsonl_files[-1])
    else:
        events = sqlite_events

    if jsonl_sess:
        model = jsonl_sess.get("model") or model
        cli_version = jsonl_sess.get("cli_version") or cli_version
        cwd = cwd or jsonl_sess.get("cwd") or ""
        title = title or jsonl_sess.get("title") or ""
        created_at = created_at or jsonl_sess.get("created_at")
        updated_at = jsonl_sess.get("updated_at") or updated_at
        usage = jsonl_sess.get("usage") or usage

    for idx, ev in enumerate(events):
        ev.index = idx

    first_user = next((e.text for e in events if e.kind == EventKind.MESSAGE and e.role == Role.USER and e.text), "")
    if not title:
        title = first_user.splitlines()[0][:80] if first_user else f"Codex Thread {session_id[:8]}"
    if not created_at and events:
        created_at = next((e.timestamp for e in events if e.timestamp), None)
    if not updated_at and events:
        updated_at = next((e.timestamp for e in reversed(events) if e.timestamp), created_at)

    norm_cwd = normalize_path_str(cwd)
    return IRSession(
        id=session_id,
        vendor=BuiltinVendor.CODEX,
        title=title,
        project_path=norm_cwd,
        project_name=project_name_from_path(norm_cwd),
        git_branch=meta.get("git_branch") or "",
        model=model,
        cli_version=cli_version,
        created_at=created_at,
        updated_at=updated_at,
        event_count=len(events),
        message_count=sum(1 for e in events if e.kind == EventKind.MESSAGE),
        tool_call_count=sum(1 for e in events if e.kind == EventKind.TOOL_CALL),
        thinking_count=sum(1 for e in events if e.kind == EventKind.THINKING),
        compaction_count=sum(1 for e in events if e.kind == EventKind.COMPACTION),
        extension_count=sum(1 for e in events if e.kind == EventKind.EXTENSION),
        has_media=any(bool(e.media) for e in events),
        is_archived=bool(meta.get("is_archived")),
        source_path=source_path,
        storage_channel=storage_channel,
        snippet=(first_user[:160] if first_user else title),
        token_usage=usage,
        events=events,
    )


def resolve_codex_target_cwd(source_session: IRSession, request: MigrationRequest, target_id: str) -> Path:
    raw_cwd = (request.target_cwd or source_session.project_path or "").strip()
    if raw_cwd:
        return Path(raw_cwd.replace("/", "\\") if ":" in raw_cwd else raw_cwd)
    today_str = datetime.now().strftime("%Y-%m-%d")
    target_cwd = Path.home() / "Documents" / "Codex" / today_str / f"mig-{target_id[-6:]}"
    target_cwd.mkdir(parents=True, exist_ok=True)
    return target_cwd


def _iso_to_epoch_sec(iso_ts: str, fallback_sec: int) -> int:
    try:
        return int(datetime.fromisoformat(iso_ts.replace("Z", "+00:00")).timestamp())
    except Exception:
        return fallback_sec


def _project_codex_desktop_tool_item(
    *,
    cid: str,
    canonical_kind: str,
    canonical_input: CanonicalToolInput | None,
    source_vendor: str | None,
    tname: str,
    tinp: dict[str, Any],
    raw_tool_name: str | None,
    raw_tool_input: dict[str, Any] | str | None,
    out_str: str,
    is_error: bool,
    resolved_cwd: Path,
) -> tuple[str, dict[str, Any]]:
    """Project a migrated tool execution into its native Codex Desktop `thread_items` type."""
    status_str = "failed" if is_error else "completed"

    # 1. File Edit / Write -> native `fileChange` card
    if canonical_kind in ("Edit", "Write") or tname in ("apply_patch", "write_file"):
        src_dict = raw_tool_input if isinstance(raw_tool_input, dict) else tinp
        changes = build_codex_file_changes(
            raw_tool_name or tname,
            src_dict,
            canonical_input=canonical_input,
            source_vendor=source_vendor,
            cwd=str(resolved_cwd),
        )
        if not changes and tinp != src_dict:
            changes = build_codex_file_changes(tname, tinp, source_vendor="codex", cwd=str(resolved_cwd))
        if changes:
            return "fileChange", {
                "type": "fileChange",
                "id": cid,
                "changes": changes,
                "status": status_str,
            }

    # 2. MCP tool call -> native `mcpToolCall` card (note: Codex Rust expects `error` as null or structured object, never raw str)
    if canonical_kind == "MCP" or tname.startswith("mcp__") or tname.startswith("mcp_"):
        parts = tname.split("__")
        if len(parts) >= 3 and parts[0] == "mcp":
            srv, tl = parts[1], "__".join(parts[2:])
        else:
            srv, tl = "mcp", tname
        return "mcpToolCall", {
            "type": "mcpToolCall",
            "id": cid,
            "server": srv,
            "environmentId": "local",
            "tool": tl,
            "status": status_str,
            "arguments": tinp,
            "appContext": None,
            "mcpAppUi": None,
            "pluginId": None,
            "readOnlyHint": None,
            "result": {"content": [{"type": "text", "text": out_str}], "structuredContent": None},
            "error": None,
            "durationMs": 0,
        }

    # 3. Web search -> native `webSearch` card (includes required `action` struct for Rust serde)
    if canonical_kind == "WebSearch" or tname == "web_search":
        q_str = str(tinp.get("query") or "")
        is_url_open = q_str.startswith(("http://", "https://"))
        action_obj: dict[str, Any] = (
            {"type": "openPage", "url": q_str}
            if is_url_open
            else {"type": "search", "query": q_str, "queries": None}
        )
        return "webSearch", {
            "type": "webSearch",
            "id": cid,
            "query": q_str,
            "action": action_obj,
            "results": (
                [
                    {
                        "type": "text_result",
                        "domain": "web",
                        "ref_id": cid[:12],
                        "snippet": out_str[:3000],
                        "title": q_str or "Search",
                        "url": q_str if is_url_open else "https://search.local",
                    }
                ]
                if out_str
                else []
            ),
        }

    # 4. Bash & general CLI/file inspection tools -> `commandExecution`
    cmd_val = tinp.get("cmd") or tinp.get("command")
    if isinstance(cmd_val, str) and cmd_val.strip():
        cmd_display = cmd_val.strip()
    elif canonical_kind == "Read" and tinp.get("path"):
        cmd_display = f"read_file {tinp['path']}"
    elif canonical_kind == "Grep" and tinp.get("pattern"):
        scope = f" {tinp['path']}" if tinp.get("path") else ""
        cmd_display = f"grep_files {tinp['pattern']}{scope}"
    elif canonical_kind == "Glob":
        pat = f" {tinp['pattern']}" if tinp.get("pattern") else ""
        cmd_display = f"list_dir {tinp.get('path', '.')}{pat}"
    else:
        cmd_display = f"{tname}({json.dumps(tinp, ensure_ascii=False)[:120]})"

    return "commandExecution", {
        "type": "commandExecution",
        "id": cid,
        "pluginId": None,
        "scriptPath": None,
        "command": cmd_display,
        "cwd": str(tinp.get("workdir") or resolved_cwd),
        "status": status_str,
        "commandActions": [],
        "aggregatedOutput": out_str,
        "exitCode": 1 if is_error else 0,
        "durationMs": 0,
    }


def prepare_codex_migration_payload(
    source_session: IRSession,
    request: MigrationRequest,
    *,
    target_id: str | None = None,
    target_cwd: Path | None = None,
    desktop_meta: dict[str, Any] | None = None,
    target_home: Path | None = None,
) -> PreparedCodexMigration:
    """Build multi-turn canonical Codex records & semantically projected Desktop items from IRSession."""
    rollout_dt = datetime.now()
    now_ms = int(time.time() * 1000)
    now_sec = now_ms // 1000
    now_iso = datetime.fromtimestamp(now_ms / 1000.0, tz=UTC).isoformat().replace("+00:00", "Z")

    resolved_id = target_id or generate_uuid7(now_ms)
    resolved_cwd = target_cwd or resolve_codex_target_cwd(source_session, request, resolved_id)
    title = request.custom_title or f"[{source_session.vendor}→codex] {source_session.title}"
    dmeta = desktop_meta or {
        "creator_user_id": None,
        "creator_account_id": None,
        "cli_version": PINNED_CODEX_VERSION,
        "model": "gpt-5.4",
        "project_id": None,
    }

    events, compaction_applied = slice_active_compaction_window(list(source_session.events))

    sidecar_tool_results_dir: Path | None = None
    sidecar_media_dir: Path | None = None
    if target_home is not None:
        session_sidecar_root = (
            target_home
            / "sessions"
            / rollout_dt.strftime("%Y")
            / rollout_dt.strftime("%m")
            / rollout_dt.strftime("%d")
            / resolved_id
        )
        sidecar_tool_results_dir = session_sidecar_root / "tool-results"
        sidecar_media_dir = session_sidecar_root / "media"

    is_cli_only = request.target_surface == TargetSurface.CLI
    session_meta_payload: dict[str, Any] = {
        "session_id": resolved_id,
        "id": resolved_id,
        "timestamp": now_iso,
        "cwd": str(resolved_cwd),
        "runtime_workspace_roots": [str(resolved_cwd)],
        "originator": "codex_cli_rs" if is_cli_only else "Codex Desktop",
        "cli_version": dmeta["cli_version"],
        "source": "cli" if is_cli_only else "vscode",
        "thread_source": "user",
        "model_provider": "openai",
        "history_mode": "paginated",
    }
    if dmeta.get("creator_user_id"):
        session_meta_payload["account_scoped"] = True
        session_meta_payload["creator_user_id"] = dmeta["creator_user_id"]
    if dmeta.get("creator_account_id"):
        session_meta_payload["creator_account_id"] = dmeta["creator_account_id"]

    records: list[dict[str, Any]] = []
    encoded_lines: list[bytes] = []
    byte_cursor = 0

    def emit_record(ts: str, rtype: str, payload: dict[str, Any]) -> tuple[int, int, int]:
        """Append a JSONL record and return `(ordinal, start_byte_offset, end_byte_offset)`."""
        nonlocal byte_cursor
        ord_idx = len(records)
        rec = {"timestamp": ts, "ordinal": ord_idx, "type": rtype, "payload": payload}
        records.append(rec)
        line_bytes = (json.dumps(rec, ensure_ascii=False, separators=(",", ":")) + "\n").encode("utf-8")
        start_b = byte_cursor
        byte_cursor += len(line_bytes)
        encoded_lines.append(line_bytes)
        return ord_idx, start_b, byte_cursor

    emit_record(now_iso, "session_meta", session_meta_payload)
    emit_record(now_iso, "event_msg", {"type": "thread_name_updated", "thread_name": title})

    turns: list[PreparedCodexTurn] = []
    active_turn: PreparedCodexTurn | None = None
    turn_has_response = False
    turn_seq = 0

    def ensure_open_turn(ts_iso: str, *, force_new: bool = False) -> PreparedCodexTurn:
        nonlocal active_turn, turn_has_response, turn_seq
        if active_turn is not None and not force_new:
            return active_turn
        if active_turn is not None:
            close_active_turn(ts_iso)
        turn_seq += 1
        tid = generate_uuid7(now_ms + turn_seq * 10)
        ord_idx, start_b, end_b = emit_record(
            ts_iso,
            "event_msg",
            {
                "type": "task_started",
                "turn_id": tid,
                "root_turn_id": tid,
                "started_at": ts_iso,
                "model": dmeta["model"],
            },
        )
        t_sec = _iso_to_epoch_sec(ts_iso, now_sec)
        active_turn = PreparedCodexTurn(
            turn_id=tid,
            rollout_ordinal=ord_idx,
            rollout_end_ordinal=ord_idx,
            rollout_byte_offset=start_b,
            rollout_end_byte_offset=end_b,
            started_at=t_sec,
            completed_at=t_sec,
        )
        turn_has_response = False
        return active_turn

    def close_active_turn(ts_iso: str) -> None:
        nonlocal active_turn, turn_has_response
        if active_turn is None:
            return
        end_ord, _, end_b = emit_record(
            ts_iso,
            "event_msg",
            {"type": "task_complete", "turn_id": active_turn.turn_id},
        )
        active_turn.rollout_end_ordinal = end_ord
        active_turn.rollout_end_byte_offset = end_b
        active_turn.completed_at = max(active_turn.started_at, _iso_to_epoch_sec(ts_iso, now_sec))
        turns.append(active_turn)
        active_turn = None
        turn_has_response = False

    warnings: list[str] = []
    generated_ids: deque[str] = deque()
    seen_calls: set[str] = set()
    # cid -> (canonical_kind, translated_name, translated_input, raw_name, raw_input, canonical_input)
    pending_call_info: dict[
        str,
        tuple[str, str, dict[str, Any], str | None, dict[str, Any] | str | None, CanonicalToolInput | None],
    ] = {}
    thinking_migrated = 0
    tools_translated = 0
    media_migrated = 0
    external_outputs_relocated = 0

    projected_items: list[tuple[str, str, int, int, str, dict[str, Any]]] = []
    first_user_item_id: str | None = None
    final_agent_item_id: str | None = None
    first_user_text = ""
    item_seq = 0
    last_ev_ts = now_iso

    for ev in events:
        item_seq += 1
        ev_ts = valid_rfc3339(ev.timestamp) or now_iso
        last_ev_ts = ev_ts
        item_ms = now_ms + item_seq

        if ev.kind == EventKind.COMPACTION:
            cur_turn = ensure_open_turn(ev_ts)
            summary_txt = (ev.text or "Context compacted prior to migration").strip()
            ord_idx, _, _ = emit_record(ev_ts, "compacted", {"message": summary_txt})
            comp_id = generate_uuid7(item_ms)
            projected_items.append(
                (cur_turn.turn_id, comp_id, ord_idx, item_ms, "contextCompaction", {"type": "contextCompaction", "id": comp_id})
            )
            if ev.text and not any(e.kind == EventKind.MESSAGE for e in events):
                sum_msg_id = f"msg_agenthub_{uuid.uuid4().hex[:20]}"
                sum_ord, _, _ = emit_record(
                    ev_ts,
                    "event_msg",
                    {
                        "type": "item_completed",
                        "item": {
                            "type": "AgentMessage",
                            "id": sum_msg_id,
                            "content": [{"type": "Text", "text": summary_txt}],
                        },
                    },
                )
                projected_items.append(
                    (
                        cur_turn.turn_id,
                        sum_msg_id,
                        sum_ord,
                        item_ms + 1,
                        "agentMessage",
                        {"type": "agentMessage", "moderation": None, "id": sum_msg_id, "text": summary_txt},
                    )
                )
                cur_turn.final_agent_item_id = sum_msg_id
                final_agent_item_id = sum_msg_id
                turn_has_response = True
            compaction_applied = True
            continue

        if ev.kind == EventKind.THINKING:
            if not request.preserve_thinking or not ev.text:
                continue
            cur_turn = ensure_open_turn(ev_ts)
            turn_has_response = True
            think_txt = ev.text.strip()
            think_block = f"<thinking>\n{think_txt}\n</thinking>"
            ord_idx, _, _ = emit_record(
                ev_ts,
                "response_item",
                {
                    "type": "message",
                    "role": "assistant",
                    "content": [{"type": "output_text", "text": think_block}],
                },
            )
            r_id = f"rs_agenthub_{uuid.uuid4().hex[:16]}"
            projected_items.append(
                (
                    cur_turn.turn_id,
                    r_id,
                    ord_idx,
                    item_ms,
                    "reasoning",
                    {"type": "reasoning", "id": r_id, "summary": [think_txt], "content": []},
                )
            )
            thinking_migrated += 1
            continue

        if ev.kind == EventKind.EXTENSION and ev.text:
            cur_turn = ensure_open_turn(ev_ts)
            turn_has_response = True
            msg_id = f"msg_agenthub_{uuid.uuid4().hex[:16]}"
            ord_idx, _, _ = emit_record(
                ev_ts,
                "event_msg",
                {
                    "type": "item_completed",
                    "item": {
                        "type": "AgentMessage",
                        "id": msg_id,
                        "content": [{"type": "Text", "text": ev.text}],
                    },
                },
            )
            projected_items.append(
                (
                    cur_turn.turn_id,
                    msg_id,
                    ord_idx,
                    item_ms,
                    "agentMessage",
                    {"type": "agentMessage", "id": msg_id, "text": ev.text},
                )
            )
            cur_turn.final_agent_item_id = msg_id
            final_agent_item_id = msg_id
            continue

        if ev.kind == EventKind.MESSAGE and ev.role in (Role.USER, Role.ASSISTANT):
            if ev.role != Role.ASSISTANT:
                # Start a fresh turn whenever a new User message arrives after assistant/tool activity
                cur_turn = ensure_open_turn(ev_ts, force_new=(active_turn is not None and turn_has_response))
                u_id = generate_uuid7(item_ms)
                u_content_rollout_event: list[dict[str, Any]] = []
                u_content_sqlite_item: list[dict[str, Any]] = []
                u_content_wire: list[dict[str, Any]] = []
                for m_idx, mb in enumerate(ev.media):
                    u = media_to_codex_url(mb)
                    local_img = _materialize_codex_media_file(mb, sidecar_media_dir, f"img_{item_seq}_{m_idx}")
                    if local_img is not None:
                        p_str = str(local_img.resolve())
                        u_content_rollout_event.append({"type": "local_image", "path": p_str})
                        u_content_sqlite_item.append({"type": "localImage", "detail": None, "path": p_str})
                        if u:
                            u_content_wire.append({"type": "input_image", "image_url": u})
                        media_migrated += 1
                    elif mb.remote_url and mb.remote_url.startswith(("http://", "https://")):
                        u_content_rollout_event.append({"type": "image", "url": mb.remote_url})
                        u_content_sqlite_item.append({"type": "image", "url": mb.remote_url})
                        u_content_wire.append({"type": "input_image", "image_url": mb.remote_url})
                        media_migrated += 1
                    elif u:
                        # Fallback if target_home wasn't passed: `ImageReference` uses `url`, NEVER `image_url`!
                        u_content_rollout_event.append({"type": "image", "url": u})
                        u_content_sqlite_item.append({"type": "image", "url": u})
                        u_content_wire.append({"type": "input_image", "image_url": u})
                        media_migrated += 1
                    else:
                        fname = mb.filename or mb.local_path or "unknown"
                        w_msg = (
                            f"源会话临时图片早已被系统清理，已跳过原图搬运: {fname}"
                            if mb.extra_fields.get("missing_on_disk")
                            else f"跳过无法编码的附件: {fname}"
                        )
                        if w_msg not in warnings:
                            warnings.append(w_msg)
                if ev.text and not (ev.text == "[Image]" and u_content_sqlite_item):
                    if not first_user_text:
                        first_user_text = ev.text.strip()
                    txt_blk = {"type": "text", "text": ev.text, "text_elements": []}
                    u_content_rollout_event.append(txt_blk)
                    u_content_sqlite_item.append(txt_blk)
                    u_content_wire.append({"type": "input_text", "text": ev.text})
                if u_content_sqlite_item:
                    client_uid = str(uuid.uuid4())
                    ord_idx, _, _ = emit_record(
                        ev_ts,
                        "event_msg",
                        {
                            "type": "item_completed",
                            "thread_id": resolved_id,
                            "turn_id": cur_turn.turn_id,
                            "item": {
                                "type": "UserMessage",
                                "id": u_id,
                                "client_id": client_uid,
                                "content": u_content_rollout_event,
                            },
                        },
                    )
                    if u_content_wire:
                        emit_record(
                            ev_ts,
                            "response_item",
                            {"type": "message", "role": "user", "content": u_content_wire},
                        )
                    projected_items.append(
                        (
                            cur_turn.turn_id,
                            u_id,
                            ord_idx,
                            item_ms,
                            "userMessage",
                            {
                                "type": "userMessage",
                                "id": u_id,
                                "clientId": client_uid,
                                "content": u_content_sqlite_item,
                            },
                        )
                    )
                    if cur_turn.first_user_item_id is None:
                        cur_turn.first_user_item_id = u_id
                    if first_user_item_id is None:
                        first_user_item_id = u_id
            elif ev.text or ev.media:
                cur_turn = ensure_open_turn(ev_ts)
                turn_has_response = True
                body_parts: list[str] = []
                if ev.text and not (ev.text == "[Image]" and ev.media):
                    body_parts.append(ev.text)
                saved_assistant_imgs: list[Path] = []
                if ev.media:
                    eff_media_dir = sidecar_media_dir or (resolved_cwd / ".codex-media")
                    for mi, mb in enumerate(ev.media):
                        local_img = export_media_to_file(mb, eff_media_dir, f"assistant_img_{item_seq}_{mi}")
                        if local_img is not None:
                            saved_assistant_imgs.append(local_img)
                            if local_img.resolve().as_posix() not in (ev.text or ""):
                                body_parts.append(f"![{local_img.name}]({local_img.resolve().as_posix()})")
                            media_migrated += 1
                        elif mb.remote_url:
                            body_parts.append(f"![image]({mb.remote_url})")
                            media_migrated += 1
                a_text = "\n\n".join(p for p in body_parts if p)
                if a_text:
                    a_id = f"msg_agenthub_{uuid.uuid4().hex[:20]}"
                    ord_idx, _, _ = emit_record(
                        ev_ts,
                        "event_msg",
                        {
                            "type": "item_completed",
                            "item": {
                                "type": "AgentMessage",
                                "id": a_id,
                                "content": [{"type": "Text", "text": a_text}],
                            },
                        },
                    )
                    emit_record(
                        ev_ts,
                        "response_item",
                        {
                            "type": "message",
                            "role": "assistant",
                            "content": [{"type": "output_text", "text": a_text}],
                        },
                    )
                    projected_items.append(
                        (
                            cur_turn.turn_id,
                            a_id,
                            ord_idx,
                            item_ms,
                            "agentMessage",
                            {"type": "agentMessage", "moderation": None, "id": a_id, "text": a_text},
                        )
                    )
                    cur_turn.final_agent_item_id = a_id
                    final_agent_item_id = a_id
                for s_idx, simg in enumerate(saved_assistant_imgs):
                    iv_id = f"imgv_{uuid.uuid4().hex[:16]}"
                    projected_items.append(
                        (
                            cur_turn.turn_id,
                            iv_id,
                            len(records) - 1,
                            item_ms + s_idx + 1,
                            "imageView",
                            {"type": "imageView", "id": iv_id, "path": str(simg.resolve())},
                        )
                    )
            continue

        if ev.kind == EventKind.TOOL_CALL:
            cur_turn = ensure_open_turn(ev_ts)
            turn_has_response = True
            cid = ev.tool_call_id or f"exec-{uuid.uuid4()}"
            if not ev.tool_call_id:
                generated_ids.append(cid)
            if cid in seen_calls:
                cid = f"{cid}-{uuid.uuid4().hex[:6]}"
                generated_ids.append(cid)
            seen_calls.add(cid)

            canonical_kind = (
                ev.canonical_input.tool_kind
                if ev.canonical_input is not None
                else (ev.canonical_tool or canonicalize_tool_name(ev.tool_name, source_vendor=source_session.vendor))
            )
            orig_inp = ev.tool_input if isinstance(ev.tool_input, dict) else ({"raw_input": ev.tool_input} if ev.tool_input else {})
            resolved_canon: CanonicalToolInput | None = ev.canonical_input
            if request.translate_tools:
                tname, tinp, resolved_canon = emit_target_tool_call(
                    BuiltinVendor.CODEX,
                    ev.tool_name,
                    ev.tool_input,
                    canonical_input=ev.canonical_input,
                    source_vendor=source_session.vendor,
                    cwd=source_session.project_path,
                )
                canonical_kind = resolved_canon.tool_kind
                if not resolved_canon.valid and resolved_canon.tool_kind not in ("Custom", "MCP"):
                    w_msg = (
                        f"工具 {ev.tool_name or resolved_canon.tool_kind} 缺少标准必填参数 "
                        f"({','.join(resolved_canon.missing_fields)})，已自动降级保留源端原始入参。"
                    )
                    if w_msg not in warnings:
                        warnings.append(w_msg)
                elif tname != ev.tool_name or tinp != orig_inp:
                    tools_translated += 1
            else:
                tname = ev.tool_name or "unknown_tool"
                tinp = ev.tool_input if isinstance(ev.tool_input, dict) else {"input": ev.tool_input}

            pending_call_info[cid] = (canonical_kind, tname, tinp, ev.tool_name, ev.tool_input, resolved_canon)
            emit_record(
                ev_ts,
                "response_item",
                {
                    "type": "function_call",
                    "name": tname,
                    "arguments": json.dumps(tinp, ensure_ascii=False, separators=(",", ":")),
                    "call_id": cid,
                },
            )
            continue

        if ev.kind == EventKind.TOOL_RESULT:
            cid = ev.tool_call_id
            if not cid or cid not in seen_calls:
                cid = generated_ids.popleft() if generated_ids else None
            out_str = ev.text or ""
            if sidecar_tool_results_dir is not None:
                out_str, relocated = relocate_external_tool_output(
                    out_str,
                    ev.extra_fields,
                    sidecar_tool_results_dir,
                    fallback_stem=cid or "tool_output",
                )
                if relocated is not None:
                    external_outputs_relocated += 1
            if cid is None:
                # Non-call ambient state block: do not emit an unmatched function_call_output
                continue
            cur_turn = ensure_open_turn(ev_ts)
            turn_has_response = True
            canonical_kind, tname, tinp, raw_tname, raw_tinp, resolved_canon = pending_call_info.get(
                cid,
                (
                    ev.canonical_tool or canonicalize_tool_name(ev.tool_name),
                    ev.tool_name or "exec_command",
                    {},
                    ev.tool_name,
                    None,
                    ev.canonical_input,
                ),
            )
            # Support tool-returned images (screenshots, browser captures, MCP images)
            wire_tool_images: list[dict[str, Any]] = []
            saved_tool_imgs: list[Path] = []
            if ev.media:
                eff_media_dir = sidecar_media_dir or (resolved_cwd / ".codex-media")
                for mi, mb in enumerate(ev.media):
                    u_img = media_to_codex_url(mb)
                    if u_img:
                        wire_tool_images.append({"type": "input_image", "image_url": u_img})
                    local_timg = export_media_to_file(mb, eff_media_dir, f"tool_img_{item_seq}_{mi}")
                    if local_timg is not None:
                        saved_tool_imgs.append(local_timg)
                    if u_img or local_timg is not None:
                        media_migrated += 1

            wire_output: str | list[dict[str, Any]]
            if wire_tool_images:
                wire_output = ([{"type": "input_text", "text": out_str}] if out_str else []) + wire_tool_images
            else:
                wire_output = out_str

            ord_idx, _, _ = emit_record(
                ev_ts,
                "response_item",
                {"type": "function_call_output", "call_id": cid, "output": wire_output},
            )
            desktop_out_str = out_str
            for t_img in saved_tool_imgs:
                desktop_out_str = (
                    f"{desktop_out_str}\n[Tool Image: {t_img.resolve()}]"
                    if desktop_out_str
                    else f"[Tool Image: {t_img.resolve()}]"
                )
            proj_type, proj_obj = _project_codex_desktop_tool_item(
                cid=cid,
                canonical_kind=canonical_kind,
                canonical_input=resolved_canon,
                source_vendor=source_session.vendor,
                tname=tname,
                tinp=tinp,
                raw_tool_name=raw_tname,
                raw_tool_input=raw_tinp,
                out_str=desktop_out_str,
                is_error=ev.is_error,
                resolved_cwd=resolved_cwd,
            )
            projected_items.append((cur_turn.turn_id, cid, ord_idx, item_ms, proj_type, proj_obj))
            for t_idx, t_img in enumerate(saved_tool_imgs):
                iv_id = f"imgv_{uuid.uuid4().hex[:16]}"
                projected_items.append(
                    (
                        cur_turn.turn_id,
                        iv_id,
                        ord_idx,
                        item_ms + t_idx + 1,
                        "imageView",
                        {"type": "imageView", "id": iv_id, "path": str(t_img.resolve())},
                    )
                )

    if active_turn is None and not turns:
        ensure_open_turn(now_iso)
    close_active_turn(last_ev_ts)

    jsonl_bytes = b"".join(encoded_lines)
    primary_turn_id = turns[0].turn_id

    return PreparedCodexMigration(
        target_id=resolved_id,
        turn_id=primary_turn_id,
        turns=turns,
        target_cwd=resolved_cwd,
        title=title,
        first_user_text=first_user_text or title,
        git_branch=source_session.git_branch or None,
        now_sec=now_sec,
        now_ms=now_ms,
        now_iso=now_iso,
        rollout_dt=rollout_dt,
        desktop_meta=dmeta,
        records=records,
        jsonl_bytes=jsonl_bytes,
        projected_items=projected_items,
        first_user_item_id=first_user_item_id,
        final_agent_item_id=final_agent_item_id,
        thinking_migrated=thinking_migrated,
        tools_translated=tools_translated,
        media_migrated=media_migrated,
        external_outputs_relocated=external_outputs_relocated,
        compaction_applied=compaction_applied,
        warnings=warnings,
    )
