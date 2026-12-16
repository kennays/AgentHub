"""End-to-end verification against live read-only local data + sandboxed 6-way cross-vendor migrations."""

from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest

from app.application.exporter import build_session_zip_bundle, render_session_markdown
from app.application.hub import HubManager
from app.models.ir import EventKind, MigrationRequest
from app.vendors.antigravity import AntigravityAdapter
from app.vendors.claude_code import ClaudeCodeAdapter
from app.vendors.codex import CodexAdapter
from app.vendors.ids import BuiltinVendor


def test_live_readonly_discovery_and_fts5_index(tmp_path: Path) -> None:
    hub = HubManager(tmp_path / "hub.sqlite")
    counts = hub.reindex_all()
    print("\nIndexed real sessions:", counts)

    # All 3 vendors exist on this machine and must yield >0 sessions
    assert counts["codex"] >= 20, f"Expected Codex SQLite+JSONL dual-source to recover >=20 threads, got {counts['codex']}"
    assert counts["claude"] >= 10, f"Expected >=10 Claude sessions, got {counts['claude']}"
    assert counts["antigravity"] >= 20, f"Expected >=20 Antigravity sessions, got {counts['antigravity']}"

    # Verify thinking blocks were actually extracted with non-empty text!
    all_summaries = hub.search_sessions(include_subagents=True)
    sessions_with_thinking = [s for s in all_summaries if s.thinking_count > 0]
    assert len(sessions_with_thinking) >= 10

    sample = hub.get_session(sessions_with_thinking[0].vendor, sessions_with_thinking[0].id)
    assert sample is not None
    think_events = [e for e in sample.events if e.kind == EventKind.THINKING and e.text]
    assert len(think_events) > 0, "Thinking text must be preserved, not empty!"

    # Verify Pillar 3, 4, 5 read-only discovery on live machine
    memories = hub.list_all_memories()
    skills = hub.list_all_skills()
    plugins = hub.list_all_plugins()
    mcps = hub.list_all_mcp_servers()
    prefs = hub.get_all_preferences()

    print(
        f"Discovered: memories={len(memories)}, skills={len(skills)}, "
        f"plugins={len(plugins)}, mcps={len(mcps)}, prefs={list(prefs.keys())}"
    )
    assert len(memories) >= 15
    assert len(skills) >= 5
    assert len(plugins) >= 3
    assert len(mcps) >= 2
    assert set(prefs.keys()) == {"codex", "claude", "antigravity"}


def test_same_vendor_migration_is_strictly_rejected(tmp_path: Path) -> None:
    hub = HubManager(tmp_path / "hub.sqlite")
    for v in (BuiltinVendor.CODEX, BuiltinVendor.CLAUDE, BuiltinVendor.ANTIGRAVITY):
        with pytest.raises(ValueError, match="禁止同厂商迁移"):
            hub.migrate_session(
                MigrationRequest(
                    source_vendor=v,
                    source_session_id="dummy-id",
                    target_vendor=v,
                ),
                target_home_override=tmp_path / "never",
            )


