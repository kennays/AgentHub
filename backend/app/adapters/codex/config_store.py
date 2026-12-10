"""Codex shared configuration store (Memories, Skills, Plugins, MCP Servers, Preferences).

Shared between Codex CLI and Codex Desktop (`~/.codex/AGENTS.md`, `memories/`, `skills/`, `config.toml`).
"""

from __future__ import annotations

import hashlib
import json
import re
import shutil
import tomllib
from pathlib import Path
from typing import Any

import tomli_w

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


class CodexConfigStore(BaseVendorConfigStore):
    vendor = Vendor.CODEX

    def __init__(self, home: Path) -> None:
        self.home = home

    # --- Pillar 3: Local Memories ---
    def list_memories(self) -> list[IRMemoryItem]:
        items: list[IRMemoryItem] = []
        agents_md = self.home / "AGENTS.md"
        if agents_md.is_file():
            items.append(self._mem_from_file(agents_md, scope="global"))

        mem_dir = self.home / "memories"
        if mem_dir.is_dir():
            for md in sorted(mem_dir.glob("*.md")):
                items.append(self._mem_from_file(md, scope="global"))
            rs_dir = mem_dir / "rollout_summaries"
            if rs_dir.is_dir():
                for md in sorted(rs_dir.glob("*.md"), key=lambda p: p.stat().st_mtime, reverse=True):
                    items.append(self._mem_from_file(md, scope="rollout_summary"))
        return items

    def _mem_from_file(self, path: Path, *, scope: str) -> IRMemoryItem:
        st = path.stat()
        digest = hashlib.sha1(str(path).encode("utf-8")).hexdigest()[:12]
        return IRMemoryItem(
            id=f"codex-mem-{digest}",
            vendor=Vendor.CODEX,
            scope=scope,
            title=path.name,
            file_path=str(path),
            content=path.read_text(encoding="utf-8", errors="replace"),
            updated_at=epoch_to_iso(st.st_mtime),
            size_bytes=st.st_size,
            writable=True,
        )

    def save_memory(self, file_path: str, content: str) -> IRMemoryItem:
        target = Path(file_path).expanduser().resolve()
        allowed_root = self.home.resolve()
        if not str(target).lower().startswith(str(allowed_root).lower()):
            raise ValueError(f"安全限制：只允许写入 Codex 目录 {allowed_root} 下的记忆文件")
        atomic_write_bytes(target, content.encode("utf-8"))
        scope = "rollout_summary" if "rollout_summaries" in str(target) else "global"
        return self._mem_from_file(target, scope=scope)

    def delete_memory(self, file_path: str) -> bool:
        target = Path(file_path).expanduser().resolve()
        allowed_root = self.home.resolve()
        if not str(target).lower().startswith(str(allowed_root).lower()) or not target.is_file():
            return False
        target.unlink()
        return True

    # --- Pillar 4: Extensions (Skills, Plugins, MCP) ---
    def _read_config_toml(self) -> dict[str, Any]:
        cfg_p = self.home / "config.toml"
        if not cfg_p.is_file():
            return {}
        try:
            return tomllib.loads(cfg_p.read_text(encoding="utf-8", errors="replace"))
        except Exception:
            return {}

    def _write_config_toml(self, doc: dict[str, Any]) -> None:
        cfg_p = self.home / "config.toml"
        atomic_write_bytes(cfg_p, tomli_w.dumps(doc).encode("utf-8"))

    def list_skills(self) -> list[IRSkill]:
        skills: list[IRSkill] = []
        skills_root = self.home / "skills"
        if skills_root.is_dir():
            for sdir in sorted(skills_root.iterdir()):
                if not sdir.is_dir():
                    continue
                if sdir.name == ".system":
                    for sys_dir in sorted(sdir.iterdir()):
                        smd = sys_dir / "SKILL.md"
                        if sys_dir.is_dir() and smd.is_file():
                            skills.append(self._parse_skill(sys_dir, smd, scope="system", writable=False))
                else:
                    smd = sdir / "SKILL.md"
                    if smd.is_file():
                        skills.append(self._parse_skill(sdir, smd, scope="global", writable=True))

        mem_skills = self.home / "memories" / "skills"
        if mem_skills.is_dir():
            for sdir in sorted(mem_skills.iterdir()):
                smd = sdir / "SKILL.md"
                if sdir.is_dir() and smd.is_file():
                    skills.append(self._parse_skill(sdir, smd, scope="memory_derived", writable=True))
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
            if p.is_file() and p.name != "SKILL.md"
        ]
        digest = hashlib.sha1(str(smd).encode("utf-8")).hexdigest()[:12]
        return IRSkill(
            id=f"codex-skill-{digest}",
            name=sdir.name,
            vendor=Vendor.CODEX,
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
        base = (Path(project_path) / ".agents" / "skills") if (scope == "project" and project_path) else (self.home / "skills")
        sdir = base / safe_name
        smd = sdir / "SKILL.md"
        atomic_write_bytes(smd, content.encode("utf-8"))
        return self._parse_skill(sdir, smd, scope=scope, writable=True)

    def delete_skill(self, skill_md_path: str) -> bool:
        target = Path(skill_md_path).expanduser().resolve()
        if not target.is_file() or ".system" in target.parts:
            return False
        if target.name == "SKILL.md" and str(target).lower().startswith(str(self.home.resolve()).lower()):
            shutil.rmtree(target.parent)
            return True
        return False

    def list_plugins(self) -> list[IRPlugin]:
        doc = self._read_config_toml()
        plugins_tbl = doc.get("plugins")
        plugins: list[IRPlugin] = []
        if isinstance(plugins_tbl, dict):
            for pid, pcfg in sorted(plugins_tbl.items()):
                enabled = pcfg.get("enabled", True) if isinstance(pcfg, dict) else True
                name_part, _, mkt_part = pid.partition("@")
                plugins.append(
                    IRPlugin(
                        id=f"codex-plugin-{pid}",
                        name=pid,
                        vendor=Vendor.CODEX,
                        display_name=name_part,
                        description=f"Marketplace: {mkt_part}" if mkt_part else "Codex Plugin",
                        enabled=bool(enabled),
                        path=str(self.home / "config.toml"),
                    )
                )
        return plugins

    def toggle_plugin(self, plugin_name: str, enabled: bool) -> bool:
        doc = self._read_config_toml()
        plugins_tbl = doc.setdefault("plugins", {})
        if isinstance(plugins_tbl, dict):
            entry = plugins_tbl.setdefault(plugin_name, {})
            if isinstance(entry, dict):
                entry["enabled"] = bool(enabled)
                self._write_config_toml(doc)
                return True
        return False

    def list_mcp_servers(self) -> list[IRMcpServer]:
        doc = self._read_config_toml()
        mcp_tbl = doc.get("mcp_servers")
        servers: list[IRMcpServer] = []
        if isinstance(mcp_tbl, dict):
            for name, cfg in sorted(mcp_tbl.items()):
                if not isinstance(cfg, dict):
                    continue
                url = cfg.get("url")
                env_dict = cfg.get("env") if isinstance(cfg.get("env"), dict) else {}
                hdr_dict = cfg.get("http_headers") if isinstance(cfg.get("http_headers"), dict) else {}
                servers.append(
                    IRMcpServer(
                        id=f"codex-mcp-{name}",
                        name=name,
                        vendor=Vendor.CODEX,
                        scope="global",
                        transport="http" if url else "stdio",
                        command=cfg.get("command"),
                        args=[str(a) for a in (cfg.get("args") or [])] if isinstance(cfg.get("args"), list) else [],
                        url=url,
                        cwd=cfg.get("cwd"),
                        env_keys=sorted(env_dict.keys()),
                        header_keys=sorted(hdr_dict.keys()),
                        enabled=cfg.get("enabled", True) is not False,
                        source_path=str(self.home / "config.toml"),
                        raw_config={k: v for k, v in cfg.items() if k not in ("env", "http_headers")},
                    )
                )
        return servers

    def upsert_mcp_server(self, name: str, config: dict[str, Any]) -> IRMcpServer:
        doc = self._read_config_toml()
        mcp_tbl = doc.setdefault("mcp_servers", {})
        existing = mcp_tbl.get(name) if isinstance(mcp_tbl.get(name), dict) else {}
        entry: dict[str, Any] = dict(existing)
        if config.get("url"):
            entry.pop("command", None)
            entry.pop("args", None)
            entry["url"] = config["url"]
            if isinstance(config.get("headers"), dict) and config["headers"]:
                entry["http_headers"] = config["headers"]
        else:
            entry.pop("url", None)
            entry["command"] = config.get("command", "")
            if isinstance(config.get("args"), list):
                entry["args"] = config["args"]
            if config.get("cwd"):
                entry["cwd"] = config["cwd"]
            if isinstance(config.get("env"), dict) and config["env"]:
                entry["env"] = config["env"]
        mcp_tbl[name] = entry
        self._write_config_toml(doc)
        return next(s for s in self.list_mcp_servers() if s.name == name)

    def delete_mcp_server(self, name: str) -> bool:
        doc = self._read_config_toml()
        mcp_tbl = doc.get("mcp_servers")
        if isinstance(mcp_tbl, dict) and name in mcp_tbl:
            del mcp_tbl[name]
            self._write_config_toml(doc)
            return True
        return False

    # --- Pillar 5: Personal Preferences ---
    def get_preferences(self) -> IRVendorPreferences:
        doc = self._read_config_toml()
        desktop = doc.get("desktop") if isinstance(doc.get("desktop"), dict) else {}
        win = doc.get("windows") if isinstance(doc.get("windows"), dict) else {}
        instr_p = self.home / "AGENTS.md"
        instr_txt = instr_p.read_text(encoding="utf-8", errors="replace") if instr_p.is_file() else ""
        safe_raw = json.loads(json.dumps(doc, default=str))
        if isinstance(safe_raw.get("mcp_servers"), dict):
            for srv in safe_raw["mcp_servers"].values():
                if isinstance(srv, dict) and "env" in srv:
                    srv["env"] = {k: "***REDACTED***" for k in srv["env"]}
        return IRVendorPreferences(
            vendor=Vendor.CODEX,
            config_path=str(self.home / "config.toml"),
            instructions_path=str(instr_p),
            instructions_content=instr_txt,
            model=str(doc.get("model") or ""),
            reasoning_effort=str(doc.get("model_reasoning_effort") or ""),
            theme=str(desktop.get("appearanceTheme") or ""),
            sandbox_mode=str(win.get("sandbox") or doc.get("sandbox_mode") or ""),
            approval_policy=str(doc.get("approval_policy") or ""),
            raw_settings=safe_raw,
        )

    def update_preferences(self, updates: dict[str, Any]) -> IRVendorPreferences:
        doc = self._read_config_toml()
        if "model" in updates and updates["model"] is not None:
            if updates["model"]:
                doc["model"] = updates["model"]
            else:
                doc.pop("model", None)
        if "reasoning_effort" in updates and updates["reasoning_effort"] is not None:
            if updates["reasoning_effort"]:
                doc["model_reasoning_effort"] = updates["reasoning_effort"]
            else:
                doc.pop("model_reasoning_effort", None)
        if "theme" in updates and updates["theme"]:
            doc.setdefault("desktop", {})["appearanceTheme"] = updates["theme"]
        if "sandbox_mode" in updates and updates["sandbox_mode"]:
            doc.setdefault("windows", {})["sandbox"] = updates["sandbox_mode"]
        if "approval_policy" in updates and updates["approval_policy"]:
            doc["approval_policy"] = updates["approval_policy"]
        self._write_config_toml(doc)

        if "instructions_content" in updates and isinstance(updates["instructions_content"], str):
            instr_p = self.home / "AGENTS.md"
            atomic_write_bytes(instr_p, updates["instructions_content"].encode("utf-8"))

        return self.get_preferences()
