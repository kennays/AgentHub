"""Antigravity (反重力 Desktop & CLI) unified adapter.

Reads rich untruncated conversations from ~/.gemini/antigravity/brain/<id>/.system_generated/logs/transcript_full.jsonl
+ ~/.gemini/antigravity/annotations/<id>.pbtxt (with Windows-safe SQLite fallback for conversations/<id>.db).

Writes cross-vendor migrated sessions into Antigravity's native conversations/<id>.db (clean-room Protobuf wire
encoding adapted from MIT session-migrate without Linux binary restrictions, fixed for Windows SQLite file handles)
PLUS annotations/<id>.pbtxt and brain/<id>/.system_generated/logs/transcript_full.jsonl.
"""

from __future__ import annotations

import base64
import hashlib
import json
import os
import re
import shutil
import sqlite3
import tempfile
import time
import uuid
from collections import deque
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from urllib.parse import quote

from app.adapters.base import BaseAgentAdapter
from app.adapters.common import (
    atomic_write_bytes,
    encode_jsonl,
    epoch_to_iso,
    iter_jsonl_safe,
    media_from_local_file,
    normalize_path_str,
    project_name_from_path,
    readonly_sqlite_snapshot,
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

# Antigravity SQLite step types & protobuf field numbers (clean-room wire subset)
STEP_STATUS_DONE = 3
STEP_STATUS_ERROR = 7
STEP_TYPE_USER_INPUT = 14
STEP_TYPE_PLANNER_RESPONSE = 15
STEP_TYPE_GENERIC = 132
_STEP_PAYLOAD_FIELDS = {
    STEP_TYPE_USER_INPUT: 19,
    STEP_TYPE_PLANNER_RESPONSE: 20,
    STEP_TYPE_GENERIC: 140,
}

# Antigravity rule file limit is 24KB; chunk safely at 22KB when syncing large global instructions
ANTIGRAVITY_RULE_MAX_BYTES = 22000

_PBTXT_TITLE_RE = re.compile(rb'title:\s*"((?:[^"\\]|\\.)*)"')
_PBTXT_SECONDS_RE = re.compile(rb"seconds:\s*(\d+)")
_USER_REQ_RE = re.compile(r"<USER_REQUEST>(.*?)</USER_REQUEST>", re.DOTALL)
_ADD_META_RE = re.compile(r"<ADDITIONAL_METADATA>(.*?)</ADDITIONAL_METADATA>", re.DOTALL)
_WIN_PATH_IN_TEXT_RE = re.compile(r"(?<![A-Za-z0-9])([A-Za-z]:(?:\\|/)[A-Za-z0-9_.\-][^\"'<>|*?\r\n\t ]*)")


def _decode_pbtxt_escaped_utf8(raw_escaped: bytes) -> str:
    """Decode protobuf text-format escaped bytes (octal \\347\\233... or raw UTF-8) into str."""
    out = bytearray()
    i = 0
    n = len(raw_escaped)
    while i < n:
        b = raw_escaped[i]
        if b == 0x5C and i + 1 < n:  # backslash
            nxt = raw_escaped[i + 1]
            if 0x30 <= nxt <= 0x37:  # octal \nnn
                oct_digits = bytes([nxt])
                j = i + 2
                while j < min(i + 4, n) and 0x30 <= raw_escaped[j] <= 0x37:
                    oct_digits += bytes([raw_escaped[j]])
                    j += 1
                out.append(int(oct_digits, 8) & 0xFF)
                i = j
                continue
            esc_map = {ord("n"): 10, ord("r"): 13, ord("t"): 9, ord('"'): 34, ord("\\"): 92}
            out.append(esc_map.get(nxt, nxt))
            i += 2
        else:
            out.append(b)
            i += 1
    return out.decode("utf-8", errors="replace")


def _encode_varint(value: int) -> bytes:
    if value < 0:
        raise ValueError("negative varint unsupported")
    parts = bytearray()
    while value >= 0x80:
        parts.append((value & 0x7F) | 0x80)
        value >>= 7
    parts.append(value)
    return bytes(parts)


def _pb_varint(field_num: int, value: int) -> bytes:
    return _encode_varint((field_num << 3) | 0) + _encode_varint(value)


def _pb_bytes(field_num: int, data: bytes) -> bytes:
    return _encode_varint((field_num << 3) | 2) + _encode_varint(len(data)) + data


def _pb_text(field_num: int, text: str) -> bytes:
    return _pb_bytes(field_num, text.encode("utf-8"))


def _clean_antigravity_user_input(raw_content: str) -> tuple[str, list[str]]:
    """Strip <USER_REQUEST> wrapper and extract uploaded image paths from <ADDITIONAL_METADATA>."""
    uploaded_paths: list[str] = []
    meta_m = _ADD_META_RE.search(raw_content)
    if meta_m:
        meta_body = meta_m.group(1)
        idx = meta_body.find("The user has uploaded ")
        if idx >= 0:
            after = meta_body[idx:].splitlines()[1:]
            for ln in after:
                t = ln.strip()
                if not t or not t.startswith("- "):
                    break
                uploaded_paths.append(t[2:].strip())

    req_m = _USER_REQ_RE.search(raw_content)
    if req_m:
        return req_m.group(1).strip(), uploaded_paths
    # Strip trailing metadata blocks if no <USER_REQUEST> tag
    cleaned = _ADD_META_RE.sub("", raw_content).strip()
    return cleaned, uploaded_paths


class AntigravityAdapter(BaseAgentAdapter):
    vendor = Vendor.ANTIGRAVITY

    def __init__(self, gemini_home: Path | None = None, platform_adapter: Any | None = None) -> None:
        from app.platform.os_adapter import get_current_platform

        self.platform = platform_adapter or get_current_platform()
        self.gemini_home = (gemini_home or self.platform.gemini_home()).expanduser()
        desktop_dir = self.gemini_home / "antigravity"
        cli_dir = self.gemini_home / "antigravity-cli"
        self.agy_home = desktop_dir if desktop_dir.exists() or not cli_dir.exists() else cli_dir
        self.config_home = self.gemini_home / "config"

    # =====================================================================
    # Pillar 1: Sessions (Read from transcript_full.jsonl + annotations/*.pbtxt)
    # =====================================================================

    def _read_annotation(self, conv_id: str) -> tuple[str | None, str | None]:
        pbtxt = self.agy_home / "annotations" / f"{conv_id}.pbtxt"
        if not pbtxt.is_file():
            return None, None
        raw = pbtxt.read_bytes()
        title: str | None = None
        tm = _PBTXT_TITLE_RE.search(raw)
        if tm:
            title = _decode_pbtxt_escaped_utf8(tm.group(1)).strip() or None
        view_ts: str | None = None
        sm = _PBTXT_SECONDS_RE.search(raw)
        if sm:
            view_ts = epoch_to_iso(int(sm.group(1)))
        return title, view_ts

    def _known_project_paths(self) -> list[str]:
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

    def _discover_conversation_ids(self) -> list[str]:
        ids: set[str] = set()
        brain_dir = self.agy_home / "brain"
        if brain_dir.is_dir():
            for d in brain_dir.iterdir():
                if d.is_dir() and (
                    (d / ".system_generated" / "logs" / "transcript.jsonl").is_file()
                    or (d / ".system_generated" / "logs" / "transcript_full.jsonl").is_file()
                ):
                    ids.add(d.name)
        conv_dir = self.agy_home / "conversations"
        if conv_dir.is_dir():
            for f in conv_dir.glob("*.db"):
                ids.add(f.stem)
        return sorted(ids)

    def load_all_sessions(self) -> list[IRSession]:
        known_projects = self._known_project_paths()
        sessions: list[IRSession] = []
        for cid in self._discover_conversation_ids():
            try:
                sess = self._parse_conversation(cid, known_projects=known_projects)
                if sess and sess.event_count > 0:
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
        return self._parse_conversation(session_id, known_projects=self._known_project_paths())

    def _parse_conversation(self, conv_id: str, *, known_projects: list[str]) -> IRSession | None:
        brain_conv = self.agy_home / "brain" / conv_id
        logs_dir = brain_conv / ".system_generated" / "logs"
        tf_full = logs_dir / "transcript_full.jsonl"
        tf_compact = logs_dir / "transcript.jsonl"
        tf_path = tf_full if tf_full.is_file() else (tf_compact if tf_compact.is_file() else None)

        if tf_path is None:
            return None

        ann_title, ann_view_ts = self._read_annotation(conv_id)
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

        for idx, step in iter_jsonl_safe(tf_path):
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
                cleaned, uploaded = _clean_antigravity_user_input(raw_c)
                if cleaned and not first_user_text:
                    first_user_text = cleaned
                media_list: list[MediaBlock] = []
                for up_str in uploaded:
                    up_p = Path(up_str)
                    if up_p.exists():
                        media_list.append(media_from_local_file(up_p))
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
                    events.append(
                        IREvent(
                            index=len(events),
                            kind=EventKind.MESSAGE,
                            role=Role.ASSISTANT,
                            timestamp=ts,
                            text=resp_txt,
                            provenance=prov,
                            extra_fields=extra_pr,
                        )
                    )

                tcalls = step.get("tool_calls")
                if isinstance(tcalls, list):
                    for tc_idx, tc in enumerate(tcalls):
                        if not isinstance(tc, dict):
                            continue
                        tname = str(tc.get("name") or "unknown_tool")
                        targs = tc.get("args") if isinstance(tc.get("args"), dict) else {}
                        cid = f"agy_{conv_id[:8]}_{step_idx}_{tc_idx}"
                        pending_tool_calls.append((cid, tname))

                        # Detect workspace paths & parent/subagent relationships
                        for v in targs.values():
                            if isinstance(v, str):
                                for pm in _WIN_PATH_IN_TEXT_RE.findall(v):
                                    norm_p = normalize_path_str(pm)
                                    if norm_p and ".gemini" not in norm_p.lower():
                                        candidate_paths.append(norm_p)
                        if tname == "send_message" and isinstance(targs.get("Recipient"), str):
                            parent_session_id = parent_session_id or targs["Recipient"].strip('" ')

                        events.append(
                            IREvent(
                                index=len(events),
                                kind=EventKind.TOOL_CALL,
                                role=Role.ASSISTANT,
                                timestamp=ts,
                                tool_name=tname,
                                canonical_tool=canonicalize_tool_name(tname),
                                tool_call_id=cid,
                                tool_input=targs,
                                provenance={**prov, "tool_index": tc_idx},
                            )
                        )

            elif stype == "GENERIC":
                raw_out = step.get("content")
                out_str = json.dumps(raw_out, ensure_ascii=False) if isinstance(raw_out, (dict, list)) else str(raw_out or "")
                cid, tname = pending_tool_calls.popleft() if pending_tool_calls else (f"agy_gen_{step_idx}", "generic_tool")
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

            elif stype == "ERROR_MESSAGE":
                err_txt = str(step.get("error") or step.get("content") or "")
                if err_txt:
                    events.append(
                        IREvent(
                            index=len(events),
                            kind=EventKind.SYSTEM,
                            role=Role.SYSTEM,
                            timestamp=ts,
                            text=f"[Error] {err_txt}",
                            is_error=True,
                            provenance=prov,
                        )
                    )
            elif stype not in ("SYSTEM_MESSAGE",):
                # Forward-compatible preservation of newly added Antigravity step types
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

        # Collect user-facing artifacts in brain/<conv_id>/
        artifacts: list[str] = []
        if brain_conv.is_dir():
            for f in sorted(brain_conv.iterdir()):
                if f.is_file() and not f.name.endswith(".metadata.json") and not f.name.startswith("."):
                    artifacts.append(str(f))

        # Infer workspace project path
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
        title = ann_title or (first_user_text.splitlines()[0][:80] if first_user_text else f"Antigravity {conv_id[:8]}")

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

    # =====================================================================
    # Pillar 2: Cross-Vendor Migration Writer (Target = Antigravity)
    # =====================================================================

    def write_migrated_session(
        self,
        source_session: IRSession,
        request: MigrationRequest,
        *,
        target_home_override: Path | None = None,
    ) -> MigrationResult:
        if source_session.vendor == Vendor.ANTIGRAVITY:
            raise ValueError("不支持同厂商迁移（Antigravity -> Antigravity），请直接使用原生平台能力。")

        target_agy_home = (target_home_override or self.agy_home).expanduser().resolve()
        target_id = str(uuid.uuid4())
        trajectory_id = str(uuid.uuid4())
        raw_cwd = (request.target_cwd or source_session.project_path or "").strip()
        has_explicit_cwd = bool(raw_cwd)
        if has_explicit_cwd:
            target_cwd = Path(raw_cwd.replace("/", "\\") if ":" in raw_cwd else raw_cwd)
        else:
            target_cwd = target_agy_home / "scratch"
            target_cwd.mkdir(parents=True, exist_ok=True)
        fallback_ts = valid_rfc3339(source_session.created_at) or utc_now_iso()
        title = request.custom_title or f"[{source_session.vendor.value}→antigravity] {source_session.title}"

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

        brain_dir = target_agy_home / "brain" / target_id
        uploads_dir = brain_dir / ".user_uploaded"
        logs_dir = brain_dir / ".system_generated" / "logs"

        db_rows: list[tuple[int, int, int, bytes, bytes]] = []
        transcript_lines: list[dict[str, Any]] = []
        pending_calls: list[tuple[str | None, str, str, dict[str, Any]]] = []
        pending_thinking: list[str] = []
        thinking_migrated = 0
        tools_translated = 0
        warnings: list[str] = []
        gen_call_seq = 0
        first_user_preview = ""
        last_user_step_idx = -1
        user_fts_parts: list[str] = []
        agent_fts_parts: list[str] = []

        def append_db_step(step_type: int, status: int, inner_payload: bytes, extra_meta: bytes = b"") -> int:
            idx = len(db_rows)
            ref = _pb_text(1, trajectory_id) + _pb_varint(2, idx) + _pb_text(4, target_id)
            meta = extra_meta + _pb_bytes(20, ref)
            outer = (
                _pb_varint(1, step_type)
                + _pb_varint(4, status)
                + _pb_bytes(5, meta)
                + _pb_bytes(_STEP_PAYLOAD_FIELDS[step_type], inner_payload)
            )
            db_rows.append((idx, step_type, status, meta, outer))
            return idx

        for ev in events:
            ev_ts = valid_rfc3339(ev.timestamp) or fallback_ts

            if ev.kind == EventKind.COMPACTION:
                summary_note = f"[Migrated Context Compaction Summary from {source_session.vendor.value}]\n{ev.text or ''}".strip()
                idx = append_db_step(STEP_TYPE_USER_INPUT, STEP_STATUS_DONE, _pb_text(2, summary_note))
                transcript_lines.append(
                    {
                        "step_index": idx,
                        "source": "SYSTEM",
                        "type": "CHECKPOINT",
                        "status": "DONE",
                        "created_at": ev_ts,
                        "content": summary_note,
                    }
                )
                compaction_applied = True
                continue

            if ev.kind == EventKind.THINKING:
                if request.preserve_thinking and ev.text:
                    pending_thinking.append(ev.text.strip())
                    thinking_migrated += 1
                continue

            if ev.kind == EventKind.MESSAGE and ev.role == Role.USER:
                saved_media_paths: list[str] = []
                for m_idx, mb in enumerate(ev.media):
                    saved = self._materialize_media_to_uploads(mb, uploads_dir, f"migrated_{len(db_rows)}_{m_idx}")
                    if saved:
                        saved_media_paths.append(str(saved))
                    else:
                        warnings.append(f"跳过无法落盘的图片附件: {mb.filename or 'image'}")

                user_body = ev.text or ""
                if user_body.strip():
                    if not first_user_preview:
                        first_user_preview = user_body.strip()
                    user_fts_parts.append(user_body.strip())
                full_user_step = f"<USER_REQUEST>\n{user_body}\n</USER_REQUEST>"
                if saved_media_paths:
                    bullets = "\n".join(f"- {p}" for p in saved_media_paths)
                    full_user_step += (
                        f"\n<ADDITIONAL_METADATA>\nThe user has uploaded {len(saved_media_paths)} image(s):\n"
                        f"{bullets}\n</ADDITIONAL_METADATA>"
                    )
                idx = append_db_step(STEP_TYPE_USER_INPUT, STEP_STATUS_DONE, _pb_text(2, user_body or "[Image]"))
                last_user_step_idx = idx
                transcript_lines.append(
                    {
                        "step_index": idx,
                        "source": "USER",
                        "type": "USER_INPUT",
                        "status": "DONE",
                        "created_at": ev_ts,
                        "content": full_user_step,
                    }
                )
                continue

            if ev.kind == EventKind.EXTENSION and ev.text:
                planner_pb = _pb_text(1, ev.text) + _pb_text(6, str(uuid.uuid4()))
                idx = append_db_step(STEP_TYPE_PLANNER_RESPONSE, STEP_STATUS_DONE, planner_pb)
                transcript_lines.append(
                    {
                        "step_index": idx,
                        "source": "MODEL",
                        "type": "PLANNER_RESPONSE",
                        "status": "DONE",
                        "created_at": ev_ts,
                        "content": ev.text,
                    }
                )
                continue

            if ev.kind == EventKind.MESSAGE and ev.role == Role.ASSISTANT:
                combined_thinking = "\n\n".join(pending_thinking) if pending_thinking else None
                pending_thinking.clear()
                visible_text = ev.text or ""
                if visible_text.strip():
                    agent_fts_parts.append(visible_text.strip())
                # Embed thinking header in DB text if present so model context retains reasoning on resume
                db_text = f"<thinking>\n{combined_thinking}\n</thinking>\n\n{visible_text}".strip() if combined_thinking else visible_text
                if db_text:
                    planner_pb = _pb_text(1, db_text) + _pb_text(6, str(uuid.uuid4()))
                    idx = append_db_step(STEP_TYPE_PLANNER_RESPONSE, STEP_STATUS_DONE, planner_pb)
                    t_rec: dict[str, Any] = {
                        "step_index": idx,
                        "source": "MODEL",
                        "type": "PLANNER_RESPONSE",
                        "status": "DONE",
                        "created_at": ev_ts,
                        "content": visible_text,
                    }
                    if combined_thinking:
                        t_rec["thinking"] = combined_thinking
                    transcript_lines.append(t_rec)
                continue

            if ev.kind == EventKind.TOOL_CALL:
                gen_call_seq += 1
                src_cid = ev.tool_call_id
                target_cid = src_cid or f"agenthub-{target_id[:8]}-{gen_call_seq}"
                if request.translate_tools:
                    tname, tinp = translate_tool_call(ev.tool_name, ev.tool_input, Vendor.ANTIGRAVITY)
                    if tname != ev.tool_name:
                        tools_translated += 1
                else:
                    tname = ev.tool_name or "unknown_tool"
                    tinp = ev.tool_input if isinstance(ev.tool_input, dict) else {"input": ev.tool_input}

                args_json = json.dumps(tinp, ensure_ascii=False, separators=(",", ":"))
                native_call = _pb_text(1, target_cid) + _pb_text(2, tname) + _pb_text(3, args_json)
                planner_pb = _pb_text(6, str(uuid.uuid4())) + _pb_bytes(7, native_call)
                combined_thinking = "\n\n".join(pending_thinking) if pending_thinking else None
                pending_thinking.clear()
                if combined_thinking:
                    planner_pb = _pb_text(1, f"<thinking>\n{combined_thinking}\n</thinking>") + planner_pb

                idx = append_db_step(STEP_TYPE_PLANNER_RESPONSE, STEP_STATUS_DONE, planner_pb)
                t_rec = {
                    "step_index": idx,
                    "source": "MODEL",
                    "type": "PLANNER_RESPONSE",
                    "status": "DONE",
                    "created_at": ev_ts,
                    "content": "",
                    "tool_calls": [{"name": tname, "args": tinp}],
                }
                if combined_thinking:
                    t_rec["thinking"] = combined_thinking
                transcript_lines.append(t_rec)
                pending_calls.append((src_cid, target_cid, tname, tinp))
                continue

            if ev.kind == EventKind.TOOL_RESULT:
                match_i = next(
                    (i for i, p in enumerate(pending_calls) if ev.tool_call_id and p[0] == ev.tool_call_id),
                    0 if pending_calls else None,
                )
                if match_i is not None:
                    _, cid, tname, tinp = pending_calls.pop(match_i)
                else:
                    gen_call_seq += 1
                    cid = ev.tool_call_id or f"agenthub-orphan-{gen_call_seq}"
                    tname = ev.tool_name or "unknown_tool"
                    tinp = {}

                res_txt = ev.text or ""
                link_entry = _pb_text(1, "session_migrate_call_id") + _pb_text(2, cid)
                gen_res = _pb_text(1, res_txt) + _pb_bytes(2, link_entry)
                gen_pb = _pb_bytes(2, gen_res)
                native_call = (
                    _pb_text(1, cid)
                    + _pb_text(2, tname)
                    + _pb_text(3, json.dumps(tinp, ensure_ascii=False, separators=(",", ":")))
                )
                st_code = STEP_STATUS_ERROR if ev.is_error else STEP_STATUS_DONE
                idx = append_db_step(STEP_TYPE_GENERIC, st_code, gen_pb, extra_meta=_pb_bytes(4, native_call))
                transcript_lines.append(
                    {
                        "step_index": idx,
                        "source": "TOOL",
                        "type": "GENERIC",
                        "status": "ERROR" if ev.is_error else "DONE",
                        "created_at": ev_ts,
                        "content": res_txt,
                    }
                )

        if not any(r[1] == STEP_TYPE_USER_INPUT for r in db_rows):
            idx = append_db_step(STEP_TYPE_USER_INPUT, STEP_STATUS_DONE, _pb_text(2, title))
            last_user_step_idx = idx
            transcript_lines.insert(
                0,
                {
                    "step_index": idx,
                    "source": "USER",
                    "type": "USER_INPUT",
                    "status": "DONE",
                    "created_at": fallback_ts,
                    "content": title,
                },
            )

        # 1. Write Windows-safe SQLite conversation DB
        db_bytes = self._build_antigravity_sqlite_bytes(
            db_rows,
            conversation_id=target_id,
            trajectory_id=trajectory_id,
            started_at=fallback_ts,
            cwd=target_cwd,
            has_workspace=has_explicit_cwd,
        )
        conv_db_path = target_agy_home / "conversations" / f"{target_id}.db"
        atomic_write_bytes(conv_db_path, db_bytes)

        # 2. Write annotations/<target_id>.pbtxt for sidebar title & timestamp
        now_sec = int(time.time())
        escaped_title = title.replace("\\", "\\\\").replace('"', '\\"')
        pbtxt_content = f'title:"{escaped_title}"  last_user_view_time:{{seconds:{now_sec}  nanos:0}}\n'
        ann_path = target_agy_home / "annotations" / f"{target_id}.pbtxt"
        atomic_write_bytes(ann_path, pbtxt_content.encode("utf-8"))

        # 3. Write transcript.jsonl & transcript_full.jsonl
        jsonl_bytes = encode_jsonl(transcript_lines)
        atomic_write_bytes(logs_dir / "transcript.jsonl", jsonl_bytes)
        atomic_write_bytes(logs_dir / "transcript_full.jsonl", jsonl_bytes)

        # 4. Register into Antigravity Desktop sidebar & FTS search index (conversation_summaries.db + agyhub_summaries_proto.pb)
        self._register_antigravity_desktop_summary(
            target_agy_home=target_agy_home,
            conversation_id=target_id,
            trajectory_id=trajectory_id,
            title=title,
            preview=(first_user_preview or title)[:400],
            step_count=len(db_rows),
            started_at=fallback_ts,
            cwd=target_cwd,
            has_workspace=has_explicit_cwd,
            last_user_step_idx=max(last_user_step_idx, 0),
            user_body="\n".join(user_fts_parts),
            agent_body="\n".join(agent_fts_parts),
            warnings=warnings,
        )

        return MigrationResult(
            source_vendor=source_session.vendor,
            source_session_id=source_session.id,
            target_vendor=Vendor.ANTIGRAVITY,
            target_session_id=target_id,
            target_path=str(conv_db_path),
            resume_command=self.platform.build_resume_command("antigravity", target_id, target_cwd, title),
            events_migrated=len(db_rows),
            thinking_blocks_migrated=thinking_migrated,
            tool_calls_translated=tools_translated,
            compaction_applied=compaction_applied,
            warnings=warnings,
        )

    def _materialize_media_to_uploads(self, media: MediaBlock, uploads_dir: Path, stem: str) -> Path | None:
        ext_map = {"image/png": ".png", "image/jpeg": ".jpg", "image/gif": ".gif", "image/webp": ".webp"}
        ext = ext_map.get(media.media_type, ".png")
        if media.local_path and Path(media.local_path).is_file():
            uploads_dir.mkdir(parents=True, exist_ok=True)
            dst = uploads_dir / (media.filename or f"{stem}{ext}")
            shutil.copy2(media.local_path, dst)
            return dst
        if media.data_url and media.data_url.startswith("data:") and ";base64," in media.data_url:
            _, _, b64 = media.data_url.partition(";base64,")
            try:
                raw = base64.b64decode(b64)
                uploads_dir.mkdir(parents=True, exist_ok=True)
                dst = uploads_dir / f"{stem}{ext}"
                atomic_write_bytes(dst, raw)
                return dst
            except Exception:
                return None
        return None

    @staticmethod
    def _format_antigravity_file_uri(cwd: Path) -> str:
        """Format Windows/POSIX workspace path into Antigravity Desktop's canonical file URI (e.g. file:///d%3A/Proj)."""
        norm = str(cwd.resolve()).replace("\\", "/")
        if len(norm) >= 2 and norm[1] == ":":
            norm = f"{norm[0].lower()}:{norm[2:]}"
        return "file:///" + quote(norm.lstrip("/"), safe="/")

    def _build_traj_meta_pb(
        self,
        *,
        conversation_id: str,
        started_at: str,
        cwd: Path,
        has_workspace: bool,
        project_id: str = "outside-of-project",
    ) -> bytes:
        dt = datetime.fromisoformat(started_at.replace("Z", "+00:00")).astimezone(UTC)
        secs = int(dt.timestamp())
        nanos = dt.microsecond * 1000
        ts_pb = _pb_varint(1, secs) + (_pb_varint(2, nanos) if nanos else b"")
        pb = _pb_bytes(2, ts_pb) + _pb_text(6, conversation_id)
        if has_workspace:
            ws_uri = self._format_antigravity_file_uri(cwd)
            ws_pb = _pb_text(1, ws_uri) + _pb_text(2, ws_uri)
            pb += _pb_bytes(7, ws_pb)
        pb += _pb_bytes(9, ts_pb) + _pb_bytes(10, ts_pb) + _pb_text(18, project_id)
        return pb

    def _build_antigravity_sqlite_bytes(
        self,
        rows: list[tuple[int, int, int, bytes, bytes]],
        *,
        conversation_id: str,
        trajectory_id: str,
        started_at: str,
        cwd: Path,
        has_workspace: bool = True,
    ) -> bytes:
        proj_id = str(uuid.uuid5(uuid.NAMESPACE_URL, self._format_antigravity_file_uri(cwd))) if has_workspace else "outside-of-project"
        traj_meta_pb = self._build_traj_meta_pb(
            conversation_id=conversation_id,
            started_at=started_at,
            cwd=cwd,
            has_workspace=has_workspace,
            project_id=proj_id,
        )

        tmp_dir = tempfile.mkdtemp(prefix="agenthub-agy-build-")
        tmp_db = Path(tmp_dir) / "conversation.db"
        conn: sqlite3.Connection | None = None
        try:
            conn = sqlite3.connect(str(tmp_db))
            conn.execute("PRAGMA journal_mode=DELETE")
            conn.executescript(
                """
                CREATE TABLE trajectory_meta (
                  trajectory_id text, cascade_id text, trajectory_type integer, source integer,
                  PRIMARY KEY (trajectory_id)
                );
                CREATE TABLE steps (
                  idx integer, step_type integer NOT NULL DEFAULT 0,
                  status integer NOT NULL DEFAULT 0,
                  has_subtrajectory numeric NOT NULL DEFAULT false,
                  metadata blob, error_details blob, permissions blob, task_details blob,
                  render_info blob, step_payload blob,
                  step_format integer NOT NULL DEFAULT 0,
                  PRIMARY KEY (idx)
                );
                CREATE INDEX idx_steps_status ON steps(status);
                CREATE INDEX idx_steps_step_type ON steps(step_type);
                CREATE TABLE gen_metadata (
                  idx integer, data blob, size integer NOT NULL DEFAULT 0, PRIMARY KEY (idx)
                );
                CREATE TABLE executor_metadata (idx integer, data blob, PRIMARY KEY (idx));
                CREATE TABLE parent_references (idx integer, data blob, PRIMARY KEY (idx));
                CREATE TABLE trajectory_metadata_blob (
                  id text DEFAULT "main", data blob, PRIMARY KEY (id)
                );
                CREATE TABLE battle_mode_infos (idx integer, data blob, PRIMARY KEY (idx));
                """
            )
            # source=1 matches Antigravity Desktop trajectories
            conn.execute("INSERT INTO trajectory_meta VALUES(?,?,4,1)", (trajectory_id, conversation_id))
            conn.executemany(
                "INSERT INTO steps(idx,step_type,status,has_subtrajectory,metadata,step_payload,step_format) "
                "VALUES(?,?,?,0,?,?,0)",
                rows,
            )
            conn.execute("INSERT INTO trajectory_metadata_blob(id,data) VALUES('main',?)", (traj_meta_pb,))
            conn.commit()
            conn.close()
            conn = None
            return tmp_db.read_bytes()
        finally:
            if conn is not None:
                try:
                    conn.close()
                except Exception:
                    pass
            try:
                if tmp_db.exists():
                    tmp_db.unlink()
                os.rmdir(tmp_dir)
            except OSError:
                pass

    def _register_antigravity_desktop_summary(
        self,
        *,
        target_agy_home: Path,
        conversation_id: str,
        trajectory_id: str,
        title: str,
        preview: str,
        step_count: int,
        started_at: str,
        cwd: Path,
        has_workspace: bool,
        last_user_step_idx: int,
        user_body: str,
        agent_body: str,
        warnings: list[str],
    ) -> None:
        """Register migrated conversation into Antigravity Desktop's conversation_summaries.db + FTS5 + proto cache."""
        now_dt = datetime.now(UTC)
        now_sec = int(now_dt.timestamp())
        now_nanos = now_dt.microsecond * 1000
        now_ns_total = now_sec * 1_000_000_000 + now_nanos
        now_sql_dt = now_dt.strftime("%Y-%m-%d %H:%M:%S.%f+00:00")

        ws_uri = self._format_antigravity_file_uri(cwd) if has_workspace else ""
        ws_uris_json = json.dumps([ws_uri]) if has_workspace else ""
        project_id = (
            str(uuid.uuid5(uuid.NAMESPACE_URL, ws_uri)) if has_workspace else "outside-of-project"
        )

        summaries_db = target_agy_home / "conversation_summaries.db"
        if summaries_db.is_file():
            try:
                conn = sqlite3.connect(str(summaries_db), timeout=10.0)
                try:
                    actual_cols = {
                        r[1] for r in conn.execute("PRAGMA table_info('conversation_summaries')").fetchall()
                    }
                    if has_workspace and "workspace_uris" in actual_cols and "project_id" in actual_cols:
                        existing_proj = conn.execute(
                            "SELECT project_id FROM conversation_summaries WHERE workspace_uris = ? AND project_id != '' LIMIT 1",
                            (ws_uris_json,),
                        ).fetchone()
                        if existing_proj and existing_proj[0]:
                            project_id = str(existing_proj[0])

                    mod_pb = _pb_varint(1, now_sec) + (_pb_varint(2, now_nanos) if now_nanos else b"")
                    start_dt = datetime.fromisoformat(started_at.replace("Z", "+00:00")).astimezone(UTC)
                    create_pb = _pb_varint(1, int(start_dt.timestamp()))
                    traj_meta_pb = self._build_traj_meta_pb(
                        conversation_id=conversation_id,
                        started_at=started_at,
                        cwd=cwd,
                        has_workspace=has_workspace,
                        project_id=project_id,
                    )
                    raw_summary_pb = (
                        _pb_text(1, title)
                        + _pb_varint(2, step_count)
                        + _pb_bytes(3, mod_pb)
                        + _pb_text(4, trajectory_id)
                        + _pb_varint(5, 1)
                        + _pb_bytes(7, create_pb)
                    )
                    if has_workspace:
                        raw_summary_pb += _pb_bytes(9, _pb_text(1, ws_uri))
                    raw_summary_pb += (
                        _pb_bytes(10, mod_pb)
                        + _pb_bytes(15, _pb_text(1, preview))
                        + _pb_varint(16, last_user_step_idx)
                        + _pb_bytes(17, traj_meta_pb)
                    )

                    candidate: dict[str, Any] = {
                        "conversation_id": conversation_id,
                        "title": title,
                        "preview": preview,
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
                        "last_user_input_step_index": last_user_step_idx,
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

                    # Populate FTS5 search table if present
                    tbls = {
                        r[0]
                        for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()
                    }
                    if "conversations_fts" in tbls:
                        fts_cols = {
                            r[1] for r in conn.execute("PRAGMA table_info('conversations_fts')").fetchall()
                        }
                        ws_label = str(cwd.resolve()) if has_workspace else ""
                        proj_label = cwd.resolve().name if has_workspace else ""
                        meta_fts = {
                            "conversation_id": conversation_id,
                            "chunk_index": -1,
                            "chunk_first_step": 0,
                            "chunk_last_step": 0,
                            "last_modified_time": now_ns_total,
                            "step_count": step_count,
                            "last_step_created_at": now_ns_total,
                            "archived": 0,
                            "user_step_byte_offsets": b"",
                            "agent_step_byte_offsets": b"",
                            "title": title,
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
                            "conversation_id": conversation_id,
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
                            "user_body": user_body,
                            "agent_body": agent_body,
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

                # Append to agyhub_summaries_proto.pb cache if present
                pb_cache = target_agy_home / "agyhub_summaries_proto.pb"
                if pb_cache.is_file():
                    prev_bytes = pb_cache.read_bytes()
                    cache_entry = _pb_bytes(1, _pb_text(1, conversation_id) + _pb_bytes(2, raw_summary_pb))
                    atomic_write_bytes(pb_cache, prev_bytes + cache_entry)
            except Exception as exc:
                warnings.append(f"Antigravity conversation_summaries.db 索引写入告警: {exc}")

    # =====================================================================
    # Pillar 3: Local Memories & Rules
    # =====================================================================

    def list_memories(self) -> list[IRMemoryItem]:
        items: list[IRMemoryItem] = []
        gem_md = self.gemini_home / "GEMINI.md"
        if gem_md.is_file():
            items.append(self._mem_from_file(gem_md, scope="global"))
        rules_dir = self.config_home / "rules"
        if rules_dir.is_dir():
            for md in sorted(rules_dir.glob("*.md")):
                items.append(self._mem_from_file(md, scope="global"))
        return items

    def _mem_from_file(self, path: Path, *, scope: str, project_path: str = "") -> IRMemoryItem:
        st = path.stat()
        digest = hashlib.sha1(str(path).encode("utf-8")).hexdigest()[:12]
        return IRMemoryItem(
            id=f"agy-mem-{digest}",
            vendor=Vendor.ANTIGRAVITY,
            scope=scope,
            project_path=project_path,
            title=path.name,
            file_path=str(path),
            content=path.read_text(encoding="utf-8", errors="replace"),
            updated_at=epoch_to_iso(st.st_mtime),
            size_bytes=st.st_size,
            writable=True,
        )

    def save_memory(self, file_path: str, content: str) -> IRMemoryItem:
        target = Path(file_path).expanduser().resolve()
        allowed_root = self.gemini_home.resolve()
        if not str(target).lower().startswith(str(allowed_root).lower()):
            raise ValueError(f"安全限制：只允许写入 Antigravity 目录 {allowed_root} 下的记忆/规则文件")
        atomic_write_bytes(target, content.encode("utf-8"))
        return self._mem_from_file(target, scope="global")

    def delete_memory(self, file_path: str) -> bool:
        target = Path(file_path).expanduser().resolve()
        allowed_root = self.gemini_home.resolve()
        if not str(target).lower().startswith(str(allowed_root).lower()) or not target.is_file():
            return False
        target.unlink()
        return True

    # =====================================================================
    # Pillar 4: Extensions (Skills, Plugins, MCP)
    # =====================================================================

    def list_skills(self) -> list[IRSkill]:
        skills: list[IRSkill] = []
        # 1. User global skills ~/.gemini/config/skills/*/SKILL.md
        skills_dir = self.config_home / "skills"
        if skills_dir.is_dir():
            for sdir in sorted(skills_dir.iterdir()):
                smd = sdir / "SKILL.md"
                if sdir.is_dir() and smd.is_file():
                    skills.append(self._parse_skill(sdir, smd, scope="global", writable=True))

        # 2. Plugin skills ~/.gemini/config/plugins/<plugin>/skills/*/SKILL.md
        plugins_dir = self.config_home / "plugins"
        if plugins_dir.is_dir():
            for pdir in sorted(plugins_dir.iterdir()):
                pskills = pdir / "skills"
                if pskills.is_dir():
                    for sdir in sorted(pskills.iterdir()):
                        smd = sdir / "SKILL.md"
                        if sdir.is_dir() and smd.is_file():
                            skills.append(self._parse_skill(sdir, smd, scope=f"plugin:{pdir.name}", writable=True))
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
            if p.is_file() and p.name != "SKILL.md" and ".git" not in p.parts
        ]
        digest = hashlib.sha1(str(smd).encode("utf-8")).hexdigest()[:12]
        return IRSkill(
            id=f"agy-skill-{digest}",
            name=sdir.name,
            vendor=Vendor.ANTIGRAVITY,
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
        # Antigravity requires YAML frontmatter with matching `name` and non-empty `description`!
        normalized = self._ensure_antigravity_skill_frontmatter(safe_name, content)
        base = (Path(project_path) / ".agents" / "skills") if (scope == "project" and project_path) else (self.config_home / "skills")
        sdir = base / safe_name
        smd = sdir / "SKILL.md"
        atomic_write_bytes(smd, normalized.encode("utf-8"))
        return self._parse_skill(sdir, smd, scope=scope, writable=True)

    def _ensure_antigravity_skill_frontmatter(self, skill_name: str, content: str) -> str:
        stripped = content.lstrip()
        if stripped.startswith("---"):
            return content
        first_line = next((ln.strip("# ").strip() for ln in stripped.splitlines() if ln.strip()), skill_name)
        return f"---\nname: {skill_name}\ndescription: {first_line[:120]}\n---\n\n{content}"

    def delete_skill(self, skill_md_path: str) -> bool:
        target = Path(skill_md_path).expanduser().resolve()
        allowed = (self.config_home / "skills").resolve()
        if target.is_file() and target.name == "SKILL.md" and str(target).lower().startswith(str(allowed).lower()):
            shutil.rmtree(target.parent)
            return True
        return False

    def _read_config_json(self) -> dict[str, Any]:
        cfg_p = self.config_home / "config.json"
        if not cfg_p.is_file():
            return {}
        try:
            return json.loads(cfg_p.read_text(encoding="utf-8", errors="replace"))
        except Exception:
            return {}

    def _write_config_json(self, doc: dict[str, Any]) -> None:
        cfg_p = self.config_home / "config.json"
        atomic_write_bytes(cfg_p, (json.dumps(doc, indent=2, ensure_ascii=False) + "\n").encode("utf-8"))

    def list_plugins(self) -> list[IRPlugin]:
        cfg_doc = self._read_config_json()
        plugins_state = cfg_doc.get("plugins") if isinstance(cfg_doc.get("plugins"), dict) else {}
        plugins: list[IRPlugin] = []
        plugins_dir = self.config_home / "plugins"
        seen: set[str] = set()
        if plugins_dir.is_dir():
            for pdir in sorted(plugins_dir.iterdir()):
                if not pdir.is_dir():
                    continue
                seen.add(pdir.name)
                pjson = pdir / "plugin.json"
                meta: dict[str, Any] = {}
                if pjson.is_file():
                    try:
                        meta = json.loads(pjson.read_text(encoding="utf-8", errors="replace"))
                    except Exception:
                        meta = {}
                st_entry = plugins_state.get(pdir.name)
                enabled = st_entry.get("enabled", True) if isinstance(st_entry, dict) else (st_entry is not False)
                caps = [sub for sub in ("skills", "rules", "sidecars", "agents") if (pdir / sub).exists()]
                if (pdir / "mcp_config.json").is_file():
                    caps.append("mcp")
                plugins.append(
                    IRPlugin(
                        id=f"agy-plugin-{pdir.name}",
                        name=pdir.name,
                        vendor=Vendor.ANTIGRAVITY,
                        display_name=str(meta.get("displayName") or pdir.name),
                        version=str(meta.get("version") or ""),
                        description=str(meta.get("description") or ""),
                        enabled=bool(enabled),
                        path=str(pdir),
                        capabilities=caps,
                    )
                )
        for pname, st_entry in sorted(plugins_state.items()):
            if pname in seen:
                continue
            enabled = st_entry.get("enabled", True) if isinstance(st_entry, dict) else (st_entry is not False)
            plugins.append(
                IRPlugin(
                    id=f"agy-plugin-{pname}",
                    name=pname,
                    vendor=Vendor.ANTIGRAVITY,
                    display_name=pname,
                    description="Built-in / Managed Antigravity Plugin",
                    enabled=bool(enabled),
                    path=str(self.config_home / "config.json"),
                )
            )
        return plugins

    def toggle_plugin(self, plugin_name: str, enabled: bool) -> bool:
        doc = self._read_config_json()
        p_map = doc.setdefault("plugins", {})
        if isinstance(p_map, dict):
            cur = p_map.get(plugin_name)
            if isinstance(cur, dict):
                cur["enabled"] = bool(enabled)
            else:
                p_map[plugin_name] = {"enabled": bool(enabled)}
            self._write_config_json(doc)
            return True
        return False

    def list_mcp_servers(self) -> list[IRMcpServer]:
        servers: list[IRMcpServer] = []
        candidates: list[tuple[Path, str]] = [(self.config_home / "mcp_config.json", "global")]
        plugins_dir = self.config_home / "plugins"
        if plugins_dir.is_dir():
            for pdir in sorted(plugins_dir.iterdir()):
                pmcp = pdir / "mcp_config.json"
                if pmcp.is_file():
                    candidates.append((pmcp, f"plugin:{pdir.name}"))

        for mcp_path, scope in candidates:
            if not mcp_path.is_file() or mcp_path.stat().st_size == 0:
                continue
            try:
                doc = json.loads(mcp_path.read_text(encoding="utf-8", errors="replace"))
            except Exception:
                continue
            mcp_map = doc.get("mcpServers") if isinstance(doc.get("mcpServers"), dict) else {}
            for name, cfg in sorted(mcp_map.items()):
                if not isinstance(cfg, dict):
                    continue
                url = cfg.get("url")
                env_dict = cfg.get("env") if isinstance(cfg.get("env"), dict) else {}
                hdr_dict = cfg.get("headers") if isinstance(cfg.get("headers"), dict) else {}
                servers.append(
                    IRMcpServer(
                        id=f"agy-mcp-{scope}-{name}",
                        name=name,
                        vendor=Vendor.ANTIGRAVITY,
                        scope=scope,
                        transport="http" if url else "stdio",
                        command=cfg.get("command"),
                        args=[str(a) for a in (cfg.get("args") or [])] if isinstance(cfg.get("args"), list) else [],
                        url=url,
                        cwd=cfg.get("cwd"),
                        env_keys=sorted(env_dict.keys()),
                        header_keys=sorted(hdr_dict.keys()),
                        enabled=cfg.get("disabled") is not True,
                        source_path=str(mcp_path),
                        raw_config={k: v for k, v in cfg.items() if k not in ("env", "headers")},
                    )
                )
        return servers

    def upsert_mcp_server(self, name: str, config: dict[str, Any]) -> IRMcpServer:
        mcp_path = self.config_home / "mcp_config.json"
        doc: dict[str, Any] = {}
        if mcp_path.is_file() and mcp_path.stat().st_size > 0:
            try:
                doc = json.loads(mcp_path.read_text(encoding="utf-8", errors="replace"))
            except Exception:
                doc = {}
        mcp_map = doc.setdefault("mcpServers", {})
        entry: dict[str, Any] = {}
        # Antigravity schema allows only: command, args, env, cwd, url, headers, disabled, variables
        if config.get("url"):
            entry["url"] = config["url"]
            if isinstance(config.get("headers"), dict) and config["headers"]:
                entry["headers"] = config["headers"]
        else:
            entry["command"] = config.get("command", "")
            if isinstance(config.get("args"), list):
                entry["args"] = config["args"]
            if config.get("cwd"):
                entry["cwd"] = str(Path(config["cwd"]).expanduser().resolve())
            if isinstance(config.get("env"), dict) and config["env"]:
                entry["env"] = config["env"]
        if config.get("disabled") is True:
            entry["disabled"] = True
        mcp_map[name] = entry
        atomic_write_bytes(mcp_path, (json.dumps(doc, indent=2, ensure_ascii=False) + "\n").encode("utf-8"))
        return next(s for s in self.list_mcp_servers() if s.name == name and s.scope == "global")

    def delete_mcp_server(self, name: str) -> bool:
        mcp_path = self.config_home / "mcp_config.json"
        if not mcp_path.is_file() or mcp_path.stat().st_size == 0:
            return False
        doc = json.loads(mcp_path.read_text(encoding="utf-8", errors="replace"))
        mcp_map = doc.get("mcpServers")
        if isinstance(mcp_map, dict) and name in mcp_map:
            del mcp_map[name]
            atomic_write_bytes(mcp_path, (json.dumps(doc, indent=2, ensure_ascii=False) + "\n").encode("utf-8"))
            return True
        return False

    # =====================================================================
    # Pillar 5: Personal Preferences
    # =====================================================================

    def get_preferences(self) -> IRVendorPreferences:
        doc = self._read_config_json()
        uset = doc.get("userSettings") if isinstance(doc.get("userSettings"), dict) else {}
        instr_p = self.gemini_home / "GEMINI.md"
        instr_txt = instr_p.read_text(encoding="utf-8", errors="replace") if instr_p.is_file() else ""
        sandbox_bool = uset.get("enableTerminalSandbox")
        return IRVendorPreferences(
            vendor=Vendor.ANTIGRAVITY,
            config_path=str(self.config_home / "config.json"),
            instructions_path=str(instr_p),
            instructions_content=instr_txt,
            sandbox_mode="enabled" if sandbox_bool is True else ("disabled" if sandbox_bool is False else ""),
            approval_policy=str(uset.get("autoExecutionPolicy") or uset.get("permissionPreset") or ""),
            raw_settings=uset,
        )

    def update_preferences(self, updates: dict[str, Any]) -> IRVendorPreferences:
        doc = self._read_config_json()
        uset = doc.setdefault("userSettings", {})
        if "sandbox_mode" in updates and updates["sandbox_mode"] in ("enabled", "disabled", True, False):
            uset["enableTerminalSandbox"] = updates["sandbox_mode"] in ("enabled", True)
        if "approval_policy" in updates and updates["approval_policy"]:
            uset["autoExecutionPolicy"] = updates["approval_policy"]
        if "font_size" in updates and isinstance(updates["font_size"], (int, float)):
            uset["fontSize"] = updates["font_size"]
        self._write_config_json(doc)

        if "instructions_content" in updates and isinstance(updates["instructions_content"], str):
            raw_bytes = updates["instructions_content"].encode("utf-8")
            instr_p = self.gemini_home / "GEMINI.md"
            if len(raw_bytes) <= ANTIGRAVITY_RULE_MAX_BYTES:
                atomic_write_bytes(instr_p, raw_bytes)
            else:
                # Split safely under Antigravity's 24KB cap
                text = updates["instructions_content"]
                atomic_write_bytes(instr_p, text[:10000].encode("utf-8"))
                part2 = self.config_home / "rules" / "agenthub-global-overflow.md"
                overflow = "---\ntrigger: always_on\n---\n\n" + text[10000:]
                atomic_write_bytes(part2, overflow.encode("utf-8"))

        return self.get_preferences()
