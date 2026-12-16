"""Memories, Skills, Plugins, MCP servers and Preferences across every registered vendor."""

from __future__ import annotations

import threading
from typing import Any

from app.application.mutation import MutationRecorder
from app.models.ir import IRMcpServer, IRMemoryItem, IRPlugin, IRSkill, IRVendorPreferences
from app.vendors.contract import ConfigCategory
from app.vendors.registry import VendorRegistry

_MEM = ConfigCategory.MEMORIES
_EXT = ConfigCategory.EXTENSIONS
_PREF = ConfigCategory.PREFERENCES


class ConfigAssetService:
    def __init__(self, registry: VendorRegistry, mutations: MutationRecorder) -> None:
        self._registry = registry
        self._mutations = mutations
        self._counts_lock = threading.Lock()
        self._counts_cache: dict[str, int] | None = None
        mutations.on_config_changed(self.invalidate_counts)

    # ------------------------------------------------------------------ derived counts (overview)

    def invalidate_counts(self) -> None:
        with self._counts_lock:
            self._counts_cache = None

    def asset_counts(self) -> dict[str, int]:
        with self._counts_lock:
            if self._counts_cache is not None:
                return dict(self._counts_cache)
        computed = {
            "memories_count": len(self.list_memories()),
            "skills_count": len(self.list_skills()),
            "plugins_count": len(self.list_plugins()),
            "mcp_count": len(self.list_mcp_servers()),
        }
        with self._counts_lock:
            self._counts_cache = computed
        return dict(computed)

    # ------------------------------------------------------------------ memories

    def list_memories(self, vendor: str | None = None) -> list[IRMemoryItem]:
        items = [m for p in self._registry.resolve_targets(vendor) for m in p.config.list_memories()]
        items.sort(key=lambda m: m.updated_at or "", reverse=True)
        return items

    def save_memory(self, vendor: str, file_path: str, content: str) -> IRMemoryItem:
        store = self._registry.get(vendor).config
        with self._mutations.run("memory.saved", vendors=[vendor], categories=[_MEM], paths=[file_path]) as m:
            item = store.save_memory(file_path, content)
            m.message = f"保存本地记忆文件: {item.file_path}"
            m.context.update({"file_path": item.file_path, "size_bytes": item.size_bytes})
        return item

    def delete_memory(self, vendor: str, file_path: str) -> bool:
        store = self._registry.get(vendor).config
        with self._mutations.run("memory.deleted", vendors=[vendor], categories=[_MEM], paths=[file_path]) as m:
            m.ok = store.delete_memory(file_path)
            m.message = f"删除本地记忆文件{'成功' if m.ok else '未生效'}: {file_path}"
            m.context["file_path"] = file_path
        return m.ok

    # ------------------------------------------------------------------ skills

    def list_skills(self, vendor: str | None = None) -> list[IRSkill]:
        return [s for p in self._registry.resolve_targets(vendor) for s in p.config.list_skills()]

    def distribute_skill(
        self,
        name: str,
        content: str,
        target_vendors: list[str],
        *,
        scope: str = "global",
        project_path: str = "",
    ) -> list[IRSkill]:
        targets = self._registry.require(target_vendors)
        with self._mutations.run("skill.distributed", vendors=targets, categories=[_EXT]) as m:
            saved = [
                self._registry.get(v).config.save_skill(name, content, scope=scope, project_path=project_path)
                for v in targets
            ]
            m.message = f"分发/保存 Skill '{name}' 至 {targets}"
            m.context.update({"name": name, "scope": scope})
        return saved

    def delete_skill(self, vendor: str, skill_md_path: str) -> bool:
        store = self._registry.get(vendor).config
        with self._mutations.run("skill.deleted", vendors=[vendor], categories=[_EXT], paths=[skill_md_path]) as m:
            m.ok = store.delete_skill(skill_md_path)
            m.message = f"删除 Skill {'成功' if m.ok else '被拒绝'}: {skill_md_path}"
            m.context["path"] = skill_md_path
        return m.ok

    # ------------------------------------------------------------------ plugins

    def list_plugins(self, vendor: str | None = None) -> list[IRPlugin]:
        return [pl for p in self._registry.resolve_targets(vendor) for pl in p.config.list_plugins()]

    def toggle_plugin(self, vendor: str, plugin_name: str, enabled: bool) -> bool:
        store = self._registry.get(vendor).config
        with self._mutations.run("plugin.toggled", vendors=[vendor], categories=[_EXT]) as m:
            m.ok = store.toggle_plugin(plugin_name, enabled)
            m.message = f"切换插件状态 {vendor}:{plugin_name} -> {'启用' if enabled else '禁用'}"
            m.context.update({"plugin": plugin_name, "enabled": enabled})
        return m.ok

    # ------------------------------------------------------------------ MCP servers

    def list_mcp_servers(self, vendor: str | None = None) -> list[IRMcpServer]:
        return [s for p in self._registry.resolve_targets(vendor) for s in p.config.list_mcp_servers()]

    def distribute_mcp_server(self, name: str, config: dict[str, Any], target_vendors: list[str]) -> list[IRMcpServer]:
        targets = self._registry.require(target_vendors)
        with self._mutations.run("mcp.distributed", vendors=targets, categories=[_EXT]) as m:
            saved = [self._registry.get(v).config.upsert_mcp_server(name, config) for v in targets]
            m.message = f"分发 MCP Server '{name}' 至 {targets}"
            # Never log the raw config: env / headers routinely carry secrets
            m.context.update({"name": name, "transport": "http" if config.get("url") else "stdio"})
        return saved

    def delete_mcp_server(self, vendor: str, name: str) -> bool:
        store = self._registry.get(vendor).config
        with self._mutations.run("mcp.deleted", vendors=[vendor], categories=[_EXT]) as m:
            m.ok = store.delete_mcp_server(name)
            m.message = f"移除 MCP Server {vendor}:{name} ({'成功' if m.ok else '未找到'})"
            m.context["name"] = name
        return m.ok

    # ------------------------------------------------------------------ preferences

    def get_all_preferences(self) -> dict[str, IRVendorPreferences]:
        return {p.vendor: p.config.get_preferences() for p in self._registry.plugins()}

    def update_preferences(self, vendor: str, updates: dict[str, Any]) -> IRVendorPreferences:
        store = self._registry.get(vendor).config
        touches_instructions = "instructions_content" in updates
        with self._mutations.run("preferences.updated", vendors=[vendor], categories=[_PREF, _MEM]) as m:
            res = store.update_preferences(updates)
            m.publish_categories = [_PREF, _MEM] if touches_instructions else [_PREF]
            m.message = f"更新 {vendor} 个人偏好配置"
            m.context["updated_fields"] = sorted(updates.keys())
        return res

    def broadcast_instructions(self, content: str, target_vendors: list[str]) -> dict[str, IRVendorPreferences]:
        targets = self._registry.require(target_vendors)
        with self._mutations.run("preferences.instructions_broadcast", vendors=targets, categories=[_PREF, _MEM]) as m:
            res = {v: self._registry.get(v).config.update_preferences({"instructions_content": content}) for v in targets}
            m.message = f"一键广播全局指令至 {targets} ({len(content)} 字符)"
            m.context["char_len"] = len(content)
        return res