def test_all_6_cross_vendor_migrations_and_roundtrip_parse(tmp_path: Path) -> None:
    hub = HubManager(tmp_path / "hub.sqlite")
    hub.reindex_all()

    # Pick one rich real session (with tool calls or thinking) per vendor
    picked: dict[str, str] = {}
    for v in (BuiltinVendor.CODEX, BuiltinVendor.CLAUDE, BuiltinVendor.ANTIGRAVITY):
        candidates = hub.search_sessions(vendor=v.value, include_subagents=False)
        rich = [c for c in candidates if c.message_count >= 2 and (c.tool_call_count > 0 or c.thinking_count > 0)]
        picked[v] = (rich[0] if rich else candidates[0]).id

    pairs = [
        (BuiltinVendor.CLAUDE, BuiltinVendor.CODEX),
        (BuiltinVendor.CLAUDE, BuiltinVendor.ANTIGRAVITY),
        (BuiltinVendor.CODEX, BuiltinVendor.CLAUDE),
        (BuiltinVendor.CODEX, BuiltinVendor.ANTIGRAVITY),
        (BuiltinVendor.ANTIGRAVITY, BuiltinVendor.CLAUDE),
        (BuiltinVendor.ANTIGRAVITY, BuiltinVendor.CODEX),
    ]

    for src_v, dst_v in pairs:
        sandbox_dir = tmp_path / f"mig_{src_v.value}_to_{dst_v.value}"
        sandbox_dir.mkdir(parents=True, exist_ok=True)
        target_cwd = tmp_path / "demo_workspace"
        target_cwd.mkdir(exist_ok=True)

        res = hub.migrate_session(
            MigrationRequest(
                source_vendor=src_v,
                source_session_id=picked[src_v],
                target_vendor=dst_v,
                target_cwd=str(target_cwd),
                preserve_thinking=True,
                translate_tools=True,
            ),
            target_home_override=sandbox_dir,
        )
        print(
            f"  [{src_v.value} -> {dst_v.value}] events={res.events_migrated}, "
            f"thinking={res.thinking_blocks_migrated}, tools_translated={res.tool_calls_translated} "
            f"path={Path(res.target_path).name}"
        )
        assert Path(res.target_path).is_file()
        assert res.events_migrated > 0

        # Re-parse migrated artifact using a sandboxed target adapter to prove structural validity!
        if dst_v == BuiltinVendor.CLAUDE:
            re_adapter = ClaudeCodeAdapter(claude_home=sandbox_dir)
            re_loaded = re_adapter.load_session(res.target_session_id)
            assert re_loaded is not None and (re_loaded.message_count > 0 or re_loaded.compaction_count > 0)
        elif dst_v == BuiltinVendor.CODEX:
            re_adapter_x = CodexAdapter(codex_home=sandbox_dir)
            re_loaded = re_adapter_x.load_session(res.target_session_id)
            assert re_loaded is not None and (re_loaded.message_count > 0 or re_loaded.compaction_count > 0)
        elif dst_v == BuiltinVendor.ANTIGRAVITY:
            # Verify generated SQLite DB integrity check & Antigravity 2.39.0 user_version=1 initialization!
            conn = sqlite3.connect(res.target_path)
            assert conn.execute("PRAGMA integrity_check").fetchone() == ("ok",)
            assert conn.execute("PRAGMA user_version").fetchone() == (1,)
            assert conn.execute("PRAGMA page_size").fetchone() == (32768,)
            step_cnt = conn.execute("SELECT COUNT(*) FROM steps").fetchone()[0]
            conn.close()
            assert step_cnt > 0
            # Verify AntigravityAdapter reads back migrated session cleanly
            fake_gem_home = tmp_path / f"gem_{src_v.value}"
            (fake_gem_home / "antigravity").mkdir(parents=True, exist_ok=True)
            res2 = hub.migrate_session(
                MigrationRequest(
                    source_vendor=src_v,
                    source_session_id=picked[src_v],
                    target_vendor=dst_v,
                    target_cwd=str(target_cwd),
                ),
                target_home_override=fake_gem_home / "antigravity",
            )
            re_adapter_a = AntigravityAdapter(gemini_home=fake_gem_home)
            re_loaded = re_adapter_a.load_session(res2.target_session_id)
            assert re_loaded is not None and (re_loaded.message_count > 0 or re_loaded.compaction_count > 0)

    # Also verify Markdown & ZIP exporter
    sample_sess = hub.get_session(BuiltinVendor.ANTIGRAVITY, picked[BuiltinVendor.ANTIGRAVITY])
    assert sample_sess is not None
    md = render_session_markdown(sample_sess)
    assert sample_sess.title in md
    zip_bytes = build_session_zip_bundle(sample_sess)
    assert len(zip_bytes) > 200


