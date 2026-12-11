"""Antigravity shared protocol core (Protobuf wire primitives, step codecs, and migration preparation).

Validated against Windows Antigravity Desktop 2.39.0 (`PRAGMA user_version = 1`, `page_size = 32768`,
native `TrajectoryMetadata` field 1/2/3/6/7/18/25 layout, and native collapsible thinking field 3).
"""

from __future__ import annotations

import base64
import json
import os
import re
import shutil
import sqlite3
import tempfile
import uuid
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from urllib.parse import quote, unquote

from app.adapters.common import (
    atomic_write_bytes,
    relocate_external_tool_output,
    slice_active_compaction_window,
    utc_now_iso,
    valid_rfc3339,
)
from app.models.ir import EventKind, IRSession, MediaBlock, MigrationRequest, Role, TargetSurface, Vendor
from app.services.media_store import export_media_to_file
from app.services.tool_translator import emit_target_tool_call

STEP_STATUS_DONE = 3
STEP_STATUS_ERROR = 7
STEP_TYPE_USER_INPUT = 14
STEP_TYPE_PLANNER_RESPONSE = 15
STEP_TYPE_GENERIC = 132
STEP_PAYLOAD_FIELDS = {
    STEP_TYPE_USER_INPUT: 19,
    STEP_TYPE_PLANNER_RESPONSE: 20,
    STEP_TYPE_GENERIC: 140,
}

TRAJECTORY_SOURCE_DESKTOP = 1
TRAJECTORY_SOURCE_CLI = 17
ANTIGRAVITY_DB_USER_VERSION = 1
ANTIGRAVITY_DB_PAGE_SIZE = 32768

ANTIGRAVITY_RULE_MAX_BYTES = 22000

PBTXT_TITLE_RE = re.compile(rb'title:\s*"((?:[^"\\]|\\.)*)"')
PBTXT_SECONDS_RE = re.compile(rb"seconds:\s*(\d+)")
USER_REQ_RE = re.compile(r"<USER_REQUEST>(.*?)</USER_REQUEST>", re.DOTALL)
ADD_META_RE = re.compile(r"<ADDITIONAL_METADATA>(.*?)</ADDITIONAL_METADATA>", re.DOTALL)
WIN_PATH_IN_TEXT_RE = re.compile(r"(?<![A-Za-z0-9])([A-Za-z]:(?:\\|/)[A-Za-z0-9_.\-][^\"'<>|*?\r\n\t ]*)")


def decode_pbtxt_escaped_utf8(raw_escaped: bytes) -> str:
    """Decode protobuf text-format escaped bytes (octal \\347\\233... or raw UTF-8) into str."""
    out = bytearray()
    i = 0
    n = len(raw_escaped)
    while i < n:
        b = raw_escaped[i]
        if b == 0x5C and i + 1 < n:
            nxt = raw_escaped[i + 1]
            if 0x30 <= nxt <= 0x37:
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


def encode_varint(value: int) -> bytes:
    if value < 0:
        raise ValueError("negative varint unsupported")
    parts = bytearray()
    while value >= 0x80:
        parts.append((value & 0x7F) | 0x80)
        value >>= 7
    parts.append(value)
    return bytes(parts)


def pb_varint(field_num: int, value: int) -> bytes:
    return encode_varint((field_num << 3) | 0) + encode_varint(value)


def pb_bytes(field_num: int, data: bytes) -> bytes:
    return encode_varint((field_num << 3) | 2) + encode_varint(len(data)) + data


def pb_text(field_num: int, text: str) -> bytes:
    return pb_bytes(field_num, text.encode("utf-8"))


def pb_timestamp_from_iso(iso_ts: str) -> bytes:
    dt = datetime.fromisoformat(iso_ts.replace("Z", "+00:00")).astimezone(UTC)
    secs = int(dt.timestamp())
    nanos = dt.microsecond * 1000
    return pb_varint(1, secs) + (pb_varint(2, nanos) if nanos else b"")


def clean_antigravity_user_input(raw_content: str) -> tuple[str, list[str]]:
    """Strip <USER_REQUEST> wrapper and extract uploaded image paths from <ADDITIONAL_METADATA>."""
    uploaded_paths: list[str] = []
    meta_m = ADD_META_RE.search(raw_content)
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

    req_m = USER_REQ_RE.search(raw_content)
    if req_m:
        return req_m.group(1).strip(), uploaded_paths
    cleaned = ADD_META_RE.sub("", raw_content).strip()
    return cleaned, uploaded_paths


