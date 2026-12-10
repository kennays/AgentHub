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