def test_vendor_upgrade_forward_compatibility_and_architecture_seams(tmp_path: Path) -> None:
    """Verify future vendor schema additions (new blocks/fields), macOS adapter, and Cloud/Mobile Command Bus gates."""
    import json

    from fastapi.testclient import TestClient

    from app.core.schema_tolerant import DRIFT_REGISTRY
    from app.infra.platform import MacOSPlatform
    from app.main import create_app

    DRIFT_REGISTRY.clear()

    # 1. Simulate Claude Code future version with unknown block type & unknown tool_use fields
    claude_dir = tmp_path / "claude_future"
    proj_dir = claude_dir / "projects" / "D--FutureProj"
    proj_dir.mkdir(parents=True)
    future_claude_jsonl = proj_dir / "11111111-2222-4333-8444-555555555555.jsonl"
    future_records = [
        {
            "type": "user",
            "uuid": "u1",
            "parentUuid": None,
            "sessionId": "11111111-2222-4333-8444-555555555555",
            "cwd": "D:/FutureProj",
            "timestamp": "2026-12-10T01:00:00Z",
            "futureTopField": {"beta": True},
            "message": {"role": "user", "content": "Test future vendor blocks"},
        },
        {
            "type": "assistant",
            "uuid": "a1",
            "parentUuid": "u1",
            "sessionId": "11111111-2222-4333-8444-555555555555",
            "cwd": "D:/FutureProj",
            "timestamp": "2026-12-10T01:00:05Z",
            "message": {
                "role": "assistant",
                "model": "claude-future-5",
                "content": [
                    {"type": "future_artifact_v3", "title": "New 2027 Interactive Canvas", "widgetId": "w99"},
                    {
                        "type": "tool_use",
                        "id": "toolu_fut_1",
                        "name": "brand_new_vendor_tool_2027",
                        "input": {"foo": "bar"},
                        "newVendorField2027": "preserved",
                    },
                    {"type": "text", "text": "Completed with new blocks."},
                ],
            },
        },
    ]
    future_claude_jsonl.write_text(
        "\n".join(json.dumps(r) for r in future_records) + "\n", encoding="utf-8"
    )

    c_adapter = ClaudeCodeAdapter(claude_home=claude_dir, platform_adapter=MacOSPlatform())
    parsed = c_adapter.load_session("11111111-2222-4333-8444-555555555555")
    assert parsed is not None
    assert parsed.extension_count == 1
    ext_ev = next(e for e in parsed.events if e.kind == EventKind.EXTENSION)
    assert "New 2027 Interactive Canvas" in (ext_ev.text or "")
    assert ext_ev.extra_fields["raw_block"]["widgetId"] == "w99"

    tc_ev = next(e for e in parsed.events if e.kind == EventKind.TOOL_CALL)
    assert tc_ev.extra_fields.get("newVendorField2027") == "preserved"

    drifts = DRIFT_REGISTRY.list_notices(vendor="claude")
    drift_kinds = {d["kind"] for d in drifts}
    assert "unknown_block_type" in drift_kinds
    assert "unknown_fields" in drift_kinds
    assert "unmapped_tool_name" in drift_kinds

    # 2. Verify macOS OSPlatform + plugin resume_command build POSIX shell commands
    mac_codex = CodexAdapter(codex_home=tmp_path / "mac_codex", platform_adapter=MacOSPlatform())
    mac_cmd = mac_codex.resume_command("abc-123", Path("/Users/dev/my proj"))
    assert mac_cmd == "cd '/Users/dev/my proj' && codex resume abc-123"

    # 3. Verify Remote Mobile Command Bus entitlement gate via FastAPI
    app = create_app(tmp_path / "gate.sqlite", auto_index_on_startup=False)
    client = TestClient(app, headers={"X-AgentHub-Token": app.state.api_token})
    resp_blocked = client.post(
        "/api/command",
        json={"action": "session.reindex", "payload": {}, "origin": "remote_mobile"},
    )
    assert resp_blocked.status_code == 403
    assert "REMOTE_MOBILE_DISPATCH" in resp_blocked.json()["detail"]

    st_resp = client.get("/api/system/status")
    assert st_resp.status_code == 200
    assert len(st_resp.json()["python_executable"]) > 0


