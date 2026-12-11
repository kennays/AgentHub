"""Antigravity Desktop surface driver.

Owns Antigravity Desktop's UI & search stores:
1. brain/<id>/.system_generated/logs/transcript_full.jsonl (& transcript.jsonl) + artifacts
2. annotations/<id>.pbtxt
3. conversation_summaries.db (`conversation_summaries` + `conversations_fts` FTS5 virtual table)
4. agyhub_summaries_proto.pb sidebar summary cache
"""

from __future__ import annotations

import json
import re
import sqlite3
import time
import uuid
from collections import deque
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from app.adapters.antigravity.core import (
    PBTXT_SECONDS_RE,
    PBTXT_TITLE_RE,
    WIN_PATH_IN_TEXT_RE,
    PreparedAntigravityMigration,
    clean_antigravity_user_input,
    decode_pbtxt_escaped_utf8,
    format_antigravity_file_uri,
    format_antigravity_unencoded_file_uri,
    pb_bytes,
    pb_text,
    pb_timestamp_from_iso,
    pb_varint,
)
from app.adapters.base import BaseSessionSurface, SurfaceKind
from app.adapters.common import (
    atomic_write_bytes,
    encode_jsonl,
    epoch_to_iso,
    extract_markdown_local_media,
    extract_tagged_media_from_text,
    iter_jsonl_safe,
    media_from_local_file,
    normalize_path_str,
    project_name_from_path,
    valid_rfc3339,
)
from app.core.schema_tolerant import (
    DRIFT_REGISTRY,
    capture_unknown_fields,
    heuristic_text_from_unknown,
)
from app.models.ir import EventKind, IREvent, IRSession, MediaBlock, Role, TokenUsage, Vendor
from app.services.tool_translator import canonicalize_tool_name, normalize_source_tool_call


