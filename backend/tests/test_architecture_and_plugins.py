"""Architectural fitness tests: Zero-Touch FakeVendor Open-Closed Principle, AST Layering Rules, & TOML fidelity."""

from __future__ import annotations

import ast
import json
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from fastapi.testclient import TestClient

from app.api.security import TOKEN_HEADER
from app.core.fsutil import atomic_write_text
from app.main import create_app
from app.models.ir import (
    EventKind,
    IREvent,
    IRMcpServer,
    IRMemoryItem,
    IRPlugin,
    IRSession,
    IRSkill,
    IRVendorPreferences,
    MigrationRequest,
    Role,
)
from app.models.tool_ir import CanonicalEditHunk, CanonicalToolInput
from app.vendors.claude_code import ClaudeCodeAdapter
from app.vendors.codex import CodexAdapter
from app.vendors.codex.config_store import CodexConfigStore
from app.vendors.contract import (
    ConfigCategory,
    FsChange,
    SyncTask,
    VendorConfigStore,
    VendorDescriptor,
    VendorPlugin,
    WatchSpec,
)
from app.vendors.tool_codec import BaseVendorToolCodec
from app.vendors.tool_translator import (
    emit_target_tool_call,
    normalize_source_tool_call,
    register_tool_codec,
    unregister_tool_codec,
)

# ===========================================================================
# 1. Architectural Layering Fitness Function (AST Import Graph Guard)
# ===========================================================================

_CONCRETE_VENDOR_PACKAGES = frozenset(
    {
        "app.vendors.codex",
        "app.vendors.claude_code",
        "app.vendors.antigravity",
    }
)


def _imported_app_modules(py_file: Path) -> set[str]:
    tree = ast.parse(py_file.read_text(encoding="utf-8"), filename=str(py_file))
    found: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                if alias.name.startswith("app."):
                    found.add(alias.name)
        elif isinstance(node, ast.ImportFrom) and node.module and node.module.startswith("app."):
            found.add(node.module)
    return found


def _matches_prefix(mod: str, prefixes: tuple[str, ...]) -> bool:
    return any(mod == p or mod.startswith(p + ".") for p in prefixes)


def test_clean_architecture_layer_import_boundaries() -> None:
    """Enforce strict top-down dependency direction across `core`, `models`, `infra`, `application`, and `api`."""
    app_root = Path(__file__).resolve().parents[1] / "app"
    violations: list[str] = []

    for py_file in sorted(app_root.rglob("*.py")):
        rel = py_file.relative_to(app_root).as_posix()
        top_pkg = rel.split("/", 1)[0]
        imports = _imported_app_modules(py_file)

        for imp in sorted(imports):
            if top_pkg == "core":
                if not _matches_prefix(imp, ("app.core",)):
                    violations.append(f"{rel} (core) must not import {imp}")
            elif top_pkg == "models":
                if not _matches_prefix(imp, ("app.core", "app.models")):
                    violations.append(f"{rel} (models) must not import {imp}")
            elif top_pkg == "infra":
                if _matches_prefix(imp, ("app.application", "app.api", "app.cloud")):
                    violations.append(f"{rel} (infra) must not import higher layer {imp}")
                if _matches_prefix(imp, tuple(_CONCRETE_VENDOR_PACKAGES)) or imp == "app.vendors.builtin":
                    violations.append(f"{rel} (infra) must not know concrete vendor {imp}")
            elif top_pkg == "application":
                if _matches_prefix(imp, ("app.api",)):
                    violations.append(f"{rel} (application) must not import api layer {imp}")
                if _matches_prefix(imp, tuple(_CONCRETE_VENDOR_PACKAGES)):
                    violations.append(f"{rel} (application) must not import concrete vendor {imp}")
            elif top_pkg == "api":
                if _matches_prefix(imp, tuple(_CONCRETE_VENDOR_PACKAGES)):
                    violations.append(f"{rel} (api) must not import concrete vendor {imp}")

    assert violations == [], "Layering violations:\n" + "\n".join(violations)


# ===========================================================================
# 2. Zero-Touch 4th Vendor (`FakeWindsurf`) Open-Closed Acceptance Test
# ===========================================================================


