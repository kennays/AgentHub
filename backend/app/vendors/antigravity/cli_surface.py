"""Antigravity CLI surface driver (`conversations/<id>.db` native trajectory DB store)."""

from __future__ import annotations

import json
from collections import deque
from pathlib import Path
from typing import Any
from urllib.parse import unquote, urlparse

from app.models.ir import EventKind, IREvent, IRSession, Role, TokenUsage
from app.vendors.antigravity.core import (
    STEP_PAYLOAD_FIELDS,
    STEP_STATUS_ERROR,
    STEP_TYPE_GENERIC,
    STEP_TYPE_PLANNER_RESPONSE,
    STEP_TYPE_USER_INPUT,
    TRAJECTORY_SOURCE_DESKTOP,
    PreparedAntigravityMigration,
    build_antigravity_sqlite_bytes,
)
from app.vendors.common import (
    atomic_write_bytes,
    epoch_to_iso,
    extract_markdown_local_media,
    extract_tagged_media_from_text,
    normalize_path_str,
    project_name_from_path,
    readonly_sqlite_conn,
)
from app.vendors.contract import SurfaceKind
from app.vendors.ids import BuiltinVendor
from app.vendors.tool_translator import canonicalize_tool_name, normalize_source_tool_call


def _decode_pb_fields(data: bytes) -> list[tuple[int, int, int | bytes]]:
    """Lightweight protobuf wire decoder for reading standalone Antigravity CLI `.db` files."""
    out: list[tuple[int, int, int | bytes]] = []
    i = 0
    n = len(data)
    while i < n:
        tag = 0
        shift = 0
        while i < n:
            b = data[i]
            i += 1
            tag |= (b & 0x7F) << shift
            if not (b & 0x80):
                break
            shift += 7
        fnum = tag >> 3
        wtype = tag & 0x7
        if wtype == 0:
            val = 0
            shift = 0
            while i < n:
                b = data[i]
                i += 1
                val |= (b & 0x7F) << shift
                if not (b & 0x80):
                    break
                shift += 7
            out.append((fnum, wtype, val))
        elif wtype == 2:
            ln = 0
            shift = 0
            while i < n:
                b = data[i]
                i += 1
                ln |= (b & 0x7F) << shift
                if not (b & 0x80):
                    break
                shift += 7
            out.append((fnum, wtype, data[i : i + ln]))
            i += ln
        elif wtype == 1:
            out.append((fnum, wtype, data[i : i + 8]))
            i += 8
        elif wtype == 5:
            out.append((fnum, wtype, data[i : i + 4]))
            i += 4
        else:
            break
    return out


def _first_bytes(fields: list[tuple[int, int, int | bytes]], num: int) -> bytes | None:
    for f, w, v in fields:
        if f == num and w == 2 and isinstance(v, bytes):
            return v
    return None


def _all_bytes(fields: list[tuple[int, int, int | bytes]], num: int) -> list[bytes]:
    return [v for f, w, v in fields if f == num and w == 2 and isinstance(v, bytes)]


def _first_str(fields: list[tuple[int, int, int | bytes]], num: int) -> str | None:
    raw = _first_bytes(fields, num)
    return raw.decode("utf-8", errors="replace") if raw is not None else None


def _ts_from_pb(ts_bytes: bytes | None) -> str | None:
    if not ts_bytes:
        return None
    for f, w, v in _decode_pb_fields(ts_bytes):
        if f == 1 and w == 0 and isinstance(v, int) and v > 0:
            return epoch_to_iso(v)
    return None


