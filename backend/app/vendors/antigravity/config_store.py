"""Antigravity shared configuration store (Memories, Rules, Skills, Plugins, MCP Servers, Preferences)."""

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
from app.vendors.antigravity.core import ANTIGRAVITY_RULE_MAX_BYTES
from app.vendors.common import atomic_write_bytes
from app.vendors.config_helpers import (
    delete_file_within,
    delete_skill_dir,
    iter_skill_dirs,
    memory_item_from_file,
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

_ID = "agy"


class AntigravityConfigStore(VendorConfigStore):
    vendor = BuiltinVendor.ANTIGRAVITY.value

    def __init__(self, gemini_home: Path, config_home: Path) -> None:
        self.gemini_home = gemini_home
        self.config_home = config_home

    # --- Memories & Rules ---
    def list_memories(self) -> list[IRMemoryItem]:
        items: list[IRMemoryItem] = []
        gem_md = self.gemini_home / "GEMINI.md"
        if gem_md.is_file():
            items.append(self._mem(gem_md))
        rules_dir = self.config_home / "rules"
        if rules_dir.is_dir():
            for md in sorted(rules_dir.glob("*.md")):
                items.append(self._mem(md))
        return items

    def _mem(self, path: Path, *, scope: str = "global") -> IRMemoryItem:
        return memory_item_from_file(self.vendor, path, id_prefix=_ID, scope=scope)

    def save_memory(self, file_path: str, content: str) -> IRMemoryItem:
        target = write_text_within(self.gemini_home, file_path, content, what="Antigravity 记忆/规则文件")
        return self._mem(target)

    def delete_memory(self, file_path: str) -> bool:
        return delete_file_within(self.gemini_home, file_path)

    # --- Skills ---
    def list_skills(self) -> list[IRSkill]:
        skills: list[IRSkill] = [
            skill_from_dir(self.vendor, sdir, smd, id_prefix=_ID, scope="global")
            for sdir, smd in iter_skill_dirs(self.config_home / "skills")
        ]
        plugins_dir = self.config_home / "plugins"
        if plugins_dir.is_dir():
            for pdir in sorted(plugins_dir.iterdir()):
                for sdir, smd in iter_skill_dirs(pdir / "skills"):
                    skills.append(skill_from_dir(self.vendor, sdir, smd, id_prefix=_ID, scope=f"plugin:{pdir.name}"))
        return skills

    def save_skill(self, name: str, content: str, *, scope: str = "global", project_path: str = "") -> IRSkill:
        safe_name = sanitize_skill_name(name)
        normalized = self._ensure_antigravity_skill_frontmatter(safe_name, content)
        base = resolve_skill_base(
            scope, project_path, global_dir=self.config_home / "skills", project_subdir=".agents/skills"
        )
        sdir, smd = write_skill(base, safe_name, normalized)
        return skill_from_dir(self.vendor, sdir, smd, id_prefix=_ID, scope=scope)

    @staticmethod
    def _ensure_antigravity_skill_frontmatter(skill_name: str, content: str) -> str:
        stripped = content.lstrip()
        if stripped.startswith("---"):
            return content
        first_line = next((ln.strip("# ").strip() for ln in stripped.splitlines() if ln.strip()), skill_name)
        return f"---\nname: {skill_name}\ndescription: {first_line[:120]}\n---\n\n{content}"

    def delete_skill(self, skill_md_path: str) -> bool:
        return delete_skill_dir(skill_md_path, self.config_home / "skills")

    def _read_config_json(self) -> dict[str, Any]:
        return read_json_dict(self.config_home / "config.json")

    def _read_config_json_for_update(self) -> dict[str, Any]:
        return read_json_dict_for_update(self.config_home / "config.json")

    def _write_config_json(self, doc: dict[str, Any]) -> None:
        write_json_dict(self.config_home / "config.json", doc)

    def list_plugins(self) -> list[IRPlugin]:
        cfg_doc = self._read_config_json()
        plugins_state = cfg_doc.get("plugins") if isinstance(cfg_doc.get("plugins"), dict) else {}
        plugins: list[IRPlugin] = []
        plugins_dir = self.config_home / "plugins"
        seen: set[str] = set()
        if plugins_dir.is_dir():
            for pdir in sorted(plugins_dir.iterdir()):
                if not pdir.is_dir():
                    continue
                seen.add(pdir.name)
                pjson = pdir / "plugin.json"
                meta: dict[str, Any] = {}
                if pjson.is_file():
                    try:
                        meta = json.loads(pjson.read_text(encoding="utf-8", errors="replace"))
                    except Exception:
                        meta = {}
                st_entry = plugins_state.get(pdir.name)
                enabled = st_entry.get("enabled", True) if isinstance(st_entry, dict) else (st_entry is not False)
                caps = [sub for sub in ("skills", "rules", "sidecars", "agents") if (pdir / sub).exists()]
                if (pdir / "mcp_config.json").is_file():
                    caps.append("mcp")
                plugins.append(
                    IRPlugin(
                        id=f"agy-plugin-{pdir.name}",
                        name=pdir.name,
                        vendor=BuiltinVendor.ANTIGRAVITY,
                        display_name=str(meta.get("displayName") or pdir.name),
                        version=str(meta.get("version") or ""),
                        description=str(meta.get("description") or ""),
                        enabled=bool(enabled),
                        path=str(pdir),
                        capabilities=caps,
                    )
                )
        for pname, st_entry in sorted(plugins_state.items()):
            if pname in seen:
                continue
            enabled = st_entry.get("enabled", True) if isinstance(st_entry, dict) else (st_entry is not False)
            plugins.append(
                IRPlugin(
                    id=f"agy-plugin-{pname}",
                    name=pname,
                    vendor=BuiltinVendor.ANTIGRAVITY,
                    display_name=pname,
                    description="Built-in / Managed Antigravity Plugin",
                    enabled=bool(enabled),
                    path=str(self.config_home / "config.json"),
                )
            )
        return plugins

    def toggle_plugin(self, plugin_name: str, enabled: bool) -> bool:
        doc = self._read_config_json_for_update()
        p_map = doc.setdefault("plugins", {})
        if isinstance(p_map, dict):
            cur = p_map.get(plugin_name)
            if isinstance(cur, dict):
                cur["enabled"] = bool(enabled)
            else:
                p_map[plugin_name] = {"enabled": bool(enabled)}
            self._write_config_json(doc)
            return True
        return False

    def list_mcp_servers(self) -> list[IRMcpServer]:
        servers: list[IRMcpServer] = []
        candidates: list[tuple[Path, str]] = [(self.config_home / "mcp_config.json", "global")]
        plugins_dir = self.config_home / "plugins"
        if plugins_dir.is_dir():
            for pdir in sorted(plugins_dir.iterdir()):
                pmcp = pdir / "mcp_config.json"
                if pmcp.is_file():
                    candidates.append((pmcp, f"plugin:{pdir.name}"))

        for mcp_path, scope in candidates:
            if not mcp_path.is_file() or mcp_path.stat().st_size == 0:
                continue
            try:
                doc = json.loads(mcp_path.read_text(encoding="utf-8", errors="replace"))
            except Exception:
                continue
            mcp_map = doc.get("mcpServers") if isinstance(doc.get("mcpServers"), dict) else {}
            for name, cfg in sorted(mcp_map.items()):
                if not isinstance(cfg, dict):
                    continue
                url = cfg.get("url")
                env_dict = cfg.get("env") if isinstance(cfg.get("env"), dict) else {}
                hdr_dict = cfg.get("headers") if isinstance(cfg.get("headers"), dict) else {}
                servers.append(
                    IRMcpServer(
                        id=f"agy-mcp-{scope}-{name}",
                        name=name,
                        vendor=BuiltinVendor.ANTIGRAVITY,
                        scope=scope,
                        transport="http" if url else "stdio",
                        command=cfg.get("command"),
                        args=[str(a) for a in (cfg.get("args") or [])] if isinstance(cfg.get("args"), list) else [],
                        url=url,
                        cwd=cfg.get("cwd"),
                        env_keys=sorted(env_dict.keys()),
                        header_keys=sorted(hdr_dict.keys()),
                        enabled=cfg.get("disabled") is not True,
                        source_path=str(mcp_path),
                        raw_config={k: v for k, v in cfg.items() if k not in ("env", "headers")},
                    )
                )
        return servers

    def upsert_mcp_server(self, name: str, config: dict[str, Any]) -> IRMcpServer:
        mcp_path = self.config_home / "mcp_config.json"
        doc = read_json_dict_for_update(mcp_path) if mcp_path.is_file() and mcp_path.stat().st_size > 0 else {}
        mcp_map = doc.setdefault("mcpServers", {})
        entry: dict[str, Any] = {}
        if config.get("url"):
            entry["url"] = config["url"]
            if isinstance(config.get("headers"), dict) and config["headers"]:
                entry["headers"] = config["headers"]
        else:
            entry["command"] = config.get("command", "")
            if isinstance(config.get("args"), list):
                entry["args"] = config["args"]
            if config.get("cwd"):
                entry["cwd"] = str(Path(config["cwd"]).expanduser().resolve())
            if isinstance(config.get("env"), dict) and config["env"]:
                entry["env"] = config["env"]
        if config.get("disabled") is True:
            entry["disabled"] = True
        mcp_map[name] = entry
        write_json_dict(mcp_path, doc)
        return next(s for s in self.list_mcp_servers() if s.name == name and s.scope == "global")

    def delete_mcp_server(self, name: str) -> bool:
        mcp_path = self.config_home / "mcp_config.json"
        if not mcp_path.is_file() or mcp_path.stat().st_size == 0:
            return False
        doc = read_json_dict_for_update(mcp_path)
        mcp_map = doc.get("mcpServers")
        if isinstance(mcp_map, dict) and name in mcp_map:
            del mcp_map[name]
            write_json_dict(mcp_path, doc)
            return True
        return False

    # --- Preferences ---
    def get_preferences(self) -> IRVendorPreferences:
        doc = self._read_config_json()
        uset = doc.get("userSettings") if isinstance(doc.get("userSettings"), dict) else {}
        instr_p = self.gemini_home / "GEMINI.md"
        instr_txt = instr_p.read_text(encoding="utf-8", errors="replace") if instr_p.is_file() else ""
        sandbox_bool = uset.get("enableTerminalSandbox")
        return IRVendorPreferences(
            vendor=BuiltinVendor.ANTIGRAVITY,
            config_path=str(self.config_home / "config.json"),
            instructions_path=str(instr_p),
            instructions_content=instr_txt,
            sandbox_mode="enabled" if sandbox_bool is True else ("disabled" if sandbox_bool is False else ""),
            approval_policy=str(uset.get("autoExecutionPolicy") or uset.get("permissionPreset") or ""),
            raw_settings=uset,
        )

    def update_preferences(self, updates: dict[str, Any]) -> IRVendorPreferences:
        doc = self._read_config_json_for_update()
        uset = doc.setdefault("userSettings", {})
        if "sandbox_mode" in updates and updates["sandbox_mode"] in ("enabled", "disabled", True, False):
            uset["enableTerminalSandbox"] = updates["sandbox_mode"] in ("enabled", True)
        if "approval_policy" in updates and updates["approval_policy"]:
            uset["autoExecutionPolicy"] = updates["approval_policy"]
        if "font_size" in updates and isinstance(updates["font_size"], (int, float)):
            uset["fontSize"] = updates["font_size"]
        self._write_config_json(doc)

        if "instructions_content" in updates and isinstance(updates["instructions_content"], str):
            raw_bytes = updates["instructions_content"].encode("utf-8")
            instr_p = self.gemini_home / "GEMINI.md"
            if len(raw_bytes) <= ANTIGRAVITY_RULE_MAX_BYTES:
                atomic_write_bytes(instr_p, raw_bytes)
            else:
                text = updates["instructions_content"]
                atomic_write_bytes(instr_p, text[:10000].encode("utf-8"))
                part2 = self.config_home / "rules" / "agenthub-global-overflow.md"
                overflow = "---\ntrigger: always_on\n---\n\n" + text[10000:]
                atomic_write_bytes(part2, overflow.encode("utf-8"))

        return self.get_preferences()