def test_desktop_gui_sqlite_catalog_and_search_registration(tmp_path: Path) -> None:
    """Verify migrated conversations register into Codex Desktop, Antigravity Desktop, and Claude Desktop catalog DBs."""
    import json
    import uuid

    from app.models.ir import IREvent, IRSession, Role

    synthetic_agy = IRSession(
        id="99999999-8888-4777-8666-555555555555",
        vendor=BuiltinVendor.ANTIGRAVITY,
        title="Desktop GUI Visibility Verification",
        project_path="",
        created_at="2026-12-10T03:00:00Z",
        updated_at="2026-12-10T03:05:00Z",
        events=[
            IREvent(kind=EventKind.MESSAGE, role=Role.USER, text="为什么迁移后桌面端看不到会话？"),
            IREvent(kind=EventKind.THINKING, role=Role.ASSISTANT, text="检查桌面端 SQLite catalog 与 projection 表。"),
            IREvent(kind=EventKind.MESSAGE, role=Role.ASSISTANT, text="因为需要同时注册本地 SQLite 索引表。"),
        ],
    )

    # 1. Codex Desktop 3-SQLite sandbox verification
    codex_sandbox = tmp_path / "codex_desktop_home"
    (codex_sandbox / "sqlite").mkdir(parents=True)

    c1 = sqlite3.connect(str(codex_sandbox / "state_5.sqlite"))
    c1.executescript(
        """
        CREATE TABLE threads (
            id TEXT PRIMARY KEY, rollout_path TEXT NOT NULL, created_at INTEGER NOT NULL,
            updated_at INTEGER NOT NULL, source TEXT NOT NULL, model_provider TEXT NOT NULL,
            cwd TEXT NOT NULL, title TEXT NOT NULL, sandbox_policy TEXT NOT NULL,
            approval_mode TEXT NOT NULL, tokens_used INTEGER NOT NULL DEFAULT 0,
            first_user_message TEXT NOT NULL DEFAULT '', name TEXT,
            created_at_ms INTEGER, updated_at_ms INTEGER, recency_at INTEGER, recency_at_ms INTEGER,
            thread_source TEXT, preview TEXT, history_mode TEXT, project_id TEXT,
            originator TEXT, cli_version TEXT, model TEXT, creator_user_id TEXT, creator_account_id TEXT
        );
        CREATE TABLE project_roots (project_id TEXT NOT NULL, path TEXT NOT NULL);
        INSERT INTO threads (id, rollout_path, created_at, updated_at, source, model_provider, cwd, title, sandbox_policy, approval_mode, cli_version, model, creator_user_id, creator_account_id)
        VALUES ('019d0000-0000-7000-8000-000000000001', 'x', 1, 1, 'vscode', 'openai', 'C:\\', 'seed', '{}', 'never', '0.174.0-alpha.17', 'gpt-5.4', 'user-test123', 'acct-test456');
        """
    )
    c1.commit()
    c1.close()

    c2 = sqlite3.connect(str(codex_sandbox / "sqlite" / "codex.db"))
    c2.executescript(
        """
        CREATE TABLE local_thread_catalog (
            host_id TEXT NOT NULL, thread_id TEXT NOT NULL, display_title TEXT NOT NULL,
            source_created_at REAL, source_updated_at REAL NOT NULL, cwd TEXT,
            source_kind TEXT, model_provider TEXT, git_branch TEXT,
            observation_sequence INTEGER NOT NULL, missing_candidate INTEGER NOT NULL DEFAULT 0,
            thread_source TEXT, source_recency_at REAL, pending_observed_title INTEGER NOT NULL DEFAULT 0,
            project_id TEXT, PRIMARY KEY (host_id, thread_id)
        );
        CREATE TABLE local_thread_catalog_sync_state (
            host_id TEXT PRIMARY KEY, watermark_updated_at REAL, observation_sequence INTEGER NOT NULL
        );
        INSERT INTO local_thread_catalog_sync_state VALUES ('local', 0.0, 10);
        CREATE TABLE local_thread_catalog_metadata (id INTEGER PRIMARY KEY CHECK (id = 1), catalog_revision INTEGER NOT NULL);
        INSERT INTO local_thread_catalog_metadata VALUES (1, 5);
        """
    )
    c2.commit()
    c2.close()

    c3 = sqlite3.connect(str(codex_sandbox / "thread_history_1.sqlite"))
    c3.executescript(
        """
        CREATE TABLE thread_turns (
            thread_id TEXT NOT NULL, turn_id TEXT NOT NULL, rollout_ordinal INTEGER NOT NULL,
            status TEXT NOT NULL, started_at INTEGER, completed_at INTEGER, duration_ms INTEGER,
            first_user_item_id TEXT, final_agent_item_id TEXT, rollout_byte_offset INTEGER,
            rollout_end_ordinal INTEGER, rollout_end_byte_offset INTEGER, root_turn_id TEXT,
            PRIMARY KEY (thread_id, turn_id)
        );
        CREATE TABLE thread_items (
            thread_id TEXT NOT NULL, turn_id TEXT NOT NULL, item_id TEXT NOT NULL,
            rollout_ordinal INTEGER NOT NULL, created_at_ms INTEGER, item_json TEXT NOT NULL,
            item_type TEXT NOT NULL, updated_at_ordinal INTEGER NOT NULL,
            PRIMARY KEY (thread_id, item_id)
        );
        CREATE TABLE thread_history_projection_state (
            thread_id TEXT PRIMARY KEY, next_rollout_byte_offset INTEGER NOT NULL, next_rollout_ordinal INTEGER NOT NULL
        );
        """
    )
    c3.commit()
    c3.close()

    codex_adapter = CodexAdapter(codex_home=codex_sandbox)
    mig_codex = codex_adapter.write_migrated_session(
        synthetic_agy,
        MigrationRequest(
            source_vendor=BuiltinVendor.ANTIGRAVITY,
            source_session_id=synthetic_agy.id,
            target_vendor=BuiltinVendor.CODEX,
            custom_title="[Antigravity→Codex] Desktop GUI Visibility Verification",
        ),
        target_home_override=codex_sandbox,
    )
    assert uuid.UUID(mig_codex.target_session_id).version == 7
    assert mig_codex.warnings == []

    # Check state_5.sqlite, codex.db, and thread_history_1.sqlite
    chk1 = sqlite3.connect(str(codex_sandbox / "state_5.sqlite"))
    t_row = chk1.execute(
        "SELECT source, name, creator_user_id FROM threads WHERE id=?", (mig_codex.target_session_id,)
    ).fetchone()
    chk1.close()
    assert t_row == ("vscode", "[Antigravity→Codex] Desktop GUI Visibility Verification", "user-test123")

    chk2 = sqlite3.connect(str(codex_sandbox / "sqlite" / "codex.db"))
    cat_row = chk2.execute(
        "SELECT display_title, source_kind, observation_sequence FROM local_thread_catalog WHERE thread_id=?",
        (mig_codex.target_session_id,),
    ).fetchone()
    rev_row = chk2.execute("SELECT catalog_revision FROM local_thread_catalog_metadata WHERE id=1").fetchone()
    chk2.close()
    assert cat_row == ("[Antigravity→Codex] Desktop GUI Visibility Verification", "vscode", 1)
    assert rev_row == (6,)

    re_codex = codex_adapter.load_session(mig_codex.target_session_id)
    assert re_codex is not None
    assert re_codex.thinking_count == 1
    assert re_codex.message_count == 2

    # 2. Antigravity Desktop conversation_summaries.db + FTS5 + proto cache verification
    agy_gem_sandbox = tmp_path / "agy_gem_home"
    agy_home = agy_gem_sandbox / "antigravity"
    agy_home.mkdir(parents=True)
    (agy_home / "agyhub_summaries_proto.pb").write_bytes(b"")
    asum = sqlite3.connect(str(agy_home / "conversation_summaries.db"))
    asum.executescript(
        """
        CREATE TABLE conversation_summaries (
            conversation_id text PRIMARY KEY, title text NOT NULL DEFAULT '',
            preview text NOT NULL DEFAULT '', step_count integer NOT NULL DEFAULT 0,
            last_modified_time datetime NOT NULL, workspace_uris text NOT NULL,
            status text NOT NULL DEFAULT '', source text NOT NULL DEFAULT '',
            project_id text NOT NULL DEFAULT '', app_data_dir text NOT NULL DEFAULT '',
            raw_summary blob, group_id text NOT NULL DEFAULT ''
        );
        CREATE VIRTUAL TABLE conversations_fts USING fts5(
            conversation_id UNINDEXED, chunk_index UNINDEXED, title, workspace, project, user_body, agent_body
        );
        """
    )
    asum.commit()
    asum.close()

    synthetic_codex = synthetic_agy.model_copy(update={"vendor": BuiltinVendor.CODEX})
    agy_adapter = AntigravityAdapter(gemini_home=agy_gem_sandbox)
    mig_agy = agy_adapter.write_migrated_session(
        synthetic_codex,
        MigrationRequest(
            source_vendor=BuiltinVendor.CODEX,
            source_session_id=synthetic_codex.id,
            target_vendor=BuiltinVendor.ANTIGRAVITY,
            custom_title="[Codex→Antigravity] Summary FTS Check",
        ),
        target_home_override=agy_home,
    )
    assert mig_agy.warnings == []
    asum_chk = sqlite3.connect(str(agy_home / "conversation_summaries.db"))
    s_row = asum_chk.execute(
        "SELECT title, project_id, length(raw_summary) FROM conversation_summaries WHERE conversation_id=?",
        (mig_agy.target_session_id,),
    ).fetchone()
    fts_hits = asum_chk.execute(
        "SELECT COUNT(*) FROM conversations_fts WHERE conversations_fts MATCH 'Summary'"
    ).fetchone()[0]
    asum_chk.close()
    assert s_row is not None and s_row[0] == "[Codex→Antigravity] Summary FTS Check" and s_row[2] > 20
    assert fts_hits >= 1
    assert len((agy_home / "agyhub_summaries_proto.pb").read_bytes()) > 20

    # 3. Claude Code Desktop/CLI history.jsonl verification
    claude_sandbox = tmp_path / "claude_desktop_home"
    claude_adapter = ClaudeCodeAdapter(claude_home=claude_sandbox)
    mig_claude = claude_adapter.write_migrated_session(
        synthetic_agy,
        MigrationRequest(
            source_vendor=BuiltinVendor.ANTIGRAVITY,
            source_session_id=synthetic_agy.id,
            target_vendor=BuiltinVendor.CLAUDE,
            custom_title="[Antigravity→Claude] History Index Check",
        ),
        target_home_override=claude_sandbox,
    )
    hist_lines = (claude_sandbox / "history.jsonl").read_text(encoding="utf-8").strip().splitlines()
    assert len(hist_lines) == 1
    hist_obj = json.loads(hist_lines[0])
    assert hist_obj["sessionId"] == mig_claude.target_session_id
    assert hist_obj["display"] == "[Antigravity→Claude] History Index Check"


