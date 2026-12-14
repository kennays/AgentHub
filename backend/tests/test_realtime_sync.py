"""Automated verification for Real-Time Sync, Incremental Fingerprinting, Self-Write Guard & SSE Stream."""

from __future__ import annotations

import json
import time
from pathlib import Path

from fastapi.testclient import TestClient

from app.adapters.antigravity import AntigravityAdapter
from app.adapters.claude_code import ClaudeCodeAdapter
from app.adapters.codex import CodexAdapter
from app.main import create_app
from app.models.ir import Vendor
from app.services.hub_manager import HubManager
from app.services.realtime_sync import classify_vendor_fs_change


def _write_claude_jsonl(path: Path, session_id: str, messages: list[tuple[str, str]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    lines: list[str] = []
    prev_uuid: str | None = None
    for idx, (role, text) in enumerate(messages, start=1):
        uid = f"m_{idx}"
        lines.append(
            json.dumps(
                {
                    "type": role,
                    "uuid": uid,
                    "parentUuid": prev_uuid,
                    "sessionId": session_id,
                    "cwd": "D:/RealtimeDemo",
                    "timestamp": f"2026-12-11T01:00:{idx:02d}Z",
                    "message": {"role": role, "content": text},
                },
                ensure_ascii=False,
            )
        )
        prev_uuid = uid
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")


def test_path_classifier_covers_sessions_catalogs_and_configs(tmp_path: Path) -> None:
    codex_root = tmp_path / ".codex"
    claude_root = tmp_path / ".claude"
    gemini_root = tmp_path / ".gemini"

    # Codex
    tid = "019d0000-1111-7222-8333-444455556666"
    assert classify_vendor_fs_change(
        Vendor.CODEX,
        codex_root,
        codex_root / "sessions" / "2026" / "12" / "11" / f"rollout-2026-12-11T10-00-00-{tid}.jsonl",
    ) == [("session_single", Vendor.CODEX, tid)]
    assert classify_vendor_fs_change(Vendor.CODEX, codex_root, codex_root / "sqlite" / "codex.db-wal") == [
        ("session_catalog", Vendor.CODEX, "")
    ]
    assert classify_vendor_fs_change(Vendor.CODEX, codex_root, codex_root / "AGENTS.md") == [
        ("config", Vendor.CODEX, "memories"),
        ("config", Vendor.CODEX, "preferences"),
    ]
    assert classify_vendor_fs_change(Vendor.CODEX, codex_root, codex_root / "config.toml") == [
        ("config", Vendor.CODEX, "extensions"),
        ("config", Vendor.CODEX, "preferences"),
    ]

    # Claude
    csid = "aaaaaaaa-bbbb-4ccc-8ddd-eeeeeeeeeeee"
    assert classify_vendor_fs_change(
        Vendor.CLAUDE,
        claude_root,
        claude_root / "projects" / "D--Demo" / f"{csid}.jsonl",
    ) == [("session_single", Vendor.CLAUDE, csid)]
    assert classify_vendor_fs_change(
        Vendor.CLAUDE,
        claude_root,
        claude_root / "projects" / "D--Demo" / csid / "custom-title.json",
    ) == [("session_single", Vendor.CLAUDE, csid)]
    assert classify_vendor_fs_change(
        Vendor.CLAUDE,
        claude_root,
        claude_root / "projects" / "D--Demo" / "memory" / "MEMORY.md",
    ) == [("config", Vendor.CLAUDE, "memories")]
    assert classify_vendor_fs_change(
        Vendor.CLAUDE,
        tmp_path,
        tmp_path / ".claude.json",
        single_file_only=".claude.json",
    ) == [
        ("config", Vendor.CLAUDE, "extensions"),
        ("config", Vendor.CLAUDE, "preferences"),
    ]

    # Antigravity
    asid = "12345678-1234-4321-8888-999900001111"
    assert classify_vendor_fs_change(
        Vendor.ANTIGRAVITY,
        gemini_root,
        gemini_root / "antigravity" / "conversations" / f"{asid}.db-wal",
    ) == [("session_single", Vendor.ANTIGRAVITY, asid)]
    assert classify_vendor_fs_change(
        Vendor.ANTIGRAVITY,
        gemini_root,
        gemini_root / "antigravity" / "brain" / asid / ".system_generated" / "logs" / "transcript_full.jsonl",
    ) == [("session_single", Vendor.ANTIGRAVITY, asid)]
    assert classify_vendor_fs_change(
        Vendor.ANTIGRAVITY,
        gemini_root,
        gemini_root / "antigravity" / "conversation_summaries.db-wal",
    ) == [("session_catalog", Vendor.ANTIGRAVITY, "")]
    assert classify_vendor_fs_change(
        Vendor.ANTIGRAVITY,
        gemini_root,
        gemini_root / "config" / "skills" / "demo-skill" / "SKILL.md",
    ) == [("config", Vendor.ANTIGRAVITY, "extensions")]


def test_incremental_fingerprint_skip_and_live_watchdog_sync(tmp_path: Path) -> None:
    codex_dir = tmp_path / "codex_home"
    claude_dir = tmp_path / "claude_home"
    claude_json = tmp_path / ".claude.json"
    gemini_dir = tmp_path / "gemini_home"
    for d in (codex_dir, claude_dir, gemini_dir / "antigravity"):
        d.mkdir(parents=True, exist_ok=True)
    claude_json.write_text("{}", encoding="utf-8")

    s1_id = "11111111-1111-4111-8111-111111111111"
    s1_file = claude_dir / "projects" / "D--RealtimeDemo" / f"{s1_id}.jsonl"
    _write_claude_jsonl(s1_file, s1_id, [("user", "Initial hello"), ("assistant", "Initial reply")])

    hub = HubManager(
        tmp_path / "rt_hub.sqlite",
        codex_adapter=CodexAdapter(codex_home=codex_dir),
        claude_adapter=ClaudeCodeAdapter(claude_home=claude_dir, claude_json_path=claude_json),
        antigravity_adapter=AntigravityAdapter(gemini_home=gemini_dir),
    )

    events_received: list[dict] = []
    unsub = hub.event_broker.add_listener(events_received.append)

    try:
        # 1. Cold scan populates fingerprints
        counts1 = hub.reindex_all()
        assert counts1["claude"] == 1
        fps = hub.db.get_active_fingerprints(Vendor.CLAUDE)
        assert s1_id in fps and len(fps[s1_id]) > 5

        # 2. Warm incremental scan with zero changes skips parsing cleanly
        counts2 = hub.reindex_all()
        assert counts2["claude"] == 1

        # 3. Start real watchdog observer with fast 80ms debounce
        events_received.clear()
        hub.start_realtime_watcher(debounce_ms=80, max_wait_ms=400)
        assert hub.watcher is not None and hub.watcher.is_running

        # 4. Append a new message externally -> watcher must emit `session.upserted` and update cached detail!
        time.sleep(0.05)
        _write_claude_jsonl(
            s1_file,
            s1_id,
            [
                ("user", "Initial hello"),
                ("assistant", "Initial reply"),
                ("user", "Second live question"),
                ("assistant", "Second live answer"),
            ],
        )

        deadline = time.time() + 4.0
        while time.time() < deadline:
            if any(e["type"] == "session.upserted" and e["payload"].get("session_id") == s1_id for e in events_received):
                break
            time.sleep(0.05)

        upserts = [e for e in events_received if e["type"] == "session.upserted" and e["payload"].get("session_id") == s1_id]
        assert len(upserts) >= 1
        updated_sess = hub.get_session(Vendor.CLAUDE, s1_id)
        assert updated_sess is not None and updated_sess.message_count == 4

        # 5. Delete session file externally -> watcher must move it to Recycle Bin & emit `session.recycled`!
        events_received.clear()
        s1_file.unlink()
        deadline = time.time() + 4.0
        while time.time() < deadline:
            if any(e["type"] == "session.recycled" and e["payload"].get("session_id") == s1_id for e in events_received):
                break
            time.sleep(0.05)

        recycles = [e for e in events_received if e["type"] == "session.recycled" and e["payload"].get("session_id") == s1_id]
        assert len(recycles) == 1
        assert hub.db.count_recycle_bin_sessions(vendor="claude") == 1
        # Snapshot remains readable after source deletion!
        snap = hub.get_session(Vendor.CLAUDE, s1_id)
        assert snap is not None and snap.is_source_deleted is True and snap.message_count == 4

        # 6. External memory file creation -> watcher emits `config.changed` (`memories`)
        events_received.clear()
        ext_mem = codex_dir / "memories" / "live_note.md"
        ext_mem.parent.mkdir(parents=True, exist_ok=True)
        ext_mem.write_text("# Live Memory\nExternal update", encoding="utf-8")

        deadline = time.time() + 4.0
        while time.time() < deadline:
            if any(
                e["type"] == "config.changed"
                and e["payload"].get("vendor") == "codex"
                and "memories" in (e["payload"].get("categories") or [])
                for e in events_received
            ):
                break
            time.sleep(0.05)

        cfg_evs = [e for e in events_received if e["type"] == "config.changed" and e["payload"].get("vendor") == "codex"]
        assert len(cfg_evs) >= 1

        # 7. Self-write suppression: saving memory via HubManager emits exactly 1 direct event and suppresses watchdog echo
        events_received.clear()
        hub.save_memory(Vendor.CODEX, str(ext_mem), "# Saved Inside AgentHub\nNo echo loop")
        time.sleep(0.35)
        self_evs = [e for e in events_received if e["type"] == "config.changed" and e["payload"].get("vendor") == "codex"]
        assert len(self_evs) == 1
    finally:
        unsub()
        hub.stop_realtime_watcher()


def test_sse_stream_endpoint_handshake(tmp_path: Path) -> None:
    app = create_app(
        tmp_path / "sse_test.sqlite",
        auto_index_on_startup=False,
        enable_realtime_watch=False,
    )
    client = TestClient(app)
    h_resp = client.get("/api/health")
    assert h_resp.status_code == 200 and h_resp.json()["ok"] is True

    resp = client.get("/api/events/stream?max_events=1")
    assert resp.status_code == 200
    assert resp.headers["content-type"].startswith("text/event-stream")
    assert '"type": "connected"' in resp.text


def test_warm_restart_persists_empty_and_active_fingerprints_with_zero_reparse(tmp_path: Path) -> None:
    """Verify restarting AgentHub with >10 active sessions AND >10 empty meta files parses 0 files on warm boot."""
    codex_dir = tmp_path / "codex_warm"
    claude_dir = tmp_path / "claude_warm"
    claude_json = tmp_path / ".claude_warm.json"
    gemini_dir = tmp_path / "gemini_warm"
    for d in (codex_dir, claude_dir, gemini_dir / "antigravity"):
        d.mkdir(parents=True, exist_ok=True)
    claude_json.write_text("{}", encoding="utf-8")

    proj_dir = claude_dir / "projects" / "D--WarmBootProj"
    # Create 12 active sessions + 12 empty meta-only JSONL files (>8 threshold that previously caused full scan!)
    for i in range(12):
        sid = f"aaaa0000-0000-4000-8000-{i:012d}"
        _write_claude_jsonl(proj_dir / f"{sid}.jsonl", sid, [("user", f"Q {i}"), ("assistant", f"A {i}")])
    for j in range(12):
        esid = f"eeee0000-0000-4000-8000-{j:012d}"
        ep = proj_dir / f"{esid}.jsonl"
        ep.write_text(json.dumps({"type": "summary", "sessionId": esid}) + "\n", encoding="utf-8")

    db_file = tmp_path / "warm_boot.sqlite"
    hub1 = HubManager(
        db_file,
        codex_adapter=CodexAdapter(codex_home=codex_dir),
        claude_adapter=ClaudeCodeAdapter(claude_home=claude_dir, claude_json_path=claude_json),
        antigravity_adapter=AntigravityAdapter(gemini_home=gemini_dir),
    )
    c1 = hub1.reindex_all()
    assert c1["claude"] == 12
    ov1 = hub1.get_overview_stats()
    assert ov1["total_sessions"] == 12
    assert ov1["sessions_by_vendor"]["claude"] == 12

    # Simulate fresh process restart: brand-new HubManager & Adapter instances on the same SQLite DB!
    fresh_claude = ClaudeCodeAdapter(claude_home=claude_dir, claude_json_path=claude_json)

    def _forbid_parse(_path: Path):
        raise AssertionError("Warm boot must NOT re-parse unchanged session JSONL files!")

    fresh_claude._parse_one = _forbid_parse  # type: ignore[method-assign]
    hub2 = HubManager(
        db_file,
        codex_adapter=CodexAdapter(codex_home=codex_dir),
        claude_adapter=fresh_claude,
        antigravity_adapter=AntigravityAdapter(gemini_home=gemini_dir),
    )
    assert hub2.db.has_any_cached_sessions() is True
    c2 = hub2.reindex_all()
    assert c2["claude"] == 12

