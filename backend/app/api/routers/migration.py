"""Session export & strictly cross-vendor context migration routes."""

from __future__ import annotations

from urllib.parse import quote

from fastapi import APIRouter, Query
from fastapi.responses import PlainTextResponse, Response

from app.api.errors import DomainErrorRoute
from app.api.schemas import MigrationHistoryEntry
from app.application.audit import bind_origin
from app.application.exporter import build_session_zip_bundle, render_session_markdown
from app.application.hub import HubManager
from app.core.errors import NotFoundError
from app.models.ir import MigrationRequest, MigrationResult


def build_migration_router(hub: HubManager) -> APIRouter:
    router = APIRouter(route_class=DomainErrorRoute, tags=["migration"])

    @router.get("/sessions/{vendor}/{session_id}/export")
    def export_session(
        vendor: str,
        session_id: str,
        fmt: str = Query(default="md", pattern="^(md|json|zip)$"),
        include_thinking: bool = True,
        include_tools: bool = True,
    ) -> Response:
        sess = hub.get_session(vendor, session_id)
        if not sess:
            raise NotFoundError("Session not found")
        safe_stem = f"{vendor}_{session_id[:8]}"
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
        zbytes = build_session_zip_bundle(sess, media_root=hub.system.media_root)
        return Response(
            zbytes,
            media_type="application/zip",
            headers={"Content-Disposition": f'attachment; filename="{quote(safe_stem)}_bundle.zip"'},
        )

    @router.post("/migrate", response_model=MigrationResult)
    def migrate_session(req: MigrationRequest) -> MigrationResult:
        with bind_origin("rest_api"):
            return hub.migrate_session(req)

    @router.get("/migrations", response_model=list[MigrationHistoryEntry])
    def list_migration_history() -> list[MigrationHistoryEntry]:
        return [MigrationHistoryEntry.model_validate(item) for item in hub.migrations.history()]

    return router
