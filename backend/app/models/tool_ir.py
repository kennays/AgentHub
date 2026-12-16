"""Vendor-agnostic Canonical Tool Parameter IR & Mandatory-Field Integrity Gate.

Eliminates heuristic field-name guessing across vendors by normalizing tool inputs
into a strict hub-and-spoke schema AT READ TIME inside each source vendor's `ToolCodec`,
while preserving raw `tool_input` losslessly on `IREvent`.
"""

from __future__ import annotations

from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from app.core.schema_tolerant import DRIFT_REGISTRY


class _FlexibleToolModel(BaseModel):
    model_config = ConfigDict(extra="allow")


class CanonicalEditHunk(_FlexibleToolModel):
    old_string: str = ""
    new_string: str = ""


class CanonicalPlanStep(_FlexibleToolModel):
    title: str
    status: str = "pending"  # "pending" | "in_progress" | "completed" | "skipped" | "failed"


class CanonicalQuestionOption(_FlexibleToolModel):
    label: str
    description: str = ""


class CanonicalQuestionItem(_FlexibleToolModel):
    id: str = "q_1"
    header: str = "Q1"
    question: str
    multi_select: bool = False
    options: list[CanonicalQuestionOption] = Field(default_factory=list)


class CanonicalToolInput(_FlexibleToolModel):
    """Normalized vendor-independent tool arguments attached to `IREvent.canonical_input`."""

    tool_kind: str
    valid: bool = True
    missing_fields: list[str] = Field(default_factory=list)

    # 1. Bash
    command: str | None = None
    cwd: str | None = None
    description: str | None = None
    timeout_ms: int | None = None

    # 2/3/4/5/6/13. File or directory target path (resolved by source vendor codec)
    path: str | None = None

    # 2. Read (normalized 1-based line numbers)
    start_line: int | None = None
    line_count: int | None = None

    # 3. Write
    content: str | None = None

    # 4. Edit
    op_kind: str | None = None  # "update" | "add" | "delete"
    hunks: list[CanonicalEditHunk] = Field(default_factory=list)

    # 5/6. Grep & Glob
    pattern: str | None = None
    include_globs: list[str] = Field(default_factory=list)
    case_insensitive: bool | None = None

    # 7/8. WebSearch & WebFetch
    query: str | None = None
    domains: list[str] = Field(default_factory=list)
    url: str | None = None
    prompt: str | None = None

    # 9/10. Agent & SendMessage
    agent_type: str | None = None
    role: str | None = None
    recipient: str | None = None
    message: str | None = None

    # 11. Plan
    plan_steps: list[CanonicalPlanStep] = Field(default_factory=list)
    explanation: str | None = None

    # 12. AskUserQuestion
    questions: list[CanonicalQuestionItem] = Field(default_factory=list)

    # 14. Skill
    skill_name: str | None = None
    skill_args: Any = None

    # Unconsumed source-vendor extension parameters preserved losslessly
    extra_args: dict[str, Any] = Field(default_factory=dict)


def _non_empty_str(val: Any) -> bool:
    return isinstance(val, str) and bool(val.strip())


def validate_canonical_tool_input(
    canonical: CanonicalToolInput,
    *,
    source_vendor: str = "",
    raw_tool_name: str = "",
    raw_input: dict[str, Any] | None = None,
    record_drift: bool = True,
) -> CanonicalToolInput:
    """Enforce per-category mandatory semantic fields so unmapped parameters NEVER silently become empty strings.

    If a required field is missing (e.g. a new vendor like Cursor uses `relative_workspace_path` or a vendor
    upgrade renames `file_path` -> `target_uri`), marks `canonical.valid = False`, records `missing_fields`,
    and emits a `SchemaDriftRegistry` notice so target emitters safely fall back to raw passthrough.
    """
    kind = canonical.tool_kind
    if kind in ("Custom", "MCP"):
        canonical.valid = True
        canonical.missing_fields = []
        return canonical

    missing: list[str] = []

    if kind == "Bash":
        if not _non_empty_str(canonical.command):
            missing.append("command")
    elif kind == "Read":
        if not _non_empty_str(canonical.path):
            missing.append("path")
    elif kind == "Write":
        if not _non_empty_str(canonical.path):
            missing.append("path")
        if canonical.content is None:
            missing.append("content")
    elif kind == "Edit":
        if not _non_empty_str(canonical.path):
            missing.append("path")
        if canonical.op_kind != "delete" and not canonical.hunks:
            missing.append("hunks")
    elif kind == "Grep":
        if not _non_empty_str(canonical.pattern):
            missing.append("pattern")
    elif kind == "Glob":
        # Empty dict `{}` legitimately means list current directory `.`;
        # non-empty dict where neither `path` nor `pattern` was extracted indicates unmapped fields!
        if not _non_empty_str(canonical.path) and not _non_empty_str(canonical.pattern):
            if raw_input:
                missing.append("path_or_pattern")
            else:
                canonical.path = "."
    elif kind == "WebSearch":
        if not _non_empty_str(canonical.query):
            missing.append("query")
    elif kind == "WebFetch":
        if not _non_empty_str(canonical.url):
            missing.append("url")
    elif kind == "Agent":
        if not _non_empty_str(canonical.prompt) and not _non_empty_str(canonical.message):
            missing.append("prompt")
    elif kind == "SendMessage":
        if not _non_empty_str(canonical.message):
            missing.append("message")
    elif kind == "Plan":
        if not canonical.plan_steps:
            missing.append("plan_steps")
    elif kind == "AskUserQuestion":
        if not canonical.questions:
            missing.append("questions")
    elif kind == "ReadMediaFile":
        if not _non_empty_str(canonical.path):
            missing.append("path")
    elif kind == "Skill":
        if not _non_empty_str(canonical.skill_name):
            missing.append("skill_name")

    canonical.missing_fields = missing
    canonical.valid = len(missing) == 0

    if missing and record_drift and source_vendor and raw_input:
        DRIFT_REGISTRY.record(
            vendor=source_vendor,
            component=f"{source_vendor}.tool_codec.{kind}",
            kind="unmapped_tool_param",
            identifier=f"{raw_tool_name or kind}:missing[{','.join(missing)}]",
            sample_keys=sorted((raw_input or {}).keys()),
        )

    return canonical
