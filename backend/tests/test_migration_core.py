"""Dedicated test suite for the Core Cross-Vendor Conversation Conversion & Migration Module."""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path

from app.adapters.antigravity import AntigravityAdapter
from app.adapters.claude_code import ClaudeCodeAdapter
from app.adapters.codex import CodexAdapter
from app.models.ir import (
    EventKind,
    IREvent,
    IRSession,
    MigrationRequest,
    Role,
    TargetSurface,
    Vendor,
)
from app.services.tool_translator import translate_tool_call


def test_source_reading_precision_on_live_data() -> None:
    """Verify live source readers recover Claude parallel tool results, skip Antigravity platform errors,
    and filter Codex ambient browser state blocks without inventing fake tool results.
    """
    # 1. Claude: all active parallel tool_use blocks must have their matching tool_result blocks recovered
    claude_sessions = ClaudeCodeAdapter().load_all_sessions()
    assert len(claude_sessions) >= 10
    claude_unmatched_calls = 0
    for s in claude_sessions:
        calls = {e.tool_call_id for e in s.events if e.kind == EventKind.TOOL_CALL and e.tool_call_id}
        results = {e.tool_call_id for e in s.events if e.kind == EventKind.TOOL_RESULT and e.tool_call_id}
        claude_unmatched_calls += len(calls - results)
    assert claude_unmatched_calls == 0, f"Expected 0 dropped parallel tool results in Claude, got {claude_unmatched_calls}"

    # 2. Antigravity: platform ERROR_MESSAGE and failed stream-retry tool_calls must not pollute context
    agy_sessions = AntigravityAdapter().load_all_sessions()
    assert len(agy_sessions) >= 20
    for s in agy_sessions:
        err_sys = [e for e in s.events if e.kind == EventKind.SYSTEM and (e.text or "").startswith("[Error]")]
        assert err_sys == [], f"Platform error leaked into context of {s.id}"

    # 3. Codex: ambient in-app browser state must not produce empty-call_id orphan tool results
    codex_sessions = CodexAdapter().load_all_sessions()
    assert len(codex_sessions) >= 20
    for s in codex_sessions:
        empty_results = [e for e in s.events if e.kind == EventKind.TOOL_RESULT and not e.tool_call_id]
        assert empty_results == [], f"Codex ambient state leaked as orphan tool_result in {s.id}"


def test_all_14_canonical_tools_and_codex_patch_translation() -> None:
    """Verify argument translation across all 14 canonical tool categories and Codex fileChange/apply_patch."""
    # 1. Codex SQLite fileChange (update + add) -> Claude Edit/Write & Antigravity edit_file/write_file
    codex_fc_update = {
        "changes": [
            {
                "path": "D:\\Proj\\config.yml",
                "kind": {"type": "update", "move_path": None},
                "diff": "@@ -2,3 +2,3 @@\n   # comment\n-  enabled: true\n+  enabled: false\n   port: 8080\n",
            }
        ]
    }
    c_name, c_inp = translate_tool_call("apply_patch", codex_fc_update, Vendor.CLAUDE)
    assert c_name == "Edit"
    assert c_inp["file_path"] == "D:\\Proj\\config.yml"
    assert "enabled: true" in c_inp["old_string"] and "enabled: false" not in c_inp["old_string"]
    assert "enabled: false" in c_inp["new_string"] and "enabled: true" not in c_inp["new_string"]

    a_name, a_inp = translate_tool_call("apply_patch", codex_fc_update, Vendor.ANTIGRAVITY)
    assert a_name == "edit_file"
    assert a_inp["Path"] == "D:\\Proj\\config.yml"
    assert "enabled: true" in a_inp["Target"]
    assert "enabled: false" in a_inp["Replacement"]

    codex_fc_add = {
        "changes": [{"path": "D:\\Proj\\new.md", "kind": {"type": "add"}, "diff": "# Title\nHello\n"}]
    }
    ca_name, ca_inp = translate_tool_call("apply_patch", codex_fc_add, Vendor.CLAUDE)
    assert ca_name == "Write" and ca_inp == {"file_path": "D:\\Proj\\new.md", "content": "# Title\nHello\n"}

    # 2. Codex V4A patch string -> Claude Edit
    v4a = {"patch": "*** Begin Patch\n*** Update File: src/app.py\n@@\n-x = 1\n+x = 2\n*** End Patch"}
    v_name, v_inp = translate_tool_call("apply_patch", v4a, Vendor.CLAUDE)
    assert v_name == "Edit"
    assert v_inp == {"file_path": "src/app.py", "old_string": "x = 1", "new_string": "x = 2"}

    # 3. Remaining 8 categories: Grep, Glob, Agent, SendMessage, Plan, AskUserQuestion, ReadMediaFile, Skill
    g_name, g_inp = translate_tool_call(
        "grep_search",
        {"Query": "def main", "SearchPath": "src", "Includes": ["*.py"], "CaseInsensitive": True},
        Vendor.CLAUDE,
    )
    assert g_name == "Grep"
    assert g_inp == {"pattern": "def main", "path": "src", "glob": "*.py", "-i": True}

    gl_name, gl_inp = translate_tool_call("Glob", {"pattern": "*.ts", "path": "frontend/src"}, Vendor.ANTIGRAVITY)
    assert gl_name == "find_by_name"
    assert gl_inp == {"SearchDirectory": "frontend/src", "Pattern": "*.ts"}

    ag_name, ag_inp = translate_tool_call(
        "invoke_subagent",
        {"TypeName": "research", "Role": "Code Reviewer", "Prompt": "Audit core.py"},
        Vendor.CODEX,
    )
    assert ag_name == "spawn_agent"
    assert ag_inp == {"message": "Audit core.py", "agent_type": "research"}

    sm_name, sm_inp = translate_tool_call(
        "send_message", {"Recipient": "conv-123", "Message": "Proceed"}, Vendor.CLAUDE
    )
    assert sm_name == "SendMessage" and sm_inp == {"to": "conv-123", "message": "Proceed"}

    pl_name, pl_inp = translate_tool_call(
        "TodoWrite",
        {"todos": [{"content": "Fix parser", "status": "completed"}, {"content": "Run tests", "status": "in_progress"}]},
        Vendor.ANTIGRAVITY,
    )
    assert pl_name == "update_steps"
    assert pl_inp["steps"] == [
        {"title": "Fix parser", "status": "done"},
        {"title": "Run tests", "status": "in_progress"},
    ]

    aq_name, aq_inp = translate_tool_call(
        "ask_question",
        {"questions": [{"question": "Target OS?", "is_multi_select": True, "options": ["Windows", "macOS"]}]},
        Vendor.CLAUDE,
    )
    assert aq_name == "AskUserQuestion"
    assert aq_inp["questions"][0]["multiSelect"] is True
    assert [o["label"] for o in aq_inp["questions"][0]["options"]] == ["Windows", "macOS"]

    rm_name, rm_inp = translate_tool_call("view_image", {"path": "D:/a.png"}, Vendor.ANTIGRAVITY)
    assert rm_name == "read_file" and rm_inp == {"Path": "D:/a.png"}

    sk_name, sk_inp = translate_tool_call("Skill", {"skill": "gmail", "args": "inbox"}, Vendor.CODEX)
    assert sk_name == "skill" and sk_inp == {"skill": "gmail", "args": "inbox"}


