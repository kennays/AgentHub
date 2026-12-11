"""Claude Code isolated ToolCodec (`Claude native args <-> CanonicalToolInput`).

Strictly handles ONLY Claude Code's native tool argument schemas (`file_path`, `offset`,
`limit`, `old_string`/`new_string`, `edits`, `todos`, `AskUserQuestion`, etc.).
"""

from __future__ import annotations

from typing import Any

from app.models.tool_ir import (
    CanonicalEditHunk,
    CanonicalPlanStep,
    CanonicalQuestionItem,
    CanonicalQuestionOption,
    CanonicalToolInput,
)
from app.vendors.tool_codec import BaseVendorToolCodec, collect_extra_args


class ClaudeToolCodec(BaseVendorToolCodec):
    vendor = "claude"

    def parse_to_canonical(
        self,
        canonical_kind: str,
        raw_name: str,
        inp: dict[str, Any],
        *,
        cwd: str = "",
    ) -> CanonicalToolInput:
        if canonical_kind == "Bash":
            cmd = inp.get("command")
            desc = inp.get("description")
            timeout = inp.get("timeout")
            return CanonicalToolInput(
                tool_kind="Bash",
                command=cmd if isinstance(cmd, str) else None,
                description=desc if isinstance(desc, str) else None,
                timeout_ms=timeout if isinstance(timeout, int) else None,
                extra_args=collect_extra_args(inp, {"command", "description", "timeout"}),
            )

        if canonical_kind == "Read":
            fpath = inp.get("file_path")
            offset = inp.get("offset")
            limit = inp.get("limit")
            return CanonicalToolInput(
                tool_kind="Read",
                path=fpath if isinstance(fpath, str) else None,
                start_line=offset if isinstance(offset, int) else None,
                line_count=limit if isinstance(limit, int) else None,
                extra_args=collect_extra_args(inp, {"file_path", "offset", "limit"}),
            )

        if canonical_kind == "Write":
            fpath = inp.get("file_path")
            content = inp.get("content")
            return CanonicalToolInput(
                tool_kind="Write",
                path=fpath if isinstance(fpath, str) else None,
                content=str(content) if content is not None else None,
                extra_args=collect_extra_args(inp, {"file_path", "content"}),
            )

        if canonical_kind == "Edit":
            fpath = inp.get("file_path")
            hunks: list[CanonicalEditHunk] = []
            if "old_string" in inp and "new_string" in inp and inp["old_string"] is not None and inp["new_string"] is not None:
                hunks.append(CanonicalEditHunk(old_string=str(inp["old_string"]), new_string=str(inp["new_string"])))
            elif isinstance(inp.get("edits"), list):
                for item in inp["edits"]:
                    if isinstance(item, dict) and item.get("old_string") is not None and item.get("new_string") is not None:
                        hunks.append(
                            CanonicalEditHunk(
                                old_string=str(item["old_string"]),
                                new_string=str(item["new_string"]),
                            )
                        )
            return CanonicalToolInput(
                tool_kind="Edit",
                path=fpath if isinstance(fpath, str) else None,
                op_kind="update",
                hunks=hunks,
                extra_args=collect_extra_args(inp, {"file_path", "old_string", "new_string", "edits", "replace_all"}),
            )

        if canonical_kind == "Grep":
            pat = inp.get("pattern")
            spath = inp.get("path")
            glob_val = inp.get("glob")
            globs = [glob_val] if isinstance(glob_val, str) and glob_val else []
            ci = inp.get("-i")
            return CanonicalToolInput(
                tool_kind="Grep",
                pattern=pat if isinstance(pat, str) else None,
                path=spath if isinstance(spath, str) else None,
                include_globs=globs,
                case_insensitive=bool(ci) if ci is not None else None,
                extra_args=collect_extra_args(inp, {"pattern", "path", "glob", "-i"}),
            )

        if canonical_kind == "Glob":
            pat = inp.get("pattern")
            spath = inp.get("path")
            return CanonicalToolInput(
                tool_kind="Glob",
                pattern=pat if isinstance(pat, str) else None,
                path=spath if isinstance(spath, str) else None,
                extra_args=collect_extra_args(inp, {"pattern", "path"}),
            )

        if canonical_kind == "WebSearch":
            q = inp.get("query")
            doms = inp.get("allowed_domains")
            return CanonicalToolInput(
                tool_kind="WebSearch",
                query=q if isinstance(q, str) else None,
                domains=[str(d) for d in doms] if isinstance(doms, list) else [],
                extra_args=collect_extra_args(inp, {"query", "allowed_domains"}),
            )

        if canonical_kind == "WebFetch":
            u = inp.get("url")
            pr = inp.get("prompt")
            return CanonicalToolInput(
                tool_kind="WebFetch",
                url=u if isinstance(u, str) else None,
                prompt=pr if isinstance(pr, str) else None,
                extra_args=collect_extra_args(inp, {"url", "prompt"}),
            )

        if canonical_kind == "Agent":
            pr = inp.get("prompt")
            desc = inp.get("description")
            stype = inp.get("subagent_type")
            return CanonicalToolInput(
                tool_kind="Agent",
                prompt=pr if isinstance(pr, str) else None,
                role=desc if isinstance(desc, str) else None,
                agent_type=stype if isinstance(stype, str) else None,
                extra_args=collect_extra_args(inp, {"prompt", "description", "subagent_type"}),
            )

        if canonical_kind == "SendMessage":
            to_val = inp.get("to")
            msg_val = inp.get("message")
            return CanonicalToolInput(
                tool_kind="SendMessage",
                recipient=to_val if isinstance(to_val, str) else None,
                message=msg_val if isinstance(msg_val, str) else None,
                extra_args=collect_extra_args(inp, {"to", "message"}),
            )

        if canonical_kind == "Plan":
            steps: list[CanonicalPlanStep] = []
            for it in inp.get("todos") or []:
                if isinstance(it, dict) and isinstance(it.get("content"), str) and it["content"].strip():
                    raw_st = str(it.get("status") or "pending").lower()
                    st = "completed" if raw_st in ("completed", "done") else (raw_st if raw_st in ("in_progress", "skipped", "failed") else "pending")
                    steps.append(CanonicalPlanStep(title=it["content"].strip(), status=st))
            return CanonicalToolInput(
                tool_kind="Plan",
                plan_steps=steps,
                extra_args=collect_extra_args(inp, {"todos"}),
            )

        if canonical_kind == "AskUserQuestion":
            questions: list[CanonicalQuestionItem] = []
            for idx, q in enumerate(inp.get("questions") or []):
                if isinstance(q, dict) and isinstance(q.get("question"), str) and q["question"].strip():
                    opts = [
                        CanonicalQuestionOption(
                            label=str(o.get("label") or ""),
                            description=str(o.get("description") or ""),
                        )
                        for o in (q.get("options") or [])
                        if isinstance(o, dict) and o.get("label")
                    ]
                    questions.append(
                        CanonicalQuestionItem(
                            id=f"q_{idx + 1}",
                            header=str(q.get("header") or f"Q{idx + 1}"),
                            question=q["question"].strip(),
                            multi_select=bool(q.get("multiSelect", False)),
                            options=opts,
                        )
                    )
            return CanonicalToolInput(
                tool_kind="AskUserQuestion",
                questions=questions,
                extra_args=collect_extra_args(inp, {"questions"}),
            )

        if canonical_kind == "ReadMediaFile":
            fpath = inp.get("file_path")
            return CanonicalToolInput(
                tool_kind="ReadMediaFile",
                path=fpath if isinstance(fpath, str) else None,
                extra_args=collect_extra_args(inp, {"file_path"}),
            )

        if canonical_kind == "Skill":
            sname = inp.get("skill")
            return CanonicalToolInput(
                tool_kind="Skill",
                skill_name=sname if isinstance(sname, str) else None,
                skill_args=inp.get("args"),
                extra_args=collect_extra_args(inp, {"skill", "args"}),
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
            out: dict[str, Any] = {"command": canonical.command or "", **ex}
            if canonical.description:
                out["description"] = canonical.description
            if canonical.timeout_ms is not None:
                out["timeout"] = canonical.timeout_ms
            return default_target_name, out

        if k == "Read":
            out = {"file_path": canonical.path or "", **ex}
            if canonical.start_line is not None:
                out["offset"] = canonical.start_line
            if canonical.line_count is not None:
                out["limit"] = canonical.line_count
            return default_target_name, out

        if k == "Write":
            return default_target_name, {
                "file_path": canonical.path or "",
                "content": canonical.content if canonical.content is not None else "",
                **ex,
            }

        if k == "Edit":
            fpath = canonical.path or ""
            if canonical.op_kind == "add" and canonical.hunks:
                return "Write", {"file_path": fpath, "content": canonical.hunks[0].new_string}
            if len(canonical.hunks) == 1:
                return default_target_name, {
                    "file_path": fpath,
                    "old_string": canonical.hunks[0].old_string,
                    "new_string": canonical.hunks[0].new_string,
                    **ex,
                }
            if len(canonical.hunks) > 1:
                return "MultiEdit", {
                    "file_path": fpath,
                    "edits": [
                        {"old_string": h.old_string, "new_string": h.new_string}
                        for h in canonical.hunks
                    ],
                    **ex,
                }

        if k == "Grep":
            out = {"pattern": canonical.pattern or "", **ex}
            if canonical.path:
                out["path"] = canonical.path
            if canonical.include_globs:
                out["glob"] = canonical.include_globs[0]
            if canonical.case_insensitive:
                out["-i"] = True
            return default_target_name, out

        if k == "Glob":
            out = {"pattern": canonical.pattern or "*", **ex}
            if canonical.path:
                out["path"] = canonical.path
            return default_target_name, out

        if k == "WebSearch":
            out = {"query": canonical.query or "", **ex}
            if canonical.domains:
                out["allowed_domains"] = list(canonical.domains)
            return default_target_name, out

        if k == "WebFetch":
            out = {"url": canonical.url or "", **ex}
            if canonical.prompt:
                out["prompt"] = canonical.prompt
            return default_target_name, out

        if k == "Agent":
            return default_target_name, {
                "description": canonical.role or "Subagent task",
                "prompt": canonical.prompt or canonical.message or "",
                "subagent_type": canonical.agent_type or "general-purpose",
                **ex,
            }

        if k == "SendMessage":
            return default_target_name, {
                "to": canonical.recipient or "",
                "message": canonical.message or "",
                **ex,
            }

        if k == "Plan":
            return default_target_name, {
                "todos": [
                    {
                        "content": s.title,
                        "status": "pending" if s.status in ("skipped", "failed") else s.status,
                        "activeForm": s.title,
                    }
                    for s in canonical.plan_steps
                ],
                **ex,
            }

        if k == "AskUserQuestion":
            return default_target_name, {
                "questions": [
                    {
                        "question": q.question,
                        "header": q.header[:12],
                        "multiSelect": q.multi_select,
                        "options": [{"label": o.label, "description": o.description} for o in q.options],
                    }
                    for q in canonical.questions
                ],
                **ex,
            }

        if k == "ReadMediaFile":
            return default_target_name, {"file_path": canonical.path or "", **ex}

        if k == "Skill":
            out = {"skill": canonical.skill_name or "", **ex}
            if canonical.skill_args is not None:
                out["args"] = canonical.skill_args
            return default_target_name, out

        return default_target_name, dict(ex)