class _FakeWindsurfCodec(BaseVendorToolCodec):
    vendor = "windsurf"

    def parse_to_canonical(
        self, canonical_kind: str, raw_name: str, inp: dict[str, Any], *, cwd: str = ""
    ) -> CanonicalToolInput:
        if canonical_kind == "Edit":
            return CanonicalToolInput(
                tool_kind="Edit",
                path=str(inp.get("target_file") or ""),
                hunks=[
                    CanonicalEditHunk(
                        old_string=str(inp.get("before") or ""),
                        new_string=str(inp.get("after") or ""),
                    )
                ],
            )
        return CanonicalToolInput(tool_kind=canonical_kind, extra_args=dict(inp))

    def emit_from_canonical(
        self, canonical: CanonicalToolInput, *, default_target_name: str
    ) -> tuple[str, dict[str, Any]]:
        if canonical.tool_kind == "Edit":
            h = canonical.hunks[0] if canonical.hunks else CanonicalEditHunk(old_string="", new_string="")
            return "windsurf_patch", {
                "target_file": canonical.path or "",
                "before": h.old_string,
                "after": h.new_string,
            }
        return default_target_name, dict(canonical.extra_args)


class _FakeWindsurfConfigStore(VendorConfigStore):
    vendor = "windsurf"

    def __init__(self, root: Path) -> None:
        self.root = root

    def list_memories(self) -> list[IRMemoryItem]:
        p = self.root / "WINDSURF.md"
        if not p.is_file():
            return []
        txt = p.read_text(encoding="utf-8")
        return [
            IRMemoryItem(
                id="ws-mem-global",
                vendor=self.vendor,
                scope="global",
                title="WINDSURF.md",
                file_path=str(p),
                content=txt,
                size_bytes=len(txt.encode("utf-8")),
            )
        ]

    def save_memory(self, file_path: str, content: str) -> IRMemoryItem:
        p = Path(file_path)
        atomic_write_text(p, content)
        return self.list_memories()[0]

    def delete_memory(self, file_path: str) -> bool:
        return False

    def list_skills(self) -> list[IRSkill]:
        return []

    def save_skill(self, name: str, content: str, *, scope: str = "global", project_path: str = "") -> IRSkill:
        p = self.root / "skills" / name / "SKILL.md"
        atomic_write_text(p, content)
        return IRSkill(
            id=f"ws-sk-{name}",
            name=name,
            vendor=self.vendor,
            scope=scope,
            dir_path=str(p.parent),
            skill_md_path=str(p),
            content=content,
        )

    def delete_skill(self, skill_md_path: str) -> bool:
        return False

    def list_plugins(self) -> list[IRPlugin]:
        return []

    def toggle_plugin(self, plugin_name: str, enabled: bool) -> bool:
        return True

    def list_mcp_servers(self) -> list[IRMcpServer]:
        return []

    def upsert_mcp_server(self, name: str, config: dict[str, Any]) -> IRMcpServer:
        return IRMcpServer(id=f"ws-mcp-{name}", name=name, vendor=self.vendor, command=config.get("command"))

    def delete_mcp_server(self, name: str) -> bool:
        return False

    def get_preferences(self) -> IRVendorPreferences:
        instr_p = self.root / "WINDSURF.md"
        return IRVendorPreferences(
            vendor=self.vendor,
            config_path=str(self.root / "settings.json"),
            instructions_path=str(instr_p),
            instructions_content=instr_p.read_text(encoding="utf-8") if instr_p.is_file() else "",
        )

    def update_preferences(self, updates: dict[str, Any]) -> IRVendorPreferences:
        if isinstance(updates.get("instructions_content"), str):
            atomic_write_text(self.root / "WINDSURF.md", updates["instructions_content"])
        return self.get_preferences()


@dataclass
class _PreparedWindsurf:
    target_id: str
    target_cwd: Path
    title: str
    records: list[dict[str, Any]]
    thinking_migrated: int = 0
    tools_translated: int = 0
    media_migrated: int = 0
    external_outputs_relocated: int = 0
    compaction_applied: bool = False
    warnings: list[str] = field(default_factory=list)


