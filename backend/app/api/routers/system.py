"""System status, schema drift health, tool-spec reload, path mappings, and command bus routes."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter

from app.api.errors import DomainErrorRoute
from app.api.schemas import (
    CommandDispatchBody,
    OkResponse,
    PathMappingInput,
    PathMappingItem,
    SchemaHealthResponse,
    SystemStatusResponse,
)
from app.application.audit import bind_origin
from app.application.hub import HubManager


def build_system_router(hub: HubManager) -> APIRouter:
    router = APIRouter(route_class=DomainErrorRoute, tags=["system"])

    @router.get("/system/status", response_model=SystemStatusResponse)
    def get_system_status() -> SystemStatusResponse:
        return SystemStatusResponse.model_validate(hub.get_system_status())

    @router.get("/system/schema-health", response_model=SchemaHealthResponse)
    def get_schema_health() -> SchemaHealthResponse:
        return SchemaHealthResponse.model_validate(hub.get_schema_health())

    @router.post("/system/reload-tool-specs", response_model=OkResponse)
    def reload_tool_specs() -> OkResponse:
        with bind_origin("rest_api"):
            hub.reload_tool_specs()
        return OkResponse()

    @router.post("/system/path-mappings", response_model=list[PathMappingItem])
    def save_path_mappings(mappings: list[PathMappingInput]) -> list[PathMappingItem]:
        with bind_origin("rest_api"):
            saved = hub.system.save_path_mappings([m.model_dump() for m in mappings])
        return [PathMappingItem.model_validate(item) for item in saved]

    @router.post("/command")
    def execute_command_bus(body: CommandDispatchBody) -> Any:
        return hub.dispatch_command(body.action, body.payload, origin=body.origin or "rest_api")

    return router
