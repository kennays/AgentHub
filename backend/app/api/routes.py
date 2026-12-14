"""FastAPI REST endpoints covering all 5 AgentHub pillars."""

from __future__ import annotations

import asyncio
import json
import logging
import os
import tempfile
from datetime import datetime
from pathlib import Path
from typing import Any, AsyncIterator
from urllib.parse import quote

from fastapi import APIRouter, HTTPException, Query, Request
from fastapi.responses import FileResponse, PlainTextResponse, Response, StreamingResponse
from pydantic import BaseModel, Field

from app.core.logging_system import LOG_MANAGER, get_logger, log_event
from app.models.ir import MigrationRequest, Vendor
from app.services.exporter import build_session_zip_bundle, render_session_markdown
from app.services.hub_manager import HubManager

_fe_logger = get_logger("frontend")


class SaveMemoryBody(BaseModel):
    vendor: Vendor
    file_path: str
    content: str


class DistributeSkillBody(BaseModel):
    name: str
    content: str
    target_vendors: list[Vendor] = Field(min_length=1)
    scope: str = "global"
    project_path: str = ""


class TogglePluginBody(BaseModel):
    vendor: Vendor
    plugin_name: str
    enabled: bool


class DistributeMcpBody(BaseModel):
    name: str
    config: dict[str, Any]
    target_vendors: list[Vendor] = Field(min_length=1)


class UpdatePreferencesBody(BaseModel):
    updates: dict[str, Any]


class BroadcastInstructionsBody(BaseModel):
    content: str
    target_vendors: list[Vendor] = Field(min_length=1)


class SetLogLevelBody(BaseModel):
    level: str


class ClientLogBody(BaseModel):
    level: str = "ERROR"
    event: str = "frontend.error"
    message: str
    stack: str = ""
    context: dict[str, Any] = Field(default_factory=dict)


