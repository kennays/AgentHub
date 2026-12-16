"""FastAPI `/api` router composition root uniting all domain routers."""

from __future__ import annotations

from fastapi import APIRouter

from app.api.errors import DomainErrorRoute
from app.api.routers.config import build_config_router
from app.api.routers.logs import build_logs_router
from app.api.routers.migration import build_migration_router
from app.api.routers.sessions import build_sessions_router
from app.api.routers.system import build_system_router
from app.application.hub import HubManager


def create_api_router(hub: HubManager) -> APIRouter:
    router = APIRouter(prefix="/api", route_class=DomainErrorRoute)
    router.include_router(build_sessions_router(hub))
    router.include_router(build_migration_router(hub))
    router.include_router(build_config_router(hub))
    router.include_router(build_system_router(hub))
    router.include_router(build_logs_router(hub))
    return router
