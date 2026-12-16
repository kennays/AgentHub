"""Codex isolated ToolCodec (`Codex native args <-> CanonicalToolInput`).

Strictly handles ONLY Codex's native tool argument schemas (`cmd`/`workdir`, `path`/`offset`/`limit`,
V4A `apply_patch` & SQLite `fileChange` `changes`, `grep_files`, `list_dir`, `update_plan`, etc.).
"""

from __future__ import annotations

import re
from typing import Any

from app.models.tool_ir import (
    CanonicalEditHunk,
    CanonicalPlanStep,
    CanonicalQuestionItem,
    CanonicalQuestionOption,
    CanonicalToolInput,
)
from app.vendors.tool_codec import (
    BaseVendorToolCodec,
    collect_extra_args,
    parse_unified_diff_hunks,
    resolve_against_cwd,
)

_V4A_HEADER_RE = re.compile(r"^\*\*\*\s+(Update|Add|Delete)\s+File:\s*(.+)$")


def _parse_v4a_patch(patch_text: str) -> tuple[str, list[CanonicalEditHunk], str]:
    fpath = ""
    op_kind = "update"
    body_lines: list[str] = []
    found_file = False

    for raw_ln in patch_text.splitlines():
        ln = raw_ln.rstrip("\r")
        m = _V4A_HEADER_RE.match(ln.strip())
        if m:
            if found_file:
                break
            found_file = True
            op_kind = m.group(1).lower()
            fpath = m.group(2).strip()
            continue
        if ln.strip() in ("*** Begin Patch", "*** End Patch") or ln.strip().startswith("*** Move to:"):
            continue
        if found_file:
            body_lines.append(ln)

    if not fpath:
        return "", [], "update"
    if op_kind == "add":
        added = "\n".join(ln[1:] if ln.startswith("+") else ln for ln in body_lines)
        return fpath, [CanonicalEditHunk(old_string="", new_string=added)], "add"
    if op_kind == "delete":
        deleted = "\n".join(ln[1:] if ln.startswith("-") else ln for ln in body_lines)
        return fpath, [CanonicalEditHunk(old_string=deleted, new_string="")], "delete"
    return fpath, parse_unified_diff_hunks("\n".join(body_lines)), "update"


def _format_v4a_patch(fpath: str, hunks: list[CanonicalEditHunk], op_kind: str = "update") -> str:
    if op_kind == "add":
        content = hunks[0].new_string if hunks else ""
        plus_lines = "\n".join(f"+{ln}" for ln in content.splitlines())
        return f"*** Begin Patch\n*** Add File: {fpath}\n{plus_lines}\n*** End Patch"
    if op_kind == "delete":
        return f"*** Begin Patch\n*** Delete File: {fpath}\n*** End Patch"
    hunk_blocks: list[str] = []
    for h in hunks:
        minus_part = "\n".join(f"-{ln}" for ln in h.old_string.splitlines())
        plus_part = "\n".join(f"+{ln}" for ln in h.new_string.splitlines())
        parts = ["@@"]
        if minus_part:
            parts.append(minus_part)
        if plus_part:
            parts.append(plus_part)
        hunk_blocks.append("\n".join(parts))
    joined = "\n".join(hunk_blocks) or "@@"
    return f"*** Begin Patch\n*** Update File: {fpath}\n{joined}\n*** End Patch"


def build_file_changes_from_canonical(canonical: CanonicalToolInput | None) -> list[dict[str, Any]]:
    """Project `CanonicalToolInput` (`Edit` or `Write`) into Codex Desktop `thread_items` `fileChange.changes`."""
    if canonical is None or not canonical.valid or not canonical.path:
        return []
    if canonical.tool_kind == "Write":
        return [{"path": canonical.path, "kind": {"type": "add"}, "diff": canonical.content or ""}]
    if canonical.tool_kind != "Edit":
        return []
    if canonical.op_kind == "add":
        return [
            {
                "path": canonical.path,
                "kind": {"type": "add"},
                "diff": canonical.hunks[0].new_string if canonical.hunks else "",
            }
        ]
    if canonical.op_kind == "delete":
        return [
            {
                "path": canonical.path,
                "kind": {"type": "delete"},
                "diff": canonical.hunks[0].old_string if canonical.hunks else "",
            }
        ]
    diff_chunks: list[str] = []
    for h in canonical.hunks:
        o_lines = [f"-{ln}" for ln in h.old_string.splitlines()]
        n_lines = [f"+{ln}" for ln in h.new_string.splitlines()]
        diff_chunks.append("@@\n" + "\n".join(o_lines + n_lines))
    return [
        {
            "path": canonical.path,
            "kind": {"type": "update", "move_path": None},
            "diff": "\n".join(diff_chunks),
        }
    ]


