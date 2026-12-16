"""Codex Desktop surface driver (isolated from CLI JSONL indexing).

Owns Codex Desktop's 3 local SQLite databases:
1. state_5.sqlite (`threads`, `project_roots`)
2. sqlite/codex.db (`local_thread_catalog`, `local_thread_catalog_sync_state`, `local_thread_catalog_metadata`)
3. thread_history_1.sqlite (`thread_turns`, `thread_items`, `thread_history_projection_state`)
"""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path
from typing import Any

from app.core.schema_tolerant import (
    DRIFT_REGISTRY,
    heuristic_text_from_unknown,
    introspect_sqlite_table,
)
from app.models.ir import EventKind, IREvent, MediaBlock, Role
from app.vendors.codex.core import PINNED_CODEX_VERSION, PreparedCodexMigration
from app.vendors.common import (
    epoch_to_iso,
    extract_markdown_local_media,
    extract_persisted_output_path,
    extract_tagged_media_from_text,
    extract_text,
    media_from_data_or_url,
    media_from_local_file,
    normalize_path_str,
    readonly_sqlite_conn,
    strip_win_extended_prefix,
)
from app.vendors.contract import SurfaceKind
from app.vendors.ids import BuiltinVendor
from app.vendors.tool_translator import normalize_source_tool_call


