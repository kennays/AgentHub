"""Claude Code shared protocol core (DAG message traversal, JSONL codecs, and migration preparation).

Shared across Claude Code CLI and Claude Code Desktop (`~/.claude/projects/<encoded-cwd>/<uuid>.jsonl`).
"""

from __future__ import annotations

import re
import uuid
from collections import deque
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from app.core.schema_tolerant import (
    DRIFT_REGISTRY,
    capture_unknown_fields,
    heuristic_text_from_unknown,
)
from app.models.ir import (
    EventKind,
    IREvent,
    IRSession,
    MediaBlock,
    MigrationRequest,
    Role,
    TokenUsage,
)
from app.models.media import export_media_to_file
from app.vendors.claude_code.media import media_from_claude_source, media_to_claude_source
from app.vendors.common import (
    encode_jsonl,
    epoch_to_iso,
    extract_markdown_local_media,
    extract_persisted_output_path,
    extract_text,
    iter_jsonl_safe,
    normalize_path_str,
    project_name_from_path,
    relocate_external_tool_output,
    slice_active_compaction_window,
    utc_now_iso,
    valid_rfc3339,
)
from app.vendors.ids import BuiltinVendor
from app.vendors.tool_translator import (
    emit_target_tool_call,
    normalize_source_tool_call,
)

PINNED_CLAUDE_CLI_VERSION = "2.1.308"


def encode_claude_project_dir(cwd: Path) -> str:
    resolved = str(cwd.resolve())
    return re.sub(r"[^A-Za-z0-9]", "-", resolved) or "-"


def decode_project_dir_hint(encoded: str) -> str:
    m = re.match(r"^([A-Za-z])--(.*)$", encoded)
    if m:
        drive, rest = m.group(1), m.group(2)
        return f"{drive}:/{rest.replace('-', '/')}"
    return encoded


def select_active_dag(records: list[tuple[int, dict[str, Any]]]) -> list[tuple[int, dict[str, Any]]]:
    """Follow Claude's parentUuid graph from active leaf back to root, handling compaction back-edges."""
    candidates = [
        (idx, val)
        for idx, val in records
        if val.get("type") in ("user", "assistant")
        and isinstance(val.get("message"), dict)
        and val.get("isMeta") is not True
        and val.get("isSidechain") is not True
    ]
    if not candidates:
        return records

    by_uuid: dict[str, tuple[int, dict[str, Any]]] = {}
    for idx, val in records:
        u = val.get("uuid")
        if isinstance(u, str) and u:
            by_uuid[u] = (idx, val)

    recorded_leaf = next(
        (
            val.get("leafUuid")
            for _, val in reversed(records)
            if val.get("type") == "last-prompt" and isinstance(val.get("leafUuid"), str)
        ),
        None,
    )
    leaf_uuid = recorded_leaf if (recorded_leaf and recorded_leaf in by_uuid) else candidates[-1][1].get("uuid")
    if not isinstance(leaf_uuid, str) or leaf_uuid not in by_uuid:
        return candidates

    leaf_to_root: list[tuple[int, dict[str, Any]]] = []
    seen: set[str] = set()
    cursor: str | None = leaf_uuid
    while cursor and cursor in by_uuid:
        if cursor in seen:
            break
        seen.add(cursor)
        rec = by_uuid[cursor]
        leaf_to_root.append(rec)
        val = rec[1]
        p_uuid = val.get("parentUuid")
        if isinstance(p_uuid, str) and p_uuid:
            cursor = p_uuid
            continue
        if val.get("type") == "system" and val.get("subtype") == "compact_boundary":
            lp = val.get("logicalParentUuid")
            if isinstance(lp, str) and lp and lp not in seen:
                cursor = lp
                continue
        break

    dag_ordered = list(reversed(leaf_to_root))
    dag_uuids = {v.get("uuid") for _, v in dag_ordered if isinstance(v.get("uuid"), str) and v.get("uuid")}

    # Collect tool_use IDs emitted on the active DAG spine so parallel tool_result side-nodes
    # (created when Claude Code runs multiple tools concurrently) are recovered without pulling in
    # rewound/abandoned user prompt branches.
    active_tool_ids: set[str] = set()
    for _, val in dag_ordered:
        msg = val.get("message")
        if isinstance(msg, dict) and isinstance(msg.get("content"), list):
            for blk in msg["content"]:
                if isinstance(blk, dict) and blk.get("type") == "tool_use" and isinstance(blk.get("id"), str):
                    active_tool_ids.add(blk["id"])

    if active_tool_ids:
        added = True
        while added:
            added = False
            for idx, val in records:
                u = val.get("uuid")
                p = val.get("parentUuid")
                if (
                    not isinstance(u, str)
                    or u in dag_uuids
                    or not isinstance(p, str)
                    or p not in dag_uuids
                    or val.get("type") != "user"
                    or val.get("isMeta") is True
                    or val.get("isSidechain") is True
                ):
                    continue
                msg = val.get("message")
                content = msg.get("content") if isinstance(msg, dict) else None
                if not isinstance(content, list) or not content:
                    continue
                result_ids = [
                    b.get("tool_use_id")
                    for b in content
                    if isinstance(b, dict) and b.get("type") == "tool_result" and isinstance(b.get("tool_use_id"), str)
                ]
                if result_ids and all(rid in active_tool_ids for rid in result_ids):
                    dag_ordered.append((idx, val))
                    dag_uuids.add(u)
                    added = True

    for idx, val in records:
        if val.get("type") == "attachment" and val.get("uuid") not in dag_uuids:
            dag_ordered.append((idx, val))
    dag_ordered.sort(key=lambda pair: pair[0])
    return dag_ordered


