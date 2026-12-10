"""Claude Code (Desktop & CLI) unified adapter.

Claude Code Desktop (%APPDATA%\\Claude\\claude-code\\...\\claude.exe) and Claude Code CLI
share the exact same ~/.claude/ and ~/.claude.json storage on Windows.

Portions of DAG & compaction-loop traversal adapted from session-migrate
(MIT License, Copyright (c) 2026 xhluca), extended with full thinking text extraction,
external tool-results hydration, subagent discovery, cross-vendor tool translation,
and memory / skill / plugin / MCP / preference management.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import time
import uuid
from collections import deque
from pathlib import Path
from typing import Any

from app.adapters.base import BaseAgentAdapter
from app.adapters.common import (
    atomic_write_bytes,
    encode_jsonl,
    epoch_to_iso,
    extract_text,
    iter_jsonl_safe,
    media_from_claude_source,
    media_to_claude_source,
    normalize_path_str,
    project_name_from_path,
    utc_now_iso,
    valid_rfc3339,
)
from app.core.schema_tolerant import (
    DRIFT_REGISTRY,
    capture_unknown_fields,
    heuristic_text_from_unknown,
)
from app.models.ir import (
    EventKind,
    IREvent,
    IRMcpServer,
    IRMemoryItem,
    IRPlugin,
    IRSession,
    IRSessionSummary,
    IRSkill,
    IRVendorPreferences,
    MediaBlock,
    MigrationRequest,
    MigrationResult,
    Role,
    TokenUsage,
    Vendor,
)
from app.services.tool_translator import canonicalize_tool_name, translate_tool_call

PINNED_CLAUDE_CLI_VERSION = "2.1.308"


def encode_claude_project_dir(cwd: Path) -> str:
    resolved = str(cwd.resolve())
    return re.sub(r"[^A-Za-z0-9]", "-", resolved) or "-"


def _decode_project_dir_hint(encoded: str) -> str:
    # Example: "D--UnitopAgent" -> "D:/UnitopAgent"
    m = re.match(r"^([A-Za-z])--(.*)$", encoded)
    if m:
        drive, rest = m.group(1), m.group(2)
        return f"{drive}:/{rest.replace('-', '/')}"
    return encoded


class ClaudeCodeAdapter(BaseAgentAdapter):
    vendor = Vendor.CLAUDE

    def __init__(
        self,
        claude_home: Path | None = None,
        claude_json_path: Path | None = None,
        platform_adapter: Any | None = None,
    ) -> None:
        from app.platform.os_adapter import get_current_platform

        self.platform = platform_adapter or get_current_platform()
        self.home = (claude_home or self.platform.claude_home()).expanduser()
        self.claude_json = (claude_json_path or self.platform.claude_json_path()).expanduser()

    # =====================================================================
    # Pillar 1: Sessions (Read)
    # =====================================================================

    def _iter_session_files(self) -> list[Path]:
        projects_dir = self.home / "projects"
        if not projects_dir.is_dir():
            return []
        result: list[Path] = []
        for proj_dir in sorted(projects_dir.iterdir()):
            if not proj_dir.is_dir():
                continue
            for f in sorted(proj_dir.glob("*.jsonl")):
                if f.is_file():
                    result.append(f)
        return result

    def load_all_sessions(self) -> list[IRSession]:
        sessions: list[IRSession] = []
        for path in self._iter_session_files():
            try:
                sess = self._parse_jsonl_session(path)
                if sess is not None:
                    sessions.append(sess)
            except Exception:
                continue
        sessions.sort(key=lambda s: s.updated_at or s.created_at or "", reverse=True)
        return sessions

    def list_sessions(self) -> list[IRSessionSummary]:
        return [
            IRSessionSummary(
                **s.model_dump(exclude={"cli_version", "token_usage", "subagent_ids", "artifacts", "events"})
            )
            for s in self.load_all_sessions()
        ]

    def load_session(self, session_id: str) -> IRSession | None:
        for path in self._iter_session_files():
            if path.stem == session_id:
                return self._parse_jsonl_session(path)
        # Fallback: scan inside JSONL if filename differs from sessionId
        for path in self._iter_session_files():
            sess = self._parse_jsonl_session(path)
            if sess and sess.id == session_id:
                return sess
        return None

    def _parse_jsonl_session(self, path: Path) -> IRSession | None:
        records = list(iter_jsonl_safe(path))
        if not records:
            return None

        session_id: str = path.stem
        cwd: str = ""
        git_branch: str = ""
        cli_version: str = ""
        model: str = ""
        created_at: str | None = None
        updated_at: str | None = None
        custom_title: str | None = None
        ai_title: str | None = None
        first_user_text: str = ""
        usage = TokenUsage()

        # Check companion folder (<session-id>/custom-title.json & subagents/)
        companion_dir = path.parent / path.stem
        subagent_ids: list[str] = []
        if companion_dir.is_dir():
            ct_file = companion_dir / "custom-title.json"
            if ct_file.is_file():
                try:
                    ct_obj = json.loads(ct_file.read_text(encoding="utf-8", errors="replace"))
                    if isinstance(ct_obj, dict):
                        custom_title = ct_obj.get("customTitle") or ct_obj.get("title") or custom_title
                except Exception:
                    pass
            sub_dir = companion_dir / "subagents"
            if sub_dir.is_dir():
                for sf in sorted(sub_dir.glob("*.jsonl")):
                    subagent_ids.append(sf.stem)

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

        selected_records = self._select_active_dag(records)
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
                    events.append(
                        IREvent(
                            index=len(events),
                            kind=EventKind.MESSAGE,
                            role=role,
                            timestamp=ts,
                            text=content,
                            provenance={"record_index": rec_idx, "uuid": val.get("uuid")},
                        )
                    )
                continue

            if not isinstance(content, list):
                continue

            for blk_idx, blk in enumerate(content):
                if not isinstance(blk, dict):
                    continue
                btype = blk.get("type")
                prov = {"record_index": rec_idx, "block_index": blk_idx, "uuid": val.get("uuid")}

                if btype == "text":
                    txt = blk.get("text")
                    if isinstance(txt, str) and txt.strip():
                        if role == Role.USER and not first_user_text:
                            first_user_text = txt.strip()
                        events.append(
                            IREvent(
                                index=len(events),
                                kind=EventKind.MESSAGE,
                                role=role,
                                timestamp=ts,
                                text=txt,
                                provenance=prov,
                            )
                        )
                elif btype in ("thinking", "redacted_thinking"):
                    # Preserve full thinking text!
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
                    tname = blk.get("name") if isinstance(blk.get("name"), str) else "unknown_tool"
                    extra_blk = capture_unknown_fields(
                        blk, {"type", "id", "name", "input", "caller"},
                        vendor="claude", component="claude.jsonl.block", record_label="tool_use",
                    )
                    events.append(
                        IREvent(
                            index=len(events),
                            kind=EventKind.TOOL_CALL,
                            role=Role.ASSISTANT,
                            timestamp=ts,
                            tool_name=tname,
                            canonical_tool=canonicalize_tool_name(tname, source_vendor="claude"),
                            tool_call_id=blk.get("id") if isinstance(blk.get("id"), str) else None,
                            tool_input=blk.get("input") if isinstance(blk.get("input"), dict) else {},
                            provenance=prov,
                            extra_fields=extra_blk,
                        )
                    )
                elif btype == "tool_result":
                    raw_res = blk.get("content")
                    res_text = extract_text(raw_res)
                    res_media: list[MediaBlock] = []
                    if isinstance(raw_res, list):
                        for sub in raw_res:
                            if isinstance(sub, dict) and sub.get("type") == "image":
                                mb = media_from_claude_source(sub.get("source"))
                                if mb:
                                    res_media.append(mb)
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
                        )
                    )
                elif btype == "image":
                    mb = media_from_claude_source(blk.get("source"))
                    if mb:
                        events.append(
                            IREvent(
                                index=len(events),
                                kind=EventKind.MESSAGE,
                                role=role,
                                timestamp=ts,
                                text="[Image]",
                                media=[mb],
                                provenance=prov,
                            )
                        )
                else:
                    # Forward-compatible preservation of new block types in future Claude Code upgrades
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

        if not updated_at:
            updated_at = epoch_to_iso(path.stat().st_mtime)
        if not created_at:
            created_at = updated_at

        norm_cwd = normalize_path_str(cwd) or _decode_project_dir_hint(path.parent.name)
        title = custom_title or ai_title or (first_user_text.splitlines()[0][:80] if first_user_text else f"Claude Session {session_id[:8]}")

        msg_count = sum(1 for e in events if e.kind == EventKind.MESSAGE)
        tool_count = sum(1 for e in events if e.kind == EventKind.TOOL_CALL)
        think_count = sum(1 for e in events if e.kind == EventKind.THINKING)
        comp_count = sum(1 for e in events if e.kind == EventKind.COMPACTION)
        ext_count = sum(1 for e in events if e.kind == EventKind.EXTENSION)
        has_media = any(bool(e.media) for e in events)

        return IRSession(
            id=session_id,
            vendor=Vendor.CLAUDE,
            title=title,
            project_path=norm_cwd,
            project_name=project_name_from_path(norm_cwd),
            git_branch=git_branch,
            model=model,
            cli_version=cli_version,
            created_at=created_at,
            updated_at=updated_at,
            event_count=len(events),
            message_count=msg_count,
            tool_call_count=tool_count,
            thinking_count=think_count,
            compaction_count=comp_count,
            extension_count=ext_count,
            has_media=has_media,
            subagent_ids=subagent_ids,
            source_path=str(path),
            storage_channel="jsonl",
            snippet=(first_user_text[:160] if first_user_text else title),
            token_usage=usage,
            events=events,
        )

    def _select_active_dag(self, records: list[tuple[int, dict[str, Any]]]) -> list[tuple[int, dict[str, Any]]]:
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
        # Include top-level attachments in chronological proximity if not linked into parentUuid chain
        dag_uuids = {v.get("uuid") for _, v in dag_ordered if v.get("uuid")}
        for idx, val in records:
            if val.get("type") == "attachment" and val.get("uuid") not in dag_uuids:
                dag_ordered.append((idx, val))
        dag_ordered.sort(key=lambda pair: pair[0])
        return dag_ordered

    # =====================================================================
    # Pillar 2: Cross-Vendor Migration Writer (Target = Claude Code)
    # =====================================================================

    def write_migrated_session(
        self,
        source_session: IRSession,
        request: MigrationRequest,
        *,
        target_home_override: Path | None = None,
    ) -> MigrationResult:
        if source_session.vendor == Vendor.CLAUDE:
            raise ValueError("不支持同厂商迁移（Claude Code -> Claude Code），请直接使用原生平台能力。")

        target_home = (target_home_override or self.home).expanduser().resolve()
        target_id = str(uuid.uuid4())
        raw_cwd = (request.target_cwd or source_session.project_path or "").strip()
        if raw_cwd:
            target_cwd = Path(raw_cwd.replace("/", "\\") if ":" in raw_cwd else raw_cwd)
        else:
            target_cwd = Path.home() / "Documents" / "ClaudeCode"
            target_cwd.mkdir(parents=True, exist_ok=True)
        fallback_ts = valid_rfc3339(source_session.created_at) or utc_now_iso()
        title = request.custom_title or f"[{source_session.vendor.value}→claude] {source_session.title}"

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
                b_uuid = str(uuid.uuid4())
                b_rec = common_envelope(b_uuid, ev_ts)
                b_rec.update(
                    {
                        "type": "system",
                        "subtype": "compact_boundary",
                        "content": "Conversation compacted (migrated from " + source_session.vendor.value + ")",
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
                # Cross-vendor thinking has no Anthropic cryptographic signature;
                # emit as structured <thinking> assistant text block so `claude --resume` never fails validation.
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
                for mb in ev.media:
                    src = media_to_claude_source(mb)
                    if src:
                        pending_blocks.append({"type": "image", "source": src})
                    else:
                        warnings.append(f"跳过无法内联的图片附件: {mb.filename or mb.local_path or 'unknown'}")
                if ev.text and not (ev.text == "[Image]" and ev.media):
                    pending_blocks.append({"type": "text", "text": ev.text})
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
                if request.translate_tools:
                    tname, tinp = translate_tool_call(ev.tool_name, ev.tool_input, Vendor.CLAUDE)
                    if tname != ev.tool_name:
                        tools_translated += 1
                else:
                    tname = ev.tool_name or "unknown_tool"
                    tinp = ev.tool_input if isinstance(ev.tool_input, dict) else {"input": ev.tool_input}
                pending_blocks.append({"type": "tool_use", "id": cid, "name": tname, "input": tinp})
                continue

            if ev.kind == EventKind.TOOL_RESULT:
                # Claude requires tool_result inside a role="user" record immediately following assistant tool_use
                if pending_role == Role.ASSISTANT:
                    flush()
                elif pending_role == Role.USER and any(b.get("type") != "tool_result" for b in pending_blocks):
                    flush()
                pending_role = Role.USER
                pending_ts = pending_ts or ev_ts
                cid = ev.tool_call_id
                if not cid or cid not in seen_call_ids:
                    cid = generated_tool_ids.popleft() if generated_tool_ids else (cid or f"toolu_orphan_{uuid.uuid4().hex}")
                res_blocks: list[dict[str, Any]] = []
                if ev.text:
                    res_blocks.append({"type": "text", "text": ev.text})
                for mb in ev.media:
                    src = media_to_claude_source(mb)
                    if src:
                        res_blocks.append({"type": "image", "source": src})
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
                continue

        flush()
        emitted.append({"type": "custom-title", "customTitle": title, "sessionId": target_id})

        proj_dir_name = encode_claude_project_dir(target_cwd)
        out_path = target_home / "projects" / proj_dir_name / f"{target_id}.jsonl"
        atomic_write_bytes(out_path, encode_jsonl(emitted))

        # Register into ~/.claude/history.jsonl so Claude Code Desktop & CLI history lists show the migrated session immediately
        try:
            hist_path = target_home / "history.jsonl"
            hist_path.parent.mkdir(parents=True, exist_ok=True)
            hist_entry = (
                json.dumps(
                    {
                        "display": title,
                        "pastedContents": {},
                        "timestamp": int(time.time() * 1000),
                        "project": str(target_cwd.resolve()),
                        "sessionId": target_id,
                    },
                    ensure_ascii=False,
                )
                + "\n"
            )
            with open(hist_path, "a", encoding="utf-8") as fp:
                fp.write(hist_entry)
        except Exception as exc:
            warnings.append(f"history.jsonl 索引追加告警: {exc}")

        return MigrationResult(
            source_vendor=source_session.vendor,
            source_session_id=source_session.id,
            target_vendor=Vendor.CLAUDE,
            target_session_id=target_id,
            target_path=str(out_path),
            resume_command=self.platform.build_resume_command("claude", target_id, target_cwd, title),
            events_migrated=len(emitted),
            thinking_blocks_migrated=thinking_migrated,
            tool_calls_translated=tools_translated,
            compaction_applied=compaction_applied,
            warnings=warnings,
        )

    # =====================================================================
    # Pillar 3: Local Memories
    # =====================================================================

    def list_memories(self) -> list[IRMemoryItem]:
        items: list[IRMemoryItem] = []
        # 1. Global ~/.claude/CLAUDE.md
        global_md = self.home / "CLAUDE.md"
        if global_md.is_file():
            items.append(self._memory_item_from_path(global_md, scope="global", project_path=""))

        # 2. Per-project ~/.claude/projects/<encoded>/memory/*.md
        projects_dir = self.home / "projects"
        if projects_dir.is_dir():
            for pdir in sorted(projects_dir.iterdir()):
                mem_dir = pdir / "memory"
                if not mem_dir.is_dir():
                    continue
                proj_hint = _decode_project_dir_hint(pdir.name)
                for md in sorted(mem_dir.glob("*.md")):
                    items.append(self._memory_item_from_path(md, scope="project", project_path=proj_hint))
        return items

    def _memory_item_from_path(self, path: Path, *, scope: str, project_path: str) -> IRMemoryItem:
        stat = path.stat()
        content = path.read_text(encoding="utf-8", errors="replace")
        digest = hashlib.sha1(str(path).encode("utf-8")).hexdigest()[:12]
        return IRMemoryItem(
            id=f"claude-mem-{digest}",
            vendor=Vendor.CLAUDE,
            scope=scope,
            project_path=project_path,
            title=path.name,
            file_path=str(path),
            content=content,
            updated_at=epoch_to_iso(stat.st_mtime),
            size_bytes=stat.st_size,
            writable=True,
        )

    def save_memory(self, file_path: str, content: str) -> IRMemoryItem:
        target = Path(file_path).expanduser().resolve()
        allowed_root = self.home.resolve()
        if not str(target).lower().startswith(str(allowed_root).lower()):
            raise ValueError(f"安全限制：只允许写入 Claude 目录 {allowed_root} 下的记忆文件")
        atomic_write_bytes(target, content.encode("utf-8"))
        scope = "global" if target.parent == allowed_root else "project"
        proj = _decode_project_dir_hint(target.parent.parent.name) if scope == "project" else ""
        return self._memory_item_from_path(target, scope=scope, project_path=proj)

    def delete_memory(self, file_path: str) -> bool:
        target = Path(file_path).expanduser().resolve()
        allowed_root = self.home.resolve()
        if not str(target).lower().startswith(str(allowed_root).lower()) or not target.is_file():
            return False
        target.unlink()
        return True

    # =====================================================================
    # Pillar 4: Extensions (Skills, Plugins, MCP)
    # =====================================================================

    def list_skills(self) -> list[IRSkill]:
        skills: list[IRSkill] = []
        # ~/.claude/skills/*/SKILL.md
        skills_dir = self.home / "skills"
        if skills_dir.is_dir():
            for sdir in sorted(skills_dir.iterdir()):
                smd = sdir / "SKILL.md"
                if sdir.is_dir() and smd.is_file():
                    skills.append(self._parse_skill_dir(sdir, smd, scope="global"))
        # ~/.claude/commands/*.md
        cmds_dir = self.home / "commands"
        if cmds_dir.is_dir():
            for cmd in sorted(cmds_dir.glob("*.md")):
                txt = cmd.read_text(encoding="utf-8", errors="replace")
                digest = hashlib.sha1(str(cmd).encode("utf-8")).hexdigest()[:12]
                skills.append(
                    IRSkill(
                        id=f"claude-cmd-{digest}",
                        name=cmd.stem,
                        vendor=Vendor.CLAUDE,
                        scope="global_command",
                        description=txt.splitlines()[0][:100] if txt.strip() else "Slash command",
                        dir_path=str(cmds_dir),
                        skill_md_path=str(cmd),
                        content=txt,
                        writable=True,
                    )
                )
        return skills

    def _parse_skill_dir(self, sdir: Path, smd: Path, *, scope: str) -> IRSkill:
        txt = smd.read_text(encoding="utf-8", errors="replace")
        desc = ""
        m = re.search(r"^description:\s*(.+)$", txt, flags=re.MULTILINE)
        if m:
            desc = m.group(1).strip().strip("\"'")
        others = [
            str(p.relative_to(sdir)).replace("\\", "/")
            for p in sdir.rglob("*")
            if p.is_file() and p.name != "SKILL.md"
        ]
        digest = hashlib.sha1(str(smd).encode("utf-8")).hexdigest()[:12]
        return IRSkill(
            id=f"claude-skill-{digest}",
            name=sdir.name,
            vendor=Vendor.CLAUDE,
            scope=scope,
            description=desc,
            dir_path=str(sdir),
            skill_md_path=str(smd),
            content=txt,
            supporting_files=others[:30],
            writable=True,
        )

    def save_skill(self, name: str, content: str, *, scope: str = "global", project_path: str = "") -> IRSkill:
        safe_name = re.sub(r"[^a-zA-Z0-9_-]", "-", name.strip()).strip("-")
        if not safe_name:
            raise ValueError("Skill 名称无效")
        base = (Path(project_path) / ".claude" / "skills") if (scope == "project" and project_path) else (self.home / "skills")
        sdir = base / safe_name
        smd = sdir / "SKILL.md"
        atomic_write_bytes(smd, content.encode("utf-8"))
        return self._parse_skill_dir(sdir, smd, scope=scope)

    def delete_skill(self, skill_md_path: str) -> bool:
        target = Path(skill_md_path).expanduser().resolve()
        if not target.is_file():
            return False
        if target.name == "SKILL.md" and str(target.parent).lower().startswith(str((self.home / "skills").resolve()).lower()):
            shutil.rmtree(target.parent)
            return True
        if str(target).lower().startswith(str((self.home / "commands").resolve()).lower()):
            target.unlink()
            return True
        return False

    def list_plugins(self) -> list[IRPlugin]:
        plugins: list[IRPlugin] = []
        store_dir = self.home / "plugins" / "store"
        if store_dir.is_dir():
            for jf in sorted(store_dir.glob("*.json")):
                try:
                    data = json.loads(jf.read_text(encoding="utf-8", errors="replace"))
                    pname = data.get("name") or jf.stem
                    plugins.append(
                        IRPlugin(
                            id=f"claude-plugin-{jf.stem}",
                            name=pname,
                            vendor=Vendor.CLAUDE,
                            display_name=data.get("displayName") or pname,
                            version=str(data.get("version") or ""),
                            description=str(data.get("description") or "Claude Code Builtin/Store Plugin"),
                            enabled=data.get("enabled", True) is not False,
                            path=str(jf),
                        )
                    )
                except Exception:
                    continue
        return plugins

    def toggle_plugin(self, plugin_name: str, enabled: bool) -> bool:
        # Claude Code store manifests are mostly read-only cache; settings.json enabledPlugins controls user toggles
        settings_p = self.home / "settings.json"
        data: dict[str, Any] = {}
        if settings_p.is_file():
            data = json.loads(settings_p.read_text(encoding="utf-8", errors="replace"))
        ep = data.setdefault("enabledPlugins", {})
        if isinstance(ep, dict):
            ep[plugin_name] = enabled
            atomic_write_bytes(settings_p, (json.dumps(data, indent=2, ensure_ascii=False) + "\n").encode("utf-8"))
            return True
        return False

    def list_mcp_servers(self) -> list[IRMcpServer]:
        servers: list[IRMcpServer] = []
        if not self.claude_json.is_file():
            return servers
        try:
            doc = json.loads(self.claude_json.read_text(encoding="utf-8", errors="replace"))
        except Exception:
            return servers

        def extract_map(mcp_map: Any, scope: str, prefix: str = "") -> None:
            if not isinstance(mcp_map, dict):
                return
            for name, cfg in mcp_map.items():
                if not isinstance(cfg, dict):
                    continue
                url = cfg.get("url")
                transport = cfg.get("type") or ("http" if url else "stdio")
                env_dict = cfg.get("env") if isinstance(cfg.get("env"), dict) else {}
                hdr_dict = cfg.get("headers") if isinstance(cfg.get("headers"), dict) else {}
                servers.append(
                    IRMcpServer(
                        id=f"claude-mcp-{scope}-{prefix}{name}",
                        name=name,
                        vendor=Vendor.CLAUDE,
                        scope=scope,
                        transport=str(transport),
                        command=cfg.get("command"),
                        args=[str(a) for a in (cfg.get("args") or [])] if isinstance(cfg.get("args"), list) else [],
                        url=url,
                        cwd=cfg.get("cwd"),
                        env_keys=sorted(env_dict.keys()),
                        header_keys=sorted(hdr_dict.keys()),
                        enabled=cfg.get("disabled") is not True,
                        source_path=str(self.claude_json),
                        raw_config={k: v for k, v in cfg.items() if k not in ("env", "headers")},
                    )
                )

        extract_map(doc.get("mcpServers"), "global")
        projects = doc.get("projects")
        if isinstance(projects, dict):
            for proj_path, pcfg in projects.items():
                if isinstance(pcfg, dict):
                    extract_map(pcfg.get("mcpServers"), f"project:{proj_path}", prefix=f"{proj_path}:")
        return servers

    def upsert_mcp_server(self, name: str, config: dict[str, Any]) -> IRMcpServer:
        doc: dict[str, Any] = {}
        if self.claude_json.is_file():
            doc = json.loads(self.claude_json.read_text(encoding="utf-8", errors="replace"))
        mcp = doc.setdefault("mcpServers", {})
        entry: dict[str, Any] = {}
        if config.get("url"):
            entry["type"] = config.get("transport") if config.get("transport") in ("http", "sse") else "http"
            entry["url"] = config["url"]
            if isinstance(config.get("headers"), dict) and config["headers"]:
                entry["headers"] = config["headers"]
        else:
            entry["command"] = config.get("command", "")
            if isinstance(config.get("args"), list):
                entry["args"] = config["args"]
            if config.get("cwd"):
                entry["cwd"] = config["cwd"]
            if isinstance(config.get("env"), dict) and config["env"]:
                entry["env"] = config["env"]
        mcp[name] = entry
        atomic_write_bytes(self.claude_json, (json.dumps(doc, indent=2, ensure_ascii=False) + "\n").encode("utf-8"))
        return next(s for s in self.list_mcp_servers() if s.name == name and s.scope == "global")

    def delete_mcp_server(self, name: str) -> bool:
        if not self.claude_json.is_file():
            return False
        doc = json.loads(self.claude_json.read_text(encoding="utf-8", errors="replace"))
        mcp = doc.get("mcpServers")
        if isinstance(mcp, dict) and name in mcp:
            del mcp[name]
            atomic_write_bytes(self.claude_json, (json.dumps(doc, indent=2, ensure_ascii=False) + "\n").encode("utf-8"))
            return True
        return False

    # =====================================================================
    # Pillar 5: Personal Preferences
    # =====================================================================

    def get_preferences(self) -> IRVendorPreferences:
        settings_p = self.home / "settings.json"
        data: dict[str, Any] = {}
        if settings_p.is_file():
            try:
                data = json.loads(settings_p.read_text(encoding="utf-8", errors="replace"))
            except Exception:
                data = {}
        instr_p = self.home / "CLAUDE.md"
        instr_txt = instr_p.read_text(encoding="utf-8", errors="replace") if instr_p.is_file() else ""
        return IRVendorPreferences(
            vendor=Vendor.CLAUDE,
            config_path=str(settings_p),
            instructions_path=str(instr_p),
            instructions_content=instr_txt,
            model=str(data.get("model") or ""),
            reasoning_effort=str(data.get("effortLevel") or ""),
            theme=str(data.get("theme") or ""),
            auto_compact=data.get("autoCompactEnabled") if isinstance(data.get("autoCompactEnabled"), bool) else None,
            approval_policy=str((data.get("permissions") or {}).get("defaultMode") or ""),
            raw_settings=data,
        )

    def update_preferences(self, updates: dict[str, Any]) -> IRVendorPreferences:
        settings_p = self.home / "settings.json"
        data: dict[str, Any] = {}
        if settings_p.is_file():
            try:
                data = json.loads(settings_p.read_text(encoding="utf-8", errors="replace"))
            except Exception:
                data = {}
        if "model" in updates and updates["model"] is not None:
            data["model"] = updates["model"]
        if "theme" in updates and updates["theme"] is not None:
            data["theme"] = updates["theme"]
        if "auto_compact" in updates and isinstance(updates["auto_compact"], bool):
            data["autoCompactEnabled"] = updates["auto_compact"]
        if "reasoning_effort" in updates and updates["reasoning_effort"] is not None:
            if updates["reasoning_effort"]:
                data["effortLevel"] = updates["reasoning_effort"]
            else:
                data.pop("effortLevel", None)
        atomic_write_bytes(settings_p, (json.dumps(data, indent=2, ensure_ascii=False) + "\n").encode("utf-8"))

        if "instructions_content" in updates and isinstance(updates["instructions_content"], str):
            instr_p = self.home / "CLAUDE.md"
            atomic_write_bytes(instr_p, updates["instructions_content"].encode("utf-8"))

        return self.get_preferences()