def format_antigravity_file_uri(cwd: Path) -> str:
    """Format workspace path into Antigravity's URL-encoded file URI (e.g. file:///d%3A/AgentHub)."""
    norm = str(cwd.resolve()).replace("\\", "/")
    if len(norm) >= 2 and norm[1] == ":":
        norm = f"{norm[0].lower()}:{norm[2:]}"
    return "file:///" + quote(norm.lstrip("/"), safe="/")


def format_antigravity_unencoded_file_uri(cwd: Path) -> str:
    """Format workspace path into Antigravity WorkspaceInfo's unencoded colon URI (e.g. file:///d:/AgentHub)."""
    norm = str(cwd.resolve()).replace("\\", "/")
    if len(norm) >= 2 and norm[1] == ":":
        norm = f"{norm[0].lower()}:{norm[2:]}"
    return "file:///" + quote(norm.lstrip("/"), safe="/:")


def resolve_antigravity_project_id(
    cwd: Path,
    *,
    has_workspace: bool,
    config_home: Path | None = None,
    summaries_db: Path | None = None,
) -> str:
    """Resolve registered Antigravity project_id from ~/.gemini/config/projects/*.json or conversation_summaries.db.

    Never invent an unregistered UUID: Antigravity's sidebar and sandbox_gates.go require either a
    registered project UUID (matching `<config_home>/projects/<id>.json`) or `'outside-of-project'`.
    """
    if not has_workspace:
        return "outside-of-project"

    ws_uri_encoded = format_antigravity_file_uri(cwd)
    target_norm = unquote(ws_uri_encoded).lower().rstrip("/")

    if config_home is not None:
        proj_dir = config_home / "projects"
        if proj_dir.is_dir():
            for jf in sorted(proj_dir.glob("*.json")):
                try:
                    doc = json.loads(jf.read_text(encoding="utf-8", errors="replace"))
                    pid = str(doc.get("id") or jf.stem).strip()
                    pres = doc.get("projectResources")
                    resources = pres.get("resources") if isinstance(pres, dict) else pres
                    if isinstance(resources, list):
                        for item in resources:
                            if not isinstance(item, dict):
                                continue
                            f_uri = item.get("folderUri")
                            if not f_uri and isinstance(item.get("gitFolder"), dict):
                                f_uri = item["gitFolder"].get("folderUri")
                            if isinstance(f_uri, str) and unquote(f_uri).lower().rstrip("/") == target_norm:
                                return pid
                except Exception:
                    continue

    if summaries_db is not None and summaries_db.is_file():
        ws_uris_json = json.dumps([ws_uri_encoded])
        try:
            conn = sqlite3.connect(f"file:{summaries_db}?mode=ro", uri=True, timeout=5.0)
            try:
                row = conn.execute(
                    "SELECT project_id FROM conversation_summaries WHERE workspace_uris = ? AND project_id != '' LIMIT 1",
                    (ws_uris_json,),
                ).fetchone()
                if row and row[0]:
                    return str(row[0])
            finally:
                conn.close()
        except Exception:
            pass

    return "outside-of-project"


def build_traj_meta_pb(
    *,
    conversation_id: str,
    started_at: str,
    cwd: Path,
    has_workspace: bool,
    project_id: str = "outside-of-project",
    session_token_id: str | None = None,
) -> bytes:
    """Encode Antigravity 2.39.0 TrajectoryMetadata protobuf wire message."""
    ts_pb = pb_timestamp_from_iso(started_at)
    pb = b""
    if has_workspace:
        unencoded_uri = format_antigravity_unencoded_file_uri(cwd)
        ws_info_pb = pb_text(1, unencoded_uri) + pb_text(2, unencoded_uri)
        pb += pb_bytes(1, ws_info_pb)
    pb += (
        pb_bytes(2, ts_pb)
        + pb_text(3, session_token_id or str(uuid.uuid4()))
        + pb_text(6, conversation_id)
    )
    if has_workspace:
        # Field 7 in TrajectoryMetadata is `repeated string workspace_uris` (MUST be UTF-8 string!)
        pb += pb_text(7, format_antigravity_file_uri(cwd))
    pb += pb_text(18, project_id) + pb_varint(25, 1)
    return pb