class _FakeWindsurfPlugin(VendorPlugin):
    descriptor = VendorDescriptor(
        id="windsurf",
        display_name="Codeium Windsurf",
        short_name="Windsurf",
        accent_color="#06b6d4",
        instructions_file="WINDSURF.md",
    )

    def __init__(self, home: Path) -> None:
        super().__init__()
        self.home = home
        self.home.mkdir(parents=True, exist_ok=True)
        (self.home / "chats").mkdir(exist_ok=True)
        self.config = _FakeWindsurfConfigStore(self.home)
        self.tool_codec = _FakeWindsurfCodec()

    def _chat_files(self) -> list[Path]:
        return sorted((self.home / "chats").glob("*.json"))

    def probe_session_fingerprints(self) -> dict[str, str]:
        return {f.stem: f"{f.stat().st_mtime_ns}:{f.stat().st_size}" for f in self._chat_files()}

    def load_session(self, session_id: str) -> IRSession | None:
        p = self.home / "chats" / f"{session_id}.json"
        if not p.is_file():
            return None
        doc = json.loads(p.read_text(encoding="utf-8"))
        events: list[IREvent] = []
        tool_cnt = 0
        msg_cnt = 0
        for idx, item in enumerate(doc.get("events", [])):
            if item["kind"] == "tool_call":
                tool_cnt += 1
                ckind, cinput = normalize_source_tool_call(
                    self.vendor, item["tool_name"], item["tool_input"], cwd=doc.get("cwd", "")
                )
                events.append(
                    IREvent(
                        index=idx,
                        kind=EventKind.TOOL_CALL,
                        role=Role.ASSISTANT,
                        tool_name=item["tool_name"],
                        canonical_tool=ckind,
                        tool_call_id=item["id"],
                        tool_input=item["tool_input"],
                        canonical_input=cinput,
                    )
                )
            elif item["kind"] == "tool_result":
                events.append(
                    IREvent(
                        index=idx,
                        kind=EventKind.TOOL_RESULT,
                        role=Role.TOOL,
                        tool_call_id=item["id"],
                        text=item["text"],
                    )
                )
            else:
                msg_cnt += 1
                events.append(
                    IREvent(
                        index=idx,
                        kind=EventKind.MESSAGE,
                        role=Role(item["role"]),
                        text=item["text"],
                    )
                )
        return IRSession(
            id=session_id,
            vendor=self.vendor,
            title=doc["title"],
            project_path=doc.get("cwd", ""),
            project_name="WindsurfProj",
            created_at="2026-12-14T10:00:00Z",
            updated_at="2026-12-14T10:05:00Z",
            event_count=len(events),
            message_count=msg_cnt,
            tool_call_count=tool_cnt,
            source_path=str(p),
            events=events,
        )

    def load_all_sessions(self) -> list[IRSession]:
        return [s for f in self._chat_files() if (s := self.load_session(f.stem)) is not None]

    def default_migration_home(self) -> Path:
        return self.home

    def _prepare_migration(self, source: IRSession, request: MigrationRequest, target_home: Path) -> _PreparedWindsurf:
        tid = f"ws-mig-{source.id[:8]}"
        records: list[dict[str, Any]] = []
        tools_translated = 0
        for ev in source.events:
            if ev.kind == EventKind.TOOL_CALL:
                tname, tinp, _ = emit_target_tool_call(
                    self.vendor,
                    ev.tool_name,
                    ev.tool_input,
                    canonical_input=ev.canonical_input,
                    source_vendor=source.vendor,
                    cwd=request.target_cwd or source.project_path,
                )
                tools_translated += 1
                records.append({"kind": "tool_call", "id": ev.tool_call_id or "c1", "tool_name": tname, "tool_input": tinp})
            elif ev.kind == EventKind.TOOL_RESULT:
                records.append({"kind": "tool_result", "id": ev.tool_call_id or "c1", "text": ev.text or ""})
            elif ev.kind == EventKind.MESSAGE:
                records.append({"kind": "message", "role": ev.role.value, "text": ev.text or ""})
        return _PreparedWindsurf(
            target_id=tid,
            target_cwd=Path(request.target_cwd or source.project_path or str(target_home)),
            title=request.custom_title or source.title,
            records=records,
            tools_translated=tools_translated,
        )

    def _write_primary(self, target_home: Path, prepared: _PreparedWindsurf, request: MigrationRequest) -> Path:
        out = target_home / "chats" / f"{prepared.target_id}.json"
        atomic_write_text(
            out,
            json.dumps(
                {"title": prepared.title, "cwd": str(prepared.target_cwd), "events": prepared.records},
                ensure_ascii=False,
            ),
        )
        return out

    def watch_specs(self) -> list[WatchSpec]:
        return [WatchSpec(self.home)]

    def _classify(self, change: FsChange, spec: WatchSpec) -> list[SyncTask]:
        if change.head == "chats" and change.name_low.endswith(".json"):
            return self._session_task(change.path.stem)
        if change.rel_low == "windsurf.md":
            return self._config_tasks(ConfigCategory.MEMORIES, ConfigCategory.PREFERENCES)
        return []

    def readable_roots(self) -> list[Path]:
        return [self.home]

    def resume_command(self, session_id: str, cwd: Path, title: str = "") -> str:
        return self.platform.cd_and_run(cwd, f"windsurf --resume {session_id}")

    def detected_paths(self) -> dict[str, str]:
        return {"windsurf_home": str(self.home)}