class CodexToolCodec(BaseVendorToolCodec):
    vendor = "codex"

    def parse_to_canonical(
        self,
        canonical_kind: str,
        raw_name: str,
        inp: dict[str, Any],
        *,
        cwd: str = "",
    ) -> CanonicalToolInput:
        if canonical_kind == "Bash":
            cmd = inp.get("cmd") if inp.get("cmd") is not None else inp.get("chars")
            if cmd is None and isinstance(inp.get("command"), list):
                cmd = " ".join(str(x) for x in inp["command"])
            elif cmd is None and isinstance(inp.get("command"), str):
                cmd = inp["command"]
            wdir = inp.get("workdir") or inp.get("cwd")
            return CanonicalToolInput(
                tool_kind="Bash",
                command=cmd if isinstance(cmd, str) else None,
                cwd=wdir if isinstance(wdir, str) else None,
                extra_args=collect_extra_args(inp, {"cmd", "chars", "command", "workdir", "cwd"}),
            )

        if canonical_kind == "Read":
            fpath = inp.get("path")
            offset = inp.get("offset")
            limit = inp.get("limit")
            return CanonicalToolInput(
                tool_kind="Read",
                path=resolve_against_cwd(fpath, cwd) if isinstance(fpath, str) else None,
                start_line=offset if isinstance(offset, int) else None,
                line_count=limit if isinstance(limit, int) else None,
                extra_args=collect_extra_args(inp, {"path", "offset", "limit"}),
            )

        if canonical_kind == "Write":
            fpath = inp.get("path")
            content = inp.get("content")
            return CanonicalToolInput(
                tool_kind="Write",
                path=resolve_against_cwd(fpath, cwd) if isinstance(fpath, str) else None,
                content=str(content) if content is not None else None,
                extra_args=collect_extra_args(inp, {"path", "content"}),
            )

        if canonical_kind == "Edit":
            # 1. Codex SQLite `fileChange`: `{"changes": [{"path": ..., "kind": ..., "diff": ...}]}`
            changes = inp.get("changes")
            if isinstance(changes, list) and changes:
                first = next((c for c in changes if isinstance(c, dict) and c.get("path")), None)
                if first:
                    c_path = str(first["path"])
                    rk = first.get("kind")
                    k_type = str(rk.get("type") if isinstance(rk, dict) else (rk or "update")).lower()
                    diff_str = str(first.get("diff") or "")
                    if k_type == "add":
                        hunks = [CanonicalEditHunk(old_string="", new_string=diff_str)]
                    elif k_type == "delete":
                        hunks = [CanonicalEditHunk(old_string=diff_str, new_string="")]
                    else:
                        hunks = parse_unified_diff_hunks(diff_str) or [
                            CanonicalEditHunk(old_string="", new_string=diff_str)
                        ]
                    return CanonicalToolInput(
                        tool_kind="Edit",
                        path=resolve_against_cwd(c_path, cwd),
                        op_kind=k_type,
                        hunks=hunks,
                        extra_args=collect_extra_args(inp, {"changes"}),
                    )

            # 2. Codex CLI/JSONL V4A `apply_patch`: `{"patch": "*** Begin Patch..."}` (or `input` / `raw_input`)
            patch_s = inp.get("patch") or inp.get("input") or inp.get("raw_input")
            if isinstance(patch_s, str) and "*** " in patch_s:
                p_path, p_hunks, p_kind = _parse_v4a_patch(patch_s)
                return CanonicalToolInput(
                    tool_kind="Edit",
                    path=resolve_against_cwd(p_path, cwd) if p_path else None,
                    op_kind=p_kind,
                    hunks=p_hunks,
                    extra_args=collect_extra_args(inp, {"patch", "input", "raw_input"}),
                )

            return CanonicalToolInput(tool_kind="Edit", extra_args=dict(inp))

        if canonical_kind == "Grep":
            pat = inp.get("pattern")
            spath = inp.get("path")
            inc = inp.get("include")
            return CanonicalToolInput(
                tool_kind="Grep",
                pattern=pat if isinstance(pat, str) else None,
                path=resolve_against_cwd(spath, cwd) if isinstance(spath, str) else None,
                include_globs=[inc] if isinstance(inc, str) and inc else [],
                extra_args=collect_extra_args(inp, {"pattern", "path", "include"}),
            )

        if canonical_kind == "Glob":
            spath = inp.get("path")
            pat = inp.get("pattern")
            return CanonicalToolInput(
                tool_kind="Glob",
                path=resolve_against_cwd(spath, cwd) if isinstance(spath, str) else None,
                pattern=pat if isinstance(pat, str) else None,
                extra_args=collect_extra_args(inp, {"path", "pattern"}),
            )

        if canonical_kind == "WebSearch":
            q = inp.get("query")
            return CanonicalToolInput(
                tool_kind="WebSearch",
                query=q if isinstance(q, str) else None,
                extra_args=collect_extra_args(inp, {"query"}),
            )

        if canonical_kind == "WebFetch":
            u = inp.get("url")
            return CanonicalToolInput(
                tool_kind="WebFetch",
                url=u if isinstance(u, str) else None,
                extra_args=collect_extra_args(inp, {"url"}),
            )

        if canonical_kind == "Agent":
            msg = inp.get("message") or inp.get("prompt")
            atype = inp.get("agent_type")
            return CanonicalToolInput(
                tool_kind="Agent",
                prompt=msg if isinstance(msg, str) else None,
                agent_type=atype if isinstance(atype, str) else None,
                extra_args=collect_extra_args(inp, {"message", "prompt", "agent_type"}),
            )

        if canonical_kind == "SendMessage":
            rid = inp.get("id")
            msg = inp.get("message") or inp.get("input")
            return CanonicalToolInput(
                tool_kind="SendMessage",
                recipient=rid if isinstance(rid, str) else None,
                message=msg if isinstance(msg, str) else None,
                extra_args=collect_extra_args(inp, {"id", "message", "input"}),
            )

        if canonical_kind == "Plan":
            steps: list[CanonicalPlanStep] = []
            for it in inp.get("plan") or []:
                if isinstance(it, dict) and isinstance(it.get("step"), str) and it["step"].strip():
                    raw_st = str(it.get("status") or "pending").lower()
                    st = "completed" if raw_st in ("completed", "done") else (raw_st if raw_st in ("in_progress", "skipped", "failed") else "pending")
                    steps.append(CanonicalPlanStep(title=it["step"].strip(), status=st))
            expl = inp.get("explanation")
            return CanonicalToolInput(
                tool_kind="Plan",
                plan_steps=steps,
                explanation=expl if isinstance(expl, str) else None,
                extra_args=collect_extra_args(inp, {"plan", "explanation"}),
            )

        if canonical_kind == "AskUserQuestion":
            questions: list[CanonicalQuestionItem] = []
            for idx, q in enumerate(inp.get("questions") or []):
                if not isinstance(q, dict):
                    continue
                q_txt = q.get("question") if isinstance(q.get("question"), str) else q.get("title")
                if isinstance(q_txt, str) and q_txt.strip():
                    opts: list[CanonicalQuestionOption] = []
                    for o in q.get("options") or []:
                        if isinstance(o, str) and o.strip():
                            opts.append(CanonicalQuestionOption(label=o.strip()))
                        elif isinstance(o, dict) and o.get("label"):
                            opts.append(
                                CanonicalQuestionOption(
                                    label=str(o["label"]),
                                    description=str(o.get("description") or ""),
                                )
                            )
                    questions.append(
                        CanonicalQuestionItem(
                            id=str(q.get("id") or f"q_{idx + 1}"),
                            header=str(q.get("header") or f"Q{idx + 1}"),
                            question=q_txt.strip(),
                            multi_select=bool(q.get("multi_select", False)),
                            options=opts,
                        )
                    )
            return CanonicalToolInput(
                tool_kind="AskUserQuestion",
                questions=questions,
                extra_args=collect_extra_args(inp, {"questions"}),
            )

        if canonical_kind == "ReadMediaFile":
            fpath = inp.get("path")
            return CanonicalToolInput(
                tool_kind="ReadMediaFile",
                path=resolve_against_cwd(fpath, cwd) if isinstance(fpath, str) else None,
                extra_args=collect_extra_args(inp, {"path"}),
            )

        if canonical_kind == "Skill":
            sname = inp.get("skill") or inp.get("name")
            return CanonicalToolInput(
                tool_kind="Skill",
                skill_name=sname if isinstance(sname, str) else None,
                skill_args=inp.get("args"),
                extra_args=collect_extra_args(inp, {"skill", "name", "args"}),
            )

        return CanonicalToolInput(tool_kind=canonical_kind, extra_args=dict(inp))

    def emit_from_canonical(
        self,
        canonical: CanonicalToolInput,
        *,
        default_target_name: str,
    ) -> tuple[str, dict[str, Any]]:
        k = canonical.tool_kind
        ex = canonical.extra_args

        if k == "Bash":
            out: dict[str, Any] = {"cmd": canonical.command or "", **ex}
            if canonical.cwd:
                out["workdir"] = canonical.cwd
            return default_target_name, out

        if k == "Read":
            out = {"path": canonical.path or "", **ex}
            if canonical.start_line is not None:
                out["offset"] = canonical.start_line
            if canonical.line_count is not None:
                out["limit"] = canonical.line_count
            return default_target_name, out

        if k == "Write":
            return default_target_name, {
                "path": canonical.path or "",
                "content": canonical.content if canonical.content is not None else "",
                **ex,
            }

        if k == "Edit":
            return "apply_patch", {
                "patch": _format_v4a_patch(
                    canonical.path or "",
                    canonical.hunks,
                    canonical.op_kind or "update",
                )
            }

        if k == "Grep":
            out = {"pattern": canonical.pattern or "", **ex}
            if canonical.path:
                out["path"] = canonical.path
            if canonical.include_globs:
                out["include"] = canonical.include_globs[0]
            return default_target_name, out

        if k == "Glob":
            out = {"path": canonical.path or ".", **ex}
            if canonical.pattern:
                out["pattern"] = canonical.pattern
            return default_target_name, out

        if k == "WebSearch":
            return default_target_name, {"query": canonical.query or "", **ex}

        if k == "WebFetch":
            return default_target_name, {"url": canonical.url or "", **ex}

        if k == "Agent":
            out = {"message": canonical.prompt or canonical.message or "", **ex}
            if canonical.agent_type:
                out["agent_type"] = canonical.agent_type
            return default_target_name, out

        if k == "SendMessage":
            return default_target_name, {
                "id": canonical.recipient or "",
                "message": canonical.message or "",
                **ex,
            }

        if k == "Plan":
            out = {
                "plan": [
                    {
                        "step": s.title,
                        "status": "pending" if s.status in ("skipped", "failed") else s.status,
                    }
                    for s in canonical.plan_steps
                ],
                **ex,
            }
            if canonical.explanation:
                out["explanation"] = canonical.explanation
            return default_target_name, out

        if k == "AskUserQuestion":
            return default_target_name, {
                "questions": [
                    {
                        "id": q.id,
                        "header": q.header,
                        "question": q.question,
                        "options": [{"label": o.label, "description": o.description} for o in q.options],
                    }
                    for q in canonical.questions
                ],
                **ex,
            }

        if k == "ReadMediaFile":
            return default_target_name, {"path": canonical.path or "", **ex}

        if k == "Skill":
            out = {"skill": canonical.skill_name or "", **ex}
            if canonical.skill_args is not None:
                out["args"] = canonical.skill_args
            return default_target_name, out

        return default_target_name, dict(ex)


def build_codex_file_changes(
    raw_name: str | None,
    inp: dict[str, Any] | str | None,
    *,
    canonical_input: CanonicalToolInput | None = None,
    source_vendor: str | None = None,
    cwd: str = "",
) -> list[dict[str, Any]]:
    """Project `CanonicalToolInput` (or raw Edit/Write input) into Codex Desktop `fileChange.changes`."""
    if isinstance(inp, dict) and isinstance(inp.get("changes"), list) and inp["changes"]:
        return list(inp["changes"])
    if canonical_input is not None and canonical_input.valid:
        return build_file_changes_from_canonical(canonical_input)
    from app.vendors.tool_translator import emit_target_tool_call  # local: translator is a sibling hub

    _, _, canon = emit_target_tool_call(
        CodexToolCodec.vendor,
        raw_name,
        inp,
        canonical_input=canonical_input,
        source_vendor=source_vendor,
        cwd=cwd,
    )
    return build_file_changes_from_canonical(canon)