def build_antigravity_sqlite_bytes(
    rows: list[tuple[int, int, int, bytes, bytes]],
    *,
    conversation_id: str,
    trajectory_id: str,
    started_at: str,
    cwd: Path,
    has_workspace: bool = True,
    project_id: str = "outside-of-project",
    traj_meta_pb: bytes | None = None,
    trajectory_source: int = TRAJECTORY_SOURCE_DESKTOP,
) -> bytes:
    """Construct Windows-safe SQLite conversation DB bytes with `PRAGMA user_version = 1`."""
    resolved_meta_pb = traj_meta_pb or build_traj_meta_pb(
        conversation_id=conversation_id,
        started_at=started_at,
        cwd=cwd,
        has_workspace=has_workspace,
        project_id=project_id,
    )

    tmp_dir = tempfile.mkdtemp(prefix="agenthub-agy-build-")
    tmp_db = Path(tmp_dir) / "conversation.db"
    conn: sqlite3.Connection | None = None
    try:
        conn = sqlite3.connect(str(tmp_db))
        # Must set page_size and user_version=1 so Antigravity 2.39.0 recognizes the DB as initialized!
        conn.execute(f"PRAGMA page_size={ANTIGRAVITY_DB_PAGE_SIZE}")
        conn.execute("PRAGMA journal_mode=DELETE")
        conn.execute(f"PRAGMA user_version={ANTIGRAVITY_DB_USER_VERSION}")
        conn.executescript(
            """
            CREATE TABLE `trajectory_meta` (
              `trajectory_id` text, `cascade_id` text, `trajectory_type` integer, `source` integer,
              PRIMARY KEY (`trajectory_id`)
            );
            CREATE TABLE `steps` (
              `idx` integer, `step_type` integer NOT NULL DEFAULT 0,
              `status` integer NOT NULL DEFAULT 0,
              `has_subtrajectory` numeric NOT NULL DEFAULT false,
              `metadata` blob, `error_details` blob, `permissions` blob, `task_details` blob,
              `render_info` blob, `step_payload` blob,
              `step_format` integer NOT NULL DEFAULT 0,
              PRIMARY KEY (`idx`)
            );
            CREATE INDEX `idx_steps_status` ON `steps`(`status`);
            CREATE INDEX `idx_steps_step_type` ON `steps`(`step_type`);
            CREATE TABLE `gen_metadata` (
              `idx` integer, `data` blob, `size` integer NOT NULL DEFAULT 0, PRIMARY KEY (`idx`)
            );
            CREATE TABLE `executor_metadata` (`idx` integer, `data` blob, PRIMARY KEY (`idx`));
            CREATE TABLE `parent_references` (`idx` integer, `data` blob, PRIMARY KEY (`idx`));
            CREATE TABLE `trajectory_metadata_blob` (
              `id` text DEFAULT "main", `data` blob, PRIMARY KEY (`id`)
            );
            CREATE TABLE `battle_mode_infos` (`idx` integer, `data` blob, PRIMARY KEY (`idx`));
            """
        )
        conn.execute(
            "INSERT INTO trajectory_meta VALUES(?,?,4,?)",
            (trajectory_id, conversation_id, trajectory_source),
        )
        conn.executemany(
            "INSERT INTO steps(idx,step_type,status,has_subtrajectory,metadata,step_payload,step_format) "
            "VALUES(?,?,?,0,?,?,0)",
            rows,
        )
        conn.execute("INSERT INTO trajectory_metadata_blob(id,data) VALUES('main',?)", (resolved_meta_pb,))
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


def materialize_media_to_uploads(media: MediaBlock, uploads_dir: Path, stem: str) -> Path | None:
    return export_media_to_file(media, uploads_dir, stem)


@dataclass(slots=True)
class PreparedAntigravityMigration:
    """Canonical prepared Antigravity migration bundle consumed by CLI and Desktop surfaces."""

    target_id: str
    trajectory_id: str
    target_cwd: Path
    has_explicit_cwd: bool
    project_id: str
    traj_meta_pb: bytes
    started_at: str
    title: str
    first_user_preview: str
    last_user_step_idx: int
    user_body: str
    agent_body: str
    db_rows: list[tuple[int, int, int, bytes, bytes]]
    transcript_lines: list[dict[str, Any]]
    thinking_migrated: int
    tools_translated: int
    media_migrated: int
    external_outputs_relocated: int
    compaction_applied: bool
    warnings: list[str] = field(default_factory=list)


