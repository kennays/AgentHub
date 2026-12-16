"""Automated verification for Real-Time Sync, Incremental Fingerprinting, Self-Write Guard & SSE Stream."""

from __future__ import annotations

import json
import time
from pathlib import Path

from fastapi.testclient import TestClient

from app.application.hub import HubManager
from app.main import create_app
from app.vendors.antigravity import AntigravityAdapter
from app.vendors.claude_code import ClaudeCodeAdapter
from app.vendors.codex import CodexAdapter
from app.vendors.contract import SyncKind, SyncTask, WatchSpec
from app.vendors.ids import BuiltinVendor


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
    claude_json = tmp_path / ".claude.json"
    gemini_root = tmp_path / ".gemini"
    for d in (codex_root, claude_root, gemini_root):
        d.mkdir(parents=True, exist_ok=True)

    codex = CodexAdapter(codex_home=codex_root)
    claude = ClaudeCodeAdapter(claude_home=claude_root, claude_json_path=claude_json)
    agy = AntigravityAdapter(gemini_home=gemini_root)

    codex_spec = WatchSpec(codex_root)
    claude_spec = WatchSpec(claude_root)
    claude_json_spec = WatchSpec(tmp_path, recursive=False, single_file=".claude.json")
    agy_spec = WatchSpec(gemini_root)

    # Codex
    tid = "019d0000-1111-7222-8333-444455556666"
    assert codex.classify_fs_change(
        codex_spec,
        codex_root / "sessions" / "2026" / "12" / "11" / f"rollout-2026-12-11T10-00-00-{tid}.jsonl",
    ) == [SyncTask(SyncKind.SESSION_SINGLE, "codex", tid)]
    assert codex.classify_fs_change(codex_spec, codex_root / "sqlite" / "codex.db-wal") == [
        SyncTask(SyncKind.SESSION_CATALOG, "codex", "")
    ]
    assert codex.classify_fs_change(codex_spec, codex_root / "AGENTS.md") == [
        SyncTask(SyncKind.CONFIG, "codex", "memories"),
        SyncTask(SyncKind.CONFIG, "codex", "preferences"),
    ]
    assert codex.classify_fs_change(codex_spec, codex_root / "config.toml") == [
        SyncTask(SyncKind.CONFIG, "codex", "extensions"),
        SyncTask(SyncKind.CONFIG, "codex", "preferences"),
    ]

    # Claude
    csid = "aaaaaaaa-bbbb-4ccc-8ddd-eeeeeeeeeeee"
    assert claude.classify_fs_change(
        claude_spec,
        claude_root / "projects" / "D--Demo" / f"{csid}.jsonl",
    ) == [SyncTask(SyncKind.SESSION_SINGLE, "claude", csid)]
    assert claude.classify_fs_change(
        claude_spec,
        claude_root / "projects" / "D--Demo" / csid / "custom-title.json",
    ) == [SyncTask(SyncKind.SESSION_SINGLE, "claude", csid)]
    assert claude.classify_fs_change(
        claude_spec,
        claude_root / "projects" / "D--Demo" / "memory" / "MEMORY.md",
    ) == [SyncTask(SyncKind.CONFIG, "claude", "memories")]
    assert claude.classify_fs_change(claude_json_spec, claude_json) == [
        SyncTask(SyncKind.CONFIG, "claude", "extensions"),
        SyncTask(SyncKind.CONFIG, "claude", "preferences"),
    ]

    # Antigravity
    asid = "12345678-1234-4321-8888-999900001111"
    assert agy.classify_fs_change(
        agy_spec,
        gemini_root / "antigravity" / "conversations" / f"{asid}.db-wal",
    ) == [SyncTask(SyncKind.SESSION_SINGLE, "antigravity", asid)]
    assert agy.classify_fs_change(
        agy_spec,
        gemini_root / "antigravity" / "brain" / asid / ".system_generated" / "logs" / "transcript_full.jsonl",
    ) == [SyncTask(SyncKind.SESSION_SINGLE, "antigravity", asid)]
    assert agy.classify_fs_change(
        agy_spec,
        gemini_root / "antigravity" / "conversation_summaries.db-wal",
    ) == [SyncTask(SyncKind.SESSION_CATALOG, "antigravity", "")]
    assert agy.classify_fs_change(
        agy_spec,
        gemini_root / "config" / "skills" / "demo-skill" / "SKILL.md",
    ) == [SyncTask(SyncKind.CONFIG, "antigravity", "extensions")]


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
        plugins=[
            CodexAdapter(codex_home=codex_dir),
            ClaudeCodeAdapter(claude_home=claude_dir, claude_json_path=claude_json),
            AntigravityAdapter(gemini_home=gemini_dir),
        ],
    )

    events_received: list[dict] = []
    unsub = hub.event_broker.add_listener(events_received.append)

    try:
        # 1. Cold scan populates fingerprints
        counts1 = hub.reindex_all()
        assert counts1["claude"] == 1
        fps = hub.db.get_active_fingerprints(BuiltinVendor.CLAUDE)
        assert s1_id in fps and len(fps[s1_id]) > 5

        # 2. Second reindex skips unchanged files via fingerprint match
        counts2 = hub.reindex_all()
        assert counts2["claude"] == 1

        # 3. Start real-time watchdog observer with fast test debounce
        events_received.clear()
        hub.start_realtime_watcher(debounce_ms=80, max_wait_ms=400)
        assert hub.watcher is not None and hub.watcher.is_running

        # 4. Simulate live streaming turn in Claude client -> auto-detects & broadcasts `session.upserted`
        _write_claude_jsonl(
            s1_file,
            s1_id,
            [
                ("user", "Initial hello"),
                ("assistant", "Initial reply"),
                ("user", "Live follow-up message while AgentHub is open"),
                ("assistant", "Streaming live response captured automatically!"),
            ],
        )

        deadline = time.time() + 5.0
        while time.time() < deadline:
            if any(
                e["type"] == "session.upserted" and e["payload"].get("session_id") == s1_id
                for e in events_received
            ):
                break
            time.sleep(0.08)

        upserted = [e for e in events_received if e["type"] == "session.upserted"]
        assert any(e["payload"]["session_id"] == s1_id for e in upserted)
        updated_sess = hub.get_session(BuiltinVendor.CLAUDE, s1_id)
        assert updated_sess is not None and updated_sess.message_count == 4

        # 5. Simulate deleting session in Claude client -> auto-detects & moves to Recycle Bin (`session.recycled`)
        events_received.clear()
        s1_file.unlink()
        deadline = time.time() + 5.0
        while time.time() < deadline:
            if any(
                e["type"] == "session.recycled" and e["payload"].get("session_id") == s1_id
                for e in events_received
            ):
                break
            time.sleep(0.08)

        assert hub.db.count_recycle_bin_sessions(vendor="claude") == 1
        snap = hub.get_session(BuiltinVendor.CLAUDE, s1_id)
        assert snap is not None and snap.is_source_deleted is True

        # 6. Simulate external config change -> emits `config.changed`
        events_received.clear()
        ext_mem = codex_dir / "AGENTS.md"
        ext_mem.write_text("# External Edit Outside AgentHub\n", encoding="utf-8")
        deadline = time.time() + 5.0
        while time.time() < deadline:
            if any(
                e["type"] == "config.changed" and e["payload"].get("vendor") == "codex"
                for e in events_received
            ):
                break
            time.sleep(0.08)
        cfg_evs = [e for e in events_received if e["type"] == "config.changed" and e["payload"].get("vendor") == "codex"]
        assert len(cfg_evs) >= 1

        # 7. Self-write suppression: saving memory via HubManager emits 1 direct event and suppresses watchdog echo
        events_received.clear()
        hub.save_memory(BuiltinVendor.CODEX, str(ext_mem), "# Saved Inside AgentHub\nNo echo loop")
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
    client = TestClient(app, headers={"X-AgentHub-Token": app.state.api_token})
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
        plugins=[
            CodexAdapter(codex_home=codex_dir),
            ClaudeCodeAdapter(claude_home=claude_dir, claude_json_path=claude_json),
            AntigravityAdapter(gemini_home=gemini_dir),
        ],
    )
    c1 = hub1.reindex_all()
    assert c1["claude"] == 12
    ov1 = hub1.get_overview_stats()
    assert ov1["total_sessions"] == 12
    assert ov1["sessions_by_vendor"]["claude"] == 12

    fresh_claude = ClaudeCodeAdapter(claude_home=claude_dir, claude_json_path=claude_json)

    def _forbid_parse(_path: Path):
        raise AssertionError("Warm boot must NOT re-parse unchanged session JSONL files!")

    fresh_claude._parse_one = _forbid_parse  # type: ignore[method-assign]
    hub2 = HubManager(
        db_file,
        plugins=[
            CodexAdapter(codex_home=codex_dir),
            fresh_claude,
            AntigravityAdapter(gemini_home=gemini_dir),
        ],
    )
    assert hub2.db.has_any_cached_sessions() is True
    c2 = hub2.reindex_all()
    assert c2["claude"] == 12