def test_forked_cli_and_desktop_surface_layer_separation(tmp_path: Path) -> None:
    """Ensure every vendor plugin separates CLI surface, Desktop surface, ConfigStore, ToolCodec, and Descriptor."""
    from app.vendors.contract import (
        SurfaceKind,
        VendorConfigStore,
        VendorPlugin,
    )
    from app.vendors.tool_codec import BaseVendorToolCodec

    hub = HubManager(tmp_path / "layered.sqlite")
    for v in (BuiltinVendor.CODEX, BuiltinVendor.CLAUDE, BuiltinVendor.ANTIGRAVITY):
        plugin = hub.registry.get(v)
        assert isinstance(plugin, VendorPlugin)
        assert plugin.descriptor.id == v.value
        assert isinstance(plugin.config, VendorConfigStore)
        assert isinstance(plugin.tool_codec, BaseVendorToolCodec)
        cli_surface = plugin.cli_surface
        desktop_surface = plugin.desktop_surface
        assert cli_surface.surface == SurfaceKind.CLI
        assert desktop_surface.surface == SurfaceKind.DESKTOP
        assert type(cli_surface) is not type(desktop_surface)
        assert type(cli_surface) is not type(plugin)
        assert type(desktop_surface) is not type(plugin)


def test_target_surface_selective_sync_modes(tmp_path: Path) -> None:
    """Verify target_surface defaults to BOTH and strictly isolates CLI-only vs Desktop-only writes."""
    import json

    from app.models.ir import IREvent, IRSession, Role, TargetSurface

    # Default must be BOTH
    default_req = MigrationRequest(
        source_vendor=BuiltinVendor.ANTIGRAVITY,
        source_session_id="src-1",
        target_vendor=BuiltinVendor.CODEX,
    )
    assert default_req.target_surface == TargetSurface.BOTH

    src_agy = IRSession(
        id="aaaaaaaa-bbbb-4ccc-8ddd-eeeeeeeeeeee",
        vendor=BuiltinVendor.ANTIGRAVITY,
        title="Surface Selective Sync Test",
        created_at="2026-12-10T05:00:00Z",
        updated_at="2026-12-10T05:01:00Z",
        events=[
            IREvent(kind=EventKind.MESSAGE, role=Role.USER, text="Test selective surface routing"),
            IREvent(kind=EventKind.THINKING, role=Role.ASSISTANT, text="Routing to chosen surface"),
            IREvent(kind=EventKind.MESSAGE, role=Role.ASSISTANT, text="Surface isolated cleanly."),
        ],
    )

    # 1. Codex CLI-only vs Desktop-only
    codex_home = tmp_path / "codex_surf"
    codex_home.mkdir(parents=True)
    sc = sqlite3.connect(str(codex_home / "state_5.sqlite"))
    sc.execute(
        "CREATE TABLE threads (id TEXT PRIMARY KEY, rollout_path TEXT, created_at INT, updated_at INT, source TEXT, model_provider TEXT, cwd TEXT, title TEXT, sandbox_policy TEXT, approval_mode TEXT)"
    )
    sc.commit()
    sc.close()

    codex_adapter = CodexAdapter(codex_home=codex_home)
    res_codex_cli = codex_adapter.write_migrated_session(
        src_agy,
        MigrationRequest(
            source_vendor=BuiltinVendor.ANTIGRAVITY,
            source_session_id=src_agy.id,
            target_vendor=BuiltinVendor.CODEX,
            target_surface=TargetSurface.CLI,
        ),
        target_home_override=codex_home,
    )
    assert res_codex_cli.synced_surfaces == ["cli"]
    assert (codex_home / "session_index.jsonl").is_file()
    assert res_codex_cli.target_session_id in (codex_home / "session_index.jsonl").read_text(encoding="utf-8")
    sc_chk = sqlite3.connect(str(codex_home / "state_5.sqlite"))
    assert sc_chk.execute("SELECT COUNT(*) FROM threads WHERE id=?", (res_codex_cli.target_session_id,)).fetchone() == (0,)
    sc_chk.close()

    res_codex_desk = codex_adapter.write_migrated_session(
        src_agy,
        MigrationRequest(
            source_vendor=BuiltinVendor.ANTIGRAVITY,
            source_session_id=src_agy.id,
            target_vendor=BuiltinVendor.CODEX,
            target_surface=TargetSurface.DESKTOP,
        ),
        target_home_override=codex_home,
    )
    assert res_codex_desk.synced_surfaces == ["desktop"]
    assert res_codex_desk.target_session_id not in (codex_home / "session_index.jsonl").read_text(encoding="utf-8")
    sc_chk2 = sqlite3.connect(str(codex_home / "state_5.sqlite"))
    assert sc_chk2.execute("SELECT COUNT(*) FROM threads WHERE id=?", (res_codex_desk.target_session_id,)).fetchone() == (1,)
    sc_chk2.close()

    # 2. Antigravity CLI-only (no brain/ or annotations/, roundtrip readable directly from SQLite!)
    agy_gem = tmp_path / "agy_surf_gem"
    agy_home = agy_gem / "antigravity"
    agy_home.mkdir(parents=True)
    src_codex = src_agy.model_copy(update={"vendor": BuiltinVendor.CODEX})
    agy_adapter = AntigravityAdapter(gemini_home=agy_gem)
    res_agy_cli = agy_adapter.write_migrated_session(
        src_codex,
        MigrationRequest(
            source_vendor=BuiltinVendor.CODEX,
            source_session_id=src_codex.id,
            target_vendor=BuiltinVendor.ANTIGRAVITY,
            target_surface=TargetSurface.CLI,
        ),
        target_home_override=agy_home,
    )
    assert res_agy_cli.synced_surfaces == ["cli"]
    assert not (agy_home / "annotations" / f"{res_agy_cli.target_session_id}.pbtxt").exists()
    assert not (agy_home / "brain" / res_agy_cli.target_session_id).exists()
    loaded_cli_agy = agy_adapter.load_session(res_agy_cli.target_session_id)
    assert loaded_cli_agy is not None
    assert loaded_cli_agy.storage_channel == "sqlite_cli"
    assert loaded_cli_agy.message_count == 2
    assert loaded_cli_agy.thinking_count == 1

    # 3. Claude Desktop-only vs CLI-only
    claude_home = tmp_path / "claude_surf"
    claude_adapter = ClaudeCodeAdapter(claude_home=claude_home)
    res_claude_desk = claude_adapter.write_migrated_session(
        src_agy,
        MigrationRequest(
            source_vendor=BuiltinVendor.ANTIGRAVITY,
            source_session_id=src_agy.id,
            target_vendor=BuiltinVendor.CLAUDE,
            target_surface=TargetSurface.DESKTOP,
            target_cwd=str(tmp_path / "cproj"),
        ),
        target_home_override=claude_home,
    )
    assert res_claude_desk.synced_surfaces == ["desktop"]
    assert not (claude_home / "history.jsonl").exists()
    companion_ct = Path(res_claude_desk.target_path).parent / res_claude_desk.target_session_id / "custom-title.json"
    assert companion_ct.is_file()
    assert json.loads(companion_ct.read_text(encoding="utf-8"))["sessionId"] == res_claude_desk.target_session_id