def parse_claude_jsonl_session(
    path: Path,
    *,
    companion_custom_title: str | None = None,
    companion_subagent_ids: list[str] | None = None,
) -> IRSession | None:
    """Parse a Claude Code session JSONL file into a normalized IRSession."""
    records = list(iter_jsonl_safe(path))
    if not records:
        return None

    session_id: str = path.stem
    cwd = ""
    git_branch = ""
    cli_version = ""
    model = ""
    created_at: str | None = None
    updated_at: str | None = None
    custom_title: str | None = companion_custom_title
    ai_title: str | None = None
    first_user_text = ""
    usage = TokenUsage()
    subagent_ids = list(companion_subagent_ids or [])

    for _, val in records:
        rtype = val.get("type")
        if not session_id and isinstance(val.get("sessionId"), str):
            session_id = val["sessionId"]
        if not cwd and isinstance(val.get("cwd"), str):
            cwd = val["cwd"]
        if not git_branch and isinstance(val.get("gitBranch"), str):
            git_branch = val["gitBranch"]
        if not cli_version and isinstance(val.get("version"), str):
            cli_version = val["version"]
        ts = valid_rfc3339(val.get("timestamp"))
        if ts:
            if not created_at:
                created_at = ts
            updated_at = ts
        if rtype == "custom-title" and isinstance(val.get("customTitle"), str):
            custom_title = val["customTitle"].strip() or custom_title
        elif rtype == "ai-title" and isinstance(val.get("aiTitle"), str):
            ai_title = val["aiTitle"].strip() or ai_title
        elif rtype == "cost-state":
            if isinstance(val.get("totalCostUSD"), (int, float)):
                usage.total_cost_usd = round(float(val["totalCostUSD"]), 6)

    selected_records = select_active_dag(records)
    selected_boundaries = {
        val.get("uuid"): val
        for _, val in selected_records
        if val.get("type") == "system"
        and val.get("subtype") == "compact_boundary"
        and isinstance(val.get("uuid"), str)
    }
    summarized_boundary_uuids = {
        val.get("parentUuid")
        for _, val in selected_records
        if val.get("isCompactSummary") is True and isinstance(val.get("parentUuid"), str)
    }

    events: list[IREvent] = []
    for rec_idx, val in selected_records:
        rtype = val.get("type")
        ts = valid_rfc3339(val.get("timestamp"))

        if rtype == "system" and val.get("subtype") == "compact_boundary":
            if val.get("uuid") in summarized_boundary_uuids:
                continue
            cmeta = val.get("compactMetadata") if isinstance(val.get("compactMetadata"), dict) else {}
            events.append(
                IREvent(
                    index=len(events),
                    kind=EventKind.COMPACTION,
                    role=Role.SYSTEM,
                    timestamp=ts,
                    text=val.get("content") if isinstance(val.get("content"), str) else "Context compaction boundary",
                    compaction_meta={
                        "trigger": cmeta.get("trigger"),
                        "pre_tokens": cmeta.get("preTokens"),
                        "post_tokens": cmeta.get("postTokens"),
                    },
                    provenance={"record_index": rec_idx, "uuid": val.get("uuid")},
                )
            )
            continue

        if rtype == "attachment":
            att = val.get("attachment")
            if isinstance(att, dict):
                fname = att.get("fileName") or att.get("path") or "attachment"
                events.append(
                    IREvent(
                        index=len(events),
                        kind=EventKind.MESSAGE,
                        role=Role.USER,
                        timestamp=ts,
                        text=f"[Attachment: {fname}]",
                        provenance={"record_index": rec_idx, "record_type": "attachment"},
                    )
                )
            continue

        if rtype not in ("user", "assistant"):
            continue
        if val.get("isMeta") is True:
            continue

        msg = val.get("message")
        if not isinstance(msg, dict):
            continue

        if val.get("isCompactSummary") is True:
            b_obj = selected_boundaries.get(val.get("parentUuid")) or {}
            cmeta = b_obj.get("compactMetadata") if isinstance(b_obj.get("compactMetadata"), dict) else {}
            events.append(
                IREvent(
                    index=len(events),
                    kind=EventKind.COMPACTION,
                    role=Role.SYSTEM,
                    timestamp=ts,
                    text=extract_text(msg.get("content")),
                    compaction_meta={
                        "is_summary": True,
                        "trigger": cmeta.get("trigger"),
                        "pre_tokens": cmeta.get("preTokens"),
                        "post_tokens": cmeta.get("postTokens"),
                    },
                    provenance={"record_index": rec_idx, "uuid": val.get("uuid")},
                )
            )
            continue

        role = Role.ASSISTANT if (msg.get("role") or rtype) == "assistant" else Role.USER
        if role == Role.ASSISTANT:
            if not model and isinstance(msg.get("model"), str):
                model = msg["model"]
            u = msg.get("usage")
            if isinstance(u, dict):
                usage.input_tokens += int(u.get("input_tokens") or 0)
                usage.output_tokens += int(u.get("output_tokens") or 0)
                usage.cache_read_tokens += int(u.get("cache_read_input_tokens") or 0)
                usage.cache_write_tokens += int(u.get("cache_creation_input_tokens") or 0)

        content = msg.get("content")
        if isinstance(content, str):
            if content.strip():
                if role == Role.USER and not first_user_text:
                    first_user_text = content.strip()
                md_media = extract_markdown_local_media(content) if role == Role.ASSISTANT else []
                events.append(
                    IREvent(
                        index=len(events),
                        kind=EventKind.MESSAGE,
                        role=role,
                        timestamp=ts,
                        text=content,
                        media=md_media,
                        provenance={"record_index": rec_idx, "uuid": val.get("uuid")},
                    )
                )
            continue

        if not isinstance(content, list):
            continue

        pending_msg_media: list[MediaBlock] = []
        pending_msg_texts: list[str] = []
        pending_msg_prov: dict[str, Any] = {"record_index": rec_idx, "uuid": val.get("uuid")}

        def flush_msg_parts(
            _texts: list[str] = pending_msg_texts,
            _media: list[MediaBlock] = pending_msg_media,
            _role: Role = role,
            _ts: str | None = ts,
            _prov: dict[str, Any] = pending_msg_prov,
        ) -> None:
            nonlocal first_user_text
            if not _texts and not _media:
                return
            joined_txt = "\n".join(_texts).strip()
            if _role == Role.USER and joined_txt and not first_user_text:
                first_user_text = joined_txt
            all_media = list(_media)
            if _role == Role.ASSISTANT and joined_txt:
                existing_paths = {m.local_path for m in all_media if m.local_path}
                for mm in extract_markdown_local_media(joined_txt):
                    if mm.local_path not in existing_paths:
                        all_media.append(mm)
            events.append(
                IREvent(
                    index=len(events),
                    kind=EventKind.MESSAGE,
                    role=_role,
                    timestamp=_ts,
                    text=joined_txt or "[Image]",
                    media=all_media,
                    provenance=dict(_prov),
                )
            )
            _texts.clear()
            _media.clear()

        for blk_idx, blk in enumerate(content):
            if not isinstance(blk, dict):
                continue
            btype = blk.get("type")
            prov = {"record_index": rec_idx, "block_index": blk_idx, "uuid": val.get("uuid")}

            if btype == "text":
                txt = blk.get("text")
                if isinstance(txt, str) and txt.strip():
                    if not pending_msg_texts and not pending_msg_media:
                        pending_msg_prov = prov
                    pending_msg_texts.append(txt)
            elif btype == "image":
                mb = media_from_claude_source(blk.get("source"))
                if mb:
                    if not pending_msg_texts and not pending_msg_media:
                        pending_msg_prov = prov
                    pending_msg_media.append(mb)
            elif btype in ("thinking", "redacted_thinking"):
                flush_msg_parts()
                think_txt = blk.get("thinking") if isinstance(blk.get("thinking"), str) else ""
                if not think_txt and btype == "redacted_thinking":
                    think_txt = "[Redacted Thinking Block]"
                if think_txt:
                    events.append(
                        IREvent(
                            index=len(events),
                            kind=EventKind.THINKING,
                            role=Role.ASSISTANT,
                            timestamp=ts,
                            text=think_txt,
                            provenance=prov,
                        )
                    )
            elif btype == "tool_use":
                flush_msg_parts()
                tname = blk.get("name") if isinstance(blk.get("name"), str) else "unknown_tool"
                extra_blk = capture_unknown_fields(
                    blk,
                    {"type", "id", "name", "input", "caller"},
                    vendor="claude",
                    component="claude.jsonl.block",
                    record_label="tool_use",
                )
                raw_tool_inp = blk.get("input") if isinstance(blk.get("input"), dict) else {}
                canon_kind, canon_inp = normalize_source_tool_call(
                    "claude",
                    tname,
                    raw_tool_inp,
                    cwd=cwd,
                )
                events.append(
                    IREvent(
                        index=len(events),
                        kind=EventKind.TOOL_CALL,
                        role=Role.ASSISTANT,
                        timestamp=ts,
                        tool_name=tname,
                        canonical_tool=canon_kind,
                        canonical_input=canon_inp,
                        tool_call_id=blk.get("id") if isinstance(blk.get("id"), str) else None,
                        tool_input=raw_tool_inp,
                        provenance=prov,
                        extra_fields=extra_blk,
                    )
                )
            elif btype == "tool_result":
                flush_msg_parts()
                raw_res = blk.get("content")
                res_text = extract_text(raw_res)
                res_media: list[MediaBlock] = []
                if isinstance(raw_res, list):
                    for sub in raw_res:
                        if isinstance(sub, dict) and sub.get("type") == "image":
                            mb = media_from_claude_source(sub.get("source"))
                            if mb:
                                res_media.append(mb)
                ext_out_path = extract_persisted_output_path(res_text)
                res_extra = {"external_output_path": ext_out_path} if ext_out_path else {}
                events.append(
                    IREvent(
                        index=len(events),
                        kind=EventKind.TOOL_RESULT,
                        role=Role.TOOL,
                        timestamp=ts,
                        text=res_text,
                        tool_call_id=blk.get("tool_use_id") if isinstance(blk.get("tool_use_id"), str) else None,
                        is_error=blk.get("is_error") is True,
                        media=res_media,
                        provenance=prov,
                        extra_fields=res_extra,
                    )
                )
            else:
                flush_msg_parts()
                btype_str = str(btype or "unknown_block")
                DRIFT_REGISTRY.record(
                    vendor="claude",
                    component="claude.jsonl.content_block",
                    kind="unknown_block_type",
                    identifier=btype_str,
                    sample_keys=list(blk.keys()),
                    source_hint=path.name,
                )
                events.append(
                    IREvent(
                        index=len(events),
                        kind=EventKind.EXTENSION,
                        role=role,
                        timestamp=ts,
                        text=heuristic_text_from_unknown(blk, f"claude:{btype_str}"),
                        provenance=prov,
                        extra_fields={"raw_block": blk},
                    )
                )
        flush_msg_parts()

    if not updated_at:
        updated_at = epoch_to_iso(path.stat().st_mtime)
    if not created_at:
        created_at = updated_at

    norm_cwd = normalize_path_str(cwd) or decode_project_dir_hint(path.parent.name)
    title = custom_title or ai_title or (
        first_user_text.splitlines()[0][:80] if first_user_text else f"Claude Session {session_id[:8]}"
    )

    return IRSession(
        id=session_id,
        vendor=BuiltinVendor.CLAUDE,
        title=title,
        project_path=norm_cwd,
        project_name=project_name_from_path(norm_cwd),
        git_branch=git_branch,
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
        subagent_ids=subagent_ids,
        source_path=str(path),
        storage_channel="jsonl",
        snippet=(first_user_text[:160] if first_user_text else title),
        token_usage=usage,
        events=events,
    )


