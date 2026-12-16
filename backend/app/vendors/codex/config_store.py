"""Codex shared configuration store (Memories, Skills, Plugins, MCP Servers, Preferences).

Shared between Codex CLI and Codex Desktop (`~/.codex/AGENTS.md`, `memories/`, `skills/`, `config.toml`).
`config.toml` is edited with `tomlkit`, so user comments, key order and formatting survive writes.
"""

from __future__ import annotations

import json
import tomllib
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

import tomlkit
from tomlkit.items import Table

from app.core.fsutil import atomic_write_bytes
from app.models.ir import (
    IRMcpServer,
    IRMemoryItem,
    IRPlugin,
    IRSkill,
    IRVendorPreferences,
)
from app.vendors.config_helpers import (
    delete_file_within,
    delete_skill_dir,
    iter_skill_dirs,
    memory_item_from_file,
    resolve_skill_base,
    sanitize_skill_name,
    skill_from_dir,
    write_skill,
    write_text_within,
)
from app.vendors.contract import VendorConfigStore
from app.vendors.ids import BuiltinVendor

_ID = "codex"


def _sub_table(container: Any, key: str) -> Any:
    """Return `container[key]` as a mutable TOML table, creating it if missing (tomlkit-safe)."""
    cur = container.get(key)
    if not isinstance(cur, dict):
        container[key] = tomlkit.table()
    return container[key]