class CodexDesktopSurface:
    """Codex Desktop Electron client SQLite storage & UI projection layer."""

    vendor = BuiltinVendor.CODEX
    surface = SurfaceKind.DESKTOP

    def __init__(self, home: Path, platform_adapter: Any) -> None:
        self.home = home
        self.platform = platform_adapter

    def merge_desktop_catalog(self, catalog: dict[str, dict[str, Any]]) -> dict[str, dict[str, Any]]:
        """Enrich thread metadata catalog from state_5.sqlite and sqlite/codex.db."""
        state_db = self.home / "state_5.sqlite"
        if state_db.is_file():
            try:
                with readonly_sqlite_conn(state_db) as conn:
                    cols = introspect_sqlite_table(
                        conn,
                        "threads",
                        {
                            "id", "rollout_path", "created_at", "updated_at", "source", "model_provider",
                            "cwd", "title", "sandbox_policy", "approval_mode", "tokens_used", "has_user_event",
                            "archived", "archived_at", "git_sha", "git_branch", "git_origin_url", "cli_version",
                            "first_user_message", "agent_nickname", "agent_role", "memory_mode", "model",
                            "reasoning_effort", "agent_path",
                        },
                        vendor="codex",
                        db_label="state_5.sqlite",
                    )
                    want = [
                        c
                        for c in (
                            "id", "rollout_path", "created_at", "updated_at",
                            "source", "model_provider", "cwd", "title", "name", "archived",
                        )
                        if c in cols
                    ]
                    rows = conn.execute(f"SELECT {', '.join(want)} FROM threads").fetchall()
                    for r in rows:
                        row_map = dict(r)
                        tid = row_map.get("id")
                        if not tid:
                            continue
                        entry = catalog.setdefault(tid, {})
                        entry["in_state_db"] = True
                        if row_map.get("archived"):
                            entry["is_archived"] = True
                        disp = row_map.get("name") or row_map.get("title")
                        if disp and not entry.get("title"):
                            entry["title"] = str(disp).strip()
                        if row_map.get("cwd"):
                            entry["cwd"] = normalize_path_str(row_map["cwd"])
                        if row_map.get("rollout_path"):
                            entry["rollout_path"] = strip_win_extended_prefix(str(row_map["rollout_path"]))
                        entry["created_at"] = entry.get("created_at") or epoch_to_iso(row_map.get("created_at"))
                        entry["updated_at"] = epoch_to_iso(row_map.get("updated_at")) or entry.get("updated_at")
                        entry["source"] = row_map.get("source")
            except Exception:
                pass

        codex_db = self.home / "sqlite" / "codex.db"
        if codex_db.is_file():
            try:
                with readonly_sqlite_conn(codex_db) as conn:
                    rows = conn.execute(
                        "SELECT thread_id, display_title, source_created_at, source_updated_at, cwd, source_kind, git_branch, missing_candidate "
                        "FROM local_thread_catalog WHERE source_kind != 'chatgpt'"
                    ).fetchall()
                    for r in rows:
                        tid = r["thread_id"]
                        if not tid:
                            continue
                        entry = catalog.setdefault(tid, {})
                        if r["missing_candidate"]:
                            entry["missing_candidate"] = True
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

    def discover_sqlite_thread_ids(self) -> set[str]:
        th_db = self.home / "thread_history_1.sqlite"
        if not th_db.is_file():
            return set()
        try:
            with readonly_sqlite_conn(th_db) as conn:
                rows = conn.execute("SELECT DISTINCT thread_id FROM thread_items").fetchall()
                return {str(r[0]) for r in rows if r[0]}
        except Exception:
            return set()

    def probe_sqlite_thread_watermarks(self) -> dict[str, str]:
        """Fast single-query watermark per thread (`count:max_updated_ordinal:max_rollout_ordinal`)."""
        th_db = self.home / "thread_history_1.sqlite"
        if not th_db.is_file():
            return {}
        try:
            with readonly_sqlite_conn(th_db) as conn:
                rows = conn.execute(
                    "SELECT thread_id, COUNT(*), COALESCE(MAX(updated_at_ordinal), 0), COALESCE(MAX(rollout_ordinal), 0) "
                    "FROM thread_items GROUP BY thread_id"
                ).fetchall()
                return {
                    str(r[0]): f"{r[1]}:{r[2]}:{r[3]}"
                    for r in rows
                    if r[0]
                }
        except Exception:
            return {}

    def parse_sqlite_thread_items(self, thread_id: str) -> list[IREvent]:
        """Reconstruct conversation events from Desktop's thread_history_1.sqlite projection."""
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
                    cmd_inp = {"cmd": cmd_str, **({"workdir": cwd_val} if cwd_val else {})}
                    c_kind, c_canon = normalize_source_tool_call("codex", "exec_command", cmd_inp, cwd=str(cwd_val))
                    events.append(
                        IREvent(
                            kind=EventKind.TOOL_CALL,
                            role=Role.ASSISTANT,
                            timestamp=ts,
                            tool_name="exec_command",
                            canonical_tool=c_kind,
                            canonical_input=c_canon,
                            tool_call_id=cid,
                            tool_input=cmd_inp,
                            provenance=prov,
                        )
                    )
                    out_txt = str(obj.get("aggregatedOutput") or "")
                    out_txt, cmd_media = extract_tagged_media_from_text(out_txt)
                    exit_code = obj.get("exitCode")
                    ext_out = extract_persisted_output_path(out_txt)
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
                            media=cmd_media,
                            provenance=prov,
                            extra_fields={"external_output_path": ext_out} if ext_out else {},
                        )
                    )
                elif itype == "fileChange":
                    cid = str(obj.get("id") or f"fc_{r['rollout_ordinal']}")
                    changes = obj.get("changes") or []
                    fc_inp = {"changes": changes}
                    fc_kind, fc_canon = normalize_source_tool_call("codex", "apply_patch", fc_inp)
                    events.append(
                        IREvent(
                            kind=EventKind.TOOL_CALL,
                            role=Role.ASSISTANT,
                            timestamp=ts,
                            tool_name="apply_patch",
                            canonical_tool=fc_kind,
                            canonical_input=fc_canon,
                            tool_call_id=cid,
                            tool_input=fc_inp,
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
                    mcp_inp = obj.get("arguments") if isinstance(obj.get("arguments"), dict) else {}
                    m_kind, m_canon = normalize_source_tool_call("codex", tname, mcp_inp)
                    events.append(
                        IREvent(
                            kind=EventKind.TOOL_CALL,
                            role=Role.ASSISTANT,
                            timestamp=ts,
                            tool_name=tname,
                            canonical_tool=m_kind,
                            canonical_input=m_canon,
                            tool_call_id=cid,
                            tool_input=mcp_inp,
                            provenance=prov,
                        )
                    )
                    err = obj.get("error")
                    res = obj.get("result")
                    mcp_media: list[MediaBlock] = []
                    if isinstance(res, dict) and isinstance(res.get("content"), list):
                        mcp_texts: list[str] = []
                        for cblk in res["content"]:
                            if isinstance(cblk, dict):
                                if cblk.get("type") == "text" and isinstance(cblk.get("text"), str):
                                    mcp_texts.append(cblk["text"])
                                elif cblk.get("type") == "image" and isinstance(cblk.get("data"), str):
                                    mtype = str(cblk.get("mimeType") or cblk.get("media_type") or "image/png")
                                    mcp_media.append(
                                        MediaBlock(media_type=mtype, data_url=f"data:{mtype};base64,{cblk['data']}")
                                    )
                        res_str = "\n".join(mcp_texts) if mcp_texts else json.dumps(res, ensure_ascii=False)
                    else:
                        res_str = (
                            json.dumps(err or res, ensure_ascii=False)
                            if isinstance(err or res, (dict, list))
                            else str(err or res or "")
                        )
                    res_str, tagged_mcp_media = extract_tagged_media_from_text(res_str)
                    mcp_media.extend(tagged_mcp_media)
                    events.append(
                        IREvent(
                            kind=EventKind.TOOL_RESULT,
                            role=Role.TOOL,
                            timestamp=ts,
                            tool_name=tname,
                            canonical_tool="MCP",
                            tool_call_id=cid,
                            text=res_str,
                            is_error=bool(err) or obj.get("status") == "failed",
                            media=mcp_media,
                            provenance=prov,
                        )
                    )
                elif itype == "webSearch":
                    cid = str(obj.get("id") or f"ws_{r['rollout_ordinal']}")
                    action = obj.get("action") if isinstance(obj.get("action"), dict) else {}
                    res_list = obj.get("results") if isinstance(obj.get("results"), list) else []
                    first_res = res_list[0] if (res_list and isinstance(res_list[0], dict)) else {}
                    q_str = str(
                        obj.get("query")
                        or action.get("query")
                        or action.get("url")
                        or first_res.get("url")
                        or first_res.get("title")
                        or ""
                    )
                    ws_inp = {"query": q_str}
                    ws_kind, ws_canon = normalize_source_tool_call("codex", "web_search", ws_inp)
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
                            text=json.dumps(obj.get("results") or "", ensure_ascii=False)[:4000],
                            provenance=prov,
                        )
                    )
                elif itype == "imageView":
                    img_p = obj.get("path")
                    if isinstance(img_p, str) and img_p:
                        norm_iv = str(Path(img_p).resolve()).lower() if Path(img_p).exists() else img_p.lower()
                        prev_has_same = bool(
                            events
                            and any(
                                (
                                    str(Path(m.local_path).resolve()).lower()
                                    if m.local_path and Path(m.local_path).exists()
                                    else (m.local_path or "").lower()
                                )
                                == norm_iv
                                for m in events[-1].media
                            )
                        )
                        if not prev_has_same:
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
                elif itype == "imageGeneration":
                    gen_media: list[MediaBlock] = []
                    for k in ("path", "result", "image_url", "url"):
                        v = obj.get(k)
                        if isinstance(v, str) and v:
                            mb = media_from_data_or_url(v)
                            if mb:
                                gen_media.append(mb)
                                break
                    prompt_txt = str(obj.get("revisedPrompt") or obj.get("prompt") or "[Generated Image]")
                    events.append(
                        IREvent(
                            kind=EventKind.MESSAGE,
                            role=Role.ASSISTANT,
                            timestamp=ts,
                            text=f"[Generated Image] {prompt_txt}",
                            media=gen_media,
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

    def probe_identity_and_project(self, target_home: Path, target_cwd: Path) -> dict[str, Any]:
        """Probe logged-in Codex Desktop account identity & matching project_id dynamically."""
        info: dict[str, Any] = {
            "creator_user_id": None,
            "creator_account_id": None,
            "cli_version": PINNED_CODEX_VERSION,
            "model": "gpt-5.4",
            "project_id": None,
        }
        state_db = target_home / "state_5.sqlite"
        if not state_db.is_file():
            return info
        try:
            with readonly_sqlite_conn(state_db) as conn:
                cols = {r[1] for r in conn.execute("PRAGMA table_info('threads')").fetchall()}
                select_cols = [
                    c for c in ("creator_user_id", "creator_account_id", "cli_version", "model") if c in cols
                ]
                if select_cols:
                    row = conn.execute(
                        f"SELECT {', '.join(select_cols)} FROM threads WHERE source='vscode' ORDER BY updated_at DESC LIMIT 1"
                    ).fetchone()
                    if row:
                        rmap = dict(row)
                        for k in select_cols:
                            if rmap.get(k):
                                info[k] = rmap[k]
                tbls = {
                    r[0]
                    for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()
                }
                if "project_roots" in tbls:
                    norm_target = normalize_path_str(target_cwd).lower()
                    for pr in conn.execute("SELECT project_id, path FROM project_roots").fetchall():
                        norm_root = normalize_path_str(pr["path"]).lower()
                        if norm_root and (
                            norm_target == norm_root or norm_target.startswith(norm_root + "/")
                        ):
                            info["project_id"] = pr["project_id"]
                            break
        except Exception:
            pass
        return info

    def register_thread(self, target_home: Path, out_path: Path, prepared: PreparedCodexMigration) -> None:
        """Register migrated thread metadata & projected items into Codex Desktop's 3 SQLite stores."""
        is_win = self.platform.os_name == "windows"
        ext_rollout = f"\\\\?\\{out_path.resolve()}" if is_win else str(out_path.resolve())
        ext_cwd = f"\\\\?\\{prepared.target_cwd.resolve()}" if is_win else str(prepared.target_cwd.resolve())
        preview_short = prepared.first_user_text[:400]
        desktop_meta = prepared.desktop_meta

        # 1. state_5.sqlite -> threads
        state_db = target_home / "state_5.sqlite"
        if state_db.is_file():
            try:
                conn = sqlite3.connect(str(state_db), timeout=10.0)
                try:
                    actual_cols = {r[1] for r in conn.execute("PRAGMA table_info('threads')").fetchall()}
                    candidate_row: dict[str, Any] = {
                        "id": prepared.target_id,
                        "rollout_path": ext_rollout,
                        "created_at": prepared.now_sec,
                        "updated_at": prepared.now_sec,
                        "source": "vscode",
                        "model_provider": "openai",
                        "cwd": ext_cwd,
                        "title": preview_short,
                        "name": prepared.title,
                        "sandbox_policy": '{"type":"disabled"}',
                        "approval_mode": "never",
                        "tokens_used": 0,
                        "has_user_event": 0,
                        "archived": 0,
                        "git_branch": prepared.git_branch,
                        "cli_version": desktop_meta["cli_version"],
                        "first_user_message": preview_short,
                        "memory_mode": "enabled",
                        "model": desktop_meta["model"],
                        "reasoning_effort": "medium",
                        "created_at_ms": prepared.now_ms,
                        "updated_at_ms": prepared.now_ms,
                        "thread_source": "user",
                        "preview": preview_short,
                        "recency_at": prepared.now_sec,
                        "recency_at_ms": prepared.now_ms,
                        "history_mode": "paginated",
                        "is_pinned": 0,
                        "project_id": desktop_meta.get("project_id"),
                        "originator": "Codex Desktop",
                        "creator_user_id": desktop_meta.get("creator_user_id"),
                        "creator_account_id": desktop_meta.get("creator_account_id"),
                    }
                    filtered = {k: v for k, v in candidate_row.items() if k in actual_cols}
                    col_list = ", ".join(f'"{k}"' for k in filtered)
                    placeholders = ", ".join("?" for _ in filtered)
                    conn.execute(
                        f"INSERT OR REPLACE INTO threads ({col_list}) VALUES ({placeholders})",
                        tuple(filtered.values()),
                    )
                    conn.commit()
                finally:
                    conn.close()
            except Exception as exc:
                prepared.warnings.append(f"state_5.sqlite 索引写入告警: {exc}")

        # 2. sqlite/codex.db -> local_thread_catalog
        codex_db = target_home / "sqlite" / "codex.db"
        if codex_db.is_file():
            try:
                conn = sqlite3.connect(str(codex_db), timeout=10.0)
                try:
                    actual_cols = {
                        r[1] for r in conn.execute("PRAGMA table_info('local_thread_catalog')").fetchall()
                    }
                    seq_row = conn.execute(
                        "SELECT COALESCE(MAX(observation_sequence), 0) + 1 FROM local_thread_catalog WHERE host_id='local'"
                    ).fetchone()
                    next_seq = int(seq_row[0]) if seq_row else 1
                    cat_row: dict[str, Any] = {
                        "host_id": "local",
                        "thread_id": prepared.target_id,
                        "display_title": prepared.title,
                        "source_created_at": float(prepared.now_sec),
                        "source_updated_at": float(prepared.now_sec),
                        "cwd": str(prepared.target_cwd.resolve()),
                        "source_kind": "vscode",
                        "model_provider": "openai",
                        "git_branch": prepared.git_branch,
                        "observation_sequence": next_seq,
                        "missing_candidate": 0,
                        "thread_source": "user",
                        "source_recency_at": float(prepared.now_sec),
                        "pending_observed_title": 0,
                        "project_id": desktop_meta.get("project_id"),
                    }
                    filtered = {k: v for k, v in cat_row.items() if k in actual_cols}
                    col_list = ", ".join(f'"{k}"' for k in filtered)
                    placeholders = ", ".join("?" for _ in filtered)
                    conn.execute(
                        f"INSERT OR REPLACE INTO local_thread_catalog ({col_list}) VALUES ({placeholders})",
                        tuple(filtered.values()),
                    )
                    conn.execute(
                        "UPDATE local_thread_catalog_sync_state SET watermark_updated_at = MAX(COALESCE(watermark_updated_at, 0), ?), observation_sequence = MAX(observation_sequence, ?) WHERE host_id = 'local'",
                        (float(prepared.now_sec), next_seq),
                    )
                    conn.execute(
                        "UPDATE local_thread_catalog_metadata SET catalog_revision = catalog_revision + 1 WHERE id = 1"
                    )
                    conn.commit()
                finally:
                    conn.close()
            except Exception as exc:
                prepared.warnings.append(f"codex.db 目录索引写入告警: {exc}")

        # 3. thread_history_1.sqlite -> thread_turns + thread_items + thread_history_projection_state
        th_db = target_home / "thread_history_1.sqlite"
        record_count = len(prepared.records)
        jsonl_byte_len = len(prepared.jsonl_bytes)
        if th_db.is_file() and prepared.projected_items:
            try:
                conn = sqlite3.connect(str(th_db), timeout=10.0)
                try:
                    turn_cols = {r[1] for r in conn.execute("PRAGMA table_info('thread_turns')").fetchall()}
                    for turn in prepared.turns:
                        duration_ms = max(0, (turn.completed_at - turn.started_at) * 1000)
                        turn_row: dict[str, Any] = {
                            "thread_id": prepared.target_id,
                            "turn_id": turn.turn_id,
                            "rollout_ordinal": turn.rollout_ordinal,
                            "status": "completed",
                            "started_at": turn.started_at,
                            "completed_at": turn.completed_at,
                            "duration_ms": duration_ms,
                            "first_user_item_id": turn.first_user_item_id,
                            "final_agent_item_id": turn.final_agent_item_id,
                            "rollout_byte_offset": turn.rollout_byte_offset,
                            "rollout_end_ordinal": turn.rollout_end_ordinal,
                            "rollout_end_byte_offset": turn.rollout_end_byte_offset,
                            "root_turn_id": turn.turn_id,
                        }
                        t_filt = {k: v for k, v in turn_row.items() if k in turn_cols}
                        conn.execute(
                            f"INSERT OR REPLACE INTO thread_turns ({', '.join(t_filt)}) VALUES ({', '.join('?' for _ in t_filt)})",
                            tuple(t_filt.values()),
                        )
                    for item_turn_id, item_id, ord_idx, c_ms, itype, iobj in prepared.projected_items:
                        conn.execute(
                            "INSERT OR REPLACE INTO thread_items (thread_id, turn_id, item_id, rollout_ordinal, created_at_ms, item_json, item_type, updated_at_ordinal) "
                            "VALUES (?,?,?,?,?,?,?,?)",
                            (
                                prepared.target_id,
                                item_turn_id,
                                item_id,
                                ord_idx,
                                c_ms,
                                json.dumps(iobj, ensure_ascii=False, separators=(",", ":")),
                                itype,
                                ord_idx,
                            ),
                        )
                    conn.execute(
                        "INSERT OR REPLACE INTO thread_history_projection_state (thread_id, next_rollout_byte_offset, next_rollout_ordinal) VALUES (?,?,?)",
                        (prepared.target_id, jsonl_byte_len, record_count),
                    )
                    conn.commit()
                finally:
                    conn.close()
            except Exception as exc:
                prepared.warnings.append(f"thread_history_1.sqlite 投影写入告警: {exc}")
