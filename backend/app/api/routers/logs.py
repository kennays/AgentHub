"""Structured logging query, runtime log-level switch, client telemetry ingest, and diagnostic ZIP export."""

from __future__ import annotations

import logging
from datetime import datetime

from fastapi import APIRouter, Query
from fastapi.responses import Response

from app.api.errors import DomainErrorRoute
from app.api.schemas import (
    ClientLogBody,
    LogClearResponse,
    LogLevelUpdateResponse,
    LogQueryResponse,
    LogStatsResponse,
    OkResponse,
    SetLogLevelBody,
)
from app.application.hub import HubManager
from app.core.errors import InvalidRequestError
from app.core.logging_system import LOG_MANAGER, get_logger, log_event

_fe_logger = get_logger("frontend")


def build_logs_router(hub: HubManager) -> APIRouter:
    router = APIRouter(route_class=DomainErrorRoute, tags=["logs"])

    @router.get("/system/logs", response_model=LogQueryResponse)
    def query_system_logs(
        level: str | None = Query(default=None),
        logger_prefix: str | None = Query(default=None),
        vendor: str | None = Query(default=None),
        q: str | None = Query(default=None),
        trace_id: str | None = Query(default=None),
        limit: int = Query(default=200, ge=1, le=1000),
        source: str = Query(default="memory", pattern="^(memory|file)$"),
    ) -> LogQueryResponse:
        entries = LOG_MANAGER.query_logs(
            level=level,
            logger_prefix=logger_prefix,
            vendor=vendor,
            search=q,
            trace_id=trace_id,
            limit=limit,
            source=source,
        )
        return LogQueryResponse.model_validate({"stats": LOG_MANAGER.get_stats(), "entries": entries})

    @router.post("/system/logs/level", response_model=LogLevelUpdateResponse)
    def change_log_level(body: SetLogLevelBody) -> LogLevelUpdateResponse:
        try:
            new_lvl = LOG_MANAGER.set_level(body.level)
        except ValueError as exc:
            raise InvalidRequestError(str(exc)) from exc
        return LogLevelUpdateResponse(
            ok=True,
            level=new_lvl,
            stats=LogStatsResponse.model_validate(LOG_MANAGER.get_stats()),
        )

    @router.post("/system/logs/clear", response_model=LogClearResponse)
    def clear_memory_logs() -> LogClearResponse:
        LOG_MANAGER.ring_handler.clear()
        return LogClearResponse(ok=True, stats=LogStatsResponse.model_validate(LOG_MANAGER.get_stats()))

    @router.post("/system/logs/client", response_model=OkResponse)
    def ingest_client_log(body: ClientLogBody) -> OkResponse:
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
        return OkResponse()

    @router.get("/system/logs/export")
    def export_diagnostic_bundle() -> Response:
        stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        zip_bytes = LOG_MANAGER.build_diagnostic_zip(
            extra_json_files={
                "system_status.json": hub.get_system_status(),
                "schema_health.json": hub.get_schema_health(),
                "recent_migrations.json": hub.migrations.history(50),
            }
        )
        return Response(
            zip_bytes,
            media_type="application/zip",
            headers={"Content-Disposition": f'attachment; filename="agenthub_diagnostics_{stamp}.zip"'},
        )

    return router
