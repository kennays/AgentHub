"""Antigravity isolated ToolCodec (`Antigravity native args <-> CanonicalToolInput`).

Strictly handles ONLY Antigravity's native tool argument schemas (`CommandLine`/`toolSummary`,
`Path`/`StartLine`/`EndLine`, `Target`/`Replacement`/`Edits`, `Query`/`SearchPath`/`Includes`,
`SearchDirectory`/`Pattern`, `TypeName`/`Role`/`Prompt`, `Recipient`/`Message`, `steps`/`focus`, etc.).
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


class AntigravityToolCodec(BaseVendorToolCodec):
    vendor = "antigravity"

    def parse_to_canonical(
        self,
        canonical_kind: str,
        raw_name: str,
        inp: dict[str, Any],
        *,
        cwd: str = "",
    ) -> CanonicalToolInput:
        if canonical_kind == "Bash":
            cmd = inp.get("CommandLine")
            desc = inp.get("toolSummary")
            wait_ms = inp.get("WaitMsBeforeAsync")
            wdir = inp.get("Cwd")
            return CanonicalToolInput(
                tool_kind="Bash",
                command=cmd if isinstance(cmd, str) else None,
                cwd=wdir if isinstance(wdir, str) else None,
                description=desc if isinstance(desc, str) else None,
                timeout_ms=wait_ms if isinstance(wait_ms, int) else None,
                extra_args=collect_extra_args(
                    inp, {"CommandLine", "toolSummary", "WaitMsBeforeAsync", "Cwd"}
                ),
            )

        if canonical_kind == "Read":
            fpath = inp.get("Path") or inp.get("AbsolutePath") or inp.get("TargetFile")
            start = inp.get("StartLine")
            end = inp.get("EndLine")
            line_cnt = (end - start + 1) if (isinstance(start, int) and isinstance(end, int) and end >= start) else None
            return CanonicalToolInput(
                tool_kind="Read",
                path=fpath if isinstance(fpath, str) else None,
                start_line=start if isinstance(start, int) else None,
                line_count=line_cnt,
                extra_args=collect_extra_args(
                    inp, {"Path", "AbsolutePath", "TargetFile", "StartLine", "EndLine"}
                ),
            )

        if canonical_kind == "Write":
            fpath = inp.get("Path") or inp.get("TargetFile")
            content = inp.get("Content") if inp.get("Content") is not None else inp.get("CodeContent")
            return CanonicalToolInput(
                tool_kind="Write",
                path=fpath if isinstance(fpath, str) else None,
                content=str(content) if content is not None else None,
                extra_args=collect_extra_args(
                    inp, {"Path", "TargetFile", "Content", "CodeContent", "Overwrite"}
                ),
            )

        if canonical_kind == "Edit":
            fpath = inp.get("Path") or inp.get("TargetFile")
            hunks: list[CanonicalEditHunk] = []
            t_val = inp.get("Target") if inp.get("Target") is not None else inp.get("TargetContent")
            r_val = inp.get("Replacement") if inp.get("Replacement") is not None else inp.get("ReplacementContent")
            if t_val is not None and r_val is not None:
                hunks.append(CanonicalEditHunk(old_string=str(t_val), new_string=str(r_val)))
            else:
                chunks = inp.get("Edits") or inp.get("ReplacementChunks")
                if isinstance(chunks, list):
                    for ch in chunks:
                        if isinstance(ch, dict):
                            ct = ch.get("Target") if ch.get("Target") is not None else ch.get("TargetContent")
                            cr = ch.get("Replacement") if ch.get("Replacement") is not None else ch.get("ReplacementContent")
                            if ct is not None and cr is not None:
                                hunks.append(CanonicalEditHunk(old_string=str(ct), new_string=str(cr)))
            return CanonicalToolInput(
                tool_kind="Edit",
                path=fpath if isinstance(fpath, str) else None,
                op_kind="update",
                hunks=hunks,
                extra_args=collect_extra_args(
                    inp,
                    {
                        "Path", "TargetFile", "Target", "Replacement",
                        "TargetContent", "ReplacementContent", "Edits", "ReplacementChunks",
                    },
                ),
            )

        if canonical_kind == "Grep":
            pat = inp.get("Query")
            spath = inp.get("SearchPath")
            inc = inp.get("Includes")
            globs = [str(x) for x in inc] if isinstance(inc, list) else ([inc] if isinstance(inc, str) and inc else [])
            ci = inp.get("CaseInsensitive")
            return CanonicalToolInput(
                tool_kind="Grep",
                pattern=pat if isinstance(pat, str) else None,
                path=spath if isinstance(spath, str) else None,
                include_globs=globs,
                case_insensitive=bool(ci) if ci is not None else None,
                extra_args=collect_extra_args(
                    inp,
                    {"Query", "SearchPath", "Includes", "CaseInsensitive", "FixedStrings", "IsRegex", "MatchPerLine"},
                ),
            )

        if canonical_kind == "Glob":
            spath = inp.get("SearchDirectory") or inp.get("FolderPath")
            pat = inp.get("Pattern")
            exts = inp.get("Extensions")
            if not pat and isinstance(exts, list) and exts:
                pat = f"*.{exts[0]}" if len(exts) == 1 else f"*.{{{','.join(str(e) for e in exts)}}}"
            return CanonicalToolInput(
                tool_kind="Glob",
                path=spath if isinstance(spath, str) else None,
                pattern=pat if isinstance(pat, str) else None,
                extra_args=collect_extra_args(
                    inp, {"SearchDirectory", "FolderPath", "Pattern", "Extensions", "MaxDepth", "FullPath"}
                ),
            )

        if canonical_kind == "WebSearch":
            q = inp.get("query") if inp.get("query") is not None else inp.get("Query")
            dom = inp.get("domain")
            return CanonicalToolInput(
                tool_kind="WebSearch",
                query=q if isinstance(q, str) else None,
                domains=[dom] if isinstance(dom, str) and dom else [],
                extra_args=collect_extra_args(inp, {"query", "Query", "domain"}),
            )

        if canonical_kind == "WebFetch":
            u = inp.get("Url") if inp.get("Url") is not None else inp.get("url")
            return CanonicalToolInput(
                tool_kind="WebFetch",
                url=u if isinstance(u, str) else None,
                extra_args=collect_extra_args(inp, {"Url", "url"}),
            )

        if canonical_kind == "Agent":
            pr = inp.get("Prompt")
            role = inp.get("Role")
            tname = inp.get("TypeName")
            return CanonicalToolInput(
                tool_kind="Agent",
                prompt=pr if isinstance(pr, str) else None,
                role=role if isinstance(role, str) else None,
                agent_type=tname if isinstance(tname, str) else None,
                extra_args=collect_extra_args(inp, {"Prompt", "Role", "TypeName"}),
            )

        if canonical_kind == "SendMessage":
            rec = inp.get("Recipient")
            msg = inp.get("Message")
            return CanonicalToolInput(
                tool_kind="SendMessage",
                recipient=rec if isinstance(rec, str) else None,
                message=msg if isinstance(msg, str) else None,
                extra_args=collect_extra_args(inp, {"Recipient", "Message"}),
            )

        if canonical_kind == "Plan":
            steps: list[CanonicalPlanStep] = []
            if isinstance(inp.get("steps"), list):
                for it in inp["steps"]:
                    if isinstance(it, dict) and isinstance(it.get("title"), str) and it["title"].strip():
                        raw_st = str(it.get("status") or "pending").lower()
                        st = "completed" if raw_st in ("done", "completed") else (raw_st if raw_st in ("in_progress", "skipped", "failed") else "pending")
                        steps.append(CanonicalPlanStep(title=it["title"].strip(), status=st))
            elif isinstance(inp.get("focus"), str) and inp["focus"].strip():
                steps.append(CanonicalPlanStep(title=inp["focus"].strip(), status="in_progress"))
            elif isinstance(inp.get("Action"), str):
                act = inp["Action"].strip()
                tid = str(inp.get("TaskId") or "").strip()
                steps.append(CanonicalPlanStep(title=f"task:{act}" + (f" ({tid})" if tid else ""), status="in_progress"))
            return CanonicalToolInput(
                tool_kind="Plan",
                plan_steps=steps,
                extra_args=collect_extra_args(inp, {"steps", "focus", "Action", "TaskId", "Input"}),
            )

        if canonical_kind == "AskUserQuestion":
            questions: list[CanonicalQuestionItem] = []
            for idx, q in enumerate(inp.get("questions") or []):
                if isinstance(q, dict) and isinstance(q.get("question"), str) and q["question"].strip():
                    opts: list[CanonicalQuestionOption] = []
                    for opt in q.get("options") or []:
                        if isinstance(opt, str) and opt.strip():
                            opts.append(CanonicalQuestionOption(label=opt.strip()))
                        elif isinstance(opt, dict) and opt.get("label"):
                            opts.append(
                                CanonicalQuestionOption(
                                    label=str(opt["label"]),
                                    description=str(opt.get("description") or ""),
                                )
                            )
                    questions.append(
                        CanonicalQuestionItem(
                            id=f"q_{idx + 1}",
                            header=f"Q{idx + 1}",
                            question=q["question"].strip(),
                            multi_select=bool(q.get("is_multi_select", False)),
                            options=opts,
                        )
                    )
            return CanonicalToolInput(
                tool_kind="AskUserQuestion",
                questions=questions,
                extra_args=collect_extra_args(inp, {"questions"}),
            )

        if canonical_kind == "ReadMediaFile":
            fpath = inp.get("Path")
            return CanonicalToolInput(
                tool_kind="ReadMediaFile",
                path=fpath if isinstance(fpath, str) else None,
                extra_args=collect_extra_args(inp, {"Path"}),
            )

        if canonical_kind == "Skill":
            sname = inp.get("skill") or inp.get("Skill")
            return CanonicalToolInput(
                tool_kind="Skill",
                skill_name=sname if isinstance(sname, str) else None,
                skill_args=inp.get("args"),
                extra_args=collect_extra_args(inp, {"skill", "Skill", "args"}),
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
            return default_target_name, {
                "CommandLine": canonical.command or "",
                "toolSummary": canonical.description or "Command execution",
                "WaitMsBeforeAsync": canonical.timeout_ms if isinstance(canonical.timeout_ms, int) else 5000,
                **ex,
            }

        if k == "Read":
            out: dict[str, Any] = {"Path": canonical.path or "", **ex}
            if canonical.start_line is not None:
                out["StartLine"] = canonical.start_line
                if canonical.line_count is not None:
                    out["EndLine"] = canonical.start_line + canonical.line_count - 1
            return default_target_name, out

        if k == "Write":
            return default_target_name, {
                "Path": canonical.path or "",
                "Content": canonical.content if canonical.content is not None else "",
                "Overwrite": True,
                **ex,
            }

        if k == "Edit":
            fpath = canonical.path or ""
            if canonical.op_kind == "add" and canonical.hunks:
                return "write_file", {
                    "Path": fpath,
                    "Content": canonical.hunks[0].new_string,
                    "Overwrite": True,
                }
            if len(canonical.hunks) == 1:
                return default_target_name, {
                    "Path": fpath,
                    "Target": canonical.hunks[0].old_string,
                    "Replacement": canonical.hunks[0].new_string,
                    **ex,
                }
            if len(canonical.hunks) > 1:
                return default_target_name, {
                    "Path": fpath,
                    "Edits": [
                        {"Target": h.old_string, "Replacement": h.new_string}
                        for h in canonical.hunks
                    ],
                    **ex,
                }

        if k == "Grep":
            out = {"Query": canonical.pattern or "", "SearchPath": canonical.path or ".", **ex}
            if canonical.include_globs:
                out["Includes"] = list(canonical.include_globs)
            if canonical.case_insensitive is not None:
                out["CaseInsensitive"] = canonical.case_insensitive
            return default_target_name, out

        if k == "Glob":
            return default_target_name, {
                "SearchDirectory": canonical.path or ".",
                "Pattern": canonical.pattern or "*",
                **ex,
            }

        if k == "WebSearch":
            out = {"query": canonical.query or "", **ex}
            if canonical.domains:
                out["domain"] = canonical.domains[0]
            return default_target_name, out

        if k == "WebFetch":
            return default_target_name, {"Url": canonical.url or "", **ex}

        if k == "Agent":
            return default_target_name, {
                "TypeName": canonical.agent_type or "self",
                "Role": canonical.role or "Subagent Worker",
                "Prompt": canonical.prompt or canonical.message or "",
                **ex,
            }

        if k == "SendMessage":
            return default_target_name, {
                "Recipient": canonical.recipient or "",
                "Message": canonical.message or "",
                **ex,
            }

        if k == "Plan":
            return default_target_name, {
                "steps": [
                    {
                        "title": s.title,
                        "status": "done" if s.status == "completed" else s.status,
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
                        "is_multi_select": q.multi_select,
                        "options": [o.label for o in q.options],
                    }
                    for q in canonical.questions
                ],
                **ex,
            }

        if k == "ReadMediaFile":
            return default_target_name, {"Path": canonical.path or "", **ex}

        if k == "Skill":
            out = {"skill": canonical.skill_name or "", **ex}
            if canonical.skill_args is not None:
                out["args"] = canonical.skill_args
            return default_target_name, out

        return default_target_name, dict(ex)