class AntigravityDesktopSurface(BaseSessionSurface):
    """Owns Antigravity Desktop brain logs, pbtxt annotations, summary SQLite/FTS5, and proto cache."""

    vendor = Vendor.ANTIGRAVITY
    surface = SurfaceKind.DESKTOP

    def __init__(self, agy_home: Path, config_home: Path) -> None:
        self.agy_home = agy_home
        self.config_home = config_home

    def discover_brain_conversation_ids(self) -> set[str]:
        ids: set[str] = set()
        brain_dir = self.agy_home / "brain"
        if brain_dir.is_dir():
            for d in brain_dir.iterdir():
                if d.is_dir() and (
                    (d / ".system_generated" / "logs" / "transcript.jsonl").is_file()
                    or (d / ".system_generated" / "logs" / "transcript_full.jsonl").is_file()
                ):
                    ids.add(d.name)
        return ids

    def known_project_paths(self) -> list[str]:
        proj_dir = self.config_home / "projects"
        paths: list[str] = []
        if not proj_dir.is_dir():
            return paths
        for jf in proj_dir.glob("*.json"):
            try:
                doc = json.loads(jf.read_text(encoding="utf-8", errors="replace"))
                for res in doc.get("projectResources") or []:
                    if isinstance(res, dict):
                        for v in res.values():
                            if isinstance(v, str) and (":/" in v or ":\\" in v or v.startswith("file://")):
                                norm = normalize_path_str(v)
                                if norm:
                                    paths.append(norm)
            except Exception:
                continue
        return paths

    def read_annotation(self, conv_id: str) -> tuple[str | None, str | None]:
        pbtxt = self.agy_home / "annotations" / f"{conv_id}.pbtxt"
        if not pbtxt.is_file():
            return None, None
        raw = pbtxt.read_bytes()
        title: str | None = None
        tm = PBTXT_TITLE_RE.search(raw)
        if tm:
            title = decode_pbtxt_escaped_utf8(tm.group(1)).strip() or None
        view_ts: str | None = None
        sm = PBTXT_SECONDS_RE.search(raw)
        if sm:
            view_ts = epoch_to_iso(int(sm.group(1)))
        return title, view_ts

    def parse_conversation(self, conv_id: str, *, known_projects: list[str]) -> IRSession | None:
        brain_conv = self.agy_home / "brain" / conv_id
        logs_dir = brain_conv / ".system_generated" / "logs"
        tf_full = logs_dir / "transcript_full.jsonl"
        tf_compact = logs_dir / "transcript.jsonl"
        tf_path = tf_full if tf_full.is_file() else (tf_compact if tf_compact.is_file() else None)
        if tf_path is None:
            return None

        ann_title, ann_view_ts = self.read_annotation(conv_id)
        events: list[IREvent] = []
        pending_tool_calls: deque[tuple[str, str]] = deque()
        usage = TokenUsage()
        model = ""
        created_at: str | None = None
        updated_at: str | None = None
        first_user_text = ""
        subagent_ids: list[str] = []
        parent_session_id: str | None = None
        candidate_paths: list[str] = []

        raw_steps = list(iter_jsonl_safe(tf_path))
        total_raw = len(raw_steps)

        for pos, (idx, step) in enumerate(raw_steps):
            stype = step.get("type")
            step_idx = step.get("step_index", idx)
            ts = valid_rfc3339(step.get("created_at"))
            if ts:
                if not created_at:
                    created_at = ts
                updated_at = ts
            prov = {"record_index": idx, "step_index": step_idx, "step_type": stype}

            if stype == "USER_INPUT":
                raw_c = step.get("content") if isinstance(step.get("content"), str) else ""
                cleaned, uploaded = clean_antigravity_user_input(raw_c)
                cleaned, tagged_u_media = extract_tagged_media_from_text(cleaned)
                if cleaned and not first_user_text:
                    first_user_text = cleaned
                media_list: list[MediaBlock] = []
                seen_u_paths: set[str] = set()
                for up_str in uploaded:
                    up_p = Path(up_str)
                    if up_p.exists():
                        seen_u_paths.add(str(up_p.resolve()).lower())
                        media_list.append(media_from_local_file(up_p))
                for tm in tagged_u_media:
                    if tm.local_path and str(Path(tm.local_path).resolve()).lower() not in seen_u_paths:
                        media_list.append(tm)
                if cleaned or media_list:
                    events.append(
                        IREvent(
                            index=len(events),
                            kind=EventKind.MESSAGE,
                            role=Role.USER,
                            timestamp=ts,
                            text=cleaned or "[Image]",
                            media=media_list,
                            provenance=prov,
                        )
                    )

            elif stype == "PLANNER_RESPONSE":
                step_status = str(step.get("status") or "").upper()
                if step_status.endswith("ERROR"):
                    # Platform/network failed retry attempt (e.g. unexpected EOF) - not part of valid context
                    continue

                tcalls_raw = step.get("tool_calls")
                tcalls: list[Any] = list(tcalls_raw) if isinstance(tcalls_raw, list) else []
                if tcalls:
                    # Check if a platform stream ERROR_MESSAGE aborted this step before tools executed
                    n_generic = 0
                    saw_platform_error = False
                    look = pos + 1
                    while look < total_raw:
                        nxt_type = raw_steps[look][1].get("type")
                        if nxt_type in ("PLANNER_RESPONSE", "USER_INPUT"):
                            break
                        if nxt_type == "GENERIC":
                            n_generic += 1
                        elif nxt_type == "ERROR_MESSAGE":
                            saw_platform_error = True
                        look += 1
                    if saw_platform_error and n_generic < len(tcalls):
                        tcalls = tcalls[:n_generic]
                        if not tcalls and not str(step.get("content") or "").strip():
                            continue

                extra_pr = capture_unknown_fields(
                    step,
                    {
                        "cache_read_tokens", "content", "created_at", "error",
                        "input_tokens", "model", "output_tokens", "source",
                        "status", "step_index", "thinking", "tool_calls",
                        "type", "truncated_fields",
                    },
                    vendor="antigravity",
                    component="antigravity.transcript",
                    record_label="PLANNER_RESPONSE",
                )
                if isinstance(step.get("model"), str) and step["model"]:
                    model = step["model"]
                usage.input_tokens += int(step.get("input_tokens") or 0)
                usage.output_tokens += int(step.get("output_tokens") or 0)
                usage.cache_read_tokens += int(step.get("cache_read_tokens") or 0)

                think_txt = step.get("thinking")
                if isinstance(think_txt, str) and think_txt.strip():
                    events.append(
                        IREvent(
                            index=len(events),
                            kind=EventKind.THINKING,
                            role=Role.ASSISTANT,
                            timestamp=ts,
                            text=think_txt.strip(),
                            provenance=prov,
                        )
                    )

                resp_txt = step.get("content")
                if isinstance(resp_txt, str) and resp_txt.strip():
                    md_media = extract_markdown_local_media(resp_txt)
                    events.append(
                        IREvent(
                            index=len(events),
                            kind=EventKind.MESSAGE,
                            role=Role.ASSISTANT,
                            timestamp=ts,
                            text=resp_txt,
                            media=md_media,
                            provenance=prov,
                            extra_fields=extra_pr,
                        )
                    )

                if tcalls:
                    for tc_idx, tc in enumerate(tcalls):
                        if not isinstance(tc, dict):
                            continue
                        tname = str(tc.get("name") or "unknown_tool")
                        targs = tc.get("args") if isinstance(tc.get("args"), dict) else {}
                        cid = f"agy_{conv_id[:8]}_{step_idx}_{tc_idx}"
                        pending_tool_calls.append((cid, tname))

                        for v in targs.values():
                            if isinstance(v, str):
                                for pm in WIN_PATH_IN_TEXT_RE.findall(v):
                                    norm_p = normalize_path_str(pm)
                                    if norm_p and ".gemini" not in norm_p.lower():
                                        candidate_paths.append(norm_p)
                        if tname == "send_message" and isinstance(targs.get("Recipient"), str):
                            parent_session_id = parent_session_id or targs["Recipient"].strip('" ')

                        canon_kind, canon_inp = normalize_source_tool_call(
                            "antigravity",
                            tname,
                            targs,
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
                                tool_call_id=cid,
                                tool_input=targs,
                                provenance={**prov, "tool_index": tc_idx},
                            )
                        )

            elif stype == "GENERIC":
                raw_out = step.get("content")
                out_str = (
                    json.dumps(raw_out, ensure_ascii=False)
                    if isinstance(raw_out, (dict, list))
                    else str(raw_out or "")
                )
                out_str, tool_media = extract_tagged_media_from_text(out_str)
                cid, tname = (
                    pending_tool_calls.popleft()
                    if pending_tool_calls
                    else (f"agy_gen_{step_idx}", "generic_tool")
                )
                if tname == "invoke_subagent" and "conversationId" in out_str:
                    for m_id in re.findall(r'"conversationId"\s*:\s*"([0-9a-f-]{36})"', out_str):
                        if m_id not in subagent_ids:
                            subagent_ids.append(m_id)
                events.append(
                    IREvent(
                        index=len(events),
                        kind=EventKind.TOOL_RESULT,
                        role=Role.TOOL,
                        timestamp=ts,
                        tool_name=tname,
                        canonical_tool=canonicalize_tool_name(tname),
                        tool_call_id=cid,
                        text=out_str,
                        is_error=str(step.get("status") or "").upper().endswith("ERROR"),
                        media=tool_media,
                        provenance=prov,
                    )
                )

            elif stype == "CHECKPOINT":
                cp_txt = step.get("content") if isinstance(step.get("content"), str) else "Antigravity checkpoint"
                events.append(
                    IREvent(
                        index=len(events),
                        kind=EventKind.COMPACTION,
                        role=Role.SYSTEM,
                        timestamp=ts,
                        text=cp_txt,
                        provenance=prov,
                    )
                )

            elif stype in ("SYSTEM_MESSAGE", "ERROR_MESSAGE"):
                # Platform-level runtime/network errors and internal system status are not conversation context
                continue
            else:
                stype_str = str(stype or "UNKNOWN_STEP")
                DRIFT_REGISTRY.record(
                    vendor="antigravity",
                    component="antigravity.transcript",
                    kind="unknown_record_type",
                    identifier=stype_str,
                    sample_keys=list(step.keys()),
                    source_hint=conv_id,
                )
                events.append(
                    IREvent(
                        index=len(events),
                        kind=EventKind.EXTENSION,
                        role=Role.ASSISTANT,
                        timestamp=ts,
                        text=heuristic_text_from_unknown(step, f"antigravity:{stype_str}"),
                        provenance=prov,
                        extra_fields={"raw_step": step},
                    )
                )

        artifacts: list[str] = []
        if brain_conv.is_dir():
            for f in sorted(brain_conv.iterdir()):
                if f.is_file() and not f.name.endswith(".metadata.json") and not f.name.startswith("."):
                    artifacts.append(str(f))

        proj_path = ""
        for cp in candidate_paths:
            for kp in known_projects:
                if cp.lower().startswith(kp.lower()):
                    proj_path = kp
                    break
            if proj_path:
                break
        if not proj_path and candidate_paths:
            for cp in candidate_paths:
                parts = cp.split("/")
                if len(parts) >= 2 and len(parts[0]) == 2 and parts[0][1] == ":":
                    cand = f"{parts[0]}/{parts[1]}"
                    if Path(cand.replace("/", "\\")).exists():
                        proj_path = cand
                        break

        updated_at = ann_view_ts or updated_at or epoch_to_iso(tf_path.stat().st_mtime)
        created_at = created_at or updated_at
        title = ann_title or (
            first_user_text.splitlines()[0][:80] if first_user_text else f"Antigravity {conv_id[:8]}"
        )

        return IRSession(
            id=conv_id,
            vendor=Vendor.ANTIGRAVITY,
            title=title,
            project_path=proj_path,
            project_name=project_name_from_path(proj_path),
            model=model,
            created_at=created_at,
            updated_at=updated_at,
            event_count=len(events),
            message_count=sum(1 for e in events if e.kind == EventKind.MESSAGE),
            tool_call_count=sum(1 for e in events if e.kind == EventKind.TOOL_CALL),
            thinking_count=sum(1 for e in events if e.kind == EventKind.THINKING),
            compaction_count=sum(1 for e in events if e.kind == EventKind.COMPACTION),
            extension_count=sum(1 for e in events if e.kind == EventKind.EXTENSION),
            has_media=any(bool(e.media) for e in events),
            is_subagent=parent_session_id is not None,
            parent_session_id=parent_session_id,
            subagent_ids=subagent_ids,
            artifacts=artifacts,
            source_path=str(tf_path),
            storage_channel="transcript_full" if tf_path.name == "transcript_full.jsonl" else "transcript",
            snippet=(first_user_text[:160] if first_user_text else title),
            token_usage=usage,
            events=events,
        )

    def write_desktop_sidecars_and_index(
        self,
        target_agy_home: Path,
        prepared: PreparedAntigravityMigration,
    ) -> None:
        """Write annotations/<id>.pbtxt, transcript JSONLs, conversation_summaries.db (+ FTS5), and proto cache."""
        now_sec = int(time.time())
        escaped_title = prepared.title.replace("\\", "\\\\").replace('"', '\\"')
        pbtxt_content = f'title:"{escaped_title}"  last_user_view_time:{{seconds:{now_sec}  nanos:0}}\n'
        ann_path = target_agy_home / "annotations" / f"{prepared.target_id}.pbtxt"
        atomic_write_bytes(ann_path, pbtxt_content.encode("utf-8"))

        logs_dir = target_agy_home / "brain" / prepared.target_id / ".system_generated" / "logs"
        jsonl_bytes = encode_jsonl(prepared.transcript_lines)
        atomic_write_bytes(logs_dir / "transcript.jsonl", jsonl_bytes)
        atomic_write_bytes(logs_dir / "transcript_full.jsonl", jsonl_bytes)

        self._register_desktop_summary(target_agy_home, prepared)

    def _register_desktop_summary(
        self,
        target_agy_home: Path,
        prepared: PreparedAntigravityMigration,
    ) -> None:
        now_dt = datetime.now(UTC)
        now_sec = int(now_dt.timestamp())
        now_nanos = now_dt.microsecond * 1000
        now_ns_total = now_sec * 1_000_000_000 + now_nanos
        now_sql_dt = now_dt.strftime("%Y-%m-%d %H:%M:%S.%f+00:00")

        ws_uri = format_antigravity_file_uri(prepared.target_cwd) if prepared.has_explicit_cwd else ""
        unencoded_ws_uri = (
            format_antigravity_unencoded_file_uri(prepared.target_cwd) if prepared.has_explicit_cwd else ""
        )
        ws_uris_json = json.dumps([ws_uri]) if prepared.has_explicit_cwd else ""
        project_id = prepared.project_id
        step_count = len(prepared.db_rows)

        summaries_db = target_agy_home / "conversation_summaries.db"
        if not summaries_db.is_file():
            return

        try:
            conn = sqlite3.connect(str(summaries_db), timeout=10.0)
            try:
                actual_cols = {
                    r[1] for r in conn.execute("PRAGMA table_info('conversation_summaries')").fetchall()
                }
                mod_pb = pb_varint(1, now_sec) + (pb_varint(2, now_nanos) if now_nanos else b"")
                create_pb = pb_timestamp_from_iso(prepared.started_at)
                ann_pb = (
                    pb_text(1, prepared.title)
                    + pb_bytes(7, mod_pb)
                    + pb_varint(12, 1)
                    + pb_varint(19, 3)
                )
                raw_summary_pb = (
                    pb_text(1, prepared.title)
                    + pb_varint(2, step_count)
                    + pb_bytes(3, mod_pb)
                    + pb_text(4, prepared.trajectory_id)
                    + pb_varint(5, 1)
                    + pb_bytes(7, create_pb)
                )
                if prepared.has_explicit_cwd:
                    raw_summary_pb += pb_bytes(
                        9, pb_text(1, unencoded_ws_uri) + pb_text(2, unencoded_ws_uri)
                    )
                raw_summary_pb += (
                    pb_bytes(10, mod_pb)
                    + pb_bytes(15, ann_pb)
                    + pb_varint(16, prepared.last_user_step_idx)
                    + pb_bytes(17, prepared.traj_meta_pb)
                    + pb_varint(22, 4)
                    + pb_varint(28, 4)
                )

                candidate: dict[str, Any] = {
                    "conversation_id": prepared.target_id,
                    "title": prepared.title,
                    "preview": prepared.title,
                    "step_count": step_count,
                    "last_modified_time": now_sql_dt,
                    "workspace_uris": ws_uris_json,
                    "status": "CASCADE_RUN_STATUS_IDLE",
                    "source": "",
                    "project_id": project_id,
                    "agent_name": "",
                    "parent_conversation_id": "",
                    "nesting_depth": 0,
                    "battle_id": "",
                    "winning_conversation_id": "",
                    "not_fully_idle": 0,
                    "killed": 0,
                    "last_user_input_time": now_sql_dt,
                    "last_user_input_step_index": prepared.last_user_step_idx,
                    "app_data_dir": "antigravity",
                    "raw_summary": raw_summary_pb,
                    "group_id": "",
                }
                filtered = {k: v for k, v in candidate.items() if k in actual_cols}
                if filtered:
                    cols_sql = ", ".join(f'"{k}"' for k in filtered)
                    ph_sql = ", ".join("?" for _ in filtered)
                    conn.execute(
                        f"INSERT OR REPLACE INTO conversation_summaries ({cols_sql}) VALUES ({ph_sql})",
                        tuple(filtered.values()),
                    )

                tbls = {
                    r[0]
                    for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()
                }
                if "conversations_fts" in tbls:
                    fts_cols = {
                        r[1] for r in conn.execute("PRAGMA table_info('conversations_fts')").fetchall()
                    }
                    ws_label = str(prepared.target_cwd.resolve()) if prepared.has_explicit_cwd else ""
                    proj_label = prepared.target_cwd.resolve().name if prepared.has_explicit_cwd else ""
                    meta_fts = {
                        "conversation_id": prepared.target_id,
                        "chunk_index": -1,
                        "chunk_first_step": 0,
                        "chunk_last_step": 0,
                        "last_modified_time": now_ns_total,
                        "step_count": step_count,
                        "last_step_created_at": now_ns_total,
                        "archived": 0,
                        "user_step_byte_offsets": b"",
                        "agent_step_byte_offsets": b"",
                        "title": prepared.title,
                        "workspace": ws_label,
                        "project": proj_label,
                        "user_body": "",
                        "agent_body": "",
                    }
                    m_filt = {k: v for k, v in meta_fts.items() if k in fts_cols}
                    if m_filt:
                        conn.execute(
                            f"INSERT INTO conversations_fts ({', '.join(m_filt)}) VALUES ({', '.join('?' for _ in m_filt)})",
                            tuple(m_filt.values()),
                        )
                    body_fts = {
                        "conversation_id": prepared.target_id,
                        "chunk_index": 0,
                        "chunk_first_step": 0,
                        "chunk_last_step": max(step_count - 1, 0),
                        "last_modified_time": 0,
                        "step_count": 0,
                        "last_step_created_at": 0,
                        "archived": 0,
                        "user_step_byte_offsets": b"",
                        "agent_step_byte_offsets": b"",
                        "title": "",
                        "workspace": "",
                        "project": "",
                        "user_body": prepared.user_body,
                        "agent_body": prepared.agent_body,
                    }
                    b_filt = {k: v for k, v in body_fts.items() if k in fts_cols}
                    if b_filt:
                        conn.execute(
                            f"INSERT INTO conversations_fts ({', '.join(b_filt)}) VALUES ({', '.join('?' for _ in b_filt)})",
                            tuple(b_filt.values()),
                        )
                conn.commit()
            finally:
                conn.close()

            pb_cache = target_agy_home / "agyhub_summaries_proto.pb"
            if pb_cache.is_file():
                prev_bytes = pb_cache.read_bytes()
                cache_entry = pb_bytes(1, pb_text(1, prepared.target_id) + pb_bytes(2, raw_summary_pb))
                atomic_write_bytes(pb_cache, prev_bytes + cache_entry)
        except Exception as exc:
            prepared.warnings.append(f"Antigravity conversation_summaries.db 索引写入告警: {exc}")
