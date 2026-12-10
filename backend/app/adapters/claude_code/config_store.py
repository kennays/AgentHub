"""Claude Code shared configuration store (Memories, Skills, Commands, Plugins, MCP Servers, Preferences)."""

from __future__ import annotations

import hashlib
import json
import re
import shutil
from pathlib import Path
from typing import Any

from app.adapters.base import BaseVendorConfigStore
from app.adapters.claude_code.core import decode_project_dir_hint
from app.adapters.common import atomic_write_bytes, epoch_to_iso
from app.models.ir import (
    IRMcpServer,
    IRMemoryItem,
    IRPlugin,
    IRSkill,
    IRVendorPreferences,
    Vendor,
)


class ClaudeConfigStore(BaseVendorConfigStore):
    vendor = Vendor.CLAUDE

    def __init__(self, home: Path, claude_json: Path) -> None:
        self.home = home
        self.claude_json = claude_json

    # --- Pillar 3: Local Memories ---
    def list_memories(self) -> list[IRMemoryItem]:
        items: list[IRMemoryItem] = []
        global_md = self.home / "CLAUDE.md"
        if global_md.is_file():
            items.append(self._memory_item_from_path(global_md, scope="global", project_path=""))

        projects_dir = self.home / "projects"
        if projects_dir.is_dir():
            for pdir in sorted(projects_dir.iterdir()):
                mem_dir = pdir / "memory"
                if not mem_dir.is_dir():
                    continue
                proj_hint = decode_project_dir_hint(pdir.name)
                for md in sorted(mem_dir.glob("*.md")):
                    items.append(self._memory_item_from_path(md, scope="project", project_path=proj_hint))
        return items

    def _memory_item_from_path(self, path: Path, *, scope: str, project_path: str) -> IRMemoryItem:
        stat = path.stat()
        content = path.read_text(encoding="utf-8", errors="replace")
        digest = hashlib.sha1(str(path).encode("utf-8")).hexdigest()[:12]
        return IRMemoryItem(
            id=f"claude-mem-{digest}",
            vendor=Vendor.CLAUDE,
            scope=scope,
            project_path=project_path,
            title=path.name,
            file_path=str(path),
            content=content,
            updated_at=epoch_to_iso(stat.st_mtime),
            size_bytes=stat.st_size,
            writable=True,
        )

    def save_memory(self, file_path: str, content: str) -> IRMemoryItem:
        target = Path(file_path).expanduser().resolve()
        allowed_root = self.home.resolve()
        if not str(target).lower().startswith(str(allowed_root).lower()):
            raise ValueError(f"安全限制：只允许写入 Claude 目录 {allowed_root} 下的记忆文件")
        atomic_write_bytes(target, content.encode("utf-8"))
        scope = "global" if target.parent == allowed_root else "project"
        proj = decode_project_dir_hint(target.parent.parent.name) if scope == "project" else ""
        return self._memory_item_from_path(target, scope=scope, project_path=proj)

    def delete_memory(self, file_path: str) -> bool:
        target = Path(file_path).expanduser().resolve()
        allowed_root = self.home.resolve()
        if not str(target).lower().startswith(str(allowed_root).lower()) or not target.is_file():
            return False
        target.unlink()
        return True

    # --- Pillar 4: Extensions (Skills, Plugins, MCP) ---
    def list_skills(self) -> list[IRSkill]:
        skills: list[IRSkill] = []
        skills_dir = self.home / "skills"
        if skills_dir.is_dir():
            for sdir in sorted(skills_dir.iterdir()):
                smd = sdir / "SKILL.md"
                if sdir.is_dir() and smd.is_file():
                    skills.append(self._parse_skill_dir(sdir, smd, scope="global"))

        cmds_dir = self.home / "commands"
        if cmds_dir.is_dir():
            for cmd in sorted(cmds_dir.glob("*.md")):
                txt = cmd.read_text(encoding="utf-8", errors="replace")
                digest = hashlib.sha1(str(cmd).encode("utf-8")).hexdigest()[:12]
                skills.append(
                    IRSkill(
                        id=f"claude-cmd-{digest}",
                        name=cmd.stem,
                        vendor=Vendor.CLAUDE,
                        scope="global_command",
                        description=txt.splitlines()[0][:100] if txt.strip() else "Slash command",
                        dir_path=str(cmds_dir),
                        skill_md_path=str(cmd),
                        content=txt,
                        writable=True,
                    )
                )
        return skills

    def _parse_skill_dir(self, sdir: Path, smd: Path, *, scope: str) -> IRSkill:
        txt = smd.read_text(encoding="utf-8", errors="replace")
        desc = ""
        m = re.search(r"^description:\s*(.+)$", txt, flags=re.MULTILINE)
        if m:
            desc = m.group(1).strip().strip("\"'")
        others = [
            str(p.relative_to(sdir)).replace("\\", "/")
            for p in sdir.rglob("*")
            if p.is_file() and p.name != "SKILL.md"
        ]
        digest = hashlib.sha1(str(smd).encode("utf-8")).hexdigest()[:12]
        return IRSkill(
            id=f"claude-skill-{digest}",
            name=sdir.name,
            vendor=Vendor.CLAUDE,
            scope=scope,
            description=desc,
            dir_path=str(sdir),
            skill_md_path=str(smd),
            content=txt,
            supporting_files=others[:30],
            writable=True,
        )

    def save_skill(self, name: str, content: str, *, scope: str = "global", project_path: str = "") -> IRSkill:
        safe_name = re.sub(r"[^a-zA-Z0-9_-]", "-", name.strip()).strip("-")
        if not safe_name:
            raise ValueError("Skill 名称无效")
        base = (Path(project_path) / ".claude" / "skills") if (scope == "project" and project_path) else (self.home / "skills")
        sdir = base / safe_name
        smd = sdir / "SKILL.md"
        atomic_write_bytes(smd, content.encode("utf-8"))
        return self._parse_skill_dir(sdir, smd, scope=scope)

    def delete_skill(self, skill_md_path: str) -> bool:
        target = Path(skill_md_path).expanduser().resolve()
        if not target.is_file():
            return False
        if target.name == "SKILL.md" and str(target.parent).lower().startswith(str((self.home / "skills").resolve()).lower()):
            shutil.rmtree(target.parent)
            return True
        if str(target).lower().startswith(str((self.home / "commands").resolve()).lower()):
            target.unlink()
            return True
        return False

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
                            vendor=Vendor.CLAUDE,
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
        data: dict[str, Any] = {}
        if settings_p.is_file():
            data = json.loads(settings_p.read_text(encoding="utf-8", errors="replace"))
        ep = data.setdefault("enabledPlugins", {})
        if isinstance(ep, dict):
            ep[plugin_name] = enabled
            atomic_write_bytes(settings_p, (json.dumps(data, indent=2, ensure_ascii=False) + "\n").encode("utf-8"))
            return True
        return False

    def list_mcp_servers(self) -> list[IRMcpServer]:
        servers: list[IRMcpServer] = []
        if not self.claude_json.is_file():
            return servers
        try:
            doc = json.loads(self.claude_json.read_text(encoding="utf-8", errors="replace"))
        except Exception:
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
                        vendor=Vendor.CLAUDE,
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
        doc: dict[str, Any] = {}
        if self.claude_json.is_file():
            doc = json.loads(self.claude_json.read_text(encoding="utf-8", errors="replace"))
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
        atomic_write_bytes(self.claude_json, (json.dumps(doc, indent=2, ensure_ascii=False) + "\n").encode("utf-8"))
        return next(s for s in self.list_mcp_servers() if s.name == name and s.scope == "global")

    def delete_mcp_server(self, name: str) -> bool:
        if not self.claude_json.is_file():
            return False
        doc = json.loads(self.claude_json.read_text(encoding="utf-8", errors="replace"))
        mcp = doc.get("mcpServers")
        if isinstance(mcp, dict) and name in mcp:
            del mcp[name]
            atomic_write_bytes(self.claude_json, (json.dumps(doc, indent=2, ensure_ascii=False) + "\n").encode("utf-8"))
            return True
        return False

    # --- Pillar 5: Personal Preferences ---
    def get_preferences(self) -> IRVendorPreferences:
        settings_p = self.home / "settings.json"
        data: dict[str, Any] = {}
        if settings_p.is_file():
            try:
                data = json.loads(settings_p.read_text(encoding="utf-8", errors="replace"))
            except Exception:
                data = {}
        instr_p = self.home / "CLAUDE.md"
        instr_txt = instr_p.read_text(encoding="utf-8", errors="replace") if instr_p.is_file() else ""
        return IRVendorPreferences(
            vendor=Vendor.CLAUDE,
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
        data: dict[str, Any] = {}
        if settings_p.is_file():
            try:
                data = json.loads(settings_p.read_text(encoding="utf-8", errors="replace"))
            except Exception:
                data = {}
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
        atomic_write_bytes(settings_p, (json.dumps(data, indent=2, ensure_ascii=False) + "\n").encode("utf-8"))

        if "instructions_content" in updates and isinstance(updates["instructions_content"], str):
            instr_p = self.home / "CLAUDE.md"
            atomic_write_bytes(instr_p, updates["instructions_content"].encode("utf-8"))

        return self.get_preferences()
