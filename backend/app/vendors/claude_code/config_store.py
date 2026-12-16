"""Claude Code shared configuration store (Memories, Skills, Commands, Plugins, MCP Servers, Preferences)."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from app.models.ir import (
    IRMcpServer,
    IRMemoryItem,
    IRPlugin,
    IRSkill,
    IRVendorPreferences,
)
from app.vendors.claude_code.core import decode_project_dir_hint
from app.vendors.common import atomic_write_bytes
from app.vendors.config_helpers import (
    delete_file_within,
    delete_skill_dir,
    iter_skill_dirs,
    memory_item_from_file,
    path_digest,
    read_json_dict,
    read_json_dict_for_update,
    resolve_skill_base,
    sanitize_skill_name,
    skill_from_dir,
    write_json_dict,
    write_skill,
    write_text_within,
)
from app.vendors.contract import VendorConfigStore
from app.vendors.ids import BuiltinVendor

_ID = "claude"


class ClaudeConfigStore(VendorConfigStore):
    vendor = BuiltinVendor.CLAUDE.value

    def __init__(self, home: Path, claude_json: Path) -> None:
        self.home = home
        self.claude_json = claude_json

    # --- Memories ---
    def list_memories(self) -> list[IRMemoryItem]:
        items: list[IRMemoryItem] = []
        global_md = self.home / "CLAUDE.md"
        if global_md.is_file():
            items.append(self._mem(global_md, scope="global", project_path=""))

        projects_dir = self.home / "projects"
        if projects_dir.is_dir():
            for pdir in sorted(projects_dir.iterdir()):
                mem_dir = pdir / "memory"
                if not mem_dir.is_dir():
                    continue
                proj_hint = decode_project_dir_hint(pdir.name)
                for md in sorted(mem_dir.glob("*.md")):
                    items.append(self._mem(md, scope="project", project_path=proj_hint))
        return items

    def _mem(self, path: Path, *, scope: str, project_path: str) -> IRMemoryItem:
        return memory_item_from_file(self.vendor, path, id_prefix=_ID, scope=scope, project_path=project_path)

    def save_memory(self, file_path: str, content: str) -> IRMemoryItem:
        target = write_text_within(self.home, file_path, content, what="Claude 记忆文件")
        scope = "global" if target.parent == self.home.resolve() else "project"
        proj = decode_project_dir_hint(target.parent.parent.name) if scope == "project" else ""
        return self._mem(target, scope=scope, project_path=proj)

    def delete_memory(self, file_path: str) -> bool:
        return delete_file_within(self.home, file_path)

    # --- Skills & slash commands ---
    def list_skills(self) -> list[IRSkill]:
        skills: list[IRSkill] = [
            skill_from_dir(self.vendor, sdir, smd, id_prefix=_ID, scope="global")
            for sdir, smd in iter_skill_dirs(self.home / "skills")
        ]

        cmds_dir = self.home / "commands"
        if cmds_dir.is_dir():
            for cmd in sorted(cmds_dir.glob("*.md")):
                txt = cmd.read_text(encoding="utf-8", errors="replace")
                skills.append(
                    IRSkill(
                        id=f"claude-cmd-{path_digest(cmd)}",
                        name=cmd.stem,
                        vendor=self.vendor,
                        scope="global_command",
                        description=txt.splitlines()[0][:100] if txt.strip() else "Slash command",
                        dir_path=str(cmds_dir),
                        skill_md_path=str(cmd),
                        content=txt,
                        writable=True,
                    )
                )
        return skills

    def save_skill(self, name: str, content: str, *, scope: str = "global", project_path: str = "") -> IRSkill:
        safe_name = sanitize_skill_name(name)
        base = resolve_skill_base(scope, project_path, global_dir=self.home / "skills", project_subdir=".claude/skills")
        sdir, smd = write_skill(base, safe_name, content)
        return skill_from_dir(self.vendor, sdir, smd, id_prefix=_ID, scope=scope)

    def delete_skill(self, skill_md_path: str) -> bool:
        if delete_skill_dir(skill_md_path, self.home / "skills"):
            return True
        return delete_file_within(self.home / "commands", skill_md_path)

    def list_plugins(self) -> list[IRPlugin]:
        plugins: list[IRPlugin] = []
        store_dir = self.home / "plugins" / "store"
        if store_dir.is_dir():
            for jf in sorted(store_dir.glob("*.json")):
                try:
                    data = json.loads(jf.read_text(encoding="utf-8", errors="replace"))
                    pname = data.get("name") or jf.stem
                    plugins.append(
                        IRPlugin(
                            id=f"claude-plugin-{jf.stem}",
                            name=pname,
                            vendor=BuiltinVendor.CLAUDE,
                            display_name=data.get("displayName") or pname,
                            version=str(data.get("version") or ""),
                            description=str(data.get("description") or "Claude Code Builtin/Store Plugin"),
                            enabled=data.get("enabled", True) is not False,
                            path=str(jf),
                        )
                    )
                except Exception:
                    continue
        return plugins

    def toggle_plugin(self, plugin_name: str, enabled: bool) -> bool:
        settings_p = self.home / "settings.json"
        data = read_json_dict_for_update(settings_p)
        ep = data.setdefault("enabledPlugins", {})
        if isinstance(ep, dict):
            ep[plugin_name] = enabled
            write_json_dict(settings_p, data)
            return True
        return False

    def list_mcp_servers(self) -> list[IRMcpServer]:
        servers: list[IRMcpServer] = []
        doc = read_json_dict(self.claude_json)
        if not doc:
            return servers

        def extract_map(mcp_map: Any, scope: str, prefix: str = "") -> None:
            if not isinstance(mcp_map, dict):
                return
            for name, cfg in mcp_map.items():
                if not isinstance(cfg, dict):
                    continue
                url = cfg.get("url")
                transport = cfg.get("type") or ("http" if url else "stdio")
                env_dict = cfg.get("env") if isinstance(cfg.get("env"), dict) else {}
                hdr_dict = cfg.get("headers") if isinstance(cfg.get("headers"), dict) else {}
                servers.append(
                    IRMcpServer(
                        id=f"claude-mcp-{scope}-{prefix}{name}",
                        name=name,
                        vendor=BuiltinVendor.CLAUDE,
                        scope=scope,
                        transport=str(transport),
                        command=cfg.get("command"),
                        args=[str(a) for a in (cfg.get("args") or [])] if isinstance(cfg.get("args"), list) else [],
                        url=url,
                        cwd=cfg.get("cwd"),
                        env_keys=sorted(env_dict.keys()),
                        header_keys=sorted(hdr_dict.keys()),
                        enabled=cfg.get("disabled") is not True,
                        source_path=str(self.claude_json),
                        raw_config={k: v for k, v in cfg.items() if k not in ("env", "headers")},
                    )
                )

        extract_map(doc.get("mcpServers"), "global")
        projects = doc.get("projects")
        if isinstance(projects, dict):
            for proj_path, pcfg in projects.items():
                if isinstance(pcfg, dict):
                    extract_map(pcfg.get("mcpServers"), f"project:{proj_path}", prefix=f"{proj_path}:")
        return servers

    def upsert_mcp_server(self, name: str, config: dict[str, Any]) -> IRMcpServer:
        doc = read_json_dict_for_update(self.claude_json)
        mcp = doc.setdefault("mcpServers", {})
        entry: dict[str, Any] = {}
        if config.get("url"):
            entry["type"] = config.get("transport") if config.get("transport") in ("http", "sse") else "http"
            entry["url"] = config["url"]
            if isinstance(config.get("headers"), dict) and config["headers"]:
                entry["headers"] = config["headers"]
        else:
            entry["command"] = config.get("command", "")
            if isinstance(config.get("args"), list):
                entry["args"] = config["args"]
            if config.get("cwd"):
                entry["cwd"] = config["cwd"]
            if isinstance(config.get("env"), dict) and config["env"]:
                entry["env"] = config["env"]
        mcp[name] = entry
        write_json_dict(self.claude_json, doc)
        return next(s for s in self.list_mcp_servers() if s.name == name and s.scope == "global")

    def delete_mcp_server(self, name: str) -> bool:
        if not self.claude_json.is_file():
            return False
        doc = read_json_dict_for_update(self.claude_json)
        mcp = doc.get("mcpServers")
        if isinstance(mcp, dict) and name in mcp:
            del mcp[name]
            write_json_dict(self.claude_json, doc)
            return True
        return False

    # --- Preferences ---
    def get_preferences(self) -> IRVendorPreferences:
        settings_p = self.home / "settings.json"
        data = read_json_dict(settings_p)
        instr_p = self.home / "CLAUDE.md"
        instr_txt = instr_p.read_text(encoding="utf-8", errors="replace") if instr_p.is_file() else ""
        return IRVendorPreferences(
            vendor=BuiltinVendor.CLAUDE,
            config_path=str(settings_p),
            instructions_path=str(instr_p),
            instructions_content=instr_txt,
            model=str(data.get("model") or ""),
            reasoning_effort=str(data.get("effortLevel") or ""),
            theme=str(data.get("theme") or ""),
            auto_compact=data.get("autoCompactEnabled") if isinstance(data.get("autoCompactEnabled"), bool) else None,
            approval_policy=str((data.get("permissions") or {}).get("defaultMode") or ""),
            raw_settings=data,
        )

    def update_preferences(self, updates: dict[str, Any]) -> IRVendorPreferences:
        settings_p = self.home / "settings.json"
        data = read_json_dict_for_update(settings_p)
        if "model" in updates and updates["model"] is not None:
            data["model"] = updates["model"]
        if "theme" in updates and updates["theme"] is not None:
            data["theme"] = updates["theme"]
        if "auto_compact" in updates and isinstance(updates["auto_compact"], bool):
            data["autoCompactEnabled"] = updates["auto_compact"]
        if "reasoning_effort" in updates and updates["reasoning_effort"] is not None:
            if updates["reasoning_effort"]:
                data["effortLevel"] = updates["reasoning_effort"]
            else:
                data.pop("effortLevel", None)
        write_json_dict(settings_p, data)

        if "instructions_content" in updates and isinstance(updates["instructions_content"], str):
            instr_p = self.home / "CLAUDE.md"
            atomic_write_bytes(instr_p, updates["instructions_content"].encode("utf-8"))

        return self.get_preferences()
