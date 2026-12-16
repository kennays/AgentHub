"""Health, vendor discovery, overview, SSE stream, session search/detail, recycle bin, jobs, and media routes."""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator

from fastapi import APIRouter, Query, Request
from fastapi.responses import FileResponse, StreamingResponse

from app.api.errors import DomainErrorRoute
from app.api.schemas import (
    HealthResponse,
    OverviewStatsResponse,
    PurgeStatsResponse,
    ReindexResponse,
)
from app.application.audit import bind_origin
from app.application.hub import HubManager
from app.application.jobs import JobInfo
from app.core.errors import InvalidRequestError, NotFoundError
from app.models.ir import IRSession, IRSessionSummary
from app.vendors.contract import VendorDescriptor


def build_sessions_router(hub: HubManager) -> APIRouter:
    router = APIRouter(route_class=DomainErrorRoute, tags=["sessions"])

    @router.get("/health", response_model=HealthResponse)
    def health_probe() -> HealthResponse:
        """Sub-millisecond liveness endpoint for desktop window shell & dev supervisor."""
        return HealthResponse()

    @router.get("/vendors", response_model=list[VendorDescriptor])
    def list_registered_vendors() -> list[VendorDescriptor]:
        """Dynamic self-description of every registered vendor plugin."""
        return hub.list_vendors()

    @router.get("/overview", response_model=OverviewStatsResponse)
    def get_overview() -> OverviewStatsResponse:
        return OverviewStatsResponse.model_validate(hub.get_overview_stats())

    @router.post("/reindex", response_model=ReindexResponse)
    def trigger_reindex(vendor: str | None = None, force: bool = False) -> ReindexResponse:
        with bind_origin("rest_api"):
            report = hub.reindex_report([vendor] if vendor else None, force=force)
        return ReindexResponse(
            ok=True,
            indexed=report.indexed,
            moved_to_recycle_bin=report.moved_to_recycle_bin,
            recycle_bin_count=hub.sessions.recycle_bin_count(),
        )

    @router.post("/jobs/reindex", response_model=JobInfo, status_code=202)
    def trigger_reindex_job(vendor: str | None = None, force: bool = False) -> JobInfo:
        """Non-blocking background reindex job (pushes `job.updated` & `index.completed` over SSE)."""
        if vendor:
            hub.registry.get(vendor)
        with bind_origin("rest_api"):
            return hub.submit_reindex_job([vendor] if vendor else None, force=force)

    @router.get("/jobs", response_model=list[JobInfo])
    def list_jobs() -> list[JobInfo]:
        return hub.jobs.list()

    @router.get("/jobs/{job_id}", response_model=JobInfo)
    def get_job_status(job_id: str) -> JobInfo:
        job = hub.jobs.get(job_id)
        if job is None:
            raise NotFoundError(f"Job not found: {job_id}")
        return job

    @router.get("/events/stream")
    async def stream_realtime_events(
        request: Request,
        max_events: int | None = Query(default=None, ge=1, le=500),
    ) -> StreamingResponse:
        """Server-Sent Events (SSE) stream pushing live session, recycle-bin, job, and config updates."""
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

    @router.get("/sessions", response_model=list[IRSessionSummary])
    def list_sessions(
        vendor: str | None = Query(default=None),
        project: str | None = Query(default=None),
        q: str | None = Query(default=None),
        include_subagents: bool = Query(default=False),
        scope: str = Query(default="active", pattern="^(active|recycle_bin|all)$"),
    ) -> list[IRSessionSummary]:
        return hub.search_sessions(
            vendor=vendor,
            project=project,
            search=q,
            include_subagents=include_subagents,
            scope=scope,
        )

    @router.get("/sessions/{vendor}/{session_id}", response_model=IRSession)
    def get_session_detail(vendor: str, session_id: str, refresh: bool = False) -> IRSession:
        sess = hub.get_session(vendor, session_id, refresh=refresh)
        if not sess:
            raise NotFoundError("Session not found")
        return sess

    @router.delete("/sessions/{vendor}/{session_id}", response_model=PurgeStatsResponse)
    def purge_session_snapshot(vendor: str, session_id: str) -> PurgeStatsResponse:
        with bind_origin("rest_api"):
            stats = hub.purge_session(vendor, session_id)
        if stats["purged_sessions"] == 0:
            raise NotFoundError("Session not found")
        return PurgeStatsResponse(
            ok=True,
            **stats,
            recycle_bin_count=hub.sessions.recycle_bin_count(),
        )

    @router.delete("/recycle-bin", response_model=PurgeStatsResponse)
    def empty_recycle_bin(vendor: str | None = None) -> PurgeStatsResponse:
        with bind_origin("rest_api"):
            stats = hub.empty_recycle_bin(vendor)
        return PurgeStatsResponse(
            ok=True,
            **stats,
            recycle_bin_count=hub.sessions.recycle_bin_count(),
        )

    @router.get("/media/{asset_id}")
    def serve_media_asset(asset_id: str) -> FileResponse:
        if not asset_id or any(c not in "0123456789abcdefABCDEF" for c in asset_id):
            raise InvalidRequestError("Invalid media asset id")
        fpath, mtype = hub.system.get_media_asset(asset_id.lower())
        return FileResponse(
            fpath,
            media_type=mtype,
            headers={"Cache-Control": "public, max-age=31536000, immutable"},
        )

    @router.get("/local-media")
    def serve_local_media(path: str) -> FileResponse:
        resolved = hub.system.resolve_local_media(path)
        return FileResponse(resolved)

    return router