class CodexConfigStore(VendorConfigStore):
    vendor = BuiltinVendor.CODEX.value

    def __init__(self, home: Path) -> None:
        self.home = home

    @property
    def config_path(self) -> Path:
        return self.home / "config.toml"

    # --- Memories ---
    def list_memories(self) -> list[IRMemoryItem]:
        items: list[IRMemoryItem] = []
        agents_md = self.home / "AGENTS.md"
        if agents_md.is_file():
            items.append(self._mem(agents_md, scope="global"))

        mem_dir = self.home / "memories"
        if mem_dir.is_dir():
            for md in sorted(mem_dir.glob("*.md")):
                items.append(self._mem(md, scope="global"))
            rs_dir = mem_dir / "rollout_summaries"
            if rs_dir.is_dir():
                for md in sorted(rs_dir.glob("*.md"), key=lambda p: p.stat().st_mtime, reverse=True):
                    items.append(self._mem(md, scope="rollout_summary"))
        return items

    def _mem(self, path: Path, *, scope: str) -> IRMemoryItem:
        return memory_item_from_file(self.vendor, path, id_prefix=_ID, scope=scope)

    def save_memory(self, file_path: str, content: str) -> IRMemoryItem:
        target = write_text_within(self.home, file_path, content, what="Codex 记忆文件")
        scope = "rollout_summary" if "rollout_summaries" in target.parts else "global"
        return self._mem(target, scope=scope)

    def delete_memory(self, file_path: str) -> bool:
        return delete_file_within(self.home, file_path)

    # --- config.toml access ---
    def _read_config_toml(self) -> dict[str, Any]:
        if not self.config_path.is_file():
            return {}
        try:
            return tomllib.loads(self.config_path.read_text(encoding="utf-8", errors="replace"))
        except (OSError, tomllib.TOMLDecodeError):
            return {}

    @contextmanager
    def _edit_config_toml(self) -> Iterator[tomlkit.TOMLDocument]:
        """Format-preserving read-modify-write of `config.toml`."""
        text = self.config_path.read_text(encoding="utf-8", errors="replace") if self.config_path.is_file() else ""
        doc = tomlkit.parse(text)
        yield doc
        atomic_write_bytes(self.config_path, tomlkit.dumps(doc).encode("utf-8"))

    # --- Skills ---
    def list_skills(self) -> list[IRSkill]:
        skills: list[IRSkill] = []
        skills_root = self.home / "skills"
        for sdir, smd in iter_skill_dirs(skills_root):
            skills.append(skill_from_dir(self.vendor, sdir, smd, id_prefix=_ID, scope="global"))
        for sdir, smd in iter_skill_dirs(skills_root / ".system"):
            skills.append(skill_from_dir(self.vendor, sdir, smd, id_prefix=_ID, scope="system", writable=False))
        for sdir, smd in iter_skill_dirs(self.home / "memories" / "skills"):
            skills.append(skill_from_dir(self.vendor, sdir, smd, id_prefix=_ID, scope="memory_derived"))
        return skills

    def save_skill(self, name: str, content: str, *, scope: str = "global", project_path: str = "") -> IRSkill:
        safe_name = sanitize_skill_name(name)
        base = resolve_skill_base(scope, project_path, global_dir=self.home / "skills", project_subdir=".agents/skills")
        sdir, smd = write_skill(base, safe_name, content)
        return skill_from_dir(self.vendor, sdir, smd, id_prefix=_ID, scope=scope)

    def delete_skill(self, skill_md_path: str) -> bool:
        if ".system" in Path(skill_md_path).parts:
            return False
        return delete_skill_dir(skill_md_path, self.home)

    # --- Plugins ---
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
                        vendor=self.vendor,
                        display_name=name_part,
                        description=f"Marketplace: {mkt_part}" if mkt_part else "Codex Plugin",
                        enabled=bool(enabled),
                        path=str(self.config_path),
                    )
                )
        return plugins

    def toggle_plugin(self, plugin_name: str, enabled: bool) -> bool:
        with self._edit_config_toml() as doc:
            entry = _sub_table(_sub_table(doc, "plugins"), plugin_name)
            entry["enabled"] = bool(enabled)
        return True

    # --- MCP servers ---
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
                        vendor=self.vendor,
                        scope="global",
                        transport="http" if url else "stdio",
                        command=cfg.get("command"),
                        args=[str(a) for a in (cfg.get("args") or [])] if isinstance(cfg.get("args"), list) else [],
                        url=url,
                        cwd=cfg.get("cwd"),
                        env_keys=sorted(env_dict.keys()),
                        header_keys=sorted(hdr_dict.keys()),
                        enabled=cfg.get("enabled", True) is not False,
                        source_path=str(self.config_path),
                        raw_config={k: v for k, v in cfg.items() if k not in ("env", "http_headers")},
                    )
                )
        return servers

    def upsert_mcp_server(self, name: str, config: dict[str, Any]) -> IRMcpServer:
        with self._edit_config_toml() as doc:
            entry: Table = _sub_table(_sub_table(doc, "mcp_servers"), name)
            if config.get("url"):
                for k in ("command", "args"):
                    entry.pop(k, None)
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
        return next(s for s in self.list_mcp_servers() if s.name == name)

    def delete_mcp_server(self, name: str) -> bool:
        if name not in (self._read_config_toml().get("mcp_servers") or {}):
            return False
        with self._edit_config_toml() as doc:
            del doc["mcp_servers"][name]
        return True

    # --- Preferences ---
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
            vendor=self.vendor,
            config_path=str(self.config_path),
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
        with self._edit_config_toml() as doc:
            for field, key in (("model", "model"), ("reasoning_effort", "model_reasoning_effort")):
                if field in updates and updates[field] is not None:
                    if updates[field]:
                        doc[key] = updates[field]
                    else:
                        doc.pop(key, None)
            if updates.get("theme"):
                _sub_table(doc, "desktop")["appearanceTheme"] = updates["theme"]
            if updates.get("sandbox_mode"):
                _sub_table(doc, "windows")["sandbox"] = updates["sandbox_mode"]
            if updates.get("approval_policy"):
                doc["approval_policy"] = updates["approval_policy"]

        if isinstance(updates.get("instructions_content"), str):
            atomic_write_bytes(self.home / "AGENTS.md", updates["instructions_content"].encode("utf-8"))

        return self.get_preferences()