@dataclass(slots=True)
class PreparedClaudeMigration:
    """Canonical prepared Claude Code migration bundle consumed by CLI and Desktop surfaces."""

    target_id: str
    target_cwd: Path
    title: str
    records: list[dict[str, Any]]
    jsonl_bytes: bytes
    thinking_migrated: int
    tools_translated: int
    media_migrated: int
    external_outputs_relocated: int
    compaction_applied: bool
    warnings: list[str] = field(default_factory=list)


def prepare_claude_migration_payload(
    source_session: IRSession,
    request: MigrationRequest,
    *,
    target_home: Path | None = None,
) -> PreparedClaudeMigration:
    """Convert unified IRSession into Claude Code's DAG-chained JSONL records."""
    target_id = str(uuid.uuid4())
    raw_cwd = (request.target_cwd or source_session.project_path or "").strip()
    if raw_cwd:
        target_cwd = Path(raw_cwd.replace("/", "\\") if ":" in raw_cwd else raw_cwd)
    else:
        target_cwd = Path.home() / "Documents" / "ClaudeCode"
        target_cwd.mkdir(parents=True, exist_ok=True)

    fallback_ts = valid_rfc3339(source_session.created_at) or utc_now_iso()
    title = request.custom_title or f"[{source_session.vendor}→claude] {source_session.title}"

    events, compaction_applied = slice_active_compaction_window(list(source_session.events))
    sidecar_tool_results_dir: Path | None = None
    sidecar_media_dir: Path | None = None
    if target_home is not None:
        companion_root = target_home / "projects" / encode_claude_project_dir(target_cwd) / target_id
        sidecar_tool_results_dir = companion_root / "tool-results"
        sidecar_media_dir = companion_root / "media"

    emitted: list[dict[str, Any]] = []
    warnings: list[str] = []
    parent_uuid: str | None = None
    pending_role: Role | None = None
    pending_blocks: list[dict[str, Any]] = []
    pending_ts: str | None = None
    generated_tool_ids: deque[str] = deque()
    seen_call_ids: set[str] = set()
    thinking_migrated = 0
    tools_translated = 0
    media_migrated = 0
    external_outputs_relocated = 0

    def common_envelope(rec_uuid: str, ts: str) -> dict[str, Any]:
        return {
            "parentUuid": parent_uuid,
            "isSidechain": False,
            "userType": "external",
            "cwd": str(target_cwd),
            "sessionId": target_id,
            "version": PINNED_CLAUDE_CLI_VERSION,
            "gitBranch": source_session.git_branch or "",
            "uuid": rec_uuid,
            "timestamp": ts,
        }

    def flush() -> None:
        nonlocal parent_uuid, pending_role, pending_blocks, pending_ts
        if pending_role is None or not pending_blocks:
            pending_role = None
            pending_blocks = []
            pending_ts = None
            return
        rec_uuid = str(uuid.uuid4())
        ts = pending_ts or fallback_ts
        env = common_envelope(rec_uuid, ts)
        if pending_role == Role.USER:
            if len(pending_blocks) == 1 and pending_blocks[0].get("type") == "text":
                content: str | list[dict[str, Any]] = str(pending_blocks[0].get("text", ""))
            else:
                content = list(pending_blocks)
            env.update({"type": "user", "message": {"role": "user", "content": content}})
        else:
            env.update(
                {
                    "type": "assistant",
                    "message": {
                        "id": f"msg_agenthub_{uuid.uuid4().hex}",
                        "type": "message",
                        "role": "assistant",
                        "model": "claude-sonnet-4-6",
                        "content": list(pending_blocks),
                        "stop_reason": "end_turn",
                        "stop_sequence": None,
                        "usage": {
                            "input_tokens": 0,
                            "cache_creation_input_tokens": 0,
                            "cache_read_input_tokens": 0,
                            "output_tokens": 0,
                        },
                    },
                    "requestId": f"req_agenthub_{uuid.uuid4().hex}",
                }
            )
        emitted.append(env)
        parent_uuid = rec_uuid
        pending_role = None
        pending_blocks = []
        pending_ts = None

    for ev in events:
        ev_ts = valid_rfc3339(ev.timestamp) or fallback_ts

        if ev.kind == EventKind.COMPACTION:
            flush()
            prev_parent = parent_uuid
            b_uuid = str(uuid.uuid4())
            b_rec = common_envelope(b_uuid, ev_ts)
            b_rec["parentUuid"] = None
            if prev_parent:
                b_rec["logicalParentUuid"] = prev_parent
            b_rec.update(
                {
                    "type": "system",
                    "subtype": "compact_boundary",
                    "content": f"Conversation compacted (migrated from {source_session.vendor})",
                    "level": "info",
                    "compactMetadata": {
                        "trigger": ev.compaction_meta.get("trigger") or "migrated",
                        "preTokens": ev.compaction_meta.get("pre_tokens") or 0,
                        "postTokens": ev.compaction_meta.get("post_tokens") or 0,
                    },
                }
            )
            emitted.append(b_rec)
            parent_uuid = b_uuid
            if ev.text:
                s_uuid = str(uuid.uuid4())
                s_rec = common_envelope(s_uuid, ev_ts)
                s_rec.update(
                    {
                        "type": "user",
                        "isCompactSummary": True,
                        "message": {"role": "user", "content": ev.text},
                    }
                )
                emitted.append(s_rec)
                parent_uuid = s_uuid
            compaction_applied = True
            continue

        if ev.kind == EventKind.THINKING:
            if not request.preserve_thinking or not ev.text:
                continue
            if pending_role not in (None, Role.ASSISTANT):
                flush()
            pending_role = Role.ASSISTANT
            pending_ts = pending_ts or ev_ts
            pending_blocks.append({"type": "text", "text": f"<thinking>\n{ev.text.strip()}\n</thinking>"})
            thinking_migrated += 1
            continue

        if ev.kind == EventKind.EXTENSION and ev.text:
            if pending_role not in (None, Role.ASSISTANT):
                flush()
            pending_role = Role.ASSISTANT
            pending_ts = pending_ts or ev_ts
            pending_blocks.append({"type": "text", "text": ev.text})
            continue

        if ev.kind == EventKind.MESSAGE and ev.role in (Role.USER, Role.ASSISTANT):
            if pending_role is not None and pending_role != ev.role:
                flush()
            pending_role = ev.role
            pending_ts = pending_ts or ev_ts
            if ev.role == Role.USER:
                for mb in ev.media:
                    src = media_to_claude_source(mb)
                    if src:
                        pending_blocks.append({"type": "image", "source": src})
                        media_migrated += 1
                    else:
                        fname = mb.filename or mb.local_path or "unknown"
                        w_msg = (
                            f"源会话临时图片早已被系统清理，已跳过原图搬运: {fname}"
                            if mb.extra_fields.get("missing_on_disk")
                            else f"跳过无法编码的用户图片附件: {fname}"
                        )
                        if w_msg not in warnings:
                            warnings.append(w_msg)
                if ev.text and not (ev.text == "[Image]" and ev.media):
                    pending_blocks.append({"type": "text", "text": ev.text})
            else:
                # Anthropic API forbids `type: "image"` inside `assistant` role blocks;
                # materialize assistant images to companion `<session-id>/media/` and link via Markdown.
                body_parts: list[str] = []
                if ev.text and not (ev.text == "[Image]" and ev.media):
                    body_parts.append(ev.text)
                if ev.media:
                    eff_media_dir = sidecar_media_dir or (target_cwd / ".claude-media")
                    for mi, mb in enumerate(ev.media):
                        saved = export_media_to_file(mb, eff_media_dir, f"assistant_img_{len(emitted)}_{mi}")
                        if saved is not None:
                            md_ref = f"![{saved.name}]({saved.resolve().as_posix()})"
                            if saved.resolve().as_posix() not in (ev.text or ""):
                                body_parts.append(md_ref)
                            media_migrated += 1
                        elif mb.remote_url:
                            body_parts.append(f"![image]({mb.remote_url})")
                            media_migrated += 1
                joined_assistant = "\n\n".join(p for p in body_parts if p)
                if joined_assistant:
                    pending_blocks.append({"type": "text", "text": joined_assistant})
            continue

        if ev.kind == EventKind.TOOL_CALL:
            if pending_role not in (None, Role.ASSISTANT):
                flush()
            pending_role = Role.ASSISTANT
            pending_ts = pending_ts or ev_ts
            cid = ev.tool_call_id or f"toolu_agenthub_{uuid.uuid4().hex}"
            if not ev.tool_call_id:
                generated_tool_ids.append(cid)
            if cid in seen_call_ids:
                cid = f"{cid}_{uuid.uuid4().hex[:6]}"
                generated_tool_ids.append(cid)
            seen_call_ids.add(cid)
            orig_inp = ev.tool_input if isinstance(ev.tool_input, dict) else ({"raw_input": ev.tool_input} if ev.tool_input else {})
            if request.translate_tools:
                tname, tinp, resolved_canon = emit_target_tool_call(
                    BuiltinVendor.CLAUDE,
                    ev.tool_name,
                    ev.tool_input,
                    canonical_input=ev.canonical_input,
                    source_vendor=source_session.vendor,
                    cwd=source_session.project_path,
                )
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
            pending_blocks.append({"type": "tool_use", "id": cid, "name": tname, "input": tinp})
            continue

        if ev.kind == EventKind.TOOL_RESULT:
            cid = ev.tool_call_id
            if not cid or cid not in seen_call_ids:
                cid = generated_tool_ids.popleft() if generated_tool_ids else None
            res_txt = ev.text or ""
            if sidecar_tool_results_dir is not None:
                res_txt, relocated = relocate_external_tool_output(
                    res_txt,
                    ev.extra_fields,
                    sidecar_tool_results_dir,
                    fallback_stem=cid or "tool_output",
                )
                if relocated is not None:
                    external_outputs_relocated += 1
            if cid is None:
                # Non-call ambient state block from source vendor: do not invent a fake tool_use_id
                if res_txt.strip():
                    if pending_role not in (None, Role.USER):
                        flush()
                    pending_role = Role.USER
                    pending_ts = pending_ts or ev_ts
                    pending_blocks.append({"type": "text", "text": res_txt})
                continue
            if pending_role == Role.ASSISTANT:
                flush()
            elif pending_role == Role.USER and any(b.get("type") != "tool_result" for b in pending_blocks):
                flush()
            pending_role = Role.USER
            pending_ts = pending_ts or ev_ts
            res_blocks: list[dict[str, Any]] = []
            if res_txt:
                res_blocks.append({"type": "text", "text": res_txt})
            for mb in ev.media:
                src = media_to_claude_source(mb)
                if src:
                    res_blocks.append({"type": "image", "source": src})
                    media_migrated += 1
            content_val: str | list[dict[str, Any]]
            if len(res_blocks) == 1 and res_blocks[0]["type"] == "text":
                content_val = res_blocks[0]["text"]
            elif res_blocks:
                content_val = res_blocks
            else:
                content_val = ""
            pending_blocks.append(
                {
                    "type": "tool_result",
                    "tool_use_id": cid,
                    "content": content_val,
                    "is_error": ev.is_error,
                }
            )

    flush()
    emitted.append({"type": "custom-title", "customTitle": title, "sessionId": target_id})

    return PreparedClaudeMigration(
        target_id=target_id,
        target_cwd=target_cwd,
        title=title,
        records=emitted,
        jsonl_bytes=encode_jsonl(emitted),
        thinking_migrated=thinking_migrated,
        tools_translated=tools_translated,
        media_migrated=media_migrated,
        external_outputs_relocated=external_outputs_relocated,
        compaction_applied=compaction_applied,
        warnings=warnings,
    )
