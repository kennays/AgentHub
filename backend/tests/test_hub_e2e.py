"""End-to-end verification against live read-only local data + sandboxed 6-way cross-vendor migrations."""

from __future__ import annotations

import sqlite3
from pathlib import Path
import pytest

from app.adapters.antigravity import AntigravityAdapter
from app.adapters.claude_code import ClaudeCodeAdapter
from app.adapters.codex import CodexAdapter
from app.models.ir import EventKind, MigrationRequest, Vendor
from app.services.exporter import build_session_zip_bundle, render_session_markdown
from app.services.hub_manager import HubManager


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
    for v in (Vendor.CODEX, Vendor.CLAUDE, Vendor.ANTIGRAVITY):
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
    picked: dict[Vendor, str] = {}
    for v in (Vendor.CODEX, Vendor.CLAUDE, Vendor.ANTIGRAVITY):
        candidates = hub.search_sessions(vendor=v.value, include_subagents=False)
        rich = [c for c in candidates if c.message_count >= 2 and (c.tool_call_count > 0 or c.thinking_count > 0)]
        picked[v] = (rich[0] if rich else candidates[0]).id

    pairs = [
        (Vendor.CLAUDE, Vendor.CODEX),
        (Vendor.CLAUDE, Vendor.ANTIGRAVITY),
        (Vendor.CODEX, Vendor.CLAUDE),
        (Vendor.CODEX, Vendor.ANTIGRAVITY),
        (Vendor.ANTIGRAVITY, Vendor.CLAUDE),
        (Vendor.ANTIGRAVITY, Vendor.CODEX),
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
                compaction_strategy="active_window",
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
        if dst_v == Vendor.CLAUDE:
            re_adapter = ClaudeCodeAdapter(claude_home=sandbox_dir)
            re_loaded = re_adapter.load_session(res.target_session_id)
            assert re_loaded is not None and re_loaded.message_count > 0
        elif dst_v == Vendor.CODEX:
            re_adapter_x = CodexAdapter(codex_home=sandbox_dir)
            re_loaded = re_adapter_x.load_session(res.target_session_id)
            assert re_loaded is not None and re_loaded.message_count > 0
        elif dst_v == Vendor.ANTIGRAVITY:
            # Verify generated SQLite DB integrity check passes
            conn = sqlite3.connect(res.target_path)
            assert conn.execute("PRAGMA integrity_check").fetchone() == ("ok",)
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
            assert re_loaded is not None and re_loaded.message_count > 0

    # Also verify Markdown & ZIP exporter
    sample_sess = hub.get_session(Vendor.ANTIGRAVITY, picked[Vendor.ANTIGRAVITY])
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
    from app.main import create_app
    from app.platform.os_adapter import MacOSPlatformAdapter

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

    c_adapter = ClaudeCodeAdapter(claude_home=claude_dir, platform_adapter=MacOSPlatformAdapter())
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

    # 2. Verify macOS PlatformAdapter builds POSIX resume commands
    mac = MacOSPlatformAdapter()
    mac_cmd = mac.build_resume_command("codex", "abc-123", Path("/Users/dev/proj"))
    assert "cd '/Users/dev/proj' && codex resume abc-123" == mac_cmd

    # 3. Verify Remote Mobile Command Bus entitlement gate via FastAPI
    app = create_app(tmp_path / "gate.sqlite", auto_index_on_startup=False)
    client = TestClient(app)
    resp_blocked = client.post(
        "/api/command",
        json={"action": "session.reindex", "payload": {}, "origin": "remote_mobile"},
    )
    assert resp_blocked.status_code == 403
    assert "REMOTE_MOBILE_DISPATCH" in resp_blocked.json()["detail"]

    st_resp = client.get("/api/system/status")
    assert st_resp.status_code == 200
    assert "Conda" in st_resp.json()["python_executable"] or "agenthub" in st_resp.json()["python_executable"]