def test_zero_touch_fake_vendor_plugin_end_to_end(tmp_path: Path) -> None:
    """Acceptance test: a test-only 4th vendor plugin works end-to-end across REST, FTS5, migration, and watcher."""
    ws_home = tmp_path / ".windsurf"
    codex_home = tmp_path / ".codex"
    claude_home = tmp_path / ".claude"
    claude_json = tmp_path / ".claude.json"
    for d in (ws_home / "chats", codex_home, claude_home):
        d.mkdir(parents=True, exist_ok=True)
    claude_json.write_text("{}", encoding="utf-8")

    # Seed a native Windsurf conversation containing a `windsurf_patch` tool call
    (ws_home / "chats" / "ws-chat-001.json").write_text(
        json.dumps(
            {
                "title": "Windsurf Zero-Touch Plugin Demo",
                "cwd": "D:/Proj",
                "events": [
                    {"kind": "message", "role": "user", "text": "Refactor NebulaHyperdriveEngine in main.py"},
                    {
                        "kind": "tool_call",
                        "id": "call_ws_1",
                        "tool_name": "windsurf_patch",
                        "tool_input": {
                            "target_file": "D:/Proj/main.py",
                            "before": "old_speed = 1",
                            "after": "new_speed = 42",
                        },
                    },
                    {"kind": "tool_result", "id": "call_ws_1", "text": "patched ok"},
                    {"kind": "message", "role": "assistant", "text": "NebulaHyperdriveEngine updated cleanly."},
                ],
            }
        ),
        encoding="utf-8",
    )

    ws_plugin = _FakeWindsurfPlugin(ws_home)
    register_tool_codec(
        "windsurf",
        ws_plugin.tool_codec,
        tool_aliases={"Edit": ["windsurf_patch"]},
        target_names={"Edit": "windsurf_patch"},
    )
    try:
        app = create_app(
            tmp_path / "ocp_data" / "hub.sqlite",
            auto_index_on_startup=False,
            enable_realtime_watch=False,
            log_dir=tmp_path / "ocp_logs",
            plugins=[
                ws_plugin,
                CodexAdapter(codex_home=codex_home),
                ClaudeCodeAdapter(claude_home=claude_home, claude_json_path=claude_json),
            ],
        )
        client = TestClient(app, headers={TOKEN_HEADER: app.state.api_token})

        # 1. `/api/vendors` discovers `windsurf` dynamically
        vendors = client.get("/api/vendors").json()
        assert [v["id"] for v in vendors] == ["windsurf", "codex", "claude"]
        assert vendors[0]["accent_color"] == "#06b6d4"

        # 2. Background `/api/jobs/reindex` indexes `windsurf` & populates overview + FTS5
        job = client.post("/api/jobs/reindex").json()
        deadline = time.time() + 5.0
        while job["status"] not in ("succeeded", "failed") and time.time() < deadline:
            time.sleep(0.05)
            job = client.get(f"/api/jobs/{job['id']}").json()
        assert job["status"] == "succeeded"
        assert job["result"]["indexed"]["windsurf"] == 1

        ov = client.get("/api/overview").json()
        assert ov["sessions_by_vendor"]["windsurf"] == 1

        fts_hits = client.get("/api/sessions", params={"q": "NebulaHyperdriveEngine"}).json()
        assert len(fts_hits) == 1 and fts_hits[0]["vendor"] == "windsurf"

        # 3. Migrate `windsurf -> claude` (translates `windsurf_patch` -> Claude `Edit`)
        r_mig_claude = client.post(
            "/api/migrate",
            json={
                "source_vendor": "windsurf",
                "source_session_id": "ws-chat-001",
                "target_vendor": "claude",
                "target_cwd": str(tmp_path / "proj"),
            },
        )
        assert r_mig_claude.status_code == 200
        claude_res = r_mig_claude.json()
        assert claude_res["tool_calls_translated"] == 1

        # 4. Roundtrip `claude -> windsurf` (translates Claude `Edit` -> `windsurf_patch`)
        r_mig_ws = client.post(
            "/api/migrate",
            json={
                "source_vendor": "claude",
                "source_session_id": claude_res["target_session_id"],
                "target_vendor": "windsurf",
                "target_cwd": str(tmp_path / "proj"),
            },
        )
        assert r_mig_ws.status_code == 200
        ws_round = app.state.hub.get_session("windsurf", r_mig_ws.json()["target_session_id"], refresh=True)
        assert ws_round is not None
        tc = next(e for e in ws_round.events if e.kind == EventKind.TOOL_CALL)
        assert tc.tool_name == "windsurf_patch"
        assert isinstance(tc.tool_input, dict) and tc.tool_input["after"] == "new_speed = 42"

        # 5. Global instructions broadcast & real-time watcher work for `windsurf` automatically
        r_bc = client.post(
            "/api/preferences-broadcast-instructions",
            json={"content": "# Unified Team Rules\n", "target_vendors": ["windsurf"]},
        )
        assert r_bc.status_code == 200
        assert (ws_home / "WINDSURF.md").read_text(encoding="utf-8") == "# Unified Team Rules\n"

        events: list[dict[str, Any]] = []
        unsub = app.state.hub.event_broker.add_listener(events.append)
        app.state.hub.start_realtime_watcher(debounce_ms=60, max_wait_ms=300)
        try:
            (ws_home / "chats" / "ws-chat-002.json").write_text(
                json.dumps(
                    {
                        "title": "Live Watched Windsurf Chat",
                        "cwd": "D:/Proj",
                        "events": [{"kind": "message", "role": "user", "text": "Live watcher ping"}],
                    }
                ),
                encoding="utf-8",
            )
            w_deadline = time.time() + 4.0
            while time.time() < w_deadline:
                if any(
                    e["type"] == "session.upserted" and e["payload"].get("session_id") == "ws-chat-002"
                    for e in events
                ):
                    break
                time.sleep(0.06)
            assert any(
                e["type"] == "session.upserted" and e["payload"].get("session_id") == "ws-chat-002"
                for e in events
            )
        finally:
            unsub()
            app.state.hub.stop_realtime_watcher()
    finally:
        unregister_tool_codec("windsurf")


