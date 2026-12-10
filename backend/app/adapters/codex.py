"""Codex (Desktop & CLI) unified adapter.

Combines BOTH ~/.codex/sessions/**/*.jsonl (active/paginated/history_base rollouts)
AND ~/.codex/thread_history_1.sqlite + state_5.sqlite + sqlite/codex.db (recovering
rotated/cleaned Desktop threads), plus ~/.codex/memories/, skills/, and config.toml.

Portions of JSONL rollout serialization adapted from session-migrate
(MIT License, Copyright (c) 2026 xhluca).
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import tomllib
import uuid
from collections import deque
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import tomli_w

from app.adapters.base import BaseAgentAdapter
from app.adapters.common import (
    atomic_write_bytes,
    encode_jsonl,
    epoch_to_iso,
    extract_text,
    iter_jsonl_safe,
    media_from_data_or_url,
    media_from_local_file,
    media_to_codex_url,
    normalize_path_str,
    project_name_from_path,
    readonly_sqlite_conn,
    strip_win_extended_prefix,
    utc_now_iso,
    valid_rfc3339,
)
from app.core.schema_tolerant import (
    DRIFT_REGISTRY,
    heuristic_text_from_unknown,
    introspect_sqlite_table,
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

PINNED_CODEX_VERSION = "0.148.0"
_ROLLOUT_UUID_RE = re.compile(
    r"([0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12})", re.IGNORECASE
)


class CodexAdapter(BaseAgentAdapter):
    vendor = Vendor.CODEX

    def __init__(self, codex_home: Path | None = None, platform_adapter: Any | None = None) -> None:
        from app.platform.os_adapter import get_current_platform

        self.platform = platform_adapter or get_current_platform()
        self.home = (codex_home or self.platform.codex_home()).expanduser()

    # =====================================================================
    # Pillar 1: Sessions (Dual-Source Read: JSONL + SQLite)
    # =====================================================================

    def _load_metadata_catalog(self) -> dict[str, dict[str, Any]]:
        """Merge thread metadata from session_index.jsonl, state_5.sqlite, and sqlite/codex.db."""
        catalog: dict[str, dict[str, Any]] = {}

        # 1. session_index.jsonl
        sidx_path = self.home / "session_index.jsonl"
        for _, obj in iter_jsonl_safe(sidx_path):
            tid = obj.get("id")
            if isinstance(tid, str) and tid:
                entry = catalog.setdefault(tid, {})
                if isinstance(obj.get("thread_name"), str) and obj["thread_name"].strip():
                    entry["title"] = obj["thread_name"].strip()
                if isinstance(obj.get("updated_at"), str):
                    entry["updated_at"] = valid_rfc3339(obj["updated_at"])

        # 2. state_5.sqlite -> threads table
        state_db = self.home / "state_5.sqlite"
        if state_db.is_file():
            try:
                with readonly_sqlite_conn(state_db) as conn:
                    cols = introspect_sqlite_table(
                        conn,
                        "threads",
                        {"id", "rollout_path", "created_at", "updated_at", "source", "model_provider", "cwd", "title", "sandbox_policy", "approval_mode", "tokens_used", "has_user_event", "archived", "archived_at", "git_sha", "git_branch", "git_origin_url", "cli_version", "first_user_message", "agent_nickname", "agent_role", "memory_mode", "model", "reasoning_effort", "agent_path"},
                        vendor="codex",
                        db_label="state_5.sqlite",
                    )
                    want = [c for c in ("id", "rollout_path", "created_at", "updated_at", "source", "model_provider", "cwd", "title") if c in cols]
                    rows = conn.execute(f"SELECT {', '.join(want)} FROM threads").fetchall()
                    for r in rows:
                        row_map = dict(r)
                        tid = row_map.get("id")
                        if not tid:
                            continue
                        entry = catalog.setdefault(tid, {})
                        if row_map.get("title") and not entry.get("title"):
                            entry["title"] = str(row_map["title"]).strip()
                        if row_map.get("cwd"):
                            entry["cwd"] = normalize_path_str(row_map["cwd"])
                        if row_map.get("rollout_path"):
                            entry["rollout_path"] = strip_win_extended_prefix(str(row_map["rollout_path"]))
                        entry["created_at"] = entry.get("created_at") or epoch_to_iso(row_map.get("created_at"))
                        entry["updated_at"] = epoch_to_iso(row_map.get("updated_at")) or entry.get("updated_at")
                        entry["source"] = row_map.get("source")
            except Exception:
                pass

        # 3. sqlite/codex.db -> local_thread_catalog (local/vscode threads)
        codex_db = self.home / "sqlite" / "codex.db"
        if codex_db.is_file():
            try:
                with readonly_sqlite_conn(codex_db) as conn:
                    rows = conn.execute(
                        "SELECT thread_id, display_title, source_created_at, source_updated_at, cwd, source_kind, git_branch "
                        "FROM local_thread_catalog WHERE source_kind != 'chatgpt'"
                    ).fetchall()
                    for r in rows:
                        tid = r["thread_id"]
                        if not tid:
                            continue
                        entry = catalog.setdefault(tid, {})
                        if r["display_title"] and not entry.get("title"):
                            entry["title"] = str(r["display_title"]).strip()
                        if r["cwd"] and not entry.get("cwd"):
                            entry["cwd"] = normalize_path_str(r["cwd"])
                        if r["git_branch"]:
                            entry["git_branch"] = str(r["git_branch"])
                        entry["created_at"] = entry.get("created_at") or epoch_to_iso(r["source_created_at"])
                        entry["updated_at"] = epoch_to_iso(r["source_updated_at"]) or entry.get("updated_at")
            except Exception:
                pass

        return catalog

    def _discover_jsonl_files(self) -> dict[str, list[Path]]:
        """Map thread_id -> list of rollout JSONL files (sorted oldest to newest for history_base chains)."""
        mapping: dict[str, list[Path]] = {}
        for sub in ("sessions", "archived_sessions"):
            root = self.home / sub
            if not root.is_dir():
                continue
            for f in sorted(root.rglob("*.jsonl")):
                if not f.is_file() or f.name.endswith(".dropped.jsonl"):
                    continue
                # Extract UUIDs from filename or first line session_meta
                tid: str | None = None
                for _, first_obj in iter_jsonl_safe(f):
                    if first_obj.get("type") == "session_meta":
                        pl = first_obj.get("payload") or {}
                        tid = pl.get("session_id") or pl.get("id")
                    break
                if not tid:
                    uuids = _ROLLOUT_UUID_RE.findall(f.stem)
                    if uuids:
                        tid = uuids[0]
                if tid:
                    mapping.setdefault(tid, []).append(f)
        for files in mapping.values():
            files.sort(key=lambda p: p.stat().st_mtime)
        return mapping

    def _discover_sqlite_thread_ids(self) -> set[str]:
        th_db = self.home / "thread_history_1.sqlite"
        if not th_db.is_file():
            return set()
        try:
            with readonly_sqlite_conn(th_db) as conn:
                rows = conn.execute("SELECT DISTINCT thread_id FROM thread_items").fetchall()
                return {str(r[0]) for r in rows if r[0]}
        except Exception:
            return set()

    def load_all_sessions(self) -> list[IRSession]:
        catalog = self._load_metadata_catalog()
        jsonl_map = self._discover_jsonl_files()
        sqlite_ids = self._discover_sqlite_thread_ids()
        all_ids = set(jsonl_map.keys()) | sqlite_ids
        out: list[IRSession] = []
        for tid in sorted(all_ids):
            try:
                sess = self._load_session_internal(tid, catalog=catalog, jsonl_map=jsonl_map, sqlite_ids=sqlite_ids)
                if sess and sess.event_count > 0:
                    out.append(sess)
            except Exception:
                continue
        out.sort(key=lambda s: s.updated_at or s.created_at or "", reverse=True)
        return out

    def list_sessions(self) -> list[IRSessionSummary]:
        return [
            IRSessionSummary(
                **s.model_dump(exclude={"cli_version", "token_usage", "subagent_ids", "artifacts", "events"})
            )
            for s in self.load_all_sessions()
        ]

    def load_session(self, session_id: str) -> IRSession | None:
        catalog = self._load_metadata_catalog()
        jsonl_map = self._discover_jsonl_files()
        sqlite_ids = self._discover_sqlite_thread_ids()
        if session_id not in jsonl_map and session_id not in sqlite_ids:
            return None
        return self._load_session_internal(session_id, catalog=catalog, jsonl_map=jsonl_map, sqlite_ids=sqlite_ids)

    def _load_session_internal(
        self,
        session_id: str,
        *,
        catalog: dict[str, dict[str, Any]],
        jsonl_map: dict[str, list[Path]],
        sqlite_ids: set[str],
    ) -> IRSession | None:
        meta = catalog.get(session_id, {})
        jsonl_files = jsonl_map.get(session_id, [])
        has_sqlite = session_id in sqlite_ids

        sqlite_events: list[IREvent] = []
        if has_sqlite:
            sqlite_events = self._parse_sqlite_thread_items(session_id)

        jsonl_sess: dict[str, Any] | None = None
        if jsonl_files:
            # Parse latest JSONL file (or chain)
            jsonl_sess = self._parse_rollout_jsonl(jsonl_files[-1])

        # Choose richer event stream: if JSONL was a post-compaction continuation (`history_base`)
        # and SQLite has significantly more historical turns, merge or prefer the fuller timeline!
        events: list[IREvent] = []
        storage_channel = "sqlite"
        source_path = str(self.home / "thread_history_1.sqlite")
        model = ""
        cli_version = ""
        cwd = meta.get("cwd") or ""
        title = meta.get("title") or ""
        created_at = meta.get("created_at")
        updated_at = meta.get("updated_at")
        usage = TokenUsage()

        if jsonl_sess and sqlite_events:
            j_events: list[IREvent] = jsonl_sess["events"]
            # If JSONL has history_base (truncated earlier turns) and SQLite has more messages, use SQLite + any compaction marker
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

    def _parse_sqlite_thread_items(self, thread_id: str) -> list[IREvent]:
        """Reconstruct complete conversation from thread_history_1.sqlite thread_items."""
        th_db = self.home / "thread_history_1.sqlite"
        if not th_db.is_file():
            return []
        events: list[IREvent] = []
        with readonly_sqlite_conn(th_db) as conn:
            introspect_sqlite_table(
                conn,
                "thread_items",
                {"thread_id", "turn_id", "item_id", "rollout_ordinal", "created_at_ms", "item_json", "item_type", "updated_at_ordinal"},
                vendor="codex",
                db_label="thread_history_1.sqlite",
            )
            rows = conn.execute(
                "SELECT item_id, item_type, item_json, created_at_ms, rollout_ordinal "
                "FROM thread_items WHERE thread_id=? ORDER BY rollout_ordinal ASC",
                (thread_id,),
            ).fetchall()
            for r in rows:
                itype = r["item_type"]
                ts = epoch_to_iso(r["created_at_ms"])
                try:
                    obj = json.loads(r["item_json"])
                except Exception:
                    continue
                if not isinstance(obj, dict):
                    continue
                prov = {"rollout_ordinal": r["rollout_ordinal"], "item_id": r["item_id"], "source": "thread_history_sqlite"}

                if itype == "userMessage":
                    text_parts: list[str] = []
                    media_list: list[MediaBlock] = []
                    for blk in obj.get("content") or []:
                        if isinstance(blk, dict):
                            bt = blk.get("type")
                            if bt in ("text", "input_text") and isinstance(blk.get("text"), str):
                                text_parts.append(blk["text"])
                            elif bt in ("image", "input_image", "localImage"):
                                u = blk.get("image_url") or blk.get("url") or blk.get("path")
                                mb = media_from_data_or_url(u)
                                if mb:
                                    media_list.append(mb)
                    txt = "\n".join(p for p in text_parts if p).strip()
                    if txt or media_list:
                        events.append(
                            IREvent(
                                kind=EventKind.MESSAGE,
                                role=Role.USER,
                                timestamp=ts,
                                text=txt or "[Image]",
                                media=media_list,
                                provenance=prov,
                            )
                        )
                elif itype == "agentMessage":
                    txt = obj.get("text") if isinstance(obj.get("text"), str) else extract_text(obj.get("content"))
                    if txt and txt.strip():
                        events.append(
                            IREvent(
                                kind=EventKind.MESSAGE,
                                role=Role.ASSISTANT,
                                timestamp=ts,
                                text=txt,
                                provenance=prov,
                            )
                        )
                elif itype == "reasoning":
                    parts: list[str] = []
                    for key in ("summary", "content"):
                        val = obj.get(key)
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
                elif itype == "commandExecution":
                    cid = str(obj.get("id") or f"cmd_{r['rollout_ordinal']}")
                    cmd = obj.get("command")
                    cmd_str = " ".join(cmd) if isinstance(cmd, list) else str(cmd or "")
                    cwd_val = obj.get("cwd") or ""
                    events.append(
                        IREvent(
                            kind=EventKind.TOOL_CALL,
                            role=Role.ASSISTANT,
                            timestamp=ts,
                            tool_name="exec_command",
                            canonical_tool="Bash",
                            tool_call_id=cid,
                            tool_input={"cmd": cmd_str, **({"workdir": cwd_val} if cwd_val else {})},
                            provenance=prov,
                        )
                    )
                    out_txt = str(obj.get("aggregatedOutput") or "")
                    exit_code = obj.get("exitCode")
                    events.append(
                        IREvent(
                            kind=EventKind.TOOL_RESULT,
                            role=Role.TOOL,
                            timestamp=ts,
                            tool_name="exec_command",
                            canonical_tool="Bash",
                            tool_call_id=cid,
                            text=out_txt,
                            is_error=isinstance(exit_code, int) and exit_code != 0,
                            provenance=prov,
                        )
                    )
                elif itype == "fileChange":
                    cid = str(obj.get("id") or f"fc_{r['rollout_ordinal']}")
                    changes = obj.get("changes") or []
                    events.append(
                        IREvent(
                            kind=EventKind.TOOL_CALL,
                            role=Role.ASSISTANT,
                            timestamp=ts,
                            tool_name="apply_patch",
                            canonical_tool="Edit",
                            tool_call_id=cid,
                            tool_input={"changes": changes},
                            provenance=prov,
                        )
                    )
                    events.append(
                        IREvent(
                            kind=EventKind.TOOL_RESULT,
                            role=Role.TOOL,
                            timestamp=ts,
                            tool_name="apply_patch",
                            canonical_tool="Edit",
                            tool_call_id=cid,
                            text=f"Status: {obj.get('status', 'completed')} ({len(changes)} file(s))",
                            provenance=prov,
                        )
                    )
                elif itype == "mcpToolCall":
                    cid = str(obj.get("id") or f"mcp_{r['rollout_ordinal']}")
                    srv = obj.get("server") or "mcp"
                    tl = obj.get("tool") or "tool"
                    tname = f"mcp__{srv}__{tl}"
                    events.append(
                        IREvent(
                            kind=EventKind.TOOL_CALL,
                            role=Role.ASSISTANT,
                            timestamp=ts,
                            tool_name=tname,
                            canonical_tool="MCP",
                            tool_call_id=cid,
                            tool_input=obj.get("arguments") if isinstance(obj.get("arguments"), dict) else {},
                            provenance=prov,
                        )
                    )
                    err = obj.get("error")
                    res = obj.get("result")
                    res_str = json.dumps(err or res, ensure_ascii=False) if isinstance(err or res, (dict, list)) else str(err or res or "")
                    events.append(
                        IREvent(
                            kind=EventKind.TOOL_RESULT,
                            role=Role.TOOL,
                            timestamp=ts,
                            tool_name=tname,
                            canonical_tool="MCP",
                            tool_call_id=cid,
                            text=res_str,
                            is_error=bool(err),
                            provenance=prov,
                        )
                    )
                elif itype == "webSearch":
                    cid = str(obj.get("id") or f"ws_{r['rollout_ordinal']}")
                    events.append(
                        IREvent(
                            kind=EventKind.TOOL_CALL,
                            role=Role.ASSISTANT,
                            timestamp=ts,
                            tool_name="web_search",
                            canonical_tool="WebSearch",
                            tool_call_id=cid,
                            tool_input={"query": obj.get("query") or ""},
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
                            text=json.dumps(obj.get("results") or "", ensure_ascii=False)[:4000],
                            provenance=prov,
                        )
                    )
                elif itype == "imageView":
                    img_p = obj.get("path")
                    if isinstance(img_p, str) and img_p:
                        mb = media_from_local_file(Path(img_p))
                        events.append(
                            IREvent(
                                kind=EventKind.MESSAGE,
                                role=Role.USER,
                                timestamp=ts,
                                text=f"[Viewed Image: {Path(img_p).name}]",
                                media=[mb],
                                provenance=prov,
                            )
                        )
                elif itype == "contextCompaction":
                    events.append(
                        IREvent(
                            kind=EventKind.COMPACTION,
                            role=Role.SYSTEM,
                            timestamp=ts,
                            text="Context compaction checkpoint",
                            provenance=prov,
                        )
                    )
                elif itype not in ("sleep",):
                    # Forward-compatible preservation of new Codex thread_items types
                    DRIFT_REGISTRY.record(
                        vendor="codex",
                        component="codex.sqlite.thread_items",
                        kind="unknown_block_type",
                        identifier=str(itype),
                        sample_keys=list(obj.keys()),
                    )
                    events.append(
                        IREvent(
                            kind=EventKind.EXTENSION,
                            role=Role.ASSISTANT,
                            timestamp=ts,
                            text=heuristic_text_from_unknown(obj, f"codex:{itype}"),
                            provenance=prov,
                            extra_fields={"raw_item": obj},
                        )
                    )
        return events

    def _parse_rollout_jsonl(self, path: Path) -> dict[str, Any]:
        """Parse a Codex rollout JSONL file (supports legacy, paginated, AND history_base!)."""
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
                # Keep latest cumulative or additive stats conservatively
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
                    if history_mode == "paginated":
                        # Paginated rollouts store canonical user/assistant messages in event_msg:item_completed
                        continue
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
                    # Extract summary text (previously discarded by session-migrate!)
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

    # =====================================================================
    # Pillar 2: Cross-Vendor Migration Writer (Target = Codex)
    # =====================================================================

    def write_migrated_session(
        self,
        source_session: IRSession,
        request: MigrationRequest,
        *,
        target_home_override: Path | None = None,
    ) -> MigrationResult:
        if source_session.vendor == Vendor.CODEX:
            raise ValueError("不支持同厂商迁移（Codex -> Codex），请直接使用原生平台能力。")

        target_home = (target_home_override or self.home).expanduser().resolve()
        target_id = str(uuid.uuid4())
        cwd_str = request.target_cwd or source_session.project_path or str(Path.cwd())
        target_cwd = Path(cwd_str.replace("/", "\\") if ":" in cwd_str else cwd_str)
        fallback_ts = valid_rfc3339(source_session.created_at) or utc_now_iso()
        title = request.custom_title or f"[{source_session.vendor.value}→codex] {source_session.title}"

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

        records: list[dict[str, Any]] = [
            {
                "timestamp": fallback_ts,
                "type": "session_meta",
                "payload": {
                    "session_id": target_id,
                    "id": target_id,
                    "timestamp": fallback_ts,
                    "cwd": str(target_cwd),
                    "originator": "agenthub",
                    "cli_version": PINNED_CODEX_VERSION,
                    "source": "cli",
                    "model_provider": "openai",
                    "history_mode": "legacy",
                },
            },
            {
                "timestamp": fallback_ts,
                "type": "event_msg",
                "payload": {"type": "thread_name_updated", "thread_name": title},
            },
        ]

        warnings: list[str] = []
        generated_ids: deque[str] = deque()
        seen_calls: set[str] = set()
        thinking_migrated = 0
        tools_translated = 0

        for ev in events:
            ev_ts = valid_rfc3339(ev.timestamp) or fallback_ts

            if ev.kind == EventKind.COMPACTION:
                records.append(
                    {
                        "timestamp": ev_ts,
                        "type": "compacted",
                        "payload": {"message": ev.text or "Context compacted prior to migration"},
                    }
                )
                compaction_applied = True
                continue

            if ev.kind == EventKind.THINKING:
                if not request.preserve_thinking or not ev.text:
                    continue
                think_block = f"<thinking>\n{ev.text.strip()}\n</thinking>"
                records.append(
                    {
                        "timestamp": ev_ts,
                        "type": "response_item",
                        "payload": {
                            "type": "message",
                            "role": "assistant",
                            "content": [{"type": "output_text", "text": think_block}],
                        },
                    }
                )
                thinking_migrated += 1
                continue

            if ev.kind == EventKind.EXTENSION and ev.text:
                records.append(
                    {
                        "timestamp": ev_ts,
                        "type": "response_item",
                        "payload": {
                            "type": "message",
                            "role": "assistant",
                            "content": [{"type": "output_text", "text": ev.text}],
                        },
                    }
                )
                continue

            if ev.kind == EventKind.MESSAGE and ev.role in (Role.USER, Role.ASSISTANT):
                is_asst = ev.role == Role.ASSISTANT
                role_str = "assistant" if is_asst else "user"
                ctype = "output_text" if is_asst else "input_text"
                cblocks: list[dict[str, Any]] = []
                for mb in ev.media:
                    u = media_to_codex_url(mb)
                    if u and not is_asst:
                        cblocks.append({"type": "input_image", "image_url": u})
                    elif not u:
                        warnings.append(f"跳过无法编码为 data URL 的附件: {mb.filename or mb.local_path or 'unknown'}")
                if ev.text and not (ev.text == "[Image]" and cblocks):
                    cblocks.append({"type": ctype, "text": ev.text})
                    records.append(
                        {
                            "timestamp": ev_ts,
                            "type": "event_msg",
                            "payload": {
                                "type": "agent_message" if is_asst else "user_message",
                                "message": ev.text,
                            },
                        }
                    )
                if cblocks:
                    records.append(
                        {
                            "timestamp": ev_ts,
                            "type": "response_item",
                            "payload": {"type": "message", "role": role_str, "content": cblocks},
                        }
                    )
                continue

            if ev.kind == EventKind.TOOL_CALL:
                cid = ev.tool_call_id or f"call_agenthub_{uuid.uuid4().hex}"
                if not ev.tool_call_id:
                    generated_ids.append(cid)
                if cid in seen_calls:
                    cid = f"{cid}_{uuid.uuid4().hex[:6]}"
                    generated_ids.append(cid)
                seen_calls.add(cid)
                if request.translate_tools:
                    tname, tinp = translate_tool_call(ev.tool_name, ev.tool_input, Vendor.CODEX)
                    if tname != ev.tool_name:
                        tools_translated += 1
                else:
                    tname = ev.tool_name or "unknown_tool"
                    tinp = ev.tool_input if isinstance(ev.tool_input, dict) else {"input": ev.tool_input}
                records.append(
                    {
                        "timestamp": ev_ts,
                        "type": "response_item",
                        "payload": {
                            "type": "function_call",
                            "name": tname,
                            "arguments": json.dumps(tinp, ensure_ascii=False, separators=(",", ":")),
                            "call_id": cid,
                        },
                    }
                )
                continue

            if ev.kind == EventKind.TOOL_RESULT:
                cid = ev.tool_call_id
                if not cid or cid not in seen_calls:
                    cid = generated_ids.popleft() if generated_ids else (cid or f"call_orphan_{uuid.uuid4().hex}")
                out_payload: str | list[dict[str, Any]]
                if ev.media:
                    blocks: list[dict[str, Any]] = []
                    if ev.text:
                        blocks.append({"type": "input_text", "text": ev.text})
                    for mb in ev.media:
                        u = media_to_codex_url(mb)
                        if u:
                            blocks.append({"type": "input_image", "image_url": u})
                    out_payload = blocks if blocks else (ev.text or "")
                else:
                    out_payload = ev.text or ""
                records.append(
                    {
                        "timestamp": ev_ts,
                        "type": "response_item",
                        "payload": {
                            "type": "function_call_output",
                            "call_id": cid,
                            "output": out_payload,
                        },
                    }
                )

        dt = datetime.fromisoformat(fallback_ts.replace("Z", "+00:00")).astimezone(UTC)
        fname = f"rollout-{dt.strftime('%Y-%m-%dT%H-%M-%S')}-{target_id}.jsonl"
        out_path = target_home / "sessions" / dt.strftime("%Y") / dt.strftime("%m") / dt.strftime("%d") / fname
        atomic_write_bytes(out_path, encode_jsonl(records))

        # Update session_index.jsonl so Codex CLI/Desktop shows the human-readable thread name!
        sidx_path = target_home / "session_index.jsonl"
        idx_entry = json.dumps(
            {"id": target_id, "thread_name": title, "updated_at": utc_now_iso()},
            ensure_ascii=False,
        ) + "\n"
        with open(sidx_path, "a", encoding="utf-8") as fp:
            fp.write(idx_entry)

        return MigrationResult(
            source_vendor=source_session.vendor,
            source_session_id=source_session.id,
            target_vendor=Vendor.CODEX,
            target_session_id=target_id,
            target_path=str(out_path),
            resume_command=self.platform.build_resume_command("codex", target_id, target_cwd, title),
            events_migrated=len(records),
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
        # 1. Global AGENTS.md
        agents_md = self.home / "AGENTS.md"
        if agents_md.is_file():
            items.append(self._mem_from_file(agents_md, scope="global"))

        # 2. ~/.codex/memories/*.md & rollout_summaries/*.md
        mem_dir = self.home / "memories"
        if mem_dir.is_dir():
            for md in sorted(mem_dir.glob("*.md")):
                items.append(self._mem_from_file(md, scope="global"))
            rs_dir = mem_dir / "rollout_summaries"
            if rs_dir.is_dir():
                for md in sorted(rs_dir.glob("*.md"), key=lambda p: p.stat().st_mtime, reverse=True):
                    items.append(self._mem_from_file(md, scope="rollout_summary"))
        return items

    def _mem_from_file(self, path: Path, *, scope: str) -> IRMemoryItem:
        st = path.stat()
        digest = hashlib.sha1(str(path).encode("utf-8")).hexdigest()[:12]
        return IRMemoryItem(
            id=f"codex-mem-{digest}",
            vendor=Vendor.CODEX,
            scope=scope,
            title=path.name,
            file_path=str(path),
            content=path.read_text(encoding="utf-8", errors="replace"),
            updated_at=epoch_to_iso(st.st_mtime),
            size_bytes=st.st_size,
            writable=True,
        )

    def save_memory(self, file_path: str, content: str) -> IRMemoryItem:
        target = Path(file_path).expanduser().resolve()
        allowed_root = self.home.resolve()
        if not str(target).lower().startswith(str(allowed_root).lower()):
            raise ValueError(f"安全限制：只允许写入 Codex 目录 {allowed_root} 下的记忆文件")
        atomic_write_bytes(target, content.encode("utf-8"))
        scope = "rollout_summary" if "rollout_summaries" in str(target) else "global"
        return self._mem_from_file(target, scope=scope)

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

    def _read_config_toml(self) -> dict[str, Any]:
        cfg_p = self.home / "config.toml"
        if not cfg_p.is_file():
            return {}
        try:
            return tomllib.loads(cfg_p.read_text(encoding="utf-8", errors="replace"))
        except Exception:
            return {}

    def _write_config_toml(self, doc: dict[str, Any]) -> None:
        cfg_p = self.home / "config.toml"
        atomic_write_bytes(cfg_p, tomli_w.dumps(doc).encode("utf-8"))

    def list_skills(self) -> list[IRSkill]:
        skills: list[IRSkill] = []
        # User skills in ~/.codex/skills/<name>/SKILL.md + system skills in ~/.codex/skills/.system/<name>/SKILL.md
        skills_root = self.home / "skills"
        if skills_root.is_dir():
            for sdir in sorted(skills_root.iterdir()):
                if not sdir.is_dir():
                    continue
                if sdir.name == ".system":
                    for sys_dir in sorted(sdir.iterdir()):
                        smd = sys_dir / "SKILL.md"
                        if sys_dir.is_dir() and smd.is_file():
                            skills.append(self._parse_skill(sys_dir, smd, scope="system", writable=False))
                else:
                    smd = sdir / "SKILL.md"
                    if smd.is_file():
                        skills.append(self._parse_skill(sdir, smd, scope="global", writable=True))

        # Memory-derived skills in ~/.codex/memories/skills/<name>/SKILL.md
        mem_skills = self.home / "memories" / "skills"
        if mem_skills.is_dir():
            for sdir in sorted(mem_skills.iterdir()):
                smd = sdir / "SKILL.md"
                if sdir.is_dir() and smd.is_file():
                    skills.append(self._parse_skill(sdir, smd, scope="memory_derived", writable=True))
        return skills

    def _parse_skill(self, sdir: Path, smd: Path, *, scope: str, writable: bool) -> IRSkill:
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
            id=f"codex-skill-{digest}",
            name=sdir.name,
            vendor=Vendor.CODEX,
            scope=scope,
            description=desc,
            dir_path=str(sdir),
            skill_md_path=str(smd),
            content=txt,
            supporting_files=others[:30],
            writable=writable,
        )

    def save_skill(self, name: str, content: str, *, scope: str = "global", project_path: str = "") -> IRSkill:
        safe_name = re.sub(r"[^a-zA-Z0-9_-]", "-", name.strip()).strip("-")
        if not safe_name:
            raise ValueError("Skill 名称无效")
        base = (Path(project_path) / ".agents" / "skills") if (scope == "project" and project_path) else (self.home / "skills")
        sdir = base / safe_name
        smd = sdir / "SKILL.md"
        atomic_write_bytes(smd, content.encode("utf-8"))
        return self._parse_skill(sdir, smd, scope=scope, writable=True)

    def delete_skill(self, skill_md_path: str) -> bool:
        target = Path(skill_md_path).expanduser().resolve()
        if not target.is_file() or ".system" in target.parts:
            return False
        if target.name == "SKILL.md" and str(target).lower().startswith(str(self.home.resolve()).lower()):
            shutil.rmtree(target.parent)
            return True
        return False

    def list_plugins(self) -> list[IRPlugin]:
        doc = self._read_config_toml()
        plugins_tbl = doc.get("plugins")
        plugins: list[IRPlugin] = []
        if isinstance(plugins_tbl, dict):
            for pid, pcfg in sorted(plugins_tbl.items()):
                enabled = pcfg.get("enabled", True) if isinstance(pcfg, dict) else True
                name_part, _, mkt_part = pid.partition("@")
                plugins.append(
                    IRPlugin(
                        id=f"codex-plugin-{pid}",
                        name=pid,
                        vendor=Vendor.CODEX,
                        display_name=name_part,
                        description=f"Marketplace: {mkt_part}" if mkt_part else "Codex Plugin",
                        enabled=bool(enabled),
                        path=str(self.home / "config.toml"),
                    )
                )
        return plugins

    def toggle_plugin(self, plugin_name: str, enabled: bool) -> bool:
        doc = self._read_config_toml()
        plugins_tbl = doc.setdefault("plugins", {})
        if isinstance(plugins_tbl, dict):
            entry = plugins_tbl.setdefault(plugin_name, {})
            if isinstance(entry, dict):
                entry["enabled"] = bool(enabled)
                self._write_config_toml(doc)
                return True
        return False

    def list_mcp_servers(self) -> list[IRMcpServer]:
        doc = self._read_config_toml()
        mcp_tbl = doc.get("mcp_servers")
        servers: list[IRMcpServer] = []
        if isinstance(mcp_tbl, dict):
            for name, cfg in sorted(mcp_tbl.items()):
                if not isinstance(cfg, dict):
                    continue
                url = cfg.get("url")
                env_dict = cfg.get("env") if isinstance(cfg.get("env"), dict) else {}
                hdr_dict = cfg.get("http_headers") if isinstance(cfg.get("http_headers"), dict) else {}
                servers.append(
                    IRMcpServer(
                        id=f"codex-mcp-{name}",
                        name=name,
                        vendor=Vendor.CODEX,
                        scope="global",
                        transport="http" if url else "stdio",
                        command=cfg.get("command"),
                        args=[str(a) for a in (cfg.get("args") or [])] if isinstance(cfg.get("args"), list) else [],
                        url=url,
                        cwd=cfg.get("cwd"),
                        env_keys=sorted(env_dict.keys()),
                        header_keys=sorted(hdr_dict.keys()),
                        enabled=cfg.get("enabled", True) is not False,
                        source_path=str(self.home / "config.toml"),
                        raw_config={k: v for k, v in cfg.items() if k not in ("env", "http_headers")},
                    )
                )
        return servers

    def upsert_mcp_server(self, name: str, config: dict[str, Any]) -> IRMcpServer:
        doc = self._read_config_toml()
        mcp_tbl = doc.setdefault("mcp_servers", {})
        existing = mcp_tbl.get(name) if isinstance(mcp_tbl.get(name), dict) else {}
        entry: dict[str, Any] = dict(existing)
        if config.get("url"):
            entry.pop("command", None)
            entry.pop("args", None)
            entry["url"] = config["url"]
            if isinstance(config.get("headers"), dict) and config["headers"]:
                entry["http_headers"] = config["headers"]
        else:
            entry.pop("url", None)
            entry["command"] = config.get("command", "")
            if isinstance(config.get("args"), list):
                entry["args"] = config["args"]
            if config.get("cwd"):
                entry["cwd"] = config["cwd"]
            if isinstance(config.get("env"), dict) and config["env"]:
                entry["env"] = config["env"]
        mcp_tbl[name] = entry
        self._write_config_toml(doc)
        return next(s for s in self.list_mcp_servers() if s.name == name)

    def delete_mcp_server(self, name: str) -> bool:
        doc = self._read_config_toml()
        mcp_tbl = doc.get("mcp_servers")
        if isinstance(mcp_tbl, dict) and name in mcp_tbl:
            del mcp_tbl[name]
            self._write_config_toml(doc)
            return True
        return False

    # =====================================================================
    # Pillar 5: Personal Preferences
    # =====================================================================

    def get_preferences(self) -> IRVendorPreferences:
        doc = self._read_config_toml()
        desktop = doc.get("desktop") if isinstance(doc.get("desktop"), dict) else {}
        win = doc.get("windows") if isinstance(doc.get("windows"), dict) else {}
        instr_p = self.home / "AGENTS.md"
        instr_txt = instr_p.read_text(encoding="utf-8", errors="replace") if instr_p.is_file() else ""
        # Strip MCP env secrets before returning raw_settings to UI
        safe_raw = json.loads(json.dumps(doc, default=str))
        if isinstance(safe_raw.get("mcp_servers"), dict):
            for srv in safe_raw["mcp_servers"].values():
                if isinstance(srv, dict) and "env" in srv:
                    srv["env"] = {k: "***REDACTED***" for k in srv["env"]}
        return IRVendorPreferences(
            vendor=Vendor.CODEX,
            config_path=str(self.home / "config.toml"),
            instructions_path=str(instr_p),
            instructions_content=instr_txt,
            model=str(doc.get("model") or ""),
            reasoning_effort=str(doc.get("model_reasoning_effort") or ""),
            theme=str(desktop.get("appearanceTheme") or ""),
            sandbox_mode=str(win.get("sandbox") or doc.get("sandbox_mode") or ""),
            approval_policy=str(doc.get("approval_policy") or ""),
            raw_settings=safe_raw,
        )

    def update_preferences(self, updates: dict[str, Any]) -> IRVendorPreferences:
        doc = self._read_config_toml()
        if "model" in updates and updates["model"] is not None:
            if updates["model"]:
                doc["model"] = updates["model"]
            else:
                doc.pop("model", None)
        if "reasoning_effort" in updates and updates["reasoning_effort"] is not None:
            if updates["reasoning_effort"]:
                doc["model_reasoning_effort"] = updates["reasoning_effort"]
            else:
                doc.pop("model_reasoning_effort", None)
        if "theme" in updates and updates["theme"]:
            doc.setdefault("desktop", {})["appearanceTheme"] = updates["theme"]
        if "sandbox_mode" in updates and updates["sandbox_mode"]:
            doc.setdefault("windows", {})["sandbox"] = updates["sandbox_mode"]
        if "approval_policy" in updates and updates["approval_policy"]:
            doc["approval_policy"] = updates["approval_policy"]
        self._write_config_toml(doc)

        if "instructions_content" in updates and isinstance(updates["instructions_content"], str):
            instr_p = self.home / "AGENTS.md"
            atomic_write_bytes(instr_p, updates["instructions_content"].encode("utf-8"))

        return self.get_preferences()
