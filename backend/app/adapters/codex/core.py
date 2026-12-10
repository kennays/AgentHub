"""Codex shared protocol core (shared across Codex CLI and Codex Desktop surfaces).

Owns Codex rollout JSONL message/tool/thinking/compaction codecs, unified IR assembly,
and canonical migration payload construction prior to CLI/Desktop surface fan-out.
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

from app.adapters.common import (
    encode_jsonl,
    extract_text,
    generate_uuid7,
    iter_jsonl_safe,
    media_from_data_or_url,
    media_to_codex_url,
    normalize_path_str,
    project_name_from_path,
    valid_rfc3339,
)
from app.models.ir import (
    EventKind,
    IREvent,
    IRSession,
    MediaBlock,
    MigrationRequest,
    Role,
    TargetSurface,
    TokenUsage,
    Vendor,
)
from app.services.tool_translator import canonicalize_tool_name, translate_tool_call

PINNED_CODEX_VERSION = "0.148.0"
ROLLOUT_UUID_RE = re.compile(
    r"([0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12})", re.IGNORECASE
)


@dataclass(slots=True)
class PreparedCodexMigration:
    """Canonical prepared Codex migration bundle consumed independently by CLI and Desktop surfaces."""

    target_id: str
    turn_id: str
    target_cwd: Path
    title: str
    first_user_text: str
    git_branch: str | None
    now_sec: int
    now_ms: int
    now_iso: str
    desktop_meta: dict[str, Any]
    records: list[dict[str, Any]]
    jsonl_bytes: bytes
    projected_items: list[tuple[str, int, int, str, dict[str, Any]]]
    first_user_item_id: str | None
    final_agent_item_id: str | None
    thinking_migrated: int
    tools_translated: int
    compaction_applied: bool
    warnings: list[str] = field(default_factory=list)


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
    for idx, val in records:
        rtype = val.get("type")
        ts = valid_rfc3339(val.get("timestamp"))
        if ts:
            if not created_at:
                created_at = ts
            updated_at = ts
        pl = val.get("payload") if isinstance(val.get("payload"), dict) else {}
        prov = {"record_index": idx, "record_type": rtype}

        if rtype == "turn_context":
            model = model or str(pl.get("model") or "")
        elif rtype == "token_usage_record":
            tu = pl.get("total_token_usage") or pl.get("last_token_usage") or {}
            if isinstance(tu, dict) and tu.get("input_tokens"):
                usage.input_tokens = max(usage.input_tokens, int(tu.get("input_tokens") or 0))
                usage.output_tokens = max(usage.output_tokens, int(tu.get("output_tokens") or 0))
                usage.cache_read_tokens = max(usage.cache_read_tokens, int(tu.get("cached_input_tokens") or 0))
        elif rtype == "compacted":
            msg_txt = pl.get("message") if isinstance(pl.get("message"), str) else "Codex context compacted"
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
                            if blk.get("type") == "text" and isinstance(blk.get("text"), str):
                                tparts.append(blk["text"])
                            elif blk.get("type") == "image":
                                mb = media_from_data_or_url(blk.get("image_url"))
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
                        events.append(
                            IREvent(
                                kind=EventKind.MESSAGE,
                                role=Role.ASSISTANT,
                                timestamp=ts,
                                text=txt,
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
                for blk in pl.get("content") or []:
                    if isinstance(blk, dict):
                        bt = blk.get("type")
                        if bt in ("input_text", "output_text", "text") and isinstance(blk.get("text"), str):
                            tparts.append(blk["text"])
                        elif bt in ("input_image", "image"):
                            mb = media_from_data_or_url(blk.get("image_url") or blk.get("url"))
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
                            if isinstance(s, dict) and isinstance(s.get("text"), str) and s["text"].strip():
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
                events.append(
                    IREvent(
                        kind=EventKind.TOOL_CALL,
                        role=Role.ASSISTANT,
                        timestamp=ts,
                        tool_name=tname,
                        canonical_tool=canonicalize_tool_name(tname),
                        tool_call_id=str(pl.get("call_id") or pl.get("id") or ""),
                        tool_input=args_parsed,
                        provenance=prov,
                    )
                )
            elif itype in ("function_call_output", "custom_tool_call_output"):
                out_val = pl.get("output")
                res_text = extract_text(out_val)
                res_media: list[MediaBlock] = []
                if isinstance(out_val, list):
                    for b in out_val:
                        if isinstance(b, dict) and b.get("type") in ("input_image", "image"):
                            mb = media_from_data_or_url(b.get("image_url") or b.get("url"))
                            if mb:
                                res_media.append(mb)
                events.append(
                    IREvent(
                        kind=EventKind.TOOL_RESULT,
                        role=Role.TOOL,
                        timestamp=ts,
                        text=res_text,
                        tool_call_id=str(pl.get("call_id") or ""),
                        media=res_media,
                        provenance=prov,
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
        vendor=Vendor.CODEX,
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


def prepare_codex_migration_payload(
    source_session: IRSession,
    request: MigrationRequest,
    *,
    target_id: str | None = None,
    target_cwd: Path | None = None,
    desktop_meta: dict[str, Any] | None = None,
) -> PreparedCodexMigration:
    """Build canonical Codex records & projected history items from unified IRSession."""
    now_ms = int(time.time() * 1000)
    now_sec = now_ms // 1000
    now_iso = datetime.fromtimestamp(now_ms / 1000.0, tz=UTC).isoformat().replace("+00:00", "Z")

    resolved_id = target_id or generate_uuid7(now_ms)
    turn_id = generate_uuid7(now_ms + 1)
    resolved_cwd = target_cwd or resolve_codex_target_cwd(source_session, request, resolved_id)
    title = request.custom_title or f"[{source_session.vendor.value}→codex] {source_session.title}"
    dmeta = desktop_meta or {
        "creator_user_id": None,
        "creator_account_id": None,
        "cli_version": PINNED_CODEX_VERSION,
        "model": "gpt-5.4",
        "project_id": None,
    }

    events = list(source_session.events)
    compaction_applied = False
    if request.compaction_strategy == "active_window":
        last_comp_idx = max(
            (i for i, e in enumerate(events) if e.kind == EventKind.COMPACTION),
            default=-1,
        )
        if last_comp_idx >= 0:
            events = events[last_comp_idx:]
            compaction_applied = True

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

    def emit_record(ts: str, rtype: str, payload: dict[str, Any]) -> int:
        ord_idx = len(records)
        records.append({"timestamp": ts, "ordinal": ord_idx, "type": rtype, "payload": payload})
        return ord_idx

    emit_record(now_iso, "session_meta", session_meta_payload)
    emit_record(now_iso, "event_msg", {"type": "thread_name_updated", "thread_name": title})
    emit_record(
        now_iso,
        "event_msg",
        {
            "type": "task_started",
            "turn_id": turn_id,
            "root_turn_id": turn_id,
            "started_at": now_iso,
            "model": dmeta["model"],
        },
    )

    warnings: list[str] = []
    generated_ids: deque[str] = deque()
    seen_calls: set[str] = set()
    pending_call_info: dict[str, tuple[str, dict[str, Any]]] = {}
    thinking_migrated = 0
    tools_translated = 0

    projected_items: list[tuple[str, int, int, str, dict[str, Any]]] = []
    first_user_item_id: str | None = None
    final_agent_item_id: str | None = None
    first_user_text = ""
    item_seq = 0

    for ev in events:
        item_seq += 1
        ev_ts = valid_rfc3339(ev.timestamp) or now_iso
        item_ms = now_ms + item_seq

        if ev.kind == EventKind.COMPACTION:
            summary_txt = (ev.text or "Context compacted prior to migration").strip()
            ord_idx = emit_record(ev_ts, "compacted", {"message": summary_txt})
            comp_id = generate_uuid7(item_ms)
            projected_items.append(
                (comp_id, ord_idx, item_ms, "contextCompaction", {"type": "contextCompaction", "id": comp_id})
            )
            if ev.text and not any(e.kind == EventKind.MESSAGE for e in events):
                sum_msg_id = f"msg_agenthub_{uuid.uuid4().hex[:20]}"
                sum_ord = emit_record(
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
                        sum_msg_id,
                        sum_ord,
                        item_ms + 1,
                        "agentMessage",
                        {"type": "agentMessage", "moderation": None, "id": sum_msg_id, "text": summary_txt},
                    )
                )
                final_agent_item_id = sum_msg_id
            compaction_applied = True
            continue

        if ev.kind == EventKind.THINKING:
            if not request.preserve_thinking or not ev.text:
                continue
            think_txt = ev.text.strip()
            think_block = f"<thinking>\n{think_txt}\n</thinking>"
            ord_idx = emit_record(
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
            msg_id = f"msg_agenthub_{uuid.uuid4().hex[:16]}"
            ord_idx = emit_record(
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
                (msg_id, ord_idx, item_ms, "agentMessage", {"type": "agentMessage", "id": msg_id, "text": ev.text})
            )
            final_agent_item_id = msg_id
            continue

        if ev.kind == EventKind.MESSAGE and ev.role in (Role.USER, Role.ASSISTANT):
            if ev.role != Role.ASSISTANT:
                u_id = generate_uuid7(item_ms)
                u_content_paginated: list[dict[str, Any]] = []
                u_content_wire: list[dict[str, Any]] = []
                for mb in ev.media:
                    u = media_to_codex_url(mb)
                    if u:
                        u_content_paginated.append({"type": "image", "image_url": u})
                        u_content_wire.append({"type": "input_image", "image_url": u})
                    else:
                        warnings.append(f"跳过无法编码的附件: {mb.filename or mb.local_path or 'unknown'}")
                if ev.text and not (ev.text == "[Image]" and u_content_paginated):
                    if not first_user_text:
                        first_user_text = ev.text.strip()
                    u_content_paginated.append({"type": "text", "text": ev.text, "text_elements": []})
                    u_content_wire.append({"type": "input_text", "text": ev.text})
                if u_content_paginated:
                    ord_idx = emit_record(
                        ev_ts,
                        "event_msg",
                        {
                            "type": "item_completed",
                            "item": {"type": "UserMessage", "id": u_id, "content": u_content_paginated},
                        },
                    )
                    emit_record(
                        ev_ts,
                        "response_item",
                        {"type": "message", "role": "user", "content": u_content_wire},
                    )
                    projected_items.append(
                        (
                            u_id,
                            ord_idx,
                            item_ms,
                            "userMessage",
                            {
                                "type": "userMessage",
                                "id": u_id,
                                "clientId": str(uuid.uuid4()),
                                "content": u_content_paginated,
                            },
                        )
                    )
                    if first_user_item_id is None:
                        first_user_item_id = u_id
            elif ev.text:
                a_id = f"msg_agenthub_{uuid.uuid4().hex[:20]}"
                ord_idx = emit_record(
                    ev_ts,
                    "event_msg",
                    {
                        "type": "item_completed",
                        "item": {
                            "type": "AgentMessage",
                            "id": a_id,
                            "content": [{"type": "Text", "text": ev.text}],
                        },
                    },
                )
                emit_record(
                    ev_ts,
                    "response_item",
                    {
                        "type": "message",
                        "role": "assistant",
                        "content": [{"type": "output_text", "text": ev.text}],
                    },
                )
                projected_items.append(
                    (
                        a_id,
                        ord_idx,
                        item_ms,
                        "agentMessage",
                        {"type": "agentMessage", "moderation": None, "id": a_id, "text": ev.text},
                    )
                )
                final_agent_item_id = a_id
            continue

        if ev.kind == EventKind.TOOL_CALL:
            cid = ev.tool_call_id or f"exec-{uuid.uuid4()}"
            if not ev.tool_call_id:
                generated_ids.append(cid)
            if cid in seen_calls:
                cid = f"{cid}-{uuid.uuid4().hex[:6]}"
                generated_ids.append(cid)
            seen_calls.add(cid)
            if request.translate_tools:
                tname, tinp = translate_tool_call(ev.tool_name, ev.tool_input, Vendor.CODEX)
                if tname != ev.tool_name:
                    tools_translated += 1
            else:
                tname = ev.tool_name or "unknown_tool"
                tinp = ev.tool_input if isinstance(ev.tool_input, dict) else {"input": ev.tool_input}
            pending_call_info[cid] = (tname, tinp)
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
                cid = generated_ids.popleft() if generated_ids else (cid or f"exec-{uuid.uuid4()}")
            tname, tinp = pending_call_info.get(cid, (ev.tool_name or "exec_command", {}))
            out_str = ev.text or ""
            ord_idx = emit_record(
                ev_ts,
                "response_item",
                {"type": "function_call_output", "call_id": cid, "output": out_str},
            )
            cmd_display = str(
                tinp.get("cmd")
                or tinp.get("command")
                or tinp.get("path")
                or f"{tname}({json.dumps(tinp, ensure_ascii=False)[:120]})"
            )
            projected_items.append(
                (
                    cid,
                    ord_idx,
                    item_ms,
                    "commandExecution",
                    {
                        "type": "commandExecution",
                        "id": cid,
                        "pluginId": None,
                        "scriptPath": None,
                        "command": cmd_display,
                        "cwd": str(resolved_cwd),
                        "status": "failed" if ev.is_error else "completed",
                        "commandActions": [],
                        "aggregatedOutput": out_str,
                        "exitCode": 1 if ev.is_error else 0,
                        "durationMs": 0,
                    },
                )
            )

    emit_record(now_iso, "event_msg", {"type": "task_complete", "turn_id": turn_id})
    jsonl_bytes = encode_jsonl(records)

    return PreparedCodexMigration(
        target_id=resolved_id,
        turn_id=turn_id,
        target_cwd=resolved_cwd,
        title=title,
        first_user_text=first_user_text or title,
        git_branch=source_session.git_branch or None,
        now_sec=now_sec,
        now_ms=now_ms,
        now_iso=now_iso,
        desktop_meta=dmeta,
        records=records,
        jsonl_bytes=jsonl_bytes,
        projected_items=projected_items,
        first_user_item_id=first_user_item_id,
        final_agent_item_id=final_agent_item_id,
        thinking_migrated=thinking_migrated,
        tools_translated=tools_translated,
        compaction_applied=compaction_applied,
        warnings=warnings,
    )