def prepare_antigravity_migration_payload(
    source_session: IRSession,
    request: MigrationRequest,
    *,
    target_agy_home: Path,
    config_home: Path | None = None,
) -> PreparedAntigravityMigration:
    """Project unified IRSession into Antigravity 2.39.0 Protobuf step rows and transcript JSONL lines."""
    target_id = str(uuid.uuid4())
    trajectory_id = str(uuid.uuid4())
    turn_group_uuid = str(uuid.uuid4())
    raw_cwd = (request.target_cwd or source_session.project_path or "").strip()
    has_explicit_cwd = bool(raw_cwd)
    if has_explicit_cwd:
        target_cwd = Path(raw_cwd.replace("/", "\\") if ":" in raw_cwd else raw_cwd)
    else:
        target_cwd = target_agy_home / "scratch"
        target_cwd.mkdir(parents=True, exist_ok=True)

    fallback_ts = valid_rfc3339(source_session.created_at) or utc_now_iso()
    title = request.custom_title or f"[{source_session.vendor.value}→antigravity] {source_session.title}"

    project_id = resolve_antigravity_project_id(
        target_cwd,
        has_workspace=has_explicit_cwd,
        config_home=config_home,
        summaries_db=target_agy_home / "conversation_summaries.db",
    )
    traj_meta_pb = build_traj_meta_pb(
        conversation_id=target_id,
        started_at=fallback_ts,
        cwd=target_cwd,
        has_workspace=has_explicit_cwd,
        project_id=project_id,
    )

    events, compaction_applied = slice_active_compaction_window(list(source_session.events))

    uploads_dir = (
        target_agy_home / "conversations" / f"{target_id}.media"
        if request.target_surface == TargetSurface.CLI
        else target_agy_home / "brain" / target_id / ".user_uploaded"
    )
    sidecar_tool_results_dir = (
        target_agy_home / "conversations" / f"{target_id}.tool-results"
        if request.target_surface == TargetSurface.CLI
        else target_agy_home / "brain" / target_id / "tool-results"
    )

    db_rows: list[tuple[int, int, int, bytes, bytes]] = []
    transcript_lines: list[dict[str, Any]] = []
    pending_calls: list[tuple[str | None, str, str, dict[str, Any]]] = []
    pending_thinking: list[str] = []
    thinking_migrated = 0
    tools_translated = 0
    media_migrated = 0
    external_outputs_relocated = 0
    warnings: list[str] = []
    gen_call_seq = 0
    first_user_preview = ""
    last_user_step_idx = -1
    user_fts_parts: list[str] = []
    agent_fts_parts: list[str] = []

    def append_db_step(
        step_type: int,
        status: int,
        inner_payload: bytes,
        *,
        step_ts: str,
        extra_meta: bytes = b"",
    ) -> int:
        idx = len(db_rows)
        step_ts_pb = pb_timestamp_from_iso(step_ts)
        source_enum = 4 if step_type == STEP_TYPE_USER_INPUT else 2
        ref = pb_text(1, trajectory_id) + (pb_varint(2, idx) if idx > 0 else b"") + pb_text(4, target_id)
        meta = (
            pb_bytes(1, step_ts_pb)
            + pb_varint(3, source_enum)
            + extra_meta
            + pb_text(12, turn_group_uuid)
            + pb_bytes(20, ref)
            + pb_text(35, uuid.uuid4().hex)
        )
        outer = (
            pb_varint(1, step_type)
            + pb_varint(4, status)
            + pb_bytes(5, meta)
            + pb_bytes(STEP_PAYLOAD_FIELDS[step_type], inner_payload)
        )
        db_rows.append((idx, step_type, status, meta, outer))
        return idx

    def make_user_payload(body: str) -> bytes:
        text_val = body or "[Image]"
        return (
            pb_text(2, text_val)
            + pb_bytes(3, pb_text(1, text_val))
            + pb_text(19, str(uuid.uuid4()))
        )

    for ev in events:
        ev_ts = valid_rfc3339(ev.timestamp) or fallback_ts

        if ev.kind == EventKind.COMPACTION:
            summary_note = f"[Migrated Context Compaction Summary from {source_session.vendor.value}]\n{ev.text or ''}".strip()
            idx = append_db_step(
                STEP_TYPE_USER_INPUT,
                STEP_STATUS_DONE,
                make_user_payload(summary_note),
                step_ts=ev_ts,
            )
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
                saved = materialize_media_to_uploads(mb, uploads_dir, f"migrated_{len(db_rows)}_{m_idx}")
                if saved:
                    saved_media_paths.append(str(saved.resolve()))
                    media_migrated += 1
                else:
                    fname = mb.filename or "image"
                    w_msg = (
                        f"源会话临时图片早已被系统清理，已跳过原图搬运: {fname}"
                        if mb.extra_fields.get("missing_on_disk")
                        else f"跳过无法落盘的图片附件: {fname}"
                    )
                    if w_msg not in warnings:
                        warnings.append(w_msg)

            user_body = "" if (ev.text == "[Image]" and saved_media_paths) else (ev.text or "")
            if user_body.strip():
                if not first_user_preview:
                    first_user_preview = user_body.strip()
                user_fts_parts.append(user_body.strip())
            db_user_body = user_body
            if saved_media_paths:
                img_tags = "\n".join(f"[Uploaded Image: {p}]" for p in saved_media_paths)
                db_user_body = f"{db_user_body}\n{img_tags}".strip() if db_user_body else img_tags
            full_user_step = f"<USER_REQUEST>\n{user_body}\n</USER_REQUEST>"
            if saved_media_paths:
                bullets = "\n".join(f"- {p}" for p in saved_media_paths)
                full_user_step += (
                    f"\n<ADDITIONAL_METADATA>\nThe user has uploaded {len(saved_media_paths)} image(s):\n"
                    f"{bullets}\n</ADDITIONAL_METADATA>"
                )
            idx = append_db_step(
                STEP_TYPE_USER_INPUT,
                STEP_STATUS_DONE,
                make_user_payload(db_user_body),
                step_ts=ev_ts,
            )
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
            msg_uid = str(uuid.uuid4())
            planner_pb = (
                pb_text(1, ev.text)
                + pb_text(6, msg_uid)
                + pb_text(8, ev.text)
                + pb_varint(12, 2)
                + pb_text(15, msg_uid)
            )
            idx = append_db_step(STEP_TYPE_PLANNER_RESPONSE, STEP_STATUS_DONE, planner_pb, step_ts=ev_ts)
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
            body_parts: list[str] = []
            if ev.text and not (ev.text == "[Image]" and ev.media):
                body_parts.append(ev.text)
            for m_idx, mb in enumerate(ev.media):
                saved_a = materialize_media_to_uploads(mb, uploads_dir, f"assistant_{len(db_rows)}_{m_idx}")
                if saved_a is not None:
                    posix_p = saved_a.resolve().as_posix()
                    if posix_p not in (ev.text or ""):
                        body_parts.append(f"![{saved_a.name}]({posix_p})")
                    media_migrated += 1
                elif mb.remote_url:
                    body_parts.append(f"![image]({mb.remote_url})")
                    media_migrated += 1
            visible_text = "\n\n".join(p for p in body_parts if p)
            if visible_text.strip():
                agent_fts_parts.append(visible_text.strip())
            if visible_text or combined_thinking:
                msg_uid = str(uuid.uuid4())
                planner_pb = b""
                if visible_text:
                    planner_pb += pb_text(1, visible_text)
                if combined_thinking:
                    # Field 3 is Antigravity's native collapsible Thinking block!
                    planner_pb += pb_text(3, combined_thinking)
                planner_pb += pb_text(6, msg_uid)
                if visible_text:
                    planner_pb += pb_text(8, visible_text)
                planner_pb += pb_varint(12, 2) + pb_text(15, msg_uid)

                idx = append_db_step(STEP_TYPE_PLANNER_RESPONSE, STEP_STATUS_DONE, planner_pb, step_ts=ev_ts)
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
            orig_inp = ev.tool_input if isinstance(ev.tool_input, dict) else ({"raw_input": ev.tool_input} if ev.tool_input else {})
            if request.translate_tools:
                tname, tinp, resolved_canon = emit_target_tool_call(
                    Vendor.ANTIGRAVITY,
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

            args_json = json.dumps(tinp, ensure_ascii=False, separators=(",", ":"))
            native_call = pb_text(1, target_cid) + pb_text(2, tname) + pb_text(3, args_json)
            msg_uid = str(uuid.uuid4())
            combined_thinking = "\n\n".join(pending_thinking) if pending_thinking else None
            pending_thinking.clear()
            planner_pb = b""
            if combined_thinking:
                planner_pb += pb_text(3, combined_thinking)
            planner_pb += (
                pb_text(6, msg_uid)
                + pb_bytes(7, native_call)
                + pb_varint(12, 2)
                + pb_text(15, msg_uid)
            )

            idx = append_db_step(STEP_TYPE_PLANNER_RESPONSE, STEP_STATUS_DONE, planner_pb, step_ts=ev_ts)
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

            res_txt, relocated = relocate_external_tool_output(
                ev.text or "",
                ev.extra_fields,
                sidecar_tool_results_dir,
                fallback_stem=cid,
            )
            if relocated is not None:
                external_outputs_relocated += 1
            for m_idx, mb in enumerate(ev.media):
                saved_t = materialize_media_to_uploads(mb, uploads_dir, f"tool_{len(db_rows)}_{m_idx}")
                if saved_t is not None:
                    tag_line = f"[Tool Image: {saved_t.resolve()}]"
                    res_txt = f"{res_txt}\n{tag_line}" if res_txt else tag_line
                    media_migrated += 1
            arg_entries = b""
            if isinstance(tinp, dict):
                for k, v in list(tinp.items())[:20]:
                    v_str = v if isinstance(v, str) else json.dumps(v, ensure_ascii=False)
                    arg_entries += pb_bytes(1, pb_text(1, str(k)) + pb_text(2, v_str[:2000]))
            link_entry = pb_text(1, "session_migrate_call_id") + pb_text(2, cid)
            gen_res = pb_text(1, res_txt) + pb_bytes(2, link_entry)
            gen_pb = arg_entries + pb_bytes(2, gen_res)
            native_call = (
                pb_text(1, cid)
                + pb_text(2, tname)
                + pb_text(3, json.dumps(tinp, ensure_ascii=False, separators=(",", ":")))
            )
            st_code = STEP_STATUS_ERROR if ev.is_error else STEP_STATUS_DONE
            idx = append_db_step(
                STEP_TYPE_GENERIC,
                st_code,
                gen_pb,
                step_ts=ev_ts,
                extra_meta=pb_bytes(4, native_call),
            )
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

    if pending_thinking:
        combined_thinking = "\n\n".join(pending_thinking)
        pending_thinking.clear()
        msg_uid = str(uuid.uuid4())
        planner_pb = pb_text(3, combined_thinking) + pb_text(6, msg_uid) + pb_varint(12, 2) + pb_text(15, msg_uid)
        idx = append_db_step(STEP_TYPE_PLANNER_RESPONSE, STEP_STATUS_DONE, planner_pb, step_ts=fallback_ts)
        transcript_lines.append(
            {
                "step_index": idx,
                "source": "MODEL",
                "type": "PLANNER_RESPONSE",
                "status": "DONE",
                "created_at": fallback_ts,
                "content": "",
                "thinking": combined_thinking,
            }
        )

    if not any(r[1] == STEP_TYPE_USER_INPUT for r in db_rows):
        idx = append_db_step(
            STEP_TYPE_USER_INPUT,
            STEP_STATUS_DONE,
            make_user_payload(title),
            step_ts=fallback_ts,
        )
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

    return PreparedAntigravityMigration(
        target_id=target_id,
        trajectory_id=trajectory_id,
        target_cwd=target_cwd,
        has_explicit_cwd=has_explicit_cwd,
        project_id=project_id,
        traj_meta_pb=traj_meta_pb,
        started_at=fallback_ts,
        title=title,
        first_user_preview=(first_user_preview or title)[:400],
        last_user_step_idx=max(last_user_step_idx, 0),
        user_body="\n".join(user_fts_parts),
        agent_body="\n".join(agent_fts_parts),
        db_rows=db_rows,
        transcript_lines=transcript_lines,
        thinking_migrated=thinking_migrated,
        tools_translated=tools_translated,
        media_migrated=media_migrated,
        external_outputs_relocated=external_outputs_relocated,
        compaction_applied=compaction_applied,
        warnings=warnings,
    )
