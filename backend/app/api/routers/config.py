"""Memories, Skills, Plugins, MCP servers, and Preferences routes."""

from __future__ import annotations

from fastapi import APIRouter

from app.api.errors import DomainErrorRoute
from app.api.schemas import (
    BroadcastInstructionsBody,
    DistributeMcpBody,
    DistributeSkillBody,
    OkResponse,
    SaveMemoryBody,
    TogglePluginBody,
    UpdatePreferencesBody,
)
from app.application.audit import bind_origin
from app.application.hub import HubManager
from app.core.errors import InvalidRequestError, NotFoundError
from app.models.ir import (
    IRMcpServer,
    IRMemoryItem,
    IRPlugin,
    IRSkill,
    IRVendorPreferences,
)


def build_config_router(hub: HubManager) -> APIRouter:
    router = APIRouter(route_class=DomainErrorRoute, tags=["config"])

    # --- Memories ---
    @router.get("/memories", response_model=list[IRMemoryItem])
    def list_memories(vendor: str | None = None) -> list[IRMemoryItem]:
        return hub.list_all_memories(vendor)

    @router.post("/memories", response_model=IRMemoryItem)
    def save_memory(body: SaveMemoryBody) -> IRMemoryItem:
        with bind_origin("rest_api"):
            return hub.save_memory(body.vendor, body.file_path, body.content)

    @router.delete("/memories", response_model=OkResponse)
    def delete_memory(vendor: str, file_path: str) -> OkResponse:
        with bind_origin("rest_api"):
            ok = hub.delete_memory(vendor, file_path)
        if not ok:
            raise InvalidRequestError("无法删除该记忆文件")
        return OkResponse()

    # --- Skills ---
    @router.get("/skills", response_model=list[IRSkill])
    def list_skills(vendor: str | None = None) -> list[IRSkill]:
        return hub.list_all_skills(vendor)

    @router.post("/skills", response_model=list[IRSkill])
    def save_or_distribute_skill(body: DistributeSkillBody) -> list[IRSkill]:
        with bind_origin("rest_api"):
            return hub.save_or_distribute_skill(
                body.name,
                body.content,
                body.target_vendors,
                scope=body.scope,
                project_path=body.project_path,
            )

    @router.delete("/skills", response_model=OkResponse)
    def delete_skill(vendor: str, skill_md_path: str) -> OkResponse:
        with bind_origin("rest_api"):
            ok = hub.delete_skill(vendor, skill_md_path)
        if not ok:
            raise InvalidRequestError("系统内置或受保护的 Skill 不可删除")
        return OkResponse()

    # --- Plugins ---
    @router.get("/plugins", response_model=list[IRPlugin])
    def list_plugins(vendor: str | None = None) -> list[IRPlugin]:
        return hub.list_all_plugins(vendor)

    @router.post("/plugins/toggle", response_model=OkResponse)
    def toggle_plugin(body: TogglePluginBody) -> OkResponse:
        with bind_origin("rest_api"):
            ok = hub.toggle_plugin(body.vendor, body.plugin_name, body.enabled)
        return OkResponse(ok=ok)

    # --- MCP Servers ---
    @router.get("/mcp", response_model=list[IRMcpServer])
    def list_mcp_servers(vendor: str | None = None) -> list[IRMcpServer]:
        return hub.list_all_mcp_servers(vendor)

    @router.post("/mcp", response_model=list[IRMcpServer])
    def distribute_mcp(body: DistributeMcpBody) -> list[IRMcpServer]:
        with bind_origin("rest_api"):
            return hub.distribute_mcp_server(body.name, body.config, body.target_vendors)

    @router.delete("/mcp", response_model=OkResponse)
    def delete_mcp(vendor: str, name: str) -> OkResponse:
        with bind_origin("rest_api"):
            ok = hub.delete_mcp_server(vendor, name)
        if not ok:
            raise NotFoundError("未找到全局 MCP 配置项")
        return OkResponse()

    # --- Preferences ---
    @router.get("/preferences", response_model=dict[str, IRVendorPreferences])
    def get_preferences() -> dict[str, IRVendorPreferences]:
        return hub.get_all_preferences()

    @router.post("/preferences/{vendor}", response_model=IRVendorPreferences)
    def update_preferences(vendor: str, body: UpdatePreferencesBody) -> IRVendorPreferences:
        with bind_origin("rest_api"):
            return hub.update_vendor_preferences(vendor, body.updates)

    @router.post("/preferences-broadcast-instructions", response_model=dict[str, IRVendorPreferences])
    def broadcast_instructions(body: BroadcastInstructionsBody) -> dict[str, IRVendorPreferences]:
        with bind_origin("rest_api"):
            return hub.broadcast_global_instructions(body.content, body.target_vendors)

    return router
