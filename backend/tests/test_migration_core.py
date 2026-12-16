"""Dedicated test suite for the Core Cross-Vendor Conversation Conversion & Migration Module."""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path

from app.models.ir import (
    EventKind,
    IREvent,
    IRSession,
    MigrationRequest,
    Role,
    TargetSurface,
)
from app.vendors.antigravity import AntigravityAdapter
from app.vendors.claude_code import ClaudeCodeAdapter
from app.vendors.codex import CodexAdapter
from app.vendors.ids import BuiltinVendor
from app.vendors.tool_translator import translate_tool_call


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
    c_name, c_inp = translate_tool_call("apply_patch", codex_fc_update, BuiltinVendor.CLAUDE)
    assert c_name == "Edit"
    assert c_inp["file_path"] == "D:\\Proj\\config.yml"
    assert "enabled: true" in c_inp["old_string"] and "enabled: false" not in c_inp["old_string"]
    assert "enabled: false" in c_inp["new_string"] and "enabled: true" not in c_inp["new_string"]

    a_name, a_inp = translate_tool_call("apply_patch", codex_fc_update, BuiltinVendor.ANTIGRAVITY)
    assert a_name == "edit_file"
    assert a_inp["Path"] == "D:\\Proj\\config.yml"
    assert "enabled: true" in a_inp["Target"]
    assert "enabled: false" in a_inp["Replacement"]

    codex_fc_add = {
        "changes": [{"path": "D:\\Proj\\new.md", "kind": {"type": "add"}, "diff": "# Title\nHello\n"}]
    }
    ca_name, ca_inp = translate_tool_call("apply_patch", codex_fc_add, BuiltinVendor.CLAUDE)
    assert ca_name == "Write" and ca_inp == {"file_path": "D:\\Proj\\new.md", "content": "# Title\nHello\n"}

    # 2. Codex V4A patch string -> Claude Edit
    v4a = {"patch": "*** Begin Patch\n*** Update File: src/app.py\n@@\n-x = 1\n+x = 2\n*** End Patch"}
    v_name, v_inp = translate_tool_call("apply_patch", v4a, BuiltinVendor.CLAUDE)
    assert v_name == "Edit"
    assert v_inp == {"file_path": "src/app.py", "old_string": "x = 1", "new_string": "x = 2"}

    # 3. Remaining 8 categories: Grep, Glob, Agent, SendMessage, Plan, AskUserQuestion, ReadMediaFile, Skill
    g_name, g_inp = translate_tool_call(
        "grep_search",
        {"Query": "def main", "SearchPath": "src", "Includes": ["*.py"], "CaseInsensitive": True},
        BuiltinVendor.CLAUDE,
    )
    assert g_name == "Grep"
    assert g_inp == {"pattern": "def main", "path": "src", "glob": "*.py", "-i": True}

    gl_name, gl_inp = translate_tool_call("Glob", {"pattern": "*.ts", "path": "frontend/src"}, BuiltinVendor.ANTIGRAVITY)
    assert gl_name == "find_by_name"
    assert gl_inp == {"SearchDirectory": "frontend/src", "Pattern": "*.ts"}

    ag_name, ag_inp = translate_tool_call(
        "invoke_subagent",
        {"TypeName": "research", "Role": "Code Reviewer", "Prompt": "Audit core.py"},
        BuiltinVendor.CODEX,
    )
    assert ag_name == "spawn_agent"
    assert ag_inp == {"message": "Audit core.py", "agent_type": "research"}

    sm_name, sm_inp = translate_tool_call(
        "send_message", {"Recipient": "conv-123", "Message": "Proceed"}, BuiltinVendor.CLAUDE
    )
    assert sm_name == "SendMessage" and sm_inp == {"to": "conv-123", "message": "Proceed"}

    pl_name, pl_inp = translate_tool_call(
        "TodoWrite",
        {"todos": [{"content": "Fix parser", "status": "completed"}, {"content": "Run tests", "status": "in_progress"}]},
        BuiltinVendor.ANTIGRAVITY,
    )
    assert pl_name == "update_steps"
    assert pl_inp["steps"] == [
        {"title": "Fix parser", "status": "done"},
        {"title": "Run tests", "status": "in_progress"},
    ]

    aq_name, aq_inp = translate_tool_call(
        "ask_question",
        {"questions": [{"question": "Target OS?", "is_multi_select": True, "options": ["Windows", "macOS"]}]},
        BuiltinVendor.CLAUDE,
    )
    assert aq_name == "AskUserQuestion"
    assert aq_inp["questions"][0]["multiSelect"] is True
    assert [o["label"] for o in aq_inp["questions"][0]["options"]] == ["Windows", "macOS"]

    rm_name, rm_inp = translate_tool_call("view_image", {"path": "D:/a.png"}, BuiltinVendor.ANTIGRAVITY)
    assert rm_name == "read_file" and rm_inp == {"Path": "D:/a.png"}

    sk_name, sk_inp = translate_tool_call("Skill", {"skill": "gmail", "args": "inbox"}, BuiltinVendor.CODEX)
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
        vendor=BuiltinVendor.CLAUDE,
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
            source_vendor=BuiltinVendor.CLAUDE,
            source_session_id=src.id,
            target_vendor=BuiltinVendor.CODEX,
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
            source_vendor=BuiltinVendor.CLAUDE,
            source_session_id=parsed.id,
            target_vendor=BuiltinVendor.CODEX,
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
            source_vendor=BuiltinVendor.CLAUDE,
            source_session_id=parsed.id,
            target_vendor=BuiltinVendor.ANTIGRAVITY,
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
            source_vendor=BuiltinVendor.CODEX,
            source_session_id=re_codex.id,
            target_vendor=BuiltinVendor.CLAUDE,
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
        vendor=BuiltinVendor.ANTIGRAVITY,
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
            source_vendor=BuiltinVendor.ANTIGRAVITY,
            source_session_id=src.id,
            target_vendor=BuiltinVendor.CODEX,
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
    from app.models.media import resolve_media_bytes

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
    client = TestClient(app, headers={"X-AgentHub-Token": app.state.api_token})
    hub = app.state.hub

    def make_rich_media_session(vendor: str, sid: str) -> IRSession:
        return IRSession(
            id=sid,
            vendor=vendor,
            title=f"All-Position Media {vendor}",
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
    seed_claude = make_rich_media_session(BuiltinVendor.CLAUDE, "seed-claude-cas")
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

    cached = hub.db.get_cached_session(BuiltinVendor.CLAUDE, "seed-claude-cas")
    assert cached is not None
    u_asset_id = cached.events[0].media[0].asset_id
    assert u_asset_id and u_asset_id == cached.events[0].media[1].asset_id
    resp_media = client.get(f"/api/media/{u_asset_id}")
    assert resp_media.status_code == 200
    assert resp_media.content == png_user

    # 2. Test ALL 6 cross-vendor directions across ALL 3 positions (User, Tool Result, Assistant)
    pairs = [
        (BuiltinVendor.CLAUDE, BuiltinVendor.CODEX),
        (BuiltinVendor.CLAUDE, BuiltinVendor.ANTIGRAVITY),
        (BuiltinVendor.CODEX, BuiltinVendor.CLAUDE),
        (BuiltinVendor.CODEX, BuiltinVendor.ANTIGRAVITY),
        (BuiltinVendor.ANTIGRAVITY, BuiltinVendor.CLAUDE),
        (BuiltinVendor.ANTIGRAVITY, BuiltinVendor.CODEX),
    ]
    for src_v, dst_v in pairs:
        src_sess = make_rich_media_session(src_v, f"src-{src_v.value}-to-{dst_v.value}")
        hub.db.upsert_session(src_sess)
        clean_cas_sess = hub.db.get_cached_session(src_v, src_sess.id)
        assert clean_cas_sess is not None

        box = tmp_path / f"img6_{src_v.value}_to_{dst_v.value}"
        if dst_v == BuiltinVendor.CLAUDE:
            dst_home = box
            dst_home.mkdir(parents=True)
            writer = ClaudeCodeAdapter(claude_home=dst_home)
        elif dst_v == BuiltinVendor.CODEX:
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
    src_for_cli = hub.db.get_cached_session(BuiltinVendor.CLAUDE, "seed-claude-cas")
    assert src_for_cli is not None
    res_cli = agy_cli_writer.write_migrated_session(
        src_for_cli,
        MigrationRequest(
            source_vendor=BuiltinVendor.CLAUDE,
            source_session_id=src_for_cli.id,
            target_vendor=BuiltinVendor.ANTIGRAVITY,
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

    from app.application.hub import HubManager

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
        plugins=[
            ClaudeCodeAdapter(claude_home=claude_home),
            CodexAdapter(codex_home=codex_home),
            AntigravityAdapter(gemini_home=agy_gem),
        ],
    )

    # Also seed a cloud-synced remote-device Claude session (not on this PC's disk!)
    remote_sess = IRSession(
        id="33333333-0000-4000-8000-000000000003",
        vendor=BuiltinVendor.CLAUDE,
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
    hub.reindex_all([BuiltinVendor.CLAUDE])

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
            source_vendor=BuiltinVendor.CLAUDE,
            source_session_id="22222222-0000-4000-8000-000000000002",
            target_vendor=BuiltinVendor.CODEX,
            target_cwd=str(tmp_path),
        ),
        target_home_override=tmp_path / "rescued_codex",
    )
    assert rescued.events_migrated > 0 and rescued.media_migrated == 2

    # Now empty Recycle Bin via FastAPI router and verify reference-counted Media GC + Tombstone!
    from fastapi import FastAPI

    from app.api.routes import create_api_router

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
    from app.infra.hub_db import HubDatabase

    upgraded = HubDatabase(legacy_db)
    assert upgraded.count_recycle_bin_sessions() == 0


def test_read_time_canonical_tool_input_populated_across_all_3_vendors(tmp_path: Path) -> None:
    """Verify Claude, Codex, and Antigravity populate typed `IREvent.canonical_input` AT READ TIME
    while preserving raw `IREvent.tool_input` losslessly.
    """
    # 1. Claude JSONL (including Windows `PowerShell` and `Read`)
    claude_home = tmp_path / "claude_canon"
    pdir = claude_home / "projects" / "D--CanonProj"
    pdir.mkdir(parents=True)
    sid = "aaaaaaaa-bbbb-4ccc-8ddd-eeeeeeeeeeee"
    (pdir / f"{sid}.jsonl").write_text(
        "\n".join(
            [
                json.dumps(
                    {
                        "type": "user",
                        "uuid": "u1",
                        "parentUuid": None,
                        "sessionId": sid,
                        "cwd": "D:\\CanonProj",
                        "timestamp": "2026-12-11T01:00:00Z",
                        "message": {"role": "user", "content": "Check project"},
                    }
                ),
                json.dumps(
                    {
                        "type": "assistant",
                        "uuid": "a1",
                        "parentUuid": "u1",
                        "sessionId": sid,
                        "cwd": "D:\\CanonProj",
                        "timestamp": "2026-12-11T01:00:02Z",
                        "message": {
                            "role": "assistant",
                            "model": "claude-sonnet-4-6",
                            "content": [
                                {
                                    "type": "tool_use",
                                    "id": "toolu_ps_1",
                                    "name": "PowerShell",
                                    "input": {"command": "Get-Location", "description": "Check dir", "timeout": 4000},
                                },
                                {
                                    "type": "tool_use",
                                    "id": "toolu_rd_1",
                                    "name": "Read",
                                    "input": {"file_path": "D:\\CanonProj\\main.py", "offset": 10, "limit": 25},
                                },
                            ],
                        },
                    }
                ),
            ]
        )
        + "\n",
        encoding="utf-8",
    )
    c_sess = ClaudeCodeAdapter(claude_home=claude_home).load_session(sid)
    assert c_sess is not None
    c_calls = [e for e in c_sess.events if e.kind == EventKind.TOOL_CALL]
    assert len(c_calls) == 2
    assert c_calls[0].canonical_tool == "Bash"
    assert c_calls[0].canonical_input is not None and c_calls[0].canonical_input.valid is True
    assert c_calls[0].canonical_input.command == "Get-Location"
    assert c_calls[0].canonical_input.timeout_ms == 4000
    assert c_calls[0].tool_input == {"command": "Get-Location", "description": "Check dir", "timeout": 4000}

    assert c_calls[1].canonical_input is not None and c_calls[1].canonical_input.valid is True
    assert c_calls[1].canonical_input.path == "D:\\CanonProj\\main.py"
    assert c_calls[1].canonical_input.start_line == 10 and c_calls[1].canonical_input.line_count == 25

    # 2. Codex rollout JSONL with relative V4A `apply_patch` resolved against session `cwd`
    codex_home = tmp_path / "codex_canon"
    rdir = codex_home / "sessions" / "2026" / "12" / "11"
    rdir.mkdir(parents=True)
    tid = "019d1111-2222-7333-8444-555555555555"
    (rdir / f"rollout-2026-12-11T01-00-00-{tid}.jsonl").write_text(
        "\n".join(
            [
                json.dumps(
                    {
                        "timestamp": "2026-12-11T01:00:00Z",
                        "type": "session_meta",
                        "payload": {"id": tid, "cwd": "D:\\CanonProj", "history_mode": "legacy"},
                    }
                ),
                json.dumps(
                    {
                        "timestamp": "2026-12-11T01:00:01Z",
                        "type": "response_item",
                        "payload": {
                            "type": "message",
                            "role": "user",
                            "content": [{"type": "input_text", "text": "Patch dotfile"}],
                        },
                    }
                ),
                json.dumps(
                    {
                        "timestamp": "2026-12-11T01:00:02Z",
                        "type": "response_item",
                        "payload": {
                            "type": "custom_tool_call",
                            "call_id": "call_patch_dot",
                            "name": "apply_patch",
                            "input": "*** Begin Patch\n*** Update File: ./src/.env.example\n@@\n-PORT=3000\n+PORT=8765\n*** End Patch",
                        },
                    }
                ),
            ]
        )
        + "\n",
        encoding="utf-8",
    )
    x_sess = CodexAdapter(codex_home=codex_home).load_session(tid)
    assert x_sess is not None
    x_call = next(e for e in x_sess.events if e.kind == EventKind.TOOL_CALL)
    assert x_call.canonical_input is not None and x_call.canonical_input.valid is True
    assert x_call.canonical_input.path == "D:\\CanonProj\\src\\.env.example"
    assert len(x_call.canonical_input.hunks) == 1
    assert x_call.canonical_input.hunks[0].old_string == "PORT=3000"
    assert x_call.canonical_input.hunks[0].new_string == "PORT=8765"

    # 3. Antigravity transcript JSONL
    gem_home = tmp_path / "gem_canon"
    agy_logs = gem_home / "antigravity" / "brain" / sid / ".system_generated" / "logs"
    agy_logs.mkdir(parents=True)
    (agy_logs / "transcript.jsonl").write_text(
        "\n".join(
            [
                json.dumps({"step_index": 0, "type": "USER_INPUT", "status": "DONE", "content": "Read lines"}),
                json.dumps(
                    {
                        "step_index": 1,
                        "type": "PLANNER_RESPONSE",
                        "status": "DONE",
                        "content": "",
                        "tool_calls": [
                            {"name": "read_file", "args": {"Path": "D:/CanonProj/main.py", "StartLine": 5, "EndLine": 14}}
                        ],
                    }
                ),
            ]
        )
        + "\n",
        encoding="utf-8",
    )
    a_sess = AntigravityAdapter(gemini_home=gem_home).load_session(sid)
    assert a_sess is not None
    a_call = next(e for e in a_sess.events if e.kind == EventKind.TOOL_CALL)
    assert a_call.canonical_input is not None and a_call.canonical_input.valid is True
    assert a_call.canonical_input.path == "D:/CanonProj/main.py"
    assert a_call.canonical_input.start_line == 5
    assert a_call.canonical_input.line_count == 10


def test_cursor_4th_vendor_plugin_codec_without_touching_central_code() -> None:
    """Prove adding a 4th vendor (Cursor with `relative_workspace_path`) requires ONLY registering
    an isolated `BaseVendorToolCodec` — zero edits to existing vendor codecs or `tool_translator.py`.
    """
    from typing import Any

    from app.models.tool_ir import CanonicalToolInput
    from app.vendors.tool_codec import BaseVendorToolCodec, collect_extra_args, resolve_against_cwd
    from app.vendors.tool_translator import (
        emit_target_tool_call,
        normalize_source_tool_call,
        register_tool_codec,
        unregister_tool_codec,
    )

    class CursorToolCodec(BaseVendorToolCodec):
        vendor = "cursor"

        def parse_to_canonical(
            self,
            canonical_kind: str,
            raw_name: str,
            inp: dict[str, Any],
            *,
            cwd: str = "",
        ) -> CanonicalToolInput:
            if canonical_kind == "Read":
                rel = inp.get("relative_workspace_path")
                s_line = inp.get("start_line_one_indexed")
                e_line = inp.get("end_line_one_indexed_inclusive")
                l_cnt = (
                    (e_line - s_line + 1)
                    if (isinstance(s_line, int) and isinstance(e_line, int) and e_line >= s_line)
                    else None
                )
                return CanonicalToolInput(
                    tool_kind="Read",
                    path=resolve_against_cwd(rel, cwd) if isinstance(rel, str) else None,
                    start_line=s_line if isinstance(s_line, int) else None,
                    line_count=l_cnt,
                    extra_args=collect_extra_args(
                        inp,
                        {"relative_workspace_path", "start_line_one_indexed", "end_line_one_indexed_inclusive"},
                    ),
                )
            return CanonicalToolInput(tool_kind=canonical_kind, extra_args=dict(inp))

        def emit_from_canonical(
            self,
            canonical: CanonicalToolInput,
            *,
            default_target_name: str,
        ) -> tuple[str, dict[str, Any]]:
            if canonical.tool_kind == "Read":
                out: dict[str, Any] = {"relative_workspace_path": canonical.path or "", **canonical.extra_args}
                if canonical.start_line is not None:
                    out["start_line_one_indexed"] = canonical.start_line
                    if canonical.line_count is not None:
                        out["end_line_one_indexed_inclusive"] = canonical.start_line + canonical.line_count - 1
                return default_target_name, out
            return default_target_name, dict(canonical.extra_args)

    try:
        register_tool_codec(
            "cursor",
            CursorToolCodec(),
            tool_aliases={"Read": ["read_file"]},
            target_names={"Read": "read_file"},
        )

        # Cursor -> CanonicalToolInput (resolves relative_workspace_path against cwd without eating leading dot!)
        cursor_raw = {
            "relative_workspace_path": "./.github/workflows/ci.yml",
            "start_line_one_indexed": 5,
            "end_line_one_indexed_inclusive": 14,
        }
        c_kind, canon = normalize_source_tool_call("cursor", "read_file", cursor_raw, cwd="D:/Work/CursorApp")
        assert c_kind == "Read" and canon.valid is True
        assert canon.path == "D:/Work/CursorApp/.github/workflows/ci.yml"
        assert canon.start_line == 5 and canon.line_count == 10

        # CanonicalToolInput -> Claude, Codex, Antigravity
        cl_name, cl_inp, _ = emit_target_tool_call(BuiltinVendor.CLAUDE, "read_file", cursor_raw, canonical_input=canon)
        assert cl_name == "Read"
        assert cl_inp == {"file_path": "D:/Work/CursorApp/.github/workflows/ci.yml", "offset": 5, "limit": 10}

        cx_name, cx_inp, _ = emit_target_tool_call(BuiltinVendor.CODEX, "read_file", cursor_raw, canonical_input=canon)
        assert cx_name == "read_file"
        assert cx_inp == {"path": "D:/Work/CursorApp/.github/workflows/ci.yml", "offset": 5, "limit": 10}

        ag_name, ag_inp, _ = emit_target_tool_call(BuiltinVendor.ANTIGRAVITY, "read_file", cursor_raw, canonical_input=canon)
        assert ag_name == "read_file"
        assert ag_inp == {"Path": "D:/Work/CursorApp/.github/workflows/ci.yml", "StartLine": 5, "EndLine": 14}

        # Reverse direction: Claude `Read` -> Cursor `read_file`
        cur_name, cur_inp, _ = emit_target_tool_call(
            "cursor",
            "Read",
            {"file_path": "D:/Work/CursorApp/app.ts", "offset": 1, "limit": 30},
            source_vendor=BuiltinVendor.CLAUDE,
        )
        assert cur_name == "read_file"
        assert cur_inp == {
            "relative_workspace_path": "D:/Work/CursorApp/app.ts",
            "start_line_one_indexed": 1,
            "end_line_one_indexed_inclusive": 30,
        }
    finally:
        unregister_tool_codec("cursor")


def test_mandatory_field_gate_drift_alert_and_raw_passthrough_fallback(tmp_path: Path) -> None:
    """Verify unmapped future parameter names trigger `unmapped_tool_param` SchemaDrift notices
    and safely fall back to raw passthrough instead of emitting broken empty `{"path": ""}` calls.
    """
    from app.core.schema_tolerant import DRIFT_REGISTRY
    from app.vendors.tool_translator import normalize_source_tool_call

    DRIFT_REGISTRY.clear()

    # Simulate a future Claude Code upgrade renaming `file_path` -> `future_target_uri_2028`
    unmapped_raw = {"future_target_uri_2028": "file:///D:/Work/app.py", "encoding": "utf-8"}
    kind, canon = normalize_source_tool_call("claude", "Read", unmapped_raw, cwd="D:/Work")
    assert kind == "Read"
    assert canon.valid is False
    assert canon.missing_fields == ["path"]

    notices = [d for d in DRIFT_REGISTRY.list_notices(vendor="claude") if d["kind"] == "unmapped_tool_param"]
    assert len(notices) == 1
    assert "future_target_uri_2028" in notices[0]["sample_keys"]

    # Migrate a session containing this unmapped-param tool call to Codex AND Antigravity
    src = IRSession(
        id="claude-unmapped-param-src",
        vendor=BuiltinVendor.CLAUDE,
        title="Unmapped Tool Param Fallback Test",
        project_path="D:/Work",
        created_at="2026-12-11T02:00:00Z",
        updated_at="2026-12-11T02:01:00Z",
        events=[
            IREvent(kind=EventKind.MESSAGE, role=Role.USER, text="Read app.py"),
            IREvent(
                kind=EventKind.TOOL_CALL,
                role=Role.ASSISTANT,
                tool_name="Read",
                canonical_tool="Read",
                canonical_input=canon,
                tool_call_id="call_unmapped_1",
                tool_input=unmapped_raw,
            ),
            IREvent(
                kind=EventKind.TOOL_RESULT,
                role=Role.TOOL,
                tool_name="Read",
                tool_call_id="call_unmapped_1",
                text="print('ok')",
            ),
        ],
    )

    codex_dir = tmp_path / "codex_fallback"
    res_codex = CodexAdapter(codex_home=codex_dir).write_migrated_session(
        src,
        MigrationRequest(
            source_vendor=BuiltinVendor.CLAUDE,
            source_session_id=src.id,
            target_vendor=BuiltinVendor.CODEX,
            target_surface=TargetSurface.CLI,
            target_cwd=str(tmp_path),
        ),
        target_home_override=codex_dir,
    )
    assert any("缺少标准必填参数 (path)" in w for w in res_codex.warnings)
    rollout_lines = [json.loads(ln) for ln in Path(res_codex.target_path).read_text(encoding="utf-8").splitlines() if ln.strip()]
    fn_call = next(
        r["payload"]
        for r in rollout_lines
        if r.get("type") == "response_item" and r.get("payload", {}).get("type") == "function_call"
    )
    # MUST NOT be `read_file({"path": ""})`! Must preserve raw `Read` + original `future_target_uri_2028`!
    assert fn_call["name"] == "Read"
    assert json.loads(fn_call["arguments"]) == unmapped_raw

    agy_dir = tmp_path / "agy_fallback" / "antigravity"
    res_agy = AntigravityAdapter(gemini_home=tmp_path / "agy_fallback").write_migrated_session(
        src,
        MigrationRequest(
            source_vendor=BuiltinVendor.CLAUDE,
            source_session_id=src.id,
            target_vendor=BuiltinVendor.ANTIGRAVITY,
            target_surface=TargetSurface.BOTH,
            target_cwd=str(tmp_path),
        ),
        target_home_override=agy_dir,
    )
    assert any("缺少标准必填参数 (path)" in w for w in res_agy.warnings)
    transcript_path = agy_dir / "brain" / res_agy.target_session_id / ".system_generated" / "logs" / "transcript.jsonl"
    t_steps = [json.loads(ln) for ln in transcript_path.read_text(encoding="utf-8").splitlines() if ln.strip()]
    planner_tc = next(s["tool_calls"][0] for s in t_steps if s.get("tool_calls"))
    assert planner_tc["name"] == "Read"
    assert planner_tc["args"] == unmapped_raw