class AntigravityCliSurface:
    """Owns standalone Antigravity conversation SQLite databases (`conversations/<id>.db`)."""

    vendor = BuiltinVendor.ANTIGRAVITY
    surface = SurfaceKind.CLI

    def __init__(self, agy_home: Path) -> None:
        self.agy_home = agy_home

    def discover_db_conversation_ids(self) -> set[str]:
        conv_dir = self.agy_home / "conversations"
        if not conv_dir.is_dir():
            return set()
        return {f.stem for f in conv_dir.glob("*.db") if f.is_file()}

    def parse_conversation_db(self, conv_id: str) -> IRSession | None:
        """Fallback SQLite Protobuf reader for CLI-only `conversations/<id>.db` sessions without `brain/` logs."""
        db_path = self.agy_home / "conversations" / f"{conv_id}.db"
        if not db_path.is_file():
            return None

        created_at: str | None = None
        updated_at: str | None = None
        proj_path = ""
        events: list[IREvent] = []
        pending_calls: deque[tuple[str, str]] = deque()
        first_user_text = ""

        with readonly_sqlite_conn(db_path) as conn:
            meta_row = conn.execute(
                "SELECT data FROM trajectory_metadata_blob WHERE id='main'"
            ).fetchone()
            if meta_row and meta_row[0]:
                mfields = _decode_pb_fields(bytes(meta_row[0]))
                created_at = _ts_from_pb(_first_bytes(mfields, 2))
                ws_str = _first_str(mfields, 7)
                if ws_str and ws_str.startswith("file://"):
                    parsed_u = urlparse(ws_str)
                    raw_p = unquote(parsed_u.path).lstrip("/")
                    proj_path = normalize_path_str(raw_p)

            rows = conn.execute(
                "SELECT idx, step_type, status, metadata, step_payload FROM steps ORDER BY idx ASC"
            ).fetchall()

            for r in rows:
                idx = int(r["idx"])
                stype = int(r["step_type"])
                status = int(r["status"])
                step_ts: str | None = None
                if r["metadata"]:
                    s_mfields = _decode_pb_fields(bytes(r["metadata"]))
                    step_ts = _ts_from_pb(_first_bytes(s_mfields, 1))
                if step_ts:
                    created_at = created_at or step_ts
                    updated_at = step_ts

                if not r["step_payload"]:
                    continue
                outer = _decode_pb_fields(bytes(r["step_payload"]))
                inner_num = STEP_PAYLOAD_FIELDS.get(stype)
                inner_bytes = _first_bytes(outer, inner_num) if inner_num else None
                if inner_bytes is None:
                    continue
                inner = _decode_pb_fields(inner_bytes)
                prov = {"step_index": idx, "step_type": stype, "source": "conversations_sqlite"}

                if stype == STEP_TYPE_USER_INPUT:
                    utxt = (_first_str(inner, 2) or _first_str(inner, 1) or "").strip()
                    if utxt:
                        if utxt.startswith("[Migrated Context Compaction Summary"):
                            events.append(
                                IREvent(
                                    index=len(events),
                                    kind=EventKind.COMPACTION,
                                    role=Role.SYSTEM,
                                    timestamp=step_ts,
                                    text=utxt,
                                    provenance=prov,
                                )
                            )
                        else:
                            cleaned_u, u_media = extract_tagged_media_from_text(utxt)
                            if cleaned_u and not first_user_text:
                                first_user_text = cleaned_u
                            events.append(
                                IREvent(
                                    index=len(events),
                                    kind=EventKind.MESSAGE,
                                    role=Role.USER,
                                    timestamp=step_ts,
                                    text=cleaned_u or "[Image]",
                                    media=u_media,
                                    provenance=prov,
                                )
                            )

                elif stype == STEP_TYPE_PLANNER_RESPONSE:
                    think_txt = (_first_str(inner, 3) or "").strip()
                    if think_txt:
                        events.append(
                            IREvent(
                                index=len(events),
                                kind=EventKind.THINKING,
                                role=Role.ASSISTANT,
                                timestamp=step_ts,
                                text=think_txt,
                                provenance=prov,
                            )
                        )
                    resp_txt = (_first_str(inner, 1) or _first_str(inner, 8) or "").strip()
                    if resp_txt:
                        md_media = extract_markdown_local_media(resp_txt)
                        events.append(
                            IREvent(
                                index=len(events),
                                kind=EventKind.MESSAGE,
                                role=Role.ASSISTANT,
                                timestamp=step_ts,
                                text=resp_txt,
                                media=md_media,
                                provenance=prov,
                            )
                        )
                    for call_b in _all_bytes(inner, 7):
                        cfields = _decode_pb_fields(call_b)
                        cid = _first_str(cfields, 1) or f"agy_cli_{idx}"
                        tname = _first_str(cfields, 2) or "unknown_tool"
                        args_raw = _first_str(cfields, 3) or "{}"
                        try:
                            args_obj: dict[str, Any] = json.loads(args_raw)
                        except Exception:
                            args_obj = {}
                        pending_calls.append((cid, tname))
                        canon_kind, canon_inp = normalize_source_tool_call(
                            "antigravity",
                            tname,
                            args_obj,
                            cwd=proj_path,
                        )
                        events.append(
                            IREvent(
                                index=len(events),
                                kind=EventKind.TOOL_CALL,
                                role=Role.ASSISTANT,
                                timestamp=step_ts,
                                tool_name=tname,
                                canonical_tool=canon_kind,
                                canonical_input=canon_inp,
                                tool_call_id=cid,
                                tool_input=args_obj,
                                provenance=prov,
                            )
                        )

                elif stype == STEP_TYPE_GENERIC:
                    res_b = _first_bytes(inner, 2)
                    res_txt = ""
                    if res_b is not None:
                        rfields = _decode_pb_fields(res_b)
                        res_txt = _first_str(rfields, 1) or ""
                    res_txt, t_media = extract_tagged_media_from_text(res_txt)
                    cid, tname = pending_calls.popleft() if pending_calls else (f"agy_gen_{idx}", "generic_tool")
                    events.append(
                        IREvent(
                            index=len(events),
                            kind=EventKind.TOOL_RESULT,
                            role=Role.TOOL,
                            timestamp=step_ts,
                            tool_name=tname,
                            canonical_tool=canonicalize_tool_name(tname),
                            tool_call_id=cid,
                            text=res_txt,
                            is_error=(status == STEP_STATUS_ERROR),
                            media=t_media,
                            provenance=prov,
                        )
                    )

        if not events:
            return None

        updated_at = updated_at or created_at or epoch_to_iso(db_path.stat().st_mtime)
        created_at = created_at or updated_at
        title = first_user_text.splitlines()[0][:80] if first_user_text else f"Antigravity CLI {conv_id[:8]}"
        return IRSession(
            id=conv_id,
            vendor=BuiltinVendor.ANTIGRAVITY,
            title=title,
            project_path=proj_path,
            project_name=project_name_from_path(proj_path),
            created_at=created_at,
            updated_at=updated_at,
            event_count=len(events),
            message_count=sum(1 for e in events if e.kind == EventKind.MESSAGE),
            tool_call_count=sum(1 for e in events if e.kind == EventKind.TOOL_CALL),
            thinking_count=sum(1 for e in events if e.kind == EventKind.THINKING),
            compaction_count=sum(1 for e in events if e.kind == EventKind.COMPACTION),
            extension_count=sum(1 for e in events if e.kind == EventKind.EXTENSION),
            has_media=any(bool(e.media) for e in events),
            source_path=str(db_path),
            storage_channel="sqlite_cli",
            snippet=(first_user_text[:160] if first_user_text else title),
            token_usage=TokenUsage(),
            events=events,
        )

    def write_conversation_db(
        self,
        target_agy_home: Path,
        prepared: PreparedAntigravityMigration,
        *,
        trajectory_source: int = TRAJECTORY_SOURCE_DESKTOP,
    ) -> Path:
        db_bytes = build_antigravity_sqlite_bytes(
            prepared.db_rows,
            conversation_id=prepared.target_id,
            trajectory_id=prepared.trajectory_id,
            started_at=prepared.started_at,
            cwd=prepared.target_cwd,
            has_workspace=prepared.has_explicit_cwd,
            project_id=prepared.project_id,
            traj_meta_pb=prepared.traj_meta_pb,
            trajectory_source=trajectory_source,
        )
        conv_db_path = target_agy_home / "conversations" / f"{prepared.target_id}.db"
        atomic_write_bytes(conv_db_path, db_bytes)
        return conv_db_path