# ===========================================================================
# 3. Format-Preserving `tomlkit` Config Store Test
# ===========================================================================


def test_codex_config_store_preserves_toml_comments_and_custom_sections(tmp_path: Path) -> None:
    codex_home = tmp_path / ".codex"
    codex_home.mkdir()
    cfg_path = codex_home / "config.toml"
    initial_toml = (
        "# Important user header comment — must NOT be stripped!\n"
        'model = "o3"\n'
        'approval_policy = "on-request" # inline comment preserved\n'
        "\n"
        "# Custom experimental flags\n"
        "[experimental]\n"
        "fast_apply = true\n"
    )
    cfg_path.write_text(initial_toml, encoding="utf-8")

    store = CodexConfigStore(codex_home)
    store.update_preferences({"model": "gpt-5.4", "reasoning_effort": "high"})
    store.toggle_plugin("github@openai", True)
    store.upsert_mcp_server("context7", {"command": "npx", "args": ["-y", "@upstash/context7-mcp"]})

    resulting_toml = cfg_path.read_text(encoding="utf-8")
    assert "# Important user header comment — must NOT be stripped!" in resulting_toml
    assert "# inline comment preserved" in resulting_toml
    assert "# Custom experimental flags" in resulting_toml
    assert "fast_apply = true" in resulting_toml
    assert 'model = "gpt-5.4"' in resulting_toml
    assert 'model_reasoning_effort = "high"' in resulting_toml
    assert store.list_mcp_servers()[0].name == "context7"
