"""Antigravity shared configuration store (Memories, Rules, Skills, Plugins, MCP Servers, Preferences)."""

from __future__ import annotations

import hashlib
import json
import re
import shutil
from pathlib import Path
from typing import Any

from app.adapters.antigravity.core import ANTIGRAVITY_RULE_MAX_BYTES
from app.adapters.base import BaseVendorConfigStore
from app.adapters.common import atomic_write_bytes, epoch_to_iso
from app.models.ir import (
    IRMcpServer,
    IRMemoryItem,
    IRPlugin,
    IRSkill,
    IRVendorPreferences,
    Vendor,
)


class AntigravityConfigStore(BaseVendorConfigStore):
    vendor = Vendor.ANTIGRAVITY

    def __init__(self, gemini_home: Path, config_home: Path) -> None:
        self.gemini_home = gemini_home
        self.config_home = config_home

    # --- Pillar 3: Local Memories & Rules ---
    def list_memories(self) -> list[IRMemoryItem]:
        items: list[IRMemoryItem] = []
        gem_md = self.gemini_home / "GEMINI.md"
        if gem_md.is_file():
            items.append(self._mem_from_file(gem_md, scope="global"))
        rules_dir = self.config_home / "rules"
        if rules_dir.is_dir():
            for md in sorted(rules_dir.glob("*.md")):
                items.append(self._mem_from_file(md, scope="global"))
        return items

    def _mem_from_file(self, path: Path, *, scope: str, project_path: str = "") -> IRMemoryItem:
        st = path.stat()
        digest = hashlib.sha1(str(path).encode("utf-8")).hexdigest()[:12]
        return IRMemoryItem(
            id=f"agy-mem-{digest}",
            vendor=Vendor.ANTIGRAVITY,
            scope=scope,
            project_path=project_path,
            title=path.name,
            file_path=str(path),
            content=path.read_text(encoding="utf-8", errors="replace"),
            updated_at=epoch_to_iso(st.st_mtime),
            size_bytes=st.st_size,
            writable=True,
        )

    def save_memory(self, file_path: str, content: str) -> IRMemoryItem:
        target = Path(file_path).expanduser().resolve()
        allowed_root = self.gemini_home.resolve()
        if not str(target).lower().startswith(str(allowed_root).lower()):
            raise ValueError(f"安全限制：只允许写入 Antigravity 目录 {allowed_root} 下的记忆/规则文件")
        atomic_write_bytes(target, content.encode("utf-8"))
        return self._mem_from_file(target, scope="global")

    def delete_memory(self, file_path: str) -> bool:
        target = Path(file_path).expanduser().resolve()
        allowed_root = self.gemini_home.resolve()
        if not str(target).lower().startswith(str(allowed_root).lower()) or not target.is_file():
            return False
        target.unlink()
        return True

    # --- Pillar 4: Extensions (Skills, Plugins, MCP) ---
    def list_skills(self) -> list[IRSkill]:
        skills: list[IRSkill] = []
        skills_dir = self.config_home / "skills"
        if skills_dir.is_dir():
            for sdir in sorted(skills_dir.iterdir()):
                smd = sdir / "SKILL.md"
                if sdir.is_dir() and smd.is_file():
                    skills.append(self._parse_skill(sdir, smd, scope="global", writable=True))

        plugins_dir = self.config_home / "plugins"
        if plugins_dir.is_dir():
            for pdir in sorted(plugins_dir.iterdir()):
                pskills = pdir / "skills"
                if pskills.is_dir():
                    for sdir in sorted(pskills.iterdir()):
                        smd = sdir / "SKILL.md"
                        if sdir.is_dir() and smd.is_file():
                            skills.append(self._parse_skill(sdir, smd, scope=f"plugin:{pdir.name}", writable=True))
        return skills

    def _parse_skill(self, sdir: Path, smd: Path, *, scope: str, writable: bool) -> IRSkill:
        txt = smd.read_text(encoding="utf-8", errors="replace")
        desc = ""
        m = re.search(r"^description:\s*(.+)$", txt, flags=re.MULTILINE)
        if m:
            desc = m.group(1).strip().strip("\"'")
        others = [
            str(p.relative_to(sdir)).replace("\\", "/")
            for p in sdir.rglob("*")
            if p.is_file() and p.name != "SKILL.md" and ".git" not in p.parts
        ]
        digest = hashlib.sha1(str(smd).encode("utf-8")).hexdigest()[:12]
        return IRSkill(
            id=f"agy-skill-{digest}",
            name=sdir.name,
            vendor=Vendor.ANTIGRAVITY,
            scope=scope,
            description=desc,
            dir_path=str(sdir),
            skill_md_path=str(smd),
            content=txt,
            supporting_files=others[:30],
            writable=writable,
        )

    def save_skill(self, name: str, content: str, *, scope: str = "global", project_path: str = "") -> IRSkill:
        safe_name = re.sub(r"[^a-zA-Z0-9_-]", "-", name.strip()).strip("-")
        if not safe_name:
            raise ValueError("Skill 名称无效")
        normalized = self._ensure_antigravity_skill_frontmatter(safe_name, content)
        base = (Path(project_path) / ".agents" / "skills") if (scope == "project" and project_path) else (self.config_home / "skills")
        sdir = base / safe_name
        smd = sdir / "SKILL.md"
        atomic_write_bytes(smd, normalized.encode("utf-8"))
        return self._parse_skill(sdir, smd, scope=scope, writable=True)

    @staticmethod
    def _ensure_antigravity_skill_frontmatter(skill_name: str, content: str) -> str:
        stripped = content.lstrip()
        if stripped.startswith("---"):
            return content
        first_line = next((ln.strip("# ").strip() for ln in stripped.splitlines() if ln.strip()), skill_name)
        return f"---\nname: {skill_name}\ndescription: {first_line[:120]}\n---\n\n{content}"

    def delete_skill(self, skill_md_path: str) -> bool:
        target = Path(skill_md_path).expanduser().resolve()
        allowed = (self.config_home / "skills").resolve()
        if target.is_file() and target.name == "SKILL.md" and str(target).lower().startswith(str(allowed).lower()):
            shutil.rmtree(target.parent)
            return True
        return False

    def _read_config_json(self) -> dict[str, Any]:
        cfg_p = self.config_home / "config.json"
        if not cfg_p.is_file():
            return {}
        try:
            return json.loads(cfg_p.read_text(encoding="utf-8", errors="replace"))
        except Exception:
            return {}

    def _write_config_json(self, doc: dict[str, Any]) -> None:
        cfg_p = self.config_home / "config.json"
        atomic_write_bytes(cfg_p, (json.dumps(doc, indent=2, ensure_ascii=False) + "\n").encode("utf-8"))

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
                        vendor=Vendor.ANTIGRAVITY,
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
                    vendor=Vendor.ANTIGRAVITY,
                    display_name=pname,
                    description="Built-in / Managed Antigravity Plugin",
                    enabled=bool(enabled),
                    path=str(self.config_home / "config.json"),
                )
            )
        return plugins

    def toggle_plugin(self, plugin_name: str, enabled: bool) -> bool:
        doc = self._read_config_json()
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
                        vendor=Vendor.ANTIGRAVITY,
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
        doc: dict[str, Any] = {}
        if mcp_path.is_file() and mcp_path.stat().st_size > 0:
            try:
                doc = json.loads(mcp_path.read_text(encoding="utf-8", errors="replace"))
            except Exception:
                doc = {}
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
        atomic_write_bytes(mcp_path, (json.dumps(doc, indent=2, ensure_ascii=False) + "\n").encode("utf-8"))
        return next(s for s in self.list_mcp_servers() if s.name == name and s.scope == "global")

    def delete_mcp_server(self, name: str) -> bool:
        mcp_path = self.config_home / "mcp_config.json"
        if not mcp_path.is_file() or mcp_path.stat().st_size == 0:
            return False
        doc = json.loads(mcp_path.read_text(encoding="utf-8", errors="replace"))
        mcp_map = doc.get("mcpServers")
        if isinstance(mcp_map, dict) and name in mcp_map:
            del mcp_map[name]
            atomic_write_bytes(mcp_path, (json.dumps(doc, indent=2, ensure_ascii=False) + "\n").encode("utf-8"))
            return True
        return False

    # --- Pillar 5: Personal Preferences ---
    def get_preferences(self) -> IRVendorPreferences:
        doc = self._read_config_json()
        uset = doc.get("userSettings") if isinstance(doc.get("userSettings"), dict) else {}
        instr_p = self.gemini_home / "GEMINI.md"
        instr_txt = instr_p.read_text(encoding="utf-8", errors="replace") if instr_p.is_file() else ""
        sandbox_bool = uset.get("enableTerminalSandbox")
        return IRVendorPreferences(
            vendor=Vendor.ANTIGRAVITY,
            config_path=str(self.config_home / "config.json"),
            instructions_path=str(instr_p),
            instructions_content=instr_txt,
            sandbox_mode="enabled" if sandbox_bool is True else ("disabled" if sandbox_bool is False else ""),
            approval_policy=str(uset.get("autoExecutionPolicy") or uset.get("permissionPreset") or ""),
            raw_settings=uset,
        )

    def update_preferences(self, updates: dict[str, Any]) -> IRVendorPreferences:
        doc = self._read_config_json()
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