def create_api_router(hub: HubManager) -> APIRouter:
    router = APIRouter(prefix="/api")

    # -----------------------------------------------------------------
    # Overview & Indexing
    # -----------------------------------------------------------------
    @router.get("/overview")
    def get_overview() -> dict[str, Any]:
        all_sessions = hub.search_sessions(include_subagents=False)
        by_vendor = {"codex": 0, "claude": 0, "antigravity": 0}
        projects: set[str] = set()
        for s in all_sessions:
            by_vendor[s.vendor.value] = by_vendor.get(s.vendor.value, 0) + 1
            if s.project_name and s.project_name != "未绑定目录":
                projects.add(s.project_name)
        return {
            "total_sessions": len(all_sessions),
            "sessions_by_vendor": by_vendor,
            "recycle_bin_count": hub.db.count_recycle_bin_sessions(),
            "projects": sorted(projects),
            "memories_count": len(hub.list_all_memories()),
            "skills_count": len(hub.list_all_skills()),
            "plugins_count": len(hub.list_all_plugins()),
            "mcp_count": len(hub.list_all_mcp_servers()),
        }

    @router.post("/reindex")
    def trigger_reindex(vendor: Vendor | None = None, force: bool = False) -> dict[str, Any]:
        counts = hub.reindex_all([vendor] if vendor else None, force=force)
        return {
            "ok": True,
            "indexed": counts,
            "moved_to_recycle_bin": getattr(hub, "last_recycled_counts", {}),
            "recycle_bin_count": hub.db.count_recycle_bin_sessions(),
        }

    @router.get("/events/stream")
    async def stream_realtime_events(
        request: Request,
        max_events: int | None = Query(default=None, ge=1, le=500),
    ) -> StreamingResponse:
        """Server-Sent Events (SSE) stream pushing live local session, recycle-bin, and config updates."""
        loop = asyncio.get_running_loop()
        queue, unsubscribe = hub.event_broker.subscribe_async(loop)

        async def _event_generator() -> AsyncIterator[str]:
            emitted = 0
            try:
                handshake = {
                    "seq": hub.event_broker.current_seq,
                    "type": "connected",
                    "payload": {
                        "watching": bool(hub.watcher and hub.watcher.is_running),
                        "watched_roots": hub.watcher.watched_roots if hub.watcher else [],
                    },
                }
                yield f"data: {json.dumps(handshake, ensure_ascii=False)}\n\n"
                emitted += 1
                if max_events is not None and emitted >= max_events:
                    return

                while True:
                    if await request.is_disconnected():
                        break
                    try:
                        item = await asyncio.wait_for(queue.get(), timeout=15.0)
                    except TimeoutError:
                        yield ": keepalive\n\n"
                        continue
                    if item is None:
                        break
                    yield f"id: {item['seq']}\ndata: {json.dumps(item, ensure_ascii=False)}\n\n"
                    emitted += 1
                    if max_events is not None and emitted >= max_events:
                        break
            finally:
                unsubscribe()

        return StreamingResponse(
            _event_generator(),
            media_type="text/event-stream",
            headers={
                "Cache-Control": "no-cache, no-transform",
                "Connection": "keep-alive",
                "X-Accel-Buffering": "no",
            },
        )

    # -----------------------------------------------------------------
    # Pillar 1: Sessions & Search
    # -----------------------------------------------------------------
    @router.get("/sessions")
    def list_sessions(
        vendor: str | None = Query(default=None),
        project: str | None = Query(default=None),
        q: str | None = Query(default=None),
        include_subagents: bool = Query(default=False),
        scope: str = Query(default="active", pattern="^(active|recycle_bin|all)$"),
    ) -> list[dict[str, Any]]:
        results = hub.search_sessions(
            vendor=vendor,
            project=project,
            search=q,
            include_subagents=include_subagents,
            scope=scope,
        )
        return [r.model_dump() for r in results]

    @router.get("/sessions/{vendor}/{session_id}")
    def get_session_detail(vendor: Vendor, session_id: str, refresh: bool = False) -> dict[str, Any]:
        sess = hub.get_session(vendor, session_id, refresh=refresh)
        if not sess:
            raise HTTPException(status_code=404, detail="Session not found")
        return sess.model_dump()

    @router.delete("/sessions/{vendor}/{session_id}")
    def purge_session_snapshot(vendor: Vendor, session_id: str) -> dict[str, Any]:
        stats = hub.purge_session(vendor, session_id)
        if stats["purged_sessions"] == 0:
            raise HTTPException(status_code=404, detail="Session not found")
        return {
            "ok": True,
            **stats,
            "recycle_bin_count": hub.db.count_recycle_bin_sessions(),
        }

    @router.delete("/recycle-bin")
    def empty_recycle_bin(vendor: Vendor | None = None) -> dict[str, Any]:
        stats = hub.empty_recycle_bin(vendor)
        return {
            "ok": True,
            **stats,
            "recycle_bin_count": hub.db.count_recycle_bin_sessions(),
        }

    @router.get("/media/{asset_id}")
    def serve_media_asset(asset_id: str) -> FileResponse:
        """Serve content-addressed deduplicated binary image from `data/media/<ab>/<sha256>.<ext>`."""
        resolved = hub.db.get_media_asset(asset_id)
        if resolved is None:
            raise HTTPException(status_code=404, detail="Media asset not found")
        fpath, mtype = resolved
        return FileResponse(
            fpath,
            media_type=mtype,
            headers={"Cache-Control": "public, max-age=31536000, immutable"},
        )

    @router.get("/local-media")
    def serve_local_media(path: str) -> FileResponse:
        """Safely serve local attachment images inside agent data directories or CAS store."""
        p = Path(path).expanduser().resolve()
        home = Path.home().resolve()
        allowed_roots = [
            hub.db.media_store.media_root.resolve(),
            home / ".gemini",
            home / ".codex",
            home / ".claude",
            (home / "AppData" / "Local" / "Temp").resolve(),
            Path(tempfile.gettempdir()).resolve(),
        ]
        if os.name == "nt" and Path("C:/Temp").exists():
            allowed_roots.append(Path("C:/Temp").resolve())
        if not any(str(p).lower().startswith(str(r).lower()) for r in allowed_roots):
            raise HTTPException(status_code=403, detail="Access denied outside agent directories")
        if not p.is_file():
            raise HTTPException(status_code=404, detail="Source temporary image file no longer exists on disk")
        return FileResponse(p)

    # -----------------------------------------------------------------
    # Pillar 2: Export & Strictly Cross-Vendor Context Migration
    # -----------------------------------------------------------------
    @router.get("/sessions/{vendor}/{session_id}/export")
    def export_session(
        vendor: Vendor,
        session_id: str,
        fmt: str = Query(default="md", pattern="^(md|json|zip)$"),
        include_thinking: bool = True,
        include_tools: bool = True,
    ) -> Response:
        sess = hub.get_session(vendor, session_id)
        if not sess:
            raise HTTPException(status_code=404, detail="Session not found")
        safe_stem = f"{vendor.value}_{session_id[:8]}"
        if fmt == "md":
            md = render_session_markdown(sess, include_thinking=include_thinking, include_tools=include_tools)
            return PlainTextResponse(
                md,
                media_type="text/markdown; charset=utf-8",
                headers={"Content-Disposition": f'attachment; filename="{quote(safe_stem)}.md"'},
            )
        if fmt == "json":
            return Response(
                sess.model_dump_json(indent=2).encode("utf-8"),
                media_type="application/json; charset=utf-8",
                headers={"Content-Disposition": f'attachment; filename="{quote(safe_stem)}.ir.json"'},
            )
        zbytes = build_session_zip_bundle(sess, media_root=hub.db.media_store.media_root)
        return Response(
            zbytes,
            media_type="application/zip",
            headers={"Content-Disposition": f'attachment; filename="{quote(safe_stem)}_bundle.zip"'},
        )

    @router.post("/migrate")
    def migrate_session(req: MigrationRequest) -> dict[str, Any]:
        try:
            res = hub.migrate_session(req)
            return res.model_dump()
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @router.get("/migrations")
    def list_migration_history() -> list[dict[str, Any]]:
        return hub.db.list_migrations()

    # -----------------------------------------------------------------
    # Pillar 3: Local Memories
    # -----------------------------------------------------------------
    @router.get("/memories")
    def list_memories(vendor: Vendor | None = None) -> list[dict[str, Any]]:
        return [m.model_dump() for m in hub.list_all_memories(vendor)]

    @router.post("/memories")
    def save_memory(body: SaveMemoryBody) -> dict[str, Any]:
        try:
            item = hub.save_memory(body.vendor, body.file_path, body.content)
            return item.model_dump()
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @router.delete("/memories")
    def delete_memory(vendor: Vendor, file_path: str) -> dict[str, Any]:
        ok = hub.delete_memory(vendor, file_path)
        if not ok:
            raise HTTPException(status_code=400, detail="无法删除该记忆文件")
        return {"ok": True}

    # -----------------------------------------------------------------
    # Pillar 4: Skills, Plugins & MCP Servers
    # -----------------------------------------------------------------
    @router.get("/skills")
    def list_skills(vendor: Vendor | None = None) -> list[dict[str, Any]]:
        return [s.model_dump() for s in hub.list_all_skills(vendor)]

    @router.post("/skills")
    def save_or_distribute_skill(body: DistributeSkillBody) -> list[dict[str, Any]]:
        try:
            saved = hub.save_or_distribute_skill(
                body.name,
                body.content,
                body.target_vendors,
                scope=body.scope,
                project_path=body.project_path,
            )
            return [s.model_dump() for s in saved]
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @router.delete("/skills")
    def delete_skill(vendor: Vendor, skill_md_path: str) -> dict[str, Any]:
        ok = hub.delete_skill(vendor, skill_md_path)
        if not ok:
            raise HTTPException(status_code=400, detail="系统内置或受保护的 Skill 不可删除")
        return {"ok": True}

    @router.get("/plugins")
    def list_plugins(vendor: Vendor | None = None) -> list[dict[str, Any]]:
        return [p.model_dump() for p in hub.list_all_plugins(vendor)]

    @router.post("/plugins/toggle")
    def toggle_plugin(body: TogglePluginBody) -> dict[str, Any]:
        ok = hub.toggle_plugin(body.vendor, body.plugin_name, body.enabled)
        return {"ok": ok}

    @router.get("/mcp")
    def list_mcp_servers(vendor: Vendor | None = None) -> list[dict[str, Any]]:
        return [m.model_dump() for m in hub.list_all_mcp_servers(vendor)]

    @router.post("/mcp")
    def distribute_mcp(body: DistributeMcpBody) -> list[dict[str, Any]]:
        saved = hub.distribute_mcp_server(body.name, body.config, body.target_vendors)
        return [s.model_dump() for s in saved]

    @router.delete("/mcp")
    def delete_mcp(vendor: Vendor, name: str) -> dict[str, Any]:
        ok = hub.delete_mcp_server(vendor, name)
        if not ok:
            raise HTTPException(status_code=404, detail="未找到全局 MCP 配置项")
        return {"ok": True}

    # -----------------------------------------------------------------
    # Pillar 5: Personal Preferences & Global Instructions
    # -----------------------------------------------------------------
    @router.get("/preferences")
    def get_preferences() -> dict[str, Any]:
        return {k: v.model_dump() for k, v in hub.get_all_preferences().items()}

    @router.post("/preferences/{vendor}")
    def update_preferences(vendor: Vendor, body: UpdatePreferencesBody) -> dict[str, Any]:
        updated = hub.update_vendor_preferences(vendor, body.updates)
        return updated.model_dump()

    @router.post("/preferences-broadcast-instructions")
    def broadcast_instructions(body: BroadcastInstructionsBody) -> dict[str, Any]:
        res = hub.broadcast_global_instructions(body.content, body.target_vendors)
        return {k: v.model_dump() for k, v in res.items()}

    # -----------------------------------------------------------------
    # System Architecture, Schema Evolution Monitor & Cloud/Command Seams
    # -----------------------------------------------------------------
    @router.get("/system/status")
    def get_system_status() -> dict[str, Any]:
        return hub.get_system_status()

    @router.get("/system/schema-health")
    def get_schema_health() -> dict[str, Any]:
        return hub.get_schema_health()

    @router.post("/system/reload-tool-specs")
    def reload_tool_specs() -> dict[str, Any]:
        return hub.reload_tool_specs()

    @router.post("/system/path-mappings")
    def save_path_mappings(mappings: list[dict[str, str]]) -> list[dict[str, Any]]:
        return hub.db.save_path_mappings(mappings)

    @router.post("/command")
    def execute_command_bus(body: dict[str, Any]) -> Any:
        try:
            return hub.dispatch_command(
                str(body.get("action") or ""),
                body.get("payload") or {},
                origin=str(body.get("origin") or "rest_api"),
            )
        except PermissionError as exc:
            raise HTTPException(status_code=403, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    # -----------------------------------------------------------------
    # Logging, Live Tail & Sanitized Diagnostic Bundle Export
    # -----------------------------------------------------------------
    @router.get("/system/logs")
    def query_system_logs(
        level: str | None = Query(default=None),
        logger_prefix: str | None = Query(default=None),
        vendor: str | None = Query(default=None),
        q: str | None = Query(default=None),
        trace_id: str | None = Query(default=None),
        limit: int = Query(default=200, ge=1, le=1000),
        source: str = Query(default="memory", pattern="^(memory|file)$"),
    ) -> dict[str, Any]:
        entries = LOG_MANAGER.query_logs(
            level=level,
            logger_prefix=logger_prefix,
            vendor=vendor,
            search=q,
            trace_id=trace_id,
            limit=limit,
            source=source,
        )
        return {
            "stats": LOG_MANAGER.get_stats(),
            "entries": entries,
        }

    @router.post("/system/logs/level")
    def change_log_level(body: SetLogLevelBody) -> dict[str, Any]:
        try:
            new_lvl = LOG_MANAGER.set_level(body.level)
            return {"ok": True, "level": new_lvl, "stats": LOG_MANAGER.get_stats()}
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @router.post("/system/logs/clear")
    def clear_memory_logs() -> dict[str, Any]:
        LOG_MANAGER.ring_handler.clear()
        return {"ok": True, "stats": LOG_MANAGER.get_stats()}

    @router.post("/system/logs/client")
    def ingest_client_log(body: ClientLogBody) -> dict[str, Any]:
        lvl_map = {
            "DEBUG": logging.DEBUG,
            "INFO": logging.INFO,
            "WARNING": logging.WARNING,
            "WARN": logging.WARNING,
            "ERROR": logging.ERROR,
        }
        lvl = lvl_map.get(body.level.upper().strip(), logging.ERROR)
        log_event(
            _fe_logger,
            lvl,
            body.message[:2000],
            event=body.event[:120] or "frontend.log",
            context=body.context,
            stack_trace=body.stack[:8000],
        )
        return {"ok": True}

    @router.get("/system/logs/export")
    def export_diagnostic_bundle() -> Response:
        stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        zip_bytes = LOG_MANAGER.build_diagnostic_zip(
            extra_json_files={
                "system_status.json": hub.get_system_status(),
                "schema_health.json": hub.get_schema_health(),
                "recent_migrations.json": hub.db.list_migrations()[:50],
            }
        )
        return Response(
            zip_bytes,
            media_type="application/zip",
            headers={
                "Content-Disposition": f'attachment; filename="agenthub_diagnostics_{stamp}.zip"'
            },
        )

    return router