def test_codex_multiturn_segmentation_semantic_projection_and_empty_compaction(tmp_path: Path) -> None:
    """Verify Codex Desktop migration splits turns properly, projects tools by semantic type,
    and ignores empty compaction markers that lack summary text.
    """
    codex_home = tmp_path / "codex_mt_home"
    codex_home.mkdir(parents=True)
    th_conn = sqlite3.connect(str(codex_home / "thread_history_1.sqlite"))
    th_conn.executescript(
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
    th_conn.commit()
    th_conn.close()

    src = IRSession(
        id="claude-multiturn-src",
        vendor=Vendor.CLAUDE,
        title="Multi-Turn & Semantic Projection Check",
        project_path=str(tmp_path),
        created_at="2026-12-10T06:00:00Z",
        updated_at="2026-12-10T06:10:00Z",
        events=[
            # Turn 1: User + Edit + Assistant
            IREvent(kind=EventKind.MESSAGE, role=Role.USER, text="第一轮：帮我修改配置", timestamp="2026-12-10T06:00:00Z"),
            IREvent(
                kind=EventKind.TOOL_CALL,
                role=Role.ASSISTANT,
                tool_name="Edit",
                canonical_tool="Edit",
                tool_call_id="call_edit_1",
                tool_input={"file_path": "app.py", "old_string": "DEBUG = True", "new_string": "DEBUG = False"},
                timestamp="2026-12-10T06:00:05Z",
            ),
            IREvent(
                kind=EventKind.TOOL_RESULT,
                role=Role.TOOL,
                tool_name="Edit",
                tool_call_id="call_edit_1",
                text="Updated app.py",
                timestamp="2026-12-10T06:00:06Z",
            ),
            IREvent(kind=EventKind.MESSAGE, role=Role.ASSISTANT, text="已修改 DEBUG 配置。", timestamp="2026-12-10T06:00:10Z"),
            # Summary-less compaction marker in the middle MUST NOT wipe Turn 1!
            IREvent(kind=EventKind.COMPACTION, role=Role.SYSTEM, text="Context compaction checkpoint", timestamp="2026-12-10T06:01:00Z"),
            # Turn 2: User + MCP + WebSearch + Bash + Assistant
            IREvent(kind=EventKind.MESSAGE, role=Role.USER, text="第二轮：查文档并跑测试", timestamp="2026-12-10T06:02:00Z"),
            IREvent(
                kind=EventKind.TOOL_CALL,
                role=Role.ASSISTANT,
                tool_name="mcp__github__get_issue",
                canonical_tool="MCP",
                tool_call_id="call_mcp_1",
                tool_input={"issue_number": 42},
                timestamp="2026-12-10T06:02:05Z",
            ),
            IREvent(
                kind=EventKind.TOOL_RESULT,
                role=Role.TOOL,
                tool_name="mcp__github__get_issue",
                tool_call_id="call_mcp_1",
                text='{"title":"Fix migration"}',
                timestamp="2026-12-10T06:02:06Z",
            ),
            IREvent(
                kind=EventKind.TOOL_CALL,
                role=Role.ASSISTANT,
                tool_name="WebSearch",
                canonical_tool="WebSearch",
                tool_call_id="call_ws_1",
                tool_input={"query": "pytest fixtures"},
                timestamp="2026-12-10T06:02:07Z",
            ),
            IREvent(
                kind=EventKind.TOOL_RESULT,
                role=Role.TOOL,
                tool_name="WebSearch",
                tool_call_id="call_ws_1",
                text="Pytest docs summary",
                timestamp="2026-12-10T06:02:08Z",
            ),
            IREvent(
                kind=EventKind.TOOL_CALL,
                role=Role.ASSISTANT,
                tool_name="Read",
                canonical_tool="Read",
                tool_call_id="call_read_1",
                tool_input={"file_path": "app.py", "offset": 1, "limit": 20},
                timestamp="2026-12-10T06:02:09Z",
            ),
            IREvent(
                kind=EventKind.TOOL_RESULT,
                role=Role.TOOL,
                tool_name="Read",
                tool_call_id="call_read_1",
                text="DEBUG = False",
                timestamp="2026-12-10T06:02:10Z",
            ),
            IREvent(kind=EventKind.MESSAGE, role=Role.ASSISTANT, text="第二轮全部完成。", timestamp="2026-12-10T06:02:15Z"),
        ],
    )

    codex_adapter = CodexAdapter(codex_home=codex_home)
    res = codex_adapter.write_migrated_session(
        src,
        MigrationRequest(
            source_vendor=Vendor.CLAUDE,
            source_session_id=src.id,
            target_vendor=Vendor.CODEX,
        ),
        target_home_override=codex_home,
    )
    assert res.warnings == []
    assert res.compaction_applied is False  # Summary-less marker did not truncate Turn 1!

    chk = sqlite3.connect(str(codex_home / "thread_history_1.sqlite"))
    turns = chk.execute(
        "SELECT turn_id, rollout_ordinal, rollout_end_ordinal, first_user_item_id, final_agent_item_id "
        "FROM thread_turns WHERE thread_id=? ORDER BY rollout_ordinal ASC",
        (res.target_session_id,),
    ).fetchall()
    item_types = dict(
        chk.execute(
            "SELECT item_id, item_type FROM thread_items WHERE thread_id=?",
            (res.target_session_id,),
        ).fetchall()
    )
    chk.close()

    assert len(turns) == 2, f"Expected 2 separate turns in thread_turns, got {len(turns)}"
    assert turns[0][2] < turns[1][1]  # Turn 1 closes before Turn 2 opens
    assert turns[0][3] is not None and turns[0][4] is not None
    assert turns[1][3] is not None and turns[1][4] is not None

    assert item_types["call_edit_1"] == "fileChange"
    assert item_types["call_mcp_1"] == "mcpToolCall"
    assert item_types["call_ws_1"] == "webSearch"
    assert item_types["call_read_1"] == "commandExecution"


def test_externalized_large_tool_output_relocated_without_context_bloat(tmp_path: Path) -> None:
    """Verify >30KB external tool-results/*.txt stays external (never stuffed into context)
    while copying the sidecar file to the target session and rewriting the pointer path.
    """
    claude_src_dir = tmp_path / "claude_src" / "projects" / "D--Demo"
    sidecar_src_dir = claude_src_dir / "11111111-1111-4111-8111-111111111111" / "tool-results"
    sidecar_src_dir.mkdir(parents=True)
    big_file = sidecar_src_dir / "big_joblog.txt"
    big_content = "DETAILED_LOG_LINE_0123456789\n" * 2400  # ~69 KB
    big_file.write_text(big_content, encoding="utf-8")

    preview_msg = (
        f"<persisted-output>\n"
        f"Output too large (69.6KB). Full output saved to: {big_file}\n\n"
        f"Preview (first 2KB):\n"
        f"DETAILED_LOG_LINE_0123456789\n...\n"
        f"</persisted-output>"
    )
    src_jsonl = claude_src_dir / "11111111-1111-4111-8111-111111111111.jsonl"
    records = [
        {
            "type": "user",
            "uuid": "u1",
            "parentUuid": None,
            "sessionId": "11111111-1111-4111-8111-111111111111",
            "cwd": str(tmp_path),
            "timestamp": "2026-12-10T07:00:00Z",
            "message": {"role": "user", "content": "Run full simulation log"},
        },
        {
            "type": "assistant",
            "uuid": "a1",
            "parentUuid": "u1",
            "sessionId": "11111111-1111-4111-8111-111111111111",
            "cwd": str(tmp_path),
            "timestamp": "2026-12-10T07:00:02Z",
            "message": {
                "role": "assistant",
                "content": [{"type": "tool_use", "id": "toolu_big_1", "name": "Bash", "input": {"command": "cat job.log"}}],
            },
        },
        {
            "type": "user",
            "uuid": "u2",
            "parentUuid": "a1",
            "sessionId": "11111111-1111-4111-8111-111111111111",
            "cwd": str(tmp_path),
            "timestamp": "2026-12-10T07:00:03Z",
            "message": {
                "role": "user",
                "content": [{"type": "tool_result", "tool_use_id": "toolu_big_1", "content": preview_msg}],
            },
        },
    ]
    src_jsonl.write_text("\n".join(json.dumps(r) for r in records) + "\n", encoding="utf-8")

    c_adapter = ClaudeCodeAdapter(claude_home=tmp_path / "claude_src")
    parsed = c_adapter.load_session("11111111-1111-4111-8111-111111111111")
    assert parsed is not None
    tr_ev = next(e for e in parsed.events if e.kind == EventKind.TOOL_RESULT)
    assert len(tr_ev.text or "") < 1000  # Not bloated in IR!
    assert tr_ev.extra_fields.get("external_output_path") == str(big_file)

    # 1. Migrate Claude -> Codex
    codex_dst = tmp_path / "codex_dst"
    res_codex = CodexAdapter(codex_home=codex_dst).write_migrated_session(
        parsed,
        MigrationRequest(
            source_vendor=Vendor.CLAUDE,
            source_session_id=parsed.id,
            target_vendor=Vendor.CODEX,
            target_cwd=str(tmp_path),
        ),
        target_home_override=codex_dst,
    )
    assert res_codex.external_outputs_relocated == 1
    rollout_text = Path(res_codex.target_path).read_text(encoding="utf-8")
    assert len(rollout_text) < 10_000, "69KB file must NOT be inlined into Codex conversation context!"
    copied_codex_files = list(codex_dst.rglob("big_joblog.txt"))
    assert len(copied_codex_files) == 1
    assert copied_codex_files[0].read_text(encoding="utf-8") == big_content
    assert json.dumps(str(copied_codex_files[0]))[1:-1] in rollout_text

    # 2. Migrate Claude -> Antigravity CLI-only (must NOT create brain/ folder!)
    agy_gem = tmp_path / "agy_dst_gem"
    agy_home = agy_gem / "antigravity"
    agy_home.mkdir(parents=True)
    res_agy_cli = AntigravityAdapter(gemini_home=agy_gem).write_migrated_session(
        parsed,
        MigrationRequest(
            source_vendor=Vendor.CLAUDE,
            source_session_id=parsed.id,
            target_vendor=Vendor.ANTIGRAVITY,
            target_surface=TargetSurface.CLI,
            target_cwd=str(tmp_path),
        ),
        target_home_override=agy_home,
    )
    assert res_agy_cli.external_outputs_relocated == 1
    assert not (agy_home / "brain" / res_agy_cli.target_session_id).exists()
    cli_sidecar = agy_home / "conversations" / f"{res_agy_cli.target_session_id}.tool-results" / "big_joblog.txt"
    assert cli_sidecar.is_file()
    assert cli_sidecar.read_text(encoding="utf-8") == big_content

    agy_conn = sqlite3.connect(res_agy_cli.target_path)
    total_payload_bytes = agy_conn.execute("SELECT SUM(LENGTH(step_payload)) FROM steps").fetchone()[0]
    agy_conn.close()
    assert total_payload_bytes < 2_000, "69KB file must NOT be stuffed into Antigravity steps payload!"

    re_agy = AntigravityAdapter(gemini_home=agy_gem).load_session(res_agy_cli.target_session_id)
    assert re_agy is not None
    agy_tr = next(e for e in re_agy.events if e.kind == EventKind.TOOL_RESULT)
    assert str(cli_sidecar) in (agy_tr.text or "")
    assert len(agy_tr.text or "") < 1_000

    # 3. Migrate Codex -> Claude and verify Claude sidecar tool-results folder relocation
    re_codex = CodexAdapter(codex_home=codex_dst).load_session(res_codex.target_session_id)
    assert re_codex is not None
    claude_dst = tmp_path / "claude_dst"
    res_claude = ClaudeCodeAdapter(claude_home=claude_dst).write_migrated_session(
        re_codex,
        MigrationRequest(
            source_vendor=Vendor.CODEX,
            source_session_id=re_codex.id,
            target_vendor=Vendor.CLAUDE,
            target_cwd=str(tmp_path),
        ),
        target_home_override=claude_dst,
    )
    assert res_claude.external_outputs_relocated == 1
    assert Path(res_claude.target_path).stat().st_size < 5_000
    copied_claude_files = list(claude_dst.rglob("big_joblog.txt"))
    assert len(copied_claude_files) == 1
    assert copied_claude_files[0].read_text(encoding="utf-8") == big_content


def test_codex_desktop_user_image_uses_native_local_image_schema(tmp_path: Path) -> None:
    """Regression test for Codex Desktop Rust serde `ImageReference` error:
    `userMessage.content` in `thread_history_1.sqlite` must emit `{"type": "localImage", "detail": null, "path": "..."}`
    (never `{"type": "image", "image_url": "data:..."}`), and `rollout.jsonl` `UserMessage` must emit `local_image`.
    """
    from app.models.ir import MediaBlock

    codex_home = tmp_path / "codex_img_home"
    codex_home.mkdir(parents=True)
    th_conn = sqlite3.connect(str(codex_home / "thread_history_1.sqlite"))
    th_conn.executescript(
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
    th_conn.commit()
    th_conn.close()

    # 1x1 transparent PNG data URL
    tiny_png_b64 = "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk+A8AAQUBAScY42YAAAAASUVORK5CYII="
    src = IRSession(
        id="agy-with-image",
        vendor=Vendor.ANTIGRAVITY,
        title="Image Deserialization Regression Check",
        project_path=str(tmp_path),
        created_at="2026-12-10T08:00:00Z",
        updated_at="2026-12-10T08:01:00Z",
        events=[
            IREvent(
                kind=EventKind.MESSAGE,
                role=Role.USER,
                text="请看这张业务线截图",
                media=[MediaBlock(media_type="image/png", data_url=f"data:image/png;base64,{tiny_png_b64}")],
                timestamp="2026-12-10T08:00:00Z",
            ),
            IREvent(
                kind=EventKind.MESSAGE,
                role=Role.ASSISTANT,
                text="已收到截图。",
                timestamp="2026-12-10T08:00:05Z",
            ),
        ],
    )

    adapter = CodexAdapter(codex_home=codex_home)
    res = adapter.write_migrated_session(
        src,
        MigrationRequest(
            source_vendor=Vendor.ANTIGRAVITY,
            source_session_id=src.id,
            target_vendor=Vendor.CODEX,
        ),
        target_home_override=codex_home,
    )
    assert res.warnings == []

    chk = sqlite3.connect(str(codex_home / "thread_history_1.sqlite"))
    u_json = chk.execute(
        "SELECT item_json FROM thread_items WHERE thread_id=? AND item_type='userMessage'",
        (res.target_session_id,),
    ).fetchone()[0]
    chk.close()

    u_obj = json.loads(u_json)
    assert "image_url" not in u_json, "Codex Rust serde rejects `image_url` inside stored userMessage!"
    img_blk = next(b for b in u_obj["content"] if b["type"] != "text")
    assert img_blk["type"] == "localImage"
    assert img_blk["detail"] is None
    assert Path(img_blk["path"]).is_file()

    # Verify rollout JSONL uses `local_image` in `event_msg` and `input_image` in `response_item`
    rollout_lines = [
        json.loads(ln) for ln in Path(res.target_path).read_text(encoding="utf-8").splitlines() if ln.strip()
    ]
    ev_um = next(
        x["payload"]["item"]
        for x in rollout_lines
        if x["type"] == "event_msg"
        and x["payload"].get("type") == "item_completed"
        and x["payload"]["item"]["type"] == "UserMessage"
    )
    assert any(b.get("type") == "local_image" and Path(b["path"]).is_file() for b in ev_um["content"])

    re_loaded = adapter.load_session(res.target_session_id)
    assert re_loaded is not None and re_loaded.has_media is True


def test_cas_media_store_zero_sqlite_base64_and_all_6_way_all_position_images(tmp_path: Path) -> None:
    """Verify:
    1. Content-Addressed MediaAssetStore deduplicates identical images by SHA-256, strips base64 from SQLite
       `sessions.full_json`, populates `media_assets` with cloud-sync columns, and serves `/api/media/{asset_id}`.
    2. All 6 cross-vendor migration directions (`Claude <-> Codex <-> Antigravity`) preserve images across ALL 3
       positions: User message, Tool result screenshot, and Assistant reply image (plus Antigravity CLI-only isolation).
    """
    import base64
    from fastapi.testclient import TestClient
    from app.main import create_app
    from app.models.ir import MediaBlock
    from app.services.media_store import resolve_media_bytes

    # 3 distinct valid 1x1 PNG images (different RGB payloads -> 3 distinct SHA-256 hashes)
    png_user = base64.b64decode(
        "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAIAAACQd1PeAAAADElEQVR4nGP4z8AAAAMBAQDJ/pLvAAAAAElFTkSuQmCC"
    )
    png_tool = base64.b64decode(
        "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAIAAACQd1PeAAAADElEQVR4nGNgYPgPAAEDAQAIicLsAAAAAElFTkSuQmCC"
    )
    png_asst = base64.b64decode(
        "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAIAAACQd1PeAAAADElEQVR4nGNg+M8ABAAEAQGA4f0rAAAAAElFTkSuQmCC"
    )

    b64_u = f"data:image/png;base64,{base64.b64encode(png_user).decode('ascii')}"
    b64_t = f"data:image/png;base64,{base64.b64encode(png_tool).decode('ascii')}"
    b64_a = f"data:image/png;base64,{base64.b64encode(png_asst).decode('ascii')}"

    db_file = tmp_path / "cas_hub" / "agenthub.sqlite"
    app = create_app(db_file, auto_index_on_startup=False)
    client = TestClient(app)
    hub = app.state.hub

    def make_rich_media_session(vendor: Vendor, sid: str) -> IRSession:
        return IRSession(
            id=sid,
            vendor=vendor,
            title=f"All-Position Media {vendor.value}",
            project_path=str(tmp_path),
            created_at="2026-12-10T09:00:00Z",
            updated_at="2026-12-10T09:05:00Z",
            has_media=True,
            events=[
                IREvent(
                    index=0,
                    kind=EventKind.MESSAGE,
                    role=Role.USER,
                    text="请看我上传的设计图（附重复图测试去重）",
                    media=[
                        MediaBlock(media_type="image/png", data_url=b64_u, filename="user_design.png"),
                        MediaBlock(media_type="image/png", data_url=b64_u, filename="user_design_dup.png"),
                    ],
                    timestamp="2026-12-10T09:00:00Z",
                ),
                IREvent(
                    index=1,
                    kind=EventKind.TOOL_CALL,
                    role=Role.ASSISTANT,
                    tool_name="mcp__browser__screenshot",
                    canonical_tool="MCP",
                    tool_call_id="call_shot_1",
                    tool_input={"url": "http://localhost:5173"},
                    timestamp="2026-12-10T09:00:02Z",
                ),
                IREvent(
                    index=2,
                    kind=EventKind.TOOL_RESULT,
                    role=Role.TOOL,
                    tool_name="mcp__browser__screenshot",
                    canonical_tool="MCP",
                    tool_call_id="call_shot_1",
                    text="Captured viewport screenshot",
                    media=[MediaBlock(media_type="image/png", data_url=b64_t, filename="tool_shot.png")],
                    timestamp="2026-12-10T09:00:03Z",
                ),
                IREvent(
                    index=3,
                    kind=EventKind.MESSAGE,
                    role=Role.ASSISTANT,
                    text="这是对比分析后的示意图：",
                    media=[MediaBlock(media_type="image/png", data_url=b64_a, filename="asst_diagram.png")],
                    timestamp="2026-12-10T09:00:06Z",
                ),
            ],
        )

    # 1. Verify CAS deduplication, zero base64 in SQLite, cloud sync metadata, and /api/media/{asset_id}
    seed_claude = make_rich_media_session(Vendor.CLAUDE, "seed-claude-cas")
    hub.db.upsert_session(seed_claude)

    stats = hub.db.media_store.get_stats()
    # 4 media blocks total (2 identical user images + 1 tool + 1 assistant) -> must deduplicate to 3 physical files!
    assert stats["asset_count"] == 3
    unsynced = hub.db.list_unsynced_media_assets()
    assert len(unsynced) == 3
    assert all(a["sync_status"] == "local_only" and a["cloud_object_key"] == "" for a in unsynced)

    raw_conn = sqlite3.connect(str(db_file))
    stored_full_json = raw_conn.execute(
        "SELECT full_json FROM sessions WHERE key='claude:seed-claude-cas'"
    ).fetchone()[0]
    raw_conn.close()
    assert "data:image/" not in stored_full_json, "Base64 strings must NEVER be stored inside SQLite full_json!"

    cached = hub.db.get_cached_session(Vendor.CLAUDE, "seed-claude-cas")
    assert cached is not None
    u_asset_id = cached.events[0].media[0].asset_id
    assert u_asset_id and u_asset_id == cached.events[0].media[1].asset_id
    resp_media = client.get(f"/api/media/{u_asset_id}")
    assert resp_media.status_code == 200
    assert resp_media.content == png_user

    # 2. Test ALL 6 cross-vendor directions across ALL 3 positions (User, Tool Result, Assistant)
    pairs = [
        (Vendor.CLAUDE, Vendor.CODEX),
        (Vendor.CLAUDE, Vendor.ANTIGRAVITY),
        (Vendor.CODEX, Vendor.CLAUDE),
        (Vendor.CODEX, Vendor.ANTIGRAVITY),
        (Vendor.ANTIGRAVITY, Vendor.CLAUDE),
        (Vendor.ANTIGRAVITY, Vendor.CODEX),
    ]
    for src_v, dst_v in pairs:
        src_sess = make_rich_media_session(src_v, f"src-{src_v.value}-to-{dst_v.value}")
        hub.db.upsert_session(src_sess)
        clean_cas_sess = hub.db.get_cached_session(src_v, src_sess.id)
        assert clean_cas_sess is not None

        box = tmp_path / f"img6_{src_v.value}_to_{dst_v.value}"
        if dst_v == Vendor.CLAUDE:
            dst_home = box
            dst_home.mkdir(parents=True)
            writer = ClaudeCodeAdapter(claude_home=dst_home)
        elif dst_v == Vendor.CODEX:
            dst_home = box
            dst_home.mkdir(parents=True)
            th_c = sqlite3.connect(str(dst_home / "thread_history_1.sqlite"))
            th_c.executescript(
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
            th_c.commit()
            th_c.close()
            writer = CodexAdapter(codex_home=dst_home)
        else:
            (box / "antigravity").mkdir(parents=True)
            dst_home = box / "antigravity"
            writer = AntigravityAdapter(gemini_home=box)

        res = writer.write_migrated_session(
            clean_cas_sess,
            MigrationRequest(
                source_vendor=src_v,
                source_session_id=clean_cas_sess.id,
                target_vendor=dst_v,
                target_cwd=str(tmp_path),
            ),
            target_home_override=dst_home,
        )
        assert res.warnings == [], f"Unexpected warnings on {src_v}->{dst_v}: {res.warnings}"
        assert res.media_migrated == 4, f"Expected all 4 media blocks migrated on {src_v}->{dst_v}, got {res.media_migrated}"

        re_sess = writer.load_session(res.target_session_id)
        assert re_sess is not None and re_sess.has_media is True

        user_evs = [e for e in re_sess.events if e.kind == EventKind.MESSAGE and e.role == Role.USER and e.media]
        tool_evs = [e for e in re_sess.events if e.kind == EventKind.TOOL_RESULT and e.media]
        asst_evs = [e for e in re_sess.events if e.kind == EventKind.MESSAGE and e.role == Role.ASSISTANT and e.media]

        assert len(user_evs) == 1, f"Missing USER media after {src_v}->{dst_v}"
        assert len(tool_evs) == 1, f"Missing TOOL_RESULT media after {src_v}->{dst_v}"
        assert len(asst_evs) == 1, f"Missing ASSISTANT media after {src_v}->{dst_v}"

        assert resolve_media_bytes(user_evs[0].media[0])[0] == png_user
        assert resolve_media_bytes(tool_evs[0].media[0])[0] == png_tool
        assert resolve_media_bytes(asst_evs[0].media[0])[0] == png_asst

    # 3. Verify Antigravity CLI-only mode with all-position images NEVER creates `brain/<id>`
    agy_cli_box = tmp_path / "agy_cli_media_only"
    agy_cli_home = agy_cli_box / "antigravity"
    agy_cli_home.mkdir(parents=True)
    agy_cli_writer = AntigravityAdapter(gemini_home=agy_cli_box)
    src_for_cli = hub.db.get_cached_session(Vendor.CLAUDE, "seed-claude-cas")
    assert src_for_cli is not None
    res_cli = agy_cli_writer.write_migrated_session(
        src_for_cli,
        MigrationRequest(
            source_vendor=Vendor.CLAUDE,
            source_session_id=src_for_cli.id,
            target_vendor=Vendor.ANTIGRAVITY,
            target_surface=TargetSurface.CLI,
            target_cwd=str(tmp_path),
        ),
        target_home_override=agy_cli_home,
    )
    assert res_cli.media_migrated == 4
    assert not (agy_cli_home / "brain" / res_cli.target_session_id).exists()
    re_cli = agy_cli_writer.load_session(res_cli.target_session_id)
    assert re_cli is not None and re_cli.has_media is True
    assert any(e.kind == EventKind.TOOL_RESULT and e.media for e in re_cli.events)
    assert any(e.kind == EventKind.MESSAGE and e.role == Role.ASSISTANT and e.media for e in re_cli.events)


def test_source_deleted_recycle_bin_multi_device_guard_rescue_and_media_gc(tmp_path: Path) -> None:
    """Verify:
    1. Deleting a session in the source vendor platform moves it to Recycle Bin (`scope='recycle_bin'`)
       on reindex and hides it from the active list (`scope='active'`).
    2. Multi-device / Cloud Sync guard: sessions originating from another `device_id` are NEVER marked
       `source_deleted` when scanning this PC's local vendor folders.
    3. Recycle Bin sessions can still be viewed and cross-vendor migrated to rescue accidental deletions.
    4. Purging / emptying Recycle Bin writes a cloud-sync `tombstone=1` and garbage-collects ONLY
       unreferenced CAS images while preserving shared images referenced by active sessions.
    """
    import base64
    from fastapi.testclient import TestClient
    from app.models.ir import MediaBlock
    from app.services.hub_manager import HubManager

    png_unique = base64.b64decode(
        "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAIAAACQd1PeAAAADElEQVR4nGP4z8AAAAMBAQDJ/pLvAAAAAElFTkSuQmCC"
    )
    png_shared = base64.b64decode(
        "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAIAAACQd1PeAAAADElEQVR4nGNgYPgPAAEDAQAIicLsAAAAAElFTkSuQmCC"
    )
    b64_unique = base64.b64encode(png_unique).decode("ascii")
    b64_shared = base64.b64encode(png_shared).decode("ascii")

    claude_home = tmp_path / "claude_src"
    proj_dir = claude_home / "projects" / "D--LifecycleProj"
    proj_dir.mkdir(parents=True)
    codex_home = tmp_path / "codex_src"
    codex_home.mkdir(parents=True)
    agy_gem = tmp_path / "agy_src"
    (agy_gem / "antigravity").mkdir(parents=True)

    def write_claude_file(sid: str, title: str, b64_list: list[str]) -> Path:
        f = proj_dir / f"{sid}.jsonl"
        content = [{"type": "image", "source": {"type": "base64", "media_type": "image/png", "data": b}} for b in b64_list]
        content.append({"type": "text", "text": title})
        rec = {
            "type": "user",
            "uuid": f"u_{sid}",
            "parentUuid": None,
            "sessionId": sid,
            "cwd": "D:/LifecycleProj",
            "timestamp": "2026-12-10T10:00:00Z",
            "message": {"role": "user", "content": content},
        }
        f.write_text(json.dumps(rec) + "\n", encoding="utf-8")
        return f

    f_keep = write_claude_file("11111111-0000-4000-8000-000000000001", "Session Keep Active", [b64_shared])
    f_del = write_claude_file("22222222-0000-4000-8000-000000000002", "Session To Delete In Claude", [b64_unique, b64_shared])
    assert f_keep.is_file() and f_del.is_file()

    db_path = tmp_path / "data" / "hub_lifecycle.sqlite"
    hub = HubManager(
        db_path,
        claude_adapter=ClaudeCodeAdapter(claude_home=claude_home),
        codex_adapter=CodexAdapter(codex_home=codex_home),
        antigravity_adapter=AntigravityAdapter(gemini_home=agy_gem),
    )

    # Also seed a cloud-synced remote-device Claude session (not on this PC's disk!)
    remote_sess = IRSession(
        id="33333333-0000-4000-8000-000000000003",
        vendor=Vendor.CLAUDE,
        title="Synced From Remote MacBook",
        device_id="macos-macbook-pro-remote99",
        created_at="2026-12-10T10:01:00Z",
        updated_at="2026-12-10T10:01:00Z",
        events=[IREvent(kind=EventKind.MESSAGE, role=Role.USER, text="Remote laptop context")],
    )
    hub.db.upsert_session(remote_sess)
    hub.reindex_all()

    active_before = {s.id for s in hub.search_sessions(scope="active")}
    assert active_before == {
        "11111111-0000-4000-8000-000000000001",
        "22222222-0000-4000-8000-000000000002",
        "33333333-0000-4000-8000-000000000003",
    }
    assert hub.db.media_store.get_stats()["asset_count"] == 2

    # User deletes `f_del` inside Claude Code client, then triggers Reindex in AgentHub!
    f_del.unlink()
    hub.reindex_all([Vendor.CLAUDE])

    active_after = {s.id for s in hub.search_sessions(scope="active")}
    recycle_after = hub.search_sessions(scope="recycle_bin")
    # Local deleted session vanished from active list; remote MacBook session stayed active!
    assert active_after == {
        "11111111-0000-4000-8000-000000000001",
        "33333333-0000-4000-8000-000000000003",
    }
    assert [s.id for s in recycle_after] == ["22222222-0000-4000-8000-000000000002"]
    assert recycle_after[0].is_source_deleted is True

    # Rescue migration: migrate the deleted session out of Recycle Bin into Codex!
    rescued = hub.migrate_session(
        MigrationRequest(
            source_vendor=Vendor.CLAUDE,
            source_session_id="22222222-0000-4000-8000-000000000002",
            target_vendor=Vendor.CODEX,
            target_cwd=str(tmp_path),
        ),
        target_home_override=tmp_path / "rescued_codex",
    )
    assert rescued.events_migrated > 0 and rescued.media_migrated == 2

    # Now empty Recycle Bin via FastAPI router and verify reference-counted Media GC + Tombstone!
    from app.api.routes import create_api_router
    from fastapi import FastAPI

    test_api = FastAPI()
    test_api.include_router(create_api_router(hub))
    client = TestClient(test_api)

    ov1 = client.get("/api/overview").json()
    assert ov1["recycle_bin_count"] == 1

    del_resp = client.delete("/api/recycle-bin")
    assert del_resp.status_code == 200
    del_data = del_resp.json()
    assert del_data["purged_sessions"] == 1
    # Only `png_unique` had 0 remaining references; `png_shared` is still used by Session Keep Active!
    assert del_data["reclaimed_media_assets"] == 1
    assert hub.db.media_store.get_stats()["asset_count"] == 1
    assert hub.search_sessions(scope="recycle_bin") == []

    # Verify cloud-sync tombstone row remains with cleared payload
    raw_c = sqlite3.connect(str(db_path))
    tomb = raw_c.execute(
        "SELECT tombstone, full_json, sync_revision FROM sessions WHERE key='claude:22222222-0000-4000-8000-000000000002'"
    ).fetchone()
    raw_c.close()
    assert tomb is not None and tomb[0] == 1 and tomb[1] is None and tomb[2] >= 2

    # Verify opening a legacy SQLite DB (created before `source_deleted` existed) upgrades cleanly
    legacy_db = tmp_path / "legacy_v1.sqlite"
    lc = sqlite3.connect(str(legacy_db))
    lc.execute(
        "CREATE TABLE sessions (key TEXT PRIMARY KEY, id TEXT, vendor TEXT, title TEXT, updated_at TEXT, summary_json TEXT)"
    )
    lc.execute("CREATE TABLE migration_history (id INTEGER PRIMARY KEY AUTOINCREMENT, created_at TEXT)")
    lc.commit()
    lc.close()
    from app.db.hub_db import HubDatabase

    upgraded = HubDatabase(legacy_db)
    assert upgraded.count_recycle_bin_sessions() == 0