def test_structured_logging_redaction_trace_and_diagnostic_bundle(tmp_path: Path) -> None:
    """Verify JSONL/log rotation setup, X-Request-ID correlation, secret redaction, client error ingest, and ZIP export."""
    import io
    import logging
    import zipfile

    from fastapi.testclient import TestClient

    from app.core.logging_system import get_logger, log_event
    from app.main import create_app

    sandbox_logs = tmp_path / "logs_e2e"
    app = create_app(tmp_path / "log_test.sqlite", auto_index_on_startup=False, log_dir=sandbox_logs)
    client = TestClient(app, headers={"X-AgentHub-Token": app.state.api_token})

    # 1. Verify X-Request-ID header echo & correlation
    custom_tid = "fe_testtrace99"
    r_status = client.get("/api/system/status", headers={"X-Request-ID": custom_tid})
    assert r_status.status_code == 200
    assert r_status.headers.get("X-Request-ID") == custom_tid

    # 2. Emit log containing sensitive secrets & verify automatic redaction across memory + disk!
    raw_secret_token = "sk-proj-SUPERSECRETKEY998877665544"
    raw_bearer = "Bearer eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9.topsecretpayload"
    sec_logger = get_logger("security.test")
    log_event(
        sec_logger,
        logging.WARNING,
        f"Testing redaction of {raw_secret_token} and {raw_bearer}",
        event="security.redaction_probe",
        vendor="codex",
        context={
            "api_key": raw_secret_token,
            "env": {"OPENAI_API_KEY": raw_secret_token},
            "safe_field": "visible_value",
        },
    )

    # 3. Ingest frontend crash via POST /api/system/logs/client
    r_fe = client.post(
        "/api/system/logs/client",
        headers={"X-Request-ID": custom_tid},
        json={
            "level": "ERROR",
            "event": "frontend.react_boundary_crash",
            "message": f"Component failed with token {raw_secret_token}",
            "stack": "Error: boom\n  at SessionsView.tsx:42",
            "context": {"tab": "sessions"},
        },
    )
    assert r_fe.status_code == 200

    # 4. Dynamic runtime log level toggle
    r_lvl = client.post("/api/system/logs/level", json={"level": "DEBUG"})
    assert r_lvl.status_code == 200 and r_lvl.json()["level"] == "DEBUG"
    client.post("/api/system/logs/level", json={"level": "INFO"})

    # 5. Query structured logs via REST API (both memory and disk JSONL)
    for src_mode in ("memory", "file"):
        q_resp = client.get(f"/api/system/logs?source={src_mode}&limit=100")
        assert q_resp.status_code == 200
        payload_str = q_resp.text
        assert "SUPERSECRETKEY998877665544" not in payload_str
        assert "topsecretpayload" not in payload_str
        assert "***REDACTED***" in payload_str
        assert "visible_value" in payload_str
        assert "frontend.react_boundary_crash" in payload_str

    # Verify trace_id filtering isolates correlated events
    t_resp = client.get(f"/api/system/logs?trace_id={custom_tid}")
    assert t_resp.status_code == 200
    t_entries = t_resp.json()["entries"]
    assert len(t_entries) >= 2
    assert all(e["trace_id"] == custom_tid for e in t_entries)

    # Verify disk files exist (agenthub.jsonl, agenthub.log, error.log) and contain zero raw secrets
    for fname in ("agenthub.jsonl", "agenthub.log", "error.log"):
        fpath = sandbox_logs / fname
        assert fpath.is_file(), f"Expected log file {fname} to be created"
        disk_txt = fpath.read_text(encoding="utf-8")
        assert "SUPERSECRETKEY998877665544" not in disk_txt
        assert "topsecretpayload" not in disk_txt

    # 6. Verify 1-click sanitized diagnostic ZIP export
    exp_resp = client.get("/api/system/logs/export")
    assert exp_resp.status_code == 200
    assert exp_resp.headers["content-type"] == "application/zip"
    with zipfile.ZipFile(io.BytesIO(exp_resp.content), "r") as zf:
        names = set(zf.namelist())
        assert "logs/agenthub.jsonl" in names
        assert "logs/error.log" in names
        assert "diagnostics/system_status.json" in names
        assert "diagnostics/schema_health.json" in names
        jsonl_in_zip = zf.read("logs/agenthub.jsonl").decode("utf-8")
        assert "SUPERSECRETKEY998877665544" not in jsonl_in_zip


def test_slow_batch_endpoint_thresholds_and_test_log_isolation(tmp_path: Path) -> None:
    """Ensure batch endpoints like /api/reindex (>1.2s) stay INFO on 200 OK and pytest never touches DEFAULT_LOG_DIR."""
    from app.core.logging_system import DEFAULT_LOG_DIR, LOG_MANAGER
    from app.main import _slow_request_threshold_ms

    assert LOG_MANAGER.log_dir.resolve() != DEFAULT_LOG_DIR.resolve()
    assert _slow_request_threshold_ms("POST", "/api/reindex") >= 60_000.0
    assert _slow_request_threshold_ms("POST", "/api/command") >= 60_000.0
    assert _slow_request_threshold_ms("POST", "/api/migrate") >= 20_000.0
    assert _slow_request_threshold_ms("GET", "/api/overview") == 3_000.0

