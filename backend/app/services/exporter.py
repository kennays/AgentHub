"""High-fidelity session exporter (Markdown, JSON, and ZIP bundle with attachments)."""

from __future__ import annotations

import base64
import io
import json
import zipfile
from pathlib import Path

from app.models.ir import EventKind, IRSession, Role


def render_session_markdown(session: IRSession, *, include_thinking: bool = True, include_tools: bool = True) -> str:
    """Render full IRSession to clean Markdown preserving code, LaTeX math, thinking, and tool calls."""
    lines: list[str] = [
        "---",
        f'title: "{session.title.replace(chr(34), chr(39))}"',
        f"vendor: {session.vendor.value}",
        f"session_id: {session.id}",
        f'project_path: "{session.project_path}"',
        f"model: {session.model or 'unknown'}",
        f"created_at: {session.created_at or ''}",
        f"updated_at: {session.updated_at or ''}",
        "---",
        "",
        f"# {session.title}",
        "",
        f"- **来源平台**: `{session.vendor.value}` | **Session ID**: `{session.id}`",
        f"- **工作目录**: `{session.project_path or '未绑定'}`"
        + (f" (`{session.git_branch}`)" if session.git_branch else ""),
        f"- **模型**: `{session.model or '-'}` | **消息**: {session.message_count} | **思考**: {session.thinking_count} | **工具调用**: {session.tool_call_count}",
        "",
        "---",
        "",
    ]

    for ev in session.events:
        ts_label = f" *({ev.timestamp})*" if ev.timestamp else ""

        if ev.kind == EventKind.COMPACTION:
            lines.extend(
                [
                    f"### 🗜️ 上下文压缩节点{ts_label}",
                    "",
                    "> " + "\n> ".join((ev.text or "Context compacted").splitlines()),
                    "",
                ]
            )
            continue

        if ev.kind == EventKind.THINKING:
            if not include_thinking or not ev.text:
                continue
            lines.extend(
                [
                    "<details>",
                    f"<summary>💭 思考过程{ts_label}</summary>",
                    "",
                    ev.text,
                    "",
                    "</details>",
                    "",
                ]
            )
            continue

        if ev.kind == EventKind.MESSAGE:
            header = "👤 User" if ev.role == Role.USER else ("🤖 Assistant" if ev.role == Role.ASSISTANT else "⚙️ System")
            lines.extend([f"## {header}{ts_label}", ""])
            for idx, mb in enumerate(ev.media):
                if mb.data_url:
                    lines.append(f"![attachment-{idx}]({mb.data_url})")
                elif mb.remote_url:
                    lines.append(f"![attachment-{idx}]({mb.remote_url})")
                elif mb.local_path:
                    lines.append(f"- 📎 附件: `{mb.local_path}`")
                lines.append("")
            if ev.text:
                lines.extend([ev.text, ""])
            continue

        if ev.kind == EventKind.TOOL_CALL:
            if not include_tools:
                continue
            inp_str = (
                json.dumps(ev.tool_input, indent=2, ensure_ascii=False)
                if isinstance(ev.tool_input, dict)
                else str(ev.tool_input or "")
            )
            canon_tag = f" (`{ev.canonical_tool}`)" if ev.canonical_tool else ""
            lines.extend(
                [
                    "<details>",
                    f"<summary>🔧 工具调用: <code>{ev.tool_name}</code>{canon_tag}{ts_label}</summary>",
                    "",
                    "```json",
                    inp_str,
                    "```",
                    "",
                    "</details>",
                    "",
                ]
            )
            continue

        if ev.kind == EventKind.TOOL_RESULT:
            if not include_tools:
                continue
            status_icon = "❌" if ev.is_error else "✅"
            out_preview = ev.text or ""
            lines.extend(
                [
                    "<details>",
                    f"<summary>{status_icon} 工具返回: <code>{ev.tool_name or ev.tool_call_id or 'result'}</code></summary>",
                    "",
                    "```text",
                    out_preview,
                    "```",
                    "",
                    "</details>",
                    "",
                ]
            )

    return "\n".join(lines)


def build_session_zip_bundle(session: IRSession) -> bytes:
    """Export Markdown + normalized IR JSON + extracted binary attachments/artifacts in one ZIP."""
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("conversation.md", render_session_markdown(session).encode("utf-8"))
        zf.writestr("conversation.ir.json", session.model_dump_json(indent=2).encode("utf-8"))

        media_seq = 0
        for ev in session.events:
            for mb in ev.media:
                media_seq += 1
                if mb.local_path and Path(mb.local_path).is_file():
                    p = Path(mb.local_path)
                    zf.writestr(f"attachments/{media_seq:03d}_{p.name}", p.read_bytes())
                elif mb.data_url and ";base64," in mb.data_url:
                    header, _, b64 = mb.data_url.partition(";base64,")
                    ext = ".png" if "png" in header else (".jpg" if "jpeg" in header else ".bin")
                    try:
                        zf.writestr(f"attachments/{media_seq:03d}_inline{ext}", base64.b64decode(b64))
                    except Exception:
                        pass

        for art_str in session.artifacts:
            ap = Path(art_str)
            if ap.is_file() and ap.stat().st_size <= 25 * 1024 * 1024:
                zf.writestr(f"artifacts/{ap.name}", ap.read_bytes())

    return buf.getvalue()
